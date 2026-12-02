#!/usr/bin/env python3
"""Feasibility shim: run the unmodified VF-GM-06 verifier's full strict-CSP matrix on Playwright WebKit.

The verifier (tools/verify_vf_gm_06_browser_matrix_https.py) discovers a Playwright WebKit binary
but marks it driver "unavailable", so it can never execute WebKit. This shim loads the verifier
module unmodified from a clean checkout and, at runtime only:
  * marks `webkit` as driven by the existing Playwright runner (`_run_chromium_browser`);
  * makes that runner's `p.chromium.launch(...)` resolve to `p.webkit.launch(headless=True)`
    (Chromium-only `executable_path`/`--ignore-certificate-errors-spki-list` args are dropped);
  * adds `ignore_https_errors=True` to new contexts, since WebKit has no SPKI-pin switch
    (weaker than the Chromium SPKI pin; the transport section's unknown-CA rejection is unchanged);
  * stamps provenance (source revision, clean checkout, verifier and shim sha256, browser build).

Usage: python webkit_shim_vf_gm_06.py --repo <clean checkout> --output <receipt.json> [verifier args...]
Run with PLAYWRIGHT_BROWSERS_PATH pointing at a Playwright WebKit install.
"""
from __future__ import annotations

import hashlib
import importlib.util
import json
import os
import pathlib
import subprocess
import sys

VERIFIER = "tools/verify_vf_gm_06_browser_matrix_https.py"


def _arg(name: str) -> str:
    i = sys.argv.index(name)
    val = sys.argv[i + 1]
    del sys.argv[i : i + 2]
    return val


repo = pathlib.Path(_arg("--repo")).resolve()
output = pathlib.Path(_arg("--output")).resolve()
git = lambda *a: subprocess.check_output(["git", *a], cwd=str(repo), text=True).strip()  # noqa: E731
pre_porcelain = git("status", "--porcelain")
verifier_path = repo / VERIFIER

spec = importlib.util.spec_from_file_location("vf_gm_06_verifier", verifier_path)
vm = importlib.util.module_from_spec(spec)
sys.modules["vf_gm_06_verifier"] = vm
spec.loader.exec_module(vm)

from playwright.sync_api import sync_playwright as _real_sync_playwright  # noqa: E402

pw_browsers = pathlib.Path(os.environ.get("PLAYWRIGHT_BROWSERS_PATH", ""))
webkit_exe = next(pw_browsers.glob("webkit-*/Playwright.exe"), None) if pw_browsers.is_dir() else None
if not webkit_exe:
    sys.exit("PLAYWRIGHT_BROWSERS_PATH has no webkit-*/Playwright.exe")

_orig_discover = vm._discover_browsers


def _discover_with_webkit():
    d = _orig_discover()
    d["webkit"] = {
        **d.get("webkit", {}),
        "label": "Playwright WebKit (engine only, not Safari)",
        "engine": "webkit",
        "driver": "playwright-chromium",  # reuse the existing Playwright page runner
        "executablePath": str(webkit_exe),
        "installed": True,
        "shim": "webkit_shim_vf_gm_06.py",
    }
    return d


class _BrowserProxy:
    def __init__(self, b):
        self._b = b

    def new_context(self, **kw):
        kw.setdefault("ignore_https_errors", True)
        return self._b.new_context(**kw)

    def __getattr__(self, n):
        return getattr(self._b, n)


class _WebKitAsChromium:
    def __init__(self, p):
        self._p = p

    def launch(self, **kw):
        return _BrowserProxy(self._p.webkit.launch(headless=kw.get("headless", True)))


class _PwProxy:
    def __init__(self, p):
        self._p = p
        self.chromium = _WebKitAsChromium(p)

    def __getattr__(self, n):
        return getattr(self._p, n)


class _CtxMgr:
    def __enter__(self):
        self._cm = _real_sync_playwright()
        return _PwProxy(self._cm.__enter__())

    def __exit__(self, *a):
        return self._cm.__exit__(*a)


_orig_run = vm._run_chromium_browser


def _run_webkit_or_chromium(browser_key, exe_path, srv, spki_b64, require_api=False):
    if browser_key != "webkit":
        raise SystemExit("shim only drives webkit")
    vm.sync_playwright = _CtxMgr
    rep = _orig_run(browser_key, exe_path, srv, spki_b64, require_api)
    rep["tlsPinMode"] = "ignore_https_errors (WebKit has no SPKI-pin switch; weaker than Chromium SPKI pin)"
    return rep


vm._discover_browsers = _discover_with_webkit
vm._run_chromium_browser = _run_webkit_or_chromium

sys.argv = [str(verifier_path), "--output", str(output), *sys.argv[1:]]
rc = vm.main()

receipt = json.loads(output.read_text(encoding="utf-8"))
receipt["provenance"] = {
    "sourceRevision": git("rev-parse", "HEAD"),
    "cleanCheckoutBefore": pre_porcelain == "",
    "cleanCheckoutAfter": git("status", "--porcelain") == "",
    "dirtyPathsBefore": pre_porcelain.splitlines(),
    "verifierPath": VERIFIER,
    "verifierSha256": hashlib.sha256(verifier_path.read_bytes()).hexdigest(),
    "verifierModifiedOnDisk": False,
    "shimPath": "webkit_shim_vf_gm_06.py (outside the checkout)",
    "shimSha256": hashlib.sha256(pathlib.Path(__file__).read_bytes()).hexdigest(),
    "webkitExecutable": str(webkit_exe.relative_to(pw_browsers)),
    "playwrightPython": __import__("importlib.metadata").metadata.version("playwright"),
    "verifierExitCode": rc,
    "coverageKind": "WebKit engine via Playwright on Windows; NOT Safari, NOT macOS/iOS, NOT a real operator device",
}
output.write_bytes((json.dumps(receipt, indent=2, ensure_ascii=False) + "\n").encode("utf-8"))
sys.exit(rc)
