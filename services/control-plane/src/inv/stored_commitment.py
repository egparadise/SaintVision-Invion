"""Stored bytes only. No replica, placement, or execution authority."""
from hashlib import sha256
from uuid import UUID

import psycopg
from psycopg.types.json import Jsonb

from .approvals import Principal
from .errors import DomainError
from .model_manifest import canonical, rejected
from .model_view import _validate_identity
from .runs import event

KIND = "stored-object-v1"
OP = "model.storage.commit"


def _manifest(model, version, run, evidence, declaration):
    _validate_identity(model, version)
    return {
        "format": KIND, "modelId": model, "version": version, "sourceRunId": run,
        "modelVersionId": evidence["modelVersionId"], "measurementId": evidence["measurementId"],
        "fileUri": evidence["fileUri"], "contentSha256": evidence["contentSha256"],
        "byteSize": evidence["byteSize"], "classification": declaration["classification"],
        "licensePolicy": declaration["licensePolicy"],
    }


def observation(store, actor, project, model, version, evidence):
    with store.db.transaction(str(actor.tenant_id)) as conn:
        store.auth._grant(conn, project, actor.external_subject, "can_approve")
        row = conn.execute(
            """SELECT manifest,manifest_sha256,source_run_id FROM inv.model_manifests
               WHERE project_id=%s AND model_id=%s AND version=%s""", (project, model, version)
        ).fetchone()
        if not row:
            rejected()
        body = row["manifest"]
        if body.get("format") != KIND or not {"licensePolicy", "classification"} <= body.keys():
            rejected()
        expected = _manifest(model, version, row["source_run_id"], evidence, body)
        if canonical(expected) != canonical(body) or sha256(canonical(body)).hexdigest() != row["manifest_sha256"]:
            rejected()
        return dict(body, projectId=project, manifestHash=row["manifest_sha256"])


def commit_file(store, actor, project, run, proposal, evidence, key):
    model, version, declaration = proposal
    body = _manifest(model, version, run, evidence, declaration)
    if not run or evidence["evidenceKind"] != KIND or evidence["provesNodeReadiness"] is not False:
        rejected()
    principal = Principal(str(actor.tenant_id), actor.external_subject)
    obj, ver = map(UUID, body["fileUri"].removeprefix("inv://files/").split("/"))

    def finish(conn, digest, size):
        if (digest, size) != (body["contentSha256"], body["byteSize"]):
            rejected()
        prior = store.auth._ledger(conn, principal, project, OP, key, body)
        if prior is not None:
            return prior
        commitment = sha256(canonical(body)).hexdigest()
        conn.execute(
            """INSERT INTO inv.model_manifests
               (tenant_id,project_id,model_id,version,manifest,manifest_sha256,source_run_id,recovery_epoch)
               VALUES(%s,%s,%s,%s,%s,%s,%s,%s)""",
            (principal.tenant_id, project, model, version, Jsonb(body), commitment, run, store.db.recovery_epoch),
        )
        response = dict(modelId=model, version=version, sourceRunId=run, manifestHash=commitment,
                        measurementId=body["measurementId"], evidenceKind=KIND, committed=True,
                        provesNodeReadiness=False, executionVerified=False)
        event(conn, principal.tenant_id, run, "inv.model.storage_committed", response)
        return store.auth._save(conn, project, OP, key, response)

    try:
        return store.verifier.measure(tenant=actor.tenant_id, subject=actor.external_subject, user=actor.user_id,
                                      project=project, model_version=body["modelVersionId"], obj=obj, version=ver,
                                      expected_hash=body["contentSha256"], expected_size=body["byteSize"],
                                      on_verified=finish)
    except psycopg.errors.UniqueViolation:
        raise DomainError("MODEL-0003", "Model version is already committed", 409) from None
