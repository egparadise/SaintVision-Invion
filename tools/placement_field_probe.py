"""Operator-side read-only observations. No endpoint, credential or raw exception in output."""
from __future__ import annotations

from contextlib import contextmanager
from datetime import datetime, timezone
import hashlib
import os
from pathlib import Path
import subprocess

from tools import five_node_lab_preflight as lab
from tools import node_work_preflight
from tools import role_release_manifest as release
from tools.run_five_node_release_load import _health, _require, _time, _read_json


def checkout():
    def git(*args):
        return subprocess.check_output(["git", *args], cwd=Path(__file__).resolve().parents[1],
                                       stderr=subprocess.DEVNULL, text=True).strip()

    _require(not git("status", "--porcelain", "--untracked-files=all"), "dirty checkout")
    return git("rev-parse", "HEAD"), git("rev-parse", "HEAD^{tree}")


def node_hash(node):
    return hashlib.sha256(node.encode()).hexdigest()


def check_release(report, manifest):
    _require(report["schemaVersion"] == "role-release-inspection-result:1"
             and report["status"] == "VERIFIED" and report["configuration"] == "candidate-five"
             and report["sourceSha"] == manifest["sourceSha"]
             and set(report["services"]) == release.CANDIDATE, "release differs")
    images = {}
    for role, item in report["services"].items():
        _require(item["matches"] is True and item["running"] is True
                 and release.IMAGE_ID.fullmatch(item["imageId"])
                 and (role not in release.PRODUCT or item["revision"] == manifest["sourceSha"]),
                 "running service differs")
        images[role] = item["imageId"].removeprefix("sha256:")
    _require(images == manifest["placement"]["images"], "image mismatch")
    return images


class FieldProbe:
    def __init__(self, manifest, topology, folder):
        self.manifest = manifest
        self.scope = manifest["placement"]
        self.folder = folder
        self.tenant = self.scope["tenantId"]
        self.project = self.scope["projectId"]
        self.dsn = os.environ["INV_PLACEMENT_READ_DSN"]
        self.inventory = lab.load_five_node_inventory(folder / "inventory.json")
        self.nodes = self.scope["deviceNodes"]
        _require(set(self.nodes) == set(topology.node_device_ids)
                 and len(set(self.nodes.values())) == 5
                 and set(self.nodes.values()) == {n["nodeId"] for n in self.inventory["nodes"]}
                 and self.inventory["revision"].removeprefix("sha256:") == manifest["inventoryRevision"],
                 "inventory mismatch")
        self.workers = [self.nodes[d] for d in topology.timed_worker_ids]
        self.colocated = self.nodes[topology.service_device_id]
        _require(self.colocated not in self.workers, "protected service")

    @contextmanager
    def reader(self):
        import psycopg
        from psycopg.rows import dict_row

        with psycopg.connect(self.dsn, row_factory=dict_row) as conn:
            conn.execute("SET TRANSACTION READ ONLY")
            _require(conn.execute("SHOW transaction_read_only").fetchone()["transaction_read_only"] == "on",
                     "read only required")
            conn.execute("SELECT set_config('inv.tenant_id', %s, true)", (self.tenant,))
            yield conn

    def health(self):
        data = _read_json(self.folder / "health.json")
        memory = _read_json(self.folder / "pc5.json")
        now = datetime.now(timezone.utc)
        for observation in (data, memory):
            _require(observation["runId"] == self.manifest["runId"]
                     and _time(observation["observedAt"]) <= now < _time(observation["validUntil"]),
                     "stale observation")
        wal = data["pitr"]
        _require(wal["state"] == "on" and wal["alarms"] == []
                 and wal["dataDiskFreeBytes"] >= wal["dataDiskFloorBytes"], "WAL alarm")
        require_time = _time(wal["at"])
        _require(_time(data["observedAt"]) <= require_time <= now
                 and type(wal["missingAfterBackup"]) is int and wal["missingAfterBackup"] == 0
                 and wal["lastArchived"] and wal["newestBackup"], "WAL continuity unknown")
        self.wal = wal
        values = dict(data, pc3DiskFreeBytes=wal["dataDiskFreeBytes"],
                      pc3WalFreeBytes=wal["archiveDiskFreeBytes"], walHealthy=True,
                      pc5MemoryFreeMiB=memory["pc5MemoryFreeMiB"],
                      pc5MemoryBelow512Seconds=memory["pc5MemoryBelow512Seconds"])
        _health(self.manifest, values, inventory=True)
        _require(not values["quiet24h"]["active"], "quiet observation active")

    def idle(self):
        with self.reader() as conn:
            registered = conn.execute(
                "SELECT node_id FROM inv.nodes WHERE tenant_id=%s AND node_id=ANY(%s)",
                (self.tenant, list(self.nodes.values()))).fetchall()
            _require({row["node_id"] for row in registered} == set(self.nodes.values()), "tenant differs")
            node_work_preflight.check_pending_work(conn, self.tenant, list(self.nodes.values()))
            _require(not conn.execute(
                """SELECT 1 FROM inv.runs WHERE tenant_id=%s
                   AND state NOT IN ('succeeded','failed','cancelled') LIMIT 1""",
                (self.tenant,)).fetchone(), "active work")

    def preflight(self):
        head, tree = checkout()
        _require(head == self.manifest["sourceSha"], "different commit")
        self.health()
        images = check_release(release.inspect(release._manifest(self.folder / "release.json")), self.manifest)
        observed = lab.five_node_lab_dry_run(self.inventory, self.dsn)
        _require(observed["allFiveSmokeReady"] is True and observed["timedWaveReady"] is True
                 and set(observed["timedWaveNodeIds"]) == set(self.workers), "five nodes not ready")
        self.idle()
        base = self.wal["newestBackup"]
        with self.reader() as conn:
            rows = conn.execute(
                """SELECT completed_at FROM public.backup_records
                   WHERE tenant_id=%s AND kind='base' AND verified AND NOT off_site
                   AND completed_at <= now() AND retention_until > now()
                   AND started_at=%s AND byte_size=%s AND byte_size>0""",
                (self.tenant, _time(base["startedAt"]), base["encryptedBytes"])).fetchall()
        _require(len(rows) == 1, "verified retained backup unavailable")
        completed = rows[0]["completed_at"]
        self.backup = dict(completedAt=completed.isoformat(), freshnessLimitSeconds=None,
                           ageSeconds=(datetime.now(timezone.utc) - completed).total_seconds(), missingAfterBackup=0)
        return tree, images

    def events(self, run_ids):
        with self.reader() as conn:
            rows = conn.execute(
                """SELECT o.run_id, o.payload FROM inv.outbox o
                   JOIN inv.runs r USING(tenant_id,run_id)
                   WHERE o.tenant_id=%s AND r.project_id=%s AND o.run_id=ANY(%s)
                   AND o.event_type='inv.run.placement_reserved'""",
                (self.tenant, self.project, run_ids)).fetchall()
        _require(len(rows) == len(run_ids), "missing or ambiguous reservation")
        return {row["run_id"]: row["payload"] for row in rows}

    def unused(self, keys):
        with self.reader() as conn:
            _require(not conn.execute(
                """SELECT 1 FROM inv.idempotency WHERE tenant_id=%s AND project_id=%s
                   AND operation='model.run.prepare' AND key=ANY(%s) LIMIT 1""",
                (self.tenant, self.project, keys)).fetchone(), "run ID already used")

    def lookup(self, key):
        with self.reader() as conn:
            row = conn.execute(
                """SELECT response FROM inv.idempotency WHERE tenant_id=%s AND project_id=%s
                   AND operation='model.run.prepare' AND key=%s""",
                (self.tenant, self.project, key)).fetchone()
        return row and row["response"]
