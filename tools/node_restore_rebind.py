"""Rebind per-database role names in a closed, restored PostgreSQL database."""

from contextlib import contextmanager
import hashlib
import json
from pathlib import Path
import re

from psycopg import Rollback, sql
from psycopg.pq import TransactionStatus
from psycopg.rows import dict_row

import check_transition_definer_profile as profile_audit
from install_transition_guards import (
    OVERLAP_OPERATOR,
    OVERLAP_OWNERS,
    OVERLAP_ROUTINES,
    grant_kill_reader,
    grant_rights,
    require,
)
from install_renewal_departures import READ_RIGHTS, GUARD_RIGHTS, READ, GUARD, FENCE_READ
from node_first_record_install import create_cutover_roles, grant_cutover_access


PREFIXES = ("sv_cutover_login_", "sv_cutover_read_", "sv_cutover_first_", "sv_kill_proof_")
OVERLAP = "sv_overlap_operator_"
OVERLAP_PREFIXES = (OVERLAP, *(f"sv_overlap_{name}_" for name, _, _ in OVERLAP_OWNERS))
EXTRA_PREFIXES = ("sv_overlap_departure_", "sv_overlap_departure_guard_")
ALL_PREFIXES = PREFIXES + OVERLAP_PREFIXES + EXTRA_PREFIXES
KILL = "sv_transition.approved_kill(uuid, uuid)"
# Routine signature -> prefix of the per-database role that owns it.
KILL_OWNER = {KILL: "sv_kill_proof_"}
OVERLAP_FUNCTION_OWNERS = {
    "sv_transition." + signature.replace(",", ", "): f"sv_overlap_{name}_"
    for signature, name in OVERLAP_ROUTINES
}
# Relations that existed when the transition guards were installed. A missing reader grant on
# one of them was removed, not forgotten, and is never filled.
READER_BASELINE = Path(__file__).with_name("transition-reader-baseline.json")
PLACEHOLDER = "sv_restore placeholder role {role} for source {source} target {target}"
REHEARSAL = "sv_restore rehearsal role {role} for source {source} target {target}"
REHEARSED = "sv_restore rehearsal database {target}"
KEPT = ", kept on request"
REHEARSAL_DATABASE = "^inv_drill_[0-9a-f]{32}$"
REHEARSAL_LOCK = 0x73766472  # High half of the advisory key; the low half is the database OID.
ACL_QUERY = """
WITH objects(kind, schema, object, field, grants, routine_owner) AS (
 SELECT 'SCHEMA', NULL, nspname, NULL, nspacl, 0::oid FROM pg_namespace
 UNION ALL SELECT CASE WHEN c.relkind='S' THEN 'SEQUENCE' ELSE 'TABLE' END,
   n.nspname,c.relname,NULL,c.relacl,0 FROM pg_class c JOIN pg_namespace n ON n.oid=c.relnamespace
 UNION ALL SELECT 'COLUMN',n.nspname,c.relname,a.attname,a.attacl,0 FROM pg_attribute a
   JOIN pg_class c ON c.oid=a.attrelid JOIN pg_namespace n ON n.oid=c.relnamespace
   WHERE NOT a.attisdropped  -- a dropped column keeps its old entry
 UNION ALL SELECT 'FUNCTION',n.nspname,p.proname,oidvectortypes(p.proargtypes),p.proacl,p.proowner
   FROM pg_proc p JOIN pg_namespace n ON n.oid=p.pronamespace
 UNION ALL SELECT 'DEFAULT',n.nspname,d.defaclobjtype::text,pg_get_userbyid(d.defaclrole),d.defaclacl,0
   FROM pg_default_acl d LEFT JOIN pg_namespace n ON n.oid=d.defaclnamespace
)
SELECT kind,schema,object,field,a.privilege_type,a.is_grantable,pg_get_userbyid(a.grantor)
FROM objects CROSS JOIN LATERAL aclexplode(grants) a
WHERE a.grantee=(SELECT oid FROM pg_roles WHERE rolname=%s)
  -- An owner's own entry follows ALTER FUNCTION OWNER; the pinned profile checks it.
  AND a.grantee<>routine_owner
"""
SYSTEM_ACLS = {
    ("FUNCTION", "pg_catalog", "pg_control_system", ""),
    ("FUNCTION", "pg_catalog", "pg_control_checkpoint", ""),
    ("COLUMN", "pg_catalog", "pg_subscription", "subdbid"),
    ("COLUMN", "pg_catalog", "pg_subscription", "subenabled"),
}


def acl(conn, name):
    return set(conn.execute(ACL_QUERY, (name,)).fetchall())


def revoke(conn, role, row):
    kind, schema, name, field, privilege, _, _ = row
    target = sql.Identifier(name) if kind == "SCHEMA" else sql.Identifier(schema, name)
    require(
        privilege in {"SELECT", "UPDATE", "INSERT", "USAGE", "EXECUTE"},
        "unexpected restore privilege",
    )
    right = sql.SQL(privilege)
    if kind == "DEFAULT":
        require(
            schema and name in ("r", "S") and privilege == "SELECT", "unexpected default privilege"
        )
        conn.execute(
            sql.SQL("ALTER DEFAULT PRIVILEGES FOR ROLE {} IN SCHEMA {} REVOKE SELECT ON {} FROM {}").format(
                sql.Identifier(field),
                sql.Identifier(schema),
                sql.SQL({"r": "TABLES", "S": "SEQUENCES"}[name]),
                sql.Identifier(role),
            )
        )
        return
    if kind == "COLUMN":
        right = sql.SQL("{} ({})").format(right, sql.Identifier(field))
        kind = "TABLE"
    elif kind == "FUNCTION":
        # These are the only routines granted by the two pinned installers.
        require(
            (schema, name, field)
            in {
                ("pg_catalog", "pg_control_system", ""),
                ("pg_catalog", "pg_control_checkpoint", ""),
                ("sv_transition", "overlap_now", ""),
                ("sv_transition", "renewal_departure_read", "uuid, uuid, text"),
                ("sv_transition", "withdrawal_now", ""),
                ("sv_transition", "overlap_lock_fleet", "uuid, uuid"),
                ("sv_transition", "overlap_require_idle", "uuid, uuid, text"),
                ("sv_transition", "approved_kill", "uuid, uuid"),
                ("inv", "lock_approval_mode", "uuid"),
                ("inv", "single_use_proof", "uuid, text, text"),
            },
            "unrecognized restore routine",
        )
        target = sql.SQL("{}({})").format(target, sql.SQL(field))
    conn.execute(
        sql.SQL("REVOKE {} ON {} {} FROM {} RESTRICT").format(
            right, sql.SQL(kind), target, sql.Identifier(role)
        )
    )


# What the installer grants on the functions of migration 0091; an earlier archive has neither.
SINGLE = ("EXECUTE ON FUNCTION inv.lock_approval_mode(uuid)", "EXECUTE ON FUNCTION inv.single_use_proof(uuid,text,text)")


def access(conn, names):
    single = conn.execute("SELECT to_regprocedure('inv.single_use_proof(uuid,text,text)') IS NOT NULL").fetchone()[0]

    def released(rights):
        return [right for right in rights if single or right not in SINGLE]

    grant_cutover_access(conn, names[:3])
    grant_kill_reader(conn, sql.Identifier(names[3]), single=single)
    if len(names) > 4:
        grant_rights(conn, names[4], (*OVERLAP_OPERATOR, *released(SINGLE)))
        if len(names) == len(ALL_PREFIXES):
            grant_rights(conn, names[4], ("EXECUTE ON FUNCTION " + READ,))
            grant_rights(conn, names[-2], released(READ_RIGHTS))
            grant_rights(conn, names[-1], GUARD_RIGHTS)
            grant_rights(conn, names[ALL_PREFIXES.index("sv_overlap_fence_")], FENCE_READ)
        for role, (_, _, rights) in zip(names[5:], OVERLAP_OWNERS):
            grant_rights(conn, role, ("USAGE ON SCHEMA sv_transition", *released(rights)))


def create_roles(conn, names):
    create_cutover_roles(conn, names[:3])
    for name in names[3:]:
        # Authentication provisioning is a separate DBA step after verification.
        options = "LOGIN NOINHERIT PASSWORD NULL" if name.startswith(OVERLAP) else "NOLOGIN NOINHERIT"
        conn.execute(sql.SQL("CREATE ROLE {} {}").format(sql.Identifier(name), sql.SQL(options)))


def closed_target(conn):
    row = conn.execute(
        """
        SELECT d.oid FROM pg_database d JOIN pg_roles r ON r.rolname=session_user
        WHERE d.datname=current_database() AND d.datconnlimit=0 AND d.datdba=r.oid AND r.rolsuper AND current_user=session_user
          AND NOT EXISTS (SELECT FROM pg_stat_activity a WHERE a.datid=d.oid AND a.pid<>pg_backend_pid()
                          AND a.backend_type='client backend')
          AND NOT EXISTS (SELECT FROM pg_prepared_xacts WHERE database=d.datname)
          AND NOT EXISTS (SELECT FROM pg_event_trigger)
        """
    ).fetchone()
    require(row, "restore requires an isolated database with CONNECTION LIMIT 0 and a single DBA")
    return row[0]


def validate_roles(conn, names):
    login, reader, first, kill = names[:4]
    rows = conn.execute(
        """
        SELECT rolname,rolcanlogin,rolbypassrls,rolconnlimit,rolsuper OR rolinherit OR rolcreaterole
               OR rolcreatedb OR rolreplication AS unsafe
        FROM pg_roles WHERE rolname=ANY(%s)""",
        (names,),
    ).fetchall()
    require(len(rows) == len(names), "restored role inventory incomplete")
    for name, can_login, bypass, limit, unsafe in rows:
        require(
            not unsafe
            and can_login == (name.startswith(OVERLAP))
            and bypass == (name == reader)
            and limit == (1 if name in (login, reader, first) else -1),
            "unexpected restored role attributes",
        )
    memberships = conn.execute(
        """
        SELECT r.rolname,m.rolname,a.admin_option,a.inherit_option,a.set_option
        FROM pg_auth_members a JOIN pg_roles r ON r.oid=a.roleid JOIN pg_roles m ON m.oid=a.member
        WHERE r.rolname=ANY(%s) OR m.rolname=ANY(%s)""",
        (names, names),
    ).fetchall()
    require(
        set(memberships)
        == {(reader, login, False, False, True), (first, login, False, False, True)},
        "unexpected restored role membership",
    )
    require(
        not conn.execute(
            """
        SELECT FROM pg_database d CROSS JOIN LATERAL aclexplode(d.datacl) a
        JOIN pg_roles r ON r.oid=a.grantee WHERE d.datname=current_database() AND r.rolname=ANY(%s)
        """,
            (names,),
        ).fetchall(),
        "database-level access on restored roles",
    )


def role_names(source_oid, prefixes=ALL_PREFIXES):
    return [prefix + str(source_oid) for prefix in prefixes]


def existing_roles(conn, names):
    return [
        name
        for (name,) in conn.execute(
            "SELECT rolname::text FROM pg_roles WHERE rolname=ANY(%s) ORDER BY 1", (names,)
        )
    ]


@contextmanager
def recording(created):
    """Forget the roles of a transaction whose body failed: it rolled back and made none.

    A failed COMMIT is raised outside this block and keeps them, because the outcome is unknown.
    """
    before = dict(created or {})
    try:
        yield
    except BaseException:
        if created is not None:
            created.clear()
            created.update(before)
        raise


def prepare_archive_roles(conn, source_oid, *, overlap=None, reuse_abandoned=True, created=None, kept=False):
    """Create inert grantees for pg_restore on a separately provisioned cluster.

    Every name the installer can produce is prepared; rebind removes the ones an archive did
    not use, so ``overlap`` no longer changes anything. When an earlier target of the same
    source failed and was dropped, its placeholders remain in the cluster. They are replaced
    only if each one carries this tool's own superuser-written record of the dropped target.
    Only a rehearsal passes ``created``. It receives the name and OID of every new role before
    the transaction commits, and the roles are recorded as a rehearsal's, not as a restore's.
    """
    require(type(source_oid) is int and 0 < source_oid <= 4294967295, "invalid source database OID")
    names = role_names(source_oid)
    with conn.transaction(), recording(created):
        conn.execute("SET LOCAL search_path=pg_catalog")
        conn.execute("SET LOCAL lock_timeout='5s'")
        conn.execute(
            "LOCK TABLE pg_authid, pg_auth_members, pg_database IN SHARE ROW EXCLUSIVE MODE"
        )
        current = closed_target(conn)
        require(
            not conn.execute(
                "SELECT FROM pg_class c JOIN pg_namespace n ON n.oid=c.relnamespace "
                "WHERE n.nspname NOT LIKE 'pg_%' AND n.nspname<>'information_schema'"
            ).fetchall(),
            "archive roles require a newly created empty restore database",
        )
        existing = existing_roles(conn, names)
        marker = archive_marker(conn, current)
        if existing and marker is not None:
            require(
                marker == role_oids(conn, names) and inert_archive_roles(conn, existing, current),
                "archive role provenance differs",
            )
            return
        require(marker is None, "archive roles missing after preparation")
        if existing and not placeholder_targets(conn, existing, source_oid):
            # The source's own roles: the restore is on the source cluster.
            validate_roles(conn, installed_names(existing, source_oid))
            return
        if existing:
            require(reuse_abandoned, "placeholders of an earlier restore remain")
            drop_abandoned_placeholders(conn, existing, source_oid)
        for name in names:
            conn.execute(sql.SQL("CREATE ROLE {} NOLOGIN NOINHERIT").format(sql.Identifier(name)))
            oid = conn.execute("SELECT oid FROM pg_roles WHERE rolname=%s", (name,)).fetchone()[0]
            if created is not None:
                created[name] = oid
            record = PLACEHOLDER if created is None else REHEARSAL + KEPT * kept
            record = record.format(role=oid, source=source_oid, target=current)
            conn.execute(
                sql.SQL("COMMENT ON ROLE {} IS {}").format(sql.Identifier(name), sql.Literal(record))
            )
        conn.execute(
            sql.SQL("ALTER DATABASE {} SET sv_restore.archive_roles TO {}").format(
                sql.Identifier(conn.info.dbname), sql.Literal(role_oids(conn, names))
            )
        )


def installed_names(existing, source_oid):
    """The complete role set of an installation with or without the overlap roles."""
    overlap = any(name in role_names(source_oid, OVERLAP_PREFIXES) for name in existing)
    extended = any(name in role_names(source_oid, EXTRA_PREFIXES) for name in existing)
    return role_names(source_oid, ALL_PREFIXES if extended else PREFIXES + OVERLAP_PREFIXES if overlap else PREFIXES)


def placeholder_targets(conn, names, source_oid):
    """Restore target OIDs recorded on placeholders. Refuse a mixture or a record of another role.

    COMMENT ON ROLE needs ADMIN on the role or a superuser. A placeholder has no members, so
    only a superuser can have written it, and it names the role's own OID.
    """
    targets, unknown = set(), []
    for name, oid, comment in conn.execute(
        "SELECT rolname,oid,shobj_description(oid,'pg_authid') FROM pg_authid WHERE rolname=ANY(%s)",
        (names,),
    ).fetchall():
        match = re.fullmatch(
            PLACEHOLDER.format(role=oid, source=source_oid, target="([1-9][0-9]{0,9})"), comment or ""
        )
        if match:
            targets.add(int(match[1]))
        else:
            unknown.append(name)
    require(not (targets and unknown), "archive roles of unknown origin remain")
    return targets


def drop_abandoned_placeholders(conn, names, source_oid):
    targets = placeholder_targets(conn, names, source_oid)
    require(len(targets) == 1, "placeholders belong to several restores")
    require(
        not conn.execute("SELECT FROM pg_database WHERE oid=ANY(%s)", (list(targets),)).fetchall(),
        "the earlier restore target still exists",
    )
    # current=0: no dependency in any database, including this one.
    require(inert_archive_roles(conn, names, 0), "abandoned archive roles are no longer inert")
    for name in names:
        conn.execute(sql.SQL("DROP ROLE {}").format(sql.Identifier(name)))


def role_oids(conn, names):
    return conn.execute(
        "SELECT string_agg(oid::text,',' ORDER BY rolname) FROM pg_roles WHERE rolname=ANY(%s)",
        (names,),
    ).fetchone()[0]


def archive_marker(conn, current):
    rows = conn.execute(
        "SELECT split_part(setting,'=',2) FROM pg_db_role_setting, unnest(setconfig) setting "
        "WHERE setrole=0 AND setdatabase=%s AND split_part(setting,'=',1)='sv_restore.archive_roles'",
        (current,),
    ).fetchall()
    require(len(rows) < 2, "ambiguous archive role provenance")
    return rows[0][0] if rows else None


def inert_archive_roles(conn, names, current):
    # Placeholders have no rights on other databases or shared objects and cannot
    # log in, assume another role or be assumed by any nonsuperuser.
    return (
        conn.execute(
            """
        SELECT count(*)=cardinality(%s::text[]) AND coalesce(bool_and(
            NOT (r.rolcanlogin OR r.rolinherit OR r.rolsuper OR r.rolcreatedb OR r.rolcreaterole
                 OR r.rolreplication OR r.rolbypassrls) AND r.rolconnlimit=-1
            AND NOT EXISTS(SELECT FROM pg_db_role_setting s WHERE s.setrole=r.oid) AND r.rolpassword IS NULL
            AND NOT EXISTS(SELECT FROM pg_auth_members a WHERE r.oid IN (a.member,a.roleid))
            AND NOT EXISTS(SELECT FROM pg_shdepend d WHERE d.refclassid='pg_authid'::regclass
                           AND d.refobjid=r.oid AND d.dbid<>%s)
        ),false) FROM pg_authid r WHERE r.rolname=ANY(%s)
        """,
            (names, current, names),
        ).fetchone()
        == (True,)
    )


def assert_access(conn, names):
    # Measure the canonical installer grants inside a savepoint. Discard the probe even
    # on success; unrelated privileges and missing columns are both observable.
    observed = [acl(conn, r) for r in names]
    with conn.transaction(force_rollback=True):
        for role, rights in zip(names, observed):
            for row in rights:
                revoke(conn, role, row)
        access(conn, names)
        require(
            observed == [acl(conn, r) for r in names], "installed role ACL differs from installer"
        )


class ReaderAccessMissing(ValueError):
    """The archive predates the reader's rights on newer tables and differs in nothing else."""

    def __init__(self, missing):
        self.missing = missing
        super().__init__("backup reader lacks SELECT on newer tables")


def fillable(conn, missing, wanted):
    """Names of missing reader rights that the approved read rule covers and time explains.

    Only SELECT, only tables and sequences of the application schemas that the installer did not
    yet know, and the default privileges when the installation predates them altogether. An ACL
    calls every other relation a TABLE too, so the catalog decides: a view can show other data.
    """
    baseline = json.loads(READER_BASELINE.read_text(encoding="utf-8"))
    defaults = {row for row in missing if row[0] == "DEFAULT"}
    if defaults and defaults != {row for row in wanted if row[0] == "DEFAULT"}:
        return None
    for kind, schema, name, _, privilege, grantable, _ in missing - defaults:
        if (
            kind not in ("TABLE", "SEQUENCE")
            or privilege != "SELECT"
            or grantable
            or schema not in baseline["schemas"]
            or f"{schema}.{name}" in baseline["relations"]
        ):
            return None
        if conn.execute(
            "SELECT relkind::text FROM pg_class WHERE oid=to_regclass(format('%%I.%%I',%s::text,%s::text))",
            (schema, name),
        ).fetchone()[0] not in ("r", "p", "S"):
            return None
    return sorted(
        f"{kind} {schema}.{name}" for kind, schema, name, *_ in missing
    )


def confirmation(source_oid, names):
    """What an operator confirms: this exact list for an archive of this source database."""
    value = json.dumps({"names": names, "source": source_oid}, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def migration_only_profile(conn, profile, operator):
    """No fallback for a partly removed extension or an archive with decisions."""
    from install_renewal_departures import table_guards
    table_guards(conn, operator, installed=False)
    for table in ("inv.renewal_departures", "inv.renewal_departure_closures"):
        require(conn.execute("SELECT NOT row_security_active(%s::regclass) AND NOT EXISTS(SELECT FROM "
                             + table + ")",(table,)).fetchone() == (True,), "missing extension for saved decisions")
    require(not conn.execute("""SELECT 1 FROM pg_trigger WHERE tgname IN
        ('renewal_exclusion','renewal_admit','renewal_close') AND NOT tgisinternal""").fetchone(),
        "incomplete renewal extension")
    return earlier_profile(profile)


# What removing the renewal extension leaves: the clear guard of device_withdrawal.sql and the whole profile.
WITHOUT_RENEWAL = {
    "0090": ("ebe3da49cb2c3aa7abf3d74d48ae2f8dc6220855014a3239ac36cc0e2e16a73f",
             "7b17f2f5d63df8710d1625b1855d61c3862f2ccda4992478a44410fabd89efa0"),
    "0091": ("d5b24a172a69ab1433395d6feb36d2ca0be3e5ae89004d176d3b8699cdf5b46b",
             "09f4b333e9ec498315251593163afe8a257791e636831f73920ba70b6842a0b7"),
}


def earlier_profile(profile):
    import copy
    base = copy.deepcopy(profile)
    clear, expected = WITHOUT_RENEWAL["0091" if "baseGrants" in base else "0090"]
    del base["source"]["sqlSHA256"]["0090_renewal_departures.sql"]
    del base["source"]["sqlSHA256"]["withdrawal_clear_verified_survivors.sql"]
    base["functions"]["sv_transition.check_withdrawal_clear(uuid, bigint)"]["definitionSHA256"] = clear
    base["functions"]["sv_transition.overlap_attempt_fence()"]["definitionSHA256"] = (
        "4bfcc4511cdddae4cc49f859f8f9ba4218cfa61f400cee285a0f231b1a05b399")
    for name in ("departureGuard","departureReader"):
        del base["functionOwners"][name]
    for name in (READ.replace(",", ", "),GUARD):
        del base["functions"][name]
    acl = base["functions"]["sv_transition.withdrawal_now()"]["acl"]
    acl.remove(dict(grantee="@role:departureGuard",grantor="@owner",privilege="EXECUTE",grantable=False))
    base["triggerBindings"] = [b for b in base["triggerBindings"] if b["function"] != GUARD]
    if "baseGrants" in base:
        base["baseGrants"]["inv.single_use_proof(uuid, text, text)"].remove("@role:departureReader")
    raw = json.dumps(base,sort_keys=True,separators=(",",":")).encode()
    require(hashlib.sha256(raw).hexdigest() == expected,
            "migration-only transition profile differs")
    return base


def rebind(conn, operator, *, created=None, kept=False):
    """Only a rehearsal passes ``created``: it receives the name and OID of every new role
    before the transaction commits, and each role carries the same record."""
    return _rebind(conn, operator, public_restore=True, created=created, kept=kept)[0]


def list_new_table_rights(conn, operator):
    """First step for an archive with a gap: every check of the rebind, then roll all of it back.

    Returns the reader rights that would be filled and their confirmation hash.
    """
    _, filled, digest = _rebind(conn, operator, public_restore=True, preview=True)
    return filled, digest


def rebind_filling_new_tables(conn, operator, confirmed):
    """Second step: rebind and fill only if the list still has the hash the operator confirmed.

    Returns the database OID and the filled names, and records them on the new reader role.
    Any other difference is refused exactly as in ``rebind``.
    """
    require(re.fullmatch("[0-9a-f]{64}", confirmed or ""), "confirmed list hash required")
    return _rebind(conn, operator, public_restore=True, confirmed=confirmed)[:2]


REV75 = "0075_long_running_executions"
REV89 = "0089_project_authority"
REV90 = "0090_renewal_survivors"
REV91 = "0091_single_operator_approval"
RENEWAL = (REV90, REV91)


def policy_archive(revision):
    """Which released policy judges this revision; 0075 is compared with its own pins on top."""
    return None if revision == REV91 else REV89 if revision == REV89 else REV90


def profile_for(revision):
    return profile_audit.load_profile() if revision == REV91 else profile_audit.archived_profile()


def catalogue_hash(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def verify_0075(conn, findings):
    """Closed restore only. Match b5ecba28 definitions and grants, including the pre-0079 paths."""
    audit = profile_audit.full_audit
    with conn.cursor(row_factory=dict_row) as cur:
        paths = {r["signature"]: r["config"] for r in cur.execute(audit.OTHER_PATH_QUERY)
                 if not r["signature"].startswith("sv_transition.")}
    require(catalogue_hash(paths) == "b340a3b733f233bd0c8a6a7828d0bc05a68096de747efa09832141979a937cb2",
            "0075 catalogue differs")
    functions = {}
    current = audit._policy()["functions"]
    for item in findings:
        name, problems = item["function"], set(item["problems"])
        if name == "<migration>":
            require(problems <= {"migration_revision_mismatch"}, "0075 catalogue differs")
        elif name.startswith("public.") and "definitionSHA256" in item:
            grants = item["executeGrants"]
            require(not any(g["grantable"] for g in grants), "0075 catalogue differs")
            functions[name] = [item["definitionSHA256"], sorted(g["role"] for g in grants)]
            # Definitions (including search_path) and grants are checked against the 0075
            # policy below. Runtime membership and all other problems remain fatal.
            require(problems <= {audit.PATH_PROBLEM, "definition_differs_from_policy",
                                 "execute_grants_differ_from_policy", "unrecognized_privileged_function"},
                    "0075 catalogue differs")
        elif name in current and problems == {"expected_privileged_function_missing"}:
            continue  # The exact 0075 signature set is pinned below.
        elif name.startswith("<search path ") and name[13:-1] in paths:
            require(problems <= {audit.PATH_PROBLEM}, "0075 catalogue differs")
        else:
            require(not problems, "restored transition profile differs")
    require(catalogue_hash(functions) == "bfc22acf568e4eaf65b13a6450a1a10ac6c2911bfefb98f68b7f39d44eb96ae2",
            "0075 catalogue differs")


def archive_revision(conn, expected=None):
    rows = conn.execute("SELECT version_num FROM public.alembic_version").fetchall()
    require(len(rows) == 1, "expected one restored migration revision")
    revision = rows[0][0]
    if expected:
        require(revision == expected, "unexpected archive revision")
    if revision not in (REV75, REV89, *RENEWAL):
        number = revision[:4]
        if number in {f"{i:04}" for i in range(76, 89)}:
            raise ValueError(f"unsupported restore revision {number}")
        raise ValueError("unknown restore revision")
    tables = conn.execute("SELECT to_regclass('inv.renewal_departures') IS NOT NULL, "
                          "to_regclass('inv.renewal_departure_closures') IS NOT NULL").fetchone()
    routines = conn.execute("SELECT to_regprocedure(%s) IS NOT NULL,to_regprocedure(%s) IS NOT NULL",
                            (READ, GUARD)).fetchone()
    if revision not in RENEWAL:
        require(tables == routines == (False, False), "unexpected 0090 objects before migration")
    else:
        require(all(tables), "missing 0090 tables")
        require(routines[0] == routines[1], "incomplete renewal extension")
    if not expected and revision in (REV75, REV89):
        # Pinned from PG16 migrations with the three transition columns. Dropped attribute numbers change on pg_restore.
        with conn.cursor(row_factory=dict_row) as cur:
            columns = cur.execute("""
                SELECT c.relname,c.relkind,a.attname,format_type(a.atttypid,a.atttypmod) typ
                FROM pg_class c JOIN pg_attribute a ON a.attrelid=c.oid
                WHERE c.relnamespace='inv'::regnamespace AND c.relkind IN ('r','p','S')
                  AND a.attnum>0 AND NOT a.attisdropped ORDER BY c.relname COLLATE "C",a.attnum
            """).fetchall()
        require(catalogue_hash(columns) == {
            REV75: "6b3f11ed1b8a36087a658814031290e7cdf8ad3df0424319b7fcc1366c767580",
            REV89: "e19e589a76ca636e4b3a2a966984b2c67da130df153fcc4c52a8954bdcc3a0a9",
        }[revision], "restored migration schema differs")
    return revision, routines


def audit_rebound(conn, operator):
    """Recheck the closed copy in a fresh read-only snapshot, never the operating source."""
    with conn.transaction():
        conn.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY")
        conn.execute("SET LOCAL search_path=pg_catalog")
        closed_target(conn)
        revision, routines = archive_revision(conn)
        profile = profile_for(revision)
        if revision not in RENEWAL:
            mode = "pre-0090"
            profile = earlier_profile(profile)
        elif not any(routines):
            mode = "migration-only"
            profile = migration_only_profile(conn, profile, operator)
        else:
            mode = "extended"
            extension_ready(conn, revision)
        findings = profile_audit.audit_declared(conn, "transition", operator, profile,
                                                archive=policy_archive(revision))
        if revision == REV75:
            verify_0075(conn, findings)
            # The independent 0075 policy has verified every finding or raised.
            findings = [dict(item, problems=[]) for item in findings
                        if item["problems"] != ["expected_privileged_function_missing"]]
        return findings, {"restoreRevision": revision, "renewalProfile": mode}


def extension_ready(conn, revision):
    """The same complete check for both releases; they differ in the text of one guard only."""
    from install_renewal_departures import ready
    guard = profile_for(revision)["functions"]["sv_transition.check_withdrawal_clear(uuid, bigint)"]
    ready(conn, clear=guard["definitionSHA256"])


def _rebind(conn, operator, *, expected=None, public_restore=False, confirmed=None,
            preview=False, created=None, kept=False):
    require(conn.info.transaction_status == TransactionStatus.IDLE, "fresh DBA connection required")
    with conn.transaction() as outer, recording(created):
        conn.execute("SET TRANSACTION ISOLATION LEVEL SERIALIZABLE")
        conn.execute("SET LOCAL search_path=pg_catalog")
        conn.execute("SET LOCAL lock_timeout='5s'")
        # Serialize all DB-local ownership and role/ACL changes against other installers.
        # pg_class comes last: an autovacuum worker holds its catalog and then updates pg_class.
        conn.execute(
            "LOCK TABLE pg_authid, pg_auth_members, pg_database, pg_proc, pg_namespace, "
            "pg_attribute, pg_event_trigger, pg_default_acl, pg_class IN SHARE ROW EXCLUSIVE MODE"
        )
        current = closed_target(conn)
        require(
            conn.execute(
                "SELECT ledger_operator FROM sv_transition.installation_authority WHERE singleton"
            ).fetchall()
            == [(operator,)],
            "restored operator differs",
        )
        # The same minimum as the installer, also for an installation without the overlap block.
        require(
            conn.execute("SELECT to_regclass('inv.execution_sessions') IS NOT NULL").fetchone()[0],
            "restored application schema is older than 0075; this release cannot rebind it",
        )
        # The independent verifier declares an exact revision before the transaction.
        require(public_restore or expected, "archive revision required")
        revision, present = archive_revision(conn, None if public_restore else expected)
        profile = profile_for(revision)
        require(profile["status"] == "pinned", "restore profile must be pinned")
        with conn.cursor(row_factory=dict_row) as cur:
            procs = cur.execute(
                profile_audit.FUNCTION_QUERY, profile["installationMarker"]
            ).fetchall()
        owners, prefixes = dict(KILL_OWNER), PREFIXES
        if conn.execute(
            "SELECT to_regclass('sv_transition.overlap_attempts') IS NOT NULL"
        ).fetchone()[0]:
            require(
                "node_overlap_attempts.sql" in profile["source"]["sqlSHA256"],
                "restored overlap installation needs its pinned transition profile",
            )
            owners.update(OVERLAP_FUNCTION_OWNERS)
            if revision not in RENEWAL:
                profile = earlier_profile(profile)
                prefixes = PREFIXES + OVERLAP_PREFIXES
            elif present == (False,False):
                profile = migration_only_profile(conn,profile,operator)
                prefixes = PREFIXES + OVERLAP_PREFIXES
            else:
                require(all(present), "incomplete renewal extension")
                owners.update({READ.replace(",", ", "): EXTRA_PREFIXES[0], GUARD: EXTRA_PREFIXES[1]})
                prefixes = ALL_PREFIXES
        found = {r["signature"]: r for r in procs if r["signature"] in owners}
        require(set(found) == set(owners), "missing protected routine")
        match = re.fullmatch(r"sv_kill_proof_([1-9][0-9]{0,9})", found[KILL]["owner"])
        require(match and int(match[1]) <= 4294967295, "unexpected restored function owner")
        old = int(match[1])
        schema_owner = conn.execute(
            "SELECT pg_get_userbyid(nspowner) FROM pg_namespace WHERE nspname='sv_transition'"
        ).fetchone()[0]
        named = profile_audit.access_names(profile, old)
        for signature, prefix in owners.items():
            require(
                not profile_audit._compare(
                    profile["functions"][signature], found[signature], prefix + str(old),
                    schema_owner, True, operator, named,
                ),
                "restored function or EXECUTE ACL differs",
            )
        before = role_names(old, prefixes)
        after = role_names(current, prefixes)
        marker = archive_marker(conn, current)
        placeholders = []
        if marker is None:
            validate_roles(conn, before)
        else:
            placeholders = existing_roles(conn, role_names(old))
            require(
                set(before) <= set(placeholders)
                and marker == role_oids(conn, placeholders)
                and inert_archive_roles(conn, placeholders, current),
                "archive role provenance differs",
            )
            if old == current:
                renamed = {}
                for name in placeholders:
                    oid = conn.execute(
                        "SELECT oid FROM pg_roles WHERE rolname=%s", (name,)
                    ).fetchone()[0]
                    renamed[name] = "sv_restore_inert_" + str(oid)
                    conn.execute(
                        sql.SQL("ALTER ROLE {} RENAME TO {}").format(
                            sql.Identifier(name), sql.Identifier(renamed[name])
                        )
                    )
                before = [renamed[name] for name in before]
                placeholders = list(renamed.values())
        filled = []
        require(
            confirmed is None or old != current or marker is not None, "database is already rebound"
        )
        if old != current or marker is not None:
            require(
                not conn.execute(
                    "SELECT 1 FROM pg_roles WHERE rolname=ANY(%s)", (after,)
                ).fetchone(),
                "target database role already exists",
            )
            create_roles(conn, after)
            if created is not None:
                created.update(
                    conn.execute(
                        "SELECT rolname::text,oid FROM pg_roles WHERE rolname=ANY(%s)", (after,)
                    ).fetchall()
                )
                # The same record on the roles outlives a killed rehearsal: see reclaim_rehearsal.
                for name in after:
                    conn.execute(
                        sql.SQL("COMMENT ON ROLE {} IS {}").format(
                            sql.Identifier(name),
                            sql.Literal(
                                (REHEARSAL + KEPT * kept).format(
                                    role=created[name], source=current, target=current
                                )
                            ),
                        )
                    )
            access(conn, after)
            for source, target in zip(before, after):
                prior, wanted = acl(conn, source), acl(conn, target)
                # pg_dump omits the explicitly installed ACLs on system routines and columns.
                missing = {r for r in wanted - prior if r[:4] not in SYSTEM_ACLS}
                if missing and target == after[1]:
                    filled = fillable(conn, missing, wanted)
                    missing = set() if filled else missing
                require(
                    prior <= wanted and not missing,
                    "restored database grants differ from installer",
                )
                for row in prior:
                    revoke(conn, source, row)
            require(confirmed is None or filled, "the list to fill differs from the confirmed one")
            if filled:
                # Reached only after every role compared equal otherwise.
                if confirmed is None and not preview:
                    raise ReaderAccessMissing(filled)
                require(
                    preview or confirmed == confirmation(old, filled),
                    "the list to fill differs from the confirmed one",
                )
                conn.execute(
                    sql.SQL("COMMENT ON ROLE {} IS {}").format(
                        sql.Identifier(after[1]),
                        sql.Literal(
                            f"sv_restore filled reader rights from source {old}, confirmed as "
                            f"{confirmation(old, filled)}: " + json.dumps(filled)
                        ),
                    )
                )
            for signature, prefix in owners.items():
                conn.execute(
                    sql.SQL("ALTER FUNCTION {} OWNER TO {}").format(
                        sql.SQL(signature), sql.Identifier(prefix + str(current))
                    )
                )
            require(
                not conn.execute(
                    """SELECT 1 FROM pg_shdepend d JOIN pg_roles r ON r.oid=d.refobjid
                         WHERE d.refclassid='pg_authid'::regclass AND r.rolname=ANY(%s) AND d.dbid=%s""",
                    (before, current),
                ).fetchone(),
                "old database role dependencies remain",
            )
        if marker is not None:
            for name in placeholders:
                conn.execute(sql.SQL("DROP ROLE {}").format(sql.Identifier(name)))
            conn.execute(
                sql.SQL("ALTER DATABASE {} RESET sv_restore.archive_roles").format(
                    sql.Identifier(conn.info.dbname)
                )
            )
        # PostgreSQL gives PUBLIC this right on every new database and pg_dump does not carry the
        # source's revocation. Anybody else's right stays and fails the audit below.
        conn.execute(
            sql.SQL("REVOKE TEMPORARY ON DATABASE {} FROM PUBLIC").format(
                sql.Identifier(conn.info.dbname)
            )
        )
        validate_roles(conn, after)
        assert_access(conn, after)
        if prefixes == ALL_PREFIXES:
            extension_ready(conn, revision)
        findings = profile_audit.audit_declared(conn, "transition", operator=operator, profile=profile,
                                                archive=policy_archive(revision))
        if revision == REV75:
            verify_0075(conn, findings)
        else:
            require(not any(f["problems"] for f in findings), "restored transition profile differs")
        closed_target(conn)
        if preview:
            raise Rollback(outer)
    return current, filled, confirmation(old, filled)


def scoped_roles(conn):
    """Every role this tool or the installer names after a database: name -> (OID, named database OID)."""
    pattern = "^(" + "|".join(ALL_PREFIXES) + ")([1-9][0-9]{0,9})$"
    return {
        name: (oid, int(database))
        for name, oid, database in conn.execute(
            "SELECT rolname::text,oid,(regexp_match(rolname,%s))[2] FROM pg_catalog.pg_roles "
            "WHERE rolname ~ %s",
            (pattern, pattern),
        ).fetchall()
    }


def role_records(conn):
    """(name, OID, record) of every per-database role; the record is None unless it names that OID."""
    rows = []
    for name, (oid, database) in sorted(scoped_roles(conn).items()):
        comment = conn.execute(
            "SELECT pg_catalog.shobj_description(%s::oid,'pg_authid')", (oid,)
        ).fetchone()[0]
        record = None
        for form, rehearsal, kept in (
            (PLACEHOLDER, False, False), (REHEARSAL, True, False), (REHEARSAL + KEPT, True, True),
        ):
            match = re.fullmatch(
                form.format(role=oid, source=database, target="([1-9][0-9]{0,9})"), comment or ""
            )
            if match:
                target = int(match[1])
                record = {"target": target, "rehearsal": rehearsal, "kept": kept,
                          "placeholder": not rehearsal or target != database}
        rows.append((name, oid, record))
    return rows


def leftover_roles(conn):
    """Report, never remove, per-database roles whose database no longer exists.

    A placeholder is named after a database of another cluster, whose OID can also exist here.
    It belongs to the restore target in its record, so that target decides.
    """
    databases = {oid for (oid,) in conn.execute("SELECT oid FROM pg_catalog.pg_database")}
    details = {
        name: (login, bypass)
        for name, login, bypass in conn.execute(
            "SELECT rolname::text,rolcanlogin,rolbypassrls "
            "FROM pg_catalog.pg_roles WHERE rolname LIKE 'sv\\_%'"
        ).fetchall()
    }
    found = []
    scoped = scoped_roles(conn)
    for name, _, record in role_records(conn):
        login, bypass = details[name]
        if (record["target"] if record else scoped[name][1]) not in databases:
            found.append(
                {
                    "role": name,
                    "canLogin": login,
                    "bypassRLS": bypass,
                    "restorePlaceholder": record is not None and record["placeholder"],
                }
            )
    return found


def drop_rehearsal_roles(conn, target_oid, created):
    """Remove exactly the roles one finished rehearsal recorded, after its database is dropped.

    ``created`` maps names to OIDs, recorded in the transactions that created them. All or
    nothing: a role that was replaced or renamed, that anything still depends on, or that has a
    membership with any other role stops the cleanup. Returns removed names and problems.
    """
    with conn.transaction():
        conn.execute("SET LOCAL search_path=pg_catalog")
        conn.execute("SET LOCAL lock_timeout='5s'")
        conn.execute("LOCK TABLE pg_authid, pg_auth_members IN SHARE ROW EXCLUSIVE MODE")
        if conn.execute("SELECT FROM pg_database WHERE oid=%s", (target_oid,)).fetchall():
            return [], ["rehearsal database still exists"]
        oids, problems = list(created.values()), []
        present = conn.execute(
            "SELECT rolname::text,oid FROM pg_roles WHERE rolname=ANY(%s) OR oid=ANY(%s) ORDER BY 1",
            (list(created), oids),
        ).fetchall()
        for name, oid in present:
            if created.get(name) != oid:
                problems.append(f"{name} was replaced or renamed")
        for (name,) in conn.execute(
            "SELECT DISTINCT r.rolname::text FROM pg_shdepend d JOIN pg_roles r ON r.oid=d.refobjid "
            "WHERE d.refclassid='pg_authid'::regclass AND d.refobjid=ANY(%s) ORDER BY 1",
            (oids,),
        ).fetchall():
            problems.append(f"{name} is still used")
        for role, member in conn.execute(
            "SELECT pg_get_userbyid(roleid)::text,pg_get_userbyid(member)::text FROM pg_auth_members "
            "WHERE (roleid=ANY(%s)) <> (member=ANY(%s)) ORDER BY 1,2",
            (oids, oids),
        ).fetchall():
            problems.append(f"{member} is a member of {role}")
        if problems:
            return [], problems
        for name, _ in present:
            conn.execute(sql.SQL("DROP ROLE {}").format(sql.Identifier(name)))
    return [name for name, _ in present], []


def rehearsal_database_record(target_oid, kept):
    return (REHEARSED + KEPT * kept).format(target=target_oid)


def mark_rehearsal(conn, target_oid, database, *, kept=False):
    """Record a new rehearsal database, and show for the life of this session that it runs."""
    hold_rehearsal(conn, target_oid)
    conn.execute(
        sql.SQL("COMMENT ON DATABASE {} IS {}").format(
            sql.Identifier(database), sql.Literal(rehearsal_database_record(target_oid, kept))
        )
    )


def hold_rehearsal(conn, target_oid):
    conn.execute("SELECT pg_advisory_lock(%s::bigint)", (REHEARSAL_LOCK << 32 | target_oid,))


def running_rehearsals(conn):
    # pg_locks covers every database, so the administration databases need not be the same.
    return {
        oid
        for (oid,) in conn.execute(
            "SELECT objid FROM pg_catalog.pg_locks WHERE locktype='advisory' AND classid=%s "
            "AND objsubid=1 AND granted",
            (REHEARSAL_LOCK,),
        )
    }


def rehearsal_targets(conn):
    """Every recorded rehearsal: target OID -> its database, its roles and whether it was kept.

    Only this tool's own records count. A database name or a closed database proves nothing.
    """
    found = {}

    def entry(oid, kept):
        row = found.setdefault(oid, {"database": None, "roles": {}, "kept": kept})
        row["kept"] = row["kept"] or kept
        return row

    for oid, name, comment in conn.execute(
        "SELECT oid,datname::text,pg_catalog.shobj_description(oid,'pg_database') "
        "FROM pg_catalog.pg_database"
    ).fetchall():
        for kept in (False, True):
            if comment == rehearsal_database_record(oid, kept):
                entry(oid, kept)["database"] = name
    for name, oid, record in role_records(conn):
        if record and record["rehearsal"]:
            entry(record["target"], record["kept"])["roles"][name] = oid
    return found


def list_rehearsals(conn, *, kept):
    """Report recorded rehearsals that no running process owns. Changes nothing."""
    running = running_rehearsals(conn)
    return [
        {"targetOid": oid, "database": row["database"], "roles": sorted(row["roles"])}
        for oid, row in sorted(rehearsal_targets(conn).items())
        if row["kept"] is kept and oid not in running
    ]


def reclaim_rehearsal(conn, target_oid, *, kept=False):
    """Remove what one killed rehearsal left: its closed database, then exactly its recorded roles.

    Independent of the rehearsal process. A running rehearsal holds a session lock that ends
    with its connection. One that was asked to stay needs ``kept``. Returns removed names and
    problems like ``drop_rehearsal_roles``.
    """
    require(conn.info.transaction_status == TransactionStatus.IDLE, "fresh DBA connection required")
    require(type(target_oid) is int and 0 < target_oid <= 4294967295, "invalid rehearsal target OID")
    key = (REHEARSAL_LOCK << 32 | target_oid,)
    require(
        conn.execute("SELECT pg_try_advisory_lock(%s::bigint)", key).fetchone()[0],
        "the rehearsal is still running",
    )
    try:
        # An advisory lock excludes only its own database; the view shows every other holder.
        require(
            conn.execute(
                "SELECT count(*)=1 FROM pg_catalog.pg_locks WHERE locktype='advisory' AND classid=%s "
                "AND objid=%s AND objsubid=1",
                (REHEARSAL_LOCK, target_oid),
            ).fetchone()[0],
            "the rehearsal is still running",
        )
        row = rehearsal_targets(conn).get(target_oid)
        require(row, "no such rehearsal")
        require(row["kept"] is kept, "the rehearsal was kept on request" if row["kept"] else
                "the rehearsal was not kept on request")
        present = conn.execute(
            "SELECT datname::text,datconnlimit FROM pg_catalog.pg_database WHERE oid=%s", (target_oid,)
        ).fetchone()
        if present:
            require(
                present[0] == row["database"]
                and re.fullmatch(REHEARSAL_DATABASE, present[0])
                and present[1] == 0,
                "the target is not a closed rehearsal database",
            )
            # Without FORCE: a pg_restore that outlived its parent still uses it.
            conn.execute(sql.SQL("DROP DATABASE {}").format(sql.Identifier(present[0])))
        return drop_rehearsal_roles(conn, target_oid, row["roles"])
    finally:
        conn.execute("SELECT pg_advisory_unlock(%s::bigint)", key)
