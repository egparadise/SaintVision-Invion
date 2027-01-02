"""Prepare or record one permanent device withdrawal from the CP's own committed batch.

Prepare the exact bytes for independent signatures or a single-operator product decision.
Record checks the three observations and committed fleet, then records authorization and
withdrawal together. Omit --signatures only for a single-operator decision. A retry with
the original files reads its verified receipt. Preparation never consumes a decision.
Assignments stay closed until the separate restore and clear checks succeed.
"""
import argparse
from datetime import timedelta
import json
import os
from pathlib import Path
import sys
from types import SimpleNamespace
from uuid import UUID, uuid4

# The package keeps shared modules in deploy/lan. Both folders come only from this file's own
# location and go first, so neither PYTHONPATH nor the current folder can supply another copy.
_tools = Path(__file__).resolve().parent
sys.path[:0] = [str(_tools), str(_tools.parent/"deploy/lan")]

import psycopg
from cryptography import x509
from cryptography.hazmat.primitives import hashes

from node_departure_receipt import FIELDS, INTERRUPTED_PURPOSE, PURPOSE, canonical, read_withdrawals, stamp
from node_transition_approval import digest, require, secure, unique
from node_withdrawal_membership import members, survivors

# Modules which import the control service load after lan_pilot has added its paths.

PILOT = "048bffbe09c9c3f9f86dae93f67aa0b77f3bb7c95fe28be14952fd38ca5c6ed7"
RECORDS = {"firstProbe": "first_probe", "secondProbe": "second_probe", "onsiteEvidence": "onsite_evidence"}
VALID_FOR = timedelta(minutes=15)
# What the onsite person confirmed. The interval in a quarantine receipt never counts as a stop.
STOPPED = {
    "inactive-disabled": {"nodeContainer": "stopped", "restartPolicy": "disabled", "workContainers": "none-running"},
    "powered-off-physically-isolated": {"power": "disconnected", "equipment": "recovered"},
}


def read(path, limit=32768):
    with secure(path).open("rb") as stream:
        raw = stream.read(limit+1)
    require(0 < len(raw) <= limit, "empty or oversized operator file")
    return raw


def parse(raw):
    return json.loads(raw, object_pairs_hook=unique)


def check_stop(records):
    """Two approvers sign the digest of this record. A broken device which cannot start is confirmed by its power."""
    onsite = parse(records["onsiteEvidence"])
    expected = STOPPED.get(onsite.get("hostBoot"))
    require(expected is not None and onsite.get("stopConfirmation") == expected,
            "independent host supervision stop evidence required for the node, its restarts and its work")


def checkpoint(conn, pilot, root, state, commits):
    """Authenticate the current committed batch. Nothing here comes from the operator's document."""
    from node_overlap_recovery import committed_fleet
    journal = pilot._load_batch_journal(root)
    require(journal and journal["phase"] in ("switched", "finalized"), "a committed batch is required")
    bundle = secure(Path(journal["bundlePath"]))
    raw, batch, bundles = pilot._batch_material(bundle)
    pilot._assert_batch_journal(journal, manifest_raw=raw, manifest=batch, bundle=bundle)
    staged = set(journal["stagedNodeIds"])
    require((batch["tenantId"], batch["recoveryEpoch"]) == (state["tenantId"], state["epoch"])
            and len(staged) == len(journal["stagedNodeIds"]) and staged <= set(bundles), "committed batch scope differs")
    if staged != set(bundles):
        # Only a device whose closed departure happened before its own installation stays out of a committed batch.
        left = known_departures(conn, state)
        require(all(node in left and left[node]["batchSha256"] == digest(raw) and left[node]["installed"] is False
                    for node in set(bundles)-staged), "committed batch scope differs")
    control = read(root/"control-cert.pem")
    folder = secure(commits)
    require(sorted(item.name for item in folder.iterdir()) == sorted(node+".json" for node in bundles),
            "exactly one original commitment per device required")
    receipts = {node: read(folder/(node+".json")) for node in bundles}
    origin, versions = committed_fleet(raw, bundles, receipts, control)
    return SimpleNamespace(origin=origin, versions=versions, bundles=bundles, batch=batch, raw=raw,
                           commits={node: digest(receipt) for node, receipt in receipts.items()},
                           finalized=journal["phase"] == "finalized")


def known_departures(conn, state):
    from node_device_withdrawal import NOT_CLOSED
    from node_withdrawal_lineage import regular_departures
    found = regular_departures(conn, state)
    require(found is not None, "regular departure ledger is not installed")
    require(all(row["archiveSha256"] is not None for row in found.values()), NOT_CLOSED)
    return found


def check_roster(pilot, state, fleet, chain, departures):
    """Every configured device is in the batch or left through a verified signed record."""
    # A disabled entry is a node on the CP host whose channel was already closed for good.
    configured = {node["nodeId"]: node for node in pilot.configured_nodes(state) if not node.get("disabled")}
    left = {row["removedNodeId"] for row in chain} | set(departures)
    outside = set(configured)-set(fleet.versions)
    require(set(fleet.versions) <= set(configured) and outside <= left
            and all(configured[node].get("credentialRevoked") is True for node in outside),
            "registered roster differs from the committed batch")


def finalized_archive(conn, pilot, root, state, raw, batch, bundles):
    """Authenticate one finished batch and return its digest and per-device close digests."""
    from node_transition_closure import verify_device_finalization
    path = secure(pilot._batch_archive_path(root, batch))
    pilot.worker_rotation._require_settled_archive(path)
    data = pilot.worker_rotation._history_bytes(path, limit=1024*1024)
    archive = parse(data)
    require(data == pilot._canonical_json(archive) and archive["batchManifest"].encode() == raw,
            "batch archive differs from its bundle")
    signature = bytes.fromhex(archive.pop("controlSignature"))
    control = x509.load_pem_x509_certificate(next(iter(bundles.values()))[2]["control-cert.pem"])
    require(control.fingerprint(hashes.SHA256()).hex() == batch["nextControlCertificateSHA256"],
            "batch control certificate differs")
    control.public_key().verify(signature, pilot._canonical_json(archive))
    closes = archive["nodeFinalizations"]
    require(set(closes) <= set(bundles), "batch archive names another device")
    for node, value in closes.items():
        verify_device_finalization(conn, state, parse(value), bundles[node][0], bundles[node][2])
    return digest(data), {node: digest(value.encode()) for node, value in closes.items()}


def predecessor(pilot, root, batch):
    """Find the only finished batch that issued this batch's current control certificate."""
    found = []
    for path in sorted(secure(root/"leaf-rotation-finalized").glob("*.json")):
        archive = parse(read(path, 1024*1024))
        manifest = archive.get("batchManifest")
        if manifest is None or "nodeFinalizations" not in archive:
            continue  # An aborted batch or a later departure record. Neither changed a certificate.
        if parse(manifest)["nextControlCertificateSHA256"] == batch["currentControlCertificateSHA256"]:
            found.append((archive, manifest.encode()))
    require(len(found) == 1, "previous finished batch is missing or ambiguous")
    archive, manifest = found[0]
    folder = secure(Path(parse(archive["journalRaw"])["bundlePath"]))
    raw, old, bundles = pilot._batch_material(folder)
    require(raw == manifest and (old["tenantId"], old["recoveryEpoch"]) == (batch["tenantId"], batch["recoveryEpoch"]),
            "previous batch bundle differs")
    return raw, old, bundles


def continues(before, after):
    """The next batch must start from the exact certificates and versions the previous one issued."""
    return all(proposal["currentChannelVersion"] == before[node][1]["targetChannelVersion"]
               and proposal["currentNodeCertificateSHA256"] == before[node][1]["nextNodeCertificateSHA256"]
               for node, (_, proposal, _) in after.items() if node in before)


def later_batches(conn, pilot, root, state, fleet, versions):
    """Walk back from the current batch to the one which issued exactly these versions. A gap refuses."""
    batches = [(fleet.raw, fleet.batch, fleet.bundles)]
    while True:
        first = batches[0][2]
        shared = set(first) & set(versions)
        require(shared and all(first[node][1]["currentChannelVersion"] >= versions[node] for node in shared),
                "current batch does not descend from the earlier record")
        older = predecessor(pilot, root, batches[0][1])
        require(continues(older[2], first), "finished batches are not consecutive")
        if all(first[node][1]["currentChannelVersion"] == versions[node] for node in shared):
            require(set(versions) <= set(older[2]) and all(
                older[2][node][1]["targetChannelVersion"] == version for node, version in versions.items()),
                "earlier record belongs to another batch")
            finalized_archive(conn, pilot, root, state, *older)
            return batches
        batches.insert(0, older)


def build_lineage(conn, pilot, root, state, fleet, chain, departures, target):
    """Return the lineage bytes, or None when nothing has been committed since the earlier records."""
    from node_withdrawal_lineage import Builder, reference
    previous = chain[-1] if chain and chain[-1]["originalCommitSha256"] != fleet.origin else None
    left = departures.get(target)
    if left and all(fleet.versions.get(node) == version for node, version in left["remaining"].items()):
        left = None
    if previous is None and left is None:
        return None
    walked = lambda versions: later_batches(conn, pilot, root, state, fleet, versions)
    withdrawn = {row["nodeId"]: row["channelVersion"] for row in previous["remaining"]} if previous else {}
    paths = [walked(withdrawn) if previous else [], walked(left["remaining"]) if left else []]
    # Start at the older record. In one batch, the withdrawal is older when it still counted the departed device.
    after_departure = left and (previous is None or len(paths[1]) > len(paths[0])
                                or len(paths[1]) == len(paths[0]) and target not in withdrawn)
    batches = paths[1] if after_departure else paths[0]
    start = (dict(kind="departure", **reference(left)) if after_departure
             else dict(kind="withdrawal", receiptSha256=previous["receiptSha256"]))
    builder = Builder(start, chain, departures)
    for index, (raw, batch, bundles) in enumerate(batches):
        last = index == len(batches)-1
        archived, closes, staying = None, {}, set(bundles)
        if fleet.finalized or not last:
            archived, closes = finalized_archive(conn, pilot, root, state, raw, batch, bundles)
            staying = set(closes)
        builder.settle(staying)
        roster = set(builder.fleet.versions)
        require(roster <= staying, "device left without a closed departure or withdrawal")
        if staying-roster:
            builder.add(replacement_step(conn, state, root, builder.fleet.latest, bundles, staying-roster, departures))
        builder.batch(dict(kind="batch", batchSha256=digest(raw), archiveSha256=archived, devices={
            node: dict(channelVersion=item[1]["targetChannelVersion"], certificate=item[1]["nextNodeCertificateSHA256"],
                       closeSha256=closes.get(node)) for node, item in bundles.items() if node in staying},
            commits=fleet.commits if last else None), last=last)
    return builder.finish()


def replacement_step(conn, state, root, previous, bundles, added, departures):
    from node_replacement_registration import replacement_archive, verify_registered_replacement
    require(previous is not None and len(added) == 1, "device joined without a signed registration")
    node, = added
    found = replacement_archive(conn, state, root)
    require(found is not None, "device joined without a signed registration")
    left = departures.get(node)
    item = verify_registered_replacement(conn, state, predecessor_archive=found[1], first_renewal=False,
                                         departed=left and (left["revokedVersion"], left["certificate"]),
                                         certificate_pem=bundles[node][2]["previous-node-cert.pem"])
    require(item["addedNodeId"] == node and item["withdrawalReceiptSha256"] == previous["receiptSha256"]
            and bundles[node][1]["currentChannelVersion"] == 1, "replacement does not follow the withdrawal")
    return dict(kind="replacement", grantId=item["grantId"], approvalSha256=item["approvalSha256"], slot=item["slot"],
                nodeId=node, certificate=item["registeredCertificate"])


def check_target(conn, pilot, state, original, node, version, certificate, fleet, segment, departures):
    """Bind the signed slots and the revoked channel to the committed batch and reservations."""
    slots = members(original)
    withdrawn = {row["removedNodeId"] for row in segment}
    live = set(fleet.versions)-set(departures)-withdrawn
    require(set(slots.values()) == live | withdrawn | {node},
            "original roster differs from the live devices and withdrawals of the committed batch")
    reserved = conn.execute("SELECT slot,node_id FROM sv_transition.reservations WHERE scope=%s FOR SHARE",
                            (state["tenantId"]+"/"+state["epoch"],)).fetchall()
    require(all(slots.get(slot) == device for slot, device in reserved if device in slots.values()),
            "original slot differs from its reservation")
    device = [item for item in pilot.configured_nodes(state) if item["nodeId"] == node]
    require(len(device) == 1 and device[0].get("credentialRevoked") is True, "revoke the device credential first")
    left = departures.get(node)
    expected = ((left["revokedVersion"], left["certificate"]) if left else
                (fleet.versions[node]+1, fleet.bundles[node][1]["nextNodeCertificateSHA256"]))
    require((version, certificate) == expected, "revoked channel does not follow the committed batch")


def prepare(conn, pilot, root, state, fleet, args, records):
    from node_device_withdrawal import NOT_CLOSED, clock_anchor, observations, rehearse, snapshot
    from node_withdrawal_lineage import reference
    tenant, epoch, node = state["tenantId"], state["epoch"], args.node
    from node_departure_receipt import draft_mode
    mode_fields = draft_mode(conn, tenant)
    original = members(parse(read(args.roster)))
    chain = read_withdrawals(conn, tenant=tenant, epoch=epoch)
    departures = known_departures(conn, state)
    require(node in fleet.versions or node in departures, "device is not in the committed batch")
    row = conn.execute("""SELECT n.heartbeat_at,c.version,c.certificate_sha256
        FROM inv.nodes n JOIN inv.node_channels c USING(tenant_id,node_id)
        WHERE n.tenant_id=%s AND n.node_id=%s AND n.status='quarantined' AND NOT c.enabled
        AND n.recovery_epoch=%s AND c.recovery_epoch=n.recovery_epoch FOR UPDATE""",
        (tenant, node, epoch)).fetchone()
    require(row and row[0], "quarantined device with a revoked channel required")
    require(args.termination or node in departures, NOT_CLOSED)
    check_stop(records)
    check_roster(pilot, state, fleet, chain, departures)
    segment = [item for item in chain if item["originalCommitSha256"] == fleet.origin]
    check_target(conn, pilot, state, original, node, row[1], row[2], fleet, segment, departures)
    lineage = build_lineage(conn, pilot, root, state, fleet, chain, departures, node)
    if lineage is not None:
        records["lineage"] = lineage
    removed = {item["removedSlot"]: item["removedNodeId"] for item in segment}
    slot, = [name for name, device in original.items() if device == node]
    left = survivors(original, {**removed, slot: node})
    anchor = clock_anchor(conn)
    now = stamp(anchor["utc"])
    # The second observation may be at most this old when the signed document is recorded.
    observed = stamp(parse(records["secondProbe"])["utc"])
    doc = dict(
        purpose=INTERRUPTED_PURPOSE if args.termination else PURPOSE, authorization=str(uuid4()),
        tenant=tenant, epoch=epoch, requester=str(UUID(args.requester)), clockAnchor=anchor,
        expires=(min(now, observed)+VALID_FOR).isoformat(), certificate=row[2], channelVersion=row[1],
        lastHeartbeat=row[0].isoformat(), isolatedAt=args.isolated_at, original=original,
        previouslyRemoved=removed, workDigest=digest(canonical(snapshot(conn, tenant, node))),
        receipt=dict(tenant=tenant, epoch=epoch, generation=len(chain)+1, originalCommitSha256=fleet.origin,
                     previousReceiptSha256=chain[-1]["receiptSha256"] if chain else None,
                     removedNodeId=node, removedSlot=slot,
                     remaining=[dict(slot=name, nodeId=device, channelVersion=fleet.versions[device])
                                for name, device in sorted(left.items())]),
        **{key: digest(raw) for key, raw in records.items()})
    if args.termination:
        doc["overlapTermination"] = parse(read(args.termination))
    elif node in departures:
        doc["departure"] = reference(departures[node])
    require(set(doc)-{"overlapTermination", "lineage", "departure"} == FIELDS
            and stamp(doc["lastHeartbeat"]) <= stamp(doc["isolatedAt"]), "withdrawal document fields differ")
    doc.update(mode_fields)
    observations(doc, records, now)
    raw = canonical(doc)
    rehearse(conn, raw, tenant=tenant, epoch=epoch, original_commit_sha256=fleet.origin,
             original_members=original, records=records)
    return raw


def stored_receipt(conn, state, raw, signatures, records):
    """Find the exact approval again. Its signatures, records and lineage are verified as stored."""
    tenant, epoch = state["tenantId"], state["epoch"]
    for row in read_withdrawals(conn, tenant=tenant, epoch=epoch):
        if row["approvalSha256"] == digest(raw):
            signed, evidence = conn.execute("""SELECT signatures,evidence_records
                FROM sv_transition.membership_withdrawals WHERE tenant=%s AND epoch=%s AND generation=%s""",
                (tenant, epoch, row["generation"])).fetchone()
            evidence.pop("lineage", None)  # verified above, and never supplied by the operator
            require(signed == signatures and evidence == {key: value.hex() for key, value in records.items()},
                    "retry requires the original signed approval")
            return row
    return None


def record(conn, pilot, root, state, fleet, raw, signatures, records):
    from node_device_withdrawal import NOT_CLOSED, apply
    tenant, epoch, doc = state["tenantId"], state["epoch"], parse(raw)
    receipt = doc["receipt"]
    node = receipt["removedNodeId"]
    chain = read_withdrawals(conn, tenant=tenant, epoch=epoch)
    departures = known_departures(conn, state)
    require(doc["purpose"] == INTERRUPTED_PURPOSE or node in departures, NOT_CLOSED)
    check_stop(records)
    check_roster(pilot, state, fleet, chain, departures)
    require((node in fleet.versions or node in departures)
            and all(fleet.versions.get(row["nodeId"]) == row["channelVersion"] for row in receipt["remaining"]),
            "signed survivors differ from the committed batch")
    segment = [item for item in chain if item["originalCommitSha256"] == fleet.origin]
    check_target(conn, pilot, state, doc["original"], node, doc["channelVersion"], doc["certificate"], fleet,
                 segment, departures)
    # Rebuild it from the finished batches. The signed digest must match this result.
    lineage = build_lineage(conn, pilot, root, state, fleet, chain, departures, node)
    if lineage is not None:
        records["lineage"] = lineage
    return apply(conn, raw, signatures, tenant=tenant, epoch=epoch, original_commit_sha256=fleet.origin,
                 original_members=doc["original"], records=records)


def record_restore(conn, state, fleet, args):
    """Record one verified restore of the backup taken after the latest withdrawal. Assignments stay closed."""
    from node_withdrawal_release import record_verified_restore
    tenant, epoch = state["tenantId"], state["epoch"]
    release = record_verified_restore(
        conn, tenant=tenant, epoch=epoch, original_commit_sha256=fleet.origin, directory=args.backups,
        recovery_identity=args.recovery_identity, backup_raw=read(args.backup),
        backup_signature=read(args.backup_signature, 64), restore_raw=read(args.restore),
        restore_signature=read(args.restore_signature, 64),
        tool_result=(read(args.manifest, 16*1024*1024), read(args.restore_result)))
    receipt, gate, expires = conn.execute("""SELECT w.receipt->>'receiptSha256',r.gate_version,r.expires_at
        FROM sv_transition.withdrawal_releases r JOIN sv_transition.membership_withdrawals w USING(authorization_id)
        WHERE r.digest=%s""", (release,)).fetchone()
    return dict(release=release, receiptSha256=receipt, gateVersion=gate, expires=expires.isoformat())


def publish(path, raw):
    """Never replace an existing document. The approvers sign these exact bytes."""
    secure(path.parent)
    with os.fdopen(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "wb") as stream:
        stream.write(raw)
        stream.flush()
        os.fsync(stream.fileno())


LEGACY_REFUSAL = ("Interrupted withdrawal cannot be started in this release. Keep assignments closed, "
                  "revoke the lost node and use authorize-renewal-departure with two approvals. "
                  "Close the departure before ordinary withdrawal.")


def run(pilot, args):
    if args.action == "prepare":
        require(args.termination is None, LEGACY_REFUSAL)
    root = secure(args.state)
    records = {} if args.action == "record-restore" else {
        key: read(getattr(args, name)) for key, name in RECORDS.items()}
    with pilot.exclusive_file(root/"leaf-rotation.lock"):
        state = pilot.load(root)
        with psycopg.connect(state["adminDSN"]) as conn:
            conn.execute("SET LOCAL lock_timeout='5s'")
            conn.execute("SET LOCAL TimeZone='UTC'")  # signed timestamps carry a UTC offset
            conn.execute("SELECT set_config('inv.tenant_id',%s,true)", (state["tenantId"],))
            if args.action == "record":
                from node_departure_receipt import single_document
                raw = read(args.approval)
                require(single_document(raw) == (args.signatures is None),
                        "detached signatures required only for independent approval")
                signatures = {} if args.signatures is None else parse(read(args.signatures))
                # A lost response is answered from the ledger, even after the batch files moved on.
                stored = stored_receipt(conn, state, raw, signatures, records)
                if stored is not None:
                    return stored
                require(parse(raw).get("purpose") != INTERRUPTED_PURPOSE, LEGACY_REFUSAL)
            fleet = checkpoint(conn, pilot, root, state, args.commits)
            if args.action == "record-restore":
                return record_restore(conn, state, fleet, args)
            if args.action == "record":
                return record(conn, pilot, root, state, fleet, raw, signatures, records)
            document = prepare(conn, pilot, root, state, fleet, args, records)
            conn.rollback()
    publish(args.output, document)
    return dict(document=str(args.output), sha256=digest(document), expires=json.loads(document)["expires"])


def parser():
    root = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    actions = root.add_subparsers(dest="action", required=True)
    observed = tuple(value.replace("_", "-") for value in RECORDS.values())
    for action, paths in (("prepare", (*observed, "roster", "output")), ("record", (*observed, "approval", "signatures")),
                          ("record-restore", ("backup", "backup-signature", "restore", "restore-signature", "backups",
                                              "recovery-identity", "manifest", "restore-result"))):
        sub = actions.add_parser(action, allow_abbrev=False)
        for name in ("state", "commits", *paths):
            sub.add_argument("--"+name, type=Path, required=name != "signatures")
        if action == "prepare":
            for name in ("node", "requester", "isolated-at"):
                sub.add_argument("--"+name, required=True)
            sub.add_argument("--termination", type=Path,
                             help=argparse.SUPPRESS)
    return root


def reason(error):
    """Show the fixed sentence of our own checks. Other messages can carry database or file details."""
    frame = error.__traceback__
    while frame and frame.tb_next:
        frame = frame.tb_next
    if type(error) is ValueError and frame and frame.tb_frame.f_code is require.__code__:
        return f": {error}."
    return f" ({type(error).__name__})."


def main():
    args = parser().parse_args()
    if args.action in ("prepare", "record"):
        import sys
        print("WARNING: permanent withdrawal blocks the restricted founding renewal path. "
              "For an approved regular departure use authorize-renewal-departure only.", file=sys.stderr)
    program = secure(Path(__file__).resolve().with_name("lan_pilot.py"))
    require(digest(program.read_bytes()) == PILOT, "installed normal renewal pilot revision differs")
    import lan_pilot as pilot
    print(json.dumps(run(pilot, args), sort_keys=True))


if __name__ == "__main__":
    try:
        main()
    except Exception as error:
        raise SystemExit("Device withdrawal refused"+reason(error)) from None
