"""Install or retire the dedicated PC3 stop-permit login (PostgreSQL 16)."""
import argparse
import ctypes
import hashlib
import json
import os
from pathlib import Path
import secrets
import stat
import sys
import tempfile

import psycopg
from psycopg import sql
from psycopg.conninfo import conninfo_to_dict, make_conninfo

from node_transition_approval import secure


def require(ok):
    if not ok:
        raise ValueError("installation refused")


def digest(data):
    return hashlib.sha256(json.dumps(data, sort_keys=True).encode()).hexdigest()


def read_file(path):
    secure(path.parent)
    require(path.parent.stat().st_mode & 0o077 == 0 and ".." not in path.parts)
    try:
        info = path.lstat()
    except FileNotFoundError:
        return None
    require(stat.S_ISREG(info.st_mode) and info.st_uid == 0 and info.st_nlink == 1
            and stat.S_IMODE(info.st_mode) == 0o600 and 0 < info.st_size <= 4096)
    return path.read_text(encoding="utf-8").strip()


def publish(path, dsn):
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as stream:
        tmp = Path(stream.name)
        try:
            stream.write(dsn.encode() + b"\n")
            stream.flush()
            os.fsync(stream.fileno())
            rename = ctypes.CDLL(None).renameat2
            require(rename(-100, os.fsencode(tmp), -100, os.fsencode(path), 1) == 0)
        finally:
            tmp.unlink(missing_ok=True)
    fd = os.open(path.parent, os.O_DIRECTORY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def inspect_role(db, worker, tag):
    row = db.execute("""SELECT oid,rolcanlogin,shobj_description(oid,'pg_authid'),
        NOT (rolinherit OR rolsuper OR rolcreatedb OR rolcreaterole OR rolreplication OR rolbypassrls)
        AND rolconnlimit=1 AND rolvaliduntil IS NULL AND NOT EXISTS (SELECT 1 FROM pg_db_role_setting WHERE setrole=pg_authid.oid),
        rolpassword IS NULL, rolpassword LIKE 'SCRAM-SHA-256$%%'
        FROM pg_authid WHERE rolname=%s""", (worker,)).fetchone()
    if not row:
        return "absent", None
    oid, active, comment, safe, empty, scram = row
    require(tag and tag == comment and safe and (scram if active else empty))
    grants = db.execute("""SELECT r.rolname,a.admin_option,a.inherit_option,a.set_option
        FROM pg_auth_members a JOIN pg_roles r ON r.oid=a.roleid
        WHERE a.member=%s OR a.roleid=%s ORDER BY r.rolname COLLATE "C" """, (oid, oid)).fetchall()
    require(grants == ([("inv_kernel", False, True, False),
                        ("inv_renewal_worker", False, False, True)] if active else []))
    return ("active" if active else "retired"), oid


def probe(dsn, worker, oid, database):
    with psycopg.connect(dsn, connect_timeout=5) as conn:
        require(conn.execute("""SELECT current_user=session_user AND session_user=%s
            AND (session_user::regrole)::oid=%s AND current_database()=%s
            AND pg_has_role('inv_kernel','USAGE') AND NOT pg_has_role('inv_renewal_worker','USAGE')
            AND pg_has_role('inv_renewal_worker','SET')""", (worker, oid, database)).fetchone()[0])
        conn.execute("SET LOCAL ROLE inv_renewal_worker")
        conn.execute("SELECT attempt_id FROM inv.node_renewal_scopes LIMIT 0")


def provision(args):
    path = args.dsn_file
    require(os.geteuid() == 0 and args.apply == bool(args.confirm and args.reason))
    admin = os.environ["INV_PROVISION_DSN"]
    with psycopg.connect(admin, connect_timeout=5) as db:
        if args.check:
            db.execute("SET TRANSACTION READ ONLY")
        db.execute("SET LOCAL search_path=pg_catalog")
        db.execute("SET LOCAL lock_timeout='5s'")
        system, database, dbid, actor = db.execute("""SELECT system_identifier,current_database(),
            d.oid,session_user FROM pg_control_system(),pg_database d,pg_roles r
            WHERE d.datname=current_database() AND r.rolname=session_user AND current_user=session_user
            AND r.rolsuper AND to_regclass('inv.node_renewal_scopes') IS NOT NULL
            AND to_regrole('inv_renewal_worker') IS NOT NULL AND to_regrole('inv_kernel') IS NOT NULL""").fetchone()
        worker = "sv_stop_" + digest([system, dbid, str(path)])[:24]
        require(db.execute("SELECT pg_try_advisory_xact_lock(hashtextextended(%s,0))",
                           (worker,)).fetchone()[0])
        # Copy only endpoint parameters, never installer credentials or session options.
        endpoint = {k: v for k, v in conninfo_to_dict(admin).items()
                    if k in ("sslmode", "sslrootcert", "channel_binding", "gssencmode")}
        endpoint.update(host=db.info.host, port=str(db.info.port), dbname=database, user=worker)
        dsn = read_file(path)
        if dsn is not None:
            fields = conninfo_to_dict(dsn)
            password = fields.pop("password")
            require(fields == endpoint and len(password) == 64 and bytes.fromhex(password))
        tag = "stop-permit/v1 " + digest(dsn) if dsn else None
        status, oid = inspect_role(db, worker, tag)
        creating = args.action == "create"
        require(status != ("retired" if creating else "absent"))
        if not creating and status == "active":
            db.execute("LOCK TABLE inv.node_renewal_scopes, inv.node_renewal_fences IN SHARE MODE"
                       if args.apply else "SELECT 1")
            require(not db.execute("""SELECT 1 FROM inv.node_renewal_scopes s
                LEFT JOIN inv.node_renewal_fences f USING(attempt_id)
                WHERE s.worker_oid=%s AND (f.phase IS NULL OR f.phase IN ('waiting','restarting'))
                LIMIT 1""", (oid,)).fetchone())
            require(not db.execute("SELECT 1 FROM pg_stat_activity WHERE usesysid=%s", (oid,)).fetchone())
        plan = dict(action=args.action, database=database, worker=worker, state=status,
                    target=str(path), connectionLimit=1, fileExists=dsn is not None)
        token = digest([plan, actor, system, dbid, oid, tag, endpoint])[:24]
        if args.check:
            if creating and status == "active":
                probe(dsn, worker, oid, database)
            return dict(plan, confirm=token)
        require(secrets.compare_digest(token, args.confirm))
        role = sql.Identifier(worker)
        if status == "absent":
            if not dsn:
                password = secrets.token_hex(32)
                dsn = make_conninfo(**endpoint, password=password)
                publish(path, dsn)
                tag = "stop-permit/v1 " + digest(dsn)
            verifier = db.pgconn.encrypt_password(password.encode(), worker.encode(), b"scram-sha-256")
            db.execute(sql.SQL("CREATE ROLE {} LOGIN NOINHERIT CONNECTION LIMIT 1 PASSWORD {}")
                       .format(role, sql.Literal(verifier.decode())))
            db.execute(sql.SQL("COMMENT ON ROLE {} IS {}").format(role, sql.Literal(tag)))
            db.execute(sql.SQL("GRANT inv_kernel TO {} WITH INHERIT TRUE, SET FALSE").format(role))
            db.execute(sql.SQL("GRANT inv_renewal_worker TO {} WITH INHERIT FALSE, SET TRUE").format(role))
        elif not creating and status == "active":
            db.execute(sql.SQL("ALTER ROLE {} NOLOGIN PASSWORD NULL").format(role))
            db.execute(sql.SQL("REVOKE inv_kernel,inv_renewal_worker FROM {}").format(role))
        after, oid = inspect_role(db, worker, tag)
        require(after == ("active" if creating else "retired"))
    if creating:
        probe(dsn, worker, oid, database)
    return dict(plan, state=after, applied=True, reason=args.reason)


def main():
    parser = argparse.ArgumentParser(allow_abbrev=False)
    parser.add_argument("action", choices=("create", "revoke"))
    parser.add_argument("--dsn-file", required=True, type=Path)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--check", action="store_true")
    mode.add_argument("--apply", action="store_true")
    parser.add_argument("--confirm")
    parser.add_argument("--reason", choices=("renew", "retire"))
    args = parser.parse_args()
    try:
        require((args.check and args.confirm is None and args.reason is None)
                or (args.apply and args.reason == ("renew" if args.action == "create" else "retire")))
        print(json.dumps(provision(args), sort_keys=True))
    except Exception:
        sys.exit("Stop login not confirmed. Check the target and repeat --check before continuing.")


if __name__ == "__main__":
    main()
