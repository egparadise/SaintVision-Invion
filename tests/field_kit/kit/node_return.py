"""Linux node PC, root. Start one founded node again after the power went out while nothing supervised it.

Only for the time between the first start and the first installed renewal, when the product has no command of its own.
Every check is the product's: the same ones pc5_manager.py start makes, read from the installed LAN folder.
The control host has just said that this node is still enrolled: NB-239a prints the values given here.
"""
import argparse
from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path
import subprocess
import sys


def main():
    parser = argparse.ArgumentParser(allow_abbrev=False)
    parser.add_argument("action", choices=("look", "start"))
    parser.add_argument("--lan", type=Path, required=True)
    parser.add_argument("--worker-root", type=Path, required=True)
    for name in ("node", "tenant", "epoch", "container", "certificate", "checked"):
        parser.add_argument("--" + name, required=True)
    args = parser.parse_args()
    sys.path.insert(0, str(args.lan))
    from node_fixed_files import read
    from node_fixed_host import inspect_target
    from node_fixed_runtime import docker_action, exclusive
    from node_host_boot import pin
    from node_host_container import boot_lock, require_paused
    from node_transition_approval import require, secure, unique
    root = secure(args.worker_root)
    require(root == Path(os.path.normpath(root)), "canonical worker root required")

    def target():
        require_paused(root)  # refuses a registered, isolated or retired node
        require(not os.path.lexists(root / "leaf-rotation.json"), "a renewal has begun: use resume-publication")
        facts, entry = pin(root, None)  # founding receipt, signed host and layout, image, journal identity and floor, certificate
        admitted = root / "boot-container"
        require(not os.path.lexists(admitted) or secure(admitted).read_text("ascii") == facts["container"], "another container was registered")
        require(tuple(facts[k] for k in ("tenant", "epoch", "node", "container", "certificate"))
                == (args.tenant, args.epoch, args.node, args.container, args.certificate), "not the expected node")
        age = datetime.now(timezone.utc) - datetime.fromisoformat(args.checked.replace("Z", "+00:00"))
        require(timedelta(seconds=-5) <= age <= timedelta(minutes=10), "the control host's check is too old")
        binding, _ = inspect_target(root)
        policy = json.loads(read(binding, "peer-policy.json"), object_pairs_hook=unique)
        require(datetime.now(timezone.utc) < datetime.fromisoformat(policy["expiresAt"].replace("Z", "+00:00")), "peer policy expired")
        require(entry["status"] in ("running", "exited") and not entry["restarting"]
                and entry["running"] == (entry["status"] == "running"), "not a resumable container")
        return facts, entry["status"]

    synced = subprocess.check_output(["/usr/bin/timedatectl", "show", "-p", "NTPSynchronized", "--value"], timeout=5)
    require(synced.strip() == b"yes", "clock not synchronized")
    with exclusive(root / "leaf-rotation.lock"), boot_lock(root):
        facts, state = target()
        if args.action == "start" and state == "exited":
            require(target() == (facts, "exited"), "changed during check")
            docker_action("start", facts["container"])
            require(target() == (facts, "running"), "start not confirmed")
            state = "started"
    print("NODE_RETURN", state, facts["node"], facts["container"])


if __name__ == "__main__":
    try:
        main()
    except Exception as error:
        raise SystemExit(f"중단: {error if type(error) is ValueError else type(error).__name__}. 켜지 않았거나 확인하지 못했습니다") from None
