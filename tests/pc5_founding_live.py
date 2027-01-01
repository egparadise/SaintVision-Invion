"""GitHub-only PC5 import, first start and manual return with real Docker and Go node."""
from datetime import datetime, timedelta, timezone
from pathlib import Path
import json
import os
import subprocess as sp
import sys
import time
from uuid import uuid4
from cryptography.hazmat.primitives import serialization as ser
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from test_pc5_material import fixture
from pc5_material import canonical, digest, spki
import pc5_manager as m
from node_first_launch import first_grant, LIVE

assert os.getuid() == 0 and Path("/tmp/manager-id").exists()
os.umask(0o077)
home = Path(m.BASE)
cfg = dict(managerImage=Path("/tmp/manager-id").read_text().strip())
files, args = fixture()
node = args[0]
doc = json.loads(files["founding.json"])
doc.update(purpose="saintvision/node-fleet-founding/v1", operation=str(uuid4()), planDigest="c"*64)
for i in range(1, 5):
    doc["members"]["node"+str(i)] = dict(id="nod_"+str(i)*26, leaf="b"*64, policy="d"*64)
files["founding.json"] = canonical(doc)
args[1] = digest(files["founding.json"])
args[2:6] = [Path("/tmp/node-id").read_text().strip(), cfg["managerImage"], "lan-test-v1", "/probe"]
source = Path("/root/node5")
source.mkdir()
for name, data in files.items():
    (source / name).write_bytes(data)
offline = [*m.manager(cfg, setup=True, source=source), m.PREFIX+"import-node5", *args]
trust = home / "etc/node-transition-approval"
plan = trust / "create-founding.json"
for fault in ("ca-key.pem", "signer-key.pem", "node4-key.pem", "unexpected"):
    (source / fault).touch()
    assert sp.run(offline, capture_output=True).returncode and not plan.exists()
    (source / fault).unlink()
key = source / "node-key.pem"
key.write_bytes(fixture()[0]["node-key.pem"])
assert sp.run(offline, capture_output=True).returncode and not plan.exists()
key.write_bytes(files[key.name])
# Simulate an interrupted copy, first with a conflicting file and then an exact prefix.
ca = home / "config/client-ca.pem"
ca.write_bytes(b"different")
ca.chmod(0o444)
assert sp.run(offline, capture_output=True).returncode and not plan.exists() and ca.read_bytes() == b"different"
ca.write_bytes(files["ca.pem"])
for _ in range(2):
    result = sp.run(offline, capture_output=True)
    assert not result.returncode and not result.stdout and b"PRIVATE KEY" not in result.stderr, result.returncode
assert key.read_bytes() == files[key.name]
assert (home / "config/node-key.pem").stat().st_uid == 1000
assert (home / "config/node-key.pem").stat().st_mode & 0o777 == 0o400
assert (home / "config/state/peer-policy.json").stat().st_uid == 0
assert not any((home / "worker").iterdir())
print("verified import, denied extra keys, mismatch and conflict, resumed prefix, identical retry", flush=True)

cmd = m.manager(cfg)
cid = sp.check_output([*cmd, m.PREFIX+"create-founding"], text=True).strip()
assert len(cid) == 64
signer = Ed25519PrivateKey.generate()
station = Path("/etc/saintvision")
station.mkdir(mode=0o700,exist_ok=True)
cfg["nodes"]={"node5":node}
(station/"relay.json").write_bytes(canonical(cfg))
operator=station/"operator-node5"
operator.mkdir()
cli=[sys.executable,"tools/pc5_manager.py"]
pin=spki(signer.public_key())
trust_cmd=[*cli,"trust-operator","--pin",pin]
assert sp.run(trust_cmd,capture_output=True).returncode
(operator/"operator.pub").write_bytes(signer.public_key().public_bytes(ser.Encoding.PEM,ser.PublicFormat.SubjectPublicKeyInfo))
assert sp.run([*trust_cmd[:-1],"0"*64],capture_output=True).returncode
assert not (trust/"operator.pub").exists()
sp.check_call(trust_cmd)
sp.check_call(trust_cmd)
other=Ed25519PrivateKey.generate().public_key()
(operator/"operator.pub").write_bytes(other.public_bytes(ser.Encoding.PEM,ser.PublicFormat.SubjectPublicKeyInfo))
assert sp.run([*trust_cmd[:-1],spki(other)],capture_output=True).returncode
assert (trust/"operator.spki-sha256").read_text()==pin
expires = (datetime.now(timezone.utc)+timedelta(hours=1)).strftime("%Y-%m-%dT%H:%M:%SZ")
row = doc["members"]["node5"]
q = dict(slot="node5", node=node, tenant=doc["tenant"], epoch=doc["epoch"], expires=expires,
         executable=digest(Path("/tmp/inv-node").read_bytes()), image=args[2], operation=doc["operation"],
         founding=args[1], **{k:row[k] for k in ("leaf","policy","endpoint")})
layout = [*cmd, m.PREFIX+"layout-endpoint"]
def sign(value):
    return signer.sign(value["purpose"].encode()+b"\0"+canonical(value)).hex()
def talk(**values):
    return json.loads(sp.check_output(layout, input=canonical(dict(query=q, **values))+b"\n"))
docs = talk()
assert talk(documents=docs, signatures={k:sign(v) for k,v in docs.items()}) == {"verified":digest(canonical(docs))}
print("real signed layout and creation verified", flush=True)
grant = first_grant(q, docs["host"])
proc = sp.Popen(layout, stdin=sp.PIPE, stdout=sp.PIPE)
proc.stdin.write(canonical(dict(query=q, documents=docs, grant=grant, sig=sign(grant)))+b"\n")
proc.stdin.flush()
nonce = proc.stdout.readline().strip().decode()
assert len(nonce) == 64
live = dict(purpose=LIVE, nonce=nonce, intent=digest(canonical(grant)), expires=expires)
out, _ = proc.communicate(input=canonical(dict(live=live, sig=sign(live)))+b"\n", timeout=80)
assert proc.returncode == 0 and json.loads(out) == {"running":digest(canonical(grant))}
print("actual Go node cold start, signed observation and first completion", flush=True)

sp.run(["systemctl","restart","docker"],check=True)
m.inspect_volume(m.engine())
assert sp.check_output(["docker","inspect","--format","{{.State.Status}}",cid]).strip()==b"exited"
print("daemon restarted without auto-start",flush=True)
start = [*cmd, m.MANUAL, "start", node, "1", "--founding-without-predecessor"]
lost=home/"etc"/"offline-lost"
(home/"worker").rename(lost)
(home/"worker").mkdir()
assert sp.run(start, capture_output=True).returncode
assert {x.name for x in (home/"worker").iterdir()} <= {"boot.lock","leaf-rotation.lock.v4"}
(home/"worker").rename(home/"empty-with-locks")
lost.rename(home/"worker")
print("refused return with empty worker state",flush=True)
for sub in ("config","config/state","config/state/journal"):
    marker = home/sub/".sv-founding-id"
    saved=marker.with_suffix(".saved")
    marker.rename(saved)
    marker.write_bytes(os.urandom(saved.stat().st_size))
    marker.chmod(0o400)
    assert sp.run(start,capture_output=True).returncode
    marker.unlink()
    saved.rename(marker)
print("three substituted persistent markers refused",flush=True)
block = home/"worker/boot-isolated"
block.touch()
assert sp.run(start, capture_output=True).returncode
block.unlink()
assert sp.run([*start[:-2], "2", start[-1]], capture_output=True).returncode
assert sp.run(start, input=f"{time.time_ns()-20_000_000_000}\n".encode(), capture_output=True).returncode
assert sp.check_output(["docker","inspect","--format","{{.State.Status}}",cid]).strip() == b"exited"
proc = sp.Popen(start, stdin=sp.PIPE, stdout=sp.PIPE)
assert proc.stdout.readline() == b"clock\n"
out, _ = proc.communicate(input=f"{time.time_ns()}\n".encode(), timeout=90)
assert proc.returncode == 0 and out == b"running\n"
print("manual return verified, refused isolation, generation change and time skew", flush=True)
backup = [*cmd,m.PREFIX+"founding-backup-endpoint","send",args[1]]
assert sp.run([*backup,"node4","config"],capture_output=True).returncode
assert sp.run([*backup,"node5","db"],capture_output=True).returncode
recipient = sp.check_output(["docker","run","--rm","--network=none","--entrypoint","/usr/bin/age-keygen",
                            cfg["managerImage"]],stderr=sp.DEVNULL)
pub = sp.check_output(["docker","run","--rm","-i","--network=none","--entrypoint","/usr/bin/age-keygen",
                      cfg["managerImage"],"-y"],input=recipient).decode().strip()
(station/"backup-node5").mkdir()
(station/"backup-node5/founding.json").write_bytes(files["founding.json"])
sp.check_call([*cli,"backup-setup","--sha256",args[1],"--recipient",pub])
for role in ("config", "state"):
    encrypted = sp.check_output([*backup,"node5",role])
    assert encrypted.startswith(b"age-encryption.org/v1") and b"PRIVATE KEY" not in encrypted
print("both encrypted source archives verified, other role and slot refused")
