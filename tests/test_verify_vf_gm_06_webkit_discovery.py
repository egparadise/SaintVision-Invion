"""Regression tests for VF-GM-06 WebKit availability discovery and Safari honesty boundary."""
from __future__ import annotations

import importlib.util
import json
import pathlib
import sys

import pytest


ROOT = pathlib.Path(__file__).resolve().parents[1]
TOOL_PATH = ROOT / "tools" / "verify_vf_gm_06_browser_matrix_https.py"


def _load_verifier():
    spec = importlib.util.spec_from_file_location("vf_gm_06_matrix_mod", TOOL_PATH)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_discover_browsers_detects_installed_playwright_webkit_without_claiming_safari(tmp_path: pathlib.Path, monkeypatch):
    mod = _load_verifier()
    wk_bin = tmp_path / "webkit-2336" / "Playwright.exe"
    wk_bin.parent.mkdir(parents=True)
    wk_bin.write_bytes(b"stub")

    monkeypatch.setenv("PLAYWRIGHT_BROWSERS_PATH", str(tmp_path))
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "empty-local"))
    monkeypatch.setattr(pathlib.Path, "home", classmethod(lambda cls: tmp_path / "empty-home"))

    discovered = mod._discover_browsers()
    wk = discovered["webkit"]
    assert wk["installed"] is True
    assert wk["driver"] == "playwright-webkit"
    assert wk["executablePath"] == str(wk_bin)
    assert wk["realSafariSubstitute"] is False
    assert "not real Safari" in wk["label"]


def test_discover_browsers_marks_webkit_unavailable_when_binary_missing(tmp_path: pathlib.Path, monkeypatch):
    mod = _load_verifier()
    monkeypatch.setenv("PLAYWRIGHT_BROWSERS_PATH", str(tmp_path))
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "empty-local"))
    monkeypatch.setattr(pathlib.Path, "home", classmethod(lambda cls: tmp_path / "empty-home"))

    discovered = mod._discover_browsers()
    wk = discovered["webkit"]
    assert wk["installed"] is False
    assert wk["driver"] == "unavailable"
    assert wk["executablePath"] is None
    assert wk["realSafariSubstitute"] is False


def test_main_fails_closed_when_webkit_requested_but_unavailable(tmp_path: pathlib.Path, monkeypatch):
    mod = _load_verifier()
    dist_dir = tmp_path / "dist"
    dist_dir.mkdir()
    (dist_dir / "index.html").write_text("<!doctype html><html><body></body></html>", encoding="utf-8")
    out_path = tmp_path / "out.json"

    fake_discovered = {
        "webkit": {
            "label": "Playwright WebKit (not real Safari)",
            "engine": "webkit",
            "driver": "unavailable",
            "realSafariSubstitute": False,
            "executablePath": None,
            "installed": False,
        }
    }

    class _DummyServer:
        def __init__(self, *_a, **_kw):
            pass

        def start(self):
            pass

        def stop(self):
            pass

    monkeypatch.setattr(mod, "_discover_browsers", lambda: fake_discovered)
    monkeypatch.setattr(mod, "_generate_ephemeral_cert", lambda p: (p / "c.pem", p / "k.pem", "spki"))
    monkeypatch.setattr(mod, "SingleOriginHttpsWssServer", _DummyServer)
    monkeypatch.setattr(mod, "_check_transport_layer", lambda *_a, **_kw: {"ok": True})
    monkeypatch.setattr(
        sys,
        "argv",
        ["verify_vf_gm_06_browser_matrix_https.py", "--dist-dir", str(dist_dir), "--browsers", "webkit", "--output", str(out_path)],
    )

    rc = mod.main()
    assert rc == 1
    receipt = json.loads(out_path.read_text(encoding="utf-8"))
    assert receipt["honestyBoundary"]["realSafariVerified"] is False
    assert receipt["honestyBoundary"]["playwrightWebKitNotRealSafari"] is True
    assert receipt["summary"]["executedBrowserCount"] == 0
    assert receipt["summary"]["requestedUnavailableBrowsers"] == ["webkit"]
    assert receipt["summary"]["strictPortalCspAllExecutedBrowsersPassed"] is False
    assert receipt["summary"]["requestedCoverageComplete"] is False
    assert receipt["summary"]["realSafariVerified"] is False
    assert receipt["browserMatrix"]["webkit"]["status"] == "not_installed"


@pytest.mark.parametrize(
    ("runner", "args"),
    [
        ("_run_chromium_browser", ("chromium", "unused", None, "unused")),
        ("_run_webkit_browser", ("unused", None)),
    ],
)
def test_browser_launch_requires_playwright(monkeypatch, runner, args):
    monkeypatch.setitem(sys.modules, "playwright", None)
    monkeypatch.delitem(sys.modules, "playwright.sync_api", raising=False)
    mod = _load_verifier()
    with pytest.raises(ModuleNotFoundError, match="playwright"):
        getattr(mod, runner)(*args)
