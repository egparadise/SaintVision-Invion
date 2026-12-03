"""Real PostgreSQL: the S04/S08 collector imports one original disposable O6 receipt."""

from __future__ import annotations

import datetime as dt
import json

import pytest

from test_o6_failure_journal import _ten_episode_fixture, access, clock  # noqa: F401
from test_o6_window_receipt import bound_reader  # noqa: F401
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
