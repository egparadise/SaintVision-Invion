"""Check the database side of both abrupt operator exits before resuming."""
import hashlib
import json
from pathlib import Path

import psycopg

from five_fleet_measurements import continuity
from node_preserved_registration import check_inventory, effective_members


def require_enrolled_members(registered, preserved, expected_preserved, active):
    if (preserved != [expected_preserved] or expected_preserved in active or
            effective_members(registered, preserved) != active):
        raise ValueError("signed enrollment and preserved inventory differ")


def check_committed_phase(request, state, grant_path, phase, bundle):
    continuity(request, state)
    raw = Path(grant_path).read_bytes()
    grant = json.loads(raw)
    if (grant["tenant"], grant["epoch"]) != (request["tenant"], request["epoch"]):
        raise ValueError("enrollment approval scope differs")
    digest = hashlib.sha256(raw).hexdigest()
    with psycopg.connect(request["database"]["dsn"]) as conn:
        conn.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
        conn.execute("SELECT set_config('inv.tenant_id',%s,true)", (grant["tenant"],))
        receipt = conn.execute(
            "SELECT phase,grant_digest FROM sv_transition.membership_additions WHERE grant_id=%s",
            (grant["id"],)).fetchone()
        members = [v[0] for v in conn.execute("SELECT node_id FROM inv.nodes WHERE tenant_id=%s ORDER BY node_id",
                                               (grant["tenant"],))]
        preserved = check_inventory(conn, grant["tenant"], grant["epoch"], lock=False)
        require_enrolled_members(members, preserved, request["preservedNode"], grant["after"])
        channel = conn.execute("SELECT version,certificate_sha256,recovery_epoch::text,enabled "
                               "FROM inv.node_channels WHERE tenant_id=%s AND node_id=%s",
                               (grant["tenant"],grant["added"])).fetchone()
        handover = conn.execute("SELECT phase,grant_digest,candidate_digest FROM sv_transition.successor_batches "
                                "WHERE authority_id=%s AND kind='membership'", (grant["id"],)).fetchone()
    if receipt != (phase,digest) or channel != (1,grant["certificate"],grant["epoch"],True):
        raise ValueError("persisted enrollment does not match its signed handover")
    if phase == "enrolled":
        if handover is not None:
            raise ValueError("batch handover advanced before operator resume")
    elif phase == "handed-over":
        batch = hashlib.sha256((bundle / "batch.json").read_bytes()).hexdigest()
        if handover != ("accepted",digest,batch):
            raise ValueError("accepted handover does not bind the published batch")
    else:
        raise ValueError("unsupported enrollment boundary")


def enroll_and_handover(request, commands, slot, approval, grant, cycle, install, csrs, authority):
    commands.add(slot,approval,grant,"enrolled",interrupt="enrollment")
    check_committed_phase(request,commands.state,grant / "approval.json","enrolled",cycle.bundle)
    commands.add(slot,approval,grant,"enrolled",resume=True)
    install(slot)
    args = cycle.preparation_args(csrs,authority)
    import os
    if slot=="node5" and os.environ.get("SV_REPLACEMENT_SEQUENCE")=="1":
        args.extend(["--overlap-seconds","720"])
    commands.add(slot,approval,grant,"handed-over",resume=True,renewal=args,interrupt="handover")
    check_committed_phase(request,commands.state,grant / "approval.json","handed-over",cycle.bundle)
    commands.add(slot,approval,grant,"handed-over",resume=True)
    check_committed_phase(request,commands.state,grant / "approval.json","handed-over",cycle.bundle)
