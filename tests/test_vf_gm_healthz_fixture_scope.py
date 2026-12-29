"""Unit and real-Chromium loopback guards for the VF-GM-01 through VF-GM-05 gateway-healthz fixture."""

from __future__ import annotations

import http.server
import json
import threading
from types import SimpleNamespace

import pytest

from tools import (
    verify_vf_gm_01_desktop_shell_browser as vf01,
    verify_vf_gm_02_resource_explorer_browser as vf02,
    verify_vf_gm_03_file_explorer_browser as vf03,
    verify_vf_gm_04_model_studio_browser as vf04,
    verify_vf_gm_05_terminal_session_browser as vf05,
    vf_gm_gateway_healthz,
)


class _FakePage:
    def __init__(self) -> None:
        self.routes: list[tuple[object, object]] = []

    def route(self, matcher: object, handler: object) -> None:
        self.routes.append((matcher, handler))


class _FakeRoute:
    def __init__(self, *, url: str, method: str) -> None:
        self.request = SimpleNamespace(url=url, method=method)
        self.fulfilled: dict | None = None
        self.aborted_reason: str | None = None
        self.continued = False

    def fulfill(self, **kwargs) -> None:
        self.fulfilled = kwargs

    def abort(self, error_code: str = "failed") -> None:
        self.aborted_reason = error_code

    def continue_(self) -> None:
        self.continued = True


def _start_successful_loopback_responder(label: str) -> tuple[http.server.ThreadingHTTPServer, str, list[tuple[str, str]]]:
    hits: list[tuple[str, str]] = []

    class _Handler(http.server.BaseHTTPRequestHandler):
        def _respond(self, method: str) -> None:
            hits.append((method, self.path))
            if self.path == "/":
                body = b"<!doctype html><html><body>ok</body></html>"
                self.send_response(200)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
                return
            payload = json.dumps({"origin": label, "method": method, "path": self.path}).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Access-Control-Allow-Origin", "*")
            self.send_header("Access-Control-Allow-Methods", "GET, POST, PUT, DELETE, OPTIONS")
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)

        def do_GET(self) -> None:  # noqa: N802
            self._respond("GET")

        def do_POST(self) -> None:  # noqa: N802
            self._respond("POST")

        def do_OPTIONS(self) -> None:  # noqa: N802
            self._respond("OPTIONS")

        def log_message(self, _format: str, *_args: object) -> None:
            return

    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
    port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    return server, f"http://127.0.0.1:{port}", hits


@pytest.mark.parametrize(
    "module",
    [vf01, vf02, vf03, vf04, vf05],
    ids=["vf-gm-01", "vf-gm-02", "vf-gm-03", "vf-gm-04", "vf-gm-05"],
)
def test_gateway_healthz_fixture_rejects_and_redacts_mismatches_without_leaking_secrets(module):
    assert_no_violations = getattr(module, "_assert_no_unexpected_gateway_healthz_requests", vf_gm_gateway_healthz._assert_no_unexpected_gateway_healthz_requests)
    base_url = "http://127.0.0.1:41234"
    page = _FakePage()
    violations: list[dict] = []
    module._install_local_gateway_healthz_route(page, base_url, violations)

    assert len(page.routes) == 1
    matcher, handler = page.routes[0]
    assert callable(matcher)

    # Matcher captures health paths across origins/queries/subpaths and leaves unrelated paths alone.
    assert matcher("http://127.0.0.1:41234/gateway-healthz") is True
    assert matcher("http://127.0.0.1:41234/gateway-healthz?token=SECRET") is True
    assert matcher("http://127.0.0.1:41234/gateway-healthz/extra") is True
    assert matcher("https://other.invalid/gateway-healthz") is True
    assert matcher("http://127.0.0.1:41234/v1/nodes") is False
    assert matcher("http://127.0.0.1:41234/index.html") is False

    # 1. Exact local GET /gateway-healthz fulfills with 200 JSON and records 0 violations.
    ok_route = _FakeRoute(url="http://127.0.0.1:41234/gateway-healthz", method="GET")
    handler(ok_route)
    assert ok_route.continued is False
    assert ok_route.aborted_reason is None
    assert ok_route.fulfilled is not None
    assert ok_route.fulfilled["status"] == 200
    assert ok_route.fulfilled["content_type"] == "application/json"
    assert ok_route.fulfilled["headers"] == {"Cache-Control": "no-store"}
    assert json.loads(ok_route.fulfilled["body"]) == {"status": "ok"}
    assert violations == []
    assert_no_violations(violations)

    # 2. Method, empty-query delimiter, nonempty query, origin, subpath, and credential mismatches
    #    are aborted and recorded with fixed pathCategory (no raw path suffix, query, or credentials).
    secret_url = "http://admin_user:TOP_SECRET_PW_999@127.0.0.1:41234/gateway-healthz/SENSITIVE_PATH_777?api_key=TOP_SECRET_QUERY_999"
    bad_cases = [
        ("POST", "http://127.0.0.1:41234/gateway-healthz", {"method"}, "exact", False),
        ("GET", "http://127.0.0.1:41234/gateway-healthz?", {"query"}, "exact", True),
        ("GET", "http://127.0.0.1:41234/gateway-healthz?probe=QUERY_SECRET_111", {"query"}, "exact", True),
        ("GET", "http://127.0.0.1:41235/gateway-healthz", {"origin"}, "exact", False),
        ("GET", "https://portal.example.invalid/gateway-healthz", {"origin"}, "exact", False),
        ("GET", "http://127.0.0.1:41234/gateway-healthz/SENSITIVE_SUFFIX_111", {"path"}, "subpath", False),
        ("PUT", secret_url, {"method", "origin", "path", "query"}, "subpath", True),
    ]
    for method, url, expected_reasons, expected_cat, expected_has_query in bad_cases:
        before = len(violations)
        bad_route = _FakeRoute(url=url, method=method)
        handler(bad_route)
        assert bad_route.fulfilled is None
        assert bad_route.continued is False
        assert bad_route.aborted_reason == "blockedbyclient"
        assert len(violations) == before + 1
        rec = violations[-1]
        assert set(rec["reasons"]) == expected_reasons
        assert rec["pathCategory"] == expected_cat
        assert rec["hasQuery"] is expected_has_query
        assert "path" not in rec

    # 3. Assertion fails independently and never leaks credentials, query values, or raw path suffixes.
    with pytest.raises(AssertionError) as exc:
        assert_no_violations(violations)
    serialized = json.dumps(violations) + str(exc.value)
    for forbidden in (
        "admin_user",
        "TOP_SECRET_PW_999",
        "TOP_SECRET_QUERY_999",
        "QUERY_SECRET_111",
        "SENSITIVE_PATH_777",
        "SENSITIVE_SUFFIX_111",
        "api_key",
        "probe",
    ):
        assert forbidden not in serialized


@pytest.mark.parametrize(
    "module",
    [vf01, vf02, vf03, vf04, vf05],
    ids=["vf-gm-01", "vf-gm-02", "vf-gm-03", "vf-gm-04", "vf-gm-05"],
)
def test_real_chromium_blocks_unexpected_healthz_against_successful_loopback_responders(module):
    """Prove POST, query, alternate-origin, and subpath healthz requests cannot escape to 200 responders."""
    try:
        from playwright.sync_api import sync_playwright
    except ModuleNotFoundError as exc:
        if exc.name != "playwright":
            raise
        pytest.skip("Gateway health fixture requires Playwright Chromium")

    assert_no_violations = getattr(module, "_assert_no_unexpected_gateway_healthz_requests", vf_gm_gateway_healthz._assert_no_unexpected_gateway_healthz_requests)
    primary_srv, primary_url, primary_hits = _start_successful_loopback_responder("primary-origin")
    alt_srv, alt_url, alt_hits = _start_successful_loopback_responder("alternate-origin")
    try:
        with sync_playwright() as p:
            browser = module._launch_browser(p)
            try:
                context = browser.new_context()
                page = context.new_page()
                page_errors: list[str] = []
                console_errors: list[str] = []
                violations: list[dict] = []
                page.on("pageerror", lambda err: page_errors.append(str(err)))
                page.on(
                    "console",
                    lambda msg: console_errors.append(msg.text) if msg.type == "error" else None,
                )
                module._install_local_gateway_healthz_route(page, primary_url, violations)
                page.goto(f"{primary_url}/", wait_until="domcontentloaded")

                # 1. Exact local GET /gateway-healthz is fulfilled locally (0 origin hits, 0 violations).
                ok_res = page.evaluate(
                    "async () => { const r = await fetch('/gateway-healthz'); return { status: r.status, body: await r.json() }; }"
                )
                assert ok_res == {"status": 200, "body": {"status": "ok"}}
                assert violations == []

                # 2. Unrelated route reaches the loopback responder normally.
                unrelated = page.evaluate(
                    "async () => { const r = await fetch('/unrelated-ok'); return { status: r.status, body: await r.json() }; }"
                )
                assert unrelated["status"] == 200
                assert unrelated["body"]["origin"] == "primary-origin"
                assert unrelated["body"]["path"] == "/unrelated-ok"
                assert violations == []

                # 3. Mismatches (POST, empty '?' query delimiter, nonempty query, alternate-origin,
                #    and sensitive subpath+query) are caught silently by the page (zero page_errors) yet
                #    MUST be blocked (0 responder hits) and fail the independent assertion without leaking markers.
                mismatch_results = page.evaluate(
                    """async (altUrl) => {
                        const probe = async (url, init) => {
                            try {
                                const r = await fetch(url, init);
                                return { escaped: true, status: r.status };
                            } catch (e) {
                                return { escaped: false, error: String(e) };
                            }
                        };
                        return {
                            postMethod: await probe('/gateway-healthz', { method: 'POST' }),
                            emptyQueryDelimiter: await probe('/gateway-healthz?'),
                            queryParam: await probe('/gateway-healthz?secret=QUERY_MARKER_CHROME_888'),
                            altOrigin: await probe(`${altUrl}/gateway-healthz`),
                            subPathWithQuery: await probe('/gateway-healthz/PATH_MARKER_CHROME_888?k=COMBINED_QUERY_888'),
                        };
                    }""",
                    alt_url,
                )
                for label, outcome in mismatch_results.items():
                    assert outcome["escaped"] is False, f"{label} escaped to responder: {outcome}"

                # Zero healthz hits reached EITHER successful 200 loopback responder!
                assert not any("gateway-healthz" in path for _, path in primary_hits), primary_hits
                assert alt_hits == [], alt_hits
                assert page_errors == []

                # Every mismatch was recorded with fixed pathCategory (no raw suffix/query markers)
                # and fails the verifier independently of console/page errors!
                assert len(violations) == 5, violations
                assert [v["reasons"] for v in violations] == [
                    ["method"],
                    ["query"],
                    ["query"],
                    ["origin"],
                    ["path", "query"],
                ]
                assert [v["pathCategory"] for v in violations] == [
                    "exact",
                    "exact",
                    "exact",
                    "exact",
                    "subpath",
                ]
                assert all("path" not in v for v in violations)
                assert violations[1]["hasQuery"] is True
                with pytest.raises(AssertionError) as exc:
                    assert_no_violations(violations)
                diag = json.dumps(violations) + str(exc.value)
                for marker in ("PATH_MARKER_CHROME_888", "QUERY_MARKER_CHROME_888", "COMBINED_QUERY_888"):
                    assert marker not in diag
                context.close()
            finally:
                browser.close()
    finally:
        primary_srv.shutdown()
        primary_srv.server_close()
        alt_srv.shutdown()
        alt_srv.server_close()
