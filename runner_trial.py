"""Run only in a disposable CI guest. Everything except public packet handling is a fixture."""
import base64, json, os, subprocess, sys, tempfile
from contextlib import contextmanager
from pathlib import Path
from uuid import uuid4
from datetime import timedelta
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
import node_first_release_signing as signing
from wait_contract import Wait, release, digest, utc, ser, secure
from runner_bridge import run_pc4, run_node
import pc5_gate_trial as pc5

os.umask(0o077)
root=Path("/etc/saintvision")
assert os.environ.get("GITHUB_ACTIONS")=="true" and os.getuid()==0
def put(path,data):
    path.parent.mkdir(parents=True,exist_ok=True)
    with path.open("xb") as stream:
        stream.write(data)

if len(sys.argv)>1:
    args=sys.argv[1:]
    assert args[3]=="issue"
    out=Path(args[args.index("--output-root")+1])
    exchange=Path(args[args.index("--sign-exchange")+1])
    def directory(path):
        path.mkdir(exist_ok=True)
        return secure(path)
    g=json.loads(os.environ["TEST_GRANT"])
    signer=signing.RemoteSigner(exchange,directory=directory,publish=put,check=secure)
    raw=release.canonical(g)
    sig=signer.sign(release.PURPOSE.encode()+b"\0"+raw)
    dest=out/g["nonce"]
    put(dest/"permit.json",raw)
    put(dest/"permit.sig",sig)
    print(json.dumps(dict(permit=str(dest/"permit.json"),signature=str(dest/"permit.sig"))))
    sys.exit(0)

root.mkdir()
slot="node2"
scope=dict(node="nod_"+"1"*26,tenant=str(uuid4()),epoch=str(uuid4()),batch=digest(b"unused"),
           generation=1,operation=str(uuid4()))
key=Ed25519PrivateKey.generate()
pem=key.public_key().public_bytes(ser.Encoding.PEM,ser.PublicFormat.SubjectPublicKeyInfo)
pin=digest(key.public_key().public_bytes(ser.Encoding.DER,ser.PublicFormat.SubjectPublicKeyInfo))
trust=root/"node-transition-approval"
put(trust/"operator.pub",pem)
put(trust/"operator.spki-sha256",pin.encode())
put(root/"sv-approval/slot",slot.encode())
exchange=root/"first-release-exchange"
exchange.mkdir()
top=root/"s14-files"/scope["batch"]
home=top/"finalize"
commit=b'{"synthetic":true}'
put(home/"commit-receipt.json",commit)
put(root/"renewal-bundle"/scope["batch"]/"batch.json",b"unused")
state=root/"trial-state"
state.mkdir()
armed=utc()
gate=Wait(root,slot,scope,pin,digest(commit),boot=False)
now=utc()
grant=dict(scope,purpose=release.PURPOSE,verifiedAt=now.isoformat(),expires=(now+timedelta(
    seconds=300)).isoformat(),nonce=str(uuid4()),inventory="1"*64,
    checkpoint="2"*64,controlCommit=digest(commit),restoreEvidence=None)
card=dict(LAYOUT="/trial/layout",BACKUPS="/trial/backup",IDENTITY="/trial/identity",ISOLATED="none",
          CP_HOST="example.invalid",CP_PORT="22",CP_USER="test",PY=sys.executable)
shim="""set -eu
start() { set -euo pipefail; exec </dev/null; trap 'echo "종료 코드 $?"' EXIT; }
files(){ :; }
filled(){ :; }
run(){ "$TEST_PY" -B runner_trial.py "$@"; }
source packet_trial.sh
"""
@contextmanager
def launch(packet):
    with subprocess.Popen(["bash","-c",shim,"test",packet],stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,stdin=subprocess.DEVNULL,bufsize=0,start_new_session=True,
            env=dict(os.environ,TEST_PY=sys.executable,TEST_GRANT=json.dumps(grant))) as child:
        try:
            yield child
        finally:
            if child.poll() is None:
                import signal
                os.killpg(child.pid,signal.SIGKILL)

def notice(screen):
    # Test oracle only. A person compares these two displays in the proposed procedure.
    assert len(screen.splitlines())==8
    full="".join(row[3:] for row in screen.splitlines())
    assert screen==pc5.numbered(full)
    return full

checked=[]
def display(node,screen,end):
    full=notice(screen)
    assert node==scope["node"] and end==grant["expires"]
    folder=exchange/grant["nonce"]
    raw=(folder/"request.json").read_bytes()
    prepared=dict(slot=slot,scope=scope,commit=digest(commit),publisher_nonce=grant["nonce"],spent=[])
    c=pc5.inspect_request(raw,full,slot,prepared,armed)
    assert screen==pc5.numbered(c.full)
    pc5.human_check(c,slot,full[:8]+full[-8:])
    checked.append(c)
    terms,body,reply=signing.review(raw,full)
    sealed=reply.encrypt(key.sign(release.PURPOSE.encode()+b"\0"+body),signing.seal(raw))
    put(folder/"response.json",release.canonical(dict(purpose=signing.RESPONSE,
        requestSHA256=full,sealedSignature=base64.b64encode(sealed).decode())))
dest=run_pc4(root,scope,card,pem,pin,(),launch,display)
assert len(checked)==1
a,b=[(dest/name).read_bytes() for name in ("permit.json","permit.sig")]
assert pc5.check_publication(checked[0],a,b,pem,pin)==dest.name
put(home/"permit.json",a)
put(home/"permit.sig",b)
print("RUNNER PC4 issue shim + RemoteSigner + PC5 match OK")

def finish(gate,action):
    entered=[]
    def ask(prompt):
        entered.append(prompt)
        return "GO "+slot
    def execute(actual,packet):
        assert actual==action
        shell="""set -eu
start() { set -euo pipefail; exec </dev/null; trap 'echo "종료 코드 $?"' EXIT; }
files(){ :; }
save(){ [ "$4" = finalize ] && echo trial-finalize; }
run(){ [ "$3" = enable ] && echo trial-enable; }
systemctl(){ :; }
PY=/trial/python NORMAL=/trial LAN=/trial ROOT=/trial PRIVATE=/root THIS_NODE=node2
source packet_trial.sh
"""
        result=subprocess.run(["bash","-c",shell,"test",packet],stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,check=True,timeout=10)
        assert result.stdout.endswith("종료 코드 0\n".encode())
        assert result.stdout.removesuffix("종료 코드 0\n".encode())==(b"trial-finalize\n" if action=="142c" else b"trial-enable\nBOOT_REGISTERED\n")
        return result.returncode
    assert run_node(gate,state,ask,execute)==action and len(entered)==1
    try:
        run_node(gate,state,ask,execute)
    except ValueError as exc:
        assert str(exc)=="already started" and len(entered)==1
    else:
        raise AssertionError("duplicate")
    print("RUNNER",action,"one GO and no replay OK")
finish(gate,"142c")
target=dict(node=scope["node"],tenant=scope["tenant"],epoch=scope["epoch"],container="1"*64)
request=dict(target,layout="2"*64,host="3"*64,certificate="4"*64,policy="5"*64,previous=None)
raw=release.canonical(request)+b"\n"
folder=root/"boot-relay"/slot
put(folder/("request-"+digest(raw)+".json"),raw)
armed=utc()
gate=Wait(root,slot,target,pin,digest(raw),boot=True)
now=utc()
grant=dict(purpose="saintvision/node-host-boot/v1",target=request,observed=now.isoformat(),
           expires=(now+timedelta(seconds=300)).isoformat())
body=release.canonical(grant)+b"\n"
from runner_bridge import boot_screen
from runner_bridge import terminal_result
ok="종료 코드 0\n".encode()
bad="종료 코드 1\n".encode()
assert terminal_result(b"{}\n"+ok,0)==b"{}\n" and terminal_result(bad,1)==b""
for output,code in ((ok,0),(bad,0),(b"{}\n",0),(b"{}\n"+ok+ok,0),(b"{}\n"+bad,1),(ok,1)):
    try: terminal_result(output,code)
    except ValueError: pass
    else: raise AssertionError("unexpected terminal result")
print("RUNNER T0 exit trailer OK")
line="BOOT_KEPT grant "+slot+" "+digest(body)+"\nBOOT_GRANT_SHA "+digest(body)+"\n종료 코드 0\n"
screen=boot_screen(0,line,slot,body)
full=notice(screen)
for status,lines in ((1,line),(0,"종료 코드 0\n"+line),(0,"종료 코드 1\n"+line),(0,line.replace("grant node2","grant node3")),(0,line+line),(0,line[:-3]+"xx"),(0,"")):
    try: boot_screen(status,lines,slot,body)
    except ValueError: pass
    else: raise AssertionError("bad boot display")
print("RUNNER 8 rows PC3 PC4 PC5 OK")
check=pc5.inspect_request(body,full,slot,dict(slot=slot,scope=target,original=raw),armed,boot_start=armed)
assert screen==pc5.numbered(check.full)
pc5.human_check(check,slot,full[:8]+full[-8:])
put(folder/("grant-"+full+".json"),body)
put(folder/("grant-"+full+".sig"),key.sign(grant["purpose"].encode()+b"\0"+body))
finish(gate,"10c")

# Same PC4, same batch and operation, different target. The first original remains.
previous=dest
slot="node3"
scope=dict(scope,node="nod_"+"2"*26)
commit=b'{"synthetic":3}'
armed=utc()
grant=dict(scope,purpose=release.PURPOSE,nonce=str(uuid4()),verifiedAt=armed.isoformat(),
           expires=(armed+timedelta(seconds=300)).isoformat(),controlCommit=digest(commit),
           inventory="1"*64,checkpoint="2"*64,restoreEvidence=None)
dest=run_pc4(root,scope,card,pem,pin,(),launch,display)
assert len(checked)==2 and dest!=previous
a,b=[(dest/name).read_bytes() for name in ("permit.json","permit.sig")]
assert pc5.check_publication(checked[1],a,b,pem,pin)==dest.name
assert (top/(".retained-"+previous.name)/"permits"/previous.name/"permit.json").read_bytes()==(previous/"permit.json").read_bytes()
print("RUNNER same batch two nodes OK")
