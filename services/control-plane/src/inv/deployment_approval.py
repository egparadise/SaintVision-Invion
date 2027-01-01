"""Deployment decisions belong to the kernel, never to an execution permit."""
from datetime import timezone

from .approvals import ApprovalStore, Principal, digest
from .business_auth import permission
from .errors import DomainError


def _scope(row):
    return dict(purpose="model-deployment-v1", tenantId=str(row["tenant_id"]),
                projectId=row["project_id"], modelId=row["model_id"],
                modelVersionId=row["model_version_id"], version=row["version"],
                contentSha256=row["content_sha256"], environment=row["environment"],
                approvalId=row["approval_id"], recoveryEpoch=str(row["recovery_epoch"]),
                expiresAt=row["expires_at"].astimezone(timezone.utc).isoformat())


def _refuse():
    raise DomainError("GRAPH-0002", "Deployment decision is unavailable")


class DeploymentDecisions(ApprovalStore):
    def decide(self, *, tenant, subject, user, project, model, version, version_id,
               content, environment, key=None, approval=None, expected=None):
        principal = Principal(str(tenant), subject)
        operation = "deployment.vote" if expected else "deployment.request"
        grade = "can_approve" if approval else "can_request"
        with self.db.transaction(str(tenant)) as conn:
            from .single_approval import mode, SINGLE
            if mode(conn, str(tenant))["mode"] == SINGLE:
                raise DomainError("AUTH-0033", "Model deployment requires independent approval", 403)
            self._grant(conn, project, subject, grade)
            if permission(conn, project, subject, grade, linked=True)["userId"] != user:
                raise DomainError("AUTH-0030", "Account mapping differs", 403)
            payload = [project, model, version, version_id, content, environment, approval, expected]
            prior = None
            if key:
                prior = self._ledger(conn, principal, project, operation, key, payload)
                if prior is not None:
                    # Re-observe the same decision. Never replay a stale clock or voter count.
                    approval = prior["approvalId"]
            snap = conn.execute(
                "SELECT * FROM public.model_registry_snapshot(%s,%s,%s)",
                (tenant, project, version_id),
            ).fetchone()
            if not snap or (snap["registry_model_id"], snap["registry_version"],
                            snap["content_hash"]) != (model, version, content) or snap["stage"] == "retired":
                _refuse()
            if approval is None:
                from saintvision.ids import new_id
                if not key or expected is not None:
                    _refuse()
                row = conn.execute(
                    """INSERT INTO public.deployment_approvals
                    (tenant_id,project_id,approval_id,model_id,model_version_id,version,
                     environment,content_sha256,requester,recovery_epoch,created_at,expires_at)
                    SELECT %s,%s,%s,%s,%s,%s,%s,%s,%s,%s,t,t+interval '5 minutes'
                    FROM (SELECT clock_timestamp() AS t) stamp RETURNING *""",
                    (tenant, project, new_id("approval"), model, version_id, version,
                     environment, content, subject, self.db.recovery_epoch),
                ).fetchone()
            else:
                row = conn.execute(
                    """SELECT * FROM public.deployment_approvals WHERE tenant_id=%s AND project_id=%s
                       AND approval_id=%s AND model_version_id=%s AND recovery_epoch=%s
                       AND model_id=%s AND version=%s AND content_sha256=%s FOR UPDATE""",
                    (tenant, project, approval, version_id, self.db.recovery_epoch, model, version, content),
                ).fetchone()
                if not row:
                    _refuse()
            scope = _scope(row)
            fingerprint = digest(scope)
            voters = {r["voter"] for r in conn.execute(
                "SELECT voter FROM public.deployment_votes WHERE tenant_id=%s AND approval_id=%s",
                (tenant, row["approval_id"]),
            )}
            if expected and prior is None:
                if subject == row["requester"]:
                    raise DomainError("AUTH-0030", "Requester cannot vote", 403)
                if not key or expected != fingerprint or subject in voters or len(voters) >= 2:
                    _refuse()
                self._grant(conn, project, row["requester"], "can_request")
                for voter in sorted(voters):
                    self._grant(conn, project, voter, "can_approve")
                conn.execute(
                    "INSERT INTO public.deployment_votes(tenant_id,approval_id,voter) VALUES(%s,%s,%s)",
                    (tenant, approval, subject),
                )
                voters.add(subject)
            observed = conn.execute("SELECT clock_timestamp() AS at").fetchone()["at"]
            if observed >= row["expires_at"]:
                _refuse()
            result = dict(**scope, approvalDigest=fingerprint, voteCount=len(voters),
                          isRequester=subject == row["requester"], hasVoted=subject in voters,
                          serverTime=observed.astimezone(timezone.utc).isoformat(),
                          remainingMs=int((row["expires_at"] - observed).total_seconds() * 1000))
            if key and prior is None:
                self._save(conn, project, operation, key, result)
            return result
