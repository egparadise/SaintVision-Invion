"""Hosted test only. Do not run on an installed machine."""
import os, secrets, json, base64, tempfile
from pathlib import Path
from hashlib import sha256
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.scrypt import Scrypt
from cryptography.hazmat.primitives.serialization import load_pem_private_key

def digest(b): return sha256(b).hexdigest()
def enc(b): return base64.b64encode(b).decode()
def canon(o): return json.dumps(o,sort_keys=True,separators=(",",":")).encode()
def once(p,data):
    with p.open("xb") as f:
        f.write(data)
        f.flush()
        os.fsync(f.fileno())

class Trial:
    def __init__(self,role,tenant,epoch,base,pub,password,ok):
        assert os.environ.get("DISPOSABLE_PAIR")=="synthetic-only" and (Path("bus")).is_dir()
        self.ok=ok
        self.scope=dict(role=role,tenant=tenant,epoch=epoch)
        self.pub=pub
        self.keys={s:base/s/"encrypted.key" for s in (("root","issuer") if role=="pc2" else ("bootstrap","transfer"))}
        import owner_vault as vault
        if role=="pc5":
            from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
            from cryptography.hazmat.primitives import serialization as s
            for part,folder in (("enable","approval-mode/writer-operator"),("operator","writer-operator")):
                target=base/folder/"operator.pk8"
                target.parent.mkdir(parents=True)
                password[part]=secrets.token_hex(24)
                once(target,Ed25519PrivateKey.generate().private_bytes(s.Encoding.PEM,s.PrivateFormat.PKCS8,s.BestAvailableEncryption(password[part].encode())))
                self.keys[part]=target
        self.storage=Path(tempfile.mkdtemp())
        self.secret=secrets.token_bytes(32)
        self.inner=password
        material={}
        for s,p in self.keys.items():
            assert p.is_file() and not p.is_symlink() and p.stat().st_nlink==1
            data=p.read_bytes()
            load_pem_private_key(data,password[s].encode())
            material[s]=enc(data)
        box=vault.pack(role,tenant,{k:p.read_bytes() for k,p in self.keys.items()},self.secret)
        self.box=digest(box)
        once(self.storage/"locked",box)
        assert self.open()==material
        ok(role+" sealed once")
    def open(self):
        import owner_vault as vault
        b=(self.storage/"locked").read_bytes()
        assert digest(b)==self.box
        return {k:enc(v) for k,v in vault.unpack(b,self.scope["role"],self.scope["tenant"],self.secret).items()}
    def paths(self):
        out={}
        for name in ("bootstrap","spent","regular"):
            for p in (self.pub/name).rglob("*"):
                assert not p.is_symlink()
                if p.is_file():
                    assert p.stat().st_nlink==1
                    out[p.relative_to(self.pub).as_posix()]=p
        for p in self.pub.glob("*.*"):
            if p.suffix in (".pub",".spki-sha256"): out[p.name]=p
        return out
    def snapshot(self,seq,operation,previous):
        docs={}
        for n,p in self.paths().items():
            raw=p.read_bytes()
            assert not any(t in raw.upper() for t in (b"PRIVATE KEY",b"PASSWORD",b"PASSPHRASE",b"SECRET KEY"))
            assert all(v.encode() not in raw for v in self.inner.values())
            assert all(x.read_bytes() not in raw for x in self.keys.values())
            docs[n]=enc(raw)
        blob=canon(docs)
        once(self.storage/str(seq),blob)
        self.ok(self.scope["role"]+" checked public ledger "+str(len(docs)))
        return dict(**self.scope,seq=seq,operation=operation,previous=previous,locked=self.box,ledger=digest(blob))
    def restore(self,old,head,receipt):
        paths=self.paths()
        role=self.scope["role"]
        assert any(n.startswith("regular/") and ("confirm-" in n or "issue-" in n) for n in paths)
        entries=[*self.keys.values(),*paths.values()]
        before={p:(p.stat().st_ino,digest(p.read_bytes())) for p in entries}
        for p in entries: p.unlink()
        assert all(not p.exists() for p in entries)
        def accept(row,anchor):
            return anchor.get("status")=="closed" and anchor.get(role)==row and row["locked"]==self.box and digest((self.storage/str(row["seq"])).read_bytes())==row["ledger"]
        assert not accept(old,receipt) and not accept(head,dict(receipt,status="pending"))
        assert not accept(head,{}) and not accept(dict(head,ledger=old["ledger"]),receipt)
        assert all(not p.exists() for p in entries) and accept(head,receipt)
        self.ok(role+" stale pending missing changed rejected before restore")
        for target,files in ((self.keys,self.open()),(paths,json.loads((self.storage/str(head["seq"])).read_bytes()))):
            assert set(target)==set(files)
            for n,p in target.items():
                once(p,base64.b64decode(files[n],validate=True))
        for n,p in self.keys.items(): load_pem_private_key(p.read_bytes(),self.inner[n].encode())
        assert all(digest(p.read_bytes())==before[p][1] for p in entries)
        assert any(p.stat().st_ino!=before[p][0] for p in entries)
        self.ok(role+" restored keys and ledger new file identities")
