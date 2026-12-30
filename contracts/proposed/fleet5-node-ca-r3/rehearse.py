"""Offline rehearsal. Uses only fresh temporary files, localhost and a private SQLite ledger."""
import hashlib
import json
import socket
import sqlite3
import ssl
import sys
import tempfile
import threading
from datetime import datetime, timedelta, timezone
from pathlib import Path

from cryptography import x509
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from cryptography.x509.oid import NameOID

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parents[2] / "tools"))
import lan_pki


def authority(label, days, signer=None, expired=False):
    now = datetime.now(timezone.utc)
    key = Ed25519PrivateKey.generate()
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "fixture " + label)])
    start = now - timedelta(days=days + 1) if expired else now - timedelta(minutes=1)
    ca_key, issuer = signer if signer else (key, None)
    cert = (x509.CertificateBuilder().subject_name(name)
            .issuer_name(issuer.subject if issuer else name).public_key(key.public_key())
            .serial_number(x509.random_serial_number()).not_valid_before(start)
            .not_valid_after(start + timedelta(days=days))
            .add_extension(x509.SubjectKeyIdentifier.from_public_key(key.public_key()), False)
            .add_extension(x509.AuthorityKeyIdentifier.from_issuer_public_key(ca_key.public_key()), False)
            .add_extension(x509.BasicConstraints(True, 0 if issuer else 1), critical=True)
            .add_extension(x509.KeyUsage(False, False, False, False, False, True, True, None, None), True)
            .sign(ca_key, None))
    return key, cert


def identity(folder, label, uri, ca, root, client=False, key=None, expired=False):
    key = key or Ed25519PrivateKey.generate()
    instant = datetime.now(timezone.utc) - timedelta(days=8 if expired else 0)
    cert = lan_pki.issue(*ca, key.public_key(), uri, address=None if client else "127.0.0.1",
                         now=instant, valid_for=timedelta(seconds=518100))
    certificate = folder / (label + ".pem")
    private = folder / (label + ".key")
    certificate.write_bytes(lan_pki.pem(cert) + lan_pki.pem(ca[1]))
    private.write_bytes(lan_pki.private_pem(key))
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT if client else ssl.PROTOCOL_TLS_SERVER)
    ctx.load_verify_locations(cadata=lan_pki.pem(root).decode())
    ctx.verify_mode = ssl.CERT_REQUIRED
    ctx.load_cert_chain(str(certificate), str(private))
    return ctx, lan_pki.fingerprint(cert)


def peer(sock, expected_uri, expected_pin):
    der = sock.getpeercert(binary_form=True)
    names = sock.getpeercert()["subjectAltName"]
    if ("URI", expected_uri) not in names or hashlib.sha256(der).hexdigest() != expected_pin:
        raise ValueError("peer binding refused")


def handshake(node, cp, node_uri, cp_uri, pin):
    result = []
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        listener.listen(1)
        listener.settimeout(4)
        def serve():
            try:
                conn, _ = listener.accept()
                with conn, node[0].wrap_socket(conn, server_side=True) as tls:
                    tls.settimeout(4)
                    peer(tls, cp_uri, cp[1])
                    if tls.recv(1) == b"?":
                        tls.sendall(b"Y")
            except (OSError, ValueError) as exc:
                result.append(exc)
        thread = threading.Thread(target=serve)
        thread.start()
        try:
            with socket.create_connection(listener.getsockname(), 4) as conn:
                with cp[0].wrap_socket(conn, server_hostname="127.0.0.1") as tls:
                    peer(tls, node_uri, pin)
                    tls.sendall(b"?")
                    try:
                        ack = tls.recv(1)
                    except ConnectionResetError:
                        ack = b""
        finally:
            thread.join(5)
        if result:
            raise result[0]
        assert not thread.is_alive() and ack == b"Y"


def change(db, pc, old, new):
    with db:
        row = db.execute("SELECT pin,version FROM channels WHERE pc=?", (pc,)).fetchone()
        expected = (old, 1) if old else None
        version = 2 if old else 1
        if row == (new, version) and db.execute("SELECT 1 FROM audit WHERE pc=? AND pin=?", (pc,new)).fetchone():
            return "ack"
        if row != expected:
            raise ValueError("channel preimage conflict")
        if row:
            db.execute("UPDATE channels SET pin=?,version=? WHERE pc=?", (new,version,pc))
        else:
            db.execute("INSERT INTO channels VALUES(?,?,?)", (pc,new,version))
        db.execute("INSERT INTO audit VALUES(?,?)", (pc,new))
        return "apply"


def run(folder):
    plan = json.loads((HERE/"plan.json").read_text(encoding="utf-8-sig"))
    assert plan["activation"] == "NOT_AUTHORIZED" and plan["state"] == "HOLD"
    rotation = [r["pc"] for r in plan["rotation"]]
    enrollment = [r["pc"] for r in plan["enrollment"]]
    assert rotation == [2,3,4] and enrollment == [1,5]
    root = authority("root", plan["caDays"])
    ca = authority("issuing", 364, root)
    old_root = authority("expired root", 365, expired=True)
    old_ca = authority("expired issuing", 365, old_root, expired=True)
    namespace = "spiffe://saintvision.ai/tenant/fixture/"
    cp_uri = namespace + "control-plane/epoch/fixture"
    cp = identity(folder,"cp",cp_uri,ca,root[1],client=True)
    file = folder/"ledger.sqlite"
    db = sqlite3.connect(file)
    db.executescript("CREATE TABLE channels(pc INTEGER PRIMARY KEY,pin TEXT,version INTEGER); CREATE TABLE audit(pc INTEGER PRIMARY KEY,pin TEXT);")
    nodes, prior = {}, {}
    def uri(pc):
        return namespace+"node/fixture-"+str(pc)+"/epoch/fixture"
    for pc in rotation + enrollment:
        key = Ed25519PrivateKey.generate()
        if pc in rotation:
            prior[pc] = identity(folder,"old-"+str(pc),uri(pc),old_ca,old_root[1],key=key,expired=True)
            with db:
                db.execute("INSERT INTO channels VALUES(?,?,1)", (pc,prior[pc][1]))
        nodes[pc] = identity(folder,"new-"+str(pc),uri(pc),ca,root[1],key=key)
    assert change(db,2,prior[2][1],nodes[2][1]) == "apply"
    db.close()  # simulate loss of acknowledgement after first committed CAS
    db = sqlite3.connect(file)
    assert change(db,2,prior[2][1],nodes[2][1]) == "ack"
    for pc in [3,4]:
        change(db,pc,prior[pc][1],nodes[pc][1])
    for pc in rotation:
        handshake(nodes[pc],cp,uri(pc),cp_uri,nodes[pc][1])
    for pc in enrollment:
        change(db,pc,None,nodes[pc][1])
        handshake(nodes[pc],cp,uri(pc),cp_uri,nodes[pc][1])
    assert db.execute("SELECT count(*) FROM audit").fetchone() == (5,)
    expired_cp = identity(folder,"expired-cp",cp_uri,old_ca,old_root[1],client=True,expired=True)
    try:
        handshake(nodes[2],cp,uri(2),cp_uri+"/other",nodes[2][1])
    except ValueError as error:
        if str(error)!="peer binding refused":
            raise
        print("PASS reject client identity: peer binding refused")
    else:
        raise AssertionError("client identity accepted")
    cases = [
        ("wrong device", nodes[3],cp,uri(2),nodes[3][1],ValueError),
        ("stale pin",nodes[2],cp,uri(2),prior[2][1],ValueError),
        ("expired chain",prior[2],expired_cp,uri(2),prior[2][1],ssl.SSLCertVerificationError)]
    for label,node,client,subject,pin,kind in cases:
        try:
            handshake(node,client,subject,cp_uri,pin)
        except kind as error:
            if label=="expired chain":
                assert error.verify_code==10, error.verify_code
            print("PASS reject",label)
        else:
            raise AssertionError(label)
    db.close()
    print("PASS 3 rotations, 2 enrollments, 5 mutual TLS handshakes, durable resume after CAS")

if __name__ == "__main__":
    with tempfile.TemporaryDirectory(prefix="sv-r3-fixture-") as temp:
        run(Path(temp))
