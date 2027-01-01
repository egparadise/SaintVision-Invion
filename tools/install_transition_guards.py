"""Install the reviewed transition guards once, in a single PostgreSQL transaction."""
import argparse
import hashlib
import json
import re
import sys
from pathlib import Path

import psycopg
from psycopg import sql

WITHDRAWAL_OWNER = "sv_withdrawal_guard_owner"
SQL_DIR = Path(__file__).resolve().parents[1] / "deploy/lan/transition"
PINS = {
    "approval_target.sql": "42342eb500e366b64cae54d0e92d1414a8f8937b2077eade1aeadc63ca79ad7c",
    "fleet_founding.sql": "c74b010c8e3ddf1854d75019c63a491ba525114872eb5d50c3826cd95ddb8c67",
    "withdrawal_clear_verified_survivors.sql": "3331f40175c7940c4b69de526051467c64631b5319003758c754232fd7000873",
    'approved_kill.sql': 'fbc61b5d39bbbd10e6f2bab115a5fa0da3506fd6dcad77445abd25972d4022bc',
    "device_withdrawal.sql": "bf67be225edaed1c0677aed577c566b71b37302932786805c6070f63c26a754d",
    "node_overlap_attempts.sql": "bb8ac019107a7f68bdb53d01c6bab9622cb1af553fd113f8a24b8e071061cb1c",
    "ledger.sql": "4c06fe62bd5df7ebf13b91706acab6228e1b6467eb3733c2fa130566e13ecabf",
    "registration_guard.sql": "5ad1a4cf72e0817e1cb5bc7440abaa520e7bed89bab8eaf3bf249ace62114401",
    "device_resume_binding.sql": "48289b221081ecf2acc227608b1c0bc0f9f49b398b0a0467887cd3d9edca4afb",
    "preserve_registration.sql": "0c5b00c254f8636139d744dbda450ecb5009720def7dd455ec77fcf80635b094",
    "resume_guard_privileges.sql": "b8683eb46200050f631d575ed5bd44dd3eca7f52f3a1a01eebcea304594071cc",
}
READER = "sv_transition_registration_reader"
TARGET_READER = "sv_founding_target_reader"
FOUNDING = ("legacy_registrations", "fleet_foundings", "founding_members")
TABLES = (*FOUNDING,
    "installation_authority", "operations", "renewal_layouts", "reservations", "preimages",
    "membership_additions", "membership_cancellations", "transition_closures",
    "closed_node_steps", "successor_batches", "preserved_registrations", "membership_succession",
)
# Maintenance commands retain only their existing data access after transfer of DDL ownership.
WRITABLE = {
    **dict.fromkeys(FOUNDING, "SELECT, INSERT"),
    "renewal_layouts": "SELECT, INSERT", "operations": "SELECT, INSERT, UPDATE", "reservations": "SELECT, INSERT, UPDATE",
    "preimages": "SELECT, INSERT", "membership_additions": "SELECT, INSERT, UPDATE",
    "membership_cancellations": "SELECT, INSERT", "transition_closures": "SELECT, INSERT, UPDATE",
    "closed_node_steps": "SELECT, INSERT", "successor_batches": "SELECT, INSERT, UPDATE",
    "preserved_registrations": "SELECT, INSERT", "membership_succession": "SELECT, INSERT",
}
TARGETS = ("inv.execution_sessions", "inv.nodes", "inv.node_channels", "inv.containment_approvals", "inv.containment_votes",
           "inv.node_channel_audit", "inv.resources", "inv.tool_claims", "inv.execution_deliveries",
           "inv.project_nodes", "inv.node_resource_snapshots", "inv.resource_leases", "inv.tenant_controls",
           "inv.node_stop_receipts", "inv.result_commitments", "inv.result_completions")
TRIGGERS = ("founding_fence", "founding_lease", "founding_no_truncate", "preserve_unlinked_row", "preserve_unlinked_nodes_truncate", "transition_guard_registration",
            "transition_guard_truncate", "bind_channel_close", "bind_resume_request", "verify_r3_resume_vote",
            "withdrawal_fence","withdrawal_clear","withdrawal_claim","withdrawal_snapshot",
            "withdrawal_stop","withdrawal_result","withdrawal_completion")
ROLE_CONTROL = re.compile(r"\b(?:RESET\s+(?:ROLE|ALL|SESSION)|SET\s+(?:(?:LOCAL|SESSION)\s+)?(?:ROLE|SESSION\s+AUTHORIZATION)|COMMIT|ROLLBACK|ABORT|END\s+(?:WORK|TRANSACTION)|PREPARE\s+TRANSACTION)\b", re.I)


def source(name):
    # Execute this exact byte buffer. Never reopen it after comparing its digest.
    raw = (SQL_DIR / name).read_bytes()
    if hashlib.sha256(raw).hexdigest() != PINS[name]:
        raise ValueError("installation source digest mismatch: " + name)
    text = raw.decode("utf-8-sig")
    if name == "ledger.sql" and ROLE_CONTROL.search(text):
        raise ValueError("role or transaction control in limited-owner SQL")
    if name == "preserve_registration.sql":
        # The standalone upgrade has a transaction wrapper; the combined installation
        # owns the transaction. Verify both delimiters before consuming its exact body.
        require(text.startswith("BEGIN;\n") and text.endswith("COMMIT;\n"), "unexpected upgrade wrapper")
        text = text[len("BEGIN;\n"):-len("COMMIT;\n")]
    return text


def require(condition, message):
    if not condition:
        raise ValueError(message)


def preflight(conn, owner):
    dba = conn.execute("SELECT current_user WHERE current_user=session_user AND EXISTS "
                       "(SELECT FROM pg_catalog.pg_roles WHERE rolname=current_user AND rolsuper)").fetchone()
    require(dba and dba[0] != owner and owner != READER, "independent installation DBA required")
    conn.execute("LOCK TABLE pg_catalog.pg_event_trigger, pg_catalog.pg_auth_members, "
                 "pg_catalog.pg_default_acl IN SHARE MODE")
    require(not conn.execute("SELECT 1 FROM pg_catalog.pg_event_trigger LIMIT 1").fetchone(),
            "event trigger present; installation refused")
    role = conn.execute("""
        SELECT r.oid FROM pg_catalog.pg_roles r WHERE rolname=%s
        AND NOT (rolsuper OR rolinherit OR rolcreaterole OR rolcreatedb OR rolreplication OR rolbypassrls)
        AND NOT EXISTS (SELECT FROM pg_catalog.pg_auth_members m WHERE m.member=r.oid)
        AND NOT EXISTS (SELECT FROM pg_catalog.pg_default_acl d WHERE d.defaclrole=r.oid)
        AND pg_catalog.has_database_privilege(r.oid,current_database(),'CREATE')
        AND NOT pg_catalog.pg_has_role(r.oid,(SELECT datdba FROM pg_catalog.pg_database
                                              WHERE datname=current_database()),'MEMBER')
    """, (owner,)).fetchone()
    require(role, "restricted ledger owner or its privileges differ")
    require(not conn.execute("SELECT 1 FROM pg_catalog.pg_namespace WHERE nspname='sv_transition'").fetchone(),
            "installation namespace already exists")
    reader = conn.execute("""
        SELECT NOT (r.rolcanlogin OR r.rolsuper OR r.rolinherit OR r.rolcreaterole OR r.rolcreatedb
                    OR r.rolreplication OR r.rolbypassrls) AND r.rolconfig IS NULL
           AND NOT EXISTS (SELECT FROM pg_catalog.pg_auth_members m WHERE m.member=r.oid OR m.roleid=r.oid)
           AND NOT EXISTS (SELECT FROM pg_catalog.pg_shdepend d
                           WHERE d.refclassid='pg_catalog.pg_authid'::regclass AND d.refobjid=r.oid)
        FROM pg_catalog.pg_roles r WHERE rolname=%s
    """, (READER,)).fetchone()
    require(reader is None or reader == (True,), "existing verification role differs or has dependencies")
    require(conn.execute("""
        SELECT pg_catalog.pg_get_userbyid(nspowner)=current_user
           AND NOT pg_catalog.has_schema_privilege(%s,n.oid,'CREATE')
        FROM pg_catalog.pg_namespace n WHERE nspname='inv'
    """, (owner,)).fetchone() == (True,), "untrusted application namespace")
    require(conn.execute("SELECT to_regprocedure('inv.require_single_document_use()') IS NOT NULL").fetchone()
            == (True,), "install migration 0091 first")
    # The idle proof of a post-overlap publication reads this table of migration 0075.
    require(conn.execute("SELECT pg_catalog.to_regclass('inv.execution_sessions') IS NOT NULL").fetchone() == (True,),
            "application schema is older than 0075; migrate before the installation")
    for name in TARGETS:
        target = sql.Identifier(*name.split("."))
        # Verify catalog identity before taking a relation lock (including its children).
        check = """SELECT relkind='r' AND NOT relhassubclass AND pg_catalog.pg_get_userbyid(relowner)=current_user
                   AND NOT pg_catalog.has_table_privilege(%s,c.oid,'TRIGGER')
                   FROM pg_catalog.pg_class c WHERE c.oid=pg_catalog.to_regclass(%s)"""
        require(conn.execute(check,(owner,name)).fetchone() == (True,), "untrusted application relation: "+name)
        conn.execute(sql.SQL("LOCK TABLE ONLY {} IN ACCESS EXCLUSIVE MODE").format(target))
        require(conn.execute(check,(owner,name)).fetchone() == (True,), "application relation changed")
        require(not conn.execute("SELECT 1 FROM pg_catalog.pg_trigger WHERE tgrelid=pg_catalog.to_regclass(%s) "
                                 "AND tgname::text=ANY(%s)", (name,list(TRIGGERS))).fetchone(),
                "protected trigger already exists")
    return dba[0]


def install_kill_reader(conn, operator):
    # Private per-database owner avoids transferring ownership to an existing
    # login or sharing a function owner across disposable restored databases.
    oid, = conn.execute("SELECT oid FROM pg_catalog.pg_database WHERE datname=current_database()").fetchone()
    reader = sql.Identifier(f"sv_kill_proof_{oid}")
    conn.execute(sql.SQL("CREATE ROLE {} NOLOGIN NOINHERIT NOSUPERUSER NOBYPASSRLS").format(reader))
    grant_kill_reader(conn, reader)
    conn.execute(source("approved_kill.sql"))
    conn.execute(sql.SQL("ALTER FUNCTION sv_transition.approved_kill(uuid,uuid) OWNER TO {}").format(reader))
    conn.execute(sql.SQL("GRANT EXECUTE ON FUNCTION sv_transition.approved_kill(uuid,uuid) TO {}").format(
        sql.Identifier(operator)))


def grant_kill_reader(conn, reader, *, single=True):
    # single: whether migration 0091 is present. Only the restore of an earlier archive passes False.
    conn.execute(sql.SQL("GRANT USAGE ON SCHEMA inv,sv_transition TO {}").format(reader))
    mode = ",approval_mode,approval_mode_version,content_digest" if single else ""
    if single:
        conn.execute(sql.SQL("GRANT EXECUTE ON FUNCTION inv.single_use_proof(uuid,text,text) TO {}").format(reader))
    for table, columns in {
        "tenant_controls": "tenant_id,version,kill_switch",
        "containment_approvals": "tenant_id,approval_id,consumed_request_id,operation,recovery_epoch,status,gate_version,expected_version,requester_person_id" + mode,
        "containment_requests": "tenant_id,request_id,operation,response",
        "containment_votes": "tenant_id,approval_id,person_id,decision",
    }.items():
        conn.execute(sql.SQL("GRANT SELECT ({}) ON inv.{} TO {}").format(
            sql.SQL(",").join(map(sql.Identifier, columns.split(","))), sql.Identifier(table), reader))
    # PostgreSQL requires one UPDATE column for FOR SHARE. Only the non-login
    # function owner receives this privilege. Its pinned body never writes.
    conn.execute(sql.SQL("GRANT UPDATE(updated_at) ON inv.tenant_controls TO {}").format(reader))


def install_withdrawal(conn, operator):
    # A non-login, non-member verifier with no database ownership or pre-existing
    # grants in this database. RLS uses the tenant selected by the calling service.
    role = sql.Identifier(WITHDRAWAL_OWNER)
    present = conn.execute("SELECT oid FROM pg_roles WHERE rolname=%s", (WITHDRAWAL_OWNER,)).fetchone()
    if present:
        ok = conn.execute("""
            SELECT NOT (rolcanlogin OR rolsuper OR rolinherit OR rolcreatedb OR rolcreaterole
                        OR rolreplication OR rolbypassrls) AND rolconfig IS NULL
             AND NOT EXISTS (SELECT FROM pg_auth_members WHERE member=r.oid OR roleid=r.oid)
             AND NOT EXISTS (SELECT FROM pg_shdepend WHERE refclassid='pg_authid'::regclass AND refobjid=r.oid
                  AND dbid IN (0,(SELECT oid FROM pg_database WHERE datname=current_database())))
            FROM pg_roles r WHERE oid=%s
        """, present).fetchone()
        require(ok == (True,), "existing withdrawal guard role is not isolated")
    else:
        conn.execute(sql.SQL("CREATE ROLE {} NOLOGIN NOINHERIT").format(role))
    conn.execute(source("device_withdrawal.sql"))
    conn.execute(sql.SQL("GRANT EXECUTE ON FUNCTION inv.single_use_proof(uuid,text,text) TO {}").format(role))
    conn.execute(sql.SQL("GRANT USAGE ON SCHEMA inv,sv_transition TO {}").format(role))
    for table in ("sv_transition.replacement_enrollments","sv_transition.replacement_readiness",
                  "sv_transition.membership_withdrawals","sv_transition.withdrawal_releases",
                  "sv_transition.closed_node_steps","sv_transition.operations","inv.control_epoch",
                  "inv.containment_approvals","inv.containment_requests","inv.containment_votes",
                  "inv.node_channels","inv.nodes","inv.node_resource_snapshots","inv.resources","inv.tool_claims"):
        conn.execute(sql.SQL("GRANT SELECT ON {} TO {}").format(sql.Identifier(*table.split(".")),role))
    conn.execute(sql.SQL("GRANT UPDATE(used_by) ON sv_transition.withdrawal_releases TO {}").format(role))
    conn.execute(sql.SQL("GRANT SELECT,UPDATE ON SEQUENCE sv_transition.withdrawal_clock_us TO {}").format(role))
    conn.execute(sql.SQL("GRANT SELECT(tenant_id,node_id,enabled),UPDATE(enabled) ON inv.project_nodes TO {}").format(role))
    conn.execute(sql.SQL("GRANT UPDATE(offered) ON inv.resources TO {}").format(role))
    for function in ("detach_legacy()", "check_withdrawal_clear(uuid,bigint)", "withdrawal_guard()",
                     "withdrawn_command_guard()", "withdrawal_now()"):
        conn.execute(sql.SQL("ALTER FUNCTION sv_transition.{} OWNER TO {}").format(sql.SQL(function), role))
    login = sql.Identifier(operator)
    conn.execute(sql.SQL("GRANT EXECUTE ON FUNCTION sv_transition.withdrawal_now() TO {}").format(login))
    conn.execute(sql.SQL("GRANT SELECT, INSERT ON sv_transition.membership_withdrawals, sv_transition.withdrawal_releases, sv_transition.replacement_enrollments, sv_transition.replacement_readiness TO {}").format(login))


# Private owner, routine and the exact rights its pinned body needs.
OVERLAP_OWNERS = (
    ("clock", "overlap_now()", (
        "SELECT,UPDATE ON SEQUENCE sv_transition.overlap_clock_us",)),
    ("fence", "overlap_attempt_fence()", (
        "USAGE ON SCHEMA inv",
        "EXECUTE ON FUNCTION sv_transition.overlap_now()",
        "SELECT(tenant,removed_node) ON sv_transition.membership_withdrawals",
        "SELECT,UPDATE(attempt_id) ON sv_transition.overlap_attempts",
        "SELECT,INSERT ON sv_transition.overlap_withdrawal_closures",
        "SELECT(tenant_id,kill_switch),UPDATE(updated_at) ON inv.tenant_controls",
        "SELECT(tenant_id,node_id,status) ON inv.nodes",
        "SELECT(tenant_id,node_id,enabled,recovery_epoch,version,certificate_sha256),UPDATE(lock_sentinel) ON inv.node_channels")),
    ("fleet", "overlap_lock_fleet(uuid,uuid)", (
        "USAGE ON SCHEMA inv",
        # FOR SHARE requires UPDATE on at least one column of each relation.
        "SELECT(singleton,epoch),UPDATE(singleton) ON inv.control_epoch",
        "SELECT(tenant_id),UPDATE(tenant_id) ON inv.tenant_controls",
        "SELECT(tenant_id,node_id,recovery_epoch,enabled,version,certificate_sha256,certificate_not_after),"
        "UPDATE(lock_sentinel) ON inv.node_channels",
        # overlap_require_idle proves the approved stop and reads the work a device still holds.
        "EXECUTE ON FUNCTION inv.lock_approval_mode(uuid)",
        "EXECUTE ON FUNCTION sv_transition.approved_kill(uuid,uuid)",
        "SELECT(tenant_id,node_id,status,recovery_epoch),UPDATE(node_id) ON inv.nodes",
        "SELECT(tenant_id,resource_id,released_at) ON inv.resource_leases",
        "SELECT(tenant_id,resource_id,node_id) ON inv.resources",
        "SELECT(tenant_id,node_id,phase) ON inv.execution_deliveries",
        "SELECT(tenant_id,run_id,state) ON inv.runs",
        "SELECT(tenant_id,run_id,node_id) ON inv.tool_claims",
        "SELECT(tenant_id,node_id,node_state) ON inv.execution_sessions")),
)
# Every overlap routine and the private role that owns it.
OVERLAP_ROUTINES = (*((signature, name) for name, signature, _ in OVERLAP_OWNERS),
                    ("overlap_require_idle(uuid,uuid,text)", "fleet"))
OVERLAP_OPERATOR = (
    "USAGE ON SCHEMA inv, sv_transition",
    "SELECT ON sv_transition.membership_withdrawals, sv_transition.closed_node_steps, sv_transition.operations",
    "SELECT ON sv_transition.overlap_withdrawal_closures",
    "SELECT,INSERT,UPDATE(archive_sha,superseded_by) ON sv_transition.overlap_attempts",
    "EXECUTE ON FUNCTION sv_transition.overlap_now(),sv_transition.overlap_lock_fleet(uuid,uuid),"
    "sv_transition.overlap_require_idle(uuid,uuid,text)",
)


def grant_rights(conn, role, rights):
    for right in rights:
        conn.execute(sql.SQL("GRANT {} TO {}").format(sql.SQL(right), sql.Identifier(role)))


def install_overlap_owners(conn, db_oid):
    """Fresh per-database roles. Existing role names abort the whole installation."""
    for name, _, grants in OVERLAP_OWNERS:
        role = f"sv_overlap_{name}_{db_oid}"
        conn.execute(sql.SQL("CREATE ROLE {} NOLOGIN NOINHERIT NOSUPERUSER NOCREATEDB NOCREATEROLE "
                             "NOREPLICATION NOBYPASSRLS").format(sql.Identifier(role)))
        grant_rights(conn, role, ("USAGE ON SCHEMA sv_transition", *grants))
    for signature, name in OVERLAP_ROUTINES:
        conn.execute(sql.SQL("ALTER FUNCTION sv_transition.{} OWNER TO {}").format(
            sql.SQL(signature), sql.Identifier(f"sv_overlap_{name}_{db_oid}")))


def grant_business_reader(conn):
    # 0087 may precede the optional transition installation.
    if conn.execute("SELECT to_regprocedure('public.link_observed_node(uuid,text)')").fetchone()[0]:
        for grant in (
            "USAGE ON SCHEMA sv_transition",
            "SELECT(operation,scope,phase) ON sv_transition.operations",
            "SELECT(operation,node_id,certificate_sha256,channel_version) ON sv_transition.closed_node_steps",
            "SELECT(tenant,epoch,removed_node,authorization_id) ON sv_transition.membership_withdrawals",
            "SELECT(withdrawal_id,grant_id,node_id,certificate) ON sv_transition.replacement_enrollments",
            "SELECT(grant_id,authenticated_at,floor_sha) ON sv_transition.replacement_readiness",
        ):
            conn.execute("GRANT " + grant + " TO inv_business_fleet_owner")


def install(conn, owner):
    require(conn.info.transaction_status == psycopg.pq.TransactionStatus.IDLE,
            "installation requires a fresh connection")
    with conn.transaction():
        conn.execute("SET LOCAL search_path TO pg_catalog")
        conn.execute("SET LOCAL lock_timeout = '5s'")
        conn.execute("SET LOCAL statement_timeout = '30s'")
        dba = preflight(conn, owner)
        conn.execute(sql.SQL("SET LOCAL ROLE {}").format(sql.Identifier(owner)))
        conn.execute(source("ledger.sql"))
        conn.execute("RESET ROLE")
        # The transaction created this fresh namespace and its complete contents from
        # pinned bytes. No other session can see or alter them before commit.
        conn.execute(sql.SQL("ALTER SCHEMA sv_transition OWNER TO {}").format(sql.Identifier(dba)))
        conn.execute(source("fleet_founding.sql"))
        conn.execute(source("approval_target.sql"))
        require(conn.execute("""
            SELECT p.prosecdef AND p.proconfig=ARRAY['search_path=pg_catalog, pg_temp']
              AND p.proowner='sv_founding_target_reader'::regrole AND p.prorettype='boolean'::regtype
              AND has_function_privilege('inv_kernel',p.oid,'EXECUTE')
              AND NOT EXISTS (SELECT FROM aclexplode(coalesce(p.proacl,acldefault('f',p.proowner))) a
                              WHERE a.grantee NOT IN (p.proowner,'inv_kernel'::regrole)
                                 OR (a.grantee<>p.proowner AND a.is_grantable))
            FROM pg_proc p WHERE oid=
             'sv_transition.approval_target_matches(uuid,uuid,uuid,text,text,text,boolean)'::regprocedure
        """).fetchone() == (True,), "founding target reader differs")
        grant_rights(conn,owner,(
            "USAGE ON SCHEMA inv",
            "EXECUTE ON FUNCTION inv.lock_approval_mode(uuid),inv.single_use_proof(uuid,text,text),"
            "inv.register_single_document(uuid,text,uuid,bytea),inv.consume_single_document(uuid,text,uuid,text,text)",
        ))
        require(conn.execute("""SELECT count(*) FROM pg_trigger WHERE tgname='single_document_use'
            AND tgrelid='sv_transition.fleet_foundings'::regclass AND tgenabled='O'
            AND tgfoid='inv.require_single_document_use()'::regprocedure AND tgtype=5""").fetchone()
            == (1,), "founding consumption guard absent")
        for name in TABLES:
            conn.execute(sql.SQL("ALTER TABLE {} OWNER TO {}").format(
                sql.Identifier("sv_transition",name), sql.Identifier(dba)))
        conn.execute(sql.SQL("ALTER FUNCTION sv_transition.keep_cancelled_attempt() OWNER TO {}").format(
            sql.Identifier(dba)))
        conn.execute(sql.SQL("GRANT USAGE ON SCHEMA sv_transition TO {}").format(sql.Identifier(owner)))
        for name, rights in WRITABLE.items():
            conn.execute(sql.SQL("GRANT {} ON TABLE {} TO {}").format(
                sql.SQL(rights), sql.Identifier("sv_transition",name), sql.Identifier(owner)))
        for name in ("registration_guard.sql","device_resume_binding.sql","preserve_registration.sql","resume_guard_privileges.sql"):
            conn.execute(source(name))
        conn.execute(sql.SQL("GRANT SELECT,INSERT ON TABLE sv_transition.preservation_revisions TO {}").format(
            sql.Identifier(owner)))
        require(conn.execute("""
            SELECT has_column_privilege(%s, 'sv_transition.founding_members','node_id','SELECT')
               AND NOT has_column_privilege(%s, 'sv_transition.founding_members','leaf_digest','SELECT')
               AND (SELECT count(*) FROM pg_trigger WHERE tgfoid='sv_transition.guard_legacy()'::regprocedure
                    AND tgenabled='O' AND NOT tgisinternal)=22
        """, (READER, READER)).fetchone() == (True,), "founding guard installation differs")
        from node_first_record_install import install as install_first_record
        install_kill_reader(conn, owner)
        install_withdrawal(conn, owner)
        for grant in ("SELECT ON inv.node_channel_audit", "SELECT(offered) ON inv.resources",
                      "SELECT(tenant_id,node_id,enabled) ON inv.project_nodes"):
            conn.execute(sql.SQL("GRANT {} TO {}").format(sql.SQL(grant), sql.Identifier(owner)))
        # Its read role inventories every application relation installed so far. The
        # overlap block below needs that role and grants it the later relations itself.
        install_first_record(conn, owner)
        conn.execute(source("node_overlap_attempts.sql"))
        conn.execute(sql.SQL("GRANT SELECT ON sv_transition.overlap_withdrawal_closures TO {}").format(sql.Identifier(owner)))
        db_oid = conn.execute("SELECT oid FROM pg_database WHERE datname=current_database()").fetchone()[0]
        install_overlap_owners(conn, db_oid)
        grant_business_reader(conn)
        # These eight objects did not exist when the cutover reader was provisioned.
        # Its existing backup contract includes every user table and sequence.
        reader = sql.Identifier("sv_cutover_read_" + str(db_oid))
        conn.execute(sql.SQL("GRANT SELECT ON sv_transition.fleet_foundings,sv_transition.founding_members,sv_transition.legacy_registrations,"
                             "sv_transition.membership_withdrawals,sv_transition.withdrawal_releases,"
                             "sv_transition.replacement_enrollments,sv_transition.replacement_readiness,"
                             "sv_transition.overlap_attempts,sv_transition.overlap_withdrawal_closures TO {}").format(reader))
        conn.execute(sql.SQL("GRANT SELECT ON SEQUENCE sv_transition.withdrawal_clock_us,"
                             "sv_transition.overlap_clock_us TO {}").format(reader))
        recovery = sql.Identifier("sv_overlap_operator_" + str(db_oid))
        conn.execute(sql.SQL("CREATE ROLE {} LOGIN NOINHERIT NOSUPERUSER NOCREATEDB NOCREATEROLE "
                             "NOREPLICATION NOBYPASSRLS").format(recovery))
        grant_rights(conn, "sv_overlap_operator_" + str(db_oid), OVERLAP_OPERATOR)
        grant_rights(conn,"sv_overlap_operator_"+str(db_oid),(
            "EXECUTE ON FUNCTION inv.single_use_proof(uuid,text,text),inv.lock_approval_mode(uuid)",))
        if conn.execute("SELECT to_regclass('inv.renewal_departures') IS NOT NULL").fetchone()[0]:
            from install_renewal_departures import install as install_departures
            install_departures(conn)
        else:
            print("Renewal after revocation unavailable: migration 0090 and transition extension required",
                  file=sys.stderr)
        database = conn.execute("SELECT pg_catalog.current_database()").fetchone()[0]
        conn.execute(sql.SQL("REVOKE CREATE ON DATABASE {} FROM {}").format(
            sql.Identifier(database), sql.Identifier(owner)))
        # Supporting measure, as in migration 0079: a restored database starts with this right again.
        conn.execute(sql.SQL("REVOKE TEMPORARY ON DATABASE {} FROM PUBLIC").format(sql.Identifier(database)))
        require(conn.execute("SELECT NOT pg_catalog.has_database_privilege(%s, current_database(), 'CREATE')",
                             (owner,)).fetchone() == (True,), "ledger owner retains database CREATE")



def main():
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("action", nargs="?", default="install",
                        choices=("install","rebind","sync-reader","list-leftover-roles","reclaim-rehearsal"))
    parser.add_argument("--ledger-owner")
    parser.add_argument("--prepare-source-oid", type=int, help="prepare inert archive grantees before pg_restore")
    parser.add_argument("--archive-has-overlap", action="store_true",
                        help="accepted for existing procedures; preparation always covers the overlap roles")
    parser.add_argument("--list-new-table-select", action="store_true",
                        help="change nothing; print the backup reader rights an existing archive lacks on newer "
                             "tables, and the hash that confirms the list")
    parser.add_argument("--fill-new-table-select", metavar="SHA256",
                        help="rebind such an archive and fill exactly the list with this confirmed hash")
    parser.add_argument("--target-oid", type=int,
                        help="the killed rehearsal to remove, as printed by list-leftover-roles")
    parser.add_argument("--kept", action="store_true",
                        help="remove a rehearsal that ran with --keep, after its inspection")
    args = parser.parse_args()
    if args.kept and args.action != "reclaim-rehearsal":
        parser.error("--kept applies to reclaim-rehearsal only")
    if (args.target_oid is not None) != (args.action == "reclaim-rehearsal"):
        parser.error("reclaim-rehearsal and --target-oid belong together")
    if (args.prepare_source_oid is not None and args.action != "rebind"
            or args.archive_has_overlap and args.prepare_source_oid is None):
        parser.error("archive preparation requires rebind --prepare-source-oid")
    if sum((args.prepare_source_oid is not None, args.list_new_table_select,
            args.fill_new_table_select is not None)) > 1:
        parser.error("prepare, list and fill are separate steps")
    if (args.list_new_table_select or args.fill_new_table_select is not None) and args.action != "rebind":
        parser.error("--list-new-table-select and --fill-new-table-select apply to rebind only")
    if args.action not in ("list-leftover-roles", "reclaim-rehearsal") and not args.ledger_owner:
        parser.error("--ledger-owner is required")
    try:
        with psycopg.connect("", autocommit=True) as conn:
            if args.action == "install":
                install(conn,args.ledger_owner)
            elif args.action == "sync-reader":
                from node_first_record_install import sync_reader_access
                print(json.dumps({"readerGranted": sync_reader_access(conn,args.ledger_owner)}, indent=2))
            else:
                import node_restore_rebind as restore
                if args.action == "list-leftover-roles":
                    print(json.dumps({"leftoverRoles": restore.leftover_roles(conn),
                                      "abandonedRehearsals": restore.list_rehearsals(conn,kept=False),
                                      "keptRehearsals": restore.list_rehearsals(conn,kept=True)}, indent=2))
                elif args.action == "reclaim-rehearsal":
                    removed, problems = restore.reclaim_rehearsal(conn,args.target_oid,kept=args.kept)
                    print(json.dumps({"rolesRemoved": removed, "problems": problems}, indent=2))
                    return 1 if problems else 0
                elif args.prepare_source_oid is not None:
                    restore.prepare_archive_roles(conn,args.prepare_source_oid)
                elif args.list_new_table_select:
                    names, digest = restore.list_new_table_rights(conn,args.ledger_owner)
                    print(json.dumps({"readerWouldBeFilled": names, "sha256": digest}, indent=2))
                elif args.fill_new_table_select is not None:
                    oid, filled = restore.rebind_filling_new_tables(
                        conn,args.ledger_owner,args.fill_new_table_select)
                    print(json.dumps({"databaseOid": oid, "readerFilled": filled}, indent=2))
                else:
                    try:
                        restore.rebind(conn,args.ledger_owner)
                    except restore.ReaderAccessMissing as exc:
                        # Object names only. The operator continues with --list-new-table-select.
                        print(json.dumps({"readerMissing": exc.missing}, indent=2), file=sys.stderr)
                        raise
    except (OSError, ValueError, psycopg.Error) as exc:
        reason = (exc.sqlstate or "database") if isinstance(exc, psycopg.Error) else type(exc).__name__
        if args.action == "rebind" and isinstance(exc, ValueError):
            # Do not forward object names, connection details or arbitrary exception text.
            safe = {
                "restored migration schema differs", "unknown restore revision", "expected one restored migration revision",
                "unexpected 0090 objects before migration", "missing 0090 tables",
                "incomplete renewal extension", "restored transition profile differs",
                "restored function or EXECUTE ACL differs", "missing protected routine",
                "restored operator differs", "0075 catalogue differs",
                "restored application schema is older than 0075; this release cannot rebind it",
                *(f"unsupported restore revision {i:04}" for i in range(76, 89)),
            }
            reason = str(exc) if str(exc) in safe else "restore prerequisites or privileges differ"
        print(f"Transition installation refused ({reason}).", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
