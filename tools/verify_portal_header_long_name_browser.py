#!/usr/bin/env python3
"""Real-browser probe: long human display name in the shared Classic Portal Header badge at 390x844.

Closes the evidence gap left by the jsdom-only long-name test
(apps/web/tests/portal-header-responsive-a11y.test.tsx). It reuses the mock routes, synthetic
fixtures and PKCE product entry of tools/verify_portal_header_responsive_browser.py and only
overrides the synthetic /oauth/token response so it carries an unsigned synthetic id_token whose
`name` claim is long. Everything is mock contract data: no real IdP, user, credential or hardware.

Checks, at 390x844 through the product entry (index.html -> main.tsx -> App.tsx -> Header):
  * the badge span shows the claim name and its `title` is exactly the full claim name;
  * the span is clipped by the 180px ellipsis (scrollWidth > clientWidth, computed styles);
  * the raw `oidc:<64hex>` subject is absent from body text, every attribute and the header HTML;
  * header and document width stay at 390 with no horizontal scroll, and no page errors occur.

Usage (from a clean checkout, after `npm ci` in apps/web):
  python tools/verify_portal_header_long_name_browser.py --output <receipt.json> [--repo <checkout>]

`--repo` lets the probe run from outside the checkout so the measured tree stays clean; the
receipt records the probe's own sha256 either way.
"""

from __future__ import annotations

import argparse
import base64
import datetime
import hashlib
import importlib.util
import json
import os
import platform
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

PROBE_REPO_PATH = "tools/verify_portal_header_long_name_browser.py"
VERIFIER_REPO_PATH = "tools/verify_portal_header_responsive_browser.py"
LONG_NAME = "Dr. Elizabeth Montgomery-Worthington Chief Radiologist"
RAW_HEX = "a" * 64
CLIENT_ID = "saintvision-header-check"


def _b64(obj: dict[str, Any]) -> str:
    return base64.urlsafe_b64encode(json.dumps(obj).encode()).rstrip(b"=").decode()


def _synthetic_id_token() -> str:
    now = int(time.time())
    claims = {"sub": "usr_header_check", "aud": CLIENT_ID, "iat": now, "exp": now + 3600, "name": LONG_NAME}
    return _b64({"alg": "none", "typ": "JWT"}) + "." + _b64(claims) + ".synthetic-unsigned"


def _git(repo: Path, *args: str) -> str:
    return subprocess.check_output(["git", *args], cwd=str(repo), text=True).strip()


def _provenance(repo: Path, verifier_path: Path, run_context: str) -> dict[str, Any]:
    porcelain = _git(repo, "status", "--porcelain")
    prov: dict[str, Any] = {
        "sourceRevision": _git(repo, "rev-parse", "HEAD"),
        "cleanCheckout": porcelain == "",
        "dirtyPaths": [line.strip() for line in porcelain.splitlines() if line.strip()],
        "probePath": PROBE_REPO_PATH,
        "probeSha256": hashlib.sha256(Path(__file__).resolve().read_bytes()).hexdigest(),
        "verifierPath": VERIFIER_REPO_PATH,
        "verifierSha256": hashlib.sha256(verifier_path.read_bytes()).hexdigest(),
        "productBlobs": {
            p: _git(repo, "rev-parse", f"HEAD:{p}")
            for p in ("apps/web/src/shared/ui/Header.tsx", "apps/web/src/features/auth/session.ts")
        },
        "productEntryPath": "apps/web/index.html -> apps/web/src/main.tsx -> apps/web/src/app/App.tsx -> Header",
        "pythonVersion": platform.python_version(),
        "nodeVersion": subprocess.check_output(["node", "--version"], text=True).strip(),
    }
    if run_context:
        prov["runContext"] = run_context
    return prov


def _load_verifier(verifier_path: Path) -> Any:
    spec = importlib.util.spec_from_file_location("verify_portal_header_responsive_browser", verifier_path)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


INSPECT_JS = """([longName, rawHex]) => {
  const span = [...document.querySelectorAll('header span[title]')]
    .find(s => (s.textContent || '').includes('\\u{1F464}'));
  const cs = span ? getComputedStyle(span) : null;
  const r = span ? span.getBoundingClientRect() : null;
  const attrHit = [...document.querySelectorAll('*')]
    .some(el => [...el.attributes].some(a => a.value.includes(rawHex)));
  const header = document.querySelector('header');
  return {
    spanFound: !!span,
    spanTitle: span ? span.title : null,
    spanText: span ? span.textContent : null,
    titleEqualsFullName: !!span && span.title === longName,
    truncatedByEllipsis: !!span && span.scrollWidth > span.clientWidth,
    spanScrollWidth: span ? span.scrollWidth : null,
    spanClientWidth: span ? span.clientWidth : null,
    spanRect: r ? { left: Math.round(r.left), right: Math.round(r.right), width: Math.round(r.width) } : null,
    ellipsisStyle: cs ? { maxWidth: cs.maxWidth, overflow: cs.overflow, textOverflow: cs.textOverflow, whiteSpace: cs.whiteSpace } : null,
    rawSubjectAbsentFromText: !document.body.innerText.includes(rawHex),
    rawSubjectAbsentFromAttributes: !attrHit,
    rawSubjectAbsentFromHeaderHtml: !!header && !header.outerHTML.includes(rawHex),
    headerScrollWidth: header ? header.scrollWidth : null,
    headerClientWidth: header ? header.clientWidth : null,
    docScrollWidth: document.documentElement.scrollWidth,
    scrollX: window.scrollX,
    viewport: { width: window.innerWidth, height: window.innerHeight },
  };
}"""


def run(repo: Path, run_context: str) -> dict[str, Any]:
    verifier_path = repo / VERIFIER_REPO_PATH
    prov = _provenance(repo, verifier_path, run_context)
    v = _load_verifier(verifier_path)
    from playwright.sync_api import Route, sync_playwright

    port = v._free_port()
    base_url = f"http://127.0.0.1:{port}"
    npm_cmd = "npm.cmd" if os.name == "nt" else "npm"
    proc = subprocess.Popen(
        [npm_cmd, "run", "dev", "--", "--host", "127.0.0.1", "--port", str(port), "--strictPort"],
        cwd=str(repo / "apps" / "web"),
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    page_errors: list[str] = []
    console_errors: list[str] = []
    try:
        v._wait_http(f"{base_url}/index.html", timeout_s=45.0)
        fixtures, _ = v._build_fixtures(datetime.datetime.now(datetime.timezone.utc))
        with sync_playwright() as p:
            browser = v._launch_browser(p)
            browser_version = browser.version
            page = browser.new_context(viewport={"width": 390, "height": 844}).new_page()
            page.on("pageerror", lambda err: page_errors.append(str(err)))
            page.on("console", lambda msg: console_errors.append(msg.text) if msg.type == "error" else None)
            v._install_routes(page, fixtures)

            def token_with_long_name(route: Route) -> None:
                if "/oauth/token" in route.request.url:
                    body = {
                        "access_token": v._make_jwt(),
                        "token_type": "Bearer",
                        "expires_in": 3600,
                        "id_token": _synthetic_id_token(),
                    }
                    route.fulfill(status=200, content_type="application/json", body=json.dumps(body))
                    return
                route.continue_()

            page.route("**/oauth/**", token_with_long_name)  # registered last, so it takes precedence
            v._authenticate(page, base_url)
            page.set_viewport_size({"width": 390, "height": 844})
            page.wait_for_timeout(300)
            result = page.evaluate(INSPECT_JS, [LONG_NAME, RAW_HEX])
            browser.close()
    finally:
        if os.name == "nt":
            subprocess.run(["taskkill", "/PID", str(proc.pid), "/T", "/F"], capture_output=True)
        else:
            proc.kill()

    post_porcelain = _git(repo, "status", "--porcelain")
    checks = {
        "spanFound": bool(result["spanFound"]),
        "textShowsClaimName": bool(result["spanText"]) and LONG_NAME in result["spanText"],
        "titleEqualsFullName": bool(result["titleEqualsFullName"]),
        "truncatedByEllipsis": bool(result["truncatedByEllipsis"]),
        "ellipsisStyle180": result["ellipsisStyle"]
        == {"maxWidth": "180px", "overflow": "hidden", "textOverflow": "ellipsis", "whiteSpace": "nowrap"},
        "rawSubjectAbsent": bool(
            result["rawSubjectAbsentFromText"]
            and result["rawSubjectAbsentFromAttributes"]
            and result["rawSubjectAbsentFromHeaderHtml"]
        ),
        "noHorizontalOverflow390": result["headerScrollWidth"] <= result["headerClientWidth"] + 1
        and result["docScrollWidth"] <= 391
        and result["scrollX"] == 0,
        "noPageErrors": not page_errors,
        "checkoutStillClean": prov["cleanCheckout"] and post_porcelain == "",
    }
    passed = all(checks.values())
    return {
        "schemaVersion": 1,
        "scope": "Shared Classic Portal Header badge: long human display name at 390x844 (real browser, mock contract)",
        "status": "PASS_MOCK_CONTRACT_BROWSER_VERIFICATION" if passed else "FAIL",
        "mockContractOnly": True,
        "realUserOrHardwareAcceptance": False,
        "generatedAtUtc": datetime.datetime.now(datetime.timezone.utc).isoformat(),
        "provenance": {**prov, "browserVersion": browser_version},
        "input": {
            "sessionSubjectId": "oidc:<64 x 'a'> (synthetic, from the verifier's /v1/session mock)",
            "idTokenNameClaim": LONG_NAME,
            "idToken": "unsigned synthetic JWT, aud=" + CLIENT_ID + "; no jwks/issuer/nonce configured in the mock",
        },
        "results": {"longNameBadge390": result},
        "checks": checks,
        "pageErrors": page_errors,
        "consoleErrors": console_errors,
        "outstandingManualChecks": [
            "Keyboard, touch and screen-reader assessment on operator devices",
            "Whether the full subject must be discoverable at all (Gemini owner choice)",
        ],
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--repo", default=str(Path(__file__).resolve().parents[1]), help="Checkout to measure.")
    parser.add_argument("--output", default="", help="Optional JSON path for the receipt.")
    parser.add_argument("--run-context", default="", help="Optional run context label.")
    args = parser.parse_args()
    report = run(Path(args.repo).resolve(), args.run_context)
    text = json.dumps(report, ensure_ascii=False, indent=2) + "\n"
    if args.output:
        out = Path(args.output)
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_bytes(text.encode("utf-8"))
        print(f"{report['status']}: wrote {out}")
    else:
        sys.stdout.write(text)
    return 0 if report["status"].startswith("PASS") else 1


if __name__ == "__main__":
    sys.exit(main())
