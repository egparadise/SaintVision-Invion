"""Real PostgreSQL 16.9 integration tests for the standalone S08-DB O9/T6 receipt producer.

Reuses the exact canonical denial audit fixtures from
``tests/integration/test_canonical_denial_audit_real_pg.py`` (revision 38346780)
and ``tests/integration/test_model_release_real_pg.py`` to verify:
1. Live capture of actual HTTP denial responses (403/401, canonical ``traceId``
   and ``traceparent``) and 1:1 matching of expected identities against
   ``public.audit_events`` with unrelated deny & allow traffic present.
2. Fail-closed detection of omissions, non-deny rows on probe traces, duplicate
   audit rows, equal-count trace substitutions, and same-trace identity/detail
   substitutions.
3. Strict redaction (zero raw tokens, ``Idempotency-Key``, ``traceId``,
   ``event_id``, ``tenant_id``, ``actor_id``, ``target_id``, or DSN in output).
4. Audit reader role boundary (refuses ``inv_app`` login) and end-to-end CLI
   ``probe`` + ``verify`` round-trip without touching the shared collector.
"""

from __future__ import annotations

import secrets
import uuid

import psycopg
from psycopg.rows import dict_row
import pytest
from sqlalchemy import text

from saintvision.ids import new_id
from test_canonical_denial_audit_real_pg import (
    AUTH,
    RELEASE_ACTION,
    TOKEN,
    _client,
)
from test_model_release_real_pg import (
    DECLARATION,
    _observation,
    _path,
    _seed,
    _stage,
)
from tools import s08_o9_denial_probe_receipt as o9
from tools.operational_evidence import normalise_dsn


pytestmark = pytest.mark.postgres

CODE_SHA = "50c86aee49df3ebc48073e2b64928957166e7591"


def _clean_provenance() -> dict:
    return {
        "commit_sha": CODE_SHA,
        "branch": "agent/gemini/s08-o9-t6-receipt-50c86aee",
        "working_tree_clean_status": True,
        "content_clean_diff": True,
        "executor": "pytest-real-pg",
    }


def _read_snapshot(owner_engine, redactor: o9.ProbeRedactor, raw_forbidden=()) -> dict:
    dsn = normalise_dsn(owner_engine.url.render_as_string(hide_password=False))
    with psycopg.connect(dsn, row_factory=dict_row) as pconn:
        return o9.read_audit_snapshot(pconn, redactor=redactor, raw_forbidden=raw_forbidden)


def _capture_two_canonical_denials(owner_engine, app_engine, tenant_a, frozen_now, redactor: o9.ProbeRedactor):
    """Send 2 real canonical denials (403 operator + 401 anonymous) and return captures + raw traces."""
    with owner_engine.begin() as conn:
        seeded = _seed(conn, tenant_id=tenant_a, now=frozen_now, project_code="o9-two", role="operator")
    obs = _observation(seeded["project_id"], seeded["model_id"], "1.0.0")
    client = _client(app_engine, tenant_id=tenant_a, user_id=seeded["user_id"], now=frozen_now, observation=obs)

    idem = f"o9-idem-{secrets.token_hex(8)}"
    r1 = client.post(_path(seeded), json=DECLARATION, headers={**AUTH, "Idempotency-Key": idem})
    r2 = client.post(_path(seeded), json=DECLARATION)
    assert r1.status_code == 403 and r2.status_code == 401

    t1 = r1.json()["traceId"]
    t2 = r2.json()["traceId"]
    assert t1 != t2

    c1 = o9.capture_denial_response(
        r1,
        expected=o9.ExpectedDenial(
            case_id="operator-missing-grade",
            http_status=403,
            reason_code="AUTH-0030",
            actor_type="user",
            tenant_id=tenant_a,
            actor_id=seeded["user_id"],
            target_type="project",
            target_id=seeded["project_id"],
            action=RELEASE_ACTION,
        ),
        observed_at=frozen_now,
        redactor=redactor,
        raw_secrets=(TOKEN, idem),
    )
    c2 = o9.capture_denial_response(
        r2,
        expected=o9.ExpectedDenial(
            case_id="anonymous-missing-credential",
            http_status=401,
            reason_code="AUTH-MISSING-CREDENTIAL",
            actor_type="anonymous",
            tenant_id=None,
            actor_id=None,
            target_type="project",
            target_id=seeded["project_id"],
            action=RELEASE_ACTION,
        ),
        observed_at=frozen_now,
        redactor=redactor,
    )
    return seeded, [c1, c2], [t1, t2], [TOKEN, idem, t1, t2, str(tenant_a), seeded["user_id"], seeded["project_id"]]


def test_real_pg_canonical_o9_probe_captures_traces_matches_identities_tolerates_unrelated_and_redacts(
    owner_engine, app_engine, two_tenants, frozen_now, clean_tables, tmp_path
):
    tenant_a, tenant_b = two_tenants
    redactor = o9.ProbeRedactor()
    receipt = o9.execute_canonical_disposable_probe(
        owner_engine=owner_engine,
        app_engine=app_engine,
        tenant_a=tenant_a,
        tenant_b=tenant_b,
        now=frozen_now,
        redactor=redactor,
        provenance=_clean_provenance(),
        dsn_environment="INV_TEST_DATABASE_URL",
        seed_fn=_seed,
        observation_fn=_observation,
        path_fn=_path,
        declaration=DECLARATION,
        client_factory=_client,
        release_action=RELEASE_ACTION,
        token=TOKEN,
        include_unrelated_traffic=True,
    )

    assert receipt["verdict"] == "NOT_OBSERVED"
    assert receipt["acceptanceClaim"] is False
    assert receipt["doneEvidence"] is False
    obs = receipt["observations"]["O9"]
    assert obs["status"] == "RECORDED_ONLY"
    assert obs["probeMatchPassed"] is True
    m = obs["metrics"]
    assert m["capturedProbeCount"] == 6
    assert m["distinctProbeTraceCount"] == 6
    assert m["matchedProbeCount"] == 6
    assert m["omittedProbeCount"] == 0
    assert m["duplicateAuditTraceCount"] == 0
    assert m["duplicateProbeTraceCount"] == 0
    assert m["identityMismatchCount"] == 0
    assert m["detailRedactionViolationCount"] == 0
    assert m["unrelatedDenialAuditCount"] == 1
    assert m["unrelatedNonDenyAuditCount"] == 1
    assert m["equalCountSubstitutionDetected"] is False

    # Every seeded model version stayed in draft (no unauthorized mutation).
    with owner_engine.connect() as conn:
        stages = {row[0] for row in conn.execute(text("SELECT stage FROM model_versions")).fetchall()}
    assert stages == {"draft"}

    json_path, md_path = o9.write_receipt_pair(receipt, tmp_path, "o9-real-pg-clean", redactor=redactor)
    json_text = json_path.read_text(encoding="utf-8")
    md_text = md_path.read_text(encoding="utf-8")
    redactor.assert_redacted(json_text)
    redactor.assert_redacted(md_text)
    assert TOKEN not in json_text and TOKEN not in md_text
    assert str(tenant_a) not in json_text and str(tenant_b) not in json_text
    assert o9.main(["verify", str(json_path)]) == 3


def test_real_pg_omission_and_allow_on_probe_trace_fail_closed(
    owner_engine, app_engine, two_tenants, frozen_now, clean_tables
):
    tenant_a, _ = two_tenants
    redactor = o9.ProbeRedactor()
    seeded, captures, (t1, t2), raw_forbidden = _capture_two_canonical_denials(
        owner_engine, app_engine, tenant_a, frozen_now, redactor
    )
    assert _stage(owner_engine, seeded["version_id"]) == "draft"

    # Delete probe 2's deny row -> omission.
    with owner_engine.begin() as conn:
        conn.execute(text("DELETE FROM public.audit_events WHERE trace_id = :t"), {"t": t2})

    omitted_receipt = o9.build_receipt(
        captures=captures,
        snapshot=_read_snapshot(owner_engine, redactor, raw_forbidden),
        provenance=_clean_provenance(),
        dsn_environment="INV_TEST_DATABASE_URL",
    )
    assert omitted_receipt["verdict"] == "FAIL"
    obs = omitted_receipt["observations"]["O9"]
    assert obs["status"] == "MEASURED_FAIL"
    assert obs["metrics"]["matchedProbeCount"] == 1
    assert obs["metrics"]["omittedProbeCount"] == 1
    assert obs["cases"][1]["status"] == "OMITTED"

    # Insert an outcome='allow' row on the exact omitted trace_id -> STILL fails closed as OMITTED.
    with owner_engine.begin() as conn:
        conn.execute(
            text(
                "INSERT INTO public.audit_events "
                "(event_id, occurred_at, tenant_id, actor_type, actor_id, action, outcome, "
                " reason_code, trace_id, target_type, target_id, detail) "
                "VALUES (:eid, :now, NULL, 'anonymous', NULL, :act, 'allow', 'AUTH-MISSING-CREDENTIAL', :tr, 'project', :pid, '{}'::jsonb)"
            ),
            {
                "eid": new_id("audit_event"),
                "now": frozen_now,
                "act": RELEASE_ACTION,
                "tr": t2,
                "pid": seeded["project_id"],
            },
        )

    allow_receipt = o9.build_receipt(
        captures=captures,
        snapshot=_read_snapshot(owner_engine, redactor, raw_forbidden),
        provenance=_clean_provenance(),
        dsn_environment="INV_TEST_DATABASE_URL",
    )
    assert allow_receipt["verdict"] == "FAIL"
    assert allow_receipt["observations"]["O9"]["metrics"]["omittedProbeCount"] == 1
    assert allow_receipt["observations"]["O9"]["metrics"]["nonDenyRowsOnProbeTraceCount"] == 1
    assert allow_receipt["observations"]["O9"]["cases"][1]["status"] == "OMITTED"


def test_real_pg_duplicate_audit_rows_on_probe_trace_fail_closed(
    owner_engine, app_engine, two_tenants, frozen_now, clean_tables
):
    tenant_a, _ = two_tenants
    redactor = o9.ProbeRedactor()
    seeded, captures, (t1, _t2), raw_forbidden = _capture_two_canonical_denials(
        owner_engine, app_engine, tenant_a, frozen_now, redactor
    )
    # Duplicate the deny row for t1.
    with owner_engine.begin() as conn:
        conn.execute(
            text(
                "INSERT INTO public.audit_events "
                "(event_id, occurred_at, tenant_id, actor_type, actor_id, action, outcome, "
                " reason_code, trace_id, target_type, target_id, detail) "
                "VALUES (:eid, :now, :t, 'user', :u, :act, 'deny', 'AUTH-0030', :tr, 'project', :p, '{}'::jsonb)"
            ),
            {
                "eid": new_id("audit_event"),
                "now": frozen_now,
                "t": tenant_a,
                "u": seeded["user_id"],
                "act": RELEASE_ACTION,
                "tr": t1,
                "p": seeded["project_id"],
            },
        )

    receipt = o9.build_receipt(
        captures=captures,
        snapshot=_read_snapshot(owner_engine, redactor, raw_forbidden),
        provenance=_clean_provenance(),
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


def test_real_pg_equal_count_trace_substitution_fails_closed(
    owner_engine, app_engine, two_tenants, frozen_now, clean_tables
):
    tenant_a, _ = two_tenants
    redactor = o9.ProbeRedactor()
    seeded, captures, (_t1, t2), raw_forbidden = _capture_two_canonical_denials(
        owner_engine, app_engine, tenant_a, frozen_now, redactor
    )
    # Replace t2's deny row with an otherwise identical deny row under an unrelated traceId
    # (exact same total deny row count: 2 == 2).
    substitute_trace = secrets.token_hex(16)
    with owner_engine.begin() as conn:
        conn.execute(text("DELETE FROM public.audit_events WHERE trace_id = :tr"), {"tr": t2})
        conn.execute(
            text(
                "INSERT INTO public.audit_events "
                "(event_id, occurred_at, tenant_id, actor_type, actor_id, action, outcome, "
                " reason_code, trace_id, target_type, target_id, detail) "
                "VALUES (:eid, :now, NULL, 'anonymous', NULL, :act, 'deny', 'AUTH-MISSING-CREDENTIAL', :tr, 'project', :p, '{}'::jsonb)"
            ),
            {
                "eid": new_id("audit_event"),
                "now": frozen_now,
                "act": RELEASE_ACTION,
                "tr": substitute_trace,
                "p": seeded["project_id"],
            },
        )

    receipt = o9.build_receipt(
        captures=captures,
        snapshot=_read_snapshot(owner_engine, redactor, [*raw_forbidden, substitute_trace]),
        provenance=_clean_provenance(),
        dsn_environment="INV_TEST_DATABASE_URL",
    )
    assert receipt["verdict"] == "FAIL"
    m = receipt["observations"]["O9"]["metrics"]
    assert m["capturedProbeCount"] == 2
    assert m["auditDenyRowCount"] == 2
    assert m["omittedProbeCount"] == 1
    assert m["unrelatedDenialAuditCount"] == 1
    assert m["equalCountSubstitutionDetected"] is True


def test_real_pg_same_trace_identity_and_detail_substitution_fails_closed(
    owner_engine, app_engine, two_tenants, frozen_now, clean_tables
):
    tenant_a, tenant_b = two_tenants
    redactor = o9.ProbeRedactor()
    _seeded, captures, (t1, t2), raw_forbidden = _capture_two_canonical_denials(
        owner_engine, app_engine, tenant_a, frozen_now, redactor
    )
    # Keep exact traceIds and count, but tamper tenant_id on t1 and inject detail on t2.
    with owner_engine.begin() as conn:
        conn.execute(
            text("UPDATE public.audit_events SET tenant_id = :tb WHERE trace_id = :tr"),
            {"tb": tenant_b, "tr": t1},
        )
        conn.execute(
            text("UPDATE public.audit_events SET detail = '{\"rawToken\": \"leaked\"}'::jsonb WHERE trace_id = :tr"),
            {"tr": t2},
        )

    receipt = o9.build_receipt(
        captures=captures,
        snapshot=_read_snapshot(owner_engine, redactor, [*raw_forbidden, str(tenant_b)]),
        provenance=_clean_provenance(),
        dsn_environment="INV_TEST_DATABASE_URL",
    )
    assert receipt["verdict"] == "FAIL"
    obs = receipt["observations"]["O9"]
    assert obs["status"] == "MEASURED_FAIL"
    assert obs["metrics"]["identityMismatchCount"] == 1
    assert obs["metrics"]["detailRedactionViolationCount"] == 1
    assert obs["cases"][0]["status"] == "IDENTITY_MISMATCH"
    assert obs["cases"][0]["mismatchFields"] == ["tenant"]
    assert obs["cases"][1]["status"] == "IDENTITY_MISMATCH"
    assert obs["cases"][1]["mismatchFields"] == ["detailNotEmpty"]


def test_real_pg_reader_refuses_inv_app_role(app_engine, clean_tables):
    redactor = o9.ProbeRedactor()
    app_dsn = normalise_dsn(app_engine.url.render_as_string(hide_password=False))
    with psycopg.connect(app_dsn, row_factory=dict_row) as pconn:
        with pytest.raises(PermissionError, match="inv_app"):
            o9.read_audit_snapshot(pconn, redactor=redactor)


def test_real_pg_cli_probe_and_verify_roundtrip(
    owner_engine, database_url, clean_tables, tmp_path, monkeypatch
):
    monkeypatch.setenv("INV_O9_TEST_OWNER_DSN", database_url)
    monkeypatch.setattr(o9, "_collect_provenance_at_root", lambda executor: _clean_provenance())

    rc = o9.main(
        [
            "probe",
            "--disposable-loopback-fixture",
            "--dsn-env",
            "INV_O9_TEST_OWNER_DSN",
            "--out-dir",
            str(tmp_path),
            "--label",
            "o9-cli-roundtrip",
            "--executor",
            "pytest-cli",
        ]
    )
    assert rc == 3
    json_path = tmp_path / "o9-cli-roundtrip.json"
    md_path = tmp_path / "o9-cli-roundtrip.md"
    assert json_path.exists() and md_path.exists()

    # Verify subcommand accepts written receipt with exit 3 (RECORDED_ONLY, never 0).
    assert o9.main(["verify", str(json_path)]) == 3

    # Refuses overwrite on same label.
    assert (
        o9.main(
            [
                "probe",
                "--disposable-loopback-fixture",
                "--dsn-env",
                "INV_O9_TEST_OWNER_DSN",
                "--out-dir",
                str(tmp_path),
                "--label",
                "o9-cli-roundtrip",
            ]
        )
        == 2
    )
