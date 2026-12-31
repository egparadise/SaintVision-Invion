"""First-record admission under a PostgreSQL 16 single-login maintenance window."""
from contextlib import contextmanager
import hashlib
import os
from pathlib import Path
import stat
from node_transition_approval import secure

from psycopg import sql
from psycopg.pq import TransactionStatus

from node_transition_ledger import admission_contract
import node_restore_guard as guard
from node_transition_approval import read_approval

CONFIRM = "write-first-record-close-full-db-rollback"


def roles(conn):
    guard.require(conn.info.server_version >= 160000, "POSTGRESQL_16_REQUIRED")
    oid = conn.execute("SELECT oid FROM pg_catalog.pg_database WHERE datname=current_database()").fetchone()[0]
    return tuple("sv_cutover_"+part+"_"+str(oid) for part in ("login","read","first"))


def login_contract(conn, names):
    login, reader, writer = names
    row=conn.execute("""
        SELECT current_user=session_user AND session_user=r.rolname, r.rolcanlogin,
               NOT (r.rolsuper OR r.rolinherit OR r.rolbypassrls OR r.rolcreaterole
                    OR r.rolcreatedb OR r.rolreplication), r.rolconnlimit=1,
               r.rolvaliduntil>clock_timestamp() AND r.rolvaliduntil<=clock_timestamp()+interval '15 minutes'
          FROM pg_catalog.pg_roles r WHERE r.rolname=%s
    """,(login,)).fetchone()
    guard.require(row==(True,True,True,True,True),"MAINTENANCE_LOGIN")
    guard.require(conn.execute("SELECT system_user = 'scram-sha-256:' || session_user::text").fetchone()
                  == (True,), "SCRAM_SESSION_REQUIRED")
    expected_settings = {"statement_timeout": "120000", "idle_in_transaction_session_timeout": "15000",
                         "idle_session_timeout": "30000", "client_connection_check_interval": "1000",
                         "tcp_keepalives_idle": "10", "tcp_keepalives_interval": "3", "tcp_keepalives_count": "3"}
    observed = dict(conn.execute("SELECT name, setting FROM pg_catalog.pg_settings WHERE name = ANY(%s)",
                                 (list(expected_settings),)))
    guard.require(observed == expected_settings, "MAINTENANCE_SESSION_LIMITS")
    memberships=conn.execute("""
        SELECT r.rolname::text,m.set_option,m.inherit_option,m.admin_option FROM pg_catalog.pg_auth_members m
          JOIN pg_catalog.pg_roles r ON r.oid=m.roleid
         WHERE m.member=(SELECT oid FROM pg_catalog.pg_roles WHERE rolname=%s) ORDER BY 1
    """,(login,)).fetchall()
    guard.require(memberships==sorted([(r,True,False,False) for r in (reader,writer)]),"MAINTENANCE_MEMBERSHIPS")
    db = conn.execute("SELECT datconnlimit=1 AND datallowconn FROM pg_catalog.pg_database "
                      "WHERE datname=current_database()").fetchone()
    guard.require(db==(True,), "MAINTENANCE_ADMISSION")
    # Application relations, including column-level grants. Catalog visibility is intrinsic to PostgreSQL.
    visible=conn.execute("""
        SELECT EXISTS (SELECT FROM pg_catalog.pg_class c JOIN pg_catalog.pg_namespace n ON n.oid=c.relnamespace
            WHERE n.nspname NOT IN ('pg_catalog','information_schema') AND n.nspname !~ '^pg_'
            AND ((c.relkind IN ('r','p','v','m','f') AND
                 (has_any_column_privilege(c.oid,'SELECT,INSERT,UPDATE,REFERENCES')
                  OR has_table_privilege(c.oid,'DELETE,TRUNCATE,TRIGGER')))
                 OR (c.relkind='S' AND has_sequence_privilege(c.oid,'SELECT,UPDATE,USAGE'))))
    """).fetchone()
    guard.require(visible==(False,), "UNSCOPED_LOGIN_PRIVILEGES")


def in_window(conn,login):
    identity, wal, slot=guard._fence_for(conn,login)
    guard.require(slot and conn.execute("""
        SELECT rolcanlogin AND rolvaliduntil>clock_timestamp() AND rolconnlimit=1
        FROM pg_catalog.pg_roles WHERE rolname=session_user AND rolname=%s
    """,(login,)).fetchone()==(True,), "MAINTENANCE_WINDOW_CLOSED")
    return identity,wal,slot


@contextmanager
def measured(conn, inventory, generation, key, *, writing, prior=None):
    guard.require(conn.autocommit and conn.info.transaction_status==TransactionStatus.IDLE,"DEDICATED_READER")
    with conn.transaction():
        mode="READ WRITE" if writing else "READ ONLY"
        conn.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ "+mode)
        conn.execute("SET LOCAL search_path TO pg_catalog")
        conn.execute("SET LOCAL row_security TO off")
        conn.execute("SET LOCAL timezone TO 'UTC'")
        conn.execute("SET LOCAL lock_timeout TO '3s'")
        names=roles(conn)
        login_contract(conn,names)
        conn.execute(sql.SQL("SET LOCAL ROLE {}").format(sql.Identifier(names[1])))
        guard.require(conn.execute("SELECT EXISTS(SELECT FROM sv_transition.first_records)").fetchone()==(False,),
                      "FIRST_RECORD_EXISTS")
        state=guard._sample_tables(conn,inventory,generation,key,lambda session:in_window(session,names[0]),
                                   first_record=True, prior=prior)
        yield state,names


def baseline(conn, inventory, generation, key):
    with measured(conn,inventory,generation,key,writing=False) as (state,_):
        return guard.envelope(key,b"first-record-before-dump",state)


def seal(conn, inventory, generation, key, before, archive):
    prior=guard.authentic(key,b"first-record-before-dump",before)
    digest=guard.backup_hash(archive)
    with measured(conn,inventory,generation,key,writing=False,prior=prior) as (state,_):
        guard.compare(prior,state)
        return guard.envelope(key,b"first-record-sealed",dict(state=state,backup=digest))


def insert(conn, inventory, generation, key, sealed, archive, raw, signature, *, confirmation, trust, verify_backups, attempts):
    guard.require(confirmation==CONFIRM,"FIRST_RECORD_CONFIRMATION")
    approval=read_approval(raw,signature,trust=trust)
    guard.require("succession" not in approval,"INITIAL_APPROVAL_REQUIRED")
    record=guard.authentic(key,b"first-record-sealed",sealed)
    digest=guard.backup_hash(archive)
    guard.require(digest==record["backup"],"BACKUP_MISMATCH")
    # verify_backups reauthenticates the signed inventory, every ciphertext
    # and the binding between its database archive and this open descriptor.
    inventory_digest=verify_backups(approval,digest)
    guard.require(isinstance(inventory_digest,str) and len(inventory_digest)==64,"BACKUP_INVENTORY")
    with measured(conn,inventory,generation,key,writing=True,prior=record["state"]) as (state,names):
        guard.compare(record["state"],state)
        guard.require(read_approval(raw,signature,trust=trust)==approval,"APPROVAL_CHANGED")
        identity,wal,_=in_window(conn,names[0])
        guard.require(identity == state["db"], "HANDOFF_CHANGED")
        if wal != state["wal"]:
            # Only this pre-marker boundary may emit a handoff review window.
            # The sealed sample already matched, including its starting WAL.
            guard.recheck_sequences(conn, state, key)
            refusal = guard.Refused("HANDOFF_CHANGED")
            refusal.scan_window = (identity, state["wal"], wal)
            raise refusal
        # Persist an attempt before sending the INSERT. A lost response or process
        # death always requires reconciliation, even if the connection later closes.
        directory=secure(Path(attempts))
        guard.require(stat.S_IMODE(directory.stat().st_mode)==0o700,"PRIVATE_ATTEMPT_DIRECTORY")
        try:
            fd=os.open(directory/approval["operation"],os.O_WRONLY|os.O_CREAT|os.O_EXCL|os.O_NOFOLLOW,0o600)
        except FileExistsError:
            raise guard.Refused("RECONCILE_FIRST_RECORD") from None
        with os.fdopen(fd,"wb") as marker:
            marker.write(hashlib.sha256(raw).hexdigest().encode("ascii"))
            marker.flush()
            os.fsync(marker.fileno())
        parent=os.open(directory,os.O_RDONLY|os.O_DIRECTORY|os.O_NOFOLLOW)
        try:
            os.fsync(parent)
        finally:
            os.close(parent)
        guard.recheck_sequences(conn,state,key)
        conn.execute(sql.SQL("SET LOCAL ROLE {}").format(sql.Identifier(names[2])))
        conn.execute("SELECT pg_catalog.pg_stat_clear_snapshot()")
        changed=conn.execute("""
            INSERT INTO sv_transition.first_records(operation,scope,authority,batch,generation,archive,inventory,expires,contract)
            SELECT %s,%s,%s,%s,%s,%s,%s,%s,%s
            WHERE pg_catalog.pg_current_wal_insert_lsn()=%s::pg_catalog.pg_lsn
              AND NOT EXISTS (SELECT FROM pg_catalog.pg_stat_activity WHERE datname=current_database()
                              AND pid<>pg_backend_pid())
              AND NOT EXISTS (SELECT FROM pg_catalog.pg_prepared_xacts WHERE database=current_database())
              AND EXISTS (SELECT FROM pg_catalog.pg_roles WHERE rolname=session_user
                          AND rolcanlogin AND rolvaliduntil>clock_timestamp())
        """,(approval["operation"],approval["tenant"]+"/"+approval["epoch"],hashlib.sha256(raw).hexdigest(),
              approval["batch"],generation,digest,inventory_digest,approval["expires"],admission_contract(approval),wal)).rowcount
        guard.require(changed==1,"FIRST_INSERT_FENCE_CHANGED")

def reconcile(conn, operation, expected_digest, *, source=None):
    """Read the primary after maintenance cleanup, with a fresh snapshot after the fence."""
    guard.require(conn.autocommit and conn.info.transaction_status == TransactionStatus.IDLE,
                  "DEDICATED_READER")
    with conn.transaction():
        conn.execute("SET TRANSACTION ISOLATION LEVEL READ COMMITTED READ ONLY")
        conn.execute("SET LOCAL search_path TO pg_catalog")
        conn.execute("SET LOCAL row_security TO off")
        conn.execute("SET LOCAL statement_timeout TO '5s'")
        conn.execute("SET LOCAL lock_timeout TO '2s'")
        login = roles(conn)[0]
        if source is not None:
            identity = conn.execute("""
                SELECT oid, (pg_control_system()).system_identifier::text
                FROM pg_database WHERE datname=current_database()
            """).fetchone()
            guard.require(identity == source, "RESTORE_SOURCE")
        conn.execute("LOCK TABLE sv_transition.first_records IN ACCESS SHARE MODE")
        guard.require(conn.execute("""
            SELECT NOT pg_is_in_recovery() AND c.relkind='r' AND c.relpersistence='p'
                AND NOT c.relrowsecurity AND has_schema_privilege(c.relnamespace,'USAGE')
                AND has_table_privilege(c.oid,'SELECT')
            FROM pg_class c WHERE c.oid='sv_transition.first_records'::regclass
        """).fetchone() == (True,), "FIRST_RECORD_VISIBILITY")
        # Never infer absence from a snapshot taken while COMMIT might still be pending.
        guard.require(conn.execute("""
            SELECT NOT rolcanlogin AND NOT EXISTS (
                SELECT FROM pg_stat_activity WHERE usesysid=r.oid)
              AND NOT EXISTS (SELECT FROM pg_prepared_xacts WHERE database=current_database())
              AND NOT EXISTS (SELECT FROM pg_locks WHERE relation='sv_transition.first_records'::regclass
                              AND pid IS DISTINCT FROM pg_backend_pid() AND mode <> 'AccessShareLock')
            FROM pg_roles r WHERE rolname=%s
        """, (login,)).fetchone() == (True,), "FIRST_RECORD_IN_FLIGHT")
        rows = conn.execute("""
            SELECT operation=%s AND authority=%s FROM sv_transition.first_records LIMIT 2
        """, (operation, expected_digest)).fetchall()
        if rows:
            guard.require(rows == [(True,)], "FIRST_RECORD_CONFLICT")
            return "RECORDED_FULL_RESTORE_CLOSED"
        conn.execute("SELECT pg_stat_clear_snapshot()")
        guard.require(conn.execute("""
            SELECT NOT EXISTS (SELECT FROM pg_stat_activity WHERE datname=current_database()
                               AND pid<>pg_backend_pid())
        """).fetchone() == (True,), "FIRST_RECORD_NOT_ISOLATED")
        guard.require(conn.execute("SELECT NOT EXISTS (SELECT FROM sv_transition.first_records)").fetchone()
                      == (True,), "FIRST_RECORD_CHANGED")
        return "ABSENT_REQUIRES_NEW_ATTEMPT"
