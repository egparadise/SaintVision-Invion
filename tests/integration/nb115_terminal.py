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
import re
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
    env["NO_PROXY"]="127.0.0.1,localhost"
    child = pexpect.spawn("/bin/bash", ["--noprofile", "--norc", "-i"],
                          env=env, cwd=str(root), encoding="utf-8", echo=True,
                          timeout=90, dimensions=(60, 240))
    child.expect_exact(PROMPT)
    child.sendline("bind 'set enable-bracketed-paste on'")
    child.expect_exact(PROMPT)
    paste(child, (HERE/"nb115_t0.sh").read_text())
    child.expect_exact(PROMPT)
    return child


def diagnose(folder):
    # Read-only rerun of the real probe. Print only source line coordinates.
    env={k:v for k,v in os.environ.items() if k!="PYTHONPATH"}
    env.update(INV_RELEASE_INSPECTION_DSN=(folder/"release.dsn").read_text(),
               INV_PLACEMENT_READ_DSN=(folder/"read.dsn").read_text())
    sp.run([sys.executable,"-B","-c","""
import json,sys,traceback
from pathlib import Path
from tools.run_five_node_release_load import screen_contracts,validate_manifest
screen_contracts()
from tools.screen_load import Observation
f=Path(sys.argv[1])
m=json.loads((f/"manifest.json").read_text())
_,t=validate_manifest(m)
m["screen"].update(policyRuns=[],eventRuns=[])
try:
    Observation(m,t,f).preflight()
except Exception as e:
    for frame in traceback.extract_tb(e.__traceback__):
        if frame.filename.endswith(".py"):
            print(Path(frame.filename).name+":"+str(frame.lineno)+":",flush=True)
else:
    print("TEST ONLY stage probe-confirmed",flush=True)
""",str(folder)],env=env,cwd=REPO,check=True)
    for name in ("intent","progress","cleanup","screen"):
        target=folder/"draft-journal"/(name+".json")
        if target.exists():
            print("TEST ONLY stage",name,flush=True)
            if name=="progress":
                data=json.loads(target.read_text())
                print("TEST ONLY stage",data["stage"],flush=True)
                print("TEST ONLY attempted",data["attempted"],flush=True)


def execute(child, root, mode, run_id=None):
    out = root/"screen"
    journal = out/"draft-journal"
    action = "clean" if mode in ("clean","again","no-intent","no-progress","contracts","clean-expired","read-error","delete-error","overlap","no-journal") else "prepare"
    block = (HERE/"nb115_block.sh").read_text()
    assert block.count("<prepare 또는 clean>")==1
    block = block.replace("<prepare 또는 clean>",action)
    prior=set(out.glob(".this-run.*"))
    started=time.monotonic()
    print("TEST ONLY begin",mode,flush=True)
    if mode=="normal":
        print("TEST ONLY renewal normal-start",datetime.now(timezone.utc).isoformat(),flush=True)
    paste(child, block)
    prompt = child.expect([r"번호 ([0-9]{4}): ",re.escape(PROMPT)])
    if prompt==0:
        tmp,=set(out.glob(".this-run.*"))-prior
        assert tmp.stat().st_mode & 0o777==0o600
        if mode=="read-error":
            tmp.chmod(0o200)
        if mode=="delete-error":
            out.chmod(0o500)
        if mode=="overlap":
            assert len(prior)==1 and tmp not in prior
        child.sendline(("test-only-wrong" if mode=="decline" else run_id) + " " + child.match.group(1))
        if mode in ("kill","ctrl-c"):
            # Only interrupt after all creations are committed, before policy processing.
            for _ in range(1800):
                if (out/"summary.json").exists():
                    kind=json.loads((out/"summary.json").read_text()).get("failureClass","none")
                    if re.fullmatch("[A-Za-z_]{1,45}",kind):
                        print("TEST ONLY refusal",kind,flush=True)
                    diagnose(out)
                    raise AssertionError("stopped before interrupt")
                f=journal/"progress.json"
                if f.is_file() and json.loads(f.read_text())["stage"]=="observing":
                    break
                time.sleep(.05)
            else:
                raise AssertionError("creation not finished")
            import psutil, signal
            processes=[pr for pr in psutil.Process(child.pid).children(recursive=True)
                       if "tools/run_five_node_release_load.py" in pr.cmdline() and "--screen-drafts" in pr.cmdline()]
            assert len(processes)==1
            if mode=="kill":
                processes[0].send_signal(signal.SIGKILL)
            else:
                child.sendcontrol("c")
        child.expect_exact(PROMPT,timeout=310)
    elapsed = time.monotonic()-started
    if mode=="normal":
        print("TEST ONLY renewal normal-end",datetime.now(timezone.utc).isoformat(),flush=True)
    output = child.before
    child.sendline("printf '\\nSAME_TERMINAL %s %s\\n' \"$?\" \"$$\"")
    child.expect(r"SAME_TERMINAL ([0-9]+) ([0-9]+)")
    rc, pid = map(int, child.match.groups())
    assert child.isalive() and child.pid == pid
    child.expect_exact(PROMPT)
    print("TEST ONLY",mode,"terminal alive",rc,"block seconds",round(elapsed,2),flush=True)
    if mode=="decline":
        assert prompt==0 and rc==2 and "대상이나 번호가 다릅니다" in output
        assert not journal.exists() and not (out/"summary.json").exists() and not tmp.exists()
        return
    if mode in ("read-error","delete-error"):
        assert rc==2 and "종료 코드 2" in output and "미확인" in output
        assert "Traceback" not in output and str(root) not in output and tmp.name not in output
        assert "초안 정리: 끝남" not in output
        if mode=="read-error":
            assert "이번 실행의 결과가 없습니다(종료 코드 0)" in output and not tmp.exists()
        else:
            assert "이번 실행의 결과를 읽거나 지우지 못했습니다" in output and tmp.is_file()
            assert json.loads(tmp.read_text())["reason"]=="APPROVED_INV_CONTRACTS_UNAVAILABLE"
            out.chmod(0o700)
            tmp.unlink()
        return
    assert set(out.glob(".this-run.*"))==prior
    if mode in ("no-journal","overlap"):
        assert rc==3 and "초안 정리: 미확인" in output and "초안 정리: 끝남" not in output
        if mode=="no-journal":
            assert "draft-journal이 없습니다" in output
        else:
            assert "BlockingIOError" in output
        return
    if mode in ("clean","again"):
        assert rc==0 and "초안 정리: 끝남" in output
        r=json.loads((out/"summary.json").read_text())
        assert r["status"]=="CLEANED" and not r["unconfirmed"] and r["attempted"]==60
        return
    if (out/"summary.json").exists():
        diagnostic=json.loads((out/"summary.json").read_text())
        kind=diagnostic.get("failureClass")
        if kind in {"ManifestError","ValueError","ApprovalError","ConnectorError","FileNotFoundError","PermissionError","KeyError","RuntimeError","TypeError","AttributeError","NotNullViolation","UniqueViolation","UndefinedTable","UndefinedColumn","InvalidTextRepresentation","ContractError"}:
            print("TEST ONLY refusal",kind,flush=True)
    if mode=="ctrl-c":
        print("TEST ONLY stage", "interrupt-cleaned" if "초안 정리: 끝남" in output else "interrupt-unconfirmed",flush=True)
        assert rc==3 and "초안 정리: 끝남" in output and "끝까지 관측하지 못했습니다" in output
        assert diagnostic["cleanup"]["status"]=="CLEANED" and diagnostic["status"]=="UNMEASURED"
        return
    if mode!="normal":
        if mode in ("empty","invalid","repeat"):
            assert rc==2 and prompt==1
            label={"empty":"절대 경로의 파일이 아닙니다","invalid":"소유자나 권한이 다르거나 빈 파일","repeat":"이미 시작한 관측"}[mode]
            assert "중단: "+label in output
        else:
            assert prompt==0 and "초안 정리: 끝남" not in output
            if mode=="kill":
                assert rc==2 and "이번 실행의 결과가 없습니다" in output
                assert (journal/"intent.json").exists() and not (journal/"cleanup.json").exists()
            else:
                assert rc==3
            if mode in ("no-intent","no-progress"):
                assert "초안 정리: 미확인" in output and "담당에게 넘기세요" in output
            if mode in ("contracts","clean-expired"):
                assert "초안 정리: 미확인" in output
            if mode=="contracts":
                assert "APPROVED_INV_CONTRACTS_UNAVAILABLE" in output
                assert json.loads((out/"summary.json").read_text())["status"]=="CLEANED"
            if mode in ("expired","short","server","different-operator"):
                assert "관측이 시작되지 않았습니다" in output and "SCREEN_BLOCKED" in output
        if mode in ("empty","invalid","expired","short","server","different-operator"):
            assert not journal.exists()
        assert not (out/".this-run.json").exists()
        return
    if mode=="normal":
        print("TEST ONLY login budget remaining",int(datetime.fromisoformat(json.loads((out/"operator.json").read_text())["expiresAt"]).timestamp()-time.time()),flush=True)
        result=json.loads((out/"summary.json").read_text())
        raw=json.loads((journal/"screen.json").read_text())
        assert raw["formalAcceptance"] is result["formalAcceptance"] is False
        if not result.get("complete"):
            stage=result.get("interruptedAt","unknown")
            if stage in ("preflight","browser","cohort","read","policy","event","final","unknown"):
                print("TEST ONLY stage",stage,flush=True)
        assert "초안 정리: 끝남" in output
        assert result["complete"] and "전체 인수의 합격 판정이 아닙니다" in output
        assert rc == {"MEETS_TARGET":0,"TARGET_EXCEEDED":1,"UNMEASURED":3}[result["status"]]
        assert [result["metrics"][k]["observed"] for k in ("read","policy","event")] == [120,30,30]
        assert result["cleanup"]["status"]=="CLEANED" and result["cleanup"]["unconfirmed"]==[]
        assert elapsed<300
        # Run the same entry point as collect_release_verdict.judge on clean product.
        sp.run([sys.executable, "-B", "-c", """
import sys,json
from pathlib import Path
from tools import ac11_field_input as gate
folder,sha=Path(sys.argv[1]),sys.argv[2]
assert gate.gate.RepositoryGit(gate.gate.ROOT)._run("rev-parse","HEAD")==sha
assert not gate.gate.RepositoryGit(gate.gate.ROOT)._run("status","--porcelain")
for source in [folder,folder/"draft-journal"]:
    try:
        gate.evaluate(source,folder,sha,[],{})
    except ValueError as err:
        assert source==folder and str(err)=="AC-11 field contract mismatch"
    except FileNotFoundError as err:
        assert Path(err.filename).name=="approval.json"
    else:
        raise AssertionError("unexpected acceptance")
for path in [folder/"summary.json",folder/"draft-journal/screen.json"]:
    try:
        gate.placement(json.loads(path.read_text()),0,[],None)
    except ValueError as err:
        assert str(err)=="AC-11 field contract mismatch"
    else:
        raise AssertionError("unexpected placement")
""", str(out), SHA], cwd=REPO, env={k:v for k,v in os.environ.items() if k!="PYTHONPATH"}, check=True)
        print("TEST ONLY collector and placement rejected")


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


from threading import Lock

renew_lock=Lock()
next_sweep=0


def refresh(a,folder=None,m=None):
    global next_sweep
    with renew_lock:
        # Bring the next real delivery forward, never extend deadlines in SQL.
        own(a,"UPDATE inv.execution_sessions SET next_renew_at=clock_timestamp()")
        expected=10
        if folder:
            from tools.screen_load import Observation
            os.environ["INV_PLACEMENT_READ_DSN"]=a.e.owner
            try:
                probe=Observation(dict(m,screen=dict(m["screen"],eventRuns=[],policyRuns=[])),
                                  plan.validate_manifest(m)[1],folder)
            finally:
                del os.environ["INV_PLACEMENT_READ_DSN"]
            def mark(name):
                print("TEST ONLY renewal",name,datetime.now(timezone.utc).isoformat(),flush=True)
            probe.running()
            mark("ten-current")
            _,r=a.renewer.sessions.renew(a.e.tenant)
            mark("issued")
            try:
                probe.running()
            except plan.ManifestError as error:
                assert str(error)=="renewal timeout"
                mark("timeout-closed")
            else:
                raise AssertionError("missing reply accepted")
            assert a.renewer._send(a.e.tenant,r["payload"]["nodeId"],[r])==1
            mark("acknowledged")
            probe.running()
            mark("ten-current")
            _,r=a.renewer.sessions.renew(a.e.tenant)
            mark("issued")
            with ThreadPoolExecutor(1) as pending:
                flight=pending.submit(probe.running)
                time.sleep(.15)
                assert not flight.done()
                mark("still-waiting")
                assert a.renewer._send(a.e.tenant,r["payload"]["nodeId"],[r])==1
                mark("acknowledged")
                flight.result(timeout=2)
                mark("ten-current")
            expected-=2
        confirmed=sum(f.result(timeout=10) for f in a.renewer.sweep(a.e.tenant))
        assert confirmed==expected
        next_sweep=time.monotonic()
        print("TEST ONLY stage renewed",flush=True)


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
        with renew_lock:
            if time.monotonic()>=next_sweep:
                sends=a.renewer.sweep(a.e.tenant)
                if sends:
                    count=sum(send.result(timeout=10) for send in sends)
                    print("TEST ONLY renewal periodic-"+("ten" if count==10 else "batch"),datetime.now(timezone.utc).isoformat(),flush=True)
        ready.set()
        stop.wait(2)


from types import SimpleNamespace
from time import perf_counter as clock, sleep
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
    app=create_app(a.e.db, jwt.auth, workspace=workspace)
    from asyncio import sleep as pause
    held,release,delay=Event(),Event(),Event()
    statuses=[]
    async def observe(scope,receive,send):
        if delay.is_set() and "/runs/" in scope.get("path","") and not held.is_set():
            held.set()
            for _ in range(350):
                if release.is_set():
                    break
                await pause(.01)
        async def forward(message):
            if message["type"]=="http.response.start" and scope["path"]=="/v1/session":
                statuses.append(message["status"])
            if message["type"]=="http.response.start" and message["status"]>=400:
                print("TEST ONLY http",int(message["status"]),flush=True)
            await send(message)
        await app(scope,receive,forward)
    server = LiveServer(observe)
    server.start()
    ids = [j.run["runId"] for j in jobs]
    try:
        import shutil
        folder = path/"screen"
        folder.mkdir(mode=0o700)
        execute(terminal,path,"empty")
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
            signature = base64.b64encode(sign_key.sign(plan._canonical(data))).decode()
            put(folder/name, dict(schemaVersion=schema,payload=data,signature=signature))
        sign("http-approval.json", adapter.APPROVAL_SCHEMA, dict(times, tenantId=a.e.tenant,
             projectId=a.e.project,dataClass="synthetic",allowedBaseUrls=[server.origin]))
        raw = canonical(dict(format="workspace-snapshot:1",workspaceId=a.workload["workspaceId"],
            directories=[], files=[dict(path="a.txt",executable=False,
            sha256=hashlib.sha256(b"x").hexdigest(),sizeBytes=1,dataBase64="eA==")]))
        body=dict(workload=a.workload,stepId="first-step",targetNodeId=target.e.node,
                  snapshotBase64=base64.b64encode(raw).decode())
        put(folder/"policy-body.json",body)
        m["screen"]=dict(runs=ids,window=dict(start=m["windows"]["cancellation"]["end"],
            end="2099-01-01T00:00:00Z"),drafts=dict(operator=jwt.subject("trial-operator"),epoch=str(a.e.epoch),
            policyCount=30,eventCount=30,bodySha256=plan._digest(body)))
        def issue(seconds=300,subject="trial-operator"):
            expires=int(time.time())+seconds
            token=jwt.token(subject,claims={"exp":expires,"iat":expires-300})
            put(folder/"operator.json",dict(accessToken=token,expiresAt=datetime.fromtimestamp(expires,timezone.utc).isoformat()))
        def new():
            m["runId"]="nb115-test-only-"+uuid4().hex
            observations(folder,m,at)
            sign("approval.json",plan.APPROVAL_SCHEMA,dict(times,runId=m["runId"],
                manifestSha256=plan._digest(m),windows=m["windows"],
                deviceIds=[d["deviceId"] for d in m["devices"]],requestBudget=plan._request_budget(m)))
            put(folder/"manifest.json",m)
            return m["runId"]
        def verify(expected):
            with psycopg.connect(a.e.owner) as conn:
                rows=conn.execute("""SELECT state FROM inv.runs WHERE tenant_id=%s AND run_id IN
                  (SELECT response->>'runId' FROM inv.idempotency WHERE operation='api.run.create'
                    AND key LIKE %s)""",(a.e.tenant,"screen-"+plan._digest(m)+"-%")).fetchall()
                assert len(rows)==30+m["screen"]["drafts"]["eventCount"] and all(row[0]==expected for row in rows)
        rid=new()
        issue()
        (folder/"operator.json").chmod(0o644)
        execute(terminal,path,"invalid",rid)
        issue()
        execute(terminal,path,"decline",rid)
        issue(-90)
        execute(terminal,path,"expired",rid)
        issue(120)
        execute(terminal,path,"short",rid)
        issue(300,"reader")
        execute(terminal,path,"different-operator",rid)
        issue()
        data=json.loads((folder/"operator.json").read_text())
        put(folder/"operator.json",dict(data,accessToken="bad"))
        statuses.clear()
        execute(terminal,path,"server",rid)
        assert statuses and statuses[-1] in (401,403)
        print("TEST ONLY http",statuses[-1],flush=True)
        issue()
        execute(terminal,path,"no-journal",rid)
        (folder/"summary.json").unlink(missing_ok=True)
        print("TEST ONLY stage preflight",flush=True)
        refresh(a,folder,m)
        diagnose(folder)
        execute(terminal,path,"kill",rid)
        verify("draft")
        journal=folder/"draft-journal"
        execute(terminal,path,"repeat",rid)
        for name in ("intent","progress"):
            file=journal/(name+".json")
            saved=file.read_bytes()
            file.unlink()
            try:
                execute(terminal,path,"no-"+name,rid)
                verify("draft")
            finally:
                file.write_bytes(saved)
                file.chmod(0o600)
        issue(-90)
        execute(terminal,path,"clean-expired",rid)
        verify("draft")
        issue()
        (folder/"release.dsn").unlink()
        second=shell(path)
        try:
            with ThreadPoolExecutor(1) as workers:
                delay.set()
                first=workers.submit(execute,terminal,path,"clean",rid)
                try:
                    assert held.wait(12)
                    execute(second,path,"overlap",rid)
                finally:
                    release.set()
                first.result(timeout=120)
        finally:
            second.close(force=True)
        verify("cancelled")
        execute(terminal,path,"again",rid)
        execute(terminal,path,"read-error",rid)
        verify("cancelled")
        put(folder/"release.dsn",a.e.owner)
        contracts=REPO/"services/control-plane/src/inv/contracts.py"
        original=contracts.stat().st_mode
        try:
            contracts.chmod(0)
            execute(terminal,path,"contracts",rid)
            execute(terminal,path,"delete-error",rid)
        finally:
            folder.chmod(0o700)
            contracts.chmod(original)
        folder.rename(path/"test-only-interrupted")
        folder.mkdir(mode=0o700)
        for file in (path/"test-only-interrupted").iterdir():
            if file.is_file() and file.name not in ("summary.json","operator.json"):
                shutil.copy2(file,folder/file.name)
        rid=new()
        refresh(a)
        issue()
        execute(terminal,path,"ctrl-c",rid)
        verify("cancelled")
        folder.rename(path/"test-only-ctrl-c")
        folder.mkdir(mode=0o700)
        for file in (path/"test-only-ctrl-c").iterdir():
            if file.is_file() and file.name not in ("summary.json","operator.json"):
                shutil.copy2(file,folder/file.name)
        m["screen"]["drafts"]["eventCount"]=30
        print("TEST ONLY stage thirty-events",flush=True)
        rid=new()
        issue()
        execute(terminal,path,"normal",rid)
        verify("cancelled")
        execute(terminal,path,"repeat",rid)
        verify("cancelled")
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
