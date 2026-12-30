"""Read-only check before an upgrade: do the roles that pending migrations create already exist?

Roles belong to the whole server. A role of the same name may belong to another database or
person, and some published migrations would change it. Run this right before
``alembic upgrade head`` with the same INV_MIGRATION_DSN:

    python tools/check_migration_roles.py

The role names come from the SQL that Alembic renders for the pending revisions, never from a
list in this file. A role that does not exist yet is fine. One that exists is accepted only if

* its attributes are the ones the migration asks for and it has no settings of its own,
* it is not a member of another role,
* every member is a login that neither inherits its rights nor has the ADMIN option, and
* it owns nothing in any database of the server.

Exit 0: the upgrade may start. Exit 1: at least one role differs; everything found is printed.
Exit 2: nothing could be judged. The check never changes anything.
"""

from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import re
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[1]
STATEMENT = re.compile(r"\b(CREATE|ALTER|DROP)\s+(?:ROLE|USER|GROUP)\s+(?!MAPPING\b)([^\s;]+)([^;]*)", re.I)
NAME = re.compile(r"[a-z_][a-z0-9_]{0,62}")
# PostgreSQL's defaults for CREATE ROLE, by option name.
DEFAULTS = {"LOGIN": False, "SUPERUSER": False, "INHERIT": True, "CREATEROLE": False,
            "CREATEDB": False, "REPLICATION": False, "BYPASSRLS": False}
ROLES = """
SELECT r.oid, r.rolname::text AS name, r.rolcanlogin AS "LOGIN", r.rolsuper AS "SUPERUSER",
       r.rolinherit AS "INHERIT", r.rolcreaterole AS "CREATEROLE", r.rolcreatedb AS "CREATEDB",
       r.rolreplication AS "REPLICATION", r.rolbypassrls AS "BYPASSRLS",
       EXISTS (SELECT FROM pg_catalog.pg_db_role_setting s WHERE s.setrole=r.oid) AS settings,
       ARRAY(SELECT p.rolname::text FROM pg_catalog.pg_auth_members m
             JOIN pg_catalog.pg_roles p ON p.oid=m.roleid WHERE m.member=r.oid ORDER BY 1) AS parents
FROM pg_catalog.pg_roles r WHERE r.rolname=ANY(%s) ORDER BY 2
"""
MEMBERS = """
SELECT p.rolname::text AS member, p.rolcanlogin AS login, m.inherit_option AS inherits, m.admin_option AS admin
FROM pg_catalog.pg_auth_members m JOIN pg_catalog.pg_roles p ON p.oid=m.member
WHERE m.roleid=%s ORDER BY 1, 3, 4
"""
# Shared objects, such as a database, have no database of their own.
OWNED = """
SELECT coalesce(d.datname::text, '(server)') AS database, s.classid::pg_catalog.regclass::text AS catalogue,
       count(*) AS objects
FROM pg_catalog.pg_shdepend s LEFT JOIN pg_catalog.pg_database d ON d.oid=s.dbid
WHERE s.refclassid='pg_catalog.pg_authid'::pg_catalog.regclass AND s.refobjid=%s AND s.deptype='o'
GROUP BY 1, 2 ORDER BY 1, 2
"""


class Unavailable(RuntimeError):
    """Nothing could be judged. The message holds no connection detail."""


def declared_roles(script: str) -> dict[str, dict[str, bool]]:
    """Role -> the attributes the rendered SQL asks for. Unreadable role SQL is an error."""
    found: dict[str, dict[str, bool]] = {}
    for verb, name, options in STATEMENT.findall(script):
        name = name.strip('"')
        if not NAME.fullmatch(name) or verb.upper() == "DROP":
            raise Unavailable("a pending migration changes a role in a way this check cannot read")
        wanted = found.setdefault(name, dict(DEFAULTS))
        for word in re.findall(r"[A-Z]+", options.split("$")[0].upper()):
            key = word if word in DEFAULTS else word.removeprefix("NO")
            if key in DEFAULTS:
                wanted[key] = word == key
    return found


def rendered(current: str) -> str:
    """The SQL of every revision after ``current``. This needs no database."""
    environment = {**os.environ, "INV_MIGRATION_DSN": "postgresql+psycopg://offline@127.0.0.1/offline"}
    done = subprocess.run([sys.executable, "-m", "alembic", "upgrade", f"{current}:head", "--sql"], cwd=ROOT,
                          env=environment, check=False, capture_output=True, encoding="utf-8", timeout=120)
    if done.returncode:
        raise Unavailable("the pending migrations could not be rendered; is the database revision known here?")
    return done.stdout


def current_revision(conn) -> str:
    if conn.execute("SELECT pg_catalog.to_regclass('public.alembic_version') IS NULL AS absent").fetchone()["absent"]:
        return "base"
    rows = [row["version_num"] for row in conn.execute("SELECT version_num FROM public.alembic_version")]
    if len(rows) != 1 or not re.fullmatch(r"[A-Za-z0-9_]+", rows[0]):
        raise Unavailable("the database does not have exactly one migration revision")
    return rows[0]


def problems(role: dict, wanted: dict[str, bool]) -> list[str]:
    checks = {
        "attributes_differ": any(role[key] != value for key, value in wanted.items()),
        "has_own_settings": role["settings"],
        "member_of_another_role": bool(role["parents"]),
        "unexpected_member": any(not m["login"] or m["inherits"] or m["admin"] for m in role["members"]),
        "owns_objects": bool(role["owns"]),
    }
    return [name for name, failed in checks.items() if failed]


def check(dsn: str) -> dict:
    import psycopg
    from psycopg.rows import dict_row

    try:
        with psycopg.connect(re.sub(r"^postgresql\+\w+://", "postgresql://", dsn), row_factory=dict_row) as conn:
            conn.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
            conn.execute("SET LOCAL search_path=pg_catalog")
            conn.execute("SET LOCAL statement_timeout='10s'")
            current = current_revision(conn)
            wanted = declared_roles(rendered(current))
            existing = conn.execute(ROLES, (sorted(wanted),)).fetchall()
            for role in existing:
                oid = role.pop("oid")
                role["members"] = conn.execute(MEMBERS, (oid,)).fetchall()
                role["owns"] = conn.execute(OWNED, (oid,)).fetchall()
    except psycopg.Error as error:
        raise Unavailable(f"the database could not be read (SQLSTATE {error.sqlstate})") from None
    for role in existing:
        role["expected"] = wanted[role["name"]]
        role["problems"] = problems(role, role["expected"])
    names = {role["name"] for role in existing}
    return {"scope": "read-only-role-check-before-upgrade", "revision": current, "pendingRoles": sorted(wanted),
            "absent": sorted(set(wanted) - names), "existing": existing,
            "ready": not any(role["problems"] for role in existing)}


def require_ready(dsn: str) -> None:
    """For the upgrade tools: stop before the first migration."""
    report = check(dsn)
    if not report["ready"]:
        found = "; ".join(f"{r['name']}: {', '.join(r['problems'])}" for r in report["existing"] if r["problems"])
        raise ValueError(f"existing roles differ from the pending migrations ({found}); "
                         "nothing was changed, see tools/check_migration_roles.py")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--dsn-env", default="INV_MIGRATION_DSN", help="environment variable that holds the DSN")
    args = parser.parse_args(argv)
    try:
        dsn = os.environ.get(args.dsn_env)
        if not dsn:
            raise Unavailable(f"{args.dsn_env} is not set")
        report = check(dsn)
    except (Unavailable, subprocess.TimeoutExpired) as error:
        reason = str(error) if isinstance(error, Unavailable) else "rendering the migrations took too long"
        print(json.dumps({"ready": False, "unavailable": reason}, ensure_ascii=False))
        return 2
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0 if report["ready"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
