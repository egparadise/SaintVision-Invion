"""Immutable bounded ObjectStore adapter for S3-compatible providers."""

from __future__ import annotations

import base64
import hashlib
import re
import zlib
from uuid import UUID

from .errors import DomainError
from .object_store import MAX_BYTES, ObjectDigest
from .s3_client import S3Client

_SEGMENT = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,127}")
_PROVIDER_ID = re.compile(r"[a-z0-9][a-z0-9.-]{0,63}")
_SHA256 = re.compile(r"[0-9a-f]{64}")
# Opaque provider version ids (AWS: up to 1024 URL-safe bytes, MinIO: UUIDs).
_VERSION_ID = re.compile(r"[A-Za-z0-9._+/=-]{1,1024}")
_DECIMAL = re.compile(r"(0|[1-9][0-9]{0,15})")
# A strong single-part ETag, which S3-compatible providers set to the MD5 of
# the stored bytes.  Weak, multipart ("-N") or encrypted forms do not match.
_MD5_ETAG = re.compile(r'"([0-9a-fA-F]{32})"')
_FULL_OBJECT_CHECKSUMS = {
    "x-amz-checksum-sha256": lambda data: hashlib.sha256(data).digest(),
    "x-amz-checksum-sha1": lambda data: hashlib.sha1(data, usedforsecurity=False).digest(),
    "x-amz-checksum-crc32": lambda data: zlib.crc32(data).to_bytes(4, "big"),
}


def _full_version_size(response, generation):
    """Return the complete size a response asserts for exactly ``generation``.

    Anything that may describe less than the whole stored version is not
    evidence: another status, an unconfirmed version, a Content-Range (a
    partial answer even under 200), a transformed encoding, or a missing or
    non-canonical Content-Length.
    """

    headers = response.headers
    size = headers.get("content-length", "")
    if (
        response.status != 200
        or headers.get("x-amz-version-id") != generation
        or "content-range" in headers
        or headers.get("content-encoding", "identity").strip().lower() != "identity"
        or not _DECIMAL.fullmatch(size)
    ):
        return None
    return int(size)


def _provider_integrity_matches(receipt, meta, own):
    """Whether every provider integrity value agrees with the bytes read.

    The acknowledged create-only PUT's receipt, the exact-version HEAD and
    the exact-version GET must all carry the same strong MD5 ETag, and it
    must equal the MD5 of the read body.  The receipt is the provider's own
    validator for the generation it stored at write time, so probes that
    agree with each other but contradict it (for example a cache or proxy
    answering the version query) are not evidence.  Any full-object checksum
    header present on any of the three must also match the body; a
    composite, unknown or unverifiable checksum makes the evidence ambiguous.
    """

    etag = own.headers.get("etag")
    match = _MD5_ETAG.fullmatch(etag or "")
    if (
        match is None
        or receipt.headers.get("etag") != etag
        or meta.headers.get("etag") != etag
        or hashlib.md5(own.body, usedforsecurity=False).hexdigest() != match.group(1).lower()
    ):
        return False
    for headers in (receipt.headers, meta.headers, own.headers):
        for name, value in headers.items():
            if not name.startswith("x-amz-checksum-"):
                continue
            if name == "x-amz-checksum-type":
                if value.strip().upper() != "FULL_OBJECT":
                    return False
                continue
            compute = _FULL_OBJECT_CHECKSUMS.get(name)
            if compute is None:
                return False
            try:
                expected = base64.b64decode(value.strip(), validate=True)
            except ValueError:
                return False
            if expected != compute(own.body):
                return False
    return True
_NAMESPACES = frozenset({"objects", "run-outputs", "workspace-outputs", "checkpoints"})
_RESERVED_PROVIDER_IDS = frozenset({"local-bounded-v1"})


def _prefix_segments(prefix: str) -> tuple[str, ...]:
    if not isinstance(prefix, str) or prefix.startswith("/") or prefix.endswith("/"):
        raise ValueError("S3 object prefix must be a relative canonical path")
    values = tuple(prefix.split("/")) if prefix else ()
    if any(not _SEGMENT.fullmatch(value) or value in {".", ".."} for value in values):
        raise ValueError("S3 object prefix must be a relative canonical path")
    return values


def make_s3_locator(prefix, tenant_id, project_id, namespace, object_id):
    """Build a server-owned provider key; no HTTP field accepts this value."""

    base = _prefix_segments(prefix)
    tenant = str(UUID(str(tenant_id)))
    project = str(project_id)
    object_uuid = str(UUID(str(object_id)))
    if not _SEGMENT.fullmatch(project) or namespace not in _NAMESPACES:
        raise ValueError("Object scope is not canonical")
    return "/".join((*base, "v1", "tenants", tenant, "projects", project, namespace, object_uuid))


class S3Objects:
    """Bounded immutable provider using persisted scoped opaque locators."""

    def __init__(self, provider_id: str, prefix: str, client: S3Client):
        if not _PROVIDER_ID.fullmatch(provider_id) or provider_id in _RESERVED_PROVIDER_IDS:
            raise ValueError("Stable provider id required")
        self.provider_id = provider_id
        self._prefix = _prefix_segments(prefix)
        self.prefix = "/".join(self._prefix)
        self.client = client

    def locator(self, tenant_id, project_id, namespace, object_id):
        return make_s3_locator(self.prefix, tenant_id, project_id, namespace, object_id)

    def validate_locator(self, locator: str) -> str:
        if not isinstance(locator, str) or locator.startswith("/") or locator.endswith("/"):
            raise DomainError("STORE-0002", "Invalid object locator", 422)
        values = tuple(locator.split("/"))
        if any(not _SEGMENT.fullmatch(value) or value in {".", ".."} for value in values):
            raise DomainError("STORE-0002", "Invalid object locator", 422)
        if len(values) < 7:
            raise DomainError("STORE-0002", "Invalid object locator", 422)
        prefix, suffix = values[:-7], values[-7:]
        version, tenants, tenant, projects, project, namespace, object_id = suffix
        try:
            canonical_tenant = str(UUID(tenant))
            canonical_object = str(UUID(object_id))
        except (ValueError, AttributeError):
            raise DomainError("STORE-0002", "Invalid object locator", 422) from None
        if (
            version != "v1"
            or tenants != "tenants"
            or projects != "projects"
            or tenant != canonical_tenant
            or object_id != canonical_object
            or not _SEGMENT.fullmatch(project)
            or namespace not in _NAMESPACES
        ):
            raise DomainError("STORE-0002", "Invalid object locator", 422)
        if prefix != self._prefix:
            # A canonical locator bound to another configured prefix is a
            # provider-identity/configuration mismatch, not requester input.
            raise self._unavailable()
        return locator

    def _key(self, locator: str) -> str:
        return self.validate_locator(locator)

    @staticmethod
    def _expected(body, digest, size=None):
        if (
            not isinstance(body, bytes)
            or not isinstance(digest, str)
            or not _SHA256.fullmatch(digest)
            or len(body) > MAX_BYTES
            or (size is not None and (type(size) is not int or size != len(body)))
            or hashlib.sha256(body).hexdigest() != digest
        ):
            raise DomainError("VERIFY-0010", "Object content differs", 422)

    @staticmethod
    def _unavailable():
        return DomainError("STORE-0001", "Object provider unavailable", 503, True)

    def _read(self, key):
        try:
            response = self.client.get(key)
        except Exception:
            raise self._unavailable() from None
        if response.status == 404:
            raise FileNotFoundError from None
        if response.status != 200:
            raise self._unavailable()
        if len(response.body) > MAX_BYTES:
            raise DomainError("STORE-0003", "Object exceeds bounded size", 422)
        return response

    def put(self, locator, body, expected_sha256):
        key = self._key(locator)
        self._expected(body, expected_sha256)
        receipt = None
        try:
            response = self.client.put(key, body, expected_sha256)
            published = response.status in {200, 201, 204}
            ambiguous = response.status in {409, 412} or response.status >= 500
            if published:
                receipt = response
        except Exception:
            published = False
            ambiguous = True
        if not published and not ambiguous:
            raise self._unavailable()
        # A timeout is ambiguous and a conflict may be an idempotent replay.
        # Only an actual byte read can complete either case.
        try:
            observed = self._read(key)
        except FileNotFoundError:
            raise self._unavailable() from None
        actual = hashlib.sha256(observed.body).hexdigest()
        metadata = observed.headers.get("x-amz-meta-content-sha256")
        if (
            actual == expected_sha256
            and len(observed.body) == len(body)
            and metadata == expected_sha256
        ):
            return
        if not published:
            raise DomainError("STORE-0005", "Immutable object already differs", 409)
        # The fault stays visible whether or not the own generation is removed.
        self._remove_own_corrupt_generation(key, receipt, body)
        raise DomainError("VERIFY-0010", "Stored object checksum differs", 422)

    def _remove_own_corrupt_generation(self, key, receipt, body):
        """Remove the corrupt generation this request created, and nothing else.

        Ownership: only an acknowledged create-only PUT (``receipt``) that
        returned a concrete S3 version id identifies a generation owned by
        this request.
        A version is immutable and never reassigned, so a later writer,
        including one with identical bytes and ETag or one that follows
        another actor's delete, always holds a different version and cannot be
        addressed.  Without versioning (no id, or the shared ``null`` id of an
        unversioned or suspended bucket) there is no such identity.

        Durable corruption: a differing body, missing metadata or a short
        read is not proof, because the read itself can be truncated, ranged or
        stripped in transit while the stored generation is intact.  Removal
        needs complete, unambiguous full-version evidence: the provider's
        metadata for that exact version (HEAD) and an independent read of it
        (GET) must each be a whole-object 200 answer for that version, agree
        on one size that differs from the expected size, return exactly that
        many bytes, and agree with every provider integrity value present.
        The PUT receipt's integrity evidence is retained and required: the
        same strong MD5 ETag on the receipt, the HEAD and the GET, equal to
        the body's MD5, and any full-object checksum on any of them.  A
        conflict or absent corroboration means durable corruption cannot be
        told apart from read damage, so this abstains and leaves the residue
        as an honest finding.
        """

        generation = receipt.headers.get("x-amz-version-id")
        if (
            not isinstance(generation, str)
            or not _VERSION_ID.fullmatch(generation)
            or generation == "null"
        ):
            return
        try:
            meta = self.client.head(key, version_id=generation)
        except Exception:
            return
        stored_size = _full_version_size(meta, generation)
        if stored_size is None or stored_size == len(body):
            return
        try:
            own = self.client.get(key, version_id=generation)
        except Exception:
            return
        if (
            _full_version_size(own, generation) != stored_size
            or len(own.body) != stored_size
            or not _provider_integrity_matches(receipt, meta, own)
        ):
            return
        try:
            self.client.delete(key, version_id=generation)
        except Exception:
            return

    def get(self, locator, expected_sha256, expected_size):
        key = self._key(locator)
        response = self._read(key)
        self._expected(response.body, expected_sha256, expected_size)
        metadata = response.headers.get("x-amz-meta-content-sha256")
        if metadata != expected_sha256:
            raise DomainError("VERIFY-0010", "Stored object checksum differs", 422)
        return response.body

    def exists(self, locator):
        key = self._key(locator)
        try:
            response = self.client.head(key)
        except Exception:
            raise self._unavailable() from None
        if response.status == 200:
            return True
        if response.status == 404:
            return False
        raise self._unavailable()

    def hash(self, locator):
        response = self._read(self._key(locator))
        return ObjectDigest(hashlib.sha256(response.body).hexdigest(), len(response.body))

    def delete(self, locator):
        key = self._key(locator)
        try:
            response = self.client.delete(key)
        except Exception:
            raise self._unavailable() from None
        if response.status not in {200, 202, 204, 404}:
            raise self._unavailable()
        if self.exists(locator):
            raise DomainError("STORE-0001", "Object remained after deletion", 503, True)
