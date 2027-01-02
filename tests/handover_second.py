"""Join the original field scope block to the installed second-renewal relay."""
import json
import os
from pathlib import Path
import re
import shlex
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
                log=LAB/"retry-count"
                log.write_bytes(b"")
                proc=sp.run(command,stdin=sp.DEVNULL,capture_output=True,timeout=270,env=field_environment())
                if proc.returncode:
                    print("RELAY_STOP",action,slot,proc.returncode,flush=True)
                    for line in proc.stderr.splitlines():
                        if re.fullmatch(rb"NODE-0050: (?:Node observation capacity reached|Out-of-order heartbeat rejected|Authenticated observation required[.] If offline, use node recovery instead of regular renewal[.])|STOP [A-Za-z]+[.] Check PC3 and worker records; retry the same step only[.]",line):
                            print("RELAY_STOP",line.decode("ascii"),flush=True)
                entries=log.read_text().splitlines()
                for role in ("begin","verify"):
                    lines=[x for x in entries if x.startswith(role+" retry ")]
                    assert len(lines)<=2
                    for i,line in enumerate(lines,1):
                        assert line in (f"{role} retry {i} NODE-0050: Out-of-order heartbeat rejected",
                                        f"{role} retry {i} NODE-0050: Node observation capacity reached")
                        print("RELAY_FRAME",action,slot,line,flush=True)
                    print("RELAY_FRAME",action,slot,role,"retries",len(lines),flush=True)
                phase=renewal.status()["phase"]
                if proc.returncode:
                    reason=re.findall(rb"STOP ([A-Za-z]+)\.",proc.stderr)
                    print("RELAY_STOP",action,slot,phase,reason,b"published" in proc.stdout,flush=True)
                    raise RuntimeError("relay refused",action,slot,phase)
                assert sorted(x for x in entries if " retry " not in x)==["begin closed","verify closed"]
                assert (slot+" verified").encode() in proc.stdout and phase=="verified"
                svc.mark(action+"-"+slot)
                receipt = PLANS/batch/action/slot/"issue/accepted.json"
                assert receipt.is_file()
                if action=="finalize":
                    receipts.extend(["--finalized-receipt",receipt])
                print("SECOND_RELAY_VERIFIED",action,slot,flush=True)
            svc.mark("verified-"+action)
            if action=="install":
                retain_control_certificate(linux.state,r.tmp/"retired-control")
                svc.block(141,NORMAL=cycle.pilot.parents[1],BUNDLE=cycle.bundle,COMMITS=PLANS/batch/"commits")
                svc.boot(2)
        final_pins=[sha(x) for x in receipts[1::2]]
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
