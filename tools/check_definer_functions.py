"""Compare live privileged functions with a versioned, reviewed policy.

Continues Claude's 9995122 audit at the same entry point. SQL substrings cannot
prove isolation. Match complete schema/signature/definition and EXECUTE grants;
reject missing or unrecognized privileged routines. Never learn the policy from
the target database. A match is a bounded catalogue observation, not proof of
all RLS, caller identity or restore safety. SECURITY DEFINER uses owner rights;
RLS bypass depends on those rights and FORCE RLS, not the declaration alone.

Every privileged routine, and every other routine that names its own search_path, must
use exactly ``pg_catalog, pg_temp``: no writable schema is on the path and temporary
objects come last. That rule holds for unrecognized routines and in every schema.

No role except a superuser and the database owner may create temporary objects in the
database: not by its own grant, not by inheritance, and not through a role it can become
with SET ROLE. The roles are read from the catalogue. This tool revokes nothing; a right
that somebody granted is reported and the check fails until its owner decides.

Usage: INV_AUDIT_DSN=... python tools/check_definer_functions.py --json
Exit 0: matches policy; 1: review required; 2: observation unavailable.
"""

from __future__ import annotations

from contextlib import contextmanager
import argparse
import hashlib
import json
import os
from pathlib import Path

POLICY_PATH = Path(__file__).with_name("definer-policy.json")
# The policy released with 0090, for archives taken before 0091. Its digest per archive revision.
ARCHIVE_PATH = Path(__file__).with_name("definer-policy-0090.json")
ARCHIVES = {
    "0089_project_authority": "8673498797f3681f3da0681c2c54d16f29cb4d2800451d8082346949992981da",
    "0090_renewal_survivors": "4ac3232b2c46b1a02b57e23a7f9fe8f523ad968a88097a3b20b65a4832f4480d",
}
RUNTIME_ROLES = ("inv_app", "inv_kernel")
FIXED_SEARCH_PATH = "search_path=pg_catalog, pg_temp"
PATH_PROBLEM = "search_path_not_fixed"
QUERY = """
SELECT p.oid, n.nspname AS schema, p.proname AS name,
       pg_catalog.oidvectortypes(p.proargtypes) AS argtypes,
       pg_catalog.pg_get_functiondef(p.oid) AS definition,
       pg_catalog.pg_get_userbyid(p.proowner) AS owner,
       p.proowner AS owner_oid, p.proconfig AS config,
       (SELECT coalesce(json_agg(json_build_object(
          'role', CASE WHEN a.grantee=0 THEN 'PUBLIC'
                       ELSE pg_catalog.pg_get_userbyid(a.grantee) END,
          'grantable', a.is_grantable) ORDER BY a.grantee), '[]'::json)
        FROM pg_catalog.aclexplode(coalesce(p.proacl,
             pg_catalog.acldefault('f',p.proowner))) a
        WHERE a.privilege_type='EXECUTE' AND a.grantee<>p.proowner) AS execute_grants
FROM pg_catalog.pg_proc p
JOIN pg_catalog.pg_namespace n ON n.oid=p.pronamespace
WHERE p.prosecdef AND left(n.nspname,3)<>'pg_'
  AND n.nspname<>'information_schema'
ORDER BY n.nspname,p.proname,p.proargtypes
"""
# A routine with its own path also runs inside privileged callers (as their trigger or
# helper). One without a path inherits the caller's, so only a declared path is checked.
OTHER_PATH_QUERY = """
SELECT n.nspname||'.'||p.proname||'('||pg_catalog.oidvectortypes(p.proargtypes)||')' AS signature,
       p.proconfig AS config
FROM pg_catalog.pg_proc p
JOIN pg_catalog.pg_namespace n ON n.oid=p.pronamespace
WHERE NOT p.prosecdef AND left(n.nspname,3)<>'pg_' AND n.nspname<>'information_schema'
  AND EXISTS (SELECT FROM unnest(p.proconfig) c WHERE c LIKE 'search_path=%')
  AND NOT EXISTS (SELECT FROM pg_catalog.pg_depend d
                  WHERE d.classid='pg_catalog.pg_proc'::pg_catalog.regclass
                    AND d.objid=p.oid AND d.deptype='e')
ORDER BY 1
"""
# Every role except the server's own pg_* groups, which cannot log in; a login that belongs to one
# of them is reported itself. `reach` follows only memberships that give something: `acts` means the
# role can become the target with SET ROLE, otherwise it only inherits the target's rights. An ADMIN
# option counts as SET, because its holder can add that option. A membership without any of the
# three options gives nothing. A superuser's right is never inherited.
TEMPORARY_QUERY = """
WITH RECURSIVE reach(member, target, acts) AS (
    SELECT oid, oid, true FROM pg_catalog.pg_roles
    UNION
    SELECT r.member, m.roleid, way.acts
    FROM reach r JOIN pg_catalog.pg_auth_members m ON m.member=r.target
    CROSS JOIN LATERAL (VALUES (true, m.admin_option OR (r.acts AND m.set_option)),
                               (false, m.inherit_option)) way(acts, given)
    WHERE way.given),
db AS (SELECT oid, datdba, coalesce(datacl, pg_catalog.acldefault('d', datdba)) AS acl
            FROM pg_catalog.pg_database WHERE datname=pg_catalog.current_database()),
granted AS (SELECT a.grantee FROM db, pg_catalog.aclexplode(db.acl) a WHERE a.privilege_type='TEMPORARY'),
holders AS (SELECT r.oid, r.rolname, r.rolsuper FROM pg_catalog.pg_roles r, db
            WHERE r.rolsuper OR r.oid=db.datdba OR r.oid IN (SELECT grantee FROM granted))
SELECT r.rolname AS role, r.rolsuper AS superuser, r.oid=db.datdba AS owner,
       r.oid IN (SELECT grantee FROM granted) AS direct,
       EXISTS (SELECT FROM holders h WHERE h.oid<>r.oid AND NOT h.rolsuper
                 AND pg_catalog.pg_has_role(r.oid, h.oid, 'USAGE')) AS inherited,
       ARRAY(SELECT h.rolname::text FROM holders h WHERE h.oid<>r.oid
               AND EXISTS (SELECT FROM reach w WHERE w.member=r.oid AND w.target=h.oid
                             AND (w.acts OR NOT h.rolsuper)) ORDER BY 1) AS through,
       pg_catalog.has_database_privilege(r.oid, db.oid, 'TEMPORARY') AS effective,
       EXISTS (SELECT FROM granted WHERE grantee=0) AS public
FROM pg_catalog.pg_roles r CROSS JOIN db
WHERE r.rolcanlogin OR left(r.rolname,3)<>'pg_'
ORDER BY 1
"""


def temporary_rights(conn) -> tuple[list[dict], list[dict]]:
    """(roles that hold the right by nature, findings for everybody else)."""
    expected, findings = [], []
    rows = conn.execute(TEMPORARY_QUERY).fetchall()
    if rows and rows[0]["public"]:
        findings.append({"function": "<temporary right PUBLIC>", "problems": ["temporary_right_granted_to_public"]})
    for row in rows:
        if row["superuser"] or row["owner"]:
            expected.append({"role": row["role"], "reason": "superuser" if row["superuser"] else "database owner"})
            continue
        if row["direct"]:
            problem = "temporary_right_granted"
        elif row["inherited"]:
            problem = "temporary_right_inherited"
        elif row["through"]:
            problem = "temporary_right_through_set_role"
        elif row["effective"] and not row["public"]:
            problem = "temporary_right_unexplained"
        else:
            continue
        findings.append({"function": f"<temporary right {row['role']}>", "problems": [problem],
                         "through": row["through"]})
    return expected, findings


def temporary_right_holders(dsn) -> list[dict]:
    """Superusers and the database owner, for the operator to read. They are not a failure."""
    with catalog_cursor(dsn) as conn:
        return temporary_rights(conn)[0]


def path_is_fixed(config: list[str] | None) -> bool:
    paths = [c for c in config or [] if c.startswith("search_path=")]
    return paths == [FIXED_SEARCH_PATH]


def _policy() -> dict:
    value = json.loads(POLICY_PATH.read_text(encoding="utf-8"))
    if value.get("version") != 1 or not value.get("functions") or not value.get("revision"):
        raise ValueError("Privileged function policy is unavailable")
    return value


def archived_policy(revision: str) -> dict:
    """The exact policy of an earlier release. Only an archive check names one; nothing infers it."""
    policy = dict(json.loads(ARCHIVE_PATH.read_text(encoding="utf-8")), revision=revision)
    raw = json.dumps(policy, sort_keys=True, separators=(",", ":")).encode()
    if hashlib.sha256(raw).hexdigest() != ARCHIVES.get(revision):
        raise ValueError(f"{revision[:4]} archive policy differs")
    return policy


@contextmanager
def catalog_cursor(database):
    """Read one catalog snapshot, including uncommitted changes made by a restore DBA."""
    import psycopg
    from psycopg.rows import dict_row

    if isinstance(database, psycopg.Connection):
        if database.info.transaction_status != psycopg.pq.TransactionStatus.INTRANS:
            raise ValueError("Restore audit requires an active transaction")
        with database.cursor(row_factory=dict_row) as cursor:
            cursor.execute("SET LOCAL search_path=pg_catalog")
            cursor.execute("SET LOCAL statement_timeout='10s'")
            yield cursor
        return
    with psycopg.connect(database, row_factory=dict_row, connect_timeout=5) as conn:
        conn.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY")
        conn.execute("SET LOCAL search_path=pg_catalog")
        conn.execute("SET LOCAL statement_timeout='10s'")
        yield conn


def audit(dsn, *, archive=None) -> list[dict]:
    """Never execute audited functions; all observations share a snapshot."""
    policy = archived_policy(archive) if archive else _policy()
    expected = policy["functions"]
    findings = []
    with catalog_cursor(dsn) as conn:
        revisions = sorted(
            r["version_num"] for r in conn.execute("SELECT version_num FROM public.alembic_version")
        )
        if revisions != [policy["revision"]]:
            findings.append(
                {"function": "<migration>", "problems": ["migration_revision_mismatch"]}
            )
        roles = conn.execute(
            "SELECT oid,rolname,rolsuper,rolbypassrls FROM pg_catalog.pg_roles "
            "WHERE rolname=ANY(%s)",
            (list(RUNTIME_ROLES),),
        ).fetchall()
        if {r["rolname"] for r in roles} != set(RUNTIME_ROLES):
            findings.append({"function": "<runtime roles>", "problems": ["runtime_role_missing"]})
        for role in roles:
            problems = []
            if role["rolsuper"] or role["rolbypassrls"]:
                problems.append("runtime_role_bypasses_rls")
            schemas = conn.execute(
                "SELECT nspname FROM pg_catalog.pg_namespace WHERE "
                "nspname IN ('public','inv','pg_catalog') AND "
                "pg_catalog.has_schema_privilege(%s,oid,'CREATE')",
                (role["oid"],),
            ).fetchall()
            if schemas:
                problems.append("runtime_can_create_in_trusted_schema")
            if problems:
                findings.append(
                    {"function": "<runtime role " + role["rolname"] + ">", "problems": problems}
                )
        findings.extend(temporary_rights(conn)[1])
        observed = set()
        for row in conn.execute(QUERY).fetchall():
            signature = f"{row['schema']}.{row['name']}({row['argtypes']})"
            observed.add(signature)
            spec = expected.get(signature)
            digest = hashlib.sha256(row["definition"].encode("utf-8")).hexdigest()
            problems = []
            if spec is None:
                problems.append("unrecognized_privileged_function")
            else:
                if digest != spec["definitionSHA256"]:
                    problems.append("definition_differs_from_policy")
                grants = row["execute_grants"]
                if sorted(g["role"] for g in grants) != sorted(spec["executeRoles"]) or any(
                    g["grantable"] for g in grants
                ):
                    problems.append("execute_grants_differ_from_policy")
            if not path_is_fixed(row["config"]):
                problems.append(PATH_PROBLEM)
            for role in roles:
                member = conn.execute(
                    "SELECT pg_catalog.pg_has_role(%s,%s,'MEMBER') AS member",
                    (role["oid"], row["owner_oid"]),
                ).fetchone()["member"]
                if member:
                    problems.append("runtime_can_assume_function_owner")
                    break
            findings.append(
                {
                    "function": signature,
                    "owner": row["owner"],
                    "definitionSHA256": digest,
                    "executeGrants": row["execute_grants"],
                    "policyKind": spec["kind"] if spec else None,
                    "problems": problems,
                }
            )
        for row in conn.execute(OTHER_PATH_QUERY).fetchall():
            if not path_is_fixed(row["config"]):
                findings.append(
                    {"function": f"<search path {row['signature']}>", "problems": [PATH_PROBLEM]}
                )
        for signature in sorted(set(expected) - observed):
            findings.append(
                {"function": signature, "problems": ["expected_privileged_function_missing"]}
            )
    return findings


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--dsn",
        default=os.getenv("INV_AUDIT_DSN"),
        help="prefer INV_AUDIT_DSN to command-line secrets",
    )
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args()
    try:
        if not args.dsn:
            raise ValueError("Missing audit connection")
        findings = audit(args.dsn)
        holders = temporary_right_holders(args.dsn)
    except Exception:
        # Driver exceptions may contain credentials/SQL/data. Never publish them
        # or turn a failed observation into an empty passing inventory.
        value = {"status": "unavailable", "error": "catalog_observation_failed", "unsafe": None}
        print(
            json.dumps(value)
            if args.json
            else "Privileged function audit unavailable; no pass recorded."
        )
        return 2
    unsafe = sum(bool(f["problems"]) for f in findings)
    status = "requires_review" if unsafe else "matches_reviewed_policy"
    if args.json:
        print(json.dumps({"status": status, "functions": findings, "unsafe": unsafe,
                          "temporaryRightByNature": holders}, indent=2))
    else:
        print(status)
        for finding in findings:
            print(f"  {finding['function']}: {', '.join(finding['problems']) or 'matches policy'}")
        for holder in holders:
            print(f"  temporary right by nature: {holder['role']} ({holder['reason']})")
        print("Read-only catalogue observation; runtime tenant and recovery tests remain required.")
    return 1 if unsafe else 0


if __name__ == "__main__":
    raise SystemExit(main())
