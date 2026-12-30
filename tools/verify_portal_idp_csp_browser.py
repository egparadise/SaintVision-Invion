"""Mock-IdP browser check of a rendered portal IdP profile against its CSP.

A local mock IdP answers at the issuer from the repository template
(``https://idp.sv.lan/realms/saintvision``). Its discovery document and JWKS
go through ``tools/render_portal_idp_config.py render`` exactly as an operator
would feed the real ones, and the rendered folder goes through ``check``. The
built portal (``apps/web/dist``) is then served with that ``auth-config.js``
and every ``add_header`` of that ``security-headers.conf``, and one headless
Chromium drives the real login screen:

* login redirect, authorization-code token request (with the in-browser ID
  token signature check against the embedded keys), ``/v1/session``;
* a refresh-token grant and a JWKS fetch sent from the portal page (the portal
  bundle has no refresh path; this only shows CSP and CORS let them through);
* requests to other origins are refused by CSP and never leave the browser;
* the session expiry from ``/v1/session.expiresAt`` shows the AUTH-0050
  screen, and "조직 계정으로 로그인" logs in again (``--token-ttl`` shortens
  the mock token lifetime; the real realm decides it);
* logout through the header button reaches end-session and returns.

``cutover`` and ``rollback`` each get their own mock signing key, standing in
for two IdP instances that advertise the same issuer. Negative probes:

* ``--token-iss`` issues tokens with another ``iss``; login must fail.
* ``--unchecked-stale-key`` bypasses the renderer and embeds a key the mock
  does not sign with (what the renderer refuses); login must fail.

The IdP host is mapped to the local mock with ``--host-resolver-rules`` and its
certificate pinned by SPKI; every other host resolves to nothing, and any
request that is not portal or IdP traffic is aborted and reported. Nothing here
contacts a real IdP. This is mock-contract evidence only: it proves nothing
about the real Keycloak, DNS, CA trust, the API's token checks or real users.

Usage:
    python tools/verify_portal_idp_csp_browser.py --profile cutover \\
        --dist apps/web/dist --output <receipt.json> [--token-ttl 30]
"""
from __future__ import annotations

import argparse
import base64
import datetime as dt
import hashlib
import http.server
import json
from pathlib import Path
import re
import secrets
import ssl
import subprocess
import sys
import tempfile
import threading
import time
from urllib.parse import parse_qs, urlencode, urlsplit

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import padding, rsa
from cryptography.x509.oid import NameOID

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from tools import render_portal_idp_config as renderer  # noqa: E402

ADD_HEADER = re.compile(r'^add_header (\S+) "([^"]*)" always;', re.M)
EXPIRED_TEXT = "[AUTH-0050] 인증 세션이 만료되었습니다. 다시 로그인하세요."


def b64url(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode()


class SigningKey:
    def __init__(self, label: str) -> None:
        self.key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        self.kid = f"mock-{label}-{secrets.token_hex(4)}"
        numbers = self.key.public_key().public_numbers()
        self.jwk = {
            "kty": "RSA", "kid": self.kid, "use": "sig", "alg": "RS256",
            "n": b64url(numbers.n.to_bytes((numbers.n.bit_length() + 7) // 8, "big")),
            "e": b64url(numbers.e.to_bytes(3, "big")),
        }

    def sign(self, claims: dict) -> str:
        header = b64url(json.dumps({"alg": "RS256", "typ": "JWT", "kid": self.kid}).encode())
        payload = b64url(json.dumps(claims).encode())
        signature = self.key.sign(f"{header}.{payload}".encode(), padding.PKCS1v15(), hashes.SHA256())
        return f"{header}.{payload}.{b64url(signature)}"


class MockIdp:
    """Keycloak-shaped OIDC endpoints for one public PKCE client."""

    def __init__(self, issuer: str, label: str, token_iss: str, token_ttl: int,
                 client_id: str, redirect_uri: str, portal_origin: str):
        self.issuer, self.token_iss, self.token_ttl, self.client_id = issuer, token_iss, token_ttl, client_id
        self.redirect_uri, self.portal_origin = redirect_uri, portal_origin
        self.prefix = urlsplit(issuer).path + "/protocol/openid-connect/"
        self.key = SigningKey(label)
        # Keycloak also publishes an encryption key; the renderer must leave it out.
        self.enc_jwk = dict(SigningKey(label + "-enc").jwk, use="enc", alg="RSA-OAEP")
        self.codes: dict[str, dict] = {}
        self.refresh_tokens: set[str] = set()
        self.access_tokens: dict[str, int] = {}
        self.issued_secrets: list[str] = []  # every code and token handed out (leak probes)
        self.token_delay = 0.0  # seconds the token endpoint stalls (failure-path probes)
        # end-session answer: "redirect" (302 back), "error" (400) or "confirm" (a page that never returns)
        self.logout_mode = "redirect"
        self.log: list[dict] = []
        self.lock = threading.Lock()

    def discovery(self) -> dict:
        base = self.issuer + "/protocol/openid-connect"
        return {"issuer": self.issuer, "authorization_endpoint": base + "/auth", "token_endpoint": base + "/token",
                "end_session_endpoint": base + "/logout", "jwks_uri": base + "/certs",
                "code_challenge_methods_supported": ["plain", "S256"],
                "id_token_signing_alg_values_supported": ["RS256"]}

    def certs(self) -> dict:
        return {"keys": [self.key.jwk, self.enc_jwk]}

    def _cors(self, origin: str | None) -> dict:
        if origin == self.portal_origin:
            return {"Access-Control-Allow-Origin": origin, "Vary": "Origin"}
        return {}

    def _tokens(self, nonce: str | None) -> dict:
        now = int(time.time())
        base = {"iss": self.token_iss, "iat": now, "exp": now + self.token_ttl, "sub": "e2e-subject",
                "azp": self.client_id}
        access = self.key.sign(dict(base, aud="inv-api", scope="openid inv.api", typ="Bearer"))
        id_claims = dict(base, aud=self.client_id, typ="ID", preferred_username="e2e-user")
        if nonce:
            id_claims["nonce"] = nonce
        refresh = "rt-" + secrets.token_urlsafe(24)
        id_token = self.key.sign(id_claims)
        with self.lock:
            self.refresh_tokens.add(refresh)
            self.access_tokens[access] = base["exp"]
            self.issued_secrets += [access, id_token, refresh]
        return {"access_token": access, "token_type": "Bearer", "expires_in": self.token_ttl,
                "id_token": id_token, "refresh_token": refresh, "scope": "openid inv.api"}

    def handle(self, method: str, url: str, headers: dict, body: bytes) -> tuple[int, dict, bytes]:
        parts = urlsplit(url)
        origin = headers.get("origin")
        query = {k: v[-1] for k, v in parse_qs(parts.query).items()}
        form = {k: v[-1] for k, v in parse_qs(body.decode()).items()} if body else {}
        entry = {"method": method, "path": parts.path, "origin": origin, "grant": form.get("grant_type"),
                 "at": round(time.time(), 1)}
        with self.lock:
            self.log.append(entry)
        if not parts.path.startswith(self.prefix):
            return 404, {}, b"not found"
        endpoint = parts.path[len(self.prefix):]
        cors = self._cors(origin)
        if method == "OPTIONS":
            return 204, dict(cors, **{"Access-Control-Allow-Methods": "GET, POST",
                                       "Access-Control-Allow-Headers": "content-type"}), b""
        if endpoint == "auth" and method == "GET":
            ok = (query.get("client_id") == self.client_id and query.get("redirect_uri") == self.redirect_uri
                  and query.get("response_type") == "code" and query.get("code_challenge_method") == "S256"
                  and query.get("code_challenge") and query.get("state"))
            entry["accepted"] = bool(ok)
            if not ok:
                return 400, {}, b"invalid authorization request"
            code = secrets.token_urlsafe(24)
            with self.lock:
                self.codes[code] = {"challenge": query["code_challenge"], "nonce": query.get("nonce")}
                self.issued_secrets.append(code)
            return 302, {"Location": f"{self.redirect_uri}?{urlencode({'state': query['state'], 'code': code})}"}, b""
        if endpoint == "token" and method == "POST":
            time.sleep(self.token_delay)
            json_headers = dict(cors, **{"Content-Type": "application/json", "Cache-Control": "no-store"})
            if form.get("client_id") != self.client_id:
                return 401, json_headers, b'{"error":"invalid_client"}'
            if form.get("grant_type") == "authorization_code":
                with self.lock:
                    tx = self.codes.pop(form.get("code", ""), None)
                verifier = form.get("code_verifier", "")
                ok = (tx is not None and form.get("redirect_uri") == self.redirect_uri
                      and b64url(hashlib.sha256(verifier.encode()).digest()) == tx["challenge"])
                entry["accepted"] = bool(ok)
                if not ok:
                    return 400, json_headers, b'{"error":"invalid_grant"}'
                return 200, json_headers, json.dumps(self._tokens(tx["nonce"])).encode()
            if form.get("grant_type") == "refresh_token":
                with self.lock:
                    ok = form.get("refresh_token") in self.refresh_tokens
                    self.refresh_tokens.discard(form.get("refresh_token"))
                entry["accepted"] = ok
                if not ok:
                    return 400, json_headers, b'{"error":"invalid_grant"}'
                return 200, json_headers, json.dumps(self._tokens(None)).encode()
            return 400, json_headers, b'{"error":"unsupported_grant_type"}'
        if endpoint == "certs" and method == "GET":
            return 200, dict(cors, **{"Content-Type": "application/json"}), json.dumps(self.certs()).encode()
        if endpoint == "logout" and method == "GET":
            ok = query.get("client_id") == self.client_id and query.get("post_logout_redirect_uri") == self.portal_origin
            entry["accepted"] = bool(ok)
            if not ok or self.logout_mode == "error":
                return 400, {}, b"invalid logout request"
            if self.logout_mode == "confirm":
                return 200, {"Content-Type": "text/html; charset=utf-8"}, (
                    b"<!doctype html><title>Logging out</title><p>Do you want to log out?</p>")
            return 302, {"Location": query["post_logout_redirect_uri"]}, b""
        return 404, {}, b"not found"


def mock_tls_identity(host: str, workdir: Path) -> tuple[Path, Path, str]:
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, host)])
    now = dt.datetime.now(dt.timezone.utc)
    cert = (x509.CertificateBuilder().subject_name(name).issuer_name(name).public_key(key.public_key())
            .serial_number(x509.random_serial_number()).not_valid_before(now - dt.timedelta(minutes=5))
            .not_valid_after(now + dt.timedelta(hours=1))
            .add_extension(x509.SubjectAlternativeName([x509.DNSName(host)]), critical=False)
            .sign(key, hashes.SHA256()))
    cert_path, key_path = workdir / "idp-cert.pem", workdir / "idp-key.pem"
    cert_path.write_bytes(cert.public_bytes(serialization.Encoding.PEM))
    key_path.write_bytes(key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                                           serialization.NoEncryption()))
    spki = key.public_key().public_bytes(serialization.Encoding.DER, serialization.PublicFormat.SubjectPublicKeyInfo)
    return cert_path, key_path, base64.b64encode(hashlib.sha256(spki).digest()).decode()


def serve(handler_cls, tls: ssl.SSLContext | None = None):
    # Port 0: the OS hands out a free port, never one already bound by another listener.
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), handler_cls)
    if tls is not None:
        server.socket = tls.wrap_socket(server.socket, server_side=True)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server


def origin_of(url: str) -> str:
    parts = urlsplit(url)
    return f"{parts.scheme}://{parts.netloc}"


def render_through_tool(profile: str, idp: MockIdp, redirect_uri: str, workdir: Path,
                        unchecked_stale_key: bool) -> tuple[dict, dict]:
    """Render and check exactly as the operator would, from the mock's discovery and JWKS."""
    files = renderer.render(profile, discovery=idp.discovery(), live_jwks=idp.certs(), redirect_uri=redirect_uri)
    folder = workdir / "rendered"
    folder.mkdir()
    discovery_file, certs_file = workdir / "discovery.json", workdir / "certs.json"
    discovery_file.write_text(json.dumps(idp.discovery()), encoding="utf-8")
    certs_file.write_text(json.dumps(idp.certs()), encoding="utf-8")
    rc = renderer.main(["render", "--profile", profile, "--discovery-file", str(discovery_file),
                        "--live-jwks-file", str(certs_file), "--redirect-uri", redirect_uri,
                        "--out-dir", str(folder)])
    cli_files = {name: (folder / name).read_text(encoding="utf-8") for name in renderer.RENDERED}
    folder_check = renderer.check_dir(folder, idp.discovery(), idp.certs())
    evidence = {"cliRc": rc, "cliMatchesLibrary": cli_files == files, "folderCheck": folder_check}
    if unchecked_stale_key:
        stale = SigningKey("stale").jwk
        try:
            renderer.render(profile, discovery=idp.discovery(), live_jwks=idp.certs(), redirect_uri=redirect_uri,
                            expected_jwks={"keys": [stale]})
            evidence["rendererRefusedStaleKey"] = False
        except renderer.ConfigError as exc:
            evidence["rendererRefusedStaleKey"] = str(exc)
        config = renderer.read_auth_config(files["auth-config.js"])
        config["jwks"] = {"keys": [stale]}
        files = dict(files, **{"auth-config.js": "window.__SAINTVISION_CONFIG__ = " + json.dumps(config) + ";\n"})
    return files, evidence


class MockSite:
    """The built portal and a mock IdP on loopback, rendered and checked through the renderer.

    ``reject_sessions`` makes ``/v1/session`` answer 401 to every token, ``token_delay`` stalls the
    token endpoint and ``logout_mode`` changes the end-session answer (failure-path probes).
    """

    def __init__(self, profile: str, dist: Path, token_iss: str | None = None, token_ttl: int = 30,
                 unchecked_stale_key: bool = False, reject_sessions: bool = False, token_delay: float = 0.0,
                 logout_mode: str = "redirect"):
        self.issuer = renderer.clean_issuer(renderer.template_defaults()["issuer"])
        self.idp_origin = origin_of(self.issuer)
        idp_host = urlsplit(self.issuer).hostname
        self.portal_log: list[dict] = []
        site = self

        class PortalHandler(http.server.BaseHTTPRequestHandler):
            def log_message(self, *_args):
                pass

            def _send(self, status: int, ctype: str, body: bytes):
                self.send_response(status)
                for name, value in site.headers.items():
                    self.send_header(name, value)
                self.send_header("Content-Type", ctype)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def do_GET(self):
                path = urlsplit(self.path).path
                site.portal_log.append({"method": "GET", "path": path, "at": round(time.time(), 1)})
                if path == "/auth-config.js":
                    return self._send(200, "text/javascript", site.files["auth-config.js"].encode())
                if path == "/v1/session":
                    token = self.headers.get("Authorization", "").removeprefix("Bearer ")
                    exp = site.idp.access_tokens.get(token)
                    ok = exp is not None and exp > time.time() and not reject_sessions
                    site.portal_log[-1]["accepted"] = ok
                    if not ok:
                        return self._send(401, "application/json", b'{"error":"unauthorized"}')
                    body = {"subjectId": "oidc:" + hashlib.sha256(b"e2e-subject").hexdigest(),
                            "tenantId": "tenant-e2e", "expiresAt": exp}
                    return self._send(200, "application/json", json.dumps(body).encode())
                if path.startswith("/v1/"):
                    return self._send(404, "application/json", b'{"error":"not_mocked"}')
                target = (dist / path.lstrip("/")).resolve()
                if path != "/" and target.is_file() and dist.resolve() in target.parents:
                    ctype = {".js": "text/javascript", ".css": "text/css", ".json": "application/json",
                             ".svg": "image/svg+xml", ".html": "text/html"}.get(target.suffix, "application/octet-stream")
                    return self._send(200, ctype, target.read_bytes())
                return self._send(200, "text/html", (dist / "index.html").read_bytes())

        self.portal = serve(PortalHandler)
        self.portal_origin = f"http://127.0.0.1:{self.portal.server_address[1]}"
        redirect_uri = self.portal_origin + "/callback"
        self.idp = idp = MockIdp(self.issuer, profile, token_iss or self.issuer, token_ttl, renderer.CLIENT_ID,
                                 redirect_uri, self.portal_origin)
        idp.token_delay = token_delay
        idp.logout_mode = logout_mode
        self.workdir = Path(tempfile.mkdtemp(prefix="portal-idp-csp-"))
        self.files, self.render_evidence = render_through_tool(profile, idp, redirect_uri, self.workdir,
                                                               unchecked_stale_key)
        self.rendered_dir = self.workdir / "rendered"
        self.headers = dict(ADD_HEADER.findall(self.files["security-headers.conf"]))

        cert_path, key_path, spki = mock_tls_identity(idp_host, self.workdir)
        tls = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        tls.load_cert_chain(cert_path, key_path)
        idp_origin = self.idp_origin

        class IdpHandler(http.server.BaseHTTPRequestHandler):
            def log_message(self, *_args):
                pass

            def _any(self):
                length = int(self.headers.get("Content-Length") or 0)
                body = self.rfile.read(length) if length else b""
                headers = {k.lower(): v for k, v in self.headers.items()}
                status, out_headers, payload = idp.handle(self.command, f"{idp_origin}{self.path}", headers, body)
                self.send_response(status)
                for name, value in out_headers.items():
                    self.send_header(name, value)
                self.send_header("Content-Length", str(len(payload)))
                self.end_headers()
                self.wfile.write(payload)

            do_GET = do_POST = do_OPTIONS = _any

        self.idp_server = serve(IdpHandler, tls)
        self.launch_args = [
            f"--ignore-certificate-errors-spki-list={spki}",
            f"--host-resolver-rules=MAP {idp_host} 127.0.0.1:{self.idp_server.server_address[1]}, "
            "EXCLUDE 127.0.0.1, EXCLUDE localhost, MAP * ~NOTFOUND",
        ]

    def close(self) -> None:
        self.portal.shutdown()
        self.idp_server.shutdown()


def run(profile: str, dist: Path, token_iss: str | None = None, token_ttl: int = 30,
        unchecked_stale_key: bool = False) -> dict:
    site = MockSite(profile, dist, token_iss, token_ttl, unchecked_stale_key)
    issuer, idp_origin, idp, files = site.issuer, site.idp_origin, site.idp, site.files
    idp_host = urlsplit(issuer).hostname
    portal_log, portal_origin, launch_args = site.portal_log, site.portal_origin, site.launch_args
    render_evidence = site.render_evidence
    csp = site.headers["Content-Security-Policy"]

    escaped: list[str] = []
    violations: list[dict] = []
    console_errors: list[str] = []
    steps: dict = {}
    from playwright.sync_api import sync_playwright

    def accepted_sessions() -> int:
        return sum(1 for e in portal_log if e["path"] == "/v1/session" and e.get("accepted"))

    with sync_playwright() as pw:
        browser = pw.chromium.launch(headless=True, chromium_sandbox=True, args=launch_args)
        try:
            context = browser.new_context(service_workers="block")
            context.expose_binding("__reportCsp", lambda _src, v: violations.append(v))
            context.add_init_script("""
                document.addEventListener('securitypolicyviolation', (e) => {
                  window.__reportCsp({blockedURI: e.blockedURI, directive: e.effectiveDirective,
                                      page: location.pathname});
                });
            """)

            def router(route):
                url = route.request.url
                if url == portal_origin or url.startswith(portal_origin + "/") or url.startswith(idp_origin + "/"):
                    return route.continue_()
                escaped.append(f"{route.request.method} {url}")
                return route.abort("blockedbyclient")

            context.route("**/*", router)
            page = context.new_page()
            page.on("console", lambda m: console_errors.append(m.text) if m.type == "error" else None)
            page.on("pageerror", lambda e: console_errors.append(f"pageerror: {e}"))
            logout_button = page.get_by_role("button", name="로그아웃")
            login_button = page.get_by_role("button", name="조직 계정으로 로그인")

            def logged_in_after_click() -> bool:
                login_button.click()
                try:
                    page.wait_for_url(re.compile(re.escape(portal_origin) + r"/studio"), timeout=20000)
                    logout_button.wait_for(timeout=10000)
                    return True
                except Exception:  # noqa: BLE001 - recorded as a failed step
                    return False

            # 1) login redirect -> code -> token (fetch) -> ID token checks -> /v1/session
            page.goto(portal_origin + "/login")
            logged_in = logged_in_after_click()
            login_at = time.time()
            steps["login"] = {
                "authorizeRedirect": any(e["path"].endswith("/auth") and e.get("accepted") for e in idp.log),
                "tokenRequest": any(e["path"].endswith("/token") and e["grant"] == "authorization_code"
                                    and e.get("accepted") and e["origin"] == portal_origin for e in idp.log),
                "sessionAccepted": accepted_sessions() >= 1,
                "loggedInUi": logged_in,
            }

            # 2) refresh grant and JWKS fetch from the portal page (CSP + CORS only)
            with idp.lock:
                refresh = next(iter(idp.refresh_tokens), None)
            probe = page.evaluate("""async ([tokenUrl, certsUrl, refresh, clientId]) => {
                const out = {};
                try {
                  const r = await fetch(tokenUrl, {method: 'POST', credentials: 'omit', redirect: 'error',
                    headers: {'Content-Type': 'application/x-www-form-urlencoded'},
                    body: new URLSearchParams({grant_type: 'refresh_token', refresh_token: refresh, client_id: clientId})});
                  const j = await r.json();
                  out.refresh = {status: r.status, hasAccessToken: typeof j.access_token === 'string'};
                } catch (e) { out.refresh = {error: String(e)}; }
                try {
                  const r = await fetch(certsUrl, {credentials: 'omit', redirect: 'error'});
                  const j = await r.json();
                  out.jwks = {status: r.status, keys: (j.keys || []).length};
                } catch (e) { out.jwks = {error: String(e)}; }
                return out;
            }""", [f"{issuer}/protocol/openid-connect/token", f"{issuer}/protocol/openid-connect/certs",
                   refresh, renderer.CLIENT_ID])
            steps["refreshProbe"] = probe["refresh"]
            steps["jwksProbe"] = probe["jwks"]

            # 3) every other origin must be refused by CSP before it leaves the page
            path = urlsplit(issuer).path + "/protocol/openid-connect/token"
            others = [f"https://127.0.0.1:9443{path}", f"https://{idp_host}:9443{path}", f"http://{idp_host}{path}",
                      f"https://other.example.test{path}", f"https://{idp_host}.example.test{path}"]
            before = len(violations)
            blocked = page.evaluate("""async (urls) => {
                const out = {};
                for (const u of urls) {
                  try { await fetch(u, {method: 'POST', credentials: 'omit', body: 'grant_type=refresh_token'});
                        out[u] = 'allowed'; }
                  catch (e) { out[u] = 'rejected'; }
                }
                await new Promise(r => setTimeout(r, 300));
                return out;
            }""", others)
            reported = {v["blockedURI"] for v in violations[before:] if v["directive"] == "connect-src"}
            steps["otherOrigins"] = {u: {"fetch": blocked[u], "cspViolation": u in reported} for u in others}

            # 4) session expiry -> AUTH-0050 screen -> log in again
            expiry: dict = {"tokenTtlSeconds": token_ttl}
            if logged_in:
                sessions_before = accepted_sessions()
                try:
                    page.get_by_text(EXPIRED_TEXT).wait_for(timeout=(token_ttl + 20) * 1000)
                    expiry["expiredScreenAfterSeconds"] = round(time.time() - login_at, 1)
                    expiry["expiredScreen"] = True
                except Exception:  # noqa: BLE001
                    expiry["expiredScreen"] = False
                expiry["loggedOutUi"] = expiry["expiredScreen"] and logout_button.count() == 0
                expiry["reLogin"] = expiry["expiredScreen"] and logged_in_after_click()
                expiry["reLoginSessionAccepted"] = accepted_sessions() > sessions_before
            steps["expiry"] = expiry

            # 5) logout through the real header button -> IdP end-session -> back to the portal
            if logged_in and expiry.get("reLogin"):
                logout_button.click()
                page.wait_for_url(re.compile(re.escape(portal_origin) + r"/.*"), timeout=20000)
                page.wait_for_load_state("load")
            steps["logout"] = {
                "endSessionAccepted": any(e["path"].endswith("/logout") and e.get("accepted") for e in idp.log),
                "backAtPortal": page.url.startswith(portal_origin),
            }
        finally:
            browser.close()
            site.close()

    idp_violations = [v for v in violations if origin_of(v["blockedURI"]) == idp_origin]
    checks = {
        "renderedThroughTool": render_evidence["cliRc"] == 0 and render_evidence["cliMatchesLibrary"],
        "loginRedirect": steps["login"]["authorizeRedirect"],
        "tokenRequest": steps["login"]["tokenRequest"],
        "sessionAccepted": steps["login"]["sessionAccepted"],
        "loggedInUi": steps["login"]["loggedInUi"],
        "refreshProbeAllowed": steps["refreshProbe"].get("status") == 200
        and steps["refreshProbe"].get("hasAccessToken") is True,
        "jwksProbeAllowed": steps["jwksProbe"].get("status") == 200 and steps["jwksProbe"].get("keys", 0) >= 1,
        "expiryShowsLoginAgain": bool(steps["expiry"].get("expiredScreen") and steps["expiry"].get("loggedOutUi")),
        "reLoginAfterExpiry": bool(steps["expiry"].get("reLogin") and steps["expiry"].get("reLoginSessionAccepted")),
        "logout": steps["logout"]["endSessionAccepted"] and steps["logout"]["backAtPortal"],
        "noCspViolationForIdp": not idp_violations,
        "otherOriginsBlockedByCsp": all(v == {"fetch": "rejected", "cspViolation": True}
                                        for v in steps["otherOrigins"].values()),
        "nothingEscaped": not escaped,
    }
    config = renderer.read_auth_config(files["auth-config.js"])
    return {
        "status": "PASS" if all(checks.values()) else "FAIL",
        "mockContractOnly": True,
        "realIdpOrUserAcceptance": False,
        "profile": profile,
        "portalOrigin": portal_origin,
        "issuer": issuer,
        "idpTransport": "local HTTPS mock via host-resolver-rules, SPKI pinned",
        "tokenIss": idp.token_iss,
        "mockSigningKid": idp.key.kid,
        "embeddedKids": [k["kid"] for k in config["jwks"]["keys"]],
        "csp": csp,
        "render": render_evidence,
        "renderedFiles": {k: hashlib.sha256(v.encode()).hexdigest() for k, v in files.items()},
        "checks": checks,
        "steps": steps,
        "cspViolations": violations,
        "escapedRequests": escaped,
        "idpRequests": idp.log,
        "consoleErrors": console_errors[:20],
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--profile", required=True, choices=renderer.PROFILES)
    parser.add_argument("--dist", type=Path, default=ROOT / "apps/web/dist")
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--token-ttl", type=int, default=30, help="mock token lifetime in seconds (realm decides the real one)")
    parser.add_argument("--token-iss", help="issue tokens with this iss instead of the issuer (negative probe)")
    parser.add_argument("--unchecked-stale-key", action="store_true",
                        help="bypass the renderer and embed a key the mock does not sign with (negative probe)")
    args = parser.parse_args(argv)
    if not (args.dist / "index.html").is_file():
        print("REFUSED: build apps/web first (dist/index.html missing)", file=sys.stderr)
        return 2
    if not 5 <= args.token_ttl <= 3600:
        print("REFUSED: --token-ttl must be 5..3600 seconds (the portal's contract bound)", file=sys.stderr)
        return 2
    result = run(args.profile, args.dist, args.token_iss, args.token_ttl, args.unchecked_stale_key)
    try:
        head = subprocess.run(["git", "rev-parse", "HEAD"], cwd=ROOT, capture_output=True, text=True).stdout.strip()
        dirty = bool(subprocess.run(["git", "status", "--porcelain"], cwd=ROOT, capture_output=True, text=True).stdout.strip())
    except OSError:
        head, dirty = None, None
    result["provenance"] = {
        "sourceRevision": head, "cleanCheckout": dirty is False,
        "toolSha256": hashlib.sha256(Path(__file__).read_bytes()).hexdigest(),
        "rendererSha256": hashlib.sha256(Path(renderer.__file__).read_bytes()).hexdigest(),
        "distIndexSha256": hashlib.sha256((args.dist / "index.html").read_bytes()).hexdigest(),
        "generatedAtUtc": dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds"),
    }
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(result, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    print(json.dumps({"status": result["status"], "checks": result["checks"]}, indent=2))
    return 0 if result["status"] == "PASS" else 1


if __name__ == "__main__":
    raise SystemExit(main())
