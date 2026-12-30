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
that came from outside (exception messages, URLs, response bodies, page text)
is ever printed or written, so a truncated, encoded or partial token cannot be
either. Before writing, the result is checked against that rule and replaced by
a fixed error if anything else slipped in. The tool refuses to run when a debug
logging variable is set (``DEBUG`` with any value including ``*``,
``NODE_DEBUG``, ``DEBUG_FILE``, ``PWDEBUG``): Playwright's debug log prints
protocol traffic.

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
import datetime as dt
import json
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

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
from tools import render_portal_idp_config as renderer  # noqa: E402

EXPIRED_TEXT = "[AUTH-0050] 인증 세션이 만료되었습니다. 다시 로그인하세요."
LOGIN_BUTTON = "조직 계정으로 로그인"
LOGOUT_BUTTON = "로그아웃"
MARKER = "__svAcceptanceOldDocument"

# Debug switches that make Playwright or Node print protocol traffic. Any value of DEBUG counts
# (``*``, ``PW:*``, ``pw:api``, lists): the debug library matches namespaces with wildcards.
DEBUG_VARIABLES_ANY_VALUE = ("DEBUG", "NODE_DEBUG", "DEBUG_FILE")
DEBUG_VARIABLES_PRESENT = ("PWDEBUG",)

STAGES = ("start", "receipt", "browser", "login", "logout", "relogin", "expiry", "relogin-after-expiry",
          "output")
ERROR_NAMES = ("interrupted", "timeout", "tls-error", "network-error", "io-error", "invalid-data",
               "browser-error", "internal-error", "output-not-allowlisted")
RECORDED_FIELDS = "HTTP statuses, iss/kid comparisons, lifetimes, timings, fixed step and error names only"
FIXED_STRINGS = frozenset(STAGES + ERROR_NAMES + ("PASS", "FAIL", RECORDED_FIELDS))
FREE_TEXT_KEYS = frozenset({"portal", "receiptIssuer", "startedAtUtc", "finishedAtUtc"})
HTTPS_ORIGIN_PATH = re.compile(r"https://[A-Za-z0-9.-]+(:[0-9]{1,5})?(/[A-Za-z0-9._~/-]*)?")

# ---------------------------------------------------------------------------------------------
# Secret matching, shared with tools/verify_portal_acceptance_secrecy.py

WINDOW = 16
_STD_B64 = str.maketrans("-_", "+/")
_RUN_CHARS = rb"[A-Za-z0-9_\-+/.%=]"
_RUN_TEXT = re.compile(_RUN_CHARS + b"{%d,}" % WINDOW)
_RUN_UTF16LE = re.compile(b"(?:" + _RUN_CHARS + b"\x00){%d,}" % WINDOW)
_RUN_UTF16BE = re.compile(b"(?:\x00" + _RUN_CHARS + b"){%d,}" % WINDOW)


class SecretIndex:
    """Every 16-character window of every secret, in its plain, standard-base64 and percent-encoded forms.

    A copy is found when any 16 consecutive characters of it appear, so truncated tokens, single JWT
    segments, tokens with an altered signature and URL-encoded values are found too. Text is searched
    as ASCII/UTF-8 and as UTF-16 (both byte orders). Shorter fragments and other encodings (hex,
    base64 of the token) are not.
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
            for form in {value, std, quote(value, safe=""), quote(std, safe="")}:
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
    """Exact origin comparison (scheme, host, effective port); prefixes such as ``portal.example.evil`` fail."""
    def key(value: str):
        parts = urlsplit(value)
        scheme = parts.scheme.lower()
        try:
            port = parts.port or {"https": 443, "http": 80}.get(scheme)
        except ValueError:
            return None
        return scheme, (parts.hostname or "").lower(), port
    a, b = key(url), key(origin)
    return a is not None and b is not None and a[1] != "" and a == b


def debug_refusal(environ) -> str | None:
    """Name of the debug variable that makes the run unsafe, or None."""
    for name, value in environ.items():
        upper = name.upper()
        if upper in DEBUG_VARIABLES_PRESENT:
            return upper
        if upper in DEBUG_VARIABLES_ANY_VALUE and value.strip():
            return upper
    return None


def error_name(exc: BaseException) -> str:
    """A fixed name for an exception; its message is never used."""
    if isinstance(exc, KeyboardInterrupt):
        return "interrupted"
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


def only_own_values(value, key: str | None = None) -> bool:
    """True when every string in ``value`` is one this tool made (fixed names) or an allowed own field."""
    if isinstance(value, dict):
        return all(isinstance(k, str) and only_own_values(v, k) for k, v in value.items())
    if isinstance(value, list):
        return all(only_own_values(v, key) for v in value)
    if isinstance(value, str):
        return value in FIXED_STRINGS or key in FREE_TEXT_KEYS
    return value is None or isinstance(value, (bool, int, float))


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


def read_receipt(path: Path) -> dict:
    """Issuer and kids from the receipt, client id from the ``auth-config.js`` rendered next to it."""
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
    from playwright.sync_api import sync_playwright

    state["stage"] = "browser"
    with sync_playwright() as pw:
        browser = pw.chromium.launch(headless=args.headless, args=list(args.chromium_arg))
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

            def on_response(r) -> None:
                if main_document(r, auth_url):
                    idp_pages.append(r.status)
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
            say("[login] 확인 완료. 로그아웃을 확인합니다.")

            # 2) logout through the header button, then the back button (checklist 1.5-1.6)
            state["stage"] = "logout"
            logout: dict = {}
            steps["logout"] = logout
            page.evaluate(f"() => {{ window.{MARKER} = true; }}")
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
            if not logout["backAtPortalLogin"]:
                return result
            try:
                page.go_back(wait_until="load", timeout=30000)
                page.wait_for_timeout(2000)
                logout["backButtonShowsNoSession"] = logout_button.count() == 0
            except Exception:  # noqa: BLE001 - a navigation that cannot complete shows no session either
                logout["backButtonShowsNoSession"] = logout_button.count() == 0
            if not same_origin(page.url, portal) or login_button.count() == 0:
                page.goto(portal + "/login")

            # 3) login again; the operator does the step-up check by hand afterwards (checklist 2)
            token = login("relogin")
            if token is None:
                return result
            session = check_session("relogin", token)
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
            if not expiry["expiredScreen"]:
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
    """Errors that escape everything else print a fixed name only, never their message or traceback."""
    def report(exc: BaseException | None) -> None:
        try:
            name = error_name(exc) if exc is not None else "internal-error"
        except Exception:  # noqa: BLE001
            name = "internal-error"
        print(f"ERROR: {name}", file=sys.stderr, flush=True)
    sys.excepthook = lambda _t, exc, _tb: report(exc)
    threading.excepthook = lambda a: report(a.exc_value)
    sys.unraisablehook = lambda u: report(u.exc_value)


def main(argv: list[str] | None = None) -> int:
    _quiet_hooks()
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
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
    args = parser.parse_args(argv)

    refused = debug_refusal(os.environ)
    if refused:
        print(f"REFUSED: debug logging variable {refused} is set; Playwright would print protocol traffic.", flush=True)
        return 2
    parts = urlsplit(args.portal)
    loopback_http = parts.scheme == "http" and parts.hostname in ("127.0.0.1", "localhost")
    if (parts.scheme != "https" and not (loopback_http and args.allow_http_loopback_portal)) \
            or parts.path not in ("", "/") or parts.query or parts.fragment:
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
            "recordedFields": RECORDED_FIELDS,
        }
        result.update(portal=args.portal, receiptIssuer=receipt_issuer,
                      startedAtUtc=started.isoformat(timespec="seconds"),
                      finishedAtUtc=dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds"))
        if not only_own_values(result):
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
