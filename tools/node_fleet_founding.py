"""One new five-node fleet per existing scope. No pilot-state reconstruction."""
import argparse
from contextlib import ExitStack
import json
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "services/control-plane/src"))
import psycopg
from psycopg.types.json import Jsonb

from node_founding_approval import ACTIONS, canonical, parse, read_approval, check_policies, check_evidence
from node_founding_legacy import snapshot, pins, verified_legacy_ids
from node_transition_approval import TRUST, require, digest, secure
from node_authority import authorize_operation, lock_mode, verify_recorded_operation
from node_work_preflight import check_pending_work
from node_writer_window import check_window, load_window


def scope(doc):
    return doc["tenant"]+"/"+doc["epoch"]


def current(conn, doc):
    return conn.execute("""
        SELECT f.operation::text,o.digest,o.phase,f.origin_operation::text,f.kind,f.approval
        FROM sv_transition.fleet_foundings f JOIN sv_transition.operations o USING(operation,scope)
        WHERE f.scope=%s AND NOT EXISTS (SELECT FROM sv_transition.operations n WHERE n.predecessor=o.operation)
    """, (scope(doc),)).fetchall()


def lock_scope(conn, doc):
    require(conn.execute("SELECT pg_try_advisory_xact_lock(hashtextextended(%s,0))",
                         (scope(doc),)).fetchone()[0], "another writer is active")
    conn.execute("SET LOCAL lock_timeout='5s'")
    conn.execute("LOCK TABLE inv.nodes,inv.node_channels IN SHARE ROW EXCLUSIVE MODE")
    require(conn.execute("SELECT epoch::text FROM inv.control_epoch WHERE singleton FOR SHARE").fetchall()
            == [(doc["epoch"],)], "recovery epoch differs")
    conn.execute("SELECT set_config('inv.tenant_id',%s,true),set_config('sv.transition_operation',%s,true)",
                 (doc["tenant"],doc["operation"]))
    require(conn.execute("""
        SELECT count(*) FROM pg_trigger WHERE tgfoid='sv_transition.guard_legacy()'::regprocedure
          AND tgenabled='O' AND NOT tgisinternal
    """).fetchone() == (22,), "retirement guards unavailable")
    require(conn.execute("""SELECT count(*) FROM pg_trigger WHERE tgname='single_document_use'
              AND tgrelid='sv_transition.fleet_foundings'::regclass AND tgenabled='O'
              AND tgfoid='inv.require_single_document_use()'::regprocedure AND tgtype=5""").fetchone()
            == (1,), "document use guard unavailable")
    for name in ("transition_guard_registration", "founding_detach"):
        require(conn.execute("SELECT count(*) FROM pg_trigger WHERE tgname=%s AND tgenabled='O' "
                             "AND tgrelid IN ('inv.nodes'::regclass,'sv_transition.legacy_registrations'::regclass)",
                             (name,)).fetchone() == (1,), "registration guards unavailable")


def check_environment(conn, doc, trust, *, fresh):
    row, = conn.execute("""SELECT gate_version,approval_id::text,gate_mode,gate_mode_version
        FROM sv_transition.approved_kill(%s,%s)""",(doc["tenant"],doc["epoch"])).fetchall()
    require(list(row[:2]) == doc["kill"] and (not fresh or row[2:] == lock_mode(conn,doc["tenant"])),
            "approved kill differs")
    check_window(conn, load_window(trust, doc["tenant"], doc["epoch"], conn))
    return list(row[:2])


def append_operation(conn, doc, raw, signatures, phase, origin):
    op = doc["operation"]
    prior = doc["predecessor"]
    kind = ACTIONS[doc["purpose"]]
    conn.execute("""INSERT INTO sv_transition.operations
        (operation,scope,batch,plan_digest,predecessor,digest,phase) VALUES(%s,%s,%s,%s,%s,%s,%s)""",
        (op,scope(doc),doc["planDigest"],digest(canonical(doc["members"])),
         prior and prior["operation"],digest(raw),phase))
    conn.execute("""INSERT INTO sv_transition.fleet_foundings
        (operation,scope,kind,origin_operation,approval_mode,approval_mode_version,approval,signatures,ca_digest,control_certificate,
         control_spki,signer_spki,backup_digest,restore_receipt_digest)
        VALUES(%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)""",
        (op,scope(doc),kind,origin,doc["approvalMode"],doc["approvalModeVersion"],raw,Jsonb(parse(signatures)),doc["caDigest"],
         doc["controlCertificate"],doc["controlSpki"],doc["signerSpki"],doc["backupDigest"],doc["restoreReceiptDigest"]))
    if kind != "cancel":
        for slot, row in sorted(doc["members"].items()):
            conn.execute("""INSERT INTO sv_transition.founding_members
                (operation,scope,slot,node_id,endpoint,csr_digest,spki_digest,leaf_digest,executable_digest,fixed_layout)
                VALUES(%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)""",
                (op,scope(doc),slot,row["id"],row["endpoint"],row["csr"],row["spki"],
                 row["leaf"],row["executable"],Jsonb(row["layout"])))


def begin(conn, doc, raw, signatures, rows):
    from inv.node_channels import revoke_channel
    from inv.tooling import NodePrincipal

    tenant, epoch = doc["tenant"], doc["epoch"]
    require(conn.execute("""
        SELECT FROM sv_transition.operations WHERE split_part(scope,'/',1)=%s
        UNION ALL SELECT FROM sv_transition.first_records WHERE scope=%s
        UNION ALL SELECT FROM sv_transition.membership_additions WHERE tenant=%s
        UNION ALL SELECT FROM sv_transition.membership_withdrawals WHERE tenant=%s
        UNION ALL SELECT FROM sv_transition.preserved_registrations WHERE tenant=%s
        UNION ALL SELECT FROM sv_transition.renewal_layouts WHERE scope=%s LIMIT 1
    """,(tenant,scope(doc),tenant,tenant,tenant,scope(doc))).fetchone() is None, "existing fleet history")
    require(pins(rows) == doc["legacy"] and rows == snapshot(conn,tenant), "legacy census changed")
    append_operation(conn, doc, raw, signatures, "prepared", doc["operation"])
    for (identity, node, channel, audit), signed in zip(rows, doc["legacy"]):
        original = json.loads(node)
        prior = json.loads(channel) if channel else None
        require(original["status"] == "offline" and original["recovery_epoch"] == epoch
                and (not prior or prior["recovery_epoch"] == epoch), "unexpected legacy registration")
        closed = None
        if prior and prior["enabled"]:
            closed = revoke_channel(conn, NodePrincipal(tenant,identity),expected_version=prior["version"])
        conn.execute("""INSERT INTO sv_transition.legacy_registrations
            (tenant,node_id,epoch,operation,node_row,channel_row,channel_audit_digest,channel_closed_version,
             provenance_digest,original_ledger,search_digest)
            VALUES(%s,%s,%s,%s,%s::jsonb,%s::jsonb,%s,%s,%s,'not-found',%s)""",
            (tenant,identity,epoch,doc["operation"],node,channel,signed["audit"],closed,
             doc["provenanceDigest"],doc["searchDigest"]))
    require(verified_legacy_ids(conn,tenant,epoch) == {r[0] for r in rows}, "retirement incomplete")


def successor(conn, doc, raw, signatures, rows, state_dir, trust):
    tip, = current(conn,doc)
    op, checksum, phase, origin, prior_kind, previous = tip
    old = parse(bytes(previous))
    require(digest(bytes(previous)) == checksum and doc["predecessor"] == dict(
        operation=op,digest=checksum,phase=phase,checkpoint=digest(canonical(pins(rows)))),
        "signed checkpoint differs")
    require(phase in ("prepared","switched") or (phase == "superseded" and prior_kind == "cancel"),
            "previous operation is terminal")
    kind = ACTIONS[doc["purpose"]]
    fixed = ("tenant","epoch","legacy","caDigest","controlSpki","signerSpki","serverIP","searchDigest","provenanceDigest")
    require(all(old[k] == doc[k] for k in fixed), "founding continuity differs")
    for slot, member in doc["members"].items():
        prior = old["members"][slot]
        require(all(member[k] == prior[k] for k in ("id","spki","endpoint","layout")),
                "member identity or installation changed")
    new_ids = {m["id"] for m in doc["members"].values()}
    retired = verified_legacy_ids(conn,doc["tenant"],doc["epoch"])
    require({r[0] for r in rows} == (retired | new_ids if phase == "switched" else retired),
            "unexpected registered population")
    if kind == "cancel":
        changes = {"purpose","operation","expires","predecessor","requester","kill","approvalMode","approvalModeVersion"}
        require(phase == "prepared" and all(doc[k] == old[k] for k in old.keys()-changes),
                "cannot cancel enrolled or changed founding")
    elif phase == "switched":
        require(doc["controlCertificate"] != old["controlCertificate"] and
                all(m["leaf"] != old["members"][s]["leaf"] for s,m in doc["members"].items()),
                "expired cohort requires fresh certificates")
        from node_founding_enroll import recover_committed
        versions = dict(conn.execute("""SELECT node_id,version FROM inv.node_channels
            WHERE tenant_id=%s AND recovery_epoch=%s AND enabled AND node_id=ANY(%s)""",
            (doc["tenant"],doc["epoch"],sorted(new_ids))).fetchall())
        require(set(versions) == new_ids and len(set(versions.values())) == 1, "channel cohort differs")
        check_policies(doc, trust, versions)
        recover_committed(conn,state_dir,old,bytes(previous),trust)
    conn.execute("UPDATE sv_transition.operations SET phase='superseded' WHERE operation=%s", (op,))
    target = "superseded" if kind == "cancel" else ("switched" if phase == "switched" else "prepared")
    append_operation(conn, doc, raw, signatures, target, origin)
    if target == "switched":
        from node_founding_enroll import renew_enrolled
        return renew_enrolled(conn,state_dir,doc,raw,trust)


def verify_history(conn, prior, trust):
    op, checksum, _, _, kind, previous = prior
    raw = bytes(previous)
    doc = parse(raw)
    row, = conn.execute("""SELECT scope,signatures,approval_mode,approval_mode_version
        FROM sv_transition.fleet_foundings WHERE operation=%s""",(op,)).fetchall()
    verify_recorded_operation(conn,dict(scope=row[0],signatures=row[1],approval_mode=row[2],
        approval_mode_version=row[3],kind=kind,operation=op,digest=checksum,approval=raw,trust=trust),doc["kill"])


def lock_identity(conn, doc, raw, action, rows):
    # Every retry and successor uses the same filesystem lock identity. It is
    # derived from the committed founding, never from a caller-supplied path.
    if action == "begin":
        require(not current(conn, doc), "existing fleet history")
        return doc["operation"]+"/"+digest(raw)
    tip, = current(conn, doc)
    operation, checksum, phase, origin, _, previous = tip
    require(digest(bytes(previous)) == checksum, "stored approval differs")
    if action in ("cancel", "succeed"):
        require(doc["predecessor"] == dict(operation=operation,digest=checksum,phase=phase,
                                          checkpoint=digest(canonical(pins(rows)))), "signed checkpoint differs")
    else:
        require(doc["operation"] == operation and bytes(previous) == raw, "operation inactive")
    first, = conn.execute("""SELECT f.approval,o.digest FROM sv_transition.fleet_foundings f
        JOIN sv_transition.operations o USING(operation,scope)
        WHERE f.operation=%s AND f.scope=%s AND f.origin_operation=f.operation AND f.kind='begin'""",
        (origin,scope(doc))).fetchall()
    require(digest(bytes(first[0])) == first[1] and parse(bytes(first[0]))["operation"] == origin,
            "origin approval differs")
    return origin+"/"+first[1]


def execute_locked(conn, action, state_dir, raw, signatures, trust, *, locks):
    doc = read_approval(raw, signatures, trust)
    fresh = action in ACTIONS.values()
    conn.execute("SELECT set_config('inv.tenant_id',%s,true)",(doc["tenant"],))
    if fresh:
        lock_mode(conn, doc["tenant"])
    lock_scope(conn, doc)
    current_kill = check_environment(conn, doc, trust, fresh=fresh)
    rows = snapshot(conn, doc["tenant"])
    check_pending_work(conn, doc["tenant"], [r[0] for r in rows])
    require(read_approval(raw,signatures,trust,conn=conn) == doc, "approval changed")
    from node_transition import transition_lock
    identity = lock_identity(conn,doc,raw,action,rows)
    locks.enter_context(transition_lock(state_dir/"leaf-rotation.lock",operation_id=identity))
    if action != "begin":
        prior, = current(conn,doc)
        verify_history(conn,prior,trust)
    finish = None
    if fresh:
        require(ACTIONS[doc["purpose"]] == action, "wrong operation purpose")
        authorize_operation(conn,doc,raw,signatures,trust,"founding-"+action,current_kill)
        if action == "begin":
            begin(conn, doc, raw, signatures, rows)
        else:
            finish = successor(conn,doc,raw,signatures,rows,state_dir,trust)
    else:
        import node_founding_enroll as enrollment
        tip, = current(conn,doc)
        require(tip[0] == doc["operation"] and tip[1] == digest(raw) and bytes(tip[5]) == raw
                and tip[2] in ("prepared","switched") and tip[4] != "cancel", "operation inactive")
        require(action in ("resume","enroll","challenge","close")
                and (action == "resume" or tip[2] == ("prepared" if action == "enroll" else "switched")),
                "wrong founding phase")
        old = verified_legacy_ids(conn, doc["tenant"], doc["epoch"])
        expected = set() if tip[2] == "prepared" else {row["id"] for row in doc["members"].values()}
        require({r[0] for r in rows} == old | expected, "unexpected registered population")
        finish = getattr(enrollment,action)(conn,state_dir,doc,raw,trust)
    check_environment(conn, doc, trust, fresh=fresh)
    require(read_approval(raw,signatures,trust,conn=conn) == doc, "expired or changed approval")
    return finish


def inspect_scope(conn, doc):
    conn.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
    conn.execute("SELECT set_config('inv.tenant_id',%s,true)", (doc["tenant"],))
    rows = snapshot(conn,doc["tenant"])
    evidence = pins(rows)
    tips = current(conn,doc)
    require(len(tips) <= 1, "ambiguous operations")
    prior = None
    if tips:
        op, checksum, phase, _, _, _ = tips[0]
        prior = dict(operation=op,digest=checksum,phase=phase,checkpoint=digest(canonical(evidence)))
        verified_legacy_ids(conn,doc["tenant"],doc["epoch"])
    return dict(legacy=evidence if not tips else None,predecessor=prior,count=len(rows))


def reclaim_lock(conn, state_dir, raw, proof, trust):
    """No business writes. Only the pre-commit and terminal crash gaps qualify."""
    from node_transition import transition_lock
    from node_founding_approval import PURPOSE, verify_authority
    doc = parse(raw)
    require(doc["purpose"] == PURPOSE and doc["predecessor"] is None, "origin required")
    if doc["approvalMode"] == "independent-two":
        verify_authority(doc,raw,proof,trust)
    else:
        require(doc["approvalMode"] == "single-operator" and proof == b"{}", "unexpected evidence")
    lock_scope(conn,doc)
    marker = state_dir/"leaf-rotation.lock"
    require(marker.is_file() and not marker.is_symlink(), "no abandoned founding lock")
    tips = current(conn,doc)
    if not tips:
        require(conn.execute("""SELECT 1 FROM sv_transition.operations WHERE operation=%s
            OR split_part(scope,'/',1)=%s""",(doc["operation"],doc["tenant"])).fetchone() is None,
            "existing operation")
        require(pins(snapshot(conn,doc["tenant"])) == doc["legacy"], "pre-commit census differs")
        check_evidence(doc,trust)
    else:
        tip, = tips
        verify_history(conn,tip,trust)
        require(tip[2] == "complete" and tip[3] == doc["operation"] and digest(bytes(tip[5])) == tip[1],
                "unfinished or different founding")
        origin, = conn.execute("""SELECT approval,signatures FROM sv_transition.fleet_foundings
            WHERE scope=%s AND operation=%s AND kind='begin'""",(scope(doc),doc["operation"])).fetchall()
        require(bytes(origin[0]) == raw and canonical(origin[1]) == proof, "origin record differs")
        verified_legacy_ids(conn,doc["tenant"],doc["epoch"])
        archive, checksum = conn.execute("""SELECT archive,digest FROM sv_transition.transition_closures
            WHERE operation=%s""",(tip[0],)).fetchone()
        require(archive and digest(bytes(archive)) == checksum, "closure differs")
        done = conn.execute("""SELECT node_id,certificate_sha256,evidence_digest FROM sv_transition.closed_node_steps
            WHERE operation=%s""",(tip[0],)).fetchall()
        require(len(done) == 5 and set(done) == {(m["id"],m["leaf"],checksum)
                for m in parse(bytes(tip[5]))["members"].values()}, "closure cohort differs")
    with transition_lock(marker,operation_id=doc["operation"]+"/"+digest(raw)):
        pass


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("action",choices=("inspect","status","release-lock","begin","succeed","cancel","enroll","resume","challenge","close"))
    for name in ("approval","dsn-file","state"):
        parser.add_argument("--"+name, type=Path, required=True)
    parser.add_argument("--signatures", type=Path)
    args = parser.parse_args()
    raw = secure(args.approval).read_bytes()
    doc = parse(raw)
    directory = secure(args.state)
    require(secure(args.dsn_file).samefile(secure(directory/"admin.dsn")), "unexpected DSN location")
    dsn = args.dsn_file.read_text("utf-8").strip()
    require(dsn and args.dsn_file.stat().st_mode & 0o077 == 0, "private DSN required")
    if args.action in ("inspect","status"):
        if args.action == "inspect" and ACTIONS[doc["purpose"]] != "cancel":
            check_evidence(doc, TRUST)
        with psycopg.connect(dsn) as conn:
            result = inspect_scope(conn,doc)
        if args.action == "status":
            result.pop("legacy")
        print(json.dumps(result,sort_keys=True))
        return
    proof = secure(args.signatures).read_bytes() if args.signatures else b"{}"
    if args.action == "release-lock":
        with psycopg.connect(dsn) as conn:
            reclaim_lock(conn,directory,raw,proof,TRUST)
        print("Abandoned founding lock removed")
        return
    read_approval(raw,proof,TRUST)
    with ExitStack() as locks:
        with psycopg.connect(dsn) as conn:
            finish = execute_locked(conn,args.action,directory,raw,proof,TRUST,locks=locks)
        if finish is not None:
            finish()
    print(json.dumps(dict(operation=doc["operation"],action=args.action,digest=digest(raw))))


if __name__ == "__main__":
    try:
        main()
    except Exception:
        print("Founding stopped. Check status before resuming.",file=sys.stderr)
        raise SystemExit(1)
