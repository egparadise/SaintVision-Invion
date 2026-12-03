"""PG-free unit and adversarial contract tests for the standalone O9/T6 receipt producer."""

from __future__ import annotations

from copy import deepcopy
import datetime as dt
import json
import os
import subprocess
import sys
from types import SimpleNamespace
import uuid

import pytest

from tools import s08_o9_denial_probe_receipt as o9
from tools.operational_evidence import input_binding_sha256


T0 = dt.datetime(2026, 10, 1, 12, 0, 0, 100_000, tzinfo=dt.timezone.utc)
T1 = dt.datetime(2026, 10, 1, 12, 0, 0, 250_000, tzinfo=dt.timezone.utc)
T2 = dt.datetime(2026, 10, 1, 12, 0, 0, 400_000, tzinfo=dt.timezone.utc)
T_SNAP_START = dt.datetime(2026, 10, 1, 12, 0, 1, 0, tzinfo=dt.timezone.utc)
T_SNAP_END = dt.datetime(2026, 10, 1, 12, 0, 1, 500_000, tzinfo=dt.timezone.utc)
CODE_SHA = "50c86aee49df3ebc48073e2b64928957166e7591"
AUDIT_DB_UPPER_BOUND = "2026-10-01T12:00:01.600000Z"
ACTION = "POST /v1/projects/{project_id}/models/release#6e3e9478"


def _fake_response(
    *,
    status_code: int,
    code: str | None,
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
    body = {"traceId": trace_id, "title": "Forbidden", "detail": "secret-free-text"}
    if code is not None:
        body["code"] = code
    return SimpleNamespace(
        status_code=status_code,
        headers=headers,
        request=SimpleNamespace(headers=req_headers),
        json=lambda: body,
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
            "databaseOid": "16384",
            "serverVersionNum": "160009",
            "migrationHead": "0070_outbox_operator_tenant",
            "transactionIsolation": "repeatable read",
            "transactionReadOnly": "on",
            "observedAt": "2026-10-01T12:00:01Z",
        },
        "reader": {
            "isSuperuser": is_superuser,
            "bypassRls": is_superuser,
            "appRoleMember": app_member,
        },
        "auditSnapshotWindow": {
            "startedAt": o9.iso_precise(T_SNAP_START),
            "finishedAt": o9.iso_precise(T_SNAP_END),
        },
        "auditQueryScope": o9.AUDIT_QUERY_SCOPE,
        # Database clock, after the read: later than the whole-second observedAt.
        "auditDatabaseUpperBoundAt": AUDIT_DB_UPPER_BOUND,
        "auditRows": audit_rows,
    }


def _rebind(receipt: dict) -> dict:
    """Recompute the unkeyed inputBindingSha256 after adversarial tampering."""
    receipt["source"]["inputBindingSha256"] = input_binding_sha256(o9._binding_payload(receipt))
    return receipt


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
        observed_at=T1,
        redactor=redactor,
        raw_secrets=(bearer, idem),
    )
    cap_2 = o9.capture_denial_response(
        _fake_response(status_code=401, code="AUTH-MISSING-CREDENTIAL", trace_id=trace_2),
        expected=exp_2,
        observed_at=T2,
        redactor=redactor,
    )
    raw_rows = [
        {
            "event_id": "aud_01J0000000000000000000001A",
            "occurred_at": T1,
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
            "occurred_at": T2,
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
        "probe_window": {"startedAt": o9.iso_precise(T0), "finishedAt": o9.iso_precise(T2)},
        "raw_rows": raw_rows,
        "secrets": [
            tenant_a,
            user_a,
            project_a,
            trace_1,
            trace_2,
            bearer,
            idem,
            "aud_01J0000000000000000000001A",
            "aud_01J0000000000000000000002B",
        ],
    }


def test_clean_match_with_unrelated_deny_and_non_deny_traffic_is_recorded_only(tmp_path):
    ctx = _pair_user_and_anon()
    redactor = ctx["redactor"]
    unrelated_deny_trace = "99887766554433221100ffeeddccbbaa"
    unrelated_allow_trace = "88776655443322110099eeddccbbaa11"
    raw_rows = [
        *ctx["raw_rows"],
        {
            "event_id": "aud_01J0000000000000000000009Z",
            "occurred_at": T1,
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
            "occurred_at": T2,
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
    redacted_rows = o9.redact_audit_rows(list(reversed(raw_rows)), redactor=redactor)
    receipt = o9.build_receipt(
        captures=ctx["captures"],
        snapshot=_snapshot(redacted_rows),
        provenance=_provenance(),
        dsn_environment="INV_TEST_DATABASE_URL",
        probe_window=ctx["probe_window"],
    )

    assert receipt["verdict"] == "NOT_OBSERVED"
    assert receipt["acceptanceClaim"] is False
    assert receipt["doneEvidence"] is False
    assert receipt["source"]["auditQueryScope"] == "all_retained_audit_events"
    assert receipt["source"]["probeWindow"] == ctx["probe_window"]
    assert receipt["source"]["auditSnapshotWindow"]["startedAt"] == o9.iso_precise(T_SNAP_START)
    assert receipt["source"]["sourceStartedAt"] == ctx["probe_window"]["startedAt"]
    assert receipt["source"]["sourceFinishedAt"] == o9.iso_precise(T_SNAP_END)

    o9_obs = receipt["observations"]["O9"]
    assert o9_obs["status"] == "RECORDED_ONLY"
    assert o9_obs["probeMatchPassed"] is True
    assert o9_obs["cases"][0]["observedAt"] != o9_obs["cases"][1]["observedAt"]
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

    with pytest.raises(ValueError, match="overwrite"):
        o9.write_receipt_pair(receipt, tmp_path, "o9-clean", redactor=redactor)
    assert o9.main(["verify", str(json_path)]) == 3


def test_held_finding_1_contradictory_status_code_and_trace_flags_rejected_even_when_rebound(tmp_path):
    """Holding #1: mutating capturedHttpStatus=200 (or code/trace flags) and recomputing
    the unkeyed inputBindingSha256 must be refused BEFORE writing either JSON or Markdown."""
    ctx = _pair_user_and_anon()
    redactor = ctx["redactor"]
    genuine = o9.build_receipt(
        captures=ctx["captures"],
        snapshot=_snapshot(o9.redact_audit_rows(ctx["raw_rows"], redactor=redactor)),
        provenance=_provenance(),
        dsn_environment="INV_TEST_DATABASE_URL",
        probe_window=ctx["probe_window"],
    )

    contradictions = [
        ("status-200-claiming-matched", lambda r: r["observations"]["O9"]["cases"][0].__setitem__("capturedHttpStatus", 200)),
        ("code-mismatch-claiming-matched", lambda r: r["observations"]["O9"]["cases"][0].__setitem__("capturedReasonCode", "VAL-SCHEMA")),
        ("trace-valid-true-with-null-fp", lambda r: r["observations"]["O9"]["cases"][0].__setitem__("traceFingerprint", None)),
        ("trace-valid-false-with-nonnull-fp", lambda r: r["observations"]["O9"]["cases"][0].__setitem__("traceIdValid", False)),
        ("target-type-contradicts-present", lambda r: r["observations"]["O9"]["cases"][0].__setitem__("expectedTargetPresent", False)),
    ]
    for idx, (name, mutator) in enumerate(contradictions):
        tampered = deepcopy(genuine)
        mutator(tampered)
        _rebind(tampered)
        with pytest.raises(ValueError, match=r"contradicts|requires|mismatch"):
            o9.validate_receipt(tampered)
        label = f"reject-{idx}-{name}"
        with pytest.raises(ValueError):
            o9.write_receipt_pair(tampered, tmp_path, label, redactor=redactor)
        assert not (tmp_path / f"{label}.json").exists()
        assert not (tmp_path / f"{label}.md").exists()


def test_held_finding_1_genuine_http_200_measured_failure_is_preserved_and_verifiable(tmp_path):
    """Genuine measured failures (e.g. HTTP 200 instead of 403) must still build,
    validate, write, and verify cleanly as MEASURED_FAIL / FAIL (exit 1)."""
    redactor = o9.ProbeRedactor()
    exp = o9.ExpectedDenial(
        case_id="unexpected-200",
        http_status=403,
        reason_code="AUTH-0030",
        actor_type="anonymous",
        tenant_id=None,
        actor_id=None,
        target_type="project",
        target_id="prj_01J0000000000000000000001A",
        action=ACTION,
    )
    cap = o9.capture_denial_response(
        _fake_response(status_code=200, code="AUTH-0030", trace_id="3344556677889900aabbccddeeff1122"),
        expected=exp,
        observed_at=T1,
        redactor=redactor,
    )
    receipt = o9.build_receipt(
        captures=[cap],
        snapshot=_snapshot([]),
        provenance=_provenance(),
        dsn_environment="INV_TEST_DATABASE_URL",
        probe_window={"startedAt": o9.iso_precise(T0), "finishedAt": o9.iso_precise(T1)},
    )
    assert receipt["verdict"] == "FAIL"
    assert receipt["observations"]["O9"]["status"] == "MEASURED_FAIL"
    assert receipt["observations"]["O9"]["probeMatchPassed"] is False
    assert receipt["observations"]["O9"]["cases"][0]["statusMatched"] is False
    assert receipt["observations"]["O9"]["cases"][0]["status"] == "PROBE_INTEGRITY_ERROR"
    json_path, _md = o9.write_receipt_pair(receipt, tmp_path, "genuine-fail", redactor=redactor)
    assert o9.main(["verify", str(json_path)]) == 1


def test_held_finding_2_unregistered_private_response_code_marker_never_enters_output(tmp_path):
    """Holding #2: a private marker absent from ProbeRedactor's registry returned as
    body['code'] must collapse to UNEXPECTED_NON_CANONICAL_CODE and never appear in JSON or MD."""
    private_marker = "PRIVATE-UNREGISTERED-SERVER-MARKER-774411"
    redactor = o9.ProbeRedactor()
    exp = o9.ExpectedDenial(
        case_id="private-code-probe",
        http_status=403,
        reason_code="AUTH-0030",
        actor_type="anonymous",
        tenant_id=None,
        actor_id=None,
        target_type="project",
        target_id="prj_01J0000000000000000000001A",
        action=ACTION,
    )
    # Intentionally do NOT register private_marker in redactor!
    cap = o9.capture_denial_response(
        _fake_response(
            status_code=403,
            code=private_marker,
            trace_id="44556677889900aabbccddeeff112233",
        ),
        expected=exp,
        observed_at=T1,
        redactor=redactor,
    )
    assert cap["capturedReasonCode"] == o9.UNEXPECTED_NON_CANONICAL_CODE
    assert cap["codeMatched"] is False

    receipt = o9.build_receipt(
        captures=[cap],
        snapshot=_snapshot([]),
        provenance=_provenance(),
        dsn_environment="INV_TEST_DATABASE_URL",
        probe_window={"startedAt": o9.iso_precise(T0), "finishedAt": o9.iso_precise(T1)},
    )
    assert receipt["verdict"] == "FAIL"
    json_path, md_path = o9.write_receipt_pair(receipt, tmp_path, "private-code", redactor=redactor)
    assert private_marker not in json_path.read_text(encoding="utf-8")
    assert private_marker not in md_path.read_text(encoding="utf-8")
    assert o9.main(["verify", str(json_path)]) == 1

    # Also verify a tampered receipt injecting an arbitrary non-canonical code is refused.
    tampered = deepcopy(receipt)
    tampered["observations"]["O9"]["cases"][0]["capturedReasonCode"] = private_marker
    _rebind(tampered)
    with pytest.raises(ValueError, match="bounded known code"):
        o9.validate_receipt(tampered)


@pytest.mark.parametrize("overlapping_word", ["denial", "status", "window", "record"])
def test_held_finding_2_discarded_code_overlapping_fixed_vocabulary_still_publishes_fail(
    tmp_path, overlapping_word
):
    """Hold #2 (c2f4d585 review): an unexpected HTTP code equal to a common schema word
    such as 'denial' must collapse to UNEXPECTED_NON_CANONICAL_CODE and still publish
    and verify both redacted JSON and Markdown files as MEASURED_FAIL (exit 1), while
    keeping genuine credentials and identifiers strictly redacted."""
    redactor = o9.ProbeRedactor()
    tenant_a = str(uuid.uuid4())
    user_a = "usr_01J0000000000000000000077A"
    project_a = "prj_01J0000000000000000000077A"
    trace_id = "556677889900aabbccddeeff11223344"
    bearer = "real-bearer-token-must-stay-redacted"
    idem = "real-idempotency-key-must-stay-redacted"

    exp = o9.ExpectedDenial(
        case_id="overlap-word-code",
        http_status=403,
        reason_code="AUTH-0030",
        actor_type="user",
        tenant_id=tenant_a,
        actor_id=user_a,
        target_type="project",
        target_id=project_a,
        action=ACTION,
    )
    cap = o9.capture_denial_response(
        _fake_response(
            status_code=403,
            code=overlapping_word,
            trace_id=trace_id,
            auth_header=f"Bearer {bearer}",
            idem_key=idem,
        ),
        expected=exp,
        observed_at=T1,
        redactor=redactor,
        raw_secrets=(bearer, idem),
    )
    assert cap["capturedReasonCode"] == o9.UNEXPECTED_NON_CANONICAL_CODE
    assert cap["codeMatched"] is False

    receipt = o9.build_receipt(
        captures=[cap],
        snapshot=_snapshot([]),
        provenance=_provenance(),
        dsn_environment="INV_TEST_DATABASE_URL",
        probe_window={"startedAt": o9.iso_precise(T0), "finishedAt": o9.iso_precise(T1)},
    )
    assert receipt["verdict"] == "FAIL"
    assert receipt["observations"]["O9"]["status"] == "MEASURED_FAIL"

    label = f"overlap-{overlapping_word}"
    json_path, md_path = o9.write_receipt_pair(receipt, tmp_path, label, redactor=redactor)
    assert json_path.exists() and md_path.exists()
    json_text = json_path.read_text(encoding="utf-8")
    md_text = md_path.read_text(encoding="utf-8")
    for raw in (tenant_a, user_a, project_a, trace_id, bearer, idem):
        assert raw not in json_text
        assert raw not in md_text
    assert o9.main(["verify", str(json_path)]) == 1


def test_held_finding_2_unknown_database_detail_field_rejected_with_no_files_written(tmp_path):
    """Holding #2: injecting an unknown nested field into source.database (and rebuilding
    inputBindingSha256) must fail validation and write zero files."""
    ctx = _pair_user_and_anon()
    redactor = ctx["redactor"]
    genuine = o9.build_receipt(
        captures=ctx["captures"],
        snapshot=_snapshot(o9.redact_audit_rows(ctx["raw_rows"], redactor=redactor)),
        provenance=_provenance(),
        dsn_environment="INV_TEST_DATABASE_URL",
        probe_window=ctx["probe_window"],
    )
    tampered = deepcopy(genuine)
    tampered["source"]["database"]["rawHostDetail"] = "db.internal.secret:5432"
    _rebind(tampered)

    with pytest.raises(ValueError, match="source.database key mismatch"):
        o9.validate_receipt(tampered)
    with pytest.raises(ValueError, match="source.database key mismatch"):
        o9.write_receipt_pair(tampered, tmp_path, "bad-db-field", redactor=redactor)
    assert not (tmp_path / "bad-db-field.json").exists()
    assert not (tmp_path / "bad-db-field.md").exists()


def test_held_finding_3_disposable_loopback_enforced_before_connection_and_no_raw_db_errors(
    tmp_path, monkeypatch, capsys
):
    """Holding #3 & #2(CLI diagnostics): non-loopback hosts, non-disposable DB names,
    and unauthorized local DB names are refused BEFORE create_engine is ever called, and
    unexpected DB errors never echo raw server text to stderr."""
    create_calls = []

    def _forbid_connect(*args, **kwargs):
        create_calls.append((args, kwargs))
        raise AssertionError("create_engine must not be called for rejected targets")

    import sqlalchemy

    monkeypatch.setattr(sqlalchemy, "create_engine", _forbid_connect)

    rejected_cases = [
        ("postgresql://postgres:pw@10.20.30.40:5432/o9_fixture_01", "o9_fixture_01", "non_loopback_target"),
        ("postgresql://postgres:pw@127.0.0.1,10.0.0.5:5432/o9_fixture_01", "o9_fixture_01", "non_loopback_target"),
        ("postgresql://postgres:pw@localhost:5432/o9_fixture_01?hostaddr=10.20.30.40", "o9_fixture_01", "non_loopback_target"),
        ("postgresql://postgres:pw@localhost:5432/o9_fixture_01?host=10.20.30.40", "o9_fixture_01", "non_loopback_target"),
        ("postgresql://postgres:pw@localhost:5432/o9_path_db?dbname=o9_query_db", "o9_path_db", "unauthorized_target_database"),
        ("postgresql://postgres:pw@localhost:5432/o9_path_db?dbname=o9_query_db", "o9_query_db", "unauthorized_target_database"),
        ("postgresql://postgres:pw@localhost:5432/?dbname=o9_a_db&dbname=o9_b_db", "o9_a_db", "unauthorized_target_database"),
        ("postgresql://postgres:pw@localhost:5432/o9_fixture_01?service=prod", "o9_fixture_01", "invalid_target_dsn"),
        ("postgresql://postgres:pw@127.0.0.1:5432/postgres", "postgres", "unauthorized_target_database"),
        ("postgresql://postgres:pw@127.0.0.1:5432/saintvision", "saintvision", "unauthorized_target_database"),
        ("postgresql://postgres:pw@127.0.0.1:5432/o9_actual_db", "o9_other_db", "unauthorized_target_database"),
    ]
    for dsn, auth_db, expected_category in rejected_cases:
        monkeypatch.setenv("INV_O9_GUARD_DSN", dsn)
        rc = o9.main(
            [
                "probe",
                "--disposable-loopback-fixture",
                "--authorize-fixture-db",
                auth_db,
                "--dsn-env",
                "INV_O9_GUARD_DSN",
                "--out-dir",
                str(tmp_path),
            ]
        )
        assert rc == 2
        err = capsys.readouterr().err
        assert expected_category in err
        assert "pw" not in err and "10.20.30.40" not in err
    assert create_calls == []
    assert list(tmp_path.iterdir()) == []

    # Ambient PGSERVICE redirection must also be refused before create_engine.
    monkeypatch.setenv("PGSERVICE", "prod_service")
    monkeypatch.setenv("INV_O9_GUARD_DSN", "postgresql://postgres:pw@127.0.0.1:5432/o9_fixture_01")
    rc = o9.main(
        [
            "probe",
            "--disposable-loopback-fixture",
            "--authorize-fixture-db",
            "o9_fixture_01",
            "--dsn-env",
            "INV_O9_GUARD_DSN",
            "--out-dir",
            str(tmp_path),
        ]
    )
    assert rc == 2
    assert "invalid_target_dsn" in capsys.readouterr().err
    assert create_calls == []
    monkeypatch.delenv("PGSERVICE", raising=False)

    # Ambient PGHOSTADDR redirection (non-loopback, multi-addr, invalid IP, or conflicting
    # loopback IP) must be refused BEFORE create_engine is ever called.
    pghostaddr_cases = [
        ("postgresql://postgres:pw@127.0.0.1:5432/o9_fixture_01", "198.51.100.10"),
        ("postgresql://postgres:pw@localhost:5432/o9_fixture_01", "198.51.100.10"),
        ("postgresql://postgres:pw@127.0.0.1:5432/o9_fixture_01", "127.0.0.1,198.51.100.10"),
        ("postgresql://postgres:pw@127.0.0.1:5432/o9_fixture_01", "127.0.0.2"),
        ("postgresql://postgres:pw@127.0.0.1:5432/o9_fixture_01", "::1"),
        ("postgresql://postgres:pw@localhost:5432/o9_fixture_01", "localhost"),
        ("postgresql://postgres:pw@127.0.0.1:5432/o9_fixture_01", "   "),
    ]
    for dsn, bad_hostaddr in pghostaddr_cases:
        monkeypatch.setenv("PGHOSTADDR", bad_hostaddr)
        monkeypatch.setenv("INV_O9_GUARD_DSN", dsn)
        rc = o9.main(
            [
                "probe",
                "--disposable-loopback-fixture",
                "--authorize-fixture-db",
                "o9_fixture_01",
                "--dsn-env",
                "INV_O9_GUARD_DSN",
                "--out-dir",
                str(tmp_path),
            ]
        )
        assert rc == 2
        err = capsys.readouterr().err
        assert "non_loopback_target" in err
        assert "198.51.100.10" not in err and "pw" not in err
    assert create_calls == []
    assert list(tmp_path.iterdir()) == []

    # Valid loopback DSNs with matching loopback PGHOSTADDR or unset PGHOSTADDR remain accepted.
    monkeypatch.setenv("PGHOSTADDR", "127.0.0.1")
    o9.validate_disposable_loopback_dsn(
        "postgresql://postgres:pw@127.0.0.1:5432/o9_fixture_01",
        authorized_fixture_db="o9_fixture_01",
    )
    o9.validate_disposable_loopback_dsn(
        "postgresql://postgres:pw@localhost:5432/o9_fixture_01",
        authorized_fixture_db="o9_fixture_01",
    )
    monkeypatch.delenv("PGHOSTADDR", raising=False)

    # Simulate a raw DB error after passing DSN check -> stderr must NOT leak raw server error.
    def _boom_engine(*_args, **_kwargs):
        raise RuntimeError("FATAL: password authentication failed for user postgres on secret-db-host")

    monkeypatch.setattr(sqlalchemy, "create_engine", _boom_engine)
    monkeypatch.setenv("INV_O9_GUARD_DSN", "postgresql://postgres:supersecretpw@127.0.0.1:5432/o9_fixture_01")
    rc = o9.main(
        [
            "probe",
            "--disposable-loopback-fixture",
            "--authorize-fixture-db",
            "o9_fixture_01",
            "--dsn-env",
            "INV_O9_GUARD_DSN",
            "--out-dir",
            str(tmp_path),
        ]
    )
    assert rc == 2
    err = capsys.readouterr().err
    assert "database_or_probe_execution_error" in err
    assert "FATAL" not in err and "supersecretpw" not in err and "secret-db-host" not in err


def test_held_finding_4_window_separation_and_ordering_invariants_enforced():
    """Holding #4: probeWindow must contain every case.observedAt and end at or before
    auditSnapshotWindow.startedAt."""
    ctx = _pair_user_and_anon()
    redactor = ctx["redactor"]
    genuine = o9.build_receipt(
        captures=ctx["captures"],
        snapshot=_snapshot(o9.redact_audit_rows(ctx["raw_rows"], redactor=redactor)),
        provenance=_provenance(),
        dsn_environment="INV_TEST_DATABASE_URL",
        probe_window=ctx["probe_window"],
    )

    # Audit snapshot starting before probeWindow finished -> rejected.
    bad_overlap = deepcopy(genuine)
    bad_overlap["source"]["probeWindow"]["finishedAt"] = o9.iso_precise(T_SNAP_END)
    _rebind(bad_overlap)
    with pytest.raises(ValueError, match="auditSnapshotWindow.startedAt"):
        o9.validate_receipt(bad_overlap)

    # Case observedAt outside probeWindow -> rejected.
    bad_case_ts = deepcopy(genuine)
    bad_case_ts["observations"]["O9"]["cases"][0]["observedAt"] = "2026-10-01T11:59:59.000000Z"
    _rebind(bad_case_ts)
    with pytest.raises(ValueError, match="outside source.probeWindow"):
        o9.validate_receipt(bad_case_ts)


def test_omission_and_allow_on_probe_trace_fail_closed():
    ctx = _pair_user_and_anon()
    redactor = ctx["redactor"]
    rows = [ctx["raw_rows"][0], {**ctx["raw_rows"][1], "outcome": "allow"}]
    receipt = o9.build_receipt(
        captures=ctx["captures"],
        snapshot=_snapshot(o9.redact_audit_rows(rows, redactor=redactor)),
        provenance=_provenance(),
        dsn_environment="INV_TEST_DATABASE_URL",
        probe_window=ctx["probe_window"],
    )
    assert receipt["verdict"] == "FAIL"
    obs = receipt["observations"]["O9"]
    assert obs["status"] == "MEASURED_FAIL"
    assert obs["metrics"]["matchedProbeCount"] == 1
    assert obs["metrics"]["omittedProbeCount"] == 1
    assert obs["metrics"]["nonDenyRowsOnProbeTraceCount"] == 1
    assert obs["cases"][1]["status"] == "OMITTED"


def test_duplicate_audit_rows_and_duplicate_probe_trace_fail_closed():
    ctx = _pair_user_and_anon()
    redactor = ctx["redactor"]
    dup_row = {**ctx["raw_rows"][0], "event_id": "aud_01J0000000000000000000003C"}
    receipt = o9.build_receipt(
        captures=ctx["captures"],
        snapshot=_snapshot(o9.redact_audit_rows([*ctx["raw_rows"], dup_row], redactor=redactor)),
        provenance=_provenance(),
        dsn_environment="INV_TEST_DATABASE_URL",
        probe_window=ctx["probe_window"],
    )
    assert receipt["verdict"] == "FAIL"
    assert receipt["observations"]["O9"]["metrics"]["duplicateAuditTraceCount"] == 1
    assert receipt["observations"]["O9"]["metrics"]["excessAuditRowsForProbeTraces"] == 1
    assert receipt["observations"]["O9"]["cases"][0]["status"] == "DUPLICATE_AUDIT_TRACE"

    dup_cap = {**ctx["captures"][1], "traceFingerprint": ctx["captures"][0]["traceFingerprint"]}
    dup_probe_receipt = o9.build_receipt(
        captures=[ctx["captures"][0], dup_cap],
        snapshot=_snapshot(o9.redact_audit_rows([ctx["raw_rows"][0]], redactor=redactor)),
        provenance=_provenance(),
        dsn_environment="INV_TEST_DATABASE_URL",
        probe_window=ctx["probe_window"],
    )
    assert dup_probe_receipt["verdict"] == "FAIL"
    assert dup_probe_receipt["observations"]["O9"]["metrics"]["duplicateProbeTraceCount"] == 2


def test_equal_count_trace_substitution_fails_closed():
    ctx = _pair_user_and_anon()
    redactor = ctx["redactor"]
    swapped = {
        **ctx["raw_rows"][1],
        "trace_id": "ffeeddccbbaa99887766554433221100",
        "event_id": "aud_01J0000000000000000000004D",
    }
    receipt = o9.build_receipt(
        captures=ctx["captures"],
        snapshot=_snapshot(o9.redact_audit_rows([ctx["raw_rows"][0], swapped], redactor=redactor)),
        provenance=_provenance(),
        dsn_environment="INV_TEST_DATABASE_URL",
        probe_window=ctx["probe_window"],
    )
    assert receipt["verdict"] == "FAIL"
    m = receipt["observations"]["O9"]["metrics"]
    assert m["auditDenyRowCount"] == 2 and m["capturedProbeCount"] == 2
    assert m["omittedProbeCount"] == 1 and m["unrelatedDenialAuditCount"] == 1
    assert m["equalCountSubstitutionDetected"] is True


@pytest.mark.parametrize(
    ("field", "mutated_value", "expected_mismatch"),
    [
        ("tenant_id", str(uuid.uuid4()), "tenant"),
        ("actor_type", "system", "actorType"),
        ("actor_id", "usr_01J0000000000000000000099X", "actor"),
        ("target_type", "run", "targetType"),
        ("target_id", "prj_01J0000000000000000000099X", "target"),
        ("reason_code", "AUTH-TENANT-SCOPE", "reasonCode"),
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
        probe_window=ctx["probe_window"],
    )
    assert receipt["verdict"] == "FAIL"
    obs = receipt["observations"]["O9"]
    assert obs["cases"][0]["status"] == "IDENTITY_MISMATCH"
    assert expected_mismatch in obs["cases"][0]["mismatchFields"]


def test_probe_response_integrity_violations_redact_bad_action_and_empty_probes():
    redactor = o9.ProbeRedactor()
    empty = o9.build_receipt(
        captures=[],
        snapshot=_snapshot([]),
        provenance=_provenance(),
        dsn_environment="INV_TEST_DATABASE_URL",
    )
    assert empty["verdict"] == "NOT_OBSERVED"
    assert empty["source"]["probeWindow"] is None
    assert empty["observations"]["O9"]["status"] == "NOT_OBSERVED"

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
            code="SYS-0002",
            trace_id="aa11bb22cc33dd44ee55ff6677889900",
            traceparent=f"00-{'bb22cc33dd44ee55ff6677889900aa11'}-{'0' * 16}-01",
        ),
        expected=exp,
        observed_at=T1,
        redactor=redactor,
    )
    assert cap["expectedAction"] == o9.REDACTED_INVALID_ACTION
    receipt = o9.build_receipt(
        captures=[cap],
        snapshot=_snapshot([]),
        provenance=_provenance(),
        dsn_environment="INV_TEST_DATABASE_URL",
        probe_window={"startedAt": o9.iso_precise(T0), "finishedAt": o9.iso_precise(T1)},
    )
    assert receipt["verdict"] == "FAIL"
    assert raw_proj not in json.dumps(receipt)
    m = receipt["observations"]["O9"]["metrics"]
    assert m["invalidProbeTraceCount"] == 1
    assert m["unexpectedProbeResponseCount"] == 1
    assert m["actionViolationCount"] == 1


def test_receipt_branch_accepts_only_exact_detached_label_or_existing_branch_forms():
    ctx = _pair_user_and_anon()
    receipt = o9.build_receipt(
        captures=ctx["captures"],
        snapshot=_snapshot(o9.redact_audit_rows(ctx["raw_rows"], redactor=ctx["redactor"])),
        provenance=_provenance(),
        dsn_environment="INV_TEST_DATABASE_URL",
        probe_window=ctx["probe_window"],
    )
    prefix = CODE_SHA[:12]
    for branch in (None, _provenance()["branch"], f"(detached@{prefix})"):
        receipt["provenance"]["branch"] = branch
        o9.validate_receipt(receipt)

    for branch in (
        "(detached@000000000000)", f"(detached@{prefix.upper()})",
        f"(detached@{prefix[:-1]})", f"(detached@{CODE_SHA})",
        f"(detached@{prefix}) ", f"detached@{prefix}", 12,
    ):
        receipt["provenance"]["branch"] = branch
        with pytest.raises(ValueError, match=r"provenance\.branch"):
            o9.validate_receipt(receipt)


def test_validate_receipt_rejects_pass_claims_extra_keys_and_tampered_verify(tmp_path):
    ctx = _pair_user_and_anon()
    redactor = ctx["redactor"]
    receipt = o9.build_receipt(
        captures=ctx["captures"],
        snapshot=_snapshot(o9.redact_audit_rows(ctx["raw_rows"], redactor=redactor)),
        provenance=_provenance(),
        dsn_environment="INV_TEST_DATABASE_URL",
        probe_window=ctx["probe_window"],
    )

    for mutator in (
        lambda r: r.__setitem__("extraKey", True),
        lambda r: (r.__setitem__("verdict", "PASS"), r.__setitem__("acceptanceClaim", True)),
        lambda r: r.__setitem__("doneEvidence", True),
        lambda r: r["source"]["reader"].__setitem__("appRoleMember", True),
    ):
        bad = deepcopy(receipt)
        mutator(bad)
        with pytest.raises(ValueError):
            o9.validate_receipt(bad)

    tampered = deepcopy(receipt)
    tampered["observations"]["O9"]["metrics"]["matchedProbeCount"] = 1
    tampered_path = tmp_path / "tampered.json"
    tampered_path.write_text(json.dumps(tampered), encoding="utf-8")
    assert o9.main(["verify", str(tampered_path)]) == 2


def test_cli_bootstraps_control_plane_inv_in_clean_subprocess_without_pythonpath(tmp_path):
    """Ordinary CLI invocation without PYTHONPATH must resolve both saintvision and inv."""
    ctx = _pair_user_and_anon()
    redactor = ctx["redactor"]
    receipt = o9.build_receipt(
        captures=ctx["captures"],
        snapshot=_snapshot(o9.redact_audit_rows(ctx["raw_rows"], redactor=redactor)),
        provenance=_provenance(),
        dsn_environment="INV_TEST_DATABASE_URL",
        probe_window=ctx["probe_window"],
    )
    json_path, _md = o9.write_receipt_pair(receipt, tmp_path, "subproc-verify", redactor=redactor)

    clean_env = {k: v for k, v in os.environ.items() if k != "PYTHONPATH"}

    # 1) Direct script invocation of `verify` without PYTHONPATH.
    verify_proc = subprocess.run(
        [sys.executable, "tools/s08_o9_denial_probe_receipt.py", "verify", str(json_path)],
        cwd=o9.REPO_ROOT,
        env=clean_env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert verify_proc.returncode == 3, verify_proc.stderr
    payload = json.loads(verify_proc.stdout)
    assert payload["ok"] is True
    assert payload["o9Status"] == "RECORDED_ONLY"
    assert payload["probeMatchPassed"] is True

    # 2) Loading the script without PYTHONPATH bootstraps services/control-plane/src so
    #    lazy runtime dependencies (inv.contracts, inv.errors, inv.identity) succeed.
    bootstrap_check = subprocess.run(
        [
            sys.executable,
            "-c",
            (
                "import importlib.util, pathlib, sys; "
                "p = pathlib.Path('tools/s08_o9_denial_probe_receipt.py').resolve(); "
                "spec = importlib.util.spec_from_file_location('o9_cli_bootstrap', p); "
                "mod = importlib.util.module_from_spec(spec); "
                "sys.modules['o9_cli_bootstrap'] = mod; "
                "spec.loader.exec_module(mod); "
                "mod.verify_probe_runtime_dependencies(); "
                "import inv.contracts, inv.errors, inv.identity; "
                "print('OK')"
            ),
        ],
        cwd=o9.REPO_ROOT,
        env=clean_env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert bootstrap_check.returncode == 0, bootstrap_check.stderr
    assert bootstrap_check.stdout.strip() == "OK"


def test_missing_probe_dependency_returns_redacted_setup_error_before_connect_and_preserves_guard(
    tmp_path, monkeypatch, capsys
):
    """Unavailable probe runtime dependency (e.g. missing inv) must yield a redacted setup error
    (exit 2, zero files, zero create_engine calls) without publishing MEASURED_FAIL, while still
    evaluating the pre-connect loopback guard first."""
    create_calls = []

    def _forbid_connect(*args, **kwargs):
        create_calls.append((args, kwargs))
        raise AssertionError("create_engine must not be called when guard or dependency check fails")

    import sqlalchemy

    monkeypatch.setattr(sqlalchemy, "create_engine", _forbid_connect)
    monkeypatch.setitem(sys.modules, "inv", None)
    monkeypatch.setitem(sys.modules, "inv.contracts", None)
    monkeypatch.setenv("INV_O9_DEP_DSN", "postgresql://postgres:secretpw99@127.0.0.1:5432/o9_fixture_01")

    # 1) Pre-connect guard still runs first even when inv is unavailable.
    monkeypatch.setenv("PGHOSTADDR", "198.51.100.10")
    rc_guard = o9.main(
        [
            "probe",
            "--disposable-loopback-fixture",
            "--authorize-fixture-db",
            "o9_fixture_01",
            "--dsn-env",
            "INV_O9_DEP_DSN",
            "--out-dir",
            str(tmp_path),
            "--label",
            "guard-first",
        ]
    )
    assert rc_guard == 2
    err_guard = capsys.readouterr().err
    assert err_guard.strip() == "O9 probe failed: non_loopback_target"
    assert "198.51.100.10" not in err_guard and "secretpw99" not in err_guard
    assert create_calls == []
    assert list(tmp_path.iterdir()) == []
    monkeypatch.delenv("PGHOSTADDR", raising=False)

    # 2) Valid loopback target with missing inv -> redacted missing_probe_dependency, exit 2, no receipt.
    rc_dep = o9.main(
        [
            "probe",
            "--disposable-loopback-fixture",
            "--authorize-fixture-db",
            "o9_fixture_01",
            "--dsn-env",
            "INV_O9_DEP_DSN",
            "--out-dir",
            str(tmp_path),
            "--label",
            "missing-inv",
        ]
    )
    assert rc_dep == 2
    captured = capsys.readouterr()
    assert captured.out == ""
    assert captured.err.strip() == "O9 probe failed: missing_probe_dependency"
    assert "inv" not in captured.err
    assert "secretpw99" not in captured.err
    assert "Traceback" not in captured.err
    assert create_calls == []
    assert list(tmp_path.iterdir()) == []

    # 3) Direct Python caller to execute_canonical_disposable_probe also fails before touching engines.
    with pytest.raises(o9.ProbeDependencyError, match="missing_probe_dependency"):
        o9.execute_canonical_disposable_probe(
            owner_engine=None,
            app_engine=None,
            tenant_a=uuid.uuid4(),
            tenant_b=uuid.uuid4(),
            now=T0,
            redactor=o9.ProbeRedactor(),
            provenance=_provenance(),
            dsn_environment="INV_O9_DEP_DSN",
            seed_fn=lambda *_a, **_kw: None,
            observation_fn=lambda *_a, **_kw: None,
            path_fn=lambda *_a, **_kw: "",
            declaration={},
            client_factory=lambda *_a, **_kw: None,
            release_action=ACTION,
            token="unused",
        )

    # 4) Subprocess with inv blocked on sys.meta_path and PYTHONPATH stripped.
    clean_env = {
        k: v
        for k, v in os.environ.items()
        if k not in ("PYTHONPATH", "PGHOSTADDR", "PGSERVICE", "PGSERVICEFILE")
    }
    clean_env["INV_O9_DEP_DSN"] = "postgresql://postgres:secretpw99@127.0.0.1:5432/o9_fixture_01"
    blocker_script = (
        "import importlib.util, pathlib, sys\n"
        "class _BlockInv:\n"
        "    def find_spec(self, fullname, path, target=None):\n"
        "        if fullname == 'inv' or fullname.startswith('inv.'):\n"
        "            raise ModuleNotFoundError(\"No module named 'inv'\")\n"
        "        return None\n"
        "sys.meta_path.insert(0, _BlockInv())\n"
        "p = pathlib.Path('tools/s08_o9_denial_probe_receipt.py').resolve()\n"
        "spec = importlib.util.spec_from_file_location('o9_blocked', p)\n"
        "mod = importlib.util.module_from_spec(spec)\n"
        "sys.modules['o9_blocked'] = mod\n"
        "spec.loader.exec_module(mod)\n"
        "rc = mod.main([\n"
        "    'probe', '--disposable-loopback-fixture',\n"
        "    '--authorize-fixture-db', 'o9_fixture_01',\n"
        "    '--dsn-env', 'INV_O9_DEP_DSN',\n"
        "    '--out-dir', sys.argv[1],\n"
        "    '--label', 'subproc-missing-inv',\n"
        "])\n"
        "raise SystemExit(rc)\n"
    )
    proc = subprocess.run(
        [sys.executable, "-c", blocker_script, str(tmp_path)],
        cwd=o9.REPO_ROOT,
        env=clean_env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 2
    assert proc.stdout == ""
    assert proc.stderr.strip() == "O9 probe failed: missing_probe_dependency"
    assert "inv" not in proc.stderr and "Traceback" not in proc.stderr and "secretpw99" not in proc.stderr
    assert list(tmp_path.iterdir()) == []


def _clean_receipt():
    ctx = _pair_user_and_anon()
    return o9.build_receipt(
        captures=ctx["captures"],
        snapshot=_snapshot(o9.redact_audit_rows(ctx["raw_rows"], redactor=ctx["redactor"])),
        provenance=_provenance(),
        dsn_environment="INV_TEST_DATABASE_URL",
        probe_window=ctx["probe_window"],
    )


def test_schema_2_binds_a_database_clock_upper_bound_of_the_audit_read(tmp_path):
    receipt = _clean_receipt()
    assert receipt["schemaVersion"] == o9.SCHEMA_VERSION == "s08-o9-denial-probe-receipt:2"
    assert receipt["source"]["auditDatabaseUpperBoundAt"] == AUDIT_DB_UPPER_BOUND
    assert o9._binding_payload(receipt)["auditDatabaseUpperBoundAt"] == AUDIT_DB_UPPER_BOUND
    json_path, md_path = o9.write_receipt_pair(receipt, tmp_path, "o9-upper")
    assert AUDIT_DB_UPPER_BOUND in md_path.read_text(encoding="utf-8")
    assert o9.main(["verify", str(json_path)]) == 3

    # An edited bound is caught by the binding; a rebound edit by the shape rules.
    edited = deepcopy(receipt)
    edited["source"]["auditDatabaseUpperBoundAt"] = "2026-10-01T12:00:01.700000Z"
    with pytest.raises(ValueError, match="inputBindingSha256 mismatch"):
        o9.validate_receipt(edited)
    for value, match in (
        ("2026-10-01T12:00:00.999999Z", "precedes source.database.observedAt"),
        ("2026-10-01T12:00:01Z", "six fractional digits"),
        ("2026-10-01T12:00:01.600000+00:00", "six fractional digits"),
        (None, "six fractional digits"),
    ):
        bad = deepcopy(receipt)
        bad["source"]["auditDatabaseUpperBoundAt"] = value
        with pytest.raises(ValueError, match=match):
            o9.validate_receipt(_rebind(bad))
    missing = deepcopy(receipt)
    del missing["source"]["auditDatabaseUpperBoundAt"]
    with pytest.raises(ValueError, match="source"):
        o9.validate_receipt(_rebind(missing))


def test_a_snapshot_without_the_database_upper_bound_cannot_build_a_receipt():
    ctx = _pair_user_and_anon()
    snapshot = _snapshot(o9.redact_audit_rows(ctx["raw_rows"], redactor=ctx["redactor"]))
    del snapshot["auditDatabaseUpperBoundAt"]
    with pytest.raises(ValueError, match="database-clock upper bound"):
        o9.build_receipt(
            captures=ctx["captures"],
            snapshot=snapshot,
            provenance=_provenance(),
            dsn_environment="INV_TEST_DATABASE_URL",
            probe_window=ctx["probe_window"],
        )


def test_schema_1_receipts_still_verify_without_an_upper_bound(tmp_path):
    legacy = deepcopy(_clean_receipt())
    legacy["schemaVersion"] = o9.LEGACY_SCHEMA_VERSION
    del legacy["source"]["auditDatabaseUpperBoundAt"]
    _rebind(legacy)
    assert "auditDatabaseUpperBoundAt" not in o9._binding_payload(legacy)
    o9.validate_receipt(legacy)
    assert "not recorded (schema 1)" in o9.render_markdown(legacy)
    carrying = deepcopy(legacy)
    carrying["source"]["auditDatabaseUpperBoundAt"] = AUDIT_DB_UPPER_BOUND
    with pytest.raises(ValueError, match="source"):
        o9.validate_receipt(_rebind(carrying))
    unknown = deepcopy(legacy)
    unknown["schemaVersion"] = "s08-o9-denial-probe-receipt:3"
    with pytest.raises(ValueError, match="schemaVersion"):
        o9.validate_receipt(_rebind(unknown))
