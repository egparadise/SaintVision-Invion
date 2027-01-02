"""Join the original field scope block to the installed second-renewal relay."""
import json
import os
from pathlib import Path
import re
import shlex
import time
import threading
import shutil
import subprocess as sp
import sys
from uuid import UUID

import pexpect
import psycopg
import pytest
from inv.db import Database
from inv.errors import DomainError
from inv.node_renewal import Renewal
from inv.tooling import NodePrincipal
from node_transition_approval import TRUST, digest
from node_offline_renewal import canonical
from pg_founding_handover import BLOCKS, sha, clean
from five_fleet_regular_cycle import retain_control_certificate
from four_live import LAB, wait_for, write

BASE = Path("/opt/saintvision")
SITE = Path("/etc/saintvision")
LOGIN = SITE/"stop-permit/worker.dsn"
PLANS = SITE/"renewal-relay"
SLOTS = tuple("node"+str(i) for i in range(1,6))


def field_scope(linux, cycle, batch, action):
    r = linux.r
    founding = r.tmp/"final/founding.json"
    values = dict(REPO=Path.cwd(), APPROVED_SHA=sp.check_output(["git","rev-parse","HEAD"],text=True).strip(),
                  PYTHON_BIN=sys.executable, PRIVATE=r.tmp, STAGE=action, BATCH=batch, BUNDLE=cycle.bundle,
                  PREVIOUS=r.tmp/"five-renew", FOUNDING=founding, FOUNDING_SHA=sha(founding),
                  STATE=cycle.state, DBA=psycopg.conninfo.conninfo_to_dict(r.owner)["user"], REASON="renew",
                  DRAIN="/usr/local/sbin/sv-drain" if action=="install" else "none",
                  SLOTS="all" if action=="install" else "none")
    body = "".join((BLOCKS/f"NB-{n}.bash").read_text() for n in ("T0","T1","182"))
    script = re.sub(r"([A-Z_]+)='(?:<[^'>]+>|/opt/saintvision/venv/bin/python)'",
                    lambda m:m[1]+"="+shlex.quote(str(values[m[1]])), body)
    path = r.tmp/("nb182-"+action)
    write(path,script.encode())
    proc = pexpect.spawn("/bin/bash",[str(path)],env=clean(),encoding="utf-8",timeout=180,echo=False)
    try:
        proc.expect_exact("DSN(화면에 나오지 않음): ")
        proc.sendline(r.owner)
        if action=="install":
            proc.expect(r"번호 (\d{4})를 적으세요: ")
            proc.sendline(proc.match[1])
            proc.expect_exact("DRAINED node1 node2 node3 node4 node5")
            linux.svc.mark("drained-all")
        proc.expect("확인 코드: ([0-9a-f]{8})")
        answer = proc.match[1]
        proc.expect_exact("확인 코드를 적으세요: ")
        proc.sendline(answer)
        proc.expect_exact("RENEWAL_SCOPES_READY "+action+" 5")
        pins = dict(re.findall(r"SCOPE (node[1-5]) ([0-9a-f]{64})", proc.before))
        proc.expect(pexpect.EOF)
    except (pexpect.EOF,pexpect.TIMEOUT):
        raise RuntimeError("NB182 failed",action,re.findall(r"중단: ([가-힣 ]+)", proc.before)) from None
    finally:
        proc.close(force=True)
    assert proc.exitstatus == 0 and set(pins) == set(SLOTS)
    r.handover.check()
    print("NB182_SCOPES_OK",action,len(pins),flush=True)
    return pins


def authority(h, batch, action, slot):
    base = PLANS/batch/action/slot/"issue"
    plan = json.loads((base/"plan.json").read_bytes())
    scope = json.loads((base/"scope.json").read_bytes())
    assert plan["dsn-file"] == str(LOGIN) and plan["node"] == h.linux.ids[slot]
    assert scope["batch"] == batch and scope["publication"] == action

    def attempt(dsn):
        return Renewal(Database(dsn, recovery_epoch=h.r.epoch), NodePrincipal(h.r.tenant,plan["node"]),
                       UUID(scope["attempt"]),batch,action)

    ready = attempt(LOGIN.read_text().strip())
    assert ready.status()["phase"] is None
    with pytest.raises(DomainError, match="AUTH-0020"):
        attempt(h.r.owner).hold()
    for path in (h.live,h.live.with_name("admin.dsn.before-founding")):
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            attempt(path.read_text().strip()).hold()
    assert ready.status()["phase"] is None
    print("ONLY_STOP_LOGIN_ACCEPTED",action,slot,flush=True)
    return ready


def prepare(linux, cycle, batch, servers):
    r = linux.r
    assert os.geteuid()==0 and os.getenv("RUNNER_ENVIRONMENT")=="github-hosted" and os.getenv("GITHUB_ACTIONS")=="true"
    from node_transition_approval import secure
    installed = shutil.copytree(cycle.pilot.parents[1], BASE/"normal")
    for path in [installed,*installed.rglob("*")]:
        assert path.lstat().st_uid==0 and not path.is_symlink()
        path.chmod(path.stat().st_mode & 0o755)
    for path in (installed/"tools/lan_pilot.py",installed/"deploy/lan/worker_leaf_rotation.py",
                 *[linux.workers[slot] for slot in SLOTS[:-1]],SITE,TRUST):
        for level,item in enumerate((path,*path.parents)):
            st = item.lstat()
            if st.st_uid or st.st_mode & 0o022 or item.is_symlink():
                raise RuntimeError("relay placement ownership",path.name,level,st.st_uid,oct(st.st_mode & 0o777))
        secure(path)
    print("RELAY_PACKAGE_ROOT_OK",flush=True)
    PLANS.mkdir(mode=0o700)
    secure(PLANS)
    hosts = {}
    for i,slot in enumerate(SLOTS[:-1]):
        directory = LAB/slot
        config = directory/"settings/sv-approval"
        write(config/"slot",slot.encode())
        for key in ("bootstrap.pub","bootstrap.spki-sha256"):
            write(config/"issuance"/key,(TRUST/"issuance"/key).read_bytes())
        write(config/"ca.pem",(cycle.state/"ca.pem").read_bytes())
        write(config/"scope.json",canonical(dict(tenant=r.tenant,epoch=r.epoch,nodes=linux.ids)))
        port = 24301+i
        with (directory/"sshd.log").open("wb") as log:
            proc = sp.Popen(["unshare","--mount","--propagation","private","bash","tests/handover_relay_setup.sh",
                             slot,str(port)],stdout=log,stderr=log)
        servers.append(proc)
        wait_for(directory/"sshd.pid",proc,30)
        write(directory/"known",slot.encode()+b" "+(directory/"host.pub").read_bytes())
        hosts[slot] = dict(host="127.0.0.1",user="sv-relay",alias=slot,port=port,
                           identity=str(LAB/"client"),knownHosts=str(directory/"known"))
    cfg = canonical(dict(nodes=linux.ids,hosts=hosts,generation=1,previous=None,**linux.manager_cfg))
    # On Linux the client, manager and step command have three distinct local roots.
    # Bind only the synthetic handoff directory, leaving each PC3 credential in place.
    client = Path.home()/"SaintVisionIssuance"
    client.mkdir(mode=0o700)
    request = json.loads((cycle.output/"request.json").read_bytes())["request"]
    for root in (TRUST, SITE, client):
        write(root/"relay.json",cfg)
    exchange = TRUST/"issuance/exchange"/request["operation"]
    for name in ("request.json","approval.json","response.json"):
        write(exchange/name,(cycle.output/name).read_bytes())
    (client/"issuance").mkdir(mode=0o700)
    (client/"issuance/exchange").mkdir(mode=0o700)
    sp.run(["mount","--bind",TRUST/"issuance/exchange",client/"issuance/exchange"],check=True)
    (SITE/"renewal-node5").mkdir(mode=0o700)
    for root in (TRUST,client):
        (root/"renewal-node5").mkdir(mode=0o700)
        sp.run(["mount","--bind",SITE/"renewal-node5",root/"renewal-node5"],check=True)
    return exchange


def round_command(*args):
    proc = pexpect.spawn(sys.executable,[str(BASE/"repo/fieldtrial/sv_round.py"),*args],
                         encoding="utf-8",echo=False,timeout=200,env=clean())
    try:
        if args[0]=="round":
            proc.expect_exact("PLACE 를 적으세요: ")
            proc.sendline("PLACE")
        proc.expect(pexpect.EOF)
        answer = proc.before
    except (pexpect.EOF,pexpect.TIMEOUT):
        raise RuntimeError("round stopped",args[0],re.findall(r"node[1-5] [a-z]+",proc.before)) from None
    finally:
        proc.close(force=True)
    if proc.exitstatus != 0:
        raise RuntimeError("round failed",args[0],re.findall(r"(?:node[1-5] [a-z]+|refused: [a-zA-Z :]+)",answer))
    return answer


def field_environment():
    tree = BASE/"repo"
    roots = (tree/"tools",tree/"deploy/lan",tree/"services/control-plane/src",tree)
    return dict(clean(),PYTHONPATH=os.pathsep.join(map(str,roots)))


def replay_checked(linux,renewal,slot,receipt,command):
    from second_live import info
    def snapshot():
        with psycopg.connect(linux.r.owner) as db:
            rows=db.execute("""SELECT kind,nonce,expires_at FROM inv.renewal_stop_events
                WHERE attempt_id=%s ORDER BY kind,nonce""",(renewal.key[0],)).fetchall()
        assert rows and renewal.status()["phase"]=="verified"
        node=info(linux.live[slot][0])
        assert node["State"]["Running"]
        return (rows,node["Id"],node["State"]["StartedAt"],node["RestartCount"],
                sha(receipt),receipt.stat().st_mtime_ns)
    before=snapshot()
    again=sp.run(command,stdin=sp.DEVNULL,capture_output=True,timeout=270,env=field_environment())
    assert again.returncode==0 and (slot+" already verified").encode() in again.stdout
    assert b"published" not in again.stdout and snapshot()==before


def failure_telemetry():
    # Disposable runner only. Emit no exception text, arguments, paths or identifiers.
    assert os.getuid()==0 and os.getenv("RUNNER_ENVIRONMENT")=="github-hosted"
    path=BASE/"repo/sitecustomize.py"
    with path.open("x") as out:
        out.write("""import os,sys
def trace(code,offset,exc):
    if not code.co_filename.endswith(("renewal_step.py","renewal_relay.py","renewal_endpoint.py","node_renewal.py","observation.py","node_transport.py","pc5_manager.py","pc5_renewal.py")):return
    name=os.path.basename(code.co_filename)
    if name in {
        "renewal_step.py","renewal_relay.py","renewal_endpoint.py","pc5_manager.py","pc5_renewal.py",
        "node_renewal.py","observation.py","renewal_roster.py","node_transport.py"}:
        line=next((n for a,b,n in code.co_lines() if a<=offset<b),None)
        with open("/root/four/trace-lines","a") as log:
            print(name,line,type(exc).__name__,file=log)
            if name=="renewal_step.py" and code.co_name=="linux":
                key=lambda e:tuple(getattr(e,k,None) for k in ("code","detail","status","retryable"))
                busy=("NODE-0050","Node observation capacity reached",503,True)
                held=("NODE-0050","Authenticated observation required. If offline, use node recovery instead of regular renewal.",409,False)
                label="verify" if key(exc)==busy else "begin" if key(exc)==held and key(exc.__cause__)==busy else "other"
                print("last",label,file=log)
            if type(exc).__name__=="DomainError":
                import re
                if (exc.code,exc.detail,exc.status,exc.retryable)==("NODE-0050","Node observation capacity reached",503,True):print("capacity",file=log)
                if exc.detail=="Out-of-order heartbeat rejected":print("order",file=log)
                if re.fullmatch(r"[A-Z]+-[0-9]{4}",exc.code):
                    print("domain",exc.code,exc.status,exc.retryable,file=log)
            if type(exc).__name__=="CalledProcessError":
                import re
                args=exc.cmd if isinstance(exc.cmd,list) else [exc.cmd]
                label=next((k for k in ("observe-floor","verify","begin","stage","check","roster","receipt","floor","get","put","worker","issue") if k in args),"other")
                print("failed",label,exc.returncode,file=log)
                stderr=exc.stderr or b""
                if isinstance(stderr,bytes):
                    stderr=stderr.decode("utf8","replace")
                for message in stderr.splitlines()[-8:]:
                    text=re.fullmatch(r"(?:STOP [A-Za-z]+[.] Check PC3 and worker records; retry the same step only[.]|refused [A-Za-z]+|[a-zA-Z.]+(?:Error|Exception): .*)",message)
                    if text:
                        print("exit",exc.returncode,message.split(":")[0],file=log)
                print("exit",exc.returncode,"bytes",len(stderr),file=log)
if os.getuid()==0:
    m=sys.monitoring
    m.use_tool_id(3,"hosted-test")
    for event in (m.events.PY_UNWIND,):
        m.register_callback(3,event,trace)
    def collide(code,offset):
        if code.co_name!="probe" or not code.co_filename.endswith("node_transport.py"):
            return m.DISABLE
        root="/root/four/"
        caller=sys._getframe(2).f_code.co_name
        if caller not in ("observe_and_hold","verify") or not os.path.isfile(root+caller):return
        import threading,time,secrets
        os.rename(root+caller,root+"pending-probe")
        limit=time.monotonic()+5
        while not os.path.isfile(root+"ready-probe"):
            if time.monotonic()>limit:raise RuntimeError("preimage timeout")
            time.sleep(.01)
        frame=sys._getframe(1).f_locals
        client,channel=frame["self"],frame["channel"]
        def sample():
            start=time.monotonic()
            try:
                client.resource_snapshot(channel,{"nonce":secrets.token_hex(32)})
                result="ok"
            except Exception:
                result="refused"
            with open(root+"trace-lines","a") as log:
                print("sample",result,round((time.monotonic()-start)*1000),file=log)
        threading.Thread(target=sample).start()
        time.sleep(.055)
    m.register_callback(3,m.events.PY_START,collide)
    m.set_events(3,m.events.PY_UNWIND|m.events.PY_START)
""")


def step_state(linux,renewal,slot,receipt):
    from second_live import info
    node=info(linux.live[slot][0])
    with psycopg.connect(linux.r.owner) as db:
        stamp=db.execute("SELECT heartbeat_at,status,clock_timestamp()-heartbeat_at<=interval '45 seconds' FROM inv.nodes WHERE tenant_id=%s AND node_id=%s",
                         (linux.r.tenant,linux.ids[slot])).fetchone()
        events=db.execute("""SELECT nonce,expires_at FROM inv.renewal_stop_events
                 WHERE attempt_id=%s AND kind='issued' ORDER BY nonce""",(renewal.key[0],)).fetchall()
    raw=sha(receipt) if receipt.is_file() else None
    print("RELAY_HEALTH",slot,node["State"]["StartedAt"],stamp[0].isoformat() if stamp[0] else None,
          stamp[1],"accepted",bool(raw),"issued",len(events),"phase",renewal.status()["phase"],flush=True)
    assert stamp[1]=="online" and stamp[2] and node["State"]["Running"]
    return node["Id"],node["State"]["StartedAt"],node["RestartCount"],events,raw,renewal.status()["phase"]


def inject(which,linux,renewal,slot,receipt,command):
    pending,ready=LAB/"pending-probe",LAB/"ready-probe"
    pending.unlink(missing_ok=True)
    ready.unlink(missing_ok=True)
    (LAB/which).touch(exist_ok=False)
    states=[]
    stop=threading.Event()
    def guard():
        while not stop.wait(.02):
            if pending.is_file():
                states.append(step_state(linux,renewal,slot,receipt))
                ready.touch(exist_ok=False)
                return
    t=threading.Thread(target=guard)
    t.start()
    try:
        result=sp.run(command,stdin=sp.DEVNULL,capture_output=True,timeout=270,env=field_environment())
    finally:
        stop.set()
        t.join()
    assert len(states)==1
    return result,states[0]


def allowed_reentry(lines,proc,which,unchanged,submit):
    role="verify" if which=="verify" else "begin"
    reason=(b"Node observation capacity reached" if role=="verify" else
            b"Authenticated observation required. If offline, use node recovery instead of regular renewal.")
    expected=[b"NODE-0050: "+reason,b"STOP CalledProcessError. Check PC3 and worker records; retry the same step only."]
    if (proc.returncode!=1 or proc.stderr.splitlines()!=expected
        or [x for x in lines if x.startswith("last ")]!=["last "+role]
        or "failed "+role+" 1" not in lines or not unchanged()):
        raise RuntimeError("re-entry not proved")
    return submit()


def journey(linux, cycle, doc):
    r = linux.r
    batch = sha(cycle.bundle/"batch.json")
    servers = []
    try:
        exchange = prepare(linux,cycle,batch,servers)
        assert "ROUND READY 5" in round_command("round",batch)
        assert sha(exchange/"batch.json")==batch
        r.mark("SECOND_ROUND_READY")
        svc=linux.svc
        failure_telemetry()
        linux.recovered_steps=[]
        svc.drain("out")
        receipts = []
        for action in ("install","finalize"):
            pins = field_scope(linux,cycle,batch,action)
            svc.mark("scopes-"+action)
            result = round_command("scope",action,batch)
            assert pins == dict(re.findall(r"SCOPE (node[1-5]) ([0-9a-f]{64})",result))
            for slot in SLOTS:
                renewal = authority(r.handover,batch,action,slot)
                command=[sys.executable,BASE/"repo/fieldtrial/renewal_step.py",action,batch,slot]
                receipt=PLANS/batch/action/slot/"issue/accepted.json"
                trail=LAB/"trace-lines"
                saved=None
                which={"node4":"observe_and_hold","node5":"verify"}.get(slot) if action=="finalize" else None
                if not which:
                    before=step_state(linux,renewal,slot,receipt)
                commits=PLANS/batch/"commits"
                def retained():
                    assert sha(cycle.bundle/"batch.json")==batch
                    return sorted((x.name,sha(x)) for x in commits.glob("*.json")),[(sha(x),x.stat().st_mtime_ns) for x in receipts[1::2]]
                prior=retained()
                for entry in (1,2):
                    def call_once():
                        trail.write_bytes(b"")
                        return sp.run(command,stdin=sp.DEVNULL,capture_output=True,timeout=270,env=field_environment())
                    if entry==1:trail.write_bytes(b"")
                    if which and entry==1:
                        proc,before=inject(which,linux,renewal,slot,receipt,command)
                    elif entry==2:
                        def unchanged():
                            return (sha(receipt.parent/"scope.json")==pins[slot] and retained()==prior
                                    and step_state(linux,renewal,slot,receipt)==saved
                                    and (which=="verify" or ((worker/"scope.json").is_file()
                                        and all(not os.path.lexists(worker/k) for k in ("delivering","completed")))))
                        proc=allowed_reentry(lines,proc,which,unchanged,call_once)
                    else:
                        proc=call_once()
                    if not proc.returncode:
                        assert (slot+" verified").encode() in proc.stdout and renewal.status()["phase"]=="verified"
                        if saved is not None:
                            if action=="finalize":
                                assert prior==retained() and len(prior[0])==5
                            after=step_state(linux,renewal,slot,receipt)
                            assert after[-1]=="verified" and len(after[3])==1 and after[4]
                            if saved[-1]=="restarting":
                                assert after[:-1]==saved[:-1]
                            else:
                                assert after[0]==saved[0] and after[1]!=saved[1] and after[2]==saved[2]
                        elif which:
                            raise RuntimeError("required busy refusal did not occur")
                        if saved is not None:
                            svc.mark("resumed-"+action+"-"+slot)
                        break
                    print("RELAY_STOP",action,slot,entry,proc.returncode,b"published" in proc.stdout,flush=True)
                    for line in proc.stderr.splitlines():
                        if re.fullmatch(rb"NODE-0050: (?:Node observation capacity reached|Out-of-order heartbeat rejected|Authenticated observation required[.] If offline, use node recovery instead of regular renewal[.])|STOP [A-Za-z]+[.] Check PC3 and worker records; retry the same step only[.]",line):
                            print("RELAY_STOP",line.decode("ascii"),flush=True)
                    for line in trail.read_text().splitlines()[-80:]:
                        if re.fullmatch(r"(?:last (?:begin|verify|other)|capacity|sample (?:ok|refused) [0-9]+|order|failed [a-z-]+ -?[0-9]+|[a-z_0-9]+[.]py [0-9]+ [a-zA-Z0-9_]+|domain [A-Z]+-[0-9]{4} [0-9]+ (?:True|False)|exit -?[0-9]+ (?:bytes [0-9]+|STOP [A-Za-z]+[.] Check PC3 and worker records; retry the same step only[.]|refused [A-Za-z]+|[a-zA-Z.]+(?:Error|Exception)))",line):
                            print("RELAY_FRAME",line,flush=True)
                    svc.mark("refused-"+action+"-"+slot)
                    saved=step_state(linux,renewal,slot,receipt)
                    lines=trail.read_text().splitlines()
                    if entry!=1 or "capacity" not in lines or "domain NODE-0050 503 True" not in lines:
                        raise RuntimeError("relay refused",action,slot)
                    assert saved==before and (not which or any(x.startswith("sample ok ") for x in lines))
                    if which!="verify":
                        assert saved[-1] is None and not saved[3] and not saved[4] and b"published" not in proc.stdout
                        if slot=="node5":raise RuntimeError("manager worker state not yet measured")
                        worker=(PLANS if slot=="node3" else LAB/slot/"settings/renewal-relay")/batch/action/slot/"worker"
                        assert (worker/"scope.json").is_file()
                        assert all(not os.path.lexists(worker/k) for k in ("delivering","completed"))
                    else:
                        assert saved[-1]=="restarting" and saved[4] and len(saved[3])==1 and b"published" in proc.stdout
                    assert sha(receipt.parent/"scope.json")==pins[slot]
                    linux.recovered_steps.append((action,slot))
                svc.mark(action+"-"+slot)
                receipt = PLANS/batch/action/slot/"issue/accepted.json"
                assert receipt.is_file()
                if slot in ("node1","node5"):
                    replay_checked(linux,renewal,slot,receipt,command)
                    svc.mark("replayed-"+action+"-"+slot)
                if action=="finalize":
                    receipts.extend(["--finalized-receipt",receipt])
                print("SECOND_RELAY_VERIFIED",action,slot,flush=True)
            svc.mark("verified-"+action)
            if action=="install":
                retain_control_certificate(linux.state,r.tmp/"retired-control")
                svc.block(141,NORMAL=cycle.pilot.parents[1],BUNDLE=cycle.bundle,COMMITS=PLANS/batch/"commits")
                svc.boot(2)
        final_pins=[sha(x) for x in receipts[1::2]]
        assert all(x in linux.recovered_steps for x in (("finalize","node4"),("finalize","node5")))
        svc.finish(cycle,receipts)
        assert final_pins==[sha(x) for x in receipts[1::2]]
        assert sha(cycle.bundle/"batch.json")==batch
        print("RELAY_HEALTH fixed overlap and five preserved receipts",flush=True)
        with psycopg.connect(r.handover.live.read_text().strip()) as db:
            rows = db.execute("SELECT channel_version,node_id FROM sv_transition.closed_node_steps WHERE operation=%s",
                              (doc["operation"],)).fetchall()
            assert sorted(rows)==sorted((v,n) for v in (1,2,3) for n in linux.ids.values())
        r.mark("S3_SECOND_RENEWAL_RETIRED_OK")
    finally:
        for proc in servers:
            proc.terminate()
            proc.wait(timeout=10)
