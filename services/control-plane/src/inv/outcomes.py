"""Evidence for Runs that end without success: what failed, or what was decided.

``RunStore._transition`` is the only code that ends a Run.  It refuses the ``failed``
state without a :class:`Failure`, and records one for a ``cancelled`` Run that this
system closed by its own decision.  The Evidence row and the state change commit
together or not at all.  A user's cancellation has its own event and audit records and
no Evidence.

``failed``  the named action did not work: a process, its verification, or a
            preparation step (``before-execution.*``).
``denied``  a policy, an approval or an operator's control refused the work.

``DECISIONS`` lists every action that is a decision of this system and not the outcome
of a process.  Such a row is neither an execution failure nor a success.

The envelope holds identifiers, digests and times.  Process output, error text,
command lines and user input never enter it; a reason is a fixed word of this code.
Runs that failed before this module existed have no Evidence and none is made up.
"""

from dataclasses import dataclass
import hashlib
import json
from psycopg.types.json import Jsonb
from .contracts import validate_contract
from .errors import DomainError
from .ids import ALPHABET


#: "This Run has no trace".  W3C declares the all-zero trace id invalid, so it can never
#: be a real one; EvidenceEnvelope.traceId has no other way to say so.
NO_TRACE = "0" * 32
#: ``policyDecisionId`` of a Run closed before anything was approved.  Its ``inputSha256``
#: then identifies the closed Run and is not the digest of an input.
NO_APPROVED_INPUT = "containment:v1"

START_AUTHORITY_LOST = "before-execution.start-authority-lost"
CHECKPOINT_UNSUPPORTED = "before-execution.checkpoint-unsupported"
#: Every decision taken before anything was sent to a Node, and its only result.
BEFORE_EXECUTION = {
    START_AUTHORITY_LOST: "denied",
    "before-execution.kill-switch": "denied",
    "before-execution.node-drain": "denied",
    "before-execution.reservation-expired": "failed",
    "before-execution.admission-refused": "denied",
    "before-execution.admission-error": "failed",
    CHECKPOINT_UNSUPPORTED: "denied",
    "before-execution.transmission-refused": "denied",
    "before-execution.transmission-error": "failed",
}
#: The same controls closing a Run whose execution may already have started.
RENEWAL_AUTHORITY_LOST = "during-execution.renewal-authority-lost"
AFTER_START = {
    "containment.kill-switch": "denied",
    "containment.node-drain": "denied",
    RENEWAL_AUTHORITY_LOST: "denied",
}
DECISIONS = {**BEFORE_EXECUTION, **AFTER_START}
#: Outcomes of a renewable execution.  They are failures of the execution, not decisions.
LOST_EXECUTION = {
    "during-execution.start-unconfirmed": "failed",
    "during-execution.renewal-expired": "failed",
    "during-execution.stop-cause-unknown": "failed",
}
#: The decisions that end a Run as ``cancelled``.
CLOSING = frozenset(DECISIONS) - {START_AUTHORITY_LOST, RENEWAL_AUTHORITY_LOST}
#: Action prefixes that no success may carry; every name under them is listed above.
RESERVED = ("before-execution.", "containment.", "during-execution.")


def derived_id(seed):
    value = int.from_bytes(hashlib.sha256(seed.encode()).digest()[:16], "big")
    result = ""
    for _ in range(26):
        result = ALPHABET[value & 31] + result
        value >>= 5
    return "evd_" + result


def failure_id(run_id):
    """A Run ends at most once, so its failure or decision has one possible identity."""
    return derived_id("inv.failure:" + run_id)


def record_digest(value):
    return hashlib.sha256(
        json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()
    ).hexdigest()


@dataclass(frozen=True)
class Failure:
    result: str
    action: str
    actor_id: str
    policy_decision_id: str
    input_sha256: str
    output_sha256: str
    observed_at: object = None
    command_id: str | None = None


def refused(error):
    """Authority said no.  Everything else is a technical reason, recorded as such."""
    return isinstance(error, str) and (error == "NODE-0074" or error.startswith(("AUTH-", "SEC-")))


def decision(conn, run, action, *, actor_id, command_id=None):
    """Why this system closed ``run``, bound to what had been approved for it.

    The envelope is linked to the admitted command only when that command was never
    sent: a decision is not the outcome of an execution that may have started.
    """
    source = (
        conn.execute(
            """SELECT command_id,action_digest AS input,policy_decision_id AS decided
            FROM inv.tool_claims WHERE run_id=%s AND (%s::uuid IS NULL OR command_id=%s::uuid)
            ORDER BY created_at DESC LIMIT 1""",
            (run["run_id"], command_id, command_id),
        ).fetchone()
        or conn.execute(
            """SELECT NULL AS command_id,action_digest AS input,policy_decision_id AS decided
            FROM inv.approval_requests WHERE run_id=%s ORDER BY bound_run_version DESC LIMIT 1""",
            (run["run_id"],),
        ).fetchone()
        or conn.execute(
            """SELECT NULL AS command_id,p.request_hash AS input,'shard-completion:v1' AS decided
            FROM inv.shard_parents s JOIN inv.shard_plans p USING(tenant_id,project_id,plan_id)
            WHERE s.run_id=%s""",
            (run["run_id"],),
        ).fetchone()
        or {
            "command_id": None,
            "decided": NO_APPROVED_INPUT,
            "input": record_digest(
                {
                    "purpose": "inv.containment.no-approved-input.v1",
                    "runId": run["run_id"],
                    "state": run["state"],
                    "version": run["version"],
                }
            ),
        }
    )
    command = source["command_id"] if action in BEFORE_EXECUTION else None
    return Failure(
        DECISIONS[action],
        action,
        actor_id,
        source["decided"],
        source["input"],
        record_digest({"runId": run["run_id"], "action": action}),
        command_id=str(command) if command else None,
    )


def evidence_trace(conn, run_id):
    """The trace stored with the Run, or the explicit statement that it has none."""
    row = conn.execute("SELECT trace_id FROM inv.runs WHERE run_id=%s", (run_id,)).fetchone()
    return (row and row["trace_id"]) or NO_TRACE


def require_success_envelope(conn, run_id, envelope, *, sealed=False):
    """A success is the outcome of an execution and names the trace of its own Run.

    ``sealed`` is for completing a result whose envelope was already stored.  An earlier
    release sealed a trace of its own making; that immutable value may still complete, but
    it can never claim that a traced Run has no trace.
    """
    if envelope["action"].startswith(RESERVED):
        raise DomainError("VERIFY-0002", "A decision cannot be recorded as a success", 422)
    known = evidence_trace(conn, run_id)
    if envelope["traceId"] != known and (not sealed or envelope["traceId"] == NO_TRACE):
        raise DomainError("VERIFY-0002", "Evidence trace differs from its Run", 422)


def command_failure(conn, command_id, reason, *, actor_id, action, result="failed"):
    """Bind the admitted input and, when the Node reported one, its stop receipt."""
    row = conn.execute(
        """SELECT c.action_digest,c.policy_decision_id,s.content_hash,s.recorded_at
        FROM inv.tool_claims c LEFT JOIN inv.node_stop_receipts s USING(tenant_id,command_id)
        WHERE c.command_id=%s""",
        (command_id,),
    ).fetchone()
    if not row:
        raise DomainError("VERIFY-0002", "Failure has no admitted command to bind")
    return Failure(
        result,
        action,
        actor_id,
        row["policy_decision_id"],
        row["action_digest"],
        # Without a receipt there is no physical outcome; bind the decision itself.
        row["content_hash"]
        or record_digest({"commandId": str(command_id), "reason": reason}),
        row["recorded_at"],
        str(command_id),
    )


def approval_refusal(row, actor_id):
    """``row`` is the approval request as it was just closed: rejected or expired."""
    return Failure(
        "denied",
        "approval." + row["status"],
        actor_id,
        row["policy_decision_id"],
        row["action_digest"],
        record_digest({"approvalId": row["approval_id"], "status": row["status"]}),
    )


def record_failure(conn, tenant_id, run_id, failure):
    """Insert the one failure or decision envelope of this Run in the caller's transaction."""
    if failure.action.startswith(RESERVED) and (
        {**DECISIONS, **LOST_EXECUTION}.get(failure.action) != failure.result
    ):
        raise DomainError("VERIFY-0002", "Unlisted reason cannot become Evidence", 422)
    evidence_id = failure_id(run_id)
    observed = (
        failure.observed_at or conn.execute("SELECT clock_timestamp() AS now").fetchone()["now"]
    )
    envelope = {
        "evidenceId": evidence_id,
        "tenantId": str(tenant_id),
        "runId": run_id,
        "traceId": evidence_trace(conn, run_id),
        "timestamp": observed.isoformat(),
        "actorId": failure.actor_id,
        "action": failure.action,
        "policyDecisionId": failure.policy_decision_id,
        "inputSha256": failure.input_sha256,
        "outputSha256": failure.output_sha256,
        "result": failure.result,
    }
    validate_contract("EvidenceEnvelope", envelope)
    if envelope["result"] not in {"failed", "denied"}:
        raise DomainError("VERIFY-0002", "A failed Run cannot record success", 422)
    conn.execute(
        """INSERT INTO inv.evidence(tenant_id,run_id,evidence_id,envelope,command_id,decision)
        VALUES(%s,%s,%s,%s,%s,%s)""",
        (
            tenant_id,
            run_id,
            evidence_id,
            Jsonb(envelope),
            failure.command_id,
            failure.action if failure.action in DECISIONS else None,
        ),
    )
    return evidence_id


def recorded_failure(conn, run_id):
    """The stored failure or decision envelope, or None: earlier Runs and user cancels have none."""
    row = conn.execute(
        "SELECT envelope FROM inv.evidence WHERE run_id=%s AND evidence_id=%s",
        (run_id, failure_id(run_id)),
    ).fetchone()
    return row["envelope"] if row else None


def with_failure_evidence(conn, run, error):
    """Name the recorded reason on an error caused by a Run that already ended without success."""
    if run["state"] in {"failed", "cancelled"}:
        envelope = recorded_failure(conn, run["run_id"])
        error.evidence_id = envelope["evidenceId"] if envelope else None
    return error
