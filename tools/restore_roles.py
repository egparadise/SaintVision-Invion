"""Role policy for independent PG16 restores. Never execute archive-generated role SQL."""

import re
from collections import Counter
from psycopg import sql

from migration_graph import chain

# First migration which needs each group. Only these two groups inherit.
INHERIT = {"inv_app", "inv_kernel"}
INTRODUCED = {
    "inv_app": 1,
    "inv_kernel": 19,
    "inv_discovery_issuer": 45,
    "inv_discovery_issuer_guard": 45,
    "inv_audit_writer": 47,
    "inv_cancel_bridge_owner": 56,
    "inv_slo_reader": 72,
    "inv_renewal_worker": 76,
    "inv_business_start_owner": 80,
    "inv_project_link_owner": 82,
    "inv_deployment_guard_owner": 83,
    "inv_stored_measurement_owner": 85,
    "inv_model_lineage_owner": 86,
    "inv_business_fleet_owner": 87,
    "inv_project_authority_owner": 89,
    "inv_single_approval_owner": 91,
}
# A pilot login may own ACLs. It is represented by an inert role only.
PILOT = "inv_lan_runtime"


class UnknownRoles(ValueError):
    def __init__(self, names):
        self.names = sorted(names)
        super().__init__("Unlisted restore role dependency")


def policy(heads, required):
    if (
        not isinstance(heads, list)
        or len(heads) != 1
        or heads[0] not in {r.revision for r in chain()}
    ):
        raise ValueError("A single known source revision is required")
    revision = int(heads[0].split("_")[0])
    allowed = {role for role, first in INTRODUCED.items() if first <= revision}
    if PILOT in required:
        allowed.add(PILOT)
    unknown = required - allowed - {"postgres", "pg_database_owner"}
    if unknown:
        raise UnknownRoles(unknown)
    return {name: name in INHERIT or name == PILOT for name in sorted(allowed)}


def prepare(conn, roles):
    """Check all existing roles before creating any. No role is altered."""
    rows = conn.execute(
        """
        SELECT rolname,rolinherit,rolcanlogin OR rolsuper OR rolcreatedb OR rolcreaterole
          OR rolreplication OR rolbypassrls OR rolconnlimit<>-1 OR rolvaliduntil IS NOT NULL
          OR EXISTS (SELECT FROM pg_catalog.pg_db_role_setting WHERE setrole=r.oid)
          OR EXISTS (SELECT FROM pg_catalog.pg_auth_members WHERE roleid=r.oid OR member=r.oid)
          OR EXISTS (SELECT FROM pg_catalog.pg_shdepend WHERE refclassid='pg_authid'::regclass AND refobjid=r.oid)
        FROM pg_catalog.pg_roles r WHERE rolname=ANY(%s)
    """,
        (list(roles),),
    ).fetchall()
    if any(unsafe or roles[name] != inherit for name, inherit, unsafe in rows):
        raise ValueError("Existing restore role differs or is already in use")
    for name in sorted(set(roles) - {row[0] for row in rows}):
        conn.execute(
            sql.SQL(
                "CREATE ROLE {} NOLOGIN {} NOSUPERUSER NOBYPASSRLS "
                "NOCREATEDB NOCREATEROLE NOREPLICATION"
            ).format(sql.Identifier(name), sql.SQL("INHERIT" if roles[name] else "NOINHERIT"))
        )


# pg_restore --schema-only output, not application SQL. Keep quoted names, string
# literals and entire function bodies opaque, even if they contain GRANT or ';'.
TOKEN = re.compile(
    r"(?P<skip>\s+|--[^\n]*|\\(?:un)?restrict [^\n]*)"
    r'|(?P<quoted>"(?:[^"]|"")*")|(?P<literal>\'(?:[^\']|\'\')*\')'
    r"|(?P<body>\$(?P<tag>[A-Za-z_]\w*|)\$.*?\$(?P=tag)\$)"
    r"|[A-Za-z_][\w$]*|[0-9]+|.",
    re.S,
)


def statements(script):
    current = []
    for token in TOKEN.finditer(script):
        if token.lastgroup == "skip":
            continue
        value = token.group()
        if value == ";":
            if current:
                yield tuple(current)
            current = []
        else:
            current.append(value)
    if current:
        raise ValueError("Incomplete archive schema")


def names(tokens, offset):
    while True:
        role = tokens[offset]
        if role.startswith('"'):
            yield role[1:-1].replace('""', '"')
        elif not re.fullmatch(r"[A-Za-z_][\w$]*", role):
            raise ValueError("Unrecognized role identifier")
        elif role != "PUBLIC":
            yield role
        offset += 1
        if offset == len(tokens) or tokens[offset] != ",":
            break
        offset += 1


def inspect_schema(client, archive):
    """Compare the security DDL before and after, without retaining its text."""
    result = client.run("pg_restore", ["--schema-only", "--file=-"], stdin=archive)
    if result.returncode or not result.stdout:
        raise ValueError("Cannot inspect backup schema")
    required, security = set(), Counter()
    for stmt in statements(result.stdout.decode("utf-8")):
        if stmt[0] == "ALTER" and stmt[-3:-1] == ("OWNER", "TO"):
            required.update(names(stmt, len(stmt) - 1))
        elif stmt[:3] == ("ALTER", "DEFAULT", "PRIVILEGES") or stmt[0] in ("GRANT", "REVOKE"):
            if stmt[:5] == ("ALTER", "DEFAULT", "PRIVILEGES", "FOR", "ROLE"):
                required.update(names(stmt, 5))
            action = "TO" if "GRANT" in stmt[: stmt.index("ON")] else "FROM"
            required.update(names(stmt, stmt.index(action, stmt.index("ON") + 1) + 1))
        elif stmt[:2] in (("CREATE", "POLICY"), ("ALTER", "POLICY")):
            if "TO" in stmt:
                required.update(names(stmt, stmt.index("TO") + 1))
        elif stmt[:3] == ("SET", "SESSION", "AUTHORIZATION"):
            required.update(names(stmt, 3))
        elif stmt[:4] == ("CREATE", "USER", "MAPPING", "FOR"):
            required.update(names(stmt, 4))
        elif not (
            stmt[-3:] == ("ROW", "LEVEL", "SECURITY")
            or stmt[:2] in (("CREATE", "FUNCTION"), ("CREATE", "PROCEDURE"))
            and "DEFINER" in stmt
        ):
            continue
        security[stmt] += 1
    if not security or not required:
        raise ValueError("Empty archive security inventory")
    return required, security
