"""The immutable dispatch event dates Git consent, even after reconciliation."""
from datetime import timedelta
from types import SimpleNamespace
from uuid import uuid4
import hashlib

import pytest
from psycopg.types.json import Jsonb

from inv.approvals import digest
from inv.errors import DomainError
from inv.workspace_git import WorkspaceGit

pytestmark = pytest.mark.postgres


def test_git_consent_consumed_before_expiry(env):
    run = env.runs.create(env.tenant, env.project)
    op = uuid4()
    repo = SimpleNamespace(project=env.project, fingerprint="pin")
    git = WorkspaceGit(SimpleNamespace(db=env.db, git_repositories={"repo": repo}))
    with env.db.transaction(env.tenant) as c:
        gate = c.execute("SELECT version, clock_timestamp() AS now FROM inv.tenant_controls").fetchone()
        then = gate["now"] - timedelta(days=1)
        payload = dict(alias="repo", repositoryFingerprint="pin",
                       snapshotSha256=hashlib.sha256(b"abc").hexdigest())
        row = dict(tenant_id=env.tenant, run_id=run["runId"], operation_id=op,
                   project_id=env.project, created_at=then, expires_at=then + timedelta(minutes=5),
                   phase="completed", recovery_epoch=env.epoch, gate_version=gate["version"],
                   payload=payload, content_digest=digest(payload), snapshot=b"abc")
        with pytest.raises(DomainError):
            git._fresh(c, dict(row, phase="pending"))
        assert git._fresh(c, row, phase="completed") is repo
        with pytest.raises(DomainError):
            git._require_dispatch(c, row)

        def record():
            c.execute(
                """INSERT INTO inv.outbox(tenant_id,run_id,event_id,event_type,payload,created_at)
                   VALUES (%s,%s,%s,'inv.git.dispatched',%s,%s)""",
                (env.tenant, run["runId"], uuid4(),
                 Jsonb(dict(operationId=str(op), contentDigest=digest(payload))), then),
            )

        record()
        git._require_dispatch(c, row)
        for change in (dict(content_digest="other"), dict(operation_id=uuid4()),
                       dict(created_at=then + timedelta(seconds=1)),
                       dict(created_at=then - timedelta(minutes=5), expires_at=then)):
            with pytest.raises(DomainError):
                git._require_dispatch(c, dict(row, **change))
        record()
        with pytest.raises(DomainError):
            git._require_dispatch(c, row)
