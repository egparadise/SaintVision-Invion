"""Reconcile a proven renewal stop against the last server-pinned Workspace."""

import hashlib

from .errors import DomainError
from .leases import lock_run
from .live_checkpoint import checked, enabled, latest, launch_for
from .object_store import object_store_session, require_object_provider
from .runs import RunStore, event
from .snapshots import checkpoint_content, checkpoint_digest
from .workspace_resume import MAX_WORKSPACE_ATTEMPTS, independent_run


def candidate(conn, run, command, epoch, *, diagnosis=None):
    """Run is locked. The stop and exact allocation release were one transaction."""
    if run["state"] != "running" or not 1 <= run["attempt"] < MAX_WORKSPACE_ATTEMPTS:
        return None
    row = conn.execute(
        """SELECT d.envelope,a.proofs,r.receipt_id,r.envelope AS receipt
        FROM inv.execution_attempts a JOIN inv.execution_deliveries d USING(tenant_id,command_id)
        JOIN inv.node_stop_receipts r USING(tenant_id,command_id)
        JOIN inv.execution_sessions s USING(tenant_id,command_id)
        JOIN inv.tool_claims c USING(tenant_id,command_id)
        JOIN inv.nodes n ON n.node_id=a.node_id AND n.tenant_id=a.tenant_id
        WHERE a.command_id=%s AND a.run_id=%s AND a.attempt=%s AND c.recovery_epoch=%s
        AND r.claim_id=c.claim_id AND r.channel_version IS NOT NULL AND r.peer_sha256 IS NOT NULL
        AND s.stop_cause='renewal_expired' AND s.node_state='stopped' AND s.ended_reason='settled'
        AND d.operation IS DISTINCT FROM 'cancel' AND n.status IN ('online','offline','draining')
        AND n.recovery_epoch=c.recovery_epoch FOR SHARE OF n""",
        (command, run["run_id"], run["attempt"], epoch),
    ).fetchone()
    if (
        not row
        or not conn.execute(
            "SELECT 1 FROM inv.tenant_controls WHERE NOT kill_switch FOR SHARE"
        ).fetchone()
    ):
        return None
    receipt = row["receipt"]
    if not (
        receipt["processStarted"]
        and receipt["stopped"]
        and receipt["reason"] == "timeout"
        and receipt["recoveryEpoch"] == epoch
        and receipt["exitCode"] == 123
    ):
        return None
    leases = conn.execute(
        """SELECT lease_id, released_at, stop_receipt FROM inv.resource_leases
        WHERE run_id=%s AND (released_at IS NULL OR stop_receipt=%s)""",
        (run["run_id"], row["receipt_id"]),
    ).fetchall()
    if (
        not leases
        or any(not item["released_at"] for item in leases)
        or {item["lease_id"] for item in leases} != set(row["proofs"])
    ):
        return None
    independent_run(conn, run["run_id"])
    launch = launch_for(row["envelope"])
    if not enabled(launch):
        return None
    sequence, pin = latest(conn, run, command)
    if not pin:
        if diagnosis is not None and not conn.execute(
            "SELECT 1 FROM inv.checkpoints WHERE run_id=%s AND attempt=%s LIMIT 1",
            (run["run_id"], run["attempt"]),
        ).fetchone():
            diagnosis["reason"] = "no_checkpoint"
        return None
    obj = conn.execute(
        """SELECT * FROM inv.storage_objects WHERE project_id=%s AND object_id=%s AND state='ready'""",
        (run["project_id"], pin["object_id"]),
    ).fetchone()
    if (
        not obj
        or checkpoint_content(obj) != pin["checkpoint"]
        or checkpoint_digest(pin["checkpoint"]) != pin["content_hash"]
    ):
        if diagnosis is not None:
            diagnosis["reason"] = "checkpoint_unusable"
        return None
    return sequence, pin, obj, launch["workspaceId"]


def settle(db, provider, tenant, run, command, token, plan):
    from .output_ingestion import execution_failed
    from .sessions import RENEWAL_EXPIRED

    sequence, pin, obj, workspace = plan
    retry = None
    verified = False
    try:
        with object_store_session(provider) as files:
            require_object_provider(files, obj)
            data = files.get(obj["locator"], obj["content_hash"], obj["size_bytes"])
            checked(data, workspace)
            verified = (
                len(data) == obj["size_bytes"]
                and hashlib.sha256(data).hexdigest() == obj["content_hash"]
            )
    except DomainError as error:
        if error.retryable:
            retry = error.code
    except OSError:
        retry = "STORE-0001"
    except ValueError:
        pass
    with db.transaction(tenant) as conn:
        current = lock_run(conn, run["run_id"], run["project_id"])
        job = conn.execute(
            "SELECT token,attempts FROM inv.output_ingestions WHERE command_id=%s FOR UPDATE", (command,)
        ).fetchone()
        if not job or str(job["token"]) != token:
            return "superseded"
        if (retry and job["attempts"] < 3 and current["version"] == run["version"]
                and current["state"] == "running"):
            conn.execute(
                """UPDATE inv.output_ingestions SET token=NULL,last_error=%s,
                   next_attempt_at=clock_timestamp()+interval '2 seconds' WHERE command_id=%s""",
                (retry, command),
            )
            return "retry"
        conn.execute(
            "UPDATE inv.output_ingestions SET token=NULL,finished=true,last_error=%s WHERE command_id=%s",
            ("checkpoint_unusable" if not verified else None, command),
        )
        if current["version"] != run["version"] or current["state"] != "running":
            return "superseded"
        if not verified or candidate(conn, current, command, db.recovery_epoch) != plan:
            execution_failed(
                db, conn, tenant, current, command, "physical_failure", RENEWAL_EXPIRED
            )
            return "failed"
        RunStore(db)._transition(conn, tenant, current, "recovering", current["version"])
        event(
            conn,
            tenant,
            run["run_id"],
            "inv.workspace.recovery_ready",
            {
                "commandId": command,
                "attempt": run["attempt"],
                "stepId": pin["step_id"],
                "sequence": sequence,
                "sha256": obj["content_hash"],
            },
        )
        return "recovering"


def describe(conn, run, result):
    if conn.execute("SELECT 1 FROM inv.business_runs WHERE run_id=%s", (run["run_id"],)).fetchone():
        result["businessRun"] = True
        if "resumeId" in result:
            binding = conn.execute(
                "SELECT binding_id FROM public.execution_bindings WHERE run_id=%s AND resume_id=%s",
                (run["run_id"], result["resumeId"]),
            ).fetchone()
            if binding:
                result["bindingId"] = str(binding["binding_id"])
    if run["state"] == "failed":
        job = conn.execute(
            """SELECT j.last_error FROM inv.execution_attempts a
               JOIN inv.output_ingestions j USING(tenant_id,command_id)
               WHERE a.run_id=%s AND a.attempt=%s AND j.finished""",
            (run["run_id"], run["attempt"]),
        ).fetchone()
        result["resumeUnavailable"] = (
            job["last_error"] if job and job["last_error"] in {"no_checkpoint", "checkpoint_unusable"}
            else "unknown"
        )
    if run["state"] != "recovering":
        return
    row = conn.execute(
        "SELECT command_id FROM inv.execution_attempts WHERE run_id=%s AND attempt=%s",
        (run["run_id"], run["attempt"]),
    ).fetchone()
    if row:
        sequence, pin = latest(conn, run, str(row["command_id"]))
        if pin:
            result["liveCheckpoint"] = {
                "sequence": sequence,
                "stepId": pin["step_id"],
                "sha256": pin["checkpoint"]["sha256"],
                "uncollectedExcluded": True,
            }
