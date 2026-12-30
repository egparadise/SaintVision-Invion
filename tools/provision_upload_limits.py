"""Inspect and apply tenant upload capacity with the installation operator."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import sys
from uuid import UUID

import psycopg

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from saintvision.ids import new_id  # noqa: E402

ACTION = "storage.upload_limits.provision"


class Refused(ValueError):
    pass


def _plan(conn, tenant, size, active, lock):
    conn.execute("SELECT set_config('inv.tenant_id',%s,true)", (tenant,))
    if lock:
        # Same admission mutex as Uploads.limits, including first-row creation.
        conn.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s,84))", (tenant,))
    if not conn.execute("SELECT 1 FROM inv.tenants WHERE tenant_id=%s", (tenant,)).fetchone():
        raise Refused("UNKNOWN_TENANT")
    if not conn.execute("SELECT pg_has_role(current_user,'inv_app','SET')").fetchone()[0]:
        raise Refused("AUDIT_ROLE_MISSING")
    old = conn.execute("SELECT max_bytes,max_active FROM inv.user_upload_limits WHERE tenant_id=%s"
                       + (" FOR UPDATE" if lock else ""), (tenant,)).fetchone()
    if lock:
        # Parent locks also prevent new child references during the recount.
        conn.execute("SELECT upload_id FROM inv.user_uploads WHERE tenant_id=%s ORDER BY upload_id FOR UPDATE",
                     (tenant,))
        conn.execute("SELECT attempt_id FROM inv.user_upload_parts WHERE tenant_id=%s ORDER BY attempt_id FOR UPDATE",
                     (tenant,))
    count, used = conn.execute("""
        SELECT count(*) FILTER (WHERE state IN ('uploading','verifying')),coalesce(sum(size_bytes),0)
        FROM inv.user_uploads u WHERE tenant_id=%s AND
        (state IN ('uploading','verifying','ready') OR EXISTS (
            SELECT FROM inv.user_upload_parts p WHERE p.tenant_id=u.tenant_id
            AND p.upload_id=u.upload_id AND p.phase<>'closed'))
    """, (tenant,)).fetchone()
    active = active if active is not None else old[1] if old else 1
    size = size if size is not None else old[0] if old else 2**30
    if type(active) is not int or not 1 <= active <= 1000 or type(size) is not int or not 0 <= size < 2**53:
        raise Refused("INVALID_LIMIT")
    before = dict(maxBytes=old[0], maxActive=old[1]) if old else None
    after = dict(maxBytes=size, maxActive=active)
    plan = dict(before=before, after=after, usedBytes=int(used), active=count)
    token = hashlib.sha256(json.dumps([tenant, plan], sort_keys=True).encode()).hexdigest()[:24]
    return dict(plan, confirm=token if before != after else None, blocked=size < used or active < count)


def provision(conn, tenant, *, size=None, active=None, apply=False, confirm=None, reason=None):
    tenant = str(UUID(str(tenant)))
    with conn.transaction():
        if not apply:
            conn.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
        conn.execute("SET LOCAL lock_timeout='5s'")
        plan = _plan(conn, tenant, size, active, apply)
        if not apply:
            return plan
        if not isinstance(reason, str) or not 1 <= len(reason.strip()) <= 300 or not reason.isprintable():
            raise Refused("REASON_REQUIRED")
        if plan["blocked"]:
            raise Refused("BELOW_USAGE")
        if plan["before"] == plan["after"]:
            return dict(plan, applied=False)
        if plan["confirm"] != confirm:
            raise Refused("CHECK_AGAIN")
        values = plan["after"]
        conn.execute("""INSERT INTO inv.user_upload_limits(tenant_id,max_bytes,max_active) VALUES(%s,%s,%s)
                     ON CONFLICT(tenant_id) DO UPDATE SET max_bytes=excluded.max_bytes,max_active=excluded.max_active""",
                     (tenant, values["maxBytes"], values["maxActive"]))
        operator = conn.execute("SELECT session_user::text").fetchone()[0]
        detail = dict(before=plan["before"], after=values, reason=reason.strip())
        conn.execute("SET LOCAL ROLE inv_app")
        conn.execute("""INSERT INTO public.audit_events(event_id,occurred_at,tenant_id,actor_type,actor_id,
                     action,outcome,target_type,detail)
                     VALUES(%s,clock_timestamp(),%s,'system',%s,%s,'allow','upload_limits',%s::jsonb)""",
                     (new_id("audit_event"), tenant, operator, ACTION, json.dumps(detail)))
        conn.execute("RESET ROLE")
        return dict(plan, applied=True)


class Parser(argparse.ArgumentParser):
    def error(self, message):
        raise Refused("INVALID_INPUT")


def main(argv=None):
    parser = Parser(description=__doc__, allow_abbrev=False)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--check", action="store_true")
    mode.add_argument("--apply", action="store_true")
    parser.add_argument("--tenant", required=True)
    parser.add_argument("--max-bytes", type=int)
    parser.add_argument("--max-active", type=int)
    parser.add_argument("--confirm")
    parser.add_argument("--reason")
    try:
        args = parser.parse_args(argv)
        if not os.environ.get("INV_PROVISION_DSN"):
            raise Refused("DSN_REQUIRED")
        with psycopg.connect(os.environ["INV_PROVISION_DSN"], autocommit=True) as conn:
            result = provision(conn, args.tenant, size=args.max_bytes, active=args.max_active,
                               apply=args.apply, confirm=args.confirm, reason=args.reason)
        print(json.dumps(result))
        return int(result["blocked"])
    except Refused as exc:
        print(json.dumps({"refused": str(exc)}))
    except (psycopg.Error, ValueError, OSError):
        print('{"refused":"CHECK_CONNECTION_AND_INPUT"}')
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
