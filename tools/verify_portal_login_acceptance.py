"""Test-account acceptance of a deployed portal login, without exporting the credential.

The operator signs in with an approved test account in the browser window this
tool opens. The tool then checks, in order:

1. login: the token response, the logged-in screen, the access token's ``iss``
   against the receipt issuer and its ``kid`` against the receipt keys, its
   lifetime, ``GET /v1/session`` with the token (200) and with a token whose
   signature was altered (401);
2. expiry: after ``/v1/session.expiresAt`` the portal shows the AUTH-0050
   screen and the expired token gets 401;
3. re-login from that screen and a new session;
4. logout: end-session with ``client_id`` and ``post_logout_redirect_uri``,
   back at the portal login screen, and whether the IdP asks for credentials
   again (recorded, not judged).

Where the credential lives: the authorization code and tokens stay inside the
browser and this Python process (they pass through Playwright's in-memory pipe
to read the token response). They are never put on a command line, in an
environment variable, the clipboard, a file, a HAR or trace, or in any output.
API checks are made from this process with ``urllib``. Output and the receipt
hold only HTTP statuses, comparison results, lifetimes and timings; every
message is scrubbed of the tokens seen, of anything shaped like a JWT and of
``code``/``state`` query values before it is printed or written. The tool
refuses to run with Playwright debug logging (``DEBUG=pw:*``, ``PWDEBUG``),
which would print protocol traffic.

The operator types the password only into the browser. Nothing here creates
accounts or changes server settings.

Usage:
    python tools/verify_portal_login_acceptance.py --portal https://portal.example \\
        --receipt <render folder>/portal-idp-config.receipt.json --output acceptance.json \\
        [--ca-file <CA for the portal API calls>] [--login-timeout 600]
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
import time
import urllib.error
import urllib.request
from urllib.parse import parse_qs, urlsplit

EXPIRED_TEXT = "[AUTH-0050] 인증 세션이 만료되었습니다. 다시 로그인하세요."
LOGIN_BUTTON = "조직 계정으로 로그인"
LOGOUT_BUTTON = "로그아웃"
JWT_SHAPE = re.compile(r"eyJ[A-Za-z0-9_-]{4,}\.[A-Za-z0-9_-]{4,}\.[A-Za-z0-9_-]*")
QUERY_SECRET = re.compile(r"((?:[?&#]|%3F|%26)(?:code|state|session_state|id_token_hint)=)[^&#\s\"']+", re.I)


class Secrets:
    """Credentials seen during the run; held in memory only."""

    def __init__(self) -> None:
        self._values: set[str] = set()

    def add(self, *values: object) -> None:
        self._values.update(v for v in values if isinstance(v, str) and len(v) >= 8)

    def scrub(self, text: str) -> str:
        for value in sorted(self._values, key=len, reverse=True):
            text = text.replace(value, "<redacted>")
        text = JWT_SHAPE.sub("<redacted-jwt>", text)
        return QUERY_SECRET.sub(r"\1<redacted>", text)

    def found_in(self, text: str) -> bool:
        return any(v in text for v in self._values) or bool(JWT_SHAPE.search(text))

    def clear(self) -> None:
        self._values.clear()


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
            return {"status": exc.code}


def _public(step: dict) -> dict:
    return {k: v for k, v in step.items() if not k.startswith("_")}


def run(args: argparse.Namespace, secrets: Secrets, say) -> dict:
    receipt = json.loads(args.receipt.read_text(encoding="utf-8"))
    issuer, kids = receipt["issuer"], receipt["jwksKids"]
    portal = args.portal.rstrip("/")
    token_url = issuer + "/protocol/openid-connect/token"
    logout_url = issuer + "/protocol/openid-connect/logout"
    api = Api(portal, args.ca_file)
    timeout_ms = args.login_timeout * 1000
    result: dict = {"steps": {}}
    steps = result["steps"]
    from playwright.sync_api import sync_playwright

    with sync_playwright() as pw:
        browser = pw.chromium.launch(headless=args.headless, args=list(args.chromium_arg))
        try:
            context = browser.new_context()  # no HAR, trace, video or persistent profile
            page = context.new_page()
            login_button = page.get_by_role("button", name=LOGIN_BUTTON)
            logout_button = page.get_by_role("button", name=LOGOUT_BUTTON)

            def is_token_response(r) -> bool:
                return r.request.method == "POST" and r.url.split("?")[0] == token_url

            def login(step: str) -> str | None:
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
                steps[step] = record
                return token

            # 1) login, token facts, API with the token and with an altered signature
            page.goto(portal + "/login")
            token = login("login")
            if token is None:
                return result
            steps["login"].update(token_facts(token, issuer, kids))
            session = api.session(token)
            steps["login"]["api"] = _public(session)
            steps["login"]["alteredSignatureStatus"] = api.session(token.rsplit(".", 1)[0] + ".AAAA")["status"]
            say("[login] 확인 완료. 세션 만료를 기다립니다.")

            # 2) expiry screen and the expired token
            expires_at = session.get("_expiresAt")
            expiry: dict = {}
            if isinstance(expires_at, int):
                wait = max(0, expires_at - time.time())
                say(f"[expiry] 약 {int(wait)}초 대기합니다. 창을 닫지 마세요.")
                try:
                    page.get_by_text(EXPIRED_TEXT).wait_for(timeout=int((wait + args.expiry_grace) * 1000))
                    expiry["expiredScreen"] = True
                except Exception:  # noqa: BLE001
                    expiry["expiredScreen"] = False
                expiry["shownAfterExpiresAtSeconds"] = round(time.time() - expires_at, 1)
                expiry["loggedOutUi"] = logout_button.count() == 0
                expiry["expiredTokenStatus"] = api.session(token)["status"]
            steps["expiry"] = expiry

            # 3) log in again from the expiry screen
            old_token, token = token, None
            if expiry.get("expiredScreen"):
                token = login("relogin")
                if token is not None:
                    again = api.session(token)
                    steps["relogin"].update(token_facts(token, issuer, kids))
                    steps["relogin"]["api"] = _public(again)
                    steps["relogin"]["expiresAtAdvanced"] = (isinstance(again.get("_expiresAt"), int)
                                                             and again["_expiresAt"] > expires_at)

            # 4) logout through the header button
            logout: dict = {}
            if token is not None and steps["relogin"].get("loggedInUi"):
                with page.expect_request(lambda r: r.url.split("?")[0] == logout_url, timeout=30000) as info:
                    logout_button.click()
                query = parse_qs(urlsplit(info.value.url).query)
                logout["clientIdSent"] = query.get("client_id") == ["sv-portal"]
                logout["postLogoutRedirectIsPortal"] = query.get("post_logout_redirect_uri") == [portal]
                say("[logout] IdP가 로그아웃 확인을 물으면 확인을 누르세요.")
                try:
                    login_button.wait_for(timeout=timeout_ms)
                    logout["backAtPortalLogin"] = page.url.startswith(portal)
                except Exception:  # noqa: BLE001
                    logout["backAtPortalLogin"] = False
                logout["tokenStatusAfterLogout"] = api.session(token)["status"]  # recorded only
                if logout["backAtPortalLogin"]:
                    login_button.click()
                    try:
                        page.wait_for_url(lambda u: not u.startswith(portal) or "/studio" in u, timeout=30000)
                        page.wait_for_load_state("load")
                        logout["idpAskedForCredentials"] = (not page.url.startswith(portal)
                                                            and page.locator("input[type=password]").count() > 0)
                    except Exception:  # noqa: BLE001
                        logout["idpAskedForCredentials"] = None
            steps["logout"] = logout
            del token, old_token
        finally:
            browser.close()
    return result


def verdict(result: dict) -> dict:
    s = result["steps"]
    login, expiry, relogin, logout = (s.get(k, {}) for k in ("login", "expiry", "relogin", "logout"))
    return {
        "login": login.get("tokenStatus") == 200 and login.get("loggedInUi") is True,
        "tokenMatchesReceipt": login.get("issMatchesReceipt") is True and login.get("kidInReceipt") is True,
        "apiAcceptsToken": login.get("api", {}).get("status") == 200,
        "apiRejectsAlteredToken": login.get("alteredSignatureStatus") == 401,
        "expiryShowsLoginAgain": expiry.get("expiredScreen") is True and expiry.get("loggedOutUi") is True,
        "apiRejectsExpiredToken": expiry.get("expiredTokenStatus") == 401,
        "reLogin": relogin.get("tokenStatus") == 200 and relogin.get("loggedInUi") is True
        and relogin.get("api", {}).get("status") == 200 and relogin.get("expiresAtAdvanced") is True
        and relogin.get("issMatchesReceipt") is True and relogin.get("kidInReceipt") is True,
        "logout": logout.get("clientIdSent") is True and logout.get("postLogoutRedirectIsPortal") is True
        and logout.get("backAtPortalLogin") is True,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--portal", required=True, help="portal origin the browser opens")
    parser.add_argument("--receipt", required=True, type=Path, help="receipt of the installed render")
    parser.add_argument("--output", required=True, type=Path)
    parser.add_argument("--ca-file", type=Path, help="CA bundle for this process's HTTPS calls to the portal API")
    parser.add_argument("--login-timeout", type=int, default=600, help="seconds to wait for the operator at the IdP")
    parser.add_argument("--expiry-grace", type=int, default=20)
    parser.add_argument("--headless", action="store_true", help="mock runs only; an operator needs the window")
    parser.add_argument("--allow-http-loopback-portal", action="store_true", help="mock runs only")
    parser.add_argument("--chromium-arg", action="append", default=[], help="mock runs only (name mapping, pinning)")
    args = parser.parse_args(argv)
    secrets = Secrets()

    def say(line: str) -> None:
        print(secrets.scrub(line), flush=True)

    if "pw" in os.environ.get("DEBUG", "") or os.environ.get("PWDEBUG"):
        say("REFUSED: Playwright debug logging is on (DEBUG=pw:* or PWDEBUG); it would print protocol traffic.")
        return 2
    parts = urlsplit(args.portal)
    loopback_http = parts.scheme == "http" and parts.hostname in ("127.0.0.1", "localhost")
    if parts.scheme != "https" and not (loopback_http and args.allow_http_loopback_portal):
        say("REFUSED: --portal must be https (http only on loopback with --allow-http-loopback-portal).")
        return 2

    started = dt.datetime.now(dt.timezone.utc)
    try:
        result = run(args, secrets, say)
        result["error"] = None
    except BaseException as exc:  # noqa: BLE001 - every failure is reported scrubbed, never as a traceback
        result = {"steps": {}, "error": secrets.scrub(f"{type(exc).__name__}: {exc}")[:600]}
    result["checks"] = verdict(result)
    result["status"] = "PASS" if result["error"] is None and all(result["checks"].values()) else "FAIL"
    result["boundary"] = {
        "credentialExported": False,
        "argvHasNoCredential": not any(secrets.found_in(a) for a in sys.argv),
        "environmentHasNoCredential": not any(secrets.found_in(v) for v in os.environ.values()),
        "recordedFields": "HTTP statuses, iss/kid comparisons, lifetimes, timings only",
    }
    result.update(portal=args.portal, receiptIssuer=json.loads(args.receipt.read_text(encoding="utf-8")).get("issuer"),
                  startedAtUtc=started.isoformat(timespec="seconds"),
                  finishedAtUtc=dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds"))
    text = secrets.scrub(json.dumps(result, indent=2, ensure_ascii=False))
    secrets.clear()
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(text + "\n", encoding="utf-8")
    print(json.dumps({"status": result["status"], "checks": result["checks"], "error": result["error"]},
                     indent=2, ensure_ascii=False))
    return 0 if result["status"] == "PASS" else 1


if __name__ == "__main__":
    raise SystemExit(main())
