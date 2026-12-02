"""Immutable bounded ObjectStore adapter for S3-compatible providers."""

from __future__ import annotations

import hashlib
import re
from uuid import UUID

from .errors import DomainError
from .object_store import MAX_BYTES, ObjectDigest
from .s3_client import S3Client

_SEGMENT = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,127}")
_PROVIDER_ID = re.compile(r"[a-z0-9][a-z0-9.-]{0,63}")
_SHA256 = re.compile(r"[0-9a-f]{64}")
_STRONG_MD5_ETAG = re.compile(r'"([0-9a-fA-F]{32})"')


def _strong_md5_etag(value):
    """Return the lowercase MD5 of a strong quoted ETag, else ``None``."""

    match = _STRONG_MD5_ETAG.fullmatch(value) if isinstance(value, str) else None
    return match.group(1).lower() if match else None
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

    def __init__(
        self,
        provider_id: str,
        prefix: str,
        client: S3Client,
        *,
        conditional_delete: bool = False,
    ):
        if not _PROVIDER_ID.fullmatch(provider_id) or provider_id in _RESERVED_PROVIDER_IDS:
            raise ValueError("Stable provider id required")
        if type(conditional_delete) is not bool:
            raise ValueError("conditional_delete must be a bool")
        self.provider_id = provider_id
        self._prefix = _prefix_segments(prefix)
        self.prefix = "/".join(self._prefix)
        self.client = client
        # Declared only for a provider shown to enforce If-Match on DELETE.
        self.conditional_delete = conditional_delete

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
        try:
            response = self.client.put(key, body, expected_sha256)
            published = response.status in {200, 201, 204}
            ambiguous = response.status in {409, 412} or response.status >= 500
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
        self._remove_proven_corrupt_generation(key, body, response, observed)
        raise DomainError("VERIFY-0010", "Stored object checksum differs", 422)

    def _remove_proven_corrupt_generation(self, key, body, put_response, observed):
        """Delete the generation this PUT created only when it is provably corrupt.

        A key-only delete after a differing read could remove a concurrent
        writer's verified replacement, or intact bytes behind a damaged read.
        This therefore abstains, leaving the residue for the caller's
        VERIFY-0010 to report, unless every condition holds:

        * the provider is declared to enforce ``If-Match`` on DELETE, so the
          removal is atomic for one exact generation (off by default);
        * the PUT and the read return the same strong ETag, so the read observed
          the generation this request created and not a replacement;
        * the read bytes hash (MD5) to that ETag, so the read is undamaged and the
          ETag is a content digest (multipart and encrypted ETags never match);
        * that digest differs from the MD5 of the bytes sent, so the provider
          itself reports stored content other than this request's body.

        Only a 200/204 answer to the conditional DELETE removes anything; 412,
        any other status or a transport error leaves the object in place.  The
        outcome never changes the verification failure the caller sees.
        """

        if not self.conditional_delete:
            return False
        created = _strong_md5_etag(put_response.headers.get("etag"))
        if created is None or _strong_md5_etag(observed.headers.get("etag")) != created:
            return False
        if hashlib.md5(observed.body, usedforsecurity=False).hexdigest() != created:
            return False
        if hashlib.md5(body, usedforsecurity=False).hexdigest() == created:
            return False
        try:
            response = self.client.delete(key, if_match=f'"{created}"')
        except Exception:
            return False
        return response.status in {200, 204}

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
