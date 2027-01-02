"""Disposable hosted trial. A member is cut off inside its installation or closing and then goes on.

Uses only the commands the field tools may call: resume-publication, a new permit, the same step again.
"""
import os
import shutil
import time

import field_paste
from node_transition_approval import digest

from fixed_renewal_interruptions import command, inspect
from founding_linux import docker
from five_fleet_regular_cycle import RegularCycle, checked_json, publish_json, retain_control_certificate
from install_departure import check_fleet, journal, permit, read, refused, say

# One member for each point of the installation, in this order.
POINTS = [("node1", "write-before"), ("node2", "write-after"), ("node3", "stopped"), ("node4", "started"), ("node5", "stopped")]
CLOSING = {"node1": "final-policy-replaced", "node2": "stopped", "node3": "final-policy-replaced", "node5": "started"}


def run(linux, doc, csrs, secret, normal):
    from first_founding_real import authorize, split
    r, late = linux.r, os.environ["INV_STUCK"] == "resume-late"
    slots = {n: s for s, n in linux.ids.items()}
    cycle = RegularCycle(pilot=normal / "tools/lan_pilot.py", worker=normal / "deploy/lan/worker_leaf_rotation.py", state=linux.state,
                         worker_roots={n: linux.workers[s] for s, n in linux.ids.items()}, output=r.tmp / "output-1", bundle=r.tmp / "round-1")
    split(linux, cycle, csrs, 1, secret)
    running = lambda slot: inspect(linux.live[slot][0])["State"]["Running"]
    phase = lambda node: read(cycle.workers[node] / "leaf-rotation.json")["phase"]

    def base(node):
        return ["--worker-root", cycle.workers[node], "--bundle", cycle.bundle / "nodes" / node]

    def stage(node, value):
        path = cycle.output / "installed" / (node + ".json")
        publish_json(path, value)
        cycle.cp("stage-leaf-rotation-batch", "--bundle", cycle.bundle, "--node-receipt", path)

    for slot, point in POINTS:
        node = linux.ids[slot]
        check_fleet(cycle)          # members already recorded are accepted again
        began = time.monotonic()
        grant = permit(cycle, node)
        command(cycle.worker, ["install", *base(node), "--fleet-check", grant], case=point, output=cycle.output)
        say("CUT install", slot, point, "phase", phase(node), "running", running(slot))
        command(cycle.worker, ["rollback", *base(node)], reject=True)
        if late and slot == "node5":
            checked_json(cycle.worker, "resume-publication", *base(node))
            assert running(slot)
            say("RESUMED install", slot, "running", True)
            time.sleep(max(0, 605 - (time.monotonic() - began)))
            refused("permit from a fleet check older than ten minutes", cycle.pilot.with_name("node_fleet_preflight.py"),
                    "--state", cycle.state, "--bundle", cycle.bundle, "--checked", cycle.output / "fleet-checked.json", "--node", node)
            refused("the old permit", cycle.worker, "install", *base(node), "--fleet-check", grant)
            refused("a new inspection of a changed but unrecorded member", cycle.worker, "inspect-install", *base(node), "--nonce", "a" * 64)
            assert node not in read(journal(cycle))["stagedNodeIds"] and running(slot)
            say("LOST the member runs but cannot be recorded any more")
            say("DONE resume-late")
            return
        if point.startswith("write"):   # it still runs as before; within ten minutes a new permit is enough
            assert running(slot)
            try:
                check_fleet(cycle)
                checked = True
            except RuntimeError:
                checked = False
            say("NEW whole-fleet check after", point, "accepted" if checked else "refused")
            assert checked is (point == "write-before"), "only a member with its old certificate is checked again"
        else:                           # changed: only the check from before the cut can still give a permit
            field_paste.resume(linux, cycle, slot, "install")
            assert running(slot)
        again = permit(cycle, node)
        value = checked_json(cycle.worker, "install", *base(node), "--fleet-check", again)
        assert checked_json(cycle.worker, "install", *base(node), "--fleet-check", again) == value
        stage(node, value)
        say("RESUMED install", slot, point, "seconds", int(time.monotonic() - began))
    commits = cycle.output / "commits"
    retain_control_certificate(cycle.state, r.tmp / "retired-control")
    cycle.cp("commit-leaf-rotation-batch", "--bundle", cycle.bundle, "--output", commits)
    settled = []
    # The installation above read the original as PC3 does. From here on there is a handed-over copy, as on the other PCs.
    copy = field_paste.ETC / "renewal-bundle" / digest((cycle.bundle / "batch.json").read_bytes())
    copy.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    shutil.copytree(cycle.bundle, copy)
    for node in cycle.workers:
        slot = slots[node]
        more = ["--commit-receipt", commits / (node + ".json"), *authorize(linux, doc, cycle, node, commits)]
        if slot in CLOSING:
            import cut_stop_trial
            cut_stop_trial.never(linux, cycle, slot, more, "was not cut at this point", running)      # before the closing
            command(cycle.worker, ["finalize", *base(node), *more], case=CLOSING[slot], output=cycle.output)
            say("CUT finalize", slot, CLOSING[slot], "phase", phase(node), "running", running(slot))
            was = running(slot)
            if CLOSING[slot] == "started":
                cut_stop_trial.never(linux, cycle, slot, more, "not on the overlap policy", running)
            try:                        # the same permit again, as the field guide says
                checked_json(cycle.worker, "finalize", *base(node), *more)
                again = True
            except RuntimeError:
                again = False
            say("FINALIZE again", slot, "accepted" if again else "refused", "running", was)
            assert again is (CLOSING[slot] == "started"), "only a member that runs with the final policy is finished at once"
            if not again:
                if was:                 # the final policy is on disk, the overlap policy is in the process
                    try:
                        checked_json(cycle.worker, "resume-publication", *base(node), *more)
                        raise AssertionError("resumed while it still ran with the overlap policy")
                    except RuntimeError:
                        say("RESUME while running refused", slot)
                    (cut_stop_trial.stop if slot == "node1" else cut_stop_trial.unseen)(linux, cycle, slot, more, running)     # what finalize itself would have done next
                field_paste.resume(linux, cycle, slot, "finalize", more)
                assert running(slot)
        if not (slot in CLOSING and again):     # a finished member refuses a second finalize
            checked_json(cycle.worker, "finalize", *base(node), *more)
        say("FINALIZED", slot, "after a cut" if slot in CLOSING else "")
        if slot in CLOSING:
            cut_stop_trial.never(linux, cycle, slot, more, "already closed", running)
            field_paste.resume_refused(linux, cycle, slot, "이미 마감된 노드입니다", more)
        path = cycle.output / "settled" / (node + ".json")
        publish_json(path, checked_json(cycle.worker, "attest-finalized", *base(node)))
        settled.extend(["--finalized-receipt", path])
    cycle.cp("retire-leaf-rotation-batch", "--bundle", cycle.bundle, *settled)
    assert read(journal(cycle))["phase"] == "finalized"
    say("DONE", os.environ["INV_STUCK"])
