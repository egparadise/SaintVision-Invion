"""A made-up login server over TLS: its own root, its own address, the two public answers a real one gives."""
import datetime, json, ssl, threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import ExtendedKeyUsageOID, NameOID

class LoginServer:
    def __init__(self, issuer, key, folder):
        self.issuer, self.key, self.web = issuer, key, None
        host = issuer.split("/")[2]; now = datetime.datetime.now(datetime.timezone.utc); day = datetime.timedelta(days=1)
        name = lambda n: x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, n)])
        ca, leaf = ec.generate_private_key(ec.SECP256R1()), ec.generate_private_key(ec.SECP256R1())
        usage = lambda sign: x509.KeyUsage(not sign, False, False, False, False, sign, sign, False, False)
        ids = lambda c: c.add_extension(x509.AuthorityKeyIdentifier.from_issuer_public_key(ca.public_key()), False)
        make = lambda who, pub: x509.CertificateBuilder().subject_name(name(who)).issuer_name(name("made-up root")).public_key(pub).serial_number(x509.random_serial_number()).not_valid_before(now - day).not_valid_after(now + 3 * day).add_extension(x509.SubjectKeyIdentifier.from_public_key(pub), False)
        root = ids(make("made-up root", ca.public_key())).add_extension(x509.BasicConstraints(True, 0), True).add_extension(usage(True), True).sign(ca, hashes.SHA256())
        cert = ids(make(host, leaf.public_key())).add_extension(x509.BasicConstraints(False, None), True).add_extension(usage(False), True).add_extension(x509.ExtendedKeyUsage([ExtendedKeyUsageOID.SERVER_AUTH]), False).add_extension(x509.SubjectAlternativeName([x509.DNSName(host)]), False).sign(ca, hashes.SHA256())
        pem = serialization.Encoding.PEM; folder.mkdir(mode=0o700)
        self.ca, self.chain = folder / "ca.pem", folder / "chain.pem"
        self.ca.write_bytes(root.public_bytes(pem)); self.chain.write_bytes(cert.public_bytes(pem) + leaf.private_bytes(pem, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()))
        with open("/etc/hosts", "a") as f: f.write(f"127.0.0.1 {host}\n")
    def up(self):
        me = self
        class Answer(BaseHTTPRequestHandler):
            def log_message(self, *a): pass
            def do_GET(self):
                at = me.issuer[me.issuer.index("/", 8):]
                said = {at + "/.well-known/openid-configuration": dict(issuer=me.issuer, jwks_uri=me.issuer + "/protocol/openid-connect/certs"), at + "/protocol/openid-connect/certs": dict(keys=[me.key])}.get(self.path)
                raw = json.dumps(said).encode(); self.send_response(200 if said else 404); self.send_header("Content-Length", str(len(raw))); self.end_headers(); self.wfile.write(raw)
        self.web = ThreadingHTTPServer(("127.0.0.1", 443), Answer); c = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER); c.load_cert_chain(self.chain)
        self.web.socket = c.wrap_socket(self.web.socket, server_side=True); threading.Thread(target=self.web.serve_forever, daemon=True).start()
    def down(self): self.web.shutdown(); self.web.server_close()
