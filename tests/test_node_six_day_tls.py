"""Real-time six-day leaf issuance and an authenticated loopback heartbeat."""
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, HTTPServer
import json
import os
import secrets
import ssl
from threading import Thread
from uuid import uuid4

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from inv.node_channels import ChannelProof
from inv.node_transport import NodeTLSClient
from lan_pki import ca_pair, fingerprint, issue, pem, private_pem


def test_six_day_mutually_authenticated_heartbeat(tmp_path):
    issuer_key, issuer = ca_pair()
    tenant, epoch = str(uuid4()), str(uuid4())
    node = "nod_" + "A" * 26
    prefix = f"spiffe://saintvision.ai/tenant/{tenant}/"
    leaves = {}
    for role, uri, address in (("node", f"node/{node}", "127.0.0.1"),
                               ("control", "control-plane", None)):
        key = Ed25519PrivateKey.generate()
        cert = issue(issuer_key, issuer, key.public_key(), prefix + uri + "/epoch/" + epoch,
                     address=address, valid_for=timedelta(seconds=518100))
        assert cert.not_valid_after_utc - cert.not_valid_before_utc == timedelta(days=6)
        assert cert.not_valid_after_utc > datetime.now(timezone.utc) + timedelta(hours=72)
        (tmp_path / (role + ".pem")).write_bytes(pem(cert))
        key_path = tmp_path / (role + ".key")
        with os.fdopen(os.open(key_path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "wb") as private:
            private.write(private_pem(key))
        if os.name == "posix":
            assert key_path.stat().st_mode & 0o077 == 0
        leaves[role] = cert
    ca = tmp_path / "ca.pem"
    ca.write_bytes(pem(issuer))

    class Heartbeat(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_POST(self):
            from cryptography import x509
            peer = x509.load_der_x509_certificate(self.connection.getpeercert(binary_form=True))
            if self.path != "/v1/heartbeats" or fingerprint(peer) != fingerprint(leaves["control"]):
                self.send_error(403)
                return
            nonce = json.loads(self.rfile.read(int(self.headers["Content-Length"])))["nonce"]
            data = json.dumps(dict(nonce=nonce, tenantId=tenant, nodeId=node, recoveryEpoch=epoch,
                                   profileVersion="fixture", observedAt=datetime.now(timezone.utc)
                                   .strftime("%Y-%m-%dT%H:%M:%SZ"))).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

    with HTTPServer(("127.0.0.1", 0), Heartbeat) as server:
        ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        ctx.minimum_version = ssl.TLSVersion.TLSv1_3
        ctx.load_cert_chain(tmp_path / "node.pem", tmp_path / "node.key")
        ctx.load_verify_locations(cafile=ca)
        ctx.verify_mode = ssl.CERT_REQUIRED
        server.socket = ctx.wrap_socket(server.socket, server_side=True)
        thread = Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            channel = ChannelProof(tenant, node, epoch, 1, f"https://127.0.0.1:{server.server_port}",
                                   fingerprint(leaves["node"]))
            client = NodeTLSClient(ca_file=ca, certificate_file=tmp_path / "control.pem",
                                   key_file=tmp_path / "control.key")
            nonce = secrets.token_hex(32)
            response = client.probe(channel, {"nonce": nonce})
            assert (response["nonce"], response["nodeId"]) == (nonce, node)
        finally:
            server.shutdown()
            thread.join(5)
