"""Stand-ins for the trial on one disposable Windows: a login server, the API of PC3, and the PC3 half of NB-306."""
import base64, datetime, hashlib, http.server, ipaddress, json, re, ssl, subprocess, sys
from pathlib import Path
HOST, TOKEN, CLIENT, SECRET = "login.trial.test", "GOODTOKEN-0123456789", "inv-node-observer", "trial-secret-0123456789abcdef"
ISSUER, PROJECT = f"https://{HOST}/realms/saintvision", "prj_" + "0" * 25 + "1"
NODES = ["nod_" + "0" * 25 + str(i) for i in range(1, 6)]


class H(http.server.BaseHTTPRequestHandler):
    def log_message(self, *a): pass

    def say(self, code, doc):
        b = json.dumps(doc).encode(); self.send_response(code); self.send_header("Content-Length", str(len(b))); self.end_headers(); self.wfile.write(b)

    def do_GET(self):   # the API
        if self.headers.get("Authorization") != "Bearer " + TOKEN: return self.say(401, {"detail": "no"})
        now = datetime.datetime.now(datetime.timezone.utc).isoformat()
        self.say(200, dict(items=[dict(nodeId=n, lastHeartbeatAt=now, heartbeatAuthenticated=not (n == NODES[3] and Path("C:/silent").exists())) for n in NODES], observedAt=now))

    def do_POST(self):  # the login server
        self.rfile.read(int(self.headers.get("Content-Length", 0))); want = "Basic " + base64.b64encode(f"{CLIENT}:{SECRET}".encode()).decode()
        good = self.path == "/realms/saintvision/protocol/openid-connect/token" and self.headers.get("Authorization") == want
        self.say(200 if good else 401, dict(access_token=TOKEN, token_type="Bearer", expires_in=300) if good else {"error": "no"})


def certs(at):
    from cryptography import x509
    from cryptography.hazmat.primitives import hashes, serialization as ser
    from cryptography.hazmat.primitives.asymmetric import rsa
    from cryptography.x509.oid import NameOID
    now = datetime.datetime.now(datetime.timezone.utc); name = lambda s: x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, s)]); ca, key = (rsa.generate_private_key(65537, 2048) for _ in range(2))
    def make(who, k, root): return x509.CertificateBuilder().subject_name(name(who)).issuer_name(name("trial login CA")).public_key(k.public_key()).serial_number(x509.random_serial_number()).not_valid_before(now - datetime.timedelta(hours=1)).not_valid_after(now + datetime.timedelta(days=5)).add_extension(x509.BasicConstraints(root, None), True)
    top = make("trial login CA", ca, True).add_extension(x509.KeyUsage(False, False, False, False, False, True, True, False, False), True).add_extension(x509.SubjectKeyIdentifier.from_public_key(ca.public_key()), False).sign(ca, hashes.SHA256())
    leaf = make(HOST, key, False).add_extension(x509.SubjectAlternativeName([x509.DNSName(HOST)]), False).add_extension(x509.AuthorityKeyIdentifier.from_issuer_public_key(ca.public_key()), False).sign(ca, hashes.SHA256())
    (at / "ca.cer").write_bytes(top.public_bytes(ser.Encoding.PEM)); (at / "login.pem").write_bytes(leaf.public_bytes(ser.Encoding.PEM) + key.private_bytes(ser.Encoding.PEM, ser.PrivateFormat.PKCS8, ser.NoEncryption()))


def seal(text, doc):   # the same sealing as in NB-306
    from cryptography.hazmat.primitives import hashes
    from cryptography.hazmat.primitives.asymmetric import padding, rsa
    raw = base64.b64decode(text); n = int.from_bytes(raw, "big"); assert n.bit_length() == 3072 and n % 2
    body = json.dumps(doc, separators=(",", ":")).encode("ascii")
    return raw, base64.b64encode(rsa.RSAPublicNumbers(65537, n).public_key().encrypt(body, padding.OAEP(mgf=padding.MGF1(hashes.SHA256()), algorithm=hashes.SHA256(), label=None))).decode()


def secret(how, *tool):  # the window of PC5, with what a person would paste
    p = subprocess.Popen(["powershell.exe", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", *tool], stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.STDOUT); seen, rows = b"", []
    for line in p.stdout:
        seen += line
        if re.fullmatch(rb"[A-Za-z0-9+/]{64}", line.strip()): rows.append(line.strip().decode())
        if len(rows) == 8 and re.search(rb" [0-9a-f]{12}\s*$", line): break
    if len(rows) == 8:
        doc = dict(c=CLIENT, i=ISSUER, p=PROJECT, s=SECRET)
        if how == "secret": doc["s"] = "another-secret-0123456789"
        if how == "project": doc["p"] = PROJECT[:-1] + "2"
        if how == "shape": doc["i"] = "http://" + HOST
        key = "".join(rows)
        if how == "key": from cryptography.hazmat.primitives.asymmetric import rsa; key = base64.b64encode(rsa.generate_private_key(65537, 3072).public_key().public_numbers().n.to_bytes(384, "big")).decode()
        raw, out = seal(key, doc); lines = [out[i:i + 64] for i in range(0, 512, 64)]
        if how == "good": assert hashlib.sha256(raw).hexdigest()[:12].encode() in seen; lines = ["로그인 서버 " + ISSUER, *lines[:3], "", *lines[3:], "SEALED 8"]
        if how == "order": lines[1], lines[2] = lines[2], lines[1]
        if how == "short": lines = lines[:7]
        p.stdin.write(("\r\n".join(lines) + "\r\n").encode())
    p.stdin.close(); seen += p.stdout.read(); sys.stdout.buffer.write(seen); sys.exit(p.wait())


def main():
    what, rest = sys.argv[1], sys.argv[2:]
    if what == "certs": certs(Path(rest[0]))
    elif what == "api": http.server.ThreadingHTTPServer(("127.0.0.1", 8080), H).serve_forever()
    elif what == "login":
        c = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER); c.load_cert_chain(rest[0] + "/login.pem"); s = http.server.ThreadingHTTPServer((rest[1], 443), H); s.socket = c.wrap_socket(s.socket, server_side=True, do_handshake_on_connect=False); s.serve_forever()
    elif what == "secret": secret(*rest)
    elif what == "values": print(HOST, TOKEN, SECRET, ISSUER, PROJECT, *NODES)


if __name__ == "__main__": main()
