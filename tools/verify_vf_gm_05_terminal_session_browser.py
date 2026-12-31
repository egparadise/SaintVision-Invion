#!/usr/bin/env python3
"""
VF-GM-05 Terminal/IDE/PowerShell/Bash Session UX Product-Entry Browser Verifier.

Exercises the actual Vite product entry point (apps/web/index.html -> main.tsx -> App.tsx
-> Web Desktop -> Terminal / TerminalSessionView + WebTerminal + TerminalSessionStatusPanel)
authenticated via the canonical OAuth PKCE callback with Draft 2020-12 JSON-Schema-validated
PTY ticket, WebSocket inv-terminal-v1 frames, and shell fixtures.

Verifies all registry criteria plus all four independent review (302fbc97) regressions:
  1. Initial missing-command guard (0 ticket POSTs on mount), eligible PowerShell node binding,
     disabled/draining node guard in new-session selector, and PTY <-> Monaco IDE mode switching.
  2. Finding 4 (UUID validation on Enter & every commit path):
     - Typing 35-character truncated UUID + pressing Enter -> 0 POSTs + role="alert" validation message.
     - Submitting malformed non-UUID + pressing Enter -> 0 POSTs + validation message.
     - Completing full 36-char canonical UUID -> validation clears + exactly 1 schema-valid POST.
  3. Finding 1 (Expiry on arrival):
     - Ticket #1 arrives with expiresAt 5 seconds in the past -> 0 WebSocket connections attempted,
       status stays (disconnected), terminal-ticket-expired-alert (role="alert") visible,
       reconnect button issues fresh Ticket #2.
  4. Finding 2 (Connection status precedes confirmation):
     - Ticket #2 upgrades WebSocket, sends canonical { ticket }, and server holds all frames >= 750ms ->
       status remains (connecting), terminal-command-input is disabled, no premature connected prompt.
     - Server releases empty-text confirming TerminalBrowserOutput (text="") for issued sessionId ->
       transitions to (connected) and enables input.
     - Server emits cursor=24 output -> interactive command sends schema-valid TerminalFrameInput
       (cursor=24, sequence=1, 64-hex nonce) -> server replies cursor=48. Zero credential leaks.
  5. Reconnect, Live TTL Expiry & RFC 9457 Permission E2E:
     - Active WS 4403 close -> role="alert" diagnostic + offline cmd rejection -> reconnect Ticket #3
       (550ms live TTL, confirmed at once) -> the open session outlives its spent ticket -> reconnect
       Ticket #4 (550ms live TTL, confirmation held) -> countdown expires before confirmation ->
       reconnect Ticket #5 -> 409 RES-0007 -> 403 AUTH-0030 (clears stale sessionId) -> 403 AUTH-0070 ->
       Ticket #6 recovery to (connected).
  6. Finding 3 (Node/workspace binding across BOTH async loading orders, selection change & disabled default):
     - Order 1 (nodes first -> UUID entered -> Linux ready workspace with toolName=bash released):
       0 POSTs before workspace arrives, then resolves to Node-02-LinuxGPU + BASH + Linux workspace;
       selection change after Windows ready workspace arrives rebinds to Node-01-WinMain + POWERSHELL + Windows workspace.
     - Order 2 (workspaces first -> nodes second):
       immediately resolves to Node-02-LinuxGPU + BASH + Linux workspace without Windows fallback.
     - Disabled default (all nodes draining + ready workspace):
       shows unavailable state and sends 0 ticket POSTs even with complete UUID.
  7. Dark/Light WCAG 2.2 AA contrast (>= 4.5:1) and responsive fit (1280x800, 1440x900, 390x844
     + optional --require-mobile-desktop-window-fit) with zero pageerrors.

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
from typing import TYPE_CHECKING, Any

from jsonschema import Draft202012Validator
from referencing import Registry, Resource

if TYPE_CHECKING:
    from playwright.sync_api import Browser, Page, Route, WebSocketRoute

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

PROJECT_ID = "prj_01JVFGM0500000000000000001"
TENANT_ID = "ten_01JVFGM0500000000000000001"
WORKSPACE_WIN_ID = "wsp_01JVFGM0500000000000000001"
WORKSPACE_LIN_ID = "wsp_01JVFGM0500000000000000002"
NODE_WIN_ID = "nod_01JVFGM0500000000000000001"
NODE_LIN_ID = "nod_01JVFGM0500000000000000002"
NODE_DRAIN_ID = "nod_01JVFGM0500000000000000003"
COMMAND_ID = "22222222-2222-4222-8222-222222222222"
TRACE_ID = "0123456789abcdef0123456789abcdef"

SESSION_IDS = [
    "33333333-3333-4333-8333-333333333331",
    "33333333-3333-4333-8333-333333333332",
    "33333333-3333-4333-8333-333333333333",
    "33333333-3333-4333-8333-333333333334",
    "33333333-3333-4333-8333-333333333335",
    "33333333-3333-4333-8333-333333333336",
]
TICKETS = [
    "a" * 63 + "1",
    "b" * 63 + "2",
    "c" * 63 + "3",
    "d" * 63 + "4",
    "e" * 63 + "5",
    "f" * 63 + "6",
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
        "productEntryPath": (
            "apps/web/index.html -> apps/web/src/main.tsx -> apps/web/src/app/App.tsx "
            "-> DesktopShell -> TerminalSessionView + WebTerminal + TerminalSessionStatusPanel"
        ),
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
        target = {
            "$schema": "https://json-schema.org/draft/2020-12/schema",
            "$ref": f"{schema_file.as_uri()}#/$defs/{def_name}",
        }
        label = f"{schema_file.relative_to(ROOT).as_posix()}#/$defs/{def_name}"
    else:
        target = schema_data
        label = schema_file.relative_to(ROOT).as_posix()
    validator = Draft202012Validator(target, registry=registry)
    errors = sorted(validator.iter_errors(payload), key=lambda e: list(e.path))
    if errors:
        msgs = "; ".join(f"{'.'.join(str(x) for x in e.path) or '<root>'}: {e.message}" for e in errors[:5])
        raise AssertionError(f"Schema validation failed for {label}: {msgs}")
    return label


def _iso_utc(dt_obj: datetime.datetime) -> str:
    return dt_obj.astimezone(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%fZ")


def _problem(status: int, code: str, category: str, detail: str, retryable: bool = False) -> dict[str, Any]:
    return {
        "type": "about:blank",
        "title": "Conflict" if status == 409 else ("Service Unavailable" if status >= 500 else "Forbidden"),
        "status": status,
        "code": code,
        "category": category,
        "detail": detail,
        "retryable": retryable,
        "traceId": TRACE_ID,
        "causeRef": None,
        "evidenceId": None,
    }


def _make_jwt() -> str:
    header = base64.urlsafe_b64encode(json.dumps({"alg": "HS256", "typ": "JWT"}).encode()).decode().rstrip("=")
    now = int(time.time())
    payload = (
        base64.urlsafe_b64encode(
            json.dumps(
                {
                    "sub": "usr_vfgm05_operator",
                    "role": "operator",
                    "tenantId": TENANT_ID,
                    "iat": now,
                    "exp": now + 3600,
                }
            ).encode()
        )
        .decode()
        .rstrip("=")
    )
    return f"{header}.{payload}.vfgm05-synthetic-sig"


def _build_fixtures(registry: Registry) -> dict[str, Any]:
    now_utc = datetime.datetime.now(datetime.timezone.utc)
    hb = _iso_utc(now_utc - datetime.timedelta(seconds=3))
    enrolled = _iso_utc(now_utc - datetime.timedelta(days=2))
    earliest = now_utc.replace(microsecond=0) + datetime.timedelta(days=30)
    renewal_starts = earliest - datetime.timedelta(days=2)

    projects = {
        "projects": [
            {
                "projectId": PROJECT_ID,
                "code": "vfgm05-terminal",
                "displayName": "VF-GM-05 Terminal & IDE Fleet",
                "status": "active",
                "memberCount": 2,
                "createdAt": enrolled,
                "kernelLinked": True,
                "kernelEnabled": True,
                "kernelNote": "Synthetic project for VF-GM-05 Terminal/IDE verification.",
                "roleCode": "owner",
                "canRequest": True,
                "canApprove": True,
            }
        ],
        "count": 1,
    }
    nodes = {
        "items": [
            {
                "nodeId": NODE_WIN_ID,
                "hostname": "Node-01-WinMain",
                "osType": "windows",
                "osVersion": "Windows 11 Pro",
                "agentVersion": "0.1.0",
                "status": "active",
                "enrolledAt": enrolled,
                "lastHeartbeatAt": hb,
                "heartbeatSequence": 25,
                "labels": {"pool": "win-main"},
            },
            {
                "nodeId": NODE_LIN_ID,
                "hostname": "Node-02-LinuxGPU",
                "osType": "linux",
                "osVersion": "Ubuntu 24.04",
                "agentVersion": "0.1.0",
                "status": "active",
                "enrolledAt": enrolled,
                "lastHeartbeatAt": hb,
                "heartbeatSequence": 24,
                "labels": {"pool": "linux-gpu"},
            },
            {
                "nodeId": NODE_DRAIN_ID,
                "hostname": "Node-03-Draining",
                "osType": "linux",
                "osVersion": "Ubuntu 24.04",
                "agentVersion": "0.1.0",
                "status": "draining",
                "enrolledAt": enrolled,
                "lastHeartbeatAt": hb,
                "heartbeatSequence": 23,
                "labels": {"pool": "drain"},
            },
        ],
        "nextCursor": None,
    }
    nodes_all_draining = {
        "items": [
            {**nodes["items"][0], "status": "draining"},
            {**nodes["items"][1], "status": "draining"},
        ],
        "nextCursor": None,
    }
    nodes_judged_unavailable = {
        "items": [
            {
                **nodes["items"][1],
                "status": "lost",
                "labels": {"pool": "linux-gpu", "availabilityReason": "heartbeat-stale"},
            },
        ],
        "nextCursor": None,
    }
    win_ws = {
        "workspaceId": WORKSPACE_WIN_ID,
        "projectId": PROJECT_ID,
        "name": "cxr-dev-workspace",
        "status": "ready",
        "nodeId": NODE_WIN_ID,
        "toolName": "powershell",
        "createdAt": enrolled,
        "allowedNext": ["suspended", "deleting"],
    }
    lin_ws = {
        "workspaceId": WORKSPACE_LIN_ID,
        "projectId": PROJECT_ID,
        "name": "gpu-bash-workspace",
        "status": "ready",
        "nodeId": NODE_LIN_ID,
        "toolName": "bash",
        "createdAt": enrolled,
        "allowedNext": ["suspended", "deleting"],
    }
    workspaces_win = {"projectId": PROJECT_ID, "workspaces": [win_ws], "count": 1}
    workspaces_lin = {"projectId": PROJECT_ID, "workspaces": [lin_ws], "count": 1}
    workspaces_both = {"projectId": PROJECT_ID, "workspaces": [lin_ws, win_ws], "count": 2}
    runs = {"items": [], "nextCursor": None}
    certs = {
        "source": "execution-kernel",
        "scope": "project-node-certificates",
        "projectId": PROJECT_ID,
        "observedAt": _iso_utc(now_utc),
        "complete": True,
        "items": [
            {"nodeId": NODE_WIN_ID, "channelEnabled": True, "certificateNotAfter": _iso_utc(earliest)},
            {"nodeId": NODE_LIN_ID, "channelEnabled": True, "certificateNotAfter": _iso_utc(earliest)},
            {"nodeId": NODE_DRAIN_ID, "channelEnabled": True, "certificateNotAfter": _iso_utc(earliest)},
        ],
        "trust": {
            "state": "ok",
            "earliestCertificateNotAfter": _iso_utc(earliest),
            "renewalWindowStartsAt": _iso_utc(renewal_starts),
            "secondsUntilEarliestExpiry": int((earliest - now_utc.replace(microsecond=0)).total_seconds()),
        },
    }

    validated = [
        _validate_contract(registry, CONTRACTS_DIR / "project-list-response.schema.json", projects),
        _validate_contract(registry, CONTRACTS_DIR / "node-page-response.schema.json", nodes),
        _validate_contract(registry, CONTRACTS_DIR / "node-page-response.schema.json", nodes_all_draining),
        _validate_contract(registry, CONTRACTS_DIR / "node-page-response.schema.json", nodes_judged_unavailable),
        _validate_contract(registry, CONTRACTS_DIR / "project-workspaces-response.schema.json", workspaces_win),
        _validate_contract(registry, CONTRACTS_DIR / "project-workspaces-response.schema.json", workspaces_lin),
        _validate_contract(registry, CONTRACTS_DIR / "project-workspaces-response.schema.json", workspaces_both),
        _validate_contract(registry, CORE_SCHEMA_PATH, runs, "ControlRunPage"),
        _validate_contract(registry, CORE_SCHEMA_PATH, certs, "ProjectNodeCertificateObservationResponse"),
        _validate_contract(
            registry,
            CORE_SCHEMA_PATH,
            _problem(409, "RES-0007", "RES", "A terminal attachment is already active", True),
            "ProblemDetails",
        ),
        _validate_contract(
            registry,
            CORE_SCHEMA_PATH,
            _problem(403, "AUTH-0030", "AUTH", "Current project Node membership required", False),
            "ProblemDetails",
        ),
        _validate_contract(
            registry,
            CORE_SCHEMA_PATH,
            _problem(403, "AUTH-0070", "AUTH", "Terminal execution deadline reached", False),
            "ProblemDetails",
        ),
    ]

    return {
        "projects": projects,
        "nodes": nodes,
        "nodesAllDraining": nodes_all_draining,
        "nodesJudgedUnavailable": nodes_judged_unavailable,
        "workspacesWin": workspaces_win,
        "workspacesLin": workspaces_lin,
        "workspacesBoth": workspaces_both,
        "runs": runs,
        "certs": certs,
        "validatedSchemas": sorted(set(validated)),
    }


def _authenticate_and_open_terminal(page: Page, base_url: str, state_suffix: str = "01") -> None:
    cfg = {
        "clientId": "saintvision-vfgm05-check",
        "scope": "inv.api",
        "idpAuthorizeUrl": f"{base_url}/oauth/authorize",
        "idpTokenUrl": f"{base_url}/oauth/token",
        "redirectUri": f"{base_url}/callback",
    }
    tx = {
        "state": f"vfgm05-state-{state_suffix}",
        "verifier": "f" * 48,
        "createdAt": int(time.time() * 1000) - 1000,
        "redirectUri": f"{base_url}/callback",
        "config": cfg,
        "returnUrl": "/studio",
    }
    page.add_init_script(
        f"""
        window.__SAINTVISION_CONFIG__ = {json.dumps(cfg)};
        if (!sessionStorage.getItem('vfgm05_tx_seeded_{state_suffix}')) {{
          sessionStorage.setItem('saintvision.oauth.transaction', {json.dumps(json.dumps(tx))});
          sessionStorage.setItem('vfgm05_tx_seeded_{state_suffix}', '1');
        }}
        """
    )
    page.goto(
        f"{base_url}/callback?code=vfgm05-code-{state_suffix}&state=vfgm05-state-{state_suffix}",
        wait_until="domcontentloaded",
    )
    page.locator('button[aria-label="Web Desktop으로 전환"]').wait_for(state="visible", timeout=20000)
    page.locator('button[aria-label="Web Desktop으로 전환"]').click()
    page.locator('[data-testid="desktop-dock-tile-terminal"]').wait_for(state="visible", timeout=15000)
    page.locator('[data-testid="desktop-taskbar"] button:has([data-testid="desktop-dock-tile-terminal"])').click()
    page.locator('[data-testid="terminal-session-view-container"]').wait_for(state="visible", timeout=15000)


def _measure_root_fit(page: Page, width: int, height: int) -> dict[str, Any]:
    page.set_viewport_size({"width": width, "height": height})
    page.wait_for_function(f"() => window.innerWidth === {width}", timeout=5000)
    page.evaluate("() => new Promise((r) => requestAnimationFrame(() => requestAnimationFrame(r)))")
    page.wait_for_timeout(300)
    return page.evaluate(
        """() => {
          const root = document.querySelector('[data-testid="terminal-session-view-container"]');
          const term = document.querySelector('[data-testid="web-terminal-container"]');
          const win = root ? root.closest('[role="dialog"]') : null;
          const rRect = root ? root.getBoundingClientRect() : null;
          const tRect = term ? term.getBoundingClientRect() : null;
          const wRect = win ? win.getBoundingClientRect() : null;
          return {
            viewportWidth: window.innerWidth,
            viewportHeight: window.innerHeight,
            docScrollWidth: document.documentElement.scrollWidth,
            rootClientWidth: root ? root.clientWidth : 0,
            rootScrollWidth: root ? root.scrollWidth : 0,
            rootOverflowPx: root ? Math.max(0, root.scrollWidth - root.clientWidth) : 9999,
            terminalOverflowPx: term ? Math.max(0, term.scrollWidth - term.clientWidth) : 9999,
            rootRect: rRect ? { left: Math.round(rRect.left), right: Math.round(rRect.right), width: Math.round(rRect.width) } : null,
            terminalRect: tRect ? { left: Math.round(tRect.left), right: Math.round(tRect.right), width: Math.round(tRect.width) } : null,
            windowRect: wRect ? { left: Math.round(wRect.left), right: Math.round(wRect.right), width: Math.round(wRect.width) } : null,
          };
        }"""
    )


def _measure_contrast(page: Page) -> dict[str, Any]:
    return page.evaluate(
        """() => {
          function parseRgb(str) {
            const m = str && str.match(/rgba?\\((\\d+),\\s*(\\d+),\\s*(\\d+)(?:,\\s*([\\d.]+))?\\)/);
            if (!m) return null;
            return { r: +m[1], g: +m[2], b: +m[3], a: m[4] === undefined ? 1 : +m[4] };
          }
          function lum({ r, g, b }) {
            const c = [r, g, b].map((v) => {
              const s = v / 255;
              return s <= 0.03928 ? s / 12.92 : Math.pow((s + 0.055) / 1.055, 2.4);
            });
            return 0.2126 * c[0] + 0.7152 * c[1] + 0.0722 * c[2];
          }
          function ratio(fg, bg) {
            const l1 = lum(fg);
            const l2 = lum(bg);
            return (Math.max(l1, l2) + 0.05) / (Math.min(l1, l2) + 0.05);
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
          const root = document.querySelector('[data-testid="terminal-session-view-container"]');
          if (!root) return { checked: 0, minRatio: 0, failures: ['root-missing'] };
          const nodes = root.querySelectorAll('strong, span, button, code');
          let checked = 0;
          let minRatio = 99;
          const failures = [];
          for (const el of nodes) {
            const rect = el.getBoundingClientRect();
            if (rect.width === 0 || rect.height === 0) continue;
            if (el.getAttribute('aria-hidden') === 'true') continue;
            const text = (el.textContent || '').trim();
            if (!text) continue;
            const style = getComputedStyle(el);
            const fg = parseRgb(style.color);
            if (!fg) continue;
            const bg = effectiveBg(el);
            const r = ratio(fg, bg);
            checked += 1;
            if (r < minRatio) minRatio = r;
            const fontSize = parseFloat(style.fontSize || '14');
            const weight = parseInt(style.fontWeight || '400', 10);
            const minReq = (fontSize >= 18.66 && weight >= 700) || fontSize >= 24 ? 3.0 : 4.5;
            if (r < minReq) {
              failures.push({
                tag: el.tagName,
                testId: el.getAttribute('data-testid'),
                text: text.slice(0, 40),
                ratio: Number(r.toFixed(2)),
                required: minReq,
              });
            }
          }
          return {
            theme: document.documentElement.getAttribute('data-theme') || 'dark',
            checked,
            minRatio: Number(minRatio.toFixed(2)),
            failures,
          };
        }"""
    )


def _run_async_binding_regressions(
    browser: Browser,
    base_url: str,
    fixtures: dict[str, Any],
    registry: Registry,
    runtime_validated_schemas: set[str],
    page_errors: list[str],
    unexpected_console_errors: list[str],
    healthz_violations: list[dict[str, Any]],
) -> dict[str, Any]:
    """Verify Finding 3 through the real product entry:
    - Order 1: nodes first -> UUID entered -> Linux ready workspace (toolName=bash) arrives -> selection change to Windows
    - Order 2: workspaces first -> nodes second -> immediate Linux Bash binding
    - Disabled default: all nodes draining + ready workspace -> unavailable state, 0 ticket POSTs
    """

    def common_static_reply(route: Route, path: str) -> bool:
        if path == "/favicon.ico":
            route.fulfill(status=204, body="")
            return True
        if path == "/oauth/token":
            route.fulfill(
                status=200,
                content_type="application/json",
                body=json.dumps({"access_token": _make_jwt(), "token_type": "Bearer", "expires_in": 3600}),
            )
            return True
        if path == "/v1/health":
            route.fulfill(status=200, content_type="application/json", body=json.dumps({"status": "ok"}))
            return True
        if path == "/v1/session":
            route.fulfill(
                status=200,
                content_type="application/json",
                body=json.dumps(
                    {
                        "subjectId": "oidc:" + ("a" * 64),
                        "tenantId": TENANT_ID,
                        "expiresAt": int(time.time()) + 3000,
                    }
                ),
            )
            return True
        if path == "/v1/projects":
            route.fulfill(status=200, content_type="application/json", body=json.dumps(fixtures["projects"]))
            return True
        if path == f"/v1/projects/{PROJECT_ID}/runs":
            route.fulfill(status=200, content_type="application/json", body=json.dumps(fixtures["runs"]))
            return True
        if path == f"/v1/projects/{PROJECT_ID}/node-certificates":
            route.fulfill(status=200, content_type="application/json", body=json.dumps(fixtures["certs"]))
            return True
        return False

    # --- Order 1: Hold both -> release nodes -> enter UUID -> release Linux ready workspace -> selection change ---
    # A registered service worker can handle requests before the fixture routes.
    ctx1 = browser.new_context(viewport={"width": 1280, "height": 800}, service_workers="block")
    p1 = ctx1.new_page()
    p1.on("pageerror", lambda err: page_errors.append(f"[order1] {err}"))
    p1.on("console", lambda m: unexpected_console_errors.append(f"[order1] {m.text}") if m.type == "error" else None)

    o1_state: dict[str, Any] = {
        "holdNodes": True,
        "holdWorkspaces": True,
        "workspacesPayload": fixtures["workspacesLin"],
        "heldNodes": [],
        "heldWorkspaces": [],
        "ticketPosts": [],
        "ticketCounter": 0,
    }

    def o1_route(route: Route) -> None:
        req = route.request
        path = urllib.parse.urlparse(req.url).path
        if common_static_reply(route, path):
            return
        if path in (f"/v1/projects/{PROJECT_ID}/nodes", "/v1/nodes"):
            if o1_state["holdNodes"]:
                o1_state["heldNodes"].append(route)
                return
            route.fulfill(status=200, content_type="application/json", body=json.dumps(fixtures["nodes"]))
            return
        if path == f"/v1/projects/{PROJECT_ID}/workspaces":
            if o1_state["holdWorkspaces"]:
                o1_state["heldWorkspaces"].append(route)
                return
            route.fulfill(
                status=200, content_type="application/json", body=json.dumps(o1_state["workspacesPayload"])
            )
            return
        if path.startswith("/v1/workspaces/") and path.endswith("/terminal-tickets") and req.method.upper() == "POST":
            wsp_id = path.split("/")[3]
            body = json.loads(req.post_data or "{}")
            runtime_validated_schemas.add(_validate_contract(registry, CORE_SCHEMA_PATH, body, "TerminalTicketInput"))
            o1_state["ticketPosts"].append({"workspaceId": wsp_id, "commandId": body["commandId"]})
            o1_state["ticketCounter"] += 1
            idx = (o1_state["ticketCounter"] - 1) % len(SESSION_IDS)
            resp = {
                "ticket": TICKETS[idx],
                "expiresAt": _iso_utc(datetime.datetime.now(datetime.timezone.utc) + datetime.timedelta(seconds=30)),
                "sessionId": SESSION_IDS[idx],
                "websocketPath": f"/v1/workspaces/{wsp_id}/terminals/{SESSION_IDS[idx]}",
            }
            runtime_validated_schemas.add(_validate_contract(registry, CORE_SCHEMA_PATH, resp, "TerminalTicketResult"))
            route.fulfill(status=201, content_type="application/json", body=json.dumps(resp))
            return
        if path.startswith("/v1/"):
            route.fulfill(status=200, content_type="application/json", body=json.dumps({"items": []}))
            return
        route.continue_()

    def o1_ws(ws: WebSocketRoute) -> None:
        sess_id = urllib.parse.urlparse(ws.url).path.rstrip("/").split("/")[-1]

        def on_msg(msg: str | bytes) -> None:
            parsed = json.loads(msg if isinstance(msg, str) else msg.decode())
            if "ticket" in parsed:
                out = {
                    "sessionId": sess_id,
                    "sequence": 0,
                    "cursor": 0,
                    "text": "",
                    "outputMode": "redacted-complete-lines",
                }
                ws.send(json.dumps(out))

        ws.on_message(on_msg)

    p1.route("**/oauth/**", o1_route)
    p1.route("**/v1/**", o1_route)
    p1.route("**/favicon.ico", o1_route)
    _install_local_gateway_healthz_route(p1, base_url, healthz_violations)
    p1.route_web_socket("**/v1/workspaces/*/terminals/*", o1_ws)

    _authenticate_and_open_terminal(p1, base_url, state_suffix="o1")
    # While both held -> empty nodes notice & 0 POSTs
    p1.locator('[data-testid="terminal-empty-nodes-notice"]').wait_for(state="visible", timeout=10000)
    assert len(o1_state["ticketPosts"]) == 0

    # Release nodes ONLY (workspaces still held)
    o1_state["holdNodes"] = False
    while o1_state["heldNodes"]:
        o1_state["heldNodes"].pop(0).fulfill(
            status=200, content_type="application/json", body=json.dumps(fixtures["nodes"])
        )

    p1.locator('[data-testid="terminal-binding-unavailable"]').wait_for(state="visible", timeout=10000)
    assert p1.locator(f'[data-testid="option-node-{NODE_WIN_ID}"]').is_disabled()
    assert p1.locator(f'[data-testid="option-node-{NODE_LIN_ID}"]').is_disabled()

    # Enter complete UUID while workspaces are still held -> MUST send 0 POSTs
    p1.locator('[data-testid="terminal-command-id-input"]').fill(COMMAND_ID)
    p1.wait_for_timeout(200)
    assert len(o1_state["ticketPosts"]) == 0, f"Unexpected POST before workspace arrived: {o1_state['ticketPosts']}"

    # Release schema-valid ready workspace bound to Linux node with toolName=bash
    o1_state["holdWorkspaces"] = False
    while o1_state["heldWorkspaces"]:
        o1_state["heldWorkspaces"].pop(0).fulfill(
            status=200, content_type="application/json", body=json.dumps(fixtures["workspacesLin"])
        )

    p1.wait_for_function(
        """() => {
          const host = document.querySelector('[data-testid="active-node-hostname"]');
          const shell = document.querySelector('[data-testid="active-shell-type"]');
          const status = document.querySelector('[data-testid="terminal-connection-status"]');
          return host && host.textContent === 'Node-02-LinuxGPU'
            && shell && shell.textContent === 'BASH'
            && status && status.textContent === '(connected)';
        }""",
        timeout=10000,
    )
    assert p1.locator(f'[data-testid="option-node-{NODE_LIN_ID}"]').is_enabled()
    assert p1.locator(f'[data-testid="option-node-{NODE_WIN_ID}"]').is_disabled()
    assert o1_state["ticketPosts"] == [
        {"workspaceId": WORKSPACE_LIN_ID, "commandId": COMMAND_ID}
    ], f"Expected exactly 1 Linux ticket POST in production build, got {o1_state['ticketPosts']}"

    # Selection change: next workspace poll adds ready Windows workspace -> select Windows node tab
    o1_state["workspacesPayload"] = fixtures["workspacesBoth"]
    p1.wait_for_function(
        f"""() => {{
          const opt = document.querySelector('[data-testid="option-node-{NODE_WIN_ID}"]');
          return opt && !opt.disabled;
        }}""",
        timeout=10000,
    )
    p1.locator('[data-testid="new-session-select"]').select_option(f"terminal:{NODE_WIN_ID}")
    p1.wait_for_function(
        """() => {
          const host = document.querySelector('[data-testid="active-node-hostname"]');
          const shell = document.querySelector('[data-testid="active-shell-type"]');
          const status = document.querySelector('[data-testid="terminal-connection-status"]');
          return host && host.textContent === 'Node-01-WinMain'
            && shell && shell.textContent === 'POWERSHELL'
            && status && status.textContent === '(connected)';
        }""",
        timeout=10000,
    )
    assert o1_state["ticketPosts"] == [
        {"workspaceId": WORKSPACE_LIN_ID, "commandId": COMMAND_ID},
        {"workspaceId": WORKSPACE_WIN_ID, "commandId": COMMAND_ID},
    ], f"Expected exactly 1 Windows ticket POST after selection change, got {o1_state['ticketPosts']}"
    ctx1.close()

    # --- Order 2: Workspaces released FIRST -> Nodes released SECOND ---
    ctx2 = browser.new_context(viewport={"width": 1280, "height": 800}, service_workers="block")
    p2 = ctx2.new_page()
    p2.on("pageerror", lambda err: page_errors.append(f"[order2] {err}"))
    p2.on("console", lambda m: unexpected_console_errors.append(f"[order2] {m.text}") if m.type == "error" else None)

    o2_state: dict[str, Any] = {"holdNodes": True, "heldNodes": [], "ticketPosts": []}

    def o2_route(route: Route) -> None:
        req = route.request
        path = urllib.parse.urlparse(req.url).path
        if common_static_reply(route, path):
            return
        if path in (f"/v1/projects/{PROJECT_ID}/nodes", "/v1/nodes"):
            if o2_state["holdNodes"]:
                o2_state["heldNodes"].append(route)
                return
            route.fulfill(status=200, content_type="application/json", body=json.dumps(fixtures["nodes"]))
            return
        if path == f"/v1/projects/{PROJECT_ID}/workspaces":
            route.fulfill(status=200, content_type="application/json", body=json.dumps(fixtures["workspacesLin"]))
            return
        if path.startswith("/v1/workspaces/") and path.endswith("/terminal-tickets") and req.method.upper() == "POST":
            wsp_id = path.split("/")[3]
            body = json.loads(req.post_data or "{}")
            o2_state["ticketPosts"].append({"workspaceId": wsp_id, "commandId": body["commandId"]})
            resp = {
                "ticket": TICKETS[0],
                "expiresAt": _iso_utc(datetime.datetime.now(datetime.timezone.utc) + datetime.timedelta(seconds=30)),
                "sessionId": SESSION_IDS[0],
                "websocketPath": f"/v1/workspaces/{wsp_id}/terminals/{SESSION_IDS[0]}",
            }
            route.fulfill(status=201, content_type="application/json", body=json.dumps(resp))
            return
        if path.startswith("/v1/"):
            route.fulfill(status=200, content_type="application/json", body=json.dumps({"items": []}))
            return
        route.continue_()

    p2.route("**/oauth/**", o2_route)
    p2.route("**/v1/**", o2_route)
    p2.route("**/favicon.ico", o2_route)
    _install_local_gateway_healthz_route(p2, base_url, healthz_violations)
    p2.route_web_socket("**/v1/workspaces/*/terminals/*", o1_ws)

    _authenticate_and_open_terminal(p2, base_url, state_suffix="o2")
    p2.locator('[data-testid="terminal-empty-nodes-notice"]').wait_for(state="visible", timeout=10000)
    assert len(o2_state["ticketPosts"]) == 0

    o2_state["holdNodes"] = False
    while o2_state["heldNodes"]:
        o2_state["heldNodes"].pop(0).fulfill(
            status=200, content_type="application/json", body=json.dumps(fixtures["nodes"])
        )

    p2.wait_for_function(
        """() => {
          const host = document.querySelector('[data-testid="active-node-hostname"]');
          const shell = document.querySelector('[data-testid="active-shell-type"]');
          return host && host.textContent === 'Node-02-LinuxGPU' && shell && shell.textContent === 'BASH';
        }""",
        timeout=10000,
    )
    p2.locator('[data-testid="terminal-command-id-input"]').fill(COMMAND_ID)
    p2.wait_for_function(
        """() => {
          const status = document.querySelector('[data-testid="terminal-connection-status"]');
          return status && status.textContent === '(connected)';
        }""",
        timeout=10000,
    )
    assert o2_state["ticketPosts"] == [
        {"workspaceId": WORKSPACE_LIN_ID, "commandId": COMMAND_ID}
    ], f"Expected exactly 1 Order-2 Linux ticket POST in production build, got {o2_state['ticketPosts']}"
    ctx2.close()

    # --- Order 3: All nodes draining + ready workspace -> unavailable state & 0 POSTs ---
    ctx3 = browser.new_context(viewport={"width": 1280, "height": 800}, service_workers="block")
    p3 = ctx3.new_page()
    p3.on("pageerror", lambda err: page_errors.append(f"[disabled] {err}"))
    p3.on("console", lambda m: unexpected_console_errors.append(f"[disabled] {m.text}") if m.type == "error" else None)

    o3_posts: list[str] = []
    o3_nodes: dict[str, Any] = {"page": fixtures["nodesAllDraining"]}

    def o3_route(route: Route) -> None:
        req = route.request
        path = urllib.parse.urlparse(req.url).path
        if common_static_reply(route, path):
            return
        if path in (f"/v1/projects/{PROJECT_ID}/nodes", "/v1/nodes"):
            route.fulfill(status=200, content_type="application/json", body=json.dumps(o3_nodes["page"]))
            return
        if path == f"/v1/projects/{PROJECT_ID}/workspaces":
            route.fulfill(status=200, content_type="application/json", body=json.dumps(fixtures["workspacesLin"]))
            return
        if path.endswith("/terminal-tickets"):
            o3_posts.append(path)
            route.fulfill(status=500, body="should not be called")
            return
        if path.startswith("/v1/"):
            route.fulfill(status=200, content_type="application/json", body=json.dumps({"items": []}))
            return
        route.continue_()

    p3.route("**/oauth/**", o3_route)
    p3.route("**/v1/**", o3_route)
    p3.route("**/favicon.ico", o3_route)
    _install_local_gateway_healthz_route(p3, base_url, healthz_violations)

    _authenticate_and_open_terminal(p3, base_url, state_suffix="o3")
    p3.locator('[data-testid="terminal-binding-unavailable"]').wait_for(state="visible", timeout=10000)
    assert p3.locator(f'[data-testid="option-node-{NODE_WIN_ID}"]').is_disabled()
    assert p3.locator(f'[data-testid="option-node-{NODE_LIN_ID}"]').is_disabled()
    p3.locator('[data-testid="terminal-command-id-input"]').fill(COMMAND_ID)
    p3.wait_for_timeout(200)
    assert len(o3_posts) == 0, f"Draining nodes must issue 0 ticket POSTs, got {o3_posts}"

    # The server refuses the Node that has the ready workspace, by its own judgement -> still 0 POSTs.
    o3_nodes["page"] = fixtures["nodesJudgedUnavailable"]
    p3.wait_for_function(
        f"""() => {{
          const opt = document.querySelector('[data-testid="option-node-{NODE_LIN_ID}"]');
          return opt && opt.textContent.includes('최근 15초 안에 받은 상태 보고가 없음');
        }}""",
        timeout=15000,
    )
    assert p3.locator(f'[data-testid="option-node-{NODE_LIN_ID}"]').is_disabled()
    p3.locator('[data-testid="terminal-binding-unavailable"]').wait_for(state="visible", timeout=10000)
    p3.locator('[data-testid="terminal-command-id-input"]').fill(COMMAND_ID)
    p3.wait_for_timeout(200)
    assert len(o3_posts) == 0, f"A Node the server refused must issue 0 ticket POSTs, got {o3_posts}"
    ctx3.close()

    return {
        "nodesFirstThenLinuxWorkspaceAndSelectionChange": {
            "passed": True,
            "ticketPosts": o1_state["ticketPosts"],
        },
        "workspacesFirstThenNodes": {
            "passed": True,
            "ticketPosts": o2_state["ticketPosts"],
        },
        "allNodesDisabledUnavailable": {
            "passed": True,
            "ticketPosts": len(o3_posts),
        },
    }


def run_verification(
    require_mobile_desktop_window_fit: bool = False,
    run_context: str = "",
) -> dict[str, Any]:
    from playwright.sync_api import sync_playwright

    provenance = _git_provenance(run_context)
    registry = _build_schema_registry()
    fixtures = _build_fixtures(registry)
    runtime_validated_schemas: set[str] = set(fixtures["validatedSchemas"])

    port = _free_port()
    base_url = f"http://127.0.0.1:{port}"
    npm_cmd = "npm.cmd" if os.name == "nt" else "npm"
    # Build and serve the actual production bundle (vite preview) so production
    # single-POST counts (without React StrictMode dev double-mount) are verified directly.
    subprocess.run([npm_cmd, "run", "build"], cwd=str(WEB_DIR), check=True)
    proc = start_vite(WEB_DIR, port, preview=True)

    page_errors: list[str] = []

    healthz_violations: list[dict[str, Any]] = []
    unexpected_console_errors: list[str] = []
    injected_http_error_console_count = 0

    state: dict[str, Any] = {
        "ticketPostCalls": 0,
        "issuedTickets": [],
        "redeemedTickets": [],
        "wsConnections": 0,
        "wsUrls": [],
        "receivedCommands": [],
        "serverClosed4403Count": 0,
        "expiredOnArrivalChecked": False,
        "confirmationHoldMs": 0,
        "invalidOutputFramesRejected": 0,
        "enterValidationBlockedCount": 0,
        "bundleMode": "production-preview",
    }
    active_ws_routes: list[WebSocketRoute] = []
    pending_confirm_ws: list[dict[str, Any]] = []
    issued_ticket_map: dict[str, str] = {}  # ticket -> sessionId

    try:
        _wait_http(base_url, timeout_s=45.0)
        with sync_playwright() as p:
            browser = _launch_browser(p)
            context = browser.new_context(viewport={"width": 1280, "height": 800}, service_workers="block")
            page = context.new_page()

            def on_console(msg: Any) -> None:
                nonlocal injected_http_error_console_count
                if msg.type != "error":
                    return
                txt = msg.text
                if "Failed to load resource: the server responded with a status of" in txt and any(
                    s in txt for s in ("403", "409", "503")
                ):
                    injected_http_error_console_count += 1
                else:
                    unexpected_console_errors.append(txt)

            page.on("pageerror", lambda err: page_errors.append(str(err)))
            page.on("console", on_console)

            def handle_route(route: Route) -> None:
                req = route.request
                parsed = urllib.parse.urlparse(req.url)
                path = parsed.path
                method = req.method.upper()

                if path == "/favicon.ico":
                    route.fulfill(status=204, body="")
                    return
                if path == "/oauth/token":
                    route.fulfill(
                        status=200,
                        content_type="application/json",
                        body=json.dumps({"access_token": _make_jwt(), "token_type": "Bearer", "expires_in": 3600}),
                    )
                    return
                if path == "/v1/health":
                    route.fulfill(status=200, content_type="application/json", body=json.dumps({"status": "ok"}))
                    return
                if path == "/v1/session":
                    route.fulfill(
                        status=200,
                        content_type="application/json",
                        body=json.dumps(
                            {
                                "subjectId": "oidc:" + ("a" * 64),
                                "tenantId": TENANT_ID,
                                "expiresAt": int(time.time()) + 3000,
                            }
                        ),
                    )
                    return
                if path == "/v1/projects":
                    route.fulfill(status=200, content_type="application/json", body=json.dumps(fixtures["projects"]))
                    return
                if path in (f"/v1/projects/{PROJECT_ID}/nodes", "/v1/nodes"):
                    route.fulfill(status=200, content_type="application/json", body=json.dumps(fixtures["nodes"]))
                    return
                if path == f"/v1/projects/{PROJECT_ID}/workspaces":
                    route.fulfill(
                        status=200, content_type="application/json", body=json.dumps(fixtures["workspacesWin"])
                    )
                    return
                if path == f"/v1/projects/{PROJECT_ID}/runs":
                    route.fulfill(status=200, content_type="application/json", body=json.dumps(fixtures["runs"]))
                    return
                if path == f"/v1/projects/{PROJECT_ID}/node-certificates":
                    route.fulfill(status=200, content_type="application/json", body=json.dumps(fixtures["certs"]))
                    return

                # Canonical PTY single-use ticket issuance
                if path == f"/v1/workspaces/{WORKSPACE_WIN_ID}/terminal-tickets" and method == "POST":
                    state["ticketPostCalls"] += 1
                    body = json.loads(req.post_data or "{}")
                    runtime_validated_schemas.add(
                        _validate_contract(registry, CORE_SCHEMA_PATH, body, "TerminalTicketInput")
                    )
                    assert body["commandId"] == COMMAND_ID, f"Unexpected commandId: {body['commandId']}"

                    n = state["ticketPostCalls"]
                    # n=1 -> already expired (-5s) [Finding 1]; n=2 -> fresh 30s (held confirmation >=750ms) [Finding 2];
                    # n=3 -> short 550ms live TTL, confirmed; n=4 -> short 550ms live TTL, confirmation held;
                    # n=5 -> fresh 30s; n=6 -> 409 RES-0007; n=7 -> 403 AUTH-0030; n=8 -> 403 AUTH-0070;
                    # n=9 -> 201 final recovery
                    if n == 6:
                        route.fulfill(
                            status=409,
                            content_type="application/problem+json",
                            body=json.dumps(
                                _problem(409, "RES-0007", "RES", "A terminal attachment is already active", True)
                            ),
                        )
                        return
                    if n == 7:
                        route.fulfill(
                            status=403,
                            content_type="application/problem+json",
                            body=json.dumps(
                                _problem(403, "AUTH-0030", "AUTH", "Current project Node membership required", False)
                            ),
                        )
                        return
                    if n == 8:
                        route.fulfill(
                            status=403,
                            content_type="application/problem+json",
                            body=json.dumps(
                                _problem(403, "AUTH-0070", "AUTH", "Terminal execution deadline reached", False)
                            ),
                        )
                        return

                    idx = {1: 0, 2: 1, 3: 2, 4: 3, 5: 4, 9: 5}[n]
                    if n == 1:
                        expires_dt = datetime.datetime.now(datetime.timezone.utc) - datetime.timedelta(seconds=5)
                    elif n in (3, 4):
                        expires_dt = datetime.datetime.now(datetime.timezone.utc) + datetime.timedelta(milliseconds=550)
                    else:
                        expires_dt = datetime.datetime.now(datetime.timezone.utc) + datetime.timedelta(seconds=30)

                    ticket = TICKETS[idx]
                    session_id = SESSION_IDS[idx]
                    issued_ticket_map[ticket] = session_id
                    state["issuedTickets"].append(session_id)
                    resp = {
                        "ticket": ticket,
                        "expiresAt": _iso_utc(expires_dt),
                        "sessionId": session_id,
                        "websocketPath": f"/v1/workspaces/{WORKSPACE_WIN_ID}/terminals/{session_id}",
                    }
                    runtime_validated_schemas.add(
                        _validate_contract(registry, CORE_SCHEMA_PATH, resp, "TerminalTicketResult")
                    )
                    route.fulfill(status=201, content_type="application/json", body=json.dumps(resp))
                    return

                if path.startswith("/v1/"):
                    route.fulfill(status=200, content_type="application/json", body=json.dumps({"items": []}))
                    return
                route.continue_()

            def handle_ws(ws: WebSocketRoute) -> None:
                url = ws.url
                assert "?" not in url, f"WebSocket URL must never carry query parameters/tickets: {url}"
                state["wsConnections"] += 1
                ws_num = state["wsConnections"]
                state["wsUrls"].append(urllib.parse.urlparse(url).path)
                active_ws_routes.append(ws)
                authed_session: dict[str, Any] = {"sessionId": None, "cursor": 0, "seq": 0}

                def on_message(message: str | bytes) -> None:
                    assert isinstance(message, str), "Expected JSON text frame"
                    parsed = json.loads(message)
                    if authed_session["sessionId"] is None:
                        runtime_validated_schemas.add(
                            _validate_contract(registry, CORE_SCHEMA_PATH, parsed, "TerminalTicketAuthFrame")
                        )
                        tk = parsed["ticket"]
                        if tk not in issued_ticket_map or tk in state["redeemedTickets"]:
                            ws.close(code=4403, reason="ticket-rejected")
                            return
                        sess_id = issued_ticket_map[tk]
                        state["redeemedTickets"].append(tk)
                        authed_session["sessionId"] = sess_id

                        # First WebSocket connection (Ticket #2): deliberately hold confirmation
                        # so the test can assert >= 750ms pending (connecting) status + disabled input!
                        # Third one (Ticket #4): never confirmed, so its ticket runs out while connecting.
                        if ws_num in (1, 3):
                            pending_confirm_ws.append({"ws": ws, "session": authed_session})
                            return

                        authed_session["cursor"] = 24
                        out = {
                            "sessionId": sess_id,
                            "sequence": 0,
                            "cursor": 24,
                            "text": f"PS C:\\workspace\\{WORKSPACE_WIN_ID}> session-ready\n",
                            "outputMode": "redacted-complete-lines",
                        }
                        runtime_validated_schemas.add(
                            _validate_contract(registry, CORE_SCHEMA_PATH, out, "TerminalBrowserOutput")
                        )
                        ws.send(json.dumps(out))
                        return

                    # Interactive TerminalFrameInput
                    runtime_validated_schemas.add(
                        _validate_contract(registry, CORE_SCHEMA_PATH, parsed, "TerminalFrameInput")
                    )
                    assert parsed["cursor"] == authed_session["cursor"], (
                        f"Cursor mismatch: got {parsed['cursor']}, expected {authed_session['cursor']}"
                    )
                    cmd_text = base64.b64decode(parsed["dataBase64"]).decode("utf-8")
                    state["receivedCommands"].append(cmd_text.strip())
                    authed_session["cursor"] += 24
                    authed_session["seq"] += 1
                    out = {
                        "sessionId": authed_session["sessionId"],
                        "sequence": parsed["sequence"],
                        "cursor": authed_session["cursor"],
                        "text": f"C:\\workspace\\{WORKSPACE_WIN_ID}\n",
                        "outputMode": "redacted-complete-lines",
                    }
                    runtime_validated_schemas.add(
                        _validate_contract(registry, CORE_SCHEMA_PATH, out, "TerminalBrowserOutput")
                    )
                    ws.send(json.dumps(out))

                ws.on_message(on_message)

            page.route("**/oauth/**", handle_route)
            page.route("**/v1/**", handle_route)
            page.route("**/favicon.ico", handle_route)
            _install_local_gateway_healthz_route(page, base_url, healthz_violations)
            page.route_web_socket("**/v1/workspaces/*/terminals/*", handle_ws)

            # Authenticate & open Terminal from desktop dock
            _authenticate_and_open_terminal(page, base_url, state_suffix="main")

            # --- Journey 1: Initial guard, PowerShell badge, observation-only/draining guard, IDE switch ---
            assert page.locator('[data-testid="active-node-hostname"]').inner_text() == "Node-01-WinMain"
            assert page.locator('[data-testid="active-shell-type"]').inner_text() == "POWERSHELL"
            page.locator('[data-testid="terminal-command-required-notice"]').wait_for(state="visible", timeout=10000)
            assert state["ticketPostCalls"] == 0, "Must make 0 ticket calls before authorized commandId"
            assert page.locator(f'[data-testid="option-node-{NODE_WIN_ID}"]').is_enabled()
            assert page.locator(f'[data-testid="option-node-{NODE_LIN_ID}"]').is_disabled()
            assert page.locator(f'[data-testid="option-node-{NODE_DRAIN_ID}"]').is_disabled()

            # Toggle PTY -> Monaco IDE -> PTY
            page.locator('[data-testid="switch-mode-btn"]').click()
            page.locator('[data-testid="active-ide-container"]').wait_for(state="visible", timeout=10000)
            page.locator('[data-testid="switch-mode-btn"]').click()
            page.locator('[data-testid="active-terminal-container"]').wait_for(state="visible", timeout=10000)

            # --- Journey 2 (Finding 4): 35-char truncated UUID + Enter & malformed + Enter -> 0 POSTs ---
            cmd_id_input = page.locator('[data-testid="terminal-command-id-input"]')
            cmd_id_input.click()
            cmd_id_input.press_sequentially(COMMAND_ID[:35])
            assert state["ticketPostCalls"] == 0, "Partial 35-char typing must issue 0 POSTs"
            cmd_id_input.press("Enter")
            page.locator('[data-testid="terminal-command-validation-error"]').wait_for(state="visible", timeout=5000)
            page.wait_for_timeout(150)
            assert state["ticketPostCalls"] == 0, "Enter on 35-char truncated UUID must issue 0 POSTs"
            state["enterValidationBlockedCount"] += 1

            cmd_id_input.fill("not-a-valid-uuid")
            cmd_id_input.press("Enter")
            page.locator('[data-testid="terminal-command-validation-error"]').wait_for(state="visible", timeout=5000)
            page.wait_for_timeout(150)
            assert state["ticketPostCalls"] == 0, "Enter on malformed string must issue 0 POSTs"
            state["enterValidationBlockedCount"] += 1

            # Complete valid 36-char canonical UUID -> validation clears + Ticket #1 (already expired!)
            cmd_id_input.fill("")
            cmd_id_input.press_sequentially(COMMAND_ID)
            page.wait_for_function(
                "() => !document.querySelector('[data-testid=\"terminal-command-validation-error\"]')",
                timeout=5000,
            )

            # --- Journey 3 (Finding 1): Ticket #1 expired 5s earlier -> 0 WS connections + expired alert ---
            page.locator('[data-testid="terminal-ticket-expired-alert"]').wait_for(state="visible", timeout=10000)
            page.wait_for_timeout(200)
            assert state["ticketPostCalls"] == 1
            assert state["wsConnections"] == 0, (
                f"Already-expired ticket must open 0 WebSockets, got {state['wsConnections']}"
            )
            assert page.locator('[data-testid="terminal-connection-status"]').inner_text() == "(disconnected)"
            assert "Connected via secure WebSocket" not in page.locator('[data-testid="web-terminal-container"]').inner_text()
            state["expiredOnArrivalChecked"] = True

            # --- Journey 4 (Finding 2 & 36e6b0b1): Reconnect -> Ticket #2 -> Hold >= 750ms + reject invalid frames -> Empty ack confirms ---
            page.locator('[data-testid="terminal-expired-reconnect-btn"]').click()
            page.wait_for_function("() => document.querySelector('[data-testid=\"terminal-connection-status\"]')?.textContent === '(connecting)'", timeout=5000)
            deadline = time.time() + 10.0
            while not pending_confirm_ws and time.time() < deadline:
                page.wait_for_timeout(50)
            assert len(pending_confirm_ws) == 1, "Expected Ticket #2 WebSocket auth frame to be received"

            held_entry = pending_confirm_ws.pop(0)
            issued_sid = held_entry["session"]["sessionId"]
            # Confirm pinned schema rejects every boundary violation before injecting them
            schema_invalid_frames = [
                {
                    "sessionId": issued_sid,
                    "sequence": 4097,
                    "cursor": 0,
                    "text": "reject-seq-4097",
                    "outputMode": "redacted-complete-lines",
                },
                {
                    "sessionId": issued_sid,
                    "sequence": 0,
                    "cursor": 65537,
                    "text": "reject-cursor-65537",
                    "outputMode": "redacted-complete-lines",
                },
                {
                    "sessionId": issued_sid,
                    "sequence": 0,
                    "cursor": 0,
                    "text": "x" * 131073,
                    "outputMode": "redacted-complete-lines",
                },
                {
                    "sessionId": issued_sid,
                    "sequence": 0,
                    "cursor": 0,
                    "text": "reject-extra-prop",
                    "outputMode": "redacted-complete-lines",
                    "extra": True,
                },
            ]
            for bad_frame in schema_invalid_frames:
                rejected = False
                try:
                    _validate_contract(registry, CORE_SCHEMA_PATH, bad_frame, "TerminalBrowserOutput")
                except AssertionError:
                    rejected = True
                assert rejected, f"Pinned schema unexpectedly accepted invalid frame: {bad_frame}"

            wrong_session_frame = {
                "sessionId": "00000000-0000-4000-8000-000000000099",
                "sequence": 0,
                "cursor": 0,
                "text": "reject-wrong-session",
                "outputMode": "redacted-complete-lines",
            }
            runtime_validated_schemas.add(
                _validate_contract(registry, CORE_SCHEMA_PATH, wrong_session_frame, "TerminalBrowserOutput")
            )

            hold_start = time.monotonic()
            for injected in [*schema_invalid_frames, wrong_session_frame]:
                held_entry["ws"].send(json.dumps(injected))
                state["invalidOutputFramesRejected"] += 1
            page.wait_for_timeout(800)
            hold_ms = int((time.monotonic() - hold_start) * 1000)
            state["confirmationHoldMs"] = hold_ms
            assert hold_ms >= 750
            assert page.locator('[data-testid="terminal-connection-status"]').inner_text() == "(connecting)"
            assert page.locator('[data-testid="terminal-command-input"]').is_disabled()
            assert page.locator('[data-testid="terminal-pty-telemetry"]').count() == 0
            term_text = page.locator('[data-testid="web-terminal-container"]').inner_text()
            assert "Connected via secure WebSocket" not in term_text
            for forbidden in ("reject-seq-4097", "reject-cursor-65537", "reject-extra-prop", "reject-wrong-session"):
                assert forbidden not in term_text, f"Rejected frame text leaked into terminal DOM: {forbidden}"

            # Release valid empty-text confirming TerminalBrowserOutput -> transitions to (connected) & enables input
            confirm_frame = {
                "sessionId": issued_sid,
                "sequence": 0,
                "cursor": 0,
                "text": "",
                "outputMode": "redacted-complete-lines",
            }
            runtime_validated_schemas.add(
                _validate_contract(registry, CORE_SCHEMA_PATH, confirm_frame, "TerminalBrowserOutput")
            )
            held_entry["ws"].send(json.dumps(confirm_frame))
            page.wait_for_function(
                """() => {
                  const el = document.querySelector('[data-testid="terminal-connection-status"]');
                  return el && el.textContent === '(connected)';
                }""",
                timeout=10000,
            )
            assert page.locator('[data-testid="terminal-command-input"]').is_enabled()

            # Emit initial prompt output (cursor=24) and verify interactive command -> cursor=48
            held_entry["session"]["cursor"] = 24
            banner_frame = {
                "sessionId": held_entry["session"]["sessionId"],
                "sequence": 1,
                "cursor": 24,
                "text": f"PS C:\\workspace\\{WORKSPACE_WIN_ID}> session-ready\n",
                "outputMode": "redacted-complete-lines",
            }
            runtime_validated_schemas.add(
                _validate_contract(registry, CORE_SCHEMA_PATH, banner_frame, "TerminalBrowserOutput")
            )
            held_entry["ws"].send(json.dumps(banner_frame))
            page.wait_for_function(
                """() => {
                  const el = document.querySelector('[data-testid="terminal-pty-telemetry"]');
                  return el && el.textContent && el.textContent.includes('cursor=24');
                }""",
                timeout=10000,
            )
            assert "session-ready" in page.locator('[data-testid="terminal-raw-stream"]').inner_text()

            page.locator('[data-testid="terminal-command-input"]').fill("Get-Location")
            page.locator('[data-testid="terminal-command-input"]').press("Enter")
            page.wait_for_function(
                """() => {
                  const el = document.querySelector('[data-testid="terminal-pty-telemetry"]');
                  return el && el.textContent && el.textContent.includes('cursor=48');
                }""",
                timeout=10000,
            )
            assert state["receivedCommands"] == ["Get-Location"]

            # Zero credential leak in DOM and screen-reader accessible view
            full_text = page.locator('[data-testid="web-terminal-container"]').inner_text()
            for tk in TICKETS:
                assert tk not in full_text and tk[:12] not in full_text
            page.locator('[data-testid="terminal-toggle-a11y-btn"]').click()
            a11y_text = page.locator('[data-testid="terminal-a11y-output"]').inner_text()
            assert "session-ready" in a11y_text
            for tk in TICKETS:
                assert tk not in a11y_text and tk[:12] not in a11y_text
            page.locator('[data-testid="terminal-toggle-a11y-btn"]').click()

            # --- Journey 5: WS 4403 close -> offline cmd rejection -> short-TTL live expiry -> reconnect ---
            active_ws_routes[-1].close(code=4403, reason="ticket-expired")
            state["serverClosed4403Count"] += 1
            page.locator('[data-testid="terminal-close-diagnostic"]').wait_for(state="visible", timeout=10000)
            assert "WebSocket 4403" in page.locator('[data-testid="terminal-close-diagnostic"]').inner_text()
            assert page.locator('[data-testid="terminal-connection-status"]').inner_text() == "(error)"

            page.locator('[data-testid="terminal-command-input"]').fill("whoami")
            page.locator('[data-testid="terminal-command-input"]').press("Enter")
            page.locator('[data-testid="terminal-disconnected-cmd-alert"]').wait_for(state="visible", timeout=10000)

            # Reconnect -> Ticket #3 (550ms live TTL) -> connected. The ticket limits the connection attempt,
            # not the open session, so the session keeps working after the ticket's time is over.
            page.locator('[data-testid="terminal-close-reconnect-btn"]').click()
            page.wait_for_function(
                """() => {
                  const el = document.querySelector('[data-testid="terminal-connection-status"]');
                  return el && el.textContent === '(connected)';
                }""",
                timeout=10000,
            )
            page.wait_for_timeout(1200)
            assert page.locator('[data-testid="terminal-connection-status"]').inner_text() == "(connected)"
            assert page.locator('[data-testid="terminal-ticket-expired-alert"]').count() == 0
            page.locator('[data-testid="terminal-command-input"]').fill("Get-Date")
            page.locator('[data-testid="terminal-command-input"]').press("Enter")
            page.wait_for_function(
                """() => {
                  const el = document.querySelector('[data-testid="terminal-pty-telemetry"]');
                  return el && el.textContent && el.textContent.includes('cursor=48');
                }""",
                timeout=10000,
            )
            assert state["receivedCommands"] == ["Get-Location", "Get-Date"]

            # Reconnect -> Ticket #4 (550ms live TTL), never confirmed -> TTL expires -> disconnected
            page.locator('[data-testid="terminal-reconnect-btn"]').click()
            page.locator('[data-testid="terminal-ticket-expired-alert"]').wait_for(state="visible", timeout=5000)
            assert page.locator('[data-testid="terminal-connection-status"]').inner_text() == "(disconnected)"
            assert len(pending_confirm_ws) == 1, "Ticket #4 must expire after its WebSocket opened, not before"

            # Reconnect from expired alert -> Ticket #5 (30s TTL) -> connected
            page.locator('[data-testid="terminal-expired-reconnect-btn"]').click()
            page.wait_for_function(
                """() => {
                  const el = document.querySelector('[data-testid="terminal-connection-status"]');
                  return el && el.textContent === '(connected)';
                }""",
                timeout=10000,
            )
            assert page.locator('[data-testid="terminal-ticket-expired-alert"]').count() == 0

            # --- Journey 6: RFC 9457 Permission & Conflict handling (409 RES-0007 -> 403 AUTH-0030 -> 403 AUTH-0070 -> 201) ---
            page.locator('[data-testid="terminal-reconnect-btn"]').click()
            page.locator('[data-testid="terminal-error-alert"]').wait_for(state="visible", timeout=10000)
            assert "RES-0007" in page.locator('[data-testid="terminal-error-alert"]').inner_text()

            page.locator('[data-testid="terminal-error-retry-btn"]').click()
            page.wait_for_function(
                """() => {
                  const el = document.querySelector('[data-testid="terminal-error-alert"]');
                  return el && el.textContent && el.textContent.includes('AUTH-0030');
                }""",
                timeout=10000,
            )
            assert "미발급" in page.locator('[data-testid="terminal-session-id"]').inner_text()

            page.locator('[data-testid="terminal-error-retry-btn"]').click()
            page.wait_for_function(
                """() => {
                  const el = document.querySelector('[data-testid="terminal-error-alert"]');
                  return el && el.textContent && el.textContent.includes('AUTH-0070');
                }""",
                timeout=10000,
            )

            # Final retry -> Ticket #6 (201) -> connected cleanly
            page.locator('[data-testid="terminal-error-retry-btn"]').click()
            page.wait_for_function(
                """() => {
                  const el = document.querySelector('[data-testid="terminal-connection-status"]');
                  return el && el.textContent === '(connected)';
                }""",
                timeout=10000,
            )
            assert page.locator('[data-testid="terminal-error-alert"]').count() == 0

            # --- Journey 7: Dark/Light WCAG 2.2 AA Contrast ---
            contrast_results: dict[str, Any] = {}
            dark_c = _measure_contrast(page)
            contrast_results["dark"] = dark_c
            assert not dark_c["failures"], f"Dark theme contrast failures: {dark_c['failures']}"

            page.evaluate(
                """async () => {
                  document.documentElement.setAttribute('data-theme', 'light');
                  await new Promise((r) => requestAnimationFrame(() => requestAnimationFrame(r)));
                  await Promise.all(document.getAnimations().map((a) => a.finished.catch(() => {})));
                }"""
            )
            page.wait_for_timeout(350)
            light_c = _measure_contrast(page)
            contrast_results["light"] = light_c
            assert not light_c["failures"], f"Light theme contrast failures: {light_c['failures']}"

            page.evaluate("() => { document.documentElement.setAttribute('data-theme', 'dark'); }")
            page.wait_for_timeout(150)

            # --- Journey 8: Responsive Fit (1280x800, 1440x900, 390x844) ---
            viewport_metrics: dict[str, Any] = {}
            for vw, vh in [(1280, 800), (1440, 900)]:
                m = _measure_root_fit(page, vw, vh)
                viewport_metrics[f"{vw}x{vh}"] = m
                assert m["rootOverflowPx"] <= 1, f"TerminalSessionView overflow at {vw}x{vh}: {m}"
                assert m["terminalOverflowPx"] <= 1, f"WebTerminal overflow at {vw}x{vh}: {m}"

            mobile_390 = _measure_root_fit(page, 390, 844)
            viewport_metrics["390x844"] = mobile_390
            assert mobile_390["rootOverflowPx"] <= 1, f"TerminalSessionView inner overflow at 390x844: {mobile_390}"
            assert mobile_390["terminalOverflowPx"] <= 1, f"WebTerminal inner overflow at 390x844: {mobile_390}"
            if require_mobile_desktop_window_fit:
                assert mobile_390["docScrollWidth"] <= 391, f"Combined mobile doc overflow at 390x844: {mobile_390}"
                assert mobile_390["windowRect"] and mobile_390["windowRect"]["right"] <= 391, (
                    f"Combined mobile Terminal window exceeds 390px: {mobile_390}"
                )

            context.close()

            # --- Journey 9 (Finding 3): Both async loading orders, selection change & disabled default ---
            async_binding_results = _run_async_binding_regressions(
                browser=browser,
                base_url=base_url,
                fixtures=fixtures,
                registry=registry,
                runtime_validated_schemas=runtime_validated_schemas,
                page_errors=page_errors,
                unexpected_console_errors=unexpected_console_errors,
                healthz_violations=healthz_violations,
            )

            assert not page_errors, f"Uncaught page errors: {page_errors}"
            _assert_no_unexpected_gateway_healthz_requests(healthz_violations)
            assert not unexpected_console_errors, f"Unexpected console errors: {unexpected_console_errors}"
            browser.close()

        return {
            "schemaVersion": "1.2.0",
            "scope": "vf-gm-05-terminal-ide-session-ux",
            "cardId": "VF-GM-05",
            "generatedAtUtc": datetime.datetime.now(datetime.timezone.utc).isoformat(),
            "status": "PASS_MOCK_CONTRACT_BROWSER_VERIFICATION",
            "honestyBoundary": {
                "mockContractOnly": True,
                "realUserOrHardwareAcceptance": False,
                "notes": (
                    "Verified through real Vite production bundle (vite build + vite preview) and Chromium with Draft 2020-12 "
                    "JSON-Schema-validated synthetic HTTP/WebSocket fixtures. Live control-plane "
                    "mTLS Node PTY and real operator-device acceptance remain unverified."
                ),
            },
            "provenance": provenance,
            "validatedSchemas": sorted(runtime_validated_schemas),
            "journeyCounters": {
                "bundleMode": state["bundleMode"],
                "ticketPostCalls": state["ticketPostCalls"],
                "issuedSessionIds": state["issuedTickets"],
                "redeemedTicketCount": len(state["redeemedTickets"]),
                "wsConnections": state["wsConnections"],
                "wsUrls": state["wsUrls"],
                "receivedCommands": state["receivedCommands"],
                "serverClosed4403Count": state["serverClosed4403Count"],
                "expiredOnArrivalChecked": state["expiredOnArrivalChecked"],
                "confirmationHoldMs": state["confirmationHoldMs"],
                "invalidOutputFramesRejected": state["invalidOutputFramesRejected"],
                "enterValidationBlockedCount": state["enterValidationBlockedCount"],
            },
            "reviewRegressions302fbc97": {
                "finding1ExpiredOnArrivalZeroWs": state["expiredOnArrivalChecked"],
                "finding2ConfirmingOutputHoldMs": state["confirmationHoldMs"],
                "finding2InvalidFramesRejectedBeforeConfirm": state["invalidOutputFramesRejected"],
                "finding3AsyncBindingAndSelection": async_binding_results,
                "finding4EnterUuidValidationBlockedCount": state["enterValidationBlockedCount"],
            },
            "contrast": contrast_results,
            "viewportMetrics": viewport_metrics,
            "mobileDesktopWindowFitRequired": require_mobile_desktop_window_fit,
            "pageErrors": page_errors,
            "unexpectedConsoleErrors": unexpected_console_errors,
            "unexpectedGatewayHealthzRequests": healthz_violations,
            "injectedHttpErrorConsoleCount": injected_http_error_console_count,
        }
    finally:
        stop_vite(proc)


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Verify VF-GM-05 Terminal/IDE/PowerShell/Bash Session UX via product entry."
    )
    parser.add_argument("--output", type=str, default="", help="Optional JSON path to write evidence report.")
    parser.add_argument(
        "--require-mobile-desktop-window-fit",
        action="store_true",
        help="Require full 390x844 mobile desktop window fit (combined with PR #419/#420/#421/#422/#423).",
    )
    parser.add_argument("--run-context", type=str, default="", help="Optional run context label.")
    args = parser.parse_args()

    report = run_verification(
        require_mobile_desktop_window_fit=args.require_mobile_desktop_window_fit,
        run_context=args.run_context,
    )
    serialized = json.dumps(report, ensure_ascii=False, indent=2)
    if args.output:
        out_path = Path(args.output)
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_text(serialized + "\n", encoding="utf-8")
    print(serialized)
    return 0


if __name__ == "__main__":
    sys.exit(main())
