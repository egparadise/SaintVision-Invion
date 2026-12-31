"""One CP operation per invocation. The exchange directory is never an authority."""

import argparse
import json
from pathlib import Path
import time
from uuid import UUID

from cryptography import x509
from cryptography.hazmat.primitives.serialization import load_pem_private_key
from inv.db import Database
from inv.node_renewal import Renewal
from inv.node_transport import NodeTLSClient
from inv.tooling import NodePrincipal
from node_transition_approval import secure, unique
from tools.node_renewal_stop import issue, publish


def read_message(path):
    with secure(path).open("rb") as stream:
        data = stream.read(65537)
    if len(data) > 65536:
        raise ValueError("oversize renewal message")
    return json.loads(data, object_pairs_hook=unique)


def observe(folder, nonce):
    publish(folder / (nonce + ".observe.json"), dict(nonce=nonce))
    deadline = time.monotonic() + 30
    path = folder / (nonce + ".floor.json")
    while time.monotonic() < deadline:
        if path.exists():
            return read_message(path)
        time.sleep(0.1)
    raise TimeoutError("signed observation missing")


def main():
    p = argparse.ArgumentParser()
    p.add_argument("operation", choices=("hold", "abandon", "issue", "verify", "handoff", "status"))
    p.add_argument("--dsn-file", type=Path, required=True)
    for k in ("tenant", "epoch", "attempt"):
        p.add_argument("--" + k, type=UUID, required=True)
    p.add_argument("--node", required=True)
    p.add_argument("--batch", required=True)
    p.add_argument("--publication", choices=("install", "finalize"), required=True)
    for k in ("exchange", "request", "node-cert", "control-key", "control-cert", "ca"):
        p.add_argument("--" + k, type=Path)
    p.add_argument("--proposal", type=Path, help="original rotation.json for a fresh stop after interruption")
    args = p.parse_args()

    def file(path, private=False):
        if not path or not secure(path).is_file() or (private and path.stat().st_mode & 0o077):
            raise ValueError("protected operator file required")
        return path

    db = Database(file(args.dsn_file, True).read_text().strip(), recovery_epoch=str(args.epoch))
    r = Renewal(
        db, NodePrincipal(str(args.tenant), args.node), args.attempt, args.batch, args.publication
    )
    if args.operation == "hold":
        client = NodeTLSClient(
            ca_file=file(args.ca),
            certificate_file=file(args.control_cert),
            key_file=file(args.control_key, True),
        )
        result = r.publish(lambda *_: None, client=client)
    elif args.operation == "abandon":
        result = r.abandon()
    elif args.operation == "handoff":
        result = r.handoff()
    elif args.operation == "status":
        row = r.status()
        result = {
            k: row[k]
            for k in (
                "phase",
                "reason",
                "actor",
                "held_at",
                "wait_until",
                "overdue",
                "restart_at",
                "ended_at",
            )
        }
    else:
        folder = secure(args.exchange)
        cert = file(args.node_cert).read_bytes()
        key = file(args.control_key, True)
        control = file(args.control_cert)
        if args.operation == "issue":
            req = read_message(args.request)
            signer = load_pem_private_key(key.read_bytes(), password=None)
            if (
                signer.public_key()
                != x509.load_pem_x509_certificate(control.read_bytes()).public_key()
            ):
                raise ValueError("control signer differs")
            source = args.proposal or args.node_cert.with_name("rotation.json")
            proposal = file(source).read_bytes() if args.proposal or source.exists() else None
            response = issue(r, req, cert, signer, proposal=proposal)
            publish(folder / (req["nonce"] + ".reply.json"), response)
            result = "issued"
        else:
            client = NodeTLSClient(ca_file=file(args.ca), certificate_file=control, key_file=key)
            result = r.verify(lambda nonce: observe(folder, nonce), cert, client)
    print(json.dumps(dict(result=result), default=str))


if __name__ == "__main__":
    main()
