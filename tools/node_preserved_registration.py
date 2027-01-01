"""Two-person authorization for one preserved, independently identified unlinked registration.

Upgrade the guarded ledger by reapplying preserve_registration.sql. Use --inspect NODE
to obtain proposed signature fields. Approvers review each added column and sign the
entire JSON with its purpose as signature domain. Old v1 signatures remain readable
through the pinned original projection. Dropped, renamed or retyped columns need a
separate migration. Before commit, rollback discards a failed revision. After commit
retain the complete ledger and guards; roll back the application with writers paused
and keep this verifier for inventory. A v1-only verifier cannot consume v2 approvals.
"""
from datetime import datetime, timezone
import json
from psycopg import sql
from uuid import UUID

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

from node_transition_approval import HEX, NODE, TRUST, digest, secure, require, unique

LEGACY = "saintvision/node-preserved-registration/v1"
PURPOSE = "saintvision/node-preserved-registration/v2"
REBIND = "saintvision/node-preserved-registration/rebind/v2"
# Each type tag includes PostgreSQL's type modifier. Changes to an existing
# column require a separately reviewed migration, never an additive rebind.
BASE = {"tenant_id":"uuid:-1", "node_id":"text:-1", "status":"text:-1",
        "heartbeat_at":"timestamptz:-1", "recovery_epoch":"uuid:-1",
        "clock_skew_seconds":"numeric:-1", "probe_started_at":"timestamptz:-1"}
OBSERVATION = {"observed_version": "int8:-1", "observed_certificate": "text:-1", "link_guard": "bool:-1"}
INTEGRATED = BASE | OBSERVATION
SUPPORTED = {"uuid","text","varchar","timestamptz","numeric","int2","int4","int8","bool","bytea"}

FIELDS = {"purpose", "authorization", "tenant", "epoch", "node", "status", "channelAbsent", "rowDigest",
          "reason", "identityEvidence", "requester", "expires"}


def verify(raw, signatures, trust, tenant, epoch, *, now=None):
    require(len(raw) <= 8192 and len(signatures) == 2, "exactly two detached approvals required")
    doc = json.loads(raw, object_pairs_hook=unique)
    require(type(doc) is dict and doc.get("purpose") in (LEGACY, PURPOSE, REBIND), "exclusion purpose differs")
    rebind = doc["purpose"] == REBIND
    fields = FIELDS
    if doc["purpose"] == PURPOSE and "columns" in doc:
        require(doc["columns"] == INTEGRATED, "unknown initial registration projection")
        fields = FIELDS | {"columns"}
    require(set(doc) == (FIELDS | {"previousGrant","columns"} if rebind else fields), "approval fields differ")
    if rebind:
        require(type(doc["columns"]) is dict and HEX.fullmatch(doc["previousGrant"]), "previous grant and columns required")
    require((doc["tenant"],doc["epoch"]) == (tenant, epoch) and NODE.fullmatch(doc["node"]),
            "exact preserved device scope required")
    for field in ("authorization","tenant","epoch","requester"):
        require(str(UUID(doc[field])) == doc[field], "invalid exclusion identifier")
    require(UUID(doc["authorization"]).version == 4 and doc["status"] == "offline"
            and doc["channelAbsent"] is True, "only a named offline unlinked registration is eligible")
    require(all(HEX.fullmatch(doc[k]) for k in ("rowDigest","identityEvidence"))
            and isinstance(doc["reason"],str) and 1 <= len(doc["reason"].strip()) <= 500,
            "identity evidence and exclusion reason required")
    deadline = datetime.fromisoformat(doc["expires"].replace("Z","+00:00"))
    require(deadline.tzinfo == timezone.utc and deadline > (now or datetime.now(timezone.utc)), "exclusion expired")
    # The protected directory binds each independently verified person's identity to a pinned SPKI.
    seen = set()
    for person, signature in signatures.items():
        require(str(UUID(person)) == person and person != doc["requester"], "independent approver required")
        folder = trust / "preserved-registration-approvers" / person
        key = serialization.load_pem_public_key(secure(folder/"approver.pub").read_bytes())
        require(isinstance(key,Ed25519PublicKey), "unexpected exclusion key")
        pin = digest(key.public_bytes(serialization.Encoding.DER,serialization.PublicFormat.SubjectPublicKeyInfo))
        require(pin not in seen and secure(folder/"approver.spki-sha256").read_text("ascii").strip() == pin,
                "distinct pinned approver keys required")
        key.verify(signature, doc["purpose"].encode() + b"\0" + raw)
        seen.add(pin)
    return doc


def effective_members(registered, exclusions):
    """Remove only exact verified, preserved records. Callers still compare the full remaining list."""
    require(len(registered) == len(set(registered)) and len(exclusions) == len(set(exclusions))
            and set(exclusions).issubset(registered), "preserved registration inventory differs")
    return sorted(set(registered).difference(exclusions))


def schema(conn):
    return dict(conn.execute("""
        SELECT a.attname, CASE WHEN ns.nspname='pg_catalog' THEN t.typname ELSE ns.nspname||'.'||t.typname END
                          ||':'||a.atttypmod::text
        FROM pg_catalog.pg_attribute a JOIN pg_catalog.pg_type t ON t.oid=a.atttypid
        JOIN pg_catalog.pg_namespace ns ON ns.oid=t.typnamespace
        WHERE a.attrelid='inv.nodes'::regclass AND a.attnum>0 AND NOT a.attisdropped
    """).fetchall())


def compare_columns(expected, actual, *, allow_added=False):
    changed = sorted(k for k in expected if actual.get(k) != expected[k])
    extra = sorted(set(actual) - set(expected))
    require(not changed, "missing or changed columns: " + ", ".join(changed))
    require(allow_added or not extra, "unapproved columns: " + ", ".join(extra))


def measure(conn, tenant, epoch, node, *, lock=True, columns=None, legacy=False, allow_added=False):
    # Pin the relation before inspecting its catalog (also valid in read-only transactions).
    conn.execute("LOCK TABLE inv.nodes IN ACCESS SHARE MODE")
    actual = schema(conn)
    if columns is None:
        columns = INTEGRATED if actual == INTEGRATED and not legacy else BASE
    compare_columns(columns, actual, allow_added=allow_added)
    if OBSERVATION.keys() & columns.keys():
        compare_columns(INTEGRATED, columns, allow_added=True)
    conn.execute("SET LOCAL TIME ZONE 'UTC'")
    conn.execute("SELECT set_config('inv.tenant_id',%s,true)", (tenant,))
    conn.execute("SET LOCAL DateStyle = 'ISO, YMD'")
    conn.execute("SET LOCAL bytea_output = 'hex'")
    parts = []
    for name, tag in sorted(columns.items()):
        kind = tag.split(":")[0]
        require(kind in SUPPORTED, "unsupported column codec: " + name)
        col = sql.Identifier(name)
        if legacy:
            parts.append(col)
        elif kind == "timestamptz":
            parts.append(sql.SQL("pg_catalog.encode(pg_catalog.timestamptz_send({}), 'hex')").format(col))
        elif kind == "bytea":
            parts.append(sql.SQL("pg_catalog.encode({}, 'hex')").format(col))
        elif kind == "numeric":
            parts.append(sql.SQL("pg_catalog.trim_scale({})::text").format(col))
        else:
            parts.append(sql.SQL("{}::text").format(col))
    projection = sql.SQL(",").join(parts)
    if legacy:
        projection = sql.SQL("(SELECT pg_catalog.to_jsonb(old_row)::text FROM (SELECT {}) old_row)").format(projection)
    row = conn.execute(sql.SQL(
        "SELECT {},n.status,n.recovery_epoch::text,"
        " n.heartbeat_at < pg_catalog.clock_timestamp()-interval '60 seconds' "
        "FROM inv.nodes n WHERE tenant_id=%s AND node_id=%s" + (" FOR UPDATE" if lock else "")).format(projection), (tenant,node)).fetchone()
    require(row and row[-3:] == ("offline",epoch,True), "registration scope, status or heartbeat changed")
    if "link_guard" in columns:
        # A preserved row never has a channel. Only an authenticated observation
        # of an active channel may write the version and certificate together.
        values = dict(zip(sorted(columns), row[:-3], strict=True))
        require((values["observed_version"], values["observed_certificate"], values["link_guard"])
                == (None, None, "true"), "preserved observation state differs")
    # Holding the node row prevents new child foreign-key references. Locks on the
    # unkeyed and historical inventories also serialize independent reservation writers.
    for table in ("node_channels","node_channel_audit","resources","tool_claims","execution_deliveries",
                  "project_nodes","node_resource_snapshots"):
        require(not conn.execute(f"SELECT 1 FROM inv.{table} WHERE tenant_id=%s AND node_id=%s LIMIT 1",
                                 (tenant,node)).fetchone(), "preserved registration acquired an association")
    require(not conn.execute("SELECT 1 FROM sv_transition.reservations WHERE scope=%s AND node_id=%s LIMIT 1",
                             (tenant+"/"+epoch,node)).fetchone(), "preserved registration has a reservation")
    if legacy:
        return digest(row[0].encode("utf-8"))
    # ASCII escaped UTF-8 JSON, ordered names, explicit nulls, no locale dependent formatting.
    values = [[name, columns[name], value] for name, value in zip(sorted(columns), row[:-3])]
    return digest(json.dumps([2, values], ensure_ascii=True, separators=(",",":")).encode("ascii"))


def grant_chain(conn, row, trust, tenant, epoch):
    node, row_digest, root_id, current, raw, signatures, admitted = row
    def recorded(raw, signatures, admitted, checksum):
        require(digest(raw) == checksum, "preservation ledger grant digest differs")
        return verify(raw, {p:bytes.fromhex(v) for p,v in signatures.items()}, trust, tenant, epoch, now=admitted)
    head = recorded(raw, signatures, admitted, current)
    require(head["purpose"] in (LEGACY, PURPOSE) and
            (head["node"],head["rowDigest"],head["authorization"]) == (node,row_digest,root_id),
            "preservation ledger scope differs from signed approval")
    revisions = conn.execute("SELECT previous_digest,grant_digest,approval,signatures,recorded_at,authorization_id::text "
                             "FROM sv_transition.preservation_revisions WHERE root_id=%s", (root_id,)).fetchall()
    remaining = {r[0]:r[1:] for r in revisions}
    columns = head.get("columns", BASE)
    ids = {root_id}
    while remaining:
        require(current in remaining, "broken preservation history")
        checksum, raw, signatures, admitted, auth_id = remaining.pop(current)
        nxt = recorded(raw, signatures, admitted, checksum)
        require(nxt["purpose"] == REBIND and nxt["previousGrant"] == current and nxt["node"] == node
                and nxt["authorization"] == auth_id and auth_id not in ids
                and nxt["identityEvidence"] == head["identityEvidence"], "revision scope or predecessor differs")
        compare_columns(columns, nxt["columns"], allow_added=True)
        require(nxt["columns"] != columns or head["purpose"] == LEGACY, "no schema or format change")
        ids.add(auth_id)
        head, current, columns = nxt, checksum, nxt["columns"]
    return head, current, columns, ids


def check_inventory(conn, tenant, epoch, *, lock=True, trust=TRUST):
    rows = conn.execute(
        "SELECT node_id,row_digest,authorization_id::text,grant_digest,approval,signatures,recorded_at "
        "FROM sv_transition.preserved_registrations WHERE tenant=%s AND epoch=%s ORDER BY node_id",
        (tenant, epoch)).fetchall()
    verified = []
    for row in rows:
        head, _, columns, _ = grant_chain(conn, row, trust, tenant, epoch)
        require(measure(conn, tenant, epoch, head["node"], lock=lock, columns=columns,
                        legacy=head["purpose"] == LEGACY) == head["rowDigest"], "preserved registration changed")
        verified.append(head["node"])
    return verified


def preserve(conn, raw, signatures, trust, tenant, epoch, identity_evidence):
    require(not conn.autocommit, "preservation requires an explicit transaction")
    require(conn.execute("SHOW transaction_isolation").fetchone()[0] == "read committed", "read committed required")
    # SHOW opened the caller's transaction even on an idle connection. The
    # nested transaction is a savepoint: a rejected final measurement cannot
    # leave an approval behind if a caller catches the exception and commits.
    with conn.transaction():
        _admit(conn, raw, signatures, trust, tenant, epoch, identity_evidence)


def _admit(conn, raw, signatures, trust, tenant, epoch, identity_evidence):
    from node_authority import require_two
    conn.execute("SELECT set_config('inv.tenant_id',%s,true)",(tenant,))
    require_two(conn,tenant)
    doc = verify(raw,signatures,trust,tenant,epoch)
    require(doc["purpose"] != LEGACY, "legacy approvals are read-only")
    require(0 < len(identity_evidence) <= 65536 and digest(identity_evidence) == doc["identityEvidence"],
            "verified source evidence is missing or different")
    origin = json.loads(identity_evidence, object_pairs_hook=unique)
    require(origin.get("node") == doc["node"] and origin.get("tenant") == tenant and origin.get("epoch") == epoch
            and origin.get("resolution") == "confirmed" and isinstance(origin.get("sourceDigest"),str)
            and HEX.fullmatch(origin["sourceDigest"]), "origin of the preserved registration is unconfirmed")
    require(conn.execute("SELECT pg_catalog.pg_try_advisory_xact_lock(pg_catalog.hashtextextended(%s,0))",
                         (tenant+"/"+epoch,)).fetchone()[0], "handover in progress")
    # Take relation locks in the same order before both measurements, including
    # tables whose writers do not acquire a foreign-key lock on inv.nodes.
    conn.execute("LOCK TABLE inv.nodes, inv.node_channels, inv.node_channel_audit, inv.resources, "
                 "inv.tool_claims, inv.execution_deliveries, inv.project_nodes, inv.node_resource_snapshots, "
                 "sv_transition.reservations, sv_transition.preserved_registrations IN SHARE ROW EXCLUSIVE MODE")
    protected = conn.execute(
        "SELECT n.nspname||'.'||c.relname FROM pg_catalog.pg_trigger t JOIN pg_catalog.pg_class c ON c.oid=t.tgrelid "
        "JOIN pg_catalog.pg_namespace n ON n.oid=c.relnamespace WHERE t.tgname='preserve_unlinked_row' "
        "AND t.tgfoid='sv_transition.preserve_unlinked()'::regprocedure AND t.tgenabled IN ('O','A')").fetchall()
    required = {"inv."+t for t in ("nodes","node_channels","node_channel_audit","resources","tool_claims",
                "execution_deliveries","project_nodes","node_resource_snapshots")} | {"sv_transition.reservations"}
    require(required == {r[0] for r in protected}, "persistent exclusion guards not installed")
    audit_guards = conn.execute("""
        SELECT t.tgname, n.nspname||'.'||c.relname, fns.nspname||'.'||f.proname, t.tgtype
        FROM pg_catalog.pg_trigger t JOIN pg_catalog.pg_class c ON c.oid=t.tgrelid
        JOIN pg_catalog.pg_namespace n ON n.oid=c.relnamespace
        JOIN pg_catalog.pg_proc f ON f.oid=t.tgfoid
        JOIN pg_catalog.pg_namespace fns ON fns.oid=f.pronamespace
        WHERE t.tgrelid IN ('inv.nodes'::regclass,'sv_transition.preserved_registrations'::regclass,
                            'sv_transition.preservation_revisions'::regclass)
          AND t.tgname IN ('preserve_unlinked_nodes_truncate','immutable_preservation_audit','immutable_revision_audit')
          AND t.tgenabled IN ('O','A') AND NOT t.tgisinternal
    """).fetchall()
    # PostgreSQL pg_trigger flags: BEFORE=2, DELETE=8, UPDATE=16, TRUNCATE=32.
    require(set(audit_guards) == {
        ("preserve_unlinked_nodes_truncate","inv.nodes","sv_transition.preserve_unlinked",34),
        ("immutable_preservation_audit","sv_transition.preserved_registrations",
         "sv_transition.immutable_preservation_audit",58),
        ("immutable_revision_audit","sv_transition.preservation_revisions",
         "sv_transition.immutable_preservation_audit",58),
    }, "persistent audit guards not installed")
    args = tenant,epoch,doc["node"]
    columns = doc.get("columns", BASE)
    conn.execute("LOCK TABLE sv_transition.operations, sv_transition.membership_additions, "
                 "sv_transition.successor_batches, "
                 "sv_transition.preservation_revisions IN SHARE ROW EXCLUSIVE MODE")
    pending = conn.execute("""
        SELECT EXISTS(SELECT FROM sv_transition.operations WHERE scope=%s AND phase NOT IN ('complete','superseded'))
            OR EXISTS(SELECT FROM sv_transition.membership_additions WHERE tenant=%s AND epoch=%s AND phase NOT IN ('handed-over','cancelled'))
            OR EXISTS(SELECT FROM sv_transition.successor_batches b
                      LEFT JOIN sv_transition.operations o ON b.kind='closure' AND o.operation=b.authority_id
                      LEFT JOIN sv_transition.membership_additions m ON b.kind='membership' AND m.grant_id=b.authority_id
                      WHERE b.phase='prepared' AND (o.scope=%s OR (m.tenant=%s AND m.epoch=%s)
                          OR (o.operation IS NULL AND m.grant_id IS NULL)))
    """,(tenant+"/"+epoch,tenant,epoch,tenant+"/"+epoch,tenant,epoch)).fetchone()[0]
    require(not pending, "handover in progress")
    if doc["purpose"] == REBIND:
        root = conn.execute("SELECT node_id,row_digest,authorization_id::text,grant_digest,approval,signatures,recorded_at "
                            "FROM sv_transition.preserved_registrations WHERE tenant=%s AND epoch=%s AND node_id=%s",
                            args).fetchone()
        require(root, "previous preservation for this row required")
        previous, checksum, old_columns, ids = grant_chain(conn, root, trust, tenant, epoch)
        require(doc["previousGrant"] == checksum and doc["authorization"] not in ids
                and doc["identityEvidence"] == previous["identityEvidence"], "previous approval differs")
        require(measure(conn,*args,columns=old_columns,legacy=previous["purpose"] == LEGACY,allow_added=True)
                == previous["rowDigest"], "previously signed row values changed")
        columns = doc["columns"]
        compare_columns(old_columns, columns, allow_added=True)
        require(columns != old_columns or previous["purpose"] == LEGACY, "no schema or format change")
    require(measure(conn,*args,columns=columns) == doc["rowDigest"], "signed registration row differs")
    votes = json.dumps({person:sig.hex() for person,sig in signatures.items()})
    if doc["purpose"] == REBIND:
        conn.execute("INSERT INTO sv_transition.preservation_revisions "
                     "(authorization_id,root_id,previous_digest,grant_digest,approval,signatures) "
                     "VALUES(%s,%s,%s,%s,%s,%s::jsonb)",(doc["authorization"],root[2],checksum,digest(raw),raw,votes))
    else:
        conn.execute("INSERT INTO sv_transition.preserved_registrations "
                 "(authorization_id,tenant,epoch,node_id,row_digest,grant_digest,approval,signatures) "
                 "VALUES(%s,%s,%s,%s,%s,%s,%s,%s::jsonb)",
                 (doc["authorization"],*args,doc["rowDigest"],digest(raw),raw,
                  votes))
    require(measure(conn,*args,columns=columns) == doc["rowDigest"], "registration changed before confirmation")
    verify(raw,signatures,trust,tenant,epoch)


def proposal(conn, tenant, epoch, node, trust):
    require(NODE.fullmatch(node), "invalid registration identifier")
    root = conn.execute("SELECT node_id,row_digest,authorization_id::text,grant_digest,approval,signatures,recorded_at "
                        "FROM sv_transition.preserved_registrations WHERE tenant=%s AND epoch=%s AND node_id=%s",
                        (tenant,epoch,node)).fetchone()
    if not root:
        columns = INTEGRATED if schema(conn) == INTEGRATED else BASE
        result = {"purpose": PURPOSE, "rowDigest": measure(conn,tenant,epoch,node,lock=False,columns=columns)}
        if columns == INTEGRATED:
            result["columns"] = columns
        return result
    old, predecessor, known, _ = grant_chain(conn,root,trust,tenant,epoch)
    require(measure(conn,tenant,epoch,node,lock=False,columns=known,legacy=old["purpose"] == LEGACY,
                    allow_added=True) == old["rowDigest"], "previously signed row values changed")
    columns = schema(conn)
    require(columns != known or old["purpose"] == LEGACY, "no schema or format change")
    return {"purpose":REBIND, "columns":columns, "previousGrant":predecessor,
            "rowDigest":measure(conn,tenant,epoch,node,lock=False,columns=columns)}


def main():
    import argparse
    from pathlib import Path
    import psycopg
    from node_transition_approval import TRUST
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--inspect", metavar="NODE", help="print proposed signature fields in a read-only snapshot")
    parser.add_argument("--approval", type=Path)
    parser.add_argument("--signatures", type=Path)
    parser.add_argument("--state", required=True, type=Path)
    parser.add_argument("--identity-evidence", type=Path)
    args = parser.parse_args()
    state = json.loads(secure(args.state/"private-state.json").read_bytes(), object_pairs_hook=unique)
    if args.inspect:
        with psycopg.connect(state["adminDSN"]) as conn:
            conn.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
            print(json.dumps(proposal(conn,state["tenantId"],state["epoch"],args.inspect,TRUST),sort_keys=True))
        return
    if not all((args.approval, args.signatures, args.identity_evidence)):
        parser.error("approval, signatures and identity-evidence required for admission")
    raw = secure(args.approval).read_bytes()
    signatures = json.loads(secure(args.signatures).read_bytes(), object_pairs_hook=unique)
    with psycopg.connect(state["adminDSN"]) as conn:
        conn.execute("SET LOCAL lock_timeout = '5s'")
        preserve(conn,raw,{k:bytes.fromhex(v) for k,v in signatures.items()},TRUST,state["tenantId"],state["epoch"],
                 secure(args.identity_evidence).read_bytes())
    print("Named registration preserved.")


if __name__ == "__main__":
    try:
        main()
    except Exception as error:
        raise SystemExit(str(error) if isinstance(error, ValueError) and str(error).startswith(
            ("unapproved columns:", "missing or changed columns:", "unsupported column codec:"))
                         else f"Registration preservation failed ({type(error).__name__}).") from None
