"""Retain the switched journal, all three node proofs and their common CP signature."""
from datetime import datetime, timezone
import secrets
import json
from pathlib import Path

from node_transition_approval import digest, read_approval, require

DOMAIN = b"saintvision/closed-node-ca-transition/v1\0"


def check_operation(conn, approval, raw, state):
    scope = approval["tenant"] + "/" + approval["epoch"]
    require((state["tenantId"], state["epoch"]) == (approval["tenant"], approval["epoch"]),
            "closure scope differs")
    require(conn.execute("SELECT pg_try_advisory_xact_lock(hashtextextended(%s,0))",
                         (scope,)).fetchone()[0], "another transition writer is active")
    row = conn.execute("SELECT scope,phase,digest,batch FROM sv_transition.operations "
                       "WHERE operation=%s FOR UPDATE", (approval["operation"],)).fetchone()
    require(row == (scope, "switched", digest(raw), approval["batch"]),
            "a matching switched operation is required")
    conn.execute("SELECT set_config('inv.tenant_id',%s,true)", (approval["tenant"],))


def challenge(conn, raw, signature, trust, state):
    approval = read_approval(raw, signature, trust=trust)
    check_operation(conn, approval, raw, state)
    row = conn.execute(
        "INSERT INTO sv_transition.transition_closures(operation,nonce) VALUES (%s,%s) "
        "ON CONFLICT (operation) DO NOTHING RETURNING nonce",
        (approval["operation"], secrets.token_hex(32))).fetchone()
    if row:
        return row[0]
    existing = conn.execute("SELECT nonce,archive FROM sv_transition.transition_closures "
                            "WHERE operation=%s", (approval["operation"],)).fetchone()
    require(existing and existing[1] is None, "closure challenge already consumed")
    return existing[0]


def close(pilot, conn, path, raw, signature, trust, observations):
    approval = read_approval(raw, signature, trust=trust)
    state = pilot.load(path)
    check_operation(conn, approval, raw, state)
    receipt = conn.execute("SELECT nonce,archive FROM sv_transition.transition_closures "
                           "WHERE operation=%s FOR UPDATE", (approval["operation"],)).fetchone()
    require(receipt and receipt[1] is None, "an unused closure challenge is required")
    journal = pilot._load_batch_journal(path)
    require(journal and journal["phase"] == "switched", "expected the switched transition journal")
    bundle = Path(journal["bundlePath"])
    batch_raw, batch, bundles = pilot._batch_material(bundle)
    pilot._assert_batch_journal(journal, manifest_raw=batch_raw, manifest=batch, bundle=bundle)
    require(digest(batch_raw) == approval["batch"] and batch["caBundleSHA256"] == approval["newChain"],
            "switched bundle differs from approval")
    roles = {row["id"]: role for role, row in approval["nodes"].items()}
    require(set(observations) == set(bundles) == set(roles) == set(journal["stagedNodeIds"]),
            "all three switched node proofs are required")
    signer = pilot._current_finalized_batch(path, state, batch, bundles, conn)
    now = datetime.now(timezone.utc)
    for identity, observation in observations.items():
        node = pilot.node_by_id(state, identity)
        current = pilot._channel_row(conn, state, node, lock=True)
        pilot._plain_cp_floor(path, state, node, current, observation, receipt[0], now)
        role = roles[identity]
        approved = approval["nodes"][role]
        require((current[0], current[1], observation["certificateDER_SHA256"],
                 observation["peerPolicyVersion"], observation["peerPolicySHA256"],
                 observation["servingExecutableSHA256"]) ==
                (approved["nextVersion"], approved["after"], approved["after"],
                 approved["nextPolicy"], approved["policy"], approval["executables"][role]),
                "device closure proof differs from approved postimage")
    original = pilot.worker_rotation._regular(pilot._batch_journal_path(path))
    body = {"kind": DOMAIN[:-1].decode(), "operation": approval["operation"],
            "approval": digest(raw), "journalRaw": original.decode("utf-8"),
            "batchManifest": batch_raw.decode("utf-8"), "observations": observations}
    signed = pilot._canonical_json(body)
    archive = pilot._canonical_json({**body, "controlSignature": signer.sign(DOMAIN + signed).hex()})
    read_approval(raw, signature, trust=trust)
    conn.execute("UPDATE sv_transition.transition_closures SET archive=%s, digest=%s "
                 "WHERE operation=%s", (archive, digest(archive), approval["operation"]))
    for identity, role in roles.items():
        entry = approval["nodes"][role]
        conn.execute("INSERT INTO sv_transition.closed_node_steps VALUES(%s,%s,%s,%s,%s)",
                     (approval["operation"],identity,entry["after"],entry["nextVersion"],digest(archive)))
    return digest(archive)


def require_settled_recoveries(conn, state, survivors):
    """Hold the admission fence until the archive and terminal journal are safe."""
    tenant, epoch = state["tenantId"], state["epoch"]
    if conn.execute("SELECT to_regclass('sv_transition.overlap_attempts')").fetchone()[0] is None:
        return  # No recovery ledger on the unmanaged pilot.
    require(conn.execute("""SELECT current_setting('transaction_isolation')='read committed'
        AND pg_try_advisory_xact_lock(hashtextextended(%s,0))""",
        (str(tenant)+"/"+str(epoch),)).fetchone() == (True,), "membership writer busy")
    pending = conn.execute("""SELECT 1 FROM sv_transition.overlap_attempts a
        WHERE a.tenant=%s AND a.epoch=%s AND a.node_id=ANY(%s::text[])
          AND a.archive_sha IS NULL AND a.superseded_by IS NULL
          AND NOT EXISTS (SELECT FROM sv_transition.overlap_withdrawal_closures x
                          WHERE x.attempt_id=a.attempt_id)
        LIMIT 1""",(tenant,epoch,sorted(survivors))).fetchone()
    require(pending is None, "settle surviving recovery attempts before retirement")


def verify_device_finalization(conn,state,value,manifest,files):
    import worker_leaf_rotation
    if conn.execute("SELECT to_regclass('sv_transition.operations')").fetchone()[0] is None:
        return worker_leaf_rotation.verify_finalized_attestation(value,manifest,files)
    scope=state["tenantId"]+"/"+state["epoch"]
    if conn.execute("SELECT FROM sv_transition.operations WHERE scope=%s",(scope,)).fetchone() is None:
        return worker_leaf_rotation.verify_finalized_attestation(value,manifest,files)
    proposal = json.loads(manifest)
    node = proposal["nodeId"]
    require((proposal["tenantId"], proposal["recoveryEpoch"], value.get("nodeId")) ==
            (state["tenantId"], state["epoch"], node), "retirement evidence scope differs")
    # Unique per scope and node, immutable_renewal_layouts prevents any later
    # edit or removal. FOR SHARE would require UPDATE on this insert-only ledger.
    row = conn.execute("SELECT fixed FROM sv_transition.renewal_layouts WHERE scope=%s AND node_id=%s",
                       (scope,node)).fetchone()
    require(row is not None and type(row[0]) is bool, "signed layout selection missing for managed device")
    version = "4" if row[0] else "3"
    require(value.get("schemaVersion") == "saintvision-node-finalized-attestation:" + version,
            "attestation format differs from registered device layout")
    if row[0]:
        import fixed_worker_leaf_rotation
        return fixed_worker_leaf_rotation.verify_finalized_attestation(value,manifest,files)
    return worker_leaf_rotation.verify_finalized_attestation(value,manifest,files)


def verify_retirement_channels(removed, approval, audit, channels, versions, bundles):
    before, cert = approval["channelVersion"], approval["certificate"]
    require(before == versions[removed]+1 and cert == bundles[removed][1]["nextNodeCertificateSHA256"]
            and audit == (before,before+1,cert), "withdrawal channel audit differs")
    require(len(channels)==len(versions) and {r[0] for r in channels}==set(versions), "missing channel")
    for device,status,enabled,version,pin in channels:
        if device == removed:
            require((status,enabled,version,pin)==("quarantined",False,before+1,cert),
                    "withdrawn device isolation or revoked credential differs")
        else:
            require(status!="quarantined" and enabled and version==versions[device]
                    and pin==bundles[device][1]["nextNodeCertificateSHA256"], "surviving channel differs")


def verify_interrupted_retirement(conn, state, batch_raw, bundles, commits, finalizations):
    """Verify the complete five-device disposition under the membership writer lock."""
    from node_departure_receipt import INTERRUPTED_PURPOSE
    from node_overlap_recovery import committed_fleet, remaining_fleet
    from node_transition_approval import unique

    tenant, epoch = state["tenantId"], state["epoch"]
    require(len(bundles) == 5 and len(finalizations) == 4, "exactly one interrupted device required")
    control = next(iter(bundles.values()))[2]["control-cert.pem"]
    origin, versions = committed_fleet(batch_raw, bundles, commits, control)
    remaining, receipt_sha = remaining_fleet(conn, tenant, epoch, origin, versions)
    require(receipt_sha is not None and set(remaining) == set(finalizations) and len(remaining) == 4,
            "four signed finalizations must cover every surviving device")
    removed, = set(bundles) - set(remaining)
    row = conn.execute("""
        SELECT w.approval, w.receipt, c.attempt_id::text, c.grant_sha, a.grant_bytes,
               c.channel_before,c.channel_after,c.channel_certificate
        FROM sv_transition.membership_withdrawals w
        JOIN sv_transition.overlap_withdrawal_closures c ON c.withdrawal_id=w.authorization_id
        JOIN sv_transition.overlap_attempts a ON a.attempt_id=c.attempt_id
        WHERE w.tenant=%s AND w.epoch=%s AND w.original_commit=%s AND w.removed_node=%s
          AND a.tenant=w.tenant AND a.epoch=w.epoch AND a.node_id=w.removed_node
          AND a.original_commit=w.original_commit AND a.grant_sha=c.grant_sha
          AND a.superseded_by IS NULL AND a.archive_sha IS NULL
        """, (tenant, epoch, origin, removed)).fetchone()
    require(row is not None, "interrupted-attempt withdrawal closure required")
    approval = json.loads(bytes(row[0]), object_pairs_hook=unique)
    receipt, attempt, grant = row[1:4]
    stop = approval.get("overlapTermination")
    require(approval["purpose"] == INTERRUPTED_PURPOSE and receipt["receiptSha256"] == receipt_sha
            and receipt["approvalSha256"] == digest(bytes(row[0])) and stop
            and (stop["attemptId"], stop["grantSha256"]) == (attempt, grant)
            and digest(bytes(row[4])) == grant, "interrupted withdrawal evidence differs")
    channels = conn.execute("""
        SELECT n.node_id, n.status, c.enabled, c.version, c.certificate_sha256
        FROM inv.nodes n JOIN inv.node_channels c USING (tenant_id, node_id)
        WHERE n.tenant_id=%s AND n.node_id=ANY(%s) AND n.recovery_epoch=%s AND c.recovery_epoch=n.recovery_epoch
        ORDER BY n.node_id FOR SHARE OF n,c
        """, (tenant, sorted(versions), epoch)).fetchall()
    verify_retirement_channels(removed, approval, row[5:], channels, versions, bundles)
    for node, archive in finalizations.items():
        verify_device_finalization(conn, state, json.loads(archive, object_pairs_hook=unique),
                                   bundles[node][0], bundles[node][2])
    return dict(originalCommitSha256=origin, removedNodeId=removed, withdrawalReceiptSha256=receipt_sha,
                withdrawalApprovalSha256=receipt["approvalSha256"], termination=stop,
                finalized={n:digest(finalizations[n].encode("utf-8")) for n in sorted(remaining)})



def _renewal_operation(conn, scope, node, operation, previous, *, allow_initial_switch=False):
    """Follow only the signed plan that owned this device's last close.

    The caller holds the membership lock. Initial three/four-device batches
    still close under switched trust, before late enrollment. A succession,
    however, must reach its unique completed owner before we write a new row.
    """
    root = conn.execute("""
        SELECT o.batch,o.plan_digest,o.phase,o.predecessor
        FROM sv_transition.operations o JOIN sv_transition.closed_node_steps s USING(operation)
        WHERE o.scope=%s AND o.operation=%s AND s.node_id=%s AND s.channel_version=%s
        FOR SHARE OF o
    """, (scope, operation, node, previous)).fetchone()
    require(root is not None, "missing previous device closure")
    batch, plan, phase, parent = root
    seen = set()
    while True:
        require(operation not in seen, "cyclic renewal succession")
        seen.add(operation)
        successors = conn.execute("""
            SELECT operation,scope,batch,plan_digest,phase FROM sv_transition.operations
            WHERE predecessor=%s FOR SHARE
        """, (operation,)).fetchall()
        if phase != "superseded":
            initial = allow_initial_switch and parent is None and len(seen) == 1 and phase == "switched"
            require(not successors and (phase == "complete" or initial),
                    "incomplete renewal succession")
            return operation
        require(len(successors) == 1 and successors[0][1:4] == (scope, batch, plan),
                "broken or mismatched renewal succession")
        operation, phase = successors[0][0], successors[0][4]


def record_renewed_devices(conn, state, bundles, finalizations, *, disposition=None, pilot=None, path=None):
    """Persist verified per-device close receipts before releasing the retirement lock."""
    table = conn.execute("SELECT to_regclass('sv_transition.closed_node_steps')").fetchone()[0]
    if table is None:
        return
    tenant, epoch = state["tenantId"], state["epoch"]
    scope = tenant + "/" + epoch
    rows = conn.execute("""
        SELECT DISTINCT ON (s.node_id) s.node_id, s.operation, s.channel_version
        FROM sv_transition.closed_node_steps s JOIN sv_transition.operations o USING(operation)
        WHERE o.scope=%s ORDER BY s.node_id, s.channel_version DESC
    """, (scope,)).fetchall()
    if not rows:
        return
    recorded = {r[0] for r in rows}
    if disposition is None and any(n.get("credentialRevoked") for n in state.get("nodes", [])):
        from node_renewal_survivors import history, validate_inventory, withdrawn_devices
        require(pilot and path, "verified renewal history required")
        records = history(conn, state)
        live = validate_inventory(conn, pilot, path, state, records)
        require(set(records) | set(withdrawn_devices(conn, state)) | live == recorded and set(finalizations) == live,
                "signed history or finalization inventory differs")
        rows = [r for r in rows if r[0] in live]
        bundles = {k:v for k,v in bundles.items() if k in live}
        recorded = live
    require(set(bundles) == recorded, "registered device set differs from the retired batch")
    if disposition is not None:
        removed = disposition["removedNodeId"]
        require(removed in recorded and len(recorded) == 5 and set(finalizations) == recorded - {removed}
                and disposition["finalized"] == {n:digest(s.encode("utf-8")) for n,s in finalizations.items()},
                "interrupted retirement differs from verified device dispositions")
        rows = [row for row in rows if row[0] != removed]
    else:
        require(set(finalizations) == recorded, "managed retirement requires the whole closed device set")
    for node, operation, previous in rows:
        manifest = bundles[node][1]
        version, pin = manifest["targetChannelVersion"], manifest["nextNodeCertificateSHA256"]
        require(previous in (version, version - 1), "renewal closure version differs")
        require(conn.execute("""
            SELECT FROM inv.node_channels WHERE tenant_id=%s AND recovery_epoch=%s AND node_id=%s
            AND version=%s AND certificate_sha256=%s AND enabled AND certificate_not_after>clock_timestamp()
            FOR UPDATE
        """, (tenant, epoch, node, version, pin)).fetchone() is not None, "renewal channel is no longer current")
        # Never duplicate or rewrite a historical close on replay. For a
        # new version only, bind the receipt to the current plan owner.
        owner = _renewal_operation(conn, scope, node, operation, previous,
                                   allow_initial_switch=disposition is None)
        if previous == version:
            require(owner == operation, "historical closure needs a fresh channel version")
        else:
            operation = owner
        receipt = digest(finalizations[node].encode("utf-8"))
        conn.execute("""
            INSERT INTO sv_transition.closed_node_steps(operation,node_id,certificate_sha256,channel_version,evidence_digest)
            VALUES (%s,%s,%s,%s,%s) ON CONFLICT (operation,node_id,channel_version) DO NOTHING
        """, (operation, node, pin, version, receipt))
        stored = conn.execute("""
            SELECT certificate_sha256,evidence_digest FROM sv_transition.closed_node_steps
            WHERE operation=%s AND node_id=%s AND channel_version=%s
        """, (operation,node,version)).fetchone()
        require(stored == (pin,receipt), "retirement replay differs from recorded close")


def main():
    import argparse
    import psycopg
    from node_transition_approval import TRUST, secure, unique

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=["challenge", "close"])
    for name in ("state", "approval", "signature"):
        parser.add_argument("--"+name, type=Path, required=True)
    parser.add_argument("--observations", type=Path)
    args = parser.parse_args()
    require((args.observations is not None) == (args.action == "close"),
            "only close requires a directory of returned signed observations")
    program = secure(Path(__file__).resolve().with_name("lan_pilot.py"))
    require(digest(program.read_bytes()) ==
            "048bffbe09c9c3f9f86dae93f67aa0b77f3bb7c95fe28be14952fd38ca5c6ed7",
            "installed normal renewal pilot revision differs")
    import lan_pilot as pilot

    for name in ("operator.pub", "operator.spki-sha256"):
        secure(TRUST / name)
    raw = secure(args.approval).read_bytes()
    signature = secure(args.signature).read_bytes()
    doc = read_approval(raw, signature, trust=TRUST)
    path = secure(args.state)
    with pilot.exclusive_file(path/"leaf-rotation.lock"):
        state = pilot.load(path)
        with psycopg.connect(state["adminDSN"]) as conn:
            conn.execute("SET LOCAL lock_timeout = '5s'")
            if args.action == "challenge":
                result = challenge(conn, raw, signature, TRUST, state)
            else:
                folder = secure(args.observations)
                ids = sorted(row["id"] for row in doc["nodes"].values())
                require(sorted(item.name for item in folder.iterdir()) == sorted(i+".json" for i in ids),
                        "expected exactly the switched cohort")
                observations = {}
                for identity in ids:
                    data = secure(folder/(identity+".json"))
                    with data.open("rb") as stream:
                        record = stream.read(16385)
                    require(len(record) <= 16384, "oversized public node observation")
                    observations[identity] = json.loads(record, object_pairs_hook=unique)
                result = close(pilot, conn, path, raw, signature, TRUST, observations)
    print(result)


if __name__ == "__main__":
    try:
        main()
    except Exception as error:
        raise SystemExit(f"Transition closure failed ({type(error).__name__}).") from None
