"""Read a completed kernel attempt for an already authorised business seal."""

from .errors import DomainError
from .result_view import ResultView


def confirmed_success(database, principal, project_id, run):
    from saintvision.api.problem import CanonicalProblem
    from saintvision.services.records import KernelSuccess

    # W1 already holds the public Run lock. Do not take a kernel Run lock
    # behind it (cancellation takes these in the opposite order). Success is
    # terminal and both the attempt and its completion are immutable.
    tenant = str(principal.tenant_id)
    try:
        with database.transaction(tenant) as conn:
            current = conn.execute(
                """SELECT r.run_id, r.attempt
                     FROM inv.business_runs b
                     JOIN inv.runs r USING (tenant_id, project_id, run_id)
                     JOIN inv.business_projects p USING (tenant_id, project_id)
                     JOIN inv.business_subjects s ON s.tenant_id = b.tenant_id
                     JOIN inv.project_grants g ON (g.tenant_id,g.project_id,g.subject_id)
                         = (b.tenant_id,b.project_id,s.subject_id)
                    WHERE b.tenant_id=%s AND b.project_id=%s AND b.run_id=%s
                      AND b.workspace_id=%s AND r.state='succeeded' AND r.attempt>0
                      AND p.enabled AND s.enabled AND s.user_id=%s AND s.subject_id=%s
                      AND g.enabled AND (g.can_request OR g.can_approve)""",
                (tenant, project_id, run.run_id, run.workspace_id,
                 principal.user_id, principal.external_subject),
            ).fetchone()
            if not current:
                return None
            row = ResultView._current(conn, current)
            if not row or not row["completed_at"] or not row["receipt_id"]:
                return None
            receipt = row["receipt"]
            if (not receipt or receipt.get("processStarted") is not True
                    or receipt.get("reason") != "exited" or receipt.get("exitCode") != 0
                    or ResultView._output(row) is None):
                return None
            evidence = row["evidence"]
            if (evidence["tenantId"], evidence["runId"], evidence["result"], evidence["evidenceId"]) != (
                tenant, run.run_id, "succeeded", row["evidence_id"]
            ):
                return None
            return KernelSuccess(principal.tenant_id, run.run_id, current["attempt"], row["evidence_id"])
    except DomainError as exc:
        if exc.status == 503:
            raise CanonicalProblem(exc.code, 503, "Run verification unavailable.", retryable=exc.retryable) from None
        raise CanonicalProblem("GRAPH-0002", 409, "Run evidence could not be verified.") from None
