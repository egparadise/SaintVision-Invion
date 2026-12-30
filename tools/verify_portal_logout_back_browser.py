"""Check the acceptance tool's back-button check in real Chromium, against a synthetic portal and IdP.

Both servers are loopback only and no token exists. In every case the browser opens the portal,
clicks logout, gets back to the portal (through the IdP's confirmation button where there is one),
and then ``check_back_button`` of ``tools/verify_portal_login_acceptance.py`` decides:

* ``confirmed``: the IdP asked for confirmation, the old portal page shows the login screen; must pass;
* ``direct``: the IdP redirected without asking; must pass;
* ``session-restored``: the old portal page shows the logged-in screen again; must fail;
* ``stuck-on-confirmation``: going back ends on the IdP's confirmation page; must fail;
* ``exception``: the old portal page cannot be loaded, the navigation raises; must fail;
* ``restored-behind-redirect``: the IdP page now redirects to the portal's login screen, but the old
  portal page behind it shows the logged-in screen; must fail.

Usage:
    python tools/verify_portal_logout_back_browser.py --output <report.json>

Exit codes: 0 every case ended as expected, 1 otherwise.
"""
from __future__ import annotations

import argparse
import http.server
import json
import os
from pathlib import Path
import sys
import threading

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from tools import verify_portal_login_acceptance as acceptance  # noqa: E402

EXPECTED = {"confirmed": True, "direct": True, "session-restored": False, "stuck-on-confirmation": False,
            "exception": False, "restored-behind-redirect": False}
CONFIRM_BUTTON = "Confirm logout"


class Site:
    """One case: a portal on 127.0.0.1 and an IdP on localhost, which are different origins."""

    def __init__(self, case: str):
        self.case = case
        self.old_page_loads = 0
        self.idp_page_loads = 0
        self.servers = [self._serve(self._portal), self._serve(self._idp)]
        self.portal = f"http://127.0.0.1:{self.servers[0].server_port}"
        self.issuer = f"http://localhost:{self.servers[1].server_port}"

    @staticmethod
    def _serve(answer) -> http.server.ThreadingHTTPServer:
        class Handler(http.server.BaseHTTPRequestHandler):
            def handle_request(self) -> None:
                reply = answer(self.path)
                if reply is None:  # drop the connection: the browser reports a failed navigation
                    self.close_connection = True
                    return
                status, location, body = reply
                self.send_response(status)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Cache-Control", "no-store")
                self.send_header("Content-Length", str(len(body.encode())))
                if location:
                    self.send_header("Location", location)
                self.end_headers()
                self.wfile.write(body.encode())

            do_GET = do_POST = handle_request

            def log_message(self, *_args) -> None:
                pass

        server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        return server

    def _portal(self, path: str):
        login = f"<button>{acceptance.LOGIN_BUTTON}</button>"
        if path != "/studio":
            return 200, None, login
        self.old_page_loads += 1
        if self.old_page_loads == 1 or self.case in ("session-restored", "restored-behind-redirect"):
            return 200, None, (f"<button onclick=\"location.assign('{self.issuer}/logout')\">"
                               f"{acceptance.LOGOUT_BUTTON}</button>")
        if self.case == "stuck-on-confirmation":
            return 302, self.issuer + "/logout", ""
        if self.case == "exception":
            return None
        return 200, None, login

    def _idp(self, path: str):
        if path != "/logout" or self.case == "direct":
            return 302, self.portal + "/", ""
        self.idp_page_loads += 1
        if self.case == "restored-behind-redirect" and self.idp_page_loads > 1:
            return 302, self.portal + "/", ""
        return 200, None, f"<form method=post action=/confirmed><button>{CONFIRM_BUTTON}</button></form>"

    def close(self) -> None:
        for server in self.servers:
            server.shutdown()
            server.server_close()


def run_case(browser, case: str) -> dict:
    site = Site(case)
    context = browser.new_context()
    try:
        page = context.new_page()
        logout_button = page.get_by_role("button", name=acceptance.LOGOUT_BUTTON)
        login_button = page.get_by_role("button", name=acceptance.LOGIN_BUTTON)
        page.goto(site.portal + "/studio")
        cdp = context.new_cdp_session(page)
        before_logout = acceptance.history_index(cdp)
        logout_button.click()
        if case != "direct":
            page.get_by_role("button", name=CONFIRM_BUTTON).click()
        page.wait_for_url(site.portal + "/")
        steps = acceptance.history_index(cdp) - before_logout
        verdict = acceptance.check_back_button(page, cdp, site.portal, site.issuer, before_logout,
                                               logout_button, login_button)
        ended = ("portal" if acceptance.same_origin(page.url, site.portal)
                 else "idp" if acceptance.same_origin(page.url, site.issuer) else "neither")
        return {"case": case, "expected": EXPECTED[case], "backButtonShowsNoSession": verdict,
                "asExpected": verdict is EXPECTED[case], "pagesBetween": steps - 1, "endedOn": ended,
                "oldPageLoads": site.old_page_loads}
    finally:
        context.close()
        site.close()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args(argv)
    from playwright.sync_api import sync_playwright  # noqa: PLC0415
    from tools.verify_portal_acceptance_secrecy import provenance  # noqa: PLC0415

    child_env = acceptance.build_child_env(os.environ)
    with acceptance._isolated_driver_runtime(child_env), sync_playwright() as pw:
        browser = pw.chromium.launch(headless=True, env=child_env)
        try:
            cases = [run_case(browser, case) for case in EXPECTED]
        finally:
            browser.close()
    status = "PASS" if all(c["asExpected"] for c in cases) else "FAIL"
    report = {"status": status, "cases": cases, "syntheticPagesOnly": True, **provenance()}
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(report, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    print(json.dumps({"status": status, "cases": cases}, indent=2, ensure_ascii=False))
    return 0 if status == "PASS" else 1


if __name__ == "__main__":
    raise SystemExit(main())
