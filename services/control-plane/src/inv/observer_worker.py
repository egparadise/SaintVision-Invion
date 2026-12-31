"""Explicit five-node pilot observation loop; liveness never returns a Lease."""

import argparse
import json
from concurrent.futures import ThreadPoolExecutor
import os
import signal
from threading import Event
from uuid import UUID
from .db import Database
from .identity import strict_object, trusted_file
from .node_transport import NodeTLSClient
from .observation import NodeObservation
from .tooling import NodePrincipal


class ObservationWorker:
    def __init__(self, database, client):
        self.db, self.observer = database, NodeObservation(database, client)

    def once(self, tenant):
        self.observer.mark_offline(tenant)
        with self.db.transaction(tenant) as conn:
            rows = conn.execute(
                "SELECT node_id FROM inv.node_channels WHERE enabled AND recovery_epoch=%s::uuid ORDER BY node_id LIMIT 6",
                (self.db.recovery_epoch,),
            ).fetchall()
        if len(rows) > 5:
            raise ValueError("Explicit pilot observer supports at most five nodes")

        def poll(row):
            try:
                self.observer.poll_resources(NodePrincipal(tenant, row["node_id"]))
                return True
            except Exception:
                return False

        with ThreadPoolExecutor(max_workers=5) as executor:
            results = list(executor.map(poll, rows))
        self.observer.mark_offline(tenant)
        failed = [row["node_id"] for row, ok in zip(rows, results, strict=True) if not ok]
        counts = self.observer.online_counts(tenant, failed)
        return dict(observed=sum(results), unavailable=len(failed),
                    unavailableOnline=counts["failed"], overdueOnline=counts["overdue"])


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--once", action="store_true")
    parser.add_argument("--release", action="store_true")
    parser.add_argument("--check", action="store_true")
    args = parser.parse_args()
    if args.release:
        return release(args)
    if args.check:
        parser.error("--check requires --release")
    try:
        config = strict_object(trusted_file(os.environ["INV_OBSERVER_CONFIG"]))
        if set(config) != {"tenantId", "tls"}:
            raise ValueError()
        tenant = str(UUID(config["tenantId"]))
        tls = dict(config["tls"])
        tls["timeout"] = 5
        db = Database(
            os.environ["INV_RUNTIME_DSN"],
            recovery_epoch=os.environ["INV_RECOVERY_EPOCH"],
        )
        worker = ObservationWorker(db, NodeTLSClient(**tls))
        if args.once:
            with db.transaction(tenant) as conn:
                conn.execute("SELECT node_id FROM inv.node_resource_snapshots LIMIT 0")
    except Exception:
        raise SystemExit("Explicit observer configuration unavailable") from None
    if args.once:
        try:
            print(json.dumps(worker.once(tenant)))
        except Exception:
            raise SystemExit("Observation temporarily unavailable") from None
        return
    stop = Event()
    for sig in (signal.SIGINT, signal.SIGTERM):
        signal.signal(sig, lambda *_: stop.set())
    supervise(worker, tenant, stop, os.environ["INV_RUNTIME_DSN"])


def release(args):
    from .observer_release import credentials, database, heartbeat, verify_database

    try:
        db, dsn = database()
    except Exception:
        raise SystemExit("observer-db") from None
    try:
        tenant, client, expiry = credentials(db)
    except Exception:
        raise SystemExit("observer-certificate") from None
    if args.check:
        try:
            verify_database(db, tenant)
        except Exception:
            raise SystemExit("observer-db") from None
        return
    if args.once:
        raise SystemExit("observer-configuration")
    worker = ObservationWorker(db, client)
    stop = Event()
    for sig in (signal.SIGINT, signal.SIGTERM):
        signal.signal(sig, lambda *_: stop.set())
    supervise(worker, tenant, stop, dsn, pulse=heartbeat, expiry=expiry)


def supervise(worker, tenant, stop, dsn, *, pulse=None, expiry=None):
    from .observer_release import DuplicateObserver, singleton, verify_database

    from datetime import datetime, timezone

    while not stop.is_set():
        if expiry is not None and datetime.now(timezone.utc) >= expiry:
            raise SystemExit("observer-certificate")
        try:
            with singleton(dsn, tenant) as lock:
                if expiry is not None:
                    verify_database(worker.db, tenant)
                observe_until_stopped(worker, tenant, stop, lock=lock, pulse=pulse, expiry=expiry)
        except DuplicateObserver:
            raise SystemExit("observer-duplicate") from None
        except Exception:
            print(json.dumps({"status": "observer-db", "overdueOnline": None}), flush=True)
            stop.wait(1)


def observe_until_stopped(worker, tenant, stop, *, lock=None, pulse=None, expiry=None):
    from datetime import datetime, timezone
    while not stop.is_set():
        if expiry is not None:
            remaining = expiry - datetime.now(timezone.utc)
            if remaining.total_seconds() <= 0:
                raise SystemExit("observer-certificate")
        if lock is not None:
            lock.execute("SELECT 1")
        try:
            result = worker.once(tenant)
            if pulse is not None:
                pulse()
        except Exception:
            result = {"status": "observation-unavailable", "overdueOnline": None}
        if expiry is not None and remaining.days < 7:
            result["certificateExpiring"] = True
        print(json.dumps(result), flush=True)
        stop.wait(observation_delay(result))


def observation_delay(result):
    """Keep polling offline peers at the normal cadence for immediate re-admission."""
    if result.get("status") == "observation-unavailable":
        return 1
    return 1 if result["unavailableOnline"] or result["overdueOnline"] else 5


if __name__ == "__main__":
    main()
