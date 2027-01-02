"""NB-188a, b and c around the real server, storage, gateway and timers, up to a real upload and back again."""
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import shlex
import shutil
import socket
import ssl
import subprocess
import threading
import time
import urllib.error
import urllib.request

from cryptography import x509
from cryptography.hazmat.primitives import serialization as ser
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from cryptography.x509.oid import ExtendedKeyUsageOID, NameOID
import datetime
from psycopg.conninfo import conninfo_to_dict, make_conninfo
import psycopg
import pytest
from sqlalchemy import text as sql
from sqlalchemy.engine import make_url

from common import PRIVATE, PY, REPO, Site, block, note, run
from jwt_support import jwt_fixture
from login_keys import LoginServer
from newdata import MINIO, NGINX, OUT, PROJECT
import test_model_deployment_real_pg as deployment
from test_model_deployment_real_pg import kernel_dsn  # noqa: F401
from test_model_release_real_pg import _seed

API, WORK, DATA, SHARED = "/run/saintvision", "/run/saintvision-worker", "/var/lib/saintvision/", Path("/etc/saintvision/upload")
IMAGE, HOST = "founding-api:trial", "saintvision-postgres"
NOW = datetime.datetime.now(datetime.timezone.utc)
KST = datetime.timezone(datetime.timedelta(hours=9))


def put(path, raw, mode=0o600):
    path.write_bytes(raw if isinstance(raw, bytes) else json.dumps(raw).encode())
    path.chmod(mode)
    return path


def pem(key):
    return key.private_bytes(ser.Encoding.PEM, ser.PrivateFormat.PKCS8, ser.NoEncryption())


def issue(name, parent=None, days=40, key=None):
    key = key or ec.generate_private_key(ec.SECP256R1())
    subject = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, name)])
    made = (x509.CertificateBuilder().subject_name(subject).issuer_name(parent[1].subject if parent else subject).public_key(key.public_key())
            .serial_number(x509.random_serial_number()).not_valid_before(NOW - datetime.timedelta(hours=1)).not_valid_after(NOW + datetime.timedelta(days=days))
            .add_extension(x509.BasicConstraints(ca=parent is None, path_length=None), critical=True))
    if parent:
        made = (made.add_extension(x509.SubjectAlternativeName([x509.DNSName(name)]), critical=False)
                .add_extension(x509.ExtendedKeyUsage([ExtendedKeyUsageOID.SERVER_AUTH]), critical=False))
    signer = parent[0] if parent else key
    return key, made.sign(signer, None if isinstance(signer, Ed25519PrivateKey) else __import__("cryptography.hazmat.primitives.hashes", fromlist=["SHA256"]).SHA256())


def crt(*rows):
    return b"".join(row[1].public_bytes(ser.Encoding.PEM) for row in rows)


def compose(env, *args):
    """The operator's own way: the environment file is sourced, then the product's compose files."""
    more = ["-f", "deploy/release/pc3-upload-client.compose.yml"] if "INV_UPLOAD_TLS=1" in env.read_text() else []
    done = subprocess.run(["bash", "-c", 'set -a; . "$1"; set +a; shift; exec docker compose -p ' + PROJECT + ' -f docker-compose.prod.yml "$@"', "x", env, *more, *args],
                          cwd=REPO, capture_output=True, timeout=180, stdin=subprocess.DEVNULL)
    assert not done.returncode, "compose " + args[0] + " " + re.sub(r"[0-9a-f]{16,}", "<hex>", done.stderr.decode())[-300:]


WHY = r"""
import inspect, traceback, inv.app as app
def told(at, error):
    print("WHY", at, type(error).__name__, str(getattr(error, "code", "")), str(error)[:200].replace("\n", " "), *[f"{f.filename.rsplit('/', 1)[-1]}:{f.lineno}" for f in traceback.extract_tb(error.__traceback__)][-5:])
text = inspect.getsource(app.create_configured_app)
cut = "    except Exception:\n        raise RuntimeError("
assert text.count(cut) == 1
exec(text.replace(cut, "    except ZeroDivisionError:\n        raise RuntimeError("), vars(app))
try:
    made = app.create_configured_app()
    print("WHY the application was made")
    from fastapi.testclient import TestClient
    print("WHY readyz", TestClient(made).get("/readyz").text[:300])
except BaseException as error:
    told("start", error)
"""


def explain(env):
    """The product hides the cause of a refused configuration; say here where it stopped. Synthetic values only."""
    note("SERVER", run("docker", "inspect", "--format", "{{.State.Status}} {{.RestartCount}} {{.State.ExitCode}}", "saintvision-control-plane"))
    try:
        with urllib.request.urlopen("http://127.0.0.1:8080/readyz", timeout=5) as answer:
            note("READYZ", answer.status)
    except urllib.error.HTTPError as error:
        note("READYZ", error.code, error.read()[:300].decode("utf-8", "replace"))
    except OSError as error:
        note("READYZ", type(error).__name__)
    log = subprocess.run(["docker", "logs", "--tail", "80", "saintvision-control-plane"], capture_output=True, text=True)
    note("LOG", re.findall(r"(?m)^[A-Za-z_.]*(?:Error|Exception)[^\n]{0,160}", log.stdout + log.stderr)[-4:])
    done = subprocess.run(["bash", "-c", 'set -a; . "$1"; set +a; exec docker compose -p ' + PROJECT + ' -f docker-compose.prod.yml run --rm --no-deps -T --pull never control-plane python -B -', "x", env],
                          cwd=REPO, input=WHY, capture_output=True, text=True, timeout=90)
    note("WHY", done.returncode, *re.findall(r"(?m)^WHY .*", done.stdout), re.findall(r"(?m)^[A-Za-z_.]*(?:Error|Exception)[^\n]{0,160}", done.stderr)[-2:])


NAME, WORDS, HOME_CA = "storage.sv.internal", "correct horse battery staple", Path("/etc/saintvision/storage-ca")
BUCKET, BOX = "saintvision-objects", PRIVATE / "journey"


def mc(lines, feed=""):
    """The storage administrator, inside the storage container."""
    run("docker", "cp", REPO / "deploy/intranet/storage/pitr-policy.json", "saintvision-minio:/tmp/pitr.json")
    done = subprocess.run(["docker", "exec", "-i", "saintvision-minio", "sh", "-ec", 'export MC_HOST_local="http://$MINIO_ROOT_USER:$MINIO_ROOT_PASSWORD@127.0.0.1:9000"\n' + lines],
                          input=feed, text=True, capture_output=True, timeout=60)
    assert not done.returncode, "mc " + done.stderr[-200:]
    return done.stdout


SHIM = r"""#!/bin/bash
# In front of docker on this disposable machine only. Writes names of inherited secrets, never values, and breaks a renewal on request.
if [ -e /run/nb188-watch ]; then compgen -e | grep -E '^(MINIO_ROOT_|POSTGRES_|INV_)' | sed "s/^/$1 $2 /" >>/run/nb188-inherited; fi
fault="$(cat /run/nb188-fault 2>/dev/null)"
case "$fault:$*" in
  late:"ps -aq "*) echo late2 >/run/nb188-fault;;
  late2:"ps -aq "*) rm /run/nb188-fault; /usr/bin/docker run -d --label com.docker.compose.project=sv-upload-tls --network none --entrypoint sleep @NGINX@ 900 >/dev/null;;
  first:*" nginx -t") rm /run/nb188-fault; exit 1;;
  mismatch:*" nginx -s reload") /usr/bin/docker "$@"; sleep 2; echo deny >/run/nb188-fault; exit 1;;
  deny:*" nginx -"*) exit 1;;
  kill:*" nginx -s reload") rm /run/nb188-fault; /usr/bin/docker "$@"; code=$?; pkill -9 -f -- '-I -B - rotate'; exit $code;;
esac
exec /usr/bin/docker "$@"
"""
WATCH, LEAKED, FAULT = Path("/run/nb188-watch"), Path("/run/nb188-inherited"), Path("/run/nb188-fault")


class Loop:
    """A storage client that never stops while the blocks run."""
    def __init__(self, label, endpoint, bucket, prefix, account, trust=None):
        self.label, self.stop = label, BOX / (label + ".stop")
        env = dict(PATH=os.environ["PATH"], PYTHONPATH=str(REPO / "services/control-plane/src"), **({"SSL_CERT_FILE": str(trust)} if trust else {}))
        self.child = subprocess.Popen([PY, "-B", Path(__file__).with_name("loop.py"), endpoint, bucket, prefix, self.stop], env=env, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
        self.child.stdin.write(("\n".join(account) + "\n").encode())
        self.child.stdin.close()

    def end(self):
        self.stop.touch()
        seen = json.loads(self.child.stdout.read())
        self.child.wait(20)
        note("LOOP", self.label, json.dumps(seen))
        assert seen["done"] > 20 and not seen["errors"], self.label


def forced(tag, san):
    """A certificate the block would never sign, made with the real CA key."""
    at = BOX / ("forced-" + tag)
    at.mkdir(mode=0o700)
    (at / "e").write_text(f"basicConstraints=critical,CA:FALSE\nkeyUsage=critical,digitalSignature\nextendedKeyUsage=serverAuth\nsubjectAltName={san}\nsubjectKeyIdentifier=hash\nauthorityKeyIdentifier=keyid:always\n")
    run("openssl", "req", "-new", "-newkey", "ec", "-pkeyopt", "ec_paramgen_curve:P-256", "-nodes", "-subj", "/CN=forced", "-keyout", at / "key.pem", "-out", at / "r.csr")
    run("openssl", "x509", "-req", "-sha256", "-days", "5", "-in", at / "r.csr", "-CA", HOME_CA / "ca.pem", "-CAkey", HOME_CA / "ca-key.pem", "-passin", "pass:" + WORDS,
        "-set_serial", "7", "-extfile", at / "e", "-out", at / "c.pem")
    return at / "c.pem", at / "key.pem"


def go_client(cert, key, host, ca):
    """What the product's mc says about a server with this certificate: the x509 reason, or empty when TLS was accepted."""
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.load_cert_chain(cert, key)
    door, over, good = socket.create_server(("127.0.0.1", 9555)), threading.Event(), []

    def serve():
        door.settimeout(0.5)
        while not over.is_set():
            try:
                raw, _ = door.accept()
                raw.settimeout(3)
                with context.wrap_socket(raw, server_side=True) as s:
                    if s.recv(4096):
                        good.append(1)
                        s.sendall(b"HTTP/1.1 403 Forbidden\r\nContent-Length: 0\r\nConnection: close\r\n\r\n")
            except OSError:
                pass
    thread = threading.Thread(target=serve)
    thread.start()
    try:
        done = subprocess.run(["docker", "run", "--pull=never", "--rm", "--network", "host", "--add-host", host + ":127.0.0.1", "--mount", f"type=bind,src={ca},dst=/root/.mc/certs/CAs/storage.crt,readonly",
                               "--env", "SSL_CERT_FILE=/root/.mc/certs/CAs/storage.crt", "--env", f"MC_HOST_x=https://synthetic:synthetic-pass@{host}:9555", "--entrypoint", "mc",
                               MINIO, "--json", "ls", "x/synthetic"], capture_output=True, text=True, timeout=60, stdin=subprocess.DEVNULL)
    except subprocess.TimeoutExpired:
        done = subprocess.CompletedProcess([], 1, "timeout", "")
    finally:
        over.set()
        thread.join()
        door.close()
    seen = re.search(r"(x509: [^\"\\]{0,160}|tls: [^\"\\]{0,120})", done.stdout + done.stderr)
    return bool(good), seen[1] if seen else done.stdout[-160:]


@pytest.mark.postgres
def test_storage(owner_engine, app_engine, kernel_dsn, two_tenants, frozen_now, tmp_path, database_url, monkeypatch):  # noqa: F811
    try:
        journey(owner_engine, app_engine, kernel_dsn, two_tenants, frozen_now, tmp_path, database_url, monkeypatch)
    except BaseException as error:
        places = [f"{Path(f.filename).name}:{f.lineno}" for f in __import__("traceback").extract_tb(error.__traceback__)][-4:]
        note("FAIL", type(error).__name__, *places, re.sub(r"(password|secret)\S*", "<hidden>", str(error))[:400])
        raise
    finally:
        Path("/usr/local/bin/docker").unlink(missing_ok=True)
        for stop in ("pitr", "gateway"):
            (BOX / (stop + ".stop")).touch()
        subprocess.run(["systemctl", "disable", "--now", "sv-upload-writer.timer", "sv-upload-maintain.timer"], capture_output=True)
        subprocess.run(["docker", "rm", "-f", "saintvision-control-plane", "saintvision-worker"], capture_output=True)


def journey(owner_engine, app_engine, kernel_dsn, two_tenants, frozen_now, tmp_path, database_url, monkeypatch):  # noqa: F811
    tenant, epoch = str(two_tenants[0]), str(__import__("uuid").uuid4())
    login = LoginServer(PRIVATE / "login-server", [])
    jwt = jwt_fixture(tmp_path, tenant, issuer=login.issuer)
    login.keys = json.loads(Path(jwt.path).read_bytes())["keys"]
    monkeypatch.setattr(deployment, "_subject", jwt.subject)
    with owner_engine.begin() as c:
        seed = _seed(c, tenant_id=two_tenants[0], now=frozen_now, project_code="uploads")
        actors = deployment._quorum(c, two_tenants[0], seed, epoch)
    project = seed["project_id"]
    BOX.mkdir(mode=0o700, parents=True)
    box = PRIVATE / "uploads"
    box.mkdir(mode=0o700, parents=True)
    image = run("docker", "image", "inspect", "--format", "{{.Id}}", IMAGE)
    inside = make_conninfo(**{**conninfo_to_dict(kernel_dsn), "host": HOST, "port": "5432"})
    owner = make_conninfo(**{k: v for k, v in dict(host="127.0.0.1", port=5432, dbname=make_url(database_url).database, user=make_url(database_url).username,
                                                   password=make_url(database_url).password).items()})
    business = app_engine.url.set(host=HOST, port=5432).render_as_string(hide_password=False)
    base = dict(line.split("=", 1) for line in (OUT / "server.env").read_text().splitlines())
    root = (base["MINIO_ROOT_USER"], base["MINIO_ROOT_PASSWORD"])
    # The server as S4 and S13 leave it: five nodes, uploads off, storage over the private network.
    source = box / "now"
    source.mkdir(mode=0o700)
    chain = issue("synthetic root")
    leaf = issue("server", chain)
    for tag in ("api", "worker"):
        for kind, raw in (("ca", crt(chain)), ("cert", crt(leaf)), ("key", pem(leaf[0]))):
            put(source / f"{tag}-{kind}.pem", raw)
    for name in ("signer.pem", "renewal-key.pem"):
        put(source / name, pem(Ed25519PrivateKey.generate()))
    put(source / "jwks.json", jwt.bundle)
    put(source / "object-store.json", dict(accessKeyId=root[0], secretAccessKey=root[1]))
    profile = json.loads((REPO / "deploy/release/training-profile.example.json").read_bytes())
    profile["images"] = ["sha256:" + "c" * 64]

    def tls(at, tag):
        return dict(ca_file=f"{at}/{tag}-ca.pem", certificate_file=f"{at}/{tag}-cert.pem", key_file=f"{at}/{tag}-key.pem")
    nodes = [dict(nodeId="nod_" + str(n) * 26, resources={k: "res_" + str(n) * 25 + d for k, d in (("cpu", "0"), ("memory", "1"))}, policyVersion="policy-v1", profile=profile,
                  signingKeyFile=API + "/signer.pem", workingRoot=DATA + "working", tls=tls(API, "api")) for n in range(1, 6)]
    api = dict(identity=dict(tenant_id=tenant, issuer=jwt.issuer, audience=jwt.audience, client_ids=["synthetic-web"], jwks_file=API + "/jwks.json"), allowedOrigins=["https://web.invalid"], business=True,
               workspace=dict(nodes[0], snapshotObjectRoot=DATA + "objects", restoreRoot=DATA + "restore", destinations=nodes[1:]),
               configurationReadiness=dict(objectStore=dict(providerId="s3-compatible-v1", endpoint="http://minio:9000", bucket="saintvision-objects", region="us-east-1",
                                                            credentialFile=API + "/object-store.json", prefix="saintvision/product")))
    put(source / "api.json", api)
    put(source / "worker.json", dict(tenantId=tenant, tls=tls(WORK, "worker"), renewal=dict(keyFiles=[WORK + "/renewal-key.pem"], policyVersions=["policy-v1"], profileVersions=[profile["version"]])))
    dsn = put(box / "runtime.dsn", inside.encode())
    done = subprocess.run([PY, "-B", REPO / "tools/prepare_server_config.py", "--directory", source, "--volume", "now-api", "--worker-volume", "now-worker", "--image", image, "--observer-dsn-file", dsn],
                          capture_output=True, timeout=240, stdin=subprocess.DEVNULL)
    assert not done.returncode, done.stderr.decode()[-300:]
    env = dict(base, INV_RUNTIME_DSN=inside, INV_BUSINESS_DSN=business, INV_RECOVERY_EPOCH=epoch, INV_CONFIG_VOLUME="now-api", INV_WORKER_CONFIG_VOLUME="now-worker")
    now = put(box / "now.env", "".join(f"{k}={shlex.quote(v)}\n" for k, v in env.items()).encode())
    run("bash", REPO / "deploy/release/prepare-workspace-data.sh")

    def serve(file):
        compose(file, "up", "-d", "--no-build", "--pull", "never", "control-plane", "worker")
        for _ in range(60):
            try:
                seen = call("GET", f"/v1/projects/{project}/runs", actors[0])
                if seen[0] == 200:
                    return
            except OSError as error:
                seen = type(error).__name__
            time.sleep(1)
        state = run("docker", "inspect", "--format", "{{.State.Status}} {{.RestartCount}} {{.State.ExitCode}}", "saintvision-control-plane")
        log = subprocess.run(["docker", "logs", "--tail", "60", "saintvision-control-plane"], capture_output=True, text=True)
        where = re.findall(r'File "[^"]*/([^"/]+)", line (\d+), in (\w+)|^([A-Za-z_.]*(?:Error|Exception)[^\n]{0,160})', log.stdout + log.stderr, re.M)[-6:]
        note("SERVER", str(seen)[:300], state, where)
        raise AssertionError("the server did not answer")

    def call(method, path, who, body=None, key=None, kind="application/json"):
        raw = body if isinstance(body, bytes) or body is None else json.dumps(body).encode()
        headers = {"Authorization": "Bearer " + jwt.token(who), "Content-Type": kind, **({"Idempotency-Key": key} if key else {})}
        try:
            with urllib.request.urlopen(urllib.request.Request("http://127.0.0.1:8080" + path, data=raw, method=method, headers=headers), timeout=30) as answer:
                got = answer.read()
                return answer.status, json.loads(got) if "json" in answer.headers.get("Content-Type", "") else got
        except urllib.error.HTTPError as error:
            return error.code, error.read()[:300].decode("utf-8", "replace")
    with owner_engine.begin() as c:
        c.execute(sql("INSERT INTO inv.storage_budgets(tenant_id,project_id,quota_bytes) VALUES(:t,:p,:q) ON CONFLICT(tenant_id,project_id) DO UPDATE SET quota_bytes=:q"), dict(t=tenant, p=project, q=1 << 28))
    # First the site as it will be: a new empty storage, no server of ours yet, the old one under another name.
    old_api = run("docker", "run", "-d", "--name", "old-server", "--network", "none", "--entrypoint", "sleep", IMAGE, "900")
    with Site(pc3=True, hide=[root[1]]) as t:
        only, step = {"저장소를 켤 때 쓴 환경 파일의 절대 경로": OUT / "server.env"}, "check, apply, undo 가운데 하나"
        gone = {"check, request, apply, rotate, undo 가운데 하나": "check", "관문 키와 요청서를 둘 새 폴더의 절대 경로. 예: /etc/saintvision/gateway-20270102": "/none", **only,
                "승인된 backend 이미지의 sha256: ID": image, "PC2에서 가져온 fullchain.pem의 절대 경로": "/none", "PC2에서 가져온 ca.pem의 절대 경로": "/none",
                "PC2 화면에서 읽은 CERT_SHA256": "0" * 64, "PC2 화면에서 읽은 CA_SHA256": "0" * 64}
        t.no("new storage, no account yet", "NB-188c", gone, "GAP 쓰기 계정이 없음", 3)
        out = t.ok("NB-188a", {step: "check", **only}, "STORAGE_ACCOUNT_USABLE")
        assert "ACCOUNT_NOW new bucket no policy no pitr no server none" in out and not SHARED.exists()
        t.ok("NB-188a", {step: "apply", **only}, "STORAGE_ACCOUNT_READY new")
        t.ok("NB-188a", {step: "apply", **only}, "STORAGE_ACCOUNT_READY same")
        t.ok("NB-188c", gone, "GATEWAY_USABLE 관문은 아직 돌지 않음")
        store = OUT / "server.env"
        # The old tenant comes with the moved database (NB-229); without it the API refuses to start.
        with psycopg.connect(make_conninfo(host="127.0.0.1", port=5432, dbname="saintvision", user="postgres", password=base["POSTGRES_PASSWORD"])) as c:
            c.execute("INSERT INTO public.tenants(tenant_id,slug,display_name) VALUES(%s,'moved','Moved')", (tenant,))
            c.execute("INSERT INTO inv.tenants VALUES(%s,'moved') ON CONFLICT DO NOTHING", (tenant,))
            assert c.execute("SELECT kill_switch FROM inv.tenant_controls WHERE tenant_id=%s", (tenant,)).fetchone() == (False,)
        given = PRIVATE / "given"
        given.mkdir(mode=0o700)
        put(given / "api.json", dict(identity=dict(tenant_id=tenant, issuer=jwt.issuer, audience="sv-api", client_ids=["sv-portal"], jwks_file="/old/jwks.json"), allowedOrigins=["https://web.invalid"], business=True,
                                     workspace=dict(old="never taken over")))
        put(given / "jwks.json", dict(jwt.bundle, expiresAt=int(time.time()) + 3 * 86400))
        for name, raw in (("ca.pem", crt(chain)), ("CP.pem", crt(leaf)), ("key.pem", pem(leaf[0])), ("product.pem", pem(Ed25519PrivateKey.generate()))):
            put(given / name, raw)
        made = {"옛 API가 쓰던 api.json의 PC3 절대 경로": given / "api.json", "NB-231이 만든 server.env의 절대 경로": store, "승인된 backend 이미지의 sha256: ID": image,
                "포털 주소. https:// 로 시작하고 끝에 /가 없음": "https://127.0.0.1:18443", "허가를 갱신할 승인된 정책 이름": "policy-v1", "허가를 갱신할 승인된 실행 프로필 이름": profile["version"],
                "start. 파일 올리기를 켜지 않기로 정했을 때만 local": "start", "start이면 /etc/saintvision/upload/object-store.json. local이면 none": SHARED / "object-store.json",
                "S3의 루트 공개 인증서 파일": given / "ca.pem", "S3의 임시 서버 인증서 파일. 발급 CA 인증서가 이어져 있음": given / "CP.pem",
                "발급할 때 PC2 화면에서 적은 CP.pem의 SHA-256 64자. NB-229d와 같은 값": sha256((given / "CP.pem").read_bytes()).hexdigest(), "S3에서 만든 서버 개인키 파일": given / "key.pem",
                "NB-145의 product.pem 절대 경로": given / "product.pem", "새로 받아 대조한 로그인 공개키 묶음 jwks.json": given / "jwks.json", "새로 만들 S4 설정 폴더의 절대 경로. 부모는 root 소유 0700": PRIVATE / "s4"}
        admin = put(given / "admin.json", dict(accessKeyId=root[0], secretAccessKey=root[1]))
        t.no("the administrator as the server's account", "NB-232", {**made, "start이면 /etc/saintvision/upload/object-store.json. local이면 none": admin}, "관리자 계정입니다")
        assert not (PRIVATE / "s4").exists() and not run("docker", "volume", "ls", "-q", "--filter", "name=^first-api$")
        t.ok("NB-232", made, "S4_CONFIG_READY first-api first-worker", limit=240)
        kept_in = b"".join(p.read_bytes() for p in (PRIVATE / "s4").iterdir())
        assert not any(v.encode() in kept_in for v in root) and (PRIVATE / "s4/object-store.json").read_bytes() == (SHARED / "object-store.json").read_bytes()
        # Only the API, as S4 starts it: no worker and no observer exists yet.
        compose(store, "up", "-d", "--no-build", "--pull", "never", "--no-deps", "control-plane")
        for _ in range(60):
            try:
                with urllib.request.urlopen("http://127.0.0.1:8080/readyz", timeout=5) as answer:
                    assert json.loads(answer.read())["status"] == "ready"
                    break
            except OSError:
                time.sleep(1)
        else:
            explain(store)
            raise AssertionError("the first server is not ready")
        assert not run("docker", "ps", "-aq", "--filter", "name=^/saintvision-worker$", "--filter", "name=^/saintvision-observer$")
        t.no("a server exists", "NB-232", {**made, "새로 만들 S4 설정 폴더의 절대 경로. 부모는 root 소유 0700": PRIVATE / "s4b"}, "이미 있는 볼륨입니다", 2)
        out = t.ok("NB-188a", {step: "check", **only}, "STORAGE_ACCOUNT_USABLE")
        assert "ACCOUNT_NOW same bucket yes policy yes" in out, out[-300:]
        t.ok("NB-188c", gone, "GATEWAY_USABLE 관문은 아직 돌지 않음")
        t.no("the first server uses it", "NB-188a", {step: "undo", **only}, "서버 설정이 이 계정을 씁니다", 3)
        run("docker", "rm", "-f", "saintvision-control-plane")
        t.ok("NB-188a", {step: "undo", **only}, "STORAGE_ACCOUNT_UNDONE policy removed, bucket removed")
    assert run("docker", "inspect", "--format", "{{.Id}} {{.State.Running}}", "old-server") == old_api + " true"
    run("docker", "rm", "-f", "old-server")
    shutil.rmtree(SHARED)
    note("NEW STORAGE of NB-231: the first server, configured by NB-232 and without a worker, starts with the writing account and no administrator value in its settings")
    serve(now)
    # The recovery copies that already use the storage, on its old address, from before the first block to after the last.
    pitr = (os.urandom(9).hex(), os.urandom(20).hex())
    mc('read -r user; read -r pass; mc mb --with-versioning local/saintvision-pitr; mc admin policy create local saintvision-pitr /tmp/pitr.json; '
       'printf "%s\\n%s\\n" "$user" "$pass" | mc admin user add local; mc admin policy attach local saintvision-pitr --user "$user"', "\n".join(pitr) + "\n")
    recovery = Loop("pitr", "http://127.0.0.1:9000", "saintvision-pitr", "pilot", pitr)
    started = run("docker", "inspect", "--format", "{{.State.StartedAt}}", "saintvision-minio")
    hosts = Path("/etc/hosts")
    hosts.write_text(hosts.read_text() + f"127.0.0.1 {NAME}\n")
    held, trust = SHARED / "object-store.json", SHARED / "trust.pem"
    hide = [root[1], pitr[1], WORDS, conninfo_to_dict(kernel_dsn)["password"]]

    def account(step, env=now):
        return {"check, apply, undo 가운데 하나": step, "저장소를 켤 때 쓴 환경 파일의 절대 경로": env}

    def gate(step, new, got=None, env=now, **change):
        row = dict(image=image, cert="/none", ca="/none", certsum="0" * 64, casum="0" * 64)
        row.update(got or {}, **change)
        return {"check, request, apply, rotate, undo 가운데 하나": step, "관문 키와 요청서를 둘 새 폴더의 절대 경로. 예: /etc/saintvision/gateway-20270102": new,
                "저장소를 켤 때 쓴 환경 파일의 절대 경로": env, "승인된 backend 이미지의 sha256: ID": row["image"], "PC2에서 가져온 fullchain.pem의 절대 경로": row["cert"],
                "PC2에서 가져온 ca.pem의 절대 경로": row["ca"], "PC2 화면에서 읽은 CERT_SHA256": row["certsum"], "PC2 화면에서 읽은 CA_SHA256": row["casum"]}

    def authority(step, request="/none", digest="0" * 64):
        return {"ca 또는 sign": step, "PC3에서 가져온 request.csr의 절대 경로": request, "PC3 화면에서 읽은 요청서의 SHA-256": digest}

    def files():
        return {str(p): (p.read_bytes() if p.is_file() else None, p.lstat().st_mode) for p in sorted(SHARED.rglob("*"))} if SHARED.exists() else {}

    def issued(t, new):
        out = t.ok("NB-188c", gate("request", new), "GATEWAY_REQUEST_READY")
        digest = re.search(r"REQUEST_SHA256=([0-9a-f]{64})", out)[1]
        out = t.ok("NB-188b", authority("sign", new / "request.csr", digest), "STORAGE_CERT_READY", word=WORDS)
        at, cert, ca = re.search(r"STORAGE_CERT_READY (\S+) CERT_SHA256=([0-9a-f]{64}) CA_SHA256=([0-9a-f]{64})", out).groups()
        return dict(cert=at + "/fullchain.pem", ca=at + "/ca.pem", certsum=cert, casum=ca)
    shim = Path("/usr/local/bin/docker")
    assert Path("/usr/bin/docker").exists() and not shim.exists()
    put(shim, SHIM.replace("@NGINX@", NGINX).encode(), 0o755)
    WATCH.touch()
    subprocess.run(["docker", "version", "-f", "x"], env=dict(os.environ, INV_CONTROL_DSN="synthetic"), capture_output=True, check=True)
    WATCH.unlink()
    assert "version -f INV_CONTROL_DSN" in LEAKED.read_text(), "the watcher must see an inherited name"
    LEAKED.unlink()

    class Pasted(Site):
        """Look at what the blocks' own commands inherit, only while one of them runs and before the timers exist."""
        watching = True

        def paste(self, text, **kw):
            if self.watching and ("storage-gateway.json" in text or "storage-account.json" in text):
                WATCH.touch()
            try:
                return super().paste(text, **kw)
            finally:
                WATCH.unlink(missing_ok=True)

    def running_now():
        return run("docker", "ps", "-q", "--filter", "label=com.docker.compose.project=sv-upload-tls")

    def foreign():
        return run("docker", "run", "-d", "--label", "com.docker.compose.project=sv-upload-tls", "--network", "none", "--entrypoint", "sleep", NGINX, "900")
    with Pasted(pc3=True, hide=hide) as t:
        login.pinned(t)
        # 1. The writing account and the bucket.
        t.no("gateway before the account", "NB-188c", gate("check", "/none"), "GAP 서버가 저장소 관리자 계정을 씀", 3)
        t.no("nothing to undo", "NB-188a", account("undo"), "이 블록이 만든 기록이 없습니다", 3)
        mc('printf "stranger\\nsynthetic-stranger\\n" | mc admin user add local; mc admin policy attach local readwrite --user stranger')
        t.no("another account on the storage", "NB-188a", account("apply"), "GAP 저장소에 허용한 두 종류가 아니거나", 3)
        mc("mc admin user remove local stranger; mc mb local/saintvision-objects; mc version enable local/saintvision-objects")
        t.no("a bucket that kept versions", "NB-188a", account("apply"), "GAP saintvision-objects 버킷에서 버전 관리를", 3)
        mc("mc rb local/saintvision-objects")
        assert not files()
        out = t.ok("NB-188a", account("check"), "STORAGE_ACCOUNT_USABLE")
        assert "ACCOUNT_NOW new bucket no policy no pitr yes" in out and not files()
        # What undo may remove: only what is proved to be made here and is still the same.
        book, both = SHARED / "storage-account.json", "STORAGE_ACCOUNT_UNDONE policy kept, not proved ours, bucket kept, not proved ours"
        t.ok("NB-188a", account("apply"), "STORAGE_ACCOUNT_READY new")
        t.ok("NB-188a", account("undo"), "STORAGE_ACCOUNT_UNDONE policy removed, bucket removed")
        t.ok("NB-188a", account("apply"), "STORAGE_ACCOUNT_READY new")
        put(book, dict(json.loads(book.read_bytes()), created={}))
        t.ok("NB-188a", account("undo"), both)
        assert "already" in mc("mc --json mb local/saintvision-objects || true"), "making an existing bucket must fail"
        mc("mc admin policy remove local saintvision-product; mc rb local/saintvision-objects")
        t.ok("NB-188a", account("apply"), "STORAGE_ACCOUNT_READY new")
        run("docker", "cp", REPO / "deploy/intranet/storage/product-policy.json", "saintvision-minio:/tmp/product.json")
        mc("mc rb local/saintvision-objects; mc mb local/saintvision-objects; mc admin policy create local saintvision-product /tmp/product.json")
        t.ok("NB-188a", account("undo"), both)
        mc("mc admin policy remove local saintvision-product; mc rb local/saintvision-objects")
        note("UNDO keeps a bucket and a policy it cannot prove, and removes its own")
        t.ok("NB-188a", account("apply"), "STORAGE_ACCOUNT_READY new")
        mine = json.loads(held.read_bytes())
        writer = (mine["accessKeyId"], mine["secretAccessKey"])
        t.hide.append(writer[1])
        assert set(mine) == {"accessKeyId", "secretAccessKey"} and oct(held.stat().st_mode)[-3:] == "600" and oct(SHARED.stat().st_mode)[-3:] == "700"
        kept = files()
        t.ok("NB-188a", account("apply"), "STORAGE_ACCOUNT_READY same")
        # Both writes outside the limits succeed (the administrator sends them): only these two names are removed again.
        text, asked = block("NB-188a", account("apply")), "client(bucket).put(path, data, digest)"
        assert text.count(asked) == 1
        code, out, _ = t.paste(text.replace(asked, 'S3Client(S3Config(DIRECT, bucket, ADMIN["MINIO_ROOT_USER"], ADMIN["MINIO_ROOT_PASSWORD"], "us-east-1")).put(path, data, digest)'))
        assert code == 1 and out.count("PROBE_REMOVED") == 2 and "PROBE_LEFT saintvision" not in out and "WRITER_SCOPE" not in out, (code, out[-300:])
        assert "nb188-probe" not in mc("mc ls -r --versions local/saintvision-objects; mc ls -r --versions local/saintvision-pitr")
        note("OUTSIDE WRITES that succeed are removed with every version, and the block stops")
        put(held, dict(mine, accessKeyId="another"))
        t.no("another account in the file", "NB-188a", account("apply"), "GAP 쓰기 계정은 있으나", 3)
        put(held, kept[str(held)][0])
        mc('mc admin user remove local ' + writer[0])
        t.ok("NB-188a", account("apply"), "STORAGE_ACCOUNT_READY resume")
        assert files() == kept
        # 2. The storage CA on the other machine, and the gateway certificate.
        t.no("a short password", "NB-188b", authority("ca"), "16바이트", word="short")
        t.ok("NB-188b", authority("ca"), "STORAGE_CA_READY", word=WORDS)
        one = Path("/etc/saintvision/gateway-one")
        got = issued(t, one)
        t.no("the same folder again", "NB-188c", gate("request", one), "아직 없는 절대 경로", 2)
        # 3. What the product's own Go client thinks of certificates this CA must not make.
        for tag, san, host, fine in (("exact", "DNS:" + NAME, NAME, True), ("below", "DNS:a." + NAME, "a." + NAME, False), ("both", f"DNS:{NAME},DNS:a.{NAME}", NAME, False),
                                     ("other", "DNS:other.sv.internal", "other.sv.internal", False), ("address", f"DNS:{NAME},IP:10.0.0.1", NAME, False)):
            accepted, why = go_client(*forced(tag, san), host, HOME_CA / "ca.pem")
            note("GO-CLIENT", tag, "accepted" if accepted else "refused", "" if accepted else why)
            assert accepted == fine and (fine or "x509: " in why), (tag, why)
        # 4. The gateway.
        t.ok("NB-188c", gate("check", "/none"), "GATEWAY_USABLE 관문은 아직 돌지 않음")
        other = foreign()
        t.no("a gateway of someone else", "NB-188c", gate("apply", one, got), "GAP 이 블록이 켜지 않은 관문이", 3)
        run("docker", "rm", "-f", other)
        t.no("another hash", "NB-188c", gate("apply", one, got, certsum="0" * 64), "해시와 다릅니다")
        loose = issue("synthetic root", days=365)
        wide = issue(NAME, loose, days=90, key=ser.load_pem_private_key((one / "key.pem").read_bytes(), None))
        put(BOX / "wide.pem", crt(wide)), put(BOX / "wide-ca.pem", crt(loose))
        t.no("a CA without limits", "NB-188c", gate("apply", one, dict(cert=BOX / "wide.pem", ca=BOX / "wide-ca.pem", certsum=sha256((BOX / "wide.pem").read_bytes()).hexdigest(), casum=sha256((BOX / "wide-ca.pem").read_bytes()).hexdigest())), "저장소 전용으로 제한한 CA가 아닙니다")
        with socket.create_server(("127.0.0.1", 9444)):
            t.no("the port is taken", "NB-188c", gate("apply", one, got), "GAP 127.0.0.1:9444를", 3)
        put(SHARED / "tls.env", b"INV_UPLOAD_CA=/other\n")
        t.no("another tls.env", "NB-188c", gate("apply", one, got), "이미 있는 파일이 다릅니다", 3)
        (SHARED / "tls.env").chmod(0o644)
        t.no("a secret file others can read", "NB-188c", gate("apply", one, got), "비밀 파일이 0600이 아님: tls.env", 3)
        (SHARED / "tls.env").unlink()
        assert files() == kept
        put(SHARED / "storage-ca.pem", Path(got["ca"]).read_bytes(), 0o644)
        t.ok("NB-188c", gate("apply", one, got), "GATEWAY_READY", limit=240)
        # Undo first tells its own things from others, and changes nothing when it cannot.
        whole, running, pages = files(), run("docker", "ps", "-q", "--filter", "label=com.docker.compose.project=sv-upload-tls"), SHARED / "trust.pem"
        put(SHARED / "tls/extra", b"x")
        t.no("a stranger's file in the folder", "NB-188c", gate("undo", "/none"), "GAP tls 폴더에 이 블록이 만들지 않은 것이 있음: extra", 3)
        (SHARED / "tls/extra").unlink()
        put(pages, whole[str(pages)][0] + b"\n", 0o644)
        t.no("a file changed later", "NB-188c", gate("undo", "/none"), "GAP 만든 뒤에 바뀐 파일: trust.pem", 3)
        put(pages, whole[str(pages)][0], 0o644)
        other = foreign()
        t.no("a second gateway", "NB-188c", gate("undo", "/none"), "GAP 이 블록이 켠 관문이 아님", 3)
        run("docker", "rm", "-f", other)
        FAULT.write_text("late")
        t.no("the list changes after the look", "NB-188c", gate("undo", "/none"), "확인하는 사이에 관문 목록이 바뀌었습니다", 3)
        assert not FAULT.exists()
        mixed = run("docker", "ps", "-q", "--filter", "label=com.docker.compose.project=sv-upload-tls").split()
        assert len(mixed) == 2 and running in mixed
        run("docker", "rm", "-f", *(i for i in mixed if i != running))
        assert files() == whole and run("docker", "ps", "-q", "--filter", "label=com.docker.compose.project=sv-upload-tls") == running
        t.ok("NB-188c", gate("undo", "/none"), "kept storage-ca.pem")
        assert sorted(p.name for p in SHARED.iterdir() if not p.name.startswith("undone-")) == ["object-store.json", "storage-account.json", "storage-ca.pem"]
        assert not run("docker", "ps", "-aq", "--filter", "label=com.docker.compose.project=sv-upload-tls")
        t.ok("NB-188c", gate("apply", one, got), "GATEWAY_READY", limit=240)
        # Stopped before the identity was written, and then someone starts the same gateway with the same settings: never ours.
        ledger = SHARED / "storage-gateway.json"
        run("docker", "rm", "-f", running_now())
        put(ledger, dict(json.loads(ledger.read_bytes()), gateway=None))
        run("docker", "compose", "--env-file", SHARED / "tls.env", "-p", "sv-upload-tls", "-f", REPO / "deploy/intranet/storage/upload-tls.compose.yml", "up", "-d", "--pull", "never")
        other, whole = running_now(), files()
        t.no("the same settings without our mark: apply", "NB-188c", gate("apply", one, got), "GAP 이 블록이 켜지 않은 관문이", 3)
        t.no("the same settings without our mark: undo", "NB-188c", gate("undo", "/none"), "GAP 이 블록이 켠 관문이 아님", 3)
        assert running_now() == other and files() == whole
        run("docker", "rm", "-f", other)
        t.ok("NB-188c", gate("apply", one, got), "GATEWAY_READY", limit=240)
        with_gateway = files()
        put(ledger, dict(json.loads(ledger.read_bytes()), gateway=None))  # stopped between the start and the record
        t.ok("NB-188c", gate("apply", one, got), "GATEWAY_READY", limit=240)
        assert files() == with_gateway
        t.ok("NB-188c", gate("check", "/none"), "GATEWAY_USABLE running until")
        # The file is made by the first watched command; a line is written only for an inherited secret.
        assert LEAKED.exists() and not LEAKED.read_text(), sorted(set(LEAKED.read_text().splitlines()))
        t.watching = False
        note("INHERITED: no command started by NB-188a or NB-188c saw a secret variable")
        secure = Loop("gateway", f"https://{NAME}:9444", BUCKET, "saintvision/product", writer, trust)
        # 5. Uploads on, with the approved blocks.
        def values(step, tag="on", env=now, at=source):
            return {"check, on, off 가운데 하나": step, "지금 서버를 켤 때 쓴 환경 파일의 절대 경로": env, "승인된 backend 이미지의 sha256: ID": image,
                    "24시간 관측과 S17이 모두 끝나는 예정 시각. 예 2027-01-31T18:00+09:00": (NOW + datetime.timedelta(days=30)).astimezone(KST).strftime("%Y-%m-%dT%H:%M+09:00"),
                    "기존 신뢰 루트와 저장소 관문의 공개 CA를 합친 파일의 절대 경로": trust, "지금 서버의 설정 폴더. 마지막 NB-154의 DIR": at, "새로 만들 설정 폴더의 절대 경로": box / tag,
                    "새로 만들 환경 파일의 절대 경로": box / (tag + ".env"), "새 API 설정 볼륨 이름": tag + "-api", "새 worker 설정 볼륨 이름": tag + "-worker", "실행용 접속 문자열 파일의 절대 경로": dsn}

        def limits(step, confirm="none"):
            return {"check 또는 apply": step, "조직 UUID": tenant, "조직 전체가 올릴 수 있는 바이트 수": 1 << 27, "동시에 올릴 수 있는 파일 수": 2, "check가 낸 confirm 값. check면 none": confirm, "기록에 남길 사유": "synthetic capacity"}
        t.ok("NB-185a", values("check"), "UPLOAD_CONFIG_USABLE")
        t.ok("NB-185a", values("on"), "UPLOAD_CONFIG_READY on", limit=240)
        out = t.ok("NB-185b", limits("check"), "UPLOAD_LIMITS_OK check", dsn=owner)
        t.ok("NB-185b", limits("apply", re.search(r'"confirm": "([0-9a-f]{24})"', out)[1]), "UPLOAD_LIMITS_OK apply", dsn=owner)
        current = Path("/opt/saintvision/current")
        current.exists() or current.symlink_to(REPO)
        t.ok("NB-03", {"검증한 upload-0084 스테이징 폴더": Path(__file__).with_name("upload-0084")}, "sv-upload", limit=240)
        on = box / "on.env"
        serve(on)
        t.ok("NB-186", {"keys, on, off 가운데 하나": "on"}, "UPLOADS_ON")
        # 6. A real file in two parts, read back.
        at, body = f"/v1/projects/{project}/storage", os.urandom((16 << 20) + 4096)

        def send(name):
            status, begun = call("POST", at + "/uploads", actors[0], dict(name=name, sizeBytes=len(body)), name)
            assert status == 201, begun
            url = at + "/uploads/" + begun["uploadId"]
            for n in (0, 1):
                status, part = call("PUT", f"{url}/parts/{n}", actors[0], body[n << 24:(n + 1) << 24], kind="application/octet-stream")
                assert status == 200, part
            assert call("POST", url + "/complete", actors[0], {})[0] in (200, 202)
            for _ in range(60):
                state = call("GET", url, actors[0])[1]
                if state["state"] == "ready":
                    break
                time.sleep(1)
            file = state["file"]
            assert file["sha256"] == sha256(body).hexdigest()
            return f"{at}/files/{file['objectId']}/versions/{file['versionId']}/content"

        def read(content):
            return call("GET", content, actors[0])[1] == body
        def stored():
            rows = [json.loads(line) for line in mc("mc --json ls -r local/saintvision-objects/saintvision/product").splitlines()]
            return sorted((r["key"], r["size"], r["etag"]) for r in rows if not r["key"].startswith("loop/"))

        def listed():
            status, got = call("GET", at + "/files", actors[0])
            return sorted(f["name"] for f in got["items"]) if status == 200 else status
        first = send("first.bin")
        assert read(first)
        note("UPLOADED", len(body), "two parts, same bytes back")
        # 7. The next certificate while everything keeps working.
        two = Path("/etc/saintvision/gateway-two")
        fresh = issued(t, two)
        t.no("a certificate for another key", "NB-188c", gate("rotate", two, got), "이 PC의 키와 짝이 아닙니다", 2)
        before = files()
        t.ok("NB-188c", gate("rotate", two, fresh), "GATEWAY_ROTATED")
        assert {p for p, v in files().items() if before[p] != v} == {str(SHARED / "tls/key.pem"), str(SHARED / "tls/fullchain.pem"), str(ledger)}
        assert fresh["certsum"] == sha256((SHARED / "tls/fullchain.pem").read_bytes()).hexdigest()
        t.no("the same folder twice", "NB-188c", gate("rotate", two, fresh), "이미 쓴 폴더입니다", 3)
        # A renewal that breaks half way. The result is told only from the disk, the key and what is really served.
        def parts(out):
            note("STATE", *re.findall(r"GATEWAY_(?:DISK|SERVED|BEFORE|WANTED) .{0,24}", out))
            assert out.count("GATEWAY_DISK ") == out.count("GATEWAY_SERVED ") == 1  # the operator reads one state, the last one
            return {k: re.search(k + r" ([0-9a-f]{64})", out)[1] for k in ("GATEWAY_DISK", "GATEWAY_SERVED", "GATEWAY_BEFORE", "GATEWAY_WANTED")}
        good = files()
        three = Path("/etc/saintvision/gateway-three")
        new = issued(t, three)
        FAULT.write_text("first")
        seen = parts(t.no("the tool went back", "NB-188c", gate("rotate", three, new), "GATEWAY_KEPT_BEFORE", 1))
        assert seen["GATEWAY_DISK"] == seen["GATEWAY_SERVED"] == seen["GATEWAY_BEFORE"] != seen["GATEWAY_WANTED"] and files() == good and not FAULT.exists()
        four = Path("/etc/saintvision/gateway-four")
        new = issued(t, four)
        FAULT.write_text("mismatch")
        for label in ("going back failed", "asked again, still apart"):
            seen = parts(t.no(label, "NB-188c", gate("rotate", four, new), "앞의 것과도 새것과도 맞지 않거나", 4))
            assert seen["GATEWAY_DISK"] == seen["GATEWAY_BEFORE"] and seen["GATEWAY_SERVED"] == seen["GATEWAY_WANTED"] != seen["GATEWAY_DISK"]
        t.no("check says so", "NB-188c", gate("check", "/none"), "GAP 디스크의 인증서와 키, 실제로 내는 인증서가", 3)
        FAULT.unlink()
        run("docker", "exec", running_now(), "nginx", "-s", "reload")
        time.sleep(3)
        t.no("back on the former pair", "NB-188c", gate("rotate", four, new), "GATEWAY_KEPT_BEFORE", 1)
        assert files() == good
        five = Path("/etc/saintvision/gateway-five")
        new = issued(t, five)
        FAULT.write_text("kill")
        t.no("the block was killed", "NB-188c", gate("rotate", five, new))
        t.no("unknown result", "NB-188c", gate("check", "/none"), "GAP 끝을 확인하지 못한 교체가 있음", 3)
        time.sleep(5)
        # The renewal is complete, but it only counts with the former pair still in its place.
        old, book = five / "old", ledger.read_bytes()
        former = (old / "key.pem").read_bytes()
        old.rename(five / "aside")
        t.no("the former pair is missing", "NB-188c", gate("rotate", five, new), "GATEWAY_OLD none", 4)
        (five / "aside").rename(old)
        put(old / "key.pem", (five / "key.pem").read_bytes())
        t.no("the former pair is another", "NB-188c", gate("rotate", five, new), "GATEWAY_OLD different", 4)
        (old / "key.pem").unlink()
        t.no("half of the former pair", "NB-188c", gate("rotate", five, new), "GATEWAY_OLD different", 4)
        put(old / "key.pem", former)
        assert ledger.read_bytes() == book
        t.ok("NB-188c", gate("rotate", five, new), "GATEWAY_ROTATED")
        assert new["certsum"] == sha256((SHARED / "tls/fullchain.pem").read_bytes()).hexdigest()
        t.ok("NB-188c", gate("check", "/none"), "GATEWAY_USABLE running until")
        note("RENEWAL broken three ways: kept, apart, unknown, each told from disk and served certificate")
        second = send("second.bin")
        assert read(first) and read(second)
        names = listed()
        assert names == ["first.bin", "second.bin"], names
        # Only the proof stops: new uploads close, files stay readable. One upload is half sent at that moment.
        status, half = call("POST", at + "/uploads", actors[0], dict(name="half.bin", sizeBytes=len(body)), "half")
        assert status == 201 and call("PUT", f"{at}/uploads/{half['uploadId']}/parts/0", actors[0], body[:1 << 24], kind="application/octet-stream")[0] == 200
        run("systemctl", "stop", "sv-upload-writer.timer")
        time.sleep(65)
        status, _ = call("POST", at + "/uploads", actors[0], dict(name="closed.bin", sizeBytes=3), "closed")
        assert status == 503 and read(first) and listed() == names, status
        sent = call("PUT", f"{at}/uploads/{half['uploadId']}/parts/1", actors[0], body[1 << 24:], kind="application/octet-stream")[0]
        ended = call("POST", f"{at}/uploads/{half['uploadId']}/complete", actors[0], {})[0]
        for _ in range(60):
            state = call("GET", f"{at}/uploads/{half['uploadId']}", actors[0])[1]["state"]
            if state != "verifying":
                break
            time.sleep(1)
        note("PROOF STOPPED: new upload", status, "earlier files listed and readable; the half sent upload: part", sent, "complete", ended, "then", state)
        assert (sent, state) == (200, "ready")
        run("systemctl", "start", "sv-upload-writer.timer", "sv-upload-writer.service")
        t.ok("NB-186", {"keys, on, off 가운데 하나": "on"}, "UPLOADS_ON")
        # 8. Off, and back to how it was before the first block.
        t.ok("NB-185a", values("off", "off", on, box / "on"), "UPLOAD_CONFIG_READY off", limit=240)
        serve(box / "off.env")
        status, _ = call("POST", at + "/uploads", actors[0], dict(name="after.bin", sizeBytes=3), "after")
        assert status >= 400, status
        assert listed() == 503 and call("GET", first, actors[0])[0] == 503
        t.ok("NB-186", {"keys, on, off 가운데 하나": "off"}, "UPLOADS_OFF_AS_DECIDED")
        note("OFF: new upload", status, "list and download 503")
        kept_objects = stored()
        assert len(kept_objects) >= 4
        t.no("the server still uses the gateway", "NB-188c", gate("undo", "/none", env=box / "off.env"), "서버가 관문을 씁니다", 3)
        t.no("the server still uses the account", "NB-188a", account("undo", box / "off.env"), "서버 설정이 이 계정을 씁니다", 3)
        # On again: the same bytes come back.
        t.ok("NB-185a", values("on", "again", box / "off.env", box / "off"), "UPLOAD_CONFIG_READY on", limit=240)
        serve(box / "again.env")
        assert listed() == ["first.bin", "half.bin", "second.bin"] and read(first) and read(second)
        note("ON AGAIN: three files listed, same bytes")
        serve(now)
        t.no("the gateway comes first", "NB-188a", account("undo"), "관문이 남아 있습니다", 3)
        t.no("the timers still run", "NB-188c", gate("undo", "/none"), "먼저 멈춥니다", 3)
        secure.end()
        run("systemctl", "disable", "--now", "sv-upload-maintain.timer", "sv-upload-writer.timer")
        for _ in range(60):
            if all(subprocess.run(["systemctl", "show", "--property=ActiveState", "--value", u], capture_output=True, text=True).stdout.strip() in ("inactive", "failed") for u in ("sv-upload-maintain.service", "sv-upload-writer.service")):
                break
            time.sleep(1)
        t.ok("NB-188c", gate("undo", "/none"), "GATEWAY_UNDONE")
        t.ok("NB-188a", account("undo"), "STORAGE_ACCOUNT_UNDONE policy removed, bucket kept, not empty")
        assert not any(os.path.lexists(SHARED / n) for n in ("tls.env", "audit.env", "tls", "trust.pem", "object-store.json", "storage-gateway.json", "storage-account.json"))
        assert writer[0] not in mc("mc admin user list local") and stored() == kept_objects
        note("UNDONE, every uploaded object is unchanged in the storage:", len(kept_objects))
        t.no("undone already", "NB-188c", gate("undo", "/none"), "이 블록이 만든 기록이 없습니다", 3)
    assert run("docker", "inspect", "--format", "{{.State.StartedAt}}", "saintvision-minio") == started
    recovery.end()
    note("storage PASS")
