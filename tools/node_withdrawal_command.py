"""Prepare or record one permanent device withdrawal from the CP's own committed batch.

``prepare`` writes the unsigned document for the registered requester and the two
offline approvers. ``record`` verifies their signatures, the three observation records
and the CP-signed commitment of every original device, then records in one transaction.
Assignments stay closed. A repeated ``record`` with the same files returns the stored receipt.
"""
import argparse
from datetime import timedelta
import json
import os
from pathlib import Path
from uuid import UUID, uuid4

import psycopg

from node_departure_receipt import FIELDS, INTERRUPTED_PURPOSE, PURPOSE, canonical, read_chain, stamp
from node_transition_approval import digest, require, secure, unique
from node_withdrawal_membership import members, survivors

# Modules which import the control service load after lan_pilot has added its paths.

PILOT = "6f0b5cd0717b290fdc81bee4a22ac9417b47dbec9ae59f965b4a362a19c74a66"
RECORDS = {"firstProbe": "first_probe", "secondProbe": "second_probe", "onsiteEvidence": "onsite_evidence"}
VALID_FOR = timedelta(minutes=15)


def read(path, limit=32768):
    with secure(path).open("rb") as stream:
        raw = stream.read(limit+1)
    require(0 < len(raw) <= limit, "empty or oversized operator file")
    return raw


def parse(raw):
    return json.loads(raw, object_pairs_hook=unique)


def checkpoint(pilot, root, state, commits):
    """Return the committed fleet digest, versions and bundles. Nothing here comes from the document."""
    from node_overlap_recovery import committed_fleet
    journal = pilot._load_batch_journal(root)
    require(journal and journal["phase"] in ("switched", "finalized"), "a committed batch is required")
    bundle = secure(Path(journal["bundlePath"]))
    raw, batch, bundles = pilot._batch_material(bundle)
    pilot._assert_batch_journal(journal, manifest_raw=raw, manifest=batch, bundle=bundle)
    require((batch["tenantId"], batch["recoveryEpoch"]) == (state["tenantId"], state["epoch"])
            and sorted(journal["stagedNodeIds"]) == sorted(bundles), "committed batch scope differs")
    control = read(root/"control-cert.pem")
    folder = secure(commits)
    require(sorted(item.name for item in folder.iterdir()) == sorted(node+".json" for node in bundles),
            "exactly one original commitment per device required")
    receipts = {node: read(folder/(node+".json")) for node in bundles}
    origin, versions = committed_fleet(raw, bundles, receipts, control)
    # A disabled entry is a node on the CP host whose channel was already closed for good.
    require({node["nodeId"] for node in pilot.configured_nodes(state) if not node.get("disabled")} == set(versions),
            "registered roster differs from the committed batch")
    return origin, versions, bundles


def check_target(conn, pilot, state, original, node, version, certificate, versions, bundles):
    """Bind the signed slots and the revoked channel to the committed batch and reservations."""
    fleet = members(original)
    require(set(fleet.values()) == set(versions), "original roster differs from the committed batch")
    reserved = conn.execute("SELECT slot,node_id FROM sv_transition.reservations WHERE scope=%s FOR SHARE",
                            (state["tenantId"]+"/"+state["epoch"],)).fetchall()
    require(all(fleet.get(slot) == device for slot, device in reserved if device in versions),
            "original slot differs from its reservation")
    device, = [item for item in pilot.configured_nodes(state) if item["nodeId"] == node]
    require(device.get("credentialRevoked") is True, "revoke the device credential first")
    require(version == versions[node]+1 and certificate == bundles[node][1]["nextNodeCertificateSHA256"],
            "revoked channel does not follow the committed batch")


def prepare(conn, pilot, state, origin, versions, bundles, args, records):
    from node_device_withdrawal import clock_anchor, observations, snapshot
    tenant, epoch, node = state["tenantId"], state["epoch"], args.node
    require(node in versions, "device is not in the committed batch")
    original = members(parse(read(args.roster)))
    chain = read_chain(conn, tenant=tenant, epoch=epoch, original_commit_sha256=origin)
    removed = {row["removedSlot"]: row["removedNodeId"] for row in chain}
    slot, = [name for name, device in original.items() if device == node]
    left = survivors(original, {**removed, slot: node})
    row = conn.execute("""SELECT n.heartbeat_at,c.version,c.certificate_sha256
        FROM inv.nodes n JOIN inv.node_channels c USING(tenant_id,node_id)
        WHERE n.tenant_id=%s AND n.node_id=%s AND n.status='quarantined' AND NOT c.enabled
        AND n.recovery_epoch=%s AND c.recovery_epoch=n.recovery_epoch FOR UPDATE""",
        (tenant, node, epoch)).fetchone()
    require(row and row[0], "quarantined device with a revoked channel required")
    check_target(conn, pilot, state, original, node, row[1], row[2], versions, bundles)
    anchor = clock_anchor(conn)
    now = stamp(anchor["utc"])
    doc = dict(
        purpose=INTERRUPTED_PURPOSE if args.termination else PURPOSE, authorization=str(uuid4()),
        tenant=tenant, epoch=epoch, requester=str(UUID(args.requester)), clockAnchor=anchor,
        expires=(now+VALID_FOR).isoformat(), certificate=row[2], channelVersion=row[1],
        lastHeartbeat=row[0].isoformat(), isolatedAt=args.isolated_at, original=original,
        previouslyRemoved=removed, workDigest=digest(canonical(snapshot(conn, tenant, node))),
        receipt=dict(tenant=tenant, epoch=epoch, generation=len(chain)+1, originalCommitSha256=origin,
                     previousReceiptSha256=chain[-1]["receiptSha256"] if chain else None,
                     removedNodeId=node, removedSlot=slot,
                     remaining=[dict(slot=name, nodeId=device, channelVersion=versions[device])
                                for name, device in sorted(left.items())]),
        **{key: digest(raw) for key, raw in records.items()})
    if args.termination:
        doc["overlapTermination"] = parse(read(args.termination))
    require(set(doc)-{"overlapTermination"} == FIELDS and stamp(doc["lastHeartbeat"]) <= stamp(doc["isolatedAt"]),
            "withdrawal document fields differ")
    observations(doc, records, now)
    return canonical(doc)


def record(conn, pilot, state, origin, versions, bundles, raw, signatures, records):
    from node_device_withdrawal import apply
    doc = parse(raw)
    receipt = doc["receipt"]
    require(receipt["removedNodeId"] in versions
            and all(versions.get(row["nodeId"]) == row["channelVersion"] for row in receipt["remaining"]),
            "signed survivors differ from the committed batch")
    check_target(conn, pilot, state, doc["original"], receipt["removedNodeId"], doc["channelVersion"],
                 doc["certificate"], versions, bundles)
    return apply(conn, raw, signatures, tenant=state["tenantId"], epoch=state["epoch"],
                 original_commit_sha256=origin, original_members=doc["original"], records=records)


def publish(path, raw):
    """Never replace an existing document. The approvers sign these exact bytes."""
    secure(path.parent)
    with os.fdopen(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "wb") as stream:
        stream.write(raw)
        stream.flush()
        os.fsync(stream.fileno())


def run(pilot, args):
    root = secure(args.state)
    records = {key: read(getattr(args, name)) for key, name in RECORDS.items()}
    with pilot.exclusive_file(root/"leaf-rotation.lock"):
        state = pilot.load(root)
        origin, versions, bundles = checkpoint(pilot, root, state, args.commits)
        with psycopg.connect(state["adminDSN"]) as conn:
            conn.execute("SET LOCAL lock_timeout='5s'")
            conn.execute("SET LOCAL TimeZone='UTC'")  # signed timestamps carry a UTC offset
            conn.execute("SELECT set_config('inv.tenant_id',%s,true)", (state["tenantId"],))
            if args.action == "record":
                return record(conn, pilot, state, origin, versions, bundles, read(args.approval),
                              parse(read(args.signatures)), records)
            document = prepare(conn, pilot, state, origin, versions, bundles, args, records)
            conn.rollback()
    publish(args.output, document)
    return dict(document=str(args.output), sha256=digest(document), expires=json.loads(document)["expires"])


def parser():
    root = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    actions = root.add_subparsers(dest="action", required=True)
    for action, paths in (("prepare", ("roster", "output")), ("record", ("approval", "signatures"))):
        sub = actions.add_parser(action, allow_abbrev=False)
        for name in ("state", "commits", *(value.replace("_", "-") for value in RECORDS.values()), *paths):
            sub.add_argument("--"+name, type=Path, required=True)
        if action == "prepare":
            for name in ("node", "requester", "isolated-at"):
                sub.add_argument("--"+name, required=True)
            sub.add_argument("--termination", type=Path,
                             help="attempt ID, grant digest and stopped interval of an interrupted publication")
    return root


def main():
    args = parser().parse_args()
    program = secure(Path(__file__).resolve().with_name("lan_pilot.py"))
    require(digest(program.read_bytes()) == PILOT, "installed normal renewal pilot revision differs")
    import lan_pilot as pilot
    print(json.dumps(run(pilot, args), sort_keys=True))


if __name__ == "__main__":
    try:
        main()
    except Exception as error:
        raise SystemExit(f"Device withdrawal refused ({type(error).__name__}).") from None
