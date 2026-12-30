"""Opt-in, real Chromium journeys for the existing Desktop Browser CI job."""
from collections import Counter
from contextlib import contextmanager
from unittest.mock import patch

import pytest

from tools import (
    verify_portal_header_responsive_browser as header,
    verify_vf_gm_01_desktop_shell_browser as gm01,
    verify_vf_gm_02_resource_explorer_browser as gm02,
    verify_vf_gm_03_file_explorer_browser as gm03,
    verify_vf_gm_04_model_studio_browser as gm04,
    verify_vf_gm_05_terminal_session_browser as gm05,
    vf_gm_gateway_healthz,
)


@contextmanager
def observe_healthz_routes(module, expected_pages):
    """Require the shared handler to receive real traffic on every installed page."""
    installer = vf_gm_gateway_healthz._install_local_gateway_healthz_route
    assert module._install_local_gateway_healthz_route is installer
    requested = Counter()
    served = Counter()

    def install(page, base_url, violations):
        def observe_request(request):
            if vf_gm_gateway_healthz._is_gateway_healthz_url(request.url):
                requested[page] += 1

        page.on("request", observe_request)
        register = page.route

        def register_observed(matcher, handler):
            def dispatch(route):
                handler(route)
                served[page] += 1

            register(matcher, dispatch)

        with patch.object(page, "route", register_observed):
            installer(page, base_url, violations)

    with patch.object(module, "_install_local_gateway_healthz_route", side_effect=install) as observed:
        yield
    assert observed.call_count == expected_pages
    installed_pages = {call.args[0] for call in observed.call_args_list}
    assert len(installed_pages) == expected_pages
    assert set(requested) == installed_pages, "expected healthz traffic on each fixture page"
    assert served == requested, "healthz request bypassed the shared fixture"


@pytest.mark.parametrize(
    ("module", "expected_pages"),
    [(gm01, 1), (gm02, 3), (gm03, 1), (gm04, 1), (gm05, 4)],
    ids=["gm01", "gm02", "gm03", "gm04", "gm05"],
)
def test_browser_journey_installs_shared_healthz(module, expected_pages):
    with observe_healthz_routes(module, expected_pages):
        options = {} if module is gm01 else {"require_mobile_desktop_window_fit": True}
        report = module.run_verification(**options)

    assert report["unexpectedGatewayHealthzRequests"] == []
    assert report["status"] in {"PASS", "PASS_MOCK_CONTRACT_BROWSER_VERIFICATION"}


def test_header_browser_journey():
    with observe_healthz_routes(header, 1):
        report = header.run_verification(require_fabric_doc_fit_390=True)
    assert report["unexpectedGatewayHealthzRequests"] == []
    assert report["status"] == "PASS_MOCK_CONTRACT_BROWSER_VERIFICATION"
    mobile = report["results"]["viewportMatrix"]["390x844"]
    assert mobile["headerScrollWidth"] == mobile["docScrollWidth"] == 390
    assert mobile["scrollX"] == 0
