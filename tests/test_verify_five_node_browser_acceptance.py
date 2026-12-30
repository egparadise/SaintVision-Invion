"""Targeted regression and contract tests for verify_five_node_browser_acceptance."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
import hashlib
import json
from pathlib import Path
import re
import time
import sys
import types
from unittest.mock import MagicMock, patch
from urllib.error import HTTPError
from urllib.request import Request, urlopen

import pytest

from tools.verify_five_node_browser_acceptance import (
    FIXTURE_FIVE_NODE_IDS,
    FIXTURE_PROJECT_ID,
    FiveNodeAcceptanceRunner,
    VALID_STATUSES,
    compute_tool_provenance,
    evaluate_heartbeat_freshness,
    exit_code_for_status,
    extract_iso_timestamps,
    load_nodes_from_inventory,
    main as runner_main,
    sanitize_evidence_data,
    start_fixture_portal_server,
    validate_five_node_acceptance_config,
)

_CROCKFORD_RES_RE = re.compile(r"^res_[0-9A-HJKMNP-TV-Z]{26}$")


@pytest.fixture(autouse=True)
def _scope_optional_playwright(monkeypatch):
    try:
        import playwright.sync_api
    except ModuleNotFoundError as exc:
        if exc.name != "playwright":
            raise
        # Five-node unit tests patch the factory before exercising the runner.
        package = types.ModuleType("playwright")
        sync_api = types.ModuleType("playwright.sync_api")
        sync_api.sync_playwright = None
        package.sync_api = sync_api
        monkeypatch.setitem(sys.modules, "playwright", package)
        monkeypatch.setitem(sys.modules, "playwright.sync_api", sync_api)


def _fresh_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def test_validate_config_accepts_five_distinct_nodes():
    nodes = [f"nod_01M6TESTPC{i}A1B2C3D4E5F6G7H" for i in range(1, 6)]
    result = validate_five_node_acceptance_config(nodes, "prj_test_01")
    assert result["valid"] is True
    assert result["status"] == "CONFIG_VALID"
    assert len(result["expectedNodes"]) == 5
    assert result["errors"] == []


def test_validate_config_rejects_fewer_than_five_nodes():
    nodes = [f"nod_01M6TESTPC{i}A1B2C3D4E5F6G7H" for i in range(1, 5)]
    result = validate_five_node_acceptance_config(nodes, "prj_test_01")
    assert result["valid"] is False
    assert result["status"] == "PREREQUISITES_MISSING"
    assert any("Expected exactly 5" in err for err in result["errors"])


def test_validate_config_rejects_more_than_five_nodes():
    nodes = [f"nod_01M6TESTPC{i}A1B2C3D4E5F6G7H" for i in range(1, 7)]
    result = validate_five_node_acceptance_config(nodes, "prj_test_01")
    assert result["valid"] is False
    assert result["status"] == "PREREQUISITES_MISSING"
    assert any("Expected exactly 5" in err for err in result["errors"])


def test_validate_config_rejects_duplicate_node_ids():
    nodes = [
        "nod_01M6TESTPC1A1B2C3D4E5F6G7H",
        "nod_02M6TESTPC2A1B2C3D4E5F6G7H",
        "nod_03M6TESTPC3A1B2C3D4E5F6G7H",
        "nod_04M6TESTPC4A1B2C3D4E5F6G7H",
        "nod_01M6TESTPC1A1B2C3D4E5F6G7H",
    ]
    result = validate_five_node_acceptance_config(nodes, "prj_test_01")
    assert result["valid"] is False
    assert result["status"] == "PREREQUISITES_MISSING"
    assert any("Duplicate node IDs" in err for err in result["errors"])


def test_validate_config_rejects_invalid_node_id_format():
    nodes = [
        "nod_01M6TESTPC1A1B2C3D4E5F6G7H",
        "nod_02M6TESTPC2A1B2C3D4E5F6G7H",
        "nod_03M6TESTPC3A1B2C3D4E5F6G7H",
        "nod_04M6TESTPC4A1B2C3D4E5F6G7H",
        "invalid_node_id_prefix",
    ]
    result = validate_five_node_acceptance_config(nodes, "prj_test_01")
    assert result["valid"] is False
    assert any("Invalid node ID format" in err for err in result["errors"])


def test_validate_config_rejects_empty_project_id():
    nodes = [f"nod_01M6TESTPC{i}A1B2C3D4E5F6G7H" for i in range(1, 6)]
    result = validate_five_node_acceptance_config(nodes, "")
    assert result["valid"] is False
    assert any("project_id must be a non-empty string" in err for err in result["errors"])


def test_sanitize_evidence_redacts_credentials_jwts_and_urls():
    dirty = {
        "nodeId": "nod_01M6TESTPC1A1B2C3D4E5F6G7H",
        "authToken": "secret_token_12345",
        "bearer_token": "bearer eyJhbGciOi...",
        "user_password": "supersecretpassword",
        "sessionCookie": "session_id=abcd1234efgh",
        "nested": {
            "credentialKey": "private_key_data",
            "safeField": "public_data",
            "jwtLeak": "seen eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiJ1c2VyMTIzNCJ9.c2lnbmF0dXJlMTIz in log",
        },
        "rawHeader": "Authorization: Bearer supersecretvalue",
        "callbackUrl": "https://admin:hunter2@portal.sv.lan/callback?code=authcode999&state=xyz&project=prj_1",
        "prose": "Live portal (target: http://127.0.0.1:3100/studio?project=prj_1&token=secret999)",
    }
    cleaned = sanitize_evidence_data(dirty)
    dumped = json.dumps(cleaned)
    assert cleaned["authToken"] == "[REDACTED_CREDENTIAL]"
    assert cleaned["bearer_token"] == "[REDACTED_CREDENTIAL]"
    assert cleaned["user_password"] == "[REDACTED_CREDENTIAL]"
    assert cleaned["sessionCookie"] == "[REDACTED_CREDENTIAL]"
    assert cleaned["nested"]["credentialKey"] == "[REDACTED_CREDENTIAL]"
    assert cleaned["nested"]["safeField"] == "public_data"
    assert "[REDACTED_JWT]" in cleaned["nested"]["jwtLeak"]
    assert "[REDACTED_USERINFO]" in cleaned["callbackUrl"]
    assert "project=prj_1" in cleaned["callbackUrl"]
    assert "hunter2" not in dumped
    assert "authcode999" not in dumped
    assert "supersecret" not in dumped
    assert "secret999" not in dumped
    assert "%29" not in cleaned["prose"]


def test_heartbeat_freshness_evaluation_strict_iso():
    now = time.time()
    iso_recent = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(now - 10))
    res = evaluate_heartbeat_freshness(iso_recent, now, max_age_seconds=60.0)
    assert res["fresh"] is True
    assert res["verifiable"] is True

    # Embedded ISO inside CanonicalClusterResources DOM string -> fresh
    dom_iso = f"공유 CPU\n제공 500m · 관측됨\n서버 관측: {iso_recent}"
    res_embedded = evaluate_heartbeat_freshness(dom_iso, now, max_age_seconds=60.0)
    assert res_embedded["fresh"] is True

    # 120 seconds ago -> stale
    iso_stale = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(now - 120))
    res_stale = evaluate_heartbeat_freshness(iso_stale, now, max_age_seconds=60.0)
    assert res_stale["fresh"] is False
    assert "Heartbeat stale" in res_stale["reason"]

    # Future skew (> 5s ahead) -> rejected
    iso_future = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(now + 30))
    res_future = evaluate_heartbeat_freshness(iso_future, now, max_age_seconds=60.0)
    assert res_future["fresh"] is False
    assert "Future timestamp" in res_future["reason"]

    # Absent -> not fresh
    res_absent = evaluate_heartbeat_freshness("미관측 (Heartbeat Absent)", now)
    assert res_absent["fresh"] is False

    # Regression fix: Korean locale time without ISO MUST NOT be blindly marked fresh
    res_locale = evaluate_heartbeat_freshness("마지막 하트비트: 오후 9:47:39", now)
    assert res_locale["fresh"] is False
    assert res_locale["verifiable"] is False


def test_extract_iso_timestamps():
    text = "서버 관측: 2026-11-07T19:47:39.667651+00:00, 2026-11-07T19:47:44Z"
    assert extract_iso_timestamps(text) == [
        "2026-11-07T19:47:39.667651+00:00",
        "2026-11-07T19:47:44Z",
    ]


def test_load_nodes_from_inventory_does_not_invent_project_id(tmp_path: Path):
    inv_file = tmp_path / "test-inventory.json"
    inv_data = {
        "projectId": "prj_inv_01",
        "nodes": [
            {"nodeId": f"nod_01M6TESTPC{i}A1B2C3D4E5F6G7H", "ip": f"192.168.1.{i}"}
            for i in range(1, 6)
        ],
    }
    inv_file.write_text(json.dumps(inv_data), encoding="utf-8")
    nodes, project = load_nodes_from_inventory(inv_file)
    assert len(nodes) == 5
    assert project == "prj_inv_01"

    # When projectId is absent, MUST return empty string (never fabricate FIXTURE_PROJECT_ID)
    inv_missing = tmp_path / "missing-project.json"
    inv_missing.write_text(json.dumps({"nodes": inv_data["nodes"]}), encoding="utf-8")
    nodes2, project2 = load_nodes_from_inventory(inv_missing)
    assert len(nodes2) == 5
    assert project2 == ""


def test_fixture_server_conforms_to_canonical_execution_kernel_contract():
    server, port, state = start_fixture_portal_server(
        FIXTURE_FIVE_NODE_IDS, FIXTURE_PROJECT_ID, scenario="normal"
    )
    try:
        base = f"http://127.0.0.1:{port}"
        with urlopen(f"{base}/healthz") as resp:
            assert resp.status == 200
            assert json.loads(resp.read().decode())["status"] == "ok"

        # Leaked Authorization header to /healthz MUST be rejected
        req = Request(f"{base}/healthz", headers={"Authorization": "Bearer leak"})
        with pytest.raises(HTTPError) as exc_info:
            urlopen(req)
        assert exc_info.value.code == 500
        assert state["health_credential_leaks"] == 1

        with urlopen(f"{base}/v1/projects/{FIXTURE_PROJECT_ID}/nodes") as resp:
            nodes_payload = json.loads(resp.read().decode())
        assert len(nodes_payload["items"]) == 5
        assert set(nodes_payload["items"][0].keys()) == {"nodeId", "status", "lastHeartbeatAt"}

        nid = FIXTURE_FIVE_NODE_IDS[0]
        with urlopen(f"{base}/v1/projects/{FIXTURE_PROJECT_ID}/nodes/{nid}/resource-usage") as resp:
            usage = json.loads(resp.read().decode())
        # Must satisfy checkedDashboardResources exact closed keys
        assert set(usage.keys()) == {"source", "nodeId", "stateAsOf", "resources"}
        assert usage["source"] == "execution-kernel"
        assert usage["nodeId"] == nid
        assert len(usage["resources"]) == 2
        for row in usage["resources"]:
            assert set(row.keys()) == {
                "resourceId",
                "kind",
                "unit",
                "capacity",
                "offered",
                "reserved",
                "spare",
                "measured",
                "observedAt",
            }
            assert _CROCKFORD_RES_RE.fullmatch(row["resourceId"])
            assert row["measured"] is True
    finally:
        server.shutdown()


def test_exit_code_contract():
    assert exit_code_for_status("PASS") == 0
    assert exit_code_for_status("FAIL") == 1
    assert exit_code_for_status("PREREQUISITES_MISSING") == 2
    assert exit_code_for_status("AUTHENTICATION_REQUIRED") == 2
    assert exit_code_for_status("INCOMPLETE_FLEET") == 2
    assert (
        exit_code_for_status(
            "INCOMPLETE_FLEET", expected_status="INCOMPLETE_FLEET", is_fixture=True
        )
        == 0
    )
    assert (
        exit_code_for_status(
            "PASS", expected_status="INCOMPLETE_FLEET", is_fixture=True
        )
        == 1
    )
    # Finding 2: expected_status MUST be rejected in live mode and for invalid statuses
    with pytest.raises(ValueError, match="only permitted in --fixture-mode"):
        exit_code_for_status("FAIL", expected_status="FAIL", is_fixture=False)
    with pytest.raises(ValueError, match="Invalid expected_status"):
        exit_code_for_status("PASS", expected_status="BOGUS", is_fixture=True)


def test_cli_rejects_expect_status_in_live_mode_and_invalid_choices():
    # Live mode + --expect-status must fail fail-closed at CLI parse time
    with pytest.raises(SystemExit) as exc_live:
        runner_main(["--expect-status", "FAIL"])
    assert exc_live.value.code == 2

    # Invalid --expect-status value even in fixture mode must fail fail-closed
    with pytest.raises(SystemExit) as exc_invalid:
        runner_main(["--fixture-mode", "--expect-status", "NOT_A_STATUS"])
    assert exc_invalid.value.code == 2


def test_sanitize_preserves_allowlisted_int_bool_and_redacts_secrets():
    payload = {
        "unauthorizedResponseCount": 2,
        "fixtureHealthHeaderLeakCount": 0,
        "authToken": "secret_value_abc",
        "credential": "my-secret",
        # String smuggled under an allowlisted counter key MUST still be redacted
        "nested": {
            "unauthorizedResponseCount": "Bearer leaked_secret_string",
            "password": "hunter2",
        },
    }
    cleaned = sanitize_evidence_data(payload)
    assert cleaned["unauthorizedResponseCount"] == 2
    assert cleaned["fixtureHealthHeaderLeakCount"] == 0
    assert cleaned["authToken"] == "[REDACTED_CREDENTIAL]"
    assert cleaned["credential"] == "[REDACTED_CREDENTIAL]"
    assert cleaned["nested"]["unauthorizedResponseCount"] == "[REDACTED_CREDENTIAL]"
    assert cleaned["nested"]["password"] == "[REDACTED_CREDENTIAL]"
    dumped = json.dumps(cleaned)
    assert "secret_value_abc" not in dumped
    assert "leaked_secret_string" not in dumped
    assert "hunter2" not in dumped


def test_report_records_source_revision_and_tool_sha256_provenance():
    runner = FiveNodeAcceptanceRunner(
        expected_nodes=FIXTURE_FIVE_NODE_IDS,
        project_id=FIXTURE_PROJECT_ID,
        portal_url="http://127.0.0.1:9999",
        is_fixture=True,
    )
    report = runner._build_report(status="PASS", diagnostic="ok")
    prov = report["provenance"]
    expected_sha = hashlib.sha256(
        (Path(__file__).resolve().parents[1] / "tools" / "verify_five_node_browser_acceptance.py").read_bytes()
    ).hexdigest()
    assert prov["toolPath"] == "tools/verify_five_node_browser_acceptance.py"
    assert prov["toolSha256"] == expected_sha
    assert len(prov["toolSha256"]) == 64
    assert isinstance(prov["sourceRevision"], str) and len(prov["sourceRevision"]) >= 7
    assert compute_tool_provenance()["toolSha256"] == expected_sha
    assert set(VALID_STATUSES) == {
        "PASS",
        "FAIL",
        "PREREQUISITES_MISSING",
        "AUTHENTICATION_REQUIRED",
        "INCOMPLETE_FLEET",
    }


def test_fixture_mode_never_claims_live_pass():
    runner = FiveNodeAcceptanceRunner(
        expected_nodes=FIXTURE_FIVE_NODE_IDS,
        project_id=FIXTURE_PROJECT_ID,
        portal_url="http://127.0.0.1:9999",
        is_fixture=True,
    )
    report = runner._build_report(
        status="PASS",
        diagnostic="Fixture simulation passed",
        details={"observedCount": 5},
    )
    assert report["fixtureOnly"] is True
    assert report["realUserOrHardwareAcceptance"] is False
    assert "remainingLiveInputs" in report
    assert report["remainingLiveInputs"]["physicalNodes"] != ""
    assert report["remainingLiveInputs"]["controlPlaneState"] != ""
    assert report["remainingLiveInputs"]["manualAccessibility"] != ""


def _setup_mock_playwright(page_mock):
    browser_mock = MagicMock()
    browser_mock.new_page.return_value = page_mock
    chromium_mock = MagicMock()
    chromium_mock.launch.return_value = browser_mock
    pw_mock = MagicMock()
    pw_mock.chromium = chromium_mock
    cm = MagicMock()
    cm.__enter__.return_value = pw_mock
    cm.__exit__.return_value = None
    return cm


def _make_healthy_locator(
    observed_nodes=None,
    *,
    gateway_text: str = "Gateway: 12ms",
    stale_banner: str | None = None,
    stale_node: str | None = None,
    resource_error_node: str | None = None,
    oidc_login: bool = False,
):
    observed = set(FIXTURE_FIVE_NODE_IDS if observed_nodes is None else observed_nodes)
    fresh_iso = _fresh_iso()

    def locator_mock(selector: str):
        loc = MagicMock()
        loc.first = loc
        if oidc_login and ("SaintVision 로그인" in selector or "조직 계정으로 로그인" in selector):
            loc.count.return_value = 1
            return loc
        if any(kw in selector for kw in ("login-form", "login-error-alert", "password", "SaintVision 로그인", "조직 계정으로 로그인")):
            loc.count.return_value = 0
            return loc
        if "cluster-stale-warning" in selector:
            loc.count.return_value = 1 if stale_banner else 0
            loc.inner_text.return_value = stale_banner or ""
            return loc
        if "Control Plane Gateway" in selector or "Gateway:" in selector:
            loc.count.return_value = 1
            loc.inner_text.return_value = gateway_text
            return loc
        for nid in observed:
            if f'node-item-{nid}"' in selector:
                loc.count.return_value = 1
                loc.inner_text.return_value = (
                    f"{nid} 자원 조회 실패: HTTP 503" if nid == resource_error_node else f"{nid} ONLINE"
                )
                return loc
            if f'node-status-badge-{nid}"' in selector:
                loc.count.return_value = 1
                loc.inner_text.return_value = "● ONLINE"
                return loc
            if f'node-cpu-{nid}"' in selector:
                loc.count.return_value = 1
                if nid == resource_error_node:
                    loc.inner_text.return_value = "공유 CPU\n이전 제공 500m · 현재 측정값으로 사용하지 않음"
                elif nid == stale_node:
                    loc.inner_text.return_value = "공유 CPU\n이전 관측 / stale\n서버 관측: 2020-01-01T00:00:00Z"
                else:
                    loc.inner_text.return_value = f"공유 CPU\n제공 500m · 관측됨\n서버 관측: {fresh_iso}"
                return loc
            if f'node-memory-{nid}"' in selector:
                loc.count.return_value = 1
                if nid == stale_node:
                    loc.inner_text.return_value = "공유 메모리\n이전 관측 / stale\n서버 관측: 2020-01-01T00:00:00Z"
                else:
                    loc.inner_text.return_value = f"공유 메모리\n제공 64 MiB · 관측됨\n서버 관측: {fresh_iso}"
                return loc
            if f'node-heartbeat-{nid}"' in selector:
                loc.count.return_value = 1
                loc.inner_text.return_value = (
                    "2020-01-01T00:00:00Z" if nid == stale_node else f"마지막 하트비트: {fresh_iso}"
                )
                return loc
        loc.count.return_value = 0
        loc.inner_text.return_value = ""
        return loc

    return locator_mock


def test_runner_detects_unreachable_portal():
    page_mock = MagicMock()
    page_mock.goto.side_effect = Exception("Connection refused (ECONNREFUSED)")

    with patch("playwright.sync_api.sync_playwright", return_value=_setup_mock_playwright(page_mock)):
        runner = FiveNodeAcceptanceRunner(
            expected_nodes=FIXTURE_FIVE_NODE_IDS,
            project_id=FIXTURE_PROJECT_ID,
            portal_url="http://127.0.0.1:59999",
            is_fixture=False,
        )
        report = runner.run()

    assert report["status"] == "PREREQUISITES_MISSING"
    assert "unreachable" in report["diagnostic"]
    assert report["realUserOrHardwareAcceptance"] is False


def test_runner_distinguishes_real_oidc_login_on_studio_url():
    """Real SaintVision OIDC Login.tsx renders on /studio without password input or /login URL."""
    page_mock = MagicMock()
    page_mock.url = "http://127.0.0.1:3100/studio"
    page_mock.goto.return_value = MagicMock(status=200)
    page_mock.locator.side_effect = _make_healthy_locator(observed_nodes=[], oidc_login=True)

    with patch("playwright.sync_api.sync_playwright", return_value=_setup_mock_playwright(page_mock)):
        runner = FiveNodeAcceptanceRunner(
            expected_nodes=FIXTURE_FIVE_NODE_IDS,
            project_id=FIXTURE_PROJECT_ID,
            portal_url="http://127.0.0.1:3100/studio",
            is_fixture=False,
            skip_socket_probe=True,
        )
        report = runner.run()

    assert report["status"] == "AUTHENTICATION_REQUIRED"
    assert "authentication required" in report["diagnostic"].lower()
    assert report["realUserOrHardwareAcceptance"] is False


def test_runner_distinguishes_typed_missing_pc1_and_pc5_enrollment_outcome():
    page_mock = MagicMock()
    page_mock.url = "http://127.0.0.1:3100/studio"
    page_mock.goto.return_value = MagicMock(status=200)
    page_mock.locator.side_effect = _make_healthy_locator(observed_nodes=FIXTURE_FIVE_NODE_IDS[1:4])

    with patch("playwright.sync_api.sync_playwright", return_value=_setup_mock_playwright(page_mock)):
        runner = FiveNodeAcceptanceRunner(
            expected_nodes=FIXTURE_FIVE_NODE_IDS,
            project_id=FIXTURE_PROJECT_ID,
            portal_url="http://127.0.0.1:3100/studio",
            skip_socket_probe=True,
        )
        report = runner.run()

    assert report["status"] == "INCOMPLETE_FLEET"
    assert report["details"]["observedCount"] == 3
    assert report["details"]["expectedCount"] == 5
    expected_missing = sorted([FIXTURE_FIVE_NODE_IDS[0], FIXTURE_FIVE_NODE_IDS[4]])
    assert report["details"]["missingNodes"] == expected_missing
    assert report["realUserOrHardwareAcceptance"] is False


def test_runner_verifies_all_five_nodes_and_stable_dom():
    page_mock = MagicMock()
    page_mock.url = "http://127.0.0.1:3100/studio"
    page_mock.goto.return_value = MagicMock(status=200)
    page_mock.locator.side_effect = _make_healthy_locator()
    page_mock.evaluate.return_value = {
        "initialCards": 5,
        "initialBadges": 5,
        "removedNodes": 0,
        "removedDetails": [],
        "cardsConnected": True,
        "badgesConnected": True,
    }

    with patch("playwright.sync_api.sync_playwright", return_value=_setup_mock_playwright(page_mock)):
        runner = FiveNodeAcceptanceRunner(
            expected_nodes=FIXTURE_FIVE_NODE_IDS,
            project_id=FIXTURE_PROJECT_ID,
            portal_url="http://127.0.0.1:3100/studio",
            poll_duration_seconds=0.1,
            is_fixture=False,
            skip_socket_probe=True,
        )
        report = runner.run()

    assert report["status"] == "PASS"
    assert report["details"]["observedCount"] == 5
    assert report["details"]["stableDOM"] is True
    assert report["details"]["gatewayStatus"]["healthy"] is True
    assert report["realUserOrHardwareAcceptance"] is True


def test_runner_captures_card_loss_during_polling():
    page_mock = MagicMock()
    page_mock.url = "http://127.0.0.1:3100/studio"
    page_mock.goto.return_value = MagicMock(status=200)
    page_mock.locator.side_effect = _make_healthy_locator()
    page_mock.evaluate.return_value = {
        "initialCards": 5,
        "initialBadges": 5,
        "removedNodes": 1,
        "removedDetails": [f"node-item-{FIXTURE_FIVE_NODE_IDS[0]}"],
        "cardsConnected": False,
        "badgesConnected": False,
    }

    with patch("playwright.sync_api.sync_playwright", return_value=_setup_mock_playwright(page_mock)):
        runner = FiveNodeAcceptanceRunner(
            expected_nodes=FIXTURE_FIVE_NODE_IDS,
            project_id=FIXTURE_PROJECT_ID,
            portal_url="http://127.0.0.1:3100/studio",
            poll_duration_seconds=0.1,
            skip_socket_probe=True,
        )
        report = runner.run()

    assert report["status"] == "FAIL"
    assert "Card loss detected" in report["diagnostic"]
    assert report["details"]["stableDOM"] is False
    assert report["realUserOrHardwareAcceptance"] is False


def test_runner_fails_when_heartbeat_or_resource_is_stale():
    page_mock = MagicMock()
    page_mock.url = "http://127.0.0.1:3100/studio"
    page_mock.goto.return_value = MagicMock(status=200)
    page_mock.locator.side_effect = _make_healthy_locator(stale_node=FIXTURE_FIVE_NODE_IDS[4])
    page_mock.evaluate.return_value = {
        "initialCards": 5,
        "initialBadges": 5,
        "removedNodes": 0,
        "removedDetails": [],
        "cardsConnected": True,
        "badgesConnected": True,
    }

    with patch("playwright.sync_api.sync_playwright", return_value=_setup_mock_playwright(page_mock)):
        runner = FiveNodeAcceptanceRunner(
            expected_nodes=FIXTURE_FIVE_NODE_IDS,
            project_id=FIXTURE_PROJECT_ID,
            portal_url="http://127.0.0.1:3100/studio",
            poll_duration_seconds=0.1,
            skip_socket_probe=True,
        )
        report = runner.run()

    assert report["status"] == "FAIL"
    assert "Stale or unobserved telemetry" in report["diagnostic"]
    assert FIXTURE_FIVE_NODE_IDS[4] in report["details"]["staleNodes"]


def test_runner_fails_when_gateway_is_degraded_or_offline():
    for bad_text in ("Gateway: 비정상 응답", "Gateway: Offline", "Gateway: 확인 중..."):
        page_mock = MagicMock()
        page_mock.url = "http://127.0.0.1:3100/studio"
        page_mock.goto.return_value = MagicMock(status=200)
        page_mock.locator.side_effect = _make_healthy_locator(gateway_text=bad_text)
        page_mock.evaluate.return_value = {
            "initialCards": 5,
            "initialBadges": 5,
            "removedNodes": 0,
            "removedDetails": [],
            "cardsConnected": True,
            "badgesConnected": True,
        }

        with patch("playwright.sync_api.sync_playwright", return_value=_setup_mock_playwright(page_mock)):
            runner = FiveNodeAcceptanceRunner(
                expected_nodes=FIXTURE_FIVE_NODE_IDS,
                project_id=FIXTURE_PROJECT_ID,
                portal_url="http://127.0.0.1:3100/studio",
                poll_duration_seconds=0.1,
                skip_socket_probe=True,
            )
            report = runner.run()

        assert report["status"] == "FAIL", bad_text
        assert "Gateway health is not healthy" in report["diagnostic"]


def test_runner_fails_when_cluster_stale_warning_is_active():
    page_mock = MagicMock()
    page_mock.url = "http://127.0.0.1:3100/studio"
    page_mock.goto.return_value = MagicMock(status=200)
    page_mock.locator.side_effect = _make_healthy_locator(
        stale_banner="⚠️ [동기화 실패] 503 · 이전 노드 스냅샷"
    )
    page_mock.evaluate.return_value = {
        "initialCards": 5,
        "initialBadges": 5,
        "removedNodes": 0,
        "removedDetails": [],
        "cardsConnected": True,
        "badgesConnected": True,
    }

    with patch("playwright.sync_api.sync_playwright", return_value=_setup_mock_playwright(page_mock)):
        runner = FiveNodeAcceptanceRunner(
            expected_nodes=FIXTURE_FIVE_NODE_IDS,
            project_id=FIXTURE_PROJECT_ID,
            portal_url="http://127.0.0.1:3100/studio",
            poll_duration_seconds=0.1,
            skip_socket_probe=True,
        )
        report = runner.run()

    assert report["status"] == "FAIL"
    assert "Cluster stale warning" in report["diagnostic"]


def test_runner_fails_when_node_shows_resource_fetch_error():
    page_mock = MagicMock()
    page_mock.url = "http://127.0.0.1:3100/studio"
    page_mock.goto.return_value = MagicMock(status=200)
    page_mock.locator.side_effect = _make_healthy_locator(resource_error_node=FIXTURE_FIVE_NODE_IDS[0])
    page_mock.evaluate.return_value = {
        "initialCards": 5,
        "initialBadges": 5,
        "removedNodes": 0,
        "removedDetails": [],
        "cardsConnected": True,
        "badgesConnected": True,
    }

    with patch("playwright.sync_api.sync_playwright", return_value=_setup_mock_playwright(page_mock)):
        runner = FiveNodeAcceptanceRunner(
            expected_nodes=FIXTURE_FIVE_NODE_IDS,
            project_id=FIXTURE_PROJECT_ID,
            portal_url="http://127.0.0.1:3100/studio",
            poll_duration_seconds=0.1,
            skip_socket_probe=True,
        )
        report = runner.run()

    assert report["status"] == "FAIL"
    assert FIXTURE_FIVE_NODE_IDS[0] in report["details"]["resourceErrorNodes"]


def test_runner_fails_on_project_scope_mismatch():
    page_mock = MagicMock()
    page_mock.url = "http://127.0.0.1:3100/studio"
    page_mock.goto.return_value = MagicMock(status=200)
    page_mock.locator.side_effect = _make_healthy_locator()

    handlers = {}
    page_mock.on.side_effect = lambda event, fn: handlers.__setitem__(event, fn)

    def _goto(_url, timeout=15000):
        wrong_res = MagicMock()
        wrong_res.url = "http://127.0.0.1:3100/v1/projects/prj_WRONG_PROJECT/nodes"
        wrong_res.status = 200
        wrong_res.json.return_value = {"items": []}
        handlers["response"](wrong_res)
        return MagicMock(status=200)

    page_mock.goto.side_effect = _goto

    with patch("playwright.sync_api.sync_playwright", return_value=_setup_mock_playwright(page_mock)):
        runner = FiveNodeAcceptanceRunner(
            expected_nodes=FIXTURE_FIVE_NODE_IDS,
            project_id=FIXTURE_PROJECT_ID,
            portal_url="http://127.0.0.1:3100/studio",
            poll_duration_seconds=0.1,
            skip_socket_probe=True,
        )
        report = runner.run()

    assert report["status"] == "FAIL"
    assert "Project scope mismatch" in report["diagnostic"]
    assert "prj_WRONG_PROJECT" in report["details"]["observedProjectIds"]


def test_runner_rejects_duplicate_node_ids_before_browser_execution():
    duplicate_nodes = [
        FIXTURE_FIVE_NODE_IDS[0],
        FIXTURE_FIVE_NODE_IDS[1],
        FIXTURE_FIVE_NODE_IDS[2],
        FIXTURE_FIVE_NODE_IDS[3],
        FIXTURE_FIVE_NODE_IDS[0],
    ]
    runner = FiveNodeAcceptanceRunner(
        expected_nodes=duplicate_nodes,
        project_id=FIXTURE_PROJECT_ID,
        portal_url="http://127.0.0.1:3100/studio",
        skip_socket_probe=True,
    )
    report = runner.run()

    assert report["status"] == "PREREQUISITES_MISSING"
    assert "Duplicate node IDs" in report["diagnostic"]
    assert report["realUserOrHardwareAcceptance"] is False


def test_runner_fixture_pass_uses_fixture_specific_wording():
    page_mock = MagicMock()
    page_mock.url = "http://127.0.0.1:5173/tests/browser/five-node-acceptance.html"
    page_mock.goto.return_value = MagicMock(status=200)
    page_mock.locator.side_effect = _make_healthy_locator()
    page_mock.evaluate.return_value = {
        "initialCards": 5,
        "initialBadges": 5,
        "removedNodes": 0,
        "removedDetails": [],
        "cardsConnected": True,
        "badgesConnected": True,
    }

    with patch("playwright.sync_api.sync_playwright", return_value=_setup_mock_playwright(page_mock)):
        runner = FiveNodeAcceptanceRunner(
            expected_nodes=FIXTURE_FIVE_NODE_IDS,
            project_id=FIXTURE_PROJECT_ID,
            portal_url="http://127.0.0.1:5173/tests/browser/five-node-acceptance.html",
            poll_duration_seconds=0.1,
            min_polls=1,
            is_fixture=True,
            skip_socket_probe=True,
        )
        report = runner.run()

    assert report["status"] == "PASS"
    assert report["fixtureOnly"] is True
    assert report["realUserOrHardwareAcceptance"] is False
    assert "Isolated fixture replay passed" in report["diagnostic"]
    assert "not live physical-node acceptance" in report["diagnostic"]


def test_runner_requires_advancing_observations_when_min_polls_gte_2():
    now_dt = datetime.now(timezone.utc)
    t1 = (now_dt - timedelta(seconds=5)).isoformat()
    t2 = (now_dt - timedelta(seconds=1)).isoformat()

    def _run_with_poll_timestamps(timestamps_per_poll):
        page_mock = MagicMock()
        page_mock.url = "http://127.0.0.1:3100/studio"
        page_mock.locator.side_effect = _make_healthy_locator()
        page_mock.evaluate.return_value = {
            "initialCards": 5,
            "initialBadges": 5,
            "removedNodes": 0,
            "removedDetails": [],
            "cardsConnected": True,
            "badgesConnected": True,
        }
        handlers = {}
        page_mock.on.side_effect = lambda ev, fn: handlers.__setitem__(ev, fn)

        def _goto(_url, timeout=15000):
            for ts in timestamps_per_poll:
                nodes_res = MagicMock()
                nodes_res.url = f"http://127.0.0.1:3100/v1/projects/{FIXTURE_PROJECT_ID}/nodes"
                nodes_res.status = 200
                nodes_res.json.return_value = {
                    "items": [
                        {"nodeId": nid, "status": "online", "lastHeartbeatAt": ts}
                        for nid in FIXTURE_FIVE_NODE_IDS
                    ]
                }
                handlers["response"](nodes_res)
                for nid in FIXTURE_FIVE_NODE_IDS:
                    usage_res = MagicMock()
                    usage_res.url = f"http://127.0.0.1:3100/v1/projects/{FIXTURE_PROJECT_ID}/nodes/{nid}/resource-usage"
                    usage_res.status = 200
                    usage_res.json.return_value = {
                        "source": "execution-kernel",
                        "nodeId": nid,
                        "stateAsOf": ts,
                        "resources": [],
                    }
                    handlers["response"](usage_res)
            return MagicMock(status=200)

        page_mock.goto.side_effect = _goto
        with patch("playwright.sync_api.sync_playwright", return_value=_setup_mock_playwright(page_mock)):
            runner = FiveNodeAcceptanceRunner(
                expected_nodes=FIXTURE_FIVE_NODE_IDS,
                project_id=FIXTURE_PROJECT_ID,
                portal_url="http://127.0.0.1:3100/studio",
                poll_duration_seconds=0.1,
                min_polls=2,
                is_fixture=False,
                skip_socket_probe=True,
            )
            return runner.run()

    # Frozen identical timestamps across 2 polls MUST fail closed
    frozen_report = _run_with_poll_timestamps([t1, t1])
    assert frozen_report["status"] == "FAIL"
    assert "did not advance across repeated polls" in frozen_report["diagnostic"]
    assert len(frozen_report["details"]["nonAdvancingNodes"]) == 5

    # Advancing timestamps across 2 polls MUST pass with repeated-poll wording
    advancing_report = _run_with_poll_timestamps([t1, t2])
    assert advancing_report["status"] == "PASS"
    assert "fresh advancing telemetry across repeated polls" in advancing_report["diagnostic"]
    assert advancing_report["realUserOrHardwareAcceptance"] is True


def test_runner_single_poll_live_mode_narrows_diagnostic_claim():
    page_mock = MagicMock()
    page_mock.url = "http://127.0.0.1:3100/studio"
    page_mock.goto.return_value = MagicMock(status=200)
    page_mock.locator.side_effect = _make_healthy_locator()
    page_mock.evaluate.return_value = {
        "initialCards": 5,
        "initialBadges": 5,
        "removedNodes": 0,
        "removedDetails": [],
        "cardsConnected": True,
        "badgesConnected": True,
    }

    with patch("playwright.sync_api.sync_playwright", return_value=_setup_mock_playwright(page_mock)):
        runner = FiveNodeAcceptanceRunner(
            expected_nodes=FIXTURE_FIVE_NODE_IDS,
            project_id=FIXTURE_PROJECT_ID,
            portal_url="http://127.0.0.1:3100/studio",
            poll_duration_seconds=0.1,
            min_polls=1,
            is_fixture=False,
            skip_socket_probe=True,
        )
        report = runner.run()

    assert report["status"] == "PASS"
    assert "Single-poll snapshot verified" in report["diagnostic"]
    assert "--min-polls 1" in report["diagnostic"]


def test_live_cli_defaults_to_min_polls_two_requiring_advancing_observations():
    captured = {}

    def _fake_init(self, *args, **kwargs):
        captured.update(kwargs)

    def _fake_run(self):
        return {
            "status": "PREREQUISITES_MISSING",
            "diagnostic": "test stub",
            "fixtureOnly": False,
            "realUserOrHardwareAcceptance": False,
        }

    with patch.object(FiveNodeAcceptanceRunner, "__init__", _fake_init), patch.object(
        FiveNodeAcceptanceRunner, "run", _fake_run
    ):
        with pytest.raises(SystemExit) as exc:
            runner_main(
                [
                    "--portal-url",
                    "http://127.0.0.1:3100/studio",
                    "--project",
                    FIXTURE_PROJECT_ID,
                    "--expected-nodes",
                    ",".join(FIXTURE_FIVE_NODE_IDS),
                ]
            )
    assert exc.value.code == 2
    assert captured["min_polls"] == 2
    assert captured["require_advancing_observations"] is True
