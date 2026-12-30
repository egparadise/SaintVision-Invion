"""Evidence for Runs that end as ``failed``: what failed, or what was refused.

``RunStore._transition`` is the only code that ends a Run, and it refuses the
``failed`` state without a :class:`Failure`.  The Evidence row and the state change
therefore commit together or not at all.

``failed``  the Node ran the command, or its output could not be verified.
``denied``  the work was refused or lost its authority before any transmission.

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


def derived_id(seed):
    value = int.from_bytes(hashlib.sha256(seed.encode()).digest()[:16], "big")
    result = ""
    for _ in range(26):
        result = ALPHABET[value & 31] + result
        value >>= 5
    return "evd_" + result


def failure_id(run_id):
    """A Run fails at most once, so its failure has exactly one possible identity."""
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
    """Insert the one failure envelope of this Run in the caller's transaction."""
    evidence_id = failure_id(run_id)
    observed = (
        failure.observed_at or conn.execute("SELECT clock_timestamp() AS now").fetchone()["now"]
    )
    envelope = {
        "evidenceId": evidence_id,
        "tenantId": str(tenant_id),
        "runId": run_id,
        "traceId": hashlib.sha256(
            ("inv.trace:" + (failure.command_id or run_id)).encode()
        ).hexdigest()[:32],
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
        """INSERT INTO inv.evidence(tenant_id,run_id,evidence_id,envelope,command_id)
        VALUES(%s,%s,%s,%s,%s)""",
        (tenant_id, run_id, evidence_id, Jsonb(envelope), failure.command_id),
    )
    return evidence_id


def recorded_failure(conn, run_id):
    """The stored failure envelope, or None: earlier failures have no Evidence."""
    row = conn.execute(
        "SELECT envelope FROM inv.evidence WHERE run_id=%s AND evidence_id=%s",
        (run_id, failure_id(run_id)),
    ).fetchone()
    return row["envelope"] if row else None


def with_failure_evidence(conn, run, error):
    """Name the recorded reason on an error caused by a Run that already failed."""
    if run["state"] == "failed":
        envelope = recorded_failure(conn, run["run_id"])
        error.evidence_id = envelope["evidenceId"] if envelope else None
    return error
