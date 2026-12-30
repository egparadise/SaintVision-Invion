"""Read-only final stage for a five-device disposable run."""
import json
import os
from pathlib import Path

from five_fleet_measurements import continuity, measure, reject_retired
from five_fleet_regular_cycle import publish_json


def check_retirement(request):
    home = Path(request["workspace"], "operator")
    continuity(request, home / "state")
    channels, nodes = measure(request)
    if set(channels) != {"node1", "node2", "node3", "node4", "node5"}:
        raise ValueError("all five installed channels are required")
    # Four full normal renewals follow the initial transition. Membership
    # preparation itself does not switch the current CP certificate.
    retired = sorted((home / "retired-control").iterdir())
    if len(retired) != 5:
        raise ValueError("expected five distinct retired control certificates")
    from cryptography import x509
    from cryptography.hazmat.primitives import hashes
    for archive in retired:
        leaf = x509.load_pem_x509_certificate((archive / "cert.pem").read_bytes())
        if archive.is_symlink() or leaf.fingerprint(hashes.SHA256()).hex() != archive.name:
            raise ValueError("retired control archive identity differs")
        reject_retired(request, channels, archive)
    return {"stage": "reject-old-certificates", "schemaVersion": "node-five-fleet-stage-output:1",
            "status": "PASS", "nodes": nodes}


if __name__ == "__main__":
    value = json.loads(Path(os.environ["NODE_FIVE_FLEET_INPUT"]).read_bytes())
    if (value["schemaVersion"], value["command"], value["stageIndex"]) != (
            "node-five-fleet-stage-input:1", "reject-old-certificates", 8):
        raise SystemExit("unexpected fleet stage")
    publish_json(Path(os.environ["NODE_FIVE_FLEET_OUTPUT"]), check_retirement(value))
