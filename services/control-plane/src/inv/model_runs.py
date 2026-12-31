"""Manual local model runs. All external reads precede the atomic write."""
from decimal import Decimal

from .approvals import ApprovalStore
from .contracts import validate_contract
from .db import BoundDatabase
from .errors import DomainError
from .model_locality import _capture
from .model_manifest import rejected
from .model_view import _validate_identity
from .model_runtime import ModelRuntimeStore, bound_input, manifest
from .observation import NodeObservation
from .scheduler import Request
from .runs import RunStore
from .tooling import ToolGateway


class ModelRuns:
    def __init__(self, retry, workspace):
        self.retry, self.workspace = retry, workspace
        self.db, self.auth = retry.db, retry.auth
        self.verifier = retry.locality.verifier

    def _prior(self, conn, principal, project, op, key, payload):
        self.auth._grant(conn, project, principal.subject_id, "can_request")
        return self.auth._ledger(conn, principal, project, op, key, payload)

    def _read(self, principal, project, model, version, node):
        frozen = {}
        observed = self.retry.locality.observe(
            principal, project, model, version, frozen_by_node=frozen
        )
        if node and node not in observed.verified_nodes:
            rejected()
        return observed, frozen

    def eligibility(self, principal, project, parent, node):
        validate_contract("RunId", parent)
        if node is not None:
            validate_contract("NodeId", node)
        try:
            with self.db.transaction(principal.tenant_id) as conn:
                self.auth._grant(conn, project, principal.subject_id, "can_request")
                binding = self.retry._scope(conn, principal, project, parent)[3]
            if node:
                self.workspace.runtime.for_workload({"targetNodeId": node})
            self._read(principal, project, binding["model_id"], binding["model_version"], node)
        except DomainError as exc:
            if exc.code.startswith("AUTH-") or exc.code == "RES-0004":
                raise
            return {"eligible": False, "reason": exc.code}
        return {"eligible": True, "reason": None}

    def prepare(self, principal, project, data, key):
        op = "model.run.prepare"
        if not isinstance(data, dict) or set(data) - {"nodeIds", "registryVersionId"} not in (
            {"modelId", "modelVersion", "workload"}, {"parentRunId", "workload"}
        ):
            raise DomainError("VAL-0003", "Model or failed parent required", 422)
        workload = data["workload"]
        validate_contract("WorkloadSpec", workload)
        node = workload.get("targetNodeId")
        if "targetNodeId" in workload and "nodeIds" in data:
            raise DomainError("VAL-0003", "Specify one target or a candidate pool", 422)
        root = self.workspace.runtime
        nodes = data.get("nodeIds", [node] if node else [root.node.node_id, *root.destinations])
        if not isinstance(nodes, list) or not 1 <= len(nodes) <= 32:
            raise DomainError("VAL-0003", "Bounded model node pool required", 422)
        for candidate in nodes:
            validate_contract("NodeId", candidate)
        if len(set(nodes)) != len(nodes):
            raise DomainError("VAL-0003", "Unique nodes required", 422)
        if workload["projectId"] != project or workload["tenantId"] != principal.tenant_id:
            raise DomainError("AUTH-0011", "Model scope differs", 403)
        parent = data.get("parentRunId")
        if "parentRunId" in data:
            validate_contract("RunId", parent)
        elif not all(isinstance(data[k], str) and 0 < len(data[k]) <= 200
                     and chr(0) not in data[k] for k in ("modelId", "modelVersion")):
            raise DomainError("VAL-0003", "Model identity required", 422)
        with self.db.transaction(principal.tenant_id) as conn:
            prior = self._prior(conn, principal, project, op, key, data)
            if prior is not None:
                return prior
            if parent:
                captured = self.retry._scope(conn, principal, project, parent)
                model, version = captured[3]["model_id"], captured[3]["model_version"]
            else:
                model, version = data["modelId"], data["modelVersion"]
                _validate_identity(model, version)
            targets = {}
            for candidate in sorted(nodes):
                runtime = root.for_workload({"targetNodeId": candidate})
                self.workspace._node_membership(conn, project, runtime=runtime)
                runtime.policy(principal, workload, for_approval=True)
                targets[candidate] = runtime
        observed, verified = self._read(principal, project, model, version, node)
        pool = sorted(set(targets).intersection(observed.verified_nodes))
        if not pool:
            rejected()
        for candidate in pool:
            runtime = targets[candidate]
            NodeObservation(self.db, runtime.client).poll_resources(runtime.node)
        resources = workload["resources"]
        request = Request(resources["cpuMillis"], resources["memoryBytes"],
                          required_bytes=observed.total_bytes, max_host_load=Decimal(1))
        with self.db.transaction(principal.tenant_id) as conn:
            prior = self._prior(conn, principal, project, op, key, data)
            if prior is not None:
                return prior
            args = (request, "local:" + key, "model-local:1", pool, 300, observed)
            if parent:
                if self.retry._scope(conn, principal, project, parent) != captured:
                    raise DomainError("MODEL-0007", "Parent authority changed", 409)
                child = self.retry._reserve(conn, principal, project, captured, parent, *args)
                run, reservation = child["run"], child["reservation"]
            else:
                run, reservation = self.retry.reserve_run(conn, principal, project, *args)
            node = reservation["placement"]["nodeId"]
            runtime = targets[node]
            bound = BoundDatabase(self.db, principal.tenant_id, conn)
            proofs = {r["leaseId"]: r["fencingToken"] for r in reservation["leases"]}
            run_id = run["runId"]
            frozen = ModelRuntimeStore(bound, self.verifier).prepare(
                principal, project, run_id, workload, proofs, key=run_id, _verified=verified[node],
                registry_version_id=data.get("registryVersionId")
            )["workload"]
            policy = runtime.policy(principal, frozen, for_approval=True)
            approval = ApprovalStore(bound).request(
                principal, run_id, frozen, policy.decision, policy_version=policy.version,
                expected_version=run["version"], key=run_id
            )
            run = RunStore(bound).get(principal.tenant_id, run_id)
            result = dict(run=run, approval=approval, generation=captured[2] if parent else 1,
                          nodeId=node, snapshotId=reservation["placement"]["snapshotId"],
                          leases=reservation["leases"])
            return self.auth._save(conn, project, op, key, result)

    def enqueue(self, principal, project, run_id, data, key):
        validate_contract("RunId", run_id)
        if not isinstance(data, dict) or set(data) != {"approvalId"}:
            raise DomainError("VAL-0003", "Model approval required", 422)
        approval = data["approvalId"]
        validate_contract("ApprovalId", approval)
        op, payload = "model.run.enqueue", dict(runId=run_id, approvalId=approval)
        with self.db.transaction(principal.tenant_id) as conn:
            prior = self._prior(conn, principal, project, op, key, payload)
            if prior is not None:
                return prior
            row = conn.execute(
                """SELECT m.workload FROM inv.model_runtime_inputs m
                   JOIN inv.approval_requests a USING(project_id,run_id,requester_id)
                   WHERE m.project_id=%s AND m.run_id=%s AND m.requester_id=%s
                     AND a.approval_id=%s AND a.required_approvals=2""",
                (project, run_id, principal.subject_id, approval)
            ).fetchone()
            if not row:
                raise DomainError("AUTH-0011", "Model approval scope differs", 403)
            workload = row["workload"]
            binding = bound_input(conn, project, run_id)
            body = manifest(conn, binding)
            runtime = self.workspace.runtime.for_workload(workload)
            self.workspace._node_membership(conn, project, runtime=runtime)
        capabilities = runtime.observe()
        policy = runtime.policy(principal, workload)
        with self.db.transaction(principal.tenant_id) as conn:
            locations = _capture(conn, self.db, principal, project, body)
        self.verifier.verify(body, locations)
        proofs = {r["leaseId"]: r["fencingToken"] for r in binding["input"]["leases"]}
        with self.db.transaction(principal.tenant_id) as conn:
            prior = self._prior(conn, principal, project, op, key, payload)
            if prior is not None:
                return prior
            bound = BoundDatabase(self.db, principal.tenant_id, conn)
            command = ApprovalStore(bound).dispatch(principal, project, approval, workload,
                                                     key="model:" + run_id)
            ToolGateway(bound, runtime.profile).claim(
                runtime.node, command, workload, proofs, policy=policy,
                runtime=capabilities, queue_signing_key=runtime.signing_key
            )
            result = dict(runId=run_id, commandId=command["commandId"], accepted=True)
            return self.auth._save(conn, project, op, key, result)
