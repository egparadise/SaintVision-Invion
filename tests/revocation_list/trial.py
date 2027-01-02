"""NB-246 and then NB-247, exactly as pasted, against the product's own registry check. Synthetic certificates and records."""
import hashlib,json,os,shutil,subprocess as sp,sys
from datetime import datetime,timedelta,timezone
from pathlib import Path
import pexpect
from cryptography import x509
from cryptography.hazmat.primitives import hashes,serialization
from cryptography.hazmat.primitives.asymmetric import ed25519
import lan_pilot as pilot
import node_renewal_survivors as survivors

assert os.environ["RUNNER_ENVIRONMENT"]=="github-hosted" and os.geteuid()==0
HERE=Path(__file__).resolve().parent
HELP,FIRST,ADD=((HERE/n).read_text("utf8") for n in ("helpers.sh","nb246.sh","nb247.sh"))
REG=Path("/etc/saintvision/revocations.json")
W=Path("/root/revocation-trial")
NODES=["nod_"+c*26 for c in "ABCDE"]
NAMES=("previous-node-cert.pem","node-cert.pem")
PLANS={}
digest=lambda raw:hashlib.sha256(raw).hexdigest()

def leaf(key):
    now=datetime.now(timezone.utc); name=x509.Name([x509.NameAttribute(x509.NameOID.COMMON_NAME,"synthetic")])
    c=x509.CertificateBuilder().subject_name(name).issuer_name(name).public_key(key.public_key()).serial_number(x509.random_serial_number()).not_valid_before(now).not_valid_after(now+timedelta(days=1)).sign(key,None)
    return c.public_bytes(serialization.Encoding.PEM),c.fingerprint(hashes.SHA256()).hex()

def plain(x):return json.dumps(x,sort_keys=True,separators=(",",":")).encode()
def batch(folder):
    """A batch of exactly the product's shape: its own reader has to take it, so no field stands where the product has none."""
    from worker_leaf_rotation import FILE_NAMES,MANIFEST_KEYS
    rows=[]; control,after=leaf(ed25519.Ed25519PrivateKey.generate()); before="c"*64; now=datetime.now(timezone.utc)
    common=dict(tenantId="11111111-1111-4111-8111-111111111111",recoveryEpoch="22222222-2222-4222-8222-222222222222",createdAt=now.isoformat(),overlapExpiresAt=(now+timedelta(hours=4)).isoformat(),
                certificateNotAfter=(now+timedelta(days=1)).isoformat(),currentControlCertificateSHA256=before,nextControlCertificateSHA256=after,caBundleSHA256=digest(control))
    for n in NODES:
        key=ed25519.Ed25519PrivateKey.generate(); (folder/"nodes"/n).mkdir(parents=True)
        pins=[]
        for name in NAMES:
            pem,pin=leaf(key); (folder/"nodes"/n/name).write_bytes(pem); pins.append(pin)
        home=folder/"nodes"/n
        for name,raw in (("ca.pem",control),("control-cert.pem",control),("peer-policy-overlap.json",b"{}"),("peer-policy-final.json",b"{}")):(home/name).write_bytes(raw)
        plan=dict(common,schemaVersion=pilot.ROTATION_SCHEMA,rotationId="a"*32,nodeId=n,nodeIP="192.0.2.1",currentChannelVersion=1,targetChannelVersion=2,currentNodeCertificateSHA256=pins[0],nextNodeCertificateSHA256=pins[1],
                  files={f:digest((home/f).read_bytes()) for f in FILE_NAMES})
        assert set(plan)==MANIFEST_KEYS; (home/"rotation.json").write_bytes(plain(plan)); PLANS[folder.name,n]=plan
        rows.append(dict(nodeId=n,bundlePath="nodes/"+n,proposalDigest=digest(plain(plan)),currentChannelVersion=1,targetChannelVersion=2,nextNodeCertificateSHA256=pins[1]))
    raw=plain(dict(common,schemaVersion=pilot.BATCH_ROTATION_SCHEMA,batchId="a"*32,nodes=rows)); (folder/"batch.json").write_bytes(raw)
    assert pilot._batch_material(folder)[0]==raw and "currentNodeCertificateSHA256" not in rows[0]
    return raw,rows

def paste(block,node=None,bundle=None,window=False,broken=None):
    if node:
        assert block.count("<NB-42에서 회수한 노드 ID>")==1; block=block.replace("<NB-42에서 회수한 노드 ID>",node)
    env=dict(os.environ,STATE=str(W/"state"),BUNDLE=str(bundle or W/"bundle"),REG=str(REG),PYTHON_BIN=str(broken or sys.executable)); env.pop("PYTHONPATH",None)
    if window:
        p=pexpect.spawn("bash",["--norc","--noprofile","-i"],env=env,encoding="utf8",timeout=60,dimensions=(50,300)); p.setecho(False)
        p.send(HELP+"\n"+block+"\n"); p.expect("종료 코드 (\\d+)"); return int(p.match[1]),p.before
    r=sp.run(["bash","-c",HELP+"\n"+block],env=env,capture_output=True,text=True,timeout=60); return r.returncode,r.stdout+r.stderr

def record(marked):
    when=datetime.now(timezone.utc).isoformat()
    (W/"state/private-state.json").write_text(json.dumps(dict(nodes=[dict(nodeId=n,**(dict(credentialRevoked=True,credentialRevocationReason="cessation-of-operation",credentialRevokedAt=when) if n in marked else {})) for n in NODES])))

def accepted(row):
    files={n:(W/"bundle/nodes"/row["nodeId"]/n).read_bytes() for n in NAMES}
    try:survivors.revoked_identity(PLANS["bundle",row["nodeId"]],files,pilot._load_revocations(REG))
    except ValueError as e:assert "both bound leaves must be revoked" in str(e),e; return False
    return True

def refused(why,*a,**k):
    before=REG.read_bytes(); rc,text=paste(ADD,*a,**k)
    assert rc==3 and why in text and REG.read_bytes()==before,(why,rc,text)
    assert not [p for p in REG.parent.iterdir() if p.name.startswith(".revocations")]

REG.parent.mkdir(mode=0o755,exist_ok=True); os.chmod(REG.parent,0o755)
(W/"state").mkdir(parents=True,mode=0o700); (W/"bundle").mkdir(); (W/"other").mkdir()
raw,rows=batch(W/"bundle"); batch(W/"other"); first,second,third=rows[4],rows[1],rows[2]
(W/"state/leaf-rotation-batch.json").write_text(json.dumps(dict(batchDigest=digest(raw))))
record([])
rc,text=paste(FIRST); assert rc==0 and "REVOCATIONS_READY 0" in text,text
os.link(REG,REG.parent/"second-name"); rc,text=paste(FIRST); assert rc==2 and "다른 이름이 없는" in text and REG.read_bytes()==b"[]\n",text
(REG.parent/"second-name").unlink(); rc,text=paste(FIRST); assert rc==0 and "REVOCATIONS_READY 0" in text,text
print("RESULT empty-list-once-and-single-name",flush=True)
refused("아직 회수하지 않은 노드",first["nodeId"])
record([first["nodeId"]])
assert not accepted(first)
print("RESULT product-stops-without-lines",flush=True)
refused("이번 갱신의 묶음이 아닙니다",first["nodeId"],bundle=W/"other")
rc,text=paste(ADD,first["nodeId"],window=True); assert rc==0 and "REVOCATIONS_ADDED "+first["nodeId"]+" 2 "+digest(REG.read_bytes()) in text,text
assert accepted(first) and not accepted(second) and REG.stat().st_mode&0o7777==0o600
print("RESULT two-lines-accepted",flush=True)
kept=REG.read_bytes(); rc,text=paste(ADD,first["nodeId"]); assert rc==0 and REG.read_bytes()==kept,text
rc,text=paste(FIRST); assert rc==3 and REG.read_bytes()==kept,text
record([first["nodeId"],second["nodeId"]]); old=json.loads(kept)
# The first record got a new time above, so its own lines now differ and are refused, never rewritten.
refused("이미 다르게 적혀",first["nodeId"])
rc,text=paste(ADD,second["nodeId"]); assert rc==0 and " 4 " in text,text
assert json.loads(REG.read_bytes())[:2]==old and accepted(first) and accepted(second) and not accepted(third)
print("RESULT again-and-second-departure",flush=True)
good=REG.read_bytes(); record([n["nodeId"] for n in (first,second,third)])
for bad,why in ((good[:-9],"목록에 들어갔는지 확인하지 못했습니다"),(b'[{"certificateSHA256":"x"}]\n',"목록이 손상됐습니다"),(b"{}\n","목록이 손상됐습니다")):
    REG.write_bytes(bad); refused(why,third["nodeId"])
REG.write_bytes(good); os.chmod(REG,0o644); refused("root 소유 0600",third["nodeId"]); os.chmod(REG,0o600)
os.chown(REG,65534,0); refused("root 소유 0600",third["nodeId"]); os.chown(REG,0,0)
os.chmod(REG.parent,0o777); refused("root만 바꿀 수",third["nodeId"]); os.chmod(REG.parent,0o755)
cert=W/"bundle/nodes"/third["nodeId"]/NAMES[1]; keep=cert.read_bytes(); shutil.copy(W/"other/nodes"/third["nodeId"]/NAMES[1],cert)
refused("묶음의 인증서가 갱신 안과 다릅니다",third["nodeId"]); cert.write_bytes(keep)
old=W/"bundle/nodes"/third["nodeId"]/NAMES[0]; keep=old.read_bytes(); shutil.copy(W/"other/nodes"/third["nodeId"]/NAMES[0],old)
refused("묶음의 인증서가 갱신 안과 다릅니다",third["nodeId"]); old.write_bytes(keep)
# The plan names the old certificate, so the plan itself must be the one the batch lists.
plan=old.with_name("rotation.json"); keep=plan.read_bytes(); doc=json.loads(keep); doc["currentNodeCertificateSHA256"]="d"*64
for bad in (plain(doc),(W/"other/nodes"/third["nodeId"]/"rotation.json").read_bytes(),(W/"bundle/nodes"/first["nodeId"]/"rotation.json").read_bytes(),b""):
    plan.write_bytes(bad); refused("갱신 안이 묶음 목록과 다릅니다",third["nodeId"])
plan.unlink(); refused("목록에 들어갔는지 확인하지 못했습니다",third["nodeId"]); plan.write_bytes(keep)
journal=W/"state/leaf-rotation-batch.json"; was=journal.read_bytes(); table=W/"bundle/batch.json"; listed=table.read_bytes()
for field,value in (("nodeId",first["nodeId"]),("nextNodeCertificateSHA256","d"*64)):
    doc=json.loads(keep); doc[field]=value; plan.write_bytes(plain(doc)); top=json.loads(listed); next(r for r in top["nodes"] if r["nodeId"]==third["nodeId"])["proposalDigest"]=digest(plain(doc))
    table.write_bytes(plain(top)); journal.write_text(json.dumps(dict(batchDigest=digest(plain(top))))); refused("갱신 안의 노드나 새 인증서가",third["nodeId"])
plan.write_bytes(keep); table.write_bytes(listed); journal.write_bytes(was)
print("RESULT foreign-or-changed-plan-refused",flush=True)
saved=(W/"state/private-state.json").read_text()
for field,value in (("credentialRevocationReason",None),("credentialRevokedAt",""),("credentialRevocationReason",7)):
    doc=json.loads(saved); next(n for n in doc["nodes"] if n["nodeId"]==third["nodeId"])[field]=value
    (W/"state/private-state.json").write_text(json.dumps(doc)); refused("사유나 시각이 없습니다",third["nodeId"])
(W/"state/private-state.json").write_text(saved)
os.link(REG,REG.parent/"second-name"); refused("root 소유 0600",third["nodeId"]); (REG.parent/"second-name").unlink()
keep=REG.read_bytes(); REG.unlink(); os.mkfifo(REG,0o600); rc,text=paste(ADD,third["nodeId"]); assert rc!=0 and "REVOCATIONS_ADDED" not in text,text
REG.unlink(); REG.write_bytes(keep); os.chmod(REG,0o600)
# The block's own code, with one call of the system failing: first the replacement, then the step right after it.
def broken(name,patch):
    p=W/name; p.write_text("#!/bin/sh\nshift 2\nexec "+sys.executable+" -I -c 'import os,sys\n"+patch+"\nexec(compile(sys.stdin.read(),\"block\",\"exec\"))' \"$@\"\n"); p.chmod(0o755); return p
refused("OSError",third["nodeId"],broken=broken("no-replace","def f(*a): raise OSError(5,\"replace\")\nos.replace=f"))
print("RESULT failed-replace-leaves-nothing",flush=True)
cut=broken("no-sync","real=os.fsync; seen=[]\ndef f(fd):\n    seen.append(fd)\n    if len(seen)==2: raise OSError(5,\"sync\")\n    real(fd)\nos.fsync=f")
rc,text=paste(ADD,third["nodeId"],broken=cut); assert rc==3 and "REVOCATIONS_ADDED" not in text and "NB-44로 넘어가지 말고" in text and accepted(third),text
late=REG.read_bytes(); rc,text=paste(ADD,third["nodeId"]); assert rc==0 and REG.read_bytes()==late and "REVOCATIONS_ADDED "+third["nodeId"]+" 6 " in text,text
print("RESULT cut-after-replace-then-same-answer",flush=True)
print("RESULT damaged-and-foreign-refused; REVOCATION_TRIAL_DONE 8",flush=True)
