"""Live disposable control harness for the accepted S11 temp-residue observer (8726c437).

Verifies ``observe_s3_temp_residue`` against the pinned disposable MinIO image
under a fresh owned run prefix with:
  1. baseline clean (anchor object only -> expected 0)
  2. one planted stray key alone (-> expected 1)
  3. stray key + one incomplete multipart upload together (-> expected 2)
  4. one incomplete multipart upload alone (-> expected 1)
  5. post-cleanup with anchor (-> expected 0)
  6. final empty run prefix after anchor removal (-> expected 0)

Captures the exact real ``mc`` JSON shapes, exit codes, and observer counts
without altering ``tools/run_s11_storage_failure_hosted.py`` or ``services/``.
"""

from __future__ import annotations

from datetime import datetime, timezone
import hashlib
import hmac
import json
import os
from pathlib import Path
import subprocess
import sys
from urllib.error import HTTPError
from urllib.parse import quote, urlsplit
from urllib.request import Request, urlopen
from uuid import uuid4
import xml.etree.ElementTree as ET

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "services" / "control-plane" / "src"))
sys.path.insert(0, str(ROOT / "tools"))

from inv.s3_client import S3Client, S3Config, UrlLibTransport  # noqa: E402
import run_s11_storage_failure_hosted as observer_mod  # noqa: E402

EXPECTED_OBSERVER_BLOB = "e48c439ab4070101dd71720f9f09489bcaa06008"


def _sigv4_sign(key: bytes, value: str) -> bytes:
    return hmac.new(key, value.encode("utf-8"), hashlib.sha256).digest()


def _signed_s3_query_request(
    config: S3Config,
    method: str,
    key: str,
    canonical_query: str,
    body: bytes = b"",
) -> tuple[int, bytes]:
    """Disposable fixture helper for CreateMultipartUpload / AbortMultipartUpload."""

    now = datetime.now(timezone.utc)
    parsed = urlsplit(config.endpoint)
    host = parsed.netloc
    segments = [config.bucket, *key.split("/")]
    canonical_uri = "/" + "/".join(quote(seg, safe="-_.~") for seg in segments)
    url = f"{config.endpoint}{canonical_uri}?{canonical_query}"
    payload_hash = hashlib.sha256(body).hexdigest()
    amz_date = now.strftime("%Y%m%dT%H%M%SZ")
    date_stamp = amz_date[:8]
    headers = {
        "host": host,
        "x-amz-content-sha256": payload_hash,
        "x-amz-date": amz_date,
    }
    signed_names = ";".join(sorted(headers))
    canonical_headers = "".join(f"{name}:{headers[name].strip()}\n" for name in sorted(headers))
    canonical_request = "\n".join(
        [method, canonical_uri, canonical_query, canonical_headers, signed_names, payload_hash]
    )
    scope = f"{date_stamp}/{config.region}/s3/aws4_request"
    string_to_sign = "\n".join(
        [
            "AWS4-HMAC-SHA256",
            amz_date,
            scope,
            hashlib.sha256(canonical_request.encode("utf-8")).hexdigest(),
        ]
    )
    k_date = _sigv4_sign(("AWS4" + config.secret_key).encode("utf-8"), date_stamp)
    k_region = _sigv4_sign(k_date, config.region)
    k_service = _sigv4_sign(k_region, "s3")
    k_signing = _sigv4_sign(k_service, "aws4_request")
    signature = hmac.new(k_signing, string_to_sign.encode("utf-8"), hashlib.sha256).hexdigest()
    headers["authorization"] = (
        f"AWS4-HMAC-SHA256 Credential={config.access_key}/{scope}, "
        f"SignedHeaders={signed_names}, Signature={signature}"
    )
    req = Request(url, data=body if method in {"POST", "PUT"} else None, method=method, headers=headers)
    try:
        with urlopen(req, timeout=15) as resp:
            return resp.status, resp.read()
    except HTTPError as err:
        return err.code, err.read()


def _create_multipart_upload(config: S3Config, key: str) -> str:
    status, body = _signed_s3_query_request(config, "POST", key, "uploads=")
    if status != 200:
        raise RuntimeError(f"CreateMultipartUpload failed with status {status}")
    root = ET.fromstring(body)
    for elem in root.iter():
        if elem.tag.endswith("UploadId") and elem.text:
            return elem.text.strip()
    raise RuntimeError("CreateMultipartUpload response missing UploadId")


def _abort_multipart_upload(config: S3Config, key: str, upload_id: str) -> int:
    q = f"uploadId={quote(upload_id, safe='-_.~')}"
    status, _ = _signed_s3_query_request(config, "DELETE", key, q)
    return status


def _parse_ndjson_preview(raw_bytes: bytes) -> list[object]:
    out: list[object] = []
    for line in raw_bytes.decode("utf-8", errors="replace").splitlines():
        if not line.strip():
            continue
        try:
            out.append(json.loads(line))
        except json.JSONDecodeError:
            out.append({"_unparsedLine": line})
    return out


def _observe_with_capture(
    config: S3Config,
    *,
    owner: str,
    run_prefix: str,
    allowed_keys: set[str],
    expected_present_keys: set[str],
) -> tuple[int | None, list[dict]]:
    transcript: list[dict] = []

    def recording_mc(container: str, mc_host: str, args: tuple[str, ...]):
        res = observer_mod._run_mc_readonly(container, mc_host, args)
        if res is None:
            transcript.append({"args": list(args), "returncode": None, "stdoutJson": [], "stderr": ""})
        else:
            transcript.append(
                {
                    "args": list(args),
                    "returncode": res.returncode,
                    "stdoutLines": len([l for l in res.stdout.decode("utf-8", errors="replace").splitlines() if l.strip()]),
                    "stdoutJson": _parse_ndjson_preview(res.stdout),
                    "stderr": res.stderr.decode("utf-8", errors="replace"),
                }
            )
        return res

    mp_transcript: list[dict] = []

    class RecordingMultipartTransport:
        def __init__(self):
            self.delegate = UrlLibTransport()

        def request(self, method, url, headers, body):
            resp = self.delegate.request(method, url, headers, body)
            mp_transcript.append(
                {
                    "method": method,
                    "query": urlsplit(url).query,
                    "status": resp.status,
                    "bodyXml": resp.body.decode("utf-8", errors="replace"),
                }
            )
            return resp

    observed = observer_mod.observe_s3_temp_residue(
        config,
        owner=owner,
        run_prefix=run_prefix,
        allowed_keys=allowed_keys,
        expected_present_keys=expected_present_keys,
        mc_runner=recording_mc,
        multipart_transport=RecordingMultipartTransport(),
    )
    return observed, {"mc": transcript, "listMultipartUploads": mp_transcript}


def _git(*args: str) -> str:
    return subprocess.run(["git", *args], cwd=ROOT, text=True, capture_output=True, check=True).stdout.strip()


def main() -> int:
    owner = os.environ["INV_S11_SOURCE_RUN_ID"]
    out_path = Path(os.environ["INV_S11_CONTROLS_REPORT"])
    minio_digest = os.environ["INV_S11_MINIO_IMAGE_DIGEST"]
    observer_blob = _git("rev-parse", "HEAD:tools/run_s11_storage_failure_hosted.py")
    if observer_blob != EXPECTED_OBSERVER_BLOB:
        raise RuntimeError(
            f"Observer blob mismatch: got {observer_blob}, expected {EXPECTED_OBSERVER_BLOB} (8726c437)"
        )

    config = observer_mod._s3_config()
    client = S3Client(config)
    run_prefix = f"s11-hosted/{owner}"
    case_dir = f"{run_prefix}/control-{uuid4().hex[:12]}"
    anchor_key = f"{case_dir}/v1/tenants/aaaaaaaa-1111-4111-8111-111111111111/projects/ctrl/objects/{uuid4()}"
    stray_key = f"{case_dir}/v1/tenants/aaaaaaaa-1111-4111-8111-111111111111/projects/ctrl/objects/tmp-stray-{uuid4().hex[:8]}"
    incomplete_key = f"{case_dir}/v1/tenants/aaaaaaaa-1111-4111-8111-111111111111/projects/ctrl/objects/tmp-multipart-{uuid4().hex[:8]}"

    anchor_body = b"s11-observer-control-anchor"
    stray_body = b"s11-observer-control-stray"
    upload_id: str | None = None
    stages: list[dict] = []

    def record_stage(name: str, expected: int, allowed: set[str], expected_present: set[str], extra: dict | None = None):
        observed, transcript = _observe_with_capture(
            config,
            owner=owner,
            run_prefix=run_prefix,
            allowed_keys=allowed,
            expected_present_keys=expected_present,
        )
        stages.append(
            {
                "stage": name,
                "expectedTempResidueCount": expected,
                "observedTempResidueCount": observed,
                "matched": observed == expected,
                "details": extra or {},
                "mcTranscript": transcript["mc"],
                "multipartTranscript": transcript["listMultipartUploads"],
            }
        )

    try:
        # Plant anchor object
        put_anchor = client.put(anchor_key, anchor_body, hashlib.sha256(anchor_body).hexdigest())
        assert put_anchor.status in {200, 201, 204}, f"anchor put failed ({put_anchor.status})"
        record_stage("01_baseline_clean", 0, {anchor_key}, {anchor_key})

        # Plant stray key alone
        put_stray = client.put(stray_key, stray_body, hashlib.sha256(stray_body).hexdigest())
        assert put_stray.status in {200, 201, 204}, f"stray put failed ({put_stray.status})"
        record_stage("02_stray_key_only", 1, {anchor_key}, {anchor_key})

        # Add incomplete multipart upload while stray key is present
        upload_id = _create_multipart_upload(config, incomplete_key)
        diag_info = {}
        for label, qp in [
            ("no_prefix", {"uploads": ""}),
            ("no_trailing_slash", {"uploads": "", "prefix": run_prefix}),
            ("with_trailing_slash", {"uploads": "", "prefix": f"{run_prefix}/"}),
            ("exact_key_prefix", {"uploads": "", "prefix": incomplete_key}),
        ]:
            r = observer_mod._signed_readonly_bucket_query(config, qp)
            diag_info[f"before_part_{label}"] = {
                "status": None if r is None else r.status,
                "xml": "" if r is None else r.body.decode("utf-8", errors="replace"),
            }
        find_res = subprocess.run(
            ["docker", "exec", "saintvision-s11-storage-minio", "find", "/data/.minio.sys/multipart", "-maxdepth", "4"],
            capture_output=True, text=True, timeout=10,
        )
        diag_info["before_part_fs"] = find_res.stdout.splitlines()[:20]
        # Now upload part 1 and re-query
        p1_status, _ = _signed_s3_query_request(
            config, "PUT", incomplete_key, f"partNumber=1&uploadId={quote(upload_id, safe='-_.~')}", b"part1-bytes-1234"
        )
        diag_info["part1_put_status"] = p1_status
        for label, qp in [
            ("no_prefix", {"uploads": ""}),
            ("with_trailing_slash", {"uploads": "", "prefix": f"{run_prefix}/"}),
        ]:
            r = observer_mod._signed_readonly_bucket_query(config, qp)
            diag_info[f"after_part_{label}"] = {
                "status": None if r is None else r.status,
                "xml": "" if r is None else r.body.decode("utf-8", errors="replace"),
            }
        mc_inc_bucket = observer_mod._run_mc_readonly(
            "saintvision-s11-storage-minio",
            observer_mod._mc_host_env(config),
            ("/usr/bin/mc", "ls", "--incomplete", "--recursive", "--json", f"s11/{config.bucket}"),
        )
        diag_info["after_part_mc_bucket"] = {
            "rc": None if mc_inc_bucket is None else mc_inc_bucket.returncode,
            "stdout": "" if mc_inc_bucket is None else mc_inc_bucket.stdout.decode("utf-8", errors="replace"),
            "stderr": "" if mc_inc_bucket is None else mc_inc_bucket.stderr.decode("utf-8", errors="replace"),
        }
        print("=== MINIO MULTIPART DIAGNOSTIC ===")
        print(json.dumps(diag_info, indent=2))
        record_stage(
            "03_stray_and_incomplete_together",
            2,
            {anchor_key},
            {anchor_key},
            {"multipartUploadCreated": True},
        )

        # Remove stray key so incomplete multipart upload is tested alone
        del_stray = client.delete(stray_key)
        assert del_stray.status in {200, 202, 204}, f"stray delete failed ({del_stray.status})"
        assert client.head(stray_key).status == 404, "stray key still present after delete"
        record_stage("04_incomplete_only", 1, {anchor_key}, {anchor_key})

        # Abort incomplete multipart upload and verify return to 0 with anchor intact
        abort_status = _abort_multipart_upload(config, incomplete_key, upload_id)
        assert abort_status in {200, 204}, f"abort multipart failed ({abort_status})"
        upload_id = None
        record_stage(
            "05_post_cleanup_with_anchor",
            0,
            {anchor_key},
            {anchor_key},
            {"abortMultipartStatus": abort_status},
        )

        # Delete anchor and verify clean empty run prefix -> 0
        del_anchor = client.delete(anchor_key)
        assert del_anchor.status in {200, 202, 204}, f"anchor delete failed ({del_anchor.status})"
        assert client.head(anchor_key).status == 404, "anchor key still present after delete"
        record_stage("06_final_empty_run_prefix", 0, set(), set())
    finally:
        if upload_id is not None:
            _abort_multipart_upload(config, incomplete_key, upload_id)
        client.delete(stray_key)
        client.delete(anchor_key)

    report = {
        "schemaVersion": "1.0.0",
        "kind": "s11-temp-observer-live-controls",
        "separateFromScoring": True,
        "referenceOnly": True,
        "acceptedObserverCommit": "7bde2ec7044d6f9ac45cb3535a8eb1ae6658223e",
        "observerFile": {
            "path": "tools/run_s11_storage_failure_hosted.py",
            "blob": observer_blob,
        },
        "rehearsalHeadSha": _git("rev-parse", "HEAD"),
        "sourceRunId": owner,
        "minioImageDigest": minio_digest,
        "runPrefix": run_prefix,
        "allMatched": all(stage["matched"] for stage in stages),
        "stageSummary": [
            {
                "stage": s["stage"],
                "expected": s["expectedTempResidueCount"],
                "observed": s["observedTempResidueCount"],
                "matched": s["matched"],
            }
            for s in stages
        ],
        "stages": stages,
    }
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(report["stageSummary"], indent=2))
    print("allMatched:", report["allMatched"])
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
