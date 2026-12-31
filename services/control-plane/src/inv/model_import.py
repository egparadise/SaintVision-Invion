"""Operator-only registration. No network operation runs inside a transaction."""

from dataclasses import asdict
import hashlib
from pathlib import Path
import tempfile
import time

from .approvals import ApprovalStore
from .business_auth import permission
from .db import BoundDatabase
from .errors import DomainError
from .leases import Allocation, LeaseStore, lock_run
from .model_commit import ModelManifestStore
from .model_import_catalog import catalogue, require
from .model_import_proof import fetch, verify_stop
from .model_locality import _capture
from .model_manifest import canonical
from .model_replica import (
    SignedModelVerifier, capture_replica_channels, recheck_replica_channels,
    replica_challenge, verify_replica_channels,
)
from .node_channels import ChannelProof
from .outcomes import Failure, derived_id, evidence_trace
from .runs import RunStore
from .state import TERMINAL

OP = "model.import.start"
READ = "model.import.read"


def digest(value):
    return hashlib.sha256(canonical(value)).hexdigest()


def proofs(plan):
    return {q["lease"]["leaseId"]: q["lease"]["fencingToken"] for q in plan["requests"]}


class ImportIncomplete(DomainError):
    def __init__(self, missing):
        self.recovery = {
            "status": "recovery_pending" if missing else "aborted_released",
            "missingReceipts": missing, "leasesRecovered": missing == 0,
            "nextAction": "repeat_original_key" if missing else "register_new_key",
        }
        super().__init__("MODEL-0005", "Import has unconfirmed reads" if missing else
                         "Import aborted. Check replica bytes and freshness before retrying")


class ModelImport:
    def __init__(self, database, engine, verifier, identity, project, model, version, key):
        require(isinstance(verifier, SignedModelVerifier), "Signed worker observations required")
        self.db, self.engine, self.verifier = database, engine, verifier
        self.user, self.expiry = identity.principal, identity.expires_at
        self.tenant, self.project = self.user.tenant_id, project
        self.model, self.version, self.key = model, version, key
        self.auth = ApprovalStore(database)
        self.scope = dict(model=model, version=version, nodes=sorted(verifier.roots))

    def _owner(self, conn):
        require(time.time() < self.expiry, "Current business token required")
        self.auth._grant(conn, self.project, self.user.subject_id, "can_request")
        return permission(conn, self.project, self.user.subject_id, "can_request", linked=True)["userId"]

    def _manifest(self):
        with self.db.transaction(self.tenant) as conn:
            owner = self._owner(conn)
        return catalogue(self.engine, self.tenant, owner, self.project,
                         list(self.verifier.roots.values()), self.model, self.version)

    def _existing(self, conn, *, lock=False):
        if lock:
            return self.auth._ledger(conn, self.user, self.project, OP, self.key, self.scope)
        row = conn.execute(
            "SELECT request_hash,response FROM inv.idempotency "
            "WHERE project_id=%s AND operation=%s AND key=%s",
            (self.project, OP, self.key),
        ).fetchone()
        if row:
            from .approvals import digest as request_hash
            require(row["request_hash"] == request_hash(dict(
                subject=self.user.subject_id, epoch=self.db.recovery_epoch, payload=self.scope,
            )), "Registration key belongs to another request")
            return row["response"]

    def _start(self, body):
        with self.db.transaction(self.tenant) as conn:
            self._owner(conn)
            prior = self._existing(conn, lock=True)
            if prior:
                return prior
            # Serialize only starts for this immutable model. A different key
            # must never hide unconfirmed physical work from a previous attempt.
            conn.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s,0))",
                         (digest([self.tenant, self.project, self.model, self.version]),))
            pending = conn.execute(
                """SELECT count(*) AS n FROM inv.idempotency i
                   JOIN inv.resource_leases l ON l.run_id=i.response->>'run'
                   WHERE i.project_id=%s AND i.operation=%s AND l.released_at IS NULL
                     AND i.response->'body'->>'modelId'=%s AND i.response->'body'->>'version'=%s""",
                (self.project, OP, self.model, self.version),
            ).fetchone()["n"]
            if pending:
                raise ImportIncomplete(pending)
            require(not conn.execute(
                "SELECT 1 FROM inv.model_manifests WHERE project_id=%s AND model_id=%s AND version=%s",
                (self.project, self.model, self.version),
            ).fetchone(), "Model version already registered under another key")
            bound = BoundDatabase(self.db, self.tenant, conn)
            runs = RunStore(bound)
            run = runs.create(self.tenant, self.project)
            rid = run["runId"]
            for state in ("validated", "planned"):
                run = runs.transition(self.tenant, rid, state, expected_version=run["version"])
            nodes = [r["nodeId"] for r in body["replicas"]]
            resources = conn.execute(
                """SELECT DISTINCT ON (node_id) node_id,resource_id FROM inv.resources
                   WHERE node_id=ANY(%s) AND kind='cpu' AND offered>0 ORDER BY node_id,resource_id""",
                (nodes,),
            ).fetchall()
            require(len(resources) == len(nodes), "Offered CPU required on every worker")
            leases = LeaseStore(bound).reserve(
                self.tenant, self.project, rid, [Allocation(r["resource_id"], 1) for r in resources],
                key="model-import:" + rid, ttl_seconds=300,
            )
            by_resource = {l["resourceId"]: l for l in leases}
            by_node = {r["node_id"]: by_resource[r["resource_id"]] for r in resources}
            for state in ("scheduled", "running"):
                run = runs.transition(self.tenant, rid, state, expected_version=run["version"],
                                      proofs={l["leaseId"]: l["fencingToken"] for l in leases})
            locations = _capture(conn, bound, self.user, self.project, body)
            channels = capture_replica_channels(conn, self.verifier, bound, locations)
            requests = [dict(attempt=run["attempt"], lease=by_node[c.node_id],
                             challenge=asdict(replica_challenge(c, self.project, rid, locations)))
                        for c in channels]
            plan = dict(run=rid, body=body, requests=requests, records={}, status="reading",
                        locations=[asdict(r) for r in locations])
            self.auth._ledger(conn, self.user, self.project, READ, rid, self.scope)
            self.auth._save(conn, self.project, READ, rid, {"keyHash": digest(self.key)})
            return self.auth._save(conn, self.project, OP, self.key, plan)

    def _check(self, plan):
        require(plan, "Completed registration required")
        if plan["status"] != "committed":
            raise ImportIncomplete(len(plan["requests"]) - len(plan["records"]))
        body = self._manifest()
        require(body == plan["body"], "Catalogue has changed")
        with self.db.transaction(self.tenant) as conn:
            rows = _capture(conn, self.db, self.user, self.project, body)
            channels = capture_replica_channels(conn, self.verifier, self.db, rows)
        self.verifier.verify(body, rows)
        verify_replica_channels(self.verifier, self.user, self.project, plan["run"], rows, channels)
        with self.db.transaction(self.tenant) as conn:
            bound = BoundDatabase(self.db, self.tenant, conn)
            self._owner(conn)
            current = ModelManifestStore(bound, self.verifier).get(
                self.user, self.project, self.model, self.version)
            require(current["manifest"] == body and current["manifestHash"] == digest(body)
                    and current["sourceRunId"] == plan["run"]
                    and rows == _capture(conn, bound, self.user, self.project, body),
                    "Committed model or replica differs")
            recheck_replica_channels(conn, channels)
        return dict(modelId=self.model, version=self.version, sourceRunId=plan["run"],
                    nodeIds=sorted(c.node_id for c in channels), manifestHash=digest(body), verified=True)

    def run(self, *, check=False):
        with self.db.transaction(self.tenant) as conn:
            self._owner(conn)
            plan = self._existing(conn)
        if check or (plan and plan["status"] == "committed"):
            return self._check(plan)
        if not plan:
            body = self._manifest()
            with self.db.transaction(self.tenant) as conn:
                rows = _capture(conn, self.db, self.user, self.project, body)
            self.verifier.verify(body, rows)
            plan = self._start(body)
        records = {}
        for request in plan["requests"]:
            node = request["challenge"]["channel"]["node_id"]
            if node in plan["records"]:
                continue
            try:
                record = fetch(self.verifier.client, request, close_only=plan["status"] != "reading")
                verify_stop(request, record)
                records[node] = record
            except (DomainError, OSError, ValueError):
                continue
        try:
            require(self._manifest() == plan["body"], "Catalogue has changed")
            finished = self._finish(records, publish=True)
        except DomainError:
            self._finish(records, publish=False)
            raise
        return self._check(finished)

    def _finish(self, records, *, publish):
        with self.db.transaction(self.tenant) as conn:
            plan = self._existing(conn, lock=True)
            if plan["status"] == "committed":
                return plan
            rid = plan["run"]
            bound = BoundDatabase(self.db, self.tenant, conn)
            run = lock_run(conn, rid, self.project)
            marker = conn.execute(
                "SELECT response FROM inv.idempotency WHERE project_id=%s AND operation=%s AND key=%s",
                (self.project, READ, rid),
            ).fetchone()
            require(marker and marker["response"] == {"keyHash": digest(self.key)},
                    "Dedicated import run required")
            for node, record in records.items():
                require(plan["records"].get(node, record) == record, "Conflicting stop receipt")
                plan["records"][node] = record
            stopped, channels = [], []
            healthy = (publish and plan["status"] == "reading" and run["state"] == "running"
                       and run["attempt"] == 1)
            for request in plan["requests"]:
                require(request["attempt"] == 1 and request["challenge"]["run_id"] == rid
                        and request["lease"]["runId"] == rid, "Import request scope changed")
                channel = ChannelProof(**request["challenge"]["channel"])
                channels.append(channel)
                record = plan["records"].get(channel.node_id)
                if not record:
                    healthy = False
                    continue
                receipt, valid = verify_stop(request, record)
                healthy &= valid
                stopped.append((request["lease"], channel.node_id, receipt))
            if healthy:
                self._owner(conn)
                rows = _capture(conn, bound, self.user, self.project, plan["body"])
                require([asdict(r) for r in rows] == plan["locations"], "Replica location changed")
                recheck_replica_channels(conn, channels)
                self._publish(bound, conn, run, plan)
                require(all(verify_stop(q, plan["records"][q["challenge"]["channel"]["node_id"]])[1]
                            for q in plan["requests"]), "Import sample expired during publication")
                plan["status"] = "committed"
            else:
                if run["state"] not in TERMINAL:
                    failure = Failure("failed", "model.import.read", self.user.subject_id,
                                      "model.import:" + rid, digest(plan["requests"]), digest(plan["records"]))
                    RunStore(bound).transition(self.tenant, rid, "failed",
                                              expected_version=run["version"], failure=failure)
                plan["status"] = "aborted"
            for lease, node, receipt in stopped:
                stored = conn.execute(
                    "SELECT stop_receipt FROM inv.resource_leases WHERE lease_id=%s AND run_id=%s FOR UPDATE",
                    (lease["leaseId"], rid),
                ).fetchone()
                require(stored and (stored["stop_receipt"] is None or str(stored["stop_receipt"]) == receipt),
                        "Conflicting lease receipt")
                LeaseStore(bound).release(self.tenant, lease["leaseId"], lease["fencingToken"],
                                          authenticated_node_id=node, stop_receipt=receipt)
            return self.auth._save(conn, self.project, OP, self.key, plan)

    def _publish(self, bound, conn, run, plan):
        rid, fences = plan["run"], proofs(plan)
        runs = RunStore(bound)
        verifying = runs.transition(self.tenant, rid, "verifying", expected_version=run["version"],
                                    proofs=fences)
        result = ModelManifestStore(bound, self.verifier).commit(
            self.user, self.project, rid, plan["body"], fences, key="model-import:" + rid)
        artifact = canonical(dict(manifestHash=result["manifestHash"], records=plan["records"]))
        evidence = dict(
            evidenceId=derived_id("model.import:" + rid), runId=rid, tenantId=self.tenant,
            traceId=evidence_trace(conn, rid), actorId=self.user.subject_id,
            timestamp=conn.execute("SELECT clock_timestamp() AS t").fetchone()["t"].isoformat(),
            action="model.import.read", policyDecisionId="model.import:" + rid,
            inputSha256=digest(plan["requests"]), outputSha256=hashlib.sha256(artifact).hexdigest(),
            result="succeeded",
        )
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "signed-reads.json"
            path.write_bytes(artifact)
            runs.complete(self.tenant, rid, expected_version=verifying["version"],
                          evidence=evidence, artifact_path=path, expected_size=len(artifact), proofs=fences)
