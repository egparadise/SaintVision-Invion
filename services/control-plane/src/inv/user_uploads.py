"""Resumable files. Only a verified manifest can be used outside this service."""

from hashlib import sha256
from uuid import uuid4
import unicodedata

from .errors import DomainError

PART = 16 * 1024 * 1024
MAX_PARTS = 3200
RELEASE_BYTES = 1024**3  # Hosted HTTP round trip 52802332665.


def unavailable():
    return DomainError("STORE-0001", "File storage unavailable", 503, True)


def missing():
    return DomainError("STORE-0002", "File unavailable", 404)


def conflict():
    return DomainError("IDEM-0001", "Upload state or content conflicts", 409)


class PartPending(DomainError):
    def __init__(self, seconds):
        super().__init__("STORE-0001", "Previous part publication is still settling", 503, True)
        self.retry_after = max(30, min(120, seconds))


def integrity():
    return DomainError("VERIFY-0010", "File verification failed", 422)


def project_storage_used(conn, project):
    """One statement for snapshot bytes and every unreleased upload reservation."""
    return conn.execute(
        """SELECT (SELECT coalesce(sum(size_bytes),0) FROM inv.storage_objects
            WHERE project_id=%(project)s AND state<>'deleted')
          + (SELECT coalesce(sum(size_bytes),0) FROM inv.user_uploads u
            WHERE project_id=%(project)s AND (state IN ('uploading','verifying','ready') OR EXISTS
              (SELECT FROM inv.user_upload_parts p WHERE p.upload_id=u.upload_id AND p.phase<>'closed')))
          AS used""",
        {"project": project},
    ).fetchone()["used"]


def manifest(conn, row):
    parts = conn.execute(
        """SELECT * FROM inv.user_upload_parts WHERE upload_id=%s
        AND tenant_id=%s AND project_id=%s AND phase='linked' ORDER BY part_index""",
        (row["upload_id"], row["tenant_id"], row["project_id"]),
    ).fetchall()
    if len(parts) != (row["size_bytes"] + PART - 1) // PART or any(
        p["part_index"] != i or p["size_bytes"] != min(PART, row["size_bytes"] - i * PART)
        for i, p in enumerate(parts)
    ):
        raise conflict()
    return parts


def checked_key(provider, p):
    if (
        provider.provider_id != p["provider_id"]
        or provider.locator(p["tenant_id"], p["project_id"], "user-parts", p["attempt_id"])
        != p["locator"]
    ):
        raise integrity()
    return p["locator"]


def chunks(stores, parts, size, expected):
    total, digest = 0, sha256()
    for p in parts:
        provider = stores.resolve(p["provider_id"])
        data = provider.get(checked_key(provider, p), p["content_hash"], p["size_bytes"])
        if len(data) != p["size_bytes"] or sha256(data).hexdigest() != p["content_hash"]:
            raise integrity()
        total += len(data)
        digest.update(data)
        if total >= size and (total != size or (expected and digest.hexdigest() != expected)):
            raise integrity()
        yield data
    if total != size or (expected and digest.hexdigest() != expected):
        raise integrity()


def ready(conn, tenant, project, obj, version):
    row = conn.execute(
        """SELECT * FROM inv.user_uploads WHERE tenant_id=%s AND project_id=%s
        AND object_id=%s AND version_id=%s AND state='ready'""",
        (tenant, project, obj, version),
    ).fetchone()
    if not row:
        raise missing()
    return row


def iter_verified_bytes(
    conn, stores, *, tenant_id, project_id, object_id, version_id, content_hash, size_bytes
):
    row = ready(conn, tenant_id, project_id, object_id, version_id)
    if (row["content_hash"], row["size_bytes"]) != (content_hash, size_bytes):
        raise integrity()
    yield from chunks(stores, manifest(conn, row), size_bytes, content_hash)


class Uploads:
    def __init__(self, control, provider, stores, *, monitored=False):
        self.monitored = monitored
        self.control, self.db = control, control.db
        self.provider, self.stores, self.cap = (
            provider,
            stores,
            min(RELEASE_BYTES, PART * MAX_PARTS),
        )

    def authorize(self, conn, user, project):
        if not self.control.grant(conn, user, project, "can_request")["can_request"]:
            raise DomainError("AUTH-0030", "Project permission unavailable", 403)
        if not self.provider or not self.stores:
            raise unavailable()

    def limits(self, conn, project, tenant):
        # Serialize tenant admission without granting UPDATE on the limits.
        conn.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s,84))", (str(tenant),))
        limits = conn.execute(
            "SELECT * FROM inv.user_upload_limits WHERE tenant_id=%s", (tenant,)
        ).fetchone()
        budget = conn.execute(
            "SELECT quota_bytes FROM inv.storage_budgets WHERE project_id=%s FOR UPDATE", (project,)
        ).fetchone()
        if not limits or not budget:
            raise unavailable()
        usage = conn.execute(
            """SELECT count(*) FILTER (WHERE state IN ('uploading','verifying')) active,
            coalesce(sum(size_bytes),0) used FROM inv.user_uploads u WHERE
            state IN ('uploading','verifying','ready') OR EXISTS
              (SELECT FROM inv.user_upload_parts p WHERE p.upload_id=u.upload_id AND phase<>'closed')"""
        ).fetchone()
        free = min(
            limits["max_bytes"] - usage["used"],
            budget["quota_bytes"] - project_storage_used(conn, project),
        )
        return dict(
            maxFileBytes=self.cap,
            partBytes=PART,
            maxParts=MAX_PARTS,
            availableBytes=max(0, int(free)),
            availableUploads=max(0, limits["max_active"] - usage["active"]),
        )

    def check_available(self, tenant):
        if self.monitored:
            from .user_upload_maintenance import check_deployment

            check_deployment(self.db, tenant, self.provider)

    def begin(self, user, project, key, data):
        self.check_available(user.tenant_id)
        name, size = data.get("name"), data.get("sizeBytes")
        if (
            set(data) != {"name", "sizeBytes"}
            or not isinstance(name, str)
            or not name.strip()
            or name in (".", "..")
            or any(c in "/\\:" or unicodedata.category(c).startswith("C") for c in name)
            or len(name.encode()) > 255
            or type(size) is not int
            or size < 1
        ):
            raise DomainError("VAL-0003", "Invalid file metadata", 422)
        with self.db.transaction(user.tenant_id) as conn:
            self.authorize(conn, user, project)
            limits = self.limits(conn, project, user.tenant_id)
            scope = user.tenant_id, project, user.subject_id, key
            row = conn.execute(
                """SELECT * FROM inv.user_uploads WHERE tenant_id=%s AND project_id=%s
                AND requester=%s AND request_key=%s""",
                scope,
            ).fetchone()
            if row:
                if (name, size) != (row["name"], row["size_bytes"]):
                    raise conflict()
                return row
            if size > self.cap:
                raise DomainError("VAL-0003", "File exceeds measured limit", 413)
            if size > limits["availableBytes"] or not limits["availableUploads"]:
                raise DomainError("RES-0001", "Upload budget exhausted")
            return conn.execute(
                """INSERT INTO inv.user_uploads
                (tenant_id,project_id,requester,request_key,name,size_bytes)
                VALUES(%s,%s,%s,%s,%s,%s) RETURNING *""",
                (*scope, name, size),
            ).fetchone()

    def lock(self, conn, user, project, uid):
        self.authorize(conn, user, project)
        row = conn.execute(
            """SELECT *,expires_at<=clock_timestamp() AS overdue FROM inv.user_uploads
            WHERE tenant_id=%s AND project_id=%s AND requester=%s AND upload_id=%s FOR UPDATE""",
            (user.tenant_id, project, user.subject_id, uid),
        ).fetchone()
        if not row:
            raise missing()
        if row["overdue"] and row["state"] in ("uploading", "verifying"):
            conn.execute("UPDATE inv.user_uploads SET state='expired' WHERE upload_id=%s", (uid,))
            row["state"] = "expired"
        return row

    def put(self, user, project, uid, index, body):
        tenant, digest, attempt = user.tenant_id, sha256(body).hexdigest(), uuid4()
        with self.db.transaction(tenant) as conn:
            row = self.lock(conn, user, project, uid)
            if (
                row["state"] != "uploading"
                or index < 0
                or not body
                or len(body) != min(PART, row["size_bytes"] - index * PART)
            ):
                raise conflict()
            old = conn.execute(
                """SELECT *,ceil(extract(epoch FROM due_at-clock_timestamp()))::int AS retry_seconds
                FROM inv.user_upload_parts WHERE upload_id=%s
                AND part_index=%s AND phase<>'closed'""",
                (uid, index),
            ).fetchone()
            if old:
                if old["content_hash"] != digest:
                    raise conflict()
                if old["phase"] == "linked":
                    return old
                raise PartPending(old["retry_seconds"])
            key = self.provider.locator(tenant, project, "user-parts", attempt)
            part = conn.execute(
                """INSERT INTO inv.user_upload_parts
                (tenant_id,project_id,upload_id,part_index,attempt_id,provider_id,locator,size_bytes,content_hash)
                VALUES(%s,%s,%s,%s,%s,%s,%s,%s,%s) RETURNING *""",
                (
                    tenant,
                    project,
                    uid,
                    index,
                    attempt,
                    self.provider.provider_id,
                    key,
                    len(body),
                    digest,
                ),
            ).fetchone()
        # No database session is held during PUT or the provider's verification GET.
        self.provider.put(key, body, digest, owner=part["owner_tag"])
        with self.db.transaction(tenant) as conn:
            if (
                self.lock(conn, user, project, uid)["state"] != "uploading"
                or not conn.execute(
                    """UPDATE inv.user_upload_parts SET phase='linked' WHERE attempt_id=%s
                AND phase='pending' AND due_at>clock_timestamp()""",
                    (attempt,),
                ).rowcount
            ):
                raise conflict()
        return part

    def transition(self, user, project, uid, cancel=False):
        with self.db.transaction(user.tenant_id) as conn:
            row = self.lock(conn, user, project, uid)
            state = row["state"]
            if cancel and state in ("uploading", "verifying"):
                state = "cancelled"
            elif not cancel and state == "uploading":
                manifest(conn, row)
                state = "verifying"
            elif state not in (("cancelled",) if cancel else ("ready", "verifying")):
                raise conflict()
            if state != row["state"]:
                conn.execute(
                    "UPDATE inv.user_uploads SET state=%s WHERE upload_id=%s", (state, uid)
                )
            return state

    def verify(self, user, project, uid):
        try:
            self._verify(user, project, uid)
        except DomainError as error:
            if error.status != 403:
                raise
            # Permission can disappear before a durable verifier even claims the row.
            with self.db.transaction(user.tenant_id) as conn:
                conn.execute("""UPDATE inv.user_uploads SET state='failed'
                    WHERE upload_id=%s AND project_id=%s AND requester=%s AND state='verifying'""",
                    (uid, project, user.subject_id))

    def _verify(self, user, project, uid):
        tenant, claim = user.tenant_id, uuid4()
        with self.db.transaction(tenant) as conn:
            row = self.lock(conn, user, project, uid)
            if (
                row["state"] != "verifying"
                or not conn.execute(
                    """UPDATE inv.user_uploads
                SET claim=%s,lease_until=clock_timestamp()+interval '2 minutes',verified_bytes=0
                WHERE upload_id=%s AND (lease_until IS NULL OR lease_until<=clock_timestamp())""",
                    (claim, uid),
                ).rowcount
            ):
                return
            parts = manifest(conn, row)
        digest, total = sha256(), 0
        try:
            for body in chunks(self.stores, parts, row["size_bytes"], None):
                total += len(body)
                digest.update(body)
                with self.db.transaction(tenant) as conn:
                    current = self.lock(conn, user, project, uid)
                    if current["state"] != "verifying" or current["claim"] != claim:
                        return
                    conn.execute(
                        """UPDATE inv.user_uploads SET verified_bytes=%s,
                         lease_until=clock_timestamp()+interval '2 minutes' WHERE upload_id=%s""",
                        (total, uid),
                    )
            with self.db.transaction(tenant) as conn:
                current = self.lock(conn, user, project, uid)
                if current["state"] == "verifying" and current["claim"] == claim:
                    conn.execute(
                        """UPDATE inv.user_uploads SET state='ready',content_hash=%s
                        WHERE upload_id=%s AND expires_at>clock_timestamp()""",
                        (digest.hexdigest(), uid),
                    )
        except (DomainError, FileNotFoundError) as error:
            permanent = isinstance(error, DomainError) and (
                error.code in {"VERIFY-0010", "STORE-0003"} or error.status == 403
            )
            with self.db.transaction(tenant) as conn:
                conn.execute(
                    """UPDATE inv.user_uploads SET state=%s,claim=NULL,
                    lease_until=clock_timestamp()+interval '30 seconds' WHERE upload_id=%s
                    AND state='verifying' AND claim=%s""",
                    ("failed" if permanent else "verifying", uid, claim),
                )
