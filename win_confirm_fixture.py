"""One renewal request per window, each with its own folder. usage: win_confirm_fixture.py OUT NAME..."""
from pathlib import Path
import sys

from cryptography.hazmat.primitives import serialization as ser
import fixture as f
import node_offline_renewal as r

KEY = f.OWNER.private_bytes(ser.Encoding.PEM, ser.PrivateFormat.PKCS8, ser.BestAvailableEncryption(b"trial passphrase"))
for name in sys.argv[2:]:
    x, home = f.renewal(), Path(sys.argv[1]) / name / "SaintVisionIssuance"
    mine = home / "issuance/regular" / f.TENANT
    for path, data in ((home / "bootstrap/encrypted.key", KEY), (mine / "ca.pem", f.CHAIN), (mine / "current.sha256", r.inventory(x["b"]).encode()),
                       (home / "issuance/bootstrap.pub", f.OWNER.public_key().public_bytes(ser.Encoding.PEM, ser.PublicFormat.SubjectPublicKeyInfo)),
                       (home / "issuance/bootstrap.spki-sha256", r.pin(f.OWNER.public_key()).encode()), (home / "issuance/exchange/work/request.json", x["raw"])):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
