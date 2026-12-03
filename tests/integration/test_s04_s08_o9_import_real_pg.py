"""Real PostgreSQL: the S04/S08 collector imports one original disposable O9 receipt.

The receipt comes from the reviewed producer's canonical disposable probe,
called directly on the session's disposable test database; the standalone
CLI's loopback peer guard is not exercised here and none of these cases claims
loopback collection.  The collector then reads the same database through its
normal CLI.  C1 is taken from the collector's snapshot: the canonical probe
seeds no ``run_attempts``, so without extra rows the C1 half is not exercised.
Operational O9 stays NOT_REGISTERED in every case.

Only ``test_o9_import_with_o8_and_o6_imports`` needs a runner-local PostgreSQL
reached by a numeric loopback address: its O6 receipt is captured through the
O6 producer, which refuses any reader DSN that is not an explicit numeric
loopback host and port and checks the connected peer.

The chronology controls read the audit snapshot through an independently bound
reader login (LOGIN BYPASSRLS, SELECT on ``public.audit_events`` and
``public.alembic_version``, EXECUTE on ``pg_control_system()``), so the owner
connection must be allowed to create such a role.
"""

from __future__ import annotations

from copy import deepcopy
import datetime as dt
import json
import uuid

import pytest
import psycopg
from psycopg.rows import dict_row
from sqlalchemy import text
from sqlalchemy.engine import make_url

from saintvision.ids import new_id
from test_canonical_denial_audit_real_pg import RELEASE_ACTION, TOKEN, _client
from test_model_release_real_pg import DECLARATION, _observation, _path, _seed
from tools import collect_s04_s08_operational_evidence as collector
from tools import s08_o9_denial_probe_receipt as o9
from tools.operational_evidence import normalise_dsn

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


@pytest.fixture
def independent_reader(owner_engine, database_url):
    """A dedicated audit-reader login, bound only for this test and dropped after it."""
    login = "o9_reader_" + uuid.uuid4().hex[:16]
    password = uuid.uuid4().hex
    with owner_engine.begin() as c:
        c.exec_driver_sql(f"CREATE ROLE {login} LOGIN BYPASSRLS PASSWORD '{password}'")
        c.exec_driver_sql(
            f'GRANT CONNECT ON DATABASE "{make_url(database_url).database}" TO {login}'
        )
        c.exec_driver_sql(f"GRANT USAGE ON SCHEMA public TO {login}")
        c.exec_driver_sql(f"GRANT SELECT ON public.audit_events, public.alembic_version TO {login}")
        c.exec_driver_sql(f"GRANT EXECUTE ON FUNCTION pg_catalog.pg_control_system() TO {login}")
    url = make_url(database_url).set(username=login, password=password)
    try:
        yield normalise_dsn(url.render_as_string(hide_password=False))
    finally:
        with owner_engine.begin() as c:
            c.exec_driver_sql(f"DROP OWNED BY {login}")
            c.exec_driver_sql(f"DROP ROLE {login}")


def _db_now(owner_engine):
    with owner_engine.connect() as c:
        return c.execute(text("SELECT clock_timestamp()")).scalar()


def _audit_read(reader_dsn, host_offset):
    """One audit snapshot through the independent reader, with a skewed host clock."""
    skewed = lambda: dt.datetime.now(dt.timezone.utc) + host_offset  # noqa: E731
    with psycopg.connect(reader_dsn, row_factory=dict_row) as conn:
        snapshot = o9.read_audit_snapshot(conn, redactor=o9.ProbeRedactor(), wall_clock=skewed)
    assert snapshot["reader"] == {"isSuperuser": False, "bypassRls": True, "appRoleMember": False}
    return snapshot


def _no_probe_receipt(snapshot):
    receipt = o9.build_receipt(
        captures=[], snapshot=snapshot, provenance=_provenance(),
        dsn_environment="INV_TEST_DATABASE_URL",
    )
    window = receipt["source"]["auditSnapshotWindow"]
    return receipt, collector.O9Import(receipt, window["startedAt"], window["finishedAt"])


def _build9(database, pair):
    from test_s08_o8_record_only_real_pg import _provenance as collector_provenance

    return collector.build_evidence(
        database=database, provenance=collector_provenance(),
        source_env="INV_TEST_DATABASE_URL", o9_import=pair,
    )


def test_o9_import_refuses_a_same_second_later_audit_read_with_the_host_clock_behind(
    owner_engine, independent_reader, database_url, tmp_path
):
    # Collector snapshot first, then the audit read in the same database second,
    # with the producer host clock one second behind: the host window and the
    # whole-second observedAt both appear to precede the collector lower bound.
    for _ in range(20):
        while _db_now(owner_engine).microsecond > 300_000:
            pass
        early = collector.collect_database(database_url)
        snapshot = _audit_read(independent_reader, -dt.timedelta(seconds=1))
        bound = early["snapshotLowerBoundAt"]
        upper = snapshot["auditDatabaseUpperBoundAt"]
        if upper[:19] == bound[:19] and snapshot["database"]["observedAt"] == bound[:19] + "Z":
            break
    else:
        pytest.fail("could not place the audit read in the collector's lower-bound second")
    assert upper > bound
    assert snapshot["auditSnapshotWindow"]["finishedAt"] < bound
    receipt, pair = _no_probe_receipt(snapshot)
    with pytest.raises(ValueError, match="did not finish before the collector snapshot lower bound"):
        _build9(early, pair)
    # Independent reassembly: evidence built against a genuinely later snapshot,
    # with the earlier snapshot's own fields substituted, is refused by
    # validate and write before anything is published.
    later = collector.collect_database(database_url)
    evidence = _build9(later, pair)
    for key in ("snapshotLowerBoundAt", "sourceStartedAt", "sourceFinishedAt"):
        evidence["source"][key] = early[key]
    evidence["source"]["database"] = early["identity"]
    evidence["source"]["inputBindingSha256"] = collector._input_digest(evidence)
    with pytest.raises(ValueError, match="did not finish before the collector snapshot"):
        collector.validate_evidence(evidence, o9_import=pair)
    with pytest.raises(ValueError, match="did not finish before the collector snapshot"):
        collector.write_evidence(evidence, tmp_path / "out", "later", o9_import=pair)
    assert not (tmp_path / "out").exists()


def test_o9_import_accepts_an_earlier_audit_read_with_the_host_clock_ahead(
    owner_engine, independent_reader, database_url, tmp_path, monkeypatch
):
    # Host clock an hour ahead: its audit window ends after the collector lower
    # bound, but the database clock orders the read first.
    snapshot = _audit_read(independent_reader, dt.timedelta(hours=1))
    receipt, pair = _no_probe_receipt(snapshot)
    json_path, _ = o9.write_receipt_pair(receipt, tmp_path / "o9", "ahead")
    window = receipt["source"]["auditSnapshotWindow"]
    args = ["--o9-receipt", str(json_path), "--o9-audit-start", window["startedAt"],
            "--o9-audit-end", window["finishedAt"]]
    code, evidence = _run(database_url, monkeypatch, tmp_path, "ahead", args)
    assert code == 3
    bound = evidence["source"]["snapshotLowerBoundAt"]
    assert receipt["source"]["auditDatabaseUpperBoundAt"] < bound < window["finishedAt"]
    assert evidence["source"]["o9Import"]["auditDatabaseUpperBoundAt"] == (
        receipt["source"]["auditDatabaseUpperBoundAt"]
    )
    assert evidence["observations"]["O9"]["status"] == "NOT_OBSERVED"
    assert evidence["observations"]["O9"]["operationalStatus"] == "NOT_REGISTERED"
    collector.validate_evidence(evidence, o9_import=pair)
    assert collector.write_evidence(evidence, tmp_path / "again", "ahead", o9_import=pair)


# Fixtures shared with the O6 receipt suites (imported for pytest discovery).
from test_o6_failure_journal import access  # noqa: E402,F401
from test_o6_window_receipt import bound_reader  # noqa: E402,F401
