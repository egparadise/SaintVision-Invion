"""NB-198a, NB-198b and the line inside the other blocks: a login server with its own TLS, then a server that reads the bundle."""
import datetime
from http.server import BaseHTTPRequestHandler, HTTPServer
import importlib.util
import json
from pathlib import Path
import re
import ssl
import subprocess
import threading
import time

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization as ser
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import NameOID

from common import PRIVATE, PY, REPO, Site, note, run

NAME, API = "saintvision-control-plane", "/run/saintvision"
TOOL = REPO / "tests/field_c19/tool_login_keys.py"
AT = "/etc/saintvision/login-keys/login_keys.py"


def put(path, raw):
    path.touch(0o600)
    path.write_bytes(raw if isinstance(raw, bytes) else json.dumps(raw).encode())
    return path


class LoginServer:
    """Discovery document and public keys over TLS, with a synthetic root. Every answer can be changed."""
    def __init__(self, box, keys):
        box.mkdir(mode=0o700, parents=True, exist_ok=True)
        day, moment = datetime.timedelta(days=1), datetime.datetime.now(datetime.timezone.utc)
        top, key = (ec.generate_private_key(ec.SECP256R1()) for _ in range(2))
        names = [x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, n)]) for n in ("login root", "localhost")]
        made = []
        for subject, own, ca in ((names[0], top, True), (names[1], key, False)):
            made.append(x509.CertificateBuilder().subject_name(subject).issuer_name(names[0]).public_key(own.public_key()).serial_number(x509.random_serial_number())
                        .not_valid_before(moment - day).not_valid_after(moment + day).add_extension(x509.BasicConstraints(ca=ca, path_length=None), critical=True)
                        .add_extension(x509.KeyUsage(True, False, False, False, False, ca, ca, False, False), critical=True)
                        .add_extension(x509.SubjectKeyIdentifier.from_public_key(own.public_key()), critical=False)
                        .add_extension(x509.AuthorityKeyIdentifier.from_issuer_public_key(top.public_key()), critical=False)
                        .add_extension(x509.SubjectAlternativeName([x509.DNSName("localhost")]), critical=False).sign(top, hashes.SHA256()))
        text = lambda *c: b"".join(x.public_bytes(ser.Encoding.PEM) for x in c)
        here = self
        here.keys, here.says, here.away = keys, {}, None

        class Answer(BaseHTTPRequestHandler):
            def do_GET(self):
                base = "/realms/field"
                body = {base + "/protocol/openid-connect/certs": dict(keys=here.keys),
                        base + "/.well-known/openid-configuration": dict(dict(issuer=here.issuer, jwks_uri=here.issuer + "/protocol/openid-connect/certs"), **here.says)}.get(self.path)
                self.send_response(302 if here.away else 200 if body else 404)
                if here.away:
                    self.send_header("Location", here.away)
                self.end_headers()
                self.wfile.write(json.dumps(body).encode() if body else b"")

            def log_message(self, *a):
                pass
        self.server = HTTPServer(("127.0.0.1", 0), Answer)
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        raw = key.private_bytes(ser.Encoding.PEM, ser.PrivateFormat.PKCS8, ser.NoEncryption())
        context.load_cert_chain(put(box / "tls.pem", text(made[1], made[0])), put(box / "tls-key.pem", raw))
        self.server.socket = context.wrap_socket(self.server.socket, server_side=True)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.issuer, self.ca = f"https://localhost:{self.server.server_port}/realms/field", put(box / "root.pem", text(made[0]))

    def pin(self, sha="none", **change):
        return {"승인된 login_keys.py를 옮긴 파일의 절대 경로": change.get("tool", TOOL), "서버 설정의 identity.issuer와 글자까지 같은 주소": change.get("issuer", self.issuer),
                "로그인 서버의 TLS를 확인할 루트 공개 인증서 파일의 절대 경로": change.get("ca", self.ca), "처음에는 none. 대조한 뒤에는 KEYS_SHA256 64자": sha}

    def pinned(self, t):
        out = t.ok("NB-198a", self.pin(), "아직 고정하지 않았습니다")
        t.ok("NB-198a", self.pin(re.search(r"KEYS_SHA256 ([0-9a-f]{64})", out)[1]), "LOGIN_KEYS_PINNED")


def step(name, hours, out="none"):
    return {"fetch, need, check 가운데 하나": name, "필요한 시간. fetch면 166, 되살릴 때는 72, S16 전이면 48": hours, "fetch면 새로 만들 jwks.json의 절대 경로. 나머지는 none": out}


def into(volume, image, folder):
    run("docker", "run", "--rm", "--network", "none", "--user", "0", "--mount", f"type=bind,source={folder},target=/from,readonly", "--mount", f"type=volume,source={volume},target=/v", "--entrypoint", "sh", image,
        "-c", "cp /from/* /v/ && chown -R 65532:65532 /v && chmod 700 /v && chmod 600 /v/*")


SEE = """import json
from inv.identity import AccessTokens
i = json.load(open("/run/saintvision/api.json"))["identity"]
AccessTokens(**{k: i[k] for k in ("tenant_id", "issuer", "audience", "client_ids", "jwks_file")})"""


def cut(holds, bundle, inside):
    """The writer fails or runs out of time before, after and besides the rename; the file decides what is reported."""
    spec = importlib.util.spec_from_file_location("login_tool", AT)
    tool = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(tool)
    new = (json.dumps(bundle(160), sort_keys=True) + "\n").encode()
    late = subprocess.TimeoutExpired("docker", 60)
    for when, wanted in (("before", "앞의 묶음은 그대로입니다"), ("after", None), ("other", "앞의 것도 새것도 아닙니다")):
        holds(20)
        server = tool.Server()
        old, real = server.read(server.file), server.put

        def put_and_fail(raw, mark):
            if when != "before":
                real(raw if when == "after" else (json.dumps(bundle(30)) + "\n").encode(), mark)
            raise late
        server.put = put_and_fail
        try:
            server.publish(old, new)
            said = None
        except tool.Stop as error:
            said = str(error)
        assert (said is None) if wanted is None else wanted in said, (when, said)
        assert server.read(server.file) == (new if when == "after" else old) or when == "other"
    note("OK a cut before, after and besides the rename")
    # A container that only has the same name, or the label of another call, is never removed.
    hold = ("--network", "none", "--entrypoint", "sleep", server.image, "600")
    others = [run("docker", "run", "-d", "--name", tool.WRITER, *hold), run("docker", "create", "--label", tool.WRITER + "=" + "0" * 32, *hold)]
    alive = lambda cid: not subprocess.run(["docker", "inspect", cid], capture_output=True, stdin=subprocess.DEVNULL).returncode
    plain, real = tool.subprocess, tool.Server.put
    told = []

    def stuck(self, raw, mark):
        """The client gives up while the writer itself still runs and has written nothing."""
        told.append(mark)
        told.append(run("docker", "run", "-d", "--label", tool.WRITER + "=" + mark, *hold))
        raise late

    def publish(raw):
        server = tool.Server()
        try:
            server.publish(server.read(server.file), raw)
        except tool.Stop as error:
            return str(error)
    old = holds(20)
    tool.Server.put = stuck
    said = publish(new)
    assert "앞의 묶음은 그대로입니다" in said and not alive(told[1]) and all(map(alive, others)), said
    note("OK only this call's own writer was removed; the same name and another call's label stayed")

    class Broken:
        """docker rm fails, everything else is real."""
        DEVNULL, TimeoutExpired = plain.DEVNULL, plain.TimeoutExpired

        @staticmethod
        def run(args, **kw):
            return plain.CompletedProcess(args, 1, b"", b"") if args[:2] == ["docker", "rm"] else plain.run(args, **kw)
    told.clear()
    tool.subprocess = Broken
    try:
        said = publish(new)
        assert "미확인입니다" in said and "그대로" not in said and alive(told[1]) and inside().encode().strip() == old.encode().strip(), said
        # The writer of that call still runs: the next use waits for it instead of writing beside it.
        tool.Server.put = real
        said = publish(new)
        assert "아직 돌고 있습니다" in said and alive(told[1]), said
    finally:
        tool.subprocess, tool.Server.put = plain, real
    note("OK a writer that cannot be removed leaves the result unconfirmed, and nothing is written beside it")
    run("docker", "rm", "-f", told[1])
    assert publish(new) is None and all(map(alive, others))
    run("docker", "rm", "-f", *others)


def login_keys(image, issue, pem, text, _put, jwks):
    box = PRIVATE / "login-keys"
    login = LoginServer(box, jwks(6)["keys"])
    first = login.keys
    home = box / "config"
    home.mkdir(mode=0o700)
    bundle = lambda hours, **change: dict(dict(issuer=login.issuer, expiresAt=int(time.time() + hours * 3600), keys=first), **change)
    api = dict(identity=dict(tenant_id="11111111-1111-4111-8111-111111111111", issuer=login.issuer, audience="synthetic", client_ids=["synthetic-web"], jwks_file=API + "/jwks.json"))

    def holds(hours, **change):
        put(home / "api.json", api)
        put(home / "jwks.json", bundle(hours, **change))
        into("login-keys-api", image, home)
        return inside()
    inside = lambda: run("docker", "run", "--rm", "--network", "none", "--mount", "type=volume,source=login-keys-api,target=/v,readonly", "--user", "65532", "--entrypoint", "cat", image, "/v/jwks.json")
    accepted = lambda: not subprocess.run(["docker", "exec", NAME, "python", "-c", SEE], capture_output=True, stdin=subprocess.DEVNULL, timeout=60).returncode
    run("docker", "volume", "create", "login-keys-api")
    with Site(pc3=True) as t:
        t.no("nothing pinned yet", "NB-198b", step("need", 72), "NB-198a부터 봅니다", 2)
        other = put(box / "other.py", b"print('x')\n")
        t.no("another tool", "NB-198a", login.pin(tool=other), "승인된 파일이 아닙니다", 2)
        t.no("another root for the login server", "NB-198a", login.pin(ca=put(box / "other.pem", text(issue("other root")[1]))), "고정한 인증서로 확인하지 못했습니다")
        t.no("a plain address", "NB-198a", login.pin(issuer=login.issuer.replace("https", "http")), "https 주소")
        t.no("a key set nobody compared", "NB-198a", login.pin("0" * 64), "고정하지 않았습니다")
        login.pinned(t)
        # S4: a new bundle in a new file.
        t.ok("NB-198b", step("fetch", 166, box / "jwks.json"), "LOGIN_KEYS_READY")
        t.no("the same file again", "NB-198b", step("fetch", 166, box / "jwks.json"), "이미 있습니다")
        # A server that reads the volume.
        holds(1)
        run("docker", "run", "-d", "--name", NAME, "--network", "none", "--user", "65532:65532", "--mount", f"type=volume,source=login-keys-api,target={API},readonly", "--entrypoint", "python", image, "-c", "import time; time.sleep(3600)")
        started = run("docker", "inspect", "--format", "{{.State.StartedAt}}", NAME)
        before = inside()
        t.no("too short for the long observation", "NB-198b", step("check", 48), "시작하지 않습니다")
        login.says = dict(issuer="https://other.invalid/realms/field")
        t.no("the server names another issuer", "NB-198b", step("need", 72), "주소나 발급자가 승인한 것과 다릅니다")
        login.says = dict(jwks_uri="https://other.invalid/certs")
        t.no("the server names another key address", "NB-198b", step("need", 72), "주소나 발급자가 승인한 것과 다릅니다")
        login.says, login.away = {}, "https://other.invalid/"
        t.no("the server sends elsewhere", "NB-198b", step("need", 72), "다른 주소로 보냈습니다")
        login.away, login.keys = None, jwks(6)["keys"]
        t.no("changed login keys", "NB-198b", step("need", 72), "승인한 것과 다릅니다")
        login.keys = first
        assert inside() == before
        # Enough: nothing changes. Too short: replaced without a restart.
        kept = holds(100)
        out = t.ok("NB-198b", step("need", 72), "LOGIN_KEYS_ENOUGH")
        assert inside() == kept and "RENEWED" not in out
        t.ok("NB-198b", step("check", 48), "LOGIN_KEYS_ENOUGH")
        t.ok("NB-198b", step("need", 144), "LOGIN_KEYS_RENEWED")
        full = inside()
        assert full != kept and accepted() and run("docker", "inspect", "--format", "{{.State.StartedAt}}", NAME) == started
        t.ok("NB-198b", step("need", 144), "LOGIN_KEYS_ENOUGH")
        assert inside() == full
        # Cut while writing: the half-written draft lies beside the old file, which still works; the next use finishes.
        holds(20)
        run("docker", "run", "--rm", "--network", "none", "--user", "65532", "--mount", "type=volume,source=login-keys-api,target=/v", "--entrypoint", "sh", image, "-c", "printf '{' > /v/jwks.json.new")
        assert accepted()
        t.ok("NB-198b", step("need", 72), "LOGIN_KEYS_RENEWED")
        assert accepted()
        # Expired: the server's verifier refuses it, and one block brings it back.
        holds(-1)
        assert not accepted()
        t.no("expired before the observation", "NB-198b", step("check", 48), "시작하지 않습니다")
        t.ok("NB-198b", step("need", 72), "서버는 다시 켜지 않았습니다")
        assert accepted()
        holds(-1)
        run("docker", "stop", "-t", "1", NAME)
        t.ok("NB-198b", step("need", 72), "서버는 꺼져 있습니다")
        run("docker", "start", NAME)
        assert accepted()
        # Longer than seven days is never accepted, however much time it leaves.
        old = holds(200)
        t.no("longer than seven days", "NB-198b", step("check", 48), "7일을 넘습니다")
        t.no("longer than seven days", "NB-198b", step("need", 72), "7일을 넘습니다")
        assert inside() == old
        # A bundle the server's verifier cannot use never takes the place of the old one.
        held = api["identity"]["client_ids"]
        api["identity"]["client_ids"] = []
        old = holds(20)
        t.no("refused by the verifier", "NB-198b", step("need", 72), "앞의 묶음은 그대로입니다")
        assert inside() == old
        api["identity"]["client_ids"] = held
        cut(holds, bundle, inside)
        # Cut between the two files of the pin: everything stops, the running bundle stays, the same block repairs it.
        old = holds(100)
        put(Path("/etc/saintvision/login-keys/ca.pem"), (box / "other.pem").read_bytes())
        t.no("a pin cut in the middle", "NB-198b", step("need", 72), "NB-198a를 처음부터 다시")
        assert inside() == old
        login.pinned(t)
        t.ok("NB-198b", step("need", 72), "LOGIN_KEYS_ENOUGH")
        old = holds(1, issuer="https://other.invalid/realms/field")
        t.no("a bundle of another login server", "NB-198b", step("need", 72), "발급자가 승인한 로그인 서버와 다릅니다")
        assert inside() == old
        # The rule for a configuration folder, as NB-154 and NB-185a use it.
        folder = put(box / "config/jwks.json", bundle(100))
        ask = lambda: subprocess.run([PY, "-I", "-B", AT, str(REPO), "file", "72", str(folder)], capture_output=True, text=True, stdin=subprocess.DEVNULL)
        raw = folder.read_bytes()
        assert "ENOUGH" in ask().stdout and folder.read_bytes() == raw
        put(folder, bundle(200))
        raw, got = folder.read_bytes(), ask()
        assert got.returncode and "7일을 넘습니다" in got.stderr and folder.read_bytes() == raw
        put(folder, bundle(-5))
        got = ask()
        assert "LOGIN_KEYS_READY" in got.stdout and json.loads(folder.read_bytes())["expiresAt"] > time.time() + 6.9 * 86400, got.stderr[-300:]
    run("docker", "rm", "-f", NAME)
    login.server.shutdown()
    note("OK login keys replaced only when too short, without a restart, and brought back after the end")
