"""Deliver and renew one command while the ordinary rotation drains the node."""
from pathlib import Path
import time

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from inv.dispatch import DeliveryWorker
from inv.long_runs import RenewalWorker
from inv.node_transport import NodeDelivery
from inv.object_store import LocalObjects
from inv.sessions import RenewalAuthority
from five_fleet_workload import database


def complete(run, command, client):
    db, tenant = database(run), run["tenant"]
    root = Path(run["workspace"])
    key = Ed25519PrivateKey.from_private_bytes((root / "operator" / "renewal.key").read_bytes())
    authority = RenewalAuthority((key,), frozenset({"fixture-cpu:1"}),
                                 frozenset({run["execution"]["profileVersion"]}))
    delivery = NodeDelivery(db, client, authority=authority)
    worker = DeliveryWorker(db, delivery, output_provider=LocalObjects(root / "cpu" / "objects"))
    renewer = RenewalWorker(db, client, delivery.channels, authority)
    deadline = time.monotonic() + 55
    confirmed = 0
    try:
        while time.monotonic() < deadline:
            if worker.once(tenant, command_id=command) == "stopped":
                break
            confirmed += sum(send.result(timeout=5) for send in renewer.sweep(tenant))
            time.sleep(.25)
        else:
            raise ValueError("CPU delivery did not stop")
    finally:
        renewer.close()
    with db.transaction(tenant) as conn:
        row = conn.execute("SELECT acked_sequence,node_state FROM inv.execution_sessions WHERE command_id=%s",
                           (command,)).fetchone()
    if not row or not confirmed or row["acked_sequence"] < 2 or row["node_state"] != "stopped":
        raise ValueError("CPU renewal was not acknowledged")
    return "renewed-and-stopped"
