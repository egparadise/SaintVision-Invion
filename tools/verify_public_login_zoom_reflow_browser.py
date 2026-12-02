#!/usr/bin/env python3
"""Product-entry public login zoom, reflow, landmark, error-alert, and focus-ring verifier.

Serves a built frontend production bundle (`apps/web/dist`) on a disposable loopback HTTP
server under strict deployment CSP (`script-src 'self'; style-src 'self'; ...`) and exercises
the public unauthenticated Login view across available browser engines:
  - Playwright Chromium (Blink)
  - Mozilla Firefox (Gecko via native W3C WebDriver BiDi)
  - Playwright WebKit (when installed; reported honestly as `not_installed` when absent)

Verifies all five findings recorded in 97d2cbbe plus normal PKCE login initiation:
  - D1: Zero focus-ring overlap with preceding `<p>` or `<p role="alert">` across viewports/zooms
  - D2: Unclipped `:focus-visible` ring on `Tab` from top and from flush-bottom edge at 320x256
  - D3: Compact responsive spacing at 400% zoom (`320x256` / `320x200`) with `<h1>` unclipped on load
  - D4: Zero horizontal overflow at `320x256` + `200%` root text resize (and long callback error)
  - D5: Single `<main>` landmark and WCAG AA styled `[data-testid="login-error-alert"]` (`>= 4.5:1`)
  - Normal login preservation: clicking "조직 계정으로 로그인" redirects to synthetic `/protocol/openid-connect/auth`
    with `response_type=code`, `code_challenge_method=S256`, `client_id=sv-portal`, `state`, and `nonce`.

Honesty boundary:
  - Uses a disposable loopback server and synthetic `/auth-config.js` (no live portal mutation,
    no authenticated journey, no manual operator attestation).
"""

from __future__ import annotations

import argparse
import asyncio
import datetime
import hashlib
import http.server
import importlib.metadata
import json
import mimetypes
import os
import pathlib
import platform
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time
import urllib.parse
import urllib.request
from typing import Any

ROOT = pathlib.Path(__file__).resolve().parent.parent
DEFAULT_DIST_DIR = ROOT / "apps" / "web" / "dist"

STRICT_PORTAL_CSP = (
    "default-src 'self'; script-src 'self'; style-src 'self'; "
    "img-src 'self' data:; font-src 'self' data:; "
    "connect-src 'self'; frame-ancestors 'none'; object-src 'none'; "
    "base-uri 'self'; form-action 'self';"
)

SCENARIOS: list[dict[str, Any]] = [
    {"id": "baseline_1280x800", "path": "/", "vw": 1280, "vh": 800, "dpr": 1, "textPct": 100, "mode": "top"},
    {"id": "baseline_390x844", "path": "/", "vw": 390, "vh": 844, "dpr": 1, "textPct": 100, "mode": "top"},
    {"id": "zoom200_640x400", "path": "/", "vw": 640, "vh": 400, "dpr": 2, "textPct": 100, "mode": "top"},
    {"id": "zoom200_text_1280x800", "path": "/", "vw": 1280, "vh": 800, "dpr": 1, "textPct": 200, "mode": "top"},
    {"id": "zoom400_wcag_320x256", "path": "/", "vw": 320, "vh": 256, "dpr": 4, "textPct": 100, "mode": "top"},
    {"id": "zoom400_320x200", "path": "/", "vw": 320, "vh": 200, "dpr": 4, "textPct": 100, "mode": "top"},
    {"id": "zoom400_text200_320x256", "path": "/", "vw": 320, "vh": 256, "dpr": 1, "textPct": 200, "mode": "top"},
    {
        "id": "error_alert_320x256",
        "path": "/callback?error=access_denied&state=invalid",
        "vw": 320,
        "vh": 256,
        "dpr": 4,
        "textPct": 100,
        "mode": "top",
    },
    {
        "id": "flush_bottom_focus_320x256",
        "path": "/callback?error=access_denied&state=invalid",
        "vw": 320,
        "vh": 256,
        "dpr": 4,
        "textPct": 100,
        "mode": "flush_bottom",
    },
]

MEASURE_JS = """() => {
  const docEl = document.documentElement;
  const body = document.body;
  const vw = window.innerWidth;
  const vh = window.innerHeight;

  const parseRgb = (s) => {
    const m = (s || '').match(/rgba?\\((\\d+),\\s*(\\d+),\\s*(\\d+)(?:,\\s*([\\d.]+))?\\)/);
    if (!m) return null;
    return [Number(m[1]), Number(m[2]), Number(m[3]), m[4] === undefined ? 1 : Number(m[4])];
  };
  const lum = ([r, g, b]) => {
    const c = [r, g, b].map(v => {
      v /= 255;
      return v <= 0.03928 ? v / 12.92 : Math.pow((v + 0.055) / 1.055, 2.4);
    });
    return 0.2126 * c[0] + 0.7152 * c[1] + 0.0722 * c[2];
  };
  const contrast = (c1, c2) => {
    if (!c1 || !c2) return null;
    const l1 = lum(c1), l2 = lum(c2);
    const hi = Math.max(l1, l2), lo = Math.min(l1, l2);
    return Math.round(((hi + 0.05) / (lo + 0.05)) * 100) / 100;
  };

  const bodyBg = parseRgb(getComputedStyle(body).backgroundColor);
  const section = document.querySelector('#root section');
  const h1 = document.querySelector('#root h1');
  const alertEl = document.querySelector('[data-testid="login-error-alert"]');
  const btn = document.querySelector('#root button');
  const contentEls = Array.from(document.querySelectorAll('#root h1, #root p, #root button'));

  const rectObj = (el) => {
    if (!el) return null;
    const r = el.getBoundingClientRect();
    return {
      x: Math.round(r.x * 100) / 100,
      y: Math.round(r.y * 100) / 100,
      right: Math.round(r.right * 100) / 100,
      bottom: Math.round(r.bottom * 100) / 100,
      width: Math.round(r.width * 100) / 100,
      height: Math.round(r.height * 100) / 100,
    };
  };

  const overlaps = [];
  for (let i = 0; i < contentEls.length; i++) {
    for (let j = i + 1; j < contentEls.length; j++) {
      const a = contentEls[i], b = contentEls[j];
      if (a.contains(b) || b.contains(a)) continue;
      const ra = a.getBoundingClientRect();
      const rb = b.getBoundingClientRect();
      const ox = Math.max(0, Math.min(ra.right, rb.right) - Math.max(ra.left, rb.left));
      const oy = Math.max(0, Math.min(ra.bottom, rb.bottom) - Math.max(ra.top, rb.top));
      if (ox > 0.5 && oy > 0.5) overlaps.push({ a: a.tagName.toLowerCase(), b: b.tagName.toLowerCase(), ox, oy });
    }
  }

  let alertInfo = null;
  if (alertEl) {
    const acs = getComputedStyle(alertEl);
    const fg = parseRgb(acs.color);
    const bg = parseRgb(acs.backgroundColor);
    const effBg = (bg && bg[3] > 0) ? bg : bodyBg;
    alertInfo = {
      role: alertEl.getAttribute('role'),
      text: (alertEl.innerText || alertEl.textContent || '').trim(),
      rect: rectObj(alertEl),
      backgroundColor: acs.backgroundColor,
      borderTopWidth: acs.borderTopWidth,
      borderTopColor: acs.borderTopColor,
      contrastFgBg: contrast(fg, effBg),
    };
  }

  let activeInfo = null;
  const focusRingOverlaps = [];
  const active = document.activeElement;
  if (active && active !== body && active !== docEl) {
    const r = active.getBoundingClientRect();
    const cs = getComputedStyle(active);
    const ow = parseFloat(cs.outlineWidth) || 0;
    const oo = parseFloat(cs.outlineOffset) || 0;
    const hasOutline = cs.outlineStyle !== 'none' && cs.outlineStyle !== 'hidden' && ow > 0;
    const exp = hasOutline ? (ow + Math.max(0, oo)) : 0;
    const ring = { left: r.left - exp, top: r.top - exp, right: r.right + exp, bottom: r.bottom + exp };
    for (const other of contentEls) {
      if (other === active || active.contains(other) || other.contains(active)) continue;
      const rb = other.getBoundingClientRect();
      const ox = Math.max(0, Math.min(ring.right, rb.right) - Math.max(ring.left, rb.left));
      const oy = Math.max(0, Math.min(ring.bottom, rb.bottom) - Math.max(ring.top, rb.top));
      if (ox > 0.5 && oy > 0.5) {
        focusRingOverlaps.push({
          overlappedTag: other.tagName.toLowerCase(),
          overlappedRole: other.getAttribute('role'),
          ox: Math.round(ox * 100) / 100,
          oy: Math.round(oy * 100) / 100,
        });
      }
    }
    const xs = [r.left + 2, (r.left + r.right) / 2, r.right - 2];
    const ys = [r.top + 2, (r.top + r.bottom) / 2, r.bottom - 2];
    let hit9 = 0;
    for (const x of xs) for (const y of ys) {
      if (x >= 0 && x <= vw && y >= 0 && y <= vh) {
        const t = document.elementFromPoint(x, y);
        if (t && (t === active || active.contains(t))) hit9++;
      }
    }
    const outlineRgb = parseRgb(cs.outlineColor);
    const outlineAlpha = outlineRgb ? outlineRgb[3] : 0;
    activeInfo = {
      tag: active.tagName.toLowerCase(),
      focusVisible: active.matches(':focus-visible'),
      rect: rectObj(active),
      outlineStyle: cs.outlineStyle,
      outlineWidthPx: Math.round(ow * 100) / 100,
      outlineOffsetPx: Math.round(oo * 100) / 100,
      outlineColor: cs.outlineColor,
      ringExpand: Math.round(exp * 100) / 100,
      outlineContrastVsCanvas: (hasOutline && outlineAlpha > 0) ? contrast(outlineRgb, bodyBg) : null,
      btnInViewport: r.left >= -0.5 && r.top >= -0.5 && r.right <= vw + 0.5 && r.bottom <= vh + 0.5,
      ringInViewport: ring.left >= -0.5 && ring.top >= -0.5 && ring.right <= vw + 0.5 && ring.bottom <= vh + 0.5,
      ringClippedSides: {
        left: ring.left < -0.5,
        top: ring.top < -0.5,
        right: ring.right > vw + 0.5,
        bottom: ring.bottom > vh + 0.5,
      },
      hit9,
    };
  }

  return {
    vw,
    vh,
    scrollX: Math.round(window.scrollX * 100) / 100,
    scrollY: Math.round(window.scrollY * 100) / 100,
    docScrollW: docEl.scrollWidth,
    docClientW: docEl.clientWidth,
    docScrollH: docEl.scrollHeight,
    docClientH: docEl.clientHeight,
    hOverflow: docEl.scrollWidth - docEl.clientWidth,
    vOverflow: docEl.scrollHeight - docEl.clientHeight,
    mainLandmarkCount: document.querySelectorAll('main, [role="main"]').length,
    sectionRect: rectObj(section),
    h1Rect: rectObj(h1),
    h1ScrollVsClientW: h1 ? [h1.scrollWidth, h1.clientWidth] : null,
    buttonRect: rectObj(btn),
    alertInfo,
    overlaps,
    focusRingOverlaps,
    activeInfo,
  };
}"""


def _iso_utc() -> str:
    return datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _sha256_file(path: pathlib.Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _dist_digest(dist_dir: pathlib.Path) -> tuple[int, str]:
    files = sorted(p for p in dist_dir.rglob("*") if p.is_file())
    h = hashlib.sha256()
    for f in files:
        rel = f.relative_to(dist_dir).as_posix()
        h.update(rel.encode("utf-8"))
        h.update(b"\0")
        h.update(hashlib.sha256(f.read_bytes()).digest())
    return len(files), h.hexdigest()


def _git_provenance(repo_root: pathlib.Path) -> dict[str, Any]:
    def _run(*args: str) -> str:
        res = subprocess.run(["git", *args], cwd=repo_root, capture_output=True, text=True, check=True)
        return res.stdout.strip()

    head = _run("rev-parse", "HEAD")
    dirty_raw = _run("status", "--porcelain")
    dirty_paths = [line[3:].strip() for line in dirty_raw.splitlines() if line.strip()]
    blobs = {}
    for rel in (
        "apps/web/src/features/auth/Login.tsx",
        "apps/web/src/shared/ui/Button.tsx",
        "apps/web/src/index.css",
    ):
        blobs[rel] = _run("rev-parse", f"HEAD:{rel}")
    return {
        "sourceRevision": head,
        "cleanCheckout": len(dirty_paths) == 0,
        "dirtyPaths": dirty_paths,
        "productBlobs": blobs,
    }


class DisposablePortalServer:
    """Serves built apps/web/dist under strict CSP with a synthetic OIDC /auth-config.js and authorize capture."""

    def __init__(self, dist_dir: pathlib.Path) -> None:
        self.dist_dir = dist_dir
        self.authorize_requests: list[dict[str, Any]] = []
        self._server: http.server.ThreadingHTTPServer | None = None
        self._thread: threading.Thread | None = None
        self.origin: str = ""

    def start(self) -> str:
        parent = self

        class Handler(http.server.BaseHTTPRequestHandler):
            def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
                return

            def _send(self, status: int, body: bytes, content_type: str) -> None:
                self.send_response(status)
                self.send_header("Content-Type", content_type)
                self.send_header("Content-Length", str(len(body)))
                self.send_header("Content-Security-Policy", STRICT_PORTAL_CSP)
                self.send_header("Cache-Control", "no-store")
                self.send_header("X-Content-Type-Options", "nosniff")
                self.end_headers()
                self.wfile.write(body)

            def do_GET(self) -> None:  # noqa: N802
                parsed = urllib.parse.urlsplit(self.path)
                path = parsed.path
                if path == "/auth-config.js":
                    cfg = {
                        "issuer": f"{parent.origin}/realms/saintvision",
                        "clientId": "sv-portal",
                        "scope": "openid inv.api",
                        "redirectUri": f"{parent.origin}/callback",
                    }
                    js = f"window.__SAINTVISION_CONFIG__ = {json.dumps(cfg)};\n".encode("utf-8")
                    self._send(200, js, "application/javascript; charset=utf-8")
                    return
                if path == "/realms/saintvision/protocol/openid-connect/auth":
                    qs = urllib.parse.parse_qs(parsed.query)
                    parent.authorize_requests.append(
                        {
                            "path": path,
                            "clientId": (qs.get("client_id") or [None])[0],
                            "responseType": (qs.get("response_type") or [None])[0],
                            "codeChallengeMethod": (qs.get("code_challenge_method") or [None])[0],
                            "hasCodeChallenge": bool((qs.get("code_challenge") or [""])[0]),
                            "hasState": bool((qs.get("state") or [""])[0]),
                            "hasNonce": bool((qs.get("nonce") or [""])[0]),
                            "redirectUri": (qs.get("redirect_uri") or [None])[0],
                        }
                    )
                    html = b"<!doctype html><html><body><p id='synthetic-idp-auth'>OIDC Authorize Reached</p></body></html>"
                    self._send(200, html, "text/html; charset=utf-8")
                    return
                if path == "/healthz":
                    self._send(200, b'{"status":"ok"}', "application/json")
                    return
                if path == "/__negative-control/csp-inline-script":
                    index_html = (parent.dist_dir / "index.html").read_text(encoding="utf-8")
                    mutated = index_html.replace(
                        "</body>",
                        "<script>window.__csp_neg_probe = 1;</script></body>",
                        1,
                    )
                    self._send(200, mutated.encode("utf-8"), "text/html; charset=utf-8")
                    return

                rel = path.lstrip("/") or "index.html"
                candidate = (parent.dist_dir / rel).resolve()
                try:
                    candidate.relative_to(parent.dist_dir.resolve())
                except ValueError:
                    self._send(404, b"Not Found", "text/plain")
                    return

                if candidate.is_file():
                    ctype, _ = mimetypes.guess_type(str(candidate))
                    self._send(200, candidate.read_bytes(), ctype or "application/octet-stream")
                    return
                if "." in pathlib.Path(rel).name:
                    self._send(404, b"Not Found", "text/plain")
                    return
                index_file = parent.dist_dir / "index.html"
                self._send(200, index_file.read_bytes(), "text/html; charset=utf-8")

        self._server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        port = self._server.server_address[1]
        self.origin = f"http://127.0.0.1:{port}"
        self._thread = threading.Thread(target=self._server.serve_forever, daemon=True)
        self._thread.start()
        return self.origin

    def stop(self) -> None:
        if self._server:
            self._server.shutdown()
            self._server.server_close()
            self._server = None


def _evaluate_scenario(
    sc: dict[str, Any],
    initial: dict[str, Any],
    after_tab1: dict[str, Any],
    tab2_tag: str | None,
    shift_tab_tag: str | None,
    csp_violations: list[Any] | None,
    page_errors: list[str],
    console_errors: list[str],
    *,
    csp_monitor_installed: bool = False,
) -> dict[str, Any]:
    a1 = after_tab1.get("activeInfo") or {}
    outline_style = a1.get("outlineStyle")
    outline_width_px = a1.get("outlineWidthPx")
    ring_expand = a1.get("ringExpand")
    outline_contrast = a1.get("outlineContrastVsCanvas")
    monitor_ok = bool(csp_monitor_installed and isinstance(csp_violations, list))
    recorded_violations = csp_violations if isinstance(csp_violations, list) else []
    checks = {
        "zeroHorizontalOverflow": initial["hOverflow"] == 0 and after_tab1["hOverflow"] == 0,
        "singleMainLandmark": initial["mainLandmarkCount"] == 1,
        "zeroElementOverlaps": len(initial["overlaps"]) == 0,
        "tabFocusesButton": a1.get("tag") == "button",
        "focusVisible": bool(a1.get("focusVisible")),
        "visibleOutlineExtent": (
            outline_style not in (None, "", "none", "hidden")
            and isinstance(outline_width_px, (int, float))
            and outline_width_px >= 1.5
            and isinstance(ring_expand, (int, float))
            and ring_expand >= 2.0
        ),
        "outlineContrastSufficient": (
            isinstance(outline_contrast, (int, float)) and outline_contrast >= 3.0
        ),
        "zeroFocusRingOverlaps": len(after_tab1["focusRingOverlaps"]) == 0,
        "buttonInViewportAfterTab": bool(a1.get("btnInViewport")),
        "focusRingUnclippedAfterTab": bool(a1.get("ringInViewport")),
        "buttonHit9": a1.get("hit9") == 9,
        "noKeyboardTrap": tab2_tag in ("body", "html") and shift_tab_tag == "button",
        "cspMonitorInstalled": monitor_ok,
        "zeroCspViolations": monitor_ok and len(recorded_violations) == 0,
        "zeroPageAndConsoleErrors": len(page_errors) == 0 and len(console_errors) == 0,
    }
    if sc["id"] in ("zoom400_wcag_320x256", "zoom400_320x200"):
        h1_rect = initial.get("h1Rect") or {}
        checks["h1VisibleOnInitialLoad"] = h1_rect.get("y", 999) < 60 and h1_rect.get("bottom", 999) <= sc["vh"]
    if sc["id"] in ("error_alert_320x256", "flush_bottom_focus_320x256"):
        al = initial.get("alertInfo") or {}
        checks["errorAlertStyledAndAccessible"] = (
            al.get("role") == "alert"
            and bool(al.get("text"))
            and (al.get("contrastFgBg") or 0) >= 4.5
            and al.get("borderTopWidth") not in (None, "0px")
        )
    passed = all(checks.values())
    return {
        "config": sc,
        "initial": {
            "hOverflow": initial["hOverflow"],
            "vOverflow": initial["vOverflow"],
            "mainLandmarkCount": initial["mainLandmarkCount"],
            "sectionRect": initial["sectionRect"],
            "h1Rect": initial["h1Rect"],
            "h1ScrollVsClientW": initial["h1ScrollVsClientW"],
            "buttonRect": initial["buttonRect"],
            "alertInfo": initial["alertInfo"],
            "elementOverlapsCount": len(initial["overlaps"]),
        },
        "afterTab1": {
            "scrollX": after_tab1["scrollX"],
            "scrollY": after_tab1["scrollY"],
            "activeInfo": a1,
            "focusRingOverlaps": after_tab1["focusRingOverlaps"],
        },
        "tab2Tag": tab2_tag,
        "shiftTabTag": shift_tab_tag,
        "cspMonitorInstalled": monitor_ok,
        "cspViolationCount": len(recorded_violations) if monitor_ok else None,
        "cspViolations": recorded_violations[:10] if monitor_ok else None,
        "pageErrors": page_errors,
        "consoleErrors": console_errors,
        "checks": checks,
        "passed": passed,
    }


def _default_playwright_cache_dir() -> pathlib.Path:
    env_dir = os.environ.get("PLAYWRIGHT_BROWSERS_PATH")
    if env_dir and env_dir != "0":
        return pathlib.Path(env_dir)
    if sys.platform == "win32":
        local_app = os.environ.get("LOCALAPPDATA")
        if local_app:
            return pathlib.Path(local_app) / "ms-playwright"
    if sys.platform == "darwin":
        return pathlib.Path.home() / "Library" / "Caches" / "ms-playwright"
    return pathlib.Path(os.environ.get("XDG_CACHE_HOME") or (pathlib.Path.home() / ".cache")) / "ms-playwright"


def _first_glob_file(root: pathlib.Path, patterns: list[str]) -> pathlib.Path | None:
    if not root.is_dir():
        return None
    for pat in patterns:
        matches = sorted(root.glob(pat))
        for m in matches:
            if m.is_file():
                return m
    return None


def _discover_browsers() -> dict[str, dict[str, Any]]:
    pw_root = _default_playwright_cache_dir()
    pw_chromium = _first_glob_file(
        pw_root,
        [
            "chromium-*/chrome-win64/chrome.exe",
            "chromium-*/chrome-win/chrome.exe",
            "chromium-*/chrome-linux/chrome",
            "chromium-*/chrome-linux64/chrome",
            "chromium-*/chrome-mac*/Chromium.app/Contents/MacOS/Chromium",
        ],
    )
    pw_webkit = _first_glob_file(
        pw_root,
        [
            "webkit-*/Playwright.exe",
            "webkit-*/pw_run.sh",
            "webkit-*/minibrowser-gtk/MiniBrowser",
            "webkit-*/Playwright.app/Contents/MacOS/Playwright",
        ],
    )

    firefox_candidates = [
        pathlib.Path(r"C:\Program Files\Mozilla Firefox\firefox.exe") if sys.platform == "win32" else None,
        pathlib.Path("/Applications/Firefox.app/Contents/MacOS/firefox") if sys.platform == "darwin" else None,
        pathlib.Path(shutil.which("firefox")) if shutil.which("firefox") else None,
    ]
    firefox_path = next((p for p in firefox_candidates if p and p.is_file()), None)

    return {
        "chromium": {
            "engine": "blink",
            "driver": "playwright-chromium",
            "installed": pw_chromium is not None,
            "executablePath": str(pw_chromium) if pw_chromium else None,
        },
        "firefox": {
            "engine": "gecko",
            "driver": "native-w3c-webdriver-bidi",
            "installed": firefox_path is not None,
            "executablePath": str(firefox_path) if firefox_path else None,
        },
        "webkit": {
            "engine": "webkit",
            "driver": "playwright-webkit",
            "coverageScope": "webkit-engine-only-not-safari",
            "installed": pw_webkit is not None,
            "executablePath": str(pw_webkit) if pw_webkit else None,
        },
    }


PLAYWRIGHT_CSP_INIT_SCRIPT = """(() => {
  window.__cspViolations = [];
  window.__cspMonitorInstalled = true;
  document.addEventListener('securitypolicyviolation', (e) => {
    window.__cspViolations.push({
      effectiveDirective: e.effectiveDirective || '',
      violatedDirective: e.violatedDirective || '',
      blockedURI: e.blockedURI || '',
    });
  });
})();"""

READ_CSP_MONITOR_JS = """() => ({
  installed: window.__cspMonitorInstalled === true && Array.isArray(window.__cspViolations),
  violations: Array.isArray(window.__cspViolations) ? window.__cspViolations : null,
})"""


def _run_playwright_engine(engine: str, srv: DisposablePortalServer) -> dict[str, Any]:
    from playwright.sync_api import sync_playwright

    with sync_playwright() as p:
        launcher = getattr(p, engine)
        browser = launcher.launch(headless=True)
        try:
            res: dict[str, Any] = {
                "browser": engine,
                "engine": "blink" if engine == "chromium" else "webkit",
                "driver": f"playwright-{engine}",
                "version": browser.version,
                "status": "executed",
                "scenarios": {},
            }
            for sc in SCENARIOS:
                ctx = browser.new_context(viewport={"width": sc["vw"], "height": sc["vh"]}, device_scale_factor=sc["dpr"])
                page = ctx.new_page()
                page_errors: list[str] = []
                console_errors: list[str] = []
                page.on("pageerror", lambda e: page_errors.append(str(e)))
                page.on("console", lambda m: console_errors.append(m.text) if m.type == "error" else None)
                page.add_init_script(PLAYWRIGHT_CSP_INIT_SCRIPT)
                page.goto(f"{srv.origin}{sc['path']}", wait_until="networkidle", timeout=15000)
                page.locator("h1").wait_for(state="visible", timeout=10000)
                page.wait_for_timeout(150)

                if sc["textPct"] != 100:
                    page.evaluate(f"document.documentElement.style.fontSize = '{sc['textPct']}%';")
                    page.wait_for_timeout(100)

                initial = page.evaluate(MEASURE_JS)

                if sc["mode"] == "flush_bottom":
                    btn_bottom = initial["buttonRect"]["bottom"]
                    sy = max(0, round(btn_bottom - sc["vh"]))
                    page.evaluate(f"window.scrollTo(0, {sy});")
                    page.wait_for_timeout(100)

                page.keyboard.press("Tab")
                page.wait_for_timeout(300)
                after_tab1 = page.evaluate(MEASURE_JS)

                page.keyboard.press("Tab")
                page.wait_for_timeout(100)
                tab2_tag = page.evaluate("() => document.activeElement ? document.activeElement.tagName.toLowerCase() : null")
                page.keyboard.press("Shift+Tab")
                page.wait_for_timeout(150)
                shift_tab_tag = page.evaluate("() => document.activeElement ? document.activeElement.tagName.toLowerCase() : null")
                csp_state = page.evaluate(READ_CSP_MONITOR_JS)

                res["scenarios"][sc["id"]] = _evaluate_scenario(
                    sc,
                    initial,
                    after_tab1,
                    tab2_tag,
                    shift_tab_tag,
                    csp_state["violations"],
                    page_errors,
                    console_errors,
                    csp_monitor_installed=bool(csp_state["installed"]),
                )
                ctx.close()

            # Negative control 1: real inline-script CSP violation is recorded by the init listener and fails _evaluate_scenario
            neg_csp_sc = {"id": "neg_csp_inline_script", "path": "/__negative-control/csp-inline-script", "vw": 1280, "vh": 800, "dpr": 1, "textPct": 100, "mode": "top"}
            ctx = browser.new_context(viewport={"width": 1280, "height": 800})
            page = ctx.new_page()
            neg_page_errors: list[str] = []
            neg_console_errors: list[str] = []
            page.on("pageerror", lambda e: neg_page_errors.append(str(e)))
            page.on("console", lambda m: neg_console_errors.append(m.text) if m.type == "error" else None)
            page.add_init_script(PLAYWRIGHT_CSP_INIT_SCRIPT)
            page.goto(f"{srv.origin}{neg_csp_sc['path']}", wait_until="networkidle", timeout=15000)
            page.locator("h1").wait_for(state="visible", timeout=10000)
            page.wait_for_timeout(150)
            neg_init = page.evaluate(MEASURE_JS)
            page.keyboard.press("Tab")
            page.wait_for_timeout(200)
            neg_tab1 = page.evaluate(MEASURE_JS)
            neg_csp_state = page.evaluate(READ_CSP_MONITOR_JS)
            neg_csp_eval = _evaluate_scenario(
                neg_csp_sc,
                neg_init,
                neg_tab1,
                "body",
                "button",
                neg_csp_state["violations"],
                neg_page_errors,
                neg_console_errors,
                csp_monitor_installed=bool(neg_csp_state["installed"]),
            )
            ctx.close()

            # Negative control 2: mutating focused button outlineStyle='none' fails _evaluate_scenario on visibleOutlineExtent & outlineContrastSufficient
            neg_outline_sc = dict(SCENARIOS[0], id="neg_missing_outline")
            ctx = browser.new_context(viewport={"width": 1280, "height": 800})
            page = ctx.new_page()
            page.add_init_script(PLAYWRIGHT_CSP_INIT_SCRIPT)
            page.goto(f"{srv.origin}/", wait_until="networkidle", timeout=15000)
            page.locator("h1").wait_for(state="visible", timeout=10000)
            page.wait_for_timeout(150)
            neg_out_init = page.evaluate(MEASURE_JS)
            page.keyboard.press("Tab")
            page.wait_for_timeout(200)
            page.evaluate("() => { if (document.activeElement) document.activeElement.style.outlineStyle = 'none'; }")
            page.wait_for_timeout(50)
            neg_out_tab1 = page.evaluate(MEASURE_JS)
            neg_out_csp = page.evaluate(READ_CSP_MONITOR_JS)
            neg_out_eval = _evaluate_scenario(
                neg_outline_sc,
                neg_out_init,
                neg_out_tab1,
                "body",
                "button",
                neg_out_csp["violations"],
                [],
                [],
                csp_monitor_installed=bool(neg_out_csp["installed"]),
            )
            ctx.close()

            res["negativeControls"] = {
                "cspInlineScriptViolation": {
                    "cspMonitorInstalled": neg_csp_eval["cspMonitorInstalled"],
                    "cspViolationCount": neg_csp_eval["cspViolationCount"],
                    "cspViolations": neg_csp_eval["cspViolations"],
                    "zeroCspViolationsCheck": neg_csp_eval["checks"]["zeroCspViolations"],
                    "scenarioPassed": neg_csp_eval["passed"],
                    "failedForIntendedReason": (
                        neg_csp_eval["cspMonitorInstalled"] is True
                        and (neg_csp_eval["cspViolationCount"] or 0) >= 1
                        and neg_csp_eval["checks"]["zeroCspViolations"] is False
                        and neg_csp_eval["passed"] is False
                    ),
                },
                "missingOutlineRejected": {
                    "outlineStyle": (neg_out_eval["afterTab1"]["activeInfo"] or {}).get("outlineStyle"),
                    "outlineWidthPx": (neg_out_eval["afterTab1"]["activeInfo"] or {}).get("outlineWidthPx"),
                    "ringExpand": (neg_out_eval["afterTab1"]["activeInfo"] or {}).get("ringExpand"),
                    "outlineContrastVsCanvas": (neg_out_eval["afterTab1"]["activeInfo"] or {}).get("outlineContrastVsCanvas"),
                    "visibleOutlineExtentCheck": neg_out_eval["checks"]["visibleOutlineExtent"],
                    "outlineContrastSufficientCheck": neg_out_eval["checks"]["outlineContrastSufficient"],
                    "scenarioPassed": neg_out_eval["passed"],
                    "failedForIntendedReason": (
                        (neg_out_eval["afterTab1"]["activeInfo"] or {}).get("outlineStyle") == "none"
                        and (neg_out_eval["afterTab1"]["activeInfo"] or {}).get("ringExpand") == 0
                        and neg_out_eval["checks"]["visibleOutlineExtent"] is False
                        and neg_out_eval["checks"]["outlineContrastSufficient"] is False
                        and neg_out_eval["passed"] is False
                    ),
                },
            }

            # Normal login initiation preservation check
            srv.authorize_requests.clear()
            ctx = browser.new_context(viewport={"width": 1280, "height": 800})
            page = ctx.new_page()
            page.goto(f"{srv.origin}/", wait_until="networkidle", timeout=15000)
            page.get_by_role("button", name="조직 계정으로 로그인").click()
            page.locator("#synthetic-idp-auth").wait_for(state="visible", timeout=10000)
            auth_req = srv.authorize_requests[-1] if srv.authorize_requests else None
            res["normalLoginInitiation"] = {
                "authorizeRequest": auth_req,
                "passed": bool(
                    auth_req
                    and auth_req["clientId"] == "sv-portal"
                    and auth_req["responseType"] == "code"
                    and auth_req["codeChallengeMethod"] == "S256"
                    and auth_req["hasCodeChallenge"]
                    and auth_req["hasState"]
                    and auth_req["hasNonce"]
                ),
            }
            ctx.close()

            res["passed"] = (
                all(v["passed"] for v in res["scenarios"].values())
                and res["normalLoginInitiation"]["passed"]
                and res["negativeControls"]["cspInlineScriptViolation"]["failedForIntendedReason"]
                and res["negativeControls"]["missingOutlineRejected"]["failedForIntendedReason"]
            )
            return res
        finally:
            browser.close()


def _bidi_unwrap(val: Any) -> Any:
    if not isinstance(val, dict):
        return val
    t = val.get("type")
    if t in ("string", "number", "boolean"):
        return val.get("value")
    if t in ("null", "undefined"):
        return None
    return val.get("value")


async def _run_firefox_bidi_async(exe_path: str, srv: DisposablePortalServer) -> dict[str, Any]:
    import websockets

    sock = socket.socket()
    sock.bind(("127.0.0.1", 0))
    port = sock.getsockname()[1]
    sock.close()

    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as profile_dir:
        proc = subprocess.Popen(
            [exe_path, "-headless", "-no-remote", "-profile", profile_dir, f"--remote-debugging-port={port}"],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )
        try:
            ver_info: dict[str, Any] = {}
            for _ in range(40):
                await asyncio.sleep(0.25)
                try:
                    with urllib.request.urlopen(f"http://127.0.0.1:{port}/json/version", timeout=1) as r:
                        ver_info = json.loads(r.read().decode("utf-8"))
                        break
                except Exception:
                    continue
            if not ver_info:
                raise RuntimeError("Firefox WebDriver BiDi endpoint did not become ready")

            res: dict[str, Any] = {
                "browser": "firefox",
                "engine": "gecko",
                "driver": "native-w3c-webdriver-bidi",
                "version": ver_info.get("Browser", "Firefox"),
                "status": "executed",
                "scenarios": {},
            }

            async with websockets.connect(f"ws://127.0.0.1:{port}/session", max_size=4 * 1024 * 1024) as ws:
                msg_id = 0
                events: list[dict[str, Any]] = []

                async def cmd(method: str, params: dict[str, Any] | None = None) -> dict[str, Any]:
                    nonlocal msg_id
                    msg_id += 1
                    cid = msg_id
                    await ws.send(json.dumps({"id": cid, "method": method, "params": params or {}}))
                    while True:
                        raw = await asyncio.wait_for(ws.recv(), timeout=20.0)
                        obj = json.loads(raw)
                        if obj.get("id") == cid:
                            if obj.get("type") == "error":
                                raise RuntimeError(f"BiDi error on {method}: {obj}")
                            return obj.get("result", {})
                        events.append(obj)

                async def eval_json(ctx_id: str, expr: str, sandbox: str | None = None) -> Any:
                    target: dict[str, Any] = {"context": ctx_id}
                    if sandbox:
                        target["sandbox"] = sandbox
                    out = await cmd(
                        "script.evaluate",
                        {"expression": f"JSON.stringify(({expr}))", "target": target, "awaitPromise": True, "resultOwnership": "none"},
                    )
                    if out.get("type") == "exception":
                        raise RuntimeError(f"JS exception: {out.get('exceptionDetails')}")
                    return json.loads(_bidi_unwrap(out.get("result")) or "null")

                async def wait_pred(ctx_id: str, expr: str, timeout_s: float = 10.0) -> None:
                    deadline = time.monotonic() + timeout_s
                    while time.monotonic() < deadline:
                        if await eval_json(ctx_id, f"Boolean({expr})"):
                            return
                        await asyncio.sleep(0.15)
                    raise TimeoutError(f"Timed out waiting for: {expr}")

                async def press_key(ctx_id: str, key: str, shift: bool = False) -> None:
                    actions: list[dict[str, Any]] = []
                    if shift:
                        actions.append({"type": "keyDown", "value": "\uE008"})
                    actions.append({"type": "keyDown", "value": key})
                    actions.append({"type": "keyUp", "value": key})
                    if shift:
                        actions.append({"type": "keyUp", "value": "\uE008"})
                    await cmd(
                        "input.performActions",
                        {"context": ctx_id, "actions": [{"type": "key", "id": "kbd", "actions": actions}]},
                    )

                await cmd("session.new", {"capabilities": {"alwaysMatch": {}}})
                await cmd("session.subscribe", {"events": ["log.entryAdded"]})
                csp_sandbox = "login_csp_probe"
                await cmd(
                    "script.addPreloadScript",
                    {
                        "sandbox": csp_sandbox,
                        "functionDeclaration": """() => {
                          globalThis.__cspViolations = [];
                          globalThis.__cspMonitorInstalled = true;
                          document.addEventListener('securitypolicyviolation', (e) => {
                            globalThis.__cspViolations.push({
                              effectiveDirective: e.effectiveDirective || '',
                              violatedDirective: e.violatedDirective || '',
                              blockedURI: e.blockedURI || '',
                            });
                          });
                        }""",
                    },
                )

                read_bidi_csp_expr = (
                    "({ installed: globalThis.__cspMonitorInstalled === true && Array.isArray(globalThis.__cspViolations), "
                    "violations: Array.isArray(globalThis.__cspViolations) ? globalThis.__cspViolations : null })"
                )

                for sc in SCENARIOS:
                    created = await cmd("browsingContext.create", {"type": "tab"})
                    ctx_id = created["context"]
                    events.clear()
                    await cmd("browsingContext.setViewport", {"context": ctx_id, "viewport": {"width": sc["vw"], "height": sc["vh"]}})
                    await cmd("browsingContext.navigate", {"context": ctx_id, "url": f"{srv.origin}{sc['path']}", "wait": "complete"})
                    await wait_pred(ctx_id, "document.querySelector('#root h1') && document.querySelector('#root button')")
                    if sc["path"].startswith("/callback"):
                        await wait_pred(ctx_id, "document.querySelector('[data-testid=\"login-error-alert\"]')")
                    await asyncio.sleep(0.15)

                    if sc["textPct"] != 100:
                        await eval_json(ctx_id, f"(document.documentElement.style.fontSize = '{sc['textPct']}%', true)")
                        await asyncio.sleep(0.15)

                    initial = await eval_json(ctx_id, f"({MEASURE_JS})()")

                    if sc["mode"] == "flush_bottom":
                        sy = max(0, round(initial["buttonRect"]["bottom"] - sc["vh"]))
                        await eval_json(ctx_id, f"(window.scrollTo(0, {sy}), true)")
                        await asyncio.sleep(0.15)

                    await press_key(ctx_id, "\uE004")  # Tab
                    await asyncio.sleep(0.3)
                    after_tab1 = await eval_json(ctx_id, f"({MEASURE_JS})()")

                    await press_key(ctx_id, "\uE004")  # Tab out (proves no keyboard trap)
                    await asyncio.sleep(0.15)
                    tab2_tag = await eval_json(ctx_id, "document.activeElement ? document.activeElement.tagName.toLowerCase() : null")
                    csp_first = await eval_json(ctx_id, read_bidi_csp_expr, sandbox=csp_sandbox)

                    # Reverse Shift+Tab from a fresh document focus (Firefox's Tab-2 enters browser chrome)
                    await cmd("browsingContext.navigate", {"context": ctx_id, "url": f"{srv.origin}{sc['path']}", "wait": "complete"})
                    await wait_pred(ctx_id, "document.querySelector('#root button')")
                    await asyncio.sleep(0.15)
                    await press_key(ctx_id, "\uE004", shift=True)
                    await asyncio.sleep(0.2)
                    shift_tab_tag = await eval_json(ctx_id, "document.activeElement ? document.activeElement.tagName.toLowerCase() : null")

                    csp_second = await eval_json(ctx_id, read_bidi_csp_expr, sandbox=csp_sandbox)
                    monitor_ok = bool(csp_first and csp_first.get("installed") and csp_second and csp_second.get("installed"))
                    combined_csp: list[Any] | None = (
                        (csp_first["violations"] + csp_second["violations"]) if monitor_ok else None
                    )
                    page_errors = [
                        e.get("params", {}).get("text", "")
                        for e in events
                        if e.get("method") == "log.entryAdded" and e.get("params", {}).get("type") == "javascript" and e.get("params", {}).get("level") == "error"
                    ]
                    console_errors = [
                        e.get("params", {}).get("text", "")
                        for e in events
                        if e.get("method") == "log.entryAdded" and e.get("params", {}).get("type") == "console" and e.get("params", {}).get("level") == "error"
                    ]
                    res["scenarios"][sc["id"]] = _evaluate_scenario(
                        sc,
                        initial,
                        after_tab1,
                        tab2_tag,
                        shift_tab_tag,
                        combined_csp,
                        page_errors,
                        console_errors,
                        csp_monitor_installed=monitor_ok,
                    )
                    await cmd("browsingContext.close", {"context": ctx_id})

                # Negative control 1 (Firefox BiDi): real inline-script CSP violation recorded by preload monitor
                neg_csp_sc = {"id": "neg_csp_inline_script", "path": "/__negative-control/csp-inline-script", "vw": 1280, "vh": 800, "dpr": 1, "textPct": 100, "mode": "top"}
                created = await cmd("browsingContext.create", {"type": "tab"})
                ctx_id = created["context"]
                events.clear()
                await cmd("browsingContext.setViewport", {"context": ctx_id, "viewport": {"width": 1280, "height": 800}})
                await cmd("browsingContext.navigate", {"context": ctx_id, "url": f"{srv.origin}{neg_csp_sc['path']}", "wait": "complete"})
                await wait_pred(ctx_id, "document.querySelector('#root h1') && document.querySelector('#root button')")
                await asyncio.sleep(0.15)
                neg_init = await eval_json(ctx_id, f"({MEASURE_JS})()")
                await press_key(ctx_id, "\uE004")
                await asyncio.sleep(0.2)
                neg_tab1 = await eval_json(ctx_id, f"({MEASURE_JS})()")
                neg_csp_state = await eval_json(ctx_id, read_bidi_csp_expr, sandbox=csp_sandbox)
                neg_csp_eval = _evaluate_scenario(
                    neg_csp_sc,
                    neg_init,
                    neg_tab1,
                    "body",
                    "button",
                    neg_csp_state["violations"] if neg_csp_state else None,
                    [],
                    [],
                    csp_monitor_installed=bool(neg_csp_state and neg_csp_state.get("installed")),
                )
                await cmd("browsingContext.close", {"context": ctx_id})

                # Negative control 2 (Firefox BiDi): outlineStyle='none' on focused button fails _evaluate_scenario
                neg_outline_sc = dict(SCENARIOS[0], id="neg_missing_outline")
                created = await cmd("browsingContext.create", {"type": "tab"})
                ctx_id = created["context"]
                events.clear()
                await cmd("browsingContext.setViewport", {"context": ctx_id, "viewport": {"width": 1280, "height": 800}})
                await cmd("browsingContext.navigate", {"context": ctx_id, "url": f"{srv.origin}/", "wait": "complete"})
                await wait_pred(ctx_id, "document.querySelector('#root h1') && document.querySelector('#root button')")
                await asyncio.sleep(0.15)
                neg_out_init = await eval_json(ctx_id, f"({MEASURE_JS})()")
                await press_key(ctx_id, "\uE004")
                await asyncio.sleep(0.2)
                await eval_json(ctx_id, "(document.activeElement && (document.activeElement.style.outlineStyle = 'none'), true)")
                await asyncio.sleep(0.05)
                neg_out_tab1 = await eval_json(ctx_id, f"({MEASURE_JS})()")
                neg_out_csp = await eval_json(ctx_id, read_bidi_csp_expr, sandbox=csp_sandbox)
                neg_out_eval = _evaluate_scenario(
                    neg_outline_sc,
                    neg_out_init,
                    neg_out_tab1,
                    "body",
                    "button",
                    neg_out_csp["violations"] if neg_out_csp else None,
                    [],
                    [],
                    csp_monitor_installed=bool(neg_out_csp and neg_out_csp.get("installed")),
                )
                await cmd("browsingContext.close", {"context": ctx_id})

                res["negativeControls"] = {
                    "cspInlineScriptViolation": {
                        "cspMonitorInstalled": neg_csp_eval["cspMonitorInstalled"],
                        "cspViolationCount": neg_csp_eval["cspViolationCount"],
                        "cspViolations": neg_csp_eval["cspViolations"],
                        "zeroCspViolationsCheck": neg_csp_eval["checks"]["zeroCspViolations"],
                        "scenarioPassed": neg_csp_eval["passed"],
                        "failedForIntendedReason": (
                            neg_csp_eval["cspMonitorInstalled"] is True
                            and (neg_csp_eval["cspViolationCount"] or 0) >= 1
                            and neg_csp_eval["checks"]["zeroCspViolations"] is False
                            and neg_csp_eval["passed"] is False
                        ),
                    },
                    "missingOutlineRejected": {
                        "outlineStyle": (neg_out_eval["afterTab1"]["activeInfo"] or {}).get("outlineStyle"),
                        "outlineWidthPx": (neg_out_eval["afterTab1"]["activeInfo"] or {}).get("outlineWidthPx"),
                        "ringExpand": (neg_out_eval["afterTab1"]["activeInfo"] or {}).get("ringExpand"),
                        "outlineContrastVsCanvas": (neg_out_eval["afterTab1"]["activeInfo"] or {}).get("outlineContrastVsCanvas"),
                        "visibleOutlineExtentCheck": neg_out_eval["checks"]["visibleOutlineExtent"],
                        "outlineContrastSufficientCheck": neg_out_eval["checks"]["outlineContrastSufficient"],
                        "scenarioPassed": neg_out_eval["passed"],
                        "failedForIntendedReason": (
                            (neg_out_eval["afterTab1"]["activeInfo"] or {}).get("outlineStyle") == "none"
                            and (neg_out_eval["afterTab1"]["activeInfo"] or {}).get("ringExpand") == 0
                            and neg_out_eval["checks"]["visibleOutlineExtent"] is False
                            and neg_out_eval["checks"]["outlineContrastSufficient"] is False
                            and neg_out_eval["passed"] is False
                        ),
                    },
                }

                # Normal login initiation preservation check
                srv.authorize_requests.clear()
                created = await cmd("browsingContext.create", {"type": "tab"})
                ctx_id = created["context"]
                await cmd("browsingContext.setViewport", {"context": ctx_id, "viewport": {"width": 1280, "height": 800}})
                await cmd("browsingContext.navigate", {"context": ctx_id, "url": f"{srv.origin}/", "wait": "complete"})
                await wait_pred(ctx_id, "document.querySelector('#root button')")
                await eval_json(ctx_id, "(document.querySelector('#root button').click(), true)")
                await wait_pred(ctx_id, "document.querySelector('#synthetic-idp-auth')")
                auth_req = srv.authorize_requests[-1] if srv.authorize_requests else None
                res["normalLoginInitiation"] = {
                    "authorizeRequest": auth_req,
                    "passed": bool(
                        auth_req
                        and auth_req["clientId"] == "sv-portal"
                        and auth_req["responseType"] == "code"
                        and auth_req["codeChallengeMethod"] == "S256"
                        and auth_req["hasCodeChallenge"]
                        and auth_req["hasState"]
                        and auth_req["hasNonce"]
                    ),
                }
                await cmd("browsingContext.close", {"context": ctx_id})

            res["passed"] = (
                all(v["passed"] for v in res["scenarios"].values())
                and res["normalLoginInitiation"]["passed"]
                and res["negativeControls"]["cspInlineScriptViolation"]["failedForIntendedReason"]
                and res["negativeControls"]["missingOutlineRejected"]["failedForIntendedReason"]
            )
            return res
        finally:
            proc.terminate()
            try:
                proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                proc.kill()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Verify public Login zoom, reflow, landmark, error alert, and focus ring.")
    parser.add_argument("--dist-dir", type=pathlib.Path, default=DEFAULT_DIST_DIR)
    parser.add_argument("--browsers", default="chromium,firefox,webkit")
    parser.add_argument("--require-all-requested", action="store_true", help="Exit 1 if any requested browser is not installed.")
    parser.add_argument("--output", type=pathlib.Path, default=None)
    args = parser.parse_args(argv)

    dist_dir = args.dist_dir.resolve()
    if not (dist_dir / "index.html").is_file():
        print(f"ERROR: built bundle missing index.html at {dist_dir}", file=sys.stderr)
        return 1

    requested = [b.strip().lower() for b in args.browsers.split(",") if b.strip()]
    discovered = _discover_browsers()
    prov_before = _git_provenance(ROOT)
    dist_count, dist_sha = _dist_digest(dist_dir)

    try:
        pw_version = importlib.metadata.version("playwright")
    except Exception:
        pw_version = None

    srv = DisposablePortalServer(dist_dir)
    srv.start()
    results: dict[str, Any] = {}
    executed: list[str] = []
    unavailable: list[str] = []
    try:
        # Run Firefox BiDi (asyncio) before Playwright sync_playwright to avoid cross-loop teardown warnings.
        ordered = [k for k in requested if k == "firefox"] + [k for k in requested if k != "firefox"]
        for key in ordered:
            info = discovered.get(key)
            if not info or not info.get("installed"):
                unavailable.append(key)
                results[key] = {
                    "browser": key,
                    "status": "not_installed",
                    "engine": info.get("engine") if info else "unknown",
                    "driver": info.get("driver") if info else "unknown",
                }
                continue
            if key in ("chromium", "webkit"):
                results[key] = _run_playwright_engine(key, srv)
            elif key == "firefox":
                results[key] = asyncio.run(_run_firefox_bidi_async(info["executablePath"], srv))
            executed.append(key)
    finally:
        srv.stop()

    prov_after = _git_provenance(ROOT)
    all_executed_passed = len(executed) > 0 and all(results[k].get("passed") for k in executed)
    coverage_ok = (len(unavailable) == 0) if args.require_all_requested else (len(executed) > 0)
    overall_pass = all_executed_passed and coverage_ok

    report = {
        "schemaVersion": "1.0.0",
        "verifier": "tools/verify_public_login_zoom_reflow_browser.py",
        "recordedAtUtc": _iso_utc(),
        "provenance": {
            **prov_before,
            "cleanCheckoutAfter": prov_after["cleanCheckout"],
            "verifierSha256": _sha256_file(pathlib.Path(__file__).resolve()),
            "distFileCount": dist_count,
            "distSha256": dist_sha,
            "pythonVersion": platform.python_version(),
            "playwrightVersion": pw_version,
            "platform": platform.platform(),
        },
        "boundaries": {
            "disposableLoopbackServer": True,
            "strictPortalCsp": STRICT_PORTAL_CSP,
            "authenticatedJourneyAttempted": False,
            "manualOperatorAttestation": False,
        },
        "requestedBrowsers": requested,
        "executedBrowsers": executed,
        "unavailableRequestedBrowsers": unavailable,
        "allExecutedBrowsersPassed": all_executed_passed,
        "overallPassed": overall_pass,
        "browserMatrix": results,
    }

    if args.output:
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    print(
        f"PUBLIC_LOGIN_ZOOM_REFLOW: overallPassed={overall_pass} "
        f"executed={executed} unavailable={unavailable}"
    )
    for k in executed:
        br = results[k]
        failed_sc = [sid for sid, sc in br["scenarios"].items() if not sc["passed"]]
        nc = br.get("negativeControls") or {}
        neg_csp_ok = (nc.get("cspInlineScriptViolation") or {}).get("failedForIntendedReason")
        neg_out_ok = (nc.get("missingOutlineRejected") or {}).get("failedForIntendedReason")
        print(
            f"  {k} ({br['version']}): passed={br['passed']} "
            f"scenarios={len(br['scenarios'])-len(failed_sc)}/{len(br['scenarios'])} "
            f"normalLogin={br['normalLoginInitiation']['passed']} "
            f"negCsp={neg_csp_ok} negOutline={neg_out_ok} failed={failed_sc}"
        )
    return 0 if overall_pass else 1


if __name__ == "__main__":
    raise SystemExit(main())
