"""Pull complete, opt-in v2 Workspace snapshots. Only a fenced pin is progress."""

import base64
import hashlib
from uuid import uuid5, NAMESPACE_URL

from .contracts import validate_contract
from .errors import DomainError
from .leases import lock_run, assert_fences
from .node_channels import assert_channel
from .object_store import object_store_session, require_object_provider
from .snapshots import SnapshotStore, attach_checkpoint, checkpoint_content
from .workspace_resume import bounded_snapshot, independent_run

MARKER = "inv-checkpoint-v1.enabled"
LIMIT = 16


def launch_for(envelope):
    from .node_transport import strict_json

    return strict_json(base64.b64decode(envelope["payload"], validate=True))["launch"]


def enabled(launch):
    item = launch.get("workspaceInput")
    if not item:
        return False
    raw = base64.b64decode(item["dataBase64"], validate=True)
    manifest = bounded_snapshot(raw, launch["workspaceId"])
    return any(f["path"] == MARKER and f["dataBase64"] == "MQ==" for f in manifest["files"])


def checked(raw, workspace):
    manifest = bounded_snapshot(raw, workspace)
    if not manifest["files"] or len(manifest["files"]) + len(manifest["directories"]) > 128:
        raise DomainError("STORE-0020", "Live checkpoint entry count outside limits")
    return raw


def unpack(reply, request, launch):
    validate_contract("NodeCheckpointResultV2", reply)
    try:
        raw = base64.b64decode(reply["dataBase64"], validate=True)
    except ValueError:
        raise DomainError("VERIFY-0023", "Malformed live checkpoint encoding") from None
    if (
        any(reply[k] != v for k, v in request.items())
        or type(reply["sequence"]) is not int
        or type(reply["sizeBytes"]) is not int
        or reply["inputSha256"] != launch["workspaceInput"]["sha256"]
        or len(raw) != reply["sizeBytes"]
        or hashlib.sha256(raw).hexdigest() != reply["sha256"]
        or base64.b64encode(raw).decode() != reply["dataBase64"]
    ):
        raise DomainError("VERIFY-0023", "Live checkpoint binding differs")
    return checked(raw, launch["workspaceId"])


def step(command, sequence):
    return f"live:{command}:{sequence:02d}"


def object_id(tenant, command, sequence):
    return str(uuid5(NAMESPACE_URL, f"inv.live:{tenant}:{command}:{sequence}"))


def latest(conn, run, command):
    ids = [step(command, n) for n in range(1, LIMIT + 1)]
    rows = conn.execute(
        """SELECT c.step_id,c.content_hash,c.checkpoint,o.object_id FROM inv.checkpoints c
        JOIN inv.checkpoint_objects o USING(tenant_id,run_id,attempt,step_id)
        WHERE c.run_id=%s AND c.attempt=%s AND c.step_id=ANY(%s) ORDER BY c.step_id""",
        (run["run_id"], run["attempt"], ids),
    ).fetchall()
    for n, row in enumerate(rows, 1):
        if row["step_id"] != ids[n - 1] or str(row["object_id"]) != object_id(
            str(run["tenant_id"]), command, n
        ):
            raise DomainError("STORE-0005", "Inconsistent checkpoint sequence")
    return len(rows), rows[-1] if rows else None


def active(db, conn, attempt, channel):
    from .dispatch import current_authority

    run = lock_run(conn, attempt.run_id, attempt.project_id)
    row = conn.execute(
        """SELECT d.* FROM inv.execution_deliveries d
        JOIN inv.execution_attempts a USING(tenant_id,command_id)
        JOIN inv.execution_sessions s USING(tenant_id,command_id)
        WHERE d.command_id=%s AND d.run_id=%s AND a.attempt=%s AND d.worker_token=%s
        AND d.phase='uncertain' AND d.operation IN ('execute','observe')
        AND s.instance_id=%s AND s.node_state='running' AND s.acked_sequence>0
        AND s.ended_reason IS NULL AND s.last_not_after>clock_timestamp()
        AND NOT EXISTS (SELECT FROM inv.node_stop_receipts WHERE command_id=d.command_id)
        FOR UPDATE OF d,s""",
        (
            attempt.command_id,
            attempt.run_id,
            run["attempt"],
            attempt.token,
            attempt.session["instanceId"],
        ),
    ).fetchone()
    if not row or run["state"] != "running" or row["envelope"] != attempt.envelope:
        raise DomainError("GRAPH-0003", "Live checkpoint attempt closed")
    independent_run(conn, run["run_id"])
    claim = conn.execute(
        "SELECT * FROM inv.tool_claims WHERE command_id=%s AND claim_id=%s",
        (attempt.command_id, attempt.session["claimId"]),
    ).fetchone()
    if not claim or claim["node_id"] != channel.node_id:
        raise DomainError("NODE-0035", "Live checkpoint claim differs")
    if not conn.execute(
        "SELECT 1 FROM inv.nodes WHERE node_id=%s AND status IN ('online','draining') FOR SHARE",
        (channel.node_id,),
    ).fetchone():
        raise DomainError("RES-0006", "Live checkpoint Node not available")
    assert_channel(conn, channel)
    current_authority(db, conn, row, run, claim, starting=False)
    return run


def poll(db, provider, client, channel, attempt, launch):
    tenant, project, command = attempt.node.tenant_id, attempt.project_id, attempt.command_id
    with db.transaction(tenant) as conn:
        run = active(db, conn, attempt, channel)
        n, _ = latest(conn, run, command)
    store = SnapshotStore(db, provider)
    for sequence in range(n + 1, min(LIMIT, n + 4) + 1):
        request = {**attempt.session, "sequence": sequence}
        reply = client.long_checkpoint(channel, request)
        if reply is None:
            break
        raw = unpack(reply, request, launch)
        oid = object_id(tenant, command, sequence)
        with db.transaction(tenant) as conn:
            active(db, conn, attempt, channel)
        store.begin(tenant, project, oid, reply["sha256"], len(raw))
        if store.status(tenant, project, oid)["state"] == "uploading":
            store.put_part(tenant, project, oid, 0, raw)
        store.finalize(tenant, project, oid)
        with object_store_session(provider) as files, db.transaction(tenant) as conn:
            run = active(db, conn, attempt, channel)
            count, _ = latest(conn, run, command)
            if count != sequence - 1:
                return
            obj = store._row(conn, project, oid)
            require_object_provider(files, obj)
            if (
                obj["state"] != "ready"
                or files.get(obj["locator"], obj["content_hash"], obj["size_bytes"]) != raw
            ):
                raise DomainError("STORE-0005", "Live checkpoint publication differs")
            execution = conn.execute(
                "SELECT proofs FROM inv.execution_attempts WHERE command_id=%s", (command,)
            ).fetchone()
            assert_fences(conn, run["run_id"], execution["proofs"])
            if not conn.execute(
                "SELECT 1 FROM inv.execution_sessions WHERE command_id=%s AND last_not_after>clock_timestamp()",
                (command,),
            ).fetchone():
                raise DomainError("LEASE-0002", "Checkpoint window ended")
            attach_checkpoint(
                conn,
                tenant=tenant,
                project=project,
                run_id=run["run_id"],
                attempt=run["attempt"],
                step_id=step(command, sequence),
                object_id=oid,
                content=checkpoint_content(obj),
                event_name="inv.workspace.live_checkpoint",
                event_payload=lambda digest: {
                    **request,
                    "attempt": run["attempt"],
                    "contentHash": digest,
                    "inputSha256": reply["inputSha256"],
                },
            )
