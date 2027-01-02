import io, os, sys, tempfile, uuid, hashlib, runpy
from pathlib import Path
p=Path(sys.argv[1])
m=runpy.run_path(str(p),run_name="field_compatibility")
if p.name=="observer_start.py":
    assert m["python_of"](sys.executable)=="3.14.7"
elif p.name=="screen.py":
    m["job"]()
elif p.name=="screen_setup.py":
    import shutil
    with tempfile.TemporaryDirectory() as tmp:
        other=Path(tmp)/p.name
        shutil.copyfile(p,other)
        runpy.run_path(str(other))["init"]()
        assert (Path(tmp)/"localhost.pem").read_bytes()==(Path(tmp)/"ca.pem").read_bytes()
elif p.name in ("portal_pc5.py","portal_bundle.py"):
    assert m["sha"](b"sample")==hashlib.sha256(b"sample").hexdigest()
elif p.name=="sv_round.py":
    assert m["loads"](m["public"](b'{"ok":true}'))=={"ok":True}
    try:m["loads"](b'{"a":1,"a":2}')
    except ValueError:pass
    else:raise AssertionError
elif p.name=="boot_sign.py":
    assert m["instant"]("2025-01-01T00:00:00Z").year==2025
elif p.name=="issuance_transfer.py":
    f=io.BytesIO()
    m["send"](f,b"{}")
    f.seek(0)
    assert m["receive"](f)==b"{}"
elif p.name=="owner_vault.py":
    from cryptography.hazmat.primitives.asymmetric import ed25519
    from cryptography.hazmat.primitives.serialization import Encoding,PrivateFormat,BestAvailableEncryption
    key=ed25519.Ed25519PrivateKey.generate()
    data={"operator":key.private_bytes(Encoding.PEM,PrivateFormat.PKCS8,BestAvailableEncryption(os.urandom(32)))}
    tenant=str(uuid.uuid4())
    pw=os.urandom(32)
    raw=m["pack"]("pc5",tenant,data,pw)
    assert m["unpack"](raw,"pc5",tenant,pw)==data
