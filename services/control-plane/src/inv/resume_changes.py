"""Review only immutable bytes bound to a current resume approval."""

import base64
from difflib import unified_diff
import hashlib

from .contracts import validate_contract
from .errors import DomainError
from .workspace_files import decode_snapshot, MAX_ARCHIVE
from .workspace_resume import approved_resume

TEXT_BYTES = 8192
DIFF_BYTES = 16384
RESPONSE_TEXT_BYTES = 65536


def _side(entry, content, remaining):
    if entry is None:
        return None, "", remaining
    raw = content[entry["path"]]
    side = {key: entry[key] for key in ("sha256", "sizeBytes", "executable")}
    try:
        text = raw.decode("utf-8")
        binary = any(ord(c) < 32 and c not in "\t\n\r" for c in text)
    except UnicodeDecodeError:
        binary = True
    side["binary"] = binary
    side["truncated"] = binary or len(raw) > min(remaining, TEXT_BYTES)
    if side["truncated"]:
        return side, None, remaining
    side["dataBase64"] = entry["dataBase64"]
    return side, text, remaining - len(raw)


def changes(before, after):
    old, left = before
    new, right = after
    original = {f["path"]: f for f in old["files"]}
    frozen = {f["path"]: f for f in new["files"]}
    remaining = RESPONSE_TEXT_BYTES
    result = []
    for path in sorted(original.keys() | frozen.keys()):
        a, b = original.get(path), frozen.get(path)
        if a == b:
            continue
        prior, x, remaining = _side(a, left, remaining)
        current, y, remaining = _side(b, right, remaining)
        kind = "added" if not a else "removed" if not b else "modified"
        item = dict(path=path, change=kind, before=prior, after=current, truncated=True)
        if x is not None and y is not None:
            lines = unified_diff(x.splitlines(True), y.splitlines(True), "checkpoint", "approval")
            diff = "".join(
                line if line.endswith("\n") else line + "\n\\ No newline at end of file\n"
                for line in lines
            )
            size = len(diff.encode())
            if size <= min(DIFF_BYTES, remaining):
                item.update(textDiff=diff, truncated=False)
                remaining -= size
        result.append(item)
    prior_dirs, current_dirs = set(old["directories"]), set(new["directories"])
    directories = [
        dict(path=path, change="added" if path in current_dirs else "removed")
        for path in sorted(prior_dirs ^ current_dirs)
    ]
    return dict(files=result, directories=directories)


def _frozen(store, principal, project, approval):
    with store.db.transaction(principal.tenant_id) as conn:
        try:
            run, row = store._locked(conn, approval, project)
            store._grant(conn, project, principal.subject_id, "can_approve")
        except DomainError as error:
            if error.status not in (403, 404):
                raise
            raise DomainError("RES-0004", "Approval not found", 404) from None
        store._current(conn, run, row, {"pending", "approved"})
        workload, _, _ = store._review_documents(conn, row)
        ref = workload.get("workspaceResume")
        if not ref:
            raise DomainError("RES-0004", "Approval not found", 404)
        sealed = approved_resume(conn, run, workload, store.db.recovery_epoch)
        result = dict(
            approvalId=approval,
            actionDigest=row["action_digest"],
            resumeId=ref["resumeId"],
            inputSha256=ref["inputSha256"],
            inputSizeBytes=ref["inputSizeBytes"],
        )
        # The checkout hash changes with edits. The restore hash never does.
        source = conn.execute(
            """SELECT r.content_hash, s.size_bytes, s.content_hash AS object_hash, s.state
               FROM inv.workspace_checkouts c
               JOIN inv.workspace_restores r USING(tenant_id,project_id,run_id,restore_id,workspace_id)
               JOIN inv.checkpoint_objects p ON (p.tenant_id,p.project_id,p.run_id,p.attempt,p.step_id)
                  = (r.tenant_id,r.project_id,r.run_id,r.source_attempt,r.step_id)
               JOIN inv.storage_objects s ON (s.tenant_id,s.project_id,s.object_id)
                  = (p.tenant_id,p.project_id,p.object_id)
               WHERE c.project_id=%s AND c.run_id=%s AND c.checkout_id=%s AND c.workspace_id=%s
                 AND c.source_attempt=%s AND r.source_attempt=%s AND r.step_id=%s
                 AND c.recovery_epoch=r.recovery_epoch AND r.recovery_epoch=%s""",
            (
                project,
                run["run_id"],
                ref["checkoutId"],
                workload["workspaceId"],
                ref["sourceAttempt"],
                ref["checkpointAttempt"],
                ref["sourceStepId"],
                store.db.recovery_epoch,
            ),
        ).fetchone()
        return (
            result,
            run["run_id"],
            workload["workspaceId"],
            ref,
            source,
            base64.b64decode(sealed["dataBase64"], validate=True),
        )


def review_changes(store, principal, project, approval, snapshots):
    validate_contract("ApprovalId", approval)
    binding = _frozen(store, principal, project, approval)
    result, run, workspace, ref, source, raw = binding
    attempt, step = ref["checkpointAttempt"], ref["sourceStepId"]
    reason = "source_unavailable"
    compared = None
    if snapshots is not None and source and source["state"] == "ready":
        if (
            source["object_hash"] != source["content_hash"]
            or not 0 < source["size_bytes"] <= MAX_ARCHIVE
        ):
            reason = "source_mismatch"
        else:
            try:
                previous = snapshots.restore(principal.tenant_id, project, run, attempt, step)
            except (DomainError, OSError):
                pass
            else:
                reason = "source_mismatch"
                if (
                    len(previous) == source["size_bytes"]
                    and hashlib.sha256(previous).hexdigest() == source["content_hash"]
                ):
                    try:
                        original = decode_snapshot(previous, workspace)
                    except DomainError:
                        pass
                    else:
                        compared = changes(original, decode_snapshot(raw, workspace))
    # Storage I/O and diff generation run without DB locks. Recheck grants, epoch,
    # approval version and the exact bindings before returning any file data.
    if _frozen(store, principal, project, approval) != binding:
        raise DomainError("AUTH-0032", "Approval binding changed", 409)
    if compared is None:
        result.update(comparable=False, reason=reason)
    else:
        result.update(
            comparable=True,
            **compared,
            source=dict(attempt=attempt, stepId=step, sha256=source["content_hash"]),
        )
    validate_contract("ResumeApprovalChanges", result)
    return result
