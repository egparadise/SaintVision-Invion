"""Continue the same membership state across PC1 enrollment and late PC5 enrollment."""
from datetime import timedelta
import json
import os
from pathlib import Path

from five_fleet_bootstrap import ROOT
from five_fleet_commands import FleetCommands
from five_fleet_enrollment import enroll_and_handover
from five_fleet_grants import membership_grant, succeed, wait_short_grant_expiry
from five_fleet_install import install
from five_fleet_measurements import continuity, measure
from five_fleet_regular_cycle import RegularCycle, publish_json


def run(request):
    stage = request["command"]
    slot, index, next_stage = {"add-pc1": ("node1", 3, "four-renew"),
                               "add-pc5": ("node5", 5, "five-renew")}[stage]
    if request["stageIndex"] != index or request["schemaVersion"] != "node-five-fleet-stage-input:1":
        raise ValueError("unexpected enrollment input")
    root = Path(request["workspace"])
    home = root / "operator"
    commands = FleetCommands(root, home/"normal/tools", ROOT/"tools/node_transition.py")
    continuity(request, commands.state)
    channels, nodes = measure(request)
    if nodes != request["previousNodes"] or slot in channels:
        raise ValueError("enrollment predecessor differs")
    approval = home/"approvals"/"initial"
    if slot == "node5":
        short = succeed(commands, approval, "short-lived", timedelta(seconds=12))
        wait_short_grant_expiry(short)
        # An expired approval cannot perform a mutating step.
        try:
            commands.transition("complete", short)
        except RuntimeError:
            pass
        else:
            raise ValueError("expired approval allowed completion")
        approval = succeed(commands, short, "late-enrollment", timedelta(hours=1))
    grant = membership_grant(commands,request,slot,approval)
    cohort = [*channels, slot]
    ids = {s:request["nodes"][s]["nodeId"] for s in cohort}
    cycle = RegularCycle(pilot=home/"normal/tools/lan_pilot.py",
                         worker=home/"normal/deploy/lan/worker_leaf_rotation.py",
                         state=commands.state,output=home/"rounds"/stage,
                         bundle=home/"batches"/next_stage,worker_roots={ids[s]:(home/"workers"/s if s!="node5" else Path("/var/lib/docker/volumes/sv-pc5-fixed/_data/worker")) for s in cohort})
    authority = {name:home/"authority"/file for name,file in (("ca-key","issuer.key"),
                 ("ca-key-password-file","issuer.password"),("ca-chain","ca.pem"),("revocations","revocations.json"))}
    csrs = {ids[s]:home/"initial-delivery"/s/"request.pem" for s in cohort}
    enroll_and_handover(request,commands,slot,approval,grant,cycle,
                        lambda s:install(request,s,approval,enrollment=True),csrs,authority)
    if slot == "node5":
        commands.transition("complete",approval)
    continuity(request,commands.state)
    return dict(schemaVersion="node-five-fleet-stage-output:1",stage=stage,status="PASS",nodes=measure(request)[1])


if __name__ == "__main__":
    request=json.loads(Path(os.environ["NODE_FIVE_FLEET_INPUT"]).read_bytes())
    publish_json(Path(os.environ["NODE_FIVE_FLEET_OUTPUT"]),run(request))
