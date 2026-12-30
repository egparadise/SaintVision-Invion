"""Rebind per-database role names in a closed, restored PostgreSQL database."""

import re

from psycopg import sql
from psycopg.pq import TransactionStatus
from psycopg.rows import dict_row

import check_transition_definer_profile as profile_audit
from install_transition_guards import grant_kill_reader, require
from node_first_record_install import create_cutover_roles, grant_cutover_access


PREFIXES = ("sv_cutover_login_", "sv_cutover_read_", "sv_cutover_first_", "sv_kill_proof_")
OVERLAP = "sv_overlap_operator_"
KILL = "sv_transition.approved_kill(uuid, uuid)"
ACL_QUERY = """
WITH objects(kind, schema, object, field, grants) AS (
 SELECT 'SCHEMA', NULL, nspname, NULL, nspacl FROM pg_namespace
 UNION ALL SELECT CASE WHEN c.relkind='S' THEN 'SEQUENCE' ELSE 'TABLE' END,
   n.nspname,c.relname,NULL,c.relacl FROM pg_class c JOIN pg_namespace n ON n.oid=c.relnamespace
 UNION ALL SELECT 'COLUMN',n.nspname,c.relname,a.attname,a.attacl FROM pg_attribute a
   JOIN pg_class c ON c.oid=a.attrelid JOIN pg_namespace n ON n.oid=c.relnamespace
 UNION ALL SELECT 'FUNCTION',n.nspname,p.proname,oidvectortypes(p.proargtypes),p.proacl
   FROM pg_proc p JOIN pg_namespace n ON n.oid=p.pronamespace
)
SELECT kind,schema,object,field,a.privilege_type,a.is_grantable,pg_get_userbyid(a.grantor)
FROM objects CROSS JOIN LATERAL aclexplode(grants) a
WHERE a.grantee=(SELECT oid FROM pg_roles WHERE rolname=%s)
  AND (kind<>'FUNCTION' OR (schema, object)<>('sv_transition','approved_kill'))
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
                ("sv_transition", "overlap_lock_fleet", "uuid, uuid"),
            },
            "unrecognized restore routine",
        )
        target = sql.SQL("{}({})").format(target, sql.SQL(field))
    conn.execute(
        sql.SQL("REVOKE {} ON {} {} FROM {} RESTRICT").format(
            right, sql.SQL(kind), target, sql.Identifier(role)
        )
    )


def overlap_access(conn, role):
    for rights in (
        "USAGE ON SCHEMA inv,sv_transition",
        "SELECT ON sv_transition.membership_withdrawals,sv_transition.closed_node_steps,sv_transition.operations,sv_transition.overlap_withdrawal_closures",
        "SELECT,INSERT,UPDATE(archive_sha,superseded_by) ON sv_transition.overlap_attempts",
        "EXECUTE ON FUNCTION sv_transition.overlap_now(),sv_transition.overlap_lock_fleet(uuid,uuid)",
    ):
        conn.execute(sql.SQL("GRANT {} TO {}").format(sql.SQL(rights), sql.Identifier(role)))


def access(conn, names):
    grant_cutover_access(conn, names[:3])
    grant_kill_reader(conn, sql.Identifier(names[3]))
    if len(names) == 5:
        overlap_access(conn, names[4])


def create_roles(conn, names):
    create_cutover_roles(conn, names[:3])
    conn.execute(sql.SQL("CREATE ROLE {} NOLOGIN NOINHERIT").format(sql.Identifier(names[3])))
    if len(names) == 5:
        # Authentication provisioning is a separate DBA step after verification.
        conn.execute(
            sql.SQL("CREATE ROLE {} LOGIN NOINHERIT PASSWORD NULL").format(sql.Identifier(names[4]))
        )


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


def prepare_archive_roles(conn, source_oid, *, overlap=False):
    """Create inert grantees for pg_restore on a separately provisioned cluster."""
    require(type(source_oid) is int and 0 < source_oid <= 4294967295, "invalid source database OID")
    names = [prefix + str(source_oid) for prefix in PREFIXES + ((OVERLAP,) if overlap else ())]
    with conn.transaction():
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
        existing = conn.execute(
            "SELECT rolname FROM pg_roles WHERE rolname=ANY(%s)", (names,)
        ).fetchall()
        marker = archive_marker(conn, current)
        if existing:
            if marker is None:
                validate_roles(conn, names)
            else:
                require(
                    marker == role_oids(conn, names) and inert_archive_roles(conn, names, current),
                    "archive role provenance differs",
                )
            return
        require(marker is None, "archive roles missing after preparation")
        for name in names:
            conn.execute(sql.SQL("CREATE ROLE {} NOLOGIN NOINHERIT").format(sql.Identifier(name)))
        conn.execute(
            sql.SQL("ALTER DATABASE {} SET sv_restore.archive_roles TO {}").format(
                sql.Identifier(conn.info.dbname), sql.Literal(role_oids(conn, names))
            )
        )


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


def rebind(conn, operator):
    require(conn.info.transaction_status == TransactionStatus.IDLE, "fresh DBA connection required")
    with conn.transaction():
        conn.execute("SET TRANSACTION ISOLATION LEVEL SERIALIZABLE")
        conn.execute("SET LOCAL search_path=pg_catalog")
        conn.execute("SET LOCAL lock_timeout='5s'")
        # Serialize all DB-local ownership and role/ACL changes against other installers.
        conn.execute(
            "LOCK TABLE pg_authid, pg_auth_members, pg_database, pg_proc, pg_namespace, pg_class, "
            "pg_attribute, pg_event_trigger IN SHARE ROW EXCLUSIVE MODE"
        )
        current = closed_target(conn)
        require(
            conn.execute(
                "SELECT ledger_operator FROM sv_transition.installation_authority WHERE singleton"
            ).fetchall()
            == [(operator,)],
            "restored operator differs",
        )
        profile = profile_audit.load_profile()
        require(profile["status"] == "pinned", "restore profile must be pinned")
        with conn.cursor(row_factory=dict_row) as cur:
            procs = cur.execute(
                profile_audit.FUNCTION_QUERY, profile["installationMarker"]
            ).fetchall()
        rows = [r for r in procs if r["signature"] == KILL]
        require(len(rows) == 1, "missing or ambiguous kill proof")
        match = re.fullmatch(r"sv_kill_proof_([1-9][0-9]{0,9})", rows[0]["owner"])
        require(match and int(match[1]) <= 4294967295, "unexpected restored function owner")
        old = int(match[1])
        schema_owner = conn.execute(
            "SELECT pg_get_userbyid(nspowner) FROM pg_namespace WHERE nspname='sv_transition'"
        ).fetchone()[0]
        require(
            not profile_audit._compare(
                profile["functions"][KILL], rows[0], rows[0]["owner"], schema_owner, True, operator
            ),
            "restored function or EXECUTE ACL differs",
        )
        prefixes = PREFIXES
        if conn.execute(
            "SELECT to_regclass('sv_transition.overlap_attempts') IS NOT NULL"
        ).fetchone()[0]:
            require(
                "node_overlap_attempts.sql" in profile["source"]["sqlSHA256"],
                "restored overlap installation needs its pinned transition profile",
            )
            prefixes += (OVERLAP,)
        before = [p + str(old) for p in prefixes]
        after = [p + str(current) for p in prefixes]
        marker = archive_marker(conn, current)
        if marker is None:
            validate_roles(conn, before)
        else:
            require(
                marker == role_oids(conn, before) and inert_archive_roles(conn, before, current),
                "archive role provenance differs",
            )
            if old == current:
                renamed = []
                for name in before:
                    oid = conn.execute(
                        "SELECT oid FROM pg_roles WHERE rolname=%s", (name,)
                    ).fetchone()[0]
                    temporary = "sv_restore_inert_" + str(oid)
                    conn.execute(
                        sql.SQL("ALTER ROLE {} RENAME TO {}").format(
                            sql.Identifier(name), sql.Identifier(temporary)
                        )
                    )
                    renamed.append(temporary)
                before = renamed
        if old != current or marker is not None:
            require(
                not conn.execute(
                    "SELECT 1 FROM pg_roles WHERE rolname=ANY(%s)", (after,)
                ).fetchone(),
                "target database role already exists",
            )
            create_roles(conn, after)
            access(conn, after)
            for source, target in zip(before, after):
                prior, wanted = acl(conn, source), acl(conn, target)
                # pg_dump omits the explicitly installed ACLs on system routines and columns.
                require(
                    prior <= wanted and all(r[:4] in SYSTEM_ACLS for r in wanted - prior),
                    "restored database grants differ from installer",
                )
                for row in prior:
                    revoke(conn, source, row)
            conn.execute(
                sql.SQL("ALTER FUNCTION sv_transition.approved_kill(uuid,uuid) OWNER TO {}").format(
                    sql.Identifier(after[3])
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
            for name in before:
                conn.execute(sql.SQL("DROP ROLE {}").format(sql.Identifier(name)))
            conn.execute(
                sql.SQL("ALTER DATABASE {} RESET sv_restore.archive_roles").format(
                    sql.Identifier(conn.info.dbname)
                )
            )
        validate_roles(conn, after)
        assert_access(conn, after)
        findings = profile_audit.audit_declared(conn, "transition", operator=operator)
        require(not any(f["problems"] for f in findings), "restored transition profile differs")
        closed_target(conn)
    return current
