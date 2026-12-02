"""Disposable live MinIO verification for 6ad7cf23 (OBJ-04 version-exact recovery).

Runs against fresh disposable versioned and unversioned MinIO buckets on loopback,
without modifying any product code, deployment policy, or S11 scoring rules.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
from urllib.parse import parse_qs, urlsplit
from uuid import uuid4

REPO_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO_ROOT / "services" / "control-plane" / "src"))

from inv.errors import DomainError
from inv.s3_client import HttpResponse, S3Client, S3Config, UrlLibTransport
from inv.s3_object_store import S3Objects

EXPECTED_BLOBS = {
    "services/control-plane/src/inv/s3_client.py": "823a616fd6b299d1f0dbbb51a45a541b86bca3c7",
    "services/control-plane/src/inv/s3_object_store.py": "c0e3763506af25324981ace0b80e9c40bf28e4b6",
    "tools/run_s11_storage_failure_hosted.py": "f2e05727ff04fc4a9dfbfd6227e4e998592da49d",
}

TENANT_ID = "11111111-1111-4111-8111-111111111111"
PROJECT_ID = "proj-s11-verify"
CONTAINER_NAME = os.environ.get("MINIO_CONTAINER", "saintvision-s11-storage-minio")
ENDPOINT = os.environ.get("INV_OBJECT_STORE_ENDPOINT", "http://127.0.0.1:9000")
ACCESS_KEY = os.environ.get("INV_OBJECT_STORE_ACCESS_KEY_ID", "s11-storage-ci")
SECRET_KEY = os.environ.get("INV_OBJECT_STORE_SECRET_ACCESS_KEY", "s11-storage-ci-only")
REGION = os.environ.get("INV_OBJECT_STORE_REGION", "us-east-1")
VERSIONED_BUCKET = os.environ.get("VERIFY_VERSIONED_BUCKET", "saintvision-s11-verify-ver")
UNVERSIONED_BUCKET = os.environ.get("VERIFY_UNVERSIONED_BUCKET", "saintvision-s11-verify-unver")
OUTPUT_PATH = Path(os.environ.get("VERIFY_OUTPUT", "evidence/s11-verify-6ad7cf23.json"))


def _git_blob_sha(rel_path: str) -> str:
    data = (REPO_ROOT / rel_path).read_bytes()
    header = f"blob {len(data)}\0".encode("utf-8")
    return hashlib.sha1(header + data).hexdigest()


def _run_mc(*args: str) -> tuple[int, str, str]:
    proc = subprocess.run(
        ["docker", "exec", CONTAINER_NAME, "/usr/bin/mc", *args],
        capture_output=True,
        text=True,
        check=False,
    )
    return proc.returncode, proc.stdout, proc.stderr


def _parse_ndjson(stdout: str) -> list[dict]:
    items = []
    for line in stdout.splitlines():
        line = line.strip()
        if not line:
            continue
        items.append(json.loads(line))
    return items


def mc_version_info(bucket: str) -> dict:
    rc, out, err = _run_mc("version", "info", "--json", f"s11/{bucket}")
    assert rc == 0, f"mc version info failed ({rc}): {err}"
    records = _parse_ndjson(out)
    assert records, f"empty mc version info for {bucket}"
    rec = records[-1]
    return {
        "bucket": bucket,
        "status": rec.get("status"),
        "versioningStatus": rec.get("versioning", {}).get("status") if isinstance(rec.get("versioning"), dict) else rec.get("status"),
        "raw": rec,
    }


def mc_list_versions(bucket: str, exact_key: str = "") -> list[dict]:
    target = f"s11/{bucket}"
    rc, out, err = _run_mc("ls", "--versions", "--recursive", "--json", target)
    assert rc == 0, f"mc ls --versions failed for {target} ({rc}): {err}"
    entries = []
    for item in _parse_ndjson(out):
        if item.get("status") == "error":
            raise AssertionError(f"mc ls error for {target}: {item}")
        item_type = item.get("type")
        if item_type == "folder":
            continue
        key = item.get("key")
        if not key:
            continue
        if exact_key and key != exact_key:
            continue
        is_dm = bool(item.get("isDeleteMarker", False)) or item_type in {"del", "delete-marker", "deleteMarker"}
        entries.append(
            {
                "key": key,
                "type": item_type,
                "versionId": item.get("versionId") or None,
                "isDeleteMarker": is_dm,
                "size": item.get("size"),
                "etag": item.get("etag"),
                "versionIndex": item.get("versionIndex"),
                "versionOrdinal": item.get("versionOrdinal"),
                "raw": item,
            }
        )
    return entries


def _count_history(entries: list[dict]) -> dict[str, int]:
    versions = [e for e in entries if not e["isDeleteMarker"]]
    markers = [e for e in entries if e["isDeleteMarker"]]
    return {
        "totalEntries": len(entries),
        "versionCount": len(versions),
        "deleteMarkerCount": len(markers),
    }


@dataclass
class RecordedRequest:
    method: str
    path: str
    version_id_query: str | None
    status: int
    response_version_id: str | None
    response_etag: str | None


class RecordingTransport:
    """Wraps real UrlLibTransport and optional per-operation hooks."""

    def __init__(
        self,
        *,
        on_put=None,
        on_before_key_get=None,
        on_after_key_get=None,
        on_after_version_get=None,
    ):
        self.real = UrlLibTransport()
        self.on_put = on_put
        self.on_before_key_get = on_before_key_get
        self.on_after_key_get = on_after_key_get
        self.on_after_version_get = on_after_version_get
        self.records: list[RecordedRequest] = []
        self._key_get_count = 0

    def request(self, method: str, url: str, headers: dict[str, str], body: bytes) -> HttpResponse:
        parsed = urlsplit(url)
        q = parse_qs(parsed.query)
        ver_q = q.get("versionId", [None])[0]

        if method == "PUT" and self.on_put is not None:
            resp = self.on_put(method, url, headers, body)
        else:
            if method == "GET" and ver_q is None:
                self._key_get_count += 1
                if self.on_before_key_get is not None:
                    self.on_before_key_get(self._key_get_count)
            resp = self.real.request(method, url, headers, body)
            if method == "GET" and ver_q is None and self.on_after_key_get is not None:
                resp = self.on_after_key_get(self._key_get_count, resp)
            if method == "GET" and ver_q is not None and self.on_after_version_get is not None:
                self.on_after_version_get(ver_q, resp)

        self.records.append(
            RecordedRequest(
                method=method,
                path=parsed.path,
                version_id_query=ver_q,
                status=resp.status,
                response_version_id=resp.headers.get("x-amz-version-id"),
                response_etag=resp.headers.get("etag"),
            )
        )
        return resp


def _make_config(bucket: str) -> S3Config:
    return S3Config(
        endpoint=ENDPOINT,
        bucket=bucket,
        access_key=ACCESS_KEY,
        secret_key=SECRET_KEY,
        region=REGION,
    )


def _new_locator(store: S3Objects) -> str:
    return store.locator(TENANT_ID, PROJECT_ID, "objects", str(uuid4()))


def _expect_domain_error(fn, expected_code: str, expected_status: int) -> dict:
    try:
        fn()
    except DomainError as exc:
        assert exc.code == expected_code, f"expected {expected_code}, got {exc.code}"
        assert exc.status == expected_status, f"expected {expected_status}, got {exc.status}"
        return {"code": exc.code, "status": exc.status, "retryable": exc.retryable}
    raise AssertionError(f"expected DomainError({expected_code}, {expected_status}), but succeeded")


def _trace_summary(records: list[RecordedRequest]) -> dict:
    key_deletes = [r for r in records if r.method == "DELETE" and r.version_id_query is None]
    ver_deletes = [r for r in records if r.method == "DELETE" and r.version_id_query is not None]
    ver_gets = [r for r in records if r.method == "GET" and r.version_id_query is not None]
    return {
        "requestCount": len(records),
        "keyDeleteCount": len(key_deletes),
        "versionDeleteCount": len(ver_deletes),
        "versionGetCount": len(ver_gets),
        "requests": [asdict(r) for r in records],
    }


def run_v1_corrupt_removed_and_retry_succeeds(control: S3Client) -> dict:
    """V1: Versioned corrupt PUT (200 + v1) -> VERIFY-0010, v1 permanently removed, retry succeeds."""
    body = b"saintvision-v1-full-payload-0123456789abcdef"
    digest = hashlib.sha256(body).hexdigest()
    captured: dict[str, str | None] = {}

    def corrupt_put(_method, _url, _headers, _body):
        resp = control.put(key, body[:7], digest)
        captured["v1"] = resp.headers.get("x-amz-version-id")
        captured["etag1"] = resp.headers.get("etag")
        return resp

    transport = RecordingTransport(on_put=corrupt_put)
    store = S3Objects("s3-minio-v1", "verify/v1", S3Client(_make_config(VERSIONED_BUCKET), transport))
    locator = _new_locator(store)
    key = locator

    err = _expect_domain_error(lambda: store.put(locator, body, digest), "VERIFY-0010", 422)
    v1 = captured["v1"]
    assert v1 and v1 != "null", f"expected real MinIO version id, got {v1!r}"

    after_fail_history = mc_list_versions(VERSIONED_BUCKET, key)
    after_fail_counts = _count_history(after_fail_history)
    head_after_fail = control.head(key).status
    get_v1_after_fail = control.get(key, version_id=v1).status

    assert after_fail_counts == {"totalEntries": 0, "versionCount": 0, "deleteMarkerCount": 0}, after_fail_history
    assert head_after_fail == 404, head_after_fail
    assert get_v1_after_fail == 404, get_v1_after_fail

    trace_fail = _trace_summary(transport.records)
    assert trace_fail["keyDeleteCount"] == 0
    assert trace_fail["versionDeleteCount"] == 1
    assert trace_fail["versionGetCount"] == 1

    # Retry with normal (unfaulted) S3Objects must now succeed cleanly.
    retry_transport = RecordingTransport()
    retry_store = S3Objects("s3-minio-v1", "verify/v1", S3Client(_make_config(VERSIONED_BUCKET), retry_transport))
    retry_store.put(locator, body, digest)
    read_back = retry_store.get(locator, digest, len(body))
    assert read_back == body

    after_retry_history = mc_list_versions(VERSIONED_BUCKET, key)
    after_retry_counts = _count_history(after_retry_history)
    assert after_retry_counts == {"totalEntries": 1, "versionCount": 1, "deleteMarkerCount": 0}, after_retry_history
    v2 = after_retry_history[0]["versionId"]
    assert v2 and v2 != v1 and v2 != "null"
    latest_after_retry = control.get(key)
    assert latest_after_retry.status == 200 and latest_after_retry.headers.get("x-amz-version-id") == v2
    assert after_retry_history[0]["size"] == len(body)

    return {
        "scenario": "V1_versioned_corrupt_put_removed_and_retry_succeeds",
        "passed": True,
        "error": err,
        "v1": v1,
        "v2": v2,
        "afterFail": {
            "headStatus": head_after_fail,
            "getV1Status": get_v1_after_fail,
            "counts": after_fail_counts,
            "history": after_fail_history,
        },
        "afterRetry": {
            "readBackMatched": True,
            "counts": after_retry_counts,
            "history": after_retry_history,
        },
        "faultTrace": trace_fail,
        "retryTrace": _trace_summary(retry_transport.records),
    }


def run_v2a_later_writer_after_delete_same_bytes_etag(control: S3Client) -> dict:
    """V2a: Between PUT(v1) and GET?versionId=v1, actor deletes v1 and writes v2 with identical bytes & ETag."""
    body = b"saintvision-v2a-full-payload-0123456789abcdef"
    digest = hashlib.sha256(body).hexdigest()
    state: dict[str, object] = {}

    def corrupt_put(_method, _url, _headers, _body):
        resp = control.put(key, body[:7], digest)
        state["v1"] = resp.headers.get("x-amz-version-id")
        state["etag1"] = resp.headers.get("etag")
        return resp

    def inject_actor_before_get(call_num: int):
        if call_num != 1:
            return
        v1 = state["v1"]
        del_resp = control.delete(key, version_id=v1)
        assert del_resp.status in {200, 204}, del_resp.status
        put2_resp = control.put(key, body[:7], digest)
        assert put2_resp.status == 200, put2_resp.status
        state["v2"] = put2_resp.headers.get("x-amz-version-id")
        state["etag2"] = put2_resp.headers.get("etag")

    transport = RecordingTransport(on_put=corrupt_put, on_before_key_get=inject_actor_before_get)
    store = S3Objects("s3-minio-v2a", "verify/v2a", S3Client(_make_config(VERSIONED_BUCKET), transport))
    locator = _new_locator(store)
    key = locator

    err = _expect_domain_error(lambda: store.put(locator, body, digest), "VERIFY-0010", 422)
    v1 = state["v1"]
    v2 = state["v2"]
    assert v1 and v2 and v1 != v2
    assert state["etag1"] == state["etag2"], (state["etag1"], state["etag2"])

    trace = _trace_summary(transport.records)
    assert trace["keyDeleteCount"] == 0
    assert trace["versionDeleteCount"] == 0
    assert trace["versionGetCount"] == 1

    latest = control.get(key)
    by_v2 = control.get(key, version_id=v2)
    by_v1 = control.get(key, version_id=v1)
    assert latest.status == 200 and latest.body == body[:7] and latest.headers.get("x-amz-version-id") == v2
    assert by_v2.status == 200 and by_v2.body == body[:7]
    assert by_v1.status == 404

    history = mc_list_versions(VERSIONED_BUCKET, key)
    counts = _count_history(history)
    assert counts == {"totalEntries": 1, "versionCount": 1, "deleteMarkerCount": 0}, history
    assert history[0]["versionId"] == v2 and history[0]["isDeleteMarker"] is False

    return {
        "scenario": "V2a_later_writer_same_bytes_etag_after_actor_delete",
        "passed": True,
        "error": err,
        "v1": v1,
        "v2": v2,
        "etag1": state["etag1"],
        "etag2": state["etag2"],
        "identicalBytesAndEtag": True,
        "latestVersionId": latest.headers.get("x-amz-version-id"),
        "getV1Status": by_v1.status,
        "getV2Status": by_v2.status,
        "counts": counts,
        "history": history,
        "trace": trace,
    }


def run_v2b_later_writer_same_bytes_etag_toctou(control: S3Client) -> dict:
    """V2b: Between GET?versionId=v1 and DELETE?versionId=v1, actor writes v2 with identical bytes & ETag."""
    body = b"saintvision-v2b-full-payload-0123456789abcdef"
    digest = hashlib.sha256(body).hexdigest()
    state: dict[str, object] = {}

    def corrupt_put(_method, _url, _headers, _body):
        resp = control.put(key, body[:7], digest)
        state["v1"] = resp.headers.get("x-amz-version-id")
        state["etag1"] = resp.headers.get("etag")
        return resp

    def inject_concurrent_writer_after_version_get(ver_q: str, resp: HttpResponse):
        assert ver_q == state["v1"] and resp.status == 200
        # Unconditional PUT on versioned bucket creates v2 != v1 directly over v1 with identical bytes & ETag.
        put2 = control._request("PUT", key, body[:7], metadata_digest=digest, if_none_match=None)
        assert put2.status == 200, put2.status
        state["v2"] = put2.headers.get("x-amz-version-id")
        state["etag2"] = put2.headers.get("etag")
        state["midHistory"] = mc_list_versions(VERSIONED_BUCKET, key)

    transport = RecordingTransport(on_put=corrupt_put, on_after_version_get=inject_concurrent_writer_after_version_get)
    store = S3Objects("s3-minio-v2b", "verify/v2b", S3Client(_make_config(VERSIONED_BUCKET), transport))
    locator = _new_locator(store)
    key = locator

    err = _expect_domain_error(lambda: store.put(locator, body, digest), "VERIFY-0010", 422)
    v1 = state["v1"]
    v2 = state["v2"]
    assert v1 and v2 and v1 != v2
    assert state["etag1"] == state["etag2"]

    trace = _trace_summary(transport.records)
    assert trace["keyDeleteCount"] == 0
    assert trace["versionDeleteCount"] == 1
    assert trace["versionGetCount"] == 1

    latest = control.get(key)
    by_v2 = control.get(key, version_id=v2)
    by_v1 = control.get(key, version_id=v1)
    assert latest.status == 200 and latest.body == body[:7] and latest.headers.get("x-amz-version-id") == v2
    assert by_v2.status == 200 and by_v2.body == body[:7]
    assert by_v1.status == 404

    history = mc_list_versions(VERSIONED_BUCKET, key)
    counts = _count_history(history)
    assert counts == {"totalEntries": 1, "versionCount": 1, "deleteMarkerCount": 0}, history
    assert history[0]["versionId"] == v2 and history[0]["isDeleteMarker"] is False

    return {
        "scenario": "V2b_later_writer_same_bytes_etag_between_version_get_and_delete",
        "passed": True,
        "error": err,
        "v1": v1,
        "v2": v2,
        "etag1": state["etag1"],
        "etag2": state["etag2"],
        "identicalBytesAndEtag": True,
        "midHistoryCounts": _count_history(state["midHistory"]),
        "midHistory": state["midHistory"],
        "afterHistoryCounts": counts,
        "afterHistory": history,
        "latestVersionId": latest.headers.get("x-amz-version-id"),
        "getV1Status": by_v1.status,
        "getV2Status": by_v2.status,
        "trace": trace,
    }


def run_v2c_later_writer_via_delete_marker_and_if_none_match_toctou(control: S3Client) -> dict:
    """V2c: Between GET?versionId=v1 and DELETE?versionId=v1, actor deletes key (delete marker) and PUTs intact v2 with If-None-Match:*."""
    body = b"saintvision-v2c-full-payload-0123456789abcdef"
    digest = hashlib.sha256(body).hexdigest()
    state: dict[str, object] = {}

    def corrupt_put(_method, _url, _headers, _body):
        resp = control.put(key, body[:7], digest)
        state["v1"] = resp.headers.get("x-amz-version-id")
        return resp

    def inject_after_version_get(ver_q: str, resp: HttpResponse):
        assert ver_q == state["v1"] and resp.status == 200
        dm = control.delete(key)
        assert dm.status in {200, 204}, dm.status
        state["deleteMarkerId"] = dm.headers.get("x-amz-version-id")
        put2 = control.put(key, body, digest)
        assert put2.status == 200, put2.status
        state["v2"] = put2.headers.get("x-amz-version-id")
        state["midHistory"] = mc_list_versions(VERSIONED_BUCKET, key)

    transport = RecordingTransport(on_put=corrupt_put, on_after_version_get=inject_after_version_get)
    store = S3Objects("s3-minio-v2c", "verify/v2c", S3Client(_make_config(VERSIONED_BUCKET), transport))
    locator = _new_locator(store)
    key = locator

    err = _expect_domain_error(lambda: store.put(locator, body, digest), "VERIFY-0010", 422)
    v1 = state["v1"]
    v2 = state["v2"]
    dm_id = state["deleteMarkerId"]
    assert v1 and v2 and dm_id and len({v1, v2, dm_id}) == 3

    trace = _trace_summary(transport.records)
    assert trace["keyDeleteCount"] == 0
    assert trace["versionDeleteCount"] == 1

    # v1 removed; delete marker created by other actor and v2 remain intact; verified S3Objects.get returns exact body.
    assert control.get(key, version_id=v1).status == 404
    verified_store = S3Objects("s3-minio-v2c", "verify/v2c", control)
    assert verified_store.get(locator, digest, len(body)) == body

    history = mc_list_versions(VERSIONED_BUCKET, key)
    counts = _count_history(history)
    version_ids = [e["versionId"] for e in history if not e["isDeleteMarker"]]
    marker_ids = [e["versionId"] for e in history if e["isDeleteMarker"]]
    assert version_ids == [v2], history
    assert marker_ids == [dm_id], history
    assert v1 not in [e["versionId"] for e in history]

    return {
        "scenario": "V2c_later_writer_delete_marker_and_if_none_match_toctou",
        "passed": True,
        "error": err,
        "v1": v1,
        "deleteMarkerId": dm_id,
        "v2": v2,
        "midHistoryCounts": _count_history(state["midHistory"]),
        "afterHistoryCounts": counts,
        "afterHistory": history,
        "verifiedReadBackMatched": True,
        "trace": trace,
    }


def run_v3_intact_own_version_behind_damaged_read(control: S3Client) -> dict:
    """V3: Real PUT writes intact v_intact; key-level GET damaged in transit; GET?versionId sees intact and abstains."""
    body = b"saintvision-v3-intact-payload-0123456789abcdef"
    digest = hashlib.sha256(body).hexdigest()

    def damage_first_key_get(call_num: int, resp: HttpResponse) -> HttpResponse:
        if call_num == 1:
            return HttpResponse(resp.status, dict(resp.headers), body[:7])
        return resp

    transport = RecordingTransport(on_after_key_get=damage_first_key_get)
    store = S3Objects("s3-minio-v3", "verify/v3", S3Client(_make_config(VERSIONED_BUCKET), transport))
    locator = _new_locator(store)
    key = locator

    err = _expect_domain_error(lambda: store.put(locator, body, digest), "VERIFY-0010", 422)
    put_records = [r for r in transport.records if r.method == "PUT"]
    v_intact = put_records[0].response_version_id
    assert v_intact and v_intact != "null"

    trace = _trace_summary(transport.records)
    assert trace["keyDeleteCount"] == 0
    assert trace["versionDeleteCount"] == 0
    assert trace["versionGetCount"] == 1

    verified_store = S3Objects("s3-minio-v3", "verify/v3", control)
    assert verified_store.get(locator, digest, len(body)) == body

    history = mc_list_versions(VERSIONED_BUCKET, key)
    counts = _count_history(history)
    assert counts == {"totalEntries": 1, "versionCount": 1, "deleteMarkerCount": 0}, history
    assert history[0]["versionId"] == v_intact and history[0]["isDeleteMarker"] is False
    latest_v3 = control.get(key)
    assert latest_v3.status == 200 and latest_v3.headers.get("x-amz-version-id") == v_intact

    return {
        "scenario": "V3_intact_own_version_behind_damaged_read_preserved",
        "passed": True,
        "error": err,
        "vIntact": v_intact,
        "verifiedReadBackMatched": True,
        "counts": counts,
        "history": history,
        "trace": trace,
    }


def run_v4_versioned_unpublished_conflict(control: S3Client) -> dict:
    """V4: Pre-existing v_existing; conflicting PUT returns 412 -> STORE-0005/409, zero deletes, v_existing intact."""
    existing_body = b"saintvision-v4-existing-object-0123456789abcdef"
    existing_digest = hashlib.sha256(existing_body).hexdigest()
    new_body = b"saintvision-v4-conflicting-payload-fedcba987654"
    new_digest = hashlib.sha256(new_body).hexdigest()

    transport = RecordingTransport()
    store = S3Objects("s3-minio-v4", "verify/v4", S3Client(_make_config(VERSIONED_BUCKET), transport))
    locator = _new_locator(store)
    key = locator

    seed = control.put(key, existing_body, existing_digest)
    assert seed.status == 200
    v_existing = seed.headers.get("x-amz-version-id")
    assert v_existing and v_existing != "null"

    err = _expect_domain_error(lambda: store.put(locator, new_body, new_digest), "STORE-0005", 409)
    trace = _trace_summary(transport.records)
    assert trace["keyDeleteCount"] == 0
    assert trace["versionDeleteCount"] == 0
    assert trace["versionGetCount"] == 0

    verified_store = S3Objects("s3-minio-v4", "verify/v4", control)
    assert verified_store.get(locator, existing_digest, len(existing_body)) == existing_body

    history = mc_list_versions(VERSIONED_BUCKET, key)
    counts = _count_history(history)
    assert counts == {"totalEntries": 1, "versionCount": 1, "deleteMarkerCount": 0}, history
    assert history[0]["versionId"] == v_existing

    return {
        "scenario": "V4_versioned_unpublished_conflict_preserves_existing",
        "passed": True,
        "error": err,
        "vExisting": v_existing,
        "existingReadBackMatched": True,
        "counts": counts,
        "history": history,
        "trace": trace,
    }


def run_u1_unversioned_corrupt_put_abstains_and_leaves_residue(control: S3Client) -> dict:
    """U1: Unversioned bucket corrupt PUT (200, no versionId) -> VERIFY-0010, abstains, residue remains, retry -> STORE-0005."""
    body = b"saintvision-u1-full-payload-0123456789abcdef"
    digest = hashlib.sha256(body).hexdigest()
    captured: dict[str, object] = {}

    def corrupt_put(_method, _url, _headers, _body):
        resp = control.put(key, body[:7], digest)
        captured["versionIdHeader"] = resp.headers.get("x-amz-version-id")
        return resp

    transport = RecordingTransport(on_put=corrupt_put)
    store = S3Objects("s3-minio-u1", "verify/u1", S3Client(_make_config(UNVERSIONED_BUCKET), transport))
    locator = _new_locator(store)
    key = locator

    err = _expect_domain_error(lambda: store.put(locator, body, digest), "VERIFY-0010", 422)
    assert captured["versionIdHeader"] in {None, "null"}, captured["versionIdHeader"]

    trace = _trace_summary(transport.records)
    assert trace["keyDeleteCount"] == 0
    assert trace["versionDeleteCount"] == 0
    assert trace["versionGetCount"] == 0

    head_resp = control.head(key)
    get_resp = control.get(key)
    assert head_resp.status == 200
    assert get_resp.status == 200 and get_resp.body == body[:7]

    history = mc_list_versions(UNVERSIONED_BUCKET, key)
    counts = _count_history(history)
    assert counts == {"totalEntries": 1, "versionCount": 1, "deleteMarkerCount": 0}, history
    assert history[0]["size"] == 7

    # Retry hits 412 -> STORE-0005/409 and leaves residue intact without deleting.
    retry_transport = RecordingTransport()
    retry_store = S3Objects("s3-minio-u1", "verify/u1", S3Client(_make_config(UNVERSIONED_BUCKET), retry_transport))
    retry_err = _expect_domain_error(lambda: retry_store.put(locator, body, digest), "STORE-0005", 409)
    retry_trace = _trace_summary(retry_transport.records)
    assert retry_trace["keyDeleteCount"] == 0 and retry_trace["versionDeleteCount"] == 0
    assert control.get(key).body == body[:7]

    return {
        "scenario": "U1_unversioned_corrupt_put_abstains_and_leaves_honest_residue",
        "passed": True,
        "error": err,
        "putResponseVersionId": captured["versionIdHeader"],
        "residueHeadStatus": head_resp.status,
        "residueLength": len(get_resp.body),
        "residueMatchesTruncated": get_resp.body == body[:7],
        "counts": counts,
        "history": history,
        "retryError": retry_err,
        "trace": trace,
        "retryTrace": retry_trace,
    }


def teardown_bucket(bucket: str, control: S3Client) -> dict:
    before = mc_list_versions(bucket)
    deleted_versions = 0
    deleted_markers = 0
    deleted_unversioned = 0
    for entry in before:
        key = entry["key"]
        vid = entry["versionId"]
        if vid and vid != "null":
            resp = control.delete(key, version_id=vid)
            assert resp.status in {200, 204}, (bucket, key, vid, resp.status)
            if entry["isDeleteMarker"]:
                deleted_markers += 1
            else:
                deleted_versions += 1
        else:
            resp = control.delete(key)
            assert resp.status in {200, 204}, (bucket, key, resp.status)
            deleted_unversioned += 1

    after = mc_list_versions(bucket)
    after_counts = _count_history(after)
    assert after_counts == {"totalEntries": 0, "versionCount": 0, "deleteMarkerCount": 0}, (bucket, after)

    rc, out, err = _run_mc("rb", f"s11/{bucket}")
    assert rc == 0, f"mc rb failed for {bucket} ({rc}): {err}"

    return {
        "bucket": bucket,
        "beforeCounts": _count_history(before),
        "deletedVersions": deleted_versions,
        "deletedDeleteMarkers": deleted_markers,
        "deletedUnversioned": deleted_unversioned,
        "afterCounts": after_counts,
        "bucketRemoved": True,
    }


def main() -> int:
    started_at = datetime.now(timezone.utc).isoformat()

    # 1. Verify target blobs are byte-exact to 6ad7cf23.
    observed_blobs = {}
    for rel_path, expected in EXPECTED_BLOBS.items():
        actual = _git_blob_sha(rel_path)
        observed_blobs[rel_path] = actual
        assert actual == expected, f"blob mismatch for {rel_path}: expected {expected}, got {actual}"

    # 2. Verify fresh MinIO bucket versioning states.
    ver_info = mc_version_info(VERSIONED_BUCKET)
    unver_info = mc_version_info(UNVERSIONED_BUCKET)
    assert str(ver_info["versioningStatus"]).lower() == "enabled", ver_info
    assert str(unver_info["versioningStatus"]).lower() != "enabled", unver_info

    # Assert both buckets start completely empty.
    assert mc_list_versions(VERSIONED_BUCKET) == []
    assert mc_list_versions(UNVERSIONED_BUCKET) == []

    ver_control = S3Client(_make_config(VERSIONED_BUCKET))
    unver_control = S3Client(_make_config(UNVERSIONED_BUCKET))

    scenarios = [
        run_v1_corrupt_removed_and_retry_succeeds(ver_control),
        run_v2a_later_writer_after_delete_same_bytes_etag(ver_control),
        run_v2b_later_writer_same_bytes_etag_toctou(ver_control),
        run_v2c_later_writer_via_delete_marker_and_if_none_match_toctou(ver_control),
        run_v3_intact_own_version_behind_damaged_read(ver_control),
        run_v4_versioned_unpublished_conflict(ver_control),
        run_u1_unversioned_corrupt_put_abstains_and_leaves_residue(unver_control),
    ]

    # 3. Clean teardown of both buckets & final audit.
    teardown = {
        "versionedBucket": teardown_bucket(VERSIONED_BUCKET, ver_control),
        "unversionedBucket": teardown_bucket(UNVERSIONED_BUCKET, unver_control),
    }
    rc, out, err = _run_mc("ls", "--json", "s11")
    assert rc == 0, f"mc ls s11 failed ({rc}): {err}"
    remaining_buckets = [item for item in _parse_ndjson(out) if item.get("key")]
    assert remaining_buckets == [], remaining_buckets
    teardown["remainingBuckets"] = remaining_buckets

    report = {
        "schemaVersion": "1.0.0",
        "kind": "s11-verify-6ad7cf23-versioned-and-unversioned-minio",
        "referenceOnly": True,
        "deploymentPolicyChanged": False,
        "scoringChanged": False,
        "targetRevision": "6ad7cf2378535b2dc3a5f0395a34815e5ce4eff1",
        "sourceRunId": os.environ.get("INV_S11_SOURCE_RUN_ID"),
        "minioImageDigest": os.environ.get("INV_S11_MINIO_IMAGE_DIGEST"),
        "verifiedBlobs": observed_blobs,
        "buckets": {
            "versioned": ver_info,
            "unversioned": unver_info,
        },
        "startedAt": started_at,
        "finishedAt": datetime.now(timezone.utc).isoformat(),
        "scenarioCount": len(scenarios),
        "passedCount": sum(1 for s in scenarios if s["passed"]),
        "allPassed": all(s["passed"] for s in scenarios),
        "scenarios": scenarios,
        "teardown": teardown,
    }

    OUTPUT_PATH.parent.mkdir(parents=True, exist_ok=True)
    OUTPUT_PATH.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    print(json.dumps({
        "allPassed": report["allPassed"],
        "scenarioCount": report["scenarioCount"],
        "passedCount": report["passedCount"],
        "teardown": report["teardown"],
    }, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
