"""Isolated Git publication and measured model registration, without paid inference."""
import base64
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import sys
from datetime import datetime, timezone, timedelta
from uuid import uuid4

import psycopg
import pytest
from business_start_support import approve, call, linked_project, new_request, prepare
from inv.dispatch import DeliveryWorker, DeliveryQueue
from inv.leases import fence
from inv.model_commit import ModelManifestStore
from inv.object_store import LocalObjectStore, ObjectStoreRegistry
from inv.remote_git import GitHubRepository
from inv.s3_client import S3Client, S3Config
from inv.s3_object_store import S3Objects
from inv.stored_models import StoredModels
from inv.workspace_api import WorkspaceAPI
from inv.workspace_files import PrivateTree, RestoreGenerations
from inv.workspace_git import WorkspaceGit
from inv.workspace_recovery import WorkspaceRecovery
from jwt_support import jwt_fixture
from test_business_start_node import approval, first, node_runtime, remote, storage

pytestmark = pytest.mark.postgres
PROGRAM = b"""import os
from pathlib import Path
out = Path(os.environ.get("SV_OUTPUT_DIR", "outputs"))
out.mkdir(exist_ok=True)
values = [1, 2, 3]
(out / "train.txt").write_text("1 2 3")
(out / "weights.bin").write_bytes(bytes([sum(values)]))
"""
DECLARATION = {"licensePolicy": "internal-only-eula-2026", "classification": "restricted"}


def operator_limits(a):
    def cli(*args):
        result = subprocess.run([sys.executable, "tools/provision_upload_limits.py", "--tenant", a.e.tenant, *args],
                                capture_output=True, env={**os.environ, "INV_PROVISION_DSN": a.e.owner})
        assert result.returncode == 0
        assert a.e.tenant.encode() not in result.stdout
        return json.loads(result.stdout)
    token = cli("--check")["confirm"]
    assert cli("--apply", "--confirm", token, "--reason", "Synthetic model")["applied"]
    assert cli("--check")["confirm"] is None


def start(a, f, *, checkpoint=False):
    run, data = new_request(a, files={"src/main.py": PROGRAM})
    workload = data["workload"]
    workload["resources"] = f.workload["resources"]
    workload["timeoutSeconds"] = 10
    workload["command"].extend(["-B", "-c", "raise SystemExit(7)"] if checkpoint else ["-B", "src/main.py"])
    prepared = prepare(a, run, data, status=201).json()
    approve(a, prepared["approval"])
    answer = call(a, "POST", f"{a.base}/runs/{run}/start/enqueue", {
        "startId": data["startId"], "approvalId": prepared["approval"]["approvalId"],
        "expectedVersion": prepared["run"]["version"]}, status=202).json()
    return run, answer["commandId"]


def publish(a, f, tmp, repo):
    seed = os.environ["INV_SYNTHETIC_SEED"]
    assert repo.head() == seed
    run, command = start(a, f, checkpoint=True)
    queue = DeliveryQueue(a.e.db)
    attempt = queue.acquire(a.e.tenant, command_id=command)
    src, restores = tmp / "source", tmp / "restores"
    src.mkdir(mode=0o700)
    (src / "src").mkdir(mode=0o700)
    file = src / "src/main.py"
    file.write_bytes(PROGRAM)
    file.chmod(0o600)
    restores.mkdir(mode=0o700)
    recovery = WorkspaceRecovery(f.storage, RestoreGenerations(restores))
    with a.e.db.transaction(a.e.tenant) as conn:
        leases = conn.execute("SELECT * FROM inv.resource_leases WHERE run_id=%s AND released_at IS NULL", (run,)).fetchall()
    args = (a.e.tenant, a.project, run)
    recovery.checkpoint(*args, a.workspace, "first", PrivateTree(src), proofs={r["lease_id"]: fence(r) for r in leases})
    receipt = f.delivery.deliver(attempt.node, attempt.envelope)["receipt"]
    assert receipt["processStarted"] and receipt["exitCode"] == 7
    assert queue.finish(attempt) == "stopped"
    current = call(a, "GET", f"{a.base}/runs/{run}", status=200).json()
    row = a.e.runs.transition(a.e.tenant, run, "recovering", expected_version=current["version"])
    rid, checkout = str(uuid4()), str(uuid4())
    recovery.restore(*args, a.workspace, 1, "first", rid, expected_version=row["version"])
    recovery.checkout(*args, rid, checkout, f.working, expected_version=row["version"])
    path = f"{a.base}/runs/{run}/checkouts/{checkout}"
    view = call(a, "GET", path + "/files", status=200).json()
    assert base64.b64decode(view["snapshot"]["files"][0]["dataBase64"]) == PROGRAM
    intent = call(a, "POST", path + "/git", dict(alias="sample", mode="push", commit=seed,
                  expectedRevision=view["revision"], expectedSha256=view["sha256"]), status=201).json()
    url = a.base + "/git/" + intent["operationId"]
    for voter in ("alice", "bob"):
        call(a, "POST", url + "/votes", {"contentDigest": intent["contentDigest"], "decision": "approve"}, voter, status=200)
    result = call(a, "POST", url + "/apply", {}, status=200).json()
    if result["phase"] == "dispatched":
        result = call(a, "POST", url + "/reconcile", {}, status=200).json()
    assert result["phase"] == "completed"
    sha = result["result"]["commit"]
    assert re.fullmatch("[0-9a-f]{40}", sha) and sha != seed and repo.head() == sha
    Path(os.environ["INV_SYNTHETIC_OUT"]).write_text(sha, encoding="ascii")
    return intent["operationId"]


def upload(a, run, name):
    data = call(a, "GET", f"/v1/runs/{run}/artifacts/content?path=outputs/{name}", status=200).content
    path = a.base + "/storage/uploads"
    uid = call(a, "POST", path, dict(name=name, sizeBytes=len(data)), status=201).json()["uploadId"]
    path += "/" + uid
    response = a.http.put(path + "/parts/0", content=data, headers={"Content-Type": "application/octet-stream",
                          "Authorization": "Bearer " + a.jwt.token("requester")})
    assert response.status_code == 200
    call(a, "POST", path + "/complete", {}, status=202)
    file = call(a, "GET", path, status=200).json()["file"]
    assert file["sha256"] == hashlib.sha256(data).hexdigest()
    return dict(uri=file["uri"], byteSize=len(data), contentSha256=file["sha256"])


def test_model_journey(first, tmp_path, monkeypatch):
    f = first
    run, attempt = os.environ["GITHUB_RUN_ID"], os.environ["GITHUB_RUN_ATTEMPT"]
    assert run.isdecimal() and attempt.isdecimal()
    assert os.environ["GITHUB_REF"] == "refs/heads/agent/codex/model-journey-dec31-ci"
    assert os.environ["GITHUB_EVENT_NAME"] == "push"
    assert os.environ["GITHUB_REPOSITORY"].lower() == "egparadise/saintvision-invion"
    f.runtime.observe()
    bucket = S3Client(S3Config("http://127.0.0.1:9000", "models-" + uuid4().hex,
                               os.environ["MINIO_ROOT_USER"], os.environ["MINIO_ROOT_PASSWORD"], "us-east-1"))
    assert bucket.create_bucket().status == 200
    provider = S3Objects("test", "fixture", bucket)
    stores = ObjectStoreRegistry([LocalObjectStore(f.storage.provider), provider])
    workspace = WorkspaceAPI(f.e.db, f.working, f.runtime)
    realm = tmp_path / "realm"
    realm.mkdir()
    jwt = jwt_fixture(realm, f.e.tenant, issuer=f"https://synthetic-idp.invalid/{f.e.tenant}")
    with linked_project(f.e, jwt, monkeypatch, workspace, object_stores=stores, upload_provider=provider) as a:
        operator_limits(a)
        repo = GitHubRepository(alias="sample", projectId=a.project, repository=os.environ["GITHUB_REPOSITORY"],
                                branch=f"synthetic-model-{run}-{attempt}", tokenFile=os.environ["INV_SYNTHETIC_TOKEN_FILE"])
        workspace.git_repositories = {"sample": repo}
        files = StoredModels(a.e.db, stores)
        a.business.state.measure_stored_model = files.measure
        a.business.state.dataset_file_matches = files.dataset_file_matches
        a.business.state.stored_commitments = ModelManifestStore(a.e.db, files)
        a.business.state.model_git_source = WorkspaceGit(workspace).model_source
        with psycopg.connect(a.e.owner) as db:
            for actor in ("requester", "alice", "bob"):
                db.execute("INSERT INTO inv.operator_grants(tenant_id,subject_id,person_id,can_git,can_approve)"
                           " VALUES(%s,%s,%s,%s,%s)", (a.e.tenant, jwt.subject(actor), uuid4(),
                                                       actor == "requester", actor != "requester"))
        operation = publish(a, f, tmp_path, repo)
        f.runtime.observe()
        completed, cmd = start(a, f)
        assert DeliveryWorker(a.e.db, f.delivery, output_provider=f.storage.provider).once(a.e.tenant, command_id=cmd) == "stopped"
        assert call(a, "GET", a.base + "/runs/" + completed, status=200).json()["state"] == "succeeded"
        data = upload(a, completed, "train.txt")
        weights = upload(a, completed, "weights.bin")
        uri = weights.pop("uri")
        ds = call(a, "POST", a.base + "/datasets", dict(name="train", sensitivity="synthetic"), status=201).json()
        dv = call(a, "POST", a.base + "/datasets/" + ds["datasetId"] + "/versions",
                  dict(data, version="1.0.0", recordCount=1), status=201).json()
        assert dv["storageMetadataMatched"] and dv["metadataSource"] == "declared"
        model = call(a, "POST", a.base + "/models", {"name": "weights", "task": "ranking"}, "alice", status=201).json()
        versions = a.base + "/models/" + model["modelId"] + "/versions"
        call(a, "POST", versions, dict(weights, version="1.0.0", producedByRunId=completed, gitOperationId=operation,
             lineage=[dict(kind="dataset_version", subjectId=dv["datasetVersionId"])]), "alice", status=201)
        root = versions + "/1.0.0"
        call(a, "POST", root + "/storage-measurement", {"fileUri": uri}, "alice", status=201)
        committed = call(a, "POST", root + "/storage-commitment", DECLARATION, "alice", status=201).json()
        assert not committed["provesNodeReadiness"] and not committed["executionVerified"]
        call(a, "POST", root + "/retention-pin", {"until": (datetime.now(timezone.utc)+timedelta(days=30)).isoformat()}, "alice", status=200)
        call(a, "POST", a.base + "/eval/suites", dict(name="quality", version="1.0.0",
             cases=[dict(key="format", category="structured_output", definition={"expected": "ok"})]), "alice", status=201)
        trace = call(a, "GET", root + "/lineage", actor="alice", status=200).json()
        assert trace["missing"] == ["eval_run"]
        refusal = call(a, "POST", root + "/release", DECLARATION, "alice", status=409)
        assert "eval_run" in refusal.text
        print("MODEL_JOURNEY_THROUGH_STORED_COMMITMENT RELEASE_REFUSED_MISSING_EVAL")
