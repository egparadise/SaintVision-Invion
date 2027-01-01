"""NB-198a and NB-198b: a login server with its own TLS, then a running server that gets a fresh key bundle."""
import datetime
from http.server import BaseHTTPRequestHandler, HTTPServer
import json
import re
import ssl
import threading
import time

from cryptography import x509
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import NameOID

from common import PRIVATE, Site, note, run

NAME, API = "saintvision-control-plane", "/run/saintvision"


def login_keys(image, issue, pem, text, put, jwks):
    box = PRIVATE / "login-keys"
    box.mkdir(mode=0o700)
    key = ec.generate_private_key(ec.SECP256R1())
    day = datetime.timedelta(days=1)
    top, moment = ec.generate_private_key(ec.SECP256R1()), datetime.datetime.now(datetime.timezone.utc)
    names = [x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, n)]) for n in ("login root", "localhost")]
    made = []
    for n, (subject, own, ca) in enumerate(((names[0], top, True), (names[1], key, False))):
        made.append(x509.CertificateBuilder().subject_name(subject).issuer_name(names[0]).public_key(own.public_key()).serial_number(x509.random_serial_number())
                    .not_valid_before(moment - day).not_valid_after(moment + day).add_extension(x509.BasicConstraints(ca=ca, path_length=None), critical=True)
                    .add_extension(x509.KeyUsage(True, False, False, False, False, ca, ca, False, False), critical=True)
                    .add_extension(x509.SubjectKeyIdentifier.from_public_key(own.public_key()), critical=False)
                    .add_extension(x509.AuthorityKeyIdentifier.from_issuer_public_key(top.public_key()), critical=False)
                    .add_extension(x509.SubjectAlternativeName([x509.DNSName("localhost")]), critical=False).sign(top, hashes.SHA256()))
    root, leaf = (top, made[0]), (key, made[1])
    now = {"body": jwks(6)["keys"]}

    class Answer(BaseHTTPRequestHandler):
        def do_GET(self):
            good = self.path == "/realms/field/protocol/openid-connect/certs"
            self.send_response(200 if good else 404)
            self.end_headers()
            self.wfile.write(json.dumps(dict(keys=now["body"])).encode() if good else b"")

        def log_message(self, *a):
            pass
    server = HTTPServer(("127.0.0.1", 0), Answer)
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.load_cert_chain(put(box / "tls.pem", text(leaf[1], root[1])), put(box / "tls-key.pem", pem(leaf[0])))
    server.socket = context.wrap_socket(server.socket, server_side=True)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    issuer, ca = f"https://localhost:{server.server_port}/realms/field", put(box / "root.pem", text(root[1]))
    home = box / "config"
    home.mkdir(mode=0o700)
    short = dict(issuer=issuer, expiresAt=int(time.time()) + 3600, keys=now["body"])
    api = dict(identity=dict(tenant_id="11111111-1111-4111-8111-111111111111", issuer=issuer, audience="synthetic", client_ids=["synthetic-web"], jwks_file=API + "/jwks.json"))
    put(home / "api.json", api)
    put(home / "jwks.json", short)
    run("docker", "volume", "create", "login-keys-api")
    run("docker", "run", "--rm", "--network", "none", "--user", "0", "--mount", f"type=bind,source={home},target=/from,readonly", "--mount", "type=volume,source=login-keys-api,target=/v", image,
        "sh", "-c", "cp /from/* /v/ && chown -R 65532:65532 /v && chmod 700 /v && chmod 600 /v/*")
    run("docker", "run", "-d", "--name", NAME, "--network", "none", "--user", "65532:65532", "--mount", f"type=volume,source=login-keys-api,target={API},readonly", image, "python", "-c", "import time; time.sleep(3600)")
    inside = lambda: run("docker", "exec", NAME, "cat", API + "/jwks.json")
    at = lambda seconds: time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(time.time() + seconds))

    def get(name, sha="none", **change):
        row = {**dict(issuer=issuer, ca=ca), **change}
        return {"지금 서버 설정의 identity.issuer와 글자까지 같은 주소": row["issuer"], "로그인 서버의 TLS를 확인할 루트 공개 인증서 파일의 절대 경로": row["ca"],
                "S0에서 적은 KEYS_SHA256 64자. S0의 첫 실행이면 none": sha, "새로 만들 jwks.json의 절대 경로. root 소유 0700 폴더 안": box / name}

    def give(name, seconds=6 * 86400, folder=home):
        return {"NB-198a가 방금 만든 jwks.json의 절대 경로": box / name, "지금 서버의 설정 폴더. NB-184, NB-154, NB-185a 가운데 마지막 DIR": folder,
                "이 묶음으로 버틸 마지막 시각. 예: 2027-01-31T09:00:00Z": at(seconds)}
    with Site(pc3=True) as t:
        out = t.ok("NB-198a", get("first.json"), "LOGIN_KEYS_READY")
        sha = re.search(r"KEYS_SHA256 ([0-9a-f]{64})", out)[1]
        t.ok("NB-198a", get("second.json", sha), "LOGIN_KEYS_READY")
        t.no("another root for the login server", "NB-198a", get("x.json", ca=put(box / "other.pem", text(issue("other root")[1]))), "refused: ")
        t.no("a plain address", "NB-198a", get("x.json", issuer="http://localhost/realms/field"), "https 주소", 2)
        t.no("the same file again", "NB-198a", get("first.json"), "아직 없는 절대 경로", 2)
        assert not (box / "x.json").exists()
        before = inside()
        t.no("not long enough", "NB-198b", give("second.json", 8 * 86400), "END까지 남지 않거나")
        odd = box / "odd"
        odd.mkdir(mode=0o700)
        put(odd / "api.json", dict(api, another=1))
        put(odd / "jwks.json", short)
        t.no("another configuration folder", "NB-198b", give("second.json", folder=odd), "지금 서버의 설정과 다릅니다")
        foreign = put(box / "foreign.json", dict(short, issuer="https://other.invalid", expiresAt=int(time.time()) + 6 * 86400))
        t.no("another login server", "NB-198b", give(foreign.name, 86400), "다른 로그인 서버")
        assert inside() == before
        started = run("docker", "inspect", "--format", "{{.State.StartedAt}}", NAME)
        t.ok("NB-198b", give("second.json"), "LOGIN_KEYS_RENEWED")
        want = (box / "second.json").read_text()
        assert inside() == want.strip() and (home / "jwks.json").read_text() == want and run("docker", "inspect", "--format", "{{.State.StartedAt}}", NAME) == started
        t.ok("NB-198b", give("second.json"), "LOGIN_KEYS_RENEWED")
        # Stopped between the volume and the folder: the same values finish it.
        put(home / "jwks.json", short)
        t.ok("NB-198b", give("second.json"), "LOGIN_KEYS_RENEWED")
        assert (home / "jwks.json").read_text() == want
        now["body"] = jwks(6)["keys"]
        t.no("changed login keys", "NB-198a", get("changed.json", sha), "적어 둔 값과 다릅니다")
        assert not (box / "changed.json").exists() and (box / "changed.json.refused").exists()
        t.ok("NB-198a", get("unasked.json"), "LOGIN_KEYS_READY")
        t.no("changed keys for the running server", "NB-198b", give("unasked.json"), "지금 서버의 것과 다릅니다")
        assert inside() == want.strip()
        run("docker", "stop", "-t", "1", NAME)
        t.no("a stopped server", "NB-198b", give("second.json"), "서버가 켜져 있지 않거나")
    run("docker", "rm", "-f", NAME)
    server.shutdown()
    note("OK login keys renewed in a running server without a restart")
