"""Disposable terminal exercise only. No physical evidence is exported."""
import os
import sys
import json
import time
import tempfile
import subprocess as sp
from pathlib import Path
from contextlib import contextmanager
from threading import Event
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from uuid import uuid4

import psycopg
import pexpect
import pytest
from tools import five_node_lab_preflight as lab, role_release_manifest as roles
from tools import run_five_node_release_load as plan

HERE = Path(__file__).resolve().parent
SHA = os.environ["TRIAL_PRODUCT"]
REPO = Path(os.environ["TRIAL_REPO"])
PROMPT = "NB115_TEST_SHELL> "


def put(path, value):
    path.write_text(value if isinstance(value, str) else json.dumps(value))
    path.chmod(0o600)


def paste(child, text):
    # Interactive bash, real controlling tty, bracketed paste, no transcript.
    child.send("\033[200~" + text.rstrip("\n") + "\033[201~\r")


def shell(root):
    env = dict(os.environ, PS1=PROMPT, PS2="", REPO=str(REPO), APPROVED_SHA=SHA,
               PRIVATE=str(root), PYTHON_BIN=sys.executable, TERM="xterm")
    env.pop("PYTHONPATH", None)
    env.pop("INV_TEST_ADMIN_DSN", None)
    child = pexpect.spawn("/bin/bash", ["--noprofile", "--norc", "-i"],
                          env=env, cwd=str(root), encoding="utf-8", echo=True,
                          timeout=90, dimensions=(60, 240))
    child.expect_exact(PROMPT)
    child.sendline("bind 'set enable-bracketed-paste on'")
    child.expect_exact(PROMPT)
    paste(child, (HERE/"nb115_t0.sh").read_text())
    child.expect_exact(PROMPT)
    return child


def execute(child, root, mode, run_id, policies=None, event=None):
    before = set(root.glob("screen-out.*"))
    block = (HERE/"nb115_block.sh").read_text()
    assert "구현 승인 뒤 기입" not in block, "draft is not released"
    paste(child, block)
    if mode not in ("invalid", "empty"):
        child.expect(r"번호 ([0-9]{4}): ")
        child.sendline(run_id + " " + child.match.group(1))
    if mode in ("normal", "interrupt"):
        assert child.expect_exact(["POLICY_READY", PROMPT]) == 0
        if mode == "interrupt":
            child.sendcontrol("c")
        else:
            policies()
            for i in range(10):
                child.expect_exact(f"SCREEN_READY {i+1}\r\n")
                event(i)
    child.expect_exact(PROMPT)
    output = child.before
    child.sendline("printf '\\nSAME_TERMINAL %s %s\\n' \"$?\" \"$$\"")
    child.expect(r"SAME_TERMINAL ([0-9]+) ([0-9]+)")
    rc, pid = map(int, child.match.groups())
    assert child.isalive() and child.pid == pid
    child.expect_exact(PROMPT)
    created = set(root.glob("screen-out.*")) - before
    if mode in ("empty", "invalid"):
        assert not created and rc != 0 and ("절대 경로의 파일이 아닙니다" if mode=="empty" else "만료 시각이 없습니다") in output
        print("TEST ONLY",mode,"terminal alive",rc,flush=True)
        return
    out, = created
    result = json.loads((out/"summary.json").read_text())
    assert result["formalAcceptance"] is False
    if mode == "repeat":
        print("TEST ONLY",mode,"terminal alive",rc,flush=True)
        assert rc == 3 and result["reason"] == "SCREEN_BLOCKED" and not (out/"journal/screen.json").exists()
        return
    raw = json.loads((out/"journal/screen.json").read_text())
    assert raw["formalAcceptance"] is False
    if mode == "normal":
        assert result["complete"] and "전체 인수의 합격 판정이 아닙니다" in output
        assert rc == {"MEETS_TARGET":0,"TARGET_EXCEEDED":1,"UNMEASURED":3}[result["status"]]
        assert [result["metrics"][k]["observed"] for k in ("read","policy","event")] == [120,30,10]
        # Run the same entry point as collect_release_verdict.judge on clean product.
        sp.run([sys.executable, "-B", "-c", """
import sys,json
from pathlib import Path
from tools import ac11_field_input as gate
folder,sha=Path(sys.argv[1]),sys.argv[2]
assert gate.gate.RepositoryGit(gate.gate.ROOT)._run("rev-parse","HEAD")==sha
assert not gate.gate.RepositoryGit(gate.gate.ROOT)._run("status","--porcelain")
for source in [folder,folder/"journal"]:
    try:
        gate.evaluate(source,folder,sha,[],{})
    except FileNotFoundError as err:
        assert Path(err.filename).name=="approval.json"
    else:
        raise AssertionError("unexpected acceptance")
for path in [folder/"summary.json",folder/"journal/screen.json"]:
    try:
        gate.placement(json.loads(path.read_text()),0,[],None)
    except ValueError as err:
        assert str(err)=="AC-11 field contract mismatch"
    else:
        raise AssertionError("unexpected placement")
""", str(out), SHA], cwd=REPO, env=child.env, check=True)
        print("TEST ONLY collector and placement rejected")
    else:
        assert not raw["complete"] and all(m["p95Ms"] is None for m in raw["metrics"].values())
        if mode == "server":
            assert rc == 3 and raw["interruptedAt"] == "read"
            assert raw["samples"][0]["httpStatus"] in (401,403)
        else:
            assert rc in (3,130) and raw["interruptedAt"] == "policy"
            assert raw["failureClass"] == "KeyboardInterrupt"
    print("TEST ONLY", mode, "terminal alive", rc, flush=True)


@contextmanager
def synthetic_roles():
    containers = {}
    try:
        image = sp.check_output(["docker","inspect","--format","{{.Image}}",os.environ["TRIAL_DB_CONTAINER"]]).decode().strip()
        for name in sorted(roles.CANDIDATE):
            key = "saintvision-" + name
            sp.run(["docker","run","-d","--network=none","--name",key,
                    "--label","com.docker.compose.project=nb115-test-only",
                    "--label","org.opencontainers.image.revision="+SHA,
                    "--entrypoint","sleep",image,"900"],check=True,stdout=sp.DEVNULL)
            containers[name] = dict(container=key,imageId=image)
        yield containers
    finally:
        for item in containers.values():
            sp.run(["docker","rm","-f",item["container"]],stdout=sp.DEVNULL,check=True)


def metadata(a,nodes,folder,m,containers):
    now = datetime.now(timezone.utc)
    with psycopg.connect(a.e.owner) as conn:
        revision, = conn.execute("SELECT version_num FROM public.alembic_version").fetchone()
        conn.execute("INSERT INTO public.tenants(tenant_id,slug,display_name) VALUES(%s,'nb115-test','test only') ON CONFLICT DO NOTHING",(a.e.tenant,))
        conn.execute("""INSERT INTO public.backup_records
                     (backup_id,tenant_id,kind,location_ref,verified,verified_at,checksum_sha256,
                      off_site,completed_at,retention_until,started_at,byte_size)
                     VALUES ('bkp_nb115test',%s,'base','test-only',true,now(),%s,false,now(),
                     now()+interval '1 hour',%s,1)""",(a.e.tenant,"a"*64,now))
        conn.execute("UPDATE inv.nodes SET clock_skew_seconds=0 WHERE tenant_id=%s",(a.e.tenant,))
        certs = dict(conn.execute("SELECT node_id,certificate_sha256 FROM inv.node_channels").fetchall())
        epoch = str(conn.execute("SELECT epoch FROM inv.control_epoch WHERE singleton").fetchone()[0])
    inventory = dict(schemaVersion=lab.FIVE_NODE_INVENTORY_SCHEMA_VERSION,controlPlaneHostId="trial-4",nodes=[])
    for i,n in enumerate(nodes):
        inventory["nodes"].append(dict(nodeId=n.e.node,ip=f"127.0.0.{i+2}",certificateSHA256=certs[n.e.node],
            profile=lab.FIVE_NODE_PROFILE,hostId=f"trial-{i}",failureDomainId=f"trial-{i}",
            coLocatedWithControlPlane=i==4,measurementEligible=dict(s05=i!=4,s07=i!=4),
            exclusionReason="cp-host-colocation" if i==4 else None))
    inventory["revision"] = lab.five_node_inventory_revision(inventory)
    put(folder/"inventory.json",inventory)
    m["inventoryRevision"] = inventory["revision"].split(":")[1]
    for row in m["devices"]:
        row["deviceId"]="trial-"+row["deviceId"]
    for key in ("observerDeviceId","serviceDeviceId"):
        m[key]="trial-"+m[key]
    _,topology = plan.validate_manifest(m)
    m["placement"].update(deviceNodes=dict(zip([*topology.timed_worker_ids,topology.service_device_id],
                                              [n.e.node for n in nodes],strict=True)),
                           images={k:v["imageId"].split(":")[1] for k,v in containers.items()})
    put(folder/"release.json",dict(schemaVersion=roles.SCHEMA,sourceSha=SHA,composeProject="nb115-test-only",
        alembicVersion=revision,controlEpoch=epoch,services=containers,configFiles={}))
    for name in ("read","release"):
        put(folder/(name+".dsn"),a.e.owner)
    return now.isoformat()


def observations(folder,m,at):
    common = dict(runId=m["runId"],observedAt=at,validUntil="2099-01-01T00:00:00Z",testOnly=True)
    put(folder/"pc5.json",dict(common,pc5MemoryFreeMiB=2048,pc5MemoryBelow512Seconds=0))
    put(folder/"health.json",dict({k:True for k in plan.HEALTH_FLAGS},**common,
        devices=m["devices"],inventoryRevision=m["inventoryRevision"],quiet24h=dict(observed=True,active=False),
        pitr=dict(state="on",alarms=[],dataDiskFreeBytes=10000,dataDiskFloorBytes=1024,
                  archiveDiskFreeBytes=10000,at=at,missingAfterBackup=0,lastArchived="trial-only",
                  newestBackup=dict(startedAt=at,encryptedBytes=1))))


def maintain(a,stop,ready):
    while not stop.is_set():
        with psycopg.connect(a.e.owner) as conn:
            conn.execute("UPDATE inv.nodes SET heartbeat_at=clock_timestamp()")
            conn.execute("""INSERT INTO inv.node_resource_snapshots
                SELECT tenant_id,node_id,recovery_epoch,version,clock_timestamp(),
                jsonb_build_object('nodeId',node_id,'tenantId',tenant_id,'recoveryEpoch',recovery_epoch,
                'profileVersion','lan-workspace-v1','cpuCapacityMillis',1950,'memoryCapacityBytes',1073741824,
                'memoryAvailableBytes',134217728,'testOnly',true) FROM inv.node_channels
                ON CONFLICT(tenant_id,node_id) DO UPDATE SET received_at=excluded.received_at""")
        for send in a.renewer.sweep(a.e.tenant):
            send.result(timeout=10)
        ready.set()
        stop.wait(2)


from types import SimpleNamespace
from time import perf_counter as clock, sleep
import httpx
from inv.app import create_app
from inv.control import Control
from jwt_support import jwt_fixture
from test_five_node_http_adapter_live import LiveServer
import test_live_renewal_load as live
from test_live_renewal_load import approval, storage, node_runtime, pytestmark, own


def sample(a, nodes, jobs, path, containers, terminal):
    import base64
    from inv.workspace_files import canonical, WorkingGenerations
    from inv.workspace_api import RestrictedWorkspaceRuntime, WorkspaceAPI
    import hashlib
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
    from tools import five_node_http_adapter as adapter
    from test_run_five_node_release_load import reduced_manifest

    # Dispose the unrelated planned run created by the base approval fixture.
    Control(a.e.db).cancel(a.people["requester"], a.e.project, a.run["runId"], a.run["version"], "unused")
    jwt = jwt_fixture(path, a.e.tenant)
    own(a, """INSERT INTO inv.project_grants(tenant_id,project_id,subject_id,can_request,can_approve)
               VALUES (%s,%s,%s,true,true)""", (a.e.tenant, a.e.project, jwt.subject("trial-operator")))
    own(a, """INSERT INTO inv.project_grants(tenant_id,project_id,subject_id,can_request,can_approve)
               VALUES (%s,%s,%s,true,true)""", (a.e.tenant, a.e.project, jwt.subject("reader")))

    target = nodes[0]
    own(a, "INSERT INTO inv.project_nodes(tenant_id,project_id,node_id) VALUES (%s,%s,%s) ON CONFLICT DO NOTHING",
        (a.e.tenant, a.e.project, target.e.node))
    runtime = RestrictedWorkspaceRuntime(a.e.db, profile=a.profile, node=target.node,
        resources=dict(zip(("cpu","memory"), target.resources)), signing_key=a.key,
        policy_version="roof:test:1", client=a.client)
    root = path/"working"
    root.mkdir(mode=0o700)
    workspace = WorkspaceAPI(a.e.db, WorkingGenerations(root), runtime)
    server = LiveServer(create_app(a.e.db, jwt.auth, workspace=workspace))
    server.start()
    ids = [j.run["runId"] for j in jobs]
    try:
        token = jwt.token("trial-operator")
        base = server.origin + "/v1/projects/" + a.e.project
        def post(route, body):
            reply = httpx.post(base + route, json=body, headers={"Authorization":"Bearer "+token,
                                                             "Idempotency-Key":uuid4().hex})
            assert reply.status_code in (200,201), reply.status_code
            return reply.json()


        folder = path/"screen"
        folder.mkdir(mode=0o700)
        execute(terminal,path,"empty",None)
        m = reduced_manifest()
        m["runId"] = "nb115-test-only-"+uuid4().hex
        m["sourceSha"] = SHA
        m["placement"] = dict(origin=server.origin, tenantId=a.e.tenant, projectId=a.e.project)
        at = metadata(a,nodes,folder,m,containers)
        sign_key = Ed25519PrivateKey.generate()
        pub = folder/"approval.pub"
        pub.write_bytes(sign_key.public_key().public_bytes_raw())
        pub.chmod(0o600)
        times = dict(approvedBy="test-only",approvedAt="2020-01-01T00:00:00Z",
                     expiresAt="2099-01-01T00:00:00Z",sourceSha=SHA)
        def sign(name, schema, data):
            signature = base64.b64encode(sign_key.sign(screen.plan._canonical(data))).decode()
            put(folder/name, dict(schemaVersion=schema,payload=data,signature=signature))
        sign("http-approval.json", adapter.APPROVAL_SCHEMA, dict(times, tenantId=a.e.tenant,
             projectId=a.e.project,dataClass="synthetic",allowedBaseUrls=[server.origin]))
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


        for mode in ("server","interrupt","normal"):
            drafts, policies = [], []
            try:
                drafts.extend(post("/runs", {}) for _ in range(10))
                policies.extend(post("/runs", {}) for _ in range(30))
                m["runId"] = "nb115-test-only-"+uuid4().hex
                m["screen"] = dict(runs=ids, eventRuns=[d["runId"] for d in drafts],
                    policyRuns=[d["runId"] for d in policies],
                    window=dict(start=m["windows"]["cancellation"]["end"],end="2099-01-01T00:00:00Z"))
                observations(folder,m,at)
                sign("approval.json", plan.APPROVAL_SCHEMA, dict(times,runId=m["runId"],
                    manifestSha256=plan._digest(m),windows=m["windows"],
                    deviceIds=[d["deviceId"] for d in m["devices"]],requestBudget=plan._request_budget(m)))
                put(folder/"manifest.json",m)
                if mode=="server":
                    put(folder/"token.json",dict(accessToken=token))
                    execute(terminal,path,"invalid",m["runId"])
                expires = int(time.time())+300
                reader = jwt.token("reader",claims={"exp":expires}) if mode!="server" else "test-only-invalid"
                put(folder/"token.json",dict(accessToken=reader,
                    expiresAt=datetime.fromtimestamp(expires,timezone.utc).isoformat()))
                execute(terminal,path,mode,m["runId"],prepare_and_cancel,trigger)
                if mode=="normal":
                    execute(terminal,path,"repeat",m["runId"])
            finally:
                for item in drafts+policies:
                    rid = item["runId"]
                    state = a.e.runs.get(a.e.tenant,rid)
                    if state["state"] != "cancelled":
                        assert post("/runs/"+rid+"/cancel",dict(expectedVersion=state["version"]))["state"]=="cancelled"
                    assert a.e.runs.get(a.e.tenant,rid)["state"]=="cancelled"
                print("TEST ONLY drafts cleaned",mode,len(drafts)+len(policies),flush=True)
    finally:
        server.stop()


def test_nb115(node_runtime, storage, tmp_path, monkeypatch):
    # Use the default fixture node for the fifth service, with four execution workers.
    assert os.getenv("GITHUB_ACTIONS")=="true" and os.getenv("RUNNER_ENVIRONMENT")=="github-hosted"
    original = live.add_node
    added = []

    def add(a):
        if len(added) == 4:
            return SimpleNamespace(e=a.e, node=a.node, trial_ip="127.0.0.6", resources=(a.e.resource, a.memory))
        added.append(original(a))
        added[-1].trial_ip = f"127.0.0.{len(added)+1}"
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
        with tempfile.TemporaryDirectory(prefix="nb115-test-only-",dir=os.environ["TRIAL_SPACE"]) as directory, ThreadPoolExecutor(1) as pool:
            stop,ready = Event(),Event()
            renewing = pool.submit(maintain,a,stop,ready)
            root = Path(directory)
            terminal = None
            try:
                terminal = shell(root)
                assert ready.wait(10)
                with synthetic_roles() as containers:
                    sample(a,nodes,jobs,root,containers,terminal)
            finally:
                stop.set()
                if terminal is not None:
                    terminal.close(force=True)
                renewing.result(timeout=20)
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
