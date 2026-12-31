"""Real PostgreSQL authority and concurrency checks for Card 232."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from threading import Lock
from time import monotonic

import psycopg
import pytest

from inv.approvals import ApprovalStore, Principal
from inv.build_execution import BuildExecutionResult, BuildExecutionService, PRODUCT_ENABLE_SETTING
from inv.build_execution_worker import BuildExecutionIntentQueue, BuildExecutionWorker
from inv.build_governance import canonical_build_action
from inv.build_product_runtime import (
    ADMITTED_EVENT,
    BuildExecutionAdmissionStore,
    BuildProductRuntime,
    TrustedBuildAdmissionEntry,
)
from inv.buildkit_transport import NodeAgentReceipts
from inv.errors import DomainError
from inv.ids import new_id
from inv.node_channels import NodeChannels, node_uri, provision_channel, revoke_channel
from inv.policy import action_digest
from inv.tooling import NodePrincipal
from pki_support import authority, issue

pytestmark = pytest.mark.postgres
ULID = "01M3PTP800EEMWMDYKEZZ3CWNP"


def _timestamp(value):
    return value.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")


def _authority(env, *, grant=True, node_id=None):
    run = env.runs.create(env.tenant, env.project)
    run = env.runs.transition(env.tenant, run["runId"], "validated", expected_version=1)
    run = env.runs.transition(env.tenant, run["runId"], "planned", expected_version=2)
    subject = "oidc:build-product-operator"
    approver = "oidc:build-product-approver"
    lease_id = new_id("lse")
    resource_id = new_id("res")
    expires = datetime.now(timezone.utc) + timedelta(minutes=4)
    policy_expires = expires + timedelta(minutes=1)
    selected_node = node_id or env.node
    with psycopg.connect(env.owner) as conn:
        # A large fairness fixture creates hundreds of independently valid
        # admissions. Keep its authority observation current while building
        # the fixture; staleness is injected only after every admission is
        # durably recorded against the original resource identity.
        conn.execute(
            """UPDATE inv.nodes SET heartbeat_at=clock_timestamp()
            WHERE tenant_id=%s AND node_id=%s""",
            (env.tenant, selected_node),
        )
        # A build is accepted only for a Node whose channel is open.
        conn.execute(
            """INSERT INTO inv.node_channels(
            tenant_id,node_id,recovery_epoch,version,endpoint,certificate_sha256,
            certificate_not_after,enabled
            ) VALUES (%s,%s,%s,1,'https://node.invalid:8443',%s,
                      clock_timestamp()+interval '1 day',true)
            ON CONFLICT (tenant_id,node_id) DO NOTHING""",
            (env.tenant, selected_node, env.epoch, "c" * 64),
        )
        if grant:
            conn.execute(
                """INSERT INTO inv.project_grants(
                tenant_id,project_id,subject_id,can_request,can_approve,enabled
                ) VALUES (%s,%s,%s,true,false,true) ON CONFLICT DO NOTHING""",
                (env.tenant, env.project, subject),
            )
            conn.execute(
                """INSERT INTO inv.project_grants(
                tenant_id,project_id,subject_id,can_request,can_approve,enabled
                ) VALUES (%s,%s,%s,false,true,true) ON CONFLICT DO NOTHING""",
                (env.tenant, env.project, approver),
            )
        conn.execute(
            "INSERT INTO inv.resources VALUES (%s,%s,%s,'cpu',10,10)",
            (env.tenant, resource_id, selected_node),
        )
        conn.execute(
            """INSERT INTO inv.resource_leases(
            tenant_id,project_id,run_id,resource_id,lease_id,amount,
            fencing_token,expires_at,recovery_epoch
            ) VALUES (%s,%s,%s,%s,%s,1,7,%s,%s)""",
            (env.tenant, env.project, run["runId"], resource_id, lease_id, expires, env.epoch),
        )
    request = {
        "apiVersion": "inv.saintvision.ai/v1alpha1",
        "kind": "BuildRequest",
        "tenantId": env.tenant,
        "projectId": env.project,
        "workspaceId": f"wsp_{ULID}",
        "sourceCommitSha": "a" * 40,
        "sourceTreeSha": "b" * 40,
        "contextPath": "services/worker",
        "dockerfilePath": "services/worker/Dockerfile",
        "targetPlatform": "linux/amd64",
        "targetStage": "runtime",
        "networkPolicyId": "none",
        "cachePolicyId": "cachepol_s08-default",
        "secretRefIds": [],
        "timeoutSeconds": 300,
    }
    decision = {
        "decisionId": f"policy-s08-{new_id('run')}",
        "tenantId": env.tenant,
        "projectId": env.project,
        "subjectId": subject,
        "effect": "require_approval",
        "riskLevel": "L1",
        "actionDigest": action_digest(canonical_build_action(request)),
        "expiresAt": _timestamp(policy_expires),
        "requiredApprovals": 1,
        "approvedBy": [],
    }
    plan = {
        "apiVersion": "inv.saintvision.ai/v1alpha1",
        "kind": "BuildPlan",
        "tenantId": env.tenant,
        "projectId": env.project,
        "workspaceId": request["workspaceId"],
        "traceId": "1" * 32,
        "requestDigest": action_digest(request),
        "actionDigest": decision["actionDigest"],
        "policyDecisionId": decision["decisionId"],
        "policyVersion": "s08-build-v1",
        "policyExpiresAt": decision["expiresAt"],
        "buildSessionId": "7f4a1c62-9d1e-4a3b-8c55-0f21aa9b4e10",
        "builderInstanceId": "builder-rootless-01",
        "builderProfileId": "buildkit-rootless-v1",
        "builderObservationDigest": "c" * 64,
        "recoveryEpoch": 7,
        "rootless": True,
        "privileged": False,
        "hostAccess": False,
        "networkMode": "none",
        "networkPolicyId": "none",
        "egressAllowlistDigest": "0" * 64,
        "devices": [],
        "binds": [],
        "budget": {"cpuMillis": 2000, "memoryBytes": 1024**3, "storageBytes": 1024**3},
        "lease": {
            "leaseId": lease_id,
            "resourceId": resource_id,
            "fencingToken": f"{env.epoch}:7",
            "expiresAt": _timestamp(expires),
        },
        "cacheNamespaceDigest": "d" * 64,
        "secretRefsDigest": "e" * 64,
        "resolvedBaseImageDigests": ["sha256:" + "f" * 64],
    }
    return (
        Principal(env.tenant, subject),
        Principal(env.tenant, approver),
        run,
        request,
        plan,
        decision,
    )


def _approved_build(env, *, grant=True, node_id=None):
    principal, approver, run, request, plan, decision = _authority(
        env, grant=grant, node_id=node_id
    )
    evidence_id = new_id("evd")
    approvals = ApprovalStore(env.db)
    row = approvals.request(
        principal,
        run["runId"],
        request,
        decision,
        policy_version="s08-build-v1",
        expected_version=run["version"],
        key="build-request:" + run["runId"],
    )
    challenge = approvals.challenge(approver, env.project, row["approvalId"])
    row = approvals.decide(
        approver,
        env.project,
        row["approvalId"],
        "approve",
        challenge["nonce"],
        action_digest=row["actionDigest"],
        key="build-decision:" + run["runId"],
    )
    assert row["status"] == "approved"
    return principal, approver, run, request, plan, decision, row, evidence_id


def _record(env, *, grant=True, node_id=None):
    principal, approver, run, request, plan, decision, row, evidence_id = _approved_build(
        env, grant=grant, node_id=node_id
    )
    approvals = ApprovalStore(env.db)
    approvals.dispatch(
        principal,
        env.project,
        row["approvalId"],
        request,
        key="build-dispatch:" + run["runId"],
        build_plan=plan,
        build_evidence_id=evidence_id,
    )
    approved_decision = {**decision, "approvedBy": [approver.subject_id]}
    return TrustedBuildAdmissionEntry(env.db).record_committed(
        principal,
        request,
        plan,
        approved_decision,
        policy_version="s08-build-v1",
        run_id=run["runId"],
        evidence_id=evidence_id,
    )


def test_uncommitted_or_merely_approved_decision_cannot_create_admission(env):
    principal, approver, run, request, plan, decision = _authority(env)
    uncommitted_run_id = run["runId"]
    approved_decision = {**decision, "approvedBy": [approver.subject_id]}
    with pytest.raises(DomainError) as missing:
        TrustedBuildAdmissionEntry(env.db).record_committed(
            principal,
            request,
            plan,
            approved_decision,
            policy_version="s08-build-v1",
            run_id=run["runId"],
            evidence_id=new_id("evd"),
        )
    assert missing.value.code == "AUTH-0031"

    principal, approver, run, request, plan, decision, _row, evidence_id = _approved_build(
        env, grant=False
    )
    approved_run_id = run["runId"]
    with pytest.raises(DomainError) as not_dispatched:
        TrustedBuildAdmissionEntry(env.db).record_committed(
            principal,
            request,
            plan,
            {**decision, "approvedBy": [approver.subject_id]},
            policy_version="s08-build-v1",
            run_id=run["runId"],
            evidence_id=evidence_id,
        )
    assert not_dispatched.value.code == "AUTH-0032"
    with psycopg.connect(env.owner) as conn:
        assert conn.execute(
            """SELECT count(*) FROM inv.build_execution_admissions
            WHERE run_id = ANY(%s)""",
            ([uncommitted_run_id, approved_run_id],),
        ).fetchone()[0] == 0


def test_build_dispatch_rejects_foreign_tenant_plan_and_rolls_back(env):
    principal, _approver, run, request, plan, _decision, row, evidence_id = _approved_build(env)
    plan["tenantId"] = env.other
    with pytest.raises(DomainError) as caught:
        ApprovalStore(env.db).dispatch(
            principal,
            env.project,
            row["approvalId"],
            request,
            key="foreign-plan:" + run["runId"],
            build_plan=plan,
            build_evidence_id=evidence_id,
        )
    assert caught.value.code == "VERIFY-0002"
    with psycopg.connect(env.owner) as conn:
        assert conn.execute(
            "SELECT count(*) FROM inv.build_execution_admissions WHERE run_id=%s",
            (run["runId"],),
        ).fetchone()[0] == 0
        assert conn.execute(
            "SELECT status FROM inv.approval_requests WHERE approval_id=%s", (row["approvalId"],)
        ).fetchone()[0] == "approved"


def _records_on_stale_node(env, count):
    admissions = [_record(env, grant=index == 0) for index in range(count)]
    with psycopg.connect(env.owner) as conn:
        conn.execute(
            """UPDATE inv.nodes SET heartbeat_at=clock_timestamp()-interval '1 hour'
            WHERE tenant_id=%s AND node_id=%s""",
            (env.tenant, env.node),
        )
    return admissions


def _new_healthy_node(env):
    node_id = new_id("nod")
    with psycopg.connect(env.owner) as conn:
        conn.execute(
            """INSERT INTO inv.nodes(
            tenant_id,node_id,status,recovery_epoch,clock_skew_seconds
            ) VALUES (%s,%s,'online',%s,0)""",
            (env.tenant, node_id, env.epoch),
        )
    return node_id


def test_committed_admission_promotes_atomically_and_is_tenant_isolated(env):
    admission = _record(env)
    store = BuildExecutionAdmissionStore(env.db)
    replay = store.record(
        Principal(admission.tenant_id, admission.actor_id),
        admission.request,
        admission.plan,
        admission.decision,
        policy_version=admission.policy_version,
        run_id=admission.run_id,
        evidence_id=admission.evidence_id,
    )
    assert replay == admission
    with pytest.raises(DomainError) as caught:
        store.record(
            Principal(admission.tenant_id, admission.actor_id),
            admission.request,
            admission.plan,
            admission.decision,
            policy_version=admission.policy_version,
            run_id=admission.run_id,
            evidence_id=new_id("evd"),
        )
    assert caught.value.code == "IDEM-0001"
    promoted = store.promote_next(env.tenant)
    assert promoted == admission
    assert store.promote_next(env.tenant) is None
    assert store.promote_next(env.other) is None
    with psycopg.connect(env.owner) as conn:
        assert (
            conn.execute(
                """SELECT count(*) FROM inv.outbox
            WHERE run_id=%s AND event_type='inv.build.admission_recorded'""",
                (admission.run_id,),
            ).fetchone()[0]
            == 1
        )
        authority = conn.execute(
            """SELECT status,request_sha256,
            encode(sha256(convert_to(request::text,'UTF8')),'hex')
            FROM inv.build_execution_admissions WHERE run_id=%s""",
            (admission.run_id,),
        ).fetchone()
        intent = conn.execute(
            "SELECT status,request,plan,decision FROM inv.build_execution_intents WHERE run_id=%s",
            (admission.run_id,),
        ).fetchone()
        audits = conn.execute(
            """SELECT payload FROM inv.outbox
            WHERE run_id=%s AND event_type='inv.build.intent_enqueued'""",
            (admission.run_id,),
        ).fetchall()
    assert authority[0] == "promoted"
    assert authority[1] == authority[2]
    assert intent == ("pending", admission.request, admission.plan, admission.decision)
    assert len(audits) == 1
    assert set(audits[0][0]) == {"projectId", "runId", "decisionId", "evidenceId"}


def test_committed_admission_rejects_forged_approved_by_without_changing_receipt(env):
    principal, approver, run, request, plan, decision, row, evidence_id = _approved_build(env)
    ApprovalStore(env.db).dispatch(
        principal,
        env.project,
        row["approvalId"],
        request,
        key="build-dispatch:" + run["runId"],
        build_plan=plan,
        build_evidence_id=evidence_id,
    )
    actual_approvers = [approver.subject_id]
    forged_variants = [
        [principal.subject_id],
        ["oidc:ghost-approver"],
        [],
        sorted([approver.subject_id, "oidc:ghost-approver"]),
    ]
    entry = TrustedBuildAdmissionEntry(env.db)
    for forged in forged_variants:
        with pytest.raises(DomainError) as caught:
            entry.record_committed(
                principal,
                request,
                plan,
                {**decision, "approvedBy": forged},
                policy_version="s08-build-v1",
                run_id=run["runId"],
                evidence_id=evidence_id,
            )
        assert caught.value.code == "AUTH-0032"

    with psycopg.connect(env.owner) as conn:
        stored = conn.execute(
            "SELECT decision FROM inv.build_execution_admissions WHERE run_id=%s",
            (run["runId"],),
        ).fetchall()
        admitted_events = conn.execute(
            "SELECT count(*) FROM inv.outbox WHERE run_id=%s AND event_type=%s",
            (run["runId"], ADMITTED_EVENT),
        ).fetchone()[0]
    assert len(stored) == 1
    assert stored[0][0]["approvedBy"] == actual_approvers
    assert admitted_events == 1


def test_missing_project_permission_records_no_admission(env):
    principal, _approver, run, request, _plan, decision = _authority(env, grant=False)
    with pytest.raises(DomainError) as caught:
        ApprovalStore(env.db).request(
            principal,
            run["runId"],
            request,
            decision,
            policy_version="s08-build-v1",
            expected_version=run["version"],
            key="missing-permission:" + run["runId"],
        )
    assert caught.value.code == "AUTH-0030"
    with psycopg.connect(env.owner) as conn:
        assert (
            conn.execute(
                "SELECT count(*) FROM inv.build_execution_admissions WHERE run_id=%s",
                (run["runId"],),
            ).fetchone()[0]
            == 0
        )


def test_two_product_loops_promote_and_dispatch_exactly_once(env):
    admission = _record(env)
    calls = []
    mutex = Lock()

    class Service:
        def execute(self, *args, **kwargs):
            with mutex:
                calls.append((args, kwargs))
            return BuildExecutionResult(new_id("evd"), "a" * 64, True, True)

    def tick(_):
        queue = BuildExecutionIntentQueue(env.db)
        worker = BuildExecutionWorker(queue, Service(), environment={PRODUCT_ENABLE_SETTING: "1"})
        runtime = BuildProductRuntime(
            BuildExecutionAdmissionStore(env.db),
            worker,
            environment={PRODUCT_ENABLE_SETTING: "1"},
        )
        return runtime.once(env.tenant)

    with ThreadPoolExecutor(max_workers=2) as executor:
        results = list(executor.map(tick, range(2)))
    assert len(calls) == 1
    assert sum(result is not None for result in results) == 1
    with psycopg.connect(env.owner) as conn:
        assert (
            conn.execute(
                "SELECT status FROM inv.build_execution_admissions WHERE run_id=%s",
                (admission.run_id,),
            ).fetchone()[0]
            == "promoted"
        )
        assert (
            conn.execute(
                "SELECT status FROM inv.build_execution_intents WHERE run_id=%s",
                (admission.run_id,),
            ).fetchone()[0]
            == "completed"
        )


class _NodeClient:
    """Counts every attempt to reach the Node; none of them succeeds."""

    def __init__(self):
        self.calls = []

    def _refuse(self, kind):
        self.calls.append(kind)
        raise DomainError("NODE-0030", "synthetic unreachable Node", 503, retryable=True)

    def probe(self, _channel, _request):
        self._refuse("probe")

    def quarantine(self, _channel, _request):
        self._refuse("quarantine")


class _NoBuild:
    def execute(self, *_args, **_kwargs):
        raise AssertionError("no build may start in this test")


def _pinned_channel(env):
    """Provision the channel the way an operator does and pin it as the worker does at start."""

    node = NodePrincipal(env.tenant, env.node)
    certificate = issue(authority(), node_uri(node, env.epoch), server=True)
    with psycopg.connect(env.owner) as conn:
        provision_channel(conn, node, epoch=env.epoch, endpoint="https://127.0.0.1:8443",
                          certificate_der=certificate.der, expected_version=0)
    return node, NodeChannels(env.db).snapshot(node)


def _product_runtime(env, client, channel, directory):
    service = BuildExecutionService(
        env.db,
        _NoBuild(),
        NodeAgentReceipts(directory, quarantine_client=client, quarantine_channel=channel),
        environment={PRODUCT_ENABLE_SETTING: "1"},
    )
    worker = BuildExecutionWorker(
        BuildExecutionIntentQueue(env.db), service, environment={PRODUCT_ENABLE_SETTING: "1"}
    )
    return BuildProductRuntime(
        BuildExecutionAdmissionStore(env.db), worker, environment={PRODUCT_ENABLE_SETTING: "1"}
    )


def _build_state(env, run_id):
    with psycopg.connect(env.owner) as conn:
        intent = conn.execute(
            "SELECT status,last_error_code FROM inv.build_execution_intents WHERE run_id=%s",
            (run_id,),
        ).fetchone()
        reasons = [
            row[0]
            for row in conn.execute(
                """SELECT payload->>'reasonCode' FROM inv.outbox WHERE run_id=%s
                AND event_type='inv.build.quarantine_preflight_unavailable'""",
                (run_id,),
            ).fetchall()
        ]
        status = conn.execute(
            "SELECT status FROM inv.nodes WHERE tenant_id=%s AND node_id=%s", (env.tenant, env.node)
        ).fetchone()[0]
    return intent, reasons, status


@pytest.mark.parametrize("revoked", [True, False])
def test_a_queued_build_never_reaches_a_node_revoked_afterwards(env, tmp_path, revoked):
    """The control is the same queued build with the channel still open: the Node is contacted."""

    node, channel = _pinned_channel(env)
    admission = _record(env)
    assert BuildExecutionAdmissionStore(env.db).promote_next(env.tenant) == admission
    if revoked:
        with psycopg.connect(env.owner) as conn:
            revoke_channel(conn, node, expected_version=1)
    client = _NodeClient()
    with pytest.raises(DomainError) as refused:
        _product_runtime(env, client, channel, tmp_path).once(env.tenant)
    code = "NODE-0033" if revoked else "RES-0006"
    assert refused.value.code == code
    assert client.calls == ([] if revoked else ["probe"])
    # A closed channel ends this build; an unreachable Node leaves it waiting. Neither fences the Node.
    expected = ("quarantined" if revoked else "pending", code)
    assert _build_state(env, admission.run_id) == (expected, [code], "online")


def test_a_build_does_not_use_the_channel_replaced_since_the_worker_started(env, tmp_path):
    node, channel = _pinned_channel(env)
    admission = _record(env)
    replacement = issue(authority(), node_uri(node, env.epoch), server=True)
    with psycopg.connect(env.owner) as conn:
        provision_channel(conn, node, epoch=env.epoch, endpoint="https://127.0.0.1:8443",
                          certificate_der=replacement.der, expected_version=1)
    client = _NodeClient()
    with pytest.raises(DomainError) as refused:
        _product_runtime(env, client, channel, tmp_path).once(env.tenant)
    assert refused.value.code == "RES-0006" and client.calls == []
    assert _build_state(env, admission.run_id) == (("pending", "RES-0006"), ["RES-0006"], "online")


def test_a_revoked_node_receives_no_new_build_at_either_earlier_step(env):
    node, _channel = _pinned_channel(env)
    waiting = _record(env)
    principal, _approver, run, request, plan, _decision, row, evidence_id = _approved_build(
        env, grant=False
    )
    with psycopg.connect(env.owner) as conn:
        revoke_channel(conn, node, expected_version=1)
    with pytest.raises(DomainError) as refused:
        ApprovalStore(env.db).dispatch(
            principal,
            env.project,
            row["approvalId"],
            request,
            key="revoked-node:" + run["runId"],
            build_plan=plan,
            build_evidence_id=evidence_id,
        )
    assert refused.value.code == "NODE-0033"
    assert BuildExecutionAdmissionStore(env.db).promote_next(env.tenant) is None
    with psycopg.connect(env.owner) as conn:
        assert conn.execute(
            "SELECT run_id,status,last_error_code FROM inv.build_execution_admissions WHERE tenant_id=%s",
            (env.tenant,),
        ).fetchall() == [(waiting.run_id, "quarantined", "NODE-0033")]
        assert conn.execute(
            "SELECT count(*) FROM inv.build_execution_intents WHERE tenant_id=%s", (env.tenant,)
        ).fetchone()[0] == 0


def test_flag_off_preserves_admission_without_intent_or_dispatch(env):
    admission = _record(env)

    class Worker:
        def once(self, _tenant):
            raise AssertionError("flag-off product work must not dispatch")

    runtime = BuildProductRuntime(BuildExecutionAdmissionStore(env.db), Worker(), environment={})
    with pytest.raises(DomainError) as caught:
        runtime.once(env.tenant)
    assert caught.value.code == "RES-0006"
    with psycopg.connect(env.owner) as conn:
        assert (
            conn.execute(
                "SELECT status FROM inv.build_execution_admissions WHERE run_id=%s",
                (admission.run_id,),
            ).fetchone()[0]
            == "ready"
        )
        assert (
            conn.execute(
                "SELECT count(*) FROM inv.build_execution_intents WHERE run_id=%s",
                (admission.run_id,),
            ).fetchone()[0]
            == 0
        )


def test_admission_payload_update_delete_and_terminal_revival_are_rejected(env):
    admission = _record(env)
    BuildExecutionAdmissionStore(env.db).promote_next(env.tenant)
    with psycopg.connect(env.owner) as conn:
        with pytest.raises(psycopg.errors.CheckViolation):
            conn.execute(
                "UPDATE inv.build_execution_admissions SET actor_id='other' WHERE run_id=%s",
                (admission.run_id,),
            )
        conn.rollback()
        with pytest.raises(psycopg.errors.CheckViolation):
            conn.execute(
                "UPDATE inv.build_execution_admissions SET status='ready' WHERE run_id=%s",
                (admission.run_id,),
            )
        conn.rollback()
        with pytest.raises(psycopg.errors.CheckViolation):
            conn.execute(
                "DELETE FROM inv.build_execution_admissions WHERE run_id=%s",
                (admission.run_id,),
            )


def test_conflicting_existing_intent_quarantines_only_that_admission(env):
    first = _record(env)
    BuildExecutionIntentQueue(env.db).enqueue(
        Principal(first.tenant_id, first.actor_id),
        first.request,
        first.plan,
        first.decision,
        policy_version=first.policy_version,
        run_id=first.run_id,
        evidence_id=new_id("evd"),
    )
    second = _record(env, grant=False)

    promoted = BuildExecutionAdmissionStore(env.db).promote_next(env.tenant)
    assert promoted == second
    with psycopg.connect(env.owner) as conn:
        states = dict(
            conn.execute(
                """SELECT run_id,status || ':' || COALESCE(last_error_code,'')
                FROM inv.build_execution_admissions WHERE run_id IN (%s,%s)""",
                (first.run_id, second.run_id),
            ).fetchall()
        )
    assert states == {
        first.run_id: "quarantined:IDEM-0001",
        second.run_id: "promoted:",
    }
    with pytest.raises(DomainError) as caught:
        BuildExecutionAdmissionStore(env.db).record(
            Principal(first.tenant_id, first.actor_id),
            first.request,
            first.plan,
            first.decision,
            policy_version=first.policy_version,
            run_id=first.run_id,
            evidence_id=first.evidence_id,
        )
    assert caught.value.code == "IDEM-0001"


def test_stale_node_promotion_backs_off_and_recovers_without_quarantine(env):
    admission = _record(env)
    store = BuildExecutionAdmissionStore(env.db)
    with psycopg.connect(env.owner) as conn:
        conn.execute(
            """UPDATE inv.nodes SET heartbeat_at=clock_timestamp()-interval '1 hour'
            WHERE tenant_id=%s AND node_id=%s""",
            (env.tenant, env.node),
        )
    assert store.promote_next(env.tenant) is None
    with psycopg.connect(env.owner) as conn:
        retry = conn.execute(
            """SELECT status,last_error_code,retry_count,next_attempt_at > created_at
            FROM inv.build_execution_admissions WHERE run_id=%s""",
            (admission.run_id,),
        ).fetchone()
        conn.execute(
            """UPDATE inv.nodes SET heartbeat_at=clock_timestamp()
            WHERE tenant_id=%s AND node_id=%s""",
            (env.tenant, env.node),
        )
    replay = store.record(
        Principal(admission.tenant_id, admission.actor_id),
        admission.request,
        admission.plan,
        admission.decision,
        policy_version=admission.policy_version,
        run_id=admission.run_id,
        evidence_id=admission.evidence_id,
    )
    assert replay.status == "ready"
    with psycopg.connect(env.owner) as conn:
        conn.execute("SELECT pg_sleep(1.1)")
    assert retry == ("ready", "RES-0003", 1, True)
    assert store.promote_next(env.tenant) == admission


def test_retryable_stale_admission_does_not_block_next_due_admission(env):
    stale = _record(env)
    with psycopg.connect(env.owner) as conn:
        conn.execute(
            """UPDATE inv.nodes SET heartbeat_at=clock_timestamp()-interval '1 hour'
            WHERE tenant_id=%s AND node_id=%s""",
            (env.tenant, env.node),
        )

    healthy = _record(env, grant=False, node_id=_new_healthy_node(env))
    promoted = BuildExecutionAdmissionStore(env.db).promote_next(env.tenant)

    assert promoted == healthy
    with psycopg.connect(env.owner) as conn:
        states = dict(
            conn.execute(
                """SELECT run_id,status || ':' || COALESCE(last_error_code,'')
                FROM inv.build_execution_admissions WHERE run_id IN (%s,%s)""",
                (stale.run_id, healthy.run_id),
            ).fetchall()
        )
        retries = conn.execute(
            """SELECT retry_count,next_attempt_at > clock_timestamp()
            FROM inv.build_execution_admissions WHERE run_id=%s""",
            (stale.run_id,),
        ).fetchone()
    assert states == {
        stale.run_id: "ready:RES-0003",
        healthy.run_id: "promoted:",
    }
    assert retries == (1, True)


def test_promotion_tick_bounds_sixty_stale_admissions_and_reaches_healthy_row(env):
    stale = _records_on_stale_node(env, 60)
    healthy = _record(env, grant=False, node_id=_new_healthy_node(env))
    started = monotonic()
    promoted = BuildExecutionAdmissionStore(env.db).promote_next(env.tenant)
    elapsed = monotonic() - started

    assert promoted == healthy
    assert elapsed < 15
    with psycopg.connect(env.owner) as conn:
        stale_counts = conn.execute(
            """SELECT count(*),count(*) FILTER (
                WHERE status='ready' AND last_error_code='RES-0003'
                  AND retry_count=1 AND next_attempt_at > created_at
            ) FROM inv.build_execution_admissions
            WHERE run_id = ANY(%s::text[])""",
            ([admission.run_id for admission in stale],),
        ).fetchone()
    assert stale_counts == (60, 60)


def test_promotion_order_reaches_healthy_row_beyond_one_tick_budget(env):
    stale = _records_on_stale_node(env, 200)
    healthy = _record(env, grant=False, node_id=_new_healthy_node(env))
    store = BuildExecutionAdmissionStore(env.db)

    first_started = monotonic()
    assert store.promote_next(env.tenant) is None
    first_elapsed = monotonic() - first_started
    second_started = monotonic()
    promoted = store.promote_next(env.tenant)
    second_elapsed = monotonic() - second_started

    assert promoted == healthy
    assert first_elapsed < 20
    assert second_elapsed < 20
    with psycopg.connect(env.owner) as conn:
        attempted = conn.execute(
            """SELECT count(*) FILTER (WHERE retry_count=1),
            count(*) FILTER (WHERE retry_count>1)
            FROM inv.build_execution_admissions
            WHERE run_id = ANY(%s::text[])""",
            ([admission.run_id for admission in stale],),
        ).fetchone()
    assert attempted == (200, 0)
