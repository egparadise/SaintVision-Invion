"""PG-free contract tests for the hosted S11-ST fault-evidence lane."""

from __future__ import annotations

import copy
from datetime import datetime, timezone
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
        headers = {"x-amz-meta-content-sha256": version["meta"]}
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
            headers = {"x-amz-version-id": version["id"]} if self.versioned else {}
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
