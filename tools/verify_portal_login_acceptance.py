"""Test-account acceptance of a deployed portal login, without exporting the credential.

The operator signs in with an approved test account in the browser window this
tool opens. The order follows items 1-3 of the non-developer PC5 checklist:

1. login: the token response, the logged-in screen, the access token's ``iss``
   against the receipt issuer and its ``kid`` against the receipt keys, its
   lifetime, ``GET /v1/session`` with the token (200) and with a token whose
   signature was altered (401);
2. logout: end-session with the rendered ``clientId`` and
   ``post_logout_redirect_uri``; the IdP's answer to it; a newly loaded portal
   document (same origin, compared exactly) showing the login screen; the
   browser's back button not bringing the session back;
3. login again (the operator then does the step-up check of checklist item 2
   by hand; this tool does not drive it), and whether the IdP showed its own
   page;
4. expiry: after ``/v1/session.expiresAt`` the portal shows the AUTH-0050
   screen and the expired token gets 401;
5. login again from that screen and a new session.

Where the credential lives: the authorization code and tokens stay inside the
browser and this Python process (they pass through Playwright's in-memory pipe
to read the token response). They are never put on a command line, in an
environment variable, the clipboard, a file, a HAR or trace, or in any output.
API checks are made from this process with ``urllib``.

What is printed or written: only values this tool makes itself, namely HTTP
status codes, booleans, lifetimes, timings, fixed step and error names. No text
that came from outside (exception messages, URLs, response bodies, page text,
CLI argument text, driver stderr, log records) is ever printed or written, so a truncated,
encoded or partial token cannot be either. Before writing, both keys and values
of the result are checked against allowlists and replaced by a fixed error if
anything else slipped in. The tool refuses to run when a debug or keylog
variable is set in the parent process (including ``DEBUG``, ``DEBUGP``,
``PWDEBUG``, ``PWDEBUGIMPL``, ``NODE_DEBUG``, ``NODE_DEBUG_NATIVE``,
``DEBUG_FILE``, ``SSLKEYLOGFILE``, ``NODE_OPTIONS``), and forwards only an
explicit minimal allowlist of environment variables to the Playwright driver
and Chromium.

The operator types the password only into the browser. Nothing here creates
accounts or changes server settings.

Usage:
    python tools/verify_portal_login_acceptance.py --portal https://portal.example \\
        --receipt <render folder>/portal-idp-config.receipt.json --output acceptance.json \\
        [--ca-file <CA for the portal API calls>] [--login-timeout 600] [--logout-timeout 300]

Exit codes: 0 all checks passed, 1 failed, 2 refused to run.
"""
from __future__ import annotations

import argparse
import base64
import contextlib
import datetime as dt
import json
import logging
import os
from pathlib import Path
import re
import ssl
import sys
import threading
import time
import urllib.error
import urllib.request
from urllib.parse import parse_qs, quote, urlsplit
import warnings

ROOT = Path(__file__).resolve().parents[1]

EXPIRED_TEXT = "[AUTH-0050] 인증 세션이 만료되었습니다. 다시 로그인하세요."
LOGIN_BUTTON = "조직 계정으로 로그인"
LOGOUT_BUTTON = "로그아웃"
MARKER = "__svAcceptanceOldDocument"
MAX_BACK_STEPS = 5  # portal, IdP confirmation page(s), then the portal page that was open before logout

# Debug/keylog switches in the parent process that make the run unsafe.
# Child processes (Playwright driver and Chromium) additionally receive ONLY CHILD_ENV_ALLOWLIST.
DEBUG_VARIABLES_ANY_VALUE = ("DEBUG", "NODE_DEBUG", "NODE_DEBUG_NATIVE")
DEBUG_VARIABLES_NONEMPTY = ("DEBUG_FILE", "SSLKEYLOGFILE", "NODE_OPTIONS")
DEBUG_VARIABLES_PRESENT = ("PWDEBUG", "DEBUGP", "PWDEBUGIMPL")
_DEBUG_NAME_PATTERN = re.compile(r"^(?:PW|PLAYWRIGHT)_[A-Z0-9_]*(?:DEBUG|TRACE|LOG)[A-Z0-9_]*$")

# Minimal environment allowlist forwarded to Playwright's Node driver and Chromium.
CHILD_ENV_ALLOWLIST = frozenset({
    "PATH", "TEMP", "TMP", "TMPDIR", "HOME",
    "LANG", "LC_ALL", "LC_CTYPE", "TZ",
    "PLAYWRIGHT_BROWSERS_PATH",
    "SSL_CERT_FILE", "SSL_CERT_DIR",
    "SYSTEMROOT", "WINDIR", "COMSPEC", "OS", "SYSTEMDRIVE",
    "USERPROFILE", "LOCALAPPDATA", "APPDATA", "HOMEDRIVE", "HOMEPATH",
    "PATHEXT", "PROGRAMFILES", "PROGRAMFILES(X86)",
    "COMMONPROGRAMFILES", "COMMONPROGRAMFILES(X86)", "PROGRAMDATA",
    "PROCESSOR_ARCHITECTURE", "NUMBER_OF_PROCESSORS",
    "USER", "LOGNAME", "XDG_CONFIG_HOME", "XDG_CACHE_HOME", "XDG_RUNTIME_DIR",
    "DISPLAY", "WAYLAND_DISPLAY", "XAUTHORITY", "DBUS_SESSION_BUS_ADDRESS",
})

STAGES = ("start", "receipt", "browser", "login", "logout", "relogin", "expiry", "relogin-after-expiry",
          "output")
ERROR_NAMES = ("interrupted", "timeout", "tls-error", "network-error", "io-error", "invalid-data",
               "invalid-arguments", "import-error", "browser-error", "internal-error", "output-not-allowlisted")
RECORDED_FIELDS = "HTTP statuses, iss/kid comparisons, lifetimes, timings, fixed step and error names only"
FIXED_STRINGS = frozenset(STAGES + ERROR_NAMES + ("PASS", "FAIL", RECORDED_FIELDS))
FREE_TEXT_KEYS = frozenset({"portal", "receiptIssuer", "startedAtUtc", "finishedAtUtc"})
HTTPS_ORIGIN_PATH = re.compile(r"https://[A-Za-z0-9.-]+(:[0-9]{1,5})?(/[A-Za-z0-9._~/-]*)?")

TOP_LEVEL_KEYS = frozenset({
    "steps", "error", "checks", "status", "boundary",
    "portal", "receiptIssuer", "startedAtUtc", "finishedAtUtc",
})
STEP_NAMES = frozenset({"login", "logout", "relogin", "expiry", "relogin-after-expiry"})
STEP_KEYS = frozenset({
    "tokenStatus", "loggedInUi", "idpShowedPage", "issMatchesReceipt", "kidInReceipt",
    "lifetimeSeconds", "api", "alteredSignatureStatus",
    "idpLogoutStatus", "clientIdSent", "postLogoutRedirectIsPortal",
    "backAtPortalLogin", "tokenStatusAfterLogout", "backButtonShowsNoSession",
    "expiredScreen", "shownAfterExpiresAtSeconds", "loggedOutUi", "expiredTokenStatus",
    "expiresAtAdvanced",
})
API_KEYS = frozenset({"status", "expiresInSeconds"})
ERROR_KEYS = frozenset({"name", "stage"})
CHECK_KEYS = frozenset({
    "login", "apiRejectsAlteredToken", "logout", "backButtonShowsNoSession",
    "reLogin", "expiryShowsLoginAgain", "apiRejectsExpiredToken", "reLoginAfterExpiry",
})
BOUNDARY_KEYS = frozenset({
    "credentialExported", "argvHasNoCredential", "environmentHasNoCredential",
    "childEnvAllowlisted", "recordedFields",
})

# ---------------------------------------------------------------------------------------------
# Secret matching, shared with tools/verify_portal_acceptance_secrecy.py

WINDOW = 16
_STD_B64 = str.maketrans("-_", "+/")
_PCT_UPPER = re.compile(r"%[0-9A-F]{2}")
_RUN_CHARS = rb"[A-Za-z0-9_\-+/.%=]"
_RUN_TEXT = re.compile(_RUN_CHARS + b"{%d,}" % WINDOW)
_RUN_UTF16LE = re.compile(b"(?:" + _RUN_CHARS + b"\x00){%d,}" % WINDOW)
_RUN_UTF16BE = re.compile(b"(?:\x00" + _RUN_CHARS + b"){%d,}" % WINDOW)


def _lower_pct(quoted: str) -> str:
    return _PCT_UPPER.sub(lambda m: m.group().lower(), quoted)


class SecretIndex:
    """Every 16-character window of every secret, in its plain, standard-base64 and percent-encoded forms.

    A copy is found when any 16 consecutive characters of it appear, so truncated tokens, single JWT
    segments, tokens with an altered signature and URL-encoded values (upper or lower hex escapes)
    are found too. Text is searched as ASCII/UTF-8 and as UTF-16 (both byte orders). Shorter
    fragments and other encodings (hex, base64 of the token) are not.
    """

    def __init__(self, values=()) -> None:
        self._windows: set[str] = set()
        self.count = 0
        self.add(*values)

    def add(self, *values: object) -> None:
        for value in values:
            if not isinstance(value, str) or len(value) < WINDOW:
                continue
            self.count += 1
            std = value.translate(_STD_B64)
            q_val, q_std = quote(value, safe=""), quote(std, safe="")
            for form in {value, std, q_val, q_std, _lower_pct(q_val), _lower_pct(q_std)}:
                for i in range(len(form) - WINDOW + 1):
                    self._windows.add(form[i:i + WINDOW])

    def __bool__(self) -> bool:
        return bool(self._windows)

    def _run_hits(self, run: str) -> bool:
        return any(run[i:i + WINDOW] in self._windows for i in range(len(run) - WINDOW + 1))

    def found_in_bytes(self, data: bytes) -> bool:
        if not self._windows:
            return False
        for pattern, codec in ((_RUN_TEXT, "ascii"), (_RUN_UTF16LE, "utf-16-le"), (_RUN_UTF16BE, "utf-16-be")):
            for match in pattern.finditer(data):
                if self._run_hits(match.group().decode(codec)):
                    return True
        return False

    def found_in(self, text: str) -> bool:
        return self.found_in_bytes(text.encode("utf-8", "surrogatepass"))

    def clear(self) -> None:
        self._windows.clear()
        self.count = 0


# ---------------------------------------------------------------------------------------------


def same_origin(url: str, origin: str) -> bool:
    """Exact http(s) origin comparison (scheme, host, effective port); rejects userinfo and port 0."""
    def key(value: str):
        parts = urlsplit(value)
        scheme = parts.scheme.lower()
        if scheme not in ("http", "https"):
            return None
        if parts.username is not None or parts.password is not None:
            return None
        try:
            port = parts.port
        except ValueError:
            return None
        if port == 0:
            return None
        effective_port = port if port is not None else (443 if scheme == "https" else 80)
        host = (parts.hostname or "").lower()
        if not host:
            return None
        return scheme, host, effective_port
    a, b = key(url), key(origin)
    return a is not None and b is not None and a == b


def debug_refusal(environ) -> str | None:
    """Name of the debug/keylog variable that makes the run unsafe, or None."""
    for name, value in environ.items():
        upper = name.upper()
        if upper in DEBUG_VARIABLES_PRESENT:
            return upper
        if upper in DEBUG_VARIABLES_NONEMPTY and value != "":
            return upper
        if upper in DEBUG_VARIABLES_ANY_VALUE and value.strip():
            return upper
        if _DEBUG_NAME_PATTERN.match(upper) and value.strip():
            return upper
    return None


def build_child_env(environ) -> dict[str, str]:
    """Allowlist-only environment for child processes (Playwright driver and Chromium)."""
    return {name: value for name, value in environ.items() if name.upper() in CHILD_ENV_ALLOWLIST}


def error_name(exc: BaseException) -> str:
    """A fixed name for an exception; its message is never used."""
    if isinstance(exc, KeyboardInterrupt):
        return "interrupted"
    if isinstance(exc, ImportError):
        return "import-error"
    names = {cls.__name__ for cls in type(exc).__mro__}
    if "TimeoutError" in names or isinstance(exc, TimeoutError):
        return "timeout"
    if isinstance(exc, ssl.SSLError):
        return "tls-error"
    if isinstance(exc, urllib.error.URLError):
        return "network-error"
    if isinstance(exc, OSError):
        return "io-error"
    if isinstance(exc, (ValueError, KeyError, TypeError, IndexError)):
        return "invalid-data"
    if type(exc).__module__.startswith("playwright"):
        return "browser-error"
    return "internal-error"


def only_own_values(value, key: str | None = None, _depth: int = 0) -> bool:
    """True when every string in ``value`` is a fixed name or a top-level allowed own field."""
    if isinstance(value, dict):
        return all(isinstance(k, str) and only_own_values(v, k, _depth + 1) for k, v in value.items())
    if isinstance(value, list):
        return all(only_own_values(v, key, _depth + 1) for v in value)
    if isinstance(value, str):
        return value in FIXED_STRINGS or (_depth == 1 and key in FREE_TEXT_KEYS)
    return value is None or isinstance(value, (bool, int, float))


def result_keys_allowlisted(result) -> bool:
    """True when every dictionary key in ``result`` belongs to this tool's fixed schema."""
    if not isinstance(result, dict) or not set(result).issubset(TOP_LEVEL_KEYS):
        return False
    steps = result.get("steps")
    if steps is not None:
        if not isinstance(steps, dict) or not set(steps).issubset(STEP_NAMES):
            return False
        for step in steps.values():
            if not isinstance(step, dict) or not set(step).issubset(STEP_KEYS):
                return False
            api_rec = step.get("api")
            if api_rec is not None and (not isinstance(api_rec, dict) or not set(api_rec).issubset(API_KEYS)):
                return False
    err = result.get("error")
    if err is not None and (not isinstance(err, dict) or not set(err).issubset(ERROR_KEYS)):
        return False
    checks = result.get("checks")
    if checks is not None and (not isinstance(checks, dict) or not set(checks).issubset(CHECK_KEYS)):
        return False
    boundary = result.get("boundary")
    if boundary is not None and (not isinstance(boundary, dict) or not set(boundary).issubset(BOUNDARY_KEYS)):
        return False
    return True


def only_allowlisted_result(result) -> bool:
    """Both schema keys and all string values must belong strictly to this tool's allowlists."""
    return result_keys_allowlisted(result) and only_own_values(result)


def _b64json(part: str) -> dict:
    return json.loads(base64.urlsafe_b64decode(part + "=" * (-len(part) % 4)))


def token_facts(token: str, issuer: str, kids: list[str]) -> dict:
    """Unverified header/claims comparison; returns no claim values except the lifetime."""
    header, claims = (_b64json(p) for p in token.split(".")[:2])
    return {"issMatchesReceipt": claims.get("iss") == issuer, "kidInReceipt": header.get("kid") in kids,
            "lifetimeSeconds": int(claims["exp"]) - int(claims["iat"])}


class Api:
    def __init__(self, portal: str, ca_file: Path | None):
        self.url = portal + "/v1/session"
        self.ctx = ssl.create_default_context(cafile=str(ca_file) if ca_file else None) if portal.startswith("https:") else None

    def session(self, token: str) -> dict:
        request = urllib.request.Request(self.url, headers={"Authorization": "Bearer " + token, "Cache-Control": "no-store"})
        try:
            with urllib.request.urlopen(request, timeout=20, context=self.ctx) as resp:
                body = json.loads(resp.read())
                expires = body.get("expiresAt")
                return {"status": resp.status,
                        "expiresInSeconds": int(expires) - int(time.time()) if isinstance(expires, int) else None,
                        "_expiresAt": expires}
        except urllib.error.HTTPError as exc:
            exc.close()
            return {"status": exc.code}


def _public(step: dict) -> dict:
    return {k: v for k, v in step.items() if not k.startswith("_")}


def _load_renderer():
    if str(ROOT) not in sys.path:
        sys.path.insert(0, str(ROOT))
    from tools import render_portal_idp_config as renderer  # noqa: PLC0415
    return renderer


def read_receipt(path: Path) -> dict:
    """Issuer and kids from the receipt, client id from the ``auth-config.js`` rendered next to it."""
    renderer = _load_renderer()
    receipt = json.loads(path.read_text(encoding="utf-8"))
    issuer, kids = receipt["issuer"], receipt["jwksKids"]
    if not (isinstance(issuer, str) and HTTPS_ORIGIN_PATH.fullmatch(issuer) and isinstance(kids, list)
            and all(isinstance(k, str) for k in kids)):
        raise ValueError("receipt fields")
    try:
        config = renderer.read_auth_config((path.parent / "auth-config.js").read_text(encoding="utf-8"))
    except renderer.ConfigError:
        raise ValueError("auth-config.js") from None
    client_id = config.get("clientId")
    if not (isinstance(client_id, str) and client_id and config.get("issuer") == issuer):
        raise ValueError("auth-config.js fields")
    return {"issuer": issuer, "kids": kids, "clientId": client_id}


@contextlib.contextmanager
def _isolated_driver_runtime(child_env: dict[str, str]):
    """Restrict Playwright's Node driver to ``child_env`` and silence its raw stderr."""
    from playwright._impl import _driver as pw_driver  # noqa: PLC0415
    from playwright._impl import _transport as pw_transport  # noqa: PLC0415
    from playwright._repo_version import version as pw_version  # noqa: PLC0415

    orig_driver_env = pw_driver.get_driver_env
    orig_transport_env = pw_transport.get_driver_env
    orig_stderr_fileno = pw_transport._get_stderr_fileno

    def safe_driver_env() -> dict[str, str]:
        env = dict(child_env)
        env["PW_LANG_NAME"] = "python"
        env["PW_LANG_NAME_VERSION"] = f"{sys.version_info.major}.{sys.version_info.minor}"
        env["PW_CLI_DISPLAY_VERSION"] = pw_version
        return env

    devnull = open(os.devnull, "wb")
    try:
        pw_driver.get_driver_env = safe_driver_env
        pw_transport.get_driver_env = safe_driver_env
        pw_transport._get_stderr_fileno = devnull.fileno
        yield
    finally:
        pw_driver.get_driver_env = orig_driver_env
        pw_transport.get_driver_env = orig_transport_env
        pw_transport._get_stderr_fileno = orig_stderr_fileno
        devnull.close()


def history_index(cdp) -> int:
    """Position in the tab's history. The entries' URLs may hold a code, so they are not returned."""
    return cdp.send("Page.getNavigationHistory")["currentIndex"]


def check_back_button(page, cdp, portal: str, issuer: str, before_logout: int, logout_button, login_button) -> bool:
    """Go back to the portal page that was open before logout; True only when it shows no session.

    An IdP that asks for confirmation leaves its page between the two portal pages, so seeing that page
    says nothing about the session: it is passed over. ``before_logout`` is the history position of the old
    portal page. Not reaching that position (stuck on or sent on by the IdP page), another origin,
    a restored session or any exception is a failure.
    """
    try:
        position = history_index(cdp)
        if position <= before_logout:
            return False
        for _ in range(MAX_BACK_STEPS):
            page.go_back(wait_until="load", timeout=30000)
            previous, position = position, history_index(cdp)
            if position == before_logout:
                break
            if not before_logout < position < previous:
                return False
            if not (same_origin(page.url, portal) or same_origin(page.url, issuer)):
                return False
        page.wait_for_timeout(2000)
        return (history_index(cdp) == before_logout and same_origin(page.url, portal)
                and logout_button.count() == 0 and login_button.count() > 0)
    except Exception:  # noqa: BLE001 - navigation error/timeout must fail closed
        return False


def run(args: argparse.Namespace, receipt: dict, secrets: SecretIndex, state: dict, say) -> dict:
    issuer, kids, client_id = receipt["issuer"], receipt["kids"], receipt["clientId"]
    portal = args.portal.rstrip("/")
    auth_url = issuer + "/protocol/openid-connect/auth"
    token_url = issuer + "/protocol/openid-connect/token"
    logout_url = issuer + "/protocol/openid-connect/logout"
    api = Api(portal, args.ca_file)
    timeout_ms = args.login_timeout * 1000
    result: dict = {"steps": {}}
    steps = result["steps"]
    child_env = build_child_env(os.environ)

    state["stage"] = "browser"
    from playwright.sync_api import sync_playwright  # noqa: PLC0415

    with _isolated_driver_runtime(child_env), sync_playwright() as pw:
        browser = pw.chromium.launch(headless=args.headless, args=list(args.chromium_arg), env=child_env)
        try:
            context = browser.new_context()  # no HAR, trace, video or persistent profile
            page = context.new_page()
            login_button = page.get_by_role("button", name=LOGIN_BUTTON)
            logout_button = page.get_by_role("button", name=LOGOUT_BUTTON)
            idp_pages: list[int] = []  # statuses of main-frame IdP authorization documents

            def main_document(r, url: str) -> bool:
                try:
                    return (r.request.is_navigation_request() and r.frame == page.main_frame
                            and r.url.split("?")[0] == url)
                except Exception:  # noqa: BLE001 - e.g. service-worker responses have no frame
                    return False

            def on_request(req) -> None:
                try:
                    if req.is_navigation_request() and same_origin(req.url, portal):
                        codes = parse_qs(urlsplit(req.url).query).get("code")
                        if codes:
                            secrets.add(*codes)
                except Exception:  # noqa: BLE001
                    pass

            def on_response(r) -> None:
                if main_document(r, auth_url):
                    idp_pages.append(r.status)
            page.on("request", on_request)
            page.on("response", on_response)

            def is_token_response(r) -> bool:
                try:
                    return r.request.method == "POST" and r.url.split("?")[0] == token_url
                except Exception:  # noqa: BLE001
                    return False

            def login(step: str) -> str | None:
                state["stage"] = step
                idp_pages.clear()
                with page.expect_response(is_token_response, timeout=timeout_ms) as info:
                    login_button.click()
                    say(f"[{step}] 브라우저 창에서 시험 계정으로 인증하세요(이미 IdP 세션이 있으면 바로 돌아옵니다).")
                response = info.value
                record = {"tokenStatus": response.status}
                token = None
                if response.status == 200:
                    body = response.json()
                    secrets.add(*(body.get(k) for k in ("access_token", "id_token", "refresh_token")))
                    token = body.get("access_token")
                    del body
                try:
                    logout_button.wait_for(timeout=30000)
                    record["loggedInUi"] = True
                except Exception:  # noqa: BLE001 - recorded
                    record["loggedInUi"] = False
                record["idpShowedPage"] = any(s == 200 for s in idp_pages)
                steps[step] = record
                return token if record["loggedInUi"] else None

            def check_session(step: str, token: str) -> dict:
                session = api.session(token)
                steps[step].update(token_facts(token, issuer, kids))
                steps[step]["api"] = _public(session)
                return session

            def fresh_portal_document() -> bool:
                try:
                    return same_origin(page.url, portal) and page.evaluate(
                        f"() => window.{MARKER} === undefined && document.readyState === 'complete'")
                except Exception:  # noqa: BLE001 - navigation in progress
                    return False

            # 1) login, token facts, API with the token and with an altered signature (checklist 1.1-1.4)
            state["stage"] = "login"
            page.goto(portal + "/login")
            token = login("login")
            if token is None:
                return result
            check_session("login", token)
            steps["login"]["alteredSignatureStatus"] = api.session(token.rsplit(".", 1)[0] + ".AAAA")["status"]
            cur = verdict(result)
            if not (cur["login"] and cur["apiRejectsAlteredToken"]):
                return result
            say("[login] 확인 완료. 로그아웃을 확인합니다.")

            # 2) logout through the header button, then the back button (checklist 1.5-1.6)
            state["stage"] = "logout"
            logout: dict = {}
            steps["logout"] = logout
            page.evaluate(f"() => {{ window.{MARKER} = true; }}")
            cdp = context.new_cdp_session(page)
            before_logout = history_index(cdp)
            with page.expect_response(lambda r: main_document(r, logout_url), timeout=30000) as info:
                logout_button.click()
            response = info.value
            query = parse_qs(urlsplit(response.url).query)
            logout["idpLogoutStatus"] = response.status
            logout["clientIdSent"] = query.get("client_id") == [client_id]
            logout["postLogoutRedirectIsPortal"] = query.get("post_logout_redirect_uri") == [portal]
            back = False
            if response.status < 400:
                say("[logout] IdP가 로그아웃 확인을 물으면 확인을 누르세요.")
                deadline = time.monotonic() + args.logout_timeout
                while time.monotonic() < deadline and not back:
                    back = fresh_portal_document()
                    if not back:
                        page.wait_for_timeout(250)
                if back:
                    try:
                        login_button.wait_for(timeout=30000)
                    except Exception:  # noqa: BLE001 - recorded
                        back = False
            logout["backAtPortalLogin"] = back and same_origin(page.url, portal) and logout_button.count() == 0
            logout["tokenStatusAfterLogout"] = api.session(token)["status"]  # recorded only, see the procedure
            if not verdict(result)["logout"]:
                return result
            logout["backButtonShowsNoSession"] = check_back_button(page, cdp, portal, issuer, before_logout,
                                                                   logout_button, login_button)
            if not logout["backButtonShowsNoSession"]:
                return result
            if not same_origin(page.url, portal) or login_button.count() == 0:
                page.goto(portal + "/login")

            # 3) login again; the operator does the step-up check by hand afterwards (checklist 2)
            token = login("relogin")
            if token is None:
                return result
            session = check_session("relogin", token)
            if not verdict(result)["reLogin"]:
                return result
            say("[relogin] 확인 완료. 세션 만료를 기다립니다.")

            # 4) expiry screen and the expired token (checklist 3)
            state["stage"] = "expiry"
            expires_at = session.get("_expiresAt")
            expiry: dict = {}
            steps["expiry"] = expiry
            if not isinstance(expires_at, int):
                return result
            wait = max(0, expires_at - time.time())
            say(f"[expiry] 약 {int(wait)}초 대기합니다. 창을 닫지 마세요.")
            try:
                page.get_by_text(EXPIRED_TEXT).wait_for(timeout=int((wait + args.expiry_grace) * 1000))
                expiry["expiredScreen"] = True
            except Exception:  # noqa: BLE001 - recorded
                expiry["expiredScreen"] = False
            expiry["shownAfterExpiresAtSeconds"] = round(time.time() - expires_at, 1)
            expiry["loggedOutUi"] = logout_button.count() == 0
            expiry["expiredTokenStatus"] = api.session(token)["status"]
            if not (expiry["expiredScreen"] and expiry["loggedOutUi"] and expiry["expiredTokenStatus"] == 401):
                return result

            # 5) log in again from the expiry screen
            token = login("relogin-after-expiry")
            if token is not None:
                again = check_session("relogin-after-expiry", token)
                steps["relogin-after-expiry"]["expiresAtAdvanced"] = (isinstance(again.get("_expiresAt"), int)
                                                                       and again["_expiresAt"] > expires_at)
                del token
        finally:
            browser.close()
    return result


def verdict(result: dict) -> dict:
    s = result["steps"]
    login, logout, relogin, expiry, again = (s.get(k, {}) for k in ("login", "logout", "relogin", "expiry",
                                                                     "relogin-after-expiry"))

    def logged_in(step: dict) -> bool:
        return (step.get("tokenStatus") == 200 and step.get("loggedInUi") is True
                and step.get("issMatchesReceipt") is True and step.get("kidInReceipt") is True
                and step.get("api", {}).get("status") == 200)

    return {
        "login": logged_in(login),
        "apiRejectsAlteredToken": login.get("alteredSignatureStatus") == 401,
        "logout": (isinstance(logout.get("idpLogoutStatus"), int) and logout["idpLogoutStatus"] < 400
                   and logout.get("clientIdSent") is True and logout.get("postLogoutRedirectIsPortal") is True
                   and logout.get("backAtPortalLogin") is True),
        "backButtonShowsNoSession": logout.get("backButtonShowsNoSession") is True,
        "reLogin": logged_in(relogin),
        "expiryShowsLoginAgain": expiry.get("expiredScreen") is True and expiry.get("loggedOutUi") is True,
        "apiRejectsExpiredToken": expiry.get("expiredTokenStatus") == 401,
        "reLoginAfterExpiry": logged_in(again) and again.get("expiresAtAdvanced") is True,
    }


def _quiet_hooks() -> None:
    """Errors that escape everything else print a fixed name only; warnings and log records print nothing."""
    def report(exc: BaseException | None) -> None:
        try:
            name = error_name(exc) if exc is not None else "internal-error"
        except Exception:  # noqa: BLE001
            name = "internal-error"
        print(f"ERROR: {name}", file=sys.stderr, flush=True)
    sys.excepthook = lambda _t, exc, _tb: report(exc)
    threading.excepthook = lambda a: report(a.exc_value)
    sys.unraisablehook = lambda u: report(u.exc_value)
    warnings.showwarning = lambda *_args, **_kwargs: None
    # asyncio logs exceptions nobody retrieved, message included, and logging prints them to stderr by default.
    logging.disable(sys.maxsize)
    logging.raiseExceptions = False


class _InvalidArgumentsError(Exception):
    pass


class _QuietArgumentParser(argparse.ArgumentParser):
    """Never echo raw CLI arguments or messages to stdout/stderr on parse errors."""

    def error(self, _message: str):
        raise _InvalidArgumentsError()

    def print_usage(self, file=None) -> None:
        pass


def _valid_portal_origin(portal: str, allow_http_loopback: bool) -> bool:
    parts = urlsplit(portal)
    if parts.username is not None or parts.password is not None:
        return False
    try:
        port = parts.port
    except ValueError:
        return False
    if port == 0 or not parts.hostname:
        return False
    loopback_http = parts.scheme == "http" and parts.hostname in ("127.0.0.1", "localhost")
    if parts.scheme != "https" and not (loopback_http and allow_http_loopback):
        return False
    return parts.path in ("", "/") and not parts.query and not parts.fragment


def main(argv: list[str] | None = None) -> int:
    _quiet_hooks()
    parser = _QuietArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--portal", required=True, help="portal origin the browser opens")
    parser.add_argument("--receipt", required=True, type=Path, help="receipt of the installed render")
    parser.add_argument("--output", required=True, type=Path)
    parser.add_argument("--ca-file", type=Path, help="CA bundle for this process's HTTPS calls to the portal API")
    parser.add_argument("--login-timeout", type=int, default=600, help="seconds to wait for the operator at the IdP")
    parser.add_argument("--logout-timeout", type=int, default=300,
                        help="seconds to wait for the IdP logout (and its confirmation) to return to the portal")
    parser.add_argument("--expiry-grace", type=int, default=20)
    parser.add_argument("--headless", action="store_true", help="mock runs only; an operator needs the window")
    parser.add_argument("--allow-http-loopback-portal", action="store_true", help="mock runs only")
    parser.add_argument("--chromium-arg", action="append", default=[], help="mock runs only (name mapping, pinning)")
    try:
        args = parser.parse_args(argv)
    except _InvalidArgumentsError:
        print(json.dumps({"status": "FAIL", "error": {"name": "invalid-arguments", "stage": "start"}}), flush=True)
        return 2

    refused = debug_refusal(os.environ)
    if refused:
        print(f"REFUSED: debug logging variable {refused} is set; Playwright would print protocol traffic.", flush=True)
        return 2
    if not _valid_portal_origin(args.portal, args.allow_http_loopback_portal):
        print("REFUSED: --portal must be an https origin (http only on loopback with --allow-http-loopback-portal).",
              flush=True)
        return 2

    secrets = SecretIndex()
    state = {"stage": "start"}
    started = dt.datetime.now(dt.timezone.utc)
    receipt_issuer = None
    try:
        state["stage"] = "receipt"
        receipt = read_receipt(args.receipt)
        receipt_issuer = receipt["issuer"]
        result = run(args, receipt, secrets, state, lambda line: print(line, flush=True))
        result["error"] = None
    except BaseException as exc:  # noqa: BLE001 - reported by fixed name only, never by message or traceback
        result = {"steps": {}, "error": {"name": error_name(exc), "stage": state["stage"]}}
    try:
        state["stage"] = "output"
        result["checks"] = verdict(result)
        result["status"] = "PASS" if result["error"] is None and all(result["checks"].values()) else "FAIL"
        result["boundary"] = {
            "credentialExported": False,
            "argvHasNoCredential": not any(secrets.found_in(a) for a in sys.argv),
            "environmentHasNoCredential": not any(secrets.found_in(v) for v in os.environ.values()),
            "childEnvAllowlisted": True,
            "recordedFields": RECORDED_FIELDS,
        }
        result.update(portal=args.portal, receiptIssuer=receipt_issuer,
                      startedAtUtc=started.isoformat(timespec="seconds"),
                      finishedAtUtc=dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds"))
        if not only_allowlisted_result(result):
            result = {"steps": {}, "checks": {}, "status": "FAIL",
                      "error": {"name": "output-not-allowlisted", "stage": "output"}}
        text = json.dumps(result, indent=2, ensure_ascii=False)
        if secrets.found_in(text):
            result = {"steps": {}, "checks": {}, "status": "FAIL",
                      "error": {"name": "output-not-allowlisted", "stage": "output"}}
            text = json.dumps(result, indent=2, ensure_ascii=False)
        secrets.clear()
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(text + "\n", encoding="utf-8")
    except BaseException as exc:  # noqa: BLE001
        print(json.dumps({"status": "FAIL", "error": {"name": error_name(exc), "stage": "output"}}), flush=True)
        return 1
    print(json.dumps({"status": result["status"], "checks": result["checks"], "error": result["error"]},
                     indent=2, ensure_ascii=False))
    return 0 if result["status"] == "PASS" else 1


if __name__ == "__main__":
    raise SystemExit(main())
