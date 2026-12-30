"""Opt-in real publication. The isolated CI job owns creation and CAS cleanup."""
import base64
import os
from pathlib import Path
import re
from uuid import uuid4

import psycopg
import pytest
from inv.remote_git import GitHubRepository
from test_configured_workspace_writes import (
    approval, business_login, configured, edit_checkout, node_runtime, remote, storage, workspace_http,
)

pytestmark = [pytest.mark.postgres, pytest.mark.skipif(
    os.getenv("INV_SYNTHETIC_PUBLICATION") != "1", reason="requires isolated synthetic publication job")]


def test_approved_publication(workspace_http, tmp_path, monkeypatch, business_login, record_property):
    a = workspace_http
    run, attempt = os.environ["GITHUB_RUN_ID"], os.environ["GITHUB_RUN_ATTEMPT"]
    assert run.isdecimal() and attempt.isdecimal()
    branch = f"synthetic-workspace-{run}-{attempt}"
    assert os.environ["GITHUB_REF"] == "refs/heads/agent/codex/business-fleet-linux-0087"
    assert os.environ["GITHUB_EVENT_NAME"] == "push"
    assert os.environ["GITHUB_REPOSITORY"].lower() == "egparadise/saintvision-invion"
    seed = os.environ["INV_SYNTHETIC_SEED"]
    assert re.fullmatch("[0-9a-f]{40}", seed)
    repo = dict(alias="sample", projectId=a.e.project, repository=os.environ["GITHUB_REPOSITORY"],
                branch=branch, tokenFile=os.environ["INV_SYNTHETIC_TOKEN_FILE"])
    provider = GitHubRepository(**repo)
    assert provider.head() == seed
    with psycopg.connect(a.e.owner) as db:
        for actor in ("requester", "alice", "bob"):
            db.execute("INSERT INTO inv.operator_grants(tenant_id,subject_id,person_id,can_git,can_approve)"
                       " VALUES(%s,%s,%s,%s,%s)", (a.e.tenant, a.jwt.subject(actor), uuid4(),
                                                    actor == "requester", actor != "requester"))
    with configured(a, tmp_path, monkeypatch, business_login, record_property, [repo]) as http:
        checkout = a.url + "/checkouts/" + a.checkout_id
        for attempt_no in range(2):
            view = http.get(checkout+"/files", headers=a.headers()).json()
            file, = view["snapshot"]["files"]
            assert file["path"] == "src/main.py" and not file["executable"]
            assert base64.b64decode(file["dataBase64"], validate=True) == (
                b"print('checkpoint')\n" if not attempt_no else b"print('synthetic')\n")
            proposal = http.post(checkout+"/git", headers=a.headers(key=f"proposal-{attempt_no}"),
                                 json=dict(alias="sample", mode="push", commit=seed,
                                           expectedRevision=view["revision"], expectedSha256=view["sha256"]))
            assert proposal.status_code == 201
            intent = proposal.json()
            url = f"/v1/projects/{a.e.project}/git/{intent['operationId']}"
            for actor in ("alice", "bob"):
                vote = http.post(url+"/votes", headers=a.headers(actor),
                                 json=dict(contentDigest=intent["contentDigest"], decision="approve"))
                assert vote.status_code == 200
                if actor == "alice":
                    assert http.post(url+"/apply", headers=a.headers(), json={}).status_code == 403
                    assert provider.head() == seed
            if not attempt_no:
                edit_checkout(a)
                assert http.post(url+"/apply", headers=a.headers(), json={}).status_code == 409
                assert provider.head() == seed
                continue
            result = http.post(url+"/apply", headers=a.headers(), json={})
            assert result.status_code == 200
            if result.json()["phase"] == "dispatched":
                result = http.post(url+"/reconcile", headers=a.headers(), json={})
            assert result.json()["phase"] == "completed"
            commit = result.json()["result"]["commit"]
            assert re.fullmatch("[0-9a-f]{40}",commit) and commit != seed
            Path(os.environ["INV_SYNTHETIC_OUT"]).write_text(commit, encoding="ascii")
            assert provider.head() == commit
