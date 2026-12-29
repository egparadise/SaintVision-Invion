"""Exact loopback gateway-health fixture for browser verifiers."""

from __future__ import annotations

import json
import urllib.parse
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from playwright.sync_api import Page, Route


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
