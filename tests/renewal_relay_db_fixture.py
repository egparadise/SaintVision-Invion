"""In-memory SQL responses for an isolated SSH transport test. No database coverage."""
from pathlib import Path
from types import SimpleNamespace
from contextlib import nullcontext
import json
import time


def require_idle_node(*args, **kwargs):
    pass


class Database:
    def __init__(self, dsn, recovery_epoch):
        self.root = Path(dsn)
        self.epoch = recovery_epoch

    def transaction(self, *_):
        return nullcontext(self)

    def execute(self, query, *_):
        plan = json.loads((self.root / "issue/plan.json").read_bytes())
        row = None
        if "FROM inv.node_channels" in query:
            row = dict(certificate_sha256=plan["fingerprint"], recovery_epoch=self.epoch,
                       version=1 if self.root.parent.name == "install" else 2)
        elif "FROM inv.node_renewal_fences" in query:
            row = dict(phase="restarting")
        elif "AS seconds" in query:
            row = dict(seconds=int(time.time()))
        elif "inv.renewal_stop_events" not in query:
            raise ValueError("unsupported fixture query")
        return SimpleNamespace(fetchone=lambda: row)


class Renewal:
    def __init__(self, db, node, attempt, batch, publication):
        self.db, self.node = db, node
        self.key = attempt, node.tenant_id, node.node_id, db.epoch, batch, publication

    def _scope(self, *_):
        return dict(container_id="b" * 64, proposal_sha256="c" * 64, channel_version=2, policy_version=2)

    def status(self):
        if (self.db.root / "wait").exists():
            return dict.fromkeys("reason actor held_at wait_until overdue restart_at ended_at".split()) | {
                "phase": "restarting"}
        return dict.fromkeys("reason actor held_at wait_until overdue restart_at ended_at".split()) | {
            "phase": "verified" if (self.db.root / "worker/completed").exists() else "restarting"}


def NodePrincipal(tenant, node):
    return SimpleNamespace(tenant_id=tenant, node_id=node)


NodeTLSClient = None
