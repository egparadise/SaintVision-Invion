"""First approved Workspace execution: immutable upload, attempt 1, no fake recovery.

No filesystem path, caller-supplied policy, token or resource lease enters this API.
The existing resource server authenticates identity; current project/business grants
are checked before and after Node observation. Approval/leases/queue commit together.
"""

import base64
from copy import deepcopy
import hashlib
from datetime import datetime
import secrets
import time
from time import perf_counter_ns

import psycopg
from psycopg.types.json import Jsonb
from . import single_approval as sa
from .approvals import ApprovalStore, digest, view
from .business_handoff import scope as business_scope
from .containment import require_execution
from .contracts import validate_contract
from .db import BoundDatabase
from .errors import DomainError
from .leases import lock_run
from .node_channels import NodeChannels, assert_channel
from .policy import action_digest
from .runs import public, event
from .snapshots import identity
from .workspace_api import start_timeout
from .workspace_files import decode_snapshot
from .workspace_resume import (
    MAX_RESUME_BYTES,
    MAX_RESUME_CONTENT,
    WorkspaceResume,
    bounded_snapshot,
    independent_run,
)


def frozen_start(conn, project, run_id, start_id):
    row = conn.execute(
        "SELECT * FROM inv.workspace_starts WHERE project_id=%s AND run_id=%s AND start_id=%s",
        (project, run_id, identity(start_id)),
    ).fetchone()
    if not row:
        raise DomainError("STORE-0022", "First Workspace input unavailable", 404)
    return row


def approved_start(conn, run, workload, epoch):
    independent_run(conn, run["run_id"])
    ref = workload["workspaceStart"]
    row = frozen_start(conn, workload["projectId"], run["run_id"], ref["startId"])
    if (
        run["attempt"] != 0
        or str(row["recovery_epoch"]) != epoch
        or row["workload"] != workload
        or row["workspace_id"] != workload["workspaceId"]
    ):
        raise DomainError("AUTH-0044", "First Workspace input or epoch differs", 403)
    raw = bytes(row["snapshot"])
    bounded_snapshot(raw, workload["workspaceId"])
    if len(raw) != ref["inputSizeBytes"] or hashlib.sha256(raw).hexdigest() != ref["inputSha256"]:
        raise DomainError("VERIFY-0023", "First Workspace input bytes differ")
    return dict(
        startId=ref["startId"],
        stepId=ref["stepId"],
        sha256=ref["inputSha256"],
        sizeBytes=len(raw),
        dataBase64=base64.b64encode(raw).decode(),
    )


def require_start_admission(conn, database, run_id):
    if (
        not getattr(database, "workspace_admission", False)
        and conn.execute(
            "SELECT 1 FROM inv.workspace_starts s JOIN inv.runs r USING(tenant_id,run_id) WHERE s.run_id=%s AND r.attempt=0",
            (run_id,),
        ).fetchone()
    ):
        raise DomainError("AUTH-0044", "First Workspace execution requires atomic admission", 403)


def _policy_tick():
    try:
        value = perf_counter_ns()
        return value if type(value) is int and value >= 0 else None
    except Exception:
        return None


def _prepare_policy(runtime, principal, workload):
    """Keep the timing outside the immutable decision and the authorization path."""
    start = _policy_tick()
    policy = runtime.policy(principal, workload, for_approval=True)
    end = _policy_tick()
    timing = {}
    if start is not None and end is not None and 0 < end - start < 2**63:
        timing["policyDurationNs"] = end - start
    return policy, timing


class WorkspaceStart:
    def __init__(self, workspace):
        self.workspace = workspace
        self.db, self.runtime = workspace.db, workspace.runtime
        self.control, self.ledger = workspace.control, workspace.ledger

    def _runtime_binding(self):
        return dict(
            nodeId=self.runtime.node.node_id,
            profileVersion=self.runtime.profile.version,
            policyVersion=self.runtime.policy_version,
            cpuResourceId=self.runtime.resources["cpu"],
            memoryResourceId=self.runtime.resources["memory"],
        )

    def _scope(
        self,
        conn,
        principal,
        project,
        run_id,
        workload,
        *,
        required="can_request",
        current_intent=True,
    ):
        run = lock_run(conn, run_id, project)
        self.control.grant(conn, principal, project, required)
        linked = conn.execute(
            "SELECT 1 FROM inv.business_projects WHERE project_id=%s", (project,)
        ).fetchone()
        if linked:
            # Business service owns creation of public metadata and the mapping.
            # Both authorities must agree; a missing mapping is never a fallback.
            run, _, current = business_scope(conn, self.db, principal, project, run_id, required)
            intent = deepcopy(workload)
            intent.pop("workspaceStart", None)
            if current_intent and (
                current["status"] != "ready"
                or current["workspace_id"] != intent["workspaceId"]
                or current["spec"] != intent
                or current["spec_sha256"] != digest(intent)
            ):
                raise DomainError("AUTH-0045", "Current business Workspace intent required", 403)
        return run, bool(linked)

    def _business_records(self, conn, principal, project, run_id, workload, objective):
        """Create the business Workload, Run and mapping of a linked project's first start.

        ``inv_kernel`` cannot write these tables. The one function it may call derives the
        user and checks the current scope itself, and shares this transaction: a refused or
        failed preparation leaves no record (ADR-105).
        """
        if objective is None:
            return
        linked = conn.execute(
            "SELECT 1 FROM inv.business_projects WHERE project_id=%s", (project,)
        ).fetchone()
        if not linked:
            raise DomainError("VAL-0003", "This project stores no objective", 422)
        try:
            conn.execute(
                "SELECT inv.record_business_start(%s,%s,%s,%s,%s,%s)",
                (
                    principal.subject_id,
                    project,
                    run_id,
                    objective,
                    Jsonb(workload),
                    digest(workload),
                ),
            )
        except (psycopg.errors.InvalidParameterValue, UnicodeEncodeError):
            raise DomainError("VAL-0003", "One plain line of objective required", 422) from None
        except psycopg.errors.InsufficientPrivilege:
            raise DomainError("AUTH-0045", "Current business Workspace intent required", 403) from None
        except psycopg.errors.UniqueViolation:
            raise DomainError("IDEM-0001", "Run or Workload already has its business record") from None
        except psycopg.errors.CheckViolation:
            raise DomainError("GRAPH-0003", "First execution requires current draft Run") from None

    def _check_profile(self, conn, workload):
        profile = self.runtime.profile
        if "terminal" in workload and not (profile.allow_terminal and profile.renewable):
            raise DomainError("SANDBOX-0002", "A renewable terminal profile is required", 403)
        limit = start_timeout(profile)
        if profile.max_timeout_seconds > limit or workload["timeoutSeconds"] > limit:
            raise DomainError("SANDBOX-0002", f"Workspace start exceeds profile limit of {limit}s", 403)
        if profile.renewable:
            from .sessions import require_long_run

            require_long_run(conn, self.runtime.node.node_id)

    def _observe_limits(self, principal, project, run_id, key, payload):
        # Replay must not depend on a reachable node. Roll the tentative ledger
        # insertion back and release all locks before using the pinned channel.
        with self.db.transaction(principal.tenant_id) as conn, conn.transaction(force_rollback=True):
            prior = self.ledger._ledger(
                conn, principal, project, "workspace.start.prepare", key, payload
            )
            if prior is not None:
                self._scope(conn, principal, project, run_id, payload["workload"])
                validate_contract("WorkspaceStartPrepareResult", prior)
                return prior, None
            lock_run(conn, run_id, project)
            self.control.grant(conn, principal, project, "can_request")
            self._check_profile(conn, payload["workload"])
            require_execution(conn)
            self.workspace._node_membership(conn, project)
        channel = NodeChannels(self.db).snapshot(self.runtime.node, observation_only=True)
        nonce = secrets.token_hex(32)
        start = time.monotonic()
        report = self.runtime.client.capabilities(channel, nonce)
        return None, (channel, nonce, start, report)

    def _require_fit(self, conn, observation, resources):
        channel, nonce, start, report = observation
        assert_channel(conn, channel)
        now = conn.execute("SELECT clock_timestamp() AS now").fetchone()["now"]
        observed = datetime.fromisoformat(report["observedAt"].replace("Z", "+00:00"))
        if (
            (report["nonce"], report["tenantId"], report["nodeId"], report["recoveryEpoch"])
            != (nonce, channel.tenant_id, channel.node_id, channel.recovery_epoch)
            or report["profileVersion"] != self.runtime.profile.version
            or report["protocols"] != [1, 2]
            or time.monotonic() - start > 10
            or abs((now - observed).total_seconds()) > 15
        ):
            raise DomainError("NODE-0035", "현재 노드의 실행 한도를 확인할 수 없습니다.", 502)
        cpu = report["limits"]["maxCpuMillisPerExecution"]
        memory = report["limits"]["maxMemoryBytesPerExecution"]
        if resources["cpuMillis"] > cpu or resources["memoryBytes"] > memory:
            raise DomainError(
                "SANDBOX-0002",
                f"선택한 노드의 실행당 한도를 초과했습니다. 요청 {resources['cpuMillis']} mCPU, "
                f"{resources['memoryBytes']} 바이트. 노드 한도 {cpu} mCPU, {memory} 바이트. "
                "실행 크기를 줄여 다시 준비하세요.",
                422,
            )

    def prepare(self, principal, project, run_id, data, key):
        validate_contract("RunId", run_id)
        validate_contract("WorkspaceStartPrepareInput", data)
        workload = deepcopy(data["workload"])
        if (
            workload["tenantId"] != principal.tenant_id
            or workload["projectId"] != project
            or "workspaceResume" in workload
            or "workspaceStart" in workload
            or data["targetNodeId"] != self.runtime.node.node_id
            or workload.get("targetNodeId", data["targetNodeId"]) != data["targetNodeId"]
        ):
            raise DomainError("AUTH-0011", "First Workspace intent scope differs", 403)
        start_id = identity(data["startId"])
        try:
            raw = base64.b64decode(data["snapshotBase64"], validate=True)
            if base64.b64encode(raw).decode() != data["snapshotBase64"]:
                raise ValueError()
        except ValueError:
            raise DomainError("VAL-0003", "Canonical base64 input required", 422) from None
        bounded_snapshot(raw, workload["workspaceId"])
        payload = {"runId": run_id, **data}
        observation = None
        if self.runtime.profile.renewable:
            prior, observation = self._observe_limits(principal, project, run_id, key, payload)
            if prior is not None:
                return prior
        # Ledger stores a request digest, not uploaded bytes or untrusted logs.
        with self.db.transaction(principal.tenant_id) as conn:
            prior = self.ledger._ledger(
                conn, principal, project, "workspace.start.prepare", key, payload
            )
            if prior is None:
                lock_run(conn, run_id, project)
                self.control.grant(conn, principal, project, "can_request")
                self._check_profile(conn, workload)
                self._business_records(
                    conn, principal, project, run_id, data["workload"], data.get("objective")
                )
            run, linked = self._scope(conn, principal, project, run_id, workload)
            if prior is not None:
                validate_contract("WorkspaceStartPrepareResult", prior)
                return prior
            require_execution(conn)
            independent_run(conn, run_id)
            self.workspace._node_membership(conn, project)
            if observation is not None:
                self._require_fit(conn, observation, workload["resources"])
            if (
                run["state"] != "draft"
                or run["attempt"] != 0
                or run["version"] != data["expectedVersion"]
            ):
                raise DomainError("GRAPH-0003", "First execution requires current draft Run")
            if conn.execute(
                "SELECT 1 FROM inv.resource_leases WHERE run_id=%s AND released_at IS NULL",
                (run_id,),
            ).fetchone():
                raise DomainError("LEASE-0003", "First execution cannot inherit reservations")
            if conn.execute(
                "SELECT 1 FROM inv.workspace_starts WHERE start_id=%s", (start_id,)
            ).fetchone():
                raise DomainError("IDEM-0001", "First input identity is already used")
            workload["workspaceStart"] = dict(
                startId=start_id,
                stepId=data["stepId"],
                inputSha256=hashlib.sha256(raw).hexdigest(),
                inputSizeBytes=len(raw),
                **self._runtime_binding(),
            )
            policy, timing = _prepare_policy(self.runtime, principal, workload)
            conn.execute(
                """INSERT INTO inv.workspace_starts
                (tenant_id,project_id,run_id,start_id,workspace_id,step_id,requester_id,recovery_epoch,workload,snapshot)
                VALUES(%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)""",
                (
                    principal.tenant_id,
                    project,
                    run_id,
                    start_id,
                    workload["workspaceId"],
                    data["stepId"],
                    principal.subject_id,
                    self.db.recovery_epoch,
                    Jsonb(workload),
                    raw,
                ),
            )
            bound = BoundDatabase(self.db, principal.tenant_id, conn)
            bound.business_handoff = linked
            for target in ("validated", "planned"):
                changed = self.control.runs._transition(
                    conn, principal.tenant_id, run, target, run["version"]
                )
                run = lock_run(conn, run_id, project)
            approval = ApprovalStore(bound).request(
                principal,
                run_id,
                workload,
                policy.decision,
                policy_version=policy.version,
                expected_version=changed["version"],
                key="workspace-start:" + start_id,
            )
            result = dict(
                startId=start_id,
                workload=workload,
                approval=approval,
                run=public(lock_run(conn, run_id, project)),
            )
            validate_contract("WorkspaceStartPrepareResult", result)
            event(
                conn,
                principal.tenant_id,
                run_id,
                "inv.workspace.start_prepared",
                {**workload["workspaceStart"], **timing},
            )
            return self.ledger._save(conn, project, "workspace.start.prepare", key, result)

    def readiness(self, principal, project, workspace_id):
        """Whether :meth:`prepare` may be requested now, and the values it will accept.

        A reading for a screen, never an approval: it reserves nothing, and ``prepare``,
        the two approvals and ``enqueue`` decide again from the same fixed profile.
        """
        validate_contract("ProjectId", project)
        validate_contract("WorkspaceId", workspace_id)
        profile, node = self.runtime.profile, self.runtime.node
        with self.db.transaction(principal.tenant_id) as conn:
            self.control.grant(conn, principal, project, "can_request")
            linked = conn.execute(
                "SELECT 1 FROM inv.business_projects WHERE project_id=%s", (project,)
            ).fetchone()
            approval_mode = sa.mode(conn, principal.tenant_id)
            from .user_uploads import project_storage_used
            from .observation import HEARTBEAT_SILENCE_SECONDS

            row = conn.execute(
                """SELECT clock_timestamp() AS now,c.kill_switch,c.long_run_closed,
                n.status,m.enabled AS member,l.protocol_max,
                b.quota_bytes>%(used)s AS storage,
                coalesce(p.cpu_millis<=u.cpu OR p.memory_bytes<=u.memory,false) AS ceiling,
                n.recovery_epoch IS NOT DISTINCT FROM %(epoch)s::uuid
                  AND n.heartbeat_at>=clock_timestamp()-make_interval(secs => %(silence)s) AS current
                FROM (SELECT 1) one
                LEFT JOIN inv.tenant_controls c ON true
                LEFT JOIN inv.nodes n ON n.node_id=%(node)s
                LEFT JOIN inv.project_nodes m ON m.project_id=%(project)s AND m.node_id=%(node)s
                LEFT JOIN inv.project_resource_limits p ON p.project_id=%(project)s
                CROSS JOIN (SELECT coalesce(sum(l.amount) FILTER(WHERE r.kind='cpu'),0) AS cpu,
                  coalesce(sum(l.amount) FILTER(WHERE r.kind='memory'),0) AS memory
                  FROM inv.resource_leases l JOIN inv.resources r USING(tenant_id,resource_id)
                  WHERE l.project_id=%(project)s AND l.released_at IS NULL) u
                LEFT JOIN inv.storage_budgets b ON b.project_id=%(project)s
                LEFT JOIN inv.node_execution_limits l ON l.node_id=%(node)s""",
                {"epoch": self.db.recovery_epoch, "node": node.node_id, "project": project,
                 "silence": HEARTBEAT_SILENCE_SECONDS, "used": project_storage_used(conn, project)},
            ).fetchone()
            workspace = linked and conn.execute(
                "SELECT status FROM public.workspaces WHERE project_id=%s AND workspace_id=%s",
                (project, workspace_id),
            ).fetchone()
        if linked and not workspace:
            raise DomainError("RES-0004", "Workspace unavailable", 404)
        blocked = {
            # A missing row is not permission: prepare refuses it in the same way.
            "execution_stopped": row["kill_switch"] is not False,
            "workspace_not_ready": bool(linked) and workspace["status"] != "ready",
            "node_not_in_project": not row["member"],
            "node_draining": row["status"] == "draining",
            "node_unavailable": row["status"] != "draining"
            and (row["status"] != "online" or not row["current"]),
            # Without room for its result, a finished execution still ends as a failure.
            "result_storage_unavailable": not row["storage"],
            # A project without a ceiling is not limited here; one without room is refused at enqueue.
            "resource_ceiling_reached": row["ceiling"],
            "short_profile_timeout_exceeded": profile.max_timeout_seconds > start_timeout(profile),
            "long_runs_unsupported": profile.renewable and (row["protocol_max"] or 1) < 2,
            "long_runs_closed": profile.renewable and row["long_run_closed"] is not False,
        }
        blocked = [name for name, unmet in blocked.items() if unmet]
        result = {
            "projectId": project,
            "workspaceId": workspace_id,
            "canPrepare": not blocked,
            "scope": "prepare-request-only-not-execution-approval",
            "blockedBy": blocked,
            "approvalMode": approval_mode["mode"],
            "approvalModeVersion": approval_mode["version"],
            "requiredApprovals": 1 if approval_mode["mode"] == sa.SINGLE else 2,
            "objectiveRequired": bool(linked),
            "profile": {
                "name": profile.version,
                "nodeId": node.node_id,
                "imageDigests": sorted(profile.images),
                "commands": sorted(profile.executables),
                "maxCpuMillis": profile.max_cpu_millis,
                "maxMemoryBytes": profile.max_memory_bytes,
                "maxTimeoutSeconds": start_timeout(profile),
                "renewable": profile.renewable,
                "terminalAvailable": profile.allow_terminal and profile.renewable,
                "terminalBlockedBy": [
                    reason for reason, blocked_terminal in (
                        ("terminal_disabled", not profile.allow_terminal),
                        ("renewable_required", not profile.renewable),
                    ) if blocked_terminal
                ],
                "maxSnapshotBytes": MAX_RESUME_BYTES,
                "maxContentBytes": MAX_RESUME_CONTENT,
            },
            "observedAt": row["now"].isoformat(),
        }
        if {"node_not_in_project", "result_storage_unavailable", "resource_ceiling_reached"} & set(blocked):
            result["operatorCommand"] = "provision_project_execution"
        validate_contract("WorkspaceStartReadiness", result)
        return result

    def get(self, principal, project, run_id, start_id=None):
        """The frozen input. A Run has at most one, so a reloaded screen can omit its ID."""
        validate_contract("RunId", run_id)
        with self.db.transaction(principal.tenant_id) as conn:
            self.control.grant(conn, principal, project)
            if start_id is None:
                found = conn.execute(
                    "SELECT start_id FROM inv.workspace_starts WHERE project_id=%s AND run_id=%s",
                    (project, run_id),
                ).fetchone()
                if not found:
                    raise DomainError("STORE-0022", "First Workspace input unavailable", 404)
                start_id = str(found["start_id"])
            row = frozen_start(conn, project, run_id, start_id)
            run, _ = self._scope(
                conn,
                principal,
                project,
                run_id,
                row["workload"],
                required=None,
                current_intent=False,
            )
            approval = conn.execute(
                "SELECT * FROM inv.approval_requests WHERE run_id=%s AND action_digest=%s",
                (run_id, action_digest(row["workload"])),
            ).fetchone()
            manifest, _ = decode_snapshot(bytes(row["snapshot"]), row["workspace_id"])
            result = dict(
                startId=start_id,
                workload=row["workload"],
                run=public(run),
                approval=view(approval, conn) if approval else None,
                frozenFiles=[
                    {k: f[k] for k in ("path", "sizeBytes", "sha256")} for f in manifest["files"]
                ],
            )
            from .checkpoint_recovery import describe

            describe(conn, run, result)
            validate_contract("WorkspaceStartView", result)
            return result

    def _preflight(self, conn, principal, project, run_id, data, key):
        prior = self.ledger._ledger(
            conn, principal, project, "workspace.start.enqueue", key, {"runId": run_id, **data}
        )
        self.control.grant(conn, principal, project, "can_request")
        row = frozen_start(conn, project, run_id, data["startId"])
        run, linked = self._scope(
            conn, principal, project, run_id, row["workload"], current_intent=prior is None
        )
        if row["requester_id"] != principal.subject_id:
            raise DomainError("AUTH-0045", "First input belongs to another requester", 403)
        if prior is None and any(
            row["workload"]["workspaceStart"][k] != v for k, v in self._runtime_binding().items()
        ):
            raise DomainError(
                "AUTH-0044", "Approved Node, resources or runtime version changed", 403
            )
        if prior is None:
            self._check_profile(conn, row["workload"])
        return prior, row, run, linked

    def enqueue(self, principal, project, run_id, data, key):
        validate_contract("RunId", run_id)
        validate_contract("WorkspaceStartEnqueueInput", data)
        with self.db.transaction(principal.tenant_id) as conn:
            prior, frozen, _, _ = self._preflight(conn, principal, project, run_id, data, key)
            if prior is not None:
                validate_contract("WorkspaceStartEnqueueResult", prior)
                return prior
            self.workspace._node_membership(conn, project)
        capabilities = self.runtime.observe()
        policy = self.runtime.policy(principal, frozen["workload"])
        with self.db.transaction(principal.tenant_id) as conn:
            prior, frozen, run, linked = self._preflight(
                conn, principal, project, run_id, data, key
            )
            if prior is not None:
                validate_contract("WorkspaceStartEnqueueResult", prior)
                return prior
            if run["version"] != data["expectedVersion"] or run["state"] != "awaiting_approval":
                raise DomainError("GRAPH-0003", "Current approved Run version required")
            approval = conn.execute(
                "SELECT run_id FROM inv.approval_requests WHERE approval_id=%s FOR SHARE",
                (data["approvalId"],),
            ).fetchone()
            if not approval or approval["run_id"] != run_id:
                raise DomainError("AUTH-0011", "Approval Run differs", 403)
            bound = BoundDatabase(self.db, principal.tenant_id, conn)
            bound.business_handoff = linked
            bound.workspace_admission = True
            command = ApprovalStore(bound).dispatch(
                principal,
                project,
                data["approvalId"],
                frozen["workload"],
                key="workspace-start:" + data["startId"],
            )
            WorkspaceResume(bound, self.workspace.working).enqueue(
                self.runtime.node,
                command,
                frozen["workload"],
                self.runtime.allocations(frozen["workload"]),
                self.runtime.profile,
                policy=policy,
                runtime=capabilities,
                signing_key=self.runtime.signing_key,
                key="workspace-start:" + data["startId"],
            )
            self.workspace._node_membership(conn, project, lock=True)
            result = dict(
                startId=data["startId"], runId=run_id, commandId=command["commandId"], accepted=True
            )
            validate_contract("WorkspaceStartEnqueueResult", result)
            return self.ledger._save(conn, project, "workspace.start.enqueue", key, result)
