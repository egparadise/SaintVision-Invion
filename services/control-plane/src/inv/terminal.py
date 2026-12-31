"""Single-use browser attachment to an already approved, bounded Node PTY.

Tickets and connection leases are durable. Each frame rechecks current authority
before and after mTLS. Disconnect cannot restart a command or extend its deadline.
A renewable execution (ADR-101) is judged by its renewed deadline instead, its attachment
lasts as long as the login, and a new ticket of the same requester replaces the attachment
at once: after a network loss the old socket may look alive for minutes.
Raw input/output and bearer tickets are never added to events or exception text.
"""

import base64
import hashlib
import re
import secrets
from dataclasses import dataclass
from datetime import datetime, timezone, timedelta
from uuid import uuid4

from .approvals import Principal, digest
from .containment import require_execution
from .contracts import validate_contract
from .control import Control
from .errors import DomainError
from .leases import lock_run
from .node_channels import NodeChannels, assert_channel
from .node_transport import strict_json
from .runs import event
from .snapshots import identity
from .tooling import NodePrincipal


@dataclass(frozen=True)
class Attachment:
    principal: Principal
    command_id: str
    session_id: str
    connection_id: str
    expires_at: datetime
    workspace_id: str


class TerminalEnding(DomainError):
    """The live PTY may be gone. Only an authenticated receipt can prove EOF."""


class TerminalService:
    def __init__(self, workspace, origins):
        self.workspace, self.db = workspace, workspace.db
        self.origins = frozenset(origins)

    def _current(self, conn, principal, command_id, *, closing=False):
        command_id = identity(command_id)
        row = conn.execute(
            """SELECT c.*,d.envelope,a.requester_id FROM inv.tool_claims c
            JOIN inv.execution_deliveries d USING(tenant_id,command_id)
            JOIN inv.approval_dispatches x USING(tenant_id,command_id)
            JOIN inv.approval_requests a ON a.tenant_id=x.tenant_id AND a.approval_id=x.approval_id
            WHERE c.command_id=%s""",
            (command_id,),
        ).fetchone()
        if not row or row["requester_id"] != principal.subject_id:
            raise DomainError("AUTH-0070", "Current terminal requester required", 403)
        run = lock_run(conn, row["run_id"], row["project_id"])
        Control(self.db).grant(conn, principal, row["project_id"], "can_request")
        if conn.execute(
            "SELECT 1 FROM inv.business_runs WHERE run_id=%s", (row["run_id"],)
        ).fetchone():
            from .business_handoff import scope

            scope(conn, self.db, principal, row["project_id"], row["run_id"], "can_request")
        require_execution(conn)
        if str(row["recovery_epoch"]) != self.db.recovery_epoch or run["state"] not in {
            "running", "verifying", "succeeded", "failed", "cancelled", "recovering"
        }:
            raise DomainError("AUTH-0070", "Original terminal execution must still be running", 403)
        if not closing and run["state"] != "running":
            raise TerminalEnding("AUTH-0070", "Terminal execution ended", 403)
        if not conn.execute(
            "SELECT 1 FROM inv.execution_attempts WHERE command_id=%s AND attempt=%s",
            (row["command_id"], run["attempt"]),
        ).fetchone():
            raise DomainError("AUTH-0070", "Terminal attempt has been superseded", 403)
        node = conn.execute(
            "SELECT status,recovery_epoch FROM inv.nodes WHERE node_id=%s FOR SHARE",
            (row["node_id"],),
        ).fetchone()
        if (
            not node
            or node["status"] not in {"online", "draining"}
            or str(node["recovery_epoch"]) != self.db.recovery_epoch
        ):
            raise DomainError("AUTH-0070", "Terminal Node is unavailable", 403)
        session = conn.execute(
            """SELECT last_not_after,ended_reason,stop_cause,acked_sequence>0 AND ended_reason IS NULL
            AND node_state IN ('accepted','running') AS attached,
            ended_reason IS NULL AND node_state IN ('unknown','accepted','running')
            AND (last_not_after IS NULL OR last_not_after>clock_timestamp()) AS starting
            FROM inv.execution_sessions WHERE command_id=%s""",
            (row["command_id"],),
        ).fetchone()
        if session:
            if session["ended_reason"] == "authority_lost":
                raise DomainError("AUTH-0070", "Terminal execution withdrawn", 403)
            if not closing and not session["attached"] and session["starting"]:
                # Not a refusal: the Node has not confirmed the start yet, so the browser may ask again.
                raise DomainError("NODE-0030", "Terminal execution is still starting", 409, True)
            if not closing and not session["attached"]:
                raise TerminalEnding("AUTH-0070", "Renewable execution is not running", 403)
            row = {**row, "not_after": session["last_not_after"], "renewable": True}
        now = conn.execute("SELECT clock_timestamp() AS now").fetchone()["now"]
        if row["not_after"] is None or row["not_after"] <= now + timedelta(seconds=5):
            raise DomainError("AUTH-0070", "Terminal execution deadline reached", 403)
        launch = strict_json(base64.b64decode(row["envelope"]["payload"], validate=True))["launch"]
        if "terminal" not in launch or "workspaceInput" not in launch:
            raise DomainError("AUTH-0070", "Command has no explicit terminal capability", 403)
        if not conn.execute(
            "SELECT 1 FROM inv.project_nodes WHERE project_id=%s AND node_id=%s AND enabled FOR SHARE",
            (row["project_id"], row["node_id"]),
        ).fetchone():
            raise DomainError("AUTH-0030", "Current project Node membership required", 403)
        if closing:
            return row, launch, (session, run["state"])
        leases = conn.execute(
            "SELECT * FROM inv.resource_leases WHERE run_id=%s AND released_at IS NULL",
            (row["run_id"],),
        ).fetchall()
        if not leases:
            raise TerminalEnding("LEASE-0003", "Current terminal allocations required")
        if any(
            l["expires_at"] <= now or str(l["recovery_epoch"]) != self.db.recovery_epoch
            for l in leases
        ):
            raise DomainError("LEASE-0003", "Current terminal allocations required")
        return row, launch, now

    def issue(self, authenticated, workspace_id, data, origin):
        validate_contract("TerminalTicketInput", data)
        validate_contract("WorkspaceId", workspace_id)
        if origin not in self.origins:
            raise DomainError("AUTH-0070", "Exact configured browser Origin required", 403)
        principal = authenticated.principal
        with self.db.transaction(principal.tenant_id) as conn:
            row, launch, now = self._current(conn, principal, data["commandId"])
            if launch["workspaceId"] != workspace_id:
                raise DomainError("AUTH-0011", "Terminal Workspace differs", 403)
            login = datetime.fromtimestamp(authenticated.expires_at, timezone.utc)
            expiry = min(
                now + timedelta(seconds=30), row["not_after"] - timedelta(seconds=5), login
            )
            if expiry <= now:
                raise DomainError("AUTH-0070", "Terminal identity expired", 403)
            token = secrets.token_hex(32)
            session = launch["terminal"]["sessionId"]
            conn.execute(
                """INSERT INTO inv.terminal_tickets(tenant_id,ticket_hash,project_id,run_id,command_id,session_id,subject_id,origin,recovery_epoch,expires_at,created_at,attachment_not_after)
                VALUES(%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)""",
                (
                    principal.tenant_id,
                    hashlib.sha256(token.encode()).hexdigest(),
                    row["project_id"],
                    row["run_id"],
                    row["command_id"],
                    session,
                    principal.subject_id,
                    origin,
                    self.db.recovery_epoch,
                    expiry,
                    now,
                    login if row.get("renewable") else None,
                ),
            )
            result = {
                "ticket": token,
                "expiresAt": expiry.isoformat(),
                "sessionId": session,
                "websocketPath": f"/v1/workspaces/{workspace_id}/terminals/{session}",
            }
            validate_contract("TerminalTicketResult", result)
            return result

    def redeem(self, tenant, workspace_id, session_id, token, origin):
        if (
            origin not in self.origins
            or not isinstance(token, str)
            or not re.fullmatch("[0-9a-f]{64}", token)
        ):
            raise DomainError("AUTH-0070", "Terminal attachment rejected", 403)
        with self.db.transaction(tenant) as conn:
            ticket_hash = hashlib.sha256(token.encode()).hexdigest()
            ticket = conn.execute(
                "SELECT * FROM inv.terminal_tickets WHERE ticket_hash=%s", (ticket_hash,)
            ).fetchone()
            if not ticket:
                raise DomainError("AUTH-0070", "Terminal attachment rejected", 403)
            principal = Principal(tenant, ticket["subject_id"])
            row, launch, now = self._current(conn, principal, str(ticket["command_id"]))
            if (
                ticket["consumed_at"] is not None
                or ticket["expires_at"] <= now
                or ticket["origin"] != origin
                or str(ticket["recovery_epoch"]) != self.db.recovery_epoch
                or str(ticket["session_id"]) != session_id
                or launch["workspaceId"] != workspace_id
                or launch["terminal"]["sessionId"] != session_id
            ):
                raise DomainError("AUTH-0070", "Terminal ticket expired, used or mismatched", 403)
            # Run lock serializes all attachments and frame leases for this command.
            conn.execute(
                "INSERT INTO inv.terminal_connections(tenant_id,command_id) VALUES(%s,%s) ON CONFLICT DO NOTHING",
                (tenant, row["command_id"]),
            )
            current = conn.execute(
                "SELECT * FROM inv.terminal_connections WHERE command_id=%s FOR UPDATE",
                (row["command_id"],),
            ).fetchone()
            if (
                current["connection_id"] is not None
                and current["expires_at"] > now
                and not row.get("renewable")
            ):
                raise DomainError("RES-0007", "A terminal attachment is already active", 409)
            used = conn.execute(
                "UPDATE inv.terminal_tickets SET consumed_at=clock_timestamp() WHERE ticket_hash=%s AND consumed_at IS NULL RETURNING ticket_hash",
                (ticket_hash,),
            ).fetchone()
            if not used:
                raise DomainError("AUTH-0070", "Terminal ticket already used", 403)
            connection_id = str(uuid4())
            until = ticket["attachment_not_after"] or ticket["expires_at"]
            conn.execute(
                "UPDATE inv.terminal_connections SET connection_id=%s,expires_at=least(%s,clock_timestamp()+interval '5 seconds') WHERE command_id=%s",
                (connection_id, until, row["command_id"]),
            )
            event(conn, tenant, row["run_id"], "inv.terminal.attached", {"sessionId": session_id})
            return Attachment(
                principal,
                str(row["command_id"]),
                session_id,
                connection_id,
                until,
                workspace_id,
            )

    def _connection(self, conn, attachment, now):
        row = conn.execute(
            "SELECT * FROM inv.terminal_connections WHERE command_id=%s FOR UPDATE",
            (attachment.command_id,),
        ).fetchone()
        if (
            not row
            or str(row["connection_id"]) != attachment.connection_id
            or row["expires_at"] <= now
            or attachment.expires_at <= now
        ):
            raise DomainError("AUTH-0070", "Terminal attachment expired or superseded", 403)
        conn.execute(
            "UPDATE inv.terminal_connections SET expires_at=least(%s,clock_timestamp()+interval '5 seconds') WHERE command_id=%s",
            (attachment.expires_at, attachment.command_id),
        )

    def frame(self, attachment, data):
        validate_contract("TerminalFrameInput", data)
        principal = attachment.principal
        fingerprint = digest(data)
        with self.db.transaction(principal.tenant_id) as conn:
            row, launch, now = self._current(conn, principal, attachment.command_id)
            self._connection(conn, attachment, now)
            node = NodePrincipal(principal.tenant_id, row["node_id"])
            if data["operation"] != "poll":
                # _current holds the Run lock. Commit intent before any network
                # call; a lost response must never erase the attempted input.
                # Old completed audits remain authoritative across the upgrade.
                prior = conn.execute(
                    "SELECT frame_digest FROM inv.terminal_frame_intents WHERE command_id=%s AND sequence=%s "
                    "UNION ALL SELECT frame_digest FROM inv.terminal_frame_audit WHERE command_id=%s AND sequence=%s",
                    (
                        attachment.command_id,
                        data["sequence"],
                        attachment.command_id,
                        data["sequence"],
                    ),
                ).fetchall()
                if any(p["frame_digest"] != fingerprint for p in prior):
                    raise DomainError("AUTH-0070", "Terminal sequence intent differs", 403)
                if not prior:
                    completed = conn.execute(
                        "SELECT coalesce(max(sequence),0) AS sequence FROM inv.terminal_frame_audit WHERE command_id=%s",
                        (attachment.command_id,),
                    ).fetchone()["sequence"]
                    if data["sequence"] != completed + 1:
                        raise DomainError(
                            "AUTH-0070", "Confirm the preceding terminal frame first", 409
                        )
                    conn.execute(
                        "INSERT INTO inv.terminal_frame_intents(tenant_id,command_id,sequence,frame_digest) VALUES(%s,%s,%s,%s)",
                        (principal.tenant_id, attachment.command_id, data["sequence"], fingerprint),
                    )
                    event(
                        conn,
                        principal.tenant_id,
                        row["run_id"],
                        "inv.terminal.frame_intended",
                        {
                            "sessionId": attachment.session_id,
                            "sequence": data["sequence"],
                            "operation": data["operation"],
                            "frameDigest": fingerprint,
                        },
                    )
        # An existing draining Node may finish its approved terminal. A kill is
        # denied by _current and its durable cancellation proceeds independently.
        channel = NodeChannels(self.db).snapshot(node, observation_only=True)
        runtime = self.workspace.runtime.for_workload({"targetNodeId": node.node_id})
        send = (
            runtime.client.long_terminal_frame
            if row.get("renewable")
            else runtime.client.terminal_frame
        )
        result = send(channel, {"permit": row["envelope"], "frame": data})
        if (
            result["commandId"] != attachment.command_id
            or result["sessionId"] != attachment.session_id
            or result["nonce"] != data["nonce"]
            or (data["operation"] != "poll" and result["sequence"] != data["sequence"])
        ):
            raise DomainError("AUTH-0070", "Terminal response scope differs", 403)
        with self.db.transaction(principal.tenant_id) as conn:
            row, _, now = self._current(conn, principal, attachment.command_id)
            assert_channel(conn, channel)
            # The Node took this input even if another attachment replaced ours meanwhile.
            # Record that first, or the new one could never send the next sequence.
            superseded = None
            try:
                self._connection(conn, attachment, now)
            except DomainError as error:
                superseded = error
            if data["operation"] != "poll":
                inserted = conn.execute(
                    "INSERT INTO inv.terminal_frame_audit(tenant_id,command_id,sequence,frame_digest) VALUES(%s,%s,%s,%s) ON CONFLICT DO NOTHING RETURNING sequence",
                    (principal.tenant_id, attachment.command_id, data["sequence"], fingerprint),
                ).fetchone()
                prior = conn.execute(
                    "SELECT frame_digest FROM inv.terminal_frame_audit WHERE command_id=%s AND sequence=%s",
                    (attachment.command_id, data["sequence"]),
                ).fetchone()
                if prior["frame_digest"] != fingerprint:
                    raise DomainError("AUTH-0070", "Terminal sequence audit differs", 403)
                if inserted:
                    event(
                        conn,
                        principal.tenant_id,
                        row["run_id"],
                        "inv.terminal.frame",
                        {
                            "sessionId": attachment.session_id,
                            "sequence": data["sequence"],
                            "operation": data["operation"],
                        },
                    )
        if superseded:
            raise superseded
        return result

    def final_output(self, attachment):
        """Read-only completion for an existing holder. Never contacts or restarts a PTY."""
        from .node_channels import proof
        from .output_ingestion import output_bytes

        principal = attachment.principal
        with self.db.transaction(principal.tenant_id) as conn:
            row, launch, (session, state) = self._current(
                conn, principal, attachment.command_id, closing=True
            )
            spec = launch["terminal"]
            if (
                launch["workspaceId"] != attachment.workspace_id
                or spec["sessionId"] != attachment.session_id
            ):
                raise DomainError("AUTH-0070", "Terminal scope changed", 403)
            channel = conn.execute(
                "SELECT * FROM inv.node_channels WHERE node_id=%s FOR SHARE", (row["node_id"],)
            ).fetchone()
            if not channel or str(channel["recovery_epoch"]) != self.db.recovery_epoch:
                raise DomainError("AUTH-0070", "Terminal channel unavailable", 403)
            assert_channel(conn, proof(channel))
            stop = conn.execute(
                """SELECT envelope,channel_version,peer_sha256 FROM inv.node_stop_receipts
                WHERE command_id=%s AND claim_id=%s""",
                (attachment.command_id, row["claim_id"]),
            ).fetchone()
            now = conn.execute("SELECT clock_timestamp() AS now").fetchone()["now"]
            self._connection(conn, attachment, now)
            if state in {"cancelled", "recovering"} or (
                session and session["ended_reason"] not in (None, "settled")
            ):
                raise ValueError("Terminal execution interrupted")
            if not stop:
                if state == "failed":
                    raise ValueError("Terminal completion not confirmed")
                return None
            receipt = stop["envelope"]
            if (
                stop["channel_version"] != channel["version"]
                or stop["peer_sha256"] != channel["certificate_sha256"]
                or receipt["recoveryEpoch"] != self.db.recovery_epoch
            ):
                raise DomainError("AUTH-0070", "Terminal receipt channel differs", 403)
            if (
                not receipt["processStarted"]
                or receipt["reason"] != "exited"
                or "output" not in receipt
                or (session and (
                    session["ended_reason"] != "settled" or session["stop_cause"] != "exited"
                ))
            ):
                raise ValueError("Terminal completion not confirmed")
            try:
                artifact = strict_json(output_bytes(receipt))
            except DomainError:
                raise ValueError("Terminal output unavailable") from None
            stdout = base64.b64decode(artifact["stdout"], validate=True)
            if len(stdout) > spec["maxOutputBytes"]:
                raise ValueError("Terminal output limit exceeded")
            return stdout

    def release(self, attachment):
        with self.db.transaction(attachment.principal.tenant_id) as conn:
            conn.execute(
                "UPDATE inv.terminal_connections SET connection_id=NULL,expires_at=clock_timestamp() WHERE command_id=%s AND connection_id=%s",
                (attachment.command_id, attachment.connection_id),
            )


class TerminalText:
    """Bounded complete-line redaction, including secrets split across frames.

    Every attachment starts at cursor zero. Never release a fragment of a line,
    private-key block, OSC/CSI control sequence or invalid UTF-8 to the browser.
    Prompts lacking a newline stay buffered until a verified end of stream.
    """

    def __init__(self):
        self.cursor, self.pending, self.private = 0, b"", False
        self.prefix = hashlib.sha256()

    def finish(self, stdout):
        if len(stdout) > 65536 or len(stdout) < self.cursor or (
            hashlib.sha256(stdout[:self.cursor]).digest() != self.prefix.digest()
        ):
            raise ValueError("Terminal transcript differs")
        self.pending += stdout[self.cursor:]
        self.cursor = len(stdout)
        return self._render(final=True)

    def accept(self, response):
        data = base64.b64decode(response["dataBase64"], validate=True)
        if len(data) > 4096 or response["cursor"] != self.cursor + len(data):
            raise DomainError("AUTH-0070", "Terminal output cursor differs", 403)
        self.prefix.update(data)
        self.cursor = response["cursor"]
        self.pending += data
        if len(self.pending) > 65536:
            raise DomainError("AUTH-0070", "Terminal line exceeds bound", 403)
        return self._render(final=False)

    def _render(self, *, final):
        lines = self.pending.split(b"\n")
        self.pending = lines.pop()
        partial = final and bool(self.pending)
        if partial:
            lines.append(self.pending)
            self.pending = b""
        out = []
        for raw in lines:
            try:
                line = raw.decode("utf-8", errors="strict")
            except UnicodeError:
                out.append("[invalid terminal encoding]\n")
                continue
            # Remove complete escape sequences, then remaining control bytes.
            line = re.sub(r"\x1b\][^\x07]*(?:\x07|\x1b\\)", "", line)
            line = re.sub(r"\x1b\[[0-?]*[ -/]*[@-~]", "", line)
            line = "".join(c for c in line if c in "\t\r" or ord(c) >= 32 and ord(c) != 127)
            if "BEGIN " in line and "PRIVATE KEY" in line:
                self.private = True
            if self.private:
                if "END " in line and "PRIVATE KEY" in line:
                    self.private = False
                out.append("[redacted]\n")
                continue
            if re.search(
                r"(?i)(authorization\s*:|bearer\s+|(?:token|secret|password)\s*[=:]|(?:sk|pk|rk)-[A-Za-z0-9._-]{16,}|\b(?:gh[pousr]_|github_pat_)[A-Za-z0-9._~+/=-]{16,}|(?:x-amz-signature|signature|sig)=)",
                line,
            ):
                line = "[redacted]"
            out.append(line + "\n")
        rendered = "".join(out)
        if len(rendered) > 131072:
            raise ValueError("Terminal rendering exceeds bound")
        return rendered[:-1] if partial else rendered
