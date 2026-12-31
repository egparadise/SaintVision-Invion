"""Hosted disposable PostgreSQL, real operator command and isolated mTLS Go workers."""

from concurrent.futures import ThreadPoolExecutor
from copy import copy, deepcopy
import time
from dataclasses import asdict
import hashlib
import json
import os
from pathlib import Path
import select
import subprocess
import sys
from types import SimpleNamespace
from urllib.parse import urlsplit
from uuid import uuid4

import psycopg
from psycopg import sql
from psycopg.conninfo import conninfo_to_dict
import pytest
from sqlalchemy import URL, create_engine
from inv.errors import DomainError
from inv.model_import import ModelImport, ImportIncomplete, proofs
from inv.model_import_proof import fetch, verify_stop
from test_node_storage_transport import restart_storage

from inv.ids import new_id
from inv.model_registry_config import configured_model_roots
from inv.model_replica import SignedModelVerifier
from inv.node_channels import NodeChannels
from inv.observation import NodeObservation
from inv.storage_sampling import canonical
from inv.storage_commit import StorageSampleStore
import test_model_node as model
from test_model_node import first, remote, storage, node_runtime, inputs, approval  # noqa: F401
from test_model_runtime import actors

pytestmark = pytest.mark.postgres


def install(a, contribution):
    root = a.path / "contributed"
    root.mkdir(mode=0o700)
    (root / "data.bin").write_bytes(b"[2,1]")
    channel = NodeChannels(a.e.db).snapshot(a.node, observation_only=True)
    policy = a.path / "storage-policy.json"
    policy.write_bytes(canonical(dict(channel=asdict(channel), contribution_id=contribution,
                                      root_version=1, root=str(root))))
    policy.chmod(0o600)
    args = list(a.daemon.args)
    args[args.index("--listen") + 1] = urlsplit(a.endpoint).netloc
    a.daemon.terminate()
    a.daemon.communicate(timeout=12)
    a.daemon = subprocess.Popen([*args, "--storage-policy", str(policy)], stdout=subprocess.PIPE,
                                stderr=subprocess.PIPE, text=True)
    assert select.select([a.daemon.stdout], [], [], 10)[0]
    assert "https://" + json.loads(a.daemon.stdout.readline())["listening"] == a.endpoint
    NodeObservation(a.e.db, a.client).poll(a.node)
    return root / "data.bin"


def prepare(a, workers, tmp_path):
    a.root = tmp_path / "pc3"
    a.root.mkdir(mode=0o700)
    (a.root / "data.bin").write_bytes(b"[2,1]")
    a.contribution = new_id("stc")
    a.principal, a.user = model.register_owner(
        a.e, a.contribution, Path("/contribution"), subject=a.jwt.subject("importer"))
    roots = []
    with psycopg.connect(a.e.owner) as conn:
        conn.execute("INSERT INTO inv.project_resource_limits(tenant_id,project_id,cpu_millis,memory_bytes) "
                     "VALUES(%s,%s,5000,6710886400)", (a.e.tenant, a.e.project))
        for slot, worker in enumerate(workers):
            cid = new_id("stc") if slot else a.contribution
            roots.append(dict(nodeId=worker.e.node, contributionId=cid, contributionVersion=1,
                              path=str(a.root)))
            if slot:
                conn.execute("""INSERT INTO public.nodes(node_id,tenant_id,hostname,os_type,os_version,
                    agent_version,status,enrolled_at,heartbeat_sequence,version)
                    VALUES(%s,%s,%s,'linux','test','test','active',now(),0,1)""",
                             (worker.e.node, a.e.tenant, f"worker-{slot}"))
                conn.execute("""INSERT INTO public.storage_contributions(contribution_id,tenant_id,node_id,
                    declared_path,normalized_path,mode,status,registered_by_user_id)
                    VALUES(%s,%s,%s,'/contribution','/contribution','read_only','active',%s)""",
                             (cid, a.e.tenant, worker.e.node, a.user))
                conn.execute("""INSERT INTO public.data_locations(location_id,tenant_id,contribution_id,
                    uri,kind,relative_path,byte_size) VALUES(%s,%s,%s,%s,'model','data.bin',5)""",
                             (new_id("dtl"), a.e.tenant, cid, f"file:worker-{slot}/data.bin"))
            # Preexisting NB-57 and health prerequisites only. No model or Run rows.
            conn.execute("""UPDATE public.data_locations SET project_id=%s,kind='model',byte_size=5,
                checksum_sha256=%s,ready=true,verified_at=now() WHERE contribution_id=%s""",
                         (a.e.project, hashlib.sha256(b"[2,1]").hexdigest(), cid))
    for worker, root in zip(workers, roots):
        worker.replica = install(worker, root["contributionId"])
        observed = StorageSampleStore(a.e.db).collect(
            a.principal, a.e.project, a.run["runId"], root["contributionId"],
            request_id=str(uuid4()), client=a.client,
        )
        assert observed["checkId"] and not observed["replayed"]
    config = dict(identity=dict(tenant_id=a.e.tenant, issuer=a.jwt.issuer, audience=a.jwt.audience,
                                client_ids=["synthetic-web"], jwks_file=str(a.jwt.path)),
                  workspace=dict(tls=a.client_files), modelVerifier=dict(roots=roots, maxReadBytes=1024))
    a.verifier = SignedModelVerifier(a.client, **configured_model_roots(config["modelVerifier"]))
    path = tmp_path / "api.json"
    path.write_text(json.dumps(config, default=str))
    a.body = dict(modelId=new_id("mdl"), version="1.0.0")
    a.workload["command"] = [
        "/usr/local/bin/python3", "-B", "-c",
        "import json,pathlib; w=json.loads(pathlib.Path('model/0000.bin').read_text()); "
        "result=w[0]*3+w[1]; pathlib.Path('outputs').mkdir(); "
        "pathlib.Path('outputs/prediction.json').write_text(json.dumps({'prediction':result})); print(result)",
    ]
    actors(a, a)
    return path


@pytest.fixture
def business(first):
    role, password = "trial_" + uuid4().hex[:20], uuid4().hex
    with psycopg.connect(first.e.owner) as c:
        c.execute(sql.SQL("CREATE ROLE {} LOGIN PASSWORD {} NOSUPERUSER NOBYPASSRLS").format(
            sql.Identifier(role), sql.Literal(password)))
        c.execute(sql.SQL("GRANT inv_app TO {}").format(sql.Identifier(role)))
    try:
        params = conninfo_to_dict(first.e.runtime)
        yield URL.create("postgresql+psycopg", username=role, password=password, host=params["host"],
                         port=int(params.get("port", 5432)), database=params["dbname"]).render_as_string(
                             hide_password=False)
    finally:
        with psycopg.connect(first.e.owner) as c:
            c.execute(sql.SQL("DROP ROLE {}").format(sql.Identifier(role)))


@pytest.mark.parametrize("size", [1, 4])
def test_command_to_execution(first, business, tmp_path, request, size):
    a = first
    workers = [a]
    for slot in range(1, size):
        parent = copy(first)
        parent.path = first.path / f"other-{slot}"
        parent.path.mkdir(mode=0o700)
        extra = model.model_extra.__wrapped__(parent, SimpleNamespace(param=True))
        workers.append(next(extra))
        request.addfinalizer(extra.close)
    config = prepare(a, workers, tmp_path)
    a.extra_node = workers[-1] if size > 1 else None
    for worker in workers[1:]:
        a.runtime.destinations[worker.e.node] = worker.runtime

    def command(*args, key="trial", success=True):
        for worker in workers:
            NodeObservation(a.e.db, a.client).poll(worker.node)
        result = subprocess.run(
            [sys.executable, "tools/register_model_replicas.py", "--config", str(config),
             "--project", a.e.project, "--model", a.body["modelId"], "--version", a.body["version"],
             "--key", key, *args], input=a.jwt.token("importer"), text=True, capture_output=True,
            env=dict(os.environ, INV_BUSINESS_DSN=business, INV_RUNTIME_DSN=a.e.runtime,
                     INV_RECOVERY_EPOCH=a.e.epoch),
        )
        if not success:
            assert result.returncode != 0
            return json.loads(result.stderr.splitlines()[-1])
        assert result.returncode == 0, result.stderr[-240:]
        return json.loads(result.stdout)

    workers[-1].replica.write_bytes(b"[3,1]")
    assert command(key="changed", success=False)["status"] == "aborted_released"
    with psycopg.connect(a.e.owner) as c:
        assert c.execute("SELECT count(*) FROM inv.model_manifests WHERE tenant_id=%s", (a.e.tenant,)).fetchone()[0] == 0
        assert c.execute("SELECT count(*) FROM inv.resource_leases WHERE released_at IS NULL AND tenant_id=%s", (a.e.tenant,)).fetchone()[0] == 0
    workers[-1].replica.write_bytes(b"[2,1]")
    result = command()
    assert result["verified"] and result["nodeIds"] == sorted(w.e.node for w in workers)
    assert command("--check") == command() == result
    assert a.e.runs.get(a.e.tenant, result["sourceRunId"])["state"] == "succeeded"
    workers[-1].replica.unlink()
    assert command("--check", success=False)["error"] == "MODEL-0001"
    workers[-1].replica.write_bytes(b"[2,1]")
    for worker in workers:
        NodeObservation(a.e.db, a.client).poll_resources(worker.node)
    model.test_model_product_http(a, "replacement" if size > 1 else "same")

def test_recovery_and_fencing(first, business, tmp_path, request, monkeypatch):
    from inv import model_import

    a = first
    extra = model.model_extra.__wrapped__(a, SimpleNamespace(param=True))
    b = next(extra)
    request.addfinalizer(extra.close)
    prepare(a, [a, b], tmp_path)
    engine = create_engine(business)
    request.addfinalizer(engine.dispose)

    def registration(key):
        return ModelImport(a.e.db, engine, a.verifier, a.jwt.auth.verify(a.jwt.token("importer")),
                           a.e.project, a.body["modelId"], a.body["version"], key)

    def outstanding():
        with a.e.db.transaction(a.e.tenant) as conn:
            assert not conn.execute("SELECT 1 FROM inv.model_manifests").fetchone()
            return conn.execute(
                "SELECT lease_id FROM inv.resource_leases WHERE released_at IS NULL"
            ).fetchall()

    lost = {}
    def lose_response(client, query, **kwargs):
        result = fetch(client, query, **kwargs)
        if query["challenge"]["channel"]["node_id"] == b.e.node:
            lost.update(request=query, result=result)
            raise OSError("lost response")
        return result

    job = registration("partial")
    with monkeypatch.context() as patch:
        patch.setattr(model_import, "fetch", lose_response)
        with pytest.raises(ImportIncomplete) as failed:
            job.run()
    assert failed.value.recovery == dict(status="recovery_pending", missingReceipts=1,
                                         leasesRecovered=False, nextAction="repeat_original_key")
    assert len(outstanding()) == 1
    with pytest.raises(ImportIncomplete):
        registration("other-key").run()
    assert len(outstanding()) == 1
    restart_storage(b)
    assert fetch(a.client, lost["request"], close_only=True) == lost["result"]
    changed = deepcopy(lost["request"])
    changed["lease"]["fencingToken"] += "1"
    with pytest.raises(DomainError):
        verify_stop(changed, lost["result"])
    with pytest.raises(DomainError):
        fetch(a.client, changed)
    with pytest.raises(ImportIncomplete) as recovered:
        job.run()
    assert recovered.value.recovery == dict(status="aborted_released", missingReceipts=0,
                                            leasesRecovered=True, nextAction="register_new_key")
    assert not outstanding()

    # Crash after durable requests and actual reads, before publication.
    stale = registration("expired")
    plan = stale._start(stale._manifest())
    command = dict(commandId=str(uuid4()), approvalId=new_id("apr"), runId=plan["run"],
                   tenantId=a.e.tenant, projectId=a.e.project, actionDigest="0" * 64,
                   policyVersion="trial", recoveryEpoch=a.e.epoch,
                   expiresAt=plan["requests"][0]["lease"]["expiresAt"])
    with pytest.raises(DomainError, match="Import runs cannot execute commands"):
        model.ToolGateway(a.e.db, a.profile).claim(
            a.node, command, a.workload, proofs(plan), policy=None, runtime=None,
        )
    for query in plan["requests"]:
        assert verify_stop(query, fetch(a.client, query))[1]
    assert len(outstanding()) == 2
    time.sleep(max(0, plan["requests"][-1]["challenge"]["expires_at"] + 1 - time.time()))
    for worker in (a, b):
        NodeObservation(a.e.db, a.client).poll(worker.node)
    with pytest.raises(ImportIncomplete) as expired:
        stale.run()
    assert expired.value.recovery["leasesRecovered"] and not outstanding()

    # A crash before any read and simultaneous recovery must use the same Run.
    resumed = registration("resume")
    plan = resumed._start(resumed._manifest())
    with ThreadPoolExecutor(max_workers=2) as executor:
        results = list(executor.map(lambda _: registration("resume").run(), range(2)))
    assert results[0] == results[1] and results[0]["sourceRunId"] == plan["run"]
