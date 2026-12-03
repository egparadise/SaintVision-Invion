"""PG-free unit and adversarial contract tests for the standalone O9/T6 receipt producer."""

from __future__ import annotations

from copy import deepcopy
import datetime as dt
import json
from pathlib import Path
from types import SimpleNamespace
import uuid

import pytest

from tools import s08_o9_denial_probe_receipt as o9


NOW = dt.datetime(2026, 10, 1, 12, 0, 0, tzinfo=dt.timezone.utc)
CODE_SHA = "50c86aee49df3ebc48073e2b64928957166e7591"
ACTION = "POST /v1/projects/{project_id}/models/release#6e3e9478"


def _fake_response(
    *,
    status_code: int,
    code: str,
    trace_id: str,
    traceparent: str | None = None,
    auth_header: str | None = None,
    idem_key: str | None = None,
):
    headers: dict[str, str] = {}
    if traceparent is not None:
        headers["traceparent"] = traceparent
    elif trace_id:
        headers["traceparent"] = f"00-{trace_id}-{'0' * 16}-01"
    req_headers: dict[str, str] = {}
    if auth_header:
        req_headers["Authorization"] = auth_header
    if idem_key:
        req_headers["Idempotency-Key"] = idem_key
    return SimpleNamespace(
        status_code=status_code,
        headers=headers,
        request=SimpleNamespace(headers=req_headers),
        json=lambda: {"code": code, "traceId": trace_id, "title": "Forbidden", "detail": "secret-free-text"},
    )


def _provenance(*, clean: bool = True) -> dict:
    return {
        "commit_sha": CODE_SHA,
        "branch": "agent/gemini/s08-o9-t6-receipt-50c86aee",
        "working_tree_clean_status": clean,
        "content_clean_diff": clean,
        "executor": "pytest-unit",
    }


def _snapshot(audit_rows: list[dict], *, is_superuser: bool = True, app_member: bool = False) -> dict:
    return {
        "database": {
            "databaseIdentitySha256": "a1b2c3d4" * 8,
            "databaseNameSha256": "b2c3d4e5" * 8,
            "snapshotSha256": "c3d4e5f6" * 8,
            "systemIdentifierObserved": True,
            "migrationHead": "0070_outbox_operator_tenant",
            "serverVersionNum": "160009",
        },
        "reader": {
            "isSuperuser": is_superuser,
            "bypassRls": is_superuser,
            "appRoleMember": app_member,
        },
        "sourceStartedAt": "2026-10-01T12:00:00Z",
        "sourceFinishedAt": "2026-10-01T12:00:05Z",
        "auditRows": audit_rows,
    }


def _pair_user_and_anon():
    redactor = o9.ProbeRedactor()
    tenant_a = str(uuid.uuid4())
    user_a = "usr_01J0000000000000000000001A"
    project_a = "prj_01J0000000000000000000001A"
    trace_1 = "11223344556677889900aabbccddeeff"
    trace_2 = "22334455667788990011bbccddeeffaa"
    bearer = "super-secret-bearer-token-999"
    idem = "idem-secret-key-888"

    exp_1 = o9.ExpectedDenial(
        case_id="operator-missing-grade",
        http_status=403,
        reason_code="AUTH-0030",
        actor_type="user",
        tenant_id=tenant_a,
        actor_id=user_a,
        target_type="project",
        target_id=project_a,
        action=ACTION,
    )
    exp_2 = o9.ExpectedDenial(
        case_id="anonymous-missing-credential",
        http_status=401,
        reason_code="AUTH-MISSING-CREDENTIAL",
        actor_type="anonymous",
        tenant_id=None,
        actor_id=None,
        target_type="project",
        target_id=project_a,
        action=ACTION,
    )
    cap_1 = o9.capture_denial_response(
        _fake_response(
            status_code=403,
            code="AUTH-0030",
            trace_id=trace_1,
            auth_header=f"Bearer {bearer}",
            idem_key=idem,
        ),
        expected=exp_1,
        observed_at=NOW,
        redactor=redactor,
        raw_secrets=(bearer, idem),
    )
    cap_2 = o9.capture_denial_response(
        _fake_response(status_code=401, code="AUTH-MISSING-CREDENTIAL", trace_id=trace_2),
        expected=exp_2,
        observed_at=NOW,
        redactor=redactor,
    )
    raw_rows = [
        {
            "event_id": "aud_01J0000000000000000000001A",
            "occurred_at": NOW,
            "tenant_id": tenant_a,
            "actor_type": "user",
            "actor_id": user_a,
            "target_type": "project",
            "target_id": project_a,
            "reason_code": "AUTH-0030",
            "action": ACTION,
            "trace_id": trace_1,
            "outcome": "deny",
            "detail": {},
        },
        {
            "event_id": "aud_01J0000000000000000000002B",
            "occurred_at": NOW,
            "tenant_id": None,
            "actor_type": "anonymous",
            "actor_id": None,
            "target_type": "project",
            "target_id": project_a,
            "reason_code": "AUTH-MISSING-CREDENTIAL",
            "action": ACTION,
            "trace_id": trace_2,
            "outcome": "deny",
            "detail": {},
        },
    ]
    return {
        "redactor": redactor,
        "captures": [cap_1, cap_2],
        "raw_rows": raw_rows,
        "secrets": [tenant_a, user_a, project_a, trace_1, trace_2, bearer, idem, "aud_01J0000000000000000000001A", "aud_01J0000000000000000000002B"],
    }


def test_clean_match_with_unrelated_deny_and_non_deny_traffic_is_recorded_only(tmp_path):
    ctx = _pair_user_and_anon()
    redactor = ctx["redactor"]
    unrelated_deny_trace = "9" * 32
    unrelated_allow_trace = "8" * 32
    raw_rows = [
        *ctx["raw_rows"],
        {
            "event_id": "aud_01J0000000000000000000009Z",
            "occurred_at": NOW,
            "tenant_id": str(uuid.uuid4()),
            "actor_type": "user",
            "actor_id": "usr_01J0000000000000000000099Z",
            "target_type": "project",
            "target_id": "prj_01J0000000000000000000099Z",
            "reason_code": "AUTH-0030",
            "action": ACTION,
            "trace_id": unrelated_deny_trace,
            "outcome": "deny",
            "detail": {},
        },
        {
            "event_id": "aud_01J0000000000000000000008Y",
            "occurred_at": NOW,
            "tenant_id": str(uuid.uuid4()),
            "actor_type": "system",
            "actor_id": "worker-1",
            "target_type": "run",
            "target_id": "run_01J0000000000000000000088Y",
            "reason_code": None,
            "action": "run.cancel.requested",
            "trace_id": unrelated_allow_trace,
            "outcome": "allow",
            "detail": {"some": "allow-detail"},
        },
    ]
    # Shuffle audit row order to confirm order independence.
    redacted_rows = o9.redact_audit_rows(list(reversed(raw_rows)), redactor=redactor)
    receipt = o9.build_receipt(
        captures=ctx["captures"],
        snapshot=_snapshot(redacted_rows),
        provenance=_provenance(),
        dsn_environment="INV_TEST_DATABASE_URL",
    )

    assert receipt["verdict"] == "NOT_OBSERVED"
    assert receipt["acceptanceClaim"] is False
    assert receipt["doneEvidence"] is False
    o9_obs = receipt["observations"]["O9"]
    assert o9_obs["status"] == "RECORDED_ONLY"
    assert o9_obs["probeMatchPassed"] is True
    m = o9_obs["metrics"]
    assert m["capturedProbeCount"] == 2
    assert m["matchedProbeCount"] == 2
    assert m["omittedProbeCount"] == 0
    assert m["duplicateAuditTraceCount"] == 0
    assert m["identityMismatchCount"] == 0
    assert m["unrelatedDenialAuditCount"] == 1
    assert m["unrelatedNonDenyAuditCount"] == 1
    assert m["equalCountSubstitutionDetected"] is False

    json_path, md_path = o9.write_receipt_pair(receipt, tmp_path, "o9-clean", redactor=redactor)
    rendered_json = json_path.read_text(encoding="utf-8")
    rendered_md = md_path.read_text(encoding="utf-8")
    for raw in [*ctx["secrets"], unrelated_deny_trace, unrelated_allow_trace, "secret-free-text"]:
        assert raw not in rendered_json
        assert raw not in rendered_md

    # Refuses overwrite.
    with pytest.raises(ValueError, match="overwrite"):
        o9.write_receipt_pair(receipt, tmp_path, "o9-clean", redactor=redactor)

    # CLI verify exits 3 (NOT_OBSERVED / RECORDED_ONLY), never 0.
    assert o9.main(["verify", str(json_path)]) == 3


def test_omission_and_allow_on_probe_trace_fail_closed():
    ctx = _pair_user_and_anon()
    redactor = ctx["redactor"]
    # Keep row 0; replace row 1's deny with an allow row sharing the exact same trace_id.
    rows = [
        ctx["raw_rows"][0],
        {**ctx["raw_rows"][1], "outcome": "allow"},
    ]
    receipt = o9.build_receipt(
        captures=ctx["captures"],
        snapshot=_snapshot(o9.redact_audit_rows(rows, redactor=redactor)),
        provenance=_provenance(),
        dsn_environment="INV_TEST_DATABASE_URL",
    )
    assert receipt["verdict"] == "FAIL"
    obs = receipt["observations"]["O9"]
    assert obs["status"] == "MEASURED_FAIL"
    assert obs["probeMatchPassed"] is False
    assert obs["metrics"]["matchedProbeCount"] == 1
    assert obs["metrics"]["omittedProbeCount"] == 1
    assert obs["metrics"]["nonDenyRowsOnProbeTraceCount"] == 1
    assert obs["cases"][1]["status"] == "OMITTED"
    assert obs["cases"][1]["nonDenyRowsOnTrace"] == 1


def test_duplicate_audit_rows_on_probe_trace_fail_closed():
    ctx = _pair_user_and_anon()
    redactor = ctx["redactor"]
    dup_row = {**ctx["raw_rows"][0], "event_id": "aud_01J0000000000000000000003C"}
    rows = [*ctx["raw_rows"], dup_row]
    receipt = o9.build_receipt(
        captures=ctx["captures"],
        snapshot=_snapshot(o9.redact_audit_rows(rows, redactor=redactor)),
        provenance=_provenance(),
        dsn_environment="INV_TEST_DATABASE_URL",
    )
    assert receipt["verdict"] == "FAIL"
    obs = receipt["observations"]["O9"]
    assert obs["status"] == "MEASURED_FAIL"
    assert obs["metrics"]["duplicateAuditTraceCount"] == 1
    assert obs["metrics"]["excessAuditRowsForProbeTraces"] == 1
    assert obs["metrics"]["matchedProbeCount"] == 1
    assert obs["cases"][0]["status"] == "DUPLICATE_AUDIT_TRACE"
    assert obs["cases"][0]["matchingDenyRowCount"] == 2


def test_duplicate_probe_response_trace_fails_closed():
    ctx = _pair_user_and_anon()
    redactor = ctx["redactor"]
    # Second probe mistakenly returns the same traceId as the first.
    dup_cap = {**ctx["captures"][1], "traceFingerprint": ctx["captures"][0]["traceFingerprint"]}
    receipt = o9.build_receipt(
        captures=[ctx["captures"][0], dup_cap],
        snapshot=_snapshot(o9.redact_audit_rows([ctx["raw_rows"][0]], redactor=redactor)),
        provenance=_provenance(),
        dsn_environment="INV_TEST_DATABASE_URL",
    )
    assert receipt["verdict"] == "FAIL"
    obs = receipt["observations"]["O9"]
    assert obs["metrics"]["duplicateProbeTraceCount"] == 2
    assert all(c["status"] == "PROBE_INTEGRITY_ERROR" for c in obs["cases"])


def test_equal_count_trace_substitution_fails_closed():
    ctx = _pair_user_and_anon()
    redactor = ctx["redactor"]
    # Same total deny row count (2 == 2), same tenant/actor/target/action/reason,
    # but probe 2's trace is substituted with a different traceId.
    swapped = {**ctx["raw_rows"][1], "trace_id": "f" * 32, "event_id": "aud_01J0000000000000000000004D"}
    receipt = o9.build_receipt(
        captures=ctx["captures"],
        snapshot=_snapshot(o9.redact_audit_rows([ctx["raw_rows"][0], swapped], redactor=redactor)),
        provenance=_provenance(),
        dsn_environment="INV_TEST_DATABASE_URL",
    )
    assert receipt["verdict"] == "FAIL"
    obs = receipt["observations"]["O9"]
    assert obs["status"] == "MEASURED_FAIL"
    assert obs["metrics"]["auditDenyRowCount"] == 2
    assert obs["metrics"]["capturedProbeCount"] == 2
    assert obs["metrics"]["omittedProbeCount"] == 1
    assert obs["metrics"]["unrelatedDenialAuditCount"] == 1
    assert obs["metrics"]["equalCountSubstitutionDetected"] is True


@pytest.mark.parametrize(
    ("field", "mutated_value", "expected_mismatch"),
    [
        ("tenant_id", str(uuid.uuid4()), "tenant"),
        ("actor_type", "system", "actorType"),
        ("actor_id", "usr_01J0000000000000000000099X", "actor"),
        ("target_type", "run", "targetType"),
        ("target_id", "prj_01J0000000000000000000099X", "target"),
        ("reason_code", "AUTH-0010", "reasonCode"),
        ("action", "POST /v1/other", "action"),
        ("detail", {"leaked": "value"}, "detailNotEmpty"),
    ],
)
def test_same_trace_identity_and_detail_substitution_fails_closed(field, mutated_value, expected_mismatch):
    ctx = _pair_user_and_anon()
    redactor = ctx["redactor"]
    tampered = {**ctx["raw_rows"][0], field: mutated_value}
    receipt = o9.build_receipt(
        captures=ctx["captures"],
        snapshot=_snapshot(o9.redact_audit_rows([tampered, ctx["raw_rows"][1]], redactor=redactor)),
        provenance=_provenance(),
        dsn_environment="INV_TEST_DATABASE_URL",
    )
    assert receipt["verdict"] == "FAIL"
    obs = receipt["observations"]["O9"]
    assert obs["status"] == "MEASURED_FAIL"
    assert obs["cases"][0]["status"] == "IDENTITY_MISMATCH"
    assert expected_mismatch in obs["cases"][0]["mismatchFields"]
    if expected_mismatch == "detailNotEmpty":
        assert obs["metrics"]["detailRedactionViolationCount"] == 1
    else:
        assert obs["metrics"]["identityMismatchCount"] == 1


def test_probe_response_integrity_violations_and_empty_probes():
    redactor = o9.ProbeRedactor()
    # Empty captures -> NOT_OBSERVED, never PASS or RECORDED_ONLY.
    empty = o9.build_receipt(
        captures=[],
        snapshot=_snapshot([]),
        provenance=_provenance(),
        dsn_environment="INV_TEST_DATABASE_URL",
    )
    assert empty["verdict"] == "NOT_OBSERVED"
    assert empty["observations"]["O9"]["status"] == "NOT_OBSERVED"
    assert empty["observations"]["O9"]["probeMatchPassed"] is False

    # Mismatched traceparent + unexpected HTTP 500 + raw project ID in action.
    raw_proj = "prj_01J0000000000000000000001A"
    exp = o9.ExpectedDenial(
        case_id="bad-probe",
        http_status=403,
        reason_code="AUTH-0030",
        actor_type="anonymous",
        tenant_id=None,
        actor_id=None,
        target_type="project",
        target_id=raw_proj,
        action=f"POST /v1/projects/{raw_proj}/release",
    )
    cap = o9.capture_denial_response(
        _fake_response(
            status_code=500,
            code="SYS-INTERNAL",
            trace_id="a" * 32,
            traceparent=f"00-{'b' * 32}-{'0' * 16}-01",
        ),
        expected=exp,
        observed_at=NOW,
        redactor=redactor,
    )
    receipt = o9.build_receipt(
        captures=[cap],
        snapshot=_snapshot([]),
        provenance=_provenance(),
        dsn_environment="INV_TEST_DATABASE_URL",
    )
    assert receipt["verdict"] == "FAIL"
    m = receipt["observations"]["O9"]["metrics"]
    assert m["invalidProbeTraceCount"] == 1
    assert m["unexpectedProbeResponseCount"] == 1
    assert m["actionViolationCount"] == 1
    assert receipt["observations"]["O9"]["cases"][0]["status"] == "PROBE_INTEGRITY_ERROR"


def test_redactor_uses_per_run_salt_and_blocks_raw_leaks():
    r1 = o9.ProbeRedactor()
    r2 = o9.ProbeRedactor()
    raw_trace = "3" * 32
    fp1 = r1.fingerprint("trace", raw_trace)
    fp2 = r2.fingerprint("trace", raw_trace)
    assert fp1 != fp2 and raw_trace not in fp1
    with pytest.raises(ValueError, match="leaked"):
        r1.assert_redacted(f"trace={raw_trace}")


def test_validate_receipt_rejects_tampering_and_pass_claims(tmp_path):
    ctx = _pair_user_and_anon()
    redactor = ctx["redactor"]
    receipt = o9.build_receipt(
        captures=ctx["captures"],
        snapshot=_snapshot(o9.redact_audit_rows(ctx["raw_rows"], redactor=redactor)),
        provenance=_provenance(),
        dsn_environment="INV_TEST_DATABASE_URL",
    )

    # Extra key rejected.
    bad_extra = deepcopy(receipt)
    bad_extra["extraKey"] = True
    with pytest.raises(ValueError, match="key mismatch"):
        o9.validate_receipt(bad_extra)

    # Attempting to forge operational PASS rejected.
    bad_pass = deepcopy(receipt)
    bad_pass["verdict"] = "PASS"
    bad_pass["acceptanceClaim"] = True
    bad_pass["observations"]["O9"]["status"] = "MEASURED_PASS"
    with pytest.raises(ValueError):
        o9.validate_receipt(bad_pass)

    # Attempting to claim doneEvidence rejected.
    bad_done = deepcopy(receipt)
    bad_done["doneEvidence"] = True
    with pytest.raises(ValueError, match="doneEvidence"):
        o9.validate_receipt(bad_done)

    # Tampered metric count rejected.
    bad_metric = deepcopy(receipt)
    bad_metric["observations"]["O9"]["metrics"]["matchedProbeCount"] = 1
    with pytest.raises(ValueError):
        o9.validate_receipt(bad_metric)

    # appRoleMember=True rejected.
    bad_reader = deepcopy(receipt)
    bad_reader["source"]["reader"]["appRoleMember"] = True
    with pytest.raises(ValueError, match="inv_app"):
        o9.validate_receipt(bad_reader)

    # CLI verify returns exit 2 on tampered receipt.
    tampered_path = tmp_path / "tampered.json"
    tampered_path.write_text(json.dumps(bad_metric), encoding="utf-8")
    assert o9.main(["verify", str(tampered_path)]) == 2
