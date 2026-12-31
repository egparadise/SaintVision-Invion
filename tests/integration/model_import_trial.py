"""Hosted disposable PostgreSQL, real operator command and isolated mTLS Go workers."""

from copy import copy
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
from sqlalchemy import URL

from inv.ids import new_id
from inv.model_registry_config import configured_model_roots
from inv.model_replica import SignedModelVerifier
from inv.node_channels import NodeChannels
from inv.observation import NodeObservation
from inv.storage_sampling import canonical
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
            conn.execute("""INSERT INTO public.storage_checks(check_id,tenant_id,contribution_id,
                healthy,reachable,sampled_count,mismatch_count,detail) VALUES(%s,%s,%s,true,true,1,0,'{}')""",
                         (new_id("chk"), a.e.tenant, cid))
    for worker, root in zip(workers, roots):
        worker.replica = install(worker, root["contributionId"])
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
            return
        assert result.returncode == 0, result.stderr[-240:]
        return json.loads(result.stdout)

    workers[-1].replica.write_bytes(b"[3,1]")
    command(key="changed", success=False)
    with psycopg.connect(a.e.owner) as c:
        assert c.execute("SELECT count(*) FROM inv.model_manifests WHERE tenant_id=%s", (a.e.tenant,)).fetchone()[0] == 0
        assert c.execute("SELECT count(*) FROM inv.resource_leases WHERE released_at IS NULL AND tenant_id=%s", (a.e.tenant,)).fetchone()[0] == 0
    workers[-1].replica.write_bytes(b"[2,1]")
    result = command()
    assert result["verified"] and result["nodeIds"] == sorted(w.e.node for w in workers)
    assert command("--check") == command() == result
    assert a.e.runs.get(a.e.tenant, result["sourceRunId"])["state"] == "succeeded"
    for worker in workers:
        NodeObservation(a.e.db, a.client).poll_resources(worker.node)
    model.test_model_product_http(a, "replacement" if size > 1 else "same")
