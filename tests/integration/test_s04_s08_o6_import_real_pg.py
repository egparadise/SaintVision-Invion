"""Real PostgreSQL: the S04/S08 collector imports one original disposable O6 receipt."""

from __future__ import annotations

import datetime as dt
import json

import pytest

from test_o6_failure_journal import _ten_episode_fixture, access, clock  # noqa: F401
from test_o6_window_receipt import bound_reader  # noqa: F401
from o6_loopback_pg import app_engine, database_url, migrated, o6_admin_dsn, owner_engine  # noqa: F401
from tools import collect_o6_window as producer
from tools import collect_s04_s08_operational_evidence as collector

pytestmark = pytest.mark.postgres


def _receipt(reader, tenant, lo, hi, include_start, out, label):
    receipt = producer.capture(
        database=reader.url.database,
        tenant=tenant,
        start=producer.utc(lo),
        end=producer.utc(hi),
        include_start=include_start,
    )
    path, _ = producer.publish(receipt, out, label)
    assert producer.main(["verify", str(path)]) == 3
    return receipt, path


def _o6_args(receipt, path, tenant):
    window = receipt["window"]
    return [
        "--o6-receipt", str(path),
        "--o6-tenant", str(tenant),
        "--o6-window-start", window["start"],
        "--o6-window-end", window["end"],
        "--o6-left", "included" if window["includeStart"] else "excluded",
    ]


def _run(database_url, monkeypatch, tmp_path, label, extra):
    from test_s08_o8_record_only_real_pg import _provenance

    monkeypatch.setenv("INV_TEST_DATABASE_URL", database_url)
    monkeypatch.setattr(collector, "_collect_provenance_at_root", lambda _: _provenance())
    argv = ["--dsn-env", "INV_TEST_DATABASE_URL", "--out-dir", str(tmp_path / "out"),
            "--label", label, *extra]
    code = collector.main(argv)
    path = tmp_path / "out" / f"{label}.json"
    return code, (json.loads(path.read_text(encoding="utf-8")) if path.exists() else None)


def _o6_pair(receipt, tenant):
    w = receipt["window"]
    return collector.O6Import(receipt, str(tenant), w["start"], w["end"], w["includeStart"])


def test_o6_alone_ten_episode_window_records_failures(
    bound_reader, app_sessionmaker, owner_engine, two_tenants, database_url, tmp_path, monkeypatch
):
    command, reader = bound_reader
    tenant, other = two_tenants
    lo, hi, _, _ = _ten_episode_fixture(command, tenant, app_sessionmaker, owner_engine)
    receipt, path = _receipt(reader, tenant, lo, hi, True, tmp_path / "o6", "ten")
    code, evidence = _run(database_url, monkeypatch, tmp_path, "ten", _o6_args(receipt, path, tenant))
    assert code == 1
    row = evidence["observations"]["O6"]
    assert evidence["schemaVersion"] == collector.O6_IMPORT_VERSION
    assert (row["status"], evidence["verdict"], evidence["acceptanceClaim"]) == (
        "MEASURED_FAIL", "FAIL", False)
    assert row["operationalStatus"] == "NOT_REGISTERED" and row["coverageComplete"] is True
    m = row["metrics"]
    assert (m["episodes"], m["credited"], m["unresolved"], m["raw_exits"]) == (10, 5, 3, 2)
    assert evidence["observations"]["O8"] == collector.default_unobserved()["O8"]
    assert evidence["source"]["o6Import"]["receiptBindingSha256"] == receipt["bindingSha256"]
    collector.validate_evidence(evidence, o6_import=_o6_pair(receipt, tenant))
    with pytest.raises(ValueError):
        collector.validate_evidence(evidence, o6_import=_o6_pair(receipt, other))
    assert str(tenant) not in (tmp_path / "out/ten.json").read_text(encoding="utf-8")
    # A receipt bound to another tenant is refused before any aggregate is written.
    code, refused = _run(database_url, monkeypatch, tmp_path, "other",
                         _o6_args(receipt, path, other))
    assert (code, refused) == (2, None)


@pytest.mark.parametrize("window,status", [("now", "RECORDED_ONLY"), ("2002", "NOT_OBSERVED")])
def test_o6_alone_clean_and_incomplete_windows(
    window, status, bound_reader, owner_engine, two_tenants, database_url, tmp_path, monkeypatch
):
    _, reader = bound_reader
    tenant = two_tenants[0]
    if window == "now":
        lo = hi = clock(owner_engine)
        include = True
    else:
        lo = dt.datetime(2002, 1, 1, tzinfo=dt.timezone.utc)
        hi = lo + dt.timedelta(days=1)
        include = False
    receipt, path = _receipt(reader, tenant, lo, hi, include, tmp_path / "o6", "w")
    code, evidence = _run(database_url, monkeypatch, tmp_path, "w", _o6_args(receipt, path, tenant))
    row = evidence["observations"]["O6"]
    assert (code, row["status"], evidence["verdict"]) == (3, status, "NOT_OBSERVED")
    assert row["coverageComplete"] is (window == "now") and row["metrics"]["episodes"] == 0
    assert row["reason"].endswith("operational O6 remains NOT_REGISTERED")
    collector.validate_evidence(evidence, o6_import=_o6_pair(receipt, tenant))
    markdown = (tmp_path / "out/w.md").read_text(encoding="utf-8")
    assert f"left endpoint {'included' if include else 'excluded'}" in markdown


def test_o6_and_o8_imports_together(
    bound_reader, app_sessionmaker, owner_engine, two_tenants, database_url, tmp_path, monkeypatch
):
    from test_s08_o8_record_only_real_pg import _capture
    from tools import compare_s08_o8_record_only as o8

    command, reader = bound_reader
    tenant = two_tenants[0]
    start = _capture(database_url, "start", "o6o8-start")
    lo, hi, _, _ = _ten_episode_fixture(command, tenant, app_sessionmaker, owner_engine)
    receipt, path = _receipt(reader, tenant, lo, hi, True, tmp_path / "o6", "ten")
    end = _capture(database_url, "end", "o6o8-end")
    for capture in (start, end):
        o8.write_capture(capture, tmp_path / capture["endpoint"])
    o8_args = [
        "--o8-start-capture", str(tmp_path / "start"),
        "--o8-end-capture", str(tmp_path / "end"),
        "--o8-window-start", start["snapshotTakenAt"],
        "--o8-window-end", end["snapshotTakenAt"],
    ]
    code, evidence = _run(database_url, monkeypatch, tmp_path, "both",
                          [*o8_args, *_o6_args(receipt, path, tenant)])
    assert code == 1
    assert evidence["schemaVersion"] == collector.O6_IMPORT_VERSION
    assert evidence["observations"]["O8"]["status"] == "RECORDED_ONLY"
    assert evidence["observations"]["O6"]["status"] == "MEASURED_FAIL"
    pair8 = collector.O8Import(start, end, start["snapshotTakenAt"], end["snapshotTakenAt"])
    pair6 = _o6_pair(receipt, tenant)
    collector.validate_evidence(evidence, o8_import=pair8, o6_import=pair6)
    for kwargs in ({"o8_import": pair8}, {"o6_import": pair6}):
        with pytest.raises(ValueError):
            collector.validate_evidence(evidence, **kwargs)


# Both executable entry points as subprocesses with real provenance, on the
# three genuine scenarios of the 65b63391 review and the prior-snapshot case.
def _subprocess(script, args, env):
    import subprocess
    import sys
    from pathlib import Path

    root = Path(collector.__file__).resolve().parents[1]
    done = subprocess.run(
        [sys.executable, str(root / "tools" / script), *args],
        cwd=root, env=env, capture_output=True, text=True,
    )
    return done.returncode, done.stderr


def _raw_scenario(name, command, tenant, app_sessionmaker, owner_engine):
    from test_o6_failure_journal import DISPOSE, _enqueue, park, request, scalar

    back = "UPDATE public.outbox_events SET status='pending' WHERE outbox_id=:r RETURNING event_id"
    if name == "carryover":
        row = _enqueue(app_sessionmaker, tenant)
        park(owner_engine, tenant, row)
        lo = clock(owner_engine)
        scalar(owner_engine, back, r=row)
        return lo, clock(owner_engine)
    lo = clock(owner_engine)
    row = _enqueue(app_sessionmaker, tenant)
    episode = park(owner_engine, tenant, row)
    if name == "postdiscard":
        scalar(command, DISPOSE, **request(tenant, row, episode, "discard"))
        scalar(owner_engine, back, r=row)
        return lo, clock(owner_engine)
    hi = clock(owner_engine)
    scalar(command, DISPOSE, **request(tenant, row, episode, "requeue"))
    return lo, hi


@pytest.mark.parametrize(
    "name,expected",
    [
        ("carryover", dict(rawTransitions=1, credited=0, unresolved=0)),
        ("postdiscard", dict(rawTransitions=1, credited=1, unresolved=0)),
        ("late", dict(rawTransitions=0, credited=0, unresolved=1, later_decisions=1)),
    ],
)
def test_cli_entry_points_record_raw_transitions_as_failures(
    name, expected, bound_reader, app_sessionmaker, owner_engine, two_tenants, tmp_path
):
    import os

    command, reader = bound_reader
    tenant = two_tenants[0]
    lo, hi = _raw_scenario(name, command, tenant, app_sessionmaker, owner_engine)
    env = dict(
        os.environ,
        INV_TEST_DATABASE_URL=owner_engine.url.render_as_string(hide_password=False),
    )
    window = ["--start", producer.utc(lo), "--end", producer.utc(hi), "--left", "included"]
    code, _ = _subprocess("collect_o6_window.py", [
        "capture", "--authorize-disposable-db", reader.url.database, "--tenant", str(tenant),
        *window, "--out-dir", str(tmp_path / "o6"), "--label", name,
    ], env)
    assert code == 3
    path = tmp_path / "o6" / f"{name}.json"
    receipt = producer.read_original(path)
    code, err = _subprocess("collect_s04_s08_operational_evidence.py", [
        "--dsn-env", "INV_TEST_DATABASE_URL", "--out-dir", str(tmp_path / "out"),
        "--label", name, "--executor", "pytest", *_o6_args(receipt, path, tenant),
    ], env)
    assert code == 1, err
    evidence = json.loads((tmp_path / "out" / f"{name}.json").read_text(encoding="utf-8"))
    row = evidence["observations"]["O6"]
    assert (row["status"], evidence["verdict"], evidence["acceptanceClaim"]) == (
        "MEASURED_FAIL", "FAIL", False)
    assert row["coverageComplete"] is True and row["operationalStatus"] == "NOT_REGISTERED"
    assert {key: row["metrics"][key] for key in expected} == expected
    assert evidence["provenance"]["workingTreeClean"] is True
    assert producer.timestamp(receipt["finishedAt"]) < producer.timestamp(
        evidence["source"]["sourceStartedAt"].replace("Z", ".000000Z")
    ) + dt.timedelta(seconds=1)
    collector.validate_evidence(evidence, o6_import=_o6_pair(receipt, tenant))


def test_snapshot_taken_before_the_receipt_is_refused_without_output(
    bound_reader, app_sessionmaker, owner_engine, two_tenants, database_url, tmp_path
):
    from test_s08_o8_record_only_real_pg import _provenance

    command, reader = bound_reader
    tenant = two_tenants[0]
    prior = collector.collect_database(database_url)
    # Leave the truncated second of the prior snapshot so it cannot be legitimate.
    with owner_engine.begin() as c:
        c.exec_driver_sql("SELECT pg_sleep(1.1)")
    lo, hi = _raw_scenario("late", command, tenant, app_sessionmaker, owner_engine)
    receipt, _ = _receipt(reader, tenant, lo, hi, True, tmp_path / "o6", "late")
    pair = _o6_pair(receipt, tenant)
    with pytest.raises(ValueError, match="after the collector snapshot"):
        collector.build_evidence(database=prior, provenance=_provenance(),
                                 source_env="INV_TEST_DATABASE_URL", o6_import=pair)
    later = collector.collect_database(database_url)
    evidence = collector.build_evidence(database=later, provenance=_provenance(),
                                        source_env="INV_TEST_DATABASE_URL", o6_import=pair)
    for key in ("snapshotLowerBoundAt", "sourceStartedAt"):
        evidence["source"][key] = prior[key]
    evidence["source"]["inputBindingSha256"] = collector._input_digest(evidence)
    with pytest.raises(ValueError, match="after the collector snapshot"):
        collector.validate_evidence(evidence, o6_import=pair)
    with pytest.raises(ValueError, match="after the collector snapshot"):
        collector.write_evidence(evidence, tmp_path / "out", "prior", o6_import=pair)
    assert not (tmp_path / "out").exists()


# Independent same-second control of the 33030bdf review: a genuine receipt
# completed after a genuine snapshot inside one serialized second, and the
# genuine earlier order inside one second.
def _second_start(owner_engine):
    import time

    while clock(owner_engine).microsecond > 100000:
        time.sleep(0.008)


def _later_receipt(reader, tenant, owner_engine, out, label):
    import os
    import subprocess
    import sys
    import time
    from pathlib import Path

    from sqlalchemy import text

    lo = producer.utc(clock(owner_engine))
    env = dict(os.environ)
    root = Path(collector.__file__).resolve().parents[1]
    with owner_engine.connect() as guard:
        guard.execute(text("SELECT pg_advisory_xact_lock(hashtextextended('o6:' || :t, 0))"),
                      {"t": str(tenant)})
        proc = subprocess.Popen(
            [sys.executable, str(root / "tools/collect_o6_window.py"), "capture",
             "--authorize-disposable-db", reader.url.database, "--tenant", str(tenant),
             "--start", lo, "--end", lo, "--left", "included",
             "--out-dir", str(out), "--label", label],
            cwd=root, env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
        )
        deadline = time.monotonic() + 30
        while True:
            with owner_engine.connect() as monitor:
                waiting = monitor.execute(text(
                    "SELECT count(*) FROM pg_locks WHERE locktype='advisory' AND NOT granted"
                )).scalar_one()
            if waiting:
                break
            assert time.monotonic() < deadline and proc.poll() is None
            time.sleep(0.01)
        _second_start(owner_engine)
        before = clock(owner_engine)
        snapshot = collector.collect_database(owner_engine.url.render_as_string(hide_password=False))
        after = clock(owner_engine)
        guard.rollback()
    proc.communicate(timeout=30)
    assert proc.returncode == 3
    receipt = producer.read_original(out / f"{label}.json")
    return lo, before, after, snapshot, receipt


def test_same_second_later_receipt_is_refused_without_output(
    bound_reader, owner_engine, two_tenants, tmp_path
):
    from test_s08_o8_record_only_real_pg import _provenance

    _, reader = bound_reader
    tenant = two_tenants[0]
    for attempt in range(5):
        lo, before, after, snapshot, receipt = _later_receipt(
            reader, tenant, owner_engine, tmp_path / "o6", f"later{attempt}")
        finished = producer.timestamp(receipt["finishedAt"])
        if before.replace(microsecond=0) == finished.replace(microsecond=0):
            break
    else:
        pytest.fail("could not place both orders inside one second")
    bound = producer.timestamp(snapshot["snapshotLowerBoundAt"])
    assert before <= bound < after < finished
    assert snapshot["sourceStartedAt"] == producer.utc(before)[:19] + "Z"
    pair = collector.O6Import(receipt, str(tenant), lo, lo, True)
    with pytest.raises(ValueError, match="after the collector snapshot lower bound"):
        collector.build_evidence(database=snapshot, provenance=_provenance(),
                                 source_env="INV_TEST_DATABASE_URL", o6_import=pair)
    # The same evidence assembled by hand (as 33030bdf would have written it).
    good = collector.collect_database(owner_engine.url.render_as_string(hide_password=False))
    evidence = collector.build_evidence(database=good, provenance=_provenance(),
                                        source_env="INV_TEST_DATABASE_URL", o6_import=pair)
    for key in ("snapshotLowerBoundAt", "sourceStartedAt", "sourceFinishedAt"):
        evidence["source"][key] = snapshot[key]
    evidence["source"]["inputBindingSha256"] = collector._input_digest(evidence)
    with pytest.raises(ValueError, match="after the collector snapshot lower bound"):
        collector.validate_evidence(evidence, o6_import=pair)
    with pytest.raises(ValueError, match="after the collector snapshot lower bound"):
        collector.write_evidence(evidence, tmp_path / "out", "inverted", o6_import=pair)
    assert not (tmp_path / "out").exists()


def test_same_second_earlier_receipt_is_accepted(bound_reader, owner_engine, two_tenants, tmp_path):
    from test_s08_o8_record_only_real_pg import _provenance

    _, reader = bound_reader
    tenant = two_tenants[0]
    dsn = owner_engine.url.render_as_string(hide_password=False)

    def accept(receipt, snapshot, label):
        finished = producer.timestamp(receipt["finishedAt"])
        assert finished <= producer.timestamp(snapshot["snapshotLowerBoundAt"])
        path, _ = producer.publish(receipt, tmp_path / "o6", label)
        assert producer.read_original(path) == receipt
        w = receipt["window"]
        pair = collector.O6Import(receipt, str(tenant), w["start"], w["end"], True)
        evidence = collector.build_evidence(database=snapshot, provenance=_provenance(),
                                            source_env="INV_TEST_DATABASE_URL", o6_import=pair)
        collector.validate_evidence(evidence, o6_import=pair)
        json_path, _ = collector.write_evidence(evidence, tmp_path / "out", label, o6_import=pair)
        stored = json.loads(json_path.read_text(encoding="utf-8"))["source"]
        assert stored["snapshotLowerBoundAt"] == snapshot["snapshotLowerBoundAt"]

    # Every genuine earlier receipt is accepted; then one inside a single second,
    # the interval 33030bdf treated as indistinguishable.
    seen = []
    for attempt in range(30):
        lo = producer.utc(clock(owner_engine))
        receipt = producer.capture(
            database=reader.url.database, tenant=tenant, start=lo, end=lo, include_start=True
        )
        snapshot = collector.collect_database(dsn)
        same = snapshot["sourceStartedAt"] == receipt["finishedAt"][:19] + "Z"
        seen.append((receipt["finishedAt"], snapshot["snapshotLowerBoundAt"]))
        if attempt == 0 or same:
            accept(receipt, snapshot, f"earlier{attempt}")
        if same:
            break
    else:
        pytest.fail(f"no genuine earlier receipt inside one second: {seen}")
