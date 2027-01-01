"""Offline signature for an installation, a temporary control plan, or a product receipt."""
import argparse
import os
from base64 import b64encode
from datetime import datetime, timezone
from pathlib import Path
import sys

if __package__:
    from . import issuance_gate as gate
else:
    import issuance_gate as gate

from node_bootstrap_issuance import CP_DOMAIN, DOMAIN, FIELDS
from node_issuance_authority import append, parse, transfer, unlock, verify
from node_transition_approval import digest, require
if os.name == "nt":
    from node_bootstrap_windows import TRUST
    from node_bootstrap_issuance import read as read_input
else:
    from node_transition_approval import TRUST
    read_input = gate.read


def sign(args):
    raw = read_input(args.plan)
    require(digest(raw) == args.reviewed_sha256, "reviewed bytes differ")
    install = args.action == "installation"
    doc = gate.document(raw, FIELDS if install else gate.FIELDS)
    require((args.proof is not None) == (args.action == "transfer")
            and (args.installation is not None) == (args.action == "control"), "incorrect signing inputs")
    key = unlock(args.key)
    now = datetime.now(timezone.utc)
    require(now < gate.utc(doc["expires"]), "expired document")
    if args.action == "transfer":
        proof = parse(read_input(args.proof))
        require(gate.utc(proof["receipt"]["usedAt"]) <= now < gate.utc(proof["receipt"]["expires"]),
                "product proof is not current")
        return transfer(doc, raw, proof, key, TRUST)
    if install:
        require(doc["purpose"] == DOMAIN[:-1].decode(), "wrong installation purpose")
        msg = DOMAIN + raw
    else:
        grant = read_input(args.installation)
        scope = gate.document(grant, FIELDS)
        require(doc["purpose"] == gate.PURPOSE and doc["approvalMode"] == "single-operator"
                and doc["approvalModeVersion"] == 0 and doc["renewal"] is None
                and all(scope[k] == doc[k] for k in ("tenant", "epoch"))
                and doc["control"]["spki"] == scope["targets"]["CP"]["spki"], "wrong control plan")
        msg = CP_DOMAIN + digest(grant).encode() + b"\0" + raw
    signature = b64encode(key.sign(msg))
    verify(TRUST, "bootstrap", signature.decode(), msg)
    return signature if install else gate.canonical({"bootstrap": signature.decode()})


def main():
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("action", choices=("installation", "control", "transfer"))
    parser.add_argument("--reviewed-sha256", required=True)
    for name in ("plan", "key", "output", "installation", "proof"):
        parser.add_argument("--" + name, type=Path, required=name not in ("installation", "proof"))
    try:
        args = parser.parse_args()
        append(args.output, sign(args))
    except Exception as exc:
        sys.exit(f"Issuance signing refused ({type(exc).__name__}).")


if __name__ == "__main__":
    main()
