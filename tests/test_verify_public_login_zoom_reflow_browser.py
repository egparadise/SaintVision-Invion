"""Unit regressions for tools/verify_public_login_zoom_reflow_browser.py (Codex review 2d23f9ae)."""

from __future__ import annotations

import importlib.util
import pathlib
from typing import Any

ROOT = pathlib.Path(__file__).resolve().parent.parent
VERIFIER_PATH = ROOT / "tools" / "verify_public_login_zoom_reflow_browser.py"


def _load_verifier():
    spec = importlib.util.spec_from_file_location("verify_public_login_zoom_reflow_browser", VERIFIER_PATH)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _passing_inputs() -> tuple[dict[str, Any], dict[str, Any], dict[str, Any]]:
    sc = {"id": "baseline_1280x800", "path": "/", "vw": 1280, "vh": 800, "dpr": 1, "textPct": 100, "mode": "top"}
    initial = {
        "hOverflow": 0,
        "vOverflow": 0,
        "mainLandmarkCount": 1,
        "sectionRect": {"x": 400, "y": 64, "right": 880, "bottom": 313, "width": 480, "height": 249},
        "h1Rect": {"x": 432, "y": 96, "right": 848, "bottom": 136, "width": 416, "height": 40},
        "h1ScrollVsClientW": [416, 416],
        "buttonRect": {"x": 432, "y": 244, "right": 600, "bottom": 281, "width": 168, "height": 37},
        "alertInfo": None,
        "overlaps": [],
    }
    after_tab1 = {
        "hOverflow": 0,
        "scrollX": 0,
        "scrollY": 0,
        "focusRingOverlaps": [],
        "activeInfo": {
            "tag": "button",
            "focusVisible": True,
            "rect": {"x": 432, "y": 244, "right": 600, "bottom": 281, "width": 168, "height": 37},
            "outlineStyle": "solid",
            "outlineWidthPx": 2.0,
            "outlineOffsetPx": 2.0,
            "outlineColor": "rgb(96, 165, 250)",
            "ringExpand": 4.0,
            "outlineContrastVsCanvas": 7.64,
            "btnInViewport": True,
            "ringInViewport": True,
            "ringClippedSides": {"left": False, "top": False, "right": False, "bottom": False},
            "hit9": 9,
        },
    }
    return sc, initial, after_tab1


def test_playwright_csp_init_script_is_immediately_invoked() -> None:
    mod = _load_verifier()
    script = mod.PLAYWRIGHT_CSP_INIT_SCRIPT.strip()
    assert script.startswith("(() => {"), "Playwright init script must be an immediately invoked IIFE"
    assert script.endswith("})();"), "Playwright init script must invoke the arrow function"
    assert "__cspMonitorInstalled = true" in script
    assert "securitypolicyviolation" in script


def test_evaluate_scenario_passes_with_csp_monitor_and_visible_high_contrast_outline() -> None:
    mod = _load_verifier()
    sc, initial, after_tab1 = _passing_inputs()
    res = mod._evaluate_scenario(
        sc, initial, after_tab1, "body", "button", [], [], [], csp_monitor_installed=True
    )
    assert res["passed"] is True
    assert res["cspMonitorInstalled"] is True
    assert res["cspViolationCount"] == 0
    assert res["checks"]["cspMonitorInstalled"] is True
    assert res["checks"]["zeroCspViolations"] is True
    assert res["checks"]["visibleOutlineExtent"] is True
    assert res["checks"]["outlineContrastSufficient"] is True


def test_evaluate_scenario_fails_closed_when_csp_monitor_is_absent() -> None:
    mod = _load_verifier()
    sc, initial, after_tab1 = _passing_inputs()
    res = mod._evaluate_scenario(
        sc, initial, after_tab1, "body", "button", None, [], [], csp_monitor_installed=False
    )
    assert res["passed"] is False
    assert res["cspMonitorInstalled"] is False
    assert res["cspViolationCount"] is None
    assert res["checks"]["cspMonitorInstalled"] is False
    assert res["checks"]["zeroCspViolations"] is False


def test_evaluate_scenario_fails_when_csp_violation_event_is_recorded() -> None:
    mod = _load_verifier()
    sc, initial, after_tab1 = _passing_inputs()
    violations = [{"effectiveDirective": "script-src-elem", "violatedDirective": "script-src-elem", "blockedURI": "inline"}]
    res = mod._evaluate_scenario(
        sc, initial, after_tab1, "body", "button", violations, [], [], csp_monitor_installed=True
    )
    assert res["passed"] is False
    assert res["cspMonitorInstalled"] is True
    assert res["cspViolationCount"] == 1
    assert res["checks"]["cspMonitorInstalled"] is True
    assert res["checks"]["zeroCspViolations"] is False


def test_evaluate_scenario_fails_when_outline_is_removed_even_if_focus_visible_is_true() -> None:
    mod = _load_verifier()
    sc, initial, after_tab1 = _passing_inputs()
    after_tab1["activeInfo"]["outlineStyle"] = "none"
    after_tab1["activeInfo"]["outlineWidthPx"] = 0.0
    after_tab1["activeInfo"]["ringExpand"] = 0.0
    after_tab1["activeInfo"]["outlineContrastVsCanvas"] = None
    res = mod._evaluate_scenario(
        sc, initial, after_tab1, "body", "button", [], [], [], csp_monitor_installed=True
    )
    assert res["passed"] is False
    assert res["checks"]["focusVisible"] is True
    assert res["checks"]["visibleOutlineExtent"] is False
    assert res["checks"]["outlineContrastSufficient"] is False


def test_evaluate_scenario_fails_when_outline_contrast_is_below_wcag_3_to_1() -> None:
    mod = _load_verifier()
    sc, initial, after_tab1 = _passing_inputs()
    after_tab1["activeInfo"]["outlineContrastVsCanvas"] = 2.1
    res = mod._evaluate_scenario(
        sc, initial, after_tab1, "body", "button", [], [], [], csp_monitor_installed=True
    )
    assert res["passed"] is False
    assert res["checks"]["visibleOutlineExtent"] is True
    assert res["checks"]["outlineContrastSufficient"] is False
