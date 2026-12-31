"""Read-time AC-12 checks. Only the local readiness caller supplies observations."""
import datetime as dt
import hashlib
import json
import re

from sqlalchemy import text

from ..db.models import ReleaseAcceptanceProposal
from . import release_acceptance_digest as digest
from . import release_acceptance_resolver as resolver


def fingerprint(value):
    raw = json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False)
    return hashlib.sha256(raw.encode()).hexdigest()


class Difference(Exception):
    pass


def check(ok, reason):
    if not ok:
        raise Difference(reason)


def deployment(window, current, release, now):
    before, after = window["before"], window["after"]
    check(before == after, "deployment restarted during observation")
    start, end = (dt.datetime.fromisoformat(window[k]) for k in ("start", "end"))
    check(now - dt.timedelta(days=14) <= start < end <= release.created_at <= now,
          "observation outside allowed period")
    check(before["deployment"] == current, "current deployment differs")
    check(current["policy"] == release.policy_registry_sha256
          and current["targets"] == release.target_registry_file_sha256, "image registry differs")
    parts = {(x["kind"], x["name"]): x["digest"] for x in release.components}
    check(len(parts) == len(release.components) == release.component_count
          and fingerprint(release.components) == release.manifest_sha256, "composition differs")
    check(parts.get(("observation", "bounded-deployment-v1")) == fingerprint(window),
          "observation not bound to release")
    source = current["source"]
    check(re.fullmatch("[0-9a-f]{40}", source)
          and parts.get(("source", source)) == hashlib.sha256(source.encode()).hexdigest(),
          "commit differs")
    names = {"worker", "observer", "control-plane", "postgres", "minio"}
    check(set(current["images"]) == set(before["instances"]) == names, "deployment incomplete")
    for name in names:
        instance = before["instances"][name]
        image = current["images"][name]
        check(re.fullmatch("[0-9a-f]{64}", instance["id"])
              and dt.datetime.fromisoformat(instance["started"]) <= start
              and re.fullmatch("sha256:[0-9a-f]{64}", image)
              and parts.get(("image", name)) == image, "image or start differs")
    return start, end


# Use the stored envelope digest and re-compute it from the original row as well.
ORIGINAL = text("""
SELECT e.telemetry AS origin, e.actor_id, e.run_id, b.project_id, r.created_at,
       public.evidence_envelope_digest_v1(e) AS actual, e.envelope_sha256,
       k.envelope, n.envelope AS receipt, n.content_hash, c.completed_at,
       p.content_hash AS commitment, p.object_id, p.envelope AS prepared,
       a.command_id, a.node_id, n.receipt_id
FROM public.release_evidence_bindings b
JOIN public.evidence_envelopes e ON e.tenant_id=b.tenant_id AND e.evidence_id=b.evidence_id
 AND e.recorded_at=b.evidence_recorded_at AND e.envelope_sha256=b.envelope_sha256
JOIN public.runs u ON u.tenant_id=e.tenant_id AND u.run_id=e.run_id
JOIN inv.business_runs w ON w.tenant_id=u.tenant_id AND w.run_id=u.run_id
 AND w.project_id=b.project_id AND w.workspace_id=u.workspace_id
JOIN inv.runs r ON r.tenant_id=w.tenant_id AND r.project_id=w.project_id AND r.run_id=w.run_id
JOIN inv.execution_attempts a ON a.tenant_id=r.tenant_id AND a.project_id=r.project_id
 AND a.run_id=r.run_id AND a.attempt=r.attempt
JOIN inv.result_completions c ON c.tenant_id=a.tenant_id AND c.run_id=a.run_id
 AND c.attempt=a.attempt AND c.command_id=a.command_id
JOIN inv.result_commitments p ON p.tenant_id=c.tenant_id AND p.project_id=r.project_id
 AND p.run_id=r.run_id AND p.command_id=c.command_id AND p.attempt=c.attempt AND p.evidence_id=c.evidence_id
JOIN inv.evidence k ON k.tenant_id=c.tenant_id AND k.run_id=c.run_id AND k.command_id=c.command_id
 AND k.evidence_id=c.evidence_id
JOIN inv.node_stop_receipts n ON n.tenant_id=a.tenant_id AND n.command_id=a.command_id
WHERE b.tenant_id=:tenant AND b.release_id=:release AND b.evidence_id=:eid
 AND b.evidence_recorded_at=:observed AND r.state='succeeded' AND e.action='ac12.transcribed'
""")


def original(row, tenant, start, end):
    check(row is not None, "source or receipt missing")
    check(start <= row.created_at <= row.completed_at <= end, "execution outside observation")
    check(row.actual == row.envelope_sha256, "canonical evidence differs")
    o, e, n = row.origin, row.envelope, row.receipt
    check(o["origin"] == "transcribed-from-inv.evidence" and o["author"] == row.actor_id
          and o["projectId"] == row.project_id and o["runId"] == row.run_id
          and o["sourceEvidenceId"] == e["evidenceId"] and o["sourceSha256"] == fingerprint(e)
          and e == row.prepared and e["result"] == "succeeded"
          and e["runId"] == row.run_id and e["tenantId"] == str(tenant)
          and o["commitmentSha256"] == row.commitment == fingerprint(
              dict(command=str(row.command_id), object=str(row.object_id), evidence=e)),
          "source evidence differs")
    check(o["receiptSha256"] == row.content_hash == fingerprint(n)
          and n["receiptId"] == str(row.receipt_id) == o["receiptId"]
          and n["tenantId"] == str(tenant) and n["projectId"] == row.project_id
          and n["runId"] == row.run_id and n["nodeId"] == row.node_id
          and n["commandId"] == str(row.command_id) and n["stopped"] is True
          and n["processStarted"] is True and n["exitCode"] == 0 and n["reason"] == "exited"
          and n["output"]["sha256"] == e["outputSha256"] == o["outputSha256"],
          "source receipt differs")


def inspect(session, tenant, release, decision, ref, now, observation, votes):
    window, current = observation
    start, end = deployment(window, current, release, now)
    epoch, revision = session.execute(text(
        "SELECT epoch,version_num FROM inv.control_epoch CROSS JOIN public.alembic_version WHERE singleton"
    )).one()
    check(current["epoch"] == str(epoch) and current["revision"] == revision,
          "control database differs")
    p = session.get(ReleaseAcceptanceProposal, decision.proposal_id)
    check(p is not None and p.tenant_id == tenant and p.release_id == release.release_id
          and p.acceptance_id_ref == decision.acceptance_id_ref == ref and p.outcome == "accepted"
          and p.policy_version == release.policy_version and p.policy_registry_sha256 == release.policy_registry_sha256
          and p.target_manifest_sha256 == release.manifest_sha256 and not p.known_limitations,
          "stored proposal differs")
    check(len(votes) == 2 and {v.vote_role: v.user_id for v in votes} == {
        "proposer": p.proposed_by_user_id, "confirmer": decision.accepted_by_user_id}
        and all(0 <= v.created_at.timestamp() - v.auth_time <= 300
                and p.created_at <= v.created_at < p.expires_at for v in votes),
        "human attestations differ")
    refs = [dict(m, observedAt=dt.datetime.fromisoformat(m["observedAt"])) for m in p.measurement_refs]
    check(p.proposal_digest == digest.proposal_digest(
        tenant_id=tenant, release_id=p.release_id, acceptance_id_ref=ref, outcome=p.outcome,
        target_manifest_sha256=p.target_manifest_sha256, policy_version=p.policy_version,
        policy_registry_sha256=p.policy_registry_sha256, reason_code=p.reason_code,
        target_refs=p.target_refs, measurement_refs=refs, known_limitations=[], expires_at=p.expires_at),
        "stored proposal digest differs")
    result = resolver.RESOLVER.resolve(session, tenant_id=tenant, release_id=p.release_id,
                                      target_refs=p.target_refs, measurement_refs=p.measurement_refs)
    check(result.all_resolved and result.scope_verified and result.acceptance_id_ref == ref,
          "target or measurement differs")
    count = session.scalar(text(
        "SELECT count(*) FROM public.release_evidence_bindings WHERE tenant_id=:tenant AND release_id=:rid"
    ), dict(tenant=tenant, rid=p.release_id))
    check(count == len(refs), "release measurement set differs")
    for m in refs:
        row = session.execute(ORIGINAL, dict(tenant=tenant, release=p.release_id, eid=m["evidenceId"],
                                             observed=m["observedAt"])).one_or_none()
        original(row, tenant, start, end)


def refusal(session, tenant, release, decision, ref, now, observation, votes):
    from .release_acceptance import ReferenceNotFound, ReferencesUnresolvable, PrerequisitesUnavailable

    if observation is None:
        return "target and measurement references cannot be resolved"
    try:
        with session.begin_nested():
            inspect(session, tenant, release, decision, ref, now, observation, votes)
    except Difference as error:
        return str(error)
    except PrerequisitesUnavailable:
        return "release registry or binding unavailable"
    except ReferencesUnresolvable:
        return "stored references differ"
    except ReferenceNotFound:
        return "target or measurement missing"
    except Exception:
        return "reference data unavailable or invalid"
    return None
