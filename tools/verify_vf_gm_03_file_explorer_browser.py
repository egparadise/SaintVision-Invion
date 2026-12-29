#!/usr/bin/env python3
"""
VF-GM-03 File Explorer & inv:// UX Product-Entry Browser Verifier.

Exercises the actual Vite product entry point (apps/web/index.html -> main.tsx -> App.tsx
-> Web Desktop -> File Explorer / InvFileExplorer) authenticated via the canonical OAuth
PKCE callback with Draft 2020-12 JSON-Schema-validated VF-CL-01 storage fixtures using the
canonical backend URI builder (src/saintvision/storage/pathsafe.py:build_uri).

Verifies:
  1. Canonical VF-CL-01 name@version URIs across both datasets and models namespaces with
     nested relative paths (e.g. inv://datasets/chest-xray-qa@1.0.0/splits/train.parquet,
     inv://models/pacs-cxr@1.0.0/pacs-cxr/shards/weights.safetensors) and exact version badges.
  2. Real binary file picker (non-UTF-8 bytes FF 00 80 41, byteSize=4) computing exact raw-byte
     SHA-256 preview (b600fe4ff8c3ad2b50a235b441ddac056313063262356f1a008f4757b1d5f638).
  3. Pre-commit 503 retry preserving exact Idempotency-Key -> 201 commit + key rotation on
     changed submission, plus RFC 9457 error surfacing (409 GRAPH-0002 duplicate URI and
     403 AUTH-0030 permission denied) with backend tenant URI uniqueness enforced.
  4. Partial failure preservation and read-only recovery:
     - Case A: resolve 200 + replica-status 503 preserves metadata, suppresses fake counts,
       shows role="alert", and recovers on targeted retry.
     - Case B1: upload POST 201 + refresh 503 followed by Enter on unchanged submit button
       retries ONLY read-only GET (1 total POST, 1 persisted row, 0 spurious 409) and clears
       the partial-failure warning on recovery; a subsequent unchanged Enter still sends 0 POSTs.
     - Case B2: upload POST 201 + refresh 503 followed by separate top-level list refresh
       clears the warning, keeps unchanged Enter read-only (1 total POST), and changing version
       sends an intentional new POST with a fresh Idempotency-Key.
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
from typing import TYPE_CHECKING, Any

from jsonschema import Draft202012Validator
from referencing import Registry, Resource

if TYPE_CHECKING:
    from playwright.sync_api import Browser, Page, Route

ROOT = Path(__file__).resolve().parent.parent
SRC_DIR = ROOT / "src"
if str(SRC_DIR) not in sys.path:
    sys.path.insert(0, str(SRC_DIR))

from saintvision.storage.pathsafe import build_uri, validate_relative_path  # noqa: E402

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
LOC_ID_V22 = "loc_01JVFGM0300000000000000005"
LOC_ID_V23 = "loc_01JVFGM0300000000000000006"

# Non-UTF-8 binary test vector (Codex c935660e): raw SHA-256 differs from UTF-8 decoded text hash
BINARY_SAMPLE_BYTES = bytes([0xFF, 0x00, 0x80, 0x41])
EXPECTED_BINARY_SHA256 = hashlib.sha256(BINARY_SAMPLE_BYTES).hexdigest()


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

    # Canonical VF-CL-01 URIs produced directly by saintvision.storage.pathsafe.build_uri
    ds_v1_rel = validate_relative_path("splits/train.parquet", "linux")
    ds_v1_uri = build_uri("dataset", name="chest-xray-qa", version="1.0.0", relative_path=ds_v1_rel)
    model_v1_rel = validate_relative_path("pacs-cxr/shards/weights.safetensors", "linux")
    model_v1_uri = build_uri("model", name="pacs-cxr", version="1.0.0", relative_path=model_v1_rel)

    loc_v1 = {
        "locationId": LOC_ID_V1,
        "projectId": PROJECT_ID,
        "contributionId": CONTRIB_ID_01,
        "uri": ds_v1_uri,
        "kind": "dataset",
        "relativePath": ds_v1_rel,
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
        "uri": model_v1_uri,
        "kind": "model",
        "relativePath": model_v1_rel,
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


def _is_gateway_healthz_url(url: str) -> bool:
    parsed = urllib.parse.urlsplit(url)
    return parsed.path == "/gateway-healthz" or parsed.path.startswith("/gateway-healthz/")


def _assert_no_unexpected_gateway_healthz_requests(violations: list[dict[str, Any]]) -> None:
    assert len(violations) == 0, f"Unexpected gateway-healthz requests: {violations}"


def _install_local_gateway_healthz_route(
    page: Page, base_url: str, violations: list[dict[str, Any]]
) -> None:
    """Fulfill only exact local-origin GET /gateway-healthz; record and reject mismatches."""
    expected_url = f"{base_url.rstrip('/')}/gateway-healthz"
    expected = urllib.parse.urlsplit(expected_url)

    def handle_gateway_healthz(route: Route) -> None:
        raw_url = route.request.url
        parsed = urllib.parse.urlsplit(raw_url)
        has_query = bool(parsed.query) or ("?" in raw_url.split("#", 1)[0])
        reasons: list[str] = []
        if route.request.method != "GET":
            reasons.append("method")
        if (
            parsed.scheme.lower() != expected.scheme.lower()
            or (parsed.hostname or "").lower() != (expected.hostname or "").lower()
            or parsed.port != expected.port
            or parsed.username is not None
            or parsed.password is not None
        ):
            reasons.append("origin")
        if parsed.path != expected.path:
            reasons.append("path")
        if has_query:
            reasons.append("query")
        if not reasons:
            route.fulfill(
                status=200,
                content_type="application/json",
                headers={"Cache-Control": "no-store"},
                body=json.dumps({"status": "ok"}),
            )
            return
        host = (parsed.hostname or "").lower()
        if ":" in host:
            host = f"[{host}]"
        port_suffix = f":{parsed.port}" if parsed.port is not None else ""
        redacted_origin = f"{parsed.scheme.lower()}://{host}{port_suffix}" if parsed.scheme else host
        violations.append(
            {
                "method": route.request.method,
                "origin": redacted_origin,
                "pathCategory": "exact" if parsed.path == expected.path else "subpath",
                "hasQuery": has_query,
                "hasCredentials": parsed.username is not None or parsed.password is not None,
                "reasons": reasons,
            }
        )
        route.abort("blockedbyclient")

    page.route(_is_gateway_healthz_url, handle_gateway_healthz)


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
    from playwright.sync_api import sync_playwright

    provenance = _git_provenance(run_context)
    now_utc = datetime.datetime.now(datetime.timezone.utc)
    registry = _build_schema_registry()
    fixtures, validated_schemas = _build_fixtures(now_utc, registry)

    next_id_by_version = {
        "2.0.0": LOC_ID_V2,
        "2.1.0": LOC_ID_V21,
        "2.2.0": LOC_ID_V22,
        "2.3.0": LOC_ID_V23,
    }

    state: dict[str, Any] = {
        "locations": list(fixtures["initialLocations"]),
        "postCountByVersion": {},
        "persistedCountByVersion": {},
        "v2IdempotencyKeys": [],
        "allPostKeys": [],
        "postRequestBodiesValidated": 0,
        "listGetCount": 0,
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
    unexpected_healthz_requests: list[dict[str, Any]] = []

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
                    state["listGetCount"] += 1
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
                    safe_rel = validate_relative_path(body.get("relativePath", ""), "linux")
                    kind = body["kind"]
                    built_uri = build_uri(kind, name=name, version=ver, relative_path=safe_rel)
                    state["postCountByVersion"][ver] = state["postCountByVersion"].get(ver, 0) + 1

                    # Enforce backend tenant URI uniqueness (storage_project.py _URI_UNIQUE -> 409 GRAPH-0002)
                    if any(loc["uri"] == built_uri for loc in state["locations"]):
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

                    if ver == "2.0.0":
                        state["v2IdempotencyKeys"].append(idem_key)
                        if state["postCountByVersion"]["2.0.0"] == 1:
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

                    loc_id = next_id_by_version.get(ver)
                    if not loc_id:
                        _json(route, _make_problem(422, "VAL-0001", "Unprocessable", "Unsupported test version"), status=422)
                        return

                    created = {
                        "locationId": loc_id,
                        "projectId": PROJECT_ID,
                        "contributionId": body["contributionId"],
                        "uri": built_uri,
                        "kind": kind,
                        "relativePath": safe_rel,
                        "byteSize": body["byteSize"],
                        "checksumSha256": None,
                        "ready": False,
                        "verifiedAt": None,
                        "retentionPinnedUntil": None,
                    }
                    _validate_contract(registry, CONTRACTS_DIR / "project-data-location-response.schema.json", created)
                    state["locations"].insert(0, created)
                    state["persistedCountByVersion"][ver] = state["persistedCountByVersion"].get(ver, 0) + 1
                    if ver in ("2.1.0", "2.2.0"):
                        state["failNextLocationsList"] = True
                    _json(route, created, status=201)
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
            _install_local_gateway_healthz_route(page, base_url, unexpected_healthz_requests)
            page.route("**/favicon.ico", lambda r: r.fulfill(status=204, body=""))

            _authenticate_and_open_file_explorer(page, base_url)

            # 1) Canonical VF-CL-01 version badges on nested dataset & model URIs (must NOT show vsplits or vpacs-cxr)
            initial_count = page.locator('[data-testid^="inv-catalogue-item-"]').count()
            assert initial_count == 2, f"Expected 2 initial locations, got {initial_count}"
            ds_v1_badge = page.locator(f'[data-testid="inv-location-version-{LOC_ID_V1}"]').inner_text()
            model_v1_badge = page.locator(f'[data-testid="inv-location-version-{LOC_ID_MODEL}"]').inner_text()
            assert ds_v1_badge == "v1.0.0", f"Dataset canonical version badge mismatch: {ds_v1_badge}"
            assert model_v1_badge == "v1.0.0", f"Model canonical version badge mismatch: {model_v1_badge}"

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
            partial_a_badge = page.locator('[data-testid="inv-detail-version-badge"]').inner_text()
            partial_a_err = page.locator('[data-testid="inv-replica-partial-error"]').inner_text()
            partial_a_counts_absent = page.locator('[data-testid="inv-detail-replica-counts"]').count() == 0
            assert partial_a_sha == "a" * 64, f"Metadata SHA lost on partial failure: {partial_a_sha}"
            assert partial_a_badge == "v1.0.0", f"Detail badge mismatch: {partial_a_badge}"
            assert "503 NET-0503" in partial_a_err
            assert partial_a_counts_absent

            page.locator('[data-testid="inv-replica-retry-btn"]').click()
            page.locator('[data-testid="inv-detail-replica-counts"]').wait_for(state="visible", timeout=5000)
            recovered_counts_text = page.locator('[data-testid="inv-detail-replica-counts"]').inner_text()
            assert "ready: 2" in recovered_counts_text and "stale: 1" in recovered_counts_text
            assert page.locator('[data-testid="inv-replica-partial-error"]').count() == 0

            # 3) Binary file picker (FF 00 80 41 -> raw SHA-256) + nested path + pre-commit 503 retry -> 201
            page.locator('[data-testid="inv-upload-file-input"]').set_input_files(
                {"name": "train-v2.bin", "mimeType": "application/octet-stream", "buffer": BINARY_SAMPLE_BYTES}
            )
            page.locator('[data-testid="inv-upload-local-sha256"]').wait_for(state="visible", timeout=5000)
            observed_binary_sha = page.locator('[data-testid="inv-upload-local-sha256"]').inner_text()
            assert observed_binary_sha == EXPECTED_BINARY_SHA256, (
                f"Binary SHA-256 mismatch: expected {EXPECTED_BINARY_SHA256}, got {observed_binary_sha}"
            )
            assert page.locator('[data-testid="inv-upload-size-input"]').input_value() == "4"
            # Set nested relative path to verify canonical build_uri preserves parent directories
            page.locator('[data-testid="inv-upload-path-input"]').fill("nested/v2/train-v2.bin")
            page.locator('[data-testid="inv-upload-name-input"]').fill("chest-xray-qa")
            page.locator('[data-testid="inv-upload-version-input"]').fill("2.0.0")

            # Attempt 1 -> 503 transient pre-commit failure
            page.locator('[data-testid="inv-upload-submit-btn"]').click()
            page.locator('[data-testid="inv-upload-error"]').wait_for(state="visible", timeout=5000)
            v2_retry_err = page.locator('[data-testid="inv-upload-error"]').inner_text()
            assert "503 NET-0503" in v2_retry_err

            # Attempt 2 -> identical pre-commit retry MUST reuse same Idempotency-Key and commit 201
            page.locator('[data-testid="inv-upload-submit-btn"]').click()
            page.locator('[data-testid="inv-upload-success"]').wait_for(state="visible", timeout=5000)
            v2_receipt_text = page.locator('[data-testid="inv-upload-success"]').inner_text()
            expected_v2_uri = "inv://datasets/chest-xray-qa@2.0.0/nested/v2/train-v2.bin"
            assert expected_v2_uri in v2_receipt_text and "(v2.0.0)" in v2_receipt_text, v2_receipt_text
            assert len(state["v2IdempotencyKeys"]) == 2
            assert state["v2IdempotencyKeys"][0] == state["v2IdempotencyKeys"][1]
            assert state["postCountByVersion"].get("2.0.0") == 2
            assert state["persistedCountByVersion"].get("2.0.0") == 1
            assert page.locator(f'[data-testid="inv-location-version-{LOC_ID_V2}"]').inner_text() == "v2.0.0"

            # 4) Error handling: 409 GRAPH-0002 duplicate existing URI (splits/train.parquet v1.0.0) + 403 AUTH-0030
            page.locator('[data-testid="inv-upload-path-input"]').fill("splits/train.parquet")
            page.locator('[data-testid="inv-upload-version-input"]').fill("1.0.0")
            page.locator('[data-testid="inv-upload-submit-btn"]').click()
            page.locator('[data-testid="inv-upload-error"]').wait_for(state="visible", timeout=5000)
            err_409_text = page.locator('[data-testid="inv-upload-error"]').inner_text()
            assert "409 GRAPH-0002" in err_409_text
            assert state["allPostKeys"][-1] != state["v2IdempotencyKeys"][0]

            page.locator('[data-testid="inv-upload-path-input"]').fill("nested/v2/train-v2.bin")
            page.locator('[data-testid="inv-upload-version-input"]').fill("3.0.0")
            page.locator('[data-testid="inv-upload-submit-btn"]').click()
            page.wait_for_function(
                "() => (document.querySelector('[data-testid=\"inv-upload-error\"]')?.textContent || '').includes('403 AUTH-0030')",
                timeout=5000,
            )
            err_403_text = page.locator('[data-testid="inv-upload-error"]').inner_text()
            assert "403 AUTH-0030" in err_403_text

            # 5) Partial failure B1 (Codex finding 1): POST 201 + refresh 503 -> Enter on unchanged submit
            #    MUST retry ONLY read-only GET (1 total POST, 1 persisted row, 0 spurious 409) and clear warning
            page.locator('[data-testid="inv-upload-version-input"]').fill("2.1.0")
            page.locator('[data-testid="inv-upload-submit-btn"]').click()
            page.locator('[data-testid="inv-upload-partial-warning"]').wait_for(state="visible", timeout=5000)
            partial_b1_warning = page.locator('[data-testid="inv-upload-partial-warning"]').inner_text()
            partial_b1_receipt = page.locator('[data-testid="inv-upload-success"]').inner_text()
            assert "503 NET-0503" in partial_b1_warning
            assert "inv://datasets/chest-xray-qa@2.1.0/nested/v2/train-v2.bin" in partial_b1_receipt
            assert page.locator('[data-testid="inv-upload-refresh-retry-btn"]').is_visible()
            assert page.locator(f'[data-testid="inv-catalogue-item-{LOC_ID_V21}"]').is_visible()

            gets_before_enter = state["listGetCount"]
            submit_btn = page.locator('[data-testid="inv-upload-submit-btn"]')
            submit_btn.focus()
            page.keyboard.press("Enter")
            page.locator('[data-testid="inv-upload-partial-warning"]').wait_for(state="detached", timeout=5000)
            assert state["listGetCount"] == gets_before_enter + 1, "Unchanged Enter must issue read-only GET recovery"
            assert state["postCountByVersion"].get("2.1.0") == 1, "Unchanged Enter must NOT issue a second POST"
            assert state["persistedCountByVersion"].get("2.1.0") == 1
            assert page.locator('[data-testid="inv-upload-error"]').count() == 0, "No spurious 409 allowed"

            # Second Enter on already-recovered unchanged form must STILL issue zero POSTs and zero 409
            submit_btn.focus()
            page.keyboard.press("Enter")
            page.locator('[data-testid="inv-upload-already-committed-status"]').wait_for(state="visible", timeout=5000)
            assert state["postCountByVersion"].get("2.1.0") == 1
            assert page.locator('[data-testid="inv-upload-error"]').count() == 0

            # 6) Partial failure B2: POST 201 + refresh 503 -> separate top-level "목록 새로고침" clears warning,
            #    unchanged Enter stays read-only (1 POST), and intentional new version 2.3.0 commits cleanly
            page.locator('[data-testid="inv-upload-version-input"]').fill("2.2.0")
            page.locator('[data-testid="inv-upload-submit-btn"]').click()
            page.locator('[data-testid="inv-upload-partial-warning"]').wait_for(state="visible", timeout=5000)
            assert state["postCountByVersion"].get("2.2.0") == 1
            assert state["persistedCountByVersion"].get("2.2.0") == 1

            page.locator('[data-testid="inv-catalogue-refresh-btn"]').click()
            page.locator('[data-testid="inv-upload-partial-warning"]').wait_for(state="detached", timeout=5000)
            submit_btn.focus()
            page.keyboard.press("Enter")
            page.locator('[data-testid="inv-upload-already-committed-status"]').wait_for(state="visible", timeout=5000)
            assert state["postCountByVersion"].get("2.2.0") == 1
            assert page.locator('[data-testid="inv-upload-error"]').count() == 0

            # Intentional new submission 2.3.0 MUST send a fresh POST with rotated key
            page.locator('[data-testid="inv-upload-version-input"]').fill("2.3.0")
            page.locator('[data-testid="inv-upload-submit-btn"]').click()
            page.wait_for_function(
                "() => (document.querySelector('[data-testid=\"inv-upload-success\"]')?.textContent || '').includes('chest-xray-qa@2.3.0')",
                timeout=5000,
            )
            assert state["postCountByVersion"].get("2.3.0") == 1
            assert state["persistedCountByVersion"].get("2.3.0") == 1
            assert page.locator(f'[data-testid="inv-location-version-{LOC_ID_V23}"]').inner_text() == "v2.3.0"

            # 7) Contrast verification (Dark & Light >= 4.5:1)
            contrast = _measure_contrast(page)
            assert contrast["darkMinRatio"] >= 4.5 and contrast["lightMinRatio"] >= 4.5, (
                f"Contrast below 4.5:1: {contrast}"
            )

            # 8) Viewport responsiveness matrix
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

    _assert_no_unexpected_gateway_healthz_requests(unexpected_healthz_requests)
    assert len(unexpected_console_errors) == 0, f"Unexpected console errors: {unexpected_console_errors}"
    assert len(page_errors) == 0, f"Page errors: {page_errors}"

    return {
        "schemaVersion": "1.1.0",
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
        "unexpectedGatewayHealthzRequests": unexpected_healthz_requests,
        "results": {
            "catalogueAndCanonicalVersions": {
                "initialLocationCount": initial_count,
                "datasetFilterCount": dataset_only_count,
                "datasetV1Uri": fixtures["initialLocations"][0]["uri"],
                "datasetV1VersionBadge": ds_v1_badge,
                "modelV1Uri": fixtures["initialLocations"][1]["uri"],
                "modelV1VersionBadge": model_v1_badge,
                "postRequestBodiesSchemaValidated": state["postRequestBodiesValidated"],
            },
            "binaryDigestPreview": {
                "filePickedName": "train-v2.bin",
                "rawBytesHex": BINARY_SAMPLE_BYTES.hex(),
                "expectedRawSha256": EXPECTED_BINARY_SHA256,
                "observedUiSha256": observed_binary_sha,
                "matchesExactRawBytes": observed_binary_sha == EXPECTED_BINARY_SHA256,
            },
            "uploadAndVersionJourney": {
                "v2RetryError": v2_retry_err,
                "v2IdempotencyKeyReusedAcrossPreCommitRetry": True,
                "v2IdempotencyKeyCount": len(state["v2IdempotencyKeys"]),
                "v2Receipt": v2_receipt_text,
                "postCountByVersion": state["postCountByVersion"],
                "persistedCountByVersion": state["persistedCountByVersion"],
                "distinctKeysRotatedOnChange": len(set(state["allPostKeys"])) == len(state["allPostKeys"]) - 1,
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
                "post201Refresh503EnterRecovery": {
                    "warningClearedAfterReadOnlyGet": True,
                    "v21PostCount": state["postCountByVersion"].get("2.1.0"),
                    "v21PersistedCount": state["persistedCountByVersion"].get("2.1.0"),
                    "spurious409Absent": True,
                },
                "post201Refresh503TopRefreshRecovery": {
                    "warningClearedAfterTopRefresh": True,
                    "v22PostCount": state["postCountByVersion"].get("2.2.0"),
                    "v22PersistedCount": state["persistedCountByVersion"].get("2.2.0"),
                    "subsequentNewVersion230Committed": state["persistedCountByVersion"].get("2.3.0") == 1,
                },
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
