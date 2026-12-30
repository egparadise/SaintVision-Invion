"""S3 publication. No DB connection is held across PUT or read-back."""

import hashlib
from uuid import uuid4

from .db import BoundDatabase
from .errors import DomainError
from .object_store import PART_BYTES


def committed_key(store, conn, tenant, project, obj, index):
    link = conn.execute(
        """SELECT locator,attempt_id,provider_id FROM inv.storage_part_intents
        WHERE project_id=%s AND object_id=%s AND part_index=%s AND phase='linked'""",
        (project, obj, index),
    ).fetchone()
    if not link:
        return store._part_locator(tenant, project, obj, index)
    return checked_key(store, tenant, project, link)


def checked_key(store, tenant, project, attempt):
    key = store.provider.locator(tenant, project, "part-attempts", attempt["attempt_id"])
    if key != attempt["locator"] or attempt["provider_id"] != store.provider_id:
        raise DomainError("STORE-0001", "Part storage scope differs", 503)
    return key


def publish(store, tenant, project, obj, index, body, digest, authorize):
    if isinstance(store.db, BoundDatabase):
        raise DomainError("STORE-0001", "Part publication requires separate transactions", 503)
    attempt = uuid4()
    key = store.provider.locator(tenant, project, "part-attempts", attempt)

    def validate(conn):
        if authorize is not None:
            authorize(conn)
        row = store._row(conn, project, obj)
        store._writer(row)
        if row["state"] != "uploading" or len(body) != min(
            PART_BYTES, row["size_bytes"] - index * PART_BYTES
        ):
            raise DomainError("STORE-0005", "Upload part does not fit current manifest")
        prior = conn.execute(
            """SELECT content_hash FROM inv.storage_parts
            WHERE project_id=%s AND object_id=%s AND part_index=%s""",
            (project, obj, index),
        ).fetchone()
        if prior:
            if prior["content_hash"] != digest:
                raise DomainError("IDEM-0001", "Upload part already has different bytes")
            return committed_key(store, conn, tenant, project, obj, index)

    with store.db.transaction(tenant) as conn:
        existing = validate(conn)
        if not existing:
            tag = conn.execute(
                """INSERT INTO inv.storage_part_intents
                (tenant_id,project_id,object_id,part_index,attempt_id,provider_id,locator,content_hash,size_bytes)
                VALUES(%s,%s,%s,%s,%s,%s,%s,%s,%s) RETURNING owner_tag""",
                (tenant, project, obj, index, attempt, store.provider_id, key, digest, len(body)),
            ).fetchone()["owner_tag"]
    if existing:
        store.provider.get(existing, digest, len(body))
        return digest
    try:
        store.provider.put(key, body, digest, owner=tag)
        with store.db.transaction(tenant) as conn:
            winner = validate(conn)
            if not winner:
                conn.execute(
                    "INSERT INTO inv.storage_parts VALUES(%s,%s,%s,%s,%s,%s)",
                    (tenant, project, obj, index, digest, len(body)),
                )
                if not conn.execute(
                    """UPDATE inv.storage_part_intents SET phase='linked'
                    WHERE attempt_id=%s AND phase='pending' AND due_at>clock_timestamp()""",
                    (attempt,),
                ).rowcount:
                    raise DomainError("STORE-0005", "Part attempt expired")
        if winner:
            store.provider.get(winner, digest, len(body))
    except Exception:
        _reject(store, tenant, attempt)
        raise
    if winner:
        _reject(store, tenant, attempt)
    return digest


def _reject(store, tenant, attempt):
    try:
        with store.db.transaction(tenant) as conn:
            conn.execute(
                """UPDATE inv.storage_part_intents SET phase='failed'
                WHERE attempt_id=%s AND phase='pending'""", (attempt,),
            )
        reconcile(store, tenant, attempt)
    except Exception:
        # A lost commit reply can also mean 'linked'. Never delete on that basis.
        # The durable queue is retried by the operator outside the failing request.
        return


def reconcile(store, tenant, attempt):
    with store.db.transaction(tenant) as conn:
        row = conn.execute(
            """SELECT * FROM inv.storage_part_intents WHERE attempt_id=%s
            AND phase IN ('pending','failed','recheck') AND due_at<=clock_timestamp()
            FOR UPDATE SKIP LOCKED""", (attempt,),
        ).fetchone()
        if not row:
            return False
        if row["phase"] == "pending":
            conn.execute(
                "UPDATE inv.storage_part_intents SET phase='failed' WHERE attempt_id=%s",
                (attempt,),
            )
        key = checked_key(store, tenant, row["project_id"], row)
        from .part_authority import require_exclusive_writer

        require_exclusive_writer(store.provider)
        try:
            observed = store.provider._read(key)
        except FileNotFoundError:
            next_phase = "closed" if row["phase"] == "recheck" else "recheck"
        else:
            if (observed.headers.get("x-amz-meta-part-owner") != str(row["owner_tag"])
                    or observed.headers.get("x-amz-meta-content-sha256")
                    != hashlib.sha256(observed.body).hexdigest()):
                return False
            # The intent lock excludes publication. The unique address is never
            # reused, even after GC. A linked intent has no outgoing transition.
            require_exclusive_writer(store.provider)
            store.provider.delete(key)
            next_phase = "recheck"
        conn.execute(
            "UPDATE inv.storage_part_intents SET phase=%s WHERE attempt_id=%s",
            (next_phase, attempt),
        )
        return True


def _late_arrivals(store, tenant):
    # A client timeout gives no upper bound on remote completion. Revisit every
    # retired address, without listing the bucket or holding a DB connection on HEAD.
    cursor = None
    while True:
        with store.db.transaction(tenant) as conn:
            rows = conn.execute(
                """SELECT project_id,attempt_id,locator,provider_id
                FROM inv.storage_part_intents WHERE provider_id=%s AND phase='closed'
                AND (%s::uuid IS NULL OR attempt_id>%s) ORDER BY attempt_id LIMIT 100""",
                (store.provider_id, cursor, cursor),
            ).fetchall()
        if not rows:
            return
        for row in rows:
            cursor = row["attempt_id"]
            if store.provider.exists(checked_key(store, tenant, row["project_id"], row)):
                yield cursor


def pending(store, tenant, *, retry=False):
    late = 0
    for attempt in _late_arrivals(store, tenant):
        if retry:
            with store.db.transaction(tenant) as conn:
                conn.execute(
                    """UPDATE inv.storage_part_intents SET phase='failed'
                    WHERE attempt_id=%s AND phase='closed'""", (attempt,),
                )
        else:
            late += 1
    with store.db.transaction(tenant) as conn:
        rows = conn.execute(
            """SELECT attempt_id FROM inv.storage_part_intents WHERE provider_id=%s
            AND phase IN ('pending','failed','recheck') AND due_at<=clock_timestamp()
            ORDER BY due_at LIMIT 100""", (store.provider_id,),
        ).fetchall()
    if retry:
        for row in rows:
            try:
                reconcile(store, tenant, row["attempt_id"])
            except Exception:
                continue
    with store.db.transaction(tenant) as conn:
        counts = {row["phase"]: row["n"] for row in conn.execute(
            """SELECT phase,count(*) AS n FROM inv.storage_part_intents
            WHERE provider_id=%s AND phase IN ('pending','failed','recheck') GROUP BY phase""",
            (store.provider_id,),
        )}
    if late:
        counts["late"] = late
    return counts
