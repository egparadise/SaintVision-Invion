"""Optional disposable O9 import into the S04/S08 operational collector.

Receipts are built with the reviewed producer's own functions; the O9 CLI and
its probe suites are not re-run here.  Every case keeps operational O9
NOT_REGISTERED and never produces MEASURED_PASS.
"""

from __future__ import annotations

from copy import deepcopy
import hashlib
import json
from pathlib import Path

import pytest

from tools import collect_s04_s08_operational_evidence as collector
from tools import s08_o9_denial_probe_receipt as o9
from tools.operational_evidence import input_binding_sha256

import test_s04_s08_operational_evidence as base
import test_s08_o9_denial_probe_receipt as o9t


# The collector reads its microsecond lower bound before its own snapshot,
# after the receipt's audit snapshot (12:00:01.000000-12:00:01.500000).
O9_LOWER_BOUND = "2026-10-01T12:00:02.400000Z"
O9_SNAPSHOT = "2026-10-01T12:00:02Z"

C1 = {
    "clean": base._summary(),
    "none": base._summary(attempt_count=0, valid_count=0),
    "fail": base._summary(valid_count=0, violation_count=1, approval_expired=1),
}


def _receipt(kind="matched", identity=None, *, observed_at=None, upper=None, audit_window=None):
    """A producer receipt: matched (RECORDED_ONLY), failed (one omission) or empty."""
    ctx = o9t._pair_user_and_anon()
    rows, captures, window = ctx["raw_rows"], ctx["captures"], ctx["probe_window"]
    if kind == "failed":
        rows = rows[:1]
    elif kind == "empty":
        rows, captures, window = [], [], None
    snapshot = o9t._snapshot(o9.redact_audit_rows(rows, redactor=ctx["redactor"]))
    if identity is not None:
        for key in collector.O9_DATABASE_KEYS:
            snapshot["database"][key] = identity[key]
    if observed_at is not None:
        snapshot["database"]["observedAt"] = observed_at
    if upper is not None:
        snapshot["auditDatabaseUpperBoundAt"] = upper
    if audit_window is not None:
        snapshot["auditSnapshotWindow"] = {"startedAt": audit_window[0], "finishedAt": audit_window[1]}
    return o9.build_receipt(
        captures=captures,
        snapshot=snapshot,
        provenance=o9t._provenance(),
        dsn_environment="INV_TEST_DATABASE_URL",
        probe_window=window,
    )


def _o9_clock(database):
    database["snapshotLowerBoundAt"] = O9_LOWER_BOUND
    database["sourceStartedAt"] = O9_SNAPSHOT
    database["sourceFinishedAt"] = "2026-10-01T12:00:03Z"
    return database


def _database(c1="clean"):
    return _o9_clock(base._database(c1=deepcopy(C1[c1])))


def _import(receipt, **changes):
    probe = receipt["source"]["probeWindow"] or {"startedAt": None, "finishedAt": None}
    audit = receipt["source"]["auditSnapshotWindow"]
    values = dict(
        audit_window_start=audit["startedAt"],
        audit_window_end=audit["finishedAt"],
        probe_window_start=probe["startedAt"],
        probe_window_end=probe["finishedAt"],
    )
    values.update(changes)
    return collector.O9Import(receipt, **values)


def _build(database, o9_import, *, o8_import=None, o6_import=None):
    return collector.build_evidence(
        database=database,
        provenance=base._provenance(),
        source_env="INV_TEST_DATABASE_URL",
        o8_import=o8_import,
        o6_import=o6_import,
        o9_import=o9_import,
    )


def _pair(kind="matched", c1="clean"):
    database = _database(c1)
    pair = _import(_receipt(kind, database["identity"]))
    return database, pair


def test_reviewed_o9_producer_pin_matches_the_composed_producer():
    digest = hashlib.sha256(Path(o9.__file__).read_bytes()).hexdigest()
    assert digest == collector.REVIEWED_O9_PRODUCER_SHA256
    assert _receipt()["provenance"]["collectorSha256"] == collector.REVIEWED_O9_PRODUCER_SHA256
    assert collector.O9_SOURCE_KIND == o9.SOURCE_KIND
    assert collector.O9_TARGET_CLASS == o9.TARGET_CLASS
    assert collector.O9_AUDIT_QUERY_SCOPE == o9.AUDIT_QUERY_SCOPE
    assert o9.CRITERIA == {
        "version": collector.CRITERIA_VERSION,
        "sourceHead": collector.CRITERIA_HEAD,
        "path": collector.CRITERIA_PATH,
    }


# receipt kind x same-snapshot C1 -> O9 row status, aggregate verdict
MATRIX = {
    ("matched", "clean"): ("RECORDED_ONLY", "NOT_OBSERVED"),
    ("matched", "none"): ("NOT_OBSERVED", "NOT_OBSERVED"),
    ("matched", "fail"): ("MEASURED_FAIL", "FAIL"),
    ("failed", "clean"): ("MEASURED_FAIL", "FAIL"),
    ("failed", "none"): ("MEASURED_FAIL", "FAIL"),
    ("failed", "fail"): ("MEASURED_FAIL", "FAIL"),
    ("empty", "clean"): ("NOT_OBSERVED", "NOT_OBSERVED"),
    ("empty", "none"): ("NOT_OBSERVED", "NOT_OBSERVED"),
    ("empty", "fail"): ("MEASURED_FAIL", "FAIL"),
}
RECEIPT_STATUS = {"matched": "RECORDED_ONLY", "failed": "MEASURED_FAIL", "empty": "NOT_OBSERVED"}


@pytest.mark.parametrize("kind,c1", sorted(MATRIX))
def test_o9_row_combines_receipt_and_same_snapshot_c1(kind, c1, tmp_path):
    status, verdict = MATRIX[(kind, c1)]
    database, pair = _pair(kind, c1)
    receipt = deepcopy(pair.receipt)
    ev = _build(database, pair)

    row = ev["observations"]["O9"]
    assert row["status"] == status and row["status"] != "MEASURED_PASS"
    assert ev["verdict"] == verdict and ev["acceptanceClaim"] is False
    assert ev["schemaVersion"] == collector.O9_IMPORT_VERSION
    assert row["recordOnly"] is True
    assert row["targetClass"] == "disposable_fixture"
    assert row["operationalStatus"] == "NOT_REGISTERED"
    assert row["reason"].endswith("operational O9 remains NOT_REGISTERED")
    assert row["receiptStatus"] == RECEIPT_STATUS[kind]
    assert row["metrics"] == receipt["observations"]["O9"]["metrics"]
    o3 = ev["observations"]["O3"]
    assert row["c1"] == {
        "status": o3["status"],
        "attemptCount": o3["metrics"]["attemptCount"],
        "violationCount": o3["metrics"]["violationCount"],
    }
    if kind == "failed":
        # The producer's measured failure is carried verbatim, never softened.
        assert receipt["observations"]["O9"]["reason"] in row["reason"]
    if (kind, c1) == ("matched", "none"):
        assert "C1 was not exercised" in row["reason"]
    if c1 == "fail":
        assert "1 of 1 core run attempts violated C1" in row["reason"]

    source = ev["source"]
    assert source["snapshotLowerBoundAt"] == O9_LOWER_BOUND
    binding = source["o9Import"]
    assert binding["receiptSha256"] == input_binding_sha256(receipt)
    assert binding["receiptBindingSha256"] == receipt["source"]["inputBindingSha256"]
    assert binding["producerSha256"] == collector.REVIEWED_O9_PRODUCER_SHA256
    assert binding["producerCommit"] == receipt["codeSha"]
    assert binding["probeWindow"] == receipt["source"]["probeWindow"]
    assert binding["auditSnapshotWindow"] == receipt["source"]["auditSnapshotWindow"]
    assert binding["auditObservedAt"] == receipt["source"]["database"]["observedAt"]
    # The other optional rows keep their pins.
    defaults = collector.default_unobserved()
    for key in ("O6", "O8"):
        assert ev["observations"][key] == defaults[key]

    json_path, markdown_path = collector.write_evidence(ev, tmp_path, "o9", o9_import=pair)
    published = json.loads(json_path.read_text(encoding="utf-8"))
    assert published == ev
    collector.validate_evidence(published, o9_import=pair)
    markdown = markdown_path.read_text(encoding="utf-8")
    assert "Operational O9 remains NOT_REGISTERED" in markdown
    assert row["reason"] in markdown
    if kind == "empty":
        assert "Disposable O9 probe window: none captured" in markdown


def test_o9_outcome_never_produces_measured_pass():
    seen = set()
    for kind in RECEIPT_STATUS:
        row = _receipt(kind)["observations"]["O9"]
        for summary in C1.values():
            seen.add(collector.o9_outcome(row, collector.evaluate_c1_summary(summary))["status"])
    assert seen == {"RECORDED_ONLY", "NOT_OBSERVED", "MEASURED_FAIL"}
    for status in ("MEASURED_PASS", "NOT_REGISTERED"):
        forged = {**_receipt()["observations"]["O9"], "status": status}
        with pytest.raises(ValueError, match="producer vocabulary"):
            collector.o9_outcome(forged, collector.evaluate_c1_summary(C1["clean"]))


def test_input_binding_covers_the_o9_import_and_lower_bound():
    database, pair = _pair()
    ev = _build(database, pair)
    source = ev["source"]
    expected = input_binding_sha256(
        {
            "codeSha": ev["codeSha"],
            "collectorSha256": ev["provenance"]["collectorSha256"],
            "databaseIdentitySha256": source["database"]["databaseIdentitySha256"],
            "snapshotSha256": source["database"]["snapshotSha256"],
            "sourceStartedAt": source["sourceStartedAt"],
            "sourceFinishedAt": source["sourceFinishedAt"],
            "windowStartedAt": source["windowStartedAt"],
            "o9Import": source["o9Import"],
            "snapshotLowerBoundAt": source["snapshotLowerBoundAt"],
        }
    )
    assert source["inputBindingSha256"] == expected


def _redigest(ev):
    ev["source"]["inputBindingSha256"] = collector._input_digest(ev)
    return ev


def _rebound_receipt(receipt, alter):
    receipt = deepcopy(receipt)
    alter(receipt)
    return o9t._rebind(receipt)


TAMPER = {
    # A stored row softened from NOT_OBSERVED (no attempts) to RECORDED_ONLY.
    "row-status": (
        "none",
        lambda ev, pair: (ev, pair)
        if ev["observations"]["O9"].update(status="RECORDED_ONLY") is None
        else None,
        "O9 row differs",
    ),
    "row-c1": (
        "none",
        lambda ev, pair: (ev, pair)
        if ev["observations"]["O9"]["c1"].update(attemptCount=1) is None
        else None,
        "O9 row differs",
    ),
    "row-operational": (
        "clean",
        lambda ev, pair: (ev, pair)
        if ev["observations"]["O9"].update(operationalStatus="REGISTERED") is None
        else None,
        "O9 row differs",
    ),
    "binding": (
        "clean",
        lambda ev, pair: (ev, pair)
        if ev["source"]["o9Import"].update(receiptSha256="0" * 64) is None
        else None,
        "O9 receipt binding mismatch",
    ),
    "binding-window": (
        "clean",
        lambda ev, pair: (ev, pair)
        if ev["source"]["o9Import"]["auditSnapshotWindow"].update(
            finishedAt="2026-10-01T12:00:01.400000Z"
        )
        is None
        else None,
        "O9 receipt binding mismatch",
    ),
    "receipt-edited": (
        "clean",
        lambda ev, pair: (
            ev,
            collector.O9Import(
                _rebound_receipt(
                    pair.receipt,
                    lambda r: r["observations"]["O9"]["metrics"].update(matchedProbeCount=3),
                ),
                pair.audit_window_start,
                pair.audit_window_end,
                pair.probe_window_start,
                pair.probe_window_end,
            ),
        ),
        "failed producer revalidation",
    ),
    "receipt-other": (
        "clean",
        lambda ev, pair: (ev, _import(_receipt("failed", ev["source"]["database"]))),
        "O9 receipt binding mismatch",
    ),
    "audit-window": (
        "clean",
        lambda ev, pair: (ev, _import(pair.receipt, audit_window_end="2026-10-01T12:00:01.500001Z")),
        "audit snapshot window",
    ),
    "probe-window": (
        "clean",
        lambda ev, pair: (ev, _import(pair.receipt, probe_window_start="2026-10-01T12:00:00.100001Z")),
        "probe window",
    ),
    "probe-absent": (
        "clean",
        lambda ev, pair: (ev, _import(pair.receipt, probe_window_start=None, probe_window_end=None)),
        "probe window",
    ),
    "schema": (
        "clean",
        lambda ev, pair: (ev, pair)
        if ev.update(schemaVersion=collector.O6_IMPORT_VERSION) is None
        else None,
        "schemaVersion",
    ),
    "missing-import": ("clean", lambda ev, pair: (ev, None), "O9 import requires"),
    "lower-bound-dropped": (
        "clean",
        lambda ev, pair: (_redigest(ev), pair)
        if ev["source"].pop("snapshotLowerBoundAt")
        else None,
        "snapshotLowerBoundAt",
    ),
    "lower-bound-early": (
        "clean",
        lambda ev, pair: (_redigest(ev), pair)
        # Same second as the receipt's database upper bound (12:00:01.600000).
        if ev["source"].update(snapshotLowerBoundAt="2026-10-01T12:00:01.500000Z") is None
        else None,
        "did not finish before the collector snapshot lower bound",
    ),
}


@pytest.mark.parametrize("tamper", sorted(TAMPER))
def test_o9_import_rejected_before_output(tamper, tmp_path):
    c1, alter, match = TAMPER[tamper]
    database, pair = _pair("matched", c1)
    ev = _build(database, pair)
    ev, pair = alter(ev, pair)
    if tamper not in ("lower-bound-dropped", "lower-bound-early", "receipt-other"):
        _redigest(ev)
    with pytest.raises(ValueError, match=match):
        collector.validate_evidence(ev, o9_import=pair)
    with pytest.raises(ValueError, match=match):
        collector.write_evidence(ev, tmp_path / "out", "bad", o9_import=pair)
    assert not (tmp_path / "out").exists()


def _differs(key):
    def change(identity):
        identity[key] = {
            "databaseIdentitySha256": "e" * 64,
            "databaseNameSha256": "f" * 64,
            "databaseOid": "16385",
            "migrationHead": "0071_outbox_failure_journal",
        }[key]

    return change


UNBINDABLE = {
    **{f"database-{key}": (_differs(key), "differs from collector database") for key in collector.O9_DATABASE_KEYS},
    "audit-after-lower-bound": (
        lambda database: database.update(
            snapshotLowerBoundAt="2026-10-01T12:00:01.400000Z", sourceStartedAt="2026-10-01T12:00:01Z"
        ),
        "did not finish before the collector snapshot lower bound",
    ),
    "lower-bound-not-microsecond": (
        lambda database: database.update(snapshotLowerBoundAt="2026-10-01T12:00:02Z"),
        "UTC microsecond",
    ),
    "lower-bound-absent": (
        lambda database: database.pop("snapshotLowerBoundAt"),
        "UTC microsecond",
    ),
}


@pytest.mark.parametrize("case", sorted(UNBINDABLE))
def test_unbindable_receipts_are_refused_at_build(case):
    change, match = UNBINDABLE[case]
    database, pair = _pair()
    if case.startswith("database-"):
        change(database["identity"])
    else:
        change(database)
    with pytest.raises(ValueError, match=match):
        _build(database, pair)


# The collector lower bound is 12:00:02.400000 on the database clock.  The
# receipt's host-clock audit window and whole-second observedAt never decide
# the order; only its microsecond database upper bound does.
CHRONOLOGY = {
    # A read finishing later in the same second as the lower bound.
    "same-second-later": ("2026-10-01T12:00:02.450000Z", None, False),
    "same-microsecond": (O9_LOWER_BOUND, None, False),
    "earlier": ("2026-10-01T12:00:02.399999Z", None, True),
    # The review control: the host clock one second behind makes the host
    # window end before the lower bound although the database read was later.
    "host-behind-later": (
        "2026-10-01T12:00:02.450000Z",
        ("2026-10-01T12:00:01.300000Z", "2026-10-01T12:00:01.450000Z"),
        False,
    ),
    # The host clock an hour ahead: the host window ends after the lower bound
    # although the database read finished before it.
    "host-ahead-earlier": (
        "2026-10-01T12:00:02.300000Z",
        ("2026-10-01T13:00:02.200000Z", "2026-10-01T13:00:02.350000Z"),
        True,
    ),
}


@pytest.mark.parametrize("case", sorted(CHRONOLOGY))
def test_database_clock_alone_orders_the_audit_read_before_the_snapshot(case, tmp_path):
    upper, host, accepted = CHRONOLOGY[case]
    database = _database()
    receipt = _receipt(
        "matched", database["identity"], observed_at="2026-10-01T12:00:02Z", upper=upper,
        audit_window=host,
    )
    pair = _import(receipt)
    if accepted:
        ev = _build(database, pair)
        assert ev["source"]["o9Import"]["auditDatabaseUpperBoundAt"] == upper
        collector.validate_evidence(deepcopy(ev), o9_import=pair)
        json_path, markdown_path = collector.write_evidence(ev, tmp_path / "out", "ok", o9_import=pair)
        assert upper in markdown_path.read_text(encoding="utf-8")
        assert json.loads(json_path.read_text(encoding="utf-8")) == ev
        return
    with pytest.raises(ValueError, match="did not finish before the collector snapshot lower bound"):
        _build(database, pair)
    # Independent reassembly: evidence built against a genuinely later
    # snapshot, then relabelled with the earlier lower bound, is refused by
    # validate and write before anything is published.
    later = _o9_clock(base._database(c1=deepcopy(C1["clean"])))
    later.update(
        snapshotLowerBoundAt="2026-10-01T12:00:02.900000Z",
        sourceStartedAt="2026-10-01T12:00:02Z",
    )
    ev = _build(later, pair)
    ev["source"]["snapshotLowerBoundAt"] = O9_LOWER_BOUND
    _redigest(ev)
    for entry in (collector.validate_evidence, collector.write_evidence):
        with pytest.raises(ValueError, match="did not finish before the collector snapshot"):
            if entry is collector.validate_evidence:
                entry(deepcopy(ev), o9_import=pair)
            else:
                entry(deepcopy(ev), tmp_path / "out", "bad", o9_import=pair)
    assert not (tmp_path / "out").exists()


def _legacy(receipt):
    """The same receipt as the 7dcd3c66 producer wrote it: schema 1, no upper bound."""
    legacy = deepcopy(receipt)
    legacy["schemaVersion"] = o9.LEGACY_SCHEMA_VERSION
    del legacy["source"]["auditDatabaseUpperBoundAt"]
    legacy["provenance"]["collectorSha256"] = (
        "ac3a70e596fb714c39f1dd3e90637a3d81734e502e55c2a98a73c8ca0e8730ad"
    )
    return o9t._rebind(legacy)


def test_schema_1_receipts_verify_but_are_never_ordered_by_the_importer(tmp_path, monkeypatch):
    database = _database()
    legacy = _legacy(_receipt("matched", database["identity"]))
    o9.validate_receipt(legacy)  # still verifiable by the producer
    pair = _import(legacy)
    with pytest.raises(ValueError, match="schema 1 has no database-clock upper bound"):
        pair.check_receipt()
    with pytest.raises(ValueError, match="schema 1 has no database-clock upper bound"):
        _build(database, pair)
    # Even with a lower bound a full second after observedAt and the host
    # window, nothing about the end of the read is attributed to schema 1.
    database["snapshotLowerBoundAt"] = "2026-10-01T12:00:02.999999Z"
    with pytest.raises(ValueError, match="schema 1 has no database-clock upper bound"):
        _build(database, pair)
    # A current receipt relabelled schema 1 while keeping the bound is refused
    # by the producer itself.
    relabelled = deepcopy(_receipt("matched", database["identity"]))
    relabelled["schemaVersion"] = o9.LEGACY_SCHEMA_VERSION
    with pytest.raises(ValueError, match="failed producer revalidation"):
        _import(o9t._rebind(relabelled)).check_receipt()
    # The normal CLI refuses it before reading the database.
    monkeypatch.setenv("INV_TEST_DATABASE_URL", "fixture")
    monkeypatch.setattr(collector, "_collect_provenance_at_root", lambda _: base._provenance())
    monkeypatch.setattr(
        collector, "collect_database", lambda *a, **k: pytest.fail("schema 1 read the database")
    )
    path = _write_receipt(tmp_path, legacy)
    assert collector.main(_cli_argv(tmp_path, path, legacy)) == 2
    assert not (tmp_path / "out").exists()


RECEIPT_REFUSALS = {
    "other-producer": (
        lambda r: r["provenance"].update(collectorSha256="0" * 64),
        "not produced by the reviewed producer",
    ),
    "scope": (
        lambda r: r["source"].update(auditQueryScope="tenant_scoped_audit_events"),
        "failed producer revalidation",
    ),
    "target": (
        lambda r: r["source"].update(targetClass="operational"),
        "failed producer revalidation",
    ),
    "criteria": (
        lambda r: r["criteria"].update(version="1.3.0"),
        "failed producer revalidation",
    ),
    "pass-claim": (
        lambda r: r.update(verdict="PASS", acceptanceClaim=True),
        "failed producer revalidation",
    ),
    "softened-status": (
        lambda r: r["observations"]["O9"].update(status="RECORDED_ONLY", probeMatchPassed=True),
        "failed producer revalidation",
    ),
    "unclean-tree": (
        lambda r: r["provenance"].update(workingTreeClean=False),
        "failed producer revalidation",
    ),
}


@pytest.mark.parametrize("case", sorted(RECEIPT_REFUSALS))
def test_receipt_checks_need_no_database(case):
    alter, match = RECEIPT_REFUSALS[case]
    receipt = _receipt("failed" if case == "softened-status" else "matched")
    pair = _import(_rebound_receipt(receipt, alter))
    with pytest.raises(ValueError, match=match):
        pair.check_receipt()


@pytest.mark.parametrize(
    "changes",
    [
        {"audit_window_end": "2026-10-01T12:00:01.5Z"},
        {"audit_window_start": None},
        {"probe_window_end": None},
        {"probe_window_start": "2026-10-01T12:00:00.100000+00:00"},
    ],
)
def test_window_endpoints_must_be_exact_microsecond_strings(changes):
    with pytest.raises(ValueError, match="six fractional digits"):
        _import(_receipt(), **changes).check_receipt()


def test_a_receipt_without_probes_binds_no_probe_window():
    receipt = _receipt("empty")
    assert receipt["source"]["probeWindow"] is None
    assert _import(receipt).check_receipt()["probeWindow"] is None
    with pytest.raises(ValueError, match="probe window"):
        _import(
            receipt,
            probe_window_start="2026-10-01T12:00:00.100000Z",
            probe_window_end="2026-10-01T12:00:00.400000Z",
        ).check_receipt()


def test_a_local_producer_other_than_the_reviewed_one_is_refused(monkeypatch):
    pair = _import(_receipt())
    monkeypatch.setattr(collector, "REVIEWED_O9_PRODUCER_SHA256", "0" * 64)
    with pytest.raises(ValueError, match="local O9 producer differs"):
        pair.check_receipt()


def _o6_parts(database):
    receipt = base._o6_receipt(database["identity"], **base.O6_CASES["clean-complete"][0])
    return base._o6_import(receipt)


def _combination(name):
    if "o8" in name:
        o8_pair, database = base._o8_import_and_database()
    else:
        o8_pair, database = None, base._database()
    if "o6" in name:
        base._o6_clock(database)
        o6_pair = _o6_parts(database)
    else:
        _o9_clock(database)
        o6_pair = None
    o9_pair = _import(_receipt("matched", database["identity"]))
    return database, {"o8_import": o8_pair, "o6_import": o6_pair, "o9_import": o9_pair}


@pytest.mark.parametrize("name", ["o9+o6", "o9+o8", "o9+o6+o8"])
def test_mixed_optional_imports_bind_every_receipt(name, tmp_path):
    database, imports = _combination(name)
    ev = _build(database, **imports)
    assert ev["schemaVersion"] == collector.O9_IMPORT_VERSION
    assert ev["observations"]["O9"]["status"] == "RECORDED_ONLY"
    present = {key: value for key, value in imports.items() if value is not None}
    for key, row in (("o8_import", "O8"), ("o6_import", "O6")):
        expected = "RECORDED_ONLY" if key in present else collector.default_unobserved()[row]["status"]
        assert ev["observations"][row]["status"] == expected
    assert {"o9Import", "snapshotLowerBoundAt"} <= set(ev["source"])
    assert ("o6Import" in ev["source"]) == ("o6_import" in present)
    assert ("o8Import" in ev["source"]) == ("o8_import" in present)
    collector.validate_evidence(deepcopy(ev), **present)
    for dropped in present:
        partial = {key: value for key, value in present.items() if key != dropped}
        with pytest.raises(ValueError):
            collector.validate_evidence(deepcopy(ev), **partial)
        with pytest.raises(ValueError):
            collector.write_evidence(deepcopy(ev), tmp_path / "out", "bad", **partial)
    assert not (tmp_path / "out").exists()
    json_path, markdown_path = collector.write_evidence(ev, tmp_path / "ok", "mixed", **present)
    assert json.loads(json_path.read_text(encoding="utf-8")) == ev
    markdown = markdown_path.read_text(encoding="utf-8")
    assert "Operational O9 remains NOT_REGISTERED" in markdown
    if "o6_import" in present:
        assert "Operational O6 remains NOT_REGISTERED" in markdown


@pytest.mark.parametrize(
    "schema",
    [
        collector.LEGACY_SCHEMA_VERSION,
        collector.SCHEMA_VERSION,
        collector.O8_IMPORT_VERSION,
        collector.O6_IMPORT_VERSION,
    ],
)
def test_earlier_schemas_cannot_carry_an_o9_import(schema, tmp_path):
    database, pair = _pair()
    ev = _build(database, pair)
    ev["schemaVersion"] = schema
    _redigest(ev)
    with pytest.raises(ValueError, match="schemaVersion"):
        collector.validate_evidence(ev, o9_import=pair)
    with pytest.raises(ValueError, match="schemaVersion"):
        collector.write_evidence(ev, tmp_path / "out", "bad", o9_import=pair)
    assert not (tmp_path / "out").exists()


def test_earlier_shapes_keep_their_schema_and_the_o9_pin(tmp_path):
    plain = base._evidence()
    assert plain["schemaVersion"] == collector.SCHEMA_VERSION
    o8_pair, o8_db = base._o8_import_and_database()
    o8_only = base._build_import(o8_pair, o8_db)
    assert o8_only["schemaVersion"] == collector.O8_IMPORT_VERSION
    o6_db = base._o6_database()
    o6_pair = _o6_parts(o6_db)
    o6_only = base._build_o6(o6_db, o6_pair)
    assert o6_only["schemaVersion"] == collector.O6_IMPORT_VERSION
    for ev in (plain, o8_only, o6_only):
        assert ev["observations"]["O9"] == collector.default_unobserved()["O9"]
        assert "o9Import" not in ev["source"]
    for receipt in base.READER_SHAPED[:3]:
        collector.validate_evidence(deepcopy(receipt["evidence"]))
    # An imported-looking row or a 1.5 label without a bound receipt is refused.
    database, pair = _pair()
    imported_row = _build(database, pair)["observations"]["O9"]
    forged = deepcopy(plain)
    forged["observations"]["O9"] = imported_row
    forged["verdict"] = "NOT_OBSERVED"
    with pytest.raises(ValueError):
        collector.validate_evidence(_redigest(forged))
    relabelled = _redigest({**deepcopy(plain), "schemaVersion": collector.O9_IMPORT_VERSION})
    with pytest.raises(ValueError):
        collector.validate_evidence(relabelled)
    with pytest.raises(ValueError):
        collector.validate_evidence(deepcopy(plain), o9_import=pair)


def _cli_argv(tmp_path, receipt_path, receipt, label=None, **overrides):
    probe = receipt["source"]["probeWindow"] or {}
    audit = receipt["source"]["auditSnapshotWindow"]
    options = {
        "--o9-receipt": str(receipt_path),
        "--o9-audit-start": audit["startedAt"],
        "--o9-audit-end": audit["finishedAt"],
        "--o9-probe-start": probe.get("startedAt"),
        "--o9-probe-end": probe.get("finishedAt"),
    }
    options.update(overrides)
    argv = ["--dsn-env", "INV_TEST_DATABASE_URL", "--out-dir", str(tmp_path / "out")]
    if label:
        argv += ["--label", label]
    for key, value in options.items():
        if value is not None:
            argv += [key, value]
    return argv


def _write_receipt(tmp_path, receipt, text=None):
    path = tmp_path / "o9-receipt.json"
    path.write_text(text if text is not None else json.dumps(receipt), encoding="utf-8")
    return path


@pytest.mark.parametrize(
    "overrides",
    [
        {"--o9-receipt": None},
        {"--o9-audit-end": None},
        {"--o9-probe-end": None},
        {"--o9-probe-start": None, "--o9-probe-end": None},
        {"--o9-audit-end": "2026-10-01T12:00:01.500001Z"},
        {"--o9-probe-start": "2026-10-01T12:00:00.100001Z"},
        {"duplicate-key": True},
        {"other-producer": True},
    ],
)
def test_o9_cli_rejects_unbindable_imports_before_database_access(
    overrides, tmp_path, monkeypatch, capsys
):
    monkeypatch.setenv("INV_TEST_DATABASE_URL", "fixture")
    monkeypatch.setattr(collector, "_collect_provenance_at_root", lambda _: base._provenance())

    def unexpected_read(*args, **kwargs):
        pytest.fail("an unbindable O9 import attempted to read the database")

    monkeypatch.setattr(collector, "collect_database", unexpected_read)
    receipt = _receipt("matched", _database()["identity"])
    text = None
    if overrides.pop("duplicate-key", None):
        text = json.dumps(receipt).replace(
            '"doneEvidence": false', '"doneEvidence": true, "doneEvidence": false', 1
        )
        assert text != json.dumps(receipt)
    if overrides.pop("other-producer", None):
        receipt = _rebound_receipt(
            receipt, lambda r: r["provenance"].update(collectorSha256="0" * 64)
        )
    path = _write_receipt(tmp_path, receipt, text)
    assert collector.main(_cli_argv(tmp_path, path, receipt, **overrides)) == 2
    assert "collector unavailable" in capsys.readouterr().err
    assert not (tmp_path / "out").exists()


def _cli_ready(monkeypatch, database):
    # The secret scan refuses any env value found in the output ("fixture" is).
    monkeypatch.setenv("INV_TEST_DATABASE_URL", "postgresql://unused-o9-import-dsn")
    monkeypatch.setattr(collector, "_collect_provenance_at_root", lambda _: base._provenance())
    monkeypatch.setattr(collector, "collect_database", lambda dsn, window_start=None: database)


@pytest.mark.parametrize(
    "kind,c1,code",
    [("matched", "clean", 3), ("matched", "none", 3), ("failed", "clean", 1), ("empty", "clean", 3)],
)
def test_o9_cli_writes_the_bound_import(kind, c1, code, tmp_path, monkeypatch):
    database = _database(c1)
    receipt = _receipt(kind, database["identity"])
    path = _write_receipt(tmp_path, receipt)
    _cli_ready(monkeypatch, database)
    assert collector.main(_cli_argv(tmp_path, path, receipt, label="o9")) == code
    evidence = json.loads((tmp_path / "out/o9.json").read_text(encoding="utf-8"))
    collector.validate_evidence(evidence, o9_import=_import(receipt))
    assert evidence["observations"]["O9"]["status"] == MATRIX[(kind, c1)][0]
    assert evidence["observations"]["O9"]["operationalStatus"] == "NOT_REGISTERED"
    assert evidence["schemaVersion"] == collector.O9_IMPORT_VERSION


def test_o9_cli_with_an_o6_import_writes_both(tmp_path, monkeypatch):
    database = base._o6_clock(base._database())
    o6_receipt = base._o6_receipt(database["identity"], **base.O6_CASES["clean-complete"][0])
    o6_path = tmp_path / "o6-receipt.json"
    o6_path.write_text(json.dumps(o6_receipt), encoding="utf-8")
    receipt = _receipt("matched", database["identity"])
    path = _write_receipt(tmp_path, receipt)
    _cli_ready(monkeypatch, database)
    argv = _cli_argv(tmp_path, path, receipt, label="mixed") + [
        "--o6-receipt", str(o6_path), "--o6-tenant", base.O6_TENANT,
        "--o6-window-start", base.O6_START, "--o6-window-end", base.O6_END,
        "--o6-left", "included",
    ]
    assert collector.main(argv) == 3
    evidence = json.loads((tmp_path / "out/mixed.json").read_text(encoding="utf-8"))
    collector.validate_evidence(
        evidence, o6_import=base._o6_import(o6_receipt), o9_import=_import(receipt)
    )
    assert evidence["observations"]["O6"]["status"] == "RECORDED_ONLY"
    assert evidence["observations"]["O9"]["status"] == "RECORDED_ONLY"
