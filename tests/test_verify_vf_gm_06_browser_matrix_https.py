"""Unit regressions for VF-GM-06 verifier Playwright WebKit driver, engine accounting, provenance, and fail-closed verdicts."""

from __future__ import annotations

import importlib.util
import json
import pathlib
import sys
import types
from types import SimpleNamespace

import pytest


ROOT = pathlib.Path(__file__).resolve().parent.parent
VERIFIER_PATH = ROOT / "tools" / "verify_vf_gm_06_browser_matrix_https.py"


def _unavailable_sync_playwright():
    raise AssertionError(
        "Pure verifier unit tests must stub sync_playwright or _playwright_managed_paths "
        "rather than launching a real Playwright runtime."
    )


def _load_verifier():
    """Load the verifier with a scoped playwright.sync_api stub only during exec_module.

    Backend/Core CI jobs install requirements-backend.txt / requirements-test.txt
    without optional Playwright and pin an exact skip map. Stubbing
    playwright.sync_api strictly across exec_module keeps all pure unit tests
    executable without adding any skip entry and restores sys.modules immediately
    so Playwright-dependent tests still observe the true host environment.
    """
    spec = importlib.util.spec_from_file_location("verify_vf_gm_06_browser_matrix_https", VERIFIER_PATH)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)

    sentinel = object()
    prior_playwright = sys.modules.get("playwright", sentinel)
    prior_sync_api = sys.modules.get("playwright.sync_api", sentinel)

    pw_pkg = types.ModuleType("playwright")
    pw_pkg.__path__ = []
    pw_sync_api = types.ModuleType("playwright.sync_api")
    pw_sync_api.sync_playwright = _unavailable_sync_playwright
    pw_pkg.sync_api = pw_sync_api

    sys.modules["playwright"] = pw_pkg
    sys.modules["playwright.sync_api"] = pw_sync_api
    try:
        spec.loader.exec_module(mod)
    finally:
        if prior_sync_api is sentinel:
            sys.modules.pop("playwright.sync_api", None)
        else:
            sys.modules["playwright.sync_api"] = prior_sync_api
        if prior_playwright is sentinel:
            sys.modules.pop("playwright", None)
        else:
            sys.modules["playwright"] = prior_playwright
    return mod


def _stub_passing_transport():
    return {
        "httpToHttpsRedirect": {"pass": True},
        "tlsNegotiation": {"pass": True},
        "unknownCaFailClosed": {"rejected": True},
    }


def _stub_clean_git(sha: str = "a" * 40):
    return {
        "available": True,
        "sourceRevision": sha,
        "clean": True,
        "dirtyPaths": [],
        "error": None,
    }


def test_discover_browsers_exposes_permanent_playwright_webkit_driver(tmp_path, monkeypatch):
    vm = _load_verifier()
    fake_webkit = tmp_path / "webkit-2359" / "Playwright.exe"
    fake_webkit.parent.mkdir(parents=True)
    fake_webkit.write_bytes(b"fake")

    monkeypatch.setenv("PLAYWRIGHT_BROWSERS_PATH", str(tmp_path))
    monkeypatch.setattr(vm, "_playwright_managed_paths", lambda: {"chromium": None, "firefox": None, "webkit": fake_webkit})

    discovered = vm._discover_browsers()
    assert discovered["webkit"]["driver"] == "playwright-webkit"
    assert discovered["webkit"]["engine"] == "webkit"
    assert discovered["webkit"]["coverageScope"] == "webkit-engine-only-not-safari"
    assert discovered["webkit"]["installed"] is True
    assert discovered["webkit"]["executablePath"] == str(fake_webkit)
    assert discovered["chromium"]["driver"] == "playwright-chromium"
    assert discovered["firefox"]["driver"] == "webdriver-bidi"


def test_discover_browsers_reports_missing_webkit_when_binary_absent(tmp_path, monkeypatch):
    vm = _load_verifier()
    monkeypatch.setenv("PLAYWRIGHT_BROWSERS_PATH", str(tmp_path))
    monkeypatch.setattr(vm, "_playwright_managed_paths", lambda: {"chromium": None, "firefox": None, "webkit": None})

    discovered = vm._discover_browsers()
    assert discovered["webkit"]["driver"] == "playwright-webkit"
    assert discovered["webkit"]["installed"] is False
    assert discovered["webkit"]["executablePath"] is None


def test_playwright_webkit_uses_default_tls_negative_control_then_ignore_https_errors_while_chromium_uses_spki(monkeypatch):
    vm = _load_verifier()
    calls: list[tuple[str, dict]] = []

    class _FakeNegPage:
        def goto(self, url, **kwargs):
            calls.append(("neg_page.goto", {"url": url, **kwargs}))
            raise RuntimeError("Peer certificate cannot be authenticated with given CA certificates")

    class _FakeNegCtx:
        def new_page(self):
            return _FakeNegPage()

        def close(self):
            calls.append(("neg_ctx.close", {}))

    class _FakeBrowser:
        version = "26.6-test"

        def new_context(self, **kwargs):
            calls.append(("new_context", kwargs))
            if not kwargs.get("ignore_https_errors") and len([c for c in calls if c[0] == "new_context"]) == 1 and calls[0][0] == "webkit.launch":
                return _FakeNegCtx()
            raise RuntimeError("stop-after-functional-context")

        def close(self):
            calls.append(("close", {}))

    class _FakeBrowserType:
        def __init__(self, name: str):
            self._name = name

        def launch(self, **kwargs):
            calls.append((f"{self._name}.launch", kwargs))
            return _FakeBrowser()

    class _FakeCM:
        def __enter__(self):
            return SimpleNamespace(chromium=_FakeBrowserType("chromium"), webkit=_FakeBrowserType("webkit"))

        def __exit__(self, exc_type, exc, tb):
            return False

    fake_srv = SimpleNamespace(
        origin="https://127.0.0.1:12345",
        header_profile="",
        fixtures=SimpleNamespace(reset_telemetry=lambda: None),
    )
    monkeypatch.setattr(vm, "sync_playwright", lambda: _FakeCM())

    with pytest.raises(RuntimeError, match="stop-after-functional-context"):
        vm._run_playwright_browser("webkit", "/pw/webkit", fake_srv, "SPKI_PIN", engine="webkit")

    assert calls[0] == ("webkit.launch", {"headless": True})
    assert calls[1] == ("new_context", {"viewport": {"width": 1440, "height": 900}})
    assert calls[2][0] == "neg_page.goto"
    assert calls[2][1]["url"] == "https://127.0.0.1:12345/healthz"
    assert calls[3] == ("neg_ctx.close", {})
    assert calls[4] == ("new_context", {"viewport": {"width": 1440, "height": 900}, "ignore_https_errors": True})
    assert calls[5] == ("close", {})

    calls.clear()
    with pytest.raises(RuntimeError, match="stop-after-functional-context"):
        vm._run_chromium_browser("chromium", "/pw/chrome", fake_srv, "SPKI_PIN")

    assert calls[0][0] == "chromium.launch"
    assert calls[0][1]["executable_path"] == "/pw/chrome"
    assert "--ignore-certificate-errors-spki-list=SPKI_PIN" in calls[0][1]["args"]
    assert calls[1] == ("new_context", {"viewport": {"width": 1440, "height": 900}})
    assert "ignore_https_errors" not in calls[1][1]


def test_webkit_default_tls_negative_control_rejects_and_flags_unexpected_acceptance():
    vm = _load_verifier()

    class _BrowserWithGoto:
        def __init__(self, exc: Exception | None):
            self._exc = exc
            self.closed = False

        def new_context(self, **kwargs):
            assert "ignore_https_errors" not in kwargs
            outer = self

            class _Page:
                def goto(self, url, **kw):
                    if outer._exc is not None:
                        raise outer._exc

            class _Ctx:
                def new_page(self):
                    return _Page()

                def close(self):
                    outer.closed = True

            return _Ctx()

    b_tls_err = _BrowserWithGoto(RuntimeError("SSL peer certificate or SSH remote key was not OK"))
    res_ok = vm._probe_webkit_default_tls_rejection(b_tls_err, "https://127.0.0.1:54321")
    assert res_ok["rejected"] is True
    assert res_ok["tlsErrorRecognized"] is True
    assert b_tls_err.closed is True

    b_accept = _BrowserWithGoto(None)
    res_bad = vm._probe_webkit_default_tls_rejection(b_accept, "https://127.0.0.1:54321")
    assert res_bad["rejected"] is False
    assert b_accept.closed is True

    b_non_tls = _BrowserWithGoto(RuntimeError("Connection refused"))
    res_non_tls = vm._probe_webkit_default_tls_rejection(b_non_tls, "https://127.0.0.1:54321")
    assert res_non_tls["rejected"] is False
    assert res_non_tls["tlsErrorRecognized"] is False
    assert b_non_tls.closed is True


def test_main_fails_closed_on_missing_webkit_engine_and_records_policy(tmp_path, monkeypatch):
    vm = _load_verifier()
    dist_dir = tmp_path / "dist"
    dist_dir.mkdir()
    (dist_dir / "index.html").write_text("<!doctype html><html><body></body></html>", encoding="utf-8")
    out_path = tmp_path / "receipt.json"

    monkeypatch.setattr(
        vm,
        "_discover_browsers",
        lambda: {
            "chromium": {"label": "Playwright Chromium", "engine": "blink", "driver": "playwright-chromium", "executablePath": "/fake/chrome", "installed": True},
            "webkit": {"label": "Playwright WebKit (engine only, not Safari)", "engine": "webkit", "driver": "playwright-webkit", "executablePath": None, "installed": False},
        },
    )
    monkeypatch.setattr(vm, "_check_transport_layer", lambda srv, cert_path: _stub_passing_transport())
    monkeypatch.setattr(vm, "_inspect_git_state", lambda repo_root: _stub_clean_git())
    monkeypatch.setattr(
        vm,
        "_run_playwright_browser",
        lambda key, exe, srv, spki, req, *, engine="chromium": {
            "browser": key,
            "engine": "webkit" if engine == "webkit" else "blink",
            "driver": f"playwright-{engine}",
            "version": "146.0",
            "strictPortalCspFullMatrix": {"passed": True},
        },
    )

    monkeypatch.setattr(
        sys,
        "argv",
        [str(VERIFIER_PATH), "--dist-dir", str(dist_dir), "--browsers", "chromium,webkit", "--output", str(out_path)],
    )
    rc = vm.main()
    assert rc == 1

    receipt = json.loads(out_path.read_text(encoding="utf-8"))
    assert receipt["summary"]["requestedBrowsers"] == ["chromium", "webkit"]
    assert receipt["summary"]["executedBrowserCount"] == 1
    assert receipt["summary"]["requestedUnavailableBrowsers"] == ["webkit"]
    assert receipt["summary"]["requestedCoverageComplete"] is False
    assert receipt["browserMatrix"]["webkit"]["status"] == "not_installed"
    assert receipt["provenance"]["verifierPath"] == "tools/verify_vf_gm_06_browser_matrix_https.py"
    assert len(receipt["provenance"]["verifierSha256"]) == 64
    assert "playwrightWebkit" in receipt["testCertificateHandling"]
    assert "ignore_https_errors" in receipt["testCertificateHandling"]["playwrightWebkit"]
    assert "spki" in receipt["testCertificateHandling"]["chromiumBlink"].lower()
    assert "session-wide" in receipt["testCertificateHandling"]["firefoxGecko"].lower()
    assert "not port-scoped" in receipt["testCertificateHandling"]["firefoxGecko"].lower()


def test_main_marks_installed_but_unrequested_webkit_as_not_requested(tmp_path, monkeypatch):
    vm = _load_verifier()
    dist_dir = tmp_path / "dist"
    dist_dir.mkdir()
    (dist_dir / "index.html").write_text("<!doctype html><html><body></body></html>", encoding="utf-8")
    out_path = tmp_path / "receipt.json"

    monkeypatch.setattr(
        vm,
        "_discover_browsers",
        lambda: {
            "chromium": {"label": "Playwright Chromium", "engine": "blink", "driver": "playwright-chromium", "executablePath": "/fake/chrome", "installed": True},
            "webkit": {"label": "Playwright WebKit (engine only, not Safari)", "engine": "webkit", "driver": "playwright-webkit", "executablePath": "/fake/webkit", "installed": True},
        },
    )
    monkeypatch.setattr(vm, "_check_transport_layer", lambda srv, cert_path: _stub_passing_transport())
    monkeypatch.setattr(vm, "_inspect_git_state", lambda repo_root: _stub_clean_git())
    monkeypatch.setattr(
        vm,
        "_run_playwright_browser",
        lambda key, exe, srv, spki, req, *, engine="chromium": {
            "browser": key,
            "engine": "webkit" if engine == "webkit" else "blink",
            "driver": f"playwright-{engine}",
            "version": "146.0",
            "strictPortalCspFullMatrix": {"passed": True},
        },
    )

    monkeypatch.setattr(
        sys,
        "argv",
        [str(VERIFIER_PATH), "--dist-dir", str(dist_dir), "--browsers", "chromium", "--output", str(out_path)],
    )
    rc = vm.main()
    assert rc == 0

    receipt = json.loads(out_path.read_text(encoding="utf-8"))
    assert receipt["browserMatrix"]["webkit"]["status"] == "not_requested"
    assert receipt["summary"]["requestedUnavailableBrowsers"] == []
    assert receipt["summary"]["requestedCoverageComplete"] is True
    assert receipt["summary"]["installedUnrequestedBrowsers"] == ["webkit"]
    assert receipt["summary"]["executedEngineFamilies"] == ["blink"]
    assert receipt["summary"]["unexecutedEngineFamilies"] == ["webkit"]
    assert receipt["summary"]["unexecutedEngines"] == ["webkit"]


def test_main_distinguishes_requested_installed_and_executed_engines_by_family(tmp_path, monkeypatch):
    vm = _load_verifier()
    dist_dir = tmp_path / "dist"
    dist_dir.mkdir()
    (dist_dir / "index.html").write_text("<!doctype html><html><body></body></html>", encoding="utf-8")
    out_path = tmp_path / "receipt.json"

    monkeypatch.setattr(
        vm,
        "_discover_browsers",
        lambda: {
            "chrome": {"label": "Google Chrome", "engine": "blink", "driver": "playwright-chromium", "executablePath": "/usr/bin/google-chrome", "installed": True},
            "edge": {"label": "Microsoft Edge", "engine": "blink", "driver": "playwright-chromium", "executablePath": "/usr/bin/microsoft-edge", "installed": True},
            "chromium": {"label": "Playwright Chromium", "engine": "blink", "driver": "playwright-chromium", "executablePath": "/pw/chrome", "installed": True},
            "firefox": {"label": "Mozilla Firefox", "engine": "gecko", "driver": "webdriver-bidi", "executablePath": "/usr/bin/firefox", "installed": True},
            "webkit": {"label": "Playwright WebKit", "engine": "webkit", "driver": "playwright-webkit", "executablePath": "/pw/webkit", "installed": True},
        },
    )
    monkeypatch.setattr(vm, "_check_transport_layer", lambda srv, cert_path: _stub_passing_transport())
    monkeypatch.setattr(vm, "_inspect_git_state", lambda repo_root: _stub_clean_git())
    monkeypatch.setattr(
        vm,
        "_run_playwright_browser",
        lambda key, exe, srv, spki, req, *, engine="chromium": {
            "browser": key,
            "engine": "webkit" if engine == "webkit" else "blink",
            "driver": f"playwright-{engine}",
            "version": "26.5" if engine == "webkit" else "151.0",
            "strictPortalCspFullMatrix": {"passed": True},
        },
    )

    monkeypatch.setattr(
        sys,
        "argv",
        [str(VERIFIER_PATH), "--dist-dir", str(dist_dir), "--browsers", "chromium,webkit", "--output", str(out_path)],
    )
    rc = vm.main()
    assert rc == 0

    receipt = json.loads(out_path.read_text(encoding="utf-8"))
    for unreq in ("chrome", "edge", "firefox"):
        assert receipt["browserMatrix"][unreq]["status"] == "not_requested"
        assert receipt["browserMatrix"][unreq]["installed"] is True
        assert receipt["browserMatrix"][unreq]["requested"] is False

    summ = receipt["summary"]
    assert summ["requestedBrowsers"] == ["chromium", "webkit"]
    assert summ["installedBrowsers"] == ["chrome", "edge", "chromium", "firefox", "webkit"]
    assert summ["installedUnrequestedBrowsers"] == ["chrome", "edge", "firefox"]
    assert summ["unexecutedBrowsers"] == ["chrome", "edge", "firefox"]
    assert summ["executedEngineFamilies"] == ["blink", "webkit"]
    assert summ["unexecutedEngineFamilies"] == ["gecko"]
    assert summ["unexecutedEngines"] == ["gecko"]
    assert summ["engineFamilyCoverage"]["gecko"] == {
        "installedBrowsers": ["firefox"],
        "requestedBrowsers": [],
        "executedBrowsers": [],
        "executed": False,
    }
    assert summ["engineFamilyCoverage"]["blink"]["executedBrowsers"] == ["chromium"]
    assert summ["engineFamilyCoverage"]["webkit"]["executed"] is True


@pytest.mark.parametrize(
    "bad_transport",
    [
        {"httpToHttpsRedirect": {"pass": True}, "tlsNegotiation": {"pass": True}, "unknownCaFailClosed": {"rejected": False}},
        {"httpToHttpsRedirect": {"pass": True}, "tlsNegotiation": {"pass": False}, "unknownCaFailClosed": {"rejected": True}},
        {"httpToHttpsRedirect": {"pass": False}, "tlsNegotiation": {"pass": True}, "unknownCaFailClosed": {"rejected": True}},
    ],
)
def test_main_flips_exit_code_on_transport_layer_failure(tmp_path, monkeypatch, bad_transport):
    vm = _load_verifier()
    dist_dir = tmp_path / "dist"
    dist_dir.mkdir()
    (dist_dir / "index.html").write_text("<!doctype html><html><body></body></html>", encoding="utf-8")
    out_path = tmp_path / "receipt.json"

    monkeypatch.setattr(
        vm,
        "_discover_browsers",
        lambda: {
            "chromium": {"label": "Playwright Chromium", "engine": "blink", "driver": "playwright-chromium", "executablePath": "/pw/chrome", "installed": True},
        },
    )
    monkeypatch.setattr(vm, "_check_transport_layer", lambda srv, cert_path: bad_transport)
    monkeypatch.setattr(vm, "_inspect_git_state", lambda repo_root: _stub_clean_git())
    monkeypatch.setattr(
        vm,
        "_run_playwright_browser",
        lambda key, exe, srv, spki, req, *, engine="chromium": {
            "browser": key,
            "engine": "blink",
            "driver": "playwright-chromium",
            "version": "151.0",
            "strictPortalCspFullMatrix": {"passed": True},
        },
    )

    monkeypatch.setattr(
        sys,
        "argv",
        [str(VERIFIER_PATH), "--dist-dir", str(dist_dir), "--browsers", "chromium", "--output", str(out_path)],
    )
    rc = vm.main()
    assert rc == 1

    receipt = json.loads(out_path.read_text(encoding="utf-8"))
    assert receipt["summary"]["strictPortalCspAllExecutedBrowsersPassed"] is True
    assert receipt["summary"]["transportLayerPassed"] is False


def test_main_records_post_run_cleanliness_and_fails_closed_when_git_provenance_unavailable(tmp_path, monkeypatch):
    vm = _load_verifier()
    dist_dir = tmp_path / "dist"
    dist_dir.mkdir()
    (dist_dir / "index.html").write_text("<!doctype html><html><body></body></html>", encoding="utf-8")
    out_path = tmp_path / "receipt.json"

    monkeypatch.setattr(
        vm,
        "_discover_browsers",
        lambda: {
            "chromium": {"label": "Playwright Chromium", "engine": "blink", "driver": "playwright-chromium", "executablePath": "/pw/chrome", "installed": True},
        },
    )
    monkeypatch.setattr(vm, "_check_transport_layer", lambda srv, cert_path: _stub_passing_transport())
    monkeypatch.setattr(vm, "_playwright_package_version", lambda: "1.62.0-test")
    monkeypatch.setattr(
        vm,
        "_run_playwright_browser",
        lambda key, exe, srv, spki, req, *, engine="chromium": {
            "browser": key,
            "engine": "blink",
            "driver": "playwright-chromium",
            "version": "151.0",
            "strictPortalCspFullMatrix": {"passed": True},
        },
    )

    # Case 1: Pre-run clean, post-run dirty (records both honestly)
    git_states = iter(
        [
            {"available": True, "sourceRevision": "b" * 40, "clean": True, "dirtyPaths": [], "error": None},
            {"available": True, "sourceRevision": "b" * 40, "clean": False, "dirtyPaths": ["?? leaked.tmp"], "error": None},
        ]
    )
    monkeypatch.setattr(vm, "_inspect_git_state", lambda repo_root: next(git_states))
    monkeypatch.setattr(
        sys,
        "argv",
        [str(VERIFIER_PATH), "--dist-dir", str(dist_dir), "--browsers", "chromium", "--output", str(out_path)],
    )
    rc = vm.main()
    assert rc == 0
    receipt = json.loads(out_path.read_text(encoding="utf-8"))
    prov = receipt["provenance"]
    assert prov["playwrightVersion"] == "1.62.0-test"
    assert isinstance(prov["pythonVersion"], str) and prov["pythonVersion"]
    assert prov["cleanCheckoutBefore"] is True
    assert prov["cleanCheckoutAfter"] is False
    assert prov["cleanCheckout"] is False
    assert prov["dirtyPathsBefore"] == []
    assert prov["dirtyPathsAfter"] == ["?? leaked.tmp"]
    assert prov["gitProvenanceAvailable"] is True
    assert prov["provenanceComplete"] is True

    # Case 2: Git provenance unavailable -> fail-closed exit 1
    monkeypatch.setattr(
        vm,
        "_inspect_git_state",
        lambda repo_root: {"available": False, "sourceRevision": None, "clean": False, "dirtyPaths": [], "error": "git missing"},
    )
    rc_unavail = vm.main()
    assert rc_unavail == 1
    receipt_unavail = json.loads(out_path.read_text(encoding="utf-8"))
    assert receipt_unavail["provenance"]["gitProvenanceAvailable"] is False
    assert receipt_unavail["provenance"]["gitProvenanceError"] == "git missing"
    assert receipt_unavail["provenance"]["provenanceComplete"] is False
    assert receipt_unavail["summary"]["provenanceComplete"] is False


def test_main_exits_1_when_webkit_default_tls_accepts_disposable_cert_despite_passing_matrix(tmp_path, monkeypatch):
    """Regression for Claude e61257a8: unexpected default-TLS acceptance in WebKit must flip CLI exit to 1."""
    vm = _load_verifier()
    dist_dir = tmp_path / "dist"
    (dist_dir / "assets").mkdir(parents=True)
    (dist_dir / "index.html").write_text("<!doctype html><html><body><div id='root'></div></body></html>", encoding="utf-8")
    (dist_dir / "assets" / "index-test.js").write_text("console.log('ok');", encoding="utf-8")
    (dist_dir / "sw.js").write_text("self.addEventListener('fetch', () => {});", encoding="utf-8")
    (dist_dir / "manifest.json").write_text('{"name":"SaintVision"}', encoding="utf-8")
    (dist_dir / "favicon.svg").write_text("<svg xmlns='http://www.w3.org/2000/svg'></svg>", encoding="utf-8")

    created_servers: list = []
    orig_server_cls = vm.SingleOriginHttpsWssServer

    class _TrackingServer(orig_server_cls):
        def __init__(self, *args, **kwargs):
            super().__init__(*args, **kwargs)
            created_servers.append(self)

    def _run_cli_with_default_tls_outcome(neg_goto_exc: Exception | None, out_name: str):
        out_path = tmp_path / out_name

        class _FakeLocator:
            def __init__(self, page, selector: str):
                self._page = page
                self._selector = selector

            @property
            def first(self):
                return self

            def wait_for(self, **kwargs):
                return None

            def click(self, **kwargs):
                if "롤백 실행" in self._selector:
                    self._page.rolled_back = True
                if "조직 계정으로 로그인" in self._selector:
                    srv = created_servers[-1]
                    srv.fixtures.pkce_exchanges.append("valid_pkce_s256")
                    srv.fixtures.release_manifest_hits += 1
                    srv.fixtures.release_manifest_detail_hits += 1
                    srv.fixtures.node_cert_hits += 1
                    srv.fixtures.storage_location_hits += 1
                    srv.fixtures.terminal_ticket_posts += 1
                    srv.fixtures.wss_handshakes.append(
                        {"path": "/v1/workspaces/wsp/terminals/s", "subprotocol": "inv-terminal-v1", "ticketVerified": True}
                    )

            def fill(self, value: str):
                return None

            def input_value(self) -> str:
                return vm.PROJECT_ID

            def select_option(self, value: str):
                return None

            def inner_text(self) -> str:
                if "active-candidate-card" in self._selector:
                    return "active-after-rollback" if self._page.rolled_back else "active-before-rollback"
                if self._selector == "main":
                    return f"Release {vm.RELEASE_ID}"
                return ""

            def count(self) -> int:
                return 1

            def is_visible(self) -> bool:
                return True

        class _FakeFunctionalPage:
            def __init__(self):
                self.rolled_back = False
                self.viewport_width = 1440
                self.theme = "dark"

            def on(self, event: str, handler):
                return None

            def add_init_script(self, script: str):
                return None

            def goto(self, url: str, **kwargs):
                return None

            def get_by_role(self, role: str, name: str = ""):
                return _FakeLocator(self, f"role:{role}:{name}")

            def locator(self, selector: str):
                return _FakeLocator(self, selector)

            def wait_for_timeout(self, ms: int):
                return None

            def wait_for_function(self, expr: str, **kwargs):
                return None

            def set_viewport_size(self, size: dict):
                self.viewport_width = int(size["width"])

            def evaluate(self, script: str):
                if "rootHtmlLength" in script:
                    return {
                        "rootHtmlLength": 512,
                        "h1VisibleSize": [400, 48],
                        "loginBtnVisibleSize": [168, 37],
                        "loginBtnBg": "rgb(29, 78, 216)",
                    }
                if "__cspViolations" in script:
                    return []
                if "caches.keys" in script:
                    return {
                        "localStorageLength": 0,
                        "sessionStorageLength": 0,
                        "cacheKeys": ["saintvision-portal-static-v2"],
                        "cacheEntries": {"saintvision-portal-static-v2": ["/favicon.svg", "/manifest.json"]},
                        "serviceWorkers": [{"scope": "/", "hasActive": True, "hasWaiting": False, "hasInstalling": False}],
                    }
                if "bodyContrast" in script:
                    w = self.viewport_width
                    return {
                        "theme": self.theme,
                        "bodyContrast": 18.59,
                        "docScrollWidth": w,
                        "innerWidth": w,
                        "dialogStyle": {
                            "position": "absolute",
                            "backgroundColor": "rgb(17, 24, 39)",
                            "widthPx": 358 if w <= 400 else 920,
                            "heightPx": 600,
                        },
                    }
                return None

        class _FakeNegPage:
            def goto(self, url: str, **kwargs):
                if neg_goto_exc is not None:
                    raise neg_goto_exc
                return None

        class _FakeCtx:
            def __init__(self, page):
                self._page = page

            def new_page(self):
                return self._page

            def close(self):
                return None

        class _FakeBrowser:
            version = "26.6-gate-test"

            def new_context(self, **kwargs):
                if kwargs.get("ignore_https_errors"):
                    return _FakeCtx(_FakeFunctionalPage())
                return _FakeCtx(_FakeNegPage())

            def close(self):
                return None

        class _FakeCM:
            def __enter__(self):
                return SimpleNamespace(webkit=SimpleNamespace(launch=lambda **kw: _FakeBrowser()))

            def __exit__(self, exc_type, exc, tb):
                return False

        monkeypatch.setattr(vm, "SingleOriginHttpsWssServer", _TrackingServer)
        monkeypatch.setattr(vm, "sync_playwright", lambda: _FakeCM())
        monkeypatch.setattr(
            vm,
            "_discover_browsers",
            lambda: {
                "webkit": {
                    "label": "Playwright WebKit (engine only, not Safari)",
                    "engine": "webkit",
                    "driver": "playwright-webkit",
                    "coverageScope": "webkit-engine-only-not-safari",
                    "executablePath": "/pw/webkit",
                    "installed": True,
                },
            },
        )
        monkeypatch.setattr(vm, "_inspect_git_state", lambda repo_root: _stub_clean_git())
        monkeypatch.setattr(
            sys,
            "argv",
            [
                str(VERIFIER_PATH),
                "--dist-dir",
                str(dist_dir),
                "--require-vf-gm-03-api",
                "--browsers",
                "webkit",
                "--output",
                str(out_path),
            ],
        )
        rc = vm.main()
        return rc, json.loads(out_path.read_text(encoding="utf-8"))

    # Baseline: when default WebKit TLS rejects the disposable self-signed cert, all observations pass -> exit 0.
    rc_pass, receipt_pass = _run_cli_with_default_tls_outcome(
        RuntimeError("SSL peer certificate or SSH remote key was not OK"),
        "webkit-tls-rejected.json",
    )
    assert rc_pass == 0
    assert receipt_pass["browserMatrix"]["webkit"]["tlsNegativeControlWithoutIgnoreHttpsErrors"]["rejected"] is True
    assert receipt_pass["browserMatrix"]["webkit"]["strictPortalCspFullMatrix"]["passed"] is True
    assert receipt_pass["summary"]["strictPortalCspAllExecutedBrowsersPassed"] is True

    # Regression: when default WebKit TLS unexpectedly accepts the disposable cert with identical passing observations -> exit 1.
    rc_fail, receipt_fail = _run_cli_with_default_tls_outcome(None, "webkit-tls-accepted.json")
    assert rc_fail == 1
    assert receipt_fail["browserMatrix"]["webkit"]["tlsNegativeControlWithoutIgnoreHttpsErrors"]["rejected"] is False
    assert receipt_fail["browserMatrix"]["webkit"]["strictPortalCspFullMatrix"]["passed"] is False
    assert receipt_fail["summary"]["strictPortalCspAllExecutedBrowsersPassed"] is False
    assert receipt_fail["summary"]["strictPortalCspBlockingBrowsers"] == ["webkit"]

