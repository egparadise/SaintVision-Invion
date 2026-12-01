#!/usr/bin/env python3
"""
VF-GM-05 Terminal/IDE/PowerShell/Bash Session UX Product-Entry Browser Verifier.

Exercises the actual Vite product entry point (apps/web/index.html -> main.tsx -> App.tsx
-> Web Desktop -> Terminal / TerminalSessionView + WebTerminal + TerminalSessionStatusPanel)
authenticated via the canonical OAuth PKCE callback with Draft 2020-12 JSON-Schema-validated
PTY ticket, WebSocket inv-terminal-v1 frames, and shell fixtures.

Verifies:
  1. Initial missing-command guard (0 ticket POSTs on mount), Windows PowerShell shell badge,
     observation-only node guard in new-session selector, and PTY <-> Monaco IDE mode switching.
  2. Character-by-character UUID typing (press_sequentially) into terminal-command-id-input:
     0 premature partial-UUID ticket POSTs, then exactly 1 canonical POST /terminal-tickets
     validated against TerminalTicketInput and TerminalTicketResult.
  3. Real browser WebSocket handshake (page.route_web_socket):
     - URL carries NO query string or ticket credential.
     - First client frame validates against TerminalTicketAuthFrame ({ ticket }).
     - Single-use ticket redemption enforced (reuse rejected with 4403).
     - Server emits canonical TerminalBrowserOutput (redacted-complete-lines, cursor=24) ->
       rendered in terminal stream + telemetry bar.
     - User submits interactive command -> client sends schema-valid TerminalFrameInput
       (operation=input, cursor=24, sequence=1, base64 payload, 64-hex nonce) -> server replies
       with updated TerminalBrowserOutput (cursor=48).
     - Zero bearer ticket credential or 12-char prefix leaked in DOM or accessible screen-reader view.
  4. Reconnect, Expiry & Permission E2E:
     - Server closes active socket with 4403 -> UI surfaces role="alert" WebSocket 4403 diagnostic,
       rejects offline command submission without fake exit codes, and reconnects with Ticket #2.
     - Ticket #2 carries a short live TTL (450ms) -> countdown elapses -> UI surfaces
       terminal-ticket-expired-alert (role="alert") and disconnects -> reconnects with Ticket #3.
     - Permission & conflict RFC 9457 surfacing: 409 RES-0007 -> 403 AUTH-0030 (clears stale
       sessionId fail-closed) -> 403 AUTH-0070 -> 201 Ticket #4 recovery to (connected).
  5. Responsive root fit (1280x800, 1440x900, 390x844 + optional --require-mobile-desktop-window-fit)
     and Dark/Light WCAG 2.2 AA contrast (>= 4.5:1) with zero pageerrors.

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
from playwright.sync_api import Browser, Page, Route, WebSocketRoute, sync_playwright
from referencing import Registry, Resource

ROOT = Path(__file__).resolve().parent.parent
WEB_DIR = ROOT / "apps" / "web"
CONTRACTS_DIR = ROOT / "contracts"
CORE_SCHEMA_PATH = CONTRACTS_DIR / "v1alpha1" / "core.schema.json"

PROJECT_ID = "prj_01JVFGM0500000000000000001"
TENANT_ID = "ten_01JVFGM0500000000000000001"
WORKSPACE_ID = "wsp_01JVFGM0500000000000000001"
NODE_WIN_ID = "nod_01JVFGM0500000000000000001"
NODE_LIN_ID = "nod_01JVFGM0500000000000000002"
COMMAND_ID = "22222222-2222-4222-8222-222222222222"
TRACE_ID = "0123456789abcdef0123456789abcdef"

SESSION_IDS = [
    "33333333-3333-4333-8333-333333333331",
    "33333333-3333-4333-8333-333333333332",
    "33333333-3333-4333-8333-333333333333",
    "33333333-3333-4333-8333-333333333334",
]
TICKETS = [
    "a" * 63 + "1",
    "b" * 63 + "2",
    "c" * 63 + "3",
    "d" * 63 + "4",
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
        ],
        "nextCursor": None,
    }
    workspaces = {
        "projectId": PROJECT_ID,
        "workspaces": [
            {
                "workspaceId": WORKSPACE_ID,
                "projectId": PROJECT_ID,
                "name": "cxr-dev-workspace",
                "status": "ready",
                "nodeId": NODE_WIN_ID,
                "toolName": "powershell",
                "createdAt": enrolled,
                "allowedNext": ["suspended", "deleting"],
            }
        ],
        "count": 1,
    }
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
        _validate_contract(registry, CONTRACTS_DIR / "project-workspaces-response.schema.json", workspaces),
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
        "workspaces": workspaces,
        "runs": runs,
        "certs": certs,
        "validatedSchemas": sorted(set(validated)),
    }


def _authenticate_and_open_terminal(page: Page, base_url: str) -> None:
    cfg = {
        "clientId": "saintvision-vfgm05-check",
        "scope": "inv.api",
        "idpAuthorizeUrl": f"{base_url}/oauth/authorize",
        "idpTokenUrl": f"{base_url}/oauth/token",
        "redirectUri": f"{base_url}/callback",
    }
    tx = {
        "state": "vfgm05-state-01",
        "verifier": "f" * 48,
        "createdAt": int(time.time() * 1000) - 1000,
        "redirectUri": f"{base_url}/callback",
        "config": cfg,
        "returnUrl": "/studio",
    }
    page.add_init_script(
        f"""
        window.__SAINTVISION_CONFIG__ = {json.dumps(cfg)};
        if (!sessionStorage.getItem('vfgm05_tx_seeded')) {{
          sessionStorage.setItem('saintvision.oauth.transaction', {json.dumps(json.dumps(tx))});
          sessionStorage.setItem('vfgm05_tx_seeded', '1');
        }}
        """
    )
    page.goto(f"{base_url}/callback?code=vfgm05-code-01&state=vfgm05-state-01", wait_until="domcontentloaded")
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


def run_verification(
    require_mobile_desktop_window_fit: bool = False,
    run_context: str = "",
) -> dict[str, Any]:
    provenance = _git_provenance(run_context)
    registry = _build_schema_registry()
    fixtures = _build_fixtures(registry)
    runtime_validated_schemas: set[str] = set(fixtures["validatedSchemas"])

    port = _free_port()
    base_url = f"http://127.0.0.1:{port}"
    npm_cmd = "npm.cmd" if os.name == "nt" else "npm"
    proc = subprocess.Popen(
        [npm_cmd, "run", "dev", "--", "--host", "127.0.0.1", "--port", str(port), "--strictPort"],
        cwd=str(WEB_DIR),
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )

    page_errors: list[str] = []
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
    }
    active_ws_routes: list[WebSocketRoute] = []
    issued_ticket_map: dict[str, str] = {}  # ticket -> sessionId

    try:
        _wait_http(base_url, timeout_s=45.0)
        with sync_playwright() as p:
            browser = _launch_browser(p)
            context = browser.new_context(viewport={"width": 1280, "height": 800})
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
                    route.fulfill(status=200, content_type="application/json", body=json.dumps(fixtures["workspaces"]))
                    return
                if path == f"/v1/projects/{PROJECT_ID}/runs":
                    route.fulfill(status=200, content_type="application/json", body=json.dumps(fixtures["runs"]))
                    return
                if path == f"/v1/projects/{PROJECT_ID}/node-certificates":
                    route.fulfill(status=200, content_type="application/json", body=json.dumps(fixtures["certs"]))
                    return

                # Canonical PTY single-use ticket issuance
                if path == f"/v1/workspaces/{WORKSPACE_ID}/terminal-tickets" and method == "POST":
                    state["ticketPostCalls"] += 1
                    body = json.loads(req.post_data or "{}")
                    runtime_validated_schemas.add(
                        _validate_contract(registry, CORE_SCHEMA_PATH, body, "TerminalTicketInput")
                    )
                    assert body["commandId"] == COMMAND_ID, f"Unexpected commandId: {body['commandId']}"

                    n = state["ticketPostCalls"]
                    # Calls 1, 2 (short TTL), 3 (normal) succeed; 4 -> 409 RES-0007; 5 -> 403 AUTH-0030;
                    # 6 -> 403 AUTH-0070; 7 -> 201 final recovery
                    if n == 4:
                        route.fulfill(
                            status=409,
                            content_type="application/problem+json",
                            body=json.dumps(
                                _problem(409, "RES-0007", "RES", "A terminal attachment is already active", True)
                            ),
                        )
                        return
                    if n == 5:
                        route.fulfill(
                            status=403,
                            content_type="application/problem+json",
                            body=json.dumps(
                                _problem(403, "AUTH-0030", "AUTH", "Current project Node membership required", False)
                            ),
                        )
                        return
                    if n == 6:
                        route.fulfill(
                            status=403,
                            content_type="application/problem+json",
                            body=json.dumps(
                                _problem(403, "AUTH-0070", "AUTH", "Terminal execution deadline reached", False)
                            ),
                        )
                        return

                    idx = {1: 0, 2: 1, 3: 2, 7: 3}[n]
                    ttl_ms = 550 if n == 2 else 30_000
                    expires_dt = datetime.datetime.now(datetime.timezone.utc) + datetime.timedelta(milliseconds=ttl_ms)
                    ticket = TICKETS[idx]
                    session_id = SESSION_IDS[idx]
                    issued_ticket_map[ticket] = session_id
                    state["issuedTickets"].append(session_id)
                    resp = {
                        "ticket": ticket,
                        "expiresAt": _iso_utc(expires_dt),
                        "sessionId": session_id,
                        "websocketPath": f"/v1/workspaces/{WORKSPACE_ID}/terminals/{session_id}",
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
                state["wsUrls"].append(urllib.parse.urlparse(url).path)
                active_ws_routes.append(ws)
                authed_session: dict[str, Any] = {"sessionId": None, "cursor": 0}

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
                        authed_session["cursor"] = 24
                        out = {
                            "sessionId": sess_id,
                            "sequence": 0,
                            "cursor": 24,
                            "text": f"PS C:\\workspace\\{WORKSPACE_ID}> session-ready\n",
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
                    out = {
                        "sessionId": authed_session["sessionId"],
                        "sequence": parsed["sequence"],
                        "cursor": authed_session["cursor"],
                        "text": f"C:\\workspace\\{WORKSPACE_ID}\n",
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
            page.route_web_socket("**/v1/workspaces/*/terminals/*", handle_ws)

            # Authenticate & open Terminal from desktop dock
            _authenticate_and_open_terminal(page, base_url)

            # --- Journey 1: Initial guard, PowerShell badge, observation-only guard, IDE mode switch ---
            assert page.locator('[data-testid="active-shell-type"]').inner_text() == "POWERSHELL"
            page.locator('[data-testid="terminal-command-required-notice"]').wait_for(state="visible", timeout=10000)
            assert state["ticketPostCalls"] == 0, "Must make 0 ticket calls before authorized commandId"
            assert page.locator(f'[data-testid="option-node-{NODE_LIN_ID}"]').is_disabled()

            # Toggle PTY -> Monaco IDE -> PTY
            page.locator('[data-testid="switch-mode-btn"]').click()
            page.locator('[data-testid="active-ide-container"]').wait_for(state="visible", timeout=10000)
            page.locator('[data-testid="switch-mode-btn"]').click()
            page.locator('[data-testid="active-terminal-container"]').wait_for(state="visible", timeout=10000)

            # --- Journey 2: Character-by-character UUID typing -> Ticket #1 -> Canonical WS I/O ---
            cmd_id_input = page.locator('[data-testid="terminal-command-id-input"]')
            cmd_id_input.click()
            cmd_id_input.press_sequentially(COMMAND_ID)
            page.wait_for_function(
                """() => {
                  const el = document.querySelector('[data-testid="terminal-connection-status"]');
                  return el && el.textContent === '(connected)';
                }""",
                timeout=10000,
            )
            assert state["ticketPostCalls"] == 1, f"Expected 1 ticket POST after sequential UUID typing, got {state['ticketPostCalls']}"
            page.locator('[data-testid="terminal-pty-telemetry"]').wait_for(state="visible", timeout=10000)
            assert "cursor=24" in page.locator('[data-testid="terminal-pty-telemetry"]').inner_text()
            assert "session-ready" in page.locator('[data-testid="terminal-raw-stream"]').inner_text()

            # Submit interactive command -> canonical TerminalFrameInput -> updated TerminalBrowserOutput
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

            # --- Journey 3: Server WS 4403 close -> offline cmd rejection -> short-TTL expiry -> reconnect ---
            active_ws_routes[-1].close(code=4403, reason="ticket-expired")
            state["serverClosed4403Count"] += 1
            page.locator('[data-testid="terminal-close-diagnostic"]').wait_for(state="visible", timeout=10000)
            assert "WebSocket 4403" in page.locator('[data-testid="terminal-close-diagnostic"]').inner_text()
            assert page.locator('[data-testid="terminal-connection-status"]').inner_text() == "(error)"

            # Offline command rejection without fake exit code
            page.locator('[data-testid="terminal-command-input"]').fill("whoami")
            page.locator('[data-testid="terminal-command-input"]').press("Enter")
            page.locator('[data-testid="terminal-disconnected-cmd-alert"]').wait_for(state="visible", timeout=10000)

            # Reconnect -> Ticket #2 (550ms live TTL) -> wait for TTL expiration alert
            page.locator('[data-testid="terminal-close-reconnect-btn"]').click()
            page.wait_for_function(
                """() => {
                  const el = document.querySelector('[data-testid="terminal-connection-status"]');
                  return el && el.textContent === '(connected)';
                }""",
                timeout=10000,
            )
            page.locator('[data-testid="terminal-ticket-expired-alert"]').wait_for(state="visible", timeout=5000)
            assert page.locator('[data-testid="terminal-connection-status"]').inner_text() == "(disconnected)"

            # Reconnect from expired alert -> Ticket #3 (30s TTL) -> connected
            page.locator('[data-testid="terminal-expired-reconnect-btn"]').click()
            page.wait_for_function(
                """() => {
                  const el = document.querySelector('[data-testid="terminal-connection-status"]');
                  return el && el.textContent === '(connected)';
                }""",
                timeout=10000,
            )
            assert page.locator('[data-testid="terminal-ticket-expired-alert"]').count() == 0

            # --- Journey 4: Permission & Conflict RFC 9457 handling (409 RES-0007 -> 403 AUTH-0030 -> 403 AUTH-0070 -> 201) ---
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

            # Final retry -> Ticket #4 (201) -> connected cleanly
            page.locator('[data-testid="terminal-error-retry-btn"]').click()
            page.wait_for_function(
                """() => {
                  const el = document.querySelector('[data-testid="terminal-connection-status"]');
                  return el && el.textContent === '(connected)';
                }""",
                timeout=10000,
            )
            assert page.locator('[data-testid="terminal-error-alert"]').count() == 0

            # --- Journey 5: Dark/Light WCAG 2.2 AA Contrast ---
            contrast_results: dict[str, Any] = {}
            dark_c = _measure_contrast(page)
            contrast_results["dark"] = dark_c
            assert not dark_c["failures"], f"Dark theme contrast failures: {dark_c['failures']}"

            page.evaluate("() => { document.documentElement.setAttribute('data-theme', 'light'); }")
            page.wait_for_timeout(300)
            light_c = _measure_contrast(page)
            contrast_results["light"] = light_c
            assert not light_c["failures"], f"Light theme contrast failures: {light_c['failures']}"

            page.evaluate("() => { document.documentElement.setAttribute('data-theme', 'dark'); }")
            page.wait_for_timeout(150)

            # --- Journey 6: Responsive Fit (1280x800, 1440x900, 390x844) ---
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

            assert not page_errors, f"Uncaught page errors: {page_errors}"
            assert not unexpected_console_errors, f"Unexpected console errors: {unexpected_console_errors}"
            context.close()
            browser.close()

        return {
            "schemaVersion": "1.0.0",
            "scope": "vf-gm-05-terminal-ide-session-ux",
            "cardId": "VF-GM-05",
            "generatedAtUtc": datetime.datetime.now(datetime.timezone.utc).isoformat(),
            "status": "PASS_MOCK_CONTRACT_BROWSER_VERIFICATION",
            "honestyBoundary": {
                "mockContractOnly": True,
                "realUserOrHardwareAcceptance": False,
                "notes": (
                    "Verified through real Vite product entry and Chromium with Draft 2020-12 "
                    "JSON-Schema-validated synthetic HTTP/WebSocket fixtures. Live control-plane "
                    "mTLS Node PTY and real operator-device acceptance remain unverified."
                ),
            },
            "provenance": provenance,
            "validatedSchemas": sorted(runtime_validated_schemas),
            "journeyCounters": {
                "ticketPostCalls": state["ticketPostCalls"],
                "issuedSessionIds": state["issuedTickets"],
                "redeemedTicketCount": len(state["redeemedTickets"]),
                "wsConnections": state["wsConnections"],
                "wsUrls": state["wsUrls"],
                "receivedCommands": state["receivedCommands"],
                "serverClosed4403Count": state["serverClosed4403Count"],
            },
            "contrast": contrast_results,
            "viewportMetrics": viewport_metrics,
            "mobileDesktopWindowFitRequired": require_mobile_desktop_window_fit,
            "pageErrors": page_errors,
            "unexpectedConsoleErrors": unexpected_console_errors,
            "injectedHttpErrorConsoleCount": injected_http_error_console_count,
        }
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=10)
        except subprocess.TimeoutExpired:
            proc.kill()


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
