"""Confirm that only server-side certificate rejection counts as retired-client evidence."""
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, HTTPServer
import ipaddress
import json
from pathlib import Path
import ssl
import sys
from threading import Thread
from uuid import uuid4

import pytest
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import ExtendedKeyUsageOID, NameOID

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "services/control-plane/src"))
from five_fleet_measurements import reject_retired
from inv.node_channels import ChannelProof


def test_live_peer_refuses_retired_issuer_and_accepts_current_issuer(tmp_path):
    pem = serialization.Encoding.PEM
    now = datetime.now(timezone.utc)
    tenant, epoch = str(uuid4()), str(uuid4())
    node = "nod_" + "2" * 26
    def issue(key, name, *, issuer=None, server=False):
        dn = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, name)])
        signer, issuer_dn = (key, dn) if issuer is None else issuer
        cert = (x509.CertificateBuilder().subject_name(dn).issuer_name(issuer_dn)
                .public_key(key.public_key()).serial_number(x509.random_serial_number())
                .not_valid_before(now - timedelta(minutes=2)).not_valid_after(now + timedelta(hours=1))
                .add_extension(x509.BasicConstraints(ca=issuer is None, path_length=None), True))
        if issuer is None:
            cert = cert.add_extension(x509.KeyUsage(False,False,False,False,False,True,True,False,False), True)
        else:
            usage = ExtendedKeyUsageOID.SERVER_AUTH if server else ExtendedKeyUsageOID.CLIENT_AUTH
            cert = cert.add_extension(x509.ExtendedKeyUsage([usage]), False)
            if server:
                cert = cert.add_extension(x509.SubjectAlternativeName([
                    x509.IPAddress(ipaddress.ip_address("127.0.0.1")),
                    x509.UniformResourceIdentifier(f"spiffe://saintvision.ai/tenant/{tenant}/node/{node}/epoch/{epoch}")
                ]), False)
        return cert.add_extension(x509.SubjectKeyIdentifier.from_public_key(key.public_key()),False).add_extension(
            x509.AuthorityKeyIdentifier.from_issuer_public_key(signer.public_key()),False).sign(signer,hashes.SHA256())
    def key():
        return ec.generate_private_key(ec.SECP256R1())
    def save_key(k, path):
        import os
        with os.fdopen(os.open(path,os.O_CREAT|os.O_EXCL|os.O_WRONLY,0o600), 'wb') as stream:
            stream.write(k.private_bytes(pem,serialization.PrivateFormat.PKCS8,serialization.NoEncryption()))
    ca, retired, client, server_key = key(), key(), key(), key()
    root, prior = issue(ca,"fixture-current"), issue(retired,"fixture-retired")
    current = tmp_path / "control" / "current"
    current.mkdir(parents=True)
    old = tmp_path / "old"
    old.mkdir()
    (current / "ca.pem").write_bytes(root.public_bytes(pem))
    (current / "cert.pem").write_bytes(issue(client,"fixture-client",issuer=(ca,root.subject)).public_bytes(pem))
    (old / "cert.pem").write_bytes(issue(client,"fixture-old-client",issuer=(retired,prior.subject)).public_bytes(pem))
    save_key(client, current / "key.pem")
    leaf = issue(server_key,"fixture-server",issuer=(ca,root.subject),server=True)
    (tmp_path / "server.pem").write_bytes(leaf.public_bytes(pem))
    save_key(server_key, tmp_path / "server.key")
    class Probe(BaseHTTPRequestHandler):
        def log_message(self,*args):
            pass
        def do_POST(self):
            nonce = json.loads(self.rfile.read(int(self.headers["Content-Length"])))["nonce"]
            data = json.dumps(dict(nonce=nonce,tenantId=tenant,nodeId=node,recoveryEpoch=epoch,
                profileVersion="fixture",observedAt=now.strftime("%Y-%m-%dT%H:%M:%SZ"))).encode()
            self.send_response(200)
            self.send_header("Content-Type","application/json")
            self.send_header("Content-Length",str(len(data)))
            self.end_headers()
            self.wfile.write(data)
    with HTTPServer(("127.0.0.1",0),Probe) as server:
        ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        ctx.minimum_version = ssl.TLSVersion.TLSv1_3
        ctx.load_cert_chain(tmp_path / "server.pem",tmp_path / "server.key")
        ctx.load_verify_locations(cafile=current / "ca.pem")
        ctx.verify_mode = ssl.CERT_REQUIRED
        server.socket = ctx.wrap_socket(server.socket,server_side=True)
        thread = Thread(target=server.serve_forever,daemon=True)
        thread.start()
        channel = ChannelProof(tenant,node,epoch,1,f"https://127.0.0.1:{server.server_port}",
                               leaf.fingerprint(hashes.SHA256()).hex())
        try:
            reject_retired({"workspace":tmp_path},{"node2":channel},old)
            with pytest.raises(ValueError,match="server accepted TLS"):
                reject_retired({"workspace":tmp_path},{"node2":channel},current)
        finally:
            server.shutdown()
            thread.join(5)
