"""Unit regressions for VF-GM-06 verifier permanent Playwright WebKit driver & fail-closed matrix rules."""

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
    playwright.sync_api strictly across exec_module keeps all five pure unit tests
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


def test_playwright_webkit_uses_webkit_launch_and_ignore_https_errors_while_chromium_uses_spki(monkeypatch):
    vm = _load_verifier()
    calls: list[tuple[str, dict]] = []

    class _FakeBrowser:
        version = "26.6-test"

        def new_context(self, **kwargs):
            calls.append(("new_context", kwargs))
            raise RuntimeError("stop-after-context")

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

    fake_srv = SimpleNamespace(header_profile="", fixtures=SimpleNamespace(reset_telemetry=lambda: None))
    monkeypatch.setattr(vm, "sync_playwright", lambda: _FakeCM())

    with pytest.raises(RuntimeError, match="stop-after-context"):
        vm._run_playwright_browser("webkit", "/pw/webkit", fake_srv, "SPKI_PIN", engine="webkit")

    assert calls[0] == ("webkit.launch", {"headless": True})
    assert calls[1] == ("new_context", {"viewport": {"width": 1440, "height": 900}, "ignore_https_errors": True})
    assert calls[2] == ("close", {})

    calls.clear()
    with pytest.raises(RuntimeError, match="stop-after-context"):
        vm._run_chromium_browser("chromium", "/pw/chrome", fake_srv, "SPKI_PIN")

    assert calls[0][0] == "chromium.launch"
    assert calls[0][1]["executable_path"] == "/pw/chrome"
    assert "--ignore-certificate-errors-spki-list=SPKI_PIN" in calls[0][1]["args"]
    assert calls[1] == ("new_context", {"viewport": {"width": 1440, "height": 900}})
    assert "ignore_https_errors" not in calls[1][1]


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
    monkeypatch.setattr(
        vm,
        "_check_transport_layer",
        lambda srv, cert_path: {
            "httpToHttpsRedirect": {"pass": True},
            "tlsNegotiation": {"pass": True},
            "unknownCaFailClosed": {"rejected": True},
        },
    )
    monkeypatch.setattr(
        vm,
        "_run_playwright_browser",
        lambda key, exe, srv, spki, req, *, engine="chromium": {
            "browser": key,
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
    monkeypatch.setattr(
        vm,
        "_check_transport_layer",
        lambda srv, cert_path: {
            "httpToHttpsRedirect": {"pass": True},
            "tlsNegotiation": {"pass": True},
            "unknownCaFailClosed": {"rejected": True},
        },
    )
    monkeypatch.setattr(
        vm,
        "_run_playwright_browser",
        lambda key, exe, srv, spki, req, *, engine="chromium": {
            "browser": key,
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
