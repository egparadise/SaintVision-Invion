"""Execute the frozen S11-ST hosted MinIO/PostgreSQL reference matrix.

The caller owns a disposable migrated database and bucket.  Product findings
are evidence, not runner failures: every scenario and cleanup is attempted and
the raw report records ``MEASURED_FAIL`` inputs without leaking credentials,
provider error bodies, object locators, or Docker resource names.
"""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
import hashlib
import hmac
import json
import os
from pathlib import Path
import platform
import re
import subprocess
import sys
import threading
import time
from typing import Any, Callable
from urllib.parse import quote, unquote, urlsplit
from uuid import uuid4
import xml.etree.ElementTree as ET

import psycopg


ROOT = Path(__file__).resolve().parents[1]
CONTROL_PLANE = ROOT / "services" / "control-plane" / "src"
sys.path.insert(0, str(CONTROL_PLANE))
sys.path.insert(0, str(ROOT / "tools"))

from inv.errors import DomainError  # noqa: E402
from inv.s3_client import HttpResponse, S3Client, S3Config, UrlLibTransport  # noqa: E402
from inv.s3_object_store import S3Objects  # noqa: E402
import pitr_readiness  # noqa: E402
import recovery_drill  # noqa: E402
from run_s11_storage_failure_pg_free import UNIVERSE_CASES, UNIVERSE_SHA256  # noqa: E402


SCHEMA_VERSION = "1.1.0"
RUN_PURPOSE = "s11-storage-failure-hosted-reference"
EXECUTION_LAYER = "hosted-minio-postgresql"
PRODUCER_PATH = "tools/run_s11_storage_failure_hosted.py"
RECOVERY_PROBE_PATH = "tools/recovery_drill.py"
HARNESS_PATH = "tests/integration/test_s11_storage_failure_hosted.py"
HOSTED_SHA256 = "0509d94a6648106868ef1ec602af2bed5bbd02b17cec3a4c5ffbf6178ef24a33"
HOSTED_CASES = (
    "BAK-01/postgresql/archive-command-false",
    "BAK-03/postgresql/archive-command-true-empty",
    "CAP-01/postgresql/concurrent-8",
    "CAP-01/postgresql/single",
    "CAP-02/s3/http-507-new-key",
    "OBJ-01/s3/body-byte",
    "OBJ-02/s3/size-metadata",
    "OBJ-03/s3/metadata-digest",
    "OBJ-04/s3/ambiguous-put-different-byte",
    "OBJ-04/s3/success-partial",
)

EXPECTED: dict[str, dict[str, Any]] = {
    "BAK-01/postgresql/archive-command-false": {
        "kind": "failureClass",
        "failureClass": "WAL_ARCHIVE_FAILED",
        "retryable": True,
    },
    "BAK-03/postgresql/archive-command-true-empty": {
        "kind": "failureClass",
        "failureClass": "WAL_ARCHIVE_EMPTY",
        "retryable": False,
    },
    "CAP-01/postgresql/concurrent-8": {
        "kind": "problem",
        "code": "RES-0001",
        "status": 409,
        "retryable": False,
    },
    "CAP-01/postgresql/single": {
        "kind": "problem",
        "code": "RES-0001",
        "status": 409,
        "retryable": False,
    },
    "CAP-02/s3/http-507-new-key": {
        "kind": "problem",
        "code": "STORE-0001",
        "status": 503,
        "retryable": True,
    },
    "OBJ-01/s3/body-byte": {
        "kind": "problem",
        "code": "VERIFY-0010",
        "status": 422,
        "retryable": False,
    },
    "OBJ-02/s3/size-metadata": {
        "kind": "problem",
        "code": "VERIFY-0010",
        "status": 422,
        "retryable": False,
    },
    "OBJ-03/s3/metadata-digest": {
        "kind": "problem",
        "code": "VERIFY-0010",
        "status": 422,
        "retryable": False,
    },
    "OBJ-04/s3/ambiguous-put-different-byte": {
        "kind": "problem",
        "code": "STORE-0005",
        "status": 409,
        "retryable": False,
    },
    "OBJ-04/s3/success-partial": {
        "kind": "problem",
        "code": "VERIFY-0010",
        "status": 422,
        "retryable": False,
    },
}

EXPECTED_INVARIANTS: dict[str, dict[str, Any]] = {
    **{
        identity: {
            "dbRowDelta": None,
            "readyTransitionCount": None,
            "quotaOvershootBytes": 0,
            "committedObjectLossCount": 0,
            "partialResidueCount": 0,
            "tempResidueCount": 0,
            "cleanupResidueCount": 0,
            "providerPutCount": None,
            "concurrencyBarrierCount": None,
            "archivedCountDelta": None,
            "failedCountDelta": None,
            "archiveNetworkInternal": None,
            "sourceExitClass": None,
            "verifierExitClass": None,
            "archiveByteCount": None,
            "pitrVerified": None,
        }
        for identity in HOSTED_CASES[5:]
    },
    "CAP-01/postgresql/concurrent-8": {
        "dbRowDelta": 0,
        "readyTransitionCount": 0,
        "quotaOvershootBytes": 0,
        "committedObjectLossCount": 0,
        "partialResidueCount": 0,
        "tempResidueCount": 0,
        "cleanupResidueCount": 0,
        "providerPutCount": 0,
        "concurrencyBarrierCount": 8,
        "archivedCountDelta": None,
        "failedCountDelta": None,
        "archiveNetworkInternal": None,
        "sourceExitClass": None,
        "verifierExitClass": None,
        "archiveByteCount": None,
        "pitrVerified": None,
    },
    "CAP-01/postgresql/single": {
        "dbRowDelta": 0,
        "readyTransitionCount": 0,
        "quotaOvershootBytes": 0,
        "committedObjectLossCount": 0,
        "partialResidueCount": 0,
        "tempResidueCount": 0,
        "cleanupResidueCount": 0,
        "providerPutCount": 0,
        "concurrencyBarrierCount": 1,
        "archivedCountDelta": None,
        "failedCountDelta": None,
        "archiveNetworkInternal": None,
        "sourceExitClass": None,
        "verifierExitClass": None,
        "archiveByteCount": None,
        "pitrVerified": None,
    },
    "CAP-02/s3/http-507-new-key": {
        "dbRowDelta": 0,
        "readyTransitionCount": 0,
        "quotaOvershootBytes": 0,
        "committedObjectLossCount": 0,
        "partialResidueCount": 0,
        "tempResidueCount": 0,
        "cleanupResidueCount": 0,
        "providerPutCount": 1,
        "concurrencyBarrierCount": None,
        "archivedCountDelta": None,
        "failedCountDelta": None,
        "archiveNetworkInternal": None,
        "sourceExitClass": None,
        "verifierExitClass": None,
        "archiveByteCount": None,
        "pitrVerified": None,
    },
    "BAK-01/postgresql/archive-command-false": {
        "dbRowDelta": None,
        "readyTransitionCount": None,
        "quotaOvershootBytes": None,
        "committedObjectLossCount": None,
        "partialResidueCount": None,
        "tempResidueCount": None,
        "cleanupResidueCount": 0,
        "providerPutCount": None,
        "concurrencyBarrierCount": None,
        "archivedCountDelta": None,
        "failedCountDelta": None,
        "archiveNetworkInternal": True,
        "sourceExitClass": "nonzero-observed",
        "verifierExitClass": "zero-observed",
        "archiveByteCount": 0,
        "pitrVerified": None,
    },
    "BAK-03/postgresql/archive-command-true-empty": {
        "dbRowDelta": None,
        "readyTransitionCount": None,
        "quotaOvershootBytes": None,
        "committedObjectLossCount": None,
        "partialResidueCount": None,
        "tempResidueCount": None,
        "cleanupResidueCount": 0,
        "providerPutCount": None,
        "concurrencyBarrierCount": None,
        "archivedCountDelta": None,
        "failedCountDelta": None,
        "archiveNetworkInternal": True,
        "sourceExitClass": "zero-observed",
        "verifierExitClass": "nonzero-observed",
        "archiveByteCount": 0,
        "pitrVerified": None,
    },
}

# Metrics whose values are genuinely measured but do not have one fixed
# expected value.  Every other metric whose expected invariant is ``None`` is
# out of scope for that case and must remain unobserved rather than accepting a
# fabricated zero into an aggregate denominator.
DYNAMIC_OBSERVED_METRICS: dict[str, frozenset[str]] = {
    **{
        identity: frozenset({"providerPutCount"})
        for identity in HOSTED_CASES[5:]
    },
    "BAK-01/postgresql/archive-command-false": frozenset(
        {"archivedCountDelta", "failedCountDelta"}
    ),
    "BAK-03/postgresql/archive-command-true-empty": frozenset(
        {"archivedCountDelta", "failedCountDelta"}
    ),
}

# A residue count that could not be completed keeps its metric ``None``
# (unobserved) while the residue confirmed present so far is reported beside it.
# The bound proves ``count >= bound``, so a bound above the expected value is a
# finding even though the exact count stays unknown.
RESIDUE_LOWER_BOUNDS: dict[str, str] = {"cleanupResidueCount": "cleanupResidueLowerBound"}


def residue_lower_bound(case: dict[str, Any], metric: str) -> int | None:
    """Return the confirmed lower bound for ``metric``; an older receipt without one uses the count."""

    bound_name = RESIDUE_LOWER_BOUNDS[metric]
    return case[bound_name] if bound_name in case else case[metric]


def invariants_match(case: dict[str, Any], invariants: dict[str, Any]) -> bool:
    """Compare observed invariants; a lower bound above the expectation is a mismatch."""

    for name, expected in invariants.items():
        if expected is None:
            continue
        value = case[name]
        if value is not None:
            if value != expected:
                return False
        elif name in RESIDUE_LOWER_BOUNDS:
            bound = residue_lower_bound(case, name)
            if bound is not None and bound > expected:
                return False
    return True


_S3_ENV = (
    "INV_OBJECT_STORE_ENDPOINT",
    "INV_OBJECT_STORE_BUCKET",
    "INV_OBJECT_STORE_ACCESS_KEY_ID",
    "INV_OBJECT_STORE_SECRET_ACCESS_KEY",
    "INV_OBJECT_STORE_REGION",
)
_MINIO_CONTAINER_NAME = "saintvision-s11-storage-minio"
_MINIO_CONTAINER_LABEL = "ai.saintvision.s11-storage-minio"
_RUN_OWNER_RE = re.compile(r"^[0-9]+(?:-[0-9]+)?$")
_BUCKET_SEGMENT_RE = re.compile(r"^[a-z0-9][a-z0-9.-]{1,61}[a-z0-9]$")
_LOOPBACK_HOSTS = frozenset({"127.0.0.1", "localhost", "::1"})
_READONLY_MC_SUBCOMMANDS = frozenset({"stat", "ls"})
_MAX_ENUMERATED_ENTRIES = 1000
_MAX_MULTIPART_PAGES = 50


def _surface(exc: BaseException | None) -> dict[str, Any]:
    if exc is None:
        return {"kind": "success"}
    if isinstance(exc, DomainError):
        return {
            "kind": "problem",
            "code": exc.code,
            "status": exc.status,
            "retryable": exc.retryable,
        }
    return {"kind": "unexpected", "class": type(exc).__name__}


def _receipt(identity: str, actual: dict[str, Any], *, attempted_count: int = 1, **values: Any) -> dict[str, Any]:
    receipt = {
        "caseIdentity": identity,
        "executionLayer": EXECUTION_LAYER,
        "provider": "postgresql" if "/postgresql/" in identity else "s3",
        "injectionObserved": True,
        "attemptedCount": attempted_count,
        "expectedFindingCount": 0,
        "observedFindingCount": 0,
        "expectedSurface": EXPECTED[identity],
        "actualSurface": actual,
        "matched": False,
        "dbRowDelta": None,
        "readyTransitionCount": None,
        "quotaOvershootBytes": None,
        "committedObjectLossCount": None,
        "partialResidueCount": None,
        "tempResidueCount": None,
        "cleanupResidueCount": None,
        "cleanupResidueLowerBound": None,
        "providerPutCount": None,
        "concurrencyBarrierCount": None,
        "archivedCountDelta": None,
        "failedCountDelta": None,
        "archiveNetworkInternal": None,
        "sourceExitClass": None,
        "verifierExitClass": None,
        "archiveByteCount": None,
        "pitrVerified": None,
        "settingsSha256": None,
        "redacted": True,
    }
    receipt.update(values)
    for metric, bound_name in RESIDUE_LOWER_BOUNDS.items():
        if receipt[metric] is not None:
            if values.get(bound_name) not in {None, receipt[metric]}:
                raise ValueError(f"{bound_name} must equal a complete {metric}")
            receipt[bound_name] = receipt[metric]
    invariant_match = invariants_match(receipt, EXPECTED_INVARIANTS[identity])
    receipt["matched"] = (
        actual == EXPECTED[identity]
        and invariant_match
        and receipt["injectionObserved"] is True
    )
    receipt["observedFindingCount"] = 0 if receipt["matched"] else 1
    return receipt


def _s3_config() -> S3Config:
    missing = [name for name in _S3_ENV if not os.environ.get(name)]
    if missing:
        raise RuntimeError("hosted S3 configuration is incomplete")
    return S3Config(
        endpoint=os.environ["INV_OBJECT_STORE_ENDPOINT"].rstrip("/"),
        bucket=os.environ["INV_OBJECT_STORE_BUCKET"],
        access_key=os.environ["INV_OBJECT_STORE_ACCESS_KEY_ID"],
        secret_key=os.environ["INV_OBJECT_STORE_SECRET_ACCESS_KEY"],
        region=os.environ["INV_OBJECT_STORE_REGION"],
    )


class _FaultTransport:
    """Inject one PUT outcome while forwarding every read to real MinIO."""

    def __init__(self, control: S3Client, key: str, mode: str, alternate: bytes):
        self.control = control
        self.key = key
        self.mode = mode
        self.alternate = alternate
        self.delegate = UrlLibTransport()
        self.observed = False

    def request(self, method, url, headers, body):
        if method != "PUT":
            return self.delegate.request(method, url, headers, body)
        self.observed = True
        if self.mode == "http-507":
            return HttpResponse(507, {}, b"")
        digest = hashlib.sha256(self.alternate).hexdigest()
        response = self.control.put(self.key, self.alternate, digest)
        if response.status not in {200, 201, 204}:
            raise RuntimeError("fault setup could not publish the alternate object")
        if self.mode == "timeout-after-different-byte":
            raise TimeoutError("injected ambiguous PUT")
        # success-partial: the provider acknowledges the product's request for
        # the generation it stored, so its response headers (ETag and, in a
        # versioned bucket, x-amz-version-id) belong to that acknowledgement.
        return HttpResponse(200, response.headers, b"")


class _CountingTransport:
    """Count provider PUT attempts while delegating the real S3 exchange."""

    def __init__(self):
        self.delegate = UrlLibTransport()
        self.put_count = 0

    def request(self, method, url, headers, body):
        if method == "PUT":
            self.put_count += 1
        return self.delegate.request(method, url, headers, body)


def _delete_control(client: S3Client, key: str) -> int:
    response = client.delete(key)
    if response.status not in {200, 202, 204, 404}:
        return 1
    return 0 if client.head(key).status == 404 else 1


def obj04_residue(
    identity: str,
    *,
    body: bytes,
    alternate: bytes,
    part_status: int,
    part_body: bytes,
    canonical_status: int,
) -> tuple[int | None, int | None]:
    """Return ``(partialResidueCount, providerLossCount)`` for an OBJ-04 S3 row.

    The criterion (S11-ST design 2.1) is: the previous object is unchanged
    byte for byte, no new canonical partial, no metadata commit.  The fixture
    publishes ``alternate`` itself, so who owns the surviving part bytes
    differs by case:

    * ``ambiguous-put-different-byte``: ``alternate`` stands for an immutable
      object already at the key when the product's PUT timed out.  The product
      must leave it untouched, so its survival is required preservation, not
      residue; losing or altering it is a provider-object loss.
    * ``success-partial``: ``alternate`` is the truncated result of the
      product's own acknowledged PUT, so any surviving bytes other than the
      full body are the product's partial residue.

    The canonical key of an upload that never finalized must not exist.  An
    unexpected provider status is unobserved (``None``), never a zero.
    """

    if part_status not in {200, 404} or canonical_status not in {200, 404}:
        return None, None
    canonical_partial = int(canonical_status == 200)
    present = part_status == 200
    if identity == "OBJ-04/s3/ambiguous-put-different-byte":
        preserved = present and part_body == alternate
        foreign_partial = int(present and part_body not in {alternate, body})
        return canonical_partial + foreign_partial, int(not preserved)
    if identity == "OBJ-04/s3/success-partial":
        return canonical_partial + int(present and part_body != body), 0
    raise ValueError(f"not an OBJ-04 S3 case: {identity}")


def _mc_host_env(config: S3Config) -> str | None:
    """Build a loopback-only ``MC_HOST_s11`` value for the owned MinIO fixture."""

    parsed = urlsplit(config.endpoint)
    if (
        parsed.scheme not in {"http", "https"}
        or parsed.hostname not in _LOOPBACK_HOSTS
        or parsed.path not in {"", "/"}
        or parsed.query
        or parsed.fragment
        or not config.access_key
        or not config.secret_key
        or not _BUCKET_SEGMENT_RE.fullmatch(config.bucket)
    ):
        return None
    port = parsed.port or (443 if parsed.scheme == "https" else 80)
    user = quote(config.access_key, safe="")
    secret = quote(config.secret_key, safe="")
    return f"{parsed.scheme}://{user}:{secret}@127.0.0.1:{port}"


def _verify_owned_minio_container(
    container: str,
    owner: str,
    *,
    docker_runner: Callable[..., subprocess.CompletedProcess[bytes]] | None = None,
) -> bool:
    """Confirm the disposable MinIO container is running and owned by this run."""

    if not container or not _RUN_OWNER_RE.fullmatch(owner):
        return False
    run_docker = docker_runner or _docker
    try:
        inspected = run_docker("inspect", container, timeout=10)
    except (OSError, subprocess.SubprocessError):
        return False
    if inspected.returncode != 0:
        return False
    try:
        documents = json.loads(inspected.stdout.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError):
        return False
    if not isinstance(documents, list) or len(documents) != 1 or not isinstance(documents[0], dict):
        return False
    doc = documents[0]
    state = doc.get("State")
    labels = doc.get("Config", {}).get("Labels") if isinstance(doc.get("Config"), dict) else None
    return (
        isinstance(state, dict)
        and state.get("Running") is True
        and isinstance(labels, dict)
        and labels.get(_MINIO_CONTAINER_LABEL) == owner
    )


def _run_mc_readonly(
    container: str,
    mc_host: str,
    args: tuple[str, ...],
) -> subprocess.CompletedProcess[bytes] | None:
    """Execute one allowlisted read-only ``/usr/bin/mc`` query inside the owned MinIO container.

    Credentials are forwarded via ``docker exec -e MC_HOST_s11`` (without
    embedding the secret in process ``argv``) and never persisted to disk.
    """

    if len(args) < 2 or args[0] != "/usr/bin/mc" or args[1] not in _READONLY_MC_SUBCOMMANDS:
        raise ValueError("fixture observer permits only read-only mc stat/ls queries")
    env = dict(os.environ)
    env["MC_HOST_s11"] = mc_host
    try:
        return subprocess.run(
            ["docker", "exec", "-e", "HOME=/tmp", "-e", "MC_HOST_s11", container, *args],
            capture_output=True,
            timeout=20,
            env=env,
        )
    except (OSError, subprocess.SubprocessError):
        return None


def _parse_mc_ls_json(
    stdout: bytes,
    *,
    bucket: str,
    run_prefix: str,
    allow_empty: bool,
) -> tuple[set[str], int] | None:
    """Parse ``mc ls --json`` NDJSON strictly; return ``None`` on any incomplete or malformed stream."""

    try:
        text = stdout.decode("utf-8")
    except UnicodeDecodeError:
        return None
    lines = [line for line in text.splitlines() if line.strip()]
    if len(lines) > _MAX_ENUMERATED_ENTRIES:
        return None
    if not lines:
        return (set(), 0) if allow_empty else None
    bucket_prefix = f"/{bucket}/"
    scope_prefix = f"{run_prefix}/"
    keys: set[str] = set()
    file_entries = 0
    for line in lines:
        try:
            entry = json.loads(line)
        except json.JSONDecodeError:
            return None
        if not isinstance(entry, dict) or entry.get("status") != "success":
            return None
        if entry.get("isTruncated") is True or entry.get("truncated") is True:
            return None
        entry_type = entry.get("type")
        if entry_type == "folder":
            continue
        if entry_type != "file":
            return None
        raw_key = entry.get("key")
        if (
            not isinstance(raw_key, str)
            or not raw_key
            or raw_key.startswith("/")
            or raw_key.endswith("/")
            or ".." in raw_key.split("/")
        ):
            return None
        raw_url = entry.get("url")
        if isinstance(raw_url, str) and raw_url:
            url_path = unquote(urlsplit(raw_url).path)
            if not url_path.startswith(bucket_prefix):
                return None
            base_rel = url_path[len(bucket_prefix):]
            if base_rel == "":
                full_key = raw_key
            elif base_rel.endswith("/"):
                full_key = f"{base_rel}{raw_key}"
            elif base_rel.endswith(raw_key):
                full_key = base_rel
            else:
                full_key = f"{base_rel}/{raw_key}"
        else:
            full_key = raw_key if raw_key.startswith(scope_prefix) else f"{scope_prefix}{raw_key}"
        if not full_key.startswith(scope_prefix) or ".." in full_key.split("/"):
            return None
        keys.add(full_key)
        file_entries += 1
    return keys, file_entries


def _sigv4_hmac(key: bytes, value: str) -> bytes:
    return hmac.new(key, value.encode("utf-8"), hashlib.sha256).digest()


def _signed_readonly_bucket_query(
    config: S3Config,
    query_params: dict[str, str],
    *,
    transport: Any = None,
    now: datetime | None = None,
) -> HttpResponse | None:
    """Issue one read-only SigV4 ``GET /{bucket}?<query>`` against loopback MinIO."""

    if _mc_host_env(config) is None:
        return None
    timestamp = now or datetime.now(timezone.utc)
    parsed = urlsplit(config.endpoint)
    host = parsed.netloc
    canonical_uri = "/" + quote(config.bucket, safe="-_.~")
    encoded_pairs = sorted(
        (quote(str(k), safe="-_.~"), quote(str(v), safe="-_.~"))
        for k, v in query_params.items()
    )
    canonical_query = "&".join(f"{k}={v}" for k, v in encoded_pairs)
    url = f"{config.endpoint}{canonical_uri}?{canonical_query}"
    payload_hash = hashlib.sha256(b"").hexdigest()
    amz_date = timestamp.strftime("%Y%m%dT%H%M%SZ")
    date_stamp = amz_date[:8]
    headers = {
        "host": host,
        "x-amz-content-sha256": payload_hash,
        "x-amz-date": amz_date,
    }
    signed_names = ";".join(sorted(headers))
    canonical_headers = "".join(f"{name}:{headers[name].strip()}\n" for name in sorted(headers))
    canonical_request = "\n".join(
        ["GET", canonical_uri, canonical_query, canonical_headers, signed_names, payload_hash]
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
    k_date = _sigv4_hmac(("AWS4" + config.secret_key).encode("utf-8"), date_stamp)
    k_region = _sigv4_hmac(k_date, config.region)
    k_service = _sigv4_hmac(k_region, "s3")
    k_signing = _sigv4_hmac(k_service, "aws4_request")
    signature = hmac.new(k_signing, string_to_sign.encode("utf-8"), hashlib.sha256).hexdigest()
    headers["authorization"] = (
        f"AWS4-HMAC-SHA256 Credential={config.access_key}/{scope}, "
        f"SignedHeaders={signed_names}, Signature={signature}"
    )
    client_transport = transport or UrlLibTransport()
    try:
        return client_transport.request("GET", url, headers, b"")
    except Exception:
        return None


def _xml_local_name(tag: str) -> str:
    return tag.rsplit("}", 1)[-1] if "}" in tag else tag


def _parse_list_multipart_uploads_xml(
    body: bytes,
    *,
    bucket: str,
) -> tuple[list[tuple[str, str]], bool, str, str] | None:
    """Parse one bucket-wide S3 ``ListMultipartUploadsResult`` XML page fail-closed.

    MinIO hashes full object keys under ``.minio.sys/multipart/<sha256>/``, so
    a partial ``prefix`` query misses nested active uploads; we therefore query
    ``GET /{bucket}?uploads=`` with empty prefix and scope strictly to
    ``run_prefix/`` after validating every returned upload entry.
    """

    try:
        root = ET.fromstring(body)
    except ET.ParseError:
        return None
    if _xml_local_name(root.tag) != "ListMultipartUploadsResult":
        return None
    truncated: bool | None = None
    next_key_marker = ""
    next_upload_id_marker = ""
    uploads: list[tuple[str, str]] = []
    for child in root:
        name = _xml_local_name(child.tag)
        text = (child.text or "").strip()
        if name == "Bucket" and text != bucket:
            return None
        elif name == "Prefix" and text != "":
            return None
        elif name == "IsTruncated":
            if text == "true":
                truncated = True
            elif text == "false":
                truncated = False
            else:
                return None
        elif name == "NextKeyMarker":
            next_key_marker = child.text or ""
        elif name == "NextUploadIdMarker":
            next_upload_id_marker = text
        elif name == "Upload":
            key_val = ""
            upload_id_val = ""
            for field in child:
                field_name = _xml_local_name(field.tag)
                if field_name == "Key":
                    key_val = field.text or ""
                elif field_name == "UploadId":
                    upload_id_val = (field.text or "").strip()
            if not key_val or not upload_id_val or ".." in key_val.split("/"):
                return None
            uploads.append((key_val, upload_id_val))
    if truncated is None:
        return None
    return uploads, truncated, next_key_marker, next_upload_id_marker


def observe_s3_multipart_uploads(
    config: S3Config,
    *,
    run_prefix: str,
    transport: Any = None,
) -> int | None:
    """Enumerate all active multipart uploads under ``run_prefix/`` via S3 ``ListMultipartUploads``.

    Queries bucket-wide ``GET /{bucket}?uploads=`` (because MinIO's hashed
    multipart storage misses partial-prefix queries), follows
    ``key-marker`` / ``upload-id-marker`` pagination while ``IsTruncated`` is
    ``true``, scopes the count strictly to keys under ``run_prefix/`` (including
    active uploads with zero uploaded parts), and returns ``None`` on any
    HTTP/transport/XML error, missing pagination marker, marker loop, or
    page/entry cap overflow.
    """

    scope_prefix = f"{run_prefix}/"
    seen_all: set[tuple[str, str]] = set()
    scoped_uploads: set[tuple[str, str]] = set()
    seen_markers: set[tuple[str, str]] = set()
    key_marker = ""
    upload_id_marker = ""
    for _page in range(_MAX_MULTIPART_PAGES):
        params: dict[str, str] = {"uploads": ""}
        if key_marker:
            params["key-marker"] = key_marker
        if upload_id_marker:
            params["upload-id-marker"] = upload_id_marker
        response = _signed_readonly_bucket_query(config, params, transport=transport)
        if response is None or response.status != 200:
            return None
        parsed = _parse_list_multipart_uploads_xml(
            response.body,
            bucket=config.bucket,
        )
        if parsed is None:
            return None
        uploads, is_truncated, next_key, next_upload_id = parsed
        seen_all.update(uploads)
        if len(seen_all) > _MAX_ENUMERATED_ENTRIES:
            return None
        for key_val, upload_id_val in uploads:
            if key_val.startswith(scope_prefix):
                scoped_uploads.add((key_val, upload_id_val))
        if not is_truncated:
            return len(scoped_uploads)
        if not next_key and not next_upload_id:
            return None
        marker_pair = (next_key, next_upload_id)
        if marker_pair in seen_markers:
            return None
        seen_markers.add(marker_pair)
        key_marker, upload_id_marker = marker_pair
    return None


def observe_s3_temp_residue(
    config: S3Config,
    *,
    owner: str,
    run_prefix: str,
    allowed_keys: set[str] | frozenset[str],
    expected_present_keys: set[str] | frozenset[str],
    container: str | None = None,
    docker_runner: Callable[..., subprocess.CompletedProcess[bytes]] | None = None,
    mc_runner: Callable[[str, str, tuple[str, ...]], subprocess.CompletedProcess[bytes] | None] | None = None,
    multipart_transport: Any = None,
) -> int | None:
    """Measure temporary/staging S3 residue in the run's owned disposable MinIO fixture.

    Combines read-only ``/usr/bin/mc`` object inventory inside the owned MinIO
    container with authoritative paginated S3 ``ListMultipartUploads`` scoped
    strictly to ``run_prefix/``.  Counts:

    * objects under ``run_prefix/`` outside ``allowed_keys`` (stray/temp keys
      or leaked objects from earlier cases in the same run), plus
    * active multipart uploads under ``run_prefix/`` (including active uploads
      with zero uploaded parts).

    Returns ``None`` (preserving unobserved/unknown status) on any ownership
    mismatch, non-loopback endpoint, command/HTTP/XML error, non-empty stderr,
    malformed/truncated output, pagination stall/overflow, out-of-scope entry,
    or missing positive anchor key from ``expected_present_keys``.
    """

    scope_prefix = f"{run_prefix}/"
    allowed = frozenset(allowed_keys)
    expected_present = frozenset(expected_present_keys)
    if not expected_present.issubset(allowed) or any(not key.startswith(scope_prefix) for key in allowed):
        return None
    inventory = observe_s3_run_inventory(
        config,
        owner=owner,
        run_prefix=run_prefix,
        expected_present_keys=expected_present,
        container=container,
        docker_runner=docker_runner,
        mc_runner=mc_runner,
        multipart_transport=multipart_transport,
    )
    if inventory is None:
        return None
    observed_keys, incomplete_uploads = inventory
    return len(observed_keys - allowed) + incomplete_uploads


def observe_s3_run_inventory(
    config: S3Config,
    *,
    owner: str,
    run_prefix: str,
    expected_present_keys: set[str] | frozenset[str],
    container: str | None = None,
    docker_runner: Callable[..., subprocess.CompletedProcess[bytes]] | None = None,
    mc_runner: Callable[[str, str, tuple[str, ...]], subprocess.CompletedProcess[bytes] | None] | None = None,
    multipart_transport: Any = None,
) -> tuple[frozenset[str], int] | None:
    """Return ``(object keys, active multipart uploads)`` under ``run_prefix/``.

    This is the read-only inventory behind :func:`observe_s3_temp_residue`,
    exposed so a caller can reconcile individual keys (for example a part a
    HEAD reported missing) instead of only receiving a count.  It returns
    ``None`` under exactly the same conditions as the observer.
    """

    if not _RUN_OWNER_RE.fullmatch(owner) or run_prefix != f"s11-hosted/{owner}":
        return None
    scope_prefix = f"{run_prefix}/"
    expected_present = frozenset(expected_present_keys)
    if any(not key.startswith(scope_prefix) for key in expected_present):
        return None
    mc_host = _mc_host_env(config)
    if mc_host is None:
        return None
    target_container = container or os.environ.get("INV_S11_MINIO_CONTAINER") or _MINIO_CONTAINER_NAME
    if not _verify_owned_minio_container(target_container, owner, docker_runner=docker_runner):
        return None
    run_mc = mc_runner or _run_mc_readonly

    # 1. Confirm bucket reachability and authorization through the same alias.
    stat_result = run_mc(target_container, mc_host, ("/usr/bin/mc", "stat", "--json", f"s11/{config.bucket}"))
    if stat_result is None or stat_result.returncode != 0 or stat_result.stderr.strip():
        return None
    try:
        stat_lines = [line for line in stat_result.stdout.decode("utf-8").splitlines() if line.strip()]
        if not stat_lines:
            return None
        for line in stat_lines:
            doc = json.loads(line)
            if not isinstance(doc, dict) or doc.get("status") != "success":
                return None
    except (UnicodeDecodeError, json.JSONDecodeError):
        return None

    target_prefix = f"s11/{config.bucket}/{scope_prefix}"

    # 2. Enumerate all objects under the run-scoped prefix and verify positive anchors.
    objects_result = run_mc(
        target_container,
        mc_host,
        ("/usr/bin/mc", "ls", "--recursive", "--json", target_prefix),
    )
    if objects_result is None or objects_result.returncode != 0 or objects_result.stderr.strip():
        return None
    parsed_objects = _parse_mc_ls_json(
        objects_result.stdout,
        bucket=config.bucket,
        run_prefix=run_prefix,
        allow_empty=not expected_present,
    )
    if parsed_objects is None:
        return None
    observed_keys, _ = parsed_objects
    if not expected_present.issubset(observed_keys):
        return None

    # 3. Authoritatively enumerate active multipart uploads under the run-scoped
    #    prefix (including active uploads with zero uploaded parts).
    incomplete_uploads = observe_s3_multipart_uploads(
        config,
        run_prefix=run_prefix,
        transport=multipart_transport,
    )
    if incomplete_uploads is None:
        return None

    return frozenset(observed_keys), incomplete_uploads


def _s3_corruption_case(identity: str, env, *, owner: str) -> dict[str, Any]:
    from inv.snapshots import SnapshotStore

    config = _s3_config()
    control = S3Client(config)
    run_prefix = f"s11-hosted/{owner}"
    prefix = f"{run_prefix}/{uuid4().hex}"
    counting = _CountingTransport()
    provider = S3Objects("s3-compatible-v1", prefix, S3Client(config, transport=counting))
    store = SnapshotStore(env.db, provider)
    object_id = str(uuid4())
    locator = provider.locator(env.tenant, env.project, "objects", object_id)
    part_locator = store._part_locator(env.tenant, env.project, object_id, 0)
    body = b"saintvision-s11-hosted-object"
    digest = hashlib.sha256(body).hexdigest()
    actual: dict[str, Any]
    injected = False
    ready_before = 0
    ready_after = 0
    partial_residue: int | None = None
    temp_residue: int | None = None
    provider_loss: int | None = 0
    with psycopg.connect(env.owner) as db_owner:
        _set_budget(db_owner, env.tenant, env.project, 1024 * 1024)
    before = _count_storage_rows(env)
    try:
        store.begin(env.tenant, env.project, object_id, digest, len(body))
        if identity.endswith(("body-byte", "size-metadata", "metadata-digest")):
            store.put_part(env.tenant, env.project, object_id, 0, body)
            store.finalize(env.tenant, env.project, object_id)
            ready_before = 1
        if identity.endswith("body-byte"):
            changed = bytes([body[0] ^ 1]) + body[1:]
            control.delete(locator)
            response = control.put(locator, changed, digest)
            injected = response.status in {200, 201, 204}
            call = lambda: store.finalize(env.tenant, env.project, object_id)
        elif identity.endswith("size-metadata"):
            # Change the provider object's actual length while retaining the
            # manifest's expected size.  Mutating storage_objects directly is
            # not a valid fault: its CHECK constraint correctly rejects that
            # harness shortcut before the product verifier can run.
            control.delete(locator)
            changed = body + b"!"
            response = control.put(locator, changed, hashlib.sha256(changed).hexdigest())
            injected = response.status in {200, 201, 204}
            call = lambda: store.finalize(env.tenant, env.project, object_id)
        elif identity.endswith("metadata-digest"):
            control.delete(locator)
            response = control.put(locator, body, "f" * 64)
            injected = response.status in {200, 201, 204}
            call = lambda: store.finalize(env.tenant, env.project, object_id)
        else:
            alternate = b"different-immutable-byte" if "ambiguous" in identity else body[:7]
            mode = "timeout-after-different-byte" if "ambiguous" in identity else "success-partial"
            transport = _FaultTransport(control, part_locator, mode, alternate)
            faulted = S3Objects(
                "s3-compatible-v1",
                prefix,
                S3Client(config, transport=transport),
            )
            fault_store = SnapshotStore(env.db, faulted)
            call = lambda: fault_store.put_part(env.tenant, env.project, object_id, 0, body)
        try:
            call()
        except BaseException as exc:  # closed evidence surface
            actual = _surface(exc)
        else:
            actual = _surface(None)
        if "transport" in locals():
            injected = transport.observed
        with env.db.transaction(env.tenant) as conn:
            row = conn.execute(
                "SELECT state FROM inv.storage_objects WHERE project_id=%s AND object_id=%s",
                (env.project, object_id),
            ).fetchone()
            ready_after = int(bool(row) and row["state"] == "ready")
            used = conn.execute(
                "SELECT coalesce(sum(size_bytes),0) AS used FROM inv.storage_objects "
                "WHERE project_id=%s AND state<>'deleted'",
                (env.project,),
            ).fetchone()["used"]
            quota = conn.execute(
                "SELECT quota_bytes FROM inv.storage_budgets WHERE project_id=%s",
                (env.project,),
            ).fetchone()["quota_bytes"]
        # A finalized object's retained part is an intentional reconciliation
        # source (snapshots.py), not a failed-upload residue.  Only uploading
        # rows are classified, and OBJ-04 rows by who wrote the surviving bytes.
        expected_present: set[str] | None = None
        if ready_after:
            partial_residue = 0
            canonical_status = control.head(locator).status
            part_status = control.head(part_locator).status
            if canonical_status in {200, 404} and part_status in {200, 404}:
                expected_present = (
                    ({locator} if canonical_status == 200 else set())
                    | ({part_locator} if part_status == 200 else set())
                )
        elif "transport" in locals():
            part = control.get(part_locator)
            canonical_status = control.head(locator).status
            partial_residue, provider_loss = obj04_residue(
                identity,
                body=body,
                alternate=alternate,
                part_status=part.status,
                part_body=part.body,
                canonical_status=canonical_status,
            )
            if part.status in {200, 404} and canonical_status in {200, 404}:
                expected_present = (
                    ({part_locator} if part.status == 200 else set())
                    | ({locator} if canonical_status == 200 else set())
                )
        else:
            canonical_status = control.head(locator).status
            part_status = control.head(part_locator).status
            partial_residue = int(part_status == 200) if part_status in {200, 404} else None
            if canonical_status in {200, 404} and part_status in {200, 404}:
                expected_present = (
                    ({locator} if canonical_status == 200 else set())
                    | ({part_locator} if part_status == 200 else set())
                )
        if expected_present is not None:
            temp_residue = observe_s3_temp_residue(
                config,
                owner=owner,
                run_prefix=run_prefix,
                allowed_keys={locator, part_locator},
                expected_present_keys=expected_present,
            )
    finally:
        residue = _delete_control(control, locator) + _delete_control(control, part_locator)
    after = _count_storage_rows(env)
    return _receipt(
        identity,
        actual,
        injectionObserved=injected,
        dbRowDelta=after - before,
        readyTransitionCount=max(0, ready_after - ready_before),
        quotaOvershootBytes=max(0, int(used) - int(quota)),
        committedObjectLossCount=(
            None if provider_loss is None else max(0, ready_before - ready_after) + provider_loss
        ),
        partialResidueCount=partial_residue,
        tempResidueCount=temp_residue,
        cleanupResidueCount=residue,
        providerPutCount=counting.put_count + int("transport" in locals()),
    )


def _count_storage_rows(env) -> int:
    with env.db.transaction(env.tenant) as conn:
        return conn.execute(
            "SELECT count(*) AS n FROM inv.storage_objects WHERE project_id=%s",
            (env.project,),
        ).fetchone()["n"]


def _set_budget(connection, tenant: str, project: str, quota: int) -> None:
    connection.execute(
        "INSERT INTO inv.storage_budgets VALUES(%s,%s,%s) "
        "ON CONFLICT(tenant_id,project_id) DO UPDATE SET quota_bytes=excluded.quota_bytes",
        (tenant, project, quota),
    )


def _quota_case(identity: str, env) -> dict[str, Any]:
    from inv.snapshots import SnapshotStore

    body = b"x" * 64
    digest = hashlib.sha256(body).hexdigest()
    attempts = 8 if identity.endswith("concurrent-8") else 1
    with psycopg.connect(env.owner) as owner:
        _set_budget(owner, env.tenant, env.project, len(body) - 1)
    counting = _CountingTransport()
    provider = S3Objects(
        "s3-compatible-v1", "s11-quota/" + uuid4().hex,
        S3Client(_s3_config(), transport=counting),
    )
    store = SnapshotStore(env.db, provider)
    before = _count_storage_rows(env)
    barrier = threading.Barrier(attempts) if attempts > 1 else None
    barrier_count = 0
    barrier_lock = threading.Lock()

    def one(_index: int) -> dict[str, Any]:
        nonlocal barrier_count
        if barrier is not None:
            barrier.wait(timeout=5)
        with barrier_lock:
            barrier_count += 1
        try:
            store.begin(env.tenant, env.project, str(uuid4()), digest, len(body))
        except BaseException as exc:
            return _surface(exc)
        return _surface(None)

    with ThreadPoolExecutor(max_workers=attempts) as pool:
        surfaces = list(pool.map(one, range(attempts)))
    expected = EXPECTED[identity]
    actual = expected if all(surface == expected for surface in surfaces) else {
        "kind": "unexpected",
        "class": "QuotaSurfaceMismatch",
    }
    after = _count_storage_rows(env)
    with env.db.transaction(env.tenant) as conn:
        state = conn.execute(
            "SELECT count(*) FILTER (WHERE state='ready') AS ready, "
            "coalesce(sum(size_bytes) FILTER (WHERE state<>'deleted'),0) AS used "
            "FROM inv.storage_objects WHERE project_id=%s",
            (env.project,),
        ).fetchone()
        quota = conn.execute(
            "SELECT quota_bytes FROM inv.storage_budgets WHERE project_id=%s",
            (env.project,),
        ).fetchone()["quota_bytes"]
    return _receipt(
        identity,
        actual,
        attempted_count=attempts,
        injectionObserved=True,
        dbRowDelta=after - before,
        readyTransitionCount=int(state["ready"]),
        quotaOvershootBytes=max(0, int(state["used"]) - int(quota)),
        committedObjectLossCount=int(state["ready"]),
        partialResidueCount=0 if counting.put_count == 0 else None,
        tempResidueCount=0 if counting.put_count == 0 else None,
        cleanupResidueCount=0,
        providerPutCount=counting.put_count,
        concurrencyBarrierCount=barrier_count,
    )


_CAP02_ANCHOR_BODY = b"s11-cap02-visibility-anchor"
_CAP02_WRITTEN = frozenset({200, 201, 204})


def _cap02_status(call: Callable[[], HttpResponse]) -> int | None:
    """Return a provider status, or ``None`` when the request itself failed (e.g. timed out)."""

    try:
        return call().status
    except Exception:
        return None


def _cap02_presence(control: S3Client, key: str) -> int | None:
    """Re-read ``key``: 1 present, 0 absent, ``None`` for any other answer."""

    return {200: 1, 404: 0}.get(_cap02_status(lambda: control.head(key)))


def _cap02_remove(control: S3Client, key: str) -> int | None:
    """Delete one owned key and re-read it; the re-read, not the DELETE reply, decides.

    A DELETE that times out may still have been applied, so its outcome is
    taken from the following HEAD.  If that re-read is also unknown the
    residue is ``None`` rather than a guessed 0 or 1.
    """

    _cap02_status(lambda: control.delete(key))
    return _cap02_presence(control, key)


def _cap02_residue(
    control: S3Client,
    config: S3Config,
    *,
    owner: str,
    run_prefix: str,
    case_prefix: str,
    key: str,
    inventory: Callable[..., tuple[frozenset[str], int] | None] | None = None,
) -> tuple[int | None, int | None, int | None, int]:
    """Measure CAP-02 partial and temp residue after the injected 507, then clean up.

    S11-ST design ``CAP-02`` requires ``partial/temp residue 0`` and says the
    temp key and S3 canonical key are re-read after the failure, so both are
    observed rather than asserted:

    * The part key is read twice, by HEAD and in the run-prefix listing.  A
      zero needs both: HEAD 404 alone is not enough, and a part the listing
      shows but HEAD reports missing (or the reverse) leaves partial and temp
      residue ``None``, so a listed part can never produce a zero.  A part HEAD
      sees is reported as residue even when no listing could be taken.
    * The 507 leaves nothing to anchor a listing on, so a harness visibility
      anchor is written under the case prefix with ``If-None-Match: *`` and
      the listing must show it before a zero counts.  The anchor is owned only
      when that conditional PUT succeeds.  A 412 means it already existed: it
      is preserved and temp residue abstains.  Any other answer (a refusal,
      a timeout, an unknown status) makes ownership ambiguous: the anchor is
      never deleted, temp residue abstains, and if the anchor is present
      afterwards cleanup residue is ``None``.
    * Every owned key (the part, and the anchor if owned) gets its own
      delete-and-re-read, so a timeout on one never skips the other.  Cleanup
      residue is ``None`` if any outcome is unknown, and the keys confirmed
      still present are returned separately as its lower bound, so one
      confirmed residue beside an unknown one is still a finding.

    Returns ``(partialResidueCount, tempResidueCount, cleanupResidueCount,
    cleanupResidueLowerBound)``.
    """

    run_inventory = inventory or observe_s3_run_inventory
    anchor = f"{case_prefix}/s11-cap02-anchor-{uuid4().hex}"
    head_partial = _cap02_presence(control, key)
    # A zero must be corroborated by the listing below; a present part is
    # residue on HEAD alone.
    partial = head_partial if head_partial == 1 else None
    temp: int | None = None
    anchor_status: int | None = None
    try:
        anchor_status = _cap02_status(
            lambda: control.put(
                anchor, _CAP02_ANCHOR_BODY, hashlib.sha256(_CAP02_ANCHOR_BODY).hexdigest()
            )
        )
        if anchor_status in _CAP02_WRITTEN and head_partial is not None:
            listed = run_inventory(
                config,
                owner=owner,
                run_prefix=run_prefix,
                expected_present_keys={anchor},
            )
            if listed is not None:
                keys, incomplete_uploads = listed
                if (key in keys) == bool(head_partial):
                    partial = head_partial
                    temp = len(keys - {key, anchor}) + incomplete_uploads
                else:
                    partial = None
    finally:
        outcomes = [_cap02_remove(control, key)]
        if anchor_status in _CAP02_WRITTEN:
            outcomes.append(_cap02_remove(control, anchor))
        elif anchor_status != 412:
            # Ambiguous ownership: never delete, but an anchor that may be
            # ours and is still present cannot be called clean.
            outcomes.append({0: 0}.get(_cap02_presence(control, anchor)))
    confirmed = sum(outcome for outcome in outcomes if outcome is not None)
    residue = None if None in outcomes else confirmed
    return partial, temp, residue, confirmed


def _provider_507_case(identity: str, env, *, owner: str) -> dict[str, Any]:
    from inv.snapshots import SnapshotStore

    body = b"s11-provider-capacity"
    digest = hashlib.sha256(body).hexdigest()
    object_id = str(uuid4())
    # Run-scoped so the temp-residue observer can inventory it (it accepts only
    # ``s11-hosted/<owner>``); the per-case uuid keeps cases apart.
    run_prefix = f"s11-hosted/{owner}"
    prefix = f"{run_prefix}/{uuid4().hex}"
    config = _s3_config()
    control = S3Client(config)
    with psycopg.connect(env.owner) as db_owner:
        _set_budget(db_owner, env.tenant, env.project, len(body) * 4)
    # SnapshotStore derives the part locator.  The fault transport rejects the
    # one product PUT and forwards the subsequent read to real MinIO.
    placeholder = S3Objects("s3-compatible-v1", prefix, control)
    store_for_locator = SnapshotStore(env.db, placeholder)
    key = store_for_locator._part_locator(env.tenant, env.project, object_id, 0)
    transport = _FaultTransport(control, key, "http-507", b"")
    provider = S3Objects("s3-compatible-v1", prefix, S3Client(_s3_config(), transport=transport))
    store = SnapshotStore(env.db, provider)
    store.begin(env.tenant, env.project, object_id, digest, len(body))
    with env.db.transaction(env.tenant) as conn:
        before_parts = conn.execute(
            "SELECT count(*) AS n FROM inv.storage_parts WHERE project_id=%s AND object_id=%s",
            (env.project, object_id),
        ).fetchone()["n"]
    try:
        store.put_part(env.tenant, env.project, object_id, 0, body)
    except BaseException as exc:
        actual = _surface(exc)
    else:
        actual = _surface(None)
    with env.db.transaction(env.tenant) as conn:
        row = conn.execute(
            "SELECT state,size_bytes FROM inv.storage_objects WHERE project_id=%s AND object_id=%s",
            (env.project, object_id),
        ).fetchone()
        after_parts = conn.execute(
            "SELECT count(*) AS n FROM inv.storage_parts WHERE project_id=%s AND object_id=%s",
            (env.project, object_id),
        ).fetchone()["n"]
        budget = conn.execute(
            "SELECT quota_bytes FROM inv.storage_budgets WHERE project_id=%s",
            (env.project,),
        ).fetchone()["quota_bytes"]
        used = conn.execute(
            "SELECT coalesce(sum(size_bytes),0) AS used FROM inv.storage_objects "
            "WHERE project_id=%s AND state<>'deleted'",
            (env.project,),
        ).fetchone()["used"]
    partial, temp, residue, residue_floor = _cap02_residue(
        control,
        config,
        owner=owner,
        run_prefix=run_prefix,
        case_prefix=prefix,
        key=key,
    )
    return _receipt(
        identity,
        actual,
        injectionObserved=transport.observed,
        dbRowDelta=after_parts - before_parts,
        readyTransitionCount=int(row["state"] == "ready"),
        quotaOvershootBytes=max(0, int(used) - int(budget)),
        committedObjectLossCount=0,
        partialResidueCount=partial,
        tempResidueCount=temp,
        cleanupResidueCount=residue,
        cleanupResidueLowerBound=residue_floor,
        providerPutCount=int(transport.observed),
    )


def _docker(*args: str, timeout: float = 30) -> subprocess.CompletedProcess[bytes]:
    return subprocess.run(["docker", *args], capture_output=True, timeout=timeout)


def _docker_sql(container: str, statement: str) -> list[str]:
    completed = _docker(
        "exec", container, "psql", "-X", "-At", "-F", "\t", "-v", "ON_ERROR_STOP=1",
        "-U", "postgres", "-d", "postgres", "-c", statement, timeout=20,
    )
    if completed.returncode:
        raise RuntimeError("owned archive PostgreSQL query failed")
    return [line for line in completed.stdout.decode("utf-8", errors="replace").splitlines() if line.strip()]


def _cleanup_owned(kind: str, name: str, label: str, value: str) -> int:
    inspected = _docker("inspect", name, timeout=10)
    if inspected.returncode:
        return 0
    document = json.loads(inspected.stdout)[0]
    labels = document.get("Config", {}).get("Labels", {}) if kind == "container" else document.get("Labels", {})
    if labels.get(label) != value:
        raise RuntimeError("refusing to remove an unowned Docker resource")
    command = ("rm", "-f", "-v", name) if kind == "container" else ("network", "rm", name)
    if _docker(*command, timeout=20).returncode:
        return 1
    return int(_docker("inspect", name, timeout=10).returncode == 0)


def _archive_case(identity: str, *, image: str, owner: str) -> dict[str, Any]:
    suffix = uuid4().hex[:12]
    container = "sv-s11-archive-" + suffix
    network = "sv-s11-archive-net-" + suffix
    container_label = "ai.saintvision.s11-storage"
    network_label = "ai.saintvision.s11-storage-network"
    command = "/bin/false" if identity.startswith("BAK-01/") else "/bin/true"
    created_network = False
    created_container = False
    residue = 0
    settings_sha = None
    actual = {"kind": "unexpected", "class": "ArchiveObservationMissing"}
    source_exit = None
    verifier_exit = None
    archive_bytes = None
    archived_delta = None
    failed_delta = None
    network_internal = None
    try:
        result = _docker(
            "network", "create", "--internal", "--label", f"{network_label}={owner}", network,
            timeout=20,
        )
        if result.returncode:
            raise RuntimeError("owned archive network could not be created")
        created_network = True
        result = _docker(
            "run", "-d", "--name", container,
            "--label", f"{container_label}={owner}",
            "--network", network,
            "--tmpfs", "/var/lib/postgresql/data:rw,noexec,nosuid,size=256m",
            "--tmpfs", "/archive:rw,noexec,nosuid,size=32m",
            "-e", "POSTGRES_HOST_AUTH_METHOD=trust",
            image,
            "-c", "archive_mode=on",
            "-c", "archive_command=" + command,
            "-c", "archive_timeout=300",
            timeout=40,
        )
        if result.returncode:
            raise RuntimeError("owned archive PostgreSQL could not be started")
        created_container = True
        inspected = json.loads(_docker("inspect", container, timeout=10).stdout)[0]
        if any((inspected.get("HostConfig", {}).get("PortBindings") or {}).values()):
            raise RuntimeError("owned archive PostgreSQL published a host port")
        network_doc = json.loads(_docker("network", "inspect", network, timeout=10).stdout)[0]
        network_internal = network_doc.get("Internal") is True
        deadline = time.monotonic() + 60
        while True:
            logs = _docker("logs", "--tail", "200", container, timeout=10)
            text = (logs.stdout + logs.stderr).decode("utf-8", errors="replace")
            try:
                ready = _docker_sql(container, "SELECT 1") == ["1"]
            except RuntimeError:
                ready = False
            if "PostgreSQL init process complete; ready for start up." in text and ready:
                break
            if time.monotonic() >= deadline:
                raise RuntimeError("owned archive PostgreSQL did not become ready")
            time.sleep(0.2)
        execute = recovery_drill.docker_exec_settings_executor(container)
        capability = recovery_drill._recovery_capability(execute=execute)
        safe_settings = capability["settings"]
        if safe_settings.get("archive_command") != "configured":
            raise RuntimeError("archive command was not observed as configured")
        readiness = pitr_readiness.assess({
            "archive_mode": safe_settings.get("archive_mode"),
            "archive_command": command,
            "archive_library": "",
            "wal_level": safe_settings.get("wal_level"),
        })
        # This is the product's configuration-readiness verifier, not a PITR
        # restore proof.  ``require_pitr=True`` is structurally nonzero for the
        # configuration-only report and would turn this receipt into a constant.
        verifier_code = pitr_readiness.verifier_exit(readiness, require_pitr=False)
        verifier_exit = "zero-observed" if verifier_code == 0 else "nonzero-observed"
        before_archived, before_failed = (
            int(value) for value in _docker_sql(
                container, "SELECT archived_count,failed_count FROM pg_stat_archiver"
            )[0].split("\t")
        )
        _docker_sql(container, "CREATE TABLE archive_probe(value text)")
        _docker_sql(container, "INSERT INTO archive_probe VALUES('synthetic-marker')")
        _docker_sql(container, "SELECT pg_switch_wal()")
        deadline = time.monotonic() + 20
        archived = before_archived
        failed = before_failed
        while True:
            row = _docker_sql(container, "SELECT archived_count,failed_count FROM pg_stat_archiver")[0]
            archived, failed = (int(value) for value in row.split("\t"))
            if (
                failed > before_failed if command == "/bin/false"
                else archived > before_archived
            ):
                break
            if time.monotonic() >= deadline:
                raise RuntimeError("archive outcome was not observed")
            time.sleep(0.1)
        archived_delta = archived - before_archived
        failed_delta = failed - before_failed
        size_result = _docker(
            "exec", container, "sh", "-c",
            "find /archive -type f -exec wc -c {} + 2>/dev/null | awk 'END {print $1+0}'",
            timeout=10,
        )
        if size_result.returncode:
            raise RuntimeError("archive byte count was not observed")
        archive_bytes = int(size_result.stdout.decode("utf-8", errors="replace").strip() or "0")
        settings_sha = hashlib.sha256(json.dumps({
            "settings": safe_settings,
            "probeClass": "failure" if command == "/bin/false" else "success-empty",
            "archivedCountDelta": archived_delta,
            "failedCountDelta": failed_delta,
            "archiveByteCount": archive_bytes,
        }, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
        if command == "/bin/false":
            actual = EXPECTED[identity] if failed_delta > 0 else {"kind": "unexpected", "class": "ArchiveFailureNotObserved"}
            source_exit = "nonzero-observed"
        else:
            actual = EXPECTED[identity] if archived_delta > 0 and archive_bytes == 0 else {"kind": "unexpected", "class": "ArchiveSuccessNotObserved"}
            source_exit = "zero-observed"
    finally:
        if created_container:
            residue += _cleanup_owned("container", container, container_label, owner)
        if created_network:
            residue += _cleanup_owned("network", network, network_label, owner)
    return _receipt(
        identity,
        actual,
        injectionObserved=True,
        cleanupResidueCount=residue,
        sourceExitClass=source_exit,
        verifierExitClass=verifier_exit,
        archiveByteCount=archive_bytes,
        # No point-in-time restore is executed in this reference lane.
        pitrVerified=None,
        archivedCountDelta=archived_delta,
        failedCountDelta=failed_delta,
        archiveNetworkInternal=network_internal,
        settingsSha256=settings_sha,
    )


def execute_case(identity: str, env, *, archive_image: str, owner: str) -> dict[str, Any]:
    if identity.startswith(("OBJ-",)):
        return _s3_corruption_case(identity, env, owner=owner)
    if identity.startswith("CAP-01/"):
        return _quota_case(identity, env)
    if identity.startswith("CAP-02/"):
        return _provider_507_case(identity, env, owner=owner)
    if identity.startswith(("BAK-01/", "BAK-03/")):
        return _archive_case(identity, image=archive_image, owner=owner)
    raise ValueError("case identity is not in the hosted tier")


def build_report(
    executor: Callable[[str], dict[str, Any]],
    *,
    source_run_id: str,
    source_head_sha: str,
    checkout_tree_sha: str,
    clean_checkout: bool,
    producer_blob: str,
    recovery_probe_blob: str,
    harness_blob: str,
    started_at: str,
    environment: dict[str, Any],
) -> dict[str, Any]:
    cases = []
    for identity in HOSTED_CASES:
        try:
            cases.append(executor(identity))
        except BaseException as exc:  # preserve all remaining cases after one harness/product error
            cases.append(_receipt(
                identity,
                {"kind": "unexpected", "class": type(exc).__name__},
                attempted_count=8 if identity.endswith("concurrent-8") else 1,
                injectionObserved=False,
            ))
    findings = sum(case["observedFindingCount"] for case in cases)
    unobserved = sum(
        1
        for case in cases
        for name, expected in EXPECTED_INVARIANTS[case["caseIdentity"]].items()
        if expected is not None and case[name] is None
    )
    archive_network_values = [
        case["archiveNetworkInternal"] for case in cases
        if case["caseIdentity"].startswith("BAK-")
    ]
    environment = dict(environment)
    environment["archiveNetworkInternal"] = (
        all(value is True for value in archive_network_values)
        if all(value is not None for value in archive_network_values)
        else None
    )
    return {
        "schemaVersion": SCHEMA_VERSION,
        "runPurpose": RUN_PURPOSE,
        "executionLayer": EXECUTION_LAYER,
        "referenceOnly": True,
        "axis": None,
        "targetRef": None,
        "sourceRunId": source_run_id,
        "sourceHeadSha": source_head_sha,
        "checkoutTreeSha": checkout_tree_sha,
        "cleanCheckout": clean_checkout,
        "producerFile": {"path": PRODUCER_PATH, "blob": producer_blob},
        "injectorFile": {"path": PRODUCER_PATH, "blob": producer_blob},
        "recoveryProbeFile": {"path": RECOVERY_PROBE_PATH, "blob": recovery_probe_blob},
        "harnessFile": {"path": HARNESS_PATH, "blob": harness_blob},
        "startedAt": started_at,
        "finishedAt": utc_now(),
        "universeCaseIdentitiesSha256": UNIVERSE_SHA256,
        "tierCaseIdentitiesSha256": HOSTED_SHA256,
        "caseCount": len(cases),
        "findingCount": findings,
        "unobservedInvariantCount": unobserved,
        "cases": cases,
        "environment": environment,
        "cleanup": {
            "performed": True,
            # Confirmed residue: a lower bound whenever a case is incomplete.
            "residueCount": sum(
                int(residue_lower_bound(case, "cleanupResidueCount") or 0) for case in cases
            ),
        },
        "cleanupResidueComplete": all(case["cleanupResidueCount"] is not None for case in cases),
        "redacted": True,
    }


def junit_xml(report: dict[str, Any]) -> bytes:
    suite = ET.Element(
        "testsuite",
        name="s11-storage-hosted-reference",
        tests=str(report["caseCount"]),
        failures=str(report["findingCount"]),
        errors="0",
        skipped="0",
    )
    for case in report["cases"]:
        node = ET.SubElement(suite, "testcase", name=case["caseIdentity"], classname="s11.storage.hosted")
        if not case["matched"]:
            failure = ET.SubElement(node, "failure", message="hosted product finding")
            failure.text = json.dumps(
                {"expected": case["expectedSurface"], "actual": case["actualSurface"]},
                sort_keys=True,
            )
    return ET.tostring(suite, encoding="utf-8", xml_declaration=True)


def hosted_environment(*, postgres_version: str, minio_digest: str, archive_digest: str) -> dict[str, Any]:
    return {
        "topology": "hosted-single-runner",
        "runnerOs": platform.system().lower(),
        "runnerArch": platform.machine().lower(),
        "pythonVersion": platform.python_version(),
        "postgresqlVersion": postgres_version,
        "minioImageDigest": minio_digest,
        "archiveImageDigest": archive_digest,
        "minioExposure": "loopback-only",
        "archiveNetworkInternal": True,
        "archivePublishedPortCount": 0,
        "githubSecretCount": 0,
        "artifactRetentionDays": 30,
    }


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


def git_value(*args: str) -> str:
    completed = subprocess.run(["git", *args], cwd=ROOT, text=True, capture_output=True, timeout=15)
    if completed.returncode:
        raise RuntimeError("git provenance is unavailable")
    return completed.stdout.strip()


def valid_cleanup_receipt(cleanup: Any) -> bool:
    """Check the ``cleanup`` object's exact shape and types before any value is compared.

    Python equality treats ``1 == True``, ``False == 0`` and ``0.0 == 0`` as
    equal, so a dict comparison alone would accept ``performed: 1`` or
    ``residueCount: false`` / ``0.0`` as a clean receipt.  ``performed`` must
    be the boolean ``True`` and ``residueCount`` a nonnegative ``int`` (not a
    ``bool``).
    """

    return (
        isinstance(cleanup, dict)
        and set(cleanup) == {"performed", "residueCount"}
        and cleanup["performed"] is True
        and type(cleanup["residueCount"]) is int
        and cleanup["residueCount"] >= 0
    )


class CleanupGateError(AssertionError):
    """The hosted run did not prove a complete, zero-residue cleanup."""


def require_complete_zero_cleanup(report: dict[str, Any]) -> None:
    """Current-format hosted gate: cleanup must be proven complete *and* zero.

    ``cleanup.residueCount`` is only the confirmed lower bound, so a zero there
    with an unknown cleanup outcome is not a clean run.  The gate therefore
    requires ``cleanupResidueComplete is True``; a report without the key
    (an older format) or with an incomplete cleanup fails, as does any
    confirmed residue.  It is applied after the raw JSON and JUnit are written,
    so those diagnostics survive a gate failure.  The offline importer does
    not apply it and still reads older reports.
    """

    complete = report.get("cleanupResidueComplete")
    if complete is not True:
        raise CleanupGateError(
            f"cleanup residue is not proven complete (cleanupResidueComplete={complete!r})"
        )
    cleanup = report.get("cleanup")
    if not valid_cleanup_receipt(cleanup):
        raise CleanupGateError(f"cleanup receipt is malformed (cleanup={cleanup!r})")
    if cleanup["residueCount"] != 0:
        raise CleanupGateError(f"cleanup residue is not zero (cleanup={cleanup!r})")


def write_outputs(report: dict[str, Any], report_path: Path, junit_path: Path) -> None:
    report_path.parent.mkdir(parents=True, exist_ok=True)
    report_path.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    junit_path.write_bytes(junit_xml(report))


def assert_frozen_tier() -> None:
    payload = json.dumps(list(HOSTED_CASES), ensure_ascii=False, separators=(",", ":")).encode()
    if tuple(sorted(HOSTED_CASES)) != HOSTED_CASES or hashlib.sha256(payload).hexdigest() != HOSTED_SHA256:
        raise RuntimeError("hosted case tier differs from the frozen target")
    if not set(HOSTED_CASES).issubset(UNIVERSE_CASES):
        raise RuntimeError("hosted case tier is outside the frozen universe")


assert_frozen_tier()
