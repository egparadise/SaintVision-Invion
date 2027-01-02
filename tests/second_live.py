"""Hosted disposable second rotation, with the three Compose services."""
import hashlib
import json
import os
from pathlib import Path
import re
import shlex
import shutil
import subprocess as sp
import sys
import threading
import time

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
import pexpect
import psycopg
from psycopg.conninfo import make_conninfo, conninfo_to_dict

from inv.observation import HEARTBEAT_SILENCE_SECONDS
import founding_execution as fe
from node_offline_renewal import canonical
from node_transition_approval import TRUST, digest
from pg_founding_handover import BLOCKS, sha, clean
from receipt_trial import run, WRITERS, SCRIPT
from settings_mounts import configured, same, settings


def info(name):
    return json.loads(run("docker","inspect",name))[0]


class Servers:
    def __init__(self, linux):
        assert os.environ["RUNNER_ENVIRONMENT"]=="github-hosted" and os.getuid()==0
        self.l = linux
        r = self.r = linux.r
        self.base = r.tmp/"second-server"
        self.base.mkdir(mode=0o700)
        self.rev = run("git","rev-parse","HEAD")
        self.t = time.monotonic()
        self.args = dict(REPO=Path.cwd(),APPROVED_SHA=self.rev,PRIVATE=r.tmp,PYTHON_BIN=sys.executable,
                         TENANT=r.tenant,EPOCH=r.epoch,STATE=linux.state,APPROVAL=r.tmp/"final/founding.json",
                         IMAGE=info("founding-api:trial")["Id"],DSN_FILE=self.base/"exec.dsn",
                         RECEIPT=r.tmp/"S12/receipt.json",NB193=self.base/"release_receipt.py")
        self.args.update(RECEIPT_SHA=sha(self.args["RECEIPT"]), NB193_SHA=sha(SCRIPT))
        r.put(self.args["NB193"],SCRIPT.read_bytes())
        runtime=make_conninfo(r.runtime,host="saintvision-postgres",port=5432)
        r.put(self.args["DSN_FILE"],runtime.encode())
        self.env = dict(INV_POSTGRES_VOLUME="handover-db",INV_MINIO_VOLUME="handover-store",
                        INV_RELEASE_COMPOSE_PROJECT="second",INV_WEB_AUTH_CONFIG="/root/unused",
                        SAINTVISION_DEV_CERT_DIR="/root",INV_RUNTIME_DSN=runtime,INV_BUSINESS_DSN=runtime,
                        INV_RECOVERY_EPOCH=r.epoch,INV_MINIO_IMAGE=info("saintvision-minio")["Config"]["Image"])
        for name in ("saintvision-postgres","saintvision-minio"):
            self.env.update(line.split("=",1) for line in info(name)["Config"]["Env"]
                            if line.startswith(("MINIO_ROOT_USER=","MINIO_ROOT_PASSWORD=","POSTGRES_PASSWORD=")))
        self.home=self.base/"initial"
        self.home.mkdir(mode=0o700)
        api=next(m for m in info(WRITERS[0])["Mounts"] if m["Destination"]=="/run/saintvision")
        for name in ("api.json","product.pem","jwks.json"):
            r.put(self.home/name,(Path(api["Source"])/name).read_bytes())
        jwks=json.loads((self.home/"jwks.json").read_bytes())
        jwks["expiresAt"]=int(time.time())+5*86400
        r.put(self.home/"jwks.json",canonical(jwks))
        pins=Path("/etc/saintvision/login-keys")
        keys=sorted([k["kid"],k["n"],k["e"]] for k in jwks["keys"])
        r.put(pins/"ca.pem",(linux.state/"ca.pem").read_bytes())
        r.put(pins/"pin.json",canonical(dict(issuer=jwks["issuer"],caSHA256=sha(pins/"ca.pem"),
                    keysSHA256=digest(json.dumps(keys,separators=(",",":")).encode()))))
        worker="/run/saintvision-worker/"
        from cryptography.hazmat.primitives import serialization as ser
        r.put(self.home/"renewal.pem",Ed25519PrivateKey.generate().private_bytes(
            ser.Encoding.PEM,ser.PrivateFormat.PKCS8,ser.NoEncryption()))
        r.put(self.home/"worker.json",canonical(dict(tenantId=r.tenant,outputRoot="/var/lib/saintvision/objects",
            tls=dict(ca_file=worker+"w-ca.pem",certificate_file=worker+"w-cert.pem",key_file=worker+"w-key.pem"),
            renewal=dict(policyVersions=["policy-v1"],profileVersions=["training:renewable:2"],keyFiles=[worker+"renewal.pem"]))))
        images=self.base/"images"
        index=dict(sha=self.rev)
        for name,image,binary in (("node",linux.node_image,linux.executable),("workload",linux.job_image,b"probe")):
            label=f"reviewed-{name}-linux-amd64"
            row=dict(revision=self.rev,platform="linux/amd64",tag=f"localhost/sv-{name}-candidate:{self.rev}",
                     imageId=image,manifest="sha256:"+"3"*64,executable=digest(binary),archive="sha256:"+"4"*64,
                     **({} if name=="node" else dict(python="5"*64)))
            raw=canonical(row)
            r.put(images/label/"evidence.json",raw)
            index[label]=dict(row,evidenceSHA256=digest(raw))
        r.put(images/"images.json",canonical(index))
        profile=dict(fe.candidate(self.rev),images=[linux.job_image])
        self.args.update(IMAGES=images,IMAGES_SHA=sha(images/"images.json"),SELECTED=linux.job_image,
                         BASE=fe.fingerprint(dict(default=profile,destinations=[profile]*4)))
        self.block(197,STEP="install")
        with psycopg.connect(linux.dsn.read_text().strip()) as db:
            bindings=fe.bindings(db,json.loads((linux.state/"private-state.json").read_bytes()),digest(linux.executable),profile)[0]
        path=self.base/"bindings.json"
        r.put(path,canonical(dict(tenant=r.tenant,epoch=r.epoch,bindings=bindings)))
        self.args.update(BINDINGS=path,BINDINGS_SHA=sha(path))

    def mark(self,label):
        print("RESTART_TIME",label,round(time.monotonic()-self.t,3),flush=True)

    def block(self,number,*,bad=None,confirm=False,**kw):
        data={**self.args,**kw}
        raw="".join((BLOCKS/f"NB-{n}.bash").read_text() for n in ("T0","T1",number))
        raw=raw.replace("-d S4DB ","-d "+conninfo_to_dict(self.r.owner)["dbname"]+" ")
        raw=re.sub(r"([A-Z0-9_]+)='(?:<[^'>]+>|/opt/saintvision/venv/bin/python|)'",
                   lambda m:m[1]+"="+shlex.quote(str(data[m[1]])) if m[1] in data else m[0],raw)
        path=self.base/f"step-{number}"
        self.r.put(path,raw.encode())
        env=dict(clean(),**{k:str(data[k]) for k in ("NORMAL","STATE","BUNDLE") if k in data})
        child=pexpect.spawn("/bin/bash",[str(path)],env=env,encoding="utf8",timeout=195,echo=False)
        out=""
        try:
            if confirm:
                if child.expect([r"번호 (\d{4}): ",pexpect.EOF])==0:
                    out=child.before
                    code=child.match[1]
                    if kw["GATE"]=="drained":
                        self.locked()
                        self.watch()
                    child.sendline(self.rev+" "+code)
                    child.expect(pexpect.EOF)
            else:
                child.expect(pexpect.EOF)
            out+=child.before
        except pexpect.TIMEOUT:
            raise RuntimeError("timeout",number) from None
        finally:
            child.close(force=True)
        if (bad and (not child.exitstatus or bad not in out)) or (not bad and child.exitstatus!=0):
            raise RuntimeError("field",number,child.exitstatus,bad,re.findall(
                r"중단: [가-힣 ]+|[A-Za-z]+Error: [A-Za-z_ ]+|[A-Z_]{6,}|line [0-9]+",out)[-10:])
        self.mark(f"NB{number}-{bad is None}")
        return out

    def configure(self,n):
        home=shutil.copytree(self.home,self.base/f"new-{n}")
        self.home=home
        a,w=f"renew-api-{n}",f"renew-worker-{n}"
        self.env.update(INV_CONFIG_VOLUME=a,INV_WORKER_CONFIG_VOLUME=w)
        path=self.base/f"volumes-{n}.env"
        self.r.put(path,"".join(f"{k}={shlex.quote(v)}\n" for k,v in self.env.items()).encode())
        self.args.update(API_VOLUME=a,WORKER_VOLUME=w,ENV_FILE=path,DIR=home)
        out=self.block(154,USE="renewed")
        assert "SERVER_CONFIG_READY" in out
        pointer=TRUST/"workspace-profiles"/self.r.tenant/self.r.epoch/"source.path"
        self.block(197,STEP="source",API_SHA=sha(home/"api.json"),WORKER_SHA=sha(home/"worker.json"),
                   OLD=sha(pointer) if n==2 else "absent")
        assert pointer.read_text().strip()==str(home/"api.json")
        run("docker","stop",*WRITERS)
        self.mark("stopped")

    def unlocked(self):
        with psycopg.connect(self.r.owner) as db:
            db.execute("LOCK TABLE inv.project_nodes IN ROW EXCLUSIVE MODE NOWAIT")

    @staticmethod
    def holders(db):
        return db.execute("""SELECT l.pid,a.backend_start,a.xact_start FROM pg_locks l
               JOIN pg_stat_activity a USING(pid) WHERE l.database=(SELECT oid FROM pg_database WHERE datname=current_database())
               AND l.relation='inv.project_nodes'::regclass AND l.mode='ShareLock' AND l.granted
               AND a.application_name='psql' AND a.state='idle in transaction'""").fetchall()

    def locked(self):
        with psycopg.connect(self.r.owner) as db:
            self.holder,=self.holders(db)
            try:
                with db.transaction(force_rollback=True):
                    db.execute("SET LOCAL lock_timeout='500ms'")
                    db.execute("UPDATE inv.project_nodes SET enabled=true WHERE project_id=%s",(self.project,))
            except psycopg.errors.LockNotAvailable:
                self.mark("assignment-write-blocked")
            else:
                raise RuntimeError("assignment not blocked")

    def sample(self,db):
        rows=db.execute("""SELECT n.node_id,n.status,n.heartbeat_at,c.version,
                 n.heartbeat_at BETWEEN n.probe_started_at AND n.probe_started_at+interval '10 seconds'
                 AND n.heartbeat_at>(SELECT max(recorded_at) FROM inv.node_channel_audit a
                    WHERE a.node_id=n.node_id AND a.tenant_id=n.tenant_id AND a.version=c.version AND action='provision'),
                 extract(epoch from clock_timestamp()-n.heartbeat_at)
                 FROM inv.nodes n JOIN inv.node_channels c USING(tenant_id,node_id)
                 WHERE n.tenant_id=%s AND c.enabled ORDER BY n.node_id""",(self.r.tenant,)).fetchall()
        assert [row[0] for row in rows]==sorted(self.l.ids.values())
        return rows

    def watch(self):
        self.end=threading.Event()
        self.first_live=threading.Event()
        self.failure=[]
        self.age=0
        self.beats={node:[] for node in self.l.ids.values()}
        def observe():
            try:
                with psycopg.connect(self.r.owner,autocommit=True) as db:
                    start=db.execute("SELECT clock_timestamp()").fetchone()[0]
                    while not self.end.is_set():
                        held=self.holders(db)==[self.holder]
                        kill,leases,assigned,sending=db.execute("""SELECT kill_switch,
                         EXISTS(SELECT FROM inv.resource_leases WHERE released_at IS NULL),
                         EXISTS(SELECT FROM inv.project_nodes WHERE enabled),
                         EXISTS(SELECT FROM inv.execution_deliveries WHERE phase IN ('queued','uncertain'))
                         FROM inv.tenant_controls WHERE tenant_id=%s""",(self.r.tenant,)).fetchone()
                        assert kill and not (leases or assigned or sending)
                        rows=self.sample(db)
                        if all(s=="online" and ts>start and v==3 and ok for _,s,ts,v,ok,_ in rows):
                            if not self.first_live.is_set():
                                assert held and self.holders(db)==[self.holder]
                                self.first_live.set()
                                self.mark("five-probes-under-lock")
                            for node,_,stamp,_,_,age in rows:
                                prior=self.beats[node]
                                assert 0<=age<=HEARTBEAT_SILENCE_SECONDS
                                if not prior or stamp!=prior[-1]:
                                    if prior:
                                        assert 0<(stamp-prior[-1]).total_seconds()<=HEARTBEAT_SILENCE_SECONDS
                                    prior.append(stamp)
                            self.age=max(self.age,max(float(row[-1]) for row in rows))
                        elif self.first_live.is_set():
                            raise RuntimeError("lost authenticated heartbeat")
                        self.end.wait(.15)
            except Exception as e:
                self.failure.append(type(e).__name__)
        self.thread=threading.Thread(target=observe,daemon=True)
        self.thread.start()

    def online(self,version):
        with psycopg.connect(self.r.owner,autocommit=True) as db:
            start=db.execute("SELECT clock_timestamp()").fetchone()[0]
            for _ in range(45):
                if all(s=="online" and ts>start and v==version and ok for _,s,ts,v,ok,_ in self.sample(db)):
                    self.mark("five-online")
                    return
                time.sleep(1)
        raise RuntimeError("fresh probes missing",version)

    def boot(self,n):
        self.configure(n)
        if n==1:
            self.block(155,GATE="drained",bad="the first renewal keeps the closed gate")
            run("docker","rm",*WRITERS)
            run("docker","network","disconnect","founding","saintvision-postgres")
            Path("/var/lib/saintvision").chmod(0o711)
        else:
            self.negative()
        out=self.block(155,GATE="closed" if n==1 else "drained",confirm=True)
        assert "FOUNDED_SERVER_READY" in out
        if n==2:
            assert "ASSIGNMENT_LOCK_RELEASED" in out and self.first_live.is_set() and not self.failure
        self.unlocked()
        self.started={}
        for name in WRITERS:
            spec=info(name)
            self.started[name]=(spec["Id"],spec["State"]["StartedAt"])
            assert spec["RestartCount"]==0 and spec["State"]["Running"]
            same(name,configured(self.args["API_VOLUME"],self.args["WORKER_VOLUME"])[name],spec)
            for path,mount in settings(name,spec).items():
                assert (self.l.state/"control-cert.pem").read_bytes() in [
                    p.read_bytes() for p in Path(mount["Source"]).glob("*.pem") if "cert" in p.name or p.name=="client.pem"],(name,path,"another server certificate")
        self.online(n+1)

    def negative(self):
        from inv.ids import new_id
        trial=new_id("run")
        with psycopg.connect(self.r.owner) as db:
            db.execute("INSERT INTO inv.runs(tenant_id,project_id,run_id) VALUES(%s,%s,%s)",(self.r.tenant,self.project,trial))
        self.block(155,GATE="drained",bad="비어 있지 않거나")
        self.unlocked()
        run("docker","start",*WRITERS)
        assert all(info(k)["State"]["Running"] for k in WRITERS)
        self.online(3)
        # Only the running worker may settle this run through the emergency barrier.
        with psycopg.connect(self.r.owner,autocommit=True) as db:
            for _ in range(90):
                cancelled=db.execute("""SELECT state,version FROM inv.runs JOIN inv.outbox USING(tenant_id,run_id)
                    WHERE tenant_id=%s AND run_id=%s AND event_type='inv.containment.run_cancelled'
                    AND payload->>'reason'='kill_switch'""",(self.r.tenant,trial)).fetchall()
                if cancelled:
                    break
                time.sleep(.5)
            assert cancelled==[("cancelled",2)]
            assert db.execute("""SELECT count(*) FROM inv.evidence WHERE tenant_id=%s AND run_id=%s""",
                              (self.r.tenant,trial)).fetchone()[0]>=1
            assert not db.execute("SELECT FROM inv.run_attempts WHERE tenant_id=%s AND run_id=%s",
                                  (self.r.tenant,trial)).fetchall()
        self.mark("worker-emergency-cancelled-no-attempt")
        run("docker","stop",*WRITERS)
        journal=self.l.state/"leaf-rotation-batch.json"
        saved=journal.read_bytes()
        for label,reason in (("expired","the overlap has ended"),("missing","the first renewal keeps the closed gate")):
            j=json.loads(saved)
            batch=json.loads((Path(j["bundlePath"])/"batch.json").read_bytes())
            if label=="expired":
                batch["overlapExpiresAt"]="2000-01-01T00:00:00Z"
            else:
                batch["nodes"].pop()
            j["bundlePath"]=str(self.base/label)
            j["batchDigest"]=self.r.put(self.base/label/"batch.json",canonical(batch))
            try:
                self.r.put(journal,canonical(j))
                self.block(155,GATE="drained",bad=reason)
            finally:
                self.r.put(journal,saved)
            assert not any(info(k)["State"]["Running"] for k in WRITERS)
            self.unlocked()
            self.mark(label+"-refused")

    def drain(self,action):
        from inv.ids import new_id
        import provision_project_execution as product
        r=self.r
        if action=="out":
            self.project=new_id("prj")
            with psycopg.connect(r.owner,autocommit=True) as db:
                db.execute("INSERT INTO inv.projects(tenant_id,project_id) VALUES(%s,%s)",(r.tenant,self.project))
                for node in self.l.ids.values():
                    target=product.target(r.tenant,self.project,assign=node)
                    plan=product.inspect(db,target)
                    product.apply(db,target,reason="disposable rotation",confirm=plan["confirm"])
            home=Path("/etc/saintvision/sv-approval")
            home.mkdir(exist_ok=True,mode=0o700)
            r.put(home/"scope.json",canonical(dict(tenant=r.tenant,epoch=r.epoch,nodes=self.l.ids)))
            r.put(home/"slot",b"node3")
            self.t=time.monotonic()
            return  # NB-182 itself executes out, in the same terminal as the DBA prompt.
        p=pexpect.spawn("/usr/local/sbin/sv-drain",[action,"all"],encoding="utf8",echo=False,
                        env=dict(clean(),INV_PROVISION_DSN=r.owner,SV_DRAIN_WAIT="15"),timeout=70)
        try:
            if p.expect([r"번호 (\d{4})를 적으세요: ",pexpect.EOF])==0:
                p.sendline(p.match[1])
                p.expect(pexpect.EOF)
            output=p.before
        except pexpect.TIMEOUT:
            raise RuntimeError("drain timeout") from None
        finally:
            p.close(force=True)
        if p.exitstatus or ("DRAINED" if action=="out" else "RESTORED") not in output:
            raise RuntimeError("drain",action,re.findall(r"[A-Za-z]+Error|[가-힣 ]{8,}",output)[-4:])
        with psycopg.connect(r.owner) as db:
            assert db.execute("SELECT count(*) FROM inv.project_nodes WHERE project_id=%s AND enabled",
                              (self.project,)).fetchone()==((5 if action=="back" else 0),)
            assert db.execute("SELECT kill_switch FROM inv.tenant_controls WHERE tenant_id=%s",(r.tenant,)).fetchone()==(True,)
        self.mark(action)

    def finish(self,cycle,receipts):
        proofs=Path("/etc/saintvision/renewal-relay")/sha(cycle.bundle/"batch.json")/"finalize"
        assert receipts[1::2]==[proofs/f"node{n}"/"issue/accepted.json" for n in range(1,6)]
        out=self.block(144,PROOFS=proofs,NORMAL=cycle.pilot.parents[1],BUNDLE=cycle.bundle)
        assert [line for line in out.splitlines() if re.match(r"^[0-9a-f]{64}  /",line)]==[
            sha(record)+"  "+str(record) for record in receipts[1::2]]
        assert "RECOVERY ON HOLD" in out and "Recovery ledger closed" not in out
        assert json.loads((self.l.state/"leaf-rotation-batch.json").read_bytes())["phase"]=="finalized"
        self.online(3)
        self.end.set()
        self.thread.join(5)
        assert not self.thread.is_alive() and not self.failure
        for name in WRITERS:
            spec=info(name)
            assert (spec["Id"],spec["State"]["StartedAt"])==self.started[name]
            assert spec["State"]["Running"] and spec["RestartCount"]==0
            if name==WRITERS[2]:
                assert spec["State"]["Health"]["Status"]=="healthy"
        assert run("curl","--noproxy","*","-fsS","-o","/dev/null","-w","%{http_code}","--max-time","5","http://127.0.0.1:8080/readyz")=="200"
        self.unlocked()
        counts=[len(group) for group in self.beats.values()]
        assert min(counts)>1
        gap=max((b-a).total_seconds() for group in self.beats.values() for a,b in zip(group,group[1:]))
        print("HEARTBEAT_WINDOW",counts,self.age,gap,flush=True)
        self.drain("back")
        backup(self.l,cycle,2)


def note(linux,raw,ca,number):
    from cryptography.hazmat.primitives import serialization as ser
    sys.path.insert(0,"/opt/saintvision")
    import issuance_transfer as tr
    import owner_custody as cli
    import owner_recovery as custody
    import owner_vault as vault
    r=linux.r
    token=json.loads(raw)["request"]["operation"]
    slot=tr.EX/token
    slot.mkdir(mode=0o700,parents=True)
    r.put(slot/"request.json",raw)
    if number==1:
        pins=[]
        for role,keys in [("pc2",dict(root=linux.root[0],issuer=linux.issuer[0])),
                          ("pc5",dict(bootstrap=r.bootstrap,transfer=r.transfer,operator=r.operator,enable=r.enable_key))]:
            files={k:v.private_bytes(ser.Encoding.PEM,ser.PrivateFormat.PKCS8,ser.BestAvailableEncryption(os.urandom(32))) for k,v in keys.items()}
            password=os.urandom(32)
            box=vault.pack(role,r.tenant,files,password)
            pins.append(r.put(r.tmp/("vault-"+role),box))
            assert vault.unpack((r.tmp/("vault-"+role)).read_bytes(),role,r.tenant,password)==files
        (TRUST/"issuance/recovery"/r.tenant).mkdir(mode=0o700,parents=True)
        cli.pc3("origin",[r.tenant,r.epoch,*pins])
        r.put(TRUST/"issuance/renewal-ca.pem",ca)
    assert custody.note(tr,token,raw)==b"NOTED"


def backup(linux,cycle,number):
    import issuance_transfer as tr
    import owner_recovery as custody
    raw,proof,result=[(cycle.output/(n+".json")).read_bytes() for n in ("request","approval","response")]
    token=json.loads(raw)["request"]["operation"]
    assert custody.missing(tr,token,raw)==[token]
    assert not (tr.EX/token/"backup-ledger.json").exists()
    record=custody.live(tr,raw,proof,result,"node2")
    assert record==custody.live(tr,raw,proof,result,"node5")
    custody.archive(tr,token,raw,proof,result,record)
    out=run(sys.executable,"/opt/saintvision/owner_custody.py","close")
    assert f"Recovery ledger closed {number} " in out
    assert out==run(sys.executable,"/opt/saintvision/owner_custody.py","close")
    print("CUSTODY_CLOSED",number,flush=True)
