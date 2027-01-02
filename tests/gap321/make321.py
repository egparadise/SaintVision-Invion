"""Synthetic keys, plan and proofs for the NB-321 trial. argv: repo, trust folder, downloads folder."""
import json, sys, uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path
repo, trust, downloads = map(Path, sys.argv[1:4])
sys.path[:0] = [str(repo / "tools"), str(repo / "contracts/proposed/fleet5-node-ca-founding")]
import issuance_gate as gate
from cryptography.hazmat.primitives import serialization as ser
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from node_bootstrap_issuance import pin
from node_issuance_authority import PLAN, TRANSFER, canonical, digest, receipt, sign, sign_receipt, stamp
home, keys = trust / "handover/plan-full", {}
for d in (trust / "issuance", home, downloads): d.mkdir(parents=True)
for role in ("bootstrap", "product", "transfer"):
    k = keys[role] = Ed25519PrivateKey.generate()
    (trust / "issuance" / (role + ".pub")).write_bytes(k.public_key().public_bytes(ser.Encoding.PEM, ser.PublicFormat.SubjectPublicKeyInfo))
    (trust / "issuance" / (role + ".spki-sha256")).write_text(pin(k.public_key()) + "\n")
(trust.parent / "transfer.raw").write_bytes(keys["transfer"].private_bytes_raw())
now = datetime.now(timezone.utc)
def plan(hours=4):
    d = dict.fromkeys(gate.FIELDS, None)
    d.update(purpose=PLAN, approvalMode="single-operator", approvalModeVersion=1, operation=str(uuid.uuid4()), tenant=str(uuid.uuid4()), epoch=str(uuid.uuid4()),
             expires=stamp(now + timedelta(hours=hours)), renewal={"overlapSeconds": 14400}, control={"spki": "a" * 64}, members={f"node{i}": {"spki": str(i) * 64} for i in range(1, 6)})
    return d
def proof(p, key, used=-5, until=60, request=None):
    raw = canonical(p)
    r = receipt(p, raw, request_id=request or str(uuid.uuid4()), operator_person_id=str(uuid.uuid4()), decided_at=now + timedelta(minutes=used - 1), used_at=now + timedelta(minutes=used), expires=now + timedelta(minutes=until))
    return canonical(sign_receipt(r, key))
mine, other, before = plan(), plan(), plan(-20)  # before: the founding plan whose time ran out, replaced by a new one
(home / "plan.json").write_bytes(canonical(mine))
out = trust.parent / "made"; out.mkdir()
for name, data in dict(good=proof(mine, keys["product"]), second=proof(mine, keys["product"]), other=proof(other, keys["product"]), expired=proof(mine, keys["product"], -90, -1),
                       early=proof(mine, keys["product"], 30), forged=proof(mine, keys["transfer"]), before=proof(before, keys["product"], -1430, -1200)).items():
    (out / name).write_bytes(data)
for name, source in dict(signed="good", beforesigned="before").items():
    p = json.loads((out / source).read_bytes()); (out / name).write_bytes(canonical(dict(p, transferSignature=sign(TRANSFER, p["receipt"], keys["transfer"]))))
(out / "beforeplan").write_bytes(canonical(before))
(out / "spaced").write_bytes(json.dumps(json.loads((out / "good").read_bytes()), indent=1).encode())
(out / "temporary").write_bytes(canonical(dict(mine, renewal=None)))
(out / "big").write_bytes(b"x" * 70000)
print(digest(canonical(mine)))
