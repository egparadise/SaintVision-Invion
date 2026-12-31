"""Read-only, conservative pre-restore interlock for an exclusively fenced PostgreSQL primary.

The supervisor owns all privileged/background writers and either disables all
target connections after opening this reader, or configures CONNECTION LIMIT 1
before the backup window, revokes PUBLIC CONNECT and grants only the restricted
reader login CONNECT among ordinary logins. Use this same reader for pg_dump.
In single-slot mode capture begin(), disconnect the
reader, run an ordinary single-connection pg_dump, reconnect the reader, and
seal(). A writer or checkpoint during the gap conservatively invalidates the
whole backup. Exclude superusers, replication and other bypass connections
throughout the maintenance window. At handoff the reader retains the last slot
and the CONNECT ACL stays closed to writers even if the reader disconnects.
The supervisor must abort on a lost reader, keep the ACL closed and take the
server offline before releasing custody. Never change the gate during comparison.
Never use this procedure to discard legitimate post-backup activity, including
channel changes or heartbeats. A different recovery design is needed then.
A checkpoint or autovacuum that advances the insertion LSN is sufficient to
refuse, including vacuum in another database. A vacuum that emits no WAL does
not itself change this marker. Only an unchanged fenced cluster interval with
matching complete row/sequence evidence can pass; never subtract housekeeping WAL.

Supply an independently reviewed exact relation-to-category inventory and a
private 32-byte authentication key from outside the database/backup. Keep the
authenticated checkpoints private. Only refusal codes and category counts are
public. The caller must hold the backup descriptor for the entire handoff, read
from that descriptor, and never reopen a backup pathname. A successful check is
not a reusable restore permit; only handoff() calls the supervisor at the fence.
The guard neither changes server configuration nor performs a restore.
"""
from collections import Counter
import hashlib
import hmac
import json
import os
import stat

import psycopg
from psycopg import sql
from psycopg.pq import TransactionStatus


CATEGORIES = {"work", "lease", "result", "approval", "evidence", "audit",
              "registration", "certificate", "other"}
# These exclusions have no independent application rows. Large objects and
# foreign/unlogged storage cannot be certified by this implementation.
EXCLUSIONS = {
    "bootstrap catalog relations": "built-in pg_catalog/information_schema OIDs below FirstNormalObjectId",
    "pg_toast": "values are read through their owning columns",
    "indexes, views, composite types": "derived storage, queries or type definitions",
    "partition parents": "inventoried, with physical rows counted at the leaf",
}


class Refused(Exception):
    def __init__(self, code, counts=None):
        self.code = code
        self.counts = counts or {}
        super().__init__(json.dumps({"reason": code, "counts": self.counts}, sort_keys=True))


def require(condition, code):
    if not condition:
        raise Refused(code)


def canon(obj):
    return json.dumps(obj, ensure_ascii=True, allow_nan=False, sort_keys=True, separators=(",", ":")).encode()


def tag(key, domain, raw):
    require(isinstance(key, bytes) and len(key) >= 32, "AUTHORITY_KEY")
    return hmac.new(key, b"node-restore-guard/v1\0" + domain + b"\0" + raw, hashlib.sha256).hexdigest()


def envelope(key, phase, body):
    return {"body": body, "tag": tag(key, phase, canon(body))}


def authentic(key, phase, document):
    require(isinstance(document, dict) and set(document) == {"body", "tag"}
            and isinstance(document["tag"], str)
            and hmac.compare_digest(tag(key, phase, canon(document["body"])), document["tag"]), "CHECKPOINT_AUTH")
    return document["body"]


def backup_hash(stream):
    try:
        fd = stream.fileno()
        def identity():
            info = os.fstat(fd)
            require(stat.S_ISREG(info.st_mode) and info.st_size > 0, "BACKUP_FILE")
            return info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns
        before = identity()
        stream.seek(0)
        hasher = hashlib.sha256()
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            hasher.update(chunk)
        digest = hasher.hexdigest()
        stream.seek(0)
        require(before == identity(), "BACKUP_CHANGED")
        return digest
    except (OSError, ValueError):
        raise Refused("BACKUP_UNREADABLE") from None


def fence(conn):
    # Database-local client sessions include idle and idle-in-transaction
    # writers. A prepared transaction survives the disappearance of its client.
    return _fence_for(conn, conn.execute("SELECT current_user::text").fetchone()[0])


def _fence_for(conn, admitted_login):
    conn.execute("SELECT pg_stat_clear_snapshot()")
    row = conn.execute("""
        SELECT (NOT d.datallowconn OR (
                   d.datconnlimit=1
                   AND NOT EXISTS (SELECT FROM aclexplode(coalesce(d.datacl,acldefault('d',d.datdba))) x
                                   WHERE x.grantee=0 AND x.privilege_type='CONNECT')
                   AND NOT EXISTS (SELECT FROM pg_roles r WHERE r.rolcanlogin AND NOT r.rolsuper
                                   AND r.rolname<>%s AND has_database_privilege(r.oid,d.oid,'CONNECT'))
               )) AND NOT pg_is_in_recovery()
           AND NOT EXISTS (SELECT FROM pg_stat_activity a WHERE a.datid=d.oid AND a.pid<>pg_backend_pid())
           AND NOT EXISTS (SELECT FROM pg_prepared_xacts WHERE database=current_database())
           AND NOT EXISTS (SELECT FROM pg_subscription WHERE subdbid=d.oid AND subenabled),
           d.oid, (pg_control_system()).system_identifier::text,
           (pg_control_checkpoint()).timeline_id, extract(epoch FROM pg_postmaster_start_time())::text,
           pg_current_wal_insert_lsn()::text, d.datallowconn
        FROM pg_database d WHERE d.datname=current_database()
    """, (admitted_login,)).fetchone()
    require(row and row[0], "DATABASE_NOT_FENCED")
    return list(row[1:5]), row[5], row[6]


def rows(conn, relation, oid, key):
    pk = conn.execute("""
        SELECT a.attname FROM pg_index i
        CROSS JOIN LATERAL unnest(i.indkey) WITH ORDINALITY AS k(num,ord)
        JOIN pg_attribute a ON a.attrelid=i.indrelid AND a.attnum=k.num
        WHERE i.indrelid=%s AND i.indisprimary AND k.ord<=i.indnkeyatts ORDER BY k.ord
    """, (oid,)).fetchall()
    columns = sql.SQL(",").join(sql.Identifier("t", col) for col, in pk)
    identity = sql.SQL("record_send(ROW({}))").format(columns) if pk else sql.SQL("record_send(t)")
    query = sql.SQL("SELECT {},record_send(t) FROM ONLY {} AS t").format(identity, relation)
    contents = {}
    with conn.cursor(name="guard_rows") as cursor:
        cursor.execute(query)
        for primary, record in cursor:
            k = tag(key, b"key", bytes(primary))
            val = tag(key, b"row", bytes(record))
            if k in contents:
                require(not pk and contents[k][0] == val, "ROW_IDENTITY")
                contents[k][1] += 1
            else:
                contents[k] = [val, 1]
    return contents


def sample(conn, inventory, generation, key):
    require(conn.autocommit and conn.info.transaction_status == TransactionStatus.IDLE, "DEDICATED_READER")
    try:
        with conn.transaction():
            conn.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
            conn.execute("SET LOCAL search_path = pg_catalog")
            conn.execute("SET LOCAL row_security = off")
            conn.execute("SET LOCAL timezone = 'UTC'")
            conn.execute("SET LOCAL lock_timeout = '3s'")
            return _sample_tables(conn, inventory, generation, key, fence)
    except psycopg.Error:
        # Includes row_security=off rejecting a filtered scan and missing grants.
        raise Refused("INCOMPLETE_DATABASE_READ") from None


def sequence_value(conn, relation, key):
    row = conn.execute(sql.SQL("SELECT last_value,is_called,log_cnt FROM {}").format(relation)).fetchone()
    return {"sequence": [tag(key, b"sequence", canon(row)), 1]}


def recheck_sequences(conn, state, key, reason="SEQUENCE_CHANGED"):
    """Re-read sequence state after the WAL fence; cached nextval can emit no WAL."""
    for name, (_, oid, kind, expected) in state["tables"].items():
        if kind != "S":
            continue
        namespace, relation = name.split(".")
        identity = conn.execute("SELECT c.oid,s.seqcache FROM pg_catalog.pg_class c "
                                "JOIN pg_catalog.pg_namespace n ON n.oid=c.relnamespace "
                                "JOIN pg_catalog.pg_sequence s ON s.seqrelid=c.oid "
                                "WHERE n.nspname=%s AND c.relname=%s",(namespace,relation)).fetchone()
        require(identity==(oid,1), "SEQUENCE_IDENTITY")
        require(sequence_value(conn, sql.Identifier(namespace, relation), key) == expected, reason)


def _sample_tables(conn, inventory, generation, key, check_fence, *, first_record=False, prior=None):
    """Compare the same relation set in the caller's already isolated transaction."""
    require(type(generation) is int and generation > 0, "GENERATION")
    require(isinstance(inventory, dict) and CATEGORIES - {"other"} <= set(inventory.values())
            <= CATEGORIES, "INVENTORY")
    if conn.execute("SELECT pg_catalog.to_regclass('sv_transition.first_records') IS NOT NULL").fetchone()[0]:
        require(not conn.execute("SELECT 1 FROM sv_transition.first_records LIMIT 1").fetchone(),
                "FULL_RESTORE_CLOSED")
    db, wal, open_slot = check_fence(conn)
    require(not conn.execute("SELECT rolsuper OR rolcreaterole OR rolcreatedb OR rolreplication FROM pg_roles WHERE rolname=current_user").fetchone()[0],
            "DEDICATED_READER")
    require(not conn.execute("SELECT EXISTS (SELECT FROM pg_largeobject_metadata)").fetchone()[0],
            "LARGE_OBJECT_STORAGE")
    rels = conn.execute("""
        SELECT n.nspname,c.relname,c.oid,c.relkind,c.relpersistence,
               CASE WHEN c.relkind='S' THEN has_sequence_privilege(c.oid,'UPDATE,USAGE')
                 ELSE has_table_privilege(c.oid,'INSERT,UPDATE,DELETE,TRUNCATE') END,
               CASE WHEN c.relkind='S' THEN has_sequence_privilege(c.oid,'SELECT')
                 ELSE has_table_privilege(c.oid,'SELECT') END
        FROM pg_class c JOIN pg_namespace n ON n.oid=c.relnamespace
        WHERE c.relkind IN ('r','p','S','m','f')
          AND NOT (n.nspname IN ('pg_catalog','information_schema') AND c.oid<16384)
          AND NOT (n.nspname='pg_toast' AND EXISTS
                   (SELECT FROM pg_class parent WHERE parent.reltoastrelid=c.oid))
        ORDER BY n.nspname,c.relname
    """).fetchall()
    require(all("." not in ns and "." not in name for ns,name,*_ in rels), "RELATION_NAME")
    require({ns+"."+name for ns,name,*_ in rels} == set(inventory), "RELATION_INVENTORY")
    tables = {}
    for ns, name, oid, kind, persistence, writable, readable in rels:
        require(not writable, "READER_HAS_WRITE_PRIVILEGE")
        # A partition parent is never scanned here, but pg_dump needs SELECT to lock it.
        require(readable, "INCOMPLETE_DATABASE_READ")
        require(persistence == "p" and kind != "f", "UNSUPPORTED_STORAGE")
        relation = sql.Identifier(ns, name)
        if kind == "S":
            cache = conn.execute("SELECT seqcache FROM pg_sequence WHERE seqrelid=%s", (oid,)).fetchone()
            require(cache and cache[0] == 1, "SEQUENCE_CACHE_UNOBSERVABLE")
            value = conn.execute(sql.SQL("SELECT last_value,is_called,log_cnt FROM {}").format(relation)).fetchone()
            contents = {"sequence": [tag(key, b"sequence", canon(value)), 1]}
        elif kind == "p":
            contents = {}
        else:
            contents = rows(conn, relation, oid, key)
        tables[ns+"."+name] = [inventory[ns+"."+name], oid, kind, contents]
    after = check_fence(conn)
    state=dict(db=db, wal=wal, generation=generation, tables=tables)
    if after != (db, wal, open_slot):
        refusal = Refused("DURING_SCAN_CHANGE")
        # Only first-record callers may request a diagnosis. Never return a
        # changed sample, even if a subsequent independent inspection succeeds.
        if first_record and open_slot and after[0] == db and after[2] is True:
            recheck_sequences(conn, state, key)
            if prior is not None:
                require(prior["wal"] == wal, "DURING_SCAN_CHANGE")
                compare(prior, state)
            refusal.scan_window = (db, wal, after[1])
        raise refusal
    recheck_sequences(conn,state,key)
    return state


def compare(old, new):
    require(old["db"] == new["db"], "DATABASE_IDENTITY")
    require(old["generation"] == new["generation"], "GENERATION")
    require(old["tables"].keys() == new["tables"].keys(), "RELATION_INVENTORY")
    counts = {}
    for name, (category, oid, kind, prior) in old["tables"].items():
        current_category, current_oid, current_kind, current = new["tables"][name]
        require((category, oid, kind) == (current_category, current_oid, current_kind), "RELATION_IDENTITY")
        change = counts.setdefault(category, Counter())
        for k in prior.keys() | current.keys():
            a, an = prior.get(k, (None, 0))
            b, bn = current.get(k, (None, 0))
            if an and bn and a != b:
                change["changed"] += min(an, bn)
            if an < bn:
                change["added"] += bn - an
            if an > bn:
                change["deleted"] += an - bn
    if any(counts.values()):
        raise Refused("DATA_CHANGED", {k:dict(v) for k,v in counts.items() if v})
    require(old["wal"] == new["wal"], "INTERVENING_WAL")


def begin(conn, inventory, generation, key):
    return envelope(key, b"before-backup", sample(conn, inventory, generation, key))


def seal(conn, inventory, generation, key, before, backup):
    prior = authentic(key, b"before-backup", before)
    digest = backup_hash(backup)
    compare(prior, sample(conn, inventory, generation, key))
    return envelope(key, b"sealed", {"state": prior, "backup": digest})


def handoff(conn, inventory, generation, key, sealed, backup, enter_offline_restore):
    """Call the fence-owning supervisor synchronously with the checked open descriptor.

    It must keep database ingress disabled, prohibit privileged/background writers,
    and take offline custody before relinquishing that fence. Never use a saved
    success result to authorize a later restoration. On any error leave it closed.
    """
    body = authentic(key, b"sealed", sealed)
    require(hmac.compare_digest(body["backup"], backup_hash(backup)), "BACKUP_MISMATCH")
    compare(body["state"], sample(conn, inventory, generation, key))
    try:
        with conn.transaction():
            conn.execute("SET TRANSACTION READ ONLY")
            conn.execute("SET LOCAL search_path = pg_catalog")
            identity, wal, slot_open = fence(conn)
            require(identity == body["state"]["db"] and wal == body["state"]["wal"], "HANDOFF_CHANGED")
            require(fence(conn) == (identity, wal, slot_open), "HANDOFF_CHANGED")
            recheck_sequences(conn,body["state"],key,"HANDOFF_CHANGED")
    except psycopg.Error:
        raise Refused("FENCE_LOST") from None
    return enter_offline_restore(backup)
