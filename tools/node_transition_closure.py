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
    row = conn.execute("SELECT fixed FROM sv_transition.renewal_layouts WHERE scope=%s AND node_id=%s FOR SHARE",
                       (scope,node)).fetchone()
    require(row is not None and type(row[0]) is bool, "signed layout selection missing for managed device")
    version = "4" if row[0] else "3"
    require(value.get("schemaVersion") == "saintvision-node-finalized-attestation:" + version,
            "attestation format differs from registered device layout")
    if row[0]:
        import fixed_worker_leaf_rotation
        return fixed_worker_leaf_rotation.verify_finalized_attestation(value,manifest,files)
    return worker_leaf_rotation.verify_finalized_attestation(value,manifest,files)


def record_renewed_devices(conn, state, bundles, finalizations):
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
    require(set(bundles) == set(finalizations) == {r[0] for r in rows},
            "managed retirement requires the whole closed device set")
    for node, operation, previous in rows:
        manifest = bundles[node][1]
        version, pin = manifest["targetChannelVersion"], manifest["nextNodeCertificateSHA256"]
        require(previous in (version, version - 1), "renewal closure version differs")
        require(conn.execute("""
            SELECT FROM inv.node_channels WHERE tenant_id=%s AND recovery_epoch=%s AND node_id=%s
            AND version=%s AND certificate_sha256=%s AND enabled AND certificate_not_after>clock_timestamp()
            FOR UPDATE
        """, (tenant, epoch, node, version, pin)).fetchone() is not None, "renewal channel is no longer current")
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
            "eded0f862a865cf468eba5b7cdcfa730cab51e77f7f9b43993e922ee0a790c24",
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
