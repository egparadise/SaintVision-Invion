"""Hosted two-host exercise. Invoke as three-renew stage on a fresh real disposable fleet."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack, contextmanager
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import secrets
import shutil
import socket
import stat
import subprocess
import fleet_child
import sys
import time

import psycopg
from types import SimpleNamespace
from five_fleet_bootstrap import ROOT,private_write
from five_fleet_regular_cycle import checked_json,publish_json,retain_control_certificate
from fixed_renewal_runner import prepare
from fixed_renewal_interruptions import Scenario
from node_transition_approval import TRUST
from node_fixed_backup import PURPOSE, signed_document


def docker(*argv, input=None, reject=False):
    p=fleet_child.run("issuer", ["docker",*map(str,argv)],expected=int(reject),input=input,capture_output=True,timeout=360)
    if reject:
        assert p.returncode==1 and p.stdout==b"", "expected explicit refusal"
    elif p.returncode:
        raise RuntimeError("disposable Docker command failed: "+str(argv[0]))
    return p.stdout


def committed(request):
    cycle=prepare(request)
    for node,root in cycle.workers.items():
        installed=checked_json(cycle.worker,"install","--worker-root",root,"--bundle",cycle.bundle/"nodes"/node,"--fleet-check",cycle.install_check(node))
        receipt=cycle.output/"installed"/(node+".json")
        publish_json(receipt,installed)
        cycle.cp("stage-leaf-rotation-batch","--bundle",cycle.bundle,"--node-receipt",receipt)
    receipts=cycle.output/"commits"
    retain_control_certificate(cycle.state,cycle.state.parent/"retired-control")
    cycle.cp("commit-leaf-rotation-batch","--bundle",cycle.bundle,"--output",receipts)
    return cycle,receipts


def keys(path):
    fleet_child.run("issuer", ["ssh-keygen","-q","-t","ed25519","-N","","-f",str(path)],check=True,
                   stdin=subprocess.DEVNULL,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)


def image(context,tag):
    context.mkdir(mode=0o700)
    shutil.copyfile(ROOT/"tests/first_release_fixture_coordinates.py", context/"sitecustomize.py")
    shutil.copytree(ROOT/"services/control-plane",context/"cp",ignore=shutil.ignore_patterns(
        "__pycache__",".venv","dist","build",".pytest_cache","*.egg-info"))
    (context/"Dockerfile").write_text(
        "FROM python:3.12-bookworm\nRUN apt-get update && apt-get install -y --no-install-recommends age "
        "openssh-server openssh-client && rm -rf /var/lib/apt/lists/* && mkdir -p /run/sshd\n"
        "COPY cp /tmp/cp\nRUN pip install --no-cache-dir /tmp/cp\n"
        "COPY sitecustomize.py /usr/local/lib/python3.12/site-packages/sitecustomize.py\n")
    docker("build","-q","-t",tag,context)


def setup_backup(vault, home, request, trust):
    source=home/"recovery"
    raw=(source/"backup.json").read_bytes()
    sig=(source/"backup.sig").read_bytes()
    doc=signed_document(raw,sig,PURPOSE,TRUST)
    pin=(TRUST/"first-release-inventories"/(doc["operation"]+".sha256")).read_bytes()
    assert hashlib.sha256(raw).hexdigest()==pin.decode().strip()
    assert sorted(doc["nodes"])==sorted(n["nodeId"] for n in request["nodes"].values())
    private_write(trust/"first-release-inventories"/(doc["operation"]+".sha256"),pin)
    private_write(vault/"approval.key",(home/"offline/approval.key").read_bytes())
    private_write(vault/"pass",(home/"offline/approval.password").read_bytes())
    private_write(vault/"identity",(source/"age-identity").read_bytes())
    private_write(vault/"inventory",raw)
    private_write(vault/"inventory.sig",sig)
    for name,pin in doc["backups"].items():
        data=(source/"backups"/name).read_bytes()
        assert hashlib.sha256(data).hexdigest()==pin
        private_write(vault/"backups"/name,data)
    return doc


@contextmanager
def issuance_hosts(request,cycle,receipts):
    assert os.environ.get("GITHUB_ACTIONS")=="true" and os.geteuid()==0
    assert not os.path.samefile("/proc/self/ns/mnt","/proc/1/ns/mnt")
    root=Path(request["workspace"]).resolve()
    assert root.is_relative_to("/var/lib") and request["stageIndex"] in (2,4,6)
    home=root/"operator"
    pkg=home/"normal"
    scripts=list(pkg.rglob("node_first_release_cli.py"))
    assert scripts and len({p.read_bytes() for p in scripts})==1,"missing or inconsistent packaged issuer"
    cli=scripts[0]
    gate=root/("issuer-two-hosts-"+secrets.token_hex(6))
    gate.mkdir(mode=0o700)
    cp=gate/"cp"
    vault=gate/"vault"
    trust=gate/"trust"
    for folder in (cp,vault,trust):
        folder.mkdir(mode=0o700)
    history=root/"single-backup-custodian-history"
    history.mkdir(mode=0o700,exist_ok=True)
    for name in ("operator.pub","operator.spki-sha256"):
        private_write(trust/name,(TRUST/name).read_bytes())
    cp_trust=cp/"public-trust"
    cp_trust.mkdir(mode=0o700)
    for name in ("operator.pub","operator.spki-sha256"):
        private_write(cp_trust/name,(TRUST/name).read_bytes())
    keys(cp/"host")
    keys(trust/"release-cp.identity")
    keys(cp/"negative-host")
    forced=f"/usr/local/bin/python {cli} serve --state {cycle.state} --batch {cycle.bundle} --commits {receipts}"
    # Commands contain only fixture-owned simple absolute paths.
    assert all(c.isalnum() or c in " /._-:" for c in forced)
    private_write(cp/"authorized",('restrict,command="'+forced+'" ').encode()+(trust/"release-cp.identity.pub").read_bytes())
    def known(path):
        return b"release-control "+b" ".join(path.read_bytes().split()[:2])+b"\n"
    pin=trust/"release-cp.known_hosts"
    private_write(pin,known(cp/"host.pub"))
    gateway=docker("network","inspect","bridge","--format","{{(index .IPAM.Config 0).Gateway}}").decode().strip()
    sock = socket.socket()  # bound but not listening, so nothing else is given this port before its server starts
    sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    sock.bind((gateway,0))
    port = sock.getsockname()[1]
    conf=f"""Port {port}
ListenAddress {gateway}
HostKey /fixture/host
AuthorizedKeysFile /fixture/authorized
PermitRootLogin prohibit-password
PasswordAuthentication no
KbdInteractiveAuthentication no
UsePAM no
DisableForwarding yes
PidFile /run/fixture-sshd.pid
SetEnv PYTHONPATH={pkg}/tools:{pkg}/deploy/lan
"""
    private_write(cp/"sshd_config",conf.encode())
    tag="sv-issuer-"+secrets.token_hex(8)
    def bind(p, dest=None, readonly=True):
        return ["--mount",f"type=bind,src={p},dst={dest or p}"+(",readonly" if readonly else "")]
    with ExitStack() as cleanup:
        image(gate/"build",tag)
        cleanup.callback(docker,"image","rm",tag)
        server=docker("run","-d","--network","host",*bind(cp,"/fixture"),*bind(cp_trust,TRUST),*bind(pkg),
                      *bind(cycle.state,readonly=False),*bind(cycle.bundle),*bind(receipts),
                      tag,"/usr/sbin/sshd","-D","-e","-f","/fixture/sshd_config").decode().strip()
        cleanup.callback(docker,"rm","-f",server)
        cust=docker("run","-d","--network","bridge",*bind(vault,"/vault",False),*bind(pkg),
                    *bind(trust,TRUST,False),*bind(history,TRUST/"first-release-history",False),"-e",f"PYTHONPATH={pkg}/tools:{pkg}/deploy/lan",
                    tag,"sleep","infinity").decode().strip()
        cleanup.callback(docker,"rm","-f",cust)
        doc=setup_backup(vault,home,request,trust)
        private_write(vault/"pause.py",(ROOT/"tests/first_release_pause.py").read_bytes())
        def invocation(slot):
            layout=Path(request["nodes"][slot]["config"])/"transition-layout"
            for name in ("layout.json","layout.sig"):
                copy=vault/slot/name
                if not copy.exists():
                    private_write(copy,(layout/name).read_bytes())
                assert copy.read_bytes()==(layout/name).read_bytes()
            batch_hash=hashlib.sha256((cycle.bundle/"batch.json").read_bytes()).hexdigest()
            cmd=["exec",cust,"python",cli,"issue","--cp-host",gateway,"--cp-port",port,"--cp-user","root",
                 "--operation",doc["operation"],"--node",request["nodes"][slot]["nodeId"],"--batch-digest",batch_hash,
                 "--layout",f"/vault/{slot}/layout.json","--layout-signature",f"/vault/{slot}/layout.sig",
                 "--inventory","/vault/inventory","--inventory-signature","/vault/inventory.sig",
                 "--backup-directory","/vault/backups","--age-identity","/vault/identity",
                 "--operator-key","/vault/approval.key","--operator-key-password-file","/vault/pass",
                 "--output-root","/vault/output","--confirm","finalize-fixed-v4"]
            return cmd
        yield SimpleNamespace(command=invocation,operation=doc["operation"],vault=vault,trust=trust,pin=pin,
                              wrong_pin=known(cp/"negative-host.pub"),right_pin=known(cp/"host.pub"),custodian=cust,
                              control=server)


def permit_flags(hosts,cycle,result):
    def local(name):
        path=Path(name)
        assert path.parent.parent==Path("/vault/output")
        return hosts.vault/path.relative_to("/vault")
    return ["--first-operation",hosts.operation,"--first-batch-manifest",cycle.bundle/"batch.json",
            "--first-release",local(result["permit"]),"--first-release-signature",local(result["signature"])]


def issue_for_node(hosts,cycle,slot, *, isolated_receipt=None):
    command=hosts.command(slot)
    if isolated_receipt is not None:
        command.extend(["--isolated-receipt", str(isolated_receipt)])
    try:
        result = docker(*command)
    except RuntimeError:
        for side, container in (("custodian", hosts.custodian), ("control", hosts.control)):
            captured = fleet_child.run("issuer", ["docker","exec",container,"cat","/tmp/issuer-coordinates.json"],
                                      capture_output=True, timeout=10)
            if captured.returncode == 0:
                for name, line in json.loads(captured.stdout):
                    if Path(name).name == name and (ROOT/"tools"/name).is_file() and type(line) is int:
                        print(f"IssuerCoordinate {side} {name} {line}", file=sys.stderr)
        raise
    return permit_flags(hosts,cycle,json.loads(result))


@contextmanager
def first_finalization_arguments(request,cycle,commit_dir):
    """Enter after commit-leaf-rotation-batch, exit after the last first finalize."""
    expected={"three-renew":{"node2","node3","node4"},"four-renew":{"node1"},"five-renew":{"node5"}}
    needed=expected[request["command"]]
    with issuance_hosts(request,cycle,commit_dir) as hosts:
        used=set()
        def get(identity):
            slot=next(s for s,dev in request["nodes"].items() if dev["nodeId"]==identity)
            if slot not in needed:
                return []
            args=issue_for_node(hosts,cycle,slot)
            used.add(slot)
            return args
        yield get
        assert used==needed,"a first finalization was not exercised"


@contextmanager
def paused(hosts,cmd,point):
    marker=hosts.vault/"pause"
    marker.unlink(missing_ok=True)
    assert cmd[:3]==["exec",hosts.custodian,"python"]
    child=subprocess.Popen(["docker","exec","-e","FIRST_RELEASE_FIXTURE=1",hosts.custodian,
                            "python","/vault/pause.py",point,*map(str,cmd[3:])],
                           stdout=subprocess.PIPE,stderr=subprocess.PIPE)
    pid=None
    try:
        deadline=time.monotonic()+45
        while not marker.exists() or not marker.read_bytes():
            assert child.poll() is None and time.monotonic()<deadline,"boundary was not reached"
            time.sleep(0.04)
        pid=int(marker.read_text())
        assert pid>1
        yield child,pid
    finally:
        if pid and child.poll() is None:
            subprocess.run(["docker","exec",hosts.custodian,"kill","-KILL",str(pid)],capture_output=True)
        child.wait(timeout=10)


def resume_rejected(hosts,child,pid):
    docker("exec",hosts.custodian,"kill","-CONT",str(pid))
    out,_=child.communicate(timeout=30)
    assert child.returncode==1 and out==b""


def signed_elsewhere(hosts,cmd):
    """Kill a waiting issue after its request was signed, then finish a new one. The Windows side is a unit test."""
    import base64
    import node_first_release_signing as signing
    from cryptography.hazmat.primitives.serialization import load_pem_private_key
    vault=hosts.vault
    split=list(map(str,cmd))
    at=split.index("--operator-key")
    split[at:at+4]=["--sign-exchange","/vault/exchange"]
    key=load_pem_private_key((vault/"approval.key").read_bytes(),(vault/"pass").read_bytes().strip())

    @contextmanager
    def waiting():
        child=subprocess.Popen(["docker","exec",hosts.custodian,"sh","-c",'echo $$ >/vault/waiting; exec "$@"',"sh",*split[2:]],
                               stdout=subprocess.PIPE,stderr=subprocess.PIPE)
        try:
            shown=json.loads(child.stderr.readline())
            folder=vault/Path(shown["request"]).relative_to("/vault").parent
            raw=(folder/"request.json").read_bytes()
            assert stat.S_IMODE(folder.stat().st_mode)==0o700
            grant,body,reply=signing.review(raw,shown["requestSHA256"])
            sealed=reply.encrypt(key.sign(grant["purpose"].encode()+b"\0"+body),signing.seal(raw))
            yield child,folder/"response.json",signing.release.canonical(dict(purpose=signing.RESPONSE,
                requestSHA256=shown["requestSHA256"],sealedSignature=base64.b64encode(sealed).decode()))
        finally:
            if child.poll() is None:
                docker("exec",hosts.custodian,"kill","-KILL",(vault/"waiting").read_text().strip())
            child.wait(timeout=10)
    with waiting() as (child,_,first):
        docker("exec",hosts.custodian,"kill","-KILL",(vault/"waiting").read_text().strip())
        assert child.wait(timeout=10)!=0 and child.stdout.read()==b""
    with waiting() as (child,answer,_):
        private_write(answer,first)  # The answer signed for the killed process.
        out,_=child.communicate(timeout=30)
        assert child.returncode==1 and out==b""
    with waiting() as (child,answer,own):
        private_write(answer,own)
        out,_=child.communicate(timeout=60)
        assert child.returncode==0
    return json.loads(out)


def run(request):
    cycle,receipts=committed(request)
    s=Scenario(request,"node2",cycle.bundle,cycle.output)
    with issuance_hosts(request,cycle,receipts) as hosts:
        cmd=hosts.command("node2")
        vault=hosts.vault
        hosts.pin.write_bytes(hosts.wrong_pin)
        docker(*cmd,reject=True)
        hosts.pin.write_bytes(hosts.right_pin)
        victim=vault/"backups/control-db.dump"
        saved=victim.read_bytes()
        victim.write_bytes(saved+b"changed")
        docker(*cmd,reject=True)
        victim.write_bytes(saved)
        docker("exec",hosts.custodian,"age-keygen","-o","/vault/wrong-age")
        negative=list(cmd)
        negative[negative.index("--age-identity")+1]="/vault/wrong-age"
        docker(*negative,reject=True)  # Actual original ciphertext and independently signed hash still match.
        for point,mutation in (("age","change"),("age","delete"),("signed","change"),("signed","ctime")):
            with paused(hosts,cmd,point) as (child,pid):
                if mutation=="change":
                    victim.write_bytes(saved+b"changed")
                elif mutation=="ctime":
                    before=victim.stat()
                    victim.write_bytes(bytes([saved[0]^1])+saved[1:])
                    os.utime(victim,ns=(before.st_atime_ns,before.st_mtime_ns))
                    after=victim.stat()
                    assert (after.st_dev,after.st_ino,after.st_size,after.st_mtime_ns)==(
                        before.st_dev,before.st_ino,before.st_size,before.st_mtime_ns)
                    assert after.st_ctime_ns!=before.st_ctime_ns
                else:
                    victim.unlink()
                resume_rejected(hosts,child,pid)
            victim.write_bytes(saved)
            victim.chmod(0o600)
        with paused(hosts,cmd,"age") as (child,pid):
            docker("exec",hosts.custodian,"kill","-KILL",str(pid))
            assert child.wait(timeout=10)!=0
        assert not (cycle.state/"leaf-rotation.lock").exists()
        with psycopg.connect(s.dsn) as conn:
            conn.execute("SELECT set_config('inv.tenant_id',%s,true)",(s.tenant,))
            assert conn.execute("SELECT version FROM inv.node_channels WHERE tenant_id=%s AND node_id=%s FOR UPDATE",
                                (s.tenant,s.identity)).fetchone()
            docker(*cmd,reject=True)
        for boundary in ("record","first-output"):
            with paused(hosts,cmd,boundary) as (child,pid):
                docker("exec",hosts.custodian,"kill","-KILL",str(pid))
                assert child.wait(timeout=10)!=0
        docker(*cmd)  # Deliberately discard the successful response.
        with ThreadPoolExecutor(max_workers=2) as pool:
            one,two=list(pool.map(lambda _:json.loads(docker(*cmd)),range(2)))
        assert one==two and len(list((vault/"output").iterdir()))==1
        def flags(out):
            return permit_flags(hosts,cycle,out)
        commit=receipts/(s.identity+".json")
        # Exercise a real five-minute lifetime without clock patching.
        expires=datetime.fromisoformat(json.loads(flags(one)[5].read_bytes())["expires"])
        time.sleep(max(0,(expires-datetime.now(timezone.utc)).total_seconds())+0.2)
        s.worker_call("finalize","--commit-receipt",commit,*flags(one),reject=True)
        fresh=json.loads(docker(*cmd))
        assert fresh!=one
        s.finalize(commit,flags(one),flags(fresh))
        s.worker_call("finalize","--commit-receipt",commit,*flags(one),reject=True)
        s.verify_preserved()
        again=signed_elsewhere(hosts,cmd)
        permit=json.loads((vault/Path(again["permit"]).relative_to("/vault")).read_bytes())
        assert permit["node"]==s.identity and datetime.fromisoformat(permit["expires"])>datetime.now(timezone.utc)
        with paused(hosts,cmd,"age") as (child,pid):
            # The synthetic channel is permanently revoked as the final test.
            from inv.node_channels import revoke_channel
            from inv.tooling import NodePrincipal
            with psycopg.connect(s.dsn) as conn:
                conn.execute("SET LOCAL lock_timeout='1s'")
                conn.execute("SELECT set_config('inv.tenant_id',%s,true)",(s.tenant,))
                old=s.channel_version()
                assert revoke_channel(conn,NodePrincipal(s.tenant,s.identity),
                                      expected_version=old)==old+1
            resume_rejected(hosts,child,pid)
        publish_json(Path(os.environ["NODE_FIVE_FLEET_OUTPUT"]),{"case":"issuer-two-hosts","result":"PASS"})


if __name__=="__main__":
    run(json.loads(Path(os.environ["NODE_FIVE_FLEET_INPUT"]).read_bytes()))
