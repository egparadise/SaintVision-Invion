"""The product's own transfer signature over the file NB-321 placed."""
import sys
from pathlib import Path
repo = Path(sys.argv[1]); sys.path[:0] = [str(repo / "tools"), str(repo / "contracts/proposed/fleet5-node-ca-founding")]
import issuance_gate as gate
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from node_bootstrap_issuance import read
from node_bootstrap_windows import TRUST
from node_issuance_authority import parse, transfer
home = TRUST / "handover/plan-full"; raw = read(home / "plan.json")
key = Ed25519PrivateKey.from_private_bytes((TRUST.parent / "transfer.raw").read_bytes())
assert transfer(gate.document(raw, gate.FIELDS), raw, parse(read(home / "proof.json")), key, TRUST)
print("TRANSFER_SIGNED")
