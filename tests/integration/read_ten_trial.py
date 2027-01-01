"""One disposable host only. Never supplies a physical acceptance verdict."""
from contextvars import ContextVar
from functools import wraps
import json
from math import ceil
from pathlib import Path
from time import perf_counter as clock, sleep
from types import SimpleNamespace

import anyio
import httpx
import psycopg
from inv.app import create_app
from inv.control import Control
from jwt_support import jwt_fixture
from test_five_node_http_adapter_live import LiveServer
import test_live_renewal_load as live
from test_live_renewal_load import approval, storage, node_runtime, pytestmark, own

current = ContextVar("measurement", default=None)


def observe(app, patch, rows):
    def instrument(owner, attr, field):
        original = getattr(owner, attr)

        @wraps(original)
        def measured(*args, **kwargs):
            row = current.get()
            if row is None:
                return original(*args, **kwargs)
            start = clock()
            try:
                return original(*args, **kwargs)
            finally:
                row[field] += 1000 * (clock() - start)
                if field == "sql":
                    row["statements"] += 1

        patch.setattr(owner, attr, measured)

    instrument(psycopg, "connect", "connect")
    instrument(psycopg.Cursor, "execute", "sql")
    instrument(psycopg.Connection, "commit", "commit")
    dispatch = anyio.to_thread.run_sync

    async def queued(fn, *args, **kw):
        row = current.get()
        if row is None:
            return await dispatch(fn, *args, **kw)
        start = clock()

        def entered(*a):
            row["threadQueue"] += (clock() - start) * 1000
            return fn(*a)

        return await dispatch(entered, *args, **kw)

    patch.setattr(anyio.to_thread, "run_sync", queued)

    async def measured(scope, receive, send):
        if scope["type"] != "http":
            return await app(scope, receive, send)
        row = dict(connect=0, sql=0, statements=0, commit=0, threadQueue=0)
        token = current.set(row)
        start = clock()

        async def capture(message):
            if message["type"] == "http.response.body" and not message.get("more_body"):
                row["server"] = (clock() - start) * 1000
                row["db"] = row["sql"] + row["commit"]
                row["appResidual"] = row["server"] - row["db"] - row["connect"] - row["threadQueue"]
                rows.append(dict(row))
            await send(message)

        try:
            await app(scope, receive, capture)
        finally:
            current.reset(token)

    return measured


def sample(a, nodes, jobs, patch, path):
    import base64
    from inv.workspace_files import canonical, WorkingGenerations
    from inv.workspace_api import RestrictedWorkspaceRuntime, WorkspaceAPI
    import hashlib
    import os
    from uuid import uuid4
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
    from tools import screen_load as screen, five_node_http_adapter as adapter
    from test_run_five_node_release_load import reduced_manifest

    # Dispose the unrelated planned run created by the base approval fixture.
    Control(a.e.db).cancel(a.people["requester"], a.e.project, a.run["runId"], a.run["version"], "unused")
    jwt = jwt_fixture(path, a.e.tenant)
    own(a, """INSERT INTO inv.project_grants(tenant_id,project_id,subject_id,can_request,can_approve)
               VALUES (%s,%s,%s,true,true)""", (a.e.tenant, a.e.project, jwt.subject("reader")))
    rows = []
    target = nodes[0]
    own(a, "INSERT INTO inv.project_nodes(tenant_id,project_id,node_id) VALUES (%s,%s,%s) ON CONFLICT DO NOTHING",
        (a.e.tenant, a.e.project, target.e.node))
    runtime = RestrictedWorkspaceRuntime(a.e.db, profile=a.profile, node=target.node,
        resources=dict(zip(("cpu","memory"), target.resources)), signing_key=a.key,
        policy_version="roof:test:1", client=a.client)
    root = path/"working"
    root.mkdir(mode=0o700)
    workspace = WorkspaceAPI(a.e.db, WorkingGenerations(root), runtime)
    server = LiveServer(observe(create_app(a.e.db, jwt.auth, workspace=workspace), patch, rows))
    server.start()
    ids = [j.run["runId"] for j in jobs]
    try:
        token = jwt.token("reader")
        import subprocess, sys, signal
        patch.setenv("INV_PLACEMENT_READ_DSN", a.e.owner)
        path.chmod(0o700)
        raw = canonical(dict(format="workspace-snapshot:1",workspaceId=a.workload["workspaceId"],
            directories=[], files=[dict(path="a.txt",executable=False,
            sha256=hashlib.sha256(b"x").hexdigest(),sizeBytes=1,dataBase64="eA==")]))
        body = dict(workload=a.workload,stepId="first-step",targetNodeId=target.e.node,
                    snapshotBase64=base64.b64encode(raw).decode())
        rows.clear()
        m = reduced_manifest()
        m["sourceSha"] = os.environ["GITHUB_SHA"]
        m["placement"] = dict(origin=server.origin, tenantId=a.e.tenant, projectId=a.e.project)
        m["screen"] = dict(runs=ids, drafts=dict(operator=jwt.subject("reader"),epoch=str(a.e.epoch),
                           policyCount=30,eventCount=10,bodySha256=screen.plan._digest(body)),
                           window=dict(start=m["windows"]["cancellation"]["end"], end="2099-01-01T00:00:00Z"))
        sign_key = Ed25519PrivateKey.generate()
        pub = path/"key.pub"
        pub.write_bytes(sign_key.public_key().public_bytes_raw())
        times = dict(approvedBy="trial",approvedAt="2020-01-01T00:00:00Z",
                     expiresAt="2099-01-01T00:00:00Z",sourceSha=m["sourceSha"])
        def sign(name, schema, data):
            signature = base64.b64encode(sign_key.sign(screen.plan._canonical(data))).decode()
            screen.save(path/name, dict(schemaVersion=schema,payload=data,signature=signature))
        sign("approval.json", screen.plan.APPROVAL_SCHEMA, dict(times,runId=m["runId"],
             manifestSha256=screen.plan._digest(m),windows=m["windows"],
             deviceIds=[d["deviceId"] for d in m["devices"]],requestBudget=screen.plan._request_budget(m)))
        sign("http-approval.json", adapter.APPROVAL_SCHEMA, dict(times, tenantId=a.e.tenant,
             projectId=a.e.project,dataClass="synthetic",allowedBaseUrls=[server.origin]))
        screen.persist(path/"operator.json", dict(accessToken=token,expiresAt=times["expiresAt"]))
        screen.persist(path/"policy-body.json",body)
        (path/"http-approval.json").chmod(0o600)
        screen.save(path/"manifest.json",m)

        class Hosted(screen.Observation):
            def __init__(self, manifest, topology, folder):
                self.manifest = manifest
                self.dsn, self.tenant, self.project = a.e.owner, a.e.tenant, a.e.project
                self.workers = [n.e.node for n in nodes[:4]]
                self.colocated = nodes[4].e.node
                self.reference_only = True

            def preflight(self):
                live.check_running(jobs)
                assert len(nodes)==5 and all(n.ready() for n in nodes)
                self.running()

            def health(self):
                assert all(n.ready() for n in nodes)

        patch.setattr(screen,"Observation",Hosted)
        def command(folder, mode):
            return ["--manifest",str(folder/"manifest.json"),"--output",str(folder/"summary.json"),
                    "--execute","--screen-field",str(folder),"--journal",str(folder/"draft-journal"),
                    "--approval-file",str(folder/"approval.json"),"--approval-public-key",str(pub),
                    "--confirm-run",m["runId"],"--screen-drafts",mode]
        crash = path/"crash"
        crash.mkdir(mode=0o700)
        for name in ("policy-body.json","operator.json","http-approval.json"):
            screen.persist(crash/name,screen.plan._read_json(path/name))
        interrupted = dict(m,runId="recovery-"+uuid4().hex)
        screen.persist(crash/"manifest.json",interrupted)
        sign("crash/approval.json", screen.plan.APPROVAL_SCHEMA, dict(times,runId=interrupted["runId"],
             manifestSha256=screen.plan._digest(interrupted),windows=m["windows"],
             deviceIds=[d["deviceId"] for d in m["devices"]],requestBudget=screen.plan._request_budget(m)))
        import pytest
        probe = Hosted(interrupted, None, crash)
        cfg = SimpleNamespace(base_url=server.origin)
        first = screen.DraftBatch(interrupted, crash/"draft-journal",cfg,probe)
        second = screen.DraftBatch(interrupted, path/"draft-journal",cfg,probe)
        with first.exclusive():
            with pytest.raises(screen.plan.ManifestError,match="already active"):
                with second.exclusive():
                    pytest.fail("concurrent admission")
        with second.exclusive():
            second.assert_locked()
        print("two folders one PG lock, reacquired after release")
        args = command(crash,"prepare")
        args[args.index("--confirm-run")+1] = interrupted["runId"]
        # Kill the child after the server commits but before the batch receives the ID.
        child = """
import os, signal, sys, json
from tools import screen_load as s
class Hosted(s.Observation):
    def __init__(self, manifest, topology, folder):
        self.manifest = manifest
        self.dsn = os.environ["INV_PLACEMENT_READ_DSN"]
        self.tenant, self.project = manifest["placement"]["tenantId"],manifest["placement"]["projectId"]
        self.workers, self.colocated = json.loads(os.environ["FIXTURE_NODES"])
    def health(self):
        pass
    def preflight(self):
        self.running()
s.Observation = Hosted
create = s.ApprovedHttpAdapter.screen_create
def kill(self,key):
    create(self,key)
    os.kill(os.getpid(),signal.SIGKILL)
s.ApprovedHttpAdapter.screen_create = kill
sys.exit(s.plan.main(sys.argv[1:]))
"""
        child_env = dict(os.environ,FIXTURE_NODES=json.dumps([[n.e.node for n in nodes[:4]],nodes[4].e.node]))
        child_result = subprocess.run([sys.executable,"-B","-c",child,*args],env=child_env,timeout=30)
        assert child_result.returncode == -signal.SIGKILL
        assert screen.plan.main(args)==3
        args[-1]="clean"
        # Recovery uses the isolated production entry point, no fixture inv imports.
        recovered = subprocess.run([sys.executable,"-I","-B","tools/run_five_node_release_load.py",*args],
            env=dict(os.environ,PYTHONPATH=""),timeout=30)
        assert recovered.returncode==0
        cleanup=screen.plan._read_json(crash/"draft-journal"/"cleanup.json")
        assert cleanup["attempted"]==1 and cleanup["unconfirmed"]==[]
        print("SIGKILL recovered 1, unconfirmed 0")
        journal = path/"draft-journal"
        args=command(path,"prepare")
        assert screen.plan.main(args[:-4]+args[-2:])==3 and not journal.exists()
        assert screen.plan.main(args)==1
        result = json.loads((journal/"screen.json").read_text())
        assert result["status"]=="REFERENCE_ONLY" and not result["formalAcceptance"]
        assert result["complete"] and result["cleanup"]["attempted"]==40
        assert result["cleanup"]["unconfirmed"]==[]
        with a.e.db.transaction(a.e.tenant) as conn:
            check = conn.execute("""SELECT count(*) AS n FROM inv.idempotency i JOIN inv.runs r
                ON i.tenant_id=r.tenant_id AND i.project_id=r.project_id AND i.response->>'runId'=r.run_id
                WHERE i.operation='api.run.create' AND i.key LIKE 'screen-%'
                AND r.state='cancelled' AND r.attempt=0""").fetchone()
            assert check["n"]==41
        print("41 cancelled, 0 attempts, no outstanding releases")
        assert [result["metrics"][name]["observed"] for name in ("read","policy","event")]==[120,30,10]
        assert screen.plan.main(args)==3
        assert json.loads((path/"summary.json").read_text())["reason"]=="SCREEN_BLOCKED"
        Path("dist/read-ten.json").write_text(json.dumps(dict(observations=result, server=rows)))
    finally:
        server.stop()


def test_screen_reads_ten_running(node_runtime, storage, tmp_path, monkeypatch):
    # Use the default fixture node for the fifth service, with four execution workers.
    original = live.add_node
    added = []

    def add(a):
        if len(added) == 4:
            return SimpleNamespace(e=a.e, node=a.node, resources=(a.e.resource, a.memory))
        added.append(original(a))
        return added[-1]

    with monkeypatch.context() as setup:
        setup.setattr(live, "NODES", 5)
        setup.setattr(live, "add_node", add)
        fleet = live.fleet.__wrapped__(node_runtime, storage)
        a, nodes = next(fleet)
    jobs = []
    try:
        for i in range(10):
            own(a, "UPDATE inv.nodes SET heartbeat_at=clock_timestamp()")
            for send in a.renewer.sweep(a.e.tenant):
                send.result(timeout=10)
            jobs.append(live.start(a, nodes[i % 4], i))
        with monkeypatch.context() as patch:
            sample(a, nodes, jobs, patch, tmp_path)
    finally:
        try:
            for job in jobs:
                rid = job.run["runId"]
                version = a.e.runs.get(a.e.tenant, rid)["version"]
                Control(a.e.db).cancel(a.people["requester"], a.e.project, rid, version, "end-"+rid)
            deadline = clock() + 60
            while clock() < deadline:
                if live.count(a, "node_stop_receipts") == len(jobs):
                    break
                if a.worker.once(a.e.tenant, control_only=True) == "idle":
                    sleep(.1)
            assert live.count(a, "node_stop_receipts") == len(jobs)
            with a.e.db.transaction(a.e.tenant) as conn:
                assert not conn.execute("SELECT 1 FROM inv.resource_leases WHERE released_at IS NULL").fetchone()
            print("RELEASED", len(jobs), flush=True)
        finally:
            fleet.close()
