"""Trusted service boundary; callers obtain Principal from verified identity.

Lock order: idempotency -> Run -> Approval -> sorted grant subjects -> nonce.
Identity projection writers lock sorted grants only and never acquire Run locks.
No browser endpoint or external command executor is exposed by this module.
"""

from dataclasses import dataclass
from copy import deepcopy
from datetime import datetime
from uuid import UUID, uuid4
import hashlib
import hmac
import json
import secrets
from psycopg.types.json import Jsonb
from . import single_approval as sa
from .contracts import validate_contract
from .db import Database
from .errors import DomainError
from .ids import new_id
from .leases import lock_run
from .outcomes import approval_refusal, with_failure_evidence
from .policy import action_digest
from .runs import RunStore, event


@dataclass(frozen=True)
class Principal:
    tenant_id: str
    subject_id: str

    def __post_init__(self):
        if (
            str(UUID(self.tenant_id)) != self.tenant_id
            or not isinstance(self.subject_id, str)
            or not 1 <= len(self.subject_id) <= 200
        ):
            raise ValueError("Canonical verified identity required")


def digest(value):
    return hashlib.sha256(
        json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()
    ).hexdigest()


def _approval_action(document):
    """Validate and return the exact action reviewed by the approval quorum.

    Build requests use the ROOF action projection rather than allowing a caller to
    substitute an arbitrary action digest.  This is an internal product path; the
    public workload contracts and routes remain unchanged.
    """

    if isinstance(document, dict) and document.get("kind") == "BuildRequest":
        validate_contract("BuildRequest", document)
        from .build_governance import canonical_build_action

        return canonical_build_action(document)
    validate_contract("WorkloadSpec", document)
    return document


def view(row, conn=None):
    return {
        **sa.fields(conn, row, "run", row["approval_id"]),
        "approvalId": row["approval_id"],
        "runId": row["run_id"],
        "projectId": row["project_id"],
        "requesterId": row["requester_id"],
        "actionDigest": row["action_digest"],
        "policyVersion": row["policy_version"],
        "requiredApprovals": row["required_approvals"],
        "status": row["status"],
        "expiresAt": row["expires_at"].isoformat(),
        "runVersion": row["bound_run_version"],
        # Only the project reads load the votes; a stored decision response keeps its original shape.
        **({"approvedBy": row["approved_by"]} if "approved_by" in row else {}),
    }


class ApprovalStore:
    def __init__(self, database: Database):
        self.db = database
        self.runs = RunStore(database)

    def _grant(self, conn, project_id, subject_id, permission):
        from .business_auth import permission as business_permission, kernel_grant
        row = kernel_grant(conn, project_id, subject_id)
        if not row or not row["enabled"] or not row[permission]:
            raise DomainError("AUTH-0030", "Project permission is unavailable", 403)
        business_permission(conn, project_id, subject_id, permission)

    def _ledger(self, conn, principal, project_id, operation, key, payload):
        if not isinstance(key, str) or not 1 <= len(key) <= 200:
            raise DomainError("VAL-0003", "Idempotency key is required", 422)
        request_hash = digest(
            {
                "subject": principal.subject_id,
                "epoch": self.db.recovery_epoch,
                "payload": payload,
            }
        )
        new = conn.execute(
            """INSERT INTO inv.idempotency(tenant_id,project_id,operation,key,request_hash)
            VALUES(%s,%s,%s,%s,%s) ON CONFLICT DO NOTHING RETURNING request_hash,response""",
            (principal.tenant_id, project_id, operation, key, request_hash),
        ).fetchone()
        row = new or conn.execute(
            "SELECT request_hash,response FROM inv.idempotency WHERE project_id=%s AND operation=%s AND key=%s FOR UPDATE",
            (project_id, operation, key),
        ).fetchone()
        if row["request_hash"] != request_hash:
            raise DomainError("IDEM-0001", "Idempotency key has different request content")
        return row["response"]

    def _save(self, conn, project_id, operation, key, response):
        conn.execute(
            "UPDATE inv.idempotency SET response=%s WHERE project_id=%s AND operation=%s AND key=%s",
            (Jsonb(response), project_id, operation, key),
        )
        return response

    def _locked(self, conn, approval_id, project_id):
        candidate = conn.execute(
            "SELECT run_id FROM inv.approval_requests WHERE approval_id=%s AND project_id=%s",
            (approval_id, project_id),
        ).fetchone()
        if not candidate:
            raise DomainError("RES-0004", "Approval not found", 404)
        run = lock_run(conn, candidate["run_id"], project_id)
        row = conn.execute(
            "SELECT * FROM inv.approval_requests WHERE approval_id=%s FOR UPDATE",
            (approval_id,),
        ).fetchone()
        return run, row

    def _current(self, conn, run, row, states):
        now = conn.execute("SELECT clock_timestamp() AS now").fetchone()["now"]
        if (
            row["status"] not in states
            or row["expires_at"] <= now
            or str(row["recovery_epoch"]) != self.db.recovery_epoch
        ):
            raise with_failure_evidence(
                conn,
                run,
                DomainError("AUTH-0031", "Approval is expired, stale, or unavailable", 403),
            )
        if run["state"] != "awaiting_approval" or run["version"] != row["bound_run_version"]:
            raise with_failure_evidence(
                conn, run, DomainError("AUTH-0032", "Run changed after approval was requested")
            )

    def _audit(self, conn, principal, row, phase):
        record = {
            "actionDigest": row["action_digest"],
            "policyVersion": row["policy_version"],
            "status": row["status"],
        }
        conn.execute(
            """INSERT INTO inv.approval_audit(tenant_id,approval_id,event_id,actor_id,phase,record)
            VALUES(%s,%s,%s,%s,%s,%s)""",
            (
                principal.tenant_id,
                row["approval_id"],
                uuid4(),
                principal.subject_id,
                phase,
                Jsonb(record),
            ),
        )
        event(
            conn,
            principal.tenant_id,
            row["run_id"],
            "inv.approval." + phase,
            {"approvalId": row["approval_id"], **record},
        )

    def request(
        self,
        principal: Principal,
        run_id,
        workload,
        policy,
        *,
        policy_version,
        expected_version,
        key,
    ):
        approval_action = _approval_action(workload)
        validate_contract("PolicyDecision", policy)
        if type(expected_version) is not int or not 1 <= expected_version <= 9007199254740991:
            raise DomainError("VAL-0003", "Current integer Run version is required", 422)
        if not isinstance(policy_version, str) or not 1 <= len(policy_version) <= 200:
            raise DomainError("VAL-0003", "Policy version is required", 422)
        project_id = workload["projectId"]
        action_hash = action_digest(approval_action)
        if workload["tenantId"] != principal.tenant_id or any(
            policy[k] != v
            for k, v in {
                "tenantId": principal.tenant_id,
                "projectId": project_id,
                "subjectId": principal.subject_id,
                "actionDigest": action_hash,
            }.items()
        ):
            raise DomainError("AUTH-0011", "Policy and action scope do not match", 403)
        if (
            policy["riskLevel"] == "L3"
            or policy["effect"] != "require_approval"
            or policy["approvedBy"]
            or (policy["riskLevel"] == "L2" and policy["requiredApprovals"] != 2)
        ):
            raise DomainError("AUTH-0013", "Policy cannot be used to create an approval", 403)
        expires = datetime.fromisoformat(policy["expiresAt"].replace("Z", "+00:00"))
        payload = {
            "run": run_id,
            "actionDigest": action_hash,
            "policy": policy,
            "policyVersion": policy_version,
            "version": expected_version,
        }
        with self.db.transaction(principal.tenant_id) as conn:
            prior = self._ledger(conn, principal, project_id, "approval.request", key, payload)
            if prior is not None:
                self._grant(conn, project_id, principal.subject_id, "can_request")
                return prior
            locked = sa.mode(conn, principal.tenant_id)
            if "approvalMode" in policy or "approvalModeVersion" in policy:
                raise DomainError("VAL-0003", "Approval mode is server controlled", 422)
            if locked["mode"] == sa.SINGLE:
                policy = dict(policy, approvalMode=sa.SINGLE, approvalModeVersion=locked["version"], requiredApprovals=1)
            run = lock_run(conn, run_id, project_id)
            self._grant(conn, project_id, principal.subject_id, "can_request")
            now = conn.execute("SELECT clock_timestamp() AS now").fetchone()["now"]
            if not now < expires or (expires - now).total_seconds() > 3600:
                raise DomainError("AUTH-0031", "Approval expiry must be within one hour", 403)
            if run["state"] not in {"planned", "recovering"} or run["version"] != expected_version:
                raise DomainError(
                    "GRAPH-0003", "Approval requires the current planned or recovering Run"
                )
            if run["state"] == "recovering" or "workspaceResume" in workload:
                from .workspace_resume import approved_resume

                approved_resume(conn, run, workload, self.db.recovery_epoch)
                if conn.execute(
                    "SELECT 1 FROM inv.resource_leases WHERE run_id=%s AND released_at IS NULL",
                    (run_id,),
                ).fetchone():
                    raise DomainError(
                        "LEASE-0003", "Recovery approval awaits physical resource release"
                    )
            if "workspaceStart" in workload:
                from .workspace_start import approved_start

                approved_start(conn, run, workload, self.db.recovery_epoch)
            from .model_runtime import require_model_reference, approved_model

            if "modelInput" in workload:
                # approved_model checks the reference itself before the snapshot.
                approved_model(conn, run, workload, self.db.recovery_epoch, database=self.db, requester=principal.subject_id)
            else:
                require_model_reference(conn, run, workload)
            changed = self.runs._transition(
                conn, principal.tenant_id, run, "awaiting_approval", expected_version
            )
            row = conn.execute(
                """INSERT INTO inv.approval_requests(tenant_id,project_id,run_id,approval_id,requester_id,
                action_digest,policy_decision_id,policy_version,recovery_epoch,bound_run_version,required_approvals,expires_at)
                VALUES(%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s) RETURNING *""",
                (
                    principal.tenant_id,
                    project_id,
                    run_id,
                    new_id("apr"),
                    principal.subject_id,
                    action_hash,
                    policy["decisionId"],
                    policy_version,
                    self.db.recovery_epoch,
                    changed["version"],
                    policy["requiredApprovals"],
                    expires,
                ),
            ).fetchone()
            conn.execute(
                "INSERT INTO inv.approval_review_snapshots(tenant_id,approval_id,workload,policy,policy_sha256) VALUES(%s,%s,%s,%s,%s)",
                (principal.tenant_id, row["approval_id"], Jsonb(workload), Jsonb(policy), digest(policy)),
            )
            sa.open_request(conn, row, "run", row["approval_id"])
            self._audit(conn, principal, row, "requested")
            return self._save(conn, project_id, "approval.request", key, view(row, conn))

    def _review_documents(self, conn, row):
        snapshot = conn.execute(
            "SELECT * FROM inv.approval_review_snapshots WHERE approval_id=%s",
            (row["approval_id"],),
        ).fetchone()
        if not snapshot:
            raise DomainError("AUTH-0031", "Approval review snapshot unavailable", 409)
        workload, policy = snapshot["workload"], snapshot["policy"]
        approval_action = _approval_action(workload)
        validate_contract("PolicyDecision", policy)
        expected = {"tenantId": str(row["tenant_id"]), "projectId": row["project_id"],
                    "subjectId": row["requester_id"], "actionDigest": row["action_digest"],
                    "decisionId": row["policy_decision_id"], "requiredApprovals": row["required_approvals"]}
        if sa.single(row):
            expected.update(approvalMode=sa.SINGLE, approvalModeVersion=row["approval_mode_version"])
        if (action_digest(approval_action) != row["action_digest"] or digest(policy) != snapshot["policy_sha256"]
            or workload["tenantId"] != str(row["tenant_id"]) or workload["projectId"] != row["project_id"]
            or any(policy.get(k) != v for k, v in expected.items())
            or policy["effect"] != "require_approval" or policy["riskLevel"] == "L3" or policy["approvedBy"]
            or datetime.fromisoformat(policy["expiresAt"].replace("Z", "+00:00")) != row["expires_at"]):
            raise DomainError("AUTH-0032", "Approval review snapshot binding differs")
        return workload, policy, snapshot["policy_sha256"]

    def _review_snapshot(self, conn, row, require_redacted_build=False):
        workload, policy, policy_sha256 = self._review_documents(conn, row)
        if workload.get("kind") == "BuildRequest":
            preparation = conn.execute(
                """SELECT p.source_revision,p.profile_id,p.profile_version,
                bp.context_path,bp.dockerfile_path,bp.network_policy_id,
                bp.cache_mode,bp.secret_aliases
                FROM inv.build_preparations p JOIN inv.build_policy_profiles bp
                  ON bp.profile_id=p.profile_id AND bp.version=p.profile_version
                WHERE p.approval_id=%s""",
                (row["approval_id"],),
            ).fetchone()
            if not preparation:
                # Pre-0061 internal callers already commit an exact BuildRequest/plan
                # pair and still need quorum validation.  They have no public build
                # review projection, however, so only the operator review endpoint
                # refuses their non-redactable snapshot.  ``decide`` ignores this
                # return value after _review_documents() has verified the authority.
                if require_redacted_build:
                    raise DomainError("AUTH-0032", "Build review authority unavailable")
                return None
            workload = {
                "kind": "build", "target": "image", "riskLevel": "L2",
                "profileId": preparation["profile_id"],
                "profileVersion": preparation["profile_version"],
                "sourceRevision": preparation["source_revision"],
                "contextDigest": digest(preparation["context_path"]),
                "dockerfileDigest": digest(preparation["dockerfile_path"]),
                "networkMode": "none",
                "cacheMode": preparation["cache_mode"],
                "usesSecrets": bool(preparation["secret_aliases"]),
                "secretCount": len(preparation["secret_aliases"]),
            }
        return {"approval": view(row, conn), "workload": workload, "riskLevel": policy["riskLevel"],
                "policyDigest": policy_sha256}

    def review(self, principal, project_id, approval_id):
        validate_contract("ApprovalId", approval_id)
        with self.db.transaction(principal.tenant_id) as conn:
            run, row = self._locked(conn, approval_id, project_id)
            self._grant(conn, project_id, principal.subject_id, "can_approve")
            self._current(conn, run, row, {"pending", "approved"})
            result = self._review_snapshot(conn, row, True)
            validate_contract("ApprovalReviewView", result)
            return result

    def challenge(self, principal, project_id, approval_id):
        with self.db.transaction(principal.tenant_id) as conn:
            run, row = self._locked(conn, approval_id, project_id)
            self._grant(conn, project_id, principal.subject_id, "can_approve")
            self._current(conn, run, row, {"pending"})
            if sa.single(row):
                return dict(sa.issue(conn, self.db, principal, row, "run", approval_id), approvalId=approval_id)
            if (
                row["requester_id"] == principal.subject_id
                or conn.execute(
                    "SELECT 1 FROM inv.approval_votes WHERE approval_id=%s AND actor_id=%s",
                    (approval_id, principal.subject_id),
                ).fetchone()
            ):
                raise DomainError("AUTH-0033", "A distinct approver is required", 403)
            nonce = secrets.token_urlsafe(32)
            nonce_hash = hashlib.sha256(nonce.encode()).hexdigest()
            result = conn.execute(
                """INSERT INTO inv.approval_nonces(tenant_id,approval_id,actor_id,nonce_hash,expires_at)
                VALUES(%s,%s,%s,%s,least(%s,clock_timestamp()+interval '30 seconds'))
                ON CONFLICT(tenant_id,approval_id,actor_id) DO UPDATE SET nonce_hash=excluded.nonce_hash,expires_at=excluded.expires_at,consumed_at=NULL
                RETURNING expires_at""",
                (
                    principal.tenant_id,
                    approval_id,
                    principal.subject_id,
                    nonce_hash,
                    row["expires_at"],
                ),
            ).fetchone()
            response = {
                "approvalId": approval_id,
                "nonce": nonce,
                "expiresAt": result["expires_at"].isoformat(),
            }
            validate_contract("ApprovalChallenge", response)
            sa.check(conn, row)
            return response

    def decide(self, principal, project_id, approval_id, decision, nonce, *, action_digest, key, identity=None):
        if decision == "reject" and nonce is None:
            validate_contract("ActionDigest", action_digest)
        else:
            validate_contract("ApprovalDecisionInput", dict(decision=decision, nonce=nonce, actionDigest=action_digest))
        nonce_hash = sa.hash_nonce(nonce) if nonce is not None else None
        payload = {
            "approval": approval_id,
            "decision": decision,
            "nonceHash": nonce_hash,
            "actionDigest": action_digest,
        }
        with self.db.transaction(principal.tenant_id) as conn:
            prior = self._ledger(conn, principal, project_id, "approval.decide", key, payload)
            run, row = self._locked(conn, approval_id, project_id)
            self._grant(conn, project_id, principal.subject_id, "can_approve")
            if not sa.single(row) and (nonce is None or sa.dedicated(identity)):
                raise DomainError("AUTH-0034", "Ordinary approval challenge required", 403)
            if sa.single(row) and decision == "approve" and (not sa.dedicated(identity) or identity.approval_nonce != nonce):
                raise DomainError("AUTH-0082", "Approval login required", 403)
            if prior is not None:
                validate_contract("ApprovalView", prior)
                return prior
            self._current(conn, run, row, {"pending"})
            if decision == "approve":
                self._review_snapshot(conn, row)
            if sa.single(row):
                data = dict(decision=decision, contentDigest=action_digest)
                if nonce is not None:
                    data["nonce"] = nonce
                sa.decide(conn, principal, row, "run", approval_id, data, identity)
                status = "approved" if decision == "approve" else "rejected"
            else:
                sa.check(conn, row)
                if principal.subject_id == row["requester_id"] or action_digest != row["action_digest"]:
                    raise DomainError("AUTH-0033", "Approval actor or action digest is invalid", 403)
                if conn.execute(
                    "SELECT 1 FROM inv.approval_votes WHERE approval_id=%s AND actor_id=%s",
                    (approval_id, principal.subject_id),
                ).fetchone():
                    raise DomainError("AUTH-0033", "Actor has already decided", 403)
                challenge = conn.execute(
                    """SELECT *,expires_at>clock_timestamp() AS fresh FROM inv.approval_nonces
                    WHERE approval_id=%s AND actor_id=%s FOR UPDATE""",
                    (approval_id, principal.subject_id),
                ).fetchone()
                if (
                    not challenge
                    or not challenge["fresh"]
                    or challenge["consumed_at"] is not None
                    or not hmac.compare_digest(challenge["nonce_hash"], nonce_hash)
                ):
                    raise DomainError("AUTH-0034", "Approval challenge is invalid or expired", 403)
                conn.execute(
                    "UPDATE inv.approval_nonces SET consumed_at=clock_timestamp() WHERE approval_id=%s AND actor_id=%s",
                    (approval_id, principal.subject_id),
                )
                conn.execute(
                    "INSERT INTO inv.approval_votes(tenant_id,approval_id,actor_id,decision,nonce_hash) VALUES(%s,%s,%s,%s,%s)",
                    (
                        principal.tenant_id,
                        approval_id,
                        principal.subject_id,
                        decision,
                        nonce_hash,
                    ),
                )
                votes = conn.execute(
                    "SELECT count(*) AS count FROM inv.approval_votes WHERE approval_id=%s AND decision='approve'",
                    (approval_id,),
                ).fetchone()["count"]
                status = (
                    "rejected"
                    if decision == "reject"
                    else ("approved" if votes >= row["required_approvals"] else "pending")
                )
            row = conn.execute(
                "UPDATE inv.approval_requests SET status=%s WHERE approval_id=%s RETURNING *",
                (status, approval_id),
            ).fetchone()
            self._audit(conn, principal, row, "rejected" if decision == "reject" else "approved")
            if decision == "reject":
                self.runs._transition(
                    conn,
                    principal.tenant_id,
                    run,
                    "failed",
                    run["version"],
                    failure=approval_refusal(row, principal.subject_id),
                )
            response = self._save(conn, project_id, "approval.decide", key, view(row, conn))
            validate_contract("ApprovalView", response)
            return response

    def dispatch(
        self,
        principal,
        project_id,
        approval_id,
        workload,
        *,
        key,
        build_plan=None,
        build_evidence_id=None,
        build_authority_factory=None,
    ):
        approval_action = _approval_action(workload)
        build_request = workload.get("kind") == "BuildRequest"
        direct_authority = build_plan is not None and build_evidence_id is not None
        factory_authority = build_authority_factory is not None
        if build_request != (direct_authority or factory_authority) or (
            direct_authority and factory_authority
        ):
            raise DomainError("VAL-0003", "Exact build admission documents are required", 422)
        if workload["tenantId"] != principal.tenant_id or workload["projectId"] != project_id:
            raise DomainError("AUTH-0011", "Action scope differs", 403)
        action_hash = action_digest(approval_action)
        dispatch_payload = {"approval": approval_id, "actionDigest": action_hash}
        if direct_authority:
            dispatch_payload.update(
                {
                    "buildPlanDigest": digest(build_plan),
                    "buildEvidenceId": build_evidence_id,
                }
            )
        with self.db.transaction(principal.tenant_id) as conn:
            prior = self._ledger(
                conn,
                principal,
                project_id,
                "approval.dispatch",
                key,
                dispatch_payload,
            )
            run, row = self._locked(conn, approval_id, project_id)
            from .shard_recovery import require_recovery_admission

            require_recovery_admission(conn, self.db, run["run_id"])
            from .business_handoff import require_handoff

            require_handoff(conn, self.db, run["run_id"])
            from .workspace_start import require_start_admission

            require_start_admission(conn, self.db, run["run_id"])
            voters = conn.execute(
                "SELECT actor_id FROM inv.approval_votes WHERE approval_id=%s AND decision='approve' ORDER BY actor_id",
                (approval_id,),
            ).fetchall()
            for subject in sorted({principal.subject_id} | {v["actor_id"] for v in voters}):
                self._grant(
                    conn,
                    project_id,
                    subject,
                    "can_request" if subject == principal.subject_id else "can_approve",
                )
            if principal.subject_id != row["requester_id"] or action_hash != row["action_digest"]:
                raise DomainError("AUTH-0011", "Approval and action do not match", 403)
            if "modelInput" in workload:
                from .model_runtime import approved_model
                approved_model(conn, run, workload, self.db.recovery_epoch,
                               database=self.db, requester=principal.subject_id)
            if prior is not None:
                return prior
            self._current(conn, run, row, {"approved"})
            reviewed_workload, reviewed_policy, _ = self._review_documents(conn, row)
            if reviewed_workload != workload:
                raise DomainError("AUTH-0032", "Approval review snapshot binding differs")
            actors = sa.run_actors(conn, row, voters, used=False)
            if sa.single(row):
                for actor in actors:
                    self._grant(conn, project_id, actor, "can_approve")
            elif len(voters) < row["required_approvals"] or any(
                v["actor_id"] == principal.subject_id for v in voters
            ):
                raise DomainError("AUTH-0033", "Distinct approval quorum is missing", 403)
            command_id = str(uuid4())
            conn.execute(
                "INSERT INTO inv.approval_dispatches(tenant_id,approval_id,command_id) VALUES(%s,%s,%s)",
                (principal.tenant_id, approval_id, command_id),
            )
            row = conn.execute(
                "UPDATE inv.approval_requests SET status='dispatched' WHERE approval_id=%s RETURNING *",
                (approval_id,),
            ).fetchone()
            result = {
                "commandId": command_id,
                "approvalId": approval_id,
                "runId": run["run_id"],
                "tenantId": principal.tenant_id,
                "projectId": project_id,
                "actionDigest": action_hash,
                "policyVersion": row["policy_version"],
                "recoveryEpoch": self.db.recovery_epoch,
                "expiresAt": row["expires_at"].isoformat(),
            }
            event(
                conn,
                principal.tenant_id,
                run["run_id"],
                "inv.command.authorized",
                result,
            )
            self._audit(conn, principal, row, "dispatched")
            self.runs._transition(conn, principal.tenant_id, run, "scheduled", run["version"])
            if build_request:
                # The human approval and immutable build admission commit together.
                # No HTTP route accepts BuildRequest/BuildPlan documents.
                approved_decision = deepcopy(reviewed_policy)
                approved_decision["approvedBy"] = sorted(actors)
                if factory_authority:
                    build_plan, build_evidence_id = build_authority_factory(
                        conn, run, approved_decision, reviewed_workload
                    )
                from .build_product_runtime import TrustedBuildAdmissionEntry

                TrustedBuildAdmissionEntry(self.db).record_committed(
                    principal,
                    workload,
                    build_plan,
                    approved_decision,
                    policy_version=row["policy_version"],
                    run_id=run["run_id"],
                    evidence_id=build_evidence_id,
                    connection=conn,
                )
            return self._save(conn, project_id, "approval.dispatch", key, result)

    def expire(self, tenant_id, project_id, approval_id):
        # Deterministic reconciler, no user-authored effect or privilege change.
        with self.db.transaction(tenant_id) as conn:
            run, row = self._locked(conn, approval_id, project_id)
            now = conn.execute("SELECT clock_timestamp() AS now").fetchone()["now"]
            if row["status"] not in {"pending", "approved"} or row["expires_at"] > now:
                return False
            row = conn.execute(
                "UPDATE inv.approval_requests SET status='expired' WHERE approval_id=%s RETURNING *",
                (approval_id,),
            ).fetchone()
            self._audit(conn, Principal(tenant_id, "system:approval-expiry"), row, "expired")
            if run["state"] == "awaiting_approval":
                self.runs._transition(
                    conn,
                    tenant_id,
                    run,
                    "failed",
                    run["version"],
                    failure=approval_refusal(row, "system:approval-expiry"),
                )
            return True
