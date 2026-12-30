"""inv-long-run-gate: count, close, wait for and confirm renewable work before a redeploy.

A Control Plane outage longer than about 30 seconds ends running renewable executions
(ADR-101).  A deployment script must stop unless ``ready`` succeeds.  Closing blocks new
starts only; running work keeps renewing.  Confirming cancels nothing: it records who
accepted that this many executions may end.  Output is counts and times, never a workload.
"""

import argparse
from getpass import getuser
import json
import os
from time import monotonic, sleep

from .db import Database
from .errors import DomainError

ACTIVE = """FROM inv.execution_sessions s
    JOIN inv.execution_deliveries d USING(tenant_id,command_id)
    WHERE s.node_state<>'stopped' AND s.last_sequence>0 AND d.phase='uncertain'"""


class LongRunGate:
    def __init__(self, database):
        self.db = database

    @staticmethod
    def _view(conn):
        gate = conn.execute(
            "SELECT long_run_closed,long_run_version,long_run_confirmed FROM inv.tenant_controls"
        ).fetchone()
        total = conn.execute(
            f"""SELECT count(*) AS n,max(s.total_not_after) AS latest,
            count(*) FILTER (WHERE s.last_not_after<=clock_timestamp()) AS lost {ACTIVE}"""
        ).fetchone()
        nodes = conn.execute(
            f"SELECT s.node_id,count(*) AS n {ACTIVE} GROUP BY s.node_id ORDER BY s.node_id"
        ).fetchall()
        return {
            "closed": gate["long_run_closed"],
            "version": gate["long_run_version"],
            "confirmed": gate["long_run_confirmed"],
            "active": total["n"],
            "lostContact": total["lost"],
            "latestTotalNotAfter": total["latest"].isoformat() if total["latest"] else None,
            "nodes": {row["node_id"]: row["n"] for row in nodes},
        }

    def status(self, tenant):
        with self.db.transaction(tenant) as conn:
            return self._view(conn)

    def _set(self, tenant, actor, closed, *, count=None):
        # Every start holds this tenant row FOR SHARE, so none is in flight past this point.
        with self.db.transaction(tenant, containment_write=True) as conn:
            view = self._view(conn)
            if count is not None:
                if not view["closed"]:
                    raise DomainError("NODE-0071", "Close the gate before confirming", 409)
                if view["active"] != count:
                    raise DomainError("NODE-0075", "Active execution count changed", 409)
            elif view["closed"] == closed:
                return view
            conn.execute(
                """UPDATE inv.tenant_controls SET long_run_closed=%s,long_run_version=long_run_version+1,
                long_run_changed_by=%s,long_run_changed_at=clock_timestamp(),long_run_confirmed=%s""",
                (closed, actor, count),
            )
            return self._view(conn)

    def close(self, tenant, actor):
        return self._set(tenant, actor, True)

    def open(self, tenant, actor):
        return self._set(tenant, actor, False)

    def confirm(self, tenant, actor, count):
        return self._set(tenant, actor, True, count=count)

    def ready(self, tenant):
        """Closed, and either idle or confirmed for no fewer executions than remain."""
        view = self.status(tenant)
        view["ready"] = view["closed"] and view["active"] <= (view["confirmed"] or 0)
        return view

    def wait(self, tenant, seconds):
        deadline = monotonic() + seconds
        while True:
            view = self.ready(tenant)
            if (view["closed"] and not view["active"]) or monotonic() >= deadline:
                return view
            sleep(min(2, max(0.05, deadline - monotonic())))


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--tenant", required=True)
    commands = parser.add_subparsers(dest="command", required=True)
    for name in ("status", "close", "open", "ready"):
        commands.add_parser(name)
    commands.add_parser("wait").add_argument("--max", type=int, required=True)
    commands.add_parser("confirm").add_argument("--count", type=int, required=True)
    args = parser.parse_args(argv)
    try:
        gate = LongRunGate(
            Database(os.environ["INV_RUNTIME_DSN"], recovery_epoch=os.environ["INV_RECOVERY_EPOCH"])
        )
        actor = "os-user:" + getuser()
        if args.command == "confirm":
            view = gate.confirm(args.tenant, actor, args.count)
        elif args.command == "wait":
            view = gate.wait(args.tenant, args.max)
        elif args.command in {"close", "open"}:
            view = getattr(gate, args.command)(args.tenant, actor)
        else:
            view = getattr(gate, args.command)(args.tenant)
    except DomainError as error:
        raise SystemExit(error.code + ": " + error.detail) from None
    except Exception:
        raise SystemExit("Long run gate unavailable") from None
    print(json.dumps(view, sort_keys=True))
    if args.command == "ready" and not view["ready"] or args.command == "wait" and view["active"]:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
