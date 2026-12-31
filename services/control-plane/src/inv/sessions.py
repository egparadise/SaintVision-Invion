"""Renewable execution sessions: when protocol 2 may start, renew, and must end (ADR-101).

One transaction decides one Run and commits before anything is signed or sent, so a
rolled back lease extension never leaves a signature behind.  Lock order is the delivery
order: Run -> delivery -> session -> approval -> Node/resources -> channel -> grants.
A session row is a leaf: an observation may lock it alone.

A renewal needs current authority but no fresh heartbeat.  Freshness admits a start; a
missed observation must not end work that nobody revoked.
"""

from dataclasses import dataclass, field
from datetime import timedelta
from uuid import uuid4

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from .errors import DomainError
from .leases import lock_run
from .outcomes import RENEWAL_AUTHORITY_LOST, command_failure, decision, failure_id
from .renewals import (
    MAX_LEASE_WINDOW_SECONDS,
    PREPARE_SECONDS,
    SKEW_SECONDS,
    key_id,
    permit_digest,
    seal_renewal,
    seal_start,
)
from .runs import RunStore, event

RENEW_SECONDS = 10
#: Kept on top of the renewed deadline so that a lease outlives the execution it covers.
LEASE_MARGIN_SECONDS = 15
#: Too little certificate life left to carry another renewal: the channel is ending.
CERTIFICATE_FLOOR_SECONDS = 10
#: Non-participating executions retain their original receipt grace period.
LOST_CONTACT_SECONDS = 600

START_UNCONFIRMED = "during-execution.start-unconfirmed"
RENEWAL_EXPIRED = "during-execution.renewal-expired"
STOP_CAUSE_UNKNOWN = "during-execution.stop-cause-unknown"
ACTOR = "execution-renewal:v1"


class RenewalNotConfigured(Exception):
    """This worker's own settings do not cover the execution.  Nobody withdrew anything."""


@dataclass(frozen=True)
class RenewalAuthority:
    """The renewal-only keys and the exact configurations this worker renews.

    These are settings of one process, so a worker that lacks one leaves the execution to
    the others.  Only what the database records can withdraw it.

    The first key starts new executions.  The others only finish what they started: PID 1
    trusts exactly the key its execution began with.
    """

    signing_keys: tuple = field(repr=False)
    policy_versions: frozenset
    profile_versions: frozenset

    def __post_init__(self):
        if (
            type(self.signing_keys) is not tuple
            or not 1 <= len(self.signing_keys) <= 2
            or any(not isinstance(key, Ed25519PrivateKey) for key in self.signing_keys)
            or len(self.keys) != len(self.signing_keys)
        ):
            raise ValueError("One or two distinct Ed25519 renewal keys required")
        for versions in (self.policy_versions, self.profile_versions):
            if (
                type(versions) is not frozenset
                or not versions
                or any(not isinstance(v, str) or not 1 <= len(v) <= 200 for v in versions)
            ):
                raise ValueError("Explicit renewable versions required")

    @property
    def keys(self):
        return {key_id(key.public_key()): key for key in self.signing_keys}

    @property
    def key_id(self):
        return next(iter(self.keys))

    def covers(self, claim):
        return (
            claim["policy_version"] in self.policy_versions
            and claim["profile_version"] in self.profile_versions
        )

    def seal(self, renewal):
        return seal_renewal(
            renewal["payload"],
            lease_window_seconds=renewal["leaseWindowSeconds"],
            signing_key=self.keys[renewal["keyId"]],
        )


def require_long_run(conn, node_id):
    """Operator limits of a Node that may run protocol 2, unless a redeploy closed the gate."""
    limits = conn.execute(
        "SELECT protocol_max,max_concurrent FROM inv.node_execution_limits WHERE node_id=%s",
        (node_id,),
    ).fetchone()
    if not limits or limits["protocol_max"] < 2:
        # Never shortened to protocol 1: the approved duration would silently change.
        raise DomainError("NODE-0070", "Node does not accept renewable executions", 409)
    if conn.execute("SELECT long_run_closed FROM inv.tenant_controls").fetchone()["long_run_closed"]:
        raise DomainError(
            "NODE-0071", "New renewable executions are closed for a redeploy", 503, retryable=True
        )
    return limits


def seal_session(admitted, allocations, signing_key, *, now):
    """Fix the one instance of this command.  Store it with :func:`store_session`."""
    instance = str(uuid4())
    envelope = seal_start(
        admitted.claim,
        admitted.launch,
        allocations,
        instance_id=instance,
        lease_window_seconds=MAX_LEASE_WINDOW_SECONDS,
        signing_key=signing_key,
        now=now,
    )
    return instance, envelope


def store_session(conn, admitted, instance, envelope):
    c = admitted.claim
    conn.execute(
        """INSERT INTO inv.execution_sessions(tenant_id,project_id,run_id,node_id,command_id,
        instance_id,permit_digest,start_before,timeout_seconds,lease_window_seconds)
        VALUES(%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)""",
        (
            c["tenantId"],
            c["projectId"],
            c["runId"],
            c["nodeId"],
            c["commandId"],
            instance,
            permit_digest(envelope),
            c["notAfter"],
            admitted.launch["timeoutSeconds"],
            MAX_LEASE_WINDOW_SECONDS,
        ),
    )


def reference(session, claim):
    return {
        "commandId": str(session["command_id"]),
        "claimId": str(claim["claim_id"]),
        "instanceId": str(session["instance_id"]),
    }


def channel_expiry(conn, node_id, epoch):
    row = conn.execute(
        "SELECT * FROM inv.node_channels WHERE node_id=%s FOR SHARE", (node_id,)
    ).fetchone()
    if not row or not row["enabled"] or str(row["recovery_epoch"]) != epoch:
        raise DomainError("NODE-0033", "Node channel authority ended", 403)
    return row["certificate_not_after"]


def database_now(conn):
    return conn.execute("SELECT clock_timestamp() AS now").fetchone()["now"]


def check_certificate(expiry, now):
    if expiry - now <= timedelta(seconds=CERTIFICATE_FLOOR_SECONDS):
        raise DomainError("NODE-0033", "Node certificate is ending", 403)


class SessionStore:
    def __init__(self, database, authority=None):
        if authority is not None and not isinstance(authority, RenewalAuthority):
            raise ValueError("Operator renewal authority required")
        self.db, self.authority = database, authority

    def slot(self, conn, row, limits):
        """Call with the Node row locked: every first reservation on it serialises there."""
        used = conn.execute(
            """SELECT count(*) AS n FROM inv.execution_deliveries
            WHERE node_id=%s AND command_id<>%s AND phase='uncertain'""",
            (row["node_id"], row["command_id"]),
        ).fetchone()["n"]
        return used < limits["max_concurrent"]

    def issue(self, conn, session, claim, certificate_not_after):
        """Commit the next deadline and the leases under it.  None: nothing may be added now."""
        now, first = database_now(conn), session["last_sequence"] == 0
        check_certificate(certificate_not_after, now)
        if not first and now >= session["last_not_after"] - timedelta(seconds=SKEW_SECONDS):
            return None
        work = timedelta(seconds=session["timeout_seconds"] + PREPARE_SECONDS)
        total = now + work if first else session["total_not_after"]
        window = timedelta(seconds=session["lease_window_seconds"])
        not_after = min(now + window, total, certificate_not_after)
        if not first and not_after <= session["last_not_after"]:
            return None
        conn.execute(
            """UPDATE inv.resource_leases SET expires_at=greatest(expires_at,%s)
            WHERE run_id=%s AND released_at IS NULL""",
            (now + window + timedelta(seconds=LEASE_MARGIN_SECONDS), session["run_id"]),
        )
        row = conn.execute(
            """UPDATE inv.execution_sessions SET last_sequence=last_sequence+1,
            renewal_key_id=coalesce(renewal_key_id,%(key)s),total_not_after=%(total)s,
            first_not_after=coalesce(first_not_after,%(end)s),last_issued_at=%(now)s,
            last_not_after=%(end)s,next_renew_at=%(now)s+%(period)s WHERE command_id=%(command)s
            RETURNING *""",
            {
                "key": self.authority.key_id,
                "total": total,
                "end": not_after,
                "now": now,
                "period": timedelta(seconds=RENEW_SECONDS),
                "command": session["command_id"],
            },
        ).fetchone()
        return {
            "keyId": row["renewal_key_id"],
            "leaseWindowSeconds": row["lease_window_seconds"],
            "payload": {
                "tenantId": str(row["tenant_id"]),
                "nodeId": row["node_id"],
                "recoveryEpoch": str(claim["recovery_epoch"]),
                "runId": row["run_id"],
                **reference(row, claim),
                "permitDigest": row["permit_digest"],
                "sequence": row["last_sequence"],
                "issuedAt": row["last_issued_at"].isoformat(),
                "notAfter": row["last_not_after"].isoformat(),
                "totalNotAfter": row["total_not_after"].isoformat(),
            },
        }

    def fail(self, conn, run, session, action, ended, *, error_code=None):
        """End the Run for a session that must not continue and reserve its cancellation."""
        command = str(session["command_id"])
        if action == RENEWAL_AUTHORITY_LOST:
            # Its execution did start and nobody knows its outcome yet, so the decision
            # belongs to the Run and is not linked as the result of the execution.
            failure = decision(conn, run, action, actor_id=ACTOR, command_id=command)
        else:
            failure = command_failure(conn, command, ended, actor_id=ACTOR, action=action)
        RunStore(self.db)._transition(
            conn, str(run["tenant_id"]), run, "failed", run["version"], failure=failure
        )
        conn.execute(
            """UPDATE inv.execution_deliveries SET operation='cancel',worker_token=NULL,lease_until=NULL,
            next_attempt_at=clock_timestamp(),last_error_code=%s,updated_at=clock_timestamp()
            WHERE command_id=%s AND phase IN ('queued','uncertain')""",
            (error_code, command),
        )
        self._end(conn, command, ended)
        event(
            conn,
            str(run["tenant_id"]),
            run["run_id"],
            "inv.execution.renewal_ended",
            {
                "commandId": command,
                "reason": ended,
                "errorCode": error_code,
                "evidenceId": failure_id(run["run_id"]),
            },
        )

    @staticmethod
    def _end(conn, command, reason):
        conn.execute(
            "UPDATE inv.execution_sessions SET ended_reason=coalesce(ended_reason,%s) WHERE command_id=%s",
            (reason, command),
        )

    @staticmethod
    def _postpone(conn, session, until):
        conn.execute(
            "UPDATE inv.execution_sessions SET next_renew_at=%s WHERE command_id=%s",
            (until, session["command_id"]),
        )

    def renew(self, tenant, *, exclude=()):
        """Decide the most overdue session.

        None when nothing is due, otherwise ``(command_id, renewal or None)``.  The renewal
        is committed when this returns; sign and send it afterwards.
        """
        from .dispatch import current_authority

        if self.authority is None:
            raise DomainError("NODE-0072", "Renewal key is not configured", 503)
        with self.db.transaction(tenant) as conn:
            run = conn.execute(
                """SELECT r.*,s.command_id AS selected_command_id FROM inv.runs r
                JOIN inv.execution_sessions s USING(tenant_id,run_id)
                WHERE s.ended_reason IS NULL AND s.next_renew_at<=clock_timestamp()
                AND NOT s.command_id=ANY(%s::uuid[])
                ORDER BY s.next_renew_at LIMIT 1 FOR UPDATE OF r SKIP LOCKED""",
                (list(exclude),),
            ).fetchone()
            if not run:
                return None
            command = str(run["selected_command_id"])
            row = conn.execute(
                "SELECT * FROM inv.execution_deliveries WHERE command_id=%s FOR UPDATE", (command,)
            ).fetchone()
            session = conn.execute(
                "SELECT * FROM inv.execution_sessions WHERE command_id=%s FOR UPDATE", (command,)
            ).fetchone()
            now = database_now(conn)
            if session["ended_reason"] is not None or session["next_renew_at"] > now:
                return command, None
            if row["phase"] == "stopped" or run["state"] in {"verifying", "succeeded"}:
                self._end(conn, command, "settled")
                return command, None
            current = conn.execute(
                "SELECT 1 FROM inv.execution_attempts WHERE command_id=%s AND attempt=%s",
                (command, run["attempt"]),
            ).fetchone()
            if row["phase"] != "uncertain" or run["state"] != "running" or not current:
                self._end(conn, command, "cancelled")
                return command, None
            if session["acked_sequence"] == 0:
                if now >= session["first_not_after"]:
                    self.fail(conn, run, session, START_UNCONFIRMED, "start_unconfirmed")
                else:
                    self._postpone(
                        conn, session, min(now + timedelta(seconds=1), session["first_not_after"])
                    )
                return command, None
            if conn.execute("SELECT kill_switch FROM inv.tenant_controls").fetchone()["kill_switch"]:
                # The containment reconciler closes this Run as cancelled by that decision.
                self._postpone(conn, session, now + timedelta(seconds=1))
                return command, None
            claim = conn.execute(
                "SELECT * FROM inv.tool_claims WHERE command_id=%s", (command,)
            ).fetchone()
            if session["renewal_key_id"] not in self.authority.keys or not self.authority.covers(claim):
                # Still due, so a worker that is configured for it can take it at once.
                return command, None
            try:
                cutoff = session["last_not_after"] - timedelta(seconds=SKEW_SECONDS)
                ready = current_authority(
                    self.db, conn, row, run, claim, starting=False, renewal_cutoff=cutoff
                )
                expiry = channel_expiry(conn, row["node_id"], self.db.recovery_epoch)
                now = database_now(conn)
                check_certificate(expiry, now)
                # A late receipt can still establish a recoverable stop. Keep
                # checking authority without issuing or extending any leases.
                if now >= session["last_not_after"] + timedelta(seconds=LOST_CONTACT_SECONDS):
                    from .live_checkpoint import enabled, launch_for

                    if not enabled(launch_for(row["envelope"])):
                        action = (
                            RENEWAL_EXPIRED if session["last_not_after"] < session["total_not_after"]
                            else STOP_CAUSE_UNKNOWN
                        )
                        self.fail(conn, run, session, action, "renewal_expired")
                        return command, None
                # Failed polls may change error code before the Node is
                # marked offline. Only a successful poll clears that hold.
                can_issue = ready and row["last_error_code"] is None and session["node_state"] != "stopping"
                renewal = self.issue(conn, session, claim, expiry) if can_issue else None
            except RenewalNotConfigured:
                return command, None
            except DomainError as error:
                if error.retryable:
                    raise
                self.fail(
                    conn, run, session, RENEWAL_AUTHORITY_LOST, "authority_lost", error_code=error.code
                )
                return command, None
            if renewal is None:
                self._postpone(conn, session, now + timedelta(seconds=RENEW_SECONDS))
            return command, renewal

    def observe(self, tenant, instance, *, command_id, state, accepted, container_id=None, ending=False):
        """Record what the authenticated Node said.  Never a stop: that needs the receipt."""
        with self.db.transaction(tenant) as conn:
            if ending:
                # The receipt is worth fetching now; wake the delivery unless a worker has it.
                found = conn.execute(
                    "SELECT run_id FROM inv.execution_sessions WHERE command_id=%s", (command_id,)
                ).fetchone()
                if found:
                    lock_run(conn, found["run_id"])
                    conn.execute(
                        """UPDATE inv.execution_deliveries SET next_attempt_at=clock_timestamp()
                        WHERE command_id=%s AND phase='uncertain' AND worker_token IS NULL""",
                        (command_id,),
                    )
            session = conn.execute(
                "SELECT * FROM inv.execution_sessions WHERE command_id=%s FOR UPDATE", (command_id,)
            ).fetchone()
            if (
                not session
                or str(session["instance_id"]) != instance
                or accepted > session["last_sequence"]
                or (container_id and session["container_id"] not in (None, container_id))
            ):
                raise DomainError("NODE-0035", "Node status is not bound to this execution", 502)
            # Before the first acknowledgement, an unknown command is a
            # normal observation of a reserved start that may never have left.
            if state == "unknown" and session["acked_sequence"] > 0:
                raise DomainError("NODE-0030", "Node cannot confirm this execution", 503)
            now = database_now(conn)
            acked = max(accepted, session["acked_sequence"])
            if session["acked_sequence"] == 0 and (
                session["ended_reason"] is not None
                or not session["first_not_after"]
                or now >= session["first_not_after"] - timedelta(seconds=1)
            ):
                acked = 0  # A late first confirmation cannot revive the admission.
            known = session["node_state"]
            if known != "stopped" and state != "unknown":
                known = "stopping" if state == "stopped" else state
            conn.execute(
                """UPDATE inv.execution_sessions SET acked_sequence=%(acked)s,
                acked_at=CASE WHEN %(acked)s=0 THEN NULL WHEN %(acked)s>acked_sequence
                  THEN %(now)s ELSE acked_at END,
                node_state=%(state)s,container_id=coalesce(container_id,%(container)s),
                observed_at=%(now)s WHERE command_id=%(command)s""",
                {
                    "acked": acked,
                    "now": now,
                    "state": known,
                    "container": container_id or None,
                    "command": command_id,
                },
            )
            return acked


def settle_session(conn, command_id, stop_cause):
    """In the transaction that stored the physical receipt.  No row for protocol 1."""
    conn.execute(
        """UPDATE inv.execution_sessions SET node_state='stopped',stop_cause=coalesce(stop_cause,%s),
        ended_reason=coalesce(ended_reason,'settled'),observed_at=clock_timestamp() WHERE command_id=%s""",
        (stop_cause or "unknown", command_id),
    )
