"""Unit guards for the local-origin read-only gateway-healthz fixture in VF-GM-02/03/04 verifiers."""

from __future__ import annotations

import json
from types import SimpleNamespace

import pytest

from tools import (
    verify_vf_gm_02_resource_explorer_browser as vf02,
    verify_vf_gm_03_file_explorer_browser as vf03,
    verify_vf_gm_04_model_studio_browser as vf04,
)


class _FakePage:
    def __init__(self) -> None:
        self.routes: list[tuple[str, object]] = []

    def route(self, pattern: str, handler: object) -> None:
        self.routes.append((pattern, handler))


class _FakeRoute:
    def __init__(self, *, url: str, method: str) -> None:
        self.request = SimpleNamespace(url=url, method=method)
        self.fulfilled: dict | None = None
        self.continued = False

    def fulfill(self, **kwargs) -> None:
        self.fulfilled = kwargs

    def continue_(self) -> None:
        self.continued = True


@pytest.mark.parametrize(
    "module",
    [vf02, vf03, vf04],
    ids=["vf-gm-02", "vf-gm-03", "vf-gm-04"],
)
def test_gateway_healthz_fixture_is_read_only_and_scoped_to_local_harness_origin(module):
    base_url = "http://127.0.0.1:41234"
    page = _FakePage()
    module._install_local_gateway_healthz_route(page, base_url)

    assert len(page.routes) == 1
    pattern, handler = page.routes[0]
    # Exact local harness origin pattern — never wildcard **/gateway-healthz
    assert pattern == "http://127.0.0.1:41234/gateway-healthz"

    # 1. Exact local GET /gateway-healthz fulfills with 200 application/json {"status": "ok"}.
    ok_route = _FakeRoute(url="http://127.0.0.1:41234/gateway-healthz", method="GET")
    handler(ok_route)
    assert ok_route.continued is False
    assert ok_route.fulfilled is not None
    assert ok_route.fulfilled["status"] == 200
    assert ok_route.fulfilled["content_type"] == "application/json"
    assert ok_route.fulfilled["headers"] == {"Cache-Control": "no-store"}
    assert json.loads(ok_route.fulfilled["body"]) == {"status": "ok"}

    # 2. Non-read-only methods are NOT fulfilled (delegated to continue_ so unexpected requests fail).
    for method in ("POST", "PUT", "PATCH", "DELETE", "OPTIONS"):
        bad_method = _FakeRoute(url="http://127.0.0.1:41234/gateway-healthz", method=method)
        handler(bad_method)
        assert bad_method.fulfilled is None
        assert bad_method.continued is True

    # 3. Cross-origin, wrong port, wrong scheme, query string, or subpath are NOT fulfilled.
    for bad_url in (
        "http://127.0.0.1:41235/gateway-healthz",
        "https://127.0.0.1:41234/gateway-healthz",
        "https://portal.example.invalid/gateway-healthz",
        "http://127.0.0.1:41234/gateway-healthz?probe=1",
        "http://127.0.0.1:41234/gateway-healthz/extra",
    ):
        bad_req = _FakeRoute(url=bad_url, method="GET")
        handler(bad_req)
        assert bad_req.fulfilled is None
        assert bad_req.continued is True
