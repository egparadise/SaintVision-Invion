"""DBA-only additive installation after 0090 and the transition guards."""
import argparse
import hashlib
import os
from pathlib import Path

import psycopg
from psycopg import sql

from node_transition_approval import require

SOURCE = Path(__file__).resolve().parents[1] / "deploy/lan/transition/0090_renewal_departures.sql"
PIN = "25172b54c6f141d230da6755a67f269341b956c4a8336f78c9f0d41df72185bb"
READ = "sv_transition.renewal_departure_read(uuid,uuid,text)"
GUARD = "sv_transition.renewal_departure_guard()"
TABLES = "inv.renewal_departures, inv.renewal_departure_closures"
READ_RIGHTS = (
    "EXECUTE ON FUNCTION inv.single_use_proof(uuid,text,text)",
    "USAGE ON SCHEMA inv, sv_transition",
    "SELECT(tenant,epoch,authorization_id,original_commit,removed_node,approval,signatures,applied_at,previous_sha) ON inv.renewal_departures",
    "SELECT(tenant,epoch,authorization_id,archive_sha,closed_at) ON inv.renewal_departure_closures",
    "SELECT(tenant_id,node_id,recovery_epoch,status) ON inv.nodes",
    "SELECT(tenant_id,node_id,recovery_epoch,version,enabled,certificate_sha256) ON inv.node_channels",
    "SELECT(tenant_id,node_id,version,action,certificate_sha256,recorded_at) ON inv.node_channel_audit",
)
ATTEMPT_COLUMNS = "tenant,epoch,node_id,original_commit,attempt_id,grant_sha,expires_at,archive_sha,superseded_by"
ATTEMPT_READ = f"SELECT({ATTEMPT_COLUMNS}) ON sv_transition.overlap_attempts"
FENCE_READ = (
    "SELECT(tenant,epoch,removed_node,approval,approval_sha,original_commit,authorization_id) ON inv.renewal_departures",
    "SELECT(tenant,epoch,authorization_id,closed_at) ON inv.renewal_departure_closures",
    "SELECT(epoch,receipt,generation) ON sv_transition.membership_withdrawals",
)
GUARD_RIGHTS = (
    ATTEMPT_READ,
    "SELECT(attempt_id) ON sv_transition.overlap_withdrawal_closures",
    "USAGE ON SCHEMA inv, sv_transition",
    "EXECUTE ON FUNCTION sv_transition.withdrawal_now()",
    "SELECT(tenant,epoch,original_commit,removed_node) ON sv_transition.membership_withdrawals",
    "SELECT(tenant,epoch,authorization_id,generation,approval,approval_sha,batch_sha,original_commit,removed_node,revoked_version,applied_at) ON inv.renewal_departures",
    "SELECT(tenant,epoch,authorization_id,archive_sha) ON inv.renewal_departure_closures",
    "SELECT(singleton,epoch),UPDATE(singleton) ON inv.control_epoch",
    "SELECT(tenant_id,node_id,status,recovery_epoch),UPDATE(node_id) ON inv.nodes",
    "SELECT(tenant_id,node_id,recovery_epoch,version,enabled,certificate_sha256),UPDATE(lock_sentinel) ON inv.node_channels",
)
OPERATOR = (
    ATTEMPT_READ,
    "SELECT ON " + TABLES,
    "INSERT(authorization_id,tenant,epoch,batch_sha,original_commit,removed_node,revoked_version,generation,"
    "previous_sha,approval,signatures,approval_sha) ON inv.renewal_departures",
    "INSERT(authorization_id,tenant,epoch,archive,archive_sha) ON inv.renewal_departure_closures",
)


def table_guards(conn, operator=None, *, installed=True):
    from psycopg.rows import tuple_row

    with conn.cursor(row_factory=tuple_row) as cur:
        if operator is None and cur.execute("SELECT has_column_privilege(current_user,"
                "'sv_transition.installation_authority','ledger_operator','SELECT')").fetchone()[0]:
            operator, = cur.execute("SELECT ledger_operator FROM sv_transition.installation_authority").fetchone()
        for table, timestamp in zip(TABLES.split(", "), ("applied_at","closed_at"), strict=True):
            require(cur.execute("""SELECT c.relrowsecurity AND c.relforcerowsecurity AND t.tgenabled='O'
                AND t.tgtype=58 AND NOT t.tgisinternal AND t.tgqual IS NULL AND t.tgattr=''::int2vector
                AND t.tgfoid='inv.renewal_departure_immutable()'::regprocedure
                FROM pg_class c JOIN pg_trigger t ON t.tgrelid=c.oid
                WHERE c.oid=%s::regclass AND t.tgname='immutable'""",(table,)).fetchone() == (True,),
                "renewal evidence protection differs")
            rows = cur.execute("""SELECT DISTINCT pg_get_userbyid(a.grantee) FROM pg_attribute col
                CROSS JOIN LATERAL aclexplode(col.attacl) a WHERE col.attrelid=%s::regclass
                AND a.privilege_type='INSERT'""",(table,)).fetchall()
            if installed and operator is None:
                require(len(rows)==1, "missing ledger writer")
                operator = rows[0][0]
            require(rows == ([(operator,)] if installed else []), "unexpected ledger writer")
            require(cur.execute("""SELECT has_table_privilege(%s,c.oid,'SELECT')=%s
                AND NOT has_table_privilege(%s,c.oid,'INSERT,UPDATE,DELETE,TRUNCATE,REFERENCES,TRIGGER,SELECT WITH GRANT OPTION')
                AND bool_and(has_column_privilege(%s,c.oid,col.attnum,'INSERT')=(%s AND col.attname<>%s)
                   AND NOT has_column_privilege(%s,c.oid,col.attnum,
                         'UPDATE,REFERENCES,INSERT WITH GRANT OPTION,SELECT WITH GRANT OPTION'))
                FROM pg_class c JOIN pg_attribute col ON c.oid=col.attrelid
                WHERE c.oid=%s::regclass AND col.attnum>0 AND NOT col.attisdropped GROUP BY c.oid""",
                (operator,installed,operator,operator,installed,timestamp,operator,table)).fetchone()==(True,),
                "ledger operator privileges differ")
        if installed:
            check_attempt_access(cur, operator)
            oid = str(cur.execute("SELECT oid FROM pg_database WHERE datname=current_database()").fetchone()[0])
            check_attempt_access(cur, "sv_overlap_departure_guard_" + oid)


def check_attempt_access(cur, role):
    require(cur.execute("SELECT 1 FROM pg_catalog.pg_roles WHERE rolname=%s", (role,)).fetchone(),
            "attempt reader role missing")
    rows = cur.execute("""SELECT a.attname FROM pg_attribute a
        WHERE a.attrelid='sv_transition.overlap_attempts'::regclass AND a.attnum>0 AND NOT a.attisdropped
          AND has_column_privilege(%s,a.attrelid,a.attnum,'SELECT')""", (role,)).fetchall()
    require({row[0] for row in rows} == set(ATTEMPT_COLUMNS.split(",")), "attempt reader columns differ")
    require(not cur.execute("""SELECT has_any_column_privilege(%s,
        'sv_transition.overlap_attempts','UPDATE,INSERT,REFERENCES,SELECT WITH GRANT OPTION')
        OR has_table_privilege(%s,'sv_transition.overlap_attempts','DELETE,TRUNCATE,TRIGGER')""",
        (role,role)).fetchone()[0], "attempt reader privileges differ")


CLEAR = "93382135b42ce2672ccf70beec923c1ee79bccfe7ec478ef81342f351e351452"


def ready(conn, *, clear=CLEAR):
    # clear: the withdrawal guard of the release that installed it. Only the archive check names another.
    require(conn.execute("SELECT to_regclass('inv.renewal_departures') IS NOT NULL AND "
                         "to_regclass('inv.renewal_departure_closures') IS NOT NULL").fetchone()[0],
            "renewal continuation requires migration 0090")
    for routine, name, sha in (
        (READ, "departure", "37039c4fca05dea316db1f76b29092f3f5f3c40b1533a2ec75c013324819a808"),
        (GUARD, "departure_guard", "cc1ef7b9e204d1f918ae2b67f6b1b12135a0cea542aa75f639344350a8971400"),
    ):
        require(conn.execute("""SELECT obj_description(p.oid,'pg_proc'),
            encode(sha256(convert_to(pg_get_functiondef(p.oid),'UTF8')),'hex')
            FROM pg_proc p JOIN pg_roles r ON r.oid=p.proowner CROSS JOIN pg_database d
            WHERE p.oid=to_regprocedure(%s) AND d.datname=current_database()
              AND r.rolname='sv_overlap_'||%s||'_'||d.oid::text
              AND NOT (r.rolcanlogin OR r.rolsuper OR r.rolbypassrls OR r.rolinherit OR r.rolcreaterole
                       OR r.rolcreatedb OR r.rolreplication)
              AND NOT EXISTS (SELECT FROM pg_auth_members WHERE roleid=r.oid OR member=r.oid)
              AND NOT EXISTS (SELECT FROM aclexplode(coalesce(p.proacl,acldefault('f',p.proowner))) a
                              WHERE a.grantee<>p.proowner AND (a.grantee=0 OR a.is_grantable
                              OR %s OR pg_get_userbyid(a.grantee)<>'sv_overlap_operator_'||d.oid::text))
              AND (%s OR has_function_privilege('sv_overlap_operator_'||d.oid::text,p.oid,'EXECUTE'))""",
            (routine,name,routine == GUARD,routine == GUARD)).fetchone() == (PIN,sha),
            "missing or mismatched renewal transition extension 0090")
    require(conn.execute("""SELECT count(*) FROM pg_trigger WHERE tgfoid=to_regprocedure(%s)
            AND tgenabled='O' AND (tgrelid,tgname) IN (
            ('inv.renewal_departures'::regclass,'renewal_admit'),
            ('inv.renewal_departure_closures'::regclass,'renewal_close'),
            ('sv_transition.membership_withdrawals'::regclass,'renewal_exclusion'))""", (GUARD,)).fetchone()
            == (3,), "incomplete departure guards")
    require(conn.execute("""SELECT encode(sha256(convert_to(pg_get_functiondef(
        'sv_transition.check_withdrawal_clear(uuid,bigint)'::regprocedure),'UTF8')),'hex')""").fetchone()
        == (clear,),
        "missing or mismatched renewal transition extension 0090")
    require(conn.execute("""SELECT encode(sha256(convert_to(pg_get_functiondef(
        'sv_transition.overlap_attempt_fence()'::regprocedure),'UTF8')),'hex')""").fetchone()
        == ("27c4f9c2b496ec54f8758d4304ee478db4f7b49479483cde2dd5ebb435f89e80",),
        "missing or mismatched recovery fence")
    table_guards(conn)


def grant(conn, role, rights):
    for right in rights:
        conn.execute(sql.SQL("GRANT {} TO {}").format(sql.SQL(right), sql.Identifier(role)))


def withdrawal_release(conn, *, restore=False):
    from install_transition_guards import source
    if restore:
        marker = "FUNCTION sv_transition.overlap_attempt_fence("
        body = source("node_overlap_attempts.sql").split(marker, 1)[1].split("END $$;", 1)[0]
        conn.execute("CREATE OR REPLACE " + marker + body + "END $$;")
        original = source("device_withdrawal.sql")
        marker = "FUNCTION sv_transition.check_withdrawal_clear("
        body = original.split(marker, 1)[1].split("END $$;", 1)[0]
        conn.execute("CREATE OR REPLACE " + marker + body + "END $$;")
    else:
        conn.execute(source("withdrawal_clear_verified_survivors.sql"))


def install(conn, *, remove=False):
    raw = SOURCE.read_bytes()
    require(hashlib.sha256(raw).hexdigest() == PIN, "renewal transition SQL digest differs")
    with conn.transaction():
        conn.execute("SET LOCAL search_path=pg_catalog")
        conn.execute("SET LOCAL lock_timeout='2s'")
        row = conn.execute("""SELECT d.oid FROM pg_database d JOIN pg_roles r ON r.rolname=current_user
            WHERE d.datname=current_database() AND session_user=current_user AND r.rolsuper
            AND NOT EXISTS(SELECT FROM pg_event_trigger)""").fetchone()
        require(row, "independent installation DBA required")
        oid = str(row[0])
        conn.execute("LOCK TABLE sv_transition.installation_authority IN ACCESS EXCLUSIVE MODE")
        operator, = conn.execute("SELECT ledger_operator FROM sv_transition.installation_authority").fetchone()
        require(conn.execute("SELECT to_regclass('inv.renewal_departures') IS NOT NULL").fetchone()[0],
                "apply migration 0090 before the renewal extension")
        roles = (("departure", READ, READ_RIGHTS), ("departure_guard", GUARD, GUARD_RIGHTS))
        if conn.execute("SELECT to_regprocedure(%s)", (READ,)).fetchone()[0]:
            ready(conn)
            if not remove:
                return
            conn.execute("LOCK TABLE " + TABLES + " IN ACCESS EXCLUSIVE MODE")
            for table in TABLES.split(", "):
                require(conn.execute("SELECT NOT row_security_active(%s::regclass) AND NOT EXISTS(SELECT FROM "
                                     + table + ")", (table,)).fetchone()[0], "cannot remove departure evidence")
            withdrawal_release(conn, restore=True)
            for role, rights in (("sv_overlap_fence_" + oid, FENCE_READ), (operator, (ATTEMPT_READ,))):
                for right in rights:
                    conn.execute(sql.SQL("REVOKE {} FROM {}").format(sql.SQL(right), sql.Identifier(role)))
            conn.execute("""DROP TRIGGER renewal_exclusion ON sv_transition.membership_withdrawals;
                DROP TRIGGER renewal_admit ON inv.renewal_departures;
                DROP TRIGGER renewal_close ON inv.renewal_departure_closures""")
            for name, routine, rights in roles:
                conn.execute("DROP FUNCTION " + routine)
                role = sql.Identifier("sv_overlap_" + name + "_" + oid)
                for right in rights:
                    conn.execute(sql.SQL("REVOKE {} FROM {}").format(sql.SQL(right), role))
                conn.execute(sql.SQL("DROP ROLE {}").format(role))
            conn.execute(sql.SQL("REVOKE ALL ON " + TABLES + " FROM {}").format(sql.Identifier(operator)))
            return
        require(not remove, "extension missing")
        withdrawal_release(conn)
        conn.execute(raw.decode())
        for name, routine, rights in roles:
            role = "sv_overlap_" + name + "_" + oid
            conn.execute(sql.SQL("CREATE ROLE {} NOINHERIT NOLOGIN NOBYPASSRLS NOSUPERUSER "
                                 "NOCREATEROLE NOCREATEDB NOREPLICATION").format(sql.Identifier(role)))
            grant(conn, role, rights)
            conn.execute(sql.SQL("ALTER FUNCTION {} OWNER TO {}").format(sql.SQL(routine), sql.Identifier(role)))
            conn.execute(sql.SQL("COMMENT ON FUNCTION {} IS {}").format(sql.SQL(routine), sql.Literal(PIN)))
        grant(conn, operator, OPERATOR)
        grant(conn, "sv_overlap_fence_" + oid, FENCE_READ)
        grant(conn, "sv_cutover_read_" + oid, ("SELECT ON " + TABLES,))
        grant(conn, "sv_overlap_operator_" + oid, ("EXECUTE ON FUNCTION " + READ,))
        ready(conn)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--remove-empty", action="store_true")
    with psycopg.connect(os.environ["INV_PROVISION_DSN"]) as db:
        install(db, remove=parser.parse_args().remove_empty)
