"""Read-only check before an upgrade: do the roles that pending migrations create already exist?

Roles belong to the whole server. A role of the same name may belong to another database or
person, and some published migrations would change it. Run this right before
``alembic upgrade head`` with the same INV_MIGRATION_DSN:

    python tools/check_migration_roles.py

The role names come from the SQL that Alembic renders for the pending revisions, never from a
list in this file. A role that does not exist yet is fine. One that exists is accepted only if

* its attributes are the ones the migration asks for and it has no settings of its own,
* it is not a member of another role,
* every member is a login that you name with ``--allow-member ROLE=LOGIN``, may only
  ``SET ROLE`` to it, and neither inherits its rights nor has the ADMIN option, and
* it owns nothing and holds no right or policy in any database or on the server.

Exit 0: the upgrade may start. Exit 1: at least one role differs; everything found is printed.
Exit 2: nothing could be judged, for example because a pending migration builds role SQL whose
name cannot be read. The check never changes anything.

It judges one moment. Do not create, change, grant or drop roles on the server between this
check and the end of the upgrade. The upgrade tools of this repository set
``INV_MIGRATION_CHECK_ROLES=1``: Alembic then repeats the check in the transaction that migrates.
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
COMMENT = re.compile(r"--[^\n]*|/\*.*?\*/", re.S)
SECTION = re.compile(r"^-- Running upgrade .*?-> (\w+).*$", re.M)
# EXECUTE runs SQL text, except in a trigger or a grant; a literal 'execute' is a value.
DYNAMIC = re.compile(r"(?<!')\bEXECUTE\b(?!\s+(?:FUNCTION|PROCEDURE|ON)\b)|\bEXECUTE\b(?!')(?!\s+(?:FUNCTION|PROCEDURE|ON)\b)", re.I)
# One literal that starts with a whole command, is not joined to anything and only fills in identifiers.
READABLE = re.compile(
    r"EXECUTE\s+(?:pg_catalog\.)?format\(\s*(?:'(?P<plain>(?:[^';]|'')*)'|\$(?P<tag>\w*)\$(?P<dollar>[^;$]*)\$(?P=tag)\$)"
    r"(?P<arguments>(?:\s*,\s*[\w.]+(?:\(\))?)*)\s*\)\s*;", re.I)
NOT_A_ROLE = re.compile(r"\s*(?:(?:CREATE|ALTER|DROP)\s+(?:TABLE|POLICY|TRIGGER)\s|(?:GRANT|REVOKE)\s[^%]*\sON\s)", re.I)
#: Statements whose text alone does not say what they change, read by a person in this revision.
#: Compared character by character: a space inside a quoted name can be another object.
REVIEWED = {
    # 0079 lends an existing function owner to the migrating login and takes it back.
    ("0079_fixed_function_search_path", "EXECUTE pg_catalog.format('GRANT %I TO CURRENT_USER', f.owner);"),
    ("0079_fixed_function_search_path", "EXECUTE pg_catalog.format('REVOKE %I FROM CURRENT_USER', borrowed);"),
    # Its kind is FUNCTION or PROCEDURE, taken from pg_proc.prokind.
    ("0079_fixed_function_search_path",
     "EXECUTE pg_catalog.format('ALTER %s %s SET search_path = pg_catalog, pg_temp', f.kind, f.target);"),
}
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
SELECT p.rolname::text AS member, p.rolcanlogin AS login, m.inherit_option AS inherits, m.admin_option AS admin,
       m.set_option AS "set"
FROM pg_catalog.pg_auth_members m JOIN pg_catalog.pg_roles p ON p.oid=m.member
WHERE m.roleid=%s ORDER BY 1, 3, 4, 5
"""
# Shared objects, such as a database, have no database of their own.
USED = """
SELECT coalesce(d.datname::text, '(server)') AS database, s.classid::pg_catalog.regclass::text AS catalogue,
       CASE s.deptype WHEN 'o' THEN 'owner' WHEN 'a' THEN 'right' WHEN 'r' THEN 'policy' ELSE s.deptype::text END AS kind,
       count(*) AS objects
FROM pg_catalog.pg_shdepend s LEFT JOIN pg_catalog.pg_database d ON d.oid=s.dbid
WHERE s.refclassid='pg_catalog.pg_authid'::pg_catalog.regclass AND s.refobjid=%s
GROUP BY 1, 2, 3 ORDER BY 1, 2, 3
"""


class Unavailable(RuntimeError):
    """Nothing could be judged. The message holds no connection detail."""


def unreadable(script: str) -> list[tuple[str, str]]:
    """(revision, statement) of all dynamic SQL that might change a role we cannot name."""
    parts = SECTION.split(script)
    found = []
    for revision, text in zip(["", *parts[1::2]], parts[::2]):
        for start in DYNAMIC.finditer(text):
            whole = READABLE.match(text, start.start())
            body = whole and (whole["plain"] if whole["plain"] is not None else whole["dollar"])
            if body and NOT_A_ROLE.match(body) and not re.search(r"%(?!I)", body):
                continue
            end = text.find(";", start.start())
            statement = text[start.start():end + 1 if end >= 0 else None]
            if (revision, statement) not in REVIEWED:
                found.append((revision, statement))
    return found


def declared_roles(script: str) -> dict[str, dict[str, bool]]:
    """Role -> the attributes the rendered SQL asks for. Unreadable role SQL is an error."""
    # A comment may hide a role statement or look like one. Neither is guessed.
    if STATEMENT.findall(script) != STATEMENT.findall(COMMENT.sub(" ", script)):
        raise Unavailable("a pending migration has role SQL and comments that this check cannot separate")
    unknown = unreadable(script)
    if unknown:
        where = ", ".join(sorted({revision or "?" for revision, _ in unknown}))
        raise Unavailable(f"a pending migration runs SQL text this check cannot read (revision {where})")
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


def problems(role: dict, wanted: dict[str, bool], allowed: frozenset = frozenset()) -> list[str]:
    checks = {
        "attributes_differ": any(role[key] != value for key, value in wanted.items()),
        "has_own_settings": role["settings"],
        "member_of_another_role": bool(role["parents"]),
        "unexpected_member": any(not m["login"] or m["inherits"] or m["admin"] or not m["set"] for m in role["members"]),
        "member_not_named": any((role["name"], m["member"]) not in allowed for m in role["members"]),
        "owns_objects": any(row["kind"] == "owner" for row in role["used"]),
        "has_rights": any(row["kind"] != "owner" for row in role["used"]),
    }
    return [name for name, failed in checks.items() if failed]


def inspect(conn, allowed=()) -> dict:
    """Judge on an open connection. Only reads; the caller owns the transaction."""
    from psycopg.rows import dict_row

    allowed = frozenset(allowed)
    with conn.cursor(row_factory=dict_row) as cursor:
        current = current_revision(cursor)
        wanted = declared_roles(rendered(current))
        existing = cursor.execute(ROLES, (sorted(wanted),)).fetchall()
        for role in existing:
            oid = role.pop("oid")
            role["members"] = cursor.execute(MEMBERS, (oid,)).fetchall()
            role["used"] = cursor.execute(USED, (oid,)).fetchall()
    for role in existing:
        role["expected"] = wanted[role["name"]]
        role["problems"] = problems(role, role["expected"], allowed)
    names = {role["name"] for role in existing}
    return {"scope": "read-only-role-check-before-upgrade", "revision": current, "pendingRoles": sorted(wanted),
            "absent": sorted(set(wanted) - names), "existing": existing,
            "ready": not any(role["problems"] for role in existing)}


def check(dsn: str, allowed=()) -> dict:
    import psycopg

    try:
        with psycopg.connect(re.sub(r"^postgresql\+\w+://", "postgresql://", dsn)) as conn:
            conn.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
            conn.execute("SET LOCAL search_path=pg_catalog")
            conn.execute("SET LOCAL statement_timeout='10s'")
            return inspect(conn, allowed)
    except psycopg.Error as error:
        raise Unavailable(f"the database could not be read (SQLSTATE {error.sqlstate})") from None


def require_ready(dsn: str) -> None:
    """For the upgrade tools: stop before the first migration. They accept no member."""
    _refuse(check(dsn))


def require_ready_here(conn) -> None:
    """For migrations/env.py: the same judgement in the transaction that is about to migrate."""
    _refuse(inspect(conn))


def _refuse(report: dict) -> None:
    if not report["ready"]:
        found = "; ".join(f"{r['name']}: {', '.join(r['problems'])}" for r in report["existing"] if r["problems"])
        raise ValueError(f"existing roles differ from the pending migrations ({found}); "
                         "nothing was changed, see tools/check_migration_roles.py")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--dsn-env", default="INV_MIGRATION_DSN", help="environment variable that holds the DSN")
    parser.add_argument("--allow-member", action="append", default=[], metavar="ROLE=LOGIN",
                        help="a login that the approved procedure made a member of ROLE; repeat for each")
    args = parser.parse_args(argv)
    try:
        allowed = [tuple(pair.split("=")) for pair in args.allow_member]
        if any(len(pair) != 2 or not all(pair) for pair in allowed):
            raise Unavailable("--allow-member needs ROLE=LOGIN")
        dsn = os.environ.get(args.dsn_env)
        if not dsn:
            raise Unavailable(f"{args.dsn_env} is not set")
        report = check(dsn, allowed)
    except (Unavailable, subprocess.TimeoutExpired) as error:
        reason = str(error) if isinstance(error, Unavailable) else "rendering the migrations took too long"
        print(json.dumps({"ready": False, "unavailable": reason}, ensure_ascii=False))
        return 2
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0 if report["ready"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
