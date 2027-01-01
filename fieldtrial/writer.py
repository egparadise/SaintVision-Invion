import os,sys,hashlib
from pathlib import Path
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from cryptography.hazmat.primitives.serialization import Encoding,PublicFormat
sys.path.insert(0,str(Path.cwd()/"tools"))
from node_writer_evidence import TRUST,checked,window
assert os.getuid()==0 and str(TRUST).startswith("/etc/saintvision/") and sys.argv[1]=="disposable"
os.umask(0o077)
if sys.argv[2]=="setup":
    TRUST.mkdir(parents=True)
    (TRUST/"out").mkdir()
    (TRUST/"admin.dsn").write_text("host=127.0.0.1 port=55432 dbname=saintvision user=postgres password=fixture")
else:
    raw=(TRUST/"out/stopped.json").read_bytes()
    checked(raw)
    key=Ed25519PrivateKey.generate()
    pub=key.public_key()
    (TRUST/"operator.pub").write_bytes(pub.public_bytes(Encoding.PEM,PublicFormat.SubjectPublicKeyInfo))
    (TRUST/"operator.spki-sha256").write_text(hashlib.sha256(pub.public_bytes(Encoding.DER,PublicFormat.SubjectPublicKeyInfo)).hexdigest())
    (TRUST/"out/stopped.sig").write_bytes(key.sign(window.PURPOSE.encode()+b"\0"+raw))