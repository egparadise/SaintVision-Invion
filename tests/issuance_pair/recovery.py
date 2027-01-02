"""Hosted test only. The owner's four PC5 keys; sealing and restoring are done by the field blocks themselves."""
import json, os
from hashlib import sha256
from pathlib import Path


def digest(b): return sha256(b).hexdigest()
def canon(o): return json.dumps(o,sort_keys=True,separators=(",",":")).encode()
def once(p,data):
    with p.open("xb") as f:
        f.write(data)
        f.flush()
        os.fsync(f.fileno())


class Trial:
    def __init__(self,role,tenant,epoch,base,pub,password,ok):
        assert os.environ.get("DISPOSABLE_PAIR")=="synthetic-only"
        if role=="pc5":
            from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
            from cryptography.hazmat.primitives import serialization as s
            for part,folder in (("enable","approval-mode/writer-operator"),("operator","writer-operator")):
                target=base/folder/"operator.pk8"
                target.parent.mkdir(parents=True)
                once(target,Ed25519PrivateKey.generate().private_bytes(s.Encoding.PEM,s.PrivateFormat.PKCS8,s.BestAvailableEncryption(password[part].encode())))
                # The same synthetic operator signs the stand-in receipts of the five nodes.
                once(Path("C:/bus/private")/(part+".pk8"),target.read_bytes())
            ok("pc5 operator keys")

    def snapshot(self,seq,operation,previous): return dict(ledger="0"*64)
