"""Collect API<->PostgreSQL authentication and RLS boundary evidence (S02-DB).

For every measured database role (``inv_app``, ``inv_kernel``, ... via ``SET ROLE``
from an owner/superuser connection) this tool records, against the live catalogue
and live rows:

* role attributes (superuser / bypassrls / login / memberships);
* per table (schemas ``public`` and ``inv``): table and column privileges, RLS
  enabled/forced flags, the policies that apply to the role, and the number of
  rows the role can actually see (a) with ``inv.tenant_id`` unset, (b) set to a
  real tenant, (c) set to a random tenant, (d) set to a non-UUID value -- each
  compared with the superuser ground truth (total rows, rows of that tenant,
  rows of other tenants);
* per SECURITY DEFINER function: owner, search_path configuration and EXECUTE
  grants per role.

Nothing is written to the measured database: every probe runs inside a
transaction that is rolled back.  Outputs are one JSON and one Markdown file
under ``--out-dir`` and never contain the DSN, passwords or credential values.

Expectations (violations -> exit 1; reviewed exceptions live in tools/rls-boundary-baseline.json
and are reported under 'accepted'):
  E1 a measured role is neither SUPERUSER nor BYPASSRLS;
  E2 a tenant-scoped table (has ``tenant_id``) the role can read is RLS enabled
     AND forced;
  E3 with the GUC unset the role sees 0 rows of every tenant-scoped table (or is
     denied);
  E4 with the GUC set to tenant A the role sees exactly the owner's tenant-A row
     SET -- judged by ROW IDENTITY, never by count or by a value projection:
     inside one REPEATABLE READ transaction the owner fingerprints tenant A's rows
     and the role fingerprints what it sees.  Identity is ``ctid`` when the role
     can read it, else ``tenant_id`` + the complete primary key when the role can
     read all of them, else -- only for a (role, table, columns) in
     ``OWNER_VERIFIED_KEY_SCOPE`` -- the readable part of that key **when the owner
     measures it, in the same snapshot, to be unique over at least one compared row
     and free of NULL**: a projection the owner proved injective on this row set is
     an identity, which is a different thing from believing a projection (card 225).
     Tuples are serialised as ``jsonb_build_array(...)`` so no value can forge
     another tuple's key through the separator.  A different set (count inflation OR
     a same-count row swap) is an E4 violation.  When no identity is available --
     ctid denied, the key not fully readable, and the readable part out of scope,
     non-unique, NULL-bearing or **compared over zero rows** (a vacuous match proves
     nothing) -- the table is "identity unverifiable": it is reported under
     ``unmeasured`` and the verdict becomes UNMEASURED (exit 3) -- never PASS --
     unless the baseline accepts that (role, table) with a reason;
  E5 with the GUC set to an unknown tenant the role sees 0 rows;
  E6 no SECURITY DEFINER function grants EXECUTE to PUBLIC.

Rerun (values not recorded here):
  INV_AUDIT_DSN=<owner dsn> python tools/collect_rls_evidence.py --out-dir <dir>
  python tools/collect_rls_evidence.py --disposable --out-dir <dir>   # needs INV_TEST_ADMIN_DSN
Exit 0: PASS; 1: violations; 2: observation unavailable; 3: UNMEASURED (no violation but
at least one row identity could not be verified).

O7 receipt (S08-DB criteria v1.3.1 §3-1, record-only; see the O7 section below):
  python tools/collect_rls_evidence.py --o7 --disposable --authorize-catalogue-freeze --out-dir <dir>
      # INV_TEST_ADMIN_DSN must be a dedicated disposable cluster; other targets are refused
  python tools/collect_rls_evidence.py --o7-verify <receipt.json>
measures inv_app and inv_kernel, their role attributes, the catalogue and the owner's ground
truth inside ONE REPEATABLE READ, READ ONLY snapshot, with the in-scope tables locked in ACCESS
SHARE and the system catalogues in SHARE mode from before the snapshot to the end of the read, and binds them to the database identity,
that snapshot and database-clock bounds; both sessions run under finite lock, statement and idle
timeouts within a total capture deadline (receipt s08-o7-rls-receipt:2; v1 receipts are still
verified under v1 rules).  Exit 1: O7 MEASURED_FAIL; 2: unavailable or refused
(including a catalogue that could not be frozen, which needs a SUPERUSER observer); 3:
NOT_OBSERVED or RECORDED_ONLY -- an O7 receipt is never MEASURED_PASS and operational O7
remains NOT_OBSERVED.
"""

from __future__ import annotations

import argparse
import datetime as dt
import hashlib
import json
import os
import re
import subprocess
import sys
import uuid
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
BASELINE_PATH = Path(__file__).with_name("rls-boundary-baseline.json")
DEFAULT_OUT_DIR = REPO_ROOT / "docs/vault/30_Development/Evidence/rls-boundary"
#: The audit roles remain measured even though neither is an application login.
#: 0067 revokes the dormant reader boundary, and keeping the role in the measured
#: population makes any later privilege, membership or login drift observable.
DEFAULT_ROLES = ("inv_app", "inv_kernel", "inv_runtime_dev", "inv_discovery_issuer", "inv_discovery_issuer_guard",
                 "inv_audit_writer", "inv_audit_reader", "inv_cancel_bridge_owner")
#: The exact (role, qualified table, identity columns) triples where E4 may fall back to
#: an owner-verified readable key (card 225, #322 r2).  The fallback is deliberately NOT
#: generic: a later grant or schema change must not silently promote some other unmeasured
#: pair to PASS through it.  Adding a row here is a reviewed change -- this file's blob is
#: pinned in the AC-11 aggregator's RLS_FILES, so that pin has to be rotated with it.
OWNER_VERIFIED_KEY_METHOD = "owner-verified-key"
OWNER_VERIFIED_KEY_SCOPE = frozenset(
    {("inv_cancel_bridge_owner", "public.audit_events", ("tenant_id", "event_id"))}
)
SCHEMAS = ("public", "inv")
TENANT_GUC = "inv.tenant_id"
PRIVILEGES = ("SELECT", "INSERT", "UPDATE", "DELETE")

ROLE_QUERY = """
SELECT r.rolname, r.rolsuper, r.rolbypassrls, r.rolcanlogin, r.rolinherit,
       (SELECT coalesce(array_agg(g.rolname ORDER BY g.rolname), '{}')
          FROM pg_auth_members m JOIN pg_roles g ON g.oid=m.roleid WHERE m.member=r.oid) AS member_of,
       (SELECT coalesce(array_agg(member_role.rolname ORDER BY member_role.rolname), '{}')
          FROM pg_auth_members m
          JOIN pg_roles member_role ON member_role.oid=m.member
         WHERE m.roleid=r.oid) AS granted_to
FROM pg_roles r WHERE r.rolname = %s
"""

TABLE_QUERY = """
SELECT n.nspname AS schema, c.relname AS name, c.relrowsecurity, c.relforcerowsecurity,
       EXISTS (SELECT 1 FROM pg_attribute a WHERE a.attrelid=c.oid AND a.attname='tenant_id'
               AND NOT a.attisdropped) AS has_tenant_id
FROM pg_class c JOIN pg_namespace n ON n.oid=c.relnamespace
WHERE c.relkind IN ('r','p') AND n.nspname = ANY(%s)
  AND NOT EXISTS (SELECT 1 FROM pg_inherits i WHERE i.inhrelid=c.oid)
ORDER BY n.nspname, c.relname
"""

POLICY_QUERY = """
SELECT schemaname, tablename, policyname, permissive, roles, cmd,
       qual IS NOT NULL AS has_using, with_check IS NOT NULL AS has_with_check
FROM pg_policies WHERE schemaname = ANY(%s) ORDER BY schemaname, tablename, policyname
"""

FUNCTION_QUERY = """
SELECT n.nspname AS schema, p.proname AS name, pg_catalog.oidvectortypes(p.proargtypes) AS argtypes,
       pg_catalog.pg_get_userbyid(p.proowner) AS owner, p.proconfig,
       (SELECT coalesce(array_agg(CASE WHEN a.grantee=0 THEN 'PUBLIC'
                                       ELSE pg_catalog.pg_get_userbyid(a.grantee) END ORDER BY a.grantee), '{}')
          FROM pg_catalog.aclexplode(coalesce(p.proacl, pg_catalog.acldefault('f',p.proowner))) a
         WHERE a.privilege_type='EXECUTE' AND a.grantee<>p.proowner) AS execute_grants
FROM pg_catalog.pg_proc p JOIN pg_catalog.pg_namespace n ON n.oid=p.pronamespace
WHERE p.prosecdef AND n.nspname = ANY(%s)
ORDER BY n.nspname, p.proname, p.proargtypes
"""


def _ident(schema: str, name: str) -> str:
    from psycopg import sql
    return sql.SQL("{}.{}").format(sql.Identifier(schema), sql.Identifier(name))


# A probe's error is a denial only when the database refused the statement for the role.
# Cancellation (57014), lock and idle timeouts, deadlocks and serialisation failures,
# lost or shut-down connections, exhausted resources and internal errors say nothing
# about the role: they are raised, so the read stops instead of recording a denial.
_INFRASTRUCTURE_SQLSTATE_CLASSES = ("08", "40", "53", "57", "58", "XX")
_INFRASTRUCTURE_SQLSTATES = ("55P03", "25P03")


def _infrastructure_failure(error: BaseException) -> bool:
    state = getattr(error, "sqlstate", None)
    return (state is None or state[:2] in _INFRASTRUCTURE_SQLSTATE_CLASSES
            or state in _INFRASTRUCTURE_SQLSTATES)


def _probe_denial(error: BaseException) -> dict:
    """``{"denied": sqlstate}`` for a refusal; re-raises anything else (see above)."""
    if _infrastructure_failure(error):
        raise error
    return {"denied": error.sqlstate}


def _count(conn, schema: str, name: str, where: str = "", params=()) -> dict:
    """Return {"rows": n} or {"denied": sqlstate} -- inside a savepoint so denial
    does not poison the surrounding transaction."""
    from psycopg import sql
    import psycopg
    try:
        with conn.transaction():
            row = conn.execute(
                sql.SQL("SELECT count(*) FROM {}" + (" WHERE " + where if where else "")).format(
                    _ident(schema, name)), params).fetchone()
            return {"rows": int(row[0])}
    except psycopg.Error as error:
        return _probe_denial(error)


def _key_expr(columns: list[str]):
    """``jsonb_build_array(c1, c2, ...)::text`` -- a serialisation no value can forge.

    ``concat_ws`` was wrong for this (#322 r2 F-R2): it drops NULLs and does not escape the
    separator, so ``('a\x1fb', 'c')`` and ``('a', 'b\x1fc')`` -- two different tuples --
    rendered as the same string, and a row swap could have survived the fingerprint.  jsonb
    quotes and escapes each element and renders a NULL element as ``null``, so distinct tuples
    always render distinctly.  Both sides of every comparison call this one function, so the
    owner's and the role's fingerprints stay comparable.
    """

    from psycopg import sql
    return sql.SQL("jsonb_build_array({})::text").format(
        sql.SQL(", ").join(sql.Identifier(c) for c in columns)
    )


def _fingerprint(conn, schema: str, name: str, columns: list[str] | None, where: str = "", params=()) -> dict:
    """{"rows": n, "fp": md5-of-ordered-row-identities} or {"denied": sqlstate}.

    ``columns`` None -> identity by ctid (true row identity); a list -> projection of
    those columns (weaker: identical projections of different rows collide)."""
    from psycopg import sql
    import psycopg
    if columns is None:
        expr = sql.SQL("md5(coalesce(string_agg(ctid::text, ',' ORDER BY ctid), ''))")
    else:
        rowexpr = _key_expr(columns)
        expr = sql.SQL("md5(coalesce(string_agg({r}, ',' ORDER BY {r}), ''))").format(r=rowexpr)
    try:
        with conn.transaction():
            row = conn.execute(
                sql.SQL("SELECT count(*), {} FROM {}.{}" + (" WHERE " + where if where else "")).format(
                    expr, sql.Identifier(schema), sql.Identifier(name)), params).fetchone()
            return {"rows": int(row[0]), "fp": row[1]}
    except psycopg.Error as error:
        return _probe_denial(error)


def _distinct_fingerprint(conn, schema: str, name: str, columns: list[str],
                          where: str = "", params=()) -> dict:
    """The owner's fingerprint of ``columns`` **and** whether they identify these rows.

    ``{"rows": n, "distinct": d, "nullRows": k, "unique": ..., "fp": md5}`` or
    ``{"denied": sqlstate}``.  Uniqueness is measured on the same rows that are about to be
    compared and in the same snapshot, which is what lets a readable projection stand in for a
    row identity: if the owner sees as many distinct tuples as rows, two different rows cannot
    share one tuple here (card 225).  A projection nobody measured would only be a guess, and
    E4 refuses guesses.

    ``unique`` requires **more than zero rows** as well as ``rows == distinct``: over an empty
    set every projection is trivially injective and every fingerprint matches, which measures
    nothing (#322 r2 F-R1).  ``nullRows`` is counted so the caller can refuse a key with NULL
    in it rather than leaving that to the serialisation.
    """

    from psycopg import sql
    import psycopg
    rowexpr = _key_expr(columns)
    nulls = sql.SQL(" OR ").join(sql.SQL("{} IS NULL").format(sql.Identifier(c)) for c in columns)
    try:
        with conn.transaction():
            row = conn.execute(
                sql.SQL(
                    "SELECT count(*), count(DISTINCT {r}), count(*) FILTER (WHERE {n}),"
                    " md5(coalesce(string_agg({r}, ',' ORDER BY {r}), '')) FROM {}.{}"
                    + (" WHERE " + where if where else "")
                ).format(sql.Identifier(schema), sql.Identifier(name), r=rowexpr, n=nulls),
                params,
            ).fetchone()
            rows, distinct, null_rows = int(row[0]), int(row[1]), int(row[2])
            return {"rows": rows, "distinct": distinct, "nullRows": null_rows,
                    "unique": rows > 0 and rows == distinct and null_rows == 0,
                    "fp": row[3]}
    except psycopg.Error as error:
        return _probe_denial(error)


def _readable_columns(conn, role: str, table: dict) -> list[str]:
    rows = conn.execute(
        "SELECT a.attname FROM pg_attribute a JOIN pg_class c ON c.oid=a.attrelid JOIN pg_namespace n ON n.oid=c.relnamespace"
        " WHERE n.nspname=%s AND c.relname=%s AND a.attnum>0 AND NOT a.attisdropped ORDER BY a.attnum",
        (table["schema"], table["name"])).fetchall()
    from psycopg import sql
    ident = sql.SQL("{}.{}").format(sql.Identifier(table["schema"]), sql.Identifier(table["name"])).as_string(conn)
    return [r[0] for r in rows if conn.execute("SELECT has_column_privilege(%s, %s, %s, 'SELECT')", (role, ident, r[0])).fetchone()[0]]


def _primary_key(conn, table: dict) -> list[str]:
    rows = conn.execute(
        "SELECT a.attname FROM pg_index i JOIN pg_attribute a ON a.attrelid=i.indrelid AND a.attnum = ANY(i.indkey)"
        " JOIN pg_class c ON c.oid=i.indrelid JOIN pg_namespace n ON n.oid=c.relnamespace"
        " WHERE i.indisprimary AND n.nspname=%s AND c.relname=%s ORDER BY array_position(i.indkey, a.attnum)",
        (table["schema"], table["name"])).fetchall()
    return [r[0] for r in rows]


def _readable_key_refusal(scope: tuple, measured: dict) -> str | None:
    """Why this readable key is not a row identity, or None when it is one.

    Every branch here keeps a (role, table) under ``unmeasured``, which is UNMEASURED and
    never PASS.  They are listed in one function so the collector cannot grow a path that
    reaches the fingerprint comparison without passing all of them (#322 r2).
    """

    role, qualified, columns = scope
    if scope not in OWNER_VERIFIED_KEY_SCOPE:
        return (
            f"the owner-verified readable key is not registered for "
            f"({role}, {qualified}, {list(columns)}); OWNER_VERIFIED_KEY_SCOPE is reviewed "
            f"and this pair is not in it"
        )
    if measured["rows"] == 0:
        return (
            f"the readable identity columns {list(columns)} were compared over 0 rows of the "
            f"owner's tenant-A set: an empty comparison matches trivially and measures nothing"
        )
    if measured["nullRows"]:
        return (
            f"the readable identity columns {list(columns)} are NULL in "
            f"{measured['nullRows']} of {measured['rows']} rows, so they cannot identify them"
        )
    if measured["rows"] != measured["distinct"]:
        return (
            f"the readable identity columns {list(columns)} are not unique over the owner's "
            f"tenant-A rows ({measured['rows']} rows / {measured['distinct']} distinct)"
        )
    return None


def _identity(conn, role: str, table: dict, tenant_a: str) -> dict:
    """Owner-side tenant-A row set vs the set the role sees under GUC = A (same snapshot).

    Identity is ctid, else tenant_id + the full primary key, else the readable part of that
    key once the owner has measured it unique over the compared rows; an unmeasured value
    projection is never accepted (two different rows may project to the same values).
    Must be called inside the probe transaction BEFORE ``SET LOCAL ROLE``."""
    schema, name = table["schema"], table["name"]
    from psycopg import sql
    pk = _primary_key(conn, table)
    readable = set(_readable_columns(conn, role, table))
    key_cols = ["tenant_id"] + [c for c in pk if c != "tenant_id"] if pk else []
    key_readable = bool(key_cols) and set(key_cols) <= readable
    # The part of that key the role may read.  A partitioned table puts its partition key in
    # the primary key, so a role granted the business columns only (for example
    # ``SELECT (tenant_id, event_id)`` on a table partitioned by ``occurred_at``) can never
    # read the whole key -- and that is a property of the reviewed grant, not a gap to widen.
    subset_cols = [column for column in key_cols if column in readable]
    owner_ctid = _fingerprint(conn, schema, name, None, "tenant_id = %s", (tenant_a,))
    owner_key = _fingerprint(conn, schema, name, key_cols, "tenant_id = %s", (tenant_a,)) if key_readable else None
    owner_subset = (
        _distinct_fingerprint(conn, schema, name, subset_cols, "tenant_id = %s", (tenant_a,))
        if not key_readable and subset_cols
        else None
    )
    conn.execute(sql.SQL("SET LOCAL ROLE {}").format(sql.Identifier(role)))
    conn.execute("SELECT set_config(%s, %s, true)", (TENANT_GUC, tenant_a))
    role_ctid = _fingerprint(conn, schema, name, None)
    result: dict
    if "fp" in role_ctid and "fp" in owner_ctid:
        result = {"method": "ctid", "owner_a": owner_ctid, "role_a": role_ctid, "match": role_ctid["fp"] == owner_ctid["fp"]}
    elif key_readable and owner_key and "fp" in owner_key:
        role_key = _fingerprint(conn, schema, name, key_cols)
        if "fp" in role_key:
            result = {"method": "pk", "columns": key_cols, "owner_a": owner_key, "role_a": role_key,
                      "match": role_key["fp"] == owner_key["fp"]}
        else:
            result = {"method": "unverifiable", "reason": f"pk projection denied {role_key.get('denied')}"}
    elif owner_subset is not None and "fp" in owner_subset:
        scope = (role, f"{schema}.{name}", tuple(subset_cols))
        refusal = _readable_key_refusal(scope, owner_subset)
        if refusal is not None:
            result = {"method": "unverifiable",
                      "reason": f"ctid denied {role_ctid.get('denied')}; {refusal}"}
        else:
            role_subset = _fingerprint(conn, schema, name, subset_cols)
            if "fp" in role_subset:
                result = {
                    "method": "owner-verified-key", "columns": subset_cols,
                    "ownerDistinctness": {"rows": owner_subset["rows"],
                                          "distinct": owner_subset["distinct"],
                                          "nullRows": owner_subset["nullRows"]},
                    "owner_a": {"rows": owner_subset["rows"], "fp": owner_subset["fp"]},
                    "role_a": role_subset,
                    "match": role_subset["fp"] == owner_subset["fp"],
                }
            else:
                result = {"method": "unverifiable",
                          "reason": f"readable-key projection denied {role_subset.get('denied')}"}
    else:
        missing = sorted(set(key_cols) - readable) if key_cols else ["<no primary key>"]
        detail = (f"; readable identity columns {subset_cols} unreadable to the owner "
                  f"({owner_subset.get('denied')})" if owner_subset is not None else "")
        result = {"method": "unverifiable",
                  "reason": f"ctid denied {role_ctid.get('denied')}; identity columns not "
                            f"readable: {missing}{detail}"}
    conn.execute("RESET ROLE")
    conn.execute(f"RESET {TENANT_GUC}")
    return result


def _visibility(conn, role: str, table: dict, tenant_a: str | None, random_tenant: str) -> dict:
    """Row counts the role sees under each GUC state (transaction rolled back by caller)."""
    from psycopg import sql
    schema, name, scoped = table["schema"], table["name"], table["has_tenant_id"]
    out: dict = {}
    if scoped and tenant_a is not None:
        out["identity"] = _identity(conn, role, table, tenant_a)
    conn.execute(sql.SQL("SET LOCAL ROLE {}").format(sql.Identifier(role)))
    conn.execute(f"RESET {TENANT_GUC}")
    out["guc_unset"] = _count(conn, schema, name)
    if tenant_a is not None:
        conn.execute("SELECT set_config(%s, %s, true)", (TENANT_GUC, tenant_a))
        out["guc_tenant_a"] = _count(conn, schema, name)
        if scoped:
            out["guc_tenant_a_foreign_rows"] = _count(conn, schema, name, "tenant_id <> %s", (tenant_a,))
    conn.execute("SELECT set_config(%s, %s, true)", (TENANT_GUC, random_tenant))
    out["guc_unknown_tenant"] = _count(conn, schema, name)
    conn.execute("SELECT set_config(%s, %s, true)", (TENANT_GUC, "not-a-uuid"))
    out["guc_not_uuid"] = _count(conn, schema, name)
    conn.execute("RESET ROLE")
    conn.execute(f"RESET {TENANT_GUC}")
    return out


def _ground_truth(conn, table: dict, tenant_a: str | None) -> dict:
    schema, name = table["schema"], table["name"]
    out = {"total": _count(conn, schema, name)}
    if table["has_tenant_id"] and tenant_a is not None:
        out["tenant_a"] = _count(conn, schema, name, "tenant_id = %s", (tenant_a,))
        out["other_tenants"] = _count(conn, schema, name, "tenant_id <> %s", (tenant_a,))
    return out


def _privileges(conn, role: str, table: dict) -> dict:
    from psycopg import sql
    ident = sql.SQL("{}.{}").format(sql.Identifier(table["schema"]), sql.Identifier(table["name"])).as_string(conn)
    out = {}
    for priv in PRIVILEGES:
        table_level = conn.execute("SELECT has_table_privilege(%s, %s, %s)", (role, ident, priv)).fetchone()[0]
        column_level = False
        if priv != "DELETE":  # PostgreSQL has no column-level DELETE privilege
            column_level = conn.execute("SELECT has_any_column_privilege(%s, %s, %s)", (role, ident, priv)).fetchone()[0]
        out[priv.lower()] = "table" if table_level else ("column" if column_level else None)
    return out


def _policies_for(policies: list[dict], role: str, table: dict) -> list[dict]:
    return [
        {"name": p["policyname"], "cmd": p["cmd"], "permissive": p["permissive"],
         "roles": list(p["roles"]), "using": p["has_using"], "with_check": p["has_with_check"]}
        for p in policies
        if p["schemaname"] == table["schema"] and p["tablename"] == table["name"]
        and ("public" in p["roles"] or role in p["roles"])
    ]


def _pick_tenants(conn) -> list[str]:
    try:
        rows = conn.execute("SELECT tenant_id::text FROM inv.tenants ORDER BY tenant_id LIMIT 2").fetchall()
    except Exception:
        conn.rollback()
        return []
    return [r[0] for r in rows]


def collect(dsn: str, roles: tuple[str, ...], tenant_a: str | None = None) -> dict:
    """Observe the database at ``dsn``.  Raises on connection failure."""
    import psycopg
    from psycopg.rows import dict_row

    random_tenant = str(uuid.uuid4())
    with psycopg.connect(dsn) as conn:  # tuple rows for probes; dict rows for catalogue reads
        catalogue = conn.cursor(row_factory=dict_row)
        conn.execute("SET statement_timeout = '30s'")
        version = conn.execute("SHOW server_version").fetchone()[0]
        dbname = conn.execute("SELECT current_database()").fetchone()[0]
        try:
            head = conn.execute("SELECT version_num FROM alembic_version").fetchone()
            migration = head[0] if head else None
        except psycopg.Error:
            conn.rollback()
            migration = None
        me = catalogue.execute("SELECT current_user AS u, (SELECT rolsuper FROM pg_roles WHERE rolname=current_user) AS s,"
                               " (SELECT rolbypassrls FROM pg_roles WHERE rolname=current_user) AS b").fetchone()
        guc_unset = conn.execute("SELECT current_setting(%s, true)", (TENANT_GUC,)).fetchone()[0]
        tenants = _pick_tenants(conn)
        if tenant_a is None and tenants:
            tenant_a = tenants[0]
        tables = catalogue.execute(TABLE_QUERY, (list(SCHEMAS),)).fetchall()
        policies = catalogue.execute(POLICY_QUERY, (list(SCHEMAS),)).fetchall()
        functions = catalogue.execute(FUNCTION_QUERY, (list(SCHEMAS),)).fetchall()
        truth = {f"{t['schema']}.{t['name']}": _ground_truth(conn, t, tenant_a) for t in tables}
        conn.rollback()

        role_reports = {}
        for role in roles:
            attrs = catalogue.execute(ROLE_QUERY, (role,)).fetchone()
            if attrs is None:
                role_reports[role] = {"present": False}
                continue
            report = {
                "present": True,
                "superuser": attrs["rolsuper"], "bypassrls": attrs["rolbypassrls"],
                "login": attrs["rolcanlogin"], "inherit": attrs["rolinherit"],
                "member_of": list(attrs["member_of"]),
                "granted_to": list(attrs["granted_to"]),
                "tables": {}, "functions": {},
            }
            for table in tables:
                key = f"{table['schema']}.{table['name']}"
                entry = {
                    "tenant_scoped": table["has_tenant_id"],
                    "rls_enabled": table["relrowsecurity"], "rls_forced": table["relforcerowsecurity"],
                    "privileges": _privileges(conn, role, table),
                    "policies": _policies_for(policies, role, table),
                }
                readable = entry["privileges"]["select"] is not None
                if readable:
                    conn.rollback()  # end the implicit read transaction so the next BEGIN is top-level
                    with conn.transaction():
                        # one snapshot for the owner fingerprint and the role's view
                        conn.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ")
                        entry["visible"] = _visibility(conn, role, table, tenant_a, random_tenant)
                        raise psycopg.Rollback  # never persist anything, even SET LOCAL side effects
                report["tables"][key] = entry
            for fn in functions:
                key = f"{fn['schema']}.{fn['name']}({fn['argtypes']})"
                sig = f"{fn['schema']}.{fn['name']}({fn['argtypes']})"
                execute = conn.execute("SELECT has_function_privilege(%s, %s, 'EXECUTE')", (role, sig)).fetchone()[0]
                report["functions"][key] = {"execute": bool(execute)}
            role_reports[role] = report

        function_catalogue = {
            f"{fn['schema']}.{fn['name']}({fn['argtypes']})": {
                "owner": fn["owner"], "config": list(fn["proconfig"] or []),
                "execute_grants": list(fn["execute_grants"]),
            }
            for fn in functions
        }

    prov = provenance()
    return {
        "collector": "tools/collect_rls_evidence.py",
        "collected_at": dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds"),
        "git_sha": prov["git_sha"],
        "provenance": prov,
        "database": {"name": dbname, "server_version": version, "migration_head": migration,
                     "observer": {"role": me["u"], "superuser": me["s"], "bypassrls": me["b"]}},
        "tenant_guc": {"name": TENANT_GUC, "unset_value": guc_unset, "tenant_a": tenant_a,
                       "known_tenants": len(tenants), "random_tenant": random_tenant},
        "schemas": list(SCHEMAS),
        # The catalogue census: what this collector saw in ``pg_class`` for these schemas, as a
        # statement separate from what it then measured per role.  The AC-11 evaluator binds it to
        # a reviewed table list, so a report cannot quietly describe a smaller database than the
        # one the reviewed population names (#322 r2 F-R7); a collector that skipped a table would
        # also show here as census != measured.
        "table_census": {
            "schemas": list(SCHEMAS),
            "count": len(truth),
            "sha256": hashlib.sha256("\n".join(sorted(truth)).encode("utf-8")).hexdigest(),
            "tables": sorted(truth),
        },
        "ground_truth": truth,
        "roles": role_reports,
        "definer_functions": function_catalogue,
    }


def load_baseline(path: Path | None = None) -> dict:
    path = path or BASELINE_PATH
    if not path.exists():
        return {"accepted": []}
    return json.loads(path.read_text(encoding="utf-8"))


def apply_baseline(violations: list[dict], baseline: dict) -> tuple[list[dict], list[dict]]:
    """Split violations into (remaining, accepted) using reviewed (role, table, rules) entries."""
    remaining, accepted = [], []
    for v in violations:
        match = next((e for e in baseline.get("accepted", []) if e["role"] == v.get("role")
                      and e["table"] == v.get("table") and v["rule"] in e["rules"]), None)
        if match is None:
            remaining.append(v)
        else:
            accepted.append({**v, "reason": match["reason"], "since": match.get("since")})
    return remaining, accepted


def evaluate(observation: dict) -> list[dict]:
    """Apply E1..E6 to an observation; return the list of violations (empty = pass)."""
    violations: list[dict] = []
    for role, report in observation["roles"].items():
        if not report.get("present"):
            continue
        if report["superuser"] or report["bypassrls"]:
            violations.append({"rule": "E1", "role": role, "detail": "role is SUPERUSER or BYPASSRLS"})
        for table, entry in report["tables"].items():
            readable = entry["privileges"]["select"] is not None
            if not entry["tenant_scoped"] or not readable:
                continue
            if not (entry["rls_enabled"] and entry["rls_forced"]):
                violations.append({"rule": "E2", "role": role, "table": table,
                                   "detail": "tenant-scoped readable table without enabled+forced RLS"})
            vis = entry.get("visible", {})
            truth = observation.get("ground_truth", {}).get(table, {})
            if vis.get("guc_unset", {}).get("rows", 0) > 0:
                violations.append({"rule": "E3", "role": role, "table": table,
                                   "detail": f"{vis['guc_unset']['rows']} rows visible with {TENANT_GUC} unset"})
            foreign = vis.get("guc_tenant_a_foreign_rows", {})
            visible_a = vis.get("guc_tenant_a", {}).get("rows")
            truth_a = truth.get("tenant_a", {}).get("rows")
            identity = vis.get("identity")
            if foreign.get("rows", 0) > 0:
                violations.append({"rule": "E4", "role": role, "table": table,
                                   "detail": f"{foreign['rows']} rows of other tenants visible"})
            elif identity is not None and identity.get("match") is False:
                violations.append({"rule": "E4", "role": role, "table": table,
                                   "detail": f"row set under tenant A differs from the owner's tenant-A set "
                                             f"({identity['method']}: role {identity['role_a']['rows']} rows / owner {identity['owner_a']['rows']} rows; "
                                             f"foreign probe: {foreign.get('denied', foreign.get('rows', 'n/a'))})"})
            elif identity is None and visible_a is not None and truth_a is not None and visible_a > truth_a:
                violations.append({"rule": "E4", "role": role, "table": table,
                                   "detail": f"{visible_a} rows visible under tenant A but the owner counts {truth_a}"
                                             f" (foreign probe: {foreign.get('denied', foreign.get('rows', 'n/a'))})"})
            if vis.get("guc_unknown_tenant", {}).get("rows", 0) > 0:
                violations.append({"rule": "E5", "role": role, "table": table,
                                   "detail": f"{vis['guc_unknown_tenant']['rows']} rows visible for an unknown tenant"})
    for fn, entry in observation["definer_functions"].items():
        if "PUBLIC" in entry["execute_grants"]:
            violations.append({"rule": "E6", "function": fn, "detail": "EXECUTE granted to PUBLIC"})
    return violations


def _recorded_identity_refusal(role: str, table: str, identity: dict) -> str | None:
    """Re-apply the readable-key refusals to a recorded identity, not just to a live probe.

    ``_identity`` already refuses an out-of-scope, vacuous, NULL-bearing or repeated key, but
    the verdict is computed from the recorded report, so the same question is asked again here
    (#322 r2).  A report that carries ``owner-verified-key`` without a measured, non-empty,
    unique, NULL-free owner distinctness -- or for a pair the reviewed scope does not list --
    is UNMEASURED rather than PASS, whoever wrote it.
    """

    if identity.get("method") == "unverifiable":
        return str(identity.get("reason"))
    if identity.get("method") != OWNER_VERIFIED_KEY_METHOD:
        return None
    measured = identity.get("ownerDistinctness")
    columns = identity.get("columns")
    if (
        not isinstance(measured, dict)
        or not isinstance(columns, list)
        or not all(isinstance(measured.get(key), int) for key in ("rows", "distinct", "nullRows"))
    ):
        return "the owner-verified readable key records no measured distinctness"
    return _readable_key_refusal((role, table, tuple(columns)), measured)


def unverified_identities(observation: dict) -> list[dict]:
    """(role, table) pairs whose E4 row identity could not be checked: these make the
    verdict UNMEASURED (never PASS) unless the baseline accepts them for rule E4."""
    out = []
    for role, report in observation["roles"].items():
        if not report.get("present"):
            continue
        for table, entry in report["tables"].items():
            identity = entry.get("visible", {}).get("identity")
            if identity is None:
                continue
            reason = _recorded_identity_refusal(role, table, identity)
            if reason is not None:
                out.append({"rule": "E4", "role": role, "table": table,
                            "detail": f"row identity unverifiable: {reason}"})
    return out


def verdict(violations: list[dict], unmeasured: list[dict]) -> str:
    if violations:
        return "VIOLATIONS"
    return "UNMEASURED" if unmeasured else "PASS"


def _fmt(cell: dict | None) -> str:
    if cell is None:
        return "-"
    if "denied" in cell:
        return f"denied {cell['denied']}"
    return str(cell["rows"])


def _fmt_identity(identity: dict | None) -> str:
    if identity is None:
        return "-"
    if identity.get("method") == "unverifiable":
        return "unverifiable"
    return f"{'same' if identity['match'] else 'DIFFERENT'} ({identity['method']})"


def render_markdown(observation: dict, violations: list[dict], accepted: list[dict] | None = None,
                    unmeasured: list[dict] | None = None) -> str:
    db = observation["database"]
    guc = observation["tenant_guc"]
    accepted = accepted or []
    unmeasured = unmeasured or []
    lines = [
        "# RLS / authentication boundary evidence",
        "",
        f"- collected_at: {observation['collected_at']} · git HEAD: `{observation['git_sha']}` · collector: `{observation['collector']}`",
        f"- provenance: collector sha256 `{(observation.get('provenance') or {}).get('collector_sha256')}` · baseline sha256 "
        f"`{(observation.get('provenance') or {}).get('baseline_sha256')}` · uncommitted sources: "
        f"{(observation.get('provenance') or {}).get('uncommitted_sources') or 'none'}",
        f"- database: `{db['name']}` · PostgreSQL {db['server_version']} · migration head `{db['migration_head']}`"
        f" · observer role `{db['observer']['role']}` (superuser={db['observer']['superuser']}, bypassrls={db['observer']['bypassrls']})",
        f"- GUC `{guc['name']}`: unset value `{guc['unset_value']!r}` · tenant A `{guc['tenant_a']}` · known tenants {guc['known_tenants']}",
        f"- verdict: **{verdict(violations, unmeasured) if not violations else f'{len(violations)} violation(s)'}** (E1..E6; an unverifiable row identity makes the verdict UNMEASURED, never PASS)",
        "- rerun: `INV_AUDIT_DSN=<owner dsn> python tools/collect_rls_evidence.py --out-dir <dir>` (DSN value is never recorded)",
    ]
    if observation.get("note"):
        lines.append(f"- condition: {observation['note']}")
    lines.append("")
    if unmeasured:
        lines += ["## Unverifiable row identities (verdict cannot be PASS)", "", "| rule | role | table | detail |", "|---|---|---|---|"]
        for u in unmeasured:
            lines.append(f"| {u['rule']} | {u['role']} | {u['table']} | {u['detail']} |")
        lines.append("")
    if accepted:
        lines += ["## Accepted exceptions (tools/rls-boundary-baseline.json)", "", "| rule | role | table | reason |", "|---|---|---|---|"]
        for a in accepted:
            lines.append(f"| {a['rule']} | {a['role']} | {a['table']} | {a['reason']} |")
        lines.append("")
    if violations:
        lines += ["## Violations", "", "| rule | role | object | detail |", "|---|---|---|---|"]
        for v in violations:
            lines.append(f"| {v['rule']} | {v.get('role', '-')} | {v.get('table', v.get('function', '-'))} | {v['detail']} |")
        lines.append("")
    for role, report in observation["roles"].items():
        lines += [f"## role `{role}`", ""]
        if not report.get("present"):
            lines += ["absent in pg_roles (not measured)", ""]
            continue
        lines += [
            f"superuser={report['superuser']} bypassrls={report['bypassrls']} login={report['login']}"
            f" member_of={report['member_of'] or '[]'} granted_to={report['granted_to'] or '[]'}",
            "",
            "| table | scoped | RLS | privileges | policies | truth total / A / other | unset | A | A-foreign | A-identity | unknown | not-uuid |",
            "|---|---|---|---|---|---|---|---|---|---|---|---|",
        ]
        for table, entry in report["tables"].items():
            privs = ",".join(f"{k[0].upper()}{'' if v == 'table' else '(col)'}" for k, v in entry["privileges"].items() if v) or "-"
            if privs == "-" and not entry["policies"]:
                continue  # nothing granted: keep the table out of the boundary table
            rls = ("on" if entry["rls_enabled"] else "off") + ("+forced" if entry["rls_forced"] else "")
            pol = ",".join(f"{p['name']}[{p['cmd']}]" for p in entry["policies"]) or "-"
            truth = observation["ground_truth"].get(table, {})
            vis = entry.get("visible", {})
            lines.append(
                f"| `{table}` | {'yes' if entry['tenant_scoped'] else 'no'} | {rls} | {privs} | {pol} | "
                f"{_fmt(truth.get('total'))} / {_fmt(truth.get('tenant_a'))} / {_fmt(truth.get('other_tenants'))} | "
                f"{_fmt(vis.get('guc_unset'))} | {_fmt(vis.get('guc_tenant_a'))} | {_fmt(vis.get('guc_tenant_a_foreign_rows'))} | "
                f"{_fmt_identity(vis.get('identity'))} | {_fmt(vis.get('guc_unknown_tenant'))} | {_fmt(vis.get('guc_not_uuid'))} |"
            )
        lines += ["", "| SECURITY DEFINER function | execute |", "|---|---|"]
        for fn, entry in report["functions"].items():
            lines.append(f"| `{fn}` | {'yes' if entry['execute'] else 'no'} |")
        lines.append("")
    lines += ["## SECURITY DEFINER catalogue", "", "| function | owner | config | execute grants |", "|---|---|---|---|"]
    for fn, entry in observation["definer_functions"].items():
        lines.append(f"| `{fn}` | {entry['owner']} | {' '.join(entry['config']) or '-'} | {', '.join(entry['execute_grants']) or '-'} |")
    lines.append("")
    return "\n".join(lines)


def _git_sha() -> str | None:
    try:
        return subprocess.run(["git", "rev-parse", "--short", "HEAD"], cwd=REPO_ROOT,
                              capture_output=True, text=True, timeout=10).stdout.strip() or None
    except Exception:
        return None


def _sha256_of(path: Path) -> str | None:
    import hashlib
    try:
        return hashlib.sha256(path.read_bytes()).hexdigest()
    except OSError:
        return None


def provenance() -> dict:
    """What produced this evidence: HEAD, whether the collector/baseline are committed
    at that HEAD, and their content hashes (the hashes are the durable identity when
    the evidence is generated before the commit that carries the collector)."""
    collector = Path(__file__).resolve()
    tracked_dirty: list[str] = []
    try:
        status = subprocess.run(["git", "status", "--porcelain", "--", str(collector), str(BASELINE_PATH)],
                                cwd=REPO_ROOT, capture_output=True, text=True, timeout=10).stdout
        tracked_dirty = [line[3:].strip() for line in status.splitlines() if line.strip()]
    except Exception:
        pass
    return {
        "git_sha": _git_sha(),
        "collector_sha256": _sha256_of(collector),
        "baseline_sha256": _sha256_of(BASELINE_PATH),
        "uncommitted_sources": tracked_dirty,
        "note": "git_sha is HEAD of the working tree at collection time; if uncommitted_sources is non-empty "
                "the collector/baseline content hashes, not git_sha, identify the code that ran.",
    }


def assert_no_secrets(text: str, dsn: str) -> None:
    """Refuse to write evidence that embeds the DSN or its password."""
    from psycopg.conninfo import conninfo_to_dict
    if dsn in text:
        raise ValueError("evidence would embed the DSN")
    try:
        password = conninfo_to_dict(dsn).get("password")
    except Exception:
        password = None
    if password and password in text:
        raise ValueError("evidence would embed a password")


def _compact(observation: dict) -> dict:
    """Drop per-role table entries with no privilege, policy or probe (keeps the JSON reviewable)."""
    out = json.loads(json.dumps(observation))
    for report in out["roles"].values():
        if not report.get("present"):
            continue
        report["tables"] = {k: v for k, v in report["tables"].items()
                            if any(v["privileges"].values()) or v["policies"] or "visible" in v}
    return out


def write_evidence(observation: dict, violations: list[dict], out_dir: Path, label: str, dsn: str,
                   accepted: list[dict] | None = None, unmeasured: list[dict] | None = None) -> tuple[Path, Path]:
    out_dir.mkdir(parents=True, exist_ok=True)
    payload = {**_compact(observation), "violations": violations, "accepted": accepted or [],
               "unmeasured": unmeasured or [], "verdict": verdict(violations, unmeasured or [])}
    json_text = json.dumps(payload, indent=2, ensure_ascii=False, sort_keys=True)
    md_text = render_markdown(observation, violations, accepted, unmeasured)
    assert_no_secrets(json_text, dsn)
    assert_no_secrets(md_text, dsn)
    json_path, md_path = out_dir / f"{label}.json", out_dir / f"{label}.md"
    json_path.write_text(json_text + "\n", encoding="utf-8")
    md_path.write_text(md_text, encoding="utf-8")
    return json_path, md_path


def disposable_database(admin_dsn: str):
    """Context manager: CREATE DATABASE, alembic upgrade head, seed two tenants; DROP on exit."""
    import contextlib
    import psycopg
    from psycopg import sql
    from psycopg.conninfo import conninfo_to_dict, make_conninfo
    from sqlalchemy.engine import URL

    @contextlib.contextmanager
    def _cm():
        name = "inv_rls_" + uuid.uuid4().hex
        owner = make_conninfo(admin_dsn, dbname=name)
        with psycopg.connect(admin_dsn, autocommit=True) as conn:
            conn.execute(sql.SQL("CREATE DATABASE {}").format(sql.Identifier(name)))
        try:
            info = conninfo_to_dict(owner)
            url = URL.create("postgresql+psycopg", username=info.get("user"), password=info.get("password"),
                             host=info.get("host"), port=int(info.get("port", 5432)), database=name
                             ).render_as_string(hide_password=False)
            result = subprocess.run([sys.executable, "-m", "alembic", "upgrade", "head"], cwd=REPO_ROOT,
                                    env={**os.environ, "INV_MIGRATION_DSN": url, "INV_DATABASE_URL": url},
                                    capture_output=True, text=True)
            if result.returncode != 0:
                raise RuntimeError("alembic upgrade failed (credential-bearing output suppressed)")
            tenant_a, tenant_b = str(uuid.uuid4()), str(uuid.uuid4())
            with psycopg.connect(owner) as conn:
                conn.execute("INSERT INTO inv.tenants VALUES (%s,'rls-evidence-a'),(%s,'rls-evidence-b')", (tenant_a, tenant_b))
                conn.execute("INSERT INTO public.tenants(tenant_id,slug,display_name) VALUES (%s,'rls-a','A'),(%s,'rls-b','B')",
                             (tenant_a, tenant_b))
                conn.execute(
                    "INSERT INTO public.projects(project_id,tenant_id,code,display_name) VALUES (%s,%s,'rls-a','A'),(%s,%s,'rls-b','B')",
                    ("prj_" + uuid.uuid4().hex[:26].upper(), tenant_a, "prj_" + uuid.uuid4().hex[:26].upper(), tenant_b))
            yield owner, tenant_a
        finally:
            assert name.startswith("inv_rls_") and len(name) == 40
            with psycopg.connect(admin_dsn, autocommit=True) as conn:
                conn.execute(sql.SQL("DROP DATABASE {} WITH (FORCE)").format(sql.Identifier(name)))
    return _cm()


# ---------------------------------------------------------------------------
# O7 producer (S04-DB/S08-DB criteria v1.3.1 §3-1): one snapshot for everything
# ---------------------------------------------------------------------------
#
# ``collect`` above reads the catalogue and the ground truth in one transaction and
# then every (role, table) probe in a transaction of its own, so a row committed in
# between can appear in a probe but not in the truth it is compared with, and the
# report names no database snapshot at all.  That is why the S04/S08 collector pins
# O7 as "collect_rls_evidence output is not bound to this snapshot".
#
# ``collect_o7_snapshot`` makes the whole O7 observation inside ONE
# ``REPEATABLE READ, READ ONLY`` transaction on one connection: database identity
# (which acquires the snapshot), role attributes, the catalogue digest, the
# owner's ground truth and, under ``SET LOCAL ROLE``, every probe of every required
# reader.  Each reader records, as itself, ``txid_current_snapshot()`` and the
# transaction (its start timestamp ``now()`` and backend) before and after its
# probes, and the receipt is refused unless all of them equal the snapshot and the
# transaction of the identity read.  Equal snapshot text alone would also match a
# second transaction opened while nothing committed; the transaction value does not.
#
# Row visibility comes from that MVCC snapshot, but privilege checks
# (``has_table_privilege``), role membership and the policies the planner applies
# come from the system caches, which follow the latest committed catalogue.
# Comparing a digest before and after the read cannot see a change that is
# committed and restored while the probes run (a transient GRANT to inv_kernel,
# then its REVOKE).  So the catalogue is FROZEN instead: before the snapshot
# exists, the transaction takes ``SHARE`` locks on every system catalogue those
# checks read (``O7_CATALOGUE_LOCKS``).  Every catalogue writer -- GRANT/REVOKE,
# ALTER ROLE, role membership, policies, RLS flags, ownership, function bodies,
# tenant defaults -- opens its catalogue in ``ROW EXCLUSIVE`` mode and therefore
# waits until the read has ended, and writers already in progress are waited for
# before the snapshot is taken.  Inside the read the caches can only describe the
# catalogue the snapshot sees.  Every in-scope table is locked in ACCESS SHARE
# mode first, so table DDL waits at the table rather than in a lock cycle with the
# read.  One exception the locks cannot cover: a
# writer that wrote its catalogue row before the locks (writers release the
# catalogue lock when the row is written, not at commit) and commits during the
# read.  Its change cannot then be undone during the read (the undo is a new
# write, and waits), so it is still present at the end, where a second session
# digests the latest committed catalogue while the locks are held: any difference
# from the snapshot's digest refuses the observation.  The held locks are read
# back from ``pg_locks`` after the snapshot and again before the end.  A lock that cannot be had within
# ``lock_timeout`` refuses the observation (exit 2); so does an observer that may
# not take these locks, which in practice means the observer must be SUPERUSER.
#
# Holding those locks pauses every catalogue writer of the CLUSTER (roles,
# memberships and database settings are shared catalogues), so the read is
# bounded and confined:
#
# * Both sessions -- the observer and the second session that lists the tables
#   and takes the end-of-read digest -- get a finite ``lock_timeout``,
#   ``statement_timeout`` and ``idle_in_transaction_session_timeout`` before their
#   first statement that could wait, read back into ``source.sessionBounds``.
#   A timed-out statement on either session refuses the read, and leaving the
#   connections releases every lock.  One monotonic capture deadline governs both
#   sessions: before EVERY statement (listing, freeze, ground truth, each probe,
#   privilege queries, final digest) the remaining time is checked, and once it is
#   shorter than the statement timeout it becomes the statement timeout.  So
#   writers wait no longer than the deadline (plus client-side latency); a stalled
#   client is ended by the idle timeout.
# * The capture needs an ``O7FreezeAuthority``: an explicit declaration that the
#   server is a dedicated disposable cluster, for a database this tool created
#   (``inv_rls_<32 hex>``).  The CLI grants it only for ``--disposable`` with
#   ``--authorize-catalogue-freeze``; an operator ``--dsn`` / ``INV_AUDIT_DSN``
#   target is refused, and operational O7 stays NOT_OBSERVED.
#
# Receipt versions: ``s08-o7-rls-receipt:2`` attests the freeze, the session
# bounds and the authority.  ``s08-o7-rls-receipt:1`` (a2a2a466: before/after
# digest, no locks) is still verified, under its own rules, and reported as such.
#
# The O7 row is record-only: MEASURED_FAIL on any observed violation, NOT_OBSERVED
# when a required reader or real rows of two tenants are missing, RECORDED_ONLY
# when both readers are closed over real rows of this snapshot.  It is never
# MEASURED_PASS, because no operational target is registered; operational O7
# remains NOT_OBSERVED.  Older collector outputs carry no database identity or
# snapshot and are classified, never re-scored (``check_o7_input``).

O7_SCHEMA_VERSION = "s08-o7-rls-receipt:2"
#: a2a2a466: one snapshot, catalogue digested before and after the read, nothing locked.
O7_SCHEMA_VERSION_V1 = "s08-o7-rls-receipt:1"
O7_SCHEMA_VERSIONS = (O7_SCHEMA_VERSION_V1, O7_SCHEMA_VERSION)
O7_TASK_IDS = ["S08-DB"]
O7_CRITERIA = {
    "version": "1.3.1",
    "sourceHead": "1efda4ed328599b8ca4165c6f5aaf7fbe21ca303",
    "path": "docs/vault/30_Development/S04-DB_S08-DB_운영_판정_기준.md",
}
#: The readers the O7 threshold names: inv_app and inv_kernel VIOLATIONS 0.
O7_REQUIRED_READERS = ("inv_app", "inv_kernel")
O7_REQUIRED_OBSERVATIONS = ("O7",)
O7_SOURCE_KIND = "postgresql-o7-rls-single-snapshot"
#: ``disposable_fixture``: a database this tool created and drops.  Anything else is an
#: ``unregistered_target`` -- no operational database is registered for O7 yet.
O7_TARGET_CLASSES = ("disposable_fixture", "unregistered_target")
#: A v2 capture freezes cluster-wide catalogues, so it comes only from the fixture.
O7_TARGET_CLASSES_V2 = ("disposable_fixture",)
O7_FREEZE_AUTHORITY = "dedicated-disposable-cluster"
#: The databases ``disposable_database`` creates.
O7_DISPOSABLE_DATABASE = re.compile(r"^inv_rls_[0-9a-f]{32}$")
#: A finite PostgreSQL duration as ``current_setting`` prints it ("0" disables).
O7_FINITE_DURATION = re.compile(r"^([1-9][0-9]*)(ms|s|min|h|d)$")
O7_MAX_CAPTURE_DEADLINE_S = 600
O7_TIMER_SLACK_MS = 50  # a server statement timer may fire up to a tick early
O7_OPERATIONAL_STATUS = "NOT_OBSERVED"
O7_ROW_STATUSES = ("MEASURED_FAIL", "NOT_OBSERVED", "RECORDED_ONLY")
O7_MICROSECOND_UTC = re.compile(r"^[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}\.[0-9]{6}Z$")
O7_SHA256 = re.compile(r"^[0-9a-f]{64}$")
O7_LABEL = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$")
O7_BRANCH = re.compile(r"^[A-Za-z0-9._/@()-]{1,200}$")

_O7_TOP_KEYS = frozenset({
    "schemaVersion", "taskIds", "criteria", "acceptanceClaim", "verdict", "doneEvidence",
    "codeSha", "provenance", "source", "observation", "observations",
})
_O7_PROVENANCE_KEYS = frozenset({
    "branch", "workingTreeClean", "contentClean", "executor", "collectorSha256", "baselineSha256",
})
_O7_SOURCE_KEYS_V1 = frozenset({
    "kind", "targetClass", "dsnEnvironment", "snapshotLowerBoundAt", "databaseUpperBoundAt",
    "sourceStartedAt", "sourceFinishedAt", "database", "observer", "readers", "catalogueSha256",
    "catalogueLatestSha256", "tenantGucDefaults", "tenants", "baseline",
    "transactionSha256", "inputBindingSha256",
})
_O7_SOURCE_KEYS = _O7_SOURCE_KEYS_V1 | {"catalogueLocks", "sessionBounds", "catalogueFreezeAuthority"}
_O7_SESSION_BOUND_KEYS = frozenset({"lockTimeout", "statementTimeout", "idleInTransactionSessionTimeout"})
_O7_DATABASE_KEYS = frozenset({
    "databaseIdentitySha256", "databaseNameSha256", "systemIdentifierObserved", "databaseOid",
    "serverVersionNum", "migrationHead", "transactionIsolation", "transactionReadOnly",
    "snapshotSha256", "observedAt",
})
_O7_OBSERVATION_KEYS = frozenset({"schemas", "table_census", "ground_truth", "roles", "definer_functions"})
_O7_READER_KEYS = frozenset({
    "present", "superuser", "bypassrls", "login", "inherit", "member_of", "granted_to",
    "tables", "functions", "snapshotSha256", "transactionSha256", "scopeUnset", "scopeUnsetValueSet",
})
_O7_ROW_KEYS = frozenset({
    "status", "reason", "recordOnly", "targetClass", "operationalStatus", "readers", "metrics",
    "violations", "accepted", "unmeasured", "mismatches",
})

#: Everything that decides what a reader may see, read as one JSON text.  Read once in the
#: snapshot and once by a second session at the end of the read; any difference means the
#: probes ran against a catalogue the snapshot does not describe.  Policy expressions are
#: digested as their stored node trees, not through ``pg_get_expr``, which locks the table
#: and could queue the end-of-read digest behind a waiting DDL statement.  ``pg_db_role_setting`` is included because a default
#: ``inv.tenant_id`` would scope a session that never chose a tenant.
O7_CATALOGUE_SQL = """
SELECT json_build_object(
  'roles', (SELECT coalesce(json_agg(json_build_array(r.rolname, r.rolsuper, r.rolbypassrls,
                                     r.rolinherit, r.rolcanlogin) ORDER BY r.rolname), '[]'::json)
              FROM pg_catalog.pg_roles r),
  'memberships', (SELECT coalesce(json_agg(to_jsonb(m) - 'oid'
                                           ORDER BY m.roleid, m.member, m.grantor), '[]'::json)
                    FROM pg_catalog.pg_auth_members m),
  'settings', (SELECT coalesce(json_agg(json_build_array(s.setdatabase, s.setrole, s.setconfig)
                                        ORDER BY s.setdatabase, s.setrole), '[]'::json)
                 FROM pg_catalog.pg_db_role_setting s),
  'namespaces', (SELECT coalesce(json_agg(json_build_array(n.nspname, n.nspowner, n.nspacl::text)
                                          ORDER BY n.nspname), '[]'::json)
                   FROM pg_catalog.pg_namespace n WHERE n.nspname = ANY(%(schemas)s)),
  'relations', (SELECT coalesce(json_agg(json_build_array(
                         n.nspname, c.relname, c.relkind::text, c.relowner, c.relrowsecurity,
                         c.relforcerowsecurity, c.relacl::text,
                         EXISTS (SELECT 1 FROM pg_catalog.pg_attribute a WHERE a.attrelid = c.oid
                                 AND a.attname = 'tenant_id' AND NOT a.attisdropped),
                         (SELECT coalesce(json_agg(json_build_array(a.attname, a.attacl::text)
                                                   ORDER BY a.attnum), '[]'::json)
                            FROM pg_catalog.pg_attribute a
                           WHERE a.attrelid = c.oid AND a.attacl IS NOT NULL))
                       ORDER BY n.nspname, c.relname), '[]'::json)
                  FROM pg_catalog.pg_class c JOIN pg_catalog.pg_namespace n ON n.oid = c.relnamespace
                 WHERE n.nspname = ANY(%(schemas)s) AND c.relkind IN ('r', 'p', 'v', 'm', 'f')),
  'policies', (SELECT coalesce(json_agg(json_build_array(
                        p.polrelid::regclass::text, p.polname, p.polcmd::text, p.polpermissive,
                        p.polroles::text, p.polqual::text, p.polwithcheck::text)
                      ORDER BY p.polrelid::regclass::text, p.polname), '[]'::json)
                 FROM pg_catalog.pg_policy p JOIN pg_catalog.pg_class c ON c.oid = p.polrelid
                 JOIN pg_catalog.pg_namespace n ON n.oid = c.relnamespace
                WHERE n.nspname = ANY(%(schemas)s)),
  'functions', (SELECT coalesce(json_agg(json_build_array(
                         p.oid::regprocedure::text, p.proowner, p.proacl::text, p.proconfig)
                       ORDER BY p.oid::regprocedure::text), '[]'::json)
                  FROM pg_catalog.pg_proc p JOIN pg_catalog.pg_namespace n ON n.oid = p.pronamespace
                 WHERE n.nspname = ANY(%(schemas)s) AND p.prosecdef)
)::text
"""

#: The system catalogues privilege checks, role membership and RLS read.  ``SHARE`` mode
#: conflicts with the ``ROW EXCLUSIVE`` lock every catalogue writer takes, and with nothing
#: a reader takes, so the catalogue cannot change while the O7 read runs.
O7_CATALOGUE_LOCKS = (
    "pg_attribute", "pg_auth_members", "pg_authid", "pg_class", "pg_db_role_setting",
    "pg_inherits", "pg_namespace", "pg_policy", "pg_proc",
)
#: The order the locks are taken in: ``pg_class`` last (see ``_o7_freeze_catalogue``).
O7_CATALOGUE_LOCK_ORDER = tuple(n for n in O7_CATALOGUE_LOCKS if n != "pg_class") + ("pg_class",)
O7_LOCK_MODE = "ShareLock"
O7_HELD_LOCKS_SQL = """
SELECT coalesce(array_agg(c.relname::text ORDER BY c.relname), '{}')
  FROM pg_catalog.pg_locks l JOIN pg_catalog.pg_class c ON c.oid = l.relation
 WHERE l.pid = pg_backend_pid() AND l.locktype = 'relation' AND l.granted
   AND l.mode = %s AND c.relnamespace = 'pg_catalog'::regnamespace
"""
#: Denials an O7 probe can meet on a healthy database: no privilege, and the
#: deliberately invalid tenant of the ``guc_not_uuid`` probe.  Any other error
#: (a lock or statement timeout, say) is a probe that did not run, never 0 rows.
O7_PRIVILEGE_DENIAL = "42501"
O7_NOT_UUID_DENIAL = "22P02"

O7_TENANT_DEFAULTS_SQL = """
SELECT count(*) FROM pg_catalog.pg_db_role_setting s, unnest(s.setconfig) AS c(item)
 WHERE split_part(c.item, '=', 1) = %s
"""


class O7Unavailable(RuntimeError):
    """The single-snapshot O7 observation could not be made truthfully (exit 2)."""


def _o7_oe():
    """``tools/operational_evidence.py``: the shared skeleton, used read-only."""
    if str(REPO_ROOT) not in sys.path:
        sys.path.insert(0, str(REPO_ROOT))
    from tools import operational_evidence

    return operational_evidence


def _o7_utc(value: dt.datetime) -> str:
    if value.tzinfo is None:
        raise ValueError("timestamp must be timezone-aware")
    return value.astimezone(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%fZ")


def _o7_parse(value: object, label: str) -> dt.datetime:
    if type(value) is not str or not O7_MICROSECOND_UTC.fullmatch(value):
        raise ValueError(f"{label} must be a UTC microsecond timestamp")
    return dt.datetime.strptime(value, "%Y-%m-%dT%H:%M:%S.%fZ").replace(tzinfo=dt.timezone.utc)


def _o7_sha(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _o7_canonical_sha(value: object) -> str:
    return _o7_sha(json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False))


O7_TRANSACTION_SQL = "SELECT txid_current_snapshot()::text, now()::text || '|' || pg_backend_pid()::text"


def _o7_reader_snapshot(conn, role: str) -> tuple[str, str]:
    """(snapshot, transaction) read *as the reader*, each hashed."""
    from psycopg import sql

    conn.execute(sql.SQL("SET LOCAL ROLE {}").format(sql.Identifier(role)))
    snapshot, transaction = conn.execute(O7_TRANSACTION_SQL).fetchone()
    conn.execute("RESET ROLE")
    return _o7_sha(snapshot), _o7_sha(transaction)


def _o7_scope_unset(conn, role: str, tables: list[dict]) -> tuple[dict, bool]:
    """Rows the reader sees in EVERY tenant-scoped table with no tenant chosen.

    E3 only judges tables the role may read; the O7 threshold names every
    ``has_tenant_id`` table, so each one is probed and a denial is recorded as such.
    Returns (cells, whether ``inv.tenant_id`` still held a value after ``RESET``).
    """
    from psycopg import sql

    conn.execute(sql.SQL("SET LOCAL ROLE {}").format(sql.Identifier(role)))
    conn.execute(f"RESET {TENANT_GUC}")
    value = conn.execute("SELECT current_setting(%s, true)", (TENANT_GUC,)).fetchone()[0]
    cells = {
        f"{t['schema']}.{t['name']}": _count(conn, t["schema"], t["name"])
        for t in tables if t["has_tenant_id"]
    }
    conn.execute("RESET ROLE")
    return cells, value not in (None, "")


class O7FreezeAuthority:
    """Explicit permission to freeze the catalogue for one disposable fixture database.

    The freeze pauses catalogue writers of the whole cluster, so ordinary read-only
    access to a target is not permission for it.  Obtain one only through
    ``authorize_o7_catalogue_freeze``.
    """

    __slots__ = ("database_name",)

    def __init__(self, database_name: str):
        self.database_name = database_name

    def __repr__(self) -> str:  # never print the database name
        return "<O7FreezeAuthority redacted>"


def authorize_o7_catalogue_freeze(dsn: str, *, dedicated_cluster: bool) -> O7FreezeAuthority:
    """Grant the freeze for a database ``disposable_database`` created, on a server the
    caller has explicitly declared a dedicated disposable cluster."""
    import psycopg

    if dedicated_cluster is not True:
        raise O7Unavailable(
            "the O7 capture locks cluster-wide catalogues and pauses their writers: it needs an explicit "
            "declaration that the server is a dedicated disposable cluster"
        )
    with psycopg.connect(_o7_oe().normalise_dsn(dsn), autocommit=True, connect_timeout=10) as conn:
        name = conn.execute("SELECT current_database()").fetchone()[0]
    if not O7_DISPOSABLE_DATABASE.fullmatch(name):
        raise O7Unavailable("the O7 capture runs only on a disposable fixture database this tool created")
    return O7FreezeAuthority(name)


def _o7_duration_ms(value: str, label: str) -> int:
    match = O7_FINITE_DURATION.fullmatch(str(value))
    if not match:
        raise ValueError(f"{label} must be a finite duration such as 10s, not {value!r}")
    return int(match.group(1)) * {"ms": 1, "s": 1000, "min": 60_000, "h": 3_600_000, "d": 86_400_000}[match.group(2)]


def _o7_bound_session(conn, lock_timeout: str, statement_timeout: str) -> dict:
    """Bound a session before anything it runs can wait, and read the bounds back."""
    from psycopg import sql

    for name, value in (("lock_timeout", lock_timeout), ("statement_timeout", statement_timeout),
                        ("idle_in_transaction_session_timeout", statement_timeout)):
        conn.execute(sql.SQL("SET {} = {}").format(sql.Identifier(name), sql.Literal(value)))
    row = conn.execute("SELECT current_setting('lock_timeout'), current_setting('statement_timeout'), "
                       "current_setting('idle_in_transaction_session_timeout')").fetchone()
    bounds = {"lockTimeout": row[0], "statementTimeout": row[1], "idleInTransactionSessionTimeout": row[2]}
    for key, value in bounds.items():
        _o7_duration_ms(value, key)
    return bounds


class _O7Budget:
    """One monotonic capture deadline for both sessions and every statement they run.

    ``before`` runs ahead of each statement: it refuses once the deadline has passed,
    and once less time is left than the per-statement timeout it lowers the session's
    ``statement_timeout`` to what is left, so no statement -- nor the lock wait inside
    it -- can outlive the deadline.  A cancelled statement, inside a probe's savepoint
    or not, is raised (``_probe_denial``), so a cancelled capture never reaches a receipt.

    ``cause`` says what cancelled the last statement (57014), from the bound that was in
    force for it and how long it actually ran:

    * ``"deadline"`` -- the deadline had lowered its ``statement_timeout`` and it ran for
      that whole cap: the deadline really expired;
    * ``"statement-timeout"`` -- it ran for the session's whole ``statement_timeout``;
    * ``"cancelled"`` -- it was cancelled before its bound expired (an operator's
      ``pg_cancel_backend``, or any other early cancellation).  57014 alone cannot tell
      these apart, and the server's message is localised, so early cancellation is never
      reported as an expired deadline.

    The run time is measured from just before the statement was sent, and the server's
    timer starts only when it arrives, so a statement its bound really cut has always run
    at least that bound by this clock -- unlike reading the deadline off the clock after
    the error, which raced the server (the d2f200b1 Python 3.14 leg).  ``O7_TIMER_SLACK_MS``
    absorbs a server timer that fires a tick early.  The cap is rounded up, so the server
    never cancels before the deadline.
    """

    def __init__(self, seconds: int, statement_ms: int):
        import time

        self._clock = time.monotonic
        self.seconds, self.statement_ms = seconds, statement_ms
        self.deadline: float | None = None
        self.capped = False  # whether the deadline set the last statement's statement_timeout
        self.bound_ms: int | None = None  # the statement_timeout in force for the last statement
        self.sent_at: float | None = None  # clock reading just before the last statement was sent

    def start(self) -> None:
        self.deadline = self._clock() + self.seconds

    def ran_ms(self) -> float:
        return (self._clock() - self.sent_at) * 1000

    def cause(self, error: BaseException) -> str | None:
        """What cancelled the last statement, for a 57014; ``None`` for anything else."""
        if getattr(error, "sqlstate", None) != "57014" or self.sent_at is None:
            return None
        if self.ran_ms() + O7_TIMER_SLACK_MS < self.bound_ms:
            return "cancelled"
        return "deadline" if self.capped else "statement-timeout"

    def cut(self, error: BaseException) -> bool:
        """Whether ``error`` is the capture deadline expiring on the last statement."""
        return self.cause(error) == "deadline"

    def describe_cancel(self, error: BaseException) -> str:
        return (f"was cancelled ({error.sqlstate}) after {self.ran_ms() / 1000:.3f}s, before its "
                f"{self.bound_ms / 1000:.3f}s bound expired")

    def check(self, stage: str) -> float:
        remaining = self.deadline - self._clock()
        if remaining <= 0:
            raise O7Unavailable(f"the O7 read passed its {self.seconds}s capture deadline at {stage}; "
                                "it is refused and leaving its sessions released every lock")
        return remaining

    def before(self, raw, stage: str = "a protected statement") -> None:
        from psycopg import sql

        import math

        self.capped, self.bound_ms, self.sent_at = False, self.statement_ms, None
        remaining_ms = max(1, math.ceil(self.check(stage) * 1000))
        self.sent_at = self._clock()
        if remaining_ms < self.statement_ms:
            raw.execute(sql.SQL("SET statement_timeout = {}").format(sql.Literal(f"{remaining_ms}ms")))
            self.capped, self.bound_ms = True, remaining_ms


class _O7GuardedCursor:
    def __init__(self, cursor, raw, budget: _O7Budget):
        self._cursor, self._raw, self._budget = cursor, raw, budget

    def execute(self, query, params=None, **kwargs):
        self._budget.before(self._raw)
        return self._cursor.execute(query, params, **kwargs)

    def __getattr__(self, name):
        return getattr(self._cursor, name)


class _O7Guarded:
    """A connection whose every statement first passes ``_O7Budget.before`` -- the probe
    helpers, nested or not, take it in place of the connection."""

    __slots__ = ("_raw", "_budget")

    def __init__(self, raw, budget: _O7Budget):
        object.__setattr__(self, "_raw", raw)
        object.__setattr__(self, "_budget", budget)

    def execute(self, query, params=None, **kwargs):
        self._budget.before(self._raw)
        return self._raw.execute(query, params, **kwargs)

    def cursor(self, *args, **kwargs):
        return _O7GuardedCursor(self._raw.cursor(*args, **kwargs), self._raw, self._budget)

    def __getattr__(self, name):
        return getattr(self._raw, name)

    def __setattr__(self, name, value):
        setattr(self._raw, name, value)


def _o7_freeze_catalogue(conn, tables: list[tuple[str, str]]) -> None:
    """Take the table and catalogue locks before any query, so before the snapshot exists.

    ``LOCK`` and ``SET`` take no snapshot, so the first query after this acquires one
    that already contains every catalogue change committed before the locks.  The
    tables are locked first, in ``ACCESS SHARE`` mode: DDL on a table (``CREATE POLICY``,
    ``ALTER TABLE``) locks the table before it writes the catalogue, so it now waits at
    the table holding no catalogue lock, instead of holding the table while waiting for
    a catalogue the read has frozen -- a cycle the read would close by reading the
    table.  ``pg_class`` is locked last: a vacuum of a catalogue holds that catalogue
    and updates ``pg_class`` when it ends, so the read must not hold ``pg_class`` while
    it waits for another catalogue (waiting with it last, a blocking autovacuum is
    cancelled instead).  ``SHARE`` is stronger than a read-only transaction allows, so
    the transaction is declared READ ONLY only after the locks are held (lowering to
    read-only is always allowed).
    """
    import psycopg
    from psycopg import sql

    conn.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ")
    try:
        if tables:
            conn.execute(sql.SQL("LOCK TABLE {} IN ACCESS SHARE MODE").format(
                sql.SQL(", ").join(sql.Identifier(schema, name) for schema, name in tables)))
        conn.execute(sql.SQL("LOCK TABLE {} IN SHARE MODE").format(
            sql.SQL(", ").join(sql.Identifier("pg_catalog", name) for name in O7_CATALOGUE_LOCK_ORDER)))
    except (psycopg.errors.LockNotAvailable, psycopg.errors.InsufficientPrivilege,
            psycopg.errors.DeadlockDetected, psycopg.errors.UndefinedTable) as error:
        raise O7Unavailable(
            f"the catalogue could not be frozen ({error.sqlstate}): a writer held a table or catalogue "
            "past lock_timeout or in a cycle, a table was dropped, or the observer may not lock "
            "the system catalogues"
        ) from error
    conn.execute("SET TRANSACTION READ ONLY")


def _o7_held_locks(conn) -> list[str]:
    return list(conn.execute(O7_HELD_LOCKS_SQL, (O7_LOCK_MODE,)).fetchone()[0])


def collect_o7_snapshot(dsn: str, tenant_a: str | None = None, *, authority: O7FreezeAuthority,
                        on_event=None, lock_timeout: str = "10s", statement_timeout: str = "30s",
                        capture_deadline_s: int = 120) -> dict:
    """Make the O7 observation inside one REPEATABLE READ snapshot.  Raises on failure.

    ``authority`` (from ``authorize_o7_catalogue_freeze``) must name the connected
    database.  ``lock_timeout`` and ``statement_timeout`` bound every statement of both
    sessions; ``capture_deadline_s`` is one monotonic deadline that every statement of
    both sessions spends, so the whole protected read ends by it (``_O7Budget``).  ``on_event(name)`` is
    called at ``snapshot-acquired``, and as ``reader-started:<role>`` and
    ``reader-measured:<role>`` around each reader; tests use it to attempt concurrent
    commits.
    """
    import time

    import psycopg
    from psycopg import sql
    from psycopg.rows import dict_row

    if not isinstance(authority, O7FreezeAuthority):
        raise O7Unavailable("the catalogue freeze needs an O7FreezeAuthority for a dedicated disposable fixture")
    statement_ms = _o7_duration_ms(statement_timeout, "statement_timeout")
    _o7_duration_ms(lock_timeout, "lock_timeout")
    if type(capture_deadline_s) is not int or not 1 <= capture_deadline_s <= O7_MAX_CAPTURE_DEADLINE_S:
        raise ValueError(f"capture_deadline_s must be an integer from 1 to {O7_MAX_CAPTURE_DEADLINE_S}")
    oe = _o7_oe()
    notify = on_event or (lambda _name: None)
    random_tenant = str(uuid.uuid4())
    bounded = (psycopg.errors.QueryCanceled, psycopg.errors.LockNotAvailable,
               psycopg.errors.IdleInTransactionSessionTimeout)
    budget = _O7Budget(capture_deadline_s, statement_ms)
    try:
        return _o7_capture(psycopg, sql, dict_row, time, oe, dsn, tenant_a, authority, notify, random_tenant,
                           lock_timeout, statement_timeout, budget, capture_deadline_s, bounded)
    except (*bounded, psycopg.errors.DeadlockDetected) as error:
        cause = budget.cause(error)
        if cause == "deadline":  # ran for the whole cap the deadline had set
            raise O7Unavailable(
                f"the O7 read passed its {capture_deadline_s}s capture deadline at a protected statement "
                f"({error.sqlstate}); it is refused and leaving its sessions released every lock"
            ) from error
        if cause == "cancelled":
            raise O7Unavailable(
                f"a statement of the O7 read {budget.describe_cancel(error)}; the read is refused and "
                "leaving its sessions released every lock"
            ) from error
        raise O7Unavailable(
            f"a bounded statement of the O7 read did not finish ({error.sqlstate}); the read is refused "
            "and leaving its sessions released every lock"
        ) from error


def _o7_capture(psycopg, sql, dict_row, time, oe, dsn, tenant_a, authority, notify, random_tenant,
                lock_timeout, statement_timeout, budget, capture_deadline_s, bounded) -> dict:
    with psycopg.connect(oe.normalise_dsn(dsn), autocommit=True, connect_timeout=10,
                         application_name="inv-o7-observer") as raw_conn, \
            psycopg.connect(oe.normalise_dsn(dsn), autocommit=True, connect_timeout=10,
                            application_name="inv-o7-latest") as raw_latest:
        # Both sessions are bounded before either runs a statement that could wait.
        session_bounds = {"observer": _o7_bound_session(raw_conn, lock_timeout, statement_timeout),
                          "latest": _o7_bound_session(raw_latest, lock_timeout, statement_timeout),
                          "captureDeadlineSeconds": capture_deadline_s}
        # From here every statement of either session -- the listing, the freeze, the
        # ground truth, each probe and privilege query, the final digest -- spends the
        # same deadline (``_O7Budget``).
        budget.start()
        conn, latest = _O7Guarded(raw_conn, budget), _O7Guarded(raw_latest, budget)
        left = budget.check

        catalogue = conn.cursor(row_factory=dict_row)
        if conn.execute("SELECT current_database()").fetchone()[0] != authority.database_name:
            raise O7Unavailable("the connected database is not the one the catalogue freeze was authorised for")
        # Database clock before the snapshot exists: this autocommit statement has
        # returned before the transaction below begins.
        lower_bound = conn.execute("SELECT clock_timestamp()").fetchone()[0]
        # The tables to lock, listed before the snapshot by the second session; the
        # snapshot's own list must agree, or a table appeared or went in between.
        try:
            locked_tables = [(r[0], r[1]) for r in latest.execute(TABLE_QUERY, (list(SCHEMAS),)).fetchall()]
        except bounded as error:
            raise O7Unavailable(f"the second session could not list the tables within its bounds "
                                f"({error.sqlstate})") from error
        conn.autocommit = False
        _o7_freeze_catalogue(conn, locked_tables)
        left("the freeze")
        identity = oe.database_identity(catalogue)  # first query: acquires the snapshot
        transaction_sha = _o7_sha(conn.execute(O7_TRANSACTION_SQL).fetchone()[1])
        locks_at_start = _o7_held_locks(conn)
        notify("snapshot-acquired")
        observer = catalogue.execute(
            "SELECT rolsuper, rolbypassrls FROM pg_catalog.pg_roles WHERE rolname = current_user"
        ).fetchone()
        if not (observer["rolsuper"] or observer["rolbypassrls"]):
            raise O7Unavailable("the observer must be SUPERUSER or BYPASSRLS: ground truth would be RLS-filtered")
        catalogue_text = conn.execute(O7_CATALOGUE_SQL, {"schemas": list(SCHEMAS)}).fetchone()[0]
        tenant_defaults = int(conn.execute(O7_TENANT_DEFAULTS_SQL, (TENANT_GUC,)).fetchone()[0])
        try:
            with conn.transaction():
                tenants = [r[0] for r in conn.execute(
                    "SELECT tenant_id::text FROM inv.tenants ORDER BY tenant_id").fetchall()]
        except psycopg.Error as error:
            if _infrastructure_failure(error):
                raise
            raise O7Unavailable("inv.tenants is unreadable") from error
        if tenant_a is None and tenants:
            tenant_a = tenants[0]
        tables = catalogue.execute(TABLE_QUERY, (list(SCHEMAS),)).fetchall()
        if [(t["schema"], t["name"]) for t in tables] != locked_tables:
            raise O7Unavailable("the tables changed while the read was locking them")
        policies = catalogue.execute(POLICY_QUERY, (list(SCHEMAS),)).fetchall()
        functions = catalogue.execute(FUNCTION_QUERY, (list(SCHEMAS),)).fetchall()
        truth = {f"{t['schema']}.{t['name']}": _ground_truth(conn, t, tenant_a) for t in tables}

        readers: dict = {}
        for role in O7_REQUIRED_READERS:
            left(f"reader {role}")
            notify(f"reader-started:{role}")
            attrs = catalogue.execute(ROLE_QUERY, (role,)).fetchone()
            if attrs is None:
                readers[role] = {"present": False}
                notify(f"reader-measured:{role}")
                continue
            start = _o7_reader_snapshot(conn, role)
            report = {
                "present": True,
                "superuser": attrs["rolsuper"], "bypassrls": attrs["rolbypassrls"],
                "login": attrs["rolcanlogin"], "inherit": attrs["rolinherit"],
                "member_of": list(attrs["member_of"]), "granted_to": list(attrs["granted_to"]),
                "tables": {}, "functions": {},
            }
            for table in tables:
                left(f"reader {role}")
                key = f"{table['schema']}.{table['name']}"
                entry = {
                    "tenant_scoped": table["has_tenant_id"],
                    "rls_enabled": table["relrowsecurity"], "rls_forced": table["relforcerowsecurity"],
                    "privileges": _privileges(conn, role, table),
                    "policies": _policies_for(policies, role, table),
                }
                if entry["privileges"]["select"] is not None:
                    with conn.transaction():  # a savepoint: same snapshot, nothing kept
                        entry["visible"] = _visibility(conn, role, table, tenant_a, random_tenant)
                        raise psycopg.Rollback
                report["tables"][key] = entry
            with conn.transaction():
                report["scopeUnset"], report["scopeUnsetValueSet"] = _o7_scope_unset(conn, role, tables)
                raise psycopg.Rollback
            for fn in functions:
                sig = f"{fn['schema']}.{fn['name']}({fn['argtypes']})"
                execute = conn.execute("SELECT has_function_privilege(%s, %s, 'EXECUTE')", (role, sig)).fetchone()[0]
                report["functions"][sig] = {"execute": bool(execute)}
            end = _o7_reader_snapshot(conn, role)
            report["snapshotSha256"] = {"start": start[0], "end": end[0]}
            report["transactionSha256"] = {"start": start[1], "end": end[1]}
            readers[role] = report
            notify(f"reader-measured:{role}")
        locks_at_end = _o7_held_locks(conn)
        # The latest committed catalogue, read by a second session while the locks are
        # still held: with nothing able to commit, it must be the snapshot's catalogue.
        # A DDL statement queued behind the locks also queues this read (lock queues are
        # fair), so only its bounds -- capped by what is left of the deadline -- end it.
        left("the end-of-read digest")
        try:
            latest_text = latest.execute(O7_CATALOGUE_SQL, {"schemas": list(SCHEMAS)}).fetchone()[0]
        except bounded as error:
            if budget.cause(error) == "cancelled":
                raise O7Unavailable(
                    f"the second session's end-of-read catalogue digest {budget.describe_cancel(error)}; "
                    "the read is refused and leaving its sessions released every lock"
                ) from error
            passed = f", its {capture_deadline_s}s capture deadline having passed" if budget.cut(error) else ""
            raise O7Unavailable(
                f"the second session's end-of-read catalogue digest did not finish within its bounds "
                f"({error.sqlstate}){passed}; the read is refused and leaving its sessions released every lock"
            ) from error
        upper_bound = conn.execute("SELECT clock_timestamp()").fetchone()[0]
        conn.rollback()

    catalogue_sha, latest_sha = _o7_sha(catalogue_text), _o7_sha(latest_text)
    if catalogue_sha != latest_sha:
        raise O7Unavailable(
            "the latest committed catalogue differs from the snapshot's while the read held it: privilege "
            "checks and policies follow the latest catalogue, so these probes do not describe the snapshot"
        )
    expected_locks = sorted(O7_CATALOGUE_LOCKS)
    if locks_at_start != expected_locks or locks_at_end != expected_locks:
        raise O7Unavailable("the catalogue locks were not held from the snapshot to the end of the read")
    return {
        "snapshotLowerBoundAt": _o7_utc(lower_bound),
        "databaseUpperBoundAt": _o7_utc(upper_bound),
        "database": identity,
        "observer": {"isSuperuser": bool(observer["rolsuper"]), "bypassRls": bool(observer["rolbypassrls"])},
        "catalogueSha256": catalogue_sha,
        "catalogueLatestSha256": latest_sha,
        "catalogueLocks": {"mode": O7_LOCK_MODE, "start": locks_at_start, "end": locks_at_end},
        "sessionBounds": session_bounds,
        "catalogueFreezeAuthority": O7_FREEZE_AUTHORITY,
        "transactionSha256": transaction_sha,
        "tenantGucDefaults": tenant_defaults,
        "tenants": {"known": len(tenants),
                    "tenantASha256": _o7_sha(tenant_a) if tenant_a is not None else None},
        "observation": {
            "schemas": list(SCHEMAS),
            "table_census": {
                "schemas": list(SCHEMAS), "count": len(truth),
                "sha256": hashlib.sha256("\n".join(sorted(truth)).encode("utf-8")).hexdigest(),
                "tables": sorted(truth),
            },
            "ground_truth": truth,
            "roles": readers,
            "definer_functions": {
                f"{fn['schema']}.{fn['name']}({fn['argtypes']})": {
                    "owner": fn["owner"], "config": list(fn["proconfig"] or []),
                    "execute_grants": list(fn["execute_grants"]),
                }
                for fn in functions
            },
        },
    }


def _o7_rows(cell: object) -> int:
    return int(cell.get("rows", 0)) if isinstance(cell, dict) else 0


def _o7_leaks(entry: dict, scope_unset: object) -> list[str]:
    """Observed row leaks of one (reader, table), from the rows themselves."""
    vis = entry.get("visible", {})
    leaks = []
    if _o7_rows(scope_unset) > 0:
        leaks.append(f"{_o7_rows(scope_unset)} rows with {TENANT_GUC} unset")
    if _o7_rows(vis.get("guc_tenant_a_foreign_rows")) > 0:
        leaks.append(f"{_o7_rows(vis['guc_tenant_a_foreign_rows'])} rows of other tenants under tenant A")
    if _o7_rows(vis.get("guc_unknown_tenant")) > 0:
        leaks.append(f"{_o7_rows(vis['guc_unknown_tenant'])} rows under an unknown tenant")
    if (vis.get("identity") or {}).get("match") is False:
        leaks.append("a row set under tenant A that differs from the owner's tenant-A rows")
    return leaks


def o7_outcome(observation: dict, *, target_class: str, tenant_guc_defaults: int, baseline: dict,
               failed_probes_unexercised: bool = True) -> dict:
    """The O7 row, recomputed from the recorded single-snapshot observation only.

    ``failed_probes_unexercised=False`` is the v1 rule: a probe that failed with a
    SQLSTATE other than a denial was not yet told apart from a denial.
    """
    violations, accepted = apply_baseline(evaluate(observation), baseline)
    unmeasured, accepted_unmeasured = apply_baseline(unverified_identities(observation), baseline)
    accepted = accepted + accepted_unmeasured
    truth = observation["ground_truth"]
    failures: list[str] = []
    unexercised: list[str] = []
    mismatches: list[dict] = []
    scope_unset_rows = 0
    exercised: dict[str, int] = {}
    for role in O7_REQUIRED_READERS:
        report = observation["roles"].get(role) or {}
        if not report.get("present"):
            unexercised.append(f"{role} is absent from pg_roles")
            continue
        if report["superuser"] or report["bypassrls"]:
            failures.append(f"{role} has superuser={report['superuser']} bypassrls={report['bypassrls']}")
        if report["scopeUnsetValueSet"]:
            failures.append(f"{role} still holds a {TENANT_GUC} value after RESET (a default tenant scope)")
        leaked = {t: _o7_rows(c) for t, c in report["scopeUnset"].items() if _o7_rows(c) > 0}
        scope_unset_rows += sum(leaked.values())
        if leaked:
            failures.append(
                f"{role} sees {sum(leaked.values())} rows with {TENANT_GUC} unset in "
                f"{len(leaked)} tenant-scoped tables: {', '.join(sorted(leaked))}"
            )
        failed_probes = sorted(
            {f"{table} {cell['denied']}" for table, cell in report["scopeUnset"].items()
             if isinstance(cell, dict) and cell.get("denied") not in (None, O7_PRIVILEGE_DENIAL)}
            | {f"{table} {cell['denied']}" for table, entry in report["tables"].items()
               for key, cell in entry.get("visible", {}).items()
               if key.startswith("guc_") and isinstance(cell, dict) and "denied" in cell
               and cell["denied"] not in (O7_PRIVILEGE_DENIAL,
                                          O7_NOT_UUID_DENIAL if key == "guc_not_uuid" else None)}
        )
        if failed_probes and failed_probes_unexercised:
            unexercised.append(f"{role} probes failed instead of being denied: {', '.join(failed_probes)}")
        count = 0
        for table, entry in report["tables"].items():
            scope_cell = report["scopeUnset"].get(table)
            leaks = _o7_leaks(entry, scope_cell)
            protected = (entry["tenant_scoped"] and entry["rls_enabled"] and entry["rls_forced"]
                         and bool(entry["policies"]))
            if protected and leaks:
                mismatches.append({"role": role, "table": table, "detail":
                                   "catalogue reports enabled+forced RLS with policies, yet the rows show "
                                   + "; ".join(leaks)})
            if entry["privileges"]["select"] is None and _o7_rows(scope_cell) > 0:
                mismatches.append({"role": role, "table": table, "detail":
                                   "catalogue grants no SELECT, yet rows are visible with no tenant scope"})
            gt = truth.get(table, {})
            if (entry["tenant_scoped"] and "visible" in entry
                    and _o7_rows(gt.get("tenant_a")) > 0 and _o7_rows(gt.get("other_tenants")) > 0):
                count += 1
        exercised[role] = count
        if count == 0:
            unexercised.append(
                f"{role} read no tenant-scoped table holding rows of tenant A and of another tenant"
            )
    denied_truth = sorted(
        t for t, cells in truth.items()
        if any(isinstance(c, dict) and "denied" in c for c in cells.values())
    )
    if denied_truth:
        unexercised.append(f"the owner's ground truth was denied for {', '.join(denied_truth)}")
    if tenant_guc_defaults:
        failures.append(f"{tenant_guc_defaults} pg_db_role_setting entries set {TENANT_GUC} by default")
    if violations:
        failures.append(
            f"{len(violations)} violations: "
            + ", ".join(f"{v['rule']} {v.get('role', '-')} {v.get('table', v.get('function', '-'))}"
                        for v in violations)
        )
    if mismatches:
        failures.append(f"{len(mismatches)} catalogue/row mismatches")
    if unmeasured:
        unexercised.append(f"{len(unmeasured)} row identities unverifiable")
    if failures:
        status, parts = "MEASURED_FAIL", failures
    elif unexercised:
        status, parts = "NOT_OBSERVED", unexercised
    else:
        status = "RECORDED_ONLY"
        parts = [f"inv_app and inv_kernel are closed over real rows of one snapshot of a {target_class}, "
                 "which is not a registered operational database"]
    tenant_scoped = sorted(t for t in truth if any(
        (observation["roles"].get(r) or {}).get("tables", {}).get(t, {}).get("tenant_scoped")
        for r in O7_REQUIRED_READERS))
    return {
        "status": status,
        "reason": "; ".join(parts) + f"; operational O7 remains {O7_OPERATIONAL_STATUS}",
        "recordOnly": True,
        "targetClass": target_class,
        "operationalStatus": O7_OPERATIONAL_STATUS,
        "readers": list(O7_REQUIRED_READERS),
        "metrics": {
            "readersPresent": sum(1 for r in O7_REQUIRED_READERS
                                  if (observation["roles"].get(r) or {}).get("present")),
            "tenantScopedTables": len(tenant_scoped),
            "scopeUnsetVisibleRows": scope_unset_rows,
            "violationCount": len(violations),
            "acceptedCount": len(accepted),
            "unmeasuredCount": len(unmeasured),
            "mismatchCount": len(mismatches),
            "exercisedTables": exercised,
            "groundTruthTenantARows": sum(_o7_rows(truth[t].get("tenant_a")) for t in tenant_scoped),
            "groundTruthOtherTenantRows": sum(_o7_rows(truth[t].get("other_tenants")) for t in tenant_scoped),
            "tenantGucDefaults": tenant_guc_defaults,
        },
        "violations": violations,
        "accepted": accepted,
        "unmeasured": unmeasured,
        "mismatches": mismatches,
    }


def _o7_binding(receipt: dict) -> str:
    payload = json.loads(json.dumps(receipt))
    payload["source"]["inputBindingSha256"] = ""
    return _o7_canonical_sha(payload)


def build_o7_receipt(snapshot: dict, *, provenance: dict, target_class: str, dsn_environment: str,
                     baseline: dict | None = None) -> dict:
    """Assemble and validate the O7 receipt from one ``collect_o7_snapshot`` result."""
    oe = _o7_oe()
    baseline = load_baseline() if baseline is None else baseline
    row = o7_outcome(snapshot["observation"], target_class=target_class,
                     tenant_guc_defaults=snapshot["tenantGucDefaults"], baseline=baseline)
    observations = {"O7": row}
    verdict_value = oe.overall_verdict(observations, O7_REQUIRED_OBSERVATIONS)
    receipt = {
        "schemaVersion": O7_SCHEMA_VERSION,
        "taskIds": list(O7_TASK_IDS),
        "criteria": dict(O7_CRITERIA),
        "acceptanceClaim": verdict_value == "PASS",
        "verdict": verdict_value,
        "doneEvidence": False,
        "codeSha": provenance.get("commit_sha"),
        "provenance": {
            "branch": provenance.get("branch"),
            "workingTreeClean": provenance.get("working_tree_clean_status"),
            "contentClean": provenance.get("content_clean_diff"),
            "executor": provenance.get("executor"),
            "collectorSha256": _sha256_of(Path(__file__).resolve()),
            "baselineSha256": _o7_canonical_sha(baseline),
        },
        "source": {
            "kind": O7_SOURCE_KIND,
            "targetClass": target_class,
            "dsnEnvironment": dsn_environment,
            "snapshotLowerBoundAt": snapshot["snapshotLowerBoundAt"],
            "databaseUpperBoundAt": snapshot["databaseUpperBoundAt"],
            "sourceStartedAt": snapshot["snapshotLowerBoundAt"],
            "sourceFinishedAt": snapshot["databaseUpperBoundAt"],
            "database": json.loads(json.dumps(snapshot["database"])),
            "observer": dict(snapshot["observer"]),
            "readers": list(O7_REQUIRED_READERS),
            "catalogueSha256": snapshot["catalogueSha256"],
            "catalogueLatestSha256": snapshot["catalogueLatestSha256"],
            "catalogueLocks": json.loads(json.dumps(snapshot["catalogueLocks"])),
            "sessionBounds": json.loads(json.dumps(snapshot["sessionBounds"])),
            "catalogueFreezeAuthority": snapshot["catalogueFreezeAuthority"],
            "transactionSha256": snapshot["transactionSha256"],
            "tenantGucDefaults": snapshot["tenantGucDefaults"],
            "tenants": dict(snapshot["tenants"]),
            "baseline": json.loads(json.dumps(baseline)),
            "inputBindingSha256": "",
        },
        "observation": json.loads(json.dumps(snapshot["observation"])),
        "observations": observations,
    }
    receipt["source"]["inputBindingSha256"] = _o7_binding(receipt)
    validate_o7_receipt(receipt)
    return receipt


def _o7_keys(value: object, expected: frozenset, label: str) -> dict:
    if not isinstance(value, dict) or set(value) != expected:
        raise ValueError(f"{label} keys differ from the O7 receipt schema")
    return value


def validate_o7_receipt(receipt: dict) -> None:
    """Closed-schema check that recomputes the O7 row, the verdict and the binding.

    A receipt is checked under the rules of its own ``schemaVersion``: v2 must attest the
    catalogue freeze, both sessions' bounds and the freeze authority; v1 (a2a2a466) is
    checked exactly as v1 was, before/after digest and all, and attests none of them.
    """
    oe = _o7_oe()
    _o7_keys(receipt, _O7_TOP_KEYS, "receipt")
    version = receipt["schemaVersion"]
    if version not in O7_SCHEMA_VERSIONS:
        raise ValueError(f"schemaVersion must be one of {', '.join(O7_SCHEMA_VERSIONS)}")
    v1 = version == O7_SCHEMA_VERSION_V1
    if receipt["taskIds"] != O7_TASK_IDS or receipt["doneEvidence"] is not False:
        raise ValueError("an O7 receipt is S08-DB record-only evidence, never done evidence")
    oe.validate_common(receipt, schema_version=version, criteria=O7_CRITERIA,
                       required=O7_REQUIRED_OBSERVATIONS)
    if receipt["acceptanceClaim"] is not False or receipt["verdict"] == "PASS":
        raise ValueError("an O7 receipt cannot claim PASS")
    prov = _o7_keys(receipt["provenance"], _O7_PROVENANCE_KEYS, "provenance")
    if prov["branch"] is not None and (type(prov["branch"]) is not str or not O7_BRANCH.fullmatch(prov["branch"])):
        raise ValueError("provenance.branch is invalid")
    if type(prov["executor"]) is not str or not O7_LABEL.fullmatch(prov["executor"]):
        raise ValueError("provenance.executor is invalid")
    for key in ("collectorSha256", "baselineSha256"):
        if not O7_SHA256.fullmatch(str(prov[key] or "")):
            raise ValueError(f"provenance.{key} must be a 64-hex SHA-256")

    source = _o7_keys(receipt["source"], _O7_SOURCE_KEYS_V1 if v1 else _O7_SOURCE_KEYS, "source")
    if source["kind"] != O7_SOURCE_KIND:
        raise ValueError("unexpected source.kind")
    if source["targetClass"] not in (O7_TARGET_CLASSES if v1 else O7_TARGET_CLASSES_V2):
        raise ValueError("unexpected source.targetClass for this receipt version")
    if type(source["dsnEnvironment"]) is not str or not O7_LABEL.fullmatch(source["dsnEnvironment"]):
        raise ValueError("invalid source.dsnEnvironment")
    if source["readers"] != list(O7_REQUIRED_READERS):
        raise ValueError("source.readers must be exactly the required O7 readers")
    lower = _o7_parse(source["snapshotLowerBoundAt"], "source.snapshotLowerBoundAt")
    upper = _o7_parse(source["databaseUpperBoundAt"], "source.databaseUpperBoundAt")
    if not lower < upper:
        raise ValueError("the snapshot lower bound must precede the database upper bound")
    if source["sourceStartedAt"] != source["snapshotLowerBoundAt"] or (
            source["sourceFinishedAt"] != source["databaseUpperBoundAt"]):
        raise ValueError("source window must be the database-clock bounds of the snapshot")
    database = _o7_keys(source["database"], _O7_DATABASE_KEYS, "source.database")
    if database["transactionIsolation"] != "repeatable read" or database["transactionReadOnly"] != "on":
        raise ValueError("the O7 snapshot must be a REPEATABLE READ, READ ONLY transaction")
    observed = oe.parse_timestamp(database["observedAt"])
    if observed is None or not (lower.replace(microsecond=0) <= observed <= upper):
        raise ValueError("database.observedAt lies outside the snapshot bounds")
    observer = _o7_keys(source["observer"], frozenset({"isSuperuser", "bypassRls"}), "source.observer")
    if not (observer["isSuperuser"] is True or observer["bypassRls"] is True):
        raise ValueError("the observer must bypass RLS for the ground truth to be complete")
    for key in ("catalogueSha256", "catalogueLatestSha256", "transactionSha256"):
        if not O7_SHA256.fullmatch(str(source[key] or "")):
            raise ValueError(f"source.{key} must be a 64-hex SHA-256")
    if source["catalogueSha256"] != source["catalogueLatestSha256"]:
        raise ValueError("the catalogue changed between the snapshot and the end of the read")
    if not v1:
        expected_locks = sorted(O7_CATALOGUE_LOCKS)
        if source["catalogueLocks"] != {"mode": O7_LOCK_MODE, "start": expected_locks, "end": expected_locks}:
            raise ValueError("the catalogue was not frozen from the snapshot to the end of the read")
        _o7_validate_session_bounds(source["sessionBounds"])
        if source["catalogueFreezeAuthority"] != O7_FREEZE_AUTHORITY:
            raise ValueError("the catalogue freeze was not authorised for a dedicated disposable cluster")
    if type(source["tenantGucDefaults"]) is not int or source["tenantGucDefaults"] < 0:
        raise ValueError("source.tenantGucDefaults must be a non-negative integer")
    tenants = _o7_keys(source["tenants"], frozenset({"known", "tenantASha256"}), "source.tenants")
    if type(tenants["known"]) is not int or tenants["known"] < 0 or (
            tenants["tenantASha256"] is not None and not O7_SHA256.fullmatch(str(tenants["tenantASha256"]))):
        raise ValueError("source.tenants is invalid")
    baseline = source["baseline"]
    if not isinstance(baseline, dict) or not isinstance(baseline.get("accepted", []), list):
        raise ValueError("source.baseline is invalid")
    if _o7_canonical_sha(baseline) != prov["baselineSha256"]:
        raise ValueError("source.baseline differs from provenance.baselineSha256")

    observation = _o7_keys(receipt["observation"], _O7_OBSERVATION_KEYS, "observation")
    census = observation["table_census"]
    truth = observation["ground_truth"]
    if not isinstance(truth, dict) or not isinstance(census, dict):
        raise ValueError("observation census or ground truth is invalid")
    tables = sorted(truth)
    if census != {"schemas": list(SCHEMAS), "count": len(tables), "tables": tables,
                  "sha256": hashlib.sha256("\n".join(tables).encode("utf-8")).hexdigest()}:
        raise ValueError("observation.table_census does not describe the ground truth")
    if observation["schemas"] != list(SCHEMAS):
        raise ValueError("observation.schemas is invalid")
    roles = observation["roles"]
    if not isinstance(roles, dict) or sorted(roles) != sorted(O7_REQUIRED_READERS):
        raise ValueError("observation.roles must hold exactly the required readers")
    for role in O7_REQUIRED_READERS:
        report = roles[role]
        if report == {"present": False}:
            continue
        _o7_keys(report, _O7_READER_KEYS, f"observation.roles.{role}")
        if report["present"] is not True:
            raise ValueError(f"observation.roles.{role}.present is invalid")
        if report["snapshotSha256"] != {"start": database["snapshotSha256"], "end": database["snapshotSha256"]}:
            raise ValueError(f"{role} was not measured in the snapshot of the identity read")
        if report["transactionSha256"] != {"start": source["transactionSha256"], "end": source["transactionSha256"]}:
            raise ValueError(f"{role} was not measured in the transaction of the identity read")
        if not isinstance(report["tables"], dict) or sorted(report["tables"]) != tables:
            raise ValueError(f"{role} was not measured over every catalogued table")
        scoped = sorted(t for t, e in report["tables"].items() if e.get("tenant_scoped") is True)
        if not isinstance(report["scopeUnset"], dict) or sorted(report["scopeUnset"]) != scoped:
            raise ValueError(f"{role} lacks a scope-unset probe of every tenant-scoped table")
        if type(report["scopeUnsetValueSet"]) is not bool:
            raise ValueError(f"observation.roles.{role}.scopeUnsetValueSet must be a boolean")
        for flag in ("superuser", "bypassrls"):
            if type(report[flag]) is not bool:
                raise ValueError(f"observation.roles.{role}.{flag} must be a boolean")

    if not isinstance(receipt["observations"], dict) or set(receipt["observations"]) != {"O7"}:
        raise ValueError("an O7 receipt carries the O7 observation only")
    row = _o7_keys(receipt["observations"]["O7"], _O7_ROW_KEYS, "observations.O7")
    if row["status"] not in O7_ROW_STATUSES:
        raise ValueError("observations.O7.status is outside the record-only vocabulary")
    expected = o7_outcome(observation, target_class=source["targetClass"],
                          tenant_guc_defaults=source["tenantGucDefaults"], baseline=baseline,
                          failed_probes_unexercised=not v1)
    if row != expected:
        raise ValueError("observations.O7 differs from the row recomputed from the observation")
    if source["inputBindingSha256"] != _o7_binding(receipt):
        raise ValueError("O7 receipt binding mismatch")


def _o7_validate_session_bounds(bounds: object) -> None:
    bounds = _o7_keys(bounds, frozenset({"observer", "latest", "captureDeadlineSeconds"}), "source.sessionBounds")
    for session in ("observer", "latest"):
        values = _o7_keys(bounds[session], _O7_SESSION_BOUND_KEYS, f"source.sessionBounds.{session}")
        for key, value in values.items():
            if type(value) is not str or not O7_FINITE_DURATION.fullmatch(value):
                raise ValueError(f"the {session} session's {key} was not finite")
    if bounds["observer"] != bounds["latest"]:
        raise ValueError("the observer and the second session were not given the same bounds")
    deadline = bounds["captureDeadlineSeconds"]
    if type(deadline) is not int or not 1 <= deadline <= O7_MAX_CAPTURE_DEADLINE_S:
        raise ValueError("source.sessionBounds.captureDeadlineSeconds is invalid")


def _o7_is_historical(payload: object) -> bool:
    return (isinstance(payload, dict) and "schemaVersion" not in payload
            and payload.get("collector") == "tools/collect_rls_evidence.py"
            and isinstance(payload.get("roles"), dict))


def check_o7_input(payload: object) -> dict:
    """The O7 row an input supports.

    An O7 receipt is revalidated under the rules of its own version and its row returned
    as recorded; a v1 receipt does not attest a frozen catalogue, so a consumer that needs
    one must read ``schemaVersion`` (``o7_receipt_note``).  An older collector output (the
    S02 JSON, without ``schemaVersion``) read its catalogue, ground truth and probes in
    separate transactions and names no database identity or snapshot, so it supports
    NOT_OBSERVED only -- whatever verdict it recorded for itself is quoted, never
    re-scored.  Anything else is refused.
    """
    if isinstance(payload, dict) and payload.get("schemaVersion") in O7_SCHEMA_VERSIONS:
        validate_o7_receipt(payload)
        return json.loads(json.dumps(payload["observations"]["O7"]))
    if _o7_is_historical(payload):
        own = payload.get("verdict")
        own = own if own in ("PASS", "VIOLATIONS", "UNMEASURED") else "none recorded"
        return {
            "status": "NOT_OBSERVED",
            "reason": (
                "pre-O7 collect_rls_evidence output: its catalogue, ground truth and probes were read in "
                "separate transactions and it names no database identity or snapshot, so it cannot "
                f"stand for O7 (its own verdict: {own}, not re-scored); "
                f"operational O7 remains {O7_OPERATIONAL_STATUS}"
            ),
            "operationalStatus": O7_OPERATIONAL_STATUS,
        }
    raise ValueError("not an O7 receipt or a recognised collect_rls_evidence output")


def o7_receipt_note(payload: object) -> str:
    """What a validated input attests, for the verification output."""
    version = payload.get("schemaVersion") if isinstance(payload, dict) else None
    if version == O7_SCHEMA_VERSION:
        return f"{version}, catalogue frozen within bounded sessions"
    if version == O7_SCHEMA_VERSION_V1:
        return (f"{version}, historical: verified under v1 rules; one snapshot with the catalogue digested "
                "before and after the read, not frozen, so a catalogue change restored during the read "
                "is not excluded")
    return "pre-O7 collector output"


def read_o7_input(path: Path) -> object:
    """JSON with duplicate keys refused, so a second value cannot hide behind the first."""

    def unique(pairs):
        result = dict(pairs)
        if len(result) != len(pairs):
            raise ValueError("duplicate JSON key")
        return result

    return json.loads(path.read_text(encoding="utf-8"), object_pairs_hook=unique)


def render_o7_markdown(receipt: dict) -> str:
    source, row = receipt["source"], receipt["observations"]["O7"]
    metrics = row["metrics"]
    lines = [
        "# O7 RLS receipt (S08-DB, record-only)",
        "",
        f"- schema `{receipt['schemaVersion']}` · criteria {receipt['criteria']['version']} @ "
        f"`{receipt['criteria']['sourceHead'][:8]}` · code `{receipt['codeSha']}`",
        f"- collector sha256 `{receipt['provenance']['collectorSha256']}` · baseline sha256 "
        f"`{receipt['provenance']['baselineSha256']}`",
        f"- target class `{source['targetClass']}` · database identity "
        f"`{source['database']['databaseIdentitySha256']}` · migration `{source['database']['migrationHead']}`",
        f"- one snapshot `{source['database']['snapshotSha256']}` between {source['snapshotLowerBoundAt']} "
        f"and {source['databaseUpperBoundAt']} (database clock); catalogue `{source['catalogueSha256']}` "
        "unchanged through the end of the read",
        f"- catalogue frozen ({source['catalogueLocks']['mode']} on {len(source['catalogueLocks']['end'])} "
        f"catalogues, authority `{source['catalogueFreezeAuthority']}`); both sessions bounded: lock "
        f"{source['sessionBounds']['observer']['lockTimeout']}, statement "
        f"{source['sessionBounds']['observer']['statementTimeout']}, capture deadline "
        f"{source['sessionBounds']['captureDeadlineSeconds']}s",
        f"- **O7 {row['status']}** · verdict {receipt['verdict']} · operational O7 {row['operationalStatus']}",
        f"- reason: {row['reason']}",
        "",
        "| reader | present | superuser | bypassrls | scope-unset rows | exercised tables |",
        "|---|---|---|---|---|---|",
    ]
    for role in O7_REQUIRED_READERS:
        report = receipt["observation"]["roles"][role]
        if not report.get("present"):
            lines.append(f"| `{role}` | no | - | - | - | - |")
            continue
        unset = sum(_o7_rows(c) for c in report["scopeUnset"].values())
        lines.append(f"| `{role}` | yes | {report['superuser']} | {report['bypassrls']} | {unset} | "
                     f"{metrics['exercisedTables'].get(role, 0)} |")
    lines += ["", f"tenant-scoped tables {metrics['tenantScopedTables']} · ground truth tenant A "
              f"{metrics['groundTruthTenantARows']} / other tenants {metrics['groundTruthOtherTenantRows']} "
              f"rows · violations {metrics['violationCount']} · mismatches {metrics['mismatchCount']} · "
              f"unverifiable identities {metrics['unmeasuredCount']}", ""]
    for heading, items in (("Violations", row["violations"]), ("Catalogue/row mismatches", row["mismatches"]),
                           ("Unverifiable row identities", row["unmeasured"])):
        if items:
            lines += [f"## {heading}", "", "| rule | role | object | detail |", "|---|---|---|---|"]
            for item in items:
                lines.append(f"| {item.get('rule', '-')} | {item.get('role', '-')} | "
                             f"{item.get('table', item.get('function', '-'))} | {item['detail']} |")
            lines.append("")
    return "\n".join(lines)


def _o7_exit(row: dict) -> int:
    return 1 if row.get("status") == "MEASURED_FAIL" else 3


def run_o7(args, dsn_environment: str) -> int:
    """``--o7``: observe, build, validate and write the receipt; nothing is written on refusal."""
    oe = _o7_oe()
    if not args.disposable:
        print("O7 observation refused: the capture freezes cluster-wide catalogues and pauses their writers, "
              "so it runs only on the dedicated disposable fixture (--disposable --authorize-catalogue-freeze); "
              "a --dsn / INV_AUDIT_DSN target is not authorised and operational O7 remains NOT_OBSERVED",
              file=sys.stderr)
        return 2
    if not args.authorize_catalogue_freeze:
        print("O7 observation refused: --authorize-catalogue-freeze must declare that the --disposable server is "
              "a dedicated disposable cluster whose catalogue writers the capture may pause", file=sys.stderr)
        return 2
    secret_dsn = os.environ.get("INV_TEST_ADMIN_DSN")
    if not secret_dsn:
        print("INV_TEST_ADMIN_DSN is required for --disposable", file=sys.stderr)
        return 2
    try:
        with disposable_database(secret_dsn) as (dsn, tenant_a):
            authority = authorize_o7_catalogue_freeze(dsn, dedicated_cluster=True)
            snapshot = collect_o7_snapshot(dsn, args.tenant or tenant_a, authority=authority,
                                           capture_deadline_s=args.o7_capture_deadline)
        target_class = "disposable_fixture"
    except O7Unavailable as error:
        print(f"O7 observation refused: {error}", file=sys.stderr)
        return 2
    except Exception as error:  # connection / catalogue failure: credentials may be in the message
        print(f"observation unavailable: {type(error).__name__}", file=sys.stderr)
        return 2
    try:
        receipt = build_o7_receipt(snapshot, provenance=oe.collect_provenance_at_root(args.executor),
                                   target_class=target_class, dsn_environment=dsn_environment,
                                   baseline=load_baseline(Path(args.baseline)))
        label = args.label or oe.default_label("s08-o7-rls", receipt["codeSha"])
        if not O7_LABEL.fullmatch(label):
            raise ValueError("invalid --label")
        for text in (json.dumps(receipt, ensure_ascii=False, indent=2, sort_keys=True),
                     render_o7_markdown(receipt)):
            assert_no_secrets(text, secret_dsn)
        json_path, _ = oe.write_evidence(receipt, Path(args.out_dir), label, render_markdown=render_o7_markdown)
    except ValueError as error:
        print(f"O7 receipt refused: {error}", file=sys.stderr)
        return 2
    row = receipt["observations"]["O7"]
    print(f"O7 {row['status']}: verdict={receipt['verdict']} readers={row['metrics']['readersPresent']}"
          f" violations={row['metrics']['violationCount']} mismatches={row['metrics']['mismatchCount']}"
          f" scope_unset_rows={row['metrics']['scopeUnsetVisibleRows']} -> {json_path.name}")
    return _o7_exit(row)


def verify_o7(path: Path) -> int:
    """``--o7-verify``: revalidate a receipt or classify an older output."""
    try:
        payload = read_o7_input(path)
        row = check_o7_input(payload)
    except (OSError, ValueError) as error:
        print(f"O7 input refused: {error}", file=sys.stderr)
        return 2
    print(f"O7 {row['status']}: {row['reason']}")
    print(f"input: {o7_receipt_note(payload)}")
    return _o7_exit(row)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--dsn", default=os.environ.get("INV_AUDIT_DSN"),
                        help="owner/superuser DSN able to SET ROLE (default: $INV_AUDIT_DSN); never recorded")
    parser.add_argument("--disposable", action="store_true",
                        help="create a disposable migrated database from $INV_TEST_ADMIN_DSN, measure it, drop it")
    parser.add_argument("--roles", default=",".join(DEFAULT_ROLES), help="comma-separated roles to measure")
    parser.add_argument("--tenant", default=None, help="tenant A uuid (default: first row of inv.tenants)")
    parser.add_argument("--out-dir", default=None,
                        help="output directory (S02 default: docs/vault/30_Development/Evidence/rls-boundary;"
                             " required with --o7)")
    parser.add_argument("--label", default=None, help="file stem (default: rls-<db>-<git>-<utc date>)")
    parser.add_argument("--json", action="store_true", help="also print the JSON payload to stdout")
    parser.add_argument("--note", default=None, help="free-text run condition recorded in the evidence")
    parser.add_argument("--baseline", default=str(BASELINE_PATH), help="reviewed exceptions file (default: tools/rls-boundary-baseline.json)")
    parser.add_argument("--o7", action="store_true",
                        help="write the S08-DB O7 receipt instead: inv_app and inv_kernel, role attributes,"
                             " catalogue and ground truth in one REPEATABLE READ snapshot (record-only)")
    parser.add_argument("--o7-verify", default=None, metavar="RECEIPT",
                        help="revalidate an O7 receipt, or classify an older collector output, and exit")
    parser.add_argument("--executor", default="collect-rls-evidence-o7",
                        help="executor label recorded in an O7 receipt")
    parser.add_argument("--o7-capture-deadline", type=int, default=120, metavar="SECONDS",
                        help="with --o7: the whole protected read must end within this many seconds"
                             f" (1-{O7_MAX_CAPTURE_DEADLINE_S}); otherwise it is refused and nothing is written")
    parser.add_argument("--authorize-catalogue-freeze", action="store_true",
                        help="with --o7 --disposable: declare that $INV_TEST_ADMIN_DSN is a dedicated disposable"
                             " PostgreSQL cluster whose catalogue writers the O7 capture may pause")
    args = parser.parse_args(argv)
    if args.o7_verify:
        return verify_o7(Path(args.o7_verify))
    if args.o7:
        if not args.out_dir:
            print("--out-dir is required with --o7", file=sys.stderr)
            return 2
        if args.disposable:
            environment = "INV_TEST_ADMIN_DSN"
        elif args.dsn and args.dsn == os.environ.get("INV_AUDIT_DSN"):
            environment = "INV_AUDIT_DSN"
        else:
            environment = "argument"
        return run_o7(args, environment)
    roles = tuple(r.strip() for r in args.roles.split(",") if r.strip())
    try:
        if args.disposable:
            admin = os.environ.get("INV_TEST_ADMIN_DSN")
            if not admin:
                print("INV_TEST_ADMIN_DSN is required for --disposable", file=sys.stderr)
                return 2
            with disposable_database(admin) as (dsn, tenant_a):
                observation = collect(dsn, roles, args.tenant or tenant_a)
        else:
            if not args.dsn:
                print("--dsn or INV_AUDIT_DSN is required", file=sys.stderr)
                return 2
            dsn = args.dsn
            observation = collect(dsn, roles, args.tenant)
    except Exception as error:  # connection / catalogue failure: credentials may be in the message
        print(f"observation unavailable: {type(error).__name__}", file=sys.stderr)
        return 2
    observation["note"] = args.note
    baseline = load_baseline(Path(args.baseline))
    violations, accepted = apply_baseline(evaluate(observation), baseline)
    unmeasured, accepted_unmeasured = apply_baseline(unverified_identities(observation), baseline)
    accepted += accepted_unmeasured
    result = verdict(violations, unmeasured)
    label = args.label or "rls-{}-{}-{}".format(
        observation["database"]["name"], observation["git_sha"] or "nogit",
        dt.datetime.now(dt.timezone.utc).strftime("%Y%m%d"))
    json_path, md_path = write_evidence(observation, violations, Path(args.out_dir or DEFAULT_OUT_DIR), label, dsn,
                                        accepted, unmeasured)
    if args.json:
        print(json.dumps({**observation, "violations": violations}, indent=2, ensure_ascii=False, sort_keys=True))
    print(f"{result if not violations else 'VIOLATIONS ' + str(len(violations))}: roles={len(observation['roles'])}"
          f" tables={len(observation['ground_truth'])} definer_functions={len(observation['definer_functions'])}"
          f" accepted={len(accepted)} unmeasured={len(unmeasured)}"
          f" -> {md_path.relative_to(REPO_ROOT) if md_path.is_relative_to(REPO_ROOT) else md_path}")
    for v in violations:
        print(f"  {v['rule']} {v.get('role', '')} {v.get('table', v.get('function', ''))}: {v['detail']}")
    for u in unmeasured:
        print(f"  unmeasured {u['role']} {u['table']}: {u['detail']}")
    return {"PASS": 0, "VIOLATIONS": 1, "UNMEASURED": 3}[result]


if __name__ == "__main__":
    sys.exit(main())
