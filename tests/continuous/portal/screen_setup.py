"""One-time per-user setup for NB-199. Never exports a private key."""
import ipaddress
import json
import os
from pathlib import Path
import re
import subprocess
import sys
from datetime import datetime, timedelta, timezone
from hashlib import sha256
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization as ser
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import NameOID, ExtendedKeyUsageOID

ROOT = Path(__file__).resolve().parent


def need(ok):
    if not ok:
        raise ValueError("site approval differs")


def save(name, value):
    with (ROOT/name).open("xb") as f:
        f.write(value)


def keys():
    key = ec.generate_private_key(ec.SECP256R1())
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME,"PC5 local screen")])
    now = datetime.now(timezone.utc)
    cert = (x509.CertificateBuilder().subject_name(name).issuer_name(name)
            .public_key(key.public_key()).serial_number(x509.random_serial_number())
            .not_valid_before(now-timedelta(minutes=2)).not_valid_after(now+timedelta(days=30))
            .add_extension(x509.BasicConstraints(ca=False,path_length=None),critical=True)
            .add_extension(x509.ExtendedKeyUsage([ExtendedKeyUsageOID.SERVER_AUTH]),critical=False)
            .add_extension(x509.SubjectAlternativeName([x509.IPAddress(ipaddress.ip_address("127.0.0.1"))]),critical=False)
            .sign(key,hashes.SHA256()))
    save("localhost.key",key.private_bytes(ser.Encoding.PEM,ser.PrivateFormat.PKCS8,ser.NoEncryption()))
    save("localhost.pem",cert.public_bytes(ser.Encoding.PEM))
    save("ca.pem",cert.public_bytes(ser.Encoding.PEM))
    save("localhost.cer",cert.public_bytes(ser.Encoding.DER))
    print("LOCAL LEAF",cert.fingerprint(hashes.SHA256()).hex(),cert.not_valid_after_utc.isoformat())


def init():
    need(not any((ROOT/n).exists() for n in ["screen.identity","screen.identity.pub","localhost.key",
                                           "localhost.cer","ca.pem","localhost.pem"]))
    ssh = Path(os.environ["SystemRoot"])/"System32/OpenSSH/ssh-keygen.exe"
    subprocess.run([str(ssh),"-q","-t","ed25519","-N","","-C","sv-screen","-f","screen.identity"],
                   cwd=ROOT,check=True)
    subprocess.run([str(ssh),"-lf","screen.identity.pub"],cwd=ROOT,check=True)
    keys()


def seal(pc3, issuer, revision, web, auth, leaf):
    sys.path.insert(0,str(ROOT))
    from screen import NAMES, ORIGIN, config
    from portal_bundle import unpack, sha
    import tempfile
    need(re.fullmatch(r"https://[a-zA-Z0-9.-]+(?::[0-9]+)?/realms/[A-Za-z0-9_.-]+",issuer))
    need(ipaddress.IPv4Address(pc3).is_private and not ipaddress.IPv4Address(pc3).is_loopback)
    need(re.fullmatch(r"sv-screen-pc3 ssh-ed25519 [A-Za-z0-9+/=]+",
                      (ROOT/"known_hosts").read_text("ascii").strip()))
    with tempfile.TemporaryDirectory(dir=ROOT) as work:
        unpack(ROOT,web,revision,Path(work)/"web")
    pins={name:sha((ROOT/name).read_bytes()) for name in NAMES}
    js=(ROOT/"auth-config.js").read_text("utf8")
    need(pins["auth-config.js"]==auth and issuer in js and ORIGIN+"/callback" in js)
    cert=x509.load_pem_x509_certificate((ROOT/"localhost.pem").read_bytes())
    need(cert.fingerprint(hashes.SHA256()).hex()==leaf and
         cert.public_bytes(ser.Encoding.DER)==(ROOT/"localhost.cer").read_bytes() and
         pins["localhost.pem"]==pins["ca.pem"])
    config(ROOT,issuer)
    raw=json.dumps(dict(pc3=pc3,issuer=issuer,revision=revision,webHash=web,leaf=leaf,pins=pins),
                   sort_keys=True).encode()
    save("screen.json",raw)
    print("SCREEN PIN",sha(raw))


if __name__=="__main__":
    need(os.name=="nt" and ROOT==Path(os.environ["LOCALAPPDATA"])/"SaintVisionScreen")
    step,*args=sys.argv[1:]
    {"init":init,"seal":seal}[step](*args)
