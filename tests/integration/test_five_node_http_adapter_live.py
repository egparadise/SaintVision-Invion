from __future__ import annotations

from datetime import datetime, timedelta, timezone
import base64
import hashlib
import json
import os
from pathlib import Path
import socket
import subprocess
import threading
import time
from uuid import uuid4

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
import psycopg
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb
import pytest
import uvicorn

from inv.app import create_app
from inv.ids import new_id
from inv.leases import Allocation, lock_run
from inv.node_execution import NodeReceiptStore
from inv.results import ResultStore
from inv.runs import RunStore
from inv.tooling import ToolGateway
from inv.outcomes import NO_TRACE, evidence_trace
from tools.collect_release_slo_denominators import collect
from tools.five_node_http_adapter import ApprovedHttpAdapter, validate_gateway_record
from test_approvals import approval, challenge, decide, dispatch, request  # noqa: F401
from test_control_api import api  # noqa: F401
from test_snapshots import published, storage  # noqa: F401
from test_tool_admission import claim, gateway  # noqa: F401

pytestmark = pytest.mark.postgres
SOURCE = os.environ.get("FIVE_NODE_PRODUCT_SHA") or subprocess.check_output(
    ["git", "rev-parse", "HEAD"], text=True,
).strip()


class LiveServer:
    def __init__(self, app):
        self.app = app
        self.port = self.free_port()
        self.server = None
        self.thread = None

    @staticmethod
    def free_port():
        with socket.socket() as sock:
            sock.bind(("127.0.0.1", 0))
            return sock.getsockname()[1]

    @property
    def origin(self):
        return f"http://127.0.0.1:{self.port}"

    def start(self):
        config = uvicorn.Config(self.app, host="127.0.0.1", port=self.port,
                                log_level="critical", lifespan="off")
        self.server = uvicorn.Server(config)
        self.thread = threading.Thread(target=self.server.run, daemon=True)
        self.thread.start()
        deadline = time.monotonic() + 15
        while not self.server.started:
            if time.monotonic() >= deadline:
                raise RuntimeError("synthetic control server did not start")
            time.sleep(0.02)

    def stop(self):
        self.server.should_exit = True
        self.thread.join(15)
        if self.thread.is_alive():
            raise RuntimeError("synthetic control server did not stop")


def iso(value):
    return value.isoformat().replace("+00:00", "Z")


def test_one_synthetic_run_reaches_gateway_cancel_evidence_trace_and_collector_input(
    api, gateway, storage, tmp_path
):
    a = api
    live = LiveServer(create_app(a.e.db, a.jwt.auth, allowed_origins=["https://web.invalid"]))
    live.start()
    try:
        approval_payload = {"dataClass": "synthetic", "sourceSha": SOURCE,
                            "projectId": a.e.project, "tenantId": a.e.tenant,
                            "approvedBy": "github-synthetic", "approvedAt": "2020-01-01T00:00:00Z",
                            "expiresAt": "2099-01-01T00:00:00Z", "allowedBaseUrls": [live.origin]}
        approval_key = Ed25519PrivateKey.generate()
        canonical_approval = json.dumps(approval_payload, ensure_ascii=False, sort_keys=True,
                                        separators=(",", ":")).encode()
        approval_document = {"schemaVersion": "five-node-live-load-approval:1", "payload": approval_payload,
                             "signature": base64.b64encode(approval_key.sign(canonical_approval)).decode()}
        approval_path = tmp_path / "approval.json"
        approval_public_key = tmp_path / "approval.pub"
        approval_path.write_text(json.dumps(approval_document), encoding="utf-8")
        approval_public_key.write_bytes(approval_key.public_key().public_bytes_raw())
        client = ApprovedHttpAdapter(
            base_url=live.origin, project_id=a.e.project, tenant_id=a.e.tenant, source_sha=SOURCE,
            approval_path=approval_path, approval_public_key=approval_public_key,
            token_provider=lambda: a.jwt.token("requester"), timeout=2, retry_delay=0.05,
        )
        created_at_wall = datetime.now(timezone.utc)
        run = client.create_run(idempotency_key="github-create-once")
        assert client.create_run(idempotency_key="github-create-once") == run
        a.run = run
        for state in ("validated", "planned"):
            a.run = a.e.runs.transition(a.e.tenant, a.run["runId"], state,
                                        expected_version=a.run["version"])
        a.row = request(a, key="github-approval-request")
        for actor in ("alice", "bob"):
            a.row = decide(a, a.row, actor, challenge(a, a.row, actor),
                           key=f"github-decision:{actor}")
        a.command = dispatch(a, a.row, key="github-dispatch")
        a.run = a.e.runs.get(a.e.tenant, a.run["runId"])
        a.leases = a.e.leases.reserve(
            a.e.tenant, a.e.project, a.run["runId"],
            [Allocation(a.e.resource, 1), Allocation(a.memory, 1)],
            key="github-resources", ttl_seconds=60,
        )
        a.proofs = {row["leaseId"]: row["fencingToken"] for row in a.leases}
        a.claim = claim(a)
        assert a.claim.may_start
        a.run = a.e.runs.get(a.e.tenant, a.run["runId"])
        with a.e.db.transaction(a.e.tenant) as conn:
            locked = lock_run(conn, a.run["runId"], a.e.project)
            a.run = RunStore(a.e.db)._transition(conn, a.e.tenant, locked, "running", a.run["version"])
            conn.execute(
                """INSERT INTO inv.execution_attempts
                (tenant_id,project_id,run_id,node_id,command_id,attempt,proofs)
                VALUES(%s,%s,%s,%s,%s,%s,%s)""",
                (a.e.tenant, a.e.project, a.run["runId"], a.e.node, a.command["commandId"],
                 a.run["attempt"], Jsonb(a.proofs)),
            )
        with a.e.db.transaction(a.e.tenant) as conn:
            claim_row = conn.execute("SELECT * FROM inv.tool_claims WHERE command_id=%s",
                                     (a.command["commandId"],)).fetchone()
            run_trace = evidence_trace(conn, a.run["runId"])
        assert run_trace != NO_TRACE and run_trace in client.receipts[0]["traceparent"]
        output = json.dumps({"stdout": base64.b64encode(b"synthetic").decode(), "stderr": "", "truncated": False},
                            separators=(",", ":")).encode()
        object_id = published(a.e, storage, output)
        evidence_id = new_id("evd")
        envelope = {"evidenceId": evidence_id, "tenantId": a.e.tenant, "runId": a.run["runId"],
                    "traceId": run_trace, "result": "succeeded", "timestamp": iso(datetime.now(timezone.utc)),
                    "actorId": "github-synthetic", "action": "synthetic.cancel",
                    "policyDecisionId": str(claim_row["policy_decision_id"]),
                    "inputSha256": claim_row["action_digest"],
                    "outputSha256": hashlib.sha256(output).hexdigest()}
        ResultStore(a.e.db, storage.provider).prepare(
            a.e.tenant, a.e.project, a.run["runId"], a.command["commandId"], object_id, envelope,
            proofs=a.proofs,
        )
        cancelled = client.cancel(a.run["runId"], a.run["version"], idempotency_key="github-cancel-once")
        assert cancelled["state"] == "cancelled" and cancelled["resourceReleasePending"] is True

        allocations = []
        for lease in a.leases:
            with a.e.db.transaction(a.e.tenant) as conn:
                resource = conn.execute("SELECT kind FROM inv.resources WHERE resource_id=%s",
                                        (lease["resourceId"],)).fetchone()
            allocations.append({"nodeId": a.e.node, "kind": resource["kind"], "lease": lease})
        receipt = {
            "receiptId": str(uuid4()), "claimId": a.claim.claim["claimId"], "commandId": a.command["commandId"],
            "tenantId": a.e.tenant, "projectId": a.e.project, "runId": a.run["runId"], "nodeId": a.e.node,
            "recoveryEpoch": a.e.epoch, "planDigest": claim_row["plan_digest"], "containerId": "c" * 64,
            "stopped": True, "processStarted": True, "exitCode": -1, "reason": "cancelled",
            "output": {"data": base64.b64encode(output).decode(), "sizeBytes": len(output),
                       "sha256": hashlib.sha256(output).hexdigest()},
            "finishedAt": iso(datetime.now(timezone.utc)), "allocations": allocations,
        }
        NodeReceiptStore(a.e.db).record(a.node, receipt)
        with a.e.db.transaction(a.e.tenant) as conn:
            conn.execute("INSERT INTO inv.evidence(tenant_id,run_id,evidence_id,envelope) VALUES(%s,%s,%s,%s)",
                         (a.e.tenant, a.run["runId"], evidence_id, Jsonb(envelope)))
            conn.execute("""INSERT INTO inv.result_completions
                         (tenant_id,run_id,attempt,command_id,evidence_id) VALUES(%s,%s,%s,%s,%s)""",
                         (a.e.tenant, a.run["runId"], a.run["attempt"], a.command["commandId"], evidence_id))
        attempts = client.attempts(a.run["runId"])
        assert attempts["count"] == 1 and attempts["attempts"][0]["evidenceId"] == evidence_id
        assert attempts["attempts"][0]["nodeId"] == a.e.node
        assert client.result(a.run["runId"])["state"] == "cancelled"
        assert client.logs(a.run["runId"])["redacted"] is False
        assert client.artifacts(a.run["runId"])["count"] == 0

        live.stop()
        live.start()
        assert client.cancel(a.run["runId"], a.run["version"],
                             idempotency_key="github-cancel-once") == cancelled
        with a.e.db.transaction(a.e.tenant) as conn:
            assert conn.execute("SELECT count(*) AS n FROM inv.outbox WHERE run_id=%s "
                                "AND event_type='inv.run.cancel_requested'", (a.run["runId"],)).fetchone()["n"] == 1
        with psycopg.connect(a.e.owner, row_factory=dict_row) as conn:
            conn.execute("SELECT set_config('inv.tenant_id', %s, true)", (a.e.tenant,))
            views = {}
            for name in ("slo_runs", "slo_run_events", "slo_executions", "slo_cancellations"):
                views[name] = [dict(row) for row in conn.execute(f"SELECT * FROM inv.{name} WHERE run_id=%s",
                                                                  (a.run["runId"],)).fetchall()]
        run_view = views["slo_runs"][0]
        execution_view = views["slo_executions"][0]
        cancel_view = views["slo_cancellations"][0]
        assert execution_view["evidence_id"] == evidence_id
        assert cancel_view["resources_released_at"] is not None
        trace_id = run_view["trace_id"]
        assert trace_id and trace_id in client.receipts[0]["traceparent"]

        ended = time.time()
        gateway_record = validate_gateway_record({
            "schema": "portal-gateway-access:1", "endedAtEpoch": f"{ended:.3f}",
            "requestSeconds": "0.001", "requestId": "github-gateway-request", "traceId": trace_id,
            "traceOrigin": "gateway", "upstreamTraceId": trace_id, "method": "POST",
            "path": f"/v1/projects/{a.e.project}/runs", "status": "201", "upstreamStatus": "201",
            "upstreamSeconds": "0.001", "completion": "complete",
        })
        gateway_path = tmp_path / "gateway-access.jsonl"
        gateway_path.write_text(json.dumps(gateway_record) + "\n", encoding="utf-8")

        start = created_at_wall - timedelta(seconds=1)
        end = datetime.now(timezone.utc) + timedelta(seconds=1)
        deadline = end + timedelta(seconds=30)
        window = {"start": iso(start), "end": iso(end)}
        scope = {"commit": SOURCE, "tenantId": a.e.tenant, "route": f"/v1/projects/{a.e.project}/runs",
                 "window": window, "dataClass": "synthetic", "deviceId": a.e.node}
        targets = {
            "cancellations": [{"requestId": "github-gateway-request", "tenantId": a.e.tenant,
                               "route": scope["route"], "acceptedAt": iso(start)}],
            "evidenceEvents": [{"eventId": a.command["commandId"], "tenantId": a.e.tenant,
                                "route": scope["route"], "occurredAt": iso(start)}],
            "traces": [{"traceId": trace_id, "tenantId": a.e.tenant, "route": scope["route"],
                        "startedAt": iso(start), "requiredSegments": ["gateway", "run", "execution", "evidence"]}],
        }
        registration = {
            "schemaVersion": "release-slo-registration:2", "registrationId": "github-one-synthetic-run",
            "commit": SOURCE, "dataClass": "synthetic", "denominatorSelection": "all-eligible",
            "judgedMetrics": ["cancellation", "evidence", "trace"],
            "registeredAt": iso(start), "window": window, "arrivalDeadline": iso(deadline),
            "routes": [scope["route"]], "tenantIds": [a.e.tenant], "deviceIds": [a.e.node],
            "loadDeviceIds": [a.e.node], "excludedDeviceIds": [], "excludedDeviceReasons": {},
            "source": {"sourceId": "registration", "collectorId": "registration", "sourceFile": "registration.json"},
            "priorWindows": {"requestIds": [], "eventIds": [], "traceIds": [], "evidenceIds": []},
            "targets": targets,
        }
        occurrences = [{"kind": kind, "target": target, "dataClass": "synthetic", "deviceId": a.e.node}
                       for kind, values in targets.items() for target in values]
        records = {
            "occurrence": occurrences,
            "device": [{**scope, "status": "observed", "observedAt": iso(end)}],
            "cancellation": [{**scope, "requestId": "github-gateway-request", "status": "completed",
                              "actualStopAt": iso(start + timedelta(seconds=1)),
                              "resourcesReleasedAt": iso(start + timedelta(seconds=2)),
                              "clockSources": ["gateway", "node", "database"],
                              "clockMaxErrorSeconds": "0", "clockObservedAt": iso(end)}],
            "evidence": [{**scope, "eventId": a.command["commandId"], "status": "stored",
                          "evidenceId": evidence_id, "storedAt": iso(start + timedelta(seconds=3))}],
            "trace": [{**scope, "traceId": trace_id, "spanId": f"synthetic-{segment}", "segment": segment,
                       "status": "complete", "startedAt": iso(start), "endedAt": iso(start)}
                      for segment in ("gateway", "run", "execution", "evidence")],
        }
        ledgers = {name: {"ledgerId": name, "independent": True, "access": "read-only",
                          "sourceId": name, "collectorId": name, "sourceFile": name + ".json",
                          "ingestedAt": iso(end), "records": values}
                   for name, values in records.items()}
        observations = {
            "schemaVersion": "release-slo-observations:2", "registrationId": registration["registrationId"],
            "commit": SOURCE, "dataClass": "synthetic", "registeredAt": registration["registeredAt"],
            "judgedMetrics": registration["judgedMetrics"],
            "window": window, "arrivalDeadline": registration["arrivalDeadline"], "routes": registration["routes"],
            "tenantIds": registration["tenantIds"], "deviceIds": registration["deviceIds"],
            "loadDeviceIds": registration["loadDeviceIds"], "excludedDeviceIds": [],
            "excludedDeviceReasons": {},
            "ingestedAt": iso(end), "finalizedAt": iso(end), "revision": 1, "revisionChain": [],
            "ledgers": ledgers,
        }
        result = collect(registration, observations)
        assert result["status"] == "UNMEASURED"
        assert result["measurement"]["loadTest"]["fiveNodeLoadTest"] is False
        report = {"schemaVersion": "five-node-github-synthetic-smoke:1", "dataClass": "synthetic",
                  "status": "UNMEASURED", "fiveNodeLoadTest": False, "runCount": 1,
                  "productSha": SOURCE,
                  "collectorSha": os.environ.get("FIVE_NODE_COLLECTOR_SHA", SOURCE),
                  "connectorSha": os.environ.get("FIVE_NODE_CONNECTOR_SHA", SOURCE),
                  "createReplayCount": 1, "cancelAuditCount": 1, "restartCount": 1,
                  "evidenceLinked": True, "traceLinked": True, "collectorInput": True,
                  "unregisteredInvalidTraceRowCount": result["metrics"]["trace"]["unregisteredInvalidTraceRowCount"],
                  "observationAnomalies": result["observationAnomalies"],
                  "httpStats": client.stats}
        output = os.environ.get("FIVE_NODE_SMOKE_REPORT")
        if output:
            Path(output).write_text(json.dumps(report, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    finally:
        if live.server is not None and live.thread.is_alive():
            live.stop()
