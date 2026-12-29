#!/usr/bin/env python3
"""VF-GM-01 Real Chromium Responsive Layout & Accessibility Verifier.

Starts a local Vite dev server and drives headless Chromium via Playwright across:

1. Isolated mock-contract DesktopShell harness (apps/web/tests/browser/vf-gm-01-desktop.html):
   - 5 responsive breakpoints: 1440x900, 1280x800, 1024x768, 768x1024, 390x844
     (header, dock, normal & maximized window, Start Menu, Notification drawer inside viewport)
   - Real browser keyboard & WAI-ARIA checks (landmarks, Start Menu Arrow/End/Tab trap + Escape,
     overlay mutual exclusion, Notification trap + Escape, Space shortcut activation, Alt+Tab)
   - Dark & Light theme computed WCAG 2.2 AA contrast probes via window.getComputedStyle
   - Layout persistence across page.reload() and portal mode round trip
2. Product entry point (index.html -> src/main.tsx -> App.tsx via /callback with synthetic
   local OAuth token, /v1/session, and /v1/projects responses):
   - Mobile 390x844 ordinary Tab traversal from Start Menu through header and all 8 desktop
     shortcuts (including 개발 Studio and 보안 설정), asserting main.scrollLeft === 0,
     main.scrollWidth <= 390, reachable shortcuts inside viewport, and the default open
     My Computer window remaining strictly inside the 390x844 viewport
   - Bidirectional Classic Portal <-> Web Desktop keyboard (Enter) transitions verifying
     document.activeElement moves to a predictable visible control in both directions
     (#desktop-start-menu-trigger and button[aria-label="Web Desktop으로 전환"]) and
     never drops to BODY, while preserving open desktop window state

Scope boundary: mock-contract shell verification only (`mockContractOnly: true`,
`realUserOrHardwareAcceptance: false`). Does not replace real authenticated API E2E,
physical 5-node acceptance, or manual user-device/screen-reader acceptance.
"""

from __future__ import annotations

import argparse
import datetime as dt
import hashlib
import json
import os
import shutil
import socket
import subprocess
import sys
import time
import urllib.request
from pathlib import Path
from typing import Any

if __package__:
    from .vf_gm_gateway_healthz import _install_local_gateway_healthz_route
else:
    from vf_gm_gateway_healthz import _install_local_gateway_healthz_route

REPO_ROOT = Path(__file__).resolve().parents[1]
APPS_WEB = REPO_ROOT / "apps" / "web"
SCHEMA_VERSION = "vf-gm-01-responsive-a11y:1"

VIEWPORTS: tuple[dict[str, Any], ...] = (
    {"name": "desktop-wide", "width": 1440, "height": 900},
    {"name": "desktop-standard", "width": 1280, "height": 800},
    {"name": "tablet-landscape", "width": 1024, "height": 768},
    {"name": "tablet-portrait", "width": 768, "height": 1024},
    {"name": "mobile-narrow", "width": 390, "height": 844},
)

OUTSTANDING_MANUAL_CHECKS: list[str] = [
    "Manual keyboard-only walkthrough and screen-reader announcement check (NVDA/VoiceOver) on an operator user device",
    "Authenticated live-API browser E2E with real OIDC session and live /v1 backend (VF-GM-06 / VF-02)",
    "Independent Codex review and post-landing re-verification on integration/all-agents-unified",
]


def _pick_free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def _compute_provenance() -> dict[str, Any]:
    tool_path = Path(__file__).resolve()
    try:
        rel_path = tool_path.relative_to(REPO_ROOT).as_posix()
    except ValueError:
        rel_path = tool_path.name
    tool_sha256 = hashlib.sha256(tool_path.read_bytes()).hexdigest()
    rev = subprocess.run(
        ["git", "rev-parse", "HEAD"],
        cwd=REPO_ROOT,
        capture_output=True,
        text=True,
    )
    dirty = subprocess.run(
        ["git", "status", "--porcelain"],
        cwd=REPO_ROOT,
        capture_output=True,
        text=True,
    )
    source_rev = rev.stdout.strip() if rev.returncode == 0 else "unknown"
    return {
        "sourceRevision": source_rev,
        "cleanCheckout": dirty.returncode == 0 and dirty.stdout.strip() == "",
        "toolPath": rel_path,
        "toolSha256": tool_sha256,
        "harnessPath": "apps/web/tests/browser/vf-gm-01-desktop.tsx",
        "productEntryPath": "apps/web/src/app/App.tsx",
    }


def _start_vite(port: int) -> subprocess.Popen[str]:
    npx = shutil.which("npx") or shutil.which("npx.cmd")
    if not npx:
        raise RuntimeError("npx executable not found in PATH")
    cmd = [npx, "vite", "--host", "127.0.0.1", "--port", str(port), "--strictPort"]
    proc = subprocess.Popen(
        cmd,
        cwd=APPS_WEB,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    url = f"http://127.0.0.1:{port}/tests/browser/vf-gm-01-desktop.html"
    deadline = time.monotonic() + 30.0
    while time.monotonic() < deadline:
        if proc.poll() is not None:
            out = proc.stdout.read() if proc.stdout else ""
            raise RuntimeError(f"Vite exited prematurely ({proc.returncode}): {out}")
        try:
            with urllib.request.urlopen(url, timeout=1.5) as resp:
                if resp.status == 200:
                    return proc
        except Exception:
            time.sleep(0.25)
    proc.terminate()
    raise RuntimeError(f"Timed out waiting for Vite on {url}")


def _stop_vite(proc: subprocess.Popen[str]) -> None:
    if proc.poll() is not None:
        return
    if os.name == "nt":
        subprocess.run(
            ["taskkill", "/F", "/T", "/PID", str(proc.pid)],
            capture_output=True,
        )
    else:
        proc.terminate()
        try:
            proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            proc.kill()


def _parse_rgb(color_str: str) -> tuple[int, int, int]:
    cleaned = color_str.strip()
    if cleaned.startswith("rgb"):
        inner = cleaned[cleaned.find("(") + 1 : cleaned.find(")")]
        parts = [p.strip() for p in inner.split(",")]
        return int(float(parts[0])), int(float(parts[1])), int(float(parts[2]))
    raise ValueError(f"Unsupported computed color format: {color_str!r}")


def _rel_luminance(rgb: tuple[int, int, int]) -> float:
    def channel(c: int) -> float:
        s = c / 255.0
        return s / 12.92 if s <= 0.04045 else ((s + 0.055) / 1.055) ** 2.4

    r, g, b = rgb
    return 0.2126 * channel(r) + 0.7152 * channel(g) + 0.0722 * channel(b)


def _contrast_ratio(fg: tuple[int, int, int], bg: tuple[int, int, int]) -> float:
    l1 = _rel_luminance(fg)
    l2 = _rel_luminance(bg)
    lighter, darker = max(l1, l2), min(l1, l2)
    return round((lighter + 0.05) / (darker + 0.05), 2)


def _rect_inside_viewport(rect: dict[str, float] | None, width: int, height: int, tolerance: float = 1.0) -> bool:
    if not rect:
        return False
    return (
        rect["width"] > 0
        and rect["height"] > 0
        and rect["left"] >= -tolerance
        and rect["top"] >= -tolerance
        and rect["right"] <= width + tolerance
        and rect["bottom"] <= height + tolerance
    )


def _measure_contrast(page: Any, theme: str) -> list[dict[str, Any]]:
    probes = [
        ("start-menu-trigger-text", "#desktop-start-menu-trigger", "header", "color", "backgroundColor", 4.5),
        ("mode-switcher-text", '[data-testid="desktop-mode-switcher"]', '[data-testid="desktop-mode-switcher"]', "color", "backgroundColor", 4.5),
        ("mode-switcher-border", '[data-testid="desktop-mode-switcher"]', "header", "borderTopColor", "backgroundColor", 3.0),
        ("window-title-text", "#window-title-win_my_computer", '[aria-labelledby="window-title-win_my_computer"] > div:first-child', "color", "backgroundColor", 4.5),
        ("dock-active-border", '[data-testid="desktop-dock-tile-my-computer"]', '[data-testid="desktop-taskbar"]', "borderTopColor", "backgroundColor", 3.0),
    ]
    results: list[dict[str, Any]] = []
    for name, fg_sel, bg_sel, fg_prop, bg_prop, threshold in probes:
        pair = page.evaluate(
            """([fgSel, bgSel, fgProp, bgProp]) => {
                const fgEl = document.querySelector(fgSel);
                const bgEl = document.querySelector(bgSel);
                if (!fgEl || !bgEl) return null;
                return {
                    fg: getComputedStyle(fgEl)[fgProp],
                    bg: getComputedStyle(bgEl)[bgProp],
                };
            }""",
            [fg_sel, bg_sel, fg_prop, bg_prop],
        )
        if not pair:
            results.append({"probe": name, "theme": theme, "passed": False, "error": "element not found"})
            continue
        ratio = _contrast_ratio(_parse_rgb(pair["fg"]), _parse_rgb(pair["bg"]))
        results.append(
            {
                "probe": name,
                "theme": theme,
                "fg": pair["fg"],
                "bg": pair["bg"],
                "contrastRatio": ratio,
                "threshold": threshold,
                "passed": ratio >= threshold,
            }
        )
    return results


def _launch_browser(playwright_instance: Any) -> Any:
    override = os.environ.get("CHROME_PATH")
    if override and Path(override).is_file():
        return playwright_instance.chromium.launch(headless=True, executable_path=override)
    try:
        return playwright_instance.chromium.launch(headless=True)
    except Exception:
        candidates = (
            [
                r"C:\Program Files\Google\Chrome\Application\chrome.exe",
                r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
                r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
            ]
            if os.name == "nt"
            else ["/usr/bin/google-chrome", "/usr/bin/chromium", "/usr/bin/chromium-browser"]
        )
        for candidate in candidates:
            if Path(candidate).is_file():
                return playwright_instance.chromium.launch(headless=True, executable_path=candidate)
        raise


def _verify_product_entry_point(browser: Any, base_url: str, page_errors: list[str], console_errors: list[str], healthz_violations: list[dict[str, Any]]) -> dict[str, Any]:
    """Exercise the real product entry point (index.html -> main.tsx -> App.tsx) at 390x844."""
    context = browser.new_context(viewport={"width": 390, "height": 844})
    page = context.new_page()
    page.on("pageerror", lambda exc: page_errors.append(f"[product] {exc}"))
    page.on(
        "console",
        lambda msg: console_errors.append(f"[product] {msg.text}") if msg.type == "error" else None,
    )

    now_sec = int(time.time())
    observed_iso = dt.datetime.now(dt.timezone.utc).isoformat().replace("+00:00", "Z")
    project_id = "prj_01M6NDBHVD2DZQ1Q38DCKN1XE3"

    def handle_route(route: Any) -> None:
        req_url = route.request.url
        if req_url.endswith("/favicon.ico"):
            route.fulfill(status=204, body="")
            return
        if "/oauth/token" in req_url:
            route.fulfill(
                status=200,
                content_type="application/json",
                body=json.dumps(
                    {
                        "access_token": "mock_vf_gm_01_product_token",
                        "token_type": "Bearer",
                        "expires_in": 1800,
                    }
                ),
            )
            return
        if "/v1/" not in req_url:
            route.continue_()
            return
        if "/v1/session" in req_url:
            route.fulfill(
                status=200,
                content_type="application/json",
                body=json.dumps(
                    {
                        "subjectId": "oidc:" + ("a" * 64),
                        "tenantId": "00000000-0000-4000-8000-000000000001",
                        "displayName": "VF-GM-01 Product Operator",
                        "role": "operator",
                        "expiresAt": now_sec + 1800,
                    }
                ),
            )
            return
        if req_url.endswith("/v1/projects"):
            route.fulfill(
                status=200,
                content_type="application/json",
                body=json.dumps(
                    {
                        "projects": [
                            {
                                "id": project_id,
                                "projectId": project_id,
                                "name": "VF-GM-01 Mock Project",
                                "displayName": "VF-GM-01 Mock Project",
                                "createdAt": observed_iso,
                                "kernelLinked": True,
                                "kernelEnabled": True,
                            }
                        ],
                        "count": 1,
                    }
                ),
            )
            return
        if "/node-certificates" in req_url:
            route.fulfill(
                status=200,
                content_type="application/json",
                body=json.dumps(
                    {
                        "projectId": project_id,
                        "observedAt": observed_iso,
                        "items": [],
                        "trust": {
                            "earliestCertificateNotAfter": None,
                            "renewalWindowStartsAt": None,
                            "secondsUntilEarliestExpiry": None,
                            "state": "unknown",
                        },
                    }
                ),
            )
            return
        if "/nodes" in req_url:
            route.fulfill(
                status=200,
                content_type="application/json",
                body=json.dumps(
                    {
                        "items": [
                            {
                                "nodeId": "nod_01ARZ3NDEKTSV4RRFFQ69G5FAV",
                                "hostname": "Node-01-WinMain",
                                "status": "online",
                                "os": "windows",
                                "cpuCores": 16,
                                "allocatableCores": 12,
                                "cpuUsagePercent": 24,
                                "memoryTotalBytes": 64 * 1024**3,
                                "allocatableMemoryBytes": 40 * 1024**3,
                                "memoryUsedBytes": 20 * 1024**3,
                                "storageTotalBytes": 2000 * 1024**3,
                                "storageUsedBytes": 600 * 1024**3,
                                "gpuCount": 1,
                                "gpuName": "NVIDIA RTX 4090",
                                "gpuVramTotalBytes": 24 * 1024**3,
                                "gpuVramUsedBytes": 6 * 1024**3,
                                "schedulable": True,
                                "observationOnly": False,
                                "heartbeatAt": observed_iso,
                            }
                        ],
                        "count": 1,
                    }
                ),
            )
            return
        if "/workspaces" in req_url:
            route.fulfill(
                status=200,
                content_type="application/json",
                body=json.dumps({"projectId": project_id, "workspaces": []}),
            )
            return
        if "/runs" in req_url or "/approvals" in req_url:
            route.fulfill(status=200, content_type="application/json", body=json.dumps({"items": [], "nextCursor": None}))
            return
        if "/v1/" in req_url:
            route.fulfill(status=200, content_type="application/json", body=json.dumps({"items": []}))
            return
        route.continue_()

    _install_local_gateway_healthz_route(page, base_url, healthz_violations)
    page.route("**/v1/**", handle_route)
    page.route("**/oauth/**", handle_route)
    page.route("**/favicon.ico", handle_route)
    page.add_init_script(
        f"""
        const testConfig = {{
            clientId: 'saintvision-web',
            scope: 'openid profile email',
            idpAuthorizeUrl: '{base_url}/oauth/authorize',
            idpTokenUrl: '{base_url}/oauth/token',
            redirectUri: '{base_url}/callback'
        }};
        try {{
            Object.defineProperty(window, '__SAINTVISION_CONFIG__', {{
                get() {{ return testConfig; }},
                set() {{}},
                configurable: true
            }});
        }} catch {{
            window.__SAINTVISION_CONFIG__ = testConfig;
        }}
        sessionStorage.setItem('saintvision.oauth.transaction', JSON.stringify({{
            state: 'vf_gm_01_product_state',
            verifier: 'dBjftJeZ4CVP-mB92K27uhbUJU1p1r_wW1gFWFOEjXk',
            createdAt: Date.now(),
            redirectUri: '{base_url}/callback',
            config: testConfig
        }}));
        """
    )

    try:
        page.goto(f"{base_url}/callback?code=mock_code&state=vf_gm_01_product_state", wait_until="domcontentloaded", timeout=20000)
        desktop_switch = page.locator('button[aria-label="Web Desktop으로 전환"]')
        try:
            desktop_switch.wait_for(state="visible", timeout=10000)
        except Exception as exc:
            body_preview = page.evaluate("document.body ? document.body.innerText.slice(0, 400) : ''")
            raise RuntimeError(f"Product entry did not render Web Desktop switcher ({exc}); body={body_preview!r}") from exc

        # 1. Enter Web Desktop via keyboard Enter from product portal
        desktop_switch.focus()
        page.keyboard.press("Enter")
        page.wait_for_selector('[data-testid="desktop-shell-container"]', timeout=10000)
        page.wait_for_selector('[aria-labelledby="window-title-win_my_computer"]', timeout=10000)
        enter_desktop_active = page.evaluate(
            """() => ({
                tag: document.activeElement?.tagName || '',
                id: document.activeElement?.id || '',
                ariaLabel: document.activeElement?.getAttribute('aria-label') || '',
            })"""
        )

        # 2. Open Start with Enter, dismiss with Escape, then Tab through header + all shortcuts to Security Settings
        page.keyboard.press("Enter")
        page.wait_for_selector("#desktop-start-menu-dropdown", timeout=5000)
        page.keyboard.press("Escape")
        page.wait_for_timeout(100)
        after_escape_id = page.evaluate("document.activeElement?.id || ''")

        max_scroll_left = 0.0
        max_scroll_width = 0.0
        dev_studio_snapshot: dict[str, Any] | None = None
        security_settings_snapshot: dict[str, Any] | None = None
        shortcut_occlusion_results: list[dict[str, Any]] = []
        window_always_inside = True

        for _ in range(30):
            page.keyboard.press("Tab")
            snap = page.evaluate(
                """() => {
                    const main = document.querySelector('main');
                    const win = document.querySelector('[aria-labelledby="window-title-win_my_computer"]');
                    const active = document.activeElement;
                    const rectOf = (el) => {
                        if (!el) return null;
                        const r = el.getBoundingClientRect();
                        return { left: r.left, top: r.top, right: r.right, bottom: r.bottom, width: r.width, height: r.height };
                    };
                    const activeRect = rectOf(active);
                    const inShortcutGrid = Boolean(active && active.closest && active.closest('[data-testid="desktop-shortcuts-grid"]'));
                    let occlusion = null;
                    if (inShortcutGrid && activeRect && activeRect.width > 0 && activeRect.height > 0) {
                        const fracs = [0.15, 0.5, 0.85];
                        let visiblePoints = 0;
                        let centerHitInside = false;
                        const occludedSamples = [];
                        for (const fx of fracs) {
                            for (const fy of fracs) {
                                const px = activeRect.left + activeRect.width * fx;
                                const py = activeRect.top + activeRect.height * fy;
                                const hit = document.elementFromPoint(px, py);
                                const inside = Boolean(hit && (hit === active || active.contains(hit)));
                                if (inside) {
                                    visiblePoints += 1;
                                } else {
                                    occludedSamples.push({
                                        x: Math.round(px),
                                        y: Math.round(py),
                                        hitTag: hit ? hit.tagName : null,
                                        hitRole: hit?.getAttribute?.('role') || null,
                                    });
                                }
                                if (fx === 0.5 && fy === 0.5) {
                                    centerHitInside = inside;
                                }
                            }
                        }
                        occlusion = {
                            visiblePoints,
                            totalPoints: 9,
                            centerHitInside,
                            occludedSamples,
                            zIndex: getComputedStyle(active).zIndex,
                        };
                    }
                    return {
                        text: (active?.textContent || '').trim(),
                        role: active?.getAttribute?.('role') || '',
                        inShortcutGrid,
                        activeRect,
                        occlusion,
                        mainScrollLeft: main ? main.scrollLeft : -1,
                        mainScrollWidth: main ? main.scrollWidth : -1,
                        mainClientWidth: main ? main.clientWidth : -1,
                        windowRect: rectOf(win),
                    };
                }"""
            )
            max_scroll_left = max(max_scroll_left, float(snap["mainScrollLeft"]))
            max_scroll_width = max(max_scroll_width, float(snap["mainScrollWidth"]))
            if not _rect_inside_viewport(snap["windowRect"], 390, 844):
                window_always_inside = False
            if snap["inShortcutGrid"] and snap["role"] == "button":
                shortcut_occlusion_results.append(
                    {
                        "label": snap["text"],
                        "rect": snap["activeRect"],
                        "insideViewport": _rect_inside_viewport(snap["activeRect"], 390, 844),
                        "occlusion": snap["occlusion"],
                    }
                )
            if snap["role"] == "button" and "개발 Studio" in snap["text"]:
                dev_studio_snapshot = snap
            if snap["role"] == "button" and "보안 설정" in snap["text"]:
                security_settings_snapshot = snap
                break

        # Advance one more Tab out of shortcuts into My Computer and verify Security Settings restores zIndex behind window
        page.keyboard.press("Tab")
        security_dropped_behind_after_blur = page.evaluate(
            """() => {
                const sec = Array.from(document.querySelectorAll('[data-testid="desktop-shortcuts-grid"] [role="button"]'))
                    .find((n) => (n.textContent || '').includes('보안 설정'));
                if (!sec) return false;
                const r = sec.getBoundingClientRect();
                const hit = document.elementFromPoint(r.left + r.width / 2, r.top + r.height / 2);
                return Number(getComputedStyle(sec).zIndex) === 1 && Boolean(hit && !sec.contains(hit));
            }"""
        )

        # 3. Open Approvals via Space, then round-trip Desktop -> Classic Portal -> Web Desktop using Enter
        page.evaluate(
            """() => {
                const el = Array.from(document.querySelectorAll('main [role="button"][tabindex="0"]'))
                    .find((n) => (n.textContent || '').includes('승인 센터'));
                el?.focus();
            }"""
        )
        page.keyboard.press("Space")
        page.wait_for_selector("#window-title-win_approvals", timeout=5000)

        portal_btn = page.locator('[data-testid="desktop-mode-switcher"]')
        portal_btn.focus()
        page.keyboard.press("Enter")
        desktop_switch.wait_for(state="visible", timeout=10000)
        return_portal_active = page.evaluate(
            """() => ({
                tag: document.activeElement?.tagName || '',
                id: document.activeElement?.id || '',
                ariaLabel: document.activeElement?.getAttribute('aria-label') || '',
            })"""
        )

        # Press Enter directly from focused portal button to return to Web Desktop
        page.keyboard.press("Enter")
        page.wait_for_selector('[data-testid="desktop-shell-container"]', timeout=10000)
        page.wait_for_selector("#window-title-win_approvals", timeout=10000)
        reenter_desktop_active = page.evaluate(
            """() => ({
                tag: document.activeElement?.tagName || '',
                id: document.activeElement?.id || '',
                ariaLabel: document.activeElement?.getAttribute('aria-label') || '',
            })"""
        )

        all_eight_shortcuts_unoccluded = (
            len(shortcut_occlusion_results) == 8
            and all(
                item["insideViewport"]
                and item["occlusion"] is not None
                and item["occlusion"]["visiblePoints"] == 9
                and item["occlusion"]["centerHitInside"] is True
                for item in shortcut_occlusion_results
            )
        )
        security_unoccluded = (
            security_settings_snapshot is not None
            and security_settings_snapshot["occlusion"] is not None
            and security_settings_snapshot["occlusion"]["visiblePoints"] == 9
            and security_settings_snapshot["occlusion"]["centerHitInside"] is True
        )

        checks = {
            "portalToDesktopFocusNotBody": (
                enter_desktop_active["tag"] != "BODY"
                and enter_desktop_active["id"] == "desktop-start-menu-trigger"
            ),
            "startEnterEscapeRestoresFocus": after_escape_id == "desktop-start-menu-trigger",
            "mobileMainZeroHorizontalScroll": max_scroll_left == 0.0 and max_scroll_width <= 390.0,
            "mobileAllEightShortcutsUnoccludedOnTab": all_eight_shortcuts_unoccluded,
            "mobileDevStudioReachableInsideViewport": (
                dev_studio_snapshot is not None
                and _rect_inside_viewport(dev_studio_snapshot["activeRect"], 390, 844)
                and _rect_inside_viewport(dev_studio_snapshot["windowRect"], 390, 844)
                and dev_studio_snapshot["occlusion"] is not None
                and dev_studio_snapshot["occlusion"]["visiblePoints"] == 9
            ),
            "mobileSecuritySettingsUnoccludedAndReachable": (
                security_unoccluded
                and _rect_inside_viewport(security_settings_snapshot["activeRect"], 390, 844)
                and _rect_inside_viewport(security_settings_snapshot["windowRect"], 390, 844)
            ),
            "mobileShortcutRestoresStackingOnBlur": bool(security_dropped_behind_after_blur),
            "mobileOpenWindowStaysInsideViewportThroughoutTab": window_always_inside,
            "desktopToPortalEnterFocusNotBody": (
                return_portal_active["tag"] != "BODY"
                and return_portal_active["ariaLabel"] == "Web Desktop으로 전환"
            ),
            "portalToDesktopRoundTripEnterFocusAndState": (
                reenter_desktop_active["tag"] != "BODY"
                and reenter_desktop_active["id"] == "desktop-start-menu-trigger"
            ),
        }

        return {
            "viewport": {"width": 390, "height": 844},
            "passed": all(checks.values()),
            "checks": checks,
            "measured": {
                "maxMainScrollLeft": max_scroll_left,
                "maxMainScrollWidth": max_scroll_width,
                "reachedShortcutsCount": len(shortcut_occlusion_results),
                "shortcutsVisibility": shortcut_occlusion_results,
                "enterDesktopActiveElement": enter_desktop_active,
                "returnPortalActiveElement": return_portal_active,
                "reenterDesktopActiveElement": reenter_desktop_active,
                "devStudioWindowRect": dev_studio_snapshot["windowRect"] if dev_studio_snapshot else None,
                "securitySettingsWindowRect": security_settings_snapshot["windowRect"] if security_settings_snapshot else None,
                "securitySettingsShortcutRect": security_settings_snapshot["activeRect"] if security_settings_snapshot else None,
            },
        }
    finally:
        context.close()


def run_verification(output_path: Path | None = None) -> dict[str, Any]:
    port = _pick_free_port()
    vite_proc = _start_vite(port)
    base_url = f"http://127.0.0.1:{port}"
    url = f"{base_url}/tests/browser/vf-gm-01-desktop.html"
    page_errors: list[str] = []
    from playwright.sync_api import sync_playwright

    healthz_violations: list[dict[str, Any]] = []
    console_errors: list[str] = []
    viewport_results: list[dict[str, Any]] = []
    keyboard_checks: dict[str, bool] = {}
    contrast_results: list[dict[str, Any]] = []
    persistence_checks: dict[str, bool] = {}
    product_portal_results: dict[str, Any] = {}
    browser_version = "unknown"

    try:
        with sync_playwright() as p:
            browser = _launch_browser(p)
            browser_version = f"chromium {browser.version}"
            context = browser.new_context(viewport={"width": 1280, "height": 800})
            page = context.new_page()
            page.on("pageerror", lambda exc: page_errors.append(str(exc)))
            page.on(
                "console",
                lambda msg: console_errors.append(msg.text) if msg.type == "error" else None,
            )

            page.goto(url, wait_until="domcontentloaded", timeout=20000)
            page.wait_for_selector('[data-testid="desktop-shell-container"]', timeout=15000)
            page.wait_for_selector('[aria-labelledby="window-title-win_my_computer"]', timeout=10000)

            # 1. Responsive layout measurements across 5 breakpoints
            for vp in VIEWPORTS:
                w, h = vp["width"], vp["height"]
                page.set_viewport_size({"width": w, "height": h})
                page.wait_for_timeout(150)

                rects = page.evaluate(
                    """() => {
                        const rectOf = (sel) => {
                            const el = document.querySelector(sel);
                            if (!el) return null;
                            const r = el.getBoundingClientRect();
                            return { left: r.left, top: r.top, right: r.right, bottom: r.bottom, width: r.width, height: r.height };
                        };
                        const main = document.querySelector('main');
                        return {
                            header: rectOf('header'),
                            dock: rectOf('[data-testid="desktop-taskbar"]'),
                            window: rectOf('[aria-labelledby="window-title-win_my_computer"]'),
                            mainScrollWidth: main ? main.scrollWidth : 0,
                            mainClientWidth: main ? main.clientWidth : 0,
                        };
                    }"""
                )

                # Open Start Menu and measure bounds
                page.click('#desktop-start-menu-trigger')
                page.wait_for_selector('#desktop-start-menu-dropdown', timeout=5000)
                start_rect = page.evaluate(
                    """() => {
                        const r = document.querySelector('#desktop-start-menu-dropdown').getBoundingClientRect();
                        return { left: r.left, top: r.top, right: r.right, bottom: r.bottom, width: r.width, height: r.height };
                    }"""
                )
                page.keyboard.press("Escape")

                # Open Notification Center and measure bounds
                page.click('#desktop-notification-trigger')
                page.wait_for_selector('#desktop-notification-drawer', timeout=5000)
                notif_rect = page.evaluate(
                    """() => {
                        const r = document.querySelector('#desktop-notification-drawer').getBoundingClientRect();
                        return { left: r.left, top: r.top, right: r.right, bottom: r.bottom, width: r.width, height: r.height };
                    }"""
                )
                page.keyboard.press("Escape")

                # Maximize window and measure bounds, then restore
                page.click('button[aria-label="최대화: 내 컴퓨터 (Resource Explorer)"]')
                page.wait_for_timeout(100)
                max_rect = page.evaluate(
                    """() => {
                        const r = document.querySelector('[aria-labelledby="window-title-win_my_computer"]').getBoundingClientRect();
                        return { left: r.left, top: r.top, right: r.right, bottom: r.bottom, width: r.width, height: r.height };
                    }"""
                )
                page.click('button[aria-label="원래 크기로 복원: 내 컴퓨터 (Resource Explorer)"]')
                page.wait_for_timeout(100)

                checks = {
                    "headerInsideViewport": _rect_inside_viewport(rects["header"], w, h),
                    "dockInsideViewport": _rect_inside_viewport(rects["dock"], w, h),
                    "windowInsideViewport": _rect_inside_viewport(rects["window"], w, h),
                    "maximizedWindowInsideViewport": _rect_inside_viewport(max_rect, w, h),
                    "startMenuInsideViewport": _rect_inside_viewport(start_rect, w, h),
                    "notificationDrawerInsideViewport": _rect_inside_viewport(notif_rect, w, h),
                    "mainNoHorizontalOverflow": rects["mainScrollWidth"] <= rects["mainClientWidth"],
                }
                viewport_results.append(
                    {
                        "name": vp["name"],
                        "width": w,
                        "height": h,
                        "passed": all(checks.values()),
                        "checks": checks,
                        "windowRect": rects["window"],
                        "dockRect": rects["dock"],
                        "mainScrollWidth": rects["mainScrollWidth"],
                    }
                )

            # Reset to standard desktop viewport for accessibility & contrast checks
            page.set_viewport_size({"width": 1280, "height": 800})
            page.wait_for_timeout(150)

            # 2. Computed WCAG 2.2 AA Contrast in Dark and Light themes
            contrast_results.extend(_measure_contrast(page, "dark"))
            page.click('button[aria-label="테마 전환"]')
            page.wait_for_timeout(100)
            light_theme_attr = page.evaluate("document.documentElement.getAttribute('data-theme')")
            contrast_results.extend(_measure_contrast(page, "light"))
            page.click('button[aria-label="테마 전환"]')
            page.wait_for_timeout(100)

            # 3. Real Browser Keyboard & Focus Accessibility Verification
            landmarks_ok = page.evaluate(
                """() => Boolean(
                    document.querySelector('[role="application"][aria-label="SaintVision Web Desktop Virtual Computer"]') &&
                    document.querySelector('header') &&
                    document.querySelector('main') &&
                    document.querySelector('footer') &&
                    document.querySelector('[role="toolbar"][aria-label="Desktop Application Dock"]')
                )"""
            )
            keyboard_checks["landmarksPresent"] = bool(landmarks_ok)
            keyboard_checks["themeToggledLightAndBack"] = light_theme_attr == "light"

            # Start menu open -> ArrowDown -> End -> Home -> Tab trap -> Escape restores focus to trigger
            page.click("#desktop-start-menu-trigger")
            page.wait_for_selector("#desktop-start-menu-dropdown", timeout=5000)
            first_start_text = page.evaluate("document.activeElement?.textContent || ''")
            page.keyboard.press("ArrowDown")
            second_start_text = page.evaluate("document.activeElement?.textContent || ''")
            page.keyboard.press("End")
            last_start_text = page.evaluate("document.activeElement?.textContent || ''")
            page.keyboard.press("Tab")
            wrapped_start_text = page.evaluate("document.activeElement?.textContent || ''")
            page.keyboard.press("Escape")
            start_restored_id = page.evaluate("document.activeElement?.id || ''")
            keyboard_checks["startMenuArrowAndTrap"] = (
                bool(first_start_text)
                and second_start_text != first_start_text
                and last_start_text != first_start_text
                and wrapped_start_text == first_start_text
            )
            keyboard_checks["startMenuEscapeRestoresFocus"] = start_restored_id == "desktop-start-menu-trigger"

            # Mutual exclusion: Start -> Notification -> Escape restores to Notification trigger
            page.click("#desktop-start-menu-trigger")
            page.wait_for_selector("#desktop-start-menu-dropdown", timeout=5000)
            page.click("#desktop-notification-trigger")
            page.wait_for_selector("#desktop-notification-drawer", timeout=5000)
            start_closed_on_notif = page.locator("#desktop-start-menu-dropdown").count() == 0
            page.keyboard.press("Tab")
            notif_trapped = page.evaluate("document.activeElement?.getAttribute('aria-label') === '알림 센터 닫기'")
            page.keyboard.press("Escape")
            notif_restored_id = page.evaluate("document.activeElement?.id || ''")
            keyboard_checks["overlayMutualExclusion"] = bool(start_closed_on_notif)
            keyboard_checks["notificationFocusTrap"] = bool(notif_trapped)
            keyboard_checks["notificationEscapeRestoresFocus"] = notif_restored_id == "desktop-notification-trigger"

            # Desktop shortcut activation via Space opens window & focuses window title
            shortcut_focused = page.evaluate(
                """() => {
                    const el = Array.from(document.querySelectorAll('main [role="button"][tabindex="0"]'))
                        .find((n) => (n.textContent || '').includes('승인 센터'));
                    if (!el) return false;
                    el.focus();
                    return document.activeElement === el;
                }"""
            )
            page.keyboard.press("Space")
            page.wait_for_selector("#window-title-win_approvals", timeout=5000)
            space_focus_id = page.evaluate("document.activeElement?.id || ''")
            keyboard_checks["shortcutSpaceOpensAndFocusesWindow"] = (
                bool(shortcut_focused) and space_focus_id == "window-title-win_approvals"
            )

            # Alt+Tab switches active window between approvals and my-computer
            page.keyboard.press("Alt+Tab")
            page.wait_for_timeout(100)
            header_after_alttab = page.locator("header").inner_text()
            keyboard_checks["altTabCyclesWindows"] = "내 컴퓨터 (Resource Explorer)" in header_after_alttab

            # 4. Layout persistence across reload + Portal mode switcher
            page.reload(wait_until="domcontentloaded", timeout=20000)
            page.wait_for_selector('[data-testid="desktop-shell-container"]', timeout=15000)
            approvals_persisted = page.locator("#window-title-win_approvals").count() == 1
            persistence_checks["openWindowPersistedAcrossReload"] = bool(approvals_persisted)

            page.click('[data-testid="desktop-mode-switcher"]')
            page.wait_for_selector('[data-testid="vf-gm-01-portal-fallback"]', timeout=5000)
            page.click('[data-testid="vf-gm-01-return-desktop"]')
            page.wait_for_selector('[data-testid="desktop-shell-container"]', timeout=5000)
            persistence_checks["portalModeRoundTrip"] = True
            context.close()

            # 5. Product entry-point mobile Tab traversal + bidirectional Enter portal focus
            product_portal_results = _verify_product_entry_point(browser, base_url, page_errors, console_errors, healthz_violations)

            browser.close()
    finally:
        _stop_vite(vite_proc)

    all_viewports_passed = all(v["passed"] for v in viewport_results)
    all_keyboard_passed = all(keyboard_checks.values())
    all_contrast_passed = bool(contrast_results) and all(c["passed"] for c in contrast_results)
    all_persistence_passed = all(persistence_checks.values())
    product_portal_passed = bool(product_portal_results.get("passed"))
    zero_runtime_errors = len(page_errors) == 0 and len(console_errors) == 0
    overall_passed = (
        all_viewports_passed
        and all_keyboard_passed
        and all_contrast_passed
        and all_persistence_passed
        and not healthz_violations
        and product_portal_passed
        and zero_runtime_errors
    )

    product_checks = product_portal_results.get("checks", {})
    report = {
        "schemaVersion": SCHEMA_VERSION,
        "cardId": "VF-GM-01",
        "timestamp": dt.datetime.now(dt.timezone.utc).isoformat().replace("+00:00", "Z"),
        "provenance": _compute_provenance(),
        "browser": browser_version,
        "mockContractOnly": True,
        "realUserOrHardwareAcceptance": False,
        "status": "PASS" if overall_passed else "FAIL",
        "summary": {
            "viewportsPassed": sum(1 for v in viewport_results if v["passed"]),
            "viewportsTotal": len(viewport_results),
            "keyboardChecksPassed": sum(1 for v in keyboard_checks.values() if v),
            "keyboardChecksTotal": len(keyboard_checks),
            "contrastChecksPassed": sum(1 for c in contrast_results if c["passed"]),
            "contrastChecksTotal": len(contrast_results),
            "persistenceChecksPassed": sum(1 for v in persistence_checks.values() if v),
            "persistenceChecksTotal": len(persistence_checks),
            "productPortalChecksPassed": sum(1 for v in product_checks.values() if v),
            "productPortalChecksTotal": len(product_checks),
            "pageErrorCount": len(page_errors),
            "consoleErrorCount": len(console_errors),
        },
        "responsiveViewports": viewport_results,
        "keyboardAndAria": keyboard_checks,
        "computedContrastAA": contrast_results,
        "sessionAndNavigation": persistence_checks,
        "productPortalMobileAndFocus": product_portal_results,
        "pageErrors": page_errors,
        "consoleErrors": console_errors,
        "unexpectedGatewayHealthzRequests": healthz_violations,
        "outstandingManualChecks": OUTSTANDING_MANUAL_CHECKS,
    }

    if output_path is not None:
        output_path.parent.mkdir(parents=True, exist_ok=True)
        output_path.write_text(json.dumps(report, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")

    return report


def main() -> int:
    parser = argparse.ArgumentParser(description="VF-GM-01 real Chromium responsive & a11y verifier")
    parser.add_argument("--output", type=Path, default=None, help="Optional JSON report path")
    args = parser.parse_args()
    report = run_verification(output_path=args.output)
    print(json.dumps(report["summary"], indent=2))
    print(f"STATUS={report['status']} REVISION={report['provenance']['sourceRevision']}")
    return 0 if report["status"] == "PASS" else 1


if __name__ == "__main__":
    sys.exit(main())
