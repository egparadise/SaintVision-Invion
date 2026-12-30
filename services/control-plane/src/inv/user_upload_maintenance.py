"""Bounded maintenance batches for one tenant. Re-run even after a clean result."""

from hashlib import sha256
from types import SimpleNamespace

from . import part_authority
from .user_uploads import checked_key


def check_deployment(db, tenant, provider):
    from .user_uploads import unavailable

    if not provider:
        raise unavailable()
    part_authority.require_exclusive_writer(provider)
    with db.transaction(tenant) as conn:
        if not conn.execute(
            """SELECT 1 FROM inv.user_upload_limits WHERE tenant_id=%s AND maintenance_provider=%s
            AND maintenance_at BETWEEN clock_timestamp()-interval '3 minutes' AND clock_timestamp()""",
            (tenant, provider.provider_id),
        ).fetchone():
            raise unavailable()


def run_scheduled(service, tenant):
    part_authority.require_exclusive_writer(service.provider)
    result = maintain(service, tenant)
    if not result["errors"]:
        part_authority.require_exclusive_writer(service.provider)
        with service.db.transaction(tenant) as conn:
            if not conn.execute(
                """UPDATE inv.user_upload_limits SET maintenance_at=clock_timestamp(),
                   maintenance_provider=%s WHERE tenant_id=%s""",
                (service.provider.provider_id, tenant),
            ).rowcount:
                raise ValueError("Missing tenant upload limits")
    return result


def reconcile(service, tenant, uid, attempt):
    provider = service.provider
    with service.db.transaction(tenant) as conn:
        # All mutation paths lock the upload before its attempts.
        upload = conn.execute(
            """SELECT state FROM inv.user_uploads
            WHERE upload_id=%s FOR UPDATE SKIP LOCKED""",
            (uid,),
        ).fetchone()
        if not upload:
            return
        row = conn.execute(
            """SELECT * FROM inv.user_upload_parts WHERE upload_id=%s AND attempt_id=%s
            AND due_at<=clock_timestamp() FOR UPDATE SKIP LOCKED""",
            (uid, attempt),
        ).fetchone()
        if not row:
            return
        phase = row["phase"]
        if phase == "linked" and upload["state"] not in ("expired", "failed", "cancelled"):
            return
        if phase in ("pending", "linked"):
            conn.execute(
                """UPDATE inv.user_upload_parts SET phase='failed'
                WHERE attempt_id=%s""",
                (attempt,),
            )
        key = checked_key(provider, row)
        if phase == "closed" and not provider.exists(key):
            conn.execute(
                """UPDATE inv.user_upload_parts SET due_at=clock_timestamp()+interval '1 hour'
                WHERE attempt_id=%s""",
                (attempt,),
            )
            return
        part_authority.require_exclusive_writer(provider)
        try:
            observed = provider._read(key)
        except FileNotFoundError:
            next_phase = "closed" if phase in ("recheck", "closed") else "recheck"
        else:
            if (
                observed.headers.get("x-amz-meta-part-owner") != str(row["owner_tag"])
                or observed.headers.get("x-amz-meta-content-sha256")
                != sha256(observed.body).hexdigest()
            ):
                raise ValueError("Unverified part ownership")
            part_authority.require_exclusive_writer(provider)
            provider.delete(key)
            next_phase = "closed" if phase == "closed" else "recheck"
        conn.execute(
            """UPDATE inv.user_upload_parts SET phase=%s,due_at=clock_timestamp()+interval '2 minutes'
            WHERE attempt_id=%s""",
            (next_phase, attempt),
        )


def maintain(service, tenant):
    with service.db.transaction(tenant) as conn:
        conn.execute(
            """UPDATE inv.user_uploads SET state='expired' WHERE state IN ('uploading','verifying')
            AND expires_at<=clock_timestamp()"""
        )
        queue = conn.execute("""SELECT upload_id,requester,project_id FROM inv.user_uploads
            WHERE state='verifying' AND (lease_until IS NULL OR lease_until<=clock_timestamp())
            ORDER BY expires_at LIMIT 10""").fetchall()
        garbage = conn.execute("""SELECT p.upload_id,p.attempt_id FROM inv.user_upload_parts p
            JOIN inv.user_uploads u USING(upload_id) WHERE p.due_at<=clock_timestamp()
            AND (p.phase<>'linked' OR u.state IN ('failed','expired','cancelled'))
            ORDER BY p.due_at LIMIT 100""").fetchall()
    errors = 0
    for row in queue:
        try:
            service.verify(
                SimpleNamespace(tenant_id=tenant, subject_id=row["requester"]),
                row["project_id"],
                row["upload_id"],
            )
        except Exception:
            errors += 1
    for p in garbage:
        try:
            reconcile(service, tenant, p["upload_id"], p["attempt_id"])
        except Exception:
            errors += 1
            # Defer blocked attempts to avoid starving the remainder of the queue.
            with service.db.transaction(tenant) as conn:
                conn.execute(
                    """SELECT FROM inv.user_uploads WHERE upload_id=%s FOR UPDATE""",
                    (p["upload_id"],),
                )
                conn.execute(
                    """UPDATE inv.user_upload_parts SET due_at=clock_timestamp()+interval '2 minutes'
                    WHERE attempt_id=%s AND due_at<=clock_timestamp()""",
                    (p["attempt_id"],),
                )
    with service.db.transaction(tenant) as conn:
        counts = conn.execute("""SELECT count(*) FILTER (WHERE p.phase<>'closed' AND
            (p.phase<>'linked' OR u.state IN ('failed','expired','cancelled'))) pending,
            count(*) FILTER (WHERE p.phase='closed' AND p.due_at<=clock_timestamp()) due
            FROM inv.user_upload_parts p JOIN inv.user_uploads u USING(upload_id)""").fetchone()
        verifying = conn.execute(
            "SELECT count(*) n FROM inv.user_uploads WHERE state='verifying'"
        ).fetchone()["n"]
    return dict(pending=counts["pending"], due=counts["due"], verifying=verifying, errors=errors)
