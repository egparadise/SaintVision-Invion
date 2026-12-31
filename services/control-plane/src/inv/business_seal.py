"""Read a completed kernel attempt for an already authorised business seal."""

import hashlib
import json

from .approvals import Principal
from .errors import DomainError
from .outcomes import AFTER_START, CLOSING, failure_id
from .result_view import ResultView


def file_version(ticket, path):
    # An opaque binding fits the existing version column even for long paths.
    identity = [ticket[k] for k in ("project_id", "run_id", "attempt", "evidence_id",
                                    "object_id", "provider_id", "content_hash")]
    return "workspace-v1:" + hashlib.sha256(json.dumps([*identity, path], separators=(",", ":")).encode()).hexdigest()


def read_pinned_file(view, principal, project_id, record, pin):
    """Resolve a sealed identity only inside the caller's current authorized output."""
    from saintvision.api.problem import CanonicalProblem

    if not (pin.object_version or "").startswith("workspace-v1:"):
        return None
    actor = Principal(str(principal.tenant_id), principal.external_subject)
    try:
        ticket, files = view.stored_files(actor, record.run_id, project_id)
    except DomainError as exc:
        if exc.status == 403:
            raise CanonicalProblem("AUTH-0030", 403, "Project permission unavailable.") from None
        if exc.status >= 500:
            raise CanonicalProblem("SYS-0001", 503, "Stored output unavailable.", retryable=True) from None
        return None
    if (not files or ticket["evidence_id"] != record.evidence_id
            or ticket["attempt"] != record.attempt_count):
        return None
    return next((data for path, data in files[1].items()
                 if file_version(ticket, path) == pin.object_version), None)


def confirmed_outcome(database, principal, project_id, run):
    from saintvision.api.problem import CanonicalProblem
    from saintvision.services.records import KernelFile, KernelOutcome

    # W1 already holds the public Run lock. Do not take a kernel Run lock
    # behind it (cancellation takes these in the opposite order). Only terminal states
    # and durable receipts are eligible. A lost connection is not a stop.
    tenant = str(principal.tenant_id)
    try:
        with database.transaction(tenant) as conn:
            current = conn.execute(
                """SELECT r.run_id, r.attempt, r.state
                     FROM inv.business_runs b
                     JOIN inv.runs r USING (tenant_id, project_id, run_id)
                     JOIN inv.business_projects p USING (tenant_id, project_id)
                     JOIN inv.business_subjects s ON s.tenant_id = b.tenant_id
                     JOIN inv.project_grants g ON (g.tenant_id,g.project_id,g.subject_id)
                         = (b.tenant_id,b.project_id,s.subject_id)
                    WHERE b.tenant_id=%s AND b.project_id=%s AND b.run_id=%s
                      AND b.workspace_id=%s AND r.state IN ('succeeded','failed','cancelled')
                      AND p.enabled AND s.enabled AND s.user_id=%s AND s.subject_id=%s
                      AND g.enabled AND (g.can_request OR g.can_approve)""",
                (tenant, project_id, run.run_id, run.workspace_id,
                 principal.user_id, principal.external_subject),
            ).fetchone()
            if not current:
                return None
            row = ResultView._current(conn, current)
            if not row or not row["receipt_id"] or not row["receipt"] or row["receipt"].get("stopped") is not True:
                return None
            receipt = row["receipt"]
            if (receipt["tenantId"], receipt["projectId"], receipt["runId"], receipt["commandId"]) != (
                tenant, project_id, run.run_id, str(row["command_id"])
            ):
                return None
            if current["state"] != "succeeded":
                return _failure(conn, principal, current, row)
            if (not current["attempt"] or not row["completed_at"] or receipt.get("processStarted") is not True
                    or receipt.get("reason") != "exited" or receipt.get("exitCode") != 0
                    or not row["evidence"] or row["delivery"] is None):
                return None
            evidence = row["evidence"]
            if (evidence["tenantId"], evidence["runId"], evidence["result"], evidence["evidenceId"]) != (
                tenant, run.run_id, "succeeded", row["evidence_id"]
            ):
                return None
            ticket = ResultView._download_ticket(row, dict(current, project_id=project_id))
            # The receipt is bound to the committed object. No provider I/O
            # while holding the business Run lock. Verification rereads storage.
            files = ResultView._files(row, ResultView._output(row))
            pins = tuple(KernelFile(file_version(ticket, f["path"]), f["sha256"], f["sizeBytes"])
                         for f in files[0]["files"]) if files else ()
            return KernelOutcome(principal.tenant_id, run.run_id, current["attempt"],
                                 row["evidence_id"], "succeeded", "completed", pins)
    except DomainError as exc:
        if exc.status == 503:
            raise CanonicalProblem(exc.code, 503, "Run verification unavailable.", retryable=exc.retryable) from None
        raise CanonicalProblem("GRAPH-0002", 409, "Run evidence could not be verified.") from None


def _failure(conn, principal, current, row):
    """Keep a Run decision distinct from its later physical stop."""
    from saintvision.services.records import KernelOutcome

    if row["completed_at"] or row["evidence_id"]:
        return None
    run_id = current["run_id"]
    eid = failure_id(run_id)
    fact = conn.execute(
        """SELECT e.command_id, e.envelope, x.stop_cause, x.node_state
           FROM inv.evidence e
           LEFT JOIN inv.execution_sessions x ON x.tenant_id=e.tenant_id AND x.command_id=%s
           WHERE e.tenant_id=%s AND e.run_id=%s AND e.evidence_id=%s""",
        (row["command_id"], principal.tenant_id, run_id, eid),
    ).fetchone()
    if not fact:
        return None
    evidence = fact["envelope"]
    if (evidence["tenantId"], evidence["runId"], evidence["evidenceId"]) != (
        str(principal.tenant_id), run_id, eid
    ) or evidence["result"] not in {"failed", "denied"}:
        return None
    # A decision after launch is recorded against the Run itself. Other
    # failures must name exactly the command whose stop we just checked.
    if fact["command_id"] is None:
        if evidence["action"] not in AFTER_START or not current["attempt"]:
            return None
    elif str(fact["command_id"]) != str(row["command_id"]):
        return None
    if (current["state"] == "cancelled") != (evidence["action"] in CLOSING):
        return None
    if fact["node_state"] is not None and fact["node_state"] != "stopped":
        return None
    reason = fact["stop_cause"] or row["receipt"]["reason"]
    return KernelOutcome(principal.tenant_id, run_id, current["attempt"], eid, current["state"], reason)
