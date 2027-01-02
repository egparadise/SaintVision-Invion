"""A real login server for the screen journey: the product's own Keycloak scripts, TLS that is verified,
passwords and one-time codes.

RealLogin takes the place of jwt_fixture() and multi_actor_synthetic_idp() in official_journey(login=...).
Nothing it makes may leave the test: passwords, one-time seeds and codes, and tokens are remembered, and
clean() takes them out of every text that is kept. A failed login step names the step and nothing else.
The containers stay until the disposable runner ends. Runs on Linux only.
"""
import base64
import grp
import hashlib
import hmac
import json
import os
from pathlib import Path
from queue import Empty, Queue
import re
import secrets
import subprocess
import sys
import time
from urllib.parse import quote, quote_plus, urlencode

import httpx

from official_install import ROOT
from render_portal_idp_config import render

ISSUER = "https://idp.test:8443/realms/saintvision"
OIDC = ISSUER + "/protocol/openid-connect/"
REASONS = ("permission denied", "manifest unknown", "not found", "unauthorized", "too many requests", "timeout",
           "idp did not answer", "connection refused", "cannot connect", "forbidden", "unavailable", "invalid")
TOKEN_SECONDS = 200  # the realm's access token lasts 300


class LoginStepFailed(AssertionError):
    pass


class KeptValues:
    """The private list for the search after the test. What was written is also remembered here, so that the
    closing line shows when the file has lost something."""

    def __init__(self):
        self.lines: list[bytes] = []
        self.closed = False

    def _write(self, record):
        line = json.dumps(record).encode() + b"\n"
        with open(os.environ["INV_LOGIN_SECRET_VALUES"], "ab") as kept:
            kept.write(line)
        return line

    def add(self, value: str):
        assert not self.closed, "a login value was made after the list was closed"
        self.lines.append(json.dumps(value).encode() + b"\n")  # first: a failed write must not go unnoticed
        self._write(value)

    def close(self):
        self.closed = True
        self._write({"values": len(self.lines), "sha256": hashlib.sha256(b"".join(self.lines)).hexdigest()})


KEPT = KeptValues()


class RealLogin:
    actors = ("requester", "approver1", "approver2", "viewer", "unassigned")
    audience, client_id, issuer = "sv-api", "sv-portal", ISSUER
    config: str
    browser = None

    def __init__(self, tmp_path: Path, port: int, monkeypatch):
        self.origin = f"https://portal.test:{port}"
        self.folder = tmp_path / "login"
        self.folder.mkdir(mode=0o700)
        self.home = tmp_path / "browser-home"
        self.path = self.folder / "trust.json"
        self.facts: dict = {}
        self.secrets: set[str] = set()
        self.passwords = {actor: self.secret(secrets.token_hex(24)) for actor in self.actors}
        self.seeds: dict[str, bytes] = {}
        self.ticks: dict[str, int] = {}
        self.tokens: dict[str, tuple[float, str]] = {}
        self.returned: Queue = Queue()
        self._certificates(monkeypatch)
        self._server()
        self._realm()

    # ---- nothing secret is kept

    def secret(self, value: str) -> str:
        """Remember a value before it is used, also for the search that comes after the test has ended."""
        if value not in self.secrets:
            KEPT.add(value)
        self.secrets.add(value)
        return value

    def clean(self, text: str) -> str:
        for value in sorted(self.secrets, key=len, reverse=True):
            for form in {value, quote(value, safe=""), quote_plus(value)}:
                text = text.replace(form, "[removed]")
        text = re.sub(r"eyJ[\w-]{8,}(?:\.[\w-]*)*", "[removed]", text)
        return re.sub(r"(?i)\b(code|state|session_state|session_code|code_verifier|nonce|id_token_hint|tab_id|"
                      r"client_data|execution|otp|totp|password)=[^&\s\"'\\]+", r"\1=[removed]", text)

    def step(self, name: str):
        self.facts["step"] = name
        print("LOGIN", name, time.strftime("%H:%M:%S"), flush=True)

    def _command(self, *args, data=b"", **env) -> bytes:
        done = subprocess.run([str(arg) for arg in args], input=data, capture_output=True, cwd=ROOT,
                              env={**os.environ, **env}, timeout=460)
        if done.returncode:
            said = done.stderr.decode(errors="replace").lower()
            raise LoginStepFailed(f"{self.facts['step']}: exit {done.returncode}, "
                                  f"{[reason for reason in REASONS if reason in said]}")
        return done.stdout

    # ---- the server

    def _certificates(self, monkeypatch):
        # The same authority, server certificates and isolated browser store as the portal login harness.
        from test_portal_login_journey_harness import _generate_server_cert, _generate_test_ca
        from tools.observe_portal_login_journey import setup_isolated_nssdb

        self.step("certificates")
        ca_key, ca, pem, _ = _generate_test_ca("Journey Root")
        self.ca = self.folder / "ca.crt"
        self.ca.write_bytes(pem)
        self.tls = {}
        for host in ("portal.test", "idp.test"):
            _, certificate, key = _generate_server_cert(ca_key, ca, host)
            folder = self.folder / host
            folder.mkdir(mode=0o700)
            for name, content in (("server-chain.pem", certificate), ("server-key.pem", key)):
                (folder / name).touch(mode=0o600)
                (folder / name).write_bytes(content)
            self.tls[host] = folder
        monkeypatch.setenv("SSL_CERT_FILE", str(self.ca))
        ok, _ = setup_isolated_nssdb(self.home, self.ca)
        assert ok, "the browser's own certificate store could not be made"

    def _server(self):
        self.step("start")
        home = "/tmp/card25-" + secrets.token_hex(8)
        own = ("sudo", "install", "-o", "1000")  # the login server's container reads its files as this user
        self._command(*own, "-m700", "-d", home, home + "/cert")
        for file in sorted(self.tls["idp.test"].iterdir()):
            self._command(*own, "-m400", file, f"{home}/cert/{file.name}")
        self._command(*own, "-m444", self.ca, home + "/ca.crt")
        self._command(*own, "-m500", "deploy/intranet/idp-up.sh", home + "/start")
        self._command("sudo", "setpriv", "--reuid=1000", f"--regid={grp.getgrnam('docker').gr_gid}", "--clear-groups",
                      "env", "HOME=" + home, "S0_LOGIN_HOST=idp.test", "S0_CA=" + home + "/ca.crt", "SV_IDP_HOME=" + home, "SV_IDP_CERT_DIR=" + home + "/cert",
                      "SV_IDP_HOSTNAME_URL=" + ISSUER.split("/realms")[0], "SV_IDP_HTTPS_PORT=127.0.0.1:8443",
                      "bash", home + "/start")

    def _kc(self, *args, record=None) -> bytes:
        return self._command("docker", "exec", "-i", "sv-idp", "/opt/keycloak/bin/kcadm.sh", *args,
                             data=json.dumps(record).encode() if record else b"")

    def _realm(self):
        self.step("realm")
        accounts = self.folder / "accounts"
        accounts.touch(mode=0o600)
        try:
            accounts.write_text("".join(f"SV_USER{i}=ci.{actor}\nSV_USER{i}_PASSWORD={self.passwords[actor]}\n"
                                        for i, actor in enumerate(self.actors[:2], 1)))
            self._command("bash", "deploy/intranet/idp-realm.sh", SV_IDP_USERS_ENV=str(accounts), S0_LOGIN_HOST="idp.test",
                          SV_IDP_PORTAL_ORIGINS=self.origin,
                          SV_REALM_CHECKER=str(ROOT / "tools/check_idp_realm_config.py"))
        finally:
            accounts.unlink()
        self.step("people")
        for actor in self.actors[2:]:
            self._kc("create", "users", "-r", "saintvision", "-f", "-", record=dict(
                username="ci." + actor, enabled=True, firstName="Test", lastName=actor, emailVerified=True,
                email=f"ci.{actor}@example.test",
                credentials=[dict(type="password", value=self.passwords[actor], temporary=False)]))
        users = json.loads(self._kc("get", "users", "-r", "saintvision", "--fields", "id,username"))
        self.subjects = {actor: next(user["id"] for user in users if user["username"] == "ci." + actor)
                         for actor in self.actors}
        assert len(set(self.subjects.values())) == len(self.actors)
        for subject in self.subjects.values():
            self._kc("update", "users/" + subject, "-r", "saintvision", "-f", "-",
                     record={"requiredActions": ["CONFIGURE_TOTP"]})
        self.step("discovery")
        keys = httpx.get(OIDC + "certs").raise_for_status().json()
        discovery = httpx.get(ISSUER + "/.well-known/openid-configuration").raise_for_status().json()
        self.config = render("cutover", discovery=discovery, live_jwks=keys, issuer=ISSUER,
                             redirect_uri=self.origin + "/callback")["auth-config.js"]
        self._command(sys.executable, "tools/make_oidc_trust_bundle.py", "--issuer", ISSUER,
                      "--jwks-url", OIDC + "certs", "--output", self.path)
        self.facts["realRealmAndVerifiedTls"] = True

    # ---- people

    def subject(self, actor: str) -> str:
        return self.subjects[actor]

    def add_return_address(self, app):
        """Where the realm sends a person whose API token this test asks for. Before the portal's own files."""
        @app.get("/setup-return", include_in_schema=False)
        def receive(state: str, code: str):
            self.returned.put((state, code))
            return {"received": True}

    def enroll(self, browser):
        self.browser = browser
        for actor in self.actors:
            self._ask_token(actor)
        for actor in self.actors[:3]:  # before the first portal login, whose session ends after five minutes
            self.token(actor)

    def token(self, actor="requester") -> str:
        """A token from a login with password and one-time code; asked for again before it ends."""
        when, value = self.tokens.get(actor, (0.0, ""))
        if not value or time.monotonic() - when > TOKEN_SECONDS:
            value = self._ask_token(actor)
            self.tokens[actor] = (time.monotonic(), value)
        return value

    def sign_in(self, page, actor: str):
        """Fill in the realm's own pages. Playwright's messages can hold what was typed, so none is passed on."""
        try:
            self._sign_in(page, actor)
        except Exception as exc:
            kind = type(exc).__name__
        else:
            return
        raise LoginStepFailed(f"{self.facts['step']}: {kind}")

    def _sign_in(self, page, actor):
        from playwright.sync_api import expect

        def enter(value):
            page.locator("#username").fill("ci." + actor)
            page.locator("#password").fill(value)
            page.locator("#kc-login").click()

        self.step("password-" + actor)
        if "wrongPasswordRefused" not in self.facts:
            enter(self.secret(secrets.token_hex(24)))
            expect(page.locator("#input-error, #input-error-username, #input-error-password")).to_be_visible()
            expect(page.locator("#username")).to_be_visible()
            assert self.returned.empty()
            self.facts["wrongPasswordRefused"] = True
        enter(self.passwords[actor])
        first = actor not in self.seeds
        self.step(("enroll-" if first else "code-") + actor)
        if first:
            page.locator("#mode-manual").click()
            shown = self.secret(page.locator("#kc-totp-secret-key").inner_text().strip())
            raw = self.secret(shown.replace(" ", ""))
            self.seeds[actor] = base64.b32decode(raw + "=" * (-len(raw) % 8), casefold=True)
            page.locator("#userLabel").fill("authenticator")
        field = page.locator("#totp" if first else "#otp")
        expect(field).to_be_visible()
        # A code works once, and one that is about to change could arrive too late.
        while int(time.time() // 30) == self.ticks.get(actor) or time.time() % 30 > 25:
            page.wait_for_timeout(500)
        tick = self.ticks[actor] = int(time.time() // 30)
        digest = hmac.digest(self.seeds[actor], tick.to_bytes(8, "big"), "sha1")
        at = digest[-1] & 15
        field.fill(f"{(int.from_bytes(digest[at:at + 4], 'big') & 0x7FFFFFFF) % 1000000:06d}")
        page.locator("#saveTOTPBtn" if first else "#kc-login").click()
        if not first:
            self.facts["oneTimeCodeAccepted"] = True

    def _ask_token(self, actor: str) -> str:
        context = self.browser.new_context()
        try:
            return self._token_from(context.new_page(), actor)
        except LoginStepFailed:
            raise
        except Exception as exc:
            kind = type(exc).__name__
        finally:
            context.close()
        raise LoginStepFailed(f"token-{actor}: {kind}")

    def _token_from(self, page, actor):
        state, verifier = self.secret(secrets.token_urlsafe(32)), self.secret(secrets.token_urlsafe(48))
        challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).decode().rstrip("=")
        client = dict(client_id=self.client_id, redirect_uri=self.origin + "/setup-return")
        page.goto(OIDC + "auth?" + urlencode(dict(
            client, response_type="code", scope="openid inv.api", state=state, code_challenge=challenge,
            code_challenge_method="S256", nonce=secrets.token_urlsafe(32))))
        self.sign_in(page, actor)
        page.wait_for_url(self.origin + "/setup-return*")
        try:
            answered, code = self.returned.get(timeout=5)
        except Empty:
            raise LoginStepFailed(f"token-{actor}: no answer from the realm") from None
        assert hmac.compare_digest(answered, state)
        self.secret(code)
        answer = httpx.post(OIDC + "token", data=dict(client, code=code, code_verifier=verifier,
                                                      grant_type="authorization_code")).raise_for_status().json()
        for name in ("access_token", "refresh_token", "id_token"):
            if answer.get(name):
                self.secret(answer[name])
        return answer["access_token"]
