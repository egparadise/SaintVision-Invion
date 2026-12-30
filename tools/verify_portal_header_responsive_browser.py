#!/usr/bin/env python3
"""
Shared Classic Portal Header Responsive & Keyboard Reachability Browser Verifier.

Exercises the actual Vite product entry point (apps/web/index.html -> main.tsx -> App.tsx)
authenticated via the canonical OAuth PKCE callback with a realistic 69-char OIDC subjectId
(`oidc:<64-hex>`) and Draft 2020-12 schema-validated synthetic API fixtures.

Verifies across 390x844, 768x1024, 1280x800, and 1440x900:
  1. Shared <header> fits within viewport width with zero document horizontal overflow
     (header.scrollWidth <= header.clientWidth, documentElement.scrollWidth <= innerWidth, scrollX === 0).
  2. All primary header controls (navigation tabs including Dashboard & Fabric, Logout,
     Web Desktop switcher, Theme toggle) fit inside [0, innerWidth] and pass 9-point
     elementFromPoint unoccluded hit tests.
  3. Real keyboard Tab traversal at 390x844 reaches header controls in DOM order without
     horizontal page scroll, and real keyboard Enter activates Fabric tab, Theme toggle
     (dark <-> light), and Web Desktop transition.
  4. Dark & Light computed WCAG 2.2 AA contrast (>= 4.5:1) and zero console/page errors.

NOTE: Uses synthetic fixtures only (mockContractOnly=true, realUserOrHardwareAcceptance=false).
"""

from __future__ import annotations

import argparse
import base64
import datetime
import hashlib
import json
import os
import socket
import subprocess
import sys
import time
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any

from jsonschema import Draft202012Validator
from playwright.sync_api import Browser, Page, Route, sync_playwright
from referencing import Registry, Resource

if __package__:
    from .vf_browser_vite import start_vite, stop_vite
    from .vf_gm_gateway_healthz import (
        _assert_no_unexpected_gateway_healthz_requests,
        _install_local_gateway_healthz_route,
    )
else:
    from vf_browser_vite import start_vite, stop_vite
    from vf_gm_gateway_healthz import (
        _assert_no_unexpected_gateway_healthz_requests,
        _install_local_gateway_healthz_route,
    )

ROOT = Path(__file__).resolve().parent.parent
WEB_DIR = ROOT / "apps" / "web"
CONTRACTS_DIR = ROOT / "contracts"
CORE_SCHEMA_PATH = CONTRACTS_DIR / "v1alpha1" / "core.schema.json"

PROJECT_ID = "prj_01JHD01F000000000000000001"
PROJECT_ID_02 = "prj_01JHD01F000000000000000002"
LONG_PROJECT_NAME = "North America Manufacturing Quality Assurance and Validation Project"
NODE_ID_01 = "nod_01JHD01N000000000000000001"

EXPECTED_NAV_TABS = [
    "dashboard",
    "studio",
    "nodes",
    "fabric",
    "workspaces",
    "files",
    "editor",
    "placement",
    "recovery",
    "admin",
    "agent",
    "mlops",
    "release",
    "deployment",
    "runs",
    "approvals",
    "terminal",
    "login",
]


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def _wait_http(url: str, timeout_s: float = 45.0) -> None:
    deadline = time.time() + timeout_s
    last_err: Exception | None = None
    while time.time() < deadline:
        try:
            with urllib.request.urlopen(url, timeout=2.0) as resp:
                if resp.status < 500:
                    return
        except Exception as exc:  # noqa: BLE001
            last_err = exc
        time.sleep(0.25)
    raise RuntimeError(f"Timed out waiting for {url}: {last_err}")


def _launch_browser(p: Any) -> Browser:
    try:
        return p.chromium.launch(headless=True)
    except Exception:  # noqa: BLE001
        candidates = [
            Path(r"C:\Program Files\Google\Chrome\Application\chrome.exe"),
            Path(r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe"),
            Path(r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe"),
            Path("/usr/bin/chromium"),
            Path("/usr/bin/chromium-browser"),
            Path("/usr/bin/google-chrome"),
        ]
        for exe in candidates:
            if exe.exists():
                return p.chromium.launch(headless=True, executable_path=str(exe))
        raise


def _git_provenance(run_context: str = "") -> dict[str, Any]:
    rev = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=str(ROOT), text=True).strip()
    porcelain = subprocess.check_output(["git", "status", "--porcelain"], cwd=str(ROOT), text=True).strip()
    tool_path = Path(__file__).resolve()
    prov: dict[str, Any] = {
        "sourceRevision": rev,
        "cleanCheckout": porcelain == "",
        "dirtyPaths": [line.strip() for line in porcelain.splitlines() if line.strip()],
        "toolPath": str(tool_path.relative_to(ROOT)).replace("\\", "/"),
        "toolSha256": hashlib.sha256(tool_path.read_bytes()).hexdigest(),
        "productEntryPath": "apps/web/index.html -> apps/web/src/main.tsx -> apps/web/src/app/App.tsx -> Header",
    }
    if run_context:
        prov["runContext"] = run_context
    return prov


def _build_schema_registry() -> Registry:
    reg = Registry()
    for p in list(CONTRACTS_DIR.glob("*.schema.json")) + [CORE_SCHEMA_PATH]:
        data = json.loads(p.read_text(encoding="utf-8"))
        res = Resource.from_contents(data)
        if "$id" in data:
            reg = reg.with_resource(data["$id"], res)
        reg = reg.with_resource(p.name, res)
        reg = reg.with_resource(p.as_uri(), res)
    return reg


def _validate_contract(registry: Registry, schema_file: Path, payload: Any, def_name: str | None = None) -> str:
    schema_data = json.loads(schema_file.read_text(encoding="utf-8"))
    if def_name:
        target = {"$ref": f"{schema_data['$id']}#/$defs/{def_name}"}
        label = f"{schema_file.relative_to(ROOT).as_posix()}#/$defs/{def_name}"
    else:
        target = schema_data
        label = schema_file.relative_to(ROOT).as_posix()
    validator = Draft202012Validator(target, registry=registry)
    errors = sorted(validator.iter_errors(payload), key=lambda e: list(e.path))
    if errors:
        raise AssertionError(f"Schema validation failed for {label}: {errors[0].message}")
    return label


def _iso_utc(dt: datetime.datetime) -> str:
    return dt.astimezone(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%fZ")


def _make_jwt() -> str:
    header = base64.urlsafe_b64encode(json.dumps({"alg": "HS256", "typ": "JWT"}).encode()).rstrip(b"=").decode()
    now = int(time.time())
    payload = base64.urlsafe_b64encode(
        json.dumps(
            {
                "sub": "usr_header_check",
                "role": "operator",
                "tenantId": "ten_header_lab",
                "iat": now,
                "exp": now + 3600,
            }
        ).encode()
    ).rstrip(b"=").decode()
    return f"{header}.{payload}.header-synthetic-sig"


def _build_fixtures(now_utc: datetime.datetime) -> tuple[dict[str, Any], list[str]]:
    hb = _iso_utc(now_utc - datetime.timedelta(seconds=3))
    enrolled = _iso_utc(now_utc - datetime.timedelta(days=2))
    earliest = now_utc.replace(microsecond=0) + datetime.timedelta(days=30)
    renewal_starts = earliest - datetime.timedelta(days=2)
    obs_now = now_utc.replace(microsecond=0)

    fixtures = {
        "projects": {
            "projects": [
                {
                    "projectId": PROJECT_ID,
                    "code": "header-check",
                    "displayName": "Header Responsive Fleet",
                    "status": "active",
                    "memberCount": 1,
                    "createdAt": enrolled,
                    "kernelLinked": True,
                    "kernelEnabled": True,
                    "kernelNote": "Synthetic project for portal header verification.",
                    "roleCode": "owner",
                    "canRequest": True,
                    "canApprove": True,
                },
                {
                    "projectId": PROJECT_ID_02,
                    "code": "na-mfg-qa-val",
                    "displayName": LONG_PROJECT_NAME,
                    "status": "active",
                    "memberCount": 3,
                    "createdAt": enrolled,
                    "kernelLinked": True,
                    "kernelEnabled": True,
                    "kernelNote": "Synthetic schema-valid long displayName project for 390px select clamping regression.",
                    "roleCode": "owner",
                    "canRequest": True,
                    "canApprove": True,
                },
            ],
            "count": 2,
        },
        "nodes": {
            "items": [
                {
                    "nodeId": NODE_ID_01,
                    "hostname": "worker-header-01",
                    "osType": "linux",
                    "osVersion": "Ubuntu 24.04",
                    "agentVersion": "0.1.0",
                    "status": "active",
                    "enrolledAt": enrolled,
                    "lastHeartbeatAt": hb,
                    "heartbeatSequence": 15,
                    "labels": {"pool": "default"},
                }
            ],
            "nextCursor": None,
        },
        "workspaces": {"projectId": PROJECT_ID, "workspaces": [], "count": 0},
        "runs": {"items": [], "nextCursor": None},
        "certs": {
            "source": "execution-kernel",
            "scope": "project-node-certificates",
            "projectId": PROJECT_ID,
            "observedAt": _iso_utc(obs_now),
            "complete": True,
            "items": [
                {
                    "nodeId": NODE_ID_01,
                    "channelEnabled": True,
                    "certificateNotAfter": _iso_utc(earliest),
                }
            ],
            "trust": {
                "state": "ok",
                "earliestCertificateNotAfter": _iso_utc(earliest),
                "renewalWindowStartsAt": _iso_utc(renewal_starts),
                "secondsUntilEarliestExpiry": int((earliest - obs_now).total_seconds()),
            },
        },
    }
    reg = _build_schema_registry()
    validated = [
        _validate_contract(reg, CONTRACTS_DIR / "project-list-response.schema.json", fixtures["projects"]),
        _validate_contract(reg, CONTRACTS_DIR / "node-page-response.schema.json", fixtures["nodes"]),
        _validate_contract(reg, CONTRACTS_DIR / "project-workspaces-response.schema.json", fixtures["workspaces"]),
        _validate_contract(reg, CORE_SCHEMA_PATH, fixtures["runs"], "ControlRunPage"),
        _validate_contract(reg, CORE_SCHEMA_PATH, fixtures["certs"], "ProjectNodeCertificateObservationResponse"),
    ]
    return fixtures, sorted(set(validated))


def _install_routes(page: Page, fixtures: dict[str, Any]) -> None:
    def _json(route: Route, body: Any, status: int = 200) -> None:
        route.fulfill(status=status, content_type="application/json", body=json.dumps(body))

    def handle_oauth(route: Route) -> None:
        if "/oauth/token" in route.request.url:
            _json(route, {"access_token": _make_jwt(), "token_type": "Bearer", "expires_in": 3600})
            return
        route.continue_()

    def handle_v1(route: Route) -> None:
        if "/v1/" not in route.request.url:
            route.continue_()
            return
        path = urllib.parse.urlparse(route.request.url).path
        if path == "/v1/health":
            _json(route, {"status": "ok"})
            return
        if path == "/v1/session":
            _json(
                route,
                {
                    "subjectId": "oidc:" + ("a" * 64),
                    "tenantId": "ten_header_lab",
                    "expiresAt": int(time.time()) + 3000,
                },
            )
            return
        if path == "/v1/projects":
            _json(route, fixtures["projects"])
            return
        if path in (
            f"/v1/projects/{PROJECT_ID}/nodes",
            f"/v1/projects/{PROJECT_ID_02}/nodes",
            "/v1/nodes",
        ):
            _json(route, fixtures["nodes"])
            return
        if path in (
            f"/v1/projects/{PROJECT_ID}/node-certificates",
            f"/v1/projects/{PROJECT_ID_02}/node-certificates",
        ):
            certs = dict(fixtures["certs"])
            if PROJECT_ID_02 in path:
                certs["projectId"] = PROJECT_ID_02
            _json(route, certs)
            return
        if path in (
            f"/v1/projects/{PROJECT_ID}/workspaces",
            f"/v1/projects/{PROJECT_ID_02}/workspaces",
        ):
            ws = dict(fixtures["workspaces"])
            if PROJECT_ID_02 in path:
                ws["projectId"] = PROJECT_ID_02
            _json(route, ws)
            return
        if path in (
            f"/v1/projects/{PROJECT_ID}/runs",
            f"/v1/projects/{PROJECT_ID_02}/runs",
        ):
            _json(route, fixtures["runs"])
            return
        _json(route, {"items": [], "nextCursor": None})

    page.route("**/oauth/**", handle_oauth)
    page.route("**/v1/**", handle_v1)
    page.route("**/favicon.ico", lambda r: r.fulfill(status=204, body=""))


def _authenticate(page: Page, base_url: str) -> None:
    cfg = {
        "clientId": "saintvision-header-check",
        "scope": "inv.api",
        "idpAuthorizeUrl": f"{base_url}/oauth/authorize",
        "idpTokenUrl": f"{base_url}/oauth/token",
        "redirectUri": f"{base_url}/callback",
    }
    tx = {
        "state": "hdr-state-01",
        "verifier": "h" * 48,
        "createdAt": int(time.time() * 1000) - 1000,
        "redirectUri": f"{base_url}/callback",
        "config": cfg,
        "returnUrl": "/studio",
    }
    page.add_init_script(
        f"""
        window.__SAINTVISION_CONFIG__ = {json.dumps(cfg)};
        if (!sessionStorage.getItem('hdr_tx_seeded')) {{
          sessionStorage.setItem('saintvision.oauth.transaction', {json.dumps(json.dumps(tx))});
          sessionStorage.setItem('hdr_tx_seeded', '1');
        }}
        """
    )
    page.goto(f"{base_url}/callback?code=hdr-code-01&state=hdr-state-01", wait_until="domcontentloaded")
    page.locator('[data-testid="header-tab-dashboard"]').wait_for(state="visible", timeout=20000)
    page.locator('[data-testid="project-selector"]').wait_for(state="visible", timeout=15000)


def _inspect_header_viewport(page: Page, vw: int, vh: int) -> dict[str, Any]:
    page.set_viewport_size({"width": vw, "height": vh})
    page.wait_for_timeout(120)
    return page.evaluate(
        """() => {
          const header = document.querySelector('header');
          const nav = header ? header.querySelector('nav') : null;
          const hRect = header ? header.getBoundingClientRect() : null;
          const controls = [
            { name: 'tab-dashboard', el: document.querySelector('[data-testid="header-tab-dashboard"]') },
            { name: 'tab-fabric', el: document.querySelector('[data-testid="header-tab-fabric"]') },
            { name: 'logout', el: Array.from(header ? header.querySelectorAll('button') : []).find(b => b.textContent && b.textContent.includes('로그아웃')) || null },
            { name: 'web-desktop', el: document.querySelector('button[aria-label="Web Desktop으로 전환"]') },
            { name: 'theme-toggle', el: document.querySelector('button[aria-label="테마 전환"]') },
            { name: 'project-selector', el: document.querySelector('[data-testid="project-selector"]') },
          ];
          const controlMetrics = {};
          let totalHits = 0;
          let passedHits = 0;
          for (const item of controls) {
            if (!item.el) {
              controlMetrics[item.name] = { found: false };
              continue;
            }
            // Scroll inside nav if inside nav; never scroll document horizontally
            if (nav && nav.contains(item.el)) {
              item.el.scrollIntoView({ block: 'nearest', inline: 'nearest' });
            }
            const r = item.el.getBoundingClientRect();
            const fitsX = r.left >= -1 && r.right <= window.innerWidth + 1;
            const visibleSize = r.width > 0 && r.height > 0;
            const xs = [r.left + r.width * 0.2, r.left + r.width * 0.5, r.left + r.width * 0.8];
            const ys = [r.top + r.height * 0.25, r.top + r.height * 0.5, r.top + r.height * 0.75];
            let hits = 0;
            for (const x of xs) {
              for (const y of ys) {
                totalHits++;
                const top = document.elementFromPoint(x, y);
                if (top && (top === item.el || item.el.contains(top))) {
                  hits++;
                  passedHits++;
                }
              }
            }
            controlMetrics[item.name] = {
              found: true,
              left: Math.round(r.left),
              right: Math.round(r.right),
              top: Math.round(r.top),
              bottom: Math.round(r.bottom),
              width: Math.round(r.width),
              height: Math.round(r.height),
              fitsViewportX: fitsX,
              visibleSize,
              hits,
              total: 9,
            };
          }
          // Reset nav scroll to 0
          if (nav) nav.scrollLeft = 0;
          return {
            viewport: { width: window.innerWidth, height: window.innerHeight },
            headerScrollWidth: header ? header.scrollWidth : -1,
            headerClientWidth: header ? header.clientWidth : -1,
            headerRight: hRect ? Math.round(hRect.right) : -1,
            headerHeight: hRect ? Math.round(hRect.height) : -1,
            docScrollWidth: document.documentElement.scrollWidth,
            bodyScrollWidth: document.body.scrollWidth,
            scrollX: Math.round(window.scrollX || document.documentElement.scrollLeft || 0),
            controls: controlMetrics,
            hitTestSummary: { hitPoints: passedHits, totalPoints: totalHits },
          };
        }"""
    )


def _verify_project_selector_long_option_at_390(page: Page) -> dict[str, Any]:
    page.set_viewport_size({"width": 390, "height": 844})
    page.wait_for_timeout(120)

    def measure_selector_state() -> dict[str, Any]:
        return page.evaluate(
            """() => {
              const header = document.querySelector('header');
              const select = document.querySelector('[data-testid="project-selector"]');
              const label = select ? select.closest('label') : null;
              const input = document.querySelector('[data-testid="direct-project-input"]');
              const sRect = select ? select.getBoundingClientRect() : null;
              const lRect = label ? label.getBoundingClientRect() : null;
              const iRect = input ? input.getBoundingClientRect() : null;
              let hits = 0;
              if (select && sRect && sRect.width > 0 && sRect.height > 0) {
                const xs = [sRect.left + sRect.width * 0.2, sRect.left + sRect.width * 0.5, sRect.left + sRect.width * 0.8];
                const ys = [sRect.top + sRect.height * 0.25, sRect.top + sRect.height * 0.5, sRect.top + sRect.height * 0.75];
                for (const x of xs) {
                  for (const y of ys) {
                    const top = document.elementFromPoint(x, y);
                    if (top && (top === select || select.contains(top))) hits++;
                  }
                }
              }
              return {
                selectedProjectId: select ? select.value : '',
                optionCount: select ? select.options.length : 0,
                optionTexts: select ? Array.from(select.options).map(o => o.textContent || '') : [],
                docScrollWidth: document.documentElement.scrollWidth,
                headerScrollWidth: header ? header.scrollWidth : -1,
                headerClientWidth: header ? header.clientWidth : -1,
                scrollX: Math.round(window.scrollX || 0),
                labelRect: lRect ? { left: Math.round(lRect.left), right: Math.round(lRect.right), width: Math.round(lRect.width) } : null,
                selectRect: sRect ? { left: Math.round(sRect.left), right: Math.round(sRect.right), width: Math.round(sRect.width) } : null,
                inputRect: iRect ? { left: Math.round(iRect.left), right: Math.round(iRect.right), width: Math.round(iRect.width) } : null,
                selectFitsViewportX: !!(sRect && sRect.left >= -1 && sRect.right <= window.innerWidth + 1),
                labelFitsViewportX: !!(lRect && lRect.left >= -1 && lRect.right <= window.innerWidth + 1),
                selectHits: hits,
                selectTotalProbes: 9,
              };
            }"""
        )

    # 1) Initial state: short project selected while long schema-valid project is an UNSELECTED option
    unselected_long_state = measure_selector_state()

    # 2) Select the long-name project via the native <select> control
    page.locator('[data-testid="project-selector"]').select_option(PROJECT_ID_02)
    page.wait_for_function(
        f"() => document.querySelector('[data-testid=\"project-selector\"]')?.value === '{PROJECT_ID_02}'",
        timeout=5000,
    )
    page.wait_for_timeout(80)
    selected_long_state = measure_selector_state()

    # 3) Restore the short project via direct ID entry + Enter
    direct_input = page.locator('[data-testid="direct-project-input"]')
    direct_input.fill(PROJECT_ID)
    direct_input.press("Enter")
    page.wait_for_function(
        f"() => document.querySelector('[data-testid=\"project-selector\"]')?.value === '{PROJECT_ID}'",
        timeout=5000,
    )
    page.wait_for_timeout(80)
    restored_direct_id_state = measure_selector_state()
    direct_input.fill("")

    return {
        "longOptionDisplayName": LONG_PROJECT_NAME,
        "unselectedLongOptionState": unselected_long_state,
        "selectedLongOptionState": selected_long_state,
        "restoredViaDirectIdEntryState": restored_direct_id_state,
    }


def _verify_keyboard_reachability_at_390(page: Page) -> dict[str, Any]:
    page.set_viewport_size({"width": 390, "height": 844})
    page.wait_for_timeout(120)
    # Start cleanly on Dashboard with nav at scrollLeft=0; do NOT manually scroll nav before Tab assertions
    page.locator('[data-testid="header-tab-dashboard"]').click()
    page.evaluate(
        """() => {
          const nav = document.querySelector('header nav');
          if (nav) nav.scrollLeft = 0;
          window.scrollTo(0, 0);
          if (document.activeElement instanceof HTMLElement) {
            document.activeElement.blur();
          }
        }"""
    )

    def inspect_active_element() -> dict[str, Any] | None:
        return page.evaluate(
            """() => {
              const el = document.activeElement;
              if (!el) return null;
              const header = document.querySelector('header');
              const nav = header ? header.querySelector('nav') : null;
              const inHeader = !!(header && header.contains(el));
              const inNav = !!(nav && nav.contains(el));
              const testId = el.getAttribute('data-testid') || '';
              const aria = el.getAttribute('aria-label') || '';
              const text = (el.textContent || '').trim();
              const r = el.getBoundingClientRect();
              const nr = nav ? nav.getBoundingClientRect() : null;
              const cs = getComputedStyle(el);
              const outlineStyle = cs.outlineStyle || 'none';
              const outlineWidth = parseFloat(cs.outlineWidth || '0') || 0;
              const outlineOffset = parseFloat(cs.outlineOffset || '0') || 0;
              const focusExtent = outlineStyle !== 'none' ? outlineWidth + Math.max(0, outlineOffset) : 0;

              // 9-point hit test including explicit center and right-side probes
              const xs = [r.left + r.width * 0.2, r.left + r.width * 0.5, r.left + r.width * 0.8];
              const ys = [r.top + r.height * 0.25, r.top + r.height * 0.5, r.top + r.height * 0.75];
              let hits = 0;
              let centerHit = false;
              let rightHits = 0;
              for (let xi = 0; xi < xs.length; xi++) {
                for (let yi = 0; yi < ys.length; yi++) {
                  const top = document.elementFromPoint(xs[xi], ys[yi]);
                  const ok = !!(top && (top === el || el.contains(top)));
                  if (ok) {
                    hits++;
                    if (xi === 1 && yi === 1) centerHit = true;
                    if (xi === 2) rightHits++;
                  }
                }
              }

              let tag = '';
              if (testId.startsWith('header-tab-')) tag = testId.replace('header-', '');
              else if (aria === 'Web Desktop으로 전환') tag = 'web-desktop';
              else if (aria === '테마 전환') tag = 'theme-toggle';
              else if (inHeader && text.includes('로그아웃')) tag = 'logout';

              const fitsViewportX = r.left >= -0.5 && r.right <= window.innerWidth + 0.5;
              const fitsNav = !inNav || !nr ? true : (
                r.left >= nr.left - 0.5 &&
                r.right <= nr.right + 0.5 &&
                r.top >= nr.top - 0.5 &&
                r.bottom <= nr.bottom + 0.5
              );
              const focusIndicatorVisible = outlineStyle !== 'none' && outlineWidth >= 1;
              const focusIndicatorFitsNav = !inNav || !nr ? true : (
                (r.left - focusExtent) >= nr.left - 0.5 &&
                (r.right + focusExtent) <= nr.right + 0.5 &&
                (r.top - focusExtent) >= nr.top - 0.5 &&
                (r.bottom + focusExtent) <= nr.bottom + 0.5
              );
              const focusIndicatorFitsViewportX = (
                (r.left - focusExtent) >= -0.5 &&
                (r.right + focusExtent) <= window.innerWidth + 0.5
              );

              return {
                inHeader,
                inNav,
                tag,
                testId,
                left: Math.round(r.left * 100) / 100,
                right: Math.round(r.right * 100) / 100,
                top: Math.round(r.top * 100) / 100,
                bottom: Math.round(r.bottom * 100) / 100,
                navLeft: nr ? Math.round(nr.left * 100) / 100 : null,
                navRight: nr ? Math.round(nr.right * 100) / 100 : null,
                navTop: nr ? Math.round(nr.top * 100) / 100 : null,
                navBottom: nr ? Math.round(nr.bottom * 100) / 100 : null,
                outlineStyle,
                outlineWidth,
                outlineOffset,
                focusExtent,
                focusIndicatorVisible,
                fitsViewportX,
                fitsNav,
                focusIndicatorFitsNav,
                focusIndicatorFitsViewportX,
                hits,
                totalProbes: 9,
                centerHit,
                rightHits,
                scrollX: Math.round(window.scrollX || 0),
                ariaCurrent: el.getAttribute('aria-current'),
              };
            }"""
        )

    reached: list[dict[str, Any]] = []
    nav_tab_checks: list[dict[str, Any]] = []
    seen_targets: set[str] = set()
    expected_nav_tags = [f"tab-{tab_id}" for tab_id in EXPECTED_NAV_TABS]
    required_targets = set(expected_nav_tags) | {"logout", "web-desktop", "theme-toggle"}

    terminal_before_enter_immediate: dict[str, Any] | None = None
    terminal_before_enter_after_350ms: dict[str, Any] | None = None
    terminal_enter_activation: dict[str, Any] = {}

    for step in range(45):
        page.keyboard.press("Tab")
        info = inspect_active_element()
        if not info:
            continue
        if info["tag"] and info["tag"] not in seen_targets:
            seen_targets.add(info["tag"])
            entry = {"step": step + 1, **info}
            reached.append(entry)
            if info["inNav"]:
                nav_tab_checks.append(entry)

            # Codex finding 2 regression: when ordinary Tab reaches Terminal, verify immediate
            # AND +350ms visibility + focus ring BEFORE pressing Enter (zero manual scroll)
            if info["testId"] == "header-tab-terminal":
                terminal_before_enter_immediate = entry
                page.wait_for_timeout(350)
                terminal_before_enter_after_350ms = inspect_active_element()
                page.keyboard.press("Enter")
                page.locator('[data-testid="terminal-no-workspace-notice"]').wait_for(state="visible", timeout=10000)
                terminal_enter_activation = page.evaluate(
                    """() => {
                      const btn = document.querySelector('[data-testid="header-tab-terminal"]');
                      const header = document.querySelector('header');
                      return {
                        activatedViaEnter: true,
                        ariaCurrent: btn ? btn.getAttribute('aria-current') : null,
                        noticeVisible: !!document.querySelector('[data-testid="terminal-no-workspace-notice"]'),
                        headerScrollWidth: header ? header.scrollWidth : -1,
                        headerClientWidth: header ? header.clientWidth : -1,
                        docScrollWidth: document.documentElement.scrollWidth,
                        scrollX: Math.round(window.scrollX || 0),
                      };
                    }"""
                )
        if required_targets.issubset(seen_targets):
            break

    # Backward Shift+Tab check from last nav tab back toward Terminal & Dashboard
    page.locator('[data-testid="header-tab-login"]').focus()
    backward_checks: list[dict[str, Any]] = []
    for _ in range(len(EXPECTED_NAV_TABS) - 1):
        page.keyboard.press("Shift+Tab")
        info = inspect_active_element()
        if info and info["inNav"]:
            backward_checks.append(info)
            if info["testId"] == "header-tab-dashboard":
                break

    # Return to Dashboard before Fabric / Theme / Desktop keyboard activation checks
    page.locator('[data-testid="header-tab-dashboard"]').click()

    # 1) Activate Fabric tab via focus + Enter
    fabric_btn = page.locator('[data-testid="header-tab-fabric"]')
    fabric_btn.focus()
    page.keyboard.press("Enter")
    page.locator('[data-testid="fabric-disclaimer-banner"]').wait_for(state="visible", timeout=10000)
    fabric_metrics = page.evaluate(
        """() => {
          const header = document.querySelector('header');
          return {
            fabricTabDocScrollWidthAt390: document.documentElement.scrollWidth,
            fabricTabHeaderScrollWidthAt390: header ? header.scrollWidth : -1,
            fabricTabHeaderClientWidthAt390: header ? header.clientWidth : -1,
          };
        }"""
    )

    # 2) Activate Theme toggle via focus + Enter (dark -> light -> dark)
    theme_btn = page.locator('button[aria-label="테마 전환"]')
    theme_btn.focus()
    page.keyboard.press("Enter")
    page.wait_for_function("() => document.documentElement.getAttribute('data-theme') === 'light'", timeout=5000)
    theme_btn.focus()
    page.keyboard.press("Enter")
    page.wait_for_function("() => document.documentElement.getAttribute('data-theme') === 'dark'", timeout=5000)

    # 3) Activate Web Desktop switcher via focus + Enter and return to Portal
    desktop_btn = page.locator('button[aria-label="Web Desktop으로 전환"]')
    desktop_btn.focus()
    page.keyboard.press("Enter")
    page.locator('[data-testid="desktop-mode-switcher"]').wait_for(state="visible", timeout=10000)
    page.locator('[data-testid="desktop-mode-switcher"]').click()
    page.locator('[data-testid="header-tab-dashboard"]').wait_for(state="visible", timeout=10000)

    all_nav_tabs_in_view_and_unclipped = (
        len(nav_tab_checks) == len(EXPECTED_NAV_TABS)
        and all(
            item["fitsViewportX"]
            and item["fitsNav"]
            and item["focusIndicatorVisible"]
            and item["focusIndicatorFitsNav"]
            and item["focusIndicatorFitsViewportX"]
            and item["hits"] == 9
            and item["centerHit"]
            and item["rightHits"] == 3
            and item["scrollX"] == 0
            for item in nav_tab_checks
        )
    )
    all_backward_nav_tabs_in_view = (
        len(backward_checks) == len(EXPECTED_NAV_TABS) - 1
        and all(
            item["fitsViewportX"]
            and item["fitsNav"]
            and item["focusIndicatorVisible"]
            and item["focusIndicatorFitsNav"]
            and item["hits"] == 9
            and item["scrollX"] == 0
            for item in backward_checks
        )
    )

    return {
        "requiredTargets": sorted(required_targets),
        "reachedTargets": sorted(seen_targets),
        "allRequiredReachedViaTab": required_targets.issubset(seen_targets),
        "navTabCountChecked": len(nav_tab_checks),
        "allNavTabsInViewAndUnclipped": all_nav_tabs_in_view_and_unclipped,
        "allBackwardNavTabsInView": all_backward_nav_tabs_in_view,
        "navTabChecks": nav_tab_checks,
        "terminalBeforeEnterImmediate": terminal_before_enter_immediate,
        "terminalBeforeEnterAfter350ms": terminal_before_enter_after_350ms,
        "terminalEnterActivation": terminal_enter_activation,
        "reachedDetails": reached,
        "allReachedFitWithin390": all(
            item["fitsViewportX"] and item["fitsNav"] and item["scrollX"] == 0 for item in reached
        ),
        "fabricTabActivatedAt390": True,
        **fabric_metrics,
        "themeToggleActivatedViaKeyboard": True,
        "webDesktopSwitchActivatedViaKeyboard": True,
    }


def _measure_header_contrast(page: Page) -> dict[str, Any]:
    selectors = [
        'header [data-testid="header-tab-dashboard"]',
        'header button[aria-label="Web Desktop으로 전환"]',
        'header button[aria-label="테마 전환"]',
    ]

    def sample() -> list[dict[str, Any]]:
        return page.evaluate(
            """(selectors) => {
              function parseRgb(str) {
                const m = str && str.match(/rgba?\\((\\d+),\\s*(\\d+),\\s*(\\d+)(?:,\\s*([\\d.]+))?\\)/);
                if (!m) return null;
                return { r: +m[1], g: +m[2], b: +m[3], a: m[4] === undefined ? 1 : +m[4] };
              }
              function effectiveBg(el) {
                let cur = el;
                while (cur) {
                  const c = parseRgb(getComputedStyle(cur).backgroundColor);
                  if (c && c.a > 0.05) return c;
                  cur = cur.parentElement;
                }
                return { r: 255, g: 255, b: 255, a: 1 };
              }
              function lum(c) {
                const ch = [c.r, c.g, c.b].map(v => {
                  const n = v / 255;
                  return n <= 0.04045 ? n / 12.92 : Math.pow((n + 0.055) / 1.055, 2.4);
                });
                return 0.2126 * ch[0] + 0.7152 * ch[1] + 0.0722 * ch[2];
              }
              function ratio(c1, c2) {
                const l1 = lum(c1), l2 = lum(c2);
                return Math.round(((Math.max(l1, l2) + 0.05) / (Math.min(l1, l2) + 0.05)) * 100) / 100;
              }
              return selectors.map(sel => {
                const el = document.querySelector(sel);
                if (!el) return { selector: sel, found: false, contrastRatio: 0 };
                const cs = getComputedStyle(el);
                const fg = parseRgb(cs.color);
                const bg = effectiveBg(el);
                return { selector: sel, found: true, fg: cs.color, bg: `rgb(${bg.r}, ${bg.g}, ${bg.b})`, contrastRatio: ratio(fg, bg) };
              });
            }""",
            selectors,
        )

    dark = sample()
    page.locator('button[aria-label="테마 전환"]').click()
    page.wait_for_function("() => document.documentElement.getAttribute('data-theme') === 'light'", timeout=5000)
    page.wait_for_timeout(300)
    light = sample()
    page.locator('button[aria-label="테마 전환"]').click()
    page.wait_for_function("() => document.documentElement.getAttribute('data-theme') === 'dark'", timeout=5000)
    page.wait_for_timeout(300)
    return {
        "darkMinRatio": min(r["contrastRatio"] for r in dark),
        "lightMinRatio": min(r["contrastRatio"] for r in light),
        "darkSamples": dark,
        "lightSamples": light,
    }


def run_verification(
    report_only: bool = False,
    require_fabric_doc_fit_390: bool = False,
    run_context: str = "",
) -> dict[str, Any]:
    provenance = _git_provenance(run_context)
    now_utc = datetime.datetime.now(datetime.timezone.utc)
    fixtures, validated_schemas = _build_fixtures(now_utc)

    port = _free_port()
    base_url = f"http://127.0.0.1:{port}"
    vite_proc = start_vite(WEB_DIR, port)

    healthz_violations: list[dict[str, Any]] = []
    console_errors: list[str] = []
    page_errors: list[str] = []
    viewport_results: dict[str, Any] = {}
    project_selector_390: dict[str, Any] = {}
    keyboard_390: dict[str, Any] = {}
    contrast: dict[str, Any] = {}

    try:
        _wait_http(f"{base_url}/index.html", timeout_s=45.0)
        with sync_playwright() as p:
            browser = _launch_browser(p)
            context = browser.new_context(viewport={"width": 1440, "height": 900})
            page = context.new_page()
            page.on("console", lambda msg: console_errors.append(msg.text) if msg.type == "error" else None)
            page.on("pageerror", lambda err: page_errors.append(str(err)))

            _install_routes(page, fixtures)
            _install_local_gateway_healthz_route(page, base_url, healthz_violations)
            _authenticate(page, base_url)

            for vw, vh in [(390, 844), (768, 1024), (1280, 800), (1440, 900)]:
                metrics = _inspect_header_viewport(page, vw, vh)
                viewport_results[f"{vw}x{vh}"] = metrics
                if not report_only:
                    assert metrics["headerScrollWidth"] <= metrics["headerClientWidth"] + 1, (
                        f"Header overflow at {vw}x{vh}: {metrics}"
                    )
                    assert metrics["headerRight"] <= vw + 1, f"Header right exceeds {vw}: {metrics}"
                    assert metrics["docScrollWidth"] <= vw + 1, f"Document overflow at {vw}x{vh}: {metrics}"
                    assert metrics["scrollX"] == 0, f"Horizontal scroll at {vw}x{vh}: {metrics}"
                    for cname, cdata in metrics["controls"].items():
                        assert cdata.get("found") and cdata.get("fitsViewportX") and cdata.get("hits") == 9, (
                            f"Control {cname} failed visibility/hit check at {vw}x{vh}: {cdata}"
                        )

            project_selector_390 = _verify_project_selector_long_option_at_390(page)
            user_label_dom_390 = page.evaluate(
                """() => {
                  const rawHex = 'a'.repeat(64);
                  const rawSub = 'oidc:' + rawHex;
                  const expected = '사용자 (aaaaaaaa…)';
                  const header = document.querySelector('header');
                  const userSpan = header ? header.querySelector('span[title="' + expected + '"]') : null;
                  const cs = userSpan ? getComputedStyle(userSpan) : null;
                  let rawInAttrs = false;
                  for (const el of Array.from(document.querySelectorAll('*'))) {
                    for (const attr of Array.from(el.attributes)) {
                      if (attr.value.includes(rawSub) || attr.value.includes(rawHex)) {
                        rawInAttrs = true;
                        break;
                      }
                    }
                    if (rawInAttrs) break;
                  }
                  const bodyText = document.body?.innerText || '';
                  const headerHtml = header?.outerHTML || '';
                  return {
                    expectedFormattedLabel: expected,
                    spanFound: Boolean(userSpan),
                    spanTitle: userSpan?.getAttribute('title') || null,
                    spanText: (userSpan?.textContent || '').trim(),
                    ellipsisStyle: cs ? {
                      maxWidth: cs.maxWidth,
                      overflow: cs.overflow,
                      textOverflow: cs.textOverflow,
                      whiteSpace: cs.whiteSpace,
                    } : null,
                    rawSubjectAbsentFromText: !bodyText.includes(rawSub) && !bodyText.includes(rawHex),
                    rawSubjectAbsentFromAttributes: !rawInAttrs,
                    rawSubjectAbsentFromHeaderHtml: !headerHtml.includes(rawSub) && !headerHtml.includes(rawHex),
                  };
                }"""
            )
            if not report_only:
                assert (
                    user_label_dom_390["spanFound"]
                    and user_label_dom_390["spanTitle"] == "사용자 (aaaaaaaa…)"
                    and "사용자 (aaaaaaaa…)" in user_label_dom_390["spanText"]
                    and user_label_dom_390["ellipsisStyle"]["textOverflow"] == "ellipsis"
                    and user_label_dom_390["ellipsisStyle"]["overflow"] == "hidden"
                    and user_label_dom_390["ellipsisStyle"]["maxWidth"] == "180px"
                    and user_label_dom_390["rawSubjectAbsentFromText"]
                    and user_label_dom_390["rawSubjectAbsentFromAttributes"]
                    and user_label_dom_390["rawSubjectAbsentFromHeaderHtml"]
                ), f"User label formatting or raw subject leak at 390px: {user_label_dom_390}"
            if not report_only:
                u = project_selector_390["unselectedLongOptionState"]
                s = project_selector_390["selectedLongOptionState"]
                r = project_selector_390["restoredViaDirectIdEntryState"]
                assert u["selectedProjectId"] == PROJECT_ID and u["docScrollWidth"] <= 391 and u["selectFitsViewportX"] and u["labelFitsViewportX"] and u["selectHits"] == 9 and u["scrollX"] == 0, (
                    f"Unselected long project option overflow at 390px: {u}"
                )
                assert s["selectedProjectId"] == PROJECT_ID_02 and s["docScrollWidth"] <= 391 and s["selectFitsViewportX"] and s["labelFitsViewportX"] and s["selectHits"] == 9 and s["scrollX"] == 0, (
                    f"Selected long project option overflow at 390px: {s}"
                )
                assert r["selectedProjectId"] == PROJECT_ID and r["docScrollWidth"] <= 391 and r["scrollX"] == 0, (
                    f"Direct ID restore failed at 390px: {r}"
                )

            keyboard_390 = _verify_keyboard_reachability_at_390(page)
            if not report_only:
                assert keyboard_390["allRequiredReachedViaTab"], f"Tab reachability failed: {keyboard_390}"
                assert keyboard_390["allNavTabsInViewAndUnclipped"], f"Nav tab or focus ring clipped during ordinary Tab: {keyboard_390}"
                assert keyboard_390["allBackwardNavTabsInView"], f"Nav tab clipped during Shift+Tab: {keyboard_390}"
                t_after = keyboard_390["terminalBeforeEnterAfter350ms"]
                assert t_after and t_after["fitsNav"] and t_after["focusIndicatorVisible"] and t_after["focusIndicatorFitsNav"] and t_after["hits"] == 9 and t_after["centerHit"] and t_after["rightHits"] == 3, (
                    f"Terminal button or focus ring clipped after 350ms before Enter: {t_after}"
                )
                t_act = keyboard_390["terminalEnterActivation"]
                assert t_act.get("activatedViaEnter") and t_act.get("ariaCurrent") == "page" and t_act.get("noticeVisible"), (
                    f"Terminal Enter activation failed: {t_act}"
                )
                assert keyboard_390["allReachedFitWithin390"], f"Focused controls clipped at 390px: {keyboard_390}"
                assert keyboard_390["fabricTabHeaderScrollWidthAt390"] <= keyboard_390["fabricTabHeaderClientWidthAt390"] + 1, (
                    f"Header overflow on Fabric tab at 390px: {keyboard_390}"
                )
                if require_fabric_doc_fit_390:
                    assert keyboard_390["fabricTabDocScrollWidthAt390"] <= 391, (
                        f"Fabric tab doc overflow at 390px (combined tree): {keyboard_390}"
                    )

            page.set_viewport_size({"width": 1280, "height": 800})
            contrast = _measure_header_contrast(page)
            if not report_only:
                assert contrast["darkMinRatio"] >= 4.5 and contrast["lightMinRatio"] >= 4.5, (
                    f"Contrast below 4.5:1: {contrast}"
                )
            context.close()
            browser.close()
    finally:
        stop_vite(vite_proc)

    if not report_only:
        _assert_no_unexpected_gateway_healthz_requests(healthz_violations)
        assert len(console_errors) == 0, f"Console errors: {console_errors}"
        assert len(page_errors) == 0, f"Page errors: {page_errors}"

    return {
        "schemaVersion": "1.0.0",
        "scope": "shared-portal-header-390px-responsive-a11y",
        "generatedAtUtc": datetime.datetime.now(datetime.timezone.utc).isoformat(),
        "status": "REPORT_ONLY" if report_only else "PASS_MOCK_CONTRACT_BROWSER_VERIFICATION",
        "mockContractOnly": True,
        "realUserOrHardwareAcceptance": False,
        "provenance": provenance,
        "validatedSchemas": validated_schemas,
        "unexpectedGatewayHealthzRequests": healthz_violations,
        "consoleErrors": console_errors,
        "pageErrors": page_errors,
        "results": {
            "viewportMatrix": viewport_results,
            "userLabelFormatting390": user_label_dom_390,
            "projectSelectorLongOption390": project_selector_390,
            "keyboardReachability390": keyboard_390,
            "themeContrast": contrast,
        },
        "outstandingManualChecks": [
            "Independent Codex code and browser review before integration merge.",
            "Landing alongside PR #419 and PR #420 by the integration owner and live device accessibility verification.",
        ],
    }


def main() -> int:
    parser = argparse.ArgumentParser(description="Verify shared Classic Portal Header responsiveness and keyboard reachability.")
    parser.add_argument("--output", type=str, default="", help="Optional JSON path to write evidence report.")
    parser.add_argument("--report-only", action="store_true", help="Record metrics without failing assertions (baseline repro).")
    parser.add_argument(
        "--require-fabric-doc-fit-390",
        action="store_true",
        help="Assert full document scrollWidth <= 390 on Fabric tab too (requires PR #420 ResourceExplorer responsive fix).",
    )
    parser.add_argument("--run-context", type=str, default="", help="Optional run context label.")
    args = parser.parse_args()

    report = run_verification(
        report_only=args.report_only,
        require_fabric_doc_fit_390=args.require_fabric_doc_fit_390,
        run_context=args.run_context,
    )
    serialized = json.dumps(report, ensure_ascii=False, indent=2)
    if args.output:
        out_path = Path(args.output)
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_text(serialized + "\n", encoding="utf-8")
        print(f"Wrote portal header browser evidence to {out_path}")
    else:
        print(serialized)
    return 0


if __name__ == "__main__":
    sys.exit(main())
