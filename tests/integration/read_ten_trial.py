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
        base = server.origin + "/v1/projects/" + a.e.project
        def post(route, body):
            reply = httpx.post(base + route, json=body, headers={"Authorization":"Bearer "+token,
                                                             "Idempotency-Key":uuid4().hex})
            assert reply.status_code in (200,201), reply.status_code
            return reply.json()

        drafts = [post("/runs", {}) for _ in range(10)]
        policies = [post("/runs", {}) for _ in range(30)]
        rows.clear()
        m = reduced_manifest()
        m["sourceSha"] = os.environ["GITHUB_SHA"]
        m["placement"] = dict(origin=server.origin, tenantId=a.e.tenant, projectId=a.e.project)
        m["screen"] = dict(runs=ids, eventRuns=[d["runId"] for d in drafts],
                           policyRuns=[d["runId"] for d in policies],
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
        screen.save(path/"token.json", dict(accessToken=token))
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

        def trigger(index):
            d = drafts[index]
            assert post("/runs/"+d["runId"]+"/cancel",dict(expectedVersion=d["version"]))["state"]=="cancelled"

        def prepare_and_cancel():
            raw = canonical(dict(format="workspace-snapshot:1",workspaceId=a.workload["workspaceId"],
                directories=[], files=[dict(path="a.txt",executable=False,
                sha256=hashlib.sha256(b"x").hexdigest(),sizeBytes=1,dataBase64="eA==")]))
            for d in policies:
                route = "/runs/"+d["runId"]
                prepared = post(route+"/start/prepare", dict(workload=a.workload, startId=str(uuid4()),
                    stepId="first-step", expectedVersion=d["version"], targetNodeId=target.e.node,
                    snapshotBase64=base64.b64encode(raw).decode()))
                assert post(route+"/cancel",dict(expectedVersion=prepared["run"]["version"]))["state"]=="cancelled"

        patch.setattr(screen,"policy_ready",prepare_and_cancel)
        patch.setattr(screen,"Observation",Hosted)
        patch.setattr(screen,"ready",trigger)
        journal = path/"journal"
        args = ["--manifest",str(path/"manifest.json"),"--output",str(path/"summary.json"),
                "--execute","--screen-field",str(path),"--journal",str(journal),
                "--approval-file",str(path/"approval.json"),"--approval-public-key",str(pub)]
        assert screen.plan.main(args)==3 and not journal.exists()
        args.extend(["--confirm-run",m["runId"]])
        assert screen.plan.main(args)==1
        result = json.loads((journal/"screen.json").read_text())
        assert result["status"]=="REFERENCE_ONLY" and not result["formalAcceptance"]
        assert result["complete"]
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
