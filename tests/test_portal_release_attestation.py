from __future__ import annotations

import datetime as dt
import hashlib
import json
import os
from pathlib import Path
import shlex
import subprocess
import sys

import pytest

from tools import portal_release_attestation as portal


HEAD = "a" * 40
RUN_ID = "46819299476"
ARTIFACT_ID = "15575800051"
REF = "refs/heads/integration/all-agents-unified"
NOW = dt.datetime(2026, 12, 2, tzinfo=dt.timezone.utc)
REPO_ROOT = Path(__file__).resolve().parent.parent
LOADER = REPO_ROOT / "deploy/intranet/portal/portal-load-release.sh"


def legacy_evidence(**changes):
    value = {
        "schemaVersion": "1.0.0",
        "codeSha": HEAD,
        "imageId": "sha256:" + "c" * 64,
        "tarSha256": "d" * 64,
        "buildRunId": RUN_ID,
        "buildTimestamp": "2026-12-01T00:00:00Z",
    }
    value.update(changes)
    return value


def artifact_metadata(**changes):
    artifact = {
        "id": int(ARTIFACT_ID),
        "name": portal.RELEASE_ARTIFACT_NAME,
        "expired": False,
        "digest": "sha256:" + "b" * 64,
        "created_at": "2026-11-01T00:00:00Z",
        "expires_at": "2099-01-01T00:00:00Z",
        "workflow_run": {"id": int(RUN_ID), "head_sha": HEAD},
    }
    artifact.update(changes)
    return {"total_count": 1, "artifacts": [artifact]}


def signed_evidence(**changes):
    value = portal.build_signed_evidence(
        evidence=legacy_evidence(), metadata=artifact_metadata(), artifact_id=ARTIFACT_ID,
        artifact_name=portal.RELEASE_ARTIFACT_NAME, expected_artifact_digest="b" * 64,
        repository=portal.REPOSITORY, run_id=RUN_ID, run_attempt="1",
        event="workflow_dispatch", head_sha=HEAD, head_ref=REF, release_id="RC.1",
        producer_conclusion="success", now=NOW,
    )
    value.update(changes)
    return value


def write_json(path: Path, value) -> None:
    path.write_text(json.dumps(value, indent=2) + "\n", encoding="utf-8")


def verification_for(path: Path, *, digest: str | None = None):
    signer = f"https://github.com/{portal.REPOSITORY}/{portal.WORKFLOW_PATH}@{REF}"
    invocation = f"https://github.com/{portal.REPOSITORY}/actions/runs/{RUN_ID}/attempts/1"
    return [{
        "verificationResult": {
            "signature": {"certificate": {"subjectAlternativeName": signer,
                                          "buildSignerURI": signer, "runInvocationURI": invocation}},
            "statement": {
                "predicate": {"runDetails": {"metadata": {"invocationId": invocation}}},
                "predicateType": "https://slsa.dev/provenance/v1",
                "subject": [{
                    "name": path.name,
                    "digest": {"sha256": digest or hashlib.sha256(path.read_bytes()).hexdigest()},
                }],
            },
        },
    }]


def test_creator_binds_candidate_package_run_workflow_repository_and_source():
    value = signed_evidence()
    assert set(value) == portal.SIGNED_KEYS
    assert value["releaseId"] == "RC.1"
    assert value["buildRunId"] == RUN_ID
    assert value["repository"] == portal.REPOSITORY
    assert value["workflowPath"] == portal.WORKFLOW_PATH
    assert value["codeSha"] == HEAD
    assert value["headRef"] == REF
    assert value["tarSha256"] == "d" * 64
    assert value["releaseArtifact"]["digest"] == "sha256:" + "b" * 64


def test_creator_recomputes_the_downloaded_package_digest(tmp_path):
    tar = tmp_path / "portal-image.tar"
    tar.write_bytes(b"exact portal package")
    evidence = legacy_evidence(tarSha256=hashlib.sha256(tar.read_bytes()).hexdigest())
    portal.verify_tarball_digest(evidence, tar)
    with pytest.raises(portal.ReleaseEvidenceError, match="does not match"):
        portal.verify_tarball_digest(legacy_evidence(), tar)


@pytest.mark.parametrize(
    ("change", "message"),
    [
        ({"workflow_run": {"id": 1, "head_sha": HEAD}}, "current run"),
        ({"workflow_run": {"id": int(RUN_ID), "head_sha": "c" * 40}}, "current head"),
        ({"expired": True}, "expired"),
        ({"digest": "sha256:nope"}, "digest"),
    ],
)
def test_creator_rejects_unbound_artifact_metadata(change, message):
    with pytest.raises(portal.ReleaseEvidenceError, match=message):
        portal.build_signed_evidence(
            evidence=legacy_evidence(), metadata=artifact_metadata(**change),
            artifact_id=ARTIFACT_ID, artifact_name=portal.RELEASE_ARTIFACT_NAME,
            expected_artifact_digest="b" * 64, repository=portal.REPOSITORY,
            run_id=RUN_ID, run_attempt="1", event="workflow_dispatch", head_sha=HEAD,
            head_ref=REF, release_id="RC.1", producer_conclusion="success", now=NOW,
        )


@pytest.mark.parametrize(
    ("field", "value", "message"),
    [
        ("repository", "attacker/repo", "repository must"),
        ("run_id", "1", "current run"),
        ("event", "pull_request", "workflow_dispatch-only"),
        ("head_sha", "c" * 40, "current source"),
        ("head_ref", "refs/pull/1/merge", "branch ref"),
        ("release_id", "RC 1", "releaseId"),
        ("producer_conclusion", "failure", "did not succeed"),
    ],
)
def test_creator_rejects_untrusted_context(field, value, message):
    kwargs = dict(
        evidence=legacy_evidence(), metadata=artifact_metadata(), artifact_id=ARTIFACT_ID,
        artifact_name=portal.RELEASE_ARTIFACT_NAME, expected_artifact_digest="b" * 64,
        repository=portal.REPOSITORY, run_id=RUN_ID, run_attempt="1",
        event="workflow_dispatch", head_sha=HEAD, head_ref=REF, release_id="RC.1",
        producer_conclusion="success", now=NOW,
    )
    kwargs[field] = value
    with pytest.raises(portal.ReleaseEvidenceError, match=message):
        portal.build_signed_evidence(**kwargs)


def test_verify_intended_signed_release_and_capture_exact_github_identity(tmp_path):
    evidence = tmp_path / "portal-release-evidence.json"
    bundle = tmp_path / "bundle.json"
    write_json(evidence, signed_evidence())
    bundle.write_text("{}", encoding="utf-8")
    seen = []

    def run(command, **kwargs):
        seen.append((command, kwargs))
        return subprocess.CompletedProcess(command, 0, json.dumps(verification_for(evidence)), "")

    result = portal.verify(
        evidence, bundle, expected_release_id="RC.1", expected_code_sha=HEAD,
        expected_run_id=RUN_ID, expected_ref=REF, now=NOW, runner=run,
    )
    assert result["tarSha256"] == "d" * 64
    command, kwargs = seen[0]
    assert command[command.index("--repo") + 1] == portal.REPOSITORY
    assert command[command.index("--signer-workflow") + 1] == f"{portal.REPOSITORY}/{portal.WORKFLOW_PATH}"
    assert command[command.index("--source-digest") + 1] == HEAD
    assert command[command.index("--source-ref") + 1] == REF
    assert "--deny-self-hosted-runners" in command
    assert kwargs["encoding"] == "utf-8"
    assert kwargs["errors"] == "strict"


def test_identity_for_another_subject_cannot_supply_the_run_binding(tmp_path):
    evidence = tmp_path / "portal-release-evidence.json"
    bundle = tmp_path / "bundle.json"
    write_json(evidence, signed_evidence())
    write_json(bundle, {})
    unrelated = verification_for(evidence, digest="0" * 64)
    selected = verification_for(evidence)
    certificate = selected[0]["verificationResult"]["signature"]["certificate"]
    certificate["runInvocationURI"] = certificate["runInvocationURI"].replace("/attempts/1", "/attempts/2")

    def run(command, **kwargs):
        return subprocess.CompletedProcess(command, 0, json.dumps(unrelated + selected), "")

    with pytest.raises(portal.ReleaseEvidenceError, match="verified run/attempt"):
        portal.verify(evidence, bundle, now=NOW, runner=run)


@pytest.mark.parametrize(
    ("selection", "message"),
    [
        ({"expected_release_id": "RC.2"}, "releaseId"),
        ({"expected_code_sha": "c" * 40}, "codeSha"),
        ({"expected_run_id": "1"}, "buildRunId"),
        ({"expected_ref": "refs/heads/other"}, "headRef"),
    ],
)
def test_mismatched_candidate_selection_fails_before_signature_or_docker(tmp_path, selection, message):
    evidence = tmp_path / "portal-release-evidence.json"
    bundle = tmp_path / "bundle.json"
    write_json(evidence, signed_evidence())
    bundle.write_text("{}", encoding="utf-8")
    called = False

    def run(*_args, **_kwargs):
        nonlocal called
        called = True
        raise AssertionError("gh must not run for a mismatched selection")

    with pytest.raises(portal.ReleaseEvidenceError, match=message):
        portal.verify(evidence, bundle, now=NOW, runner=run, **selection)
    assert called is False


def test_stale_evidence_fails_before_signature_or_docker(tmp_path):
    evidence = tmp_path / "portal-release-evidence.json"
    bundle = tmp_path / "bundle.json"
    stale = signed_evidence()
    stale["releaseArtifact"]["expiresAt"] = "2026-12-01T00:00:00Z"
    write_json(evidence, stale)
    bundle.write_text("{}", encoding="utf-8")

    def run(*_args, **_kwargs):
        raise AssertionError("gh must not run for stale evidence")

    with pytest.raises(portal.ReleaseEvidenceError, match="stale or expired"):
        portal.verify(evidence, bundle, now=NOW, runner=run)


def test_forged_evidence_cannot_reuse_original_attestation(tmp_path):
    evidence = tmp_path / "portal-release-evidence.json"
    bundle = tmp_path / "bundle.json"
    write_json(evidence, signed_evidence())
    original_digest = hashlib.sha256(evidence.read_bytes()).hexdigest()
    write_json(evidence, signed_evidence(releaseId="RC.2"))
    bundle.write_text("{}", encoding="utf-8")

    def run(command, **_kwargs):
        return subprocess.CompletedProcess(
            command, 0, json.dumps(verification_for(evidence, digest=original_digest)), ""
        )

    with pytest.raises(portal.ReleaseEvidenceError, match="exact signed evidence bytes"):
        portal.verify(evidence, bundle, now=NOW, runner=run)


def test_missing_bundle_and_failed_signature_are_fail_closed(tmp_path):
    evidence = tmp_path / "portal-release-evidence.json"
    write_json(evidence, signed_evidence())
    with pytest.raises(portal.ReleaseEvidenceError, match="bundle is missing"):
        portal.verify(evidence, tmp_path / "missing.json", now=NOW)
    bundle = tmp_path / "bundle.json"
    bundle.write_text("{}", encoding="utf-8")

    def run(command, **_kwargs):
        return subprocess.CompletedProcess(command, 1, "", "failed")

    with pytest.raises(portal.ReleaseEvidenceError, match="signature or identity"):
        portal.verify(evidence, bundle, now=NOW, runner=run)


def git_bash() -> str:
    windows = Path(r"C:\Program Files\Git\bin\bash.exe")
    return str(windows) if windows.is_file() else "bash"


def posix(path: Path) -> str:
    resolved = str(path.resolve())
    if len(resolved) >= 2 and resolved[1] == ":":
        return f"/{resolved[0].lower()}{resolved[2:].replace(chr(92), '/')}"
    return resolved.replace(chr(92), "/")


def install_fake_gh(bin_dir: Path, evidence: Path, change=None) -> None:
    verification = verification_for(evidence)
    if change:
        change(verification)
    payload = json.dumps(verification)
    script = bin_dir / "fake_gh.py"
    script.write_text(f"import sys\nsys.stdout.write({payload!r})\n", encoding="utf-8")
    if os.name == "nt":
        executable = bin_dir / "gh.bat"
        executable.write_text(
            f'@echo off\r\n"{sys.executable}" "{script}" %*\r\n', encoding="utf-8"
        )
    else:
        executable = bin_dir / "gh"
        executable.write_text(f"#!/usr/bin/env bash\n\"{sys.executable}\" \"{script}\" \"$@\"\n", encoding="utf-8")
        executable.chmod(0o755)


def install_fake_docker(bin_dir: Path, image_id: str) -> None:
    script = bin_dir / "docker"
    script.write_text(
        "#!/usr/bin/env bash\n"
        'touch "$(dirname "$0")/docker-called"\n'
        "if [[ \"$1\" == \"load\" ]]; then exit 0; fi\n"
        f"if [[ \"$1\" == \"image\" && \"$2\" == \"inspect\" ]]; then echo '{image_id}'; exit 0; fi\n"
        "exit 0\n",
        encoding="utf-8",
    )
    script.chmod(0o755)


def run_loader(tmp_path: Path, evidence_value, *, selector_args=(), with_bundle=True,
               mutate_tar=False, change_verification=None):
    evidence = tmp_path / "portal-release-evidence.json"
    tar = tmp_path / "portal-image.tar"
    bundle = tmp_path / "bundle.json"
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    write_json(evidence, evidence_value)
    tar_bytes = b"disposable portal image fixture"
    tar.write_bytes(tar_bytes)
    if mutate_tar:
        tar.write_bytes(tar_bytes + b"drift")
    bundle.write_text("{}", encoding="utf-8")
    install_fake_gh(bin_dir, evidence, change_verification)
    install_fake_docker(bin_dir, evidence_value["imageId"])
    command = [
        "bash", posix(LOADER), "--evidence", posix(evidence), "--tar", posix(tar),
        "--verify-only",
    ]
    if with_bundle:
        command.extend(["--bundle", posix(bundle)])
    command.extend(selector_args)
    shell = f"export PATH={shlex.quote(posix(bin_dir))}:\"$PATH\"\n" + " ".join(
        shlex.quote(part) for part in command
    )
    return subprocess.run(
        [git_bash(), "-c", shell], cwd=REPO_ROOT, capture_output=True, text=True, encoding="utf-8"
    )


def test_loader_accepts_intended_signed_package_offline(tmp_path):
    evidence = signed_evidence()
    evidence["tarSha256"] = hashlib.sha256(b"disposable portal image fixture").hexdigest()
    result = run_loader(
        tmp_path, evidence,
        selector_args=(
            "--release-id", "RC.1", "--expected-code-sha", HEAD,
            "--expected-run-id", RUN_ID, "--expected-ref", REF,
        ),
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert '"status": "VERIFIED"' in result.stdout
    assert "Release verification and image load succeeded" in result.stdout


@pytest.mark.parametrize("field", ["runInvocationURI", "invocationId", "subjectAlternativeName", "buildSignerURI"])
@pytest.mark.parametrize("omit", [False, True], ids=["mismatch", "missing"])
def test_loader_refuses_unbound_signing_identity_before_load(tmp_path, field, omit):
    def change(rows):
        result = rows[0]["verificationResult"]
        claims = (result["statement"]["predicate"]["runDetails"]["metadata"]
                  if field == "invocationId" else result["signature"]["certificate"])
        if omit:
            del claims[field]
        else:
            claims[field] = claims[field].replace(RUN_ID, "123").replace(REF, "refs/heads/other")

    evidence = signed_evidence()
    evidence["tarSha256"] = hashlib.sha256(b"disposable portal image fixture").hexdigest()
    result = run_loader(tmp_path, evidence, change_verification=change, selector_args=(
        "--release-id", "RC.1", "--expected-code-sha", HEAD,
        "--expected-run-id", RUN_ID, "--expected-ref", REF,
    ))
    assert result.returncode == 1
    assert "refused:" in result.stdout
    assert not (tmp_path / "bin" / "docker-called").exists()
    assert "Loading container image" not in result.stdout


def test_loader_rejects_mismatched_rollback_candidate_offline(tmp_path):
    result = run_loader(
        tmp_path, signed_evidence(), selector_args=(
            "--release-id", "RC.2", "--expected-code-sha", HEAD,
            "--expected-run-id", RUN_ID, "--expected-ref", REF,
        ),
    )
    assert result.returncode == 1
    assert "selected releaseId does not match" in result.stdout
    assert "Loading container image" not in result.stdout


def test_loader_rejects_stale_signed_package_offline(tmp_path):
    evidence = signed_evidence()
    evidence["releaseArtifact"]["expiresAt"] = "2026-12-01T00:00:00Z"
    result = run_loader(
        tmp_path, evidence, selector_args=(
            "--release-id", "RC.1", "--expected-code-sha", HEAD,
            "--expected-run-id", RUN_ID, "--expected-ref", REF,
        ),
    )
    assert result.returncode == 1
    assert "stale or expired" in result.stdout
    assert "Loading container image" not in result.stdout


def test_loader_rejects_signed_metadata_with_drifted_tarball_offline(tmp_path):
    evidence = signed_evidence()
    evidence["tarSha256"] = hashlib.sha256(b"disposable portal image fixture").hexdigest()
    result = run_loader(
        tmp_path, evidence, selector_args=(
            "--release-id", "RC.1", "--expected-code-sha", HEAD,
            "--expected-run-id", RUN_ID, "--expected-ref", REF,
        ), mutate_tar=True,
    )
    assert result.returncode == 1
    assert "Release tarball SHA-256 mismatch" in result.stderr


def test_signed_v2_record_cannot_downgrade_to_unsigned_legacy_loading(tmp_path):
    result = run_loader(tmp_path, signed_evidence(), with_bundle=False)
    assert result.returncode == 1
    assert "requires --bundle" in result.stderr
    assert "Loading container image" not in result.stdout


def test_signed_loader_rejects_bundle_without_any_operator_selector(tmp_path):
    result = run_loader(tmp_path, signed_evidence())
    assert result.returncode == 1
    assert "requires all four independent selectors" in result.stderr
    assert '"status": "VERIFIED"' not in result.stdout
    assert "Loading container image" not in result.stdout


@pytest.mark.parametrize("omitted", [0, 1, 2, 3])
def test_signed_loader_requires_every_independent_operator_selector(tmp_path, omitted):
    selectors = [
        ("--release-id", "RC.1"),
        ("--expected-code-sha", HEAD),
        ("--expected-run-id", RUN_ID),
        ("--expected-ref", REF),
    ]
    selector_args = tuple(
        part for index, selector in enumerate(selectors) if index != omitted for part in selector
    )
    result = run_loader(tmp_path, signed_evidence(), selector_args=selector_args)
    assert result.returncode == 1
    assert "requires all four independent selectors" in result.stderr
    assert '"status": "VERIFIED"' not in result.stdout
    assert "Loading container image" not in result.stdout


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("releaseId", "RC.1"),
        ("repository", portal.REPOSITORY),
        ("workflowPath", portal.WORKFLOW_PATH),
        ("event", "workflow_dispatch"),
        ("headRef", REF),
        ("runAttempt", "1"),
        ("releaseArtifact", {
            "id": ARTIFACT_ID,
            "name": portal.RELEASE_ARTIFACT_NAME,
            "digest": "sha256:" + "b" * 64,
            "createdAt": "2026-11-01T00:00:00Z",
            "expiresAt": "2099-01-01T00:00:00Z",
        }),
    ],
)
def test_legacy_v1_rejects_v2_only_metadata_offline(tmp_path, field, value):
    result = run_loader(tmp_path, legacy_evidence(**{field: value}), with_bundle=False)
    assert result.returncode == 1
    assert "v2-only field" in result.stderr
    assert "Loading container image" not in result.stdout


def test_legacy_v1_preserves_optional_schema_property_offline(tmp_path):
    evidence = legacy_evidence(
        tarSha256=hashlib.sha256(b"disposable portal image fixture").hexdigest(),
        **{"$schema": "https://json-schema.org/draft/2020-12/schema"},
    )
    result = run_loader(tmp_path, evidence, with_bundle=False)
    assert result.returncode == 0, result.stdout + result.stderr
    assert "Release verification and image load succeeded" in result.stdout


def test_release_schema_enforces_version_field_isolation():
    import jsonschema

    schema_path = REPO_ROOT / "deploy/intranet/portal/portal-release-evidence.schema.json"
    schema = json.loads(schema_path.read_text(encoding="utf-8"))
    jsonschema.Draft202012Validator.check_schema(schema)
    validator = jsonschema.Draft202012Validator(schema)
    validator.validate(legacy_evidence(
        **{"$schema": "https://json-schema.org/draft/2020-12/schema"},
    ))
    validator.validate(signed_evidence())
    with pytest.raises(jsonschema.ValidationError):
        validator.validate(legacy_evidence(releaseId="RC.1"))


def test_attestation_download_flattens_the_single_pinned_artifact():
    import yaml

    workflow_path = REPO_ROOT / ".github/workflows/frontend.yml"
    workflow = yaml.load(workflow_path.read_text(encoding="utf-8"), Loader=yaml.BaseLoader)
    job = workflow["jobs"]["attest-portal-release"]
    download = next(step for step in job["steps"] if step.get("uses") == "actions/download-artifact@v4")
    assert download["with"]["artifact-ids"] == "${{ env.RELEASE_ARTIFACT_ID }}"
    assert download["with"]["path"] == ".work/portal-release-download"
    assert download["with"]["merge-multiple"] == "true"
    create = next(step for step in job["steps"] if step.get("name") == "Bind signed evidence to the selected package and source")
    assert "--evidence .work/portal-release-download/portal-release-evidence.json" in create["run"]
    assert "--tar .work/portal-release-download/portal-image.tar" in create["run"]
