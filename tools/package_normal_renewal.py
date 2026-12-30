"""Assemble the normal-renewal CLI from tracked code in its pinned operating revision."""
import argparse
import hashlib
import json
from pathlib import Path
import subprocess
import tarfile
from io import BytesIO

from build_normal_renewal_pilot import build

REVISION = "1efea494f026e932360c35ae811b6423d874a2e7"
BASE_FILES = ("tools/lan_pilot.py","tools/lan_pki.py","deploy/lan/peer_policy_phase.py",
              "deploy/lan/worker_config.py","deploy/lan/worker_leaf_rotation.py",
              "deploy/lan/worker_peer_floor.py","deploy/lan/worker_plain_rotation.py")
HELPERS = ("node_work_preflight.py", "node_batch_bridge.py","node_fleet_handover.py", "node_membership_claim.py","node_membership_approval.py",
           "node_transition_approval.py","node_transition_closure.py","node_preserved_registration.py")


def package(repository, output):
    contents = {}
    for name in BASE_FILES:
        blob = subprocess.check_output(["git", "-C", str(repository), "show", REVISION+":"+name])
        if name == "deploy/lan/worker_leaf_rotation.py":
            marker = b'        if args.command == "runtime-preflight":'
            if blob.count(marker) != 1:
                raise ValueError("pinned worker dispatch entry differs")
            blob = blob.replace(marker, b'        import node_fixed_host\n'
                                b'        if getattr(args, "worker_root", None) and node_fixed_host.marked(args.worker_root):\n'
                                b'            result = node_fixed_host.dispatch(args)\n'
                                b'        elif args.command == "runtime-preflight":')
        contents[name] = build(blob) if name == "tools/lan_pilot.py" else blob
    for name in HELPERS:
        contents["tools/"+name] = Path(__file__).with_name(name).read_bytes().replace(b"\r\n", b"\n")
    for name in ("node_fixed_host.py","node_fixed_backup.py","node_signed_layout.py","node_transition_approval.py"):
        contents["deploy/lan/"+name] = Path(__file__).with_name(name).read_bytes().replace(b"\r\n", b"\n")
    inventory = {"operatingRevision": REVISION, "files":{
        name: hashlib.sha256(blob).hexdigest() for name,blob in sorted(contents.items())}}
    contents["manifest.json"] = json.dumps(inventory,sort_keys=True,indent=2).encode()+b"\n"
    # No workspace discovery, machine configuration, private approval, data or Git metadata.
    with output.open("xb") as dest, tarfile.open(fileobj=dest, mode="w", format=tarfile.USTAR_FORMAT) as tar:
        for name,blob in sorted(contents.items()):
            info = tarfile.TarInfo(name)
            info.size = len(blob)
            info.mode = 0o644
            tar.addfile(info, BytesIO(blob))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repository", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    package(args.repository, args.output)
