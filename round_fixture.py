"""Throwaway keys and renewals for the whole round. usage: round_fixture.py OUT"""
import json
from pathlib import Path
import sys

from cryptography.hazmat.primitives import serialization as ser
import fixture as f
import node_offline_renewal as r

out = Path(sys.argv[1])


def put(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)


for name, key in (("encrypted.key", f.OWNER), ("other.key", f.new())):
    put(out / "pc5/bootstrap" / name, key.private_bytes(ser.Encoding.PEM, ser.PrivateFormat.PKCS8, ser.BestAvailableEncryption(b"trial passphrase")))
put(out / "pc5/issuance/bootstrap.pub", f.OWNER.public_key().public_bytes(ser.Encoding.PEM, ser.PublicFormat.SubjectPublicKeyInfo))
put(out / "pc5/issuance/bootstrap.spki-sha256", r.pin(f.OWNER.public_key()).encode())
put(out / f"pc5/issuance/regular/{f.TENANT}/ca.pem", f.CHAIN)
for slot in f.SLOTS[:-1]:
    put(out / slot / "fixed-host.json", r.canonical(dict(node=f.ID[slot], tenant=f.TENANT, epoch=f.EPOCH, other="x")))
cases = {"first": {}, "second": {"overlap": 21600}, "five": {"overlap": 21600}, "left": {"overlap": 21600}, "four": {"slots": f.SLOTS[:4], "overlap": 21600}}
plain = lambda k: k.private_bytes(ser.Encoding.PEM, ser.PrivateFormat.PKCS8, ser.NoEncryption())
for slot, k in f.KEYS.items():
    put(out / ("pc5" if slot == "node5" else slot) / "trial-node.key", plain(k))
for case, more in cases.items():
    x = f.renewal(**more)
    m, nodes = f.assemble(x)
    raw = (json.dumps(m, sort_keys=True, separators=(",", ":")) + "\n").encode()
    batch, home = r.digest(raw), out / "state" / case
    put(home / "bundle/batch.json", raw)
    put(home / "cp.key", plain(f.CP))
    put(home / "private-state.json", json.dumps(dict(nodes=[dict(nodeId=n) for n in f.ID.values()])).encode())
    for slot, (proposal, _, files) in nodes.items():
        for name, data in {**files, "rotation.json": proposal}.items():
            put(home / "bundle/nodes" / f.ID[slot] / name, data)
    for name, data in (("request.json", x["raw"]), ("approval.json", x["proof"]), ("response.json", x["response"])):
        put(out / "exchange" / x["b"]["operation"] / name, data)
    put(home / "leaf-rotation-batch.json", json.dumps(dict(schemaVersion="trial", batchId=m["batchId"], batchDigest=batch, phase="prepared",
                                                           bundlePath=f"/etc/saintvision/trial-state/{case}/bundle", stagedNodeIds=[])).encode())
    for action in ("install", "finalize"):
        put(out / "roster" / case / action, r.canonical(dict(batch=batch, action=action, active=sorted(x["b"]["nodes"]),
                                                            closed=[n for n in f.ID.values() if n not in x["b"]["nodes"]])))
    put(out / "cases" / case, json.dumps(dict(batch=batch, operation=x["b"]["operation"])).encode())
put(out / "ids.json", json.dumps(dict(nodes=f.ID, tenant=f.TENANT, epoch=f.EPOCH)).encode())
