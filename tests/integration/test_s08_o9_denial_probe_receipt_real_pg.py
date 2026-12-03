"""Real PostgreSQL 16.9 integration tests for the standalone S08-DB O9/T6 receipt producer.

Reuses the exact canonical denial audit fixtures from
``tests/integration/test_canonical_denial_audit_real_pg.py`` (revision 38346780)
and ``tests/integration/test_model_release_real_pg.py`` to verify:
1. Live capture of actual HTTP denial responses (403/401, canonical ``traceId``
   and ``traceparent``), real response timing inside ``source.probeWindow``
   separated from ``source.auditSnapshotWindow``, and 1:1 matching of expected
   identities against ``public.audit_events`` with unrelated deny & allow
   traffic present.
2. Fail-closed detection of omissions, non-deny rows on probe traces, duplicate
   audit rows, equal-count trace substitutions, and same-trace identity/detail
   substitutions.
3. Held review controls against a genuine real-PG receipt: contradictory
   ``capturedHttpStatus=200`` and unknown ``source.database`` fields are
   refused with zero files written even after recomputing ``inputBindingSha256``.
4. Strict redaction, ``inv_app`` reader rejection, pre-connection/pre-write
   disposable loopback authorization, and end-to-end CLI ``probe`` + ``verify``
   round-trip without touching the shared collector.
"""

from __future__ import annotations

from contextlib import contextmanager
from copy import deepcopy
import datetime as dt
import json
import os
import secrets
import subprocess
import sys
import uuid

import psycopg
from psycopg.rows import dict_row
import pytest
from sqlalchemy import text
from sqlalchemy.engine import make_url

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
from tools.operational_evidence import input_binding_sha256, normalise_dsn, parse_timestamp


pytestmark = pytest.mark.postgres

CODE_SHA = "50c86aee49df3ebc48073e2b64928957166e7591"


def _o9_fixture_table_names() -> list[str]:
    from saintvision.db import models  # noqa: F401  (registers all public tables)
    from saintvision.db.base import Base

    return [t.name for t in Base.metadata.sorted_tables]


def _truncate_o9_fixture_tables(owner_engine, app_engine=None) -> None:
    """Truncate every ORM-registered public table so O9 tests leave zero rows behind."""
    if app_engine is not None:
        app_engine.dispose()
    tables = _o9_fixture_table_names()
    with owner_engine.begin() as connection:
        connection.execute(text(f"TRUNCATE {', '.join(tables)} CASCADE"))


@contextmanager
def _o9_fixture_cleanup(owner_engine, app_engine=None):
    """Guarantee clean fixture state before and after an O9 real-PG test (success or failure)."""
    _truncate_o9_fixture_tables(owner_engine, app_engine)
    try:
        yield
    finally:
        _truncate_o9_fixture_tables(owner_engine, app_engine)


@pytest.fixture(autouse=True)
def clean_tables(app_engine, owner_engine):
    """Module-local override: truncate all tables on setup AND teardown for every O9 real-PG test.

    The session-shared database is reused by subsequent integration modules (such as
    ``test_s09_s10_operational_evidence_real_pg.py``) that expect an empty database.
    Cleaning in ``finally`` ensures neither passing nor failing O9 tests leave rows behind.
    """
    with _o9_fixture_cleanup(owner_engine, app_engine):
        yield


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

    probe_started = dt.datetime.now(dt.timezone.utc)
    idem = f"o9-idem-{secrets.token_hex(8)}"
    r1 = client.post(_path(seeded), json=DECLARATION, headers={**AUTH, "Idempotency-Key": idem})
    t_r1 = dt.datetime.now(dt.timezone.utc)
    r2 = client.post(_path(seeded), json=DECLARATION)
    t_r2 = dt.datetime.now(dt.timezone.utc)
    probe_finished = dt.datetime.now(dt.timezone.utc)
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
        observed_at=t_r1,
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
        observed_at=t_r2,
        redactor=redactor,
    )
    probe_window = {
        "startedAt": o9.iso_precise(probe_started),
        "finishedAt": o9.iso_precise(probe_finished),
    }
    return (
        seeded,
        [c1, c2],
        [t1, t2],
        [TOKEN, idem, t1, t2, str(tenant_a), seeded["user_id"], seeded["project_id"]],
        probe_window,
    )


def test_real_pg_canonical_o9_probe_timing_redaction_and_held_tamper_rejections(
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
    src = receipt["source"]
    assert src["auditQueryScope"] == "all_retained_audit_events"
    p_start = parse_timestamp(src["probeWindow"]["startedAt"])
    p_end = parse_timestamp(src["probeWindow"]["finishedAt"])
    a_start = parse_timestamp(src["auditSnapshotWindow"]["startedAt"])
    a_end = parse_timestamp(src["auditSnapshotWindow"]["finishedAt"])
    assert p_start is not None and p_end is not None and a_start is not None and a_end is not None
    assert p_start <= p_end <= a_start <= a_end

    obs = receipt["observations"]["O9"]
    assert obs["status"] == "RECORDED_ONLY"
    assert obs["probeMatchPassed"] is True
    case_times = [parse_timestamp(c["observedAt"]) for c in obs["cases"]]
    assert all(p_start <= ts <= p_end for ts in case_times)
    # Real response timestamps are distinct from the historical frozen_now fixture clock.
    assert all(ts != frozen_now for ts in case_times)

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

    # Held findings #1 & #2 directly on the genuine real-PG receipt:
    # 1) capturedHttpStatus=200 + statusMatched=True + recomputed binding -> refused, zero files written.
    bad_status = deepcopy(receipt)
    bad_status["observations"]["O9"]["cases"][0]["capturedHttpStatus"] = 200
    bad_status["source"]["inputBindingSha256"] = input_binding_sha256(o9._binding_payload(bad_status))
    with pytest.raises(ValueError, match="statusMatched contradicts"):
        o9.write_receipt_pair(bad_status, tmp_path, "held-bad-status", redactor=redactor)
    assert not (tmp_path / "held-bad-status.json").exists()
    assert not (tmp_path / "held-bad-status.md").exists()

    # 2) Unknown detail field in source.database + recomputed binding -> refused, zero files written.
    bad_db = deepcopy(receipt)
    bad_db["source"]["database"]["rawDetail"] = "unregistered-db-secret"
    bad_db["source"]["inputBindingSha256"] = input_binding_sha256(o9._binding_payload(bad_db))
    with pytest.raises(ValueError, match="source.database key mismatch"):
        o9.write_receipt_pair(bad_db, tmp_path, "held-bad-db", redactor=redactor)
    assert not (tmp_path / "held-bad-db.json").exists()
    assert not (tmp_path / "held-bad-db.md").exists()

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
    seeded, captures, (t1, t2), raw_forbidden, probe_window = _capture_two_canonical_denials(
        owner_engine, app_engine, tenant_a, frozen_now, redactor
    )
    assert _stage(owner_engine, seeded["version_id"]) == "draft"

    with owner_engine.begin() as conn:
        conn.execute(text("DELETE FROM public.audit_events WHERE trace_id = :t"), {"t": t2})

    omitted_receipt = o9.build_receipt(
        captures=captures,
        snapshot=_read_snapshot(owner_engine, redactor, raw_forbidden),
        provenance=_clean_provenance(),
        dsn_environment="INV_TEST_DATABASE_URL",
        probe_window=probe_window,
    )
    assert omitted_receipt["verdict"] == "FAIL"
    obs = omitted_receipt["observations"]["O9"]
    assert obs["status"] == "MEASURED_FAIL"
    assert obs["metrics"]["matchedProbeCount"] == 1
    assert obs["metrics"]["omittedProbeCount"] == 1
    assert obs["cases"][1]["status"] == "OMITTED"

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
        probe_window=probe_window,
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
    seeded, captures, (t1, _t2), raw_forbidden, probe_window = _capture_two_canonical_denials(
        owner_engine, app_engine, tenant_a, frozen_now, redactor
    )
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
        probe_window=probe_window,
    )
    assert receipt["verdict"] == "FAIL"
    obs = receipt["observations"]["O9"]
    assert obs["status"] == "MEASURED_FAIL"
    assert obs["metrics"]["duplicateAuditTraceCount"] == 1
    assert obs["metrics"]["excessAuditRowsForProbeTraces"] == 1
    assert obs["metrics"]["matchedProbeCount"] == 1
    assert obs["cases"][0]["status"] == "DUPLICATE_AUDIT_TRACE"


def test_real_pg_equal_count_trace_substitution_fails_closed(
    owner_engine, app_engine, two_tenants, frozen_now, clean_tables
):
    tenant_a, _ = two_tenants
    redactor = o9.ProbeRedactor()
    seeded, captures, (_t1, t2), raw_forbidden, probe_window = _capture_two_canonical_denials(
        owner_engine, app_engine, tenant_a, frozen_now, redactor
    )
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
        probe_window=probe_window,
    )
    assert receipt["verdict"] == "FAIL"
    m = receipt["observations"]["O9"]["metrics"]
    assert m["capturedProbeCount"] == 2 and m["auditDenyRowCount"] == 2
    assert m["omittedProbeCount"] == 1 and m["unrelatedDenialAuditCount"] == 1
    assert m["equalCountSubstitutionDetected"] is True


def test_real_pg_same_trace_identity_and_detail_substitution_fails_closed(
    owner_engine, app_engine, two_tenants, frozen_now, clean_tables
):
    tenant_a, tenant_b = two_tenants
    redactor = o9.ProbeRedactor()
    _seeded, captures, (t1, t2), raw_forbidden, probe_window = _capture_two_canonical_denials(
        owner_engine, app_engine, tenant_a, frozen_now, redactor
    )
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
        probe_window=probe_window,
    )
    assert receipt["verdict"] == "FAIL"
    obs = receipt["observations"]["O9"]
    assert obs["status"] == "MEASURED_FAIL"
    assert obs["metrics"]["identityMismatchCount"] == 1
    assert obs["metrics"]["detailRedactionViolationCount"] == 1
    assert obs["cases"][0]["mismatchFields"] == ["tenant"]
    assert obs["cases"][1]["mismatchFields"] == ["detailNotEmpty"]


def test_real_pg_reader_refuses_inv_app_role(app_engine, clean_tables):
    redactor = o9.ProbeRedactor()
    app_dsn = normalise_dsn(app_engine.url.render_as_string(hide_password=False))
    with psycopg.connect(app_dsn, row_factory=dict_row) as pconn:
        with pytest.raises(PermissionError, match="inv_app"):
            o9.read_audit_snapshot(pconn, redactor=redactor)


def test_real_pg_cli_requires_matching_fixture_db_authorization_and_roundtrips(
    owner_engine, database_url, clean_tables, tmp_path, monkeypatch, capsys
):
    actual_db = str(make_url(database_url).database)
    monkeypatch.setenv("INV_O9_TEST_OWNER_DSN", database_url)
    monkeypatch.setattr(o9, "_collect_provenance_at_root", lambda executor: _clean_provenance())

    # Ambient PGHOSTADDR redirection must be rejected BEFORE engine creation on the real loopback DSN.
    import sqlalchemy

    engine_calls = []
    real_create_engine = sqlalchemy.create_engine

    def _observe_create_engine(*args, **kwargs):
        engine_calls.append((args, kwargs))
        return real_create_engine(*args, **kwargs)

    monkeypatch.setattr(sqlalchemy, "create_engine", _observe_create_engine)
    monkeypatch.setenv("PGHOSTADDR", "198.51.100.10")
    rc_hostaddr = o9.main(
        [
            "probe",
            "--disposable-loopback-fixture",
            "--authorize-fixture-db",
            actual_db,
            "--dsn-env",
            "INV_O9_TEST_OWNER_DSN",
            "--out-dir",
            str(tmp_path),
            "--label",
            "o9-hostaddr-denied",
        ]
    )
    assert rc_hostaddr == 2
    assert engine_calls == []
    err_hostaddr = capsys.readouterr().err
    assert "non_loopback_target" in err_hostaddr
    assert "198.51.100.10" not in err_hostaddr
    assert not (tmp_path / "o9-hostaddr-denied.json").exists()
    monkeypatch.delenv("PGHOSTADDR", raising=False)
    monkeypatch.setattr(sqlalchemy, "create_engine", real_create_engine)

    # Mismatched fixture DB authorization refused BEFORE any write (tenants stays empty).
    rc_denied = o9.main(
        [
            "probe",
            "--disposable-loopback-fixture",
            "--authorize-fixture-db",
            "o9_wrong_db_name",
            "--dsn-env",
            "INV_O9_TEST_OWNER_DSN",
            "--out-dir",
            str(tmp_path),
            "--label",
            "o9-denied",
        ]
    )
    assert rc_denied == 2
    with owner_engine.connect() as conn:
        assert conn.execute(text("SELECT count(*) FROM public.tenants")).scalar_one() == 0
    assert not (tmp_path / "o9-denied.json").exists()

    # Conflicting path vs query ?dbname= override on the real loopback DSN is also refused before connect/write.
    sep = "&" if "?" in database_url else "?"
    monkeypatch.setenv("INV_O9_CONFLICT_DSN", f"{database_url}{sep}dbname=o9_conflicting_other")
    rc_conflict = o9.main(
        [
            "probe",
            "--disposable-loopback-fixture",
            "--authorize-fixture-db",
            actual_db,
            "--dsn-env",
            "INV_O9_CONFLICT_DSN",
            "--out-dir",
            str(tmp_path),
            "--label",
            "o9-conflict-denied",
        ]
    )
    assert rc_conflict == 2
    with owner_engine.connect() as conn:
        assert conn.execute(text("SELECT count(*) FROM public.tenants")).scalar_one() == 0
    assert not (tmp_path / "o9-conflict-denied.json").exists()

    # Exact authorized disposable loopback fixture succeeds with exit 3 (RECORDED_ONLY).
    rc = o9.main(
        [
            "probe",
            "--disposable-loopback-fixture",
            "--authorize-fixture-db",
            actual_db,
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
    assert o9.main(["verify", str(json_path)]) == 3

    # Refuses overwrite on same label.
    assert (
        o9.main(
            [
                "probe",
                "--disposable-loopback-fixture",
                "--authorize-fixture-db",
                actual_db,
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


def test_real_pg_ordinary_cli_subprocess_without_pythonpath_matches_and_verifies(
    database_url, clean_tables, tmp_path
):
    """Ordinary documented CLI invocation in a fresh subprocess with PYTHONPATH removed
    must bootstrap services/control-plane/src, capture all 6 genuine denial matches
    (RECORDED_ONLY, exit 3), and verify cleanly in a second subprocess without PYTHONPATH."""
    actual_db = str(make_url(database_url).database)
    clean_env = {
        k: v
        for k, v in os.environ.items()
        if k not in ("PYTHONPATH", "PGHOSTADDR", "PGSERVICE", "PGSERVICEFILE")
    }
    clean_env["INV_O9_SUBPROC_DSN"] = database_url

    prov = o9._collect_provenance_at_root("pytest-clean-check")
    tree_clean = bool(prov.get("working_tree_clean_status") and prov.get("content_clean_diff"))
    if os.getenv("CI") and not tree_clean:
        pytest.fail("CI checkout must be clean for ordinary subprocess CLI verification")

    label = "o9-subproc-ordinary"
    cli_args = [
        "probe",
        "--disposable-loopback-fixture",
        "--authorize-fixture-db",
        actual_db,
        "--dsn-env",
        "INV_O9_SUBPROC_DSN",
        "--out-dir",
        str(tmp_path),
        "--label",
        label,
        "--executor",
        "pytest-subprocess",
    ]
    if tree_clean:
        cmd = [sys.executable, "tools/s08_o9_denial_probe_receipt.py", *cli_args]
    else:
        # Local dirty dev tree fallback: still loads the script directly with zero PYTHONPATH
        # and zero pre-injected sys.path entries, overriding only provenance cleanliness.
        wrapper = (
            "import importlib.util, pathlib, sys\n"
            "p = pathlib.Path('tools/s08_o9_denial_probe_receipt.py').resolve()\n"
            "spec = importlib.util.spec_from_file_location('o9_subproc', p)\n"
            "mod = importlib.util.module_from_spec(spec)\n"
            "sys.modules['o9_subproc'] = mod\n"
            "spec.loader.exec_module(mod)\n"
            "orig = mod._collect_provenance_at_root\n"
            "def _clean(executor):\n"
            "    d = orig(executor=executor)\n"
            "    d['working_tree_clean_status'] = True\n"
            "    d['content_clean_diff'] = True\n"
            "    return d\n"
            "mod._collect_provenance_at_root = _clean\n"
            "raise SystemExit(mod.main(sys.argv[1:]))\n"
        )
        cmd = [sys.executable, "-c", wrapper, *cli_args]

    probe_proc = subprocess.run(
        cmd,
        cwd=o9.REPO_ROOT,
        env=clean_env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert probe_proc.returncode == 3, f"stdout={probe_proc.stdout!r} stderr={probe_proc.stderr!r}"
    assert "O9 probe failed" not in probe_proc.stderr
    assert "Traceback" not in probe_proc.stderr
    dsn_password = str(make_url(database_url).password or "")
    if dsn_password:
        assert dsn_password not in probe_proc.stderr
    summary = json.loads(probe_proc.stdout)
    assert summary["verdict"] == "NOT_OBSERVED"
    assert summary["o9Status"] == "RECORDED_ONLY"
    assert summary["probeMatchPassed"] is True

    json_path = tmp_path / f"{label}.json"
    md_path = tmp_path / f"{label}.md"
    assert json_path.exists() and md_path.exists()
    receipt = json.loads(json_path.read_text(encoding="utf-8"))
    metrics = receipt["observations"]["O9"]["metrics"]
    assert metrics["capturedProbeCount"] == 6
    assert metrics["matchedProbeCount"] == 6
    assert metrics["omittedProbeCount"] == 0
    assert metrics["unexpectedProbeResponseCount"] == 0
    assert metrics["unrelatedDenialAuditCount"] == 1
    assert metrics["unrelatedNonDenyAuditCount"] == 1

    verify_proc = subprocess.run(
        [sys.executable, "tools/s08_o9_denial_probe_receipt.py", "verify", str(json_path)],
        cwd=o9.REPO_ROOT,
        env=clean_env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert verify_proc.returncode == 3, verify_proc.stderr
    verify_summary = json.loads(verify_proc.stdout)
    assert verify_summary["ok"] is True
    assert verify_summary["o9Status"] == "RECORDED_ONLY"
    assert verify_summary["probeMatchPassed"] is True


def test_real_pg_missing_inv_dependency_in_subprocess_yields_redacted_setup_error_and_no_receipt(
    owner_engine, database_url, clean_tables, tmp_path
):
    """When inv is unavailable in a subprocess targeting a real loopback PG fixture, CLI probe
    must emit a redacted missing_probe_dependency setup error (exit 2), write zero receipts,
    and make zero DB writes; pre-connect loopback guards still trigger first."""
    actual_db = str(make_url(database_url).database)
    dsn_password = str(make_url(database_url).password or "")
    clean_env = {
        k: v
        for k, v in os.environ.items()
        if k not in ("PYTHONPATH", "PGHOSTADDR", "PGSERVICE", "PGSERVICEFILE")
    }
    clean_env["INV_O9_MISSING_INV_DSN"] = database_url

    blocker_script = (
        "import importlib.util, pathlib, sys\n"
        "class _BlockInv:\n"
        "    def find_spec(self, fullname, path, target=None):\n"
        "        if fullname == 'inv' or fullname.startswith('inv.'):\n"
        "            raise ModuleNotFoundError(\"No module named 'inv'\")\n"
        "        return None\n"
        "sys.meta_path.insert(0, _BlockInv())\n"
        "p = pathlib.Path('tools/s08_o9_denial_probe_receipt.py').resolve()\n"
        "spec = importlib.util.spec_from_file_location('o9_missing_inv', p)\n"
        "mod = importlib.util.module_from_spec(spec)\n"
        "sys.modules['o9_missing_inv'] = mod\n"
        "spec.loader.exec_module(mod)\n"
        "raise SystemExit(mod.main(sys.argv[1:]))\n"
    )
    probe_args = [
        "probe",
        "--disposable-loopback-fixture",
        "--authorize-fixture-db",
        actual_db,
        "--dsn-env",
        "INV_O9_MISSING_INV_DSN",
        "--out-dir",
        str(tmp_path),
        "--label",
        "o9-missing-inv",
    ]

    # 1) Authorized loopback fixture with inv unavailable -> redacted setup error, zero receipts, zero DB writes.
    proc = subprocess.run(
        [sys.executable, "-c", blocker_script, *probe_args],
        cwd=o9.REPO_ROOT,
        env=clean_env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 2
    assert proc.stdout == ""
    assert proc.stderr.strip() == "O9 probe failed: missing_probe_dependency"
    assert "inv" not in proc.stderr
    assert "Traceback" not in proc.stderr
    assert "ModuleNotFoundError" not in proc.stderr
    if dsn_password:
        assert dsn_password not in proc.stderr
    assert list(tmp_path.iterdir()) == []
    with owner_engine.connect() as conn:
        assert conn.execute(text("SELECT count(*) FROM public.tenants")).scalar_one() == 0

    # 2) Pre-connect guard still wins over missing_probe_dependency when PGHOSTADDR is non-loopback.
    guard_env = {**clean_env, "PGHOSTADDR": "198.51.100.10"}
    proc_guard = subprocess.run(
        [sys.executable, "-c", blocker_script, *probe_args],
        cwd=o9.REPO_ROOT,
        env=guard_env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc_guard.returncode == 2
    assert proc_guard.stdout == ""
    assert proc_guard.stderr.strip() == "O9 probe failed: non_loopback_target"
    assert "198.51.100.10" not in proc_guard.stderr
    assert list(tmp_path.iterdir()) == []


def test_real_pg_actual_service_500_preserves_measured_fail_receipt(
    owner_engine, app_engine, two_tenants, frozen_now, clean_tables, tmp_path, monkeypatch
):
    """When probe runtime dependencies are available, an actual service 500 failure must still
    be captured and published as a genuine redacted MEASURED_FAIL receipt (exit 1)."""
    from saintvision.api import app as sv_app

    def _broken_audit_writer(*_args, **_kwargs):
        raise RuntimeError("simulated audit sink outage: secret-backend-error-9911")

    monkeypatch.setattr(sv_app, "record_denial_out_of_band", _broken_audit_writer)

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
        include_unrelated_traffic=False,
    )

    assert receipt["verdict"] == "FAIL"
    assert receipt["acceptanceClaim"] is False
    assert receipt["doneEvidence"] is False
    obs = receipt["observations"]["O9"]
    assert obs["status"] == "MEASURED_FAIL"
    assert obs["probeMatchPassed"] is False
    assert obs["metrics"]["capturedProbeCount"] == 6
    assert obs["metrics"]["matchedProbeCount"] == 0
    assert obs["metrics"]["unexpectedProbeResponseCount"] == 6
    assert all(c["capturedHttpStatus"] == 500 and c["statusMatched"] is False for c in obs["cases"])
    assert all(c["status"] == "PROBE_INTEGRITY_ERROR" for c in obs["cases"])

    json_path, md_path = o9.write_receipt_pair(receipt, tmp_path, "o9-real-service-500", redactor=redactor)
    json_text = json_path.read_text(encoding="utf-8")
    md_text = md_path.read_text(encoding="utf-8")
    assert "secret-backend-error-9911" not in json_text
    assert "secret-backend-error-9911" not in md_text
    assert TOKEN not in json_text and TOKEN not in md_text
    assert o9.main(["verify", str(json_path)]) == 1


def _nonempty_o9_fixture_tables(owner_engine) -> dict[str, int]:
    nonempty: dict[str, int] = {}
    with owner_engine.connect() as conn:
        for table_name in _o9_fixture_table_names():
            count = conn.execute(text(f'SELECT count(*) FROM public."{table_name}"')).scalar_one()
            if count:
                nonempty[table_name] = int(count)
    return nonempty


def _seed_sample_o9_rows(owner_engine, frozen_now: dt.datetime, project_code: str) -> None:
    tenant_id = uuid.uuid4()
    with owner_engine.begin() as conn:
        conn.execute(
            text(
                "INSERT INTO public.tenants (tenant_id, slug, display_name, created_at) "
                "VALUES (:t, :s, :d, :n)"
            ),
            {"t": tenant_id, "s": f"o9-clean-{uuid.uuid4().hex[:8]}", "d": "O9 Cleanup", "n": frozen_now},
        )
        seeded = _seed(conn, tenant_id=tenant_id, now=frozen_now, project_code=project_code, role="operator")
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
                "t": tenant_id,
                "u": seeded["user_id"],
                "act": RELEASE_ACTION,
                "tr": secrets.token_hex(16),
                "p": seeded["project_id"],
            },
        )


def test_real_pg_o9_fixture_teardown_cleans_on_both_success_and_failure(
    owner_engine, app_engine, frozen_now
):
    """O9 fixture teardown must empty every public table on both normal exit and test failure."""
    # 1) Success path leaves zero rows across all registered public tables.
    with _o9_fixture_cleanup(owner_engine, app_engine):
        _seed_sample_o9_rows(owner_engine, frozen_now, project_code="o9-teardown-ok")
        seeded_counts = _nonempty_o9_fixture_tables(owner_engine)
        assert seeded_counts.get("tenants", 0) >= 1
        assert seeded_counts.get("model_versions", 0) >= 1
        assert seeded_counts.get("audit_events", 0) >= 1
    assert _nonempty_o9_fixture_tables(owner_engine) == {}

    # 2) Failure path (exception raised mid-test after seeding rows) also leaves zero rows.
    with pytest.raises(RuntimeError, match="simulated-o9-test-failure"):
        with _o9_fixture_cleanup(owner_engine, app_engine):
            _seed_sample_o9_rows(owner_engine, frozen_now, project_code="o9-teardown-fail")
            seeded_counts = _nonempty_o9_fixture_tables(owner_engine)
            assert seeded_counts.get("tenants", 0) >= 1
            assert seeded_counts.get("model_versions", 0) >= 1
            assert seeded_counts.get("audit_events", 0) >= 1
            raise RuntimeError("simulated-o9-test-failure")
    assert _nonempty_o9_fixture_tables(owner_engine) == {}
