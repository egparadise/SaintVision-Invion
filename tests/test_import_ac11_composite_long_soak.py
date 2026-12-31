from __future__ import annotations

import copy
import hashlib
import json
import tempfile
from datetime import datetime, timezone
from functools import lru_cache
from pathlib import Path
from unittest import mock

import pytest

from tools import external_monotonic_observer as observer
from tools.aggregate_ac11_evidence import REQUIRED_TARGET_BY_AXIS, Verdict, evaluate_axis
from tools.import_ac11_composite_long_soak import (
    CASE_IDENTITIES,
    CASE_IDENTITIES_SHA256,
    EvidenceImportError,
    FAULT_CLASSES,
    FAULT_CLASSES_SHA256,
    HOSTED_STORAGE_SHA256,
    REGISTRY_BLOB,
    REGISTRY_PATH,
    STORAGE_PHYSICAL_SHA256,
    _canonical_sha,
    import_report as _import_report,
    readiness,
)


ROOT = Path(__file__).resolve().parents[1]
SOURCE = "a" * 40
TREE = "b" * 40
ARTIFACT = "c" * 64
DOC_COMMIT = "938ad3eb1c1664890c714f6ec86f409b7dab65b9"
DOC_PATH = "docs/vault/30_Development/S11_AC11_composite_long_soak_target_v0.md"
DOC_BLOB = "0bf74f90557a237b50ebdf571ed9e3dac89ea23b"
PATCH_PATH = (
    ROOT
    / "docs/vault/30_Development/Evidence/s11-ac11-composite-long-soak-target-patch-v1.json"
)


@lru_cache(maxsize=3)  # default call, explicit default and signed-window inventory
def _observer_evidence(revision="inventory-five-node-r1"):
    temporary = tempfile.TemporaryDirectory(prefix="ac11-importer-observer-")
    path = Path(temporary.name) / "external.samples.jsonl"

    class FakeClock:
        def __init__(self):
            self.now = 5 * observer._NS
            self.base_wall = datetime(2026, 9, 1, tzinfo=timezone.utc).timestamp() - 5

        def monotonic_ns(self):
            return self.now

        def wall(self):
            return self.base_wall + self.now / observer._NS

        def sleep(self, seconds):
            self.now += round(seconds * observer._NS)

    targets = tuple(
        observer.Target(f"PC{index}", f"192.0.2.{index}", 18447, index != 5, index == 5)
        for index in range(1, 6)
    )
    plan = observer.Plan(
        revision,
        "OBS1",
        targets,
        service=observer.ServiceEndpoint("SVC", "portal.example", 443),
    )
    fake = FakeClock()

    class FreshReader:
        """Synthetic authenticated heartbeats, two seconds old on the source's own clock."""

        kind = "synthetic-fresh"

        def read(self, aliases):
            now = fake.wall()
            return {
                alias: observer.HeartbeatReading(
                    observer._utc(now - 2.0), observer._utc(now), True
                )
                for alias in aliases
            }

    log = Path(temporary.name) / "external.progress.jsonl"
    # fsync is stubbed only while the simulated 24 h window is written, as in the observer tests.
    with log.open("x", encoding="utf-8", newline="\n") as handle, mock.patch.object(
        observer.os, "fsync", lambda fd: None
    ):
        observer.Observer(
            plan,
            observer.Clock(fake.monotonic_ns, fake.wall, fake.sleep),
            lambda host, port, timeout: (True, None),
            FreshReader(),
            lambda endpoint, timeout: {
                "dns": {"ok": True, "error": None, "addressCount": 1},
                "tls": {"ok": True, "error": None},
            },
        ).run(
            path,
            progress=lambda record: handle.write(
                json.dumps(record, sort_keys=True, separators=(",", ":")) + "\n"
            ),
        )
    return path, observer.summarize(path), temporary, log


def import_report(report, storage, hosted, git):
    return _import_report(
        report,
        storage,
        hosted,
        git,
        observer_samples=_observer_evidence()[0],
        observer_progress_log=_observer_evidence()[3],
    )


class FakeGit:
    def __init__(
        self,
        *,
        registered: bool = True,
        document_blob: str = DOC_BLOB,
        registry_blob: str = REGISTRY_BLOB,
    ):
        registry = json.loads((ROOT / REGISTRY_PATH).read_text(encoding="utf-8"))
        if not registered:
            registry["targets"] = [
                row for row in registry["targets"]
                if row.get("targetId") != "s11-ac11-composite-long-soak-v0"
            ]
        self.registry = json.dumps(registry)
        self.document_blob = document_blob
        self.registry_blob = registry_blob

    def tree(self, commit: str) -> str:
        assert commit == SOURCE
        return TREE

    def blob(self, commit: str, path: str) -> str:
        if path == REGISTRY_PATH:
            assert commit == SOURCE
            return self.registry_blob
        if path == DOC_PATH and commit in {DOC_COMMIT, SOURCE}:
            return self.document_blob
        raise AssertionError((commit, path))

    def show(self, commit: str, path: str) -> str:
        assert commit == SOURCE and path == REGISTRY_PATH
        return self.registry

    def is_ancestor(self, ancestor: str, descendant: str) -> bool:
        return descendant == SOURCE and ancestor in {DOC_COMMIT, SOURCE}


def _fixture(revision="inventory-five-node-r1") -> tuple[dict, dict, dict]:
    registry = json.loads((ROOT / REGISTRY_PATH).read_text(encoding="utf-8"))
    target = next(row for row in registry["targets"] if row["axis"] == "long-soak")
    metrics = {name: rule["value"] for name, rule in target["criteria"].items()}
    observer_summary = _observer_evidence(revision)[1]
    metrics["externalObserverCoveragePpm"] = observer_summary["coveragePpm"]
    report = {
        "schemaVersion": "1.0.0",
        "runPurpose": "s11-ac11-composite-long-soak",
        "sourceRunId": "physical-24h-fixture",
        "sourceHeadSha": SOURCE,
        "checkoutTreeSha": TREE,
        "cleanCheckout": True,
        "startedAt": "2026-09-01T00:00:00Z",
        "finishedAt": "2026-09-02T00:00:00Z",
        "artifactSha256": ARTIFACT,
        "artifactObservedSha256": ARTIFACT,
        "artifactExpiresAt": "2026-10-02T00:00:00Z",
        "inventoryRevision": revision,
        "environment": {**target["requiredEnvironment"], "comparableGroup": "physical-five-node-r1"},
        "operatorResources": ["G-19", "G-24"],
        "caseIdentities": list(CASE_IDENTITIES),
        "faultClasses": list(FAULT_CLASSES),
        "cases": [
            {"caseIdentity": identity, "verdict": "PASS", "faultClass": None}
            for identity in CASE_IDENTITIES
        ],
        "metrics": metrics,
        "cleanup": {"residueCount": 0},
        "externalObserverReceipt": copy.deepcopy(observer_summary["receipt"]),
        "storageReferenceSha256": "",
        "hostedReferenceSha256": "",
    }
    storage = {
        "kind": "s11-storage-physical-reference",
        "referenceOnly": True,
        "targetId": "s11-storage-soak-physical-reference-v0",
        "verdict": "MEASURED_PASS",
        "sourceHeadSha": SOURCE,
        "inventoryRevision": report["inventoryRevision"],
        "startedAt": report["startedAt"],
        "finishedAt": report["finishedAt"],
        "caseIdentitiesSha256": STORAGE_PHYSICAL_SHA256,
        "artifactSha256": "d" * 64,
    }
    hosted = {
        "kind": "s11-storage-reference-evidence",
        "referenceOnly": True,
        "executionLayer": "hosted-minio-postgresql",
        "verdict": "MEASURED_PASS",
        "sourceHeadSha": SOURCE,
        "caseIdentitiesSha256": HOSTED_STORAGE_SHA256,
        "artifactSha256": "e" * 64,
        "artifactObservedSha256": "e" * 64,
        "artifactAvailable": True,
        "artifactExpiresAt": "2026-10-02T00:00:00Z",
        "runConclusion": "success",
    }
    report["storageReferenceSha256"] = _canonical_sha(storage)
    report["hostedReferenceSha256"] = _canonical_sha(hosted)
    assert _canonical_sha(report["caseIdentities"]) == CASE_IDENTITIES_SHA256
    assert _canonical_sha(report["faultClasses"]) == FAULT_CLASSES_SHA256
    return report, storage, hosted


IN_WINDOW_FAULTS = "planned physical fault cases share the 24-hour external observer window"


def _failing_fixture() -> tuple[dict, dict, dict]:
    """The same report with one registered criterion missed, so it imports as MEASURED_FAIL."""
    report, storage, hosted = _fixture()
    report["metrics"]["memoryGrowthBytes"] += 268_435_457
    return report, storage, hosted


def test_a_pass_whose_fault_cases_share_the_observer_window_is_refused() -> None:
    """Prereg §1 keeps planned faults out of the 24-hour observer window; this report has its 14
    executed physical cases in exactly that window, so it cannot be a pass (owner decision on a
    separate case window pending)."""
    report, storage, hosted = _fixture()
    with pytest.raises(EvidenceImportError, match=IN_WINDOW_FAULTS):
        import_report(report, storage, hosted, FakeGit())


def test_a_failing_physical_report_is_accepted_by_the_ac11_aggregator() -> None:
    report, storage, hosted = _failing_fixture()
    git = FakeGit()
    envelope = import_report(report, storage, hosted, git)
    assert envelope["verdict"] == "MEASURED_FAIL"
    result = evaluate_axis(envelope, git, {}, datetime(2026, 9, 3, tzinfo=timezone.utc))
    assert result.verdict is Verdict.MEASURED_FAIL


def test_physical_import_requires_original_observer_samples() -> None:
    report, storage, hosted = _fixture()
    with pytest.raises(EvidenceImportError, match="samples are required"):
        _import_report(report, storage, hosted, FakeGit())


def test_physical_import_requires_the_ten_minute_progress_log() -> None:
    report, storage, hosted = _fixture()
    with pytest.raises(EvidenceImportError, match="progress log is required"):
        _import_report(
            report, storage, hosted, FakeGit(), observer_samples=_observer_evidence()[0]
        )


def test_accepted_envelope_reports_record_integrity_and_service_health_separately() -> None:
    report, storage, hosted = _failing_fixture()
    envelope = import_report(report, storage, hosted, FakeGit())
    progress = envelope["externalObserverProgress"]
    assert progress["recordIntegrity"] == "OK" and progress["serviceHealth"] == "HEALTHY"
    assert progress["expectedIntervals"] == 144 == progress["verifiedIntervals"]
    assert progress["healthyIntervals"] == 144
    assert progress["unhealthyIntervals"] == progress["unverifiedIntervals"] == []
    assert progress["unprovenOnTimeIntervals"] == [] and progress["windowReasons"] == []
    # Per device over the window and per device in every interval, failures or not.
    assert set(progress["deviceTotals"]) == {"PC1", "PC2", "PC3", "PC4", "PC5"}
    assert all(row["abnormalSamples"] == 0 for row in progress["deviceTotals"].values())
    assert all(row["sampleCount"] == 8_640 for row in progress["deviceTotals"].values())
    assert len(progress["intervalAbnormalSamples"]) == 144
    assert progress["intervalAbnormalSamples"][0]["devices"] == dict.fromkeys(
        ("PC1", "PC2", "PC3", "PC4", "PC5"), 0
    )
    assert [row["interval"] for row in progress["recordSha256"]] == list(range(1, 145))
    assert progress["progressPolicy"]["failureRunSeconds"] == 60
    assert progress["progressPolicy"]["intervalAbnormalSampleLimit"] == 3
    assert progress["progressPolicy"]["windowAbnormalSamplePpmLimit"] == 10_000
    assert progress["progressPolicy"]["onTimeGraceSeconds"] == 60
    assert progress["progressPolicy"]["heartbeatFreshSeconds"] == 15
    assert progress["progressPolicy"]["heartbeatDepartureSeconds"] == 60


@pytest.mark.parametrize("keep", [0, 3, 143])
def test_missing_ten_minute_records_cannot_measure_pass(tmp_path, keep) -> None:
    report, storage, hosted = _fixture()
    lines = _observer_evidence()[3].read_text(encoding="utf-8").splitlines()
    assert len(lines) == 144
    partial = tmp_path / "partial.progress.jsonl"
    partial.write_text("".join(line + "\n" for line in lines[:keep]), encoding="utf-8")
    with pytest.raises(EvidenceImportError, match="recordIntegrity=INCOMPLETE"):
        _import_report(
            report,
            storage,
            hosted,
            FakeGit(),
            observer_samples=_observer_evidence()[0],
            observer_progress_log=partial,
        )


def test_a_tampered_ten_minute_record_refuses_the_import(tmp_path) -> None:
    report, storage, hosted = _fixture()
    records = [
        json.loads(line)
        for line in _observer_evidence()[3].read_text(encoding="utf-8").splitlines()
    ]
    records[70]["interval"]["devices"]["PC3"]["maxAgeMillis"] = 1
    forged = tmp_path / "forged.progress.jsonl"
    forged.write_text("".join(json.dumps(r) + "\n" for r in records), encoding="utf-8")
    with pytest.raises(EvidenceImportError, match="progress log is invalid"):
        _import_report(
            report,
            storage,
            hosted,
            FakeGit(),
            observer_samples=_observer_evidence()[0],
            observer_progress_log=forged,
        )


def test_registry_blob_and_required_axis_are_repin_bound() -> None:
    raw = (ROOT / REGISTRY_PATH).read_bytes()
    blob = hashlib.sha1(b"blob " + str(len(raw)).encode() + b"\0" + raw).hexdigest()
    assert blob == REGISTRY_BLOB
    registry = json.loads(raw)
    assert sum(row.get("targetId") == "s11-ac11-composite-long-soak-v0" for row in registry["targets"]) == 1
    assert REQUIRED_TARGET_BY_AXIS["long-soak"] == "s11-ac11-composite-long-soak-v0"


def test_patch_records_both_migration_source_document_repins() -> None:
    patch = json.loads(PATCH_PATH.read_text(encoding="utf-8"))
    expected_before = {
        "commit": "d55c97a0e2ba5248f60a498272dfda2a882c3a0a",
        "path": "docs/vault/30_Development/S11_AC11_migration_restore_target_v0.md",
        "blob": "dc1db2587dacc461a2814d45e11610d8d5973181",
    }
    expected_after = {
        "commit": "4c68bc8e086d9b68c14a386264b630ffa4bc8c8e",
        "path": "docs/vault/30_Development/S11_AC11_migration_restore_target_v0.md",
        "blob": "55ee8b65a62a25f5a027770cf602ae2ecc62e45c",
    }
    assert {
        row["targetId"] for row in patch["modifiedTargets"]
    } == {
        "s11-irreversible-restore-forward-v0",
        "s11-migration-reversible-roundtrip-v1",
    }
    assert all(row["previousSourceDocument"] == expected_before for row in patch["modifiedTargets"])
    assert all(row["resultSourceDocument"] == expected_after for row in patch["modifiedTargets"])


def test_predecessor_registry_blob_fails_closed() -> None:
    report, storage, hosted = _fixture()
    with pytest.raises(EvidenceImportError, match="reviewed registry blob"):
        import_report(
            report,
            storage,
            hosted,
            FakeGit(registry_blob="c08a45f8cd3a32fe6631d7f135496a5e7809ee2d"),
        )


def test_missing_operator_resources_remain_blocked_external() -> None:
    report, storage, hosted = _fixture()
    report["operatorResources"] = ["G-19"]
    assert import_report(report, storage, hosted, FakeGit()) == {
        "axis": "long-soak", "verdict": "BLOCKED_EXTERNAL", "blocker": "G-24"
    }


def test_absent_registry_target_is_not_registered() -> None:
    assert readiness(SOURCE, {"G-19", "G-24"}, FakeGit(registered=False)) == {
        "axis": "long-soak", "verdict": "NOT_REGISTERED", "reason": "target is absent"
    }


@pytest.mark.parametrize(
    "mutation, message",
    [
        (lambda r, s, h: r["caseIdentities"].pop(), "case identities"),
        (lambda r, s, h: r["cases"].__setitem__(1, copy.deepcopy(r["cases"][0])), "identity or verdict"),
        (lambda r, s, h: r["cases"][0].update(verdict="FAIL", faultClass="UNKNOWN"), "unknown fault class"),
        (lambda r, s, h: r["cases"][1].update(verdict="FAIL", faultClass="THERMAL_CRITICAL"), "does not match"),
        (lambda r, s, h: r["environment"].update(eligibleNodeCount=5), "physical environment"),
        (lambda r, s, h: s.update(sourceHeadSha="f" * 40), "same run window"),
        (lambda r, s, h: h.update(sourceHeadSha="f" * 40), "same-source reference"),
        (lambda r, s, h: r["metrics"].update(requiredCaseCount=13), "derived metrics"),
        (lambda r, s, h: r["externalObserverReceipt"].update(coveragePpm=1), "observer receipt"),
        (lambda r, s, h: r.update(startedAt="2026-09-01T00:00:01Z", finishedAt="2026-09-02T00:00:01Z"), "report window"),
        (lambda r, s, h: r["externalObserverReceipt"].update(samplesSha256="0" * 64), "original samples"),
        (
            lambda r, s, h: r["externalObserverReceipt"].update(
                selfObserved=True,
                selfObservedTargetAlias="PC5",
                independentExternalObservation=False,
            ),
            "independent, not self-observed",
        ),
        (
            lambda r, s, h: r["externalObserverReceipt"].pop("independentExternalObservation"),
            "receipt is malformed",
        ),
    ],
)
def test_identity_topology_child_and_receipt_mutations_fail_closed(mutation, message: str) -> None:
    report, storage, hosted = _fixture()
    mutation(report, storage, hosted)
    report["storageReferenceSha256"] = _canonical_sha(storage)
    report["hostedReferenceSha256"] = _canonical_sha(hosted)
    with pytest.raises(EvidenceImportError, match=message):
        import_report(report, storage, hosted, FakeGit())


def test_child_digest_substitution_fails_closed() -> None:
    report, storage, hosted = _fixture()
    storage["artifactSha256"] = "0" * 64
    with pytest.raises(EvidenceImportError, match="storage reference digest"):
        import_report(report, storage, hosted, FakeGit())


@pytest.mark.parametrize(
    "mutation",
    [
        lambda hosted: hosted.update(runConclusion="failure"),
        lambda hosted: hosted.update(verdict="MEASURED_FAIL"),
        lambda hosted: hosted.update(artifactAvailable=False),
        lambda hosted: hosted.update(artifactExpiresAt="2026-09-01T12:00:00Z"),
    ],
)
def test_red_or_unavailable_hosted_drift_reference_fails_closed(mutation) -> None:
    report, storage, hosted = _fixture()
    mutation(hosted)
    report["hostedReferenceSha256"] = _canonical_sha(hosted)
    with pytest.raises(EvidenceImportError, match="hosted drift"):
        import_report(report, storage, hosted, FakeGit())


def test_failed_case_cannot_be_hidden_by_passing_metrics() -> None:
    report, storage, hosted = _fixture()
    report["cases"][1].update(verdict="FAIL", faultClass="CLOCK_SYNC_UNAVAILABLE")
    with pytest.raises(EvidenceImportError, match="no failed registered criterion"):
        import_report(report, storage, hosted, FakeGit())


def test_operator_resource_identifiers_are_closed() -> None:
    report, storage, hosted = _fixture()
    report["operatorResources"].append("G-999")
    with pytest.raises(EvidenceImportError, match="operatorResources"):
        import_report(report, storage, hosted, FakeGit())


def test_target_source_document_drift_fails_closed() -> None:
    report, storage, hosted = _fixture()
    with pytest.raises(EvidenceImportError, match="source document blob"):
        import_report(report, storage, hosted, FakeGit(document_blob="0" * 40))


def test_preregistered_fault_window_preserves_quiet_observation():
    from datetime import timedelta
    from tools.import_ac11_composite_long_soak import FAULT_TIMINGS

    report, storage, hosted = _fixture()
    first = datetime(2026, 9, 3, tzinfo=timezone.utc)
    window = {"from": first.isoformat(), "through": (first + timedelta(hours=1)).isoformat()}
    events = {}
    for name in CASE_IDENTITIES:
        key = FAULT_TIMINGS.get(name.split("/")[0])
        if key:
            events[name] = {"injectedAt": first.isoformat(),
                            "recoveredAt": (first + timedelta(seconds=report["metrics"][key])).isoformat()}

    def evaluate(registered, timeline):
        return _import_report(report, storage, hosted, FakeGit(), _observer_evidence()[0],
                              _observer_evidence()[3], approved_fault_window=registered,
                              fault_events=timeline)

    assert evaluate(window, events)["verdict"] == "MEASURED_PASS"
    with pytest.raises(EvidenceImportError, match="overlaps"):
        evaluate({**window, "from": report["startedAt"]}, events)
    with pytest.raises(EvidenceImportError, match="exact planned"):
        evaluate(window, {})
    first_case = next(iter(events))
    with pytest.raises(EvidenceImportError, match="outside"):
        evaluate(window, {**events, first_case: {**events[first_case], "injectedAt": report["startedAt"]}})
    with pytest.raises(EvidenceImportError, match="differs"):
        evaluate(window, {**events, first_case: {**events[first_case], "recoveredAt": window["through"]}})
