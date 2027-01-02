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
                         RECEIPT=r.handover.receipts["S12"]/"receipt.json",NB193=self.base/"release_receipt.py")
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
        pins=Path("/etc/saintvision/login-keys")
        keys=sorted([k["kid"],k["n"],k["e"]] for k in jwks["keys"])
        r.put(pins/"ca.pem",(linux.state/"ca.pem").read_bytes())
        r.put(pins/"pin.json",canonical(dict(issuer=jwks["issuer"],caSHA256=sha(pins/"ca.pem"),
                    keysSHA256=digest(json.dumps(keys,separators=(",",":")).encode()))))
        for name in ("worker.json","renewal.pem"):
            r.put(self.home/name,linux.initial_worker[name])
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
        out=self.block(159,LOGIN=r.handover.role)
        assert "BINDINGS_READY" in out
        path,=self.r.tmp.glob("out.*/bindings.json")
        self.args.update(BINDINGS=path,BINDINGS_SHA=sha(path))

    def first_servers(self):
        """The three servers as S4 leaves them at S13: made by the product's own compose file, with the temporary certificate, stopped."""
        for name,raw in self.l.initial_worker.items():
            if not (self.home/name).exists():
                self.r.put(self.home/name,raw)
        out=self.base/"s4-out"
        out.mkdir(mode=0o700)
        self.r.put(out/"runtime.dsn",self.env["INV_RUNTIME_DSN"].encode())
        self.env.update(INV_CONFIG_VOLUME="s4-api",INV_WORKER_CONFIG_VOLUME="s4-worker")
        self.args["ENV_FILE"]=out/"server.env"
        self.r.put(out/"server.env","".join(f"{k}={shlex.quote(v)}\n" for k,v in self.env.items()).encode())
        run("docker","stop",*WRITERS)
        run("docker","rm",*WRITERS)
        run("docker","network","disconnect","founding","saintvision-postgres")
        run(sys.executable,"-B","tools/prepare_server_config.py","--directory",self.home,"--volume","s4-api","--worker-volume","s4-worker",
            "--image",self.args["IMAGE"],"--observer-dsn-file",out/"runtime.dsn")
        done=sp.run(["docker","compose","-p","second","-f","docker-compose.prod.yml","up","--no-start","--no-build","--no-deps","--pull","never",
                     "control-plane","worker","observer"],env={**os.environ,**self.env,"INV_RELEASE_SOURCE_SHA":self.rev},capture_output=True)
        if done.returncode:
            raise RuntimeError("S4 shape",re.findall(rb"[A-Za-z ]{8,60}",done.stderr)[-4:])
        assert not any(info(n)["State"]["Running"] for n in WRITERS)
        print("S4_SERVERS_SHAPED",flush=True)

    def admit(self):
        """NB-10b with the DSN file its guide names. The request text is made here; the command, the rights and the heartbeat are real."""
        from base64 import b64encode
        node=self.l.ids["node1"]
        with psycopg.connect(self.r.owner) as db:
            pin,=db.execute("SELECT certificate_sha256 FROM inv.node_channels WHERE tenant_id=%s AND node_id=%s",(self.r.tenant,node)).fetchone()
        raw=canonical(dict(tenant=self.r.tenant,epoch=self.r.epoch,node=node,certificate=pin))
        call=dict(REQUEST=b64encode(raw).decode(),REQUEST_SHA=digest(raw),NODE=node,TOOL=Path.cwd()/"tools/node_host_boot.py")
        self.block("10b",**call,DSN_FILE=self.base/"s4-out/runtime.dsn",bad="중단: 노드의 최근 신호를 확인하지 못했습니다")
        assert "BOOT_GRANT_SHA" in self.block("10b",**call,DSN_FILE="/etc/saintvision/founding-server/admin.dsn")
        print("NB10B_ADMIN_FILE_OK",flush=True)

    def mark(self,label):
        print("RESTART_TIME",label,round(time.monotonic()-self.t,3),flush=True)

    def block(self,number,*,bad=None,confirm=False,namespace=None,target=None,**kw):
        data={**self.args,**kw}
        raw="".join((BLOCKS/f"NB-{n}.bash").read_text() for n in ("T0","T1",number)).replace("<PC3 영구 LAN 폴더>/node_host_boot.py","<TOOL>")
        raw=re.sub(r"([A-Z0-9_]+)='(?:<[^'>]+>|/opt/saintvision/venv/bin/python|)'",
                   lambda m:m[1]+"="+shlex.quote(str(data[m[1]])) if m[1] in data else m[0],raw)
        path=self.base/f"step-{number}"
        self.r.put(path,raw.encode())
        env=dict(clean(),**{k:str(data[k]) for k in ("NORMAL","STATE","BUNDLE","PY","ROOT","THIS_NODE","REG") if k in data})
        cmd=["/bin/bash",str(path)]
        if namespace is not None:
            assert namespace.poll() is None
            cmd=["/usr/bin/nsenter","-t",str(namespace.pid),"-m","--",*cmd]
        child=pexpect.spawn(cmd[0],cmd[1:],env=env,encoding="utf8",timeout=195,echo=False)
        if number == "219a":
            return child
        out=""
        try:
            if confirm:
                if child.expect([r"번호 (\d{4}): ",pexpect.EOF])==0:
                    out=child.before
                    code=child.match[1]
                    child.sendline((target or self.rev)+" "+code)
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
        if bad is None:
            print("BLOCK_OK NB-"+str(number),data.get("STEP",data.get("SLOT","")) if number in (190,"190c",197,150,140) else "",flush=True)
        return out

    def configure(self,n):
        if n==0:
            self.first_servers()
        before={x:sha(self.home/x) for x in ("api.json","worker.json")}
        source=self.home
        out=self.block(300,STEP="again" if n==2 else "make",ENV_FILE=self.args["ENV_FILE"] if n==0 else "auto",SOURCE=source if n==0 else "auto")
        shown=lambda key:re.search(rf"(?m)^  {key}=(\S+)",out)[1]
        assert "CONFIG_COPY_READY" in out and shown("IMAGE")==self.args["IMAGE"] and shown("USE")==("first" if n==0 else "renewed")
        home=self.home=Path(shown("DIR"))
        self.folders={**getattr(self,"folders",{}),n:home}
        assert before=={x:sha(source/x) for x in before}=={x:sha(home/x) for x in before}
        self.args.update(API_VOLUME=shown("API_VOLUME"),WORKER_VOLUME=shown("WORKER_VOLUME"),DIR=home)
        out=self.block(154,USE=shown("USE"),STATE=shown("STATE"),DSN_FILE=shown("DSN_FILE"))
        assert "SERVER_CONFIG_READY" in out
        pointer=TRUST/"workspace-profiles"/self.r.tenant/self.r.epoch/"source.path"
        def told():
            out=self.block(304,DIR="auto",BINDINGS=self.args["BINDINGS"])
            got=dict(re.findall(r"(?m)^  ([A-Z_]+)=(\S+)",out))
            assert got["DIR"]==str(home) and (got["API_SHA"],got["WORKER_SHA"])==(sha(home/"api.json"),sha(home/"worker.json"))
            return {k:got[k] for k in ("API_SHA","WORKER_SHA","BINDINGS","BINDINGS_SHA","OLD")}
        values=told()
        source=dict(STEP="source",**values)
        assert values["OLD"]==("absent" if n in (0,2) else sha(pointer))
        if n==2:
            assert "DEPARTURE_PROVED active 4 closed 1" in out
            before=sha(pointer),sha(pointer.parent/"baseline.sha256")
            active=TRUST/"remaining-four"/pointer.relative_to(TRUST)
            assert not active.exists()
            initial=self.folders[1]
            self.block(197,STEP="source",DIR=initial,API_SHA=sha(initial/"api.json"),
                       WORKER_SHA=sha(initial/"worker.json"),OLD=sha(pointer),bad="STOP ValueError")
            assert not active.exists()
            result=self.block(197,**source)
            assert "FOUR_SOURCE_OK" in result
            assert before==(sha(pointer),sha(pointer.parent/"baseline.sha256"))
            assert "FOUR_SOURCE_OK" in self.block(197,STEP="source",**told())
            pointer=active
            print("NB197_FOUR_RECHECK_OK",flush=True)
        else:
            self.block(197,**source)
        assert pointer.read_text().strip()==str(home/"api.json")
        out=self.block(301)
        assert "SERVER_ENV_READY" in out
        self.args["ENV_FILE"]=Path(re.search(r"(?m)^  ENV_FILE=(\S+)",out)[1])
        if n==1:
            held=[(info(x)["Id"],info(x)["State"]["StartedAt"]) for x in ("saintvision-postgres","saintvision-minio")]
            assert all(info(x)["State"]["Running"] for x in WRITERS)
            assert "SERVERS_STOPPED" in self.block(302,GATE="closed",confirm=True,target="second")
            assert held==[(info(x)["Id"],info(x)["State"]["StartedAt"]) for x in ("saintvision-postgres","saintvision-minio")]
            print("NB302_REAL_SERVERS_STOPPED",flush=True)
        assert not any(info(x)["State"]["Running"] for x in WRITERS)
        self.mark("stopped")

    def sample(self,db):
        rows=db.execute("""SELECT n.node_id,n.status,n.heartbeat_at,c.version,
                 n.heartbeat_at BETWEEN n.probe_started_at AND n.probe_started_at+interval '10 seconds'
                 AND n.heartbeat_at>(SELECT max(recorded_at) FROM inv.node_channel_audit a
                    WHERE a.node_id=n.node_id AND a.tenant_id=n.tenant_id AND a.version=c.version AND action='provision'),
                 extract(epoch from clock_timestamp()-n.heartbeat_at)
                 FROM inv.nodes n JOIN inv.node_channels c USING(tenant_id,node_id)
                 WHERE n.tenant_id=%s AND c.enabled ORDER BY n.node_id""",(self.r.tenant,)).fetchall()
        assert [row[0] for row in rows]==sorted(set(self.l.ids.values()) - getattr(self, "excluded", set()))
        return rows

    def online(self,version):
        with psycopg.connect(self.r.owner,autocommit=True) as db:
            start=db.execute("SELECT clock_timestamp()").fetchone()[0]
            for _ in range(45):
                if all(s=="online" and ts>start and v==version and ok for _,s,ts,v,ok,_ in self.sample(db)):
                    self.mark(f"{len(self.sample(db))}-online")
                    return
                time.sleep(1)
        raise RuntimeError("fresh probes missing",version)

    def boot(self,n):
        self.configure(n)
        out=self.block(155,GATE="closed",confirm=True)
        assert "FOUNDED_SERVER_READY" in out
        if n == 2:
            assert "DEPARTURE_PROVED active 4 closed 1" in out
        for name in WRITERS:
            spec=info(name)
            assert spec["RestartCount"]==0 and spec["State"]["Running"]
            same(name,configured(self.args["API_VOLUME"],self.args["WORKER_VOLUME"])[name],spec)
            for path,mount in settings(name,spec).items():
                assert (self.l.state/"control-cert.pem").read_bytes() in [
                    p.read_bytes() for p in Path(mount["Source"]).glob("*.pem") if "cert" in p.name or p.name=="client.pem"],(name,path,"another server certificate")
        version = 2 if n == 2 else n+1
        self.online(version)
        if n==0:
            self.admit()
        assert "UPLOADS_OFF" in self.block(303)

        print("THREE_REAL_SERVERS_OK",version,flush=True)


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
