"""PG-free contract tests for the hosted S11-ST fault-evidence lane."""

from __future__ import annotations

import copy
from datetime import datetime, timezone
import functools
import hashlib
import importlib.util
import io
import json
from pathlib import Path
import sys
import xml.etree.ElementTree as ET
import zipfile

import pytest


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))

import import_s11_storage_failure_hosted_evidence as importer  # noqa: E402
import run_s11_storage_failure_hosted as producer  # noqa: E402


def test_default_collection_skips_the_label_gated_hosted_case(monkeypatch):
    case_path = ROOT / "tests" / "integration" / "test_s11_storage_failure_hosted.py"
    spec = importlib.util.spec_from_file_location("s11_hosted_case_opt_in_test", case_path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    monkeypatch.delenv("INV_S11_STORAGE_REPORT", raising=False)

    with pytest.raises(
        pytest.skip.Exception,
        match="run only through S11 Storage Failure Hosted Reference opt-in lane",
    ):
        module.test_hosted_storage_failure_reference_matrix(None)


SOURCE = "a" * 40
TREE = "b" * 40
BLOBS = {
    producer.PRODUCER_PATH: "c" * 40,
    producer.RECOVERY_PROBE_PATH: "d" * 40,
    producer.HARNESS_PATH: "e" * 40,
}


class FakeGit:
    def tree(self, commit: str) -> str:
        assert commit == SOURCE
        return TREE

    def blob(self, commit: str, path: str) -> str:
        assert commit == SOURCE
        return BLOBS[path]


def compact_sha(values: tuple[str, ...]) -> str:
    return hashlib.sha256(
        json.dumps(list(values), ensure_ascii=False, separators=(",", ":")).encode()
    ).hexdigest()


def matching_case(identity: str) -> dict:
    attempted = 8 if identity.endswith("concurrent-8") else 1
    values = copy.deepcopy(producer.EXPECTED_INVARIANTS[identity])
    if identity.startswith("BAK-"):
        values["settingsSha256"] = "f" * 64
    return producer._receipt(
        identity,
        copy.deepcopy(producer.EXPECTED[identity]),
        attempted_count=attempted,
        **values,
    )


def environment() -> dict:
    return {
        "topology": "hosted-single-runner",
        "runnerOs": "linux",
        "runnerArch": "x86_64",
        "pythonVersion": "3.12.11",
        "postgresqlVersion": "16.10",
        "minioImageDigest": "sha256:" + "1" * 64,
        "archiveImageDigest": "sha256:" + "2" * 64,
        "minioExposure": "loopback-only",
        "archiveNetworkInternal": True,
        "archivePublishedPortCount": 0,
        "githubSecretCount": 0,
        "artifactRetentionDays": 30,
    }


def report(executor=matching_case) -> dict:
    return producer.build_report(
        executor,
        source_run_id="36399999999-1",
        source_head_sha=SOURCE,
        checkout_tree_sha=TREE,
        clean_checkout=True,
        producer_blob=BLOBS[producer.PRODUCER_PATH],
        recovery_probe_blob=BLOBS[producer.RECOVERY_PROBE_PATH],
        harness_blob=BLOBS[producer.HARNESS_PATH],
        started_at="2026-09-28T08:00:00Z",
        environment=environment(),
    )


def test_frozen_hosted_identity_hash_is_exact_and_within_universe():
    assert tuple(sorted(producer.HOSTED_CASES)) == producer.HOSTED_CASES
    assert compact_sha(producer.HOSTED_CASES) == producer.HOSTED_SHA256
    assert len(producer.HOSTED_CASES) == 10
    assert set(producer.HOSTED_CASES).issubset(producer.UNIVERSE_CASES)


def test_positive_report_imports_as_reference_only_pass():
    raw = report()
    evidence = importer.import_evidence(raw, producer.junit_xml(raw), FakeGit())
    assert evidence["referenceOnly"] is True
    assert evidence["axis"] is None and evidence["targetRef"] is None
    assert evidence["verdict"] == "MEASURED_PASS"
    assert evidence["caseIdentitiesSha256"] == producer.HOSTED_SHA256
    assert evidence["cleanup"] == {"performed": True, "residueCount": 0}
    assert evidence["metrics"] == {
        "attemptedCaseCount": 10,
        "classificationMismatchCount": 0,
        "falseSuccessCount": 0,
        "unexpectedErrorCount": 0,
        "quotaOvershootBytes": 0,
        "committedObjectLossCount": 0,
        "partialResidueCount": 0,
        "tempResidueCount": 0,
            "cleanupResidueCount": 0,
            "providerPutCount": 1,
            "concurrencyBarrierCount": 9,
            "archivedCountDelta": None,
            "failedCountDelta": None,
            "unobservedInvariantCount": 0,
            "observedCaseCountByMetric": {
            "quotaOvershootBytes": 8,
            "committedObjectLossCount": 8,
            "partialResidueCount": 8,
            "tempResidueCount": 8,
                "cleanupResidueCount": 10,
                "providerPutCount": 3,
                "concurrencyBarrierCount": 2,
                "archivedCountDelta": 0,
                "failedCountDelta": 0,
            },
            "cleanupResidueLowerBound": 0,
            "cleanupResidueComplete": True,
    }


def test_product_finding_is_preserved_as_measured_fail_without_invalidating_run():
    def executor(identity: str) -> dict:
        value = matching_case(identity)
        if identity == "OBJ-03/s3/metadata-digest":
            value["actualSurface"] = {"kind": "success"}
            value["matched"] = False
            value["observedFindingCount"] = 1
        return value

    raw = report(executor)
    evidence = importer.import_evidence(raw, producer.junit_xml(raw), FakeGit())
    assert raw["findingCount"] == 1
    assert evidence["verdict"] == "MEASURED_FAIL"
    assert evidence["metrics"]["falseSuccessCount"] == 1


def test_case_exception_is_preserved_and_later_cases_still_execute():
    visited = []

    def executor(identity: str) -> dict:
        visited.append(identity)
        if identity == producer.HOSTED_CASES[1]:
            raise RuntimeError("private diagnostic must not escape")
        return matching_case(identity)

    raw = report(executor)
    assert tuple(visited) == producer.HOSTED_CASES
    failed = raw["cases"][1]
    assert failed["actualSurface"] == {"kind": "unexpected", "class": "RuntimeError"}
    assert failed["injectionObserved"] is False
    assert raw["findingCount"] == 1
    assert "private diagnostic" not in json.dumps(raw)
    evidence = importer.import_evidence(raw, producer.junit_xml(raw), FakeGit())
    assert evidence["verdict"] == "MEASURED_FAIL"


def test_finished_at_is_sampled_after_all_cases(monkeypatch):
    values = iter(["2026-09-28T08:02:00Z"])
    monkeypatch.setattr(producer, "utc_now", lambda: next(values))
    raw = report()
    assert raw["finishedAt"] == "2026-09-28T08:02:00Z"


def test_importer_rejects_zero_duration_and_unregistered_metric_observation():
    raw = report()
    raw["finishedAt"] = raw["startedAt"]
    with pytest.raises(importer.HostedEvidenceImportError, match="later than startedAt"):
        importer.import_evidence(raw, producer.junit_xml(raw), FakeGit())

    raw = report()
    raw["cases"][0]["tempResidueCount"] = 0
    with pytest.raises(importer.HostedEvidenceImportError, match="unregistered metric"):
        importer.import_evidence(raw, producer.junit_xml(raw), FakeGit())


def test_archive_verifier_is_configuration_only_and_pitr_stays_unobserved():
    expected_exit = {
        "BAK-01/postgresql/archive-command-false": "zero-observed",
        "BAK-03/postgresql/archive-command-true-empty": "nonzero-observed",
    }
    for identity, exit_class in expected_exit.items():
        invariants = producer.EXPECTED_INVARIANTS[identity]
        assert invariants["verifierExitClass"] == exit_class
        assert invariants["pitrVerified"] is None
    for identity in producer.HOSTED_CASES[5:]:
        assert producer.EXPECTED_INVARIANTS[identity]["quotaOvershootBytes"] == 0


def test_importer_cli_returns_zero_for_valid_measured_fail(tmp_path, monkeypatch):
    raw = report()
    raw["cases"][0]["actualSurface"] = {"kind": "unexpected", "class": "InjectedFinding"}
    raw["cases"][0]["matched"] = False
    raw["cases"][0]["observedFindingCount"] = 1
    raw["findingCount"] = 1
    report_path = tmp_path / "raw.json"
    junit_path = tmp_path / "raw.xml"
    output_path = tmp_path / "evidence.json"
    report_path.write_text(json.dumps(raw), encoding="utf-8")
    junit_path.write_bytes(producer.junit_xml(raw))
    monkeypatch.setattr(importer, "RepositoryGit", lambda _root: FakeGit())
    assert importer.main([
        "--report", str(report_path),
        "--junit", str(junit_path),
        "--output", str(output_path),
    ]) == 0
    assert json.loads(output_path.read_text(encoding="utf-8"))["verdict"] == "MEASURED_FAIL"


@pytest.mark.parametrize(
    "mutation, message",
    [
        (lambda value: value.update(referenceOnly=False), "reference-only"),
        (lambda value: value.update(axis="long-soak"), "reference-only"),
        (lambda value: value.update(tierCaseIdentitiesSha256="0" * 64), "identity hash"),
        (lambda value: value.update(cleanCheckout=False), "clean checkout"),
        (lambda value: value.update(checkoutTreeSha="c" * 40), "checkout tree"),
        (lambda value: value["producerFile"].update(blob="0" * 40), "producerFile"),
        (lambda value: value["environment"].update(runnerOs="windows"), "runner OS"),
        (lambda value: value["environment"].update(minioImageDigest="latest"), "image digest"),
        (lambda value: value["cases"].pop(), "case count"),
        (lambda value: value["cases"].__setitem__(1, copy.deepcopy(value["cases"][0])), "identities"),
        (lambda value: value["cases"][0].update(injectionObserved=False), "injection"),
        (lambda value: value["cases"][0].update(attemptedCount=2), "attempt"),
        (lambda value: value["cases"][0].update(expectedSurface={"kind": "success"}), "expected surface"),
        (lambda value: value["cases"][0].update(settingsSha256=None), "settings receipt"),
        (lambda value: value["cases"][2].update(dbRowDelta=1), "finding fields"),
        (lambda value: value["cleanup"].update(residueCount=1), "cleanup receipt"),
        (lambda value: value.update(operatorCredential="redacted"), "forbidden"),
    ],
)
def test_raw_report_mutations_fail_closed(mutation, message):
    raw = report()
    junit = producer.junit_xml(raw)
    mutation(raw)
    with pytest.raises(importer.HostedEvidenceImportError, match=message):
        importer.import_evidence(raw, junit, FakeGit())


def test_unknown_well_formed_surface_is_a_measured_finding():
    raw = report()
    case = raw["cases"][5]
    case["actualSurface"] = {"kind": "problem", "code": "STORE-0001", "status": 503, "retryable": True}
    case["matched"] = False
    case["observedFindingCount"] = 1
    raw["findingCount"] = 1
    evidence = importer.import_evidence(raw, producer.junit_xml(raw), FakeGit())
    assert evidence["verdict"] == "MEASURED_FAIL"
    assert evidence["metrics"]["classificationMismatchCount"] == 1


@pytest.mark.parametrize(
    "mutation, message",
    [
        (lambda root: root.set("tests", "9"), "identity or counts"),
        (lambda root: root.findall("testcase")[0].set("name", "unknown"), "identities"),
        (lambda root: root.findall("testcase")[0].append(ET.Element("skipped")), "result shape"),
    ],
)
def test_junit_mutations_fail_closed(mutation, message):
    raw = report()
    root = ET.fromstring(producer.junit_xml(raw))
    mutation(root)
    with pytest.raises(importer.HostedEvidenceImportError, match=message):
        importer.import_evidence(raw, ET.tostring(root), FakeGit())


def test_workflow_is_opt_in_exact_head_reference_only_and_non_cancelling():
    workflow = (ROOT / ".github/workflows/s11-storage-failure-hosted.yml").read_text(encoding="utf-8")
    assert "run-s11-storage" in workflow
    assert "cancel-in-progress: false" in workflow
    assert "ref: ${{ env.SOURCE_HEAD_SHA }}" in workflow
    assert "fetch-depth: 0" in workflow
    assert "--publish 127.0.0.1:9000:9000" in workflow
    assert "secrets." not in workflow
    assert "referenceOnly" in workflow
    assert "axis'] is None" in workflow and "targetRef'] is None" in workflow
    assert "'NOT_OBSERVED'" in workflow


def test_fault_transport_preserves_real_reads_and_injects_only_one_put(monkeypatch):
    class Control:
        def __init__(self):
            self.calls = []

        def put(self, key, body, digest):
            self.calls.append((key, body, digest))
            return producer.HttpResponse(200, {"x-amz-version-id": "stored-generation"}, b"")

    control = Control()
    transport = producer._FaultTransport(control, "safe-key", "success-partial", b"partial")
    monkeypatch.setattr(
        transport.delegate,
        "request",
        lambda method, url, headers, body: producer.HttpResponse(200, {"x": "y"}, b"read"),
    )
    result = transport.request("PUT", "ignored", {}, b"full")
    assert result.status == 200 and transport.observed is True
    # The acknowledgement carries the stored generation's provider headers.
    assert result.headers == {"x-amz-version-id": "stored-generation"}
    assert control.calls[0][0] == "safe-key" and control.calls[0][1] == b"partial"
    assert transport.request("GET", "safe", {}, b"").body == b"read"


def test_budget_upsert_uses_the_actual_composite_primary_key():
    class Connection:
        call = None

        def execute(self, statement, params):
            self.call = (statement, params)

    connection = Connection()
    producer._set_budget(connection, "tenant", "project", 63)
    statement, params = connection.call
    assert "ON CONFLICT(tenant_id,project_id)" in statement
    assert params == ("tenant", "project", 63)


def artifact_bundle(raw: dict) -> tuple[bytes, dict, dict]:
    junit = producer.junit_xml(raw)
    reference = importer.import_evidence(raw, junit, FakeGit())
    stream = io.BytesIO()
    with zipfile.ZipFile(stream, "w", zipfile.ZIP_DEFLATED) as archive:
        archive.writestr("evidence/" + importer.RAW_REPORT_NAME, json.dumps(raw))
        archive.writestr("evidence/" + importer.RAW_JUNIT_NAME, junit)
        archive.writestr("evidence/" + importer.REFERENCE_NAME, json.dumps(reference))
    payload = stream.getvalue()
    run = {
        "id": 36399999999,
        "run_attempt": 1,
        "status": "completed",
        "conclusion": "success",
        "head_sha": SOURCE,
    }
    artifact = {
        "id": 10999999999,
        "name": f"s11-storage-hosted-{SOURCE}",
        "expired": False,
        "expires_at": "2026-10-28T08:00:00Z",
        "digest": "sha256:" + hashlib.sha256(payload).hexdigest(),
        "workflow_run": {"id": 36399999999, "head_sha": SOURCE},
    }
    return payload, run, artifact


def test_offline_artifact_binds_zip_run_artifact_and_recomputed_reference():
    payload, run, artifact = artifact_bundle(report())
    value = importer.import_artifact(
        payload,
        run_metadata=run,
        artifact_metadata=artifact,
        git=FakeGit(),
        now=datetime(2026, 9, 28, 9, tzinfo=timezone.utc),
    )
    assert value["artifactId"] == "10999999999"
    assert value["artifactSha256"] == hashlib.sha256(payload).hexdigest()
    assert value["runConclusion"] == "success"


@pytest.mark.parametrize(
    "mutation,message",
    [
        (lambda _run, artifact: artifact.update(digest="sha256:" + "0" * 64), "digest"),
        (lambda run, _artifact: run.update(conclusion="failure"), "did not complete"),
        (lambda run, _artifact: run.update(head_sha="f" * 40), "head differs"),
        (lambda run, _artifact: run.update(run_attempt=2), "sourceRunId"),
        (lambda _run, artifact: artifact.update(expired=True), "expired"),
    ],
)
def test_offline_artifact_metadata_mutations_fail_closed(mutation, message):
    payload, run, artifact = artifact_bundle(report())
    mutation(run, artifact)
    with pytest.raises(importer.HostedEvidenceImportError, match=message):
        importer.import_artifact(
            payload,
            run_metadata=run,
            artifact_metadata=artifact,
            git=FakeGit(),
            now=datetime(2026, 9, 28, 9, tzinfo=timezone.utc),
        )


def test_cleanup_inventory_and_migration_fixture_cover_merged_inputs():
    cleanup = (ROOT / "tools" / "cleanup_owned_docker.py").read_text(encoding="utf-8")
    for label in (
        "ai.saintvision.s11-storage",
        "ai.saintvision.s11-storage-minio",
        "ai.saintvision.s11-storage-network",
    ):
        assert label in cleanup
    manifest = json.loads(
        (ROOT / "docs/vault/30_Development/Evidence/s11-migration-fixture-manifest-v0.json")
        .read_text(encoding="utf-8")
    )
    assert {row["revision"] for row in manifest["revisions"]} >= {"0047_audit_events_isolation"}


_OBJ04_BODY = b"saintvision-s11-hosted-object"
_AMBIGUOUS = "OBJ-04/s3/ambiguous-put-different-byte"
_PARTIAL = "OBJ-04/s3/success-partial"


def _obj04(identity, part_status, part_body, canonical_status=404):
    alternate = b"different-immutable-byte" if "ambiguous" in identity else _OBJ04_BODY[:7]
    return producer.obj04_residue(
        identity,
        body=_OBJ04_BODY,
        alternate=alternate,
        part_status=part_status,
        part_body=part_body,
        canonical_status=canonical_status,
    )


@pytest.mark.parametrize(
    ("identity", "part_status", "part_body", "canonical_status", "expected"),
    [
        # Run 46888886589 shape: the pre-existing object survives untouched.
        pytest.param(_AMBIGUOUS, 200, b"different-immutable-byte", 404, (0, 0), id="ambiguous-preserved"),
        pytest.param(_AMBIGUOUS, 404, b"", 404, (0, 1), id="ambiguous-deleted-is-loss"),
        pytest.param(_AMBIGUOUS, 200, _OBJ04_BODY, 404, (0, 1), id="ambiguous-overwritten-is-loss"),
        pytest.param(_AMBIGUOUS, 200, b"saintvi", 404, (1, 1), id="ambiguous-unexplained-bytes"),
        pytest.param(_AMBIGUOUS, 200, b"different-immutable-byte", 200, (1, 0), id="ambiguous-canonical-partial"),
        # Run 46888886589 shape: the product's own truncated bytes remain.
        pytest.param(_PARTIAL, 200, b"saintvi", 404, (1, 0), id="partial-residue-stays-a-finding"),
        pytest.param(_PARTIAL, 404, b"", 404, (0, 0), id="partial-removed"),
        pytest.param(_PARTIAL, 200, _OBJ04_BODY, 404, (0, 0), id="partial-full-body"),
        pytest.param(_PARTIAL, 404, b"", 200, (1, 0), id="partial-canonical-partial"),
        pytest.param(_PARTIAL, 503, b"", 404, (None, None), id="part-status-unknown"),
        pytest.param(_AMBIGUOUS, 200, b"different-immutable-byte", 500, (None, None), id="canonical-status-unknown"),
    ],
)
def test_obj04_residue_is_classified_by_who_wrote_the_surviving_bytes(
    identity, part_status, part_body, canonical_status, expected
):
    assert _obj04(identity, part_status, part_body, canonical_status) == expected


def test_obj04_residue_refuses_other_cases():
    with pytest.raises(ValueError):
        _obj04("OBJ-01/s3/body-byte", 200, b"x")


def _obj04_receipt(identity, partial, loss):
    values = copy.deepcopy(producer.EXPECTED_INVARIANTS[identity])
    values.update(
        dbRowDelta=1,
        readyTransitionCount=0,
        partialResidueCount=partial,
        committedObjectLossCount=loss,
        tempResidueCount=None,
        providerPutCount=1,
    )
    return producer._receipt(identity, copy.deepcopy(producer.EXPECTED[identity]), **values)


def test_preserved_ambiguous_object_matches_but_product_partial_stays_a_finding():
    assert _obj04_receipt(_AMBIGUOUS, *_obj04(_AMBIGUOUS, 200, b"different-immutable-byte"))["matched"]
    assert not _obj04_receipt(_AMBIGUOUS, *_obj04(_AMBIGUOUS, 404, b""))["matched"]
    assert not _obj04_receipt(_PARTIAL, *_obj04(_PARTIAL, 200, b"saintvi"))["matched"]
    assert _obj04_receipt(_PARTIAL, *_obj04(_PARTIAL, 404, b""))["matched"]


def test_run_46888886589_shape_reimports_as_measured_fail_with_one_finding():
    # Also the expected hosted shape: S3Objects.put never deletes after a
    # differing read-back, so the success-partial residue stays an honest,
    # unresolved finding.
    def executor(identity):
        if identity == _AMBIGUOUS:
            return _obj04_receipt(identity, *_obj04(identity, 200, b"different-immutable-byte"))
        if identity == _PARTIAL:
            return _obj04_receipt(identity, *_obj04(identity, 200, b"saintvi"))
        return matching_case(identity)

    raw = report(executor)
    evidence = importer.import_evidence(raw, producer.junit_xml(raw), FakeGit())
    assert raw["findingCount"] == 1
    assert evidence["verdict"] == "MEASURED_FAIL"
    assert evidence["metrics"]["partialResidueCount"] == 1
    assert evidence["metrics"]["committedObjectLossCount"] == 0


def test_s3_corruption_case_classifies_obj04_through_both_keys():
    import inspect

    source = inspect.getsource(producer._s3_corruption_case)
    assert "obj04_residue(" in source
    assert "control.get(part_locator)" in source
    assert "control.head(locator)" in source
    assert "provider_loss" in source.split("committedObjectLossCount=")[1].split("partialResidueCount=")[0]
    assert "observe_s3_temp_residue(" in source
    assert "tempResidueCount=temp_residue" in source


_OBSERVER_OWNER = "46897001230-1"
_OBSERVER_BUCKET = "saintvision-s11-storage-ci"
_OBSERVER_RUN_PREFIX = f"s11-hosted/{_OBSERVER_OWNER}"
_OBSERVER_LOCATOR = (
    f"{_OBSERVER_RUN_PREFIX}/case1/v1/tenants/aaaaaaaa-1111-4111-8111-111111111111/"
    "projects/proj1/objects/22222222-2222-4222-8222-222222222222"
)
_OBSERVER_PART = (
    f"{_OBSERVER_RUN_PREFIX}/case1/v1/tenants/aaaaaaaa-1111-4111-8111-111111111111/"
    "projects/proj1/objects/33333333-3333-4333-8333-333333333333"
)


def _observer_config(endpoint: str = "http://127.0.0.1:9000"):
    return producer.S3Config(
        endpoint=endpoint,
        bucket=_OBSERVER_BUCKET,
        access_key="s11-storage-ci",
        secret_key="s11-storage-ci-only",
        region="us-east-1",
    )


def _completed(stdout: bytes = b"", stderr: bytes = b"", returncode: int = 0):
    import subprocess

    return subprocess.CompletedProcess(["mock"], returncode, stdout, stderr)


def _owned_docker(owner: str = _OBSERVER_OWNER, running: bool = True, returncode: int = 0):
    payload = json.dumps([
        {
            "State": {"Running": running},
            "Config": {"Labels": {producer._MINIO_CONTAINER_LABEL: owner}},
        }
    ]).encode("utf-8")
    return lambda *args, **kwargs: _completed(stdout=payload, returncode=returncode)


def _mc_json_lines(*entries: dict) -> bytes:
    return "".join(json.dumps(entry) + "\n" for entry in entries).encode("utf-8")


def _mc_file_entry(full_key: str, *, base_url: str | None = None, status: str = "success", **extra) -> dict:
    if base_url is None:
        base_url = f"http://127.0.0.1:9000/{_OBSERVER_BUCKET}/{_OBSERVER_RUN_PREFIX}/"
    rel = full_key.removeprefix(f"{_OBSERVER_RUN_PREFIX}/")
    return {"status": status, "type": "file", "key": rel, "url": base_url, **extra}


def _multipart_xml(
    uploads: list[tuple[str, str]] = (),
    *,
    bucket: str = _OBSERVER_BUCKET,
    prefix: str = "",
    truncated: str = "false",
    next_key_marker: str = "",
    next_upload_id_marker: str = "",
    xmlns: bool = True,
) -> bytes:
    ns = ' xmlns="http://s3.amazonaws.com/doc/2006-03-01/"' if xmlns else ""
    parts = [
        f"<ListMultipartUploadsResult{ns}>",
        f"<Bucket>{bucket}</Bucket>",
        f"<Prefix>{prefix}</Prefix>",
        f"<IsTruncated>{truncated}</IsTruncated>",
    ]
    if next_key_marker:
        parts.append(f"<NextKeyMarker>{next_key_marker}</NextKeyMarker>")
    if next_upload_id_marker:
        parts.append(f"<NextUploadIdMarker>{next_upload_id_marker}</NextUploadIdMarker>")
    for key, upload_id in uploads:
        parts.append(f"<Upload><Key>{key}</Key><UploadId>{upload_id}</UploadId></Upload>")
    parts.append("</ListMultipartUploadsResult>")
    return "".join(parts).encode("utf-8")


class _FakeMultipartTransport:
    def __init__(self, responses):
        self.responses = list(responses)
        self.calls = []

    def request(self, method, url, headers, body):
        self.calls.append((method, url, dict(headers), body))
        item = self.responses.pop(0)
        if isinstance(item, BaseException):
            raise item
        return item


def _empty_multipart_transport():
    return _FakeMultipartTransport([producer.HttpResponse(200, {}, _multipart_xml())])


def _fake_mc(
    *,
    stat_res=None,
    objects_res=None,
    calls: list | None = None,
):
    stat_default = _completed(stdout=_mc_json_lines({"status": "success", "type": "folder", "name": _OBSERVER_BUCKET}))
    obj_default = _completed(
        stdout=_mc_json_lines(
            _mc_file_entry(_OBSERVER_LOCATOR),
            _mc_file_entry(_OBSERVER_PART),
        )
    )

    def runner(container, mc_host, args):
        if calls is not None:
            calls.append((container, mc_host, args))
        if args[:2] == ("/usr/bin/mc", "stat"):
            return stat_default if stat_res is None else stat_res
        return obj_default if objects_res is None else objects_res

    return runner


def test_observe_s3_temp_residue_counts_zero_for_clean_run_scoped_inventory():
    calls = []
    mp_transport = _empty_multipart_transport()
    observed = producer.observe_s3_temp_residue(
        _observer_config(),
        owner=_OBSERVER_OWNER,
        run_prefix=_OBSERVER_RUN_PREFIX,
        allowed_keys={_OBSERVER_LOCATOR, _OBSERVER_PART},
        expected_present_keys={_OBSERVER_LOCATOR, _OBSERVER_PART},
        docker_runner=_owned_docker(),
        mc_runner=_fake_mc(calls=calls),
        multipart_transport=mp_transport,
    )
    assert observed == 0
    assert [args[:2] for _, _, args in calls] == [
        ("/usr/bin/mc", "stat"),
        ("/usr/bin/mc", "ls"),
    ]
    assert f"{_OBSERVER_BUCKET}/{_OBSERVER_RUN_PREFIX}/" in calls[1][2][-1]
    assert len(mp_transport.calls) == 1
    assert mp_transport.calls[0][0] == "GET"
    assert mp_transport.calls[0][1].endswith("?uploads=")


def test_observe_s3_temp_residue_counts_stray_objects_and_paginated_multipart_uploads():
    stray = f"{_OBSERVER_RUN_PREFIX}/case0/v1/tenants/t/projects/p/objects/tmp-stray"
    mp_a = f"{_OBSERVER_RUN_PREFIX}/case1/v1/tenants/t/projects/p/objects/multipart-a"
    mp_b = f"{_OBSERVER_RUN_PREFIX}/case1/v1/tenants/t/projects/p/objects/multipart-b"
    other_run_mp = "s11-hosted/other-run/case1/v1/tenants/t/projects/p/objects/unrelated"
    mp_transport = _FakeMultipartTransport([
        producer.HttpResponse(
            200,
            {},
            _multipart_xml(
                [(mp_a, "uid-1"), (mp_a, "uid-2"), (other_run_mp, "uid-other")],
                truncated="true",
                next_key_marker=other_run_mp,
                next_upload_id_marker="uid-other",
            ),
        ),
        producer.HttpResponse(
            200,
            {},
            _multipart_xml([(mp_b, "uid-3")], truncated="false"),
        ),
    ])
    observed = producer.observe_s3_temp_residue(
        _observer_config(),
        owner=_OBSERVER_OWNER,
        run_prefix=_OBSERVER_RUN_PREFIX,
        allowed_keys={_OBSERVER_LOCATOR, _OBSERVER_PART},
        expected_present_keys={_OBSERVER_PART},
        docker_runner=_owned_docker(),
        mc_runner=_fake_mc(
            objects_res=_completed(
                stdout=_mc_json_lines(
                    _mc_file_entry(_OBSERVER_PART),
                    _mc_file_entry(stray),
                )
            ),
        ),
        multipart_transport=mp_transport,
    )
    assert observed == 4
    assert len(mp_transport.calls) == 2
    assert "key-marker=" in mp_transport.calls[1][1]
    assert "upload-id-marker=uid-other" in mp_transport.calls[1][1]


def test_observe_s3_temp_residue_accepts_full_object_url_and_no_url_shapes():
    full_url = f"http://127.0.0.1:9000/{_OBSERVER_BUCKET}/{_OBSERVER_PART}"
    rel = _OBSERVER_PART.removeprefix(f"{_OBSERVER_RUN_PREFIX}/")
    for entry in (
        {"status": "success", "type": "file", "key": rel, "url": full_url},
        {"status": "success", "type": "file", "key": rel},
    ):
        observed = producer.observe_s3_temp_residue(
            _observer_config(),
            owner=_OBSERVER_OWNER,
            run_prefix=_OBSERVER_RUN_PREFIX,
            allowed_keys={_OBSERVER_LOCATOR, _OBSERVER_PART},
            expected_present_keys={_OBSERVER_PART},
            docker_runner=_owned_docker(),
            mc_runner=_fake_mc(objects_res=_completed(stdout=_mc_json_lines(entry))),
            multipart_transport=_empty_multipart_transport(),
        )
        assert observed == 0


@pytest.mark.parametrize(
    "kwargs",
    [
        pytest.param({"config": _observer_config("https://objects.example.com")}, id="non-loopback-endpoint"),
        pytest.param({"docker_runner": _owned_docker(owner="999999-1")}, id="unowned-minio-container"),
        pytest.param({"docker_runner": _owned_docker(running=False)}, id="stopped-minio-container"),
        pytest.param({"docker_runner": _owned_docker(returncode=1)}, id="docker-inspect-failed"),
        pytest.param({"mc_runner": _fake_mc(stat_res=_completed(returncode=1))}, id="bucket-stat-failed"),
        pytest.param({"mc_runner": _fake_mc(stat_res=_completed(stdout=b'{"status":"error"}\n'))}, id="bucket-stat-error-json"),
        pytest.param({"mc_runner": _fake_mc(objects_res=_completed(returncode=1))}, id="objects-ls-failed"),
        pytest.param({"mc_runner": _fake_mc(objects_res=_completed(stdout=_mc_json_lines(_mc_file_entry(_OBSERVER_PART)), stderr=b"warning"))}, id="objects-ls-stderr"),
        pytest.param({"mc_runner": _fake_mc(objects_res=_completed(stdout=b"{truncated"))}, id="objects-ls-partial-json"),
        pytest.param({"mc_runner": _fake_mc(objects_res=_completed(stdout=_mc_json_lines(_mc_file_entry(_OBSERVER_PART), {"status": "error"})))}, id="objects-ls-midstream-error"),
        pytest.param({"mc_runner": _fake_mc(objects_res=_completed(stdout=_mc_json_lines(_mc_file_entry(_OBSERVER_PART, isTruncated=True))))}, id="objects-ls-truncated-flag"),
        pytest.param({"mc_runner": _fake_mc(objects_res=_completed(stdout=b""))}, id="missing-positive-anchor-empty"),
        pytest.param({"mc_runner": _fake_mc(objects_res=_completed(stdout=_mc_json_lines(_mc_file_entry(_OBSERVER_LOCATOR))))}, id="missing-positive-anchor-partial"),
        pytest.param({"mc_runner": _fake_mc(objects_res=_completed(stdout=_mc_json_lines(_mc_file_entry(_OBSERVER_PART, base_url="http://127.0.0.1:9000/other-bucket/s11-hosted/46897001230-1/"))))}, id="wrong-bucket-url"),
        pytest.param({"mc_runner": _fake_mc(objects_res=_completed(stdout=_mc_json_lines({"status": "success", "type": "file", "key": "x", "url": f"http://127.0.0.1:9000/{_OBSERVER_BUCKET}/s11-hosted/other-run/"})))}, id="wrong-run-prefix-scope"),
        pytest.param({"multipart_transport": _FakeMultipartTransport([producer.HttpResponse(500, {}, b"")])}, id="multipart-http-500"),
        pytest.param({"multipart_transport": _FakeMultipartTransport([producer.HttpResponse(403, {}, b"")])}, id="multipart-http-403"),
        pytest.param({"multipart_transport": _FakeMultipartTransport([TimeoutError("s3 timeout")])}, id="multipart-transport-error"),
        pytest.param({"multipart_transport": _FakeMultipartTransport([producer.HttpResponse(200, {}, b"<broken")])}, id="multipart-malformed-xml"),
        pytest.param({"multipart_transport": _FakeMultipartTransport([producer.HttpResponse(200, {}, b"<Error><Code>AccessDenied</Code></Error>")])}, id="multipart-wrong-root-xml"),
        pytest.param({"multipart_transport": _FakeMultipartTransport([producer.HttpResponse(200, {}, _multipart_xml(bucket="other-bucket"))])}, id="multipart-wrong-bucket"),
        pytest.param({"multipart_transport": _FakeMultipartTransport([producer.HttpResponse(200, {}, _multipart_xml(prefix="s11-hosted/other/"))])}, id="multipart-wrong-prefix"),
        pytest.param({"multipart_transport": _FakeMultipartTransport([producer.HttpResponse(200, {}, _multipart_xml(truncated="maybe"))])}, id="multipart-invalid-truncated"),
        pytest.param({"multipart_transport": _FakeMultipartTransport([producer.HttpResponse(200, {}, _multipart_xml([(f"{_OBSERVER_RUN_PREFIX}/../escape", "uid-1")]))])}, id="multipart-traversal-key"),
        pytest.param({"multipart_transport": _FakeMultipartTransport([producer.HttpResponse(200, {}, _multipart_xml([(_OBSERVER_PART, "")]))])}, id="multipart-missing-upload-id"),
        pytest.param({"multipart_transport": _FakeMultipartTransport([producer.HttpResponse(200, {}, _multipart_xml([(_OBSERVER_PART, "uid-1")], truncated="true"))])}, id="multipart-truncated-without-markers"),
        pytest.param({"multipart_transport": _FakeMultipartTransport([
            producer.HttpResponse(200, {}, _multipart_xml([(_OBSERVER_PART, "uid-1")], truncated="true", next_key_marker=_OBSERVER_PART, next_upload_id_marker="uid-1")),
            producer.HttpResponse(200, {}, _multipart_xml([(_OBSERVER_PART, "uid-1")], truncated="true", next_key_marker=_OBSERVER_PART, next_upload_id_marker="uid-1")),
        ])}, id="multipart-pagination-stall-loop"),
        pytest.param({"run_prefix": "s11-hosted/other-owner"}, id="mismatched-run-prefix"),
    ],
)
def test_observe_s3_temp_residue_preserves_unknown_on_incomplete_or_untrusted_enumeration(kwargs):
    params = {
        "config": _observer_config(),
        "owner": _OBSERVER_OWNER,
        "run_prefix": _OBSERVER_RUN_PREFIX,
        "allowed_keys": {_OBSERVER_LOCATOR, _OBSERVER_PART},
        "expected_present_keys": {_OBSERVER_LOCATOR, _OBSERVER_PART},
        "docker_runner": _owned_docker(),
        "mc_runner": _fake_mc(),
        "multipart_transport": _empty_multipart_transport(),
    }
    params.update(kwargs)
    assert producer.observe_s3_temp_residue(**params) is None


def test_observe_s3_multipart_uploads_preserves_unknown_on_page_cap_overflow():
    pages = [
        producer.HttpResponse(
            200,
            {},
            _multipart_xml(
                [(f"{_OBSERVER_RUN_PREFIX}/case1/k-{i}", f"uid-{i}")],
                truncated="true",
                next_key_marker=f"{_OBSERVER_RUN_PREFIX}/case1/k-{i}",
                next_upload_id_marker=f"uid-{i}",
            ),
        )
        for i in range(producer._MAX_MULTIPART_PAGES + 1)
    ]
    assert producer.observe_s3_multipart_uploads(
        _observer_config(),
        run_prefix=_OBSERVER_RUN_PREFIX,
        transport=_FakeMultipartTransport(pages),
    ) is None


def test_observe_s3_temp_residue_preserves_unknown_above_enumeration_cap():
    over_cap = _mc_json_lines(
        *(
            _mc_file_entry(f"{_OBSERVER_RUN_PREFIX}/case1/k-{idx}")
            for idx in range(producer._MAX_ENUMERATED_ENTRIES + 1)
        )
    )
    assert producer.observe_s3_temp_residue(
        _observer_config(),
        owner=_OBSERVER_OWNER,
        run_prefix=_OBSERVER_RUN_PREFIX,
        allowed_keys={_OBSERVER_LOCATOR, _OBSERVER_PART},
        expected_present_keys={_OBSERVER_PART},
        docker_runner=_owned_docker(),
        mc_runner=_fake_mc(objects_res=_completed(stdout=over_cap)),
        multipart_transport=_empty_multipart_transport(),
    ) is None


def test_run_mc_readonly_rejects_mutating_subcommands_and_keeps_secret_out_of_argv(monkeypatch):
    with pytest.raises(ValueError, match="read-only"):
        producer._run_mc_readonly("c", "http://u:p@127.0.0.1:9000", ("/usr/bin/mc", "rm", "s11/b/k"))
    with pytest.raises(ValueError, match="read-only"):
        producer._run_mc_readonly("c", "http://u:p@127.0.0.1:9000", ("/usr/bin/mc", "cp", "a", "b"))

    captured = {}

    def fake_run(cmd, **kwargs):
        captured["cmd"] = cmd
        captured["env"] = kwargs["env"]
        return _completed(stdout=b"")

    monkeypatch.setattr(producer.subprocess, "run", fake_run)
    secret_host = "http://s11-storage-ci:super-secret-value@127.0.0.1:9000"
    res = producer._run_mc_readonly("minio-c", secret_host, ("/usr/bin/mc", "stat", "--json", "s11/b"))
    assert res is not None and res.returncode == 0
    assert "super-secret-value" not in " ".join(captured["cmd"])
    assert "-e" in captured["cmd"] and "MC_HOST_s11" in captured["cmd"]
    assert captured["env"]["MC_HOST_s11"] == secret_host


def test_expected_hosted_shape_with_observed_temp_residue_has_zero_unobserved_and_one_finding():
    def executor(identity):
        if identity == _AMBIGUOUS:
            r = _obj04_receipt(identity, *_obj04(identity, 200, b"different-immutable-byte"))
            r["tempResidueCount"] = 0
            return r
        if identity == _PARTIAL:
            r = _obj04_receipt(identity, *_obj04(identity, 200, b"saintvi"))
            r["tempResidueCount"] = 0
            return r
        return matching_case(identity)

    raw = report(executor)
    evidence = importer.import_evidence(raw, producer.junit_xml(raw), FakeGit())
    assert raw["findingCount"] == 1
    assert raw["unobservedInvariantCount"] == 0
    assert evidence["verdict"] == "MEASURED_FAIL"
    assert evidence["metrics"]["unobservedInvariantCount"] == 0
    assert evidence["metrics"]["observedCaseCountByMetric"]["tempResidueCount"] == 8
    assert evidence["metrics"]["partialResidueCount"] == 1
    assert evidence["metrics"]["committedObjectLossCount"] == 0




class _HttpBucket:
    """HTTP-level in-memory S3 bucket for the producer's real client path."""

    def __init__(self, versioned):
        self.versioned = versioned
        self.stacks = {}
        self.counter = 0

    def _key(self, url):
        from urllib.parse import parse_qs, unquote, urlsplit

        parts = urlsplit(url)
        key = unquote(parts.path.split("/", 2)[2])
        version = parse_qs(parts.query).get("versionId", [None])[0]
        return key, version

    def _current(self, key):
        stack = self.stacks.get(key, [])
        return stack[-1] if stack and not stack[-1].get("marker") else None

    def _response(self, version, body=True):
        headers = {
            "x-amz-meta-content-sha256": version["meta"],
            "content-length": str(len(version["body"])),
            "etag": '"' + hashlib.md5(version["body"], usedforsecurity=False).hexdigest() + '"',
        }
        if self.versioned:
            headers["x-amz-version-id"] = version["id"]
        return producer.HttpResponse(200, headers, version["body"] if body else b"")

    def request(self, method, url, headers, body):
        key, version_id = self._key(url)
        stack = self.stacks.setdefault(key, [])
        if method == "PUT":
            if headers.get("if-none-match") == "*" and self._current(key) is not None:
                return producer.HttpResponse(412, {}, b"")
            self.counter += 1
            version = {
                "id": f"generation-{self.counter}" if self.versioned else "null",
                "body": body,
                "meta": headers["x-amz-meta-content-sha256"],
            }
            stack[:] = [item for item in stack if item["id"] != "null"]
            stack.append(version)
            headers = {"etag": '"' + hashlib.md5(body, usedforsecurity=False).hexdigest() + '"'}
            if self.versioned:
                headers["x-amz-version-id"] = version["id"]
            return producer.HttpResponse(200, headers, b"")
        if method == "DELETE":
            if version_id is not None:
                stack[:] = [item for item in stack if item["id"] != version_id]
            elif self.versioned:
                stack.append({"id": "marker", "marker": True})
            else:
                stack.clear()
            return producer.HttpResponse(204, {}, b"")
        if version_id is None:
            version = self._current(key)
        else:
            version = next((item for item in stack if item["id"] == version_id and not item.get("marker")), None)
        if version is None:
            return producer.HttpResponse(404, {}, b"")
        return self._response(version, body=method == "GET")


@pytest.mark.parametrize("versioned", [True, False], ids=["versioned-bucket", "unversioned-bucket"])
def test_success_partial_through_the_real_client_path(monkeypatch, versioned):
    # The producer's own fault transport, product S3Objects and SigV4 client
    # over an in-memory bucket: the surface stays VERIFY-0010 either way; only
    # a bucket that assigns exact generations lets the product remove its own
    # partial, otherwise the residue stays an honest finding.
    bucket = _HttpBucket(versioned)
    config = producer.S3Config("http://bucket.test", "bucket", "AKID", "secret", "us-east-1")
    control = producer.S3Client(config, transport=bucket)
    body = _OBJ04_BODY
    alternate = body[:7]
    product_key = producer.S3Objects("s3-compatible-v1", "s11", control).locator(
        "11111111-1111-4111-8111-111111111111", "proj_s11", "objects",
        "33333333-3333-4333-8333-333333333333",
    )
    transport = producer._FaultTransport(control, product_key, "success-partial", alternate)
    monkeypatch.setattr(transport, "delegate", bucket)
    faulted = producer.S3Objects("s3-compatible-v1", "s11", producer.S3Client(config, transport=transport))
    with pytest.raises(producer.DomainError) as error:
        faulted.put(product_key, body, hashlib.sha256(body).hexdigest())
    assert (error.value.code, error.value.status, error.value.retryable) == ("VERIFY-0010", 422, False)
    part = control.get(product_key)
    partial, loss = producer.obj04_residue(
        _PARTIAL,
        body=body,
        alternate=alternate,
        part_status=part.status,
        part_body=part.body,
        canonical_status=404,
    )
    assert (partial, loss) == ((0, 0) if versioned else (1, 0))
    assert _obj04_receipt(_PARTIAL, partial, loss)["matched"] is versioned


# CAP-02: tempResidueCount was a hard-coded 0.  S11-ST design CAP-02 requires
# "partial/temp residue 0" and re-reading the temp key after the failure, and
# hard-coded invariants already cost the lane its first MEASURED_PASS, so the
# value has to come from the observer or stay unobserved.  The fakes below feed
# raw ``mc ls --json`` lines and ListMultipartUploads XML through the real
# inventory parser rather than returning a ready-made count.

_CAP02_OWNER = "46920861025-1"
_CAP02_RUN_PREFIX = f"s11-hosted/{_CAP02_OWNER}"
_CAP02_CASE_PREFIX = f"{_CAP02_RUN_PREFIX}/0123456789abcdef0123456789abcdef"
_CAP02_KEY = f"{_CAP02_CASE_PREFIX}/v1/tenants/t/projects/p/objects/part"
_CAP02_ANCHOR_PREFIX = f"{_CAP02_CASE_PREFIX}/s11-cap02-anchor-"


class _Cap02Control:
    """A control S3Client over an in-memory bucket.

    PUT honours ``If-None-Match: *`` like the real client, so an existing key
    answers 412.  ``head_status`` overrides HEAD for one key without changing
    what the listing sees, which is how HEAD and the listing are made to
    disagree.  ``*_raises`` makes one request time out; ``put_stores_then_raises``
    models a timed-out PUT the provider applied anyway.
    """

    def __init__(
        self,
        *,
        objects=(),
        head_status=None,
        put_status=None,
        put_raises=False,
        put_stores_then_raises=False,
        delete_status=204,
        delete_raises=(),
        head_raises=(),
    ):
        self.objects: set[str] = set(objects)
        self.head_status = dict(head_status or {})
        self.put_status = put_status
        self.put_raises = put_raises
        self.put_stores_then_raises = put_stores_then_raises
        self.delete_status = delete_status
        self.delete_raises = set(delete_raises)
        self.head_raises = set(head_raises)
        self.calls: list[tuple[str, str]] = []

    def _anchor(self):
        return next(key for method, key in self.calls if method == "PUT")

    def _keys(self, names):
        # "ANCHOR" names the anchor key once it has been PUT.
        written = any(method == "PUT" for method, _ in self.calls)
        return {self._anchor() if k == "ANCHOR" else k for k in names if k != "ANCHOR" or written}

    def head(self, key):
        self.calls.append(("HEAD", key))
        if key in self._keys(self.head_raises):
            raise TimeoutError("HEAD timed out")
        if key in self.head_status:
            return producer.HttpResponse(self.head_status[key], {}, b"")
        return producer.HttpResponse(200 if key in self.objects else 404, {}, b"")

    def put(self, key, body, digest):
        self.calls.append(("PUT", key))
        assert hashlib.sha256(body).hexdigest() == digest
        if self.put_stores_then_raises:
            self.objects.add(key)
            raise TimeoutError("anchor write timed out after the provider stored it")
        if self.put_raises:
            raise TimeoutError("anchor write timed out")
        if self.put_status is not None:
            return producer.HttpResponse(self.put_status, {}, b"")
        if key in self.objects:
            return producer.HttpResponse(412, {}, b"")
        self.objects.add(key)
        return producer.HttpResponse(200, {}, b"")

    def delete(self, key):
        self.calls.append(("DELETE", key))
        if key in self._keys(self.delete_raises):
            raise TimeoutError("DELETE timed out")
        if self.delete_status in {200, 202, 204}:
            self.objects.discard(key)
            self.head_status.pop(key, None)
        return producer.HttpResponse(self.delete_status, {}, b"")


def _cap02_mc_entry(full_key):
    return {
        "status": "success",
        "type": "file",
        "key": full_key.removeprefix(f"{_CAP02_RUN_PREFIX}/"),
        "url": f"http://127.0.0.1:9000/{_OBSERVER_BUCKET}/{_CAP02_RUN_PREFIX}/",
    }


def _cap02(control, *, also_listed=(), hidden=(), uploads=(), objects_res=None, inventory=True):
    """Run ``_cap02_residue`` against ``control`` with the real inventory parser.

    The ``mc ls`` stream is rendered from the bucket at the moment it is read,
    plus ``also_listed`` minus ``hidden``.
    """

    listings = []

    def mc(container, mc_host, args):
        if args[:2] == ("/usr/bin/mc", "stat"):
            return _completed(stdout=_mc_json_lines({"status": "success", "type": "folder"}))
        if objects_res is not None:
            return objects_res
        keys = sorted((control.objects | set(also_listed)) - set(hidden))
        listings.append(keys)
        return _completed(stdout=_mc_json_lines(*(_cap02_mc_entry(k) for k in keys)))

    run_inventory = functools.partial(
        producer.observe_s3_run_inventory,
        docker_runner=_owned_docker(_CAP02_OWNER),
        mc_runner=mc,
        multipart_transport=_FakeMultipartTransport([producer.HttpResponse(200, {}, _multipart_xml(list(uploads)))]),
    )
    result = producer._cap02_residue(
        control,
        _observer_config(),
        owner=_CAP02_OWNER,
        run_prefix=_CAP02_RUN_PREFIX,
        case_prefix=_CAP02_CASE_PREFIX,
        key=_CAP02_KEY,
        inventory=run_inventory if inventory else None,
    )
    *counts, control.residue_floor = result
    return tuple(counts), listings


def _anchors(keys):
    return {k for k in keys if k.startswith(_CAP02_ANCHOR_PREFIX)}


def test_cap02_clean_run_is_observed_zero_with_the_anchor_listed_and_removed():
    control = _Cap02Control()
    (partial, temp, residue), listings = _cap02(control)
    assert (partial, temp, residue) == (0, 0, 0)
    [listed] = listings
    assert len(_anchors(listed)) == 1, "the anchor must be in the listing that yields the zero"
    assert control.objects == set()
    anchor = control._anchor()
    assert ("DELETE", anchor) in control.calls and ("DELETE", _CAP02_KEY) in control.calls


def test_cap02_counts_stray_objects_and_active_uploads_from_the_parsed_inventory():
    stray = f"{_CAP02_CASE_PREFIX}/v1/tenants/t/projects/p/objects/part.tmp"
    upload = (f"{_CAP02_CASE_PREFIX}/v1/tenants/t/projects/p/objects/multipart", "upload-1")
    elsewhere = ("s11-hosted/other-run/x", "upload-2")
    (partial, temp, _), _ = _cap02(_Cap02Control(), also_listed={stray}, uploads=[upload, elsewhere])
    assert (partial, temp) == (0, 2)


def test_cap02_surviving_part_agreed_by_head_and_listing_is_partial_residue():
    control = _Cap02Control(objects={_CAP02_KEY})
    (partial, temp, residue), _ = _cap02(control)
    assert (partial, temp, residue) == (1, 0, 0)
    assert control.objects == set()


# Codex finding 1: a part present in the pre-cleanup listing must never yield
# zero residue just because HEAD reported it missing (and the reverse).
@pytest.mark.parametrize(
    "control, also_listed, hidden",
    [
        (_Cap02Control(), {_CAP02_KEY}, ()),
        (_Cap02Control(objects={_CAP02_KEY}, head_status={_CAP02_KEY: 404}), (), ()),
        (_Cap02Control(objects={_CAP02_KEY}), (), {_CAP02_KEY}),
    ],
    ids=["listed-but-head-404", "stored-but-head-404", "head-200-but-unlisted"],
)
def test_cap02_head_and_listing_disagreeing_on_the_part_abstains(control, also_listed, hidden):
    (partial, temp, _), listings = _cap02(control, also_listed=also_listed, hidden=hidden)
    assert listings, "the listing must have been read"
    assert partial is None and temp is None


# Codex finding 2: an anchor that already existed (412 on If-None-Match) is
# preserved; an anchor whose ownership is ambiguous is never deleted.
def test_cap02_preexisting_anchor_is_preserved_on_412_and_temp_abstains(monkeypatch):
    fixed = "f" * 32
    anchor = f"{_CAP02_ANCHOR_PREFIX}{fixed}"
    monkeypatch.setattr(producer, "uuid4", lambda: type("U", (), {"hex": fixed})())
    control = _Cap02Control(objects={anchor})
    (partial, temp, residue), listings = _cap02(control)
    assert ("PUT", anchor) in control.calls
    assert ("DELETE", anchor) not in control.calls
    assert anchor in control.objects
    assert listings == [], "a foreign anchor must not prove visibility"
    assert (partial, temp, residue) == (None, None, 0), "a zero part needs a listing"


@pytest.mark.parametrize(
    "control, expected_residue, anchor_left",
    [
        (_Cap02Control(put_stores_then_raises=True), None, True),
        (_Cap02Control(put_raises=True), 0, False),
        (_Cap02Control(put_status=403), 0, False),
        (_Cap02Control(put_status=500), 0, False),
    ],
    ids=["timeout-after-store", "timeout-not-stored", "refused", "server-error"],
)
def test_cap02_ambiguous_anchor_is_never_deleted_and_unknown_stays_unknown(control, expected_residue, anchor_left):
    (partial, temp, residue), listings = _cap02(control)
    anchor = control._anchor()
    assert ("DELETE", anchor) not in control.calls
    assert listings == []
    assert (partial, temp) == (None, None)
    assert residue == expected_residue
    assert (anchor in control.objects) is anchor_left


# Codex finding 3: each owned cleanup is attempted on its own, and an outcome
# that cannot be re-read is recorded as unknown.
def test_cap02_part_delete_timeout_does_not_skip_anchor_cleanup():
    control = _Cap02Control(objects={_CAP02_KEY}, delete_raises={_CAP02_KEY})
    (partial, temp, residue), _ = _cap02(control)
    assert ("DELETE", control._anchor()) in control.calls
    assert _anchors(control.objects) == set()
    assert (partial, temp, residue) == (1, 0, 1), "the part re-read still shows it"


def test_cap02_anchor_delete_timeout_after_part_cleanup_is_reread():
    control = _Cap02Control(delete_raises={"ANCHOR"})
    (_, temp, residue), _ = _cap02(control)
    assert temp == 0
    assert ("DELETE", _CAP02_KEY) in control.calls
    assert residue == 1, "the anchor is still there after its DELETE timed out"


def test_cap02_cleanup_outcome_that_cannot_be_reread_is_unknown_not_zero():
    control = _Cap02Control(delete_raises={_CAP02_KEY}, head_raises={"ANCHOR"})
    (_, temp, residue), _ = _cap02(control)
    assert temp == 0
    assert ("DELETE", control._anchor()) in control.calls
    assert residue is None


def test_cap02_failed_deletes_are_counted_as_cleanup_residue():
    control = _Cap02Control(objects={_CAP02_KEY}, delete_status=500)
    (_, temp, residue), _ = _cap02(control)
    assert temp == 0
    assert residue == 2


@pytest.mark.parametrize(
    "control, objects_res, expected_partial",
    [
        (_Cap02Control(), _completed(stdout=b"not json\n"), None),
        (_Cap02Control(), _completed(stdout=_mc_json_lines(_cap02_mc_entry(_CAP02_KEY))), None),
        (_Cap02Control(head_status={_CAP02_KEY: 500}), None, None),
        (_Cap02Control(head_raises={_CAP02_KEY}), None, None),
    ],
    ids=["inventory-malformed", "anchor-not-listed", "part-status-unknown", "part-head-timeout"],
)
def test_cap02_temp_residue_stays_unobserved_without_proof(control, objects_res, expected_partial):
    (partial, temp, residue), _ = _cap02(control, objects_res=objects_res)
    assert temp is None
    assert partial == expected_partial
    assert _anchors(control.objects) == set()


def test_cap02_case_observes_temp_residue_instead_of_asserting_zero():
    import inspect

    source = inspect.getsource(producer._provider_507_case)
    assert "tempResidueCount=0" not in source
    assert "tempResidueCount=temp" in source
    assert "_cap02_residue(" in source
    assert 'run_prefix = f"s11-hosted/{owner}"' in source
    assert "as owner:" not in source, "the owner argument must not be shadowed by a connection"
    assert "_provider_507_case(identity, env, owner=owner)" in inspect.getsource(producer.execute_case)


# Known residue lower bound.  An incomplete cleanup keeps cleanupResidueCount
# None (unobserved) while the residue already confirmed present is carried as
# cleanupResidueLowerBound, in the case, the raw summary and the import, so one
# confirmed residue beside one unknown is a MEASURED_FAIL that still reports
# the unknown.

_CAP02 = "CAP-02/s3/http-507-new-key"


@pytest.mark.parametrize(
    "control",
    [
        _Cap02Control(objects={_CAP02_KEY}, delete_raises={_CAP02_KEY}, head_raises={"ANCHOR"}),
        _Cap02Control(head_raises={_CAP02_KEY}, delete_raises={"ANCHOR"}),
    ],
    ids=["part-present-anchor-unknown", "part-unknown-anchor-present"],
)
def test_cap02_confirmed_residue_beside_an_unknown_is_kept_as_a_lower_bound(control):
    (_, _, residue), _ = _cap02(control)
    assert residue is None, "one outcome is unknown, so the exact count is"
    assert control.residue_floor == 1, "the confirmed residue is not dropped"


def test_cap02_all_unknown_cleanup_has_a_zero_lower_bound():
    control = _Cap02Control(delete_raises={_CAP02_KEY, "ANCHOR"}, head_raises={_CAP02_KEY, "ANCHOR"})
    (_, _, residue), _ = _cap02(control)
    assert residue is None and control.residue_floor == 0


def test_cap02_confirmed_clean_cleanup_is_complete():
    control = _Cap02Control()
    (_, _, residue), _ = _cap02(control)
    assert residue == 0 and control.residue_floor == 0


def _cap02_case(count, floor):
    values = copy.deepcopy(producer.EXPECTED_INVARIANTS[_CAP02])
    values.update(cleanupResidueCount=count, cleanupResidueLowerBound=floor)
    return producer._receipt(_CAP02, copy.deepcopy(producer.EXPECTED[_CAP02]), **values)


def _report_with_cap02(count, floor):
    return report(lambda identity: _cap02_case(count, floor) if identity == _CAP02 else matching_case(identity))


@pytest.mark.parametrize(
    "count, floor, verdict, findings, unobserved, residue, complete",
    [
        (None, 1, "MEASURED_FAIL", 1, 1, 1, False),
        (None, 0, "NOT_OBSERVED", 0, 1, 0, False),
        (0, 0, "MEASURED_PASS", 0, 0, 0, True),
        (2, 2, "MEASURED_FAIL", 1, 0, 2, True),
    ],
    ids=["confirmed-plus-unknown", "all-unknown", "confirmed-clean", "complete-residue"],
)
def test_lower_bound_reaches_case_raw_summary_and_import(
    count, floor, verdict, findings, unobserved, residue, complete
):
    case = _cap02_case(count, floor)
    assert case["cleanupResidueCount"] == count and case["cleanupResidueLowerBound"] == floor
    assert case["matched"] is (findings == 0)
    raw = _report_with_cap02(count, floor)
    assert raw["findingCount"] == findings
    assert raw["unobservedInvariantCount"] == unobserved, "the unknown is retained"
    assert raw["cleanup"] == {"performed": True, "residueCount": residue}
    assert raw["cleanupResidueComplete"] is complete
    evidence = importer.import_evidence(raw, producer.junit_xml(raw), FakeGit())
    assert evidence["verdict"] == verdict
    assert evidence["metrics"]["unobservedInvariantCount"] == unobserved
    assert evidence["metrics"]["cleanupResidueLowerBound"] == residue
    assert evidence["metrics"]["cleanupResidueComplete"] is complete
    assert evidence["metrics"]["cleanupResidueCount"] == (count or 0)
    assert evidence["metrics"]["observedCaseCountByMetric"]["cleanupResidueCount"] == (9 if count is None else 10)
    assert evidence["cleanup"] == raw["cleanup"]


@pytest.mark.parametrize(
    "make_control",
    [
        lambda: _Cap02Control(objects={_CAP02_KEY}, delete_raises={_CAP02_KEY}, head_raises={"ANCHOR"}),
        lambda: _Cap02Control(head_raises={_CAP02_KEY}, delete_raises={"ANCHOR"}),
    ],
    ids=["part-present-anchor-unknown", "part-unknown-anchor-present"],
)
def test_either_key_order_imports_as_measured_fail_and_keeps_the_unknown(make_control):
    control = make_control()
    (_, _, residue), _ = _cap02(control)
    raw = _report_with_cap02(residue, control.residue_floor)
    evidence = importer.import_evidence(raw, producer.junit_xml(raw), FakeGit())
    assert evidence["verdict"] == "MEASURED_FAIL"
    assert evidence["metrics"]["unobservedInvariantCount"] == 1
    assert evidence["metrics"]["cleanupResidueLowerBound"] == 1
    assert evidence["metrics"]["cleanupResidueComplete"] is False


def test_complete_count_fixes_the_lower_bound():
    assert _cap02_case(0, None)["cleanupResidueLowerBound"] == 0
    with pytest.raises(ValueError):
        _cap02_case(0, 1)


def _older(raw):
    older = copy.deepcopy(raw)
    del older["cleanupResidueComplete"]
    for case in older["cases"]:
        del case["cleanupResidueLowerBound"]
    return older


def test_older_receipts_without_a_lower_bound_import_unchanged():
    older = _older(report())
    evidence = importer.import_evidence(older, producer.junit_xml(older), FakeGit())
    assert evidence["verdict"] == "MEASURED_PASS"
    assert "cleanupResidueLowerBound" not in evidence["metrics"]
    assert "cleanupResidueComplete" not in evidence["metrics"]
    assert evidence["cleanup"] == {"performed": True, "residueCount": 0}


def test_older_receipt_with_an_unknown_cleanup_keeps_its_old_reading():
    older = _older(_report_with_cap02(None, 0))
    evidence = importer.import_evidence(older, producer.junit_xml(older), FakeGit())
    assert evidence["verdict"] == "NOT_OBSERVED"
    assert evidence["metrics"]["unobservedInvariantCount"] == 1


def _drop_case_bound(raw):
    del raw["cases"][0]["cleanupResidueLowerBound"]


def _add_case_bound(raw):
    raw = _older(raw)
    raw["cases"][0]["cleanupResidueLowerBound"] = 0
    return raw


@pytest.mark.parametrize(
    "mutate, message",
    [
        (_drop_case_bound, "exact reviewed key set"),
        (lambda raw: raw["cases"][0].update(cleanupResidueLowerBound=1), "complete count"),
        (lambda raw: raw["cases"][0].update(cleanupResidueLowerBound=-1), "lower bound is invalid"),
        (lambda raw: raw.update(cleanupResidueComplete=True), "completeness"),
        (lambda raw: raw["cleanup"].update(residueCount=0), "cleanup receipt"),
    ],
    ids=["new-report-case-without-bound", "bound-differs-from-count", "negative-bound", "completeness-forged", "summary-drops-bound"],
)
def test_lower_bound_mutations_fail_closed(mutate, message):
    raw = _report_with_cap02(None, 1)
    mutate(raw)
    with pytest.raises(importer.HostedEvidenceImportError, match=message):
        importer.import_evidence(raw, producer.junit_xml(raw), FakeGit())


def test_older_report_with_a_stray_case_bound_fails_closed():
    raw = _add_case_bound(report())
    with pytest.raises(importer.HostedEvidenceImportError, match="exact reviewed key set"):
        importer.import_evidence(raw, producer.junit_xml(raw), FakeGit())


def test_cap02_case_records_the_lower_bound():
    import inspect

    source = inspect.getsource(producer._provider_507_case)
    assert "cleanupResidueLowerBound=residue_floor" in source


# Hosted zero-residue gates.  cleanup.residueCount is now a confirmed lower
# bound, so both current-format gates (the hosted integration test and the
# workflow's artifact step) must also require cleanupResidueComplete is True.
# The controls run the real gate function and the workflow's own script.

_GATE_REPORTS = {
    "complete-zero": lambda: report(),
    "incomplete-zero": lambda: _report_with_cap02(None, 0),
    "missing-completeness": lambda: _older(report()),
    "positive-residue": lambda: _report_with_cap02(1, 1),
    "incomplete-positive": lambda: _report_with_cap02(None, 1),
}
_GATE_PASSES = {"complete-zero"}


@pytest.mark.parametrize("name", sorted(_GATE_REPORTS))
def test_complete_zero_cleanup_gate_controls(name):
    raw = _GATE_REPORTS[name]()
    if name in _GATE_PASSES:
        producer.require_complete_zero_cleanup(raw)
    else:
        with pytest.raises(producer.CleanupGateError):
            producer.require_complete_zero_cleanup(raw)


def _workflow_gate_script() -> str:
    import textwrap

    workflow = (ROOT / ".github/workflows/s11-storage-failure-hosted.yml").read_text(encoding="utf-8")
    step = workflow.split("- name: Require complete reference-only artifacts", 1)[1]
    body = step.split("python - <<'PY'\n", 1)[1].split("\n          PY\n", 1)[0]
    return textwrap.dedent(body)


@pytest.mark.parametrize("name", sorted(_GATE_REPORTS))
def test_workflow_artifact_gate_controls(name, tmp_path):
    import os
    import subprocess

    raw = _GATE_REPORTS[name]()
    # Every control is still importable offline, the older shape included, so
    # only the hosted gate decides; the importer keeps reading legacy reports.
    evidence = importer.import_evidence(raw, producer.junit_xml(raw), FakeGit())
    paths = {
        "INV_S11_STORAGE_REPORT": tmp_path / "raw.json",
        "INV_S11_STORAGE_JUNIT": tmp_path / "raw.xml",
        "INV_S11_STORAGE_EVIDENCE": tmp_path / "reference.json",
    }
    paths["INV_S11_STORAGE_REPORT"].write_text(json.dumps(raw), encoding="utf-8")
    paths["INV_S11_STORAGE_JUNIT"].write_bytes(producer.junit_xml(raw))
    paths["INV_S11_STORAGE_EVIDENCE"].write_text(json.dumps(evidence), encoding="utf-8")
    env = {**os.environ, **{key: str(path) for key, path in paths.items()}, "SOURCE_HEAD_SHA": SOURCE}
    result = subprocess.run(
        [sys.executable, "-"],
        input=_workflow_gate_script(),
        capture_output=True,
        text=True,
        cwd=ROOT,
        env=env,
        timeout=60,
    )
    if name in _GATE_PASSES:
        assert result.returncode == 0, result.stderr
    else:
        assert result.returncode != 0
        assert "CleanupGateError" in result.stderr, result.stderr
    # The raw diagnostics the upload step publishes are untouched by the gate.
    assert json.loads(paths["INV_S11_STORAGE_REPORT"].read_text(encoding="utf-8")) == raw
    assert paths["INV_S11_STORAGE_JUNIT"].read_bytes() == producer.junit_xml(raw)


def test_both_hosted_gates_use_the_complete_zero_check_after_writing_diagnostics():
    integration = (ROOT / "tests/integration/test_s11_storage_failure_hosted.py").read_text(encoding="utf-8")
    assert "runner.require_complete_zero_cleanup(report)" in integration
    assert integration.index("runner.write_outputs(") < integration.index("runner.require_complete_zero_cleanup(")
    assert "\"residueCount\": 0}" not in integration, "the bare lower-bound check must not return"
    workflow = (ROOT / ".github/workflows/s11-storage-failure-hosted.yml").read_text(encoding="utf-8")
    assert "require_complete_zero_cleanup(raw)" in _workflow_gate_script()
    assert "'residueCount': 0}" not in workflow
    upload = workflow.split("- name: Upload S11 storage reference evidence", 1)[1]
    assert upload.lstrip().startswith("if: always()")
    assert "path: evidence/" in upload


# Strict cleanup receipt types.  Python equality makes 1 == True, False == 0
# and 0.0 == 0, so the gate and the importer validate the cleanup object's
# shape and types before comparing any value.  Each forgery is pushed through
# both hosted entry points (the gate the integration test calls and the
# workflow's own script) and through offline import, raw and artifact.

_FORGED_CLEANUP = {
    "performed-1": {"performed": 1, "residueCount": 0},
    "residue-false": {"performed": True, "residueCount": False},
    "residue-0.0": {"performed": True, "residueCount": 0.0},
    "residue-negative": {"performed": True, "residueCount": -1},
    "residue-string": {"performed": True, "residueCount": "0"},
    "extra-key": {"performed": True, "residueCount": 0, "note": "x"},
}
_OFFLINE_NOW = datetime(2026, 9, 28, 9, tzinfo=timezone.utc)


def _forged(name):
    valid = report()
    forged = copy.deepcopy(valid)
    forged["cleanup"] = copy.deepcopy(_FORGED_CLEANUP[name])
    return valid, forged


def _bundle(raw, reference):
    """Like ``artifact_bundle`` but with the stored reference supplied, so a forged raw can be packed."""

    junit = producer.junit_xml(raw)
    stream = io.BytesIO()
    with zipfile.ZipFile(stream, "w", zipfile.ZIP_DEFLATED) as archive:
        archive.writestr("evidence/" + importer.RAW_REPORT_NAME, json.dumps(raw))
        archive.writestr("evidence/" + importer.RAW_JUNIT_NAME, junit)
        archive.writestr("evidence/" + importer.REFERENCE_NAME, json.dumps(reference))
    payload = stream.getvalue()
    _, run, artifact = artifact_bundle(report())
    artifact["digest"] = "sha256:" + hashlib.sha256(payload).hexdigest()
    return payload, run, artifact


def _run_workflow_gate(raw, evidence, tmp_path):
    import os
    import subprocess

    paths = {
        "INV_S11_STORAGE_REPORT": tmp_path / "raw.json",
        "INV_S11_STORAGE_JUNIT": tmp_path / "raw.xml",
        "INV_S11_STORAGE_EVIDENCE": tmp_path / "reference.json",
    }
    paths["INV_S11_STORAGE_REPORT"].write_text(json.dumps(raw), encoding="utf-8")
    paths["INV_S11_STORAGE_JUNIT"].write_bytes(producer.junit_xml(raw))
    paths["INV_S11_STORAGE_EVIDENCE"].write_text(json.dumps(evidence), encoding="utf-8")
    env = {**os.environ, **{key: str(path) for key, path in paths.items()}, "SOURCE_HEAD_SHA": SOURCE}
    result = subprocess.run(
        [sys.executable, "-"], input=_workflow_gate_script(), capture_output=True,
        text=True, cwd=ROOT, env=env, timeout=60,
    )
    diagnostics_intact = (
        json.loads(paths["INV_S11_STORAGE_REPORT"].read_text(encoding="utf-8")) == raw
        and paths["INV_S11_STORAGE_JUNIT"].read_bytes() == producer.junit_xml(raw)
    )
    return result, diagnostics_intact


@pytest.mark.parametrize("name", sorted(_FORGED_CLEANUP))
def test_forged_cleanup_types_fail_the_integration_gate(name):
    _, forged = _forged(name)
    with pytest.raises(producer.CleanupGateError, match="malformed"):
        producer.require_complete_zero_cleanup(forged)


@pytest.mark.parametrize("name", sorted(_FORGED_CLEANUP))
def test_forged_cleanup_types_fail_the_workflow_gate_and_keep_diagnostics(name, tmp_path):
    valid, forged = _forged(name)
    # The forged raw cannot be imported, so the step reads a reference made
    # from the valid report; only the raw cleanup object differs.
    evidence = importer.import_evidence(valid, producer.junit_xml(valid), FakeGit())
    result, diagnostics_intact = _run_workflow_gate(forged, evidence, tmp_path)
    assert result.returncode != 0
    assert "CleanupGateError" in result.stderr and "malformed" in result.stderr, result.stderr
    assert diagnostics_intact


@pytest.mark.parametrize("name", sorted(_FORGED_CLEANUP))
def test_forged_cleanup_types_fail_offline_import(name):
    valid, forged = _forged(name)
    with pytest.raises(importer.HostedEvidenceImportError, match="performed true and an integer residue count"):
        importer.import_evidence(forged, producer.junit_xml(forged), FakeGit())
    reference = importer.import_evidence(valid, producer.junit_xml(valid), FakeGit())
    payload, run, artifact = _bundle(forged, reference)
    with pytest.raises(importer.HostedEvidenceImportError, match="performed true and an integer residue count"):
        importer.import_artifact(payload, run_metadata=run, artifact_metadata=artifact, git=FakeGit(), now=_OFFLINE_NOW)


def test_valid_complete_zero_passes_both_gates_and_offline_import(tmp_path):
    raw = report()
    producer.require_complete_zero_cleanup(raw)
    evidence = importer.import_evidence(raw, producer.junit_xml(raw), FakeGit())
    result, diagnostics_intact = _run_workflow_gate(raw, evidence, tmp_path)
    assert result.returncode == 0, result.stderr
    assert diagnostics_intact
    payload, run, artifact = _bundle(raw, evidence)
    assert importer.import_artifact(
        payload, run_metadata=run, artifact_metadata=artifact, git=FakeGit(), now=_OFFLINE_NOW
    )["verdict"] == "MEASURED_PASS"


def test_valid_positive_residue_is_an_offline_finding_but_fails_the_hosted_gate(tmp_path):
    raw = _report_with_cap02(2, 2)
    assert type(raw["cleanup"]["residueCount"]) is int and raw["cleanup"]["residueCount"] == 2
    evidence = importer.import_evidence(raw, producer.junit_xml(raw), FakeGit())
    assert evidence["verdict"] == "MEASURED_FAIL"
    assert evidence["cleanup"] == {"performed": True, "residueCount": 2}
    payload, run, artifact = _bundle(raw, evidence)
    assert importer.import_artifact(
        payload, run_metadata=run, artifact_metadata=artifact, git=FakeGit(), now=_OFFLINE_NOW
    )["verdict"] == "MEASURED_FAIL"
    with pytest.raises(producer.CleanupGateError, match="not zero"):
        producer.require_complete_zero_cleanup(raw)
    result, diagnostics_intact = _run_workflow_gate(raw, evidence, tmp_path)
    assert result.returncode != 0 and "not zero" in result.stderr
    assert diagnostics_intact


@pytest.mark.parametrize("residue", [0, 1])
def test_valid_legacy_receipts_still_import_offline(residue):
    legacy = _older(_report_with_cap02(residue, residue))
    assert "cleanupResidueComplete" not in legacy
    evidence = importer.import_evidence(legacy, producer.junit_xml(legacy), FakeGit())
    assert evidence["verdict"] == ("MEASURED_PASS" if residue == 0 else "MEASURED_FAIL")
    assert evidence["cleanup"] == {"performed": True, "residueCount": residue}
    payload, run, artifact = _bundle(legacy, evidence)
    imported = importer.import_artifact(
        payload, run_metadata=run, artifact_metadata=artifact, git=FakeGit(), now=_OFFLINE_NOW
    )
    assert {key: imported[key] for key in evidence} == evidence


@pytest.mark.parametrize(
    "cleanup, valid",
    [
        ({"performed": True, "residueCount": 0}, True),
        ({"performed": True, "residueCount": 3}, True),
        *[(value, False) for value in _FORGED_CLEANUP.values()],
        ({"performed": True}, False),
        (None, False),
    ],
)
def test_valid_cleanup_receipt_checks_shape_and_types(cleanup, valid):
    assert producer.valid_cleanup_receipt(cleanup) is valid
