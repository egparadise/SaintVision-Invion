"""Product admission and durable delivery for the disposable fleet's CPU probe."""
import base64
import json
from pathlib import Path
from uuid import uuid4

from inv.approvals import ApprovalStore, Principal
from inv.db import Database
from inv.dispatch import DeliveryWorker
from inv.ids import new_id
from inv.leases import LeaseStore
from inv.node_channels import NodeChannels
from inv.node_execution import DOMAIN
from inv.node_transport import NodeDelivery
from inv.object_store import LocalObjects
from inv.runs import RunStore
from inv.sandbox import SandboxProfile
from inv.tooling import NodePrincipal, ToolGateway
from inv.workspace_api import RestrictedWorkspaceRuntime


def database(request):
    credentials = Path(request["workspace"], "operator", "workload.dsn")
    return Database(credentials.read_text(), recovery_epoch=request["epoch"])


def verify_queued(key, envelope, command, workload, leases):
    payload = base64.b64decode(envelope["payload"], validate=True)
    from inv.renewals import START_DOMAIN
    domain = START_DOMAIN if workload["command"] == ["/probe", "renewal-continuity"] else DOMAIN
    key.public_key().verify(base64.b64decode(envelope["signature"], validate=True), domain + payload)
    data = json.loads(payload)
    launch = data["launch"]
    wanted = {item["leaseId"]: item for item in leases}
    actual = {item["lease"]["leaseId"]: item["lease"] for item in data["allocations"]}
    if (data["claim"]["commandId"] != command or launch["argv"] != workload["command"]
            or launch["imageDigest"] != workload["imageDigest"] or launch["timeoutSeconds"] != workload["timeoutSeconds"]
            or len(data["allocations"]) != len(leases) or actual != wanted
            or {item["kind"] for item in data["allocations"]} != {"cpu","memory"}):
        raise ValueError("queued command, launch or allocation differs")


def enqueue(request, slot, db, transport, key, mode):
    if mode not in {"output", "short-restart", "renewal-continuity"}:
        raise ValueError("unexpected workload mode")
    inventory = json.loads(Path(request["workspace"], "operator", "workload.json").read_bytes())
    tenant = request["tenant"]
    project = inventory["project"]
    node = NodePrincipal(tenant, request["nodes"][slot]["nodeId"])
    execution = request["execution"]
    profile = SandboxProfile(execution["profileVersion"], frozenset({execution["imageDigest"]}),
                             frozenset({execution["executable"]}), renewable=mode == "renewal-continuity")
    runtime = RestrictedWorkspaceRuntime(db, profile=profile, node=node, resources=inventory["resources"][slot],
                                         signing_key=key, policy_version="fixture-cpu:1", client=transport)
    requester = Principal(tenant, "fixture-cpu-requester")
    workload = dict(apiVersion="inv.saintvision.ai/v1alpha1", kind="Workload", workloadId=new_id("wld"),
                    tenantId=tenant, projectId=project, workspaceId=new_id("wsp"),
                    resources=dict(cpuMillis=500, memoryBytes=67108864, gpuCount=0, minVramBytes=0),
                    imageDigest=execution["imageDigest"], command=["/probe", mode], timeoutSeconds=30)
    store = RunStore(db)
    run = store.create(tenant, project)
    for phase in ("validated", "planned"):
        run = store.transition(tenant, run["runId"], phase, expected_version=run["version"])
    approvals = ApprovalStore(db)
    policy = runtime.policy(requester, workload, for_approval=True)
    approval = approvals.request(requester, run["runId"], workload, policy.decision,
                                 policy_version=policy.version, expected_version=run["version"], key=str(uuid4()))
    for name in ("one", "two"):
        voter = Principal(tenant, "fixture-cpu-" + name)
        nonce = approvals.challenge(voter, project, approval["approvalId"])["nonce"]
        approval = approvals.decide(voter, project, approval["approvalId"], "approve", nonce,
                                    action_digest=approval["actionDigest"], key=str(uuid4()))
    command = approvals.dispatch(requester, project, approval["approvalId"], workload, key=str(uuid4()))
    capabilities = runtime.observe()
    leases = LeaseStore(db).reserve(tenant, project, run["runId"], runtime.allocations(workload),
                                    key=command["commandId"], ttl_seconds=90)
    ToolGateway(db, profile).claim(node, command, workload, {l["leaseId"]: l["fencingToken"] for l in leases},
                                   policy=runtime.policy(requester, workload), runtime=capabilities, queue_signing_key=key)
    with db.transaction(tenant) as conn:
        row = conn.execute("SELECT envelope FROM inv.execution_deliveries WHERE command_id=%s AND phase='queued'",
                           (command["commandId"],)).fetchone()
    verify_queued(key, row["envelope"], command["commandId"], workload, leases)
    return command["commandId"], row["envelope"]


def deliver(request, command, transport):
    db = database(request)
    worker = DeliveryWorker(db, NodeDelivery(db, transport),
                            output_provider=LocalObjects(Path(request["workspace"], "cpu", "objects")))
    return worker.once(request["tenant"], command_id=command)


def observe(request, slot, envelope, transport):
    db = database(request)
    node = NodePrincipal(request["tenant"], request["nodes"][slot]["nodeId"])
    channel = NodeChannels(db).snapshot(node, observation_only=True)
    payload = json.loads(base64.b64decode(envelope["payload"], validate=True))
    if payload.get("protocol") == 2:
        from inv.node_transport import bound_receipt
        ref = dict(commandId=payload["claim"]["commandId"], claimId=payload["claim"]["claimId"],
                   instanceId=payload["instanceId"])
        report = transport.long_receipt(channel, ref)
        bound_receipt(report["receipt"], envelope)
        if report["instanceId"] != ref["instanceId"]:
            raise ValueError("invalid renewable completion")
        status = transport.long_status(channel, [ref])["items"][0]
        if status["state"] != "stopped" or any(status[k] != v for k, v in ref.items()):
            raise ValueError("renewable cleanup not confirmed")
        return dict(receipt=report["receipt"], cleanupPending=status["state"] != "stopped",
                    stopCause=report["stopCause"])
    return transport.exchange(channel, envelope, observation_only=True)


def require_terminal(request, command, receipt, state):
    if state not in ("failed", "succeeded"):
        raise ValueError("terminal run required")
    db = database(request)
    with db.transaction(request["tenant"]) as conn:
        row = conn.execute(
            "SELECT d.phase,r.state,s.envelope FROM inv.execution_deliveries d JOIN inv.runs r USING(tenant_id,run_id) "
            "JOIN inv.node_stop_receipts s USING(tenant_id,command_id) WHERE d.command_id=%s", (command,)).fetchone()
        if not row or (row["phase"], row["state"], row["envelope"]) != ("stopped", state, receipt):
            raise ValueError("physical receipt and terminal run differ")
