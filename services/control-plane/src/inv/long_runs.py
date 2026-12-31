"""Protocol 2 network side: start, observe, cancel, collect and renew.  No DB lock is held.

Every Node answer is a claim about one instance and is checked against the row that was
committed before the call.  Only an authenticated receipt settles an execution.
"""

import logging
import re
from concurrent.futures import ThreadPoolExecutor
from time import monotonic, sleep

from psycopg import Error as DatabaseError

from .errors import CheckpointUnsupported, DomainError
from .node_transport import bound_receipt
from .sessions import RenewalNotConfigured, SessionStore
from .tooling import NodePrincipal

BATCH = 16
#: One worker may repeat the same start bytes this long after a full Node or a lost answer.
START_RETRY_SECONDS = 8
BUSY, REFUSED, UNCONFIRMED = "NODE-0073", "NODE-0074", "NODE-0030"
ENDING = frozenset({"stopping", "stopped"})


class LongRunDelivery:
    def __init__(self, database, client, channels, receipts, authority=None):
        self.sessions = SessionStore(database, authority)
        self.client, self.channels, self.receipts = client, channels, receipts

    def _status(self, channel, reference):
        return self.client.long_status(channel, [reference])["items"][0]

    def _observe(self, attempt, status):
        if any(status[name] != attempt.session[name] for name in ("commandId", "claimId", "instanceId")):
            raise DomainError("NODE-0035", "Node status names another execution", 502)
        self.sessions.observe(
            attempt.node.tenant_id,
            status["instanceId"],
            command_id=status["commandId"],
            state=status["state"],
            accepted=status["acceptedSequence"],
            container_id=status["containerId"],
        )

    def deliver(self, attempt, *, checkpoint_provider=None):
        from .live_checkpoint import enabled, launch_for, poll

        started = monotonic()
        limit = None
        try:
            launch = launch_for(attempt.envelope) if attempt.operation != "cancel" else {}
            participating = enabled(launch)
            channel = self.channels.snapshot(
                attempt.node, observation_only=attempt.operation != "execute"
            )
            if participating and attempt.operation == "execute":
                limit = started + min(START_RETRY_SECONDS, attempt.start_seconds - 1)
                if checkpoint_provider is None:
                    raise DomainError("STORE-0001", "Checkpoint provider unavailable", 503)
                self._support(channel, launch["imageDigest"], limit)
            renewal = (
                self.sessions.authority.seal(attempt.renewal)
                if attempt.operation == "execute"
                else None
            )
        except DomainError as error:
            # Nothing was sent.  The queue still obtains a durable tombstone.
            error.not_sent = attempt.operation == "execute"
            raise
        if attempt.operation == "execute":
            if limit is not None and monotonic() >= limit:
                error = DomainError(UNCONFIRMED, "Checkpoint support deadline elapsed", 503)
                error.not_sent = True
                raise error
            status = self._start(attempt, channel, {"permit": attempt.envelope, "renewal": renewal}, limit)
        elif attempt.operation == "cancel":
            status = self.client.long_cancel(channel, {"permit": attempt.envelope})
        else:
            status = self._status(channel, attempt.session)
            if status["state"] == "unknown":
                raise DomainError(UNCONFIRMED, "Node cannot confirm this execution", 503)
        self._observe(attempt, status)
        if status["state"] == "stopped":
            self._collect(attempt, channel)
        elif participating and status["state"] == "running" and checkpoint_provider is not None:
            # The observation is already durable. A missed checkpoint never retries start.
            try:
                poll(self.sessions.db, checkpoint_provider, self.client, channel, attempt, launch)
            except (DomainError, OSError, DatabaseError, ValueError, RenewalNotConfigured) as error:
                # Only a bounded code, never the response, file name or exception detail.
                code = "SYS-0001"
                if isinstance(error, RenewalNotConfigured):
                    code = "renewal_not_configured"
                elif isinstance(error, DomainError) and re.fullmatch(r"[A-Z]{2,12}-[0-9]{4}", error.code):
                    code = error.code
                logging.getLogger(__name__).warning("checkpoint_poll_deferred %s", code)

    def _support(self, channel, image, limit):
        while True:
            remaining = limit - monotonic()
            if remaining <= 0:
                raise DomainError(UNCONFIRMED, "Checkpoint support deadline elapsed", 503)
            try:
                result = self.client.checkpoint_support(channel, image, timeout=min(3, remaining))
            except DomainError as error:
                if error.code not in {BUSY, UNCONFIRMED} or monotonic() + 1 >= limit:
                    raise
                sleep(1)
                continue
            if result == {"imageDigest": image, "supported": False}:
                raise CheckpointUnsupported(REFUSED, "Live Workspace checkpoints unavailable", 409)
            if result != {"imageDigest": image, "supported": True}:
                raise DomainError("NODE-0035", "Checkpoint support response mismatch", 502)
            return

    def _start(self, attempt, channel, request, limit=None):
        """Repeat only identical bytes, only by the holder of the reservation."""
        if limit is None:
            limit = monotonic() + min(START_RETRY_SECONDS, attempt.start_seconds - 1)
        while True:
            try:
                return self.client.long_start(channel, request)
            except DomainError as error:
                if error.code not in {BUSY, UNCONFIRMED}:
                    raise
                if error.code == UNCONFIRMED:
                    try:
                        status = self._status(channel, attempt.session)
                        if status["state"] != "unknown":
                            return status
                    except DomainError:
                        pass
                if monotonic() + 1 >= limit:
                    raise
            sleep(1)

    def _collect(self, attempt, channel):
        report = self.client.long_receipt(channel, attempt.session)
        if report["instanceId"] != attempt.session["instanceId"]:
            raise DomainError("NODE-0035", "Stop report names another instance", 502)
        bound_receipt(report["receipt"], attempt.envelope)
        self.receipts.record(
            attempt.node, report["receipt"], channel=channel, stop_cause=report["stopCause"]
        )


class RenewalWorker:
    """Each sweep commits every due renewal, then sends them without waiting for slow Nodes."""

    def __init__(self, database, client, channels, authority, *, senders=8):
        self.sessions = SessionStore(database, authority)
        if self.sessions.authority is None:
            raise ValueError("Operator renewal authority required")
        self.client, self.channels = client, channels
        self.pool = ThreadPoolExecutor(max_workers=senders, thread_name_prefix="renewal")

    def close(self):
        self.pool.shutdown(wait=True, cancel_futures=True)

    def sweep(self, tenant, *, limit=256):
        """Return the submitted sends; callers may ignore them.  Failures wait for the next turn."""
        seen, batches, sent = set(), {}, []
        while len(seen) < limit:
            try:
                decided = self.sessions.renew(tenant, exclude=seen)
            except DomainError as error:
                if not error.retryable:
                    raise
                break  # Contention: the row is still due and the next sweep takes it.
            if decided is None:
                break
            command, renewal = decided
            seen.add(command)
            if renewal is None:
                continue
            node = renewal["payload"]["nodeId"]
            batches.setdefault(node, []).append(renewal)
            if len(batches[node]) == BATCH:
                sent.append(self.pool.submit(self._send, tenant, node, batches.pop(node)))
        sent += [self.pool.submit(self._send, tenant, node, items) for node, items in batches.items()]
        return sent

    def _send(self, tenant, node_id, renewals):
        """Number of renewals PID 1 confirmed."""
        try:
            channel = self.channels.snapshot(NodePrincipal(tenant, node_id), observation_only=True)
            items = [self.sessions.authority.seal(renewal) for renewal in renewals]
            acks = self.client.long_renew(channel, items)["items"]
        except DomainError:
            return 0  # Not proof of anything.  PID 1 enforces the last deadline it accepted.
        confirmed = 0
        for renewal, ack in zip(renewals, acks):
            payload = renewal["payload"]
            if any(ack[name] != payload[name] for name in ("commandId", "instanceId", "sequence")):
                continue
            accepted = ack["result"] in {"accepted", "duplicate"}
            try:
                self.sessions.observe(
                    tenant,
                    ack["instanceId"],
                    command_id=ack["commandId"],
                    state=ack["state"],
                    accepted=ack["sequence"] if accepted else 0,
                    ending=ack["result"] == "terminal" or ack["state"] in ENDING,
                )
                confirmed += accepted
            except DomainError:
                continue
        return confirmed
