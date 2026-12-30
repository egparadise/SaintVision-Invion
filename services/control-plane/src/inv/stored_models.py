"""Trusted server measurement. This makes no statement about any node."""
from hashlib import sha256

from psycopg.errors import CheckViolation

from .approvals import ApprovalStore
from .business_auth import permission
from .errors import DomainError
from .user_uploads import chunks, manifest, ready


class StoredModels:
    def __init__(self, database, stores):
        self.database = database
        self.stores = stores

    def dataset_file_matches(self, actor, project, obj, version, digest, size):
        try:
            with self.database.transaction(str(actor.tenant_id)) as conn:
                ApprovalStore(self.database)._grant(conn, project, actor.external_subject, "can_request")
                user = permission(conn, project, actor.external_subject, "can_request", linked=True)
                row = ready(conn, actor.tenant_id, project, obj, version)
                return user["userId"] == actor.user_id and (row["content_hash"], row["size_bytes"]) == (digest, size)
        except DomainError:
            return False

    def measure(self, *, tenant, subject, user, project, model_version, obj, version,
                expected_hash, expected_size, bind=False, key=None, on_verified=None):
        def check(conn):
            ApprovalStore(self.database)._grant(conn, project, subject, "can_approve")
            actor = permission(conn, project, subject, "can_approve", linked=True)
            if actor["userId"] != user:
                raise DomainError("AUTH-0030", "Project account differs", 403)
            row = ready(conn, tenant, project, obj, version)
            if (row["content_hash"], row["size_bytes"]) != (expected_hash, expected_size):
                raise DomainError("VERIFY-0010", "File does not match the registered build")
            return manifest(conn, row)

        # The two halves of iter_verified_bytes. Release the tenant and actor
        # locks before any provider I/O, then compare the immutable manifest.
        with self.database.transaction(str(tenant)) as conn:
            parts = check(conn)
        digest, size = sha256(), 0
        for part in chunks(self.stores, parts, expected_size, expected_hash):
            digest.update(part)
            size += len(part)
        if (digest.hexdigest(), size) != (expected_hash, expected_size):
            raise DomainError("VERIFY-0010", "Incomplete model file")
        with self.database.transaction(str(tenant)) as conn:
            if parts != check(conn):
                raise DomainError("VERIFY-0010", "File identity changed")
            if on_verified is not None:
                return on_verified(conn, digest.hexdigest(), size)
            if bind:
                from .approvals import Principal
                store = ApprovalStore(self.database)
                principal = Principal(str(tenant), subject)
                operation = "model.storage.measure"
                prior = store._ledger(conn, principal, project, operation, key,
                                      [model_version, str(obj), str(version), expected_hash, expected_size])
                if prior:
                    return prior["measurementId"]
                try:
                    mid = conn.execute(
                        "SELECT public.bind_stored_model(%s,%s,%s,%s,%s,%s,%s) AS id",
                        (tenant, project, model_version, obj, version, digest.hexdigest(), size),
                    ).fetchone()["id"]
                except CheckViolation:
                    raise DomainError("VERIFY-0010", "Cannot bind this file version") from None
                store._save(conn, project, operation, key, {"measurementId": mid})
                return mid
