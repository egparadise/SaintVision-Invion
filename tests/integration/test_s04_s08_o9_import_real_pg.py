"""Real PostgreSQL: the S04/S08 collector imports one original disposable O9 receipt.

The receipt comes from the reviewed producer's canonical disposable probe on
the session's own loopback test database.  The collector then reads the same
database through its normal CLI.  C1 is taken from the collector's snapshot:
the canonical probe seeds no ``run_attempts``, so without extra rows the C1
half is not exercised.  Operational O9 stays NOT_REGISTERED in every case.
"""

from __future__ import annotations

from copy import deepcopy
import datetime as dt
import json
import uuid

import pytest
from sqlalchemy import text

from saintvision.ids import new_id
from test_canonical_denial_audit_real_pg import RELEASE_ACTION, TOKEN, _client
from test_model_release_real_pg import DECLARATION, _observation, _path, _seed
from tools import collect_s04_s08_operational_evidence as collector
from tools import s08_o9_denial_probe_receipt as o9

pytestmark = pytest.mark.postgres

PROBE_COMMIT = "50c86aee49df3ebc48073e2b64928957166e7591"


@pytest.fixture(autouse=True)
def _cleanup_after_each_test(app_engine, owner_engine, clean_tables):
    """Truncate before (via ``clean_tables``) and again after every test here.

    The probe seeds tenants, projects, model versions and audit rows.  The
    kernel-owned, unmapped ``inv.model_version_measurements`` rows are not
    reached by the mapped-table CASCADE, so they are truncated explicitly.
    """
    from saintvision.db import models  # noqa: F401  (registers the tables)
    from saintvision.db.base import Base

    try:
        yield
    finally:
        app_engine.dispose()
        tables = [table.name for table in Base.metadata.sorted_tables]
        with owner_engine.begin() as connection:
            # public.model_versions references the measurements, so both go in
            # one statement.
            if connection.execute(
                text("SELECT to_regclass('inv.model_version_measurements') IS NOT NULL")
            ).scalar():
                tables.append("inv.model_version_measurements")
            connection.execute(text(f"TRUNCATE {', '.join(tables)} CASCADE"))


def _provenance():
    return {
        "commit_sha": PROBE_COMMIT,
        "branch": "agent/claude/o9-import-683d2304",
        "working_tree_clean_status": True,
        "content_clean_diff": True,
        "executor": "pytest-real-pg",
    }


def _probe(owner_engine, app_engine, two_tenants, frozen_now, tmp_path, label="probe", **options):
    tenant_a, tenant_b = two_tenants
    redactor = o9.ProbeRedactor()
    receipt = o9.execute_canonical_disposable_probe(
        owner_engine=owner_engine,
        app_engine=app_engine,
        tenant_a=tenant_a,
        tenant_b=tenant_b,
        now=frozen_now,
        redactor=redactor,
        provenance=_provenance(),
        dsn_environment="INV_TEST_DATABASE_URL",
        seed_fn=_seed,
        observation_fn=_observation,
        path_fn=_path,
        declaration=DECLARATION,
        client_factory=_client,
        release_action=RELEASE_ACTION,
        token=TOKEN,
        include_unrelated_traffic=options.get("include_unrelated_traffic", True),
    )
    json_path, _ = o9.write_receipt_pair(receipt, tmp_path / "o9", label, redactor=redactor)
    return receipt, json_path


def _o9_args(receipt, path, **overrides):
    probe = receipt["source"]["probeWindow"]
    audit = receipt["source"]["auditSnapshotWindow"]
    options = {
        "--o9-receipt": str(path),
        "--o9-audit-start": audit["startedAt"],
        "--o9-audit-end": audit["finishedAt"],
        "--o9-probe-start": probe["startedAt"],
        "--o9-probe-end": probe["finishedAt"],
    }
    options.update(overrides)
    args = []
    for key, value in options.items():
        if value is not None:
            args += [key, value]
    return args


def _o9_pair(receipt):
    probe = receipt["source"]["probeWindow"]
    audit = receipt["source"]["auditSnapshotWindow"]
    return collector.O9Import(
        receipt, audit["startedAt"], audit["finishedAt"], probe["startedAt"], probe["finishedAt"]
    )


def _run(database_url, monkeypatch, tmp_path, label, extra):
    from test_s08_o8_record_only_real_pg import _provenance as collector_provenance

    monkeypatch.setenv("INV_TEST_DATABASE_URL", database_url)
    monkeypatch.setattr(collector, "_collect_provenance_at_root", lambda _: collector_provenance())
    argv = ["--dsn-env", "INV_TEST_DATABASE_URL", "--out-dir", str(tmp_path / "out"),
            "--label", label, *extra]
    code = collector.main(argv)
    path = tmp_path / "out" / f"{label}.json"
    return code, (json.loads(path.read_text(encoding="utf-8")) if path.exists() else None)


def _seed_attempt(owner_engine, *, approved):
    """One core run attempt in its own tenant: C1-clean when approved, else a violation."""
    now = dt.datetime.now(dt.timezone.utc)
    tenant = uuid.uuid4()
    user, project = new_id("user"), new_id("project")
    workspace, workload, run = new_id("workspace"), new_id("workload"), new_id("run")
    digest = "a" * 64
    statements = [
        ("INSERT INTO tenants(tenant_id,slug,display_name,created_at) "
         "VALUES (:tenant,:slug,'O9 import',:now)"),
        ("INSERT INTO users(user_id,tenant_id,external_subject,display_name,status,created_at,updated_at,version) "
         "VALUES (:user,:tenant,'o9-import-subject','O9 import','active',:now,:now,1)"),
        ("INSERT INTO projects(project_id,tenant_id,code,display_name,status,created_at,version) "
         "VALUES (:project,:tenant,:code,'O9 import','active',:now,1)"),
        ("INSERT INTO workspaces(workspace_id,tenant_id,project_id,name,status,created_by_user_id,created_at,version) "
         "VALUES (:workspace,:tenant,:project,'o9-import','ready',:user,:now,1)"),
        ("INSERT INTO workloads(workload_id,tenant_id,project_id,kind,objective,spec,spec_sha256,contract_version,created_by_user_id,created_at,version) "
         "VALUES (:workload,:tenant,:project,'batch','o9-import','{}'::jsonb,:digest,'1.0.0',:user,:now,1)"),
        ("INSERT INTO runs(run_id,tenant_id,workload_id,workspace_id,state,requested_by_user_id,attempt_count,retry_budget,created_at,version) "
         "VALUES (:run,:tenant,:workload,:workspace,'running',:user,1,2,:created,1)"),
    ]
    if approved:
        statements.append(
            "INSERT INTO approvals(approval_id,tenant_id,run_id,subject_sha256,decision,risk_level,scope,decided_by_user_id,decided_at,expires_at) "
            "VALUES (:approval,:tenant,:run,:digest,'approved',1,'{}'::jsonb,:user,:decided,:expires)"
        )
    statements.append(
        "INSERT INTO run_attempts(attempt_id,tenant_id,run_id,attempt_number,placement_snapshot,started_at) "
        "VALUES (:attempt,:tenant,:run,1,'{}'::jsonb,:now)"
    )
    values = {
        "tenant": tenant, "slug": "o9-import-" + uuid.uuid4().hex[:12], "now": now,
        "user": user, "project": project, "code": "o9-" + uuid.uuid4().hex[:12],
        "workspace": workspace, "workload": workload, "digest": digest, "run": run,
        "created": now - dt.timedelta(minutes=2), "approval": new_id("approval"),
        "decided": now - dt.timedelta(minutes=1), "expires": now + dt.timedelta(minutes=5),
        "attempt": new_id("attempt"),
    }
    with owner_engine.begin() as connection:
        for statement in statements:
            connection.execute(text(statement), values)


def _assert_bound(evidence, receipt):
    binding = evidence["source"]["o9Import"]
    assert evidence["schemaVersion"] == collector.O9_IMPORT_VERSION
    assert evidence["acceptanceClaim"] is False
    assert binding["receiptBindingSha256"] == receipt["source"]["inputBindingSha256"]
    assert binding["producerSha256"] == collector.REVIEWED_O9_PRODUCER_SHA256
    assert binding["auditSnapshotWindow"] == receipt["source"]["auditSnapshotWindow"]
    assert binding["probeWindow"] == receipt["source"]["probeWindow"]
    for key in collector.O9_DATABASE_KEYS:
        assert evidence["source"]["database"][key] == receipt["source"]["database"][key]
    assert evidence["source"]["snapshotLowerBoundAt"] >= receipt["source"]["auditSnapshotWindow"]["finishedAt"]
    row = evidence["observations"]["O9"]
    assert row["recordOnly"] is True and row["operationalStatus"] == "NOT_REGISTERED"
    assert row["status"] != "MEASURED_PASS"
    assert row["reason"].endswith("operational O9 remains NOT_REGISTERED")


def test_o9_import_without_core_attempts_is_not_observed(
    owner_engine, app_engine, two_tenants, frozen_now, database_url, tmp_path, monkeypatch
):
    receipt, path = _probe(owner_engine, app_engine, two_tenants, frozen_now, tmp_path)
    assert receipt["observations"]["O9"]["status"] == "RECORDED_ONLY"
    code, evidence = _run(database_url, monkeypatch, tmp_path, "absent", _o9_args(receipt, path))
    assert code == 3
    _assert_bound(evidence, receipt)
    row = evidence["observations"]["O9"]
    assert evidence["observations"]["O3"]["status"] == "NOT_OBSERVED"
    assert (row["status"], row["receiptStatus"], evidence["verdict"]) == (
        "NOT_OBSERVED", "RECORDED_ONLY", "NOT_OBSERVED")
    assert row["c1"] == {"status": "NOT_OBSERVED", "attemptCount": 0, "violationCount": 0}
    assert "C1 was not exercised" in row["reason"]
    assert row["metrics"]["matchedProbeCount"] == 6
    collector.validate_evidence(evidence, o9_import=_o9_pair(receipt))
    markdown = (tmp_path / "out/absent.md").read_text(encoding="utf-8")
    assert "Operational O9 remains NOT_REGISTERED" in markdown
    published = (tmp_path / "out/absent.json").read_text(encoding="utf-8")
    assert str(two_tenants[0]) not in published and TOKEN not in published


@pytest.mark.parametrize("approved,status,code", [(True, "RECORDED_ONLY", 3), (False, "MEASURED_FAIL", 1)])
def test_o9_import_carries_the_same_snapshot_c1(
    approved, status, code,
    owner_engine, app_engine, two_tenants, frozen_now, database_url, tmp_path, monkeypatch,
):
    receipt, path = _probe(owner_engine, app_engine, two_tenants, frozen_now, tmp_path)
    # Written after the receipt's audit snapshot, read in the collector's.
    _seed_attempt(owner_engine, approved=approved)
    code_, evidence = _run(database_url, monkeypatch, tmp_path, "c1", _o9_args(receipt, path))
    assert code_ == code
    _assert_bound(evidence, receipt)
    row = evidence["observations"]["O9"]
    assert row["status"] == status
    assert row["c1"] == {
        "status": evidence["observations"]["O3"]["status"],
        "attemptCount": 1,
        "violationCount": 0 if approved else 1,
    }
    assert evidence["verdict"] == ("NOT_OBSERVED" if approved else "FAIL")
    collector.validate_evidence(evidence, o9_import=_o9_pair(receipt))


def test_o9_import_preserves_a_measured_probe_failure(
    owner_engine, app_engine, two_tenants, frozen_now, database_url, tmp_path, monkeypatch
):
    from saintvision.api import app as sv_app

    def _broken_audit_writer(*_args, **_kwargs):
        raise RuntimeError("simulated audit sink outage")

    with monkeypatch.context() as patch:
        patch.setattr(sv_app, "record_denial_out_of_band", _broken_audit_writer)
        receipt, path = _probe(
            owner_engine, app_engine, two_tenants, frozen_now, tmp_path,
            include_unrelated_traffic=False,
        )
    assert receipt["observations"]["O9"]["status"] == "MEASURED_FAIL"
    _seed_attempt(owner_engine, approved=True)
    code, evidence = _run(database_url, monkeypatch, tmp_path, "fail", _o9_args(receipt, path))
    assert (code, evidence["verdict"]) == (1, "FAIL")
    _assert_bound(evidence, receipt)
    row = evidence["observations"]["O9"]
    assert (row["status"], row["receiptStatus"], row["probeMatchPassed"]) == (
        "MEASURED_FAIL", "MEASURED_FAIL", False)
    assert receipt["observations"]["O9"]["reason"] in row["reason"]
    assert evidence["observations"]["O3"]["status"] == "RECORDED_ONLY"
    collector.validate_evidence(evidence, o9_import=_o9_pair(receipt))


def test_o9_import_rejected_before_publication(
    owner_engine, app_engine, two_tenants, frozen_now, database_url, tmp_path, monkeypatch
):
    receipt, path = _probe(owner_engine, app_engine, two_tenants, frozen_now, tmp_path)
    audit_end = receipt["source"]["auditSnapshotWindow"]["finishedAt"]
    shifted = audit_end[:-2] + ("1Z" if audit_end[-2] != "1" else "2Z")
    other = deepcopy(receipt)
    other["provenance"]["collectorSha256"] = "0" * 64
    other["source"]["inputBindingSha256"] = o9.input_binding_sha256(o9._binding_payload(other))
    other_path = tmp_path / "other.json"
    other_path.write_text(json.dumps(other), encoding="utf-8")
    for label, args in (
        ("window", _o9_args(receipt, path, **{"--o9-audit-end": shifted})),
        ("probe", _o9_args(receipt, path, **{"--o9-probe-start": None, "--o9-probe-end": None})),
        ("producer", _o9_args(other, other_path)),
    ):
        code, evidence = _run(database_url, monkeypatch, tmp_path, label, args)
        assert (code, evidence) == (2, None), label
    assert not (tmp_path / "out").exists()


def test_o9_import_with_o8_and_o6_imports(
    bound_reader, owner_engine, app_engine, two_tenants, frozen_now, database_url, tmp_path,
    monkeypatch,
):
    from test_o6_failure_journal import clock
    from test_s08_o8_record_only_real_pg import _capture
    from tools import collect_o6_window as o6
    from tools import compare_s08_o8_record_only as o8

    _, reader = bound_reader
    tenant = two_tenants[0]
    start = _capture(database_url, "start", "o9-mixed-start")
    receipt, path = _probe(owner_engine, app_engine, two_tenants, frozen_now, tmp_path)
    lo = hi = clock(owner_engine)
    o6_receipt = o6.capture(
        database=reader.url.database, tenant=tenant, start=o6.utc(lo), end=o6.utc(hi),
        include_start=True,
    )
    o6_path, _ = o6.publish(o6_receipt, tmp_path / "o6", "now")
    end = _capture(database_url, "end", "o9-mixed-end")
    for capture in (start, end):
        o8.write_capture(capture, tmp_path / capture["endpoint"])
    o8_args = [
        "--o8-start-capture", str(tmp_path / "start"),
        "--o8-end-capture", str(tmp_path / "end"),
        "--o8-window-start", start["snapshotTakenAt"],
        "--o8-window-end", end["snapshotTakenAt"],
    ]
    window = o6_receipt["window"]
    o6_args = [
        "--o6-receipt", str(o6_path), "--o6-tenant", str(tenant),
        "--o6-window-start", window["start"], "--o6-window-end", window["end"],
        "--o6-left", "included",
    ]
    code, evidence = _run(database_url, monkeypatch, tmp_path, "mixed",
                          [*o8_args, *o6_args, *_o9_args(receipt, path)])
    assert code == 3
    _assert_bound(evidence, receipt)
    assert evidence["observations"]["O9"]["status"] == "NOT_OBSERVED"
    assert evidence["observations"]["O6"]["status"] == "RECORDED_ONLY"
    assert evidence["observations"]["O8"]["status"] == "RECORDED_ONLY"
    assert {"o6Import", "o8Import", "o9Import"} <= set(evidence["source"])
    pair8 = collector.O8Import(start, end, start["snapshotTakenAt"], end["snapshotTakenAt"])
    pair6 = collector.O6Import(o6_receipt, str(tenant), window["start"], window["end"], True)
    pair9 = _o9_pair(receipt)
    collector.validate_evidence(evidence, o8_import=pair8, o6_import=pair6, o9_import=pair9)
    for kwargs in (
        {"o8_import": pair8, "o6_import": pair6},
        {"o8_import": pair8, "o9_import": pair9},
        {"o6_import": pair6, "o9_import": pair9},
    ):
        with pytest.raises(ValueError):
            collector.validate_evidence(evidence, **kwargs)


# Fixtures shared with the O6 receipt suites (imported for pytest discovery).
from test_o6_failure_journal import access  # noqa: E402,F401
from test_o6_window_receipt import bound_reader  # noqa: E402,F401
