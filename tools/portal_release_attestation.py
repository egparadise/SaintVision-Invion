"""Create and verify signed portal release evidence from one producing Actions run."""

from __future__ import annotations

import argparse
import datetime as dt
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
from typing import Any, Callable

try:
    from tools import create_vf_cl_ci_attestation_receipt as receipt_pattern
    from tools import verify_vf_cl_ci_attestation as verification_pattern
except ModuleNotFoundError:
    import create_vf_cl_ci_attestation_receipt as receipt_pattern
    import verify_vf_cl_ci_attestation as verification_pattern


SCHEMA = "2.0.0"
LEGACY_SCHEMA = "1.0.0"
REPOSITORY = receipt_pattern.REPOSITORY
WORKFLOW_PATH = ".github/workflows/frontend.yml"
RELEASE_ARTIFACT_NAME = "saintvision-portal-release"
RELEASE_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")
RAW_SHA256 = re.compile(r"^[0-9a-f]{64}$")
DECIMAL = re.compile(r"^[0-9]+$")
LEGACY_KEYS = frozenset({
    "schemaVersion", "codeSha", "imageId", "tarSha256", "buildRunId", "buildTimestamp",
})
SIGNED_KEYS = frozenset({
    "schemaVersion", "releaseId", "repository", "workflowPath", "event", "codeSha",
    "headRef", "buildRunId", "runAttempt", "buildTimestamp", "imageId", "tarSha256",
    "releaseArtifact",
})
Runner = Callable[..., subprocess.CompletedProcess[str]]


class ReleaseEvidenceError(ValueError):
    pass


def load_json(path: Path) -> dict[str, Any]:
    try:
        value = json.loads(
            path.read_text(encoding="utf-8"), object_pairs_hook=receipt_pattern._strict_object
        )
    except (OSError, UnicodeError, json.JSONDecodeError, receipt_pattern.ReceiptError) as error:
        raise ReleaseEvidenceError(f"JSON input is unavailable or invalid: {type(error).__name__}") from None
    if not isinstance(value, dict):
        raise ReleaseEvidenceError("release input must be a JSON object")
    return value


def _utc(value: Any, field: str) -> dt.datetime:
    try:
        receipt_pattern._utc(value, field)
    except receipt_pattern.ReceiptError as error:
        raise ReleaseEvidenceError(str(error)) from None
    return dt.datetime.fromisoformat(value.replace("Z", "+00:00"))


def _validate_legacy(evidence: dict[str, Any]) -> None:
    if set(evidence) != LEGACY_KEYS:
        raise ReleaseEvidenceError("unsigned portal evidence key set is not exact")
    if evidence.get("schemaVersion") != LEGACY_SCHEMA:
        raise ReleaseEvidenceError("unsigned portal evidence schema is not supported")
    if not isinstance(evidence.get("codeSha"), str) or not receipt_pattern.SHA.fullmatch(evidence["codeSha"]):
        raise ReleaseEvidenceError("codeSha must be a full lowercase commit")
    if not isinstance(evidence.get("imageId"), str) or not receipt_pattern.ARTIFACT_DIGEST.fullmatch(evidence["imageId"]):
        raise ReleaseEvidenceError("imageId must be the Docker-reported image ID")
    if not isinstance(evidence.get("tarSha256"), str) or not RAW_SHA256.fullmatch(evidence["tarSha256"]):
        raise ReleaseEvidenceError("tarSha256 must be a lowercase SHA-256 digest")
    if not isinstance(evidence.get("buildRunId"), str) or not DECIMAL.fullmatch(evidence["buildRunId"]):
        raise ReleaseEvidenceError("buildRunId must be a decimal string")
    _utc(evidence.get("buildTimestamp"), "buildTimestamp")


def verify_tarball_digest(evidence: dict[str, Any], tar_path: Path) -> None:
    _validate_legacy(evidence)
    digest = hashlib.sha256()
    try:
        with tar_path.open("rb") as stream:
            while chunk := stream.read(65536):
                digest.update(chunk)
    except OSError:
        raise ReleaseEvidenceError("portal package tarball is unavailable") from None
    if digest.hexdigest() != evidence["tarSha256"]:
        raise ReleaseEvidenceError("portal package tarball digest does not match its evidence")


def build_signed_evidence(*, evidence: dict[str, Any], metadata: dict[str, Any],
                          artifact_id: str, artifact_name: str,
                          expected_artifact_digest: str, repository: str, run_id: str,
                          run_attempt: str, event: str, head_sha: str, head_ref: str,
                          release_id: str, producer_conclusion: str,
                          now: dt.datetime | None = None) -> dict[str, Any]:
    _validate_legacy(evidence)
    if repository != REPOSITORY:
        raise ReleaseEvidenceError(f"repository must be {REPOSITORY}")
    if run_id != evidence["buildRunId"] or not DECIMAL.fullmatch(run_id):
        raise ReleaseEvidenceError("release evidence does not belong to the current run")
    if not DECIMAL.fullmatch(run_attempt) or int(run_attempt) < 1:
        raise ReleaseEvidenceError("run attempt must be a positive decimal string")
    if event != "workflow_dispatch":
        raise ReleaseEvidenceError("signed portal releases are workflow_dispatch-only")
    if head_sha != evidence["codeSha"] or not receipt_pattern.SHA.fullmatch(head_sha):
        raise ReleaseEvidenceError("release evidence is not bound to the current source revision")
    if not isinstance(head_ref, str) or not head_ref.startswith("refs/heads/"):
        raise ReleaseEvidenceError("head ref must be a branch ref")
    if not isinstance(release_id, str) or not RELEASE_ID.fullmatch(release_id):
        raise ReleaseEvidenceError("releaseId is missing or malformed")
    if producer_conclusion != "success":
        raise ReleaseEvidenceError("the portal producer job did not succeed")
    if artifact_name != RELEASE_ARTIFACT_NAME:
        raise ReleaseEvidenceError("unexpected portal release artifact name")
    try:
        artifact = receipt_pattern.select_artifact(
            metadata, artifact_id=artifact_id, artifact_name=artifact_name,
            run_id=run_id, head_sha=head_sha,
        )
        expected_digest = receipt_pattern.normalize_artifact_digest(expected_artifact_digest)
    except receipt_pattern.ReceiptError as error:
        raise ReleaseEvidenceError(str(error)) from None
    if artifact["digest"] != expected_digest:
        raise ReleaseEvidenceError("upload output and Actions API artifact digests do not match")
    moment = now or dt.datetime.now(dt.timezone.utc)
    if moment.tzinfo is None:
        raise ReleaseEvidenceError("verification time source must be timezone-aware")
    moment = moment.astimezone(dt.timezone.utc)
    if _utc(artifact["expiresAt"], "expires_at") <= moment:
        raise ReleaseEvidenceError("portal release artifact is expired")
    if _utc(evidence["buildTimestamp"], "buildTimestamp") > moment:
        raise ReleaseEvidenceError("portal release build timestamp is in the future")
    return {
        "schemaVersion": SCHEMA,
        "releaseId": release_id,
        "repository": repository,
        "workflowPath": WORKFLOW_PATH,
        "event": event,
        "codeSha": head_sha,
        "headRef": head_ref,
        "buildRunId": run_id,
        "runAttempt": run_attempt,
        "buildTimestamp": evidence["buildTimestamp"],
        "imageId": evidence["imageId"],
        "tarSha256": evidence["tarSha256"],
        "releaseArtifact": artifact,
    }


def validate_signed_evidence(evidence: dict[str, Any], *, now: dt.datetime | None = None) -> None:
    if set(evidence) != SIGNED_KEYS:
        raise ReleaseEvidenceError("signed portal evidence key set is not exact")
    if evidence.get("schemaVersion") != SCHEMA:
        raise ReleaseEvidenceError("signed portal evidence schema is not supported")
    if not isinstance(evidence.get("releaseId"), str) or not RELEASE_ID.fullmatch(evidence["releaseId"]):
        raise ReleaseEvidenceError("releaseId is missing or malformed")
    if evidence.get("repository") != REPOSITORY:
        raise ReleaseEvidenceError("signed portal evidence repository is not authoritative")
    if evidence.get("workflowPath") != WORKFLOW_PATH:
        raise ReleaseEvidenceError("signed portal evidence workflow is not authoritative")
    if evidence.get("event") != "workflow_dispatch":
        raise ReleaseEvidenceError("signed portal evidence is not dispatch-produced")
    if not isinstance(evidence.get("codeSha"), str) or not receipt_pattern.SHA.fullmatch(evidence["codeSha"]):
        raise ReleaseEvidenceError("codeSha must be a full lowercase commit")
    if not isinstance(evidence.get("headRef"), str) or not evidence["headRef"].startswith("refs/heads/"):
        raise ReleaseEvidenceError("head ref must be a branch ref")
    if not isinstance(evidence.get("buildRunId"), str) or not DECIMAL.fullmatch(evidence["buildRunId"]):
        raise ReleaseEvidenceError("buildRunId must be a decimal string")
    if not isinstance(evidence.get("runAttempt"), str) or not DECIMAL.fullmatch(evidence["runAttempt"]) \
            or int(evidence["runAttempt"]) < 1:
        raise ReleaseEvidenceError("run attempt must be a positive decimal string")
    if not isinstance(evidence.get("imageId"), str) or not receipt_pattern.ARTIFACT_DIGEST.fullmatch(evidence["imageId"]):
        raise ReleaseEvidenceError("imageId must be the Docker-reported image ID")
    if not isinstance(evidence.get("tarSha256"), str) or not RAW_SHA256.fullmatch(evidence["tarSha256"]):
        raise ReleaseEvidenceError("tarSha256 must be a lowercase SHA-256 digest")
    artifact = evidence.get("releaseArtifact")
    if not isinstance(artifact, dict) or set(artifact) != receipt_pattern.ARTIFACT_KEYS:
        raise ReleaseEvidenceError("releaseArtifact key set is not exact")
    if not isinstance(artifact.get("id"), str) or not DECIMAL.fullmatch(artifact["id"]):
        raise ReleaseEvidenceError("release artifact ID must be a decimal string")
    if artifact.get("name") != RELEASE_ARTIFACT_NAME:
        raise ReleaseEvidenceError("unexpected portal release artifact name")
    if not isinstance(artifact.get("digest"), str) or not receipt_pattern.ARTIFACT_DIGEST.fullmatch(artifact["digest"]):
        raise ReleaseEvidenceError("release artifact digest is missing or malformed")
    created = _utc(artifact.get("createdAt"), "createdAt")
    expires = _utc(artifact.get("expiresAt"), "expiresAt")
    built = _utc(evidence.get("buildTimestamp"), "buildTimestamp")
    if expires <= created:
        raise ReleaseEvidenceError("portal release artifact expiry precedes creation")
    moment = now or dt.datetime.now(dt.timezone.utc)
    if moment.tzinfo is None:
        raise ReleaseEvidenceError("verification time source must be timezone-aware")
    moment = moment.astimezone(dt.timezone.utc)
    if expires <= moment:
        raise ReleaseEvidenceError("portal release artifact is stale or expired")
    if built > moment or created > moment:
        raise ReleaseEvidenceError("portal release evidence timestamps are in the future")


def verify(evidence_path: Path, bundle_path: Path, *, expected_release_id: str | None = None,
           expected_code_sha: str | None = None, expected_run_id: str | None = None,
           expected_ref: str | None = None, output_path: Path | None = None,
           now: dt.datetime | None = None,
           runner: Runner = subprocess.run) -> dict[str, Any]:
    if not bundle_path.is_file():
        raise ReleaseEvidenceError("attestation bundle is missing")
    evidence = load_json(evidence_path)
    validate_signed_evidence(evidence, now=now)
    for field, actual, expected in (
        ("releaseId", evidence["releaseId"], expected_release_id),
        ("codeSha", evidence["codeSha"], expected_code_sha),
        ("buildRunId", evidence["buildRunId"], expected_run_id),
        ("headRef", evidence["headRef"], expected_ref),
    ):
        if expected is not None and actual != expected:
            raise ReleaseEvidenceError(f"selected {field} does not match the signed release")
    command = [
        shutil.which("gh") or "gh", "attestation", "verify", str(evidence_path),
        "--repo", REPOSITORY,
        "--bundle", str(bundle_path),
        "--signer-workflow", f"{REPOSITORY}/{WORKFLOW_PATH}",
        "--source-digest", evidence["codeSha"],
        "--source-ref", evidence["headRef"],
        "--deny-self-hosted-runners",
        "--format", "json",
    ]
    try:
        completed = runner(command, capture_output=True, text=True, encoding="utf-8", errors="strict")
    except UnicodeDecodeError:
        raise ReleaseEvidenceError("gh verification output is not valid UTF-8") from None
    if completed.returncode != 0:
        raise ReleaseEvidenceError("GitHub attestation signature or identity verification failed")
    if not isinstance(completed.stdout, str) or not completed.stdout.strip():
        raise ReleaseEvidenceError("gh verification produced no output to verify")
    try:
        verification = json.loads(completed.stdout, object_pairs_hook=receipt_pattern._strict_object)
        if not isinstance(verification, list) or not verification:
            raise ReleaseEvidenceError("gh returned no verified attestation")
        digest = hashlib.sha256(evidence_path.read_bytes()).hexdigest()
        signer = f"https://github.com/{REPOSITORY}/{WORKFLOW_PATH}@{evidence['headRef']}"
        invocation = (f"https://github.com/{REPOSITORY}/actions/runs/{evidence['buildRunId']}"
                      f"/attempts/{evidence['runAttempt']}")
        matched = False
        for row in verification:
            subjects = verification_pattern.verified_subjects([row])
            if not any(subject.get("name") == evidence_path.name
                       and subject.get("digest") == {"sha256": digest} for subject in subjects):
                continue
            # Compare within the result that authenticated these exact bytes.
            result = row["verificationResult"]
            certificate = result["signature"]["certificate"]
            if (certificate["subjectAlternativeName"] != signer
                    or certificate["buildSignerURI"] != signer):
                raise ReleaseEvidenceError("verified signer workflow/ref differs from signed release")
            metadata = result["statement"]["predicate"]["runDetails"]["metadata"]
            if certificate["runInvocationURI"] != invocation or metadata["invocationId"] != invocation:
                raise ReleaseEvidenceError("verified run/attempt differs from signed release")
            matched = True
    except (json.JSONDecodeError, KeyError, TypeError, receipt_pattern.ReceiptError,
            verification_pattern.AttestationError):
        raise ReleaseEvidenceError("gh verification output is invalid") from None
    if not matched:
        raise ReleaseEvidenceError("verified subjects do not bind the exact signed evidence bytes")
    if output_path is not None:
        output_path.parent.mkdir(parents=True, exist_ok=True)
        output_path.write_text(json.dumps(verification, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return evidence


def parser() -> argparse.ArgumentParser:
    result = argparse.ArgumentParser(description=__doc__)
    commands = result.add_subparsers(dest="command", required=True)
    create = commands.add_parser("create")
    create.add_argument("--evidence", type=Path, required=True)
    create.add_argument("--tar", type=Path, required=True)
    create.add_argument("--artifact-metadata", type=Path, required=True)
    create.add_argument("--artifact-id", required=True)
    create.add_argument("--artifact-name", default=RELEASE_ARTIFACT_NAME)
    create.add_argument("--expected-artifact-digest", required=True)
    create.add_argument("--release-id", required=True)
    create.add_argument("--producer-conclusion", required=True)
    create.add_argument("--out", type=Path, required=True)
    verify_parser = commands.add_parser("verify")
    verify_parser.add_argument("--evidence", type=Path, required=True)
    verify_parser.add_argument("--bundle", type=Path, required=True)
    verify_parser.add_argument("--release-id")
    verify_parser.add_argument("--expected-code-sha")
    verify_parser.add_argument("--expected-run-id")
    verify_parser.add_argument("--expected-ref")
    verify_parser.add_argument("--output", type=Path)
    return result


def main(argv: list[str] | None = None) -> int:
    args = parser().parse_args(argv)
    try:
        if args.command == "create":
            unsigned = load_json(args.evidence)
            verify_tarball_digest(unsigned, args.tar)
            evidence = build_signed_evidence(
                evidence=unsigned, metadata=load_json(args.artifact_metadata),
                artifact_id=args.artifact_id, artifact_name=args.artifact_name,
                expected_artifact_digest=args.expected_artifact_digest,
                repository=os.environ.get("GITHUB_REPOSITORY", ""),
                run_id=os.environ.get("GITHUB_RUN_ID", ""),
                run_attempt=os.environ.get("GITHUB_RUN_ATTEMPT", ""),
                event=os.environ.get("GITHUB_EVENT_NAME", ""),
                head_sha=os.environ.get("SOURCE_HEAD_SHA", ""),
                head_ref=os.environ.get("GITHUB_REF", ""), release_id=args.release_id,
                producer_conclusion=args.producer_conclusion,
            )
            args.out.parent.mkdir(parents=True, exist_ok=True)
            args.out.write_text(json.dumps(evidence, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
            return 0
        evidence = verify(
            args.evidence, args.bundle, expected_release_id=args.release_id,
            expected_code_sha=args.expected_code_sha, expected_run_id=args.expected_run_id,
            expected_ref=args.expected_ref, output_path=args.output,
        )
    except ReleaseEvidenceError as error:
        print(f"refused: {error}")
        return 2
    print(json.dumps({
        "status": "VERIFIED", "releaseId": evidence["releaseId"],
        "runId": evidence["buildRunId"], "headSha": evidence["codeSha"],
        "tarSha256": evidence["tarSha256"],
    }, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
