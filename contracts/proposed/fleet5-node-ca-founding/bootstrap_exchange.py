"""Acknowledge on Windows or seal on the Linux CA. Only public files are transferred."""
import argparse
import os
from pathlib import Path
import sys

if __package__:
    from . import issuance_gate as gate
else:
    import issuance_gate as gate

from node_bootstrap_exchange import acknowledge, seal
from node_bootstrap_issuance import read
from node_issuance_authority import append, parse, unlock
from node_transition_approval import require

if os.name == "nt":
    from node_bootstrap_windows import TRUST
else:
    from node_transition_approval import TRUST


def main():
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--tenant", required=True)
    parser.add_argument("--key", required=True, type=Path)
    commands = parser.add_subparsers(dest="action", required=True)
    ack = commands.add_parser("ack", allow_abbrev=False)
    ack.add_argument("--request", type=Path, required=True)
    ack.add_argument("--reviewed-sha256", required=True)
    commands.add_parser("seal", allow_abbrev=False)
    args = parser.parse_args()
    try:
        gate.uuid_text(args.tenant)
        if args.action == "ack":
            require(os.name == "nt", "PC5 Windows required")
            raw = read(args.request)
            require(gate.digest(raw) == args.reviewed_sha256, "compare with issuing terminal")
            packet = parse(raw)
            signature = acknowledge(TRUST, args.tenant, packet, unlock(args.key))
            path = TRUST / "issuance" / "exchange" / (packet["request"]["nonce"] + ".ack")
            if not path.exists():
                append(path, signature.encode())
            require(read(path) == signature.encode(), "conflicting reply")
            print("Public acknowledgement:", path.name)
        else:
            require(sys.platform == "linux", "Linux issuer required")
            seal(TRUST, args.tenant, unlock(args.key))
            print("Closed. Transfer the public closure.json to the matching installation on PC3.")
    except Exception as exc:
        sys.exit(f"Bootstrap exchange refused ({type(exc).__name__}).")


if __name__ == "__main__":
    main()
