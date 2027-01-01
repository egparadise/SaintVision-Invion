"""Durable delivery: one start reservation, then observation/cancellation only.

All writers lock Run before the delivery row. Network calls never hold DB locks.
Only an authenticated physical receipt can close a delivery or release resources.
"""

from dataclasses import dataclass
from uuid import uuid4, UUID
import base64
import json
from psycopg.types.json import Jsonb
from . import single_approval as sa
from .approvals import ApprovalStore
from .errors import CheckpointUnsupported, DomainError
from .leases import assert_fences, lock_resources, lock_run
from .node_execution import seal_permit
from .outcomes import (
    CHECKPOINT_UNSUPPORTED,
    START_AUTHORITY_LOST,
    command_failure,
    decision,
    failure_id,
    refused,
)
from .runs import RunStore, event
from .sessions import (
    START_UNCONFIRMED,
    RenewalNotConfigured,
    SessionStore,
    channel_expiry,
    database_now,
    reference,
    require_long_run,
    seal_session,
    store_session,
)
from .tooling import NodePrincipal


def persist_delivery(conn, admitted, allocations, key, *, now, renewable=False):
    if renewable:
        instance, envelope = seal_session(admitted, allocations, key, now=now)
    else:
        instance, envelope = None, seal_permit(admitted, allocations, key, now=now)
    c = admitted.claim
    conn.execute(
        """INSERT INTO inv.execution_deliveries(tenant_id,project_id,run_id,node_id,command_id,envelope)
        VALUES(%s,%s,%s,%s,%s,%s)""",
        (
            c["tenantId"],
            c["projectId"],
            c["runId"],
            c["nodeId"],
            c["commandId"],
            Jsonb(envelope),
        ),
    )
    if instance is not None:
        store_session(conn, admitted, instance, envelope)
    event(
        conn,
        c["tenantId"],
        c["runId"],
        "inv.execution.enqueued",
        {"commandId": c["commandId"]},
    )


@dataclass(frozen=True)
class DeliveryAttempt:
    node: NodePrincipal
    project_id: str
    run_id: str
    command_id: str
    token: str
    operation: str
    envelope: dict
    #: Exact instance of a protocol 2 command; None for protocol 1.
    session: dict | None = None
    renewal: dict | None = None
    start_seconds: float = 0


START_READY = """status='online'
    AND heartbeat_at BETWEEN clock_timestamp()-interval '15 seconds' AND clock_timestamp()"""
#: A running execution outlives a missed heartbeat and a drain, not a quarantine.
RENEW_READY = "status IN ('online','draining')"


def current_authority(db, conn, row, run, claim, *, starting, renewal_cutoff=None):
    """Raise unless everything that admitted this command still stands.  Run is locked.

    With renewal_cutoff, False means observation only. No expired lease can
    authorize a signature or checkpoint. Only the sweep supplies this argument.
    ``RenewalNotConfigured`` is not a withdrawal: another worker may be configured for it.
    """
    approval = conn.execute(
        """SELECT a.* FROM inv.approval_requests a JOIN inv.approval_dispatches d
        ON (a.tenant_id,a.approval_id)=(d.tenant_id,d.approval_id)
        WHERE a.run_id=%s AND d.command_id=%s AND a.status='dispatched' FOR SHARE OF a""",
        (run["run_id"], row["command_id"]),
    ).fetchone()
    # Dispatch scheduled the Run; the start reservation then moved it to running.
    if not approval or approval["bound_run_version"] + (1 if starting else 2) != run["version"]:
        raise DomainError("AUTH-0041", "Run is not its current approved execution", 403)
    if str(claim["recovery_epoch"]) != db.recovery_epoch:
        raise DomainError("LEASE-0004", "Execution belongs to an old recovery epoch")
    allocations = json.loads(base64.b64decode(row["envelope"]["payload"]))["allocations"]
    proofs = {a["lease"]["leaseId"]: a["lease"]["fencingToken"] for a in allocations}
    from .containment import require_execution

    require_execution(conn)
    lock_resources(conn, [a["lease"]["resourceId"] for a in allocations])
    # Only the renewal sweep may inspect a disconnected or expired session.
    # It must still check revocations but cannot use that inspection to sign.
    sweeping = not starting and renewal_cutoff is not None
    ready = START_READY if starting else RENEW_READY
    node = conn.execute(
        f"""SELECT status FROM inv.nodes WHERE node_id=%s AND recovery_epoch=%s::uuid
        AND abs(clock_skew_seconds)<=5 AND (({ready}) OR (%s AND status='offline'))""",
        (row["node_id"], db.recovery_epoch, sweeping),
    ).fetchone()
    if not node:
        raise DomainError("RES-0006", "Node may not run this execution now", 503)
    expired = sweeping and database_now(conn) >= renewal_cutoff
    if not expired:
        assert_fences(conn, run["run_id"], proofs)
    voters = conn.execute(
        "SELECT actor_id FROM inv.approval_votes WHERE approval_id=%s AND decision='approve' ORDER BY actor_id",
        (approval["approval_id"],),
    ).fetchall()
    actors = sa.run_actors(conn, approval, voters, used=True)
    requester = approval["requester_id"]
    if (requester in actors and not sa.single(approval)) or len(actors) < approval["required_approvals"]:
        raise DomainError("AUTH-0033", "Distinct approval quorum is missing", 403)
    store = ApprovalStore(db)
    if requester in actors:
        store._grant(conn, row["project_id"], requester, "can_approve")
    for actor in sorted(actors | {requester}):
        store._grant(
            conn,
            row["project_id"],
            actor,
            "can_request" if actor == requester else "can_approve",
        )
    model = conn.execute(
        "SELECT workload,snapshot FROM inv.model_runtime_inputs WHERE run_id=%s", (run["run_id"],)
    ).fetchone()
    if model and starting:
        from .model_runtime import approved_model

        approved_model(
            conn,
            run,
            model["workload"],
            db.recovery_epoch,
            node_id=row["node_id"],
            requester=requester,
            database=db,
            proofs=proofs,
        )
    elif model:
        # The approved bytes were frozen into the start permit.  Where they were read from
        # may move or rotate its certificate without revoking this execution.
        from .business_auth import permission
        from .model_execution_registry import still_released
        from .model_runtime import require_model_reference

        require_model_reference(conn, run, model["workload"])
        permission(conn, row["project_id"], requester, "can_request", linked=True)
        if not still_released(
            conn,
            db,
            str(row["tenant_id"]),
            row["project_id"],
            bytes(model["snapshot"]),
            model["workload"]["workspaceId"],
        ):
            raise RenewalNotConfigured
    return not expired and node["status"] != "offline"


#: Node answers to a start that cannot turn into an acceptance of the same bytes in time.
START_REFUSED = frozenset({"NODE-0073", "NODE-0074"})


class DeliveryQueue:
    def __init__(self, database, sessions=None):
        self.db, self.sessions = database, sessions or SessionStore(database)

    def _can_start(self, conn, row, run, claim, now):
        if run["state"] != "scheduled" or claim["not_after"] <= now:
            return False
        try:
            current_authority(self.db, conn, row, run, claim, starting=True)
        except DomainError:
            return False
        return (
            claim["not_after"] > conn.execute("SELECT clock_timestamp() AS now").fetchone()["now"]
        )

    def acquire(self, tenant_id, *, command_id=None, control_only=False):
        if command_id is not None:
            command_id = str(UUID(command_id))
        with self.db.transaction(tenant_id) as conn:
            # An active start can be preempted by one cancel worker. Otherwise a
            # worker lease must expire before observation can take it over.
            run = conn.execute(
                """SELECT r.*,q.command_id AS selected_command_id FROM inv.runs r JOIN inv.execution_deliveries q
                ON (r.tenant_id,r.run_id)=(q.tenant_id,q.run_id)
                WHERE q.phase IN ('queued','uncertain') AND (%s::uuid IS NULL OR q.command_id=%s::uuid)
                AND (NOT %s OR r.state IN ('cancelled','failed') OR q.operation='cancel')
                AND (q.phase<>'queued' OR r.state IN ('failed','cancelled') OR q.operation='cancel'
                     OR NOT EXISTS (SELECT 1 FROM inv.node_renewal_fences f
                         WHERE f.tenant_id=q.tenant_id AND f.node_id=q.node_id
                         AND f.phase IN ('waiting','restarting','isolated')))
                AND ((q.next_attempt_at<=clock_timestamp() AND (q.lease_until IS NULL OR q.lease_until<=clock_timestamp()))
                 OR (r.state='cancelled' AND q.operation='execute')
                 OR (r.state='cancelled' AND q.operation='observe' AND EXISTS(SELECT 1 FROM inv.execution_sessions s
                   WHERE (s.tenant_id,s.command_id)=(q.tenant_id,q.command_id))))
                ORDER BY q.created_at,q.command_id LIMIT 1 FOR UPDATE OF r SKIP LOCKED""",
                (command_id, command_id, control_only),
            ).fetchone()
            if not run:
                return None
            row = conn.execute(
                "SELECT * FROM inv.execution_deliveries WHERE command_id=%s AND phase IN ('queued','uncertain') FOR UPDATE",
                (run["selected_command_id"],),
            ).fetchone()
            if not row or (command_id is not None and str(row["command_id"]) != command_id):
                return None
            now = conn.execute("SELECT clock_timestamp() AS now").fetchone()["now"]
            session = conn.execute(
                "SELECT * FROM inv.execution_sessions WHERE command_id=%s FOR UPDATE",
                (row["command_id"],),
            ).fetchone()
            # A protocol 2 observation is read-only and may be days from the end, so a
            # cancellation does not wait for its next turn either.
            takeover = run["state"] == "cancelled" and (
                row["operation"] == "execute" or (session and row["operation"] == "observe")
            )
            if not takeover and (
                row["next_attempt_at"] > now
                or (row["lease_until"] is not None and row["lease_until"] > now)
            ):
                return None
            if conn.execute(
                "SELECT 1 FROM inv.node_stop_receipts WHERE command_id=%s",
                (row["command_id"],),
            ).fetchone():
                self._stopped(conn, row)
                return None
            claim = conn.execute(
                "SELECT * FROM inv.tool_claims WHERE command_id=%s",
                (row["command_id"],),
            ).fetchone()
            operation = (
                "cancel"
                if run["state"] in {"cancelled", "failed"} or row["operation"] == "cancel"
                else "observe"
            )
            if row["phase"] == "queued" and not control_only and operation != "cancel":
                from .node_renewal import admission_closed

                # Preserve a queued job rather than interpreting this temporary
                # maintenance hold as a revoked authorization and cancelling it.
                if admission_closed(conn, tenant_id, row["node_id"]):
                    return None
            if session and row["phase"] == "queued" and not control_only and operation == "observe":
                if self._wait_for_slot(conn, row, claim, now):
                    return None
            may_start = (
                not control_only
                and row["phase"] == "queued"
                and self._can_start(conn, row, run, claim, now)
            )
            renewal = None
            if may_start and session:
                # Again, now that _can_start holds the Node row every first reservation needs.
                if self._wait_for_slot(conn, row, claim, now):
                    return None
                try:
                    renewal = self.sessions.issue(
                        conn,
                        session,
                        claim,
                        channel_expiry(conn, row["node_id"], self.db.recovery_epoch),
                    )
                except DomainError:
                    may_start = False
            if row["phase"] == "queued" and not may_start:
                # No transmission was reserved. An invalidated admission must
                # obtain a Node tombstone, not observe an unseen command forever.
                # Keep all leases until the authenticated physical receipt.
                operation = "cancel"
                if run["state"] not in {"succeeded", "failed", "cancelled"}:
                    RunStore(self.db)._transition(
                        conn,
                        tenant_id,
                        run,
                        "failed",
                        run["version"],
                        failure=command_failure(
                            conn,
                            row["command_id"],
                            "start_authority_lost",
                            actor_id="delivery-queue:v1",
                            action=START_AUTHORITY_LOST,
                            result="denied",
                        ),
                    )
                    event(
                        conn,
                        tenant_id,
                        run["run_id"],
                        "inv.execution.start_authority_lost",
                        {
                            "commandId": str(row["command_id"]),
                            "action": "cancel_and_await_receipt",
                            "evidenceId": failure_id(run["run_id"]),
                        },
                    )
            if may_start and not session:
                # _can_start holds the Node row lock. All first reservations on
                # that Node serialize here, matching its single execution slot.
                if conn.execute(
                    """SELECT 1 FROM inv.execution_deliveries d WHERE node_id=%s AND command_id<>%s
                    AND phase='uncertain' AND operation='execute' AND lease_until>clock_timestamp()
                    AND NOT EXISTS(SELECT 1 FROM inv.execution_sessions s
                      WHERE (s.tenant_id,s.command_id)=(d.tenant_id,d.command_id)) LIMIT 1""",
                    (row["node_id"], row["command_id"]),
                ).fetchone():
                    return None
            if may_start:
                operation = "execute"
                # Record logical attempt ownership before any network side effect.
                # Running means an attempt is in flight; physical start remains
                # unknown until Node evidence arrives. Replays never increment it.
                current = RunStore(self.db)._transition(
                    conn, tenant_id, run, "running", run["version"]
                )
                allocations = json.loads(base64.b64decode(row["envelope"]["payload"]))[
                    "allocations"
                ]
                conn.execute(
                    """INSERT INTO inv.execution_attempts
                    (tenant_id,project_id,run_id,node_id,command_id,attempt,proofs)
                    VALUES(%s,%s,%s,%s,%s,%s,%s)""",
                    (
                        tenant_id,
                        row["project_id"],
                        run["run_id"],
                        row["node_id"],
                        row["command_id"],
                        current["attempt"],
                        Jsonb(
                            {a["lease"]["leaseId"]: a["lease"]["fencingToken"] for a in allocations}
                        ),
                    ),
                )
            token = str(uuid4())
            conn.execute(
                """UPDATE inv.execution_deliveries SET phase='uncertain',operation=%s,worker_token=%s,
                lease_until=clock_timestamp()+interval '45 seconds',attempts=attempts+1,
                updated_at=clock_timestamp(),
                last_error_code=CASE WHEN %s='observe' THEN last_error_code END
                WHERE command_id=%s""",
                (operation, token, operation, row["command_id"]),
            )
            event(
                conn,
                tenant_id,
                run["run_id"],
                "inv.execution.delivery_reserved",
                {"commandId": str(row["command_id"]), "operation": operation},
            )
            return DeliveryAttempt(
                NodePrincipal(tenant_id, row["node_id"]),
                row["project_id"],
                run["run_id"],
                str(row["command_id"]),
                token,
                operation,
                row["envelope"],
                reference(session, claim) if session else None,
                renewal,
                (claim["not_after"] - now).total_seconds() if renewal else 0,
            )

    def _wait_for_slot(self, conn, row, claim, now):
        """Leave a renewable start queued.  Its admission deadline still ends the wait."""
        # Never start what this worker could not renew; one that can may still take it.
        ready = self.sessions.authority is not None and self.sessions.authority.covers(claim)
        try:
            ready = ready and self.sessions.slot(
                conn, row, require_long_run(conn, row["node_id"])
            )
        except DomainError:
            ready = False
        if ready or claim["not_after"] <= now:
            return False
        conn.execute(
            "UPDATE inv.execution_deliveries SET next_attempt_at=least(%s,clock_timestamp()+interval '1 second') WHERE command_id=%s",
            (claim["not_after"], row["command_id"]),
        )
        return True

    def _stopped(self, conn, row):
        conn.execute(
            """UPDATE inv.execution_deliveries SET phase='stopped',operation=NULL,worker_token=NULL,
            lease_until=NULL,last_error_code=NULL,updated_at=clock_timestamp() WHERE command_id=%s""",
            (row["command_id"],),
        )
        event(
            conn,
            str(row["tenant_id"]),
            row["run_id"],
            "inv.execution.delivery_stopped",
            {"commandId": str(row["command_id"])},
        )

    def finish(self, attempt, *, error_code=None, not_sent=False, checkpoint_unsupported=False):
        with self.db.transaction(attempt.node.tenant_id) as conn:
            run = lock_run(conn, attempt.run_id, attempt.project_id)
            row = conn.execute(
                "SELECT * FROM inv.execution_deliveries WHERE command_id=%s FOR UPDATE",
                (attempt.command_id,),
            ).fetchone()
            if row and row["phase"] == "withdrawn":
                return "withdrawn"
            if not row or row["phase"] == "stopped":
                return "stopped" if row else "unknown"
            if str(row["worker_token"]) != attempt.token:
                return "superseded"
            if conn.execute(
                "SELECT 1 FROM inv.node_stop_receipts WHERE command_id=%s",
                (attempt.command_id,),
            ).fetchone():
                self._stopped(conn, row)
                return "stopped"
            if not_sent and attempt.operation == "execute":
                evidence_id = None
                if run["state"] not in {"succeeded", "failed", "cancelled"}:
                    RunStore(self.db)._transition(
                        conn,
                        attempt.node.tenant_id,
                        run,
                        "cancelled",
                        run["version"],
                        failure=decision(
                            conn,
                            run,
                            CHECKPOINT_UNSUPPORTED
                            if checkpoint_unsupported
                            else "before-execution.transmission-"
                            + ("refused" if refused(error_code) else "error"),
                            actor_id="delivery-queue:v1",
                            command_id=attempt.command_id,
                        ),
                    )
                    evidence_id = failure_id(run["run_id"])
                conn.execute(
                    """UPDATE inv.execution_deliveries SET operation='cancel',worker_token=NULL,lease_until=NULL,
                    next_attempt_at=clock_timestamp(),last_error_code=%s,updated_at=clock_timestamp() WHERE command_id=%s""",
                    (error_code, attempt.command_id),
                )
                event(
                    conn,
                    attempt.node.tenant_id,
                    attempt.run_id,
                    "inv.execution.preflight_cancelled",
                    {
                        "commandId": attempt.command_id,
                        "errorCode": error_code,
                        "evidenceId": evidence_id,
                    },
                )
                return "uncertain"
            # A transport return is not proof. NodeDelivery must first commit its
            # authenticated receipt; no receipt leaves the queue uncertain.
            conn.execute(
                """UPDATE inv.execution_deliveries SET worker_token=NULL,lease_until=NULL,
                next_attempt_at=clock_timestamp()+least(power(2,least(attempts,5)),30)*interval '1 second',
                last_error_code=%s,updated_at=clock_timestamp() WHERE command_id=%s""",
                (error_code or "NODE-0060", attempt.command_id),
            )
            if attempt.session is None:
                return "uncertain"
            return self._followed(conn, run, attempt, error_code)

    def _followed(self, conn, run, attempt, error_code):
        """A renewable execution is polled, so a clean answer without a stop is progress."""
        session = conn.execute(
            "SELECT * FROM inv.execution_sessions WHERE command_id=%s FOR UPDATE",
            (attempt.command_id,),
        ).fetchone()
        if (
            attempt.operation == "execute"
            and error_code in START_REFUSED
            and run["state"] == "running"
            and session["ended_reason"] is None
        ):
            # The Node said no within the admission.  That is not a stop: the tombstone and
            # its receipt still have to come before the leases are released.
            self.sessions.fail(
                conn, run, session, START_UNCONFIRMED, "start_unconfirmed", error_code=error_code
            )
            return "uncertain"
        soon = attempt.operation == "cancel" or session["acked_sequence"] == 0
        conn.execute(
            """UPDATE inv.execution_deliveries SET last_error_code=%s,
            next_attempt_at=least(next_attempt_at,clock_timestamp()+%s*interval '1 second')
            WHERE command_id=%s""",
            (error_code, (2 if error_code else 1) if soon else 10, attempt.command_id),
        )
        return "uncertain" if error_code else "progress"


class DeliveryWorker:
    def __init__(self, database, delivery, *, output_provider=None):
        self.delivery = delivery
        #: Protocol 2 transport of the same Node channel; absent in protocol 1 fixtures.
        self.long_runs = getattr(delivery, "long_runs", None)
        self.queue = DeliveryQueue(
            database, self.long_runs.sessions if self.long_runs is not None else None
        )
        from .output_ingestion import OutputIngestion

        self.outputs = OutputIngestion(database, output_provider)
        from .shard_completion import ShardCompletion

        self.parents = ShardCompletion(database, output_provider)

    def once(self, tenant_id, *, command_id=None, control_only=False):
        from .containment import ContainmentReconciler

        reconciled = ContainmentReconciler(self.queue.db).once(tenant_id)
        attempt = self.queue.acquire(tenant_id, command_id=command_id, control_only=control_only)
        if attempt is None:
            if control_only:
                return reconciled
            outcome = self.outputs.once(tenant_id, command_id=command_id)
            parent = self.parents.once(tenant_id, command_id=command_id)
            return outcome if outcome != "idle" else parent if parent != "idle" else reconciled
        error, not_sent, unsupported = None, False, False
        try:
            if attempt.session is not None:
                if self.long_runs is None:
                    raise DomainError("NODE-0070", "Renewable delivery is unavailable", 503)
                self.long_runs.deliver(attempt, checkpoint_provider=self.outputs.provider)
            else:
                self.delivery.deliver(
                    attempt.node,
                    attempt.envelope,
                    observation_only=attempt.operation == "observe",
                    cancel_only=attempt.operation == "cancel",
                )
        except Exception as exc:
            error = exc.code if isinstance(exc, DomainError) else "SYS-0001"
            not_sent = isinstance(exc, DomainError) and getattr(exc, "not_sent", False)
            unsupported = isinstance(exc, CheckpointUnsupported)
        outcome = self.queue.finish(
            attempt, error_code=error, not_sent=not_sent, checkpoint_unsupported=unsupported
        )
        if outcome == "stopped" and not control_only:
            self.outputs.once(tenant_id, command_id=attempt.command_id)
            self.parents.once(tenant_id, command_id=attempt.command_id)
        return outcome
