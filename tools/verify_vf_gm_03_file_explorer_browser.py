#!/usr/bin/env python3
"""
VF-GM-03 File Explorer & inv:// UX Product-Entry Browser Verifier.

Exercises the actual Vite product entry point (apps/web/index.html -> main.tsx -> App.tsx
-> Web Desktop -> File Explorer / InvFileExplorer) authenticated via the canonical OAuth
PKCE callback with Draft 2020-12 JSON-Schema-validated VF-CL-01 storage fixtures.

Verifies:
  1. Project-scoped catalogue listing & version display (GET /v1/projects/{projectId}/storage/locations)
     and kind filtering.
  2. Real file picker upload / version registration (v1.0.0 -> v2.0.0) via
     POST /v1/projects/{projectId}/storage/locations with live schema validation of the
     browser-sent ProjectDataLocationRequest body and Idempotency-Key preservation across
     503 retry + key rotation on input change / 201 commit.
  3. RFC 9457 ProblemDetails error surfacing (409 GRAPH-0002 duplicate URI, 403 AUTH-0030
     permission denied) via role="alert" without fabricating success or mutating list state.
  4. Partial failure preservation and recovery:
     - Case A: resolve 200 + replica-status 503 preserves metadata, refuses fake replica counts,
       shows role="alert" partial-failure banner, and recovers on targeted retry.
     - Case B: upload POST 201 + post-upload list refresh 503 preserves the registered location
       and receipt while surfacing role="alert" partial-failure warning.
  5. Responsive root width fit (1280x800, 1440x900, and optional --require-mobile-desktop-window-fit
     at 390x844 on combined PR #419/#420/#421 tree) plus Dark/Light WCAG 2.2 AA contrast (>= 4.5:1).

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

ROOT = Path(__file__).resolve().parent.parent
WEB_DIR = ROOT / "apps" / "web"
CONTRACTS_DIR = ROOT / "contracts"
CORE_SCHEMA_PATH = CONTRACTS_DIR / "v1alpha1" / "core.schema.json"

PROJECT_ID = "prj_01JVFGM0300000000000000001"
NODE_ID_01 = "nod_01JVFGM0300000000000000001"
CONTRIB_ID_01 = "stc_01JVFGM0300000000000000001"
LOC_ID_V1 = "loc_01JVFGM0300000000000000001"
LOC_ID_MODEL = "loc_01JVFGM0300000000000000002"
LOC_ID_V2 = "loc_01JVFGM0300000000000000003"
LOC_ID_V21 = "loc_01JVFGM0300000000000000004"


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
        "productEntryPath": "apps/web/index.html -> apps/web/src/main.tsx -> apps/web/src/app/App.tsx -> DesktopShell -> InvFileExplorer",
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
                "sub": "usr_vfgm03_check",
                "role": "operator",
                "tenantId": "ten_vfgm03_lab",
                "iat": now,
                "exp": now + 3600,
            }
        ).encode()
    ).rstrip(b"=").decode()
    return f"{header}.{payload}.vfgm03-synthetic-sig"


def _make_problem(status: int, code: str, title: str, detail: str, retryable: bool = False) -> dict[str, Any]:
    return {
        "type": "about:blank",
        "title": title,
        "status": status,
        "code": code,
        "category": code.split("-")[0],
        "detail": detail,
        "retryable": retryable,
        "traceId": "0123456789abcdef0123456789abcdef",
        "causeRef": None,
        "evidenceId": None,
    }


def _build_fixtures(now_utc: datetime.datetime, registry: Registry) -> tuple[dict[str, Any], list[str]]:
    hb = _iso_utc(now_utc - datetime.timedelta(seconds=3))
    enrolled = _iso_utc(now_utc - datetime.timedelta(days=2))
    earliest = now_utc.replace(microsecond=0) + datetime.timedelta(days=30)
    renewal_starts = earliest - datetime.timedelta(days=2)
    obs_now = now_utc.replace(microsecond=0)

    loc_v1 = {
        "locationId": LOC_ID_V1,
        "projectId": PROJECT_ID,
        "contributionId": CONTRIB_ID_01,
        "uri": "inv://datasets/chest-xray-qa/1.0.0/train.parquet",
        "kind": "dataset",
        "relativePath": "splits/train.parquet",
        "byteSize": 4096,
        "checksumSha256": "a" * 64,
        "ready": True,
        "verifiedAt": _iso_utc(obs_now),
        "retentionPinnedUntil": None,
    }
    loc_model = {
        "locationId": LOC_ID_MODEL,
        "projectId": PROJECT_ID,
        "contributionId": CONTRIB_ID_01,
        "uri": "inv://models/pacs-cxr/1.0.0/weights.safetensors",
        "kind": "model",
        "relativePath": "pacs-cxr/weights.safetensors",
        "byteSize": 1048576,
        "checksumSha256": "b" * 64,
        "ready": True,
        "verifiedAt": _iso_utc(obs_now),
        "retentionPinnedUntil": None,
    }
    contributions = {
        "items": [
            {
                "contributionId": CONTRIB_ID_01,
                "nodeId": NODE_ID_01,
                "declaredPath": "/srv/saintvision/shared",
                "normalizedPath": "/srv/saintvision/shared",
                "mode": "read_write",
                "status": "active",
                "capacityBytes": 2_000_000_000_000,
                "availableBytes": 1_200_000_000_000,
                "registeredAt": enrolled,
            }
        ],
        "nextCursor": None,
    }

    fixtures: dict[str, Any] = {
        "projects": {
            "projects": [
                {
                    "projectId": PROJECT_ID,
                    "code": "vfgm03-storage",
                    "displayName": "VF-GM-03 File Explorer Fleet",
                    "status": "active",
                    "memberCount": 2,
                    "createdAt": enrolled,
                    "kernelLinked": True,
                    "kernelEnabled": True,
                    "kernelNote": "Synthetic project for VF-GM-03 File Explorer verification.",
                    "roleCode": "owner",
                    "canRequest": True,
                    "canApprove": True,
                }
            ],
            "count": 1,
        },
        "nodes": {
            "items": [
                {
                    "nodeId": NODE_ID_01,
                    "hostname": "worker-storage-01",
                    "osType": "linux",
                    "osVersion": "Ubuntu 24.04",
                    "agentVersion": "0.1.0",
                    "status": "active",
                    "enrolledAt": enrolled,
                    "lastHeartbeatAt": hb,
                    "heartbeatSequence": 22,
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
        "contributions": contributions,
        "initialLocations": [loc_v1, loc_model],
        "obsNow": _iso_utc(obs_now),
    }

    validated = [
        _validate_contract(registry, CONTRACTS_DIR / "project-list-response.schema.json", fixtures["projects"]),
        _validate_contract(registry, CONTRACTS_DIR / "node-page-response.schema.json", fixtures["nodes"]),
        _validate_contract(registry, CONTRACTS_DIR / "project-workspaces-response.schema.json", fixtures["workspaces"]),
        _validate_contract(registry, CONTRACTS_DIR / "contribution-page-response.schema.json", contributions),
        _validate_contract(registry, CONTRACTS_DIR / "project-data-location-response.schema.json", loc_v1),
        _validate_contract(
            registry,
            CONTRACTS_DIR / "project-data-location-page-response.schema.json",
            {"items": fixtures["initialLocations"], "nextCursor": None},
        ),
        _validate_contract(registry, CORE_SCHEMA_PATH, fixtures["runs"], "ControlRunPage"),
        _validate_contract(registry, CORE_SCHEMA_PATH, fixtures["certs"], "ProjectNodeCertificateObservationResponse"),
        _validate_contract(
            registry,
            CORE_SCHEMA_PATH,
            _make_problem(409, "GRAPH-0002", "Conflict", "this storage URI is already catalogued in this tenant"),
            "ProblemDetails",
        ),
    ]
    return fixtures, sorted(set(validated))


def _authenticate_and_open_file_explorer(page: Page, base_url: str) -> None:
    cfg = {
        "clientId": "saintvision-vfgm03-check",
        "scope": "inv.api",
        "idpAuthorizeUrl": f"{base_url}/oauth/authorize",
        "idpTokenUrl": f"{base_url}/oauth/token",
        "redirectUri": f"{base_url}/callback",
    }
    tx = {
        "state": "vfgm03-state-01",
        "verifier": "f" * 48,
        "createdAt": int(time.time() * 1000) - 1000,
        "redirectUri": f"{base_url}/callback",
        "config": cfg,
        "returnUrl": "/studio",
    }
    page.add_init_script(
        f"""
        window.__SAINTVISION_CONFIG__ = {json.dumps(cfg)};
        if (!sessionStorage.getItem('vfgm03_tx_seeded')) {{
          sessionStorage.setItem('saintvision.oauth.transaction', {json.dumps(json.dumps(tx))});
          sessionStorage.setItem('vfgm03_tx_seeded', '1');
        }}
        """
    )
    page.goto(f"{base_url}/callback?code=vfgm03-code-01&state=vfgm03-state-01", wait_until="domcontentloaded")
    page.locator('button[aria-label="Web Desktop으로 전환"]').wait_for(state="visible", timeout=20000)
    page.locator('button[aria-label="Web Desktop으로 전환"]').click()
    page.locator('[data-testid="desktop-dock-tile-file-explorer"]').wait_for(state="visible", timeout=15000)
    page.locator('[data-testid="desktop-taskbar"] button:has([data-testid="desktop-dock-tile-file-explorer"])').click()
    page.locator('[data-testid="inv-file-explorer-root"]').wait_for(state="visible", timeout=15000)
    page.locator(f'[data-testid="inv-catalogue-item-{LOC_ID_V1}"]').wait_for(state="visible", timeout=15000)


def _measure_root_fit(page: Page, vw: int, vh: int) -> dict[str, Any]:
    page.set_viewport_size({"width": vw, "height": vh})
    page.wait_for_timeout(150)
    return page.evaluate(
        """() => {
          const root = document.querySelector('[data-testid="inv-file-explorer-root"]');
          const win = root ? root.closest('[role="dialog"]') : null;
          const rRect = root ? root.getBoundingClientRect() : null;
          const wRect = win ? win.getBoundingClientRect() : null;
          return {
            viewport: { width: window.innerWidth, height: window.innerHeight },
            docScrollWidth: document.documentElement.scrollWidth,
            scrollX: Math.round(window.scrollX || 0),
            rootScrollWidth: root ? root.scrollWidth : -1,
            rootClientWidth: root ? root.clientWidth : -1,
            rootOverflowPx: root ? Math.max(0, root.scrollWidth - root.clientWidth) : -1,
            rootRect: rRect ? { left: Math.round(rRect.left), right: Math.round(rRect.right), width: Math.round(rRect.width) } : null,
            windowRect: wRect ? { left: Math.round(wRect.left), right: Math.round(wRect.right), width: Math.round(wRect.width) } : null,
          };
        }"""
    )


def _measure_contrast(page: Page) -> dict[str, Any]:
    selectors = [
        '[data-testid="inv-upload-submit-btn"]',
        '[data-testid="inv-catalogue-refresh-btn"]',
        '[data-testid="inv-upload-success"]',
        '[data-testid="inv-upload-partial-warning"]',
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
    theme_btn = page.locator('[data-testid="desktop-theme-toggle"], button[aria-label*="테마"], button[title*="테마"]').first
    theme_btn.click()
    page.wait_for_function("() => document.documentElement.getAttribute('data-theme') === 'light'", timeout=5000)
    page.wait_for_timeout(300)
    light = sample()
    theme_btn.click()
    page.wait_for_function("() => document.documentElement.getAttribute('data-theme') === 'dark'", timeout=5000)
    page.wait_for_timeout(300)
    return {
        "darkMinRatio": min(r["contrastRatio"] for r in dark),
        "lightMinRatio": min(r["contrastRatio"] for r in light),
        "darkSamples": dark,
        "lightSamples": light,
    }


def run_verification(
    require_mobile_desktop_window_fit: bool = False,
    run_context: str = "",
) -> dict[str, Any]:
    provenance = _git_provenance(run_context)
    now_utc = datetime.datetime.now(datetime.timezone.utc)
    registry = _build_schema_registry()
    fixtures, validated_schemas = _build_fixtures(now_utc, registry)

    state: dict[str, Any] = {
        "locations": list(fixtures["initialLocations"]),
        "v2PostAttempts": 0,
        "v2IdempotencyKeys": [],
        "allPostKeys": [],
        "postRequestBodiesValidated": 0,
        "failNextReplicaStatus": True,
        "failNextLocationsList": False,
        "replicaRequestsForV1": 0,
    }

    port = _free_port()
    base_url = f"http://127.0.0.1:{port}"
    npm_cmd = "npm.cmd" if os.name == "nt" else "npm"
    vite_proc = subprocess.Popen(
        [npm_cmd, "run", "dev", "--", "--host", "127.0.0.1", "--port", str(port), "--strictPort"],
        cwd=str(WEB_DIR),
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )

    unexpected_console_errors: list[str] = []
    injected_http_error_console_count = 0
    page_errors: list[str] = []

    try:
        _wait_http(f"{base_url}/index.html", timeout_s=45.0)
        with sync_playwright() as p:
            browser = _launch_browser(p)
            context = browser.new_context(viewport={"width": 1440, "height": 900})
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

            page.on("console", on_console)
            page.on("pageerror", lambda err: page_errors.append(str(err)))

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
                parsed = urllib.parse.urlparse(route.request.url)
                path = parsed.path
                qs = urllib.parse.parse_qs(parsed.query)
                method = route.request.method.upper()

                if path == "/v1/health":
                    _json(route, {"status": "ok"})
                    return
                if path == "/v1/session":
                    _json(
                        route,
                        {
                            "subjectId": "oidc:" + ("a" * 64),
                            "tenantId": "ten_vfgm03_lab",
                            "expiresAt": int(time.time()) + 3000,
                        },
                    )
                    return
                if path == "/v1/projects":
                    _json(route, fixtures["projects"])
                    return
                if path in (f"/v1/projects/{PROJECT_ID}/nodes", "/v1/nodes"):
                    _json(route, fixtures["nodes"])
                    return
                if path == f"/v1/projects/{PROJECT_ID}/node-certificates":
                    _json(route, fixtures["certs"])
                    return
                if path == f"/v1/projects/{PROJECT_ID}/workspaces":
                    _json(route, fixtures["workspaces"])
                    return
                if path == f"/v1/projects/{PROJECT_ID}/runs":
                    _json(route, fixtures["runs"])
                    return
                if path == "/v1/storage/contributions":
                    _json(route, fixtures["contributions"])
                    return

                if path == f"/v1/projects/{PROJECT_ID}/storage/locations" and method == "GET":
                    if state["failNextLocationsList"]:
                        state["failNextLocationsList"] = False
                        prob = _make_problem(
                            503,
                            "NET-0503",
                            "Catalogue refresh unavailable",
                            "Catalogue read replica temporarily unavailable after write",
                            retryable=True,
                        )
                        _validate_contract(registry, CORE_SCHEMA_PATH, prob, "ProblemDetails")
                        _json(route, prob, status=503)
                        return
                    kind_q = qs.get("kind", [None])[0]
                    filtered = [
                        loc for loc in state["locations"] if not kind_q or loc["kind"] == kind_q
                    ]
                    page_body = {"items": filtered, "nextCursor": None}
                    _validate_contract(
                        registry,
                        CONTRACTS_DIR / "project-data-location-page-response.schema.json",
                        page_body,
                    )
                    _json(route, page_body)
                    return

                if path == f"/v1/projects/{PROJECT_ID}/storage/locations" and method == "POST":
                    body = json.loads(route.request.post_data or "{}")
                    # Live Draft 2020-12 contract validation of the browser-sent request payload
                    _validate_contract(
                        registry,
                        CONTRACTS_DIR / "project-data-location-request.schema.json",
                        body,
                    )
                    assert "projectId" not in body, "Request body must never carry projectId"
                    state["postRequestBodiesValidated"] += 1
                    idem_key = route.request.headers.get("idempotency-key", "")
                    assert idem_key.strip(), "POST /storage/locations must carry Idempotency-Key"
                    state["allPostKeys"].append(idem_key)

                    ver = body.get("version", "")
                    name = body.get("name", "")
                    rel = body.get("relativePath", "")
                    kind = body["kind"]
                    plural = {"dataset": "datasets", "model": "models", "workspace": "workspaces", "artifact": "artifacts"}[kind]
                    built_uri = f"inv://{plural}/{name}/{ver}/{rel.split('/')[-1]}"

                    if ver == "2.0.0":
                        state["v2PostAttempts"] += 1
                        state["v2IdempotencyKeys"].append(idem_key)
                        if state["v2PostAttempts"] == 1:
                            prob = _make_problem(
                                503,
                                "NET-0503",
                                "Service Unavailable",
                                "Transient storage catalogue timeout; retry safely with same key",
                                retryable=True,
                            )
                            _validate_contract(registry, CORE_SCHEMA_PATH, prob, "ProblemDetails")
                            _json(route, prob, status=503)
                            return
                        created = {
                            "locationId": LOC_ID_V2,
                            "projectId": PROJECT_ID,
                            "contributionId": body["contributionId"],
                            "uri": built_uri,
                            "kind": kind,
                            "relativePath": rel,
                            "byteSize": body["byteSize"],
                            "checksumSha256": None,
                            "ready": False,
                            "verifiedAt": None,
                            "retentionPinnedUntil": None,
                        }
                        _validate_contract(registry, CONTRACTS_DIR / "project-data-location-response.schema.json", created)
                        state["locations"].insert(0, created)
                        _json(route, created, status=201)
                        return

                    if ver == "1.0.0":
                        prob = _make_problem(
                            409,
                            "GRAPH-0002",
                            "Precondition Failed",
                            "this storage URI is already catalogued in this tenant",
                            retryable=False,
                        )
                        _validate_contract(registry, CORE_SCHEMA_PATH, prob, "ProblemDetails")
                        _json(route, prob, status=409)
                        return

                    if ver == "3.0.0":
                        prob = _make_problem(
                            403,
                            "AUTH-0030",
                            "Forbidden",
                            "project is not accessible to this principal",
                            retryable=False,
                        )
                        _validate_contract(registry, CORE_SCHEMA_PATH, prob, "ProblemDetails")
                        _json(route, prob, status=403)
                        return

                    if ver == "2.1.0":
                        created = {
                            "locationId": LOC_ID_V21,
                            "projectId": PROJECT_ID,
                            "contributionId": body["contributionId"],
                            "uri": built_uri,
                            "kind": kind,
                            "relativePath": rel,
                            "byteSize": body["byteSize"],
                            "checksumSha256": None,
                            "ready": False,
                            "verifiedAt": None,
                            "retentionPinnedUntil": None,
                        }
                        _validate_contract(registry, CONTRACTS_DIR / "project-data-location-response.schema.json", created)
                        state["locations"].insert(0, created)
                        state["failNextLocationsList"] = True
                        _json(route, created, status=201)
                        return

                    _json(route, _make_problem(422, "VAL-0001", "Unprocessable", "Unsupported test version"), status=422)
                    return

                if path == f"/v1/projects/{PROJECT_ID}/storage/locations/resolve":
                    target_uri = qs.get("uri", [""])[0]
                    matched = next((loc for loc in state["locations"] if loc["uri"] == target_uri), None)
                    if not matched:
                        prob = _make_problem(404, "RES-0004", "Not Found", "No such resource.")
                        _validate_contract(registry, CORE_SCHEMA_PATH, prob, "ProblemDetails")
                        _json(route, prob, status=404)
                        return
                    _json(route, {"location": matched})
                    return

                if path == f"/v1/projects/{PROJECT_ID}/storage/locations/replica-status":
                    target_uri = qs.get("uri", [""])[0]
                    matched = next((loc for loc in state["locations"] if loc["uri"] == target_uri), None)
                    if not matched:
                        _json(route, _make_problem(404, "RES-0004", "Not Found", "No such resource."), status=404)
                        return
                    if matched["locationId"] == LOC_ID_V1:
                        state["replicaRequestsForV1"] += 1
                        if state["failNextReplicaStatus"]:
                            state["failNextReplicaStatus"] = False
                            prob = _make_problem(
                                503,
                                "NET-0503",
                                "Replica observer unavailable",
                                "Replica backend timed out; metadata remains valid",
                                retryable=True,
                            )
                            _validate_contract(registry, CORE_SCHEMA_PATH, prob, "ProblemDetails")
                            _json(route, prob, status=503)
                            return
                        _json(
                            route,
                            {
                                "locationId": LOC_ID_V1,
                                "locationVersion": 2,
                                "observedAt": fixtures["obsNow"],
                                "recordedStates": {
                                    "ready": 2,
                                    "transferring": 0,
                                    "stale": 1,
                                    "corrupt": 0,
                                    "evicted": 0,
                                },
                                "totalRecords": 3,
                                "currentAvailability": "unknown",
                                "requiresExecutionRevalidation": True,
                            },
                        )
                        return
                    _json(
                        route,
                        {
                            "locationId": matched["locationId"],
                            "locationVersion": 1,
                            "observedAt": fixtures["obsNow"],
                            "recordedStates": {
                                "ready": 0,
                                "transferring": 1,
                                "stale": 0,
                                "corrupt": 0,
                                "evicted": 0,
                            },
                            "totalRecords": 1,
                            "currentAvailability": "unknown",
                            "requiresExecutionRevalidation": True,
                        },
                    )
                    return

                _json(route, {"items": [], "nextCursor": None})

            page.route("**/oauth/**", handle_oauth)
            page.route("**/v1/**", handle_v1)
            page.route("**/favicon.ico", lambda r: r.fulfill(status=204, body=""))

            _authenticate_and_open_file_explorer(page, base_url)

            # 1) Kind filter check (all=2 -> dataset=1 -> all=2)
            initial_count = page.locator('[data-testid^="inv-catalogue-item-"]').count()
            assert initial_count == 2, f"Expected 2 initial locations, got {initial_count}"
            page.locator('[data-testid="inv-kind-filter-dataset"]').click()
            page.wait_for_function(
                "() => document.querySelectorAll('[data-testid^=\"inv-catalogue-item-\"]').length === 1",
                timeout=5000,
            )
            dataset_only_count = page.locator('[data-testid^="inv-catalogue-item-"]').count()
            page.locator('[data-testid="inv-kind-filter-all"]').click()
            page.wait_for_function(
                "() => document.querySelectorAll('[data-testid^=\"inv-catalogue-item-\"]').length === 2",
                timeout=5000,
            )

            # 2) Partial failure A: resolve 200 + replica-status 503 -> metadata preserved + retry recovers
            page.locator(f'[data-testid="inv-catalogue-open-{LOC_ID_V1}"]').click()
            page.locator('[data-testid="inv-replica-partial-error"]').wait_for(state="visible", timeout=5000)
            partial_a_sha = page.locator('[data-testid="inv-detail-sha256"]').inner_text()
            partial_a_err = page.locator('[data-testid="inv-replica-partial-error"]').inner_text()
            partial_a_counts_absent = page.locator('[data-testid="inv-detail-replica-counts"]').count() == 0
            assert partial_a_sha == "a" * 64, f"Metadata SHA lost on partial failure: {partial_a_sha}"
            assert "503 NET-0503" in partial_a_err, f"Unexpected partial error text: {partial_a_err}"
            assert partial_a_counts_absent, "Replica counts must not be fabricated during partial failure"

            page.locator('[data-testid="inv-replica-retry-btn"]').click()
            page.locator('[data-testid="inv-detail-replica-counts"]').wait_for(state="visible", timeout=5000)
            recovered_counts_text = page.locator('[data-testid="inv-detail-replica-counts"]').inner_text()
            assert "ready: 2" in recovered_counts_text and "stale: 1" in recovered_counts_text
            assert page.locator('[data-testid="inv-replica-partial-error"]').count() == 0

            # 3) Upload + Version (v2.0.0) via real file picker, 503 transient error + identical Idempotency-Key retry -> 201
            file_bytes = b"saintvision-vf-gm-03-dataset-v2-payload"
            page.locator('[data-testid="inv-upload-file-input"]').set_input_files(
                {"name": "train-v2.parquet", "mimeType": "application/octet-stream", "buffer": file_bytes}
            )
            page.locator('[data-testid="inv-upload-local-preview"]').wait_for(state="visible", timeout=5000)
            assert page.locator('[data-testid="inv-upload-path-input"]').input_value() == "train-v2.parquet"
            assert page.locator('[data-testid="inv-upload-size-input"]').input_value() == str(len(file_bytes))
            page.locator('[data-testid="inv-upload-name-input"]').fill("chest-xray-qa")
            page.locator('[data-testid="inv-upload-version-input"]').fill("2.0.0")

            # Attempt 1 -> 503 transient failure
            page.locator('[data-testid="inv-upload-submit-btn"]').click()
            page.locator('[data-testid="inv-upload-error"]').wait_for(state="visible", timeout=5000)
            v2_retry_err = page.locator('[data-testid="inv-upload-error"]').inner_text()
            assert "503 NET-0503" in v2_retry_err

            # Attempt 2 -> identical retry MUST reuse same Idempotency-Key and commit 201
            page.locator('[data-testid="inv-upload-submit-btn"]').click()
            page.locator('[data-testid="inv-upload-success"]').wait_for(state="visible", timeout=5000)
            v2_receipt_text = page.locator('[data-testid="inv-upload-success"]').inner_text()
            assert "inv://datasets/chest-xray-qa/2.0.0/train-v2.parquet" in v2_receipt_text
            assert len(state["v2IdempotencyKeys"]) == 2
            assert state["v2IdempotencyKeys"][0] == state["v2IdempotencyKeys"][1], (
                f"Idempotency-Key must be reused on identical retry: {state['v2IdempotencyKeys']}"
            )
            assert page.locator(f'[data-testid="inv-location-version-{LOC_ID_V1}"]').inner_text() == "v1.0.0"
            assert page.locator(f'[data-testid="inv-location-version-{LOC_ID_V2}"]').inner_text() == "v2.0.0"

            # 4) Error handling: 409 GRAPH-0002 duplicate URI + 403 AUTH-0030 permission denied (key rotates on change)
            page.locator('[data-testid="inv-upload-version-input"]').fill("1.0.0")
            page.locator('[data-testid="inv-upload-submit-btn"]').click()
            page.locator('[data-testid="inv-upload-error"]').wait_for(state="visible", timeout=5000)
            err_409_text = page.locator('[data-testid="inv-upload-error"]').inner_text()
            assert "409 GRAPH-0002" in err_409_text
            assert state["allPostKeys"][-1] != state["v2IdempotencyKeys"][0], "Idempotency-Key must rotate after commit/change"

            page.locator('[data-testid="inv-upload-version-input"]').fill("3.0.0")
            page.locator('[data-testid="inv-upload-submit-btn"]').click()
            page.wait_for_function(
                "() => (document.querySelector('[data-testid=\"inv-upload-error\"]')?.textContent || '').includes('403 AUTH-0030')",
                timeout=5000,
            )
            err_403_text = page.locator('[data-testid="inv-upload-error"]').inner_text()
            assert "403 AUTH-0030" in err_403_text

            # 5) Partial failure B: Upload POST 201 succeeds while post-upload list refresh fails 503
            page.locator('[data-testid="inv-upload-version-input"]').fill("2.1.0")
            page.locator('[data-testid="inv-upload-submit-btn"]').click()
            page.locator('[data-testid="inv-upload-partial-warning"]').wait_for(state="visible", timeout=5000)
            partial_b_warning = page.locator('[data-testid="inv-upload-partial-warning"]').inner_text()
            partial_b_receipt = page.locator('[data-testid="inv-upload-success"]').inner_text()
            assert "503 NET-0503" in partial_b_warning
            assert "inv://datasets/chest-xray-qa/2.1.0/train-v2.parquet" in partial_b_receipt
            assert page.locator(f'[data-testid="inv-catalogue-item-{LOC_ID_V21}"]').is_visible()

            # 6) Contrast verification (Dark & Light >= 4.5:1)
            contrast = _measure_contrast(page)
            assert contrast["darkMinRatio"] >= 4.5 and contrast["lightMinRatio"] >= 4.5, (
                f"Contrast below 4.5:1: {contrast}"
            )

            # 7) Viewport responsiveness matrix
            viewport_metrics: dict[str, Any] = {}
            for vw, vh in [(1280, 800), (1440, 900)]:
                m = _measure_root_fit(page, vw, vh)
                viewport_metrics[f"{vw}x{vh}"] = m
                assert m["rootOverflowPx"] <= 1, f"File Explorer horizontal overflow at {vw}x{vh}: {m}"

            mobile_390 = _measure_root_fit(page, 390, 844)
            viewport_metrics["390x844"] = mobile_390
            assert mobile_390["rootOverflowPx"] <= 1, f"File Explorer inner overflow at 390x844: {mobile_390}"
            if require_mobile_desktop_window_fit:
                assert mobile_390["docScrollWidth"] <= 391, f"Combined mobile doc overflow at 390x844: {mobile_390}"
                assert mobile_390["windowRect"] and mobile_390["windowRect"]["right"] <= 391, (
                    f"Combined mobile File Explorer window exceeds 390px: {mobile_390}"
                )

            context.close()
            browser.close()
    finally:
        vite_proc.terminate()
        try:
            vite_proc.wait(timeout=5)
        except Exception:  # noqa: BLE001
            vite_proc.kill()

    assert len(unexpected_console_errors) == 0, f"Unexpected console errors: {unexpected_console_errors}"
    assert len(page_errors) == 0, f"Page errors: {page_errors}"

    return {
        "schemaVersion": "1.0.0",
        "scope": "vf-gm-03-file-explorer-inv-ux",
        "cardId": "VF-GM-03",
        "generatedAtUtc": datetime.datetime.now(datetime.timezone.utc).isoformat(),
        "status": "PASS_MOCK_CONTRACT_BROWSER_VERIFICATION",
        "mockContractOnly": True,
        "realUserOrHardwareAcceptance": False,
        "provenance": provenance,
        "validatedSchemas": sorted(
            set(validated_schemas + ["contracts/project-data-location-request.schema.json"])
        ),
        "unexpectedConsoleErrors": unexpected_console_errors,
        "expectedInjectedHttpErrorConsoleCount": injected_http_error_console_count,
        "pageErrors": page_errors,
        "results": {
            "catalogueAndFilter": {
                "initialLocationCount": initial_count,
                "datasetFilterCount": dataset_only_count,
                "postRequestBodiesSchemaValidated": state["postRequestBodiesValidated"],
            },
            "uploadAndVersionJourney": {
                "filePickedName": "train-v2.parquet",
                "filePickedBytes": len(file_bytes),
                "v2RetryError": v2_retry_err,
                "v2IdempotencyKeyReusedAcrossRetry": True,
                "v2IdempotencyKeyCount": len(state["v2IdempotencyKeys"]),
                "v2Receipt": v2_receipt_text,
                "distinctKeysRotatedOnChange": len(set(state["allPostKeys"])) >= 4,
            },
            "errorHandling": {
                "duplicate409Alert": err_409_text,
                "forbidden403Alert": err_403_text,
            },
            "partialFailureJourneys": {
                "resolveOkReplicaFailMetadataPreserved": True,
                "resolveOkReplicaFailCountsSuppressed": partial_a_counts_absent,
                "resolveOkReplicaFailAlert": partial_a_err,
                "replicaRetryRecovered": True,
                "replicaRequestsForV1": state["replicaRequestsForV1"],
                "upload201RefreshFailReceiptPreserved": True,
                "upload201RefreshFailItemVisible": True,
                "upload201RefreshFailWarning": partial_b_warning,
            },
            "viewportMatrix": viewport_metrics,
            "themeContrast": contrast,
        },
        "outstandingManualChecks": [
            "Independent Codex code and browser review before integration merge.",
            "Live authenticated VF-CL-01 PostgreSQL/storage-backed E2E and operator acceptance.",
        ],
    }


def main() -> int:
    parser = argparse.ArgumentParser(description="Verify VF-GM-03 File Explorer & inv:// UX via product entry.")
    parser.add_argument("--output", type=str, default="", help="Optional JSON path to write evidence report.")
    parser.add_argument(
        "--require-mobile-desktop-window-fit",
        action="store_true",
        help="Require full 390x844 mobile desktop window fit (requires PR #419 DesktopShell mobile fit).",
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
        print(f"Wrote VF-GM-03 browser evidence to {out_path}")
    else:
        print(serialized)
    return 0


if __name__ == "__main__":
    sys.exit(main())
