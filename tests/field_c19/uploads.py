"""File uploads turned on and off around the real server, storage, TLS proxy and timers. The storage account is a stand-in for the separate block."""
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import shlex
import subprocess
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
import pytest
from sqlalchemy import text as sql
from sqlalchemy.engine import make_url

from common import BLOCKS, PRIVATE, PY, REPO, Site, note, run
from jwt_support import jwt_fixture
import test_model_deployment_real_pg as deployment
from test_model_deployment_real_pg import kernel_dsn  # noqa: F401
from test_model_release_real_pg import DECLARATION, _seed

API, WORK, DATA, SHARED = "/run/saintvision", "/run/saintvision-worker", "/var/lib/saintvision/", Path("/etc/saintvision/upload")
IMAGE, PROJECT, HOST = "founding-api:trial", "sv", "saintvision-postgres"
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
    done = subprocess.run(["bash", "-c", 'set -a; . "$1"; set +a; shift; exec docker compose -p sv -f docker-compose.prod.yml "$@"', "x", env, *more, *args],
                          cwd=REPO, capture_output=True, timeout=180, stdin=subprocess.DEVNULL)
    assert not done.returncode, "compose " + args[0] + " " + re.sub(r"[0-9a-f]{16,}", "<hex>", done.stderr.decode())[-300:]


def account(writer):
    """Stand-in for the storage account block: the bucket, the policy and the only other account."""
    lines = 'export MC_HOST_local="http://$MINIO_ROOT_USER:$MINIO_ROOT_PASSWORD@127.0.0.1:9000"; read -r user; read -r pass; '
    lines += ('mc mb local/saintvision-objects >/dev/null; mc admin policy create local saintvision-product /tmp/product.json >/dev/null; '
              'printf "%s\\n%s\\n" "$user" "$pass" | mc admin user add local >/dev/null; mc admin policy attach local saintvision-product --user "$user" >/dev/null')
    run("docker", "cp", REPO / "deploy/intranet/storage/product-policy.json", "saintvision-minio:/tmp/product.json")
    subprocess.run(["docker", "exec", "-i", "saintvision-minio", "sh", "-ec", lines], input="\n".join(writer) + "\n", text=True, check=True, capture_output=True, timeout=60)


def gate():
    """NB-155's own lines for a configuration with uploads on, without the rest of the start."""
    source = BLOCKS["NB-155"]["text"]
    first = source.index("if docker run --rm --pull=never --network none --read-only --user 65532:65532 --entrypoint /bin/grep")
    return source[first:source.index("export INV_RELEASE_EXECUTE=1")]


def emergency(t, owner_engine, app_engine, kernel_dsn, tenant, project, epoch, env, box, image, ended, compose, call, actor):
    """NB-203 while the login keys have ended: a copy of the database under the site's name, the real server and the real worker."""
    import psycopg
    from inv.db import Database
    from inv.runs import RunStore
    import single_operator_db as single
    name = owner_engine.url.database
    run("docker", "stop", "-t", "5", "saintvision-worker", "saintvision-control-plane")
    for engine in (owner_engine, app_engine):
        engine.dispose()
    admin = os.environ["INV_TEST_ADMIN_DSN"]
    with psycopg.connect(admin, autocommit=True) as c:
        c.execute("SELECT pg_terminate_backend(pid) FROM pg_stat_activity WHERE datname=%s", (name,))
        c.execute("DROP DATABASE IF EXISTS saintvision WITH (FORCE)")  # the empty one the image made; the trial has its own
        c.execute(f'CREATE DATABASE saintvision TEMPLATE "{name}"')
    try:
        file = put(box / "emergency.env", env.read_text().replace(name, "saintvision").encode())
        put(ended / "jwks.json", dict(json.loads((ended / "jwks.json").read_bytes()), expiresAt=int(time.time()) + 75))
        from login_keys import into
        into("now-api", image, ended)
        compose(file, "up", "-d", "--no-build", "--pull", "never", "control-plane", "worker")
        store = RunStore(Database(make_conninfo(**{**conninfo_to_dict(kernel_dsn), "dbname": "saintvision"}), recovery_epoch=epoch))
        first = store.create(tenant, project)["runId"]
        time.sleep(80)
        assert call("GET", f"/v1/projects/{project}/runs", actor)[0] == 401
        ask = lambda word, who=tenant: {"close 또는 stop": word, "조직 UUID": who, "막는 까닭. 300자 안": "login ended"}
        yes = lambda word: dict(answer=lambda number: f"{word} {number}")
        with psycopg.connect(admin, dbname="saintvision", autocommit=True) as c:
            gate = lambda: c.execute("SELECT kill_switch FROM inv.tenant_controls WHERE tenant_id=%s", (tenant,)).fetchone()[0]
            state = lambda run_id: c.execute("SELECT state FROM inv.runs WHERE run_id=%s", (run_id,)).fetchone()[0]
            t.no("two people approve in this mode", "NB-203", ask("close"), "막았는지 미확인입니다(방금 읽은 상태: 열림)", 3, **yes("close"))
            assert not gate() and state(first) == "draft"
            single.enable_single(c, tenant, "emergency-owner", str(__import__("uuid").uuid4()))
            t.no("another organisation", "NB-203", ask("close", str(__import__("uuid").uuid4())), "막았는지 미확인입니다(방금 읽은 상태: 읽지 못함)", 3, **yes("close"))
            with c.transaction():  # the answer is late: the gate's row is held by another session
                c.execute("SELECT FROM inv.tenant_controls WHERE tenant_id=%s FOR UPDATE", (tenant,))
                t.no("no answer in time", "NB-203", ask("close"), "막았는지 미확인입니다(방금 읽은 상태: 열림)", 3, **yes("close"))
            t.no("a wrong number", "NB-203", ask("close"), "실행하지 않았습니다", 2, answer=lambda number: "close 1")
            assert not gate() and state(first) == "draft"
            assert call("GET", f"/v1/projects/{project}/runs", actor)[0] == 401
            t.ok("NB-203", ask("close"), "EMERGENCY_CLOSED", limit=180, **yes("close"))
            assert gate() and state(first) == "cancelled"
            t.ok("NB-203", ask("close"), "EMERGENCY_CLOSED", limit=180, **yes("close"))
            assert call("GET", f"/v1/projects/{project}/runs", actor)[0] == 401
            note("OK assignments closed and the open run cancelled while every login is refused")
            t.ok("NB-203", ask("stop"), "EMERGENCY_STOPPED", **yes("stop"))
            assert {run("docker", "inspect", "--format", "{{.State.Running}}", "saintvision-" + n) for n in ("worker", "control-plane")} == {"false"}
            assert gate()
            # Before the worker is made (S4 to S7) there is only the API.
            subprocess.run(["docker", "rm", "-f", "saintvision-worker"], check=True, capture_output=True)
            subprocess.run(["docker", "start", "saintvision-control-plane"], check=True, capture_output=True)
            assert "이 PC에 없는 서버: saintvision-worker" in t.ok("NB-203", ask("stop"), "EMERGENCY_STOPPED", **yes("stop"))
            assert run("docker", "inspect", "--format", "{{.State.Running}}", "saintvision-control-plane") == "false"
            subprocess.run(["docker", "rm", "-f", "saintvision-control-plane"], check=True, capture_output=True)
            t.no("no server at all", "NB-203", ask("stop"), "멈출 서버가 하나도 없습니다", 2)
    finally:
        subprocess.run(["docker", "rm", "-f", "saintvision-worker", "saintvision-control-plane"], capture_output=True)
        with psycopg.connect(admin, autocommit=True) as c:
            c.execute("DROP DATABASE saintvision WITH (FORCE)")


@pytest.mark.postgres
def test_uploads(owner_engine, app_engine, kernel_dsn, two_tenants, frozen_now, tmp_path, database_url, monkeypatch):  # noqa: F811
    try:
        journey(owner_engine, app_engine, kernel_dsn, two_tenants, frozen_now, tmp_path, database_url, monkeypatch)
    except BaseException as error:
        places = [f"{Path(f.filename).name}:{f.lineno}" for f in __import__("traceback").extract_tb(error.__traceback__)][-4:]
        note("FAIL", type(error).__name__, *places, re.sub(r"(password|secret)\S*", "<hidden>", str(error))[:400])
        for unit in ("sv-upload-writer", "sv-upload-maintain"):  # synthetic place: which job refused, and its own count line
            said = subprocess.run(["journalctl", "-u", unit + ".service", "-n", "12", "-o", "short-iso", "--no-pager"], capture_output=True, text=True).stdout
            note("UNIT", unit, re.sub(r"(password|secret)\S*", "<hidden>", said)[-1500:])
        raise
    finally:
        subprocess.run(["systemctl", "stop", "sv-upload-writer.timer", "sv-upload-maintain.timer"], capture_output=True)
        subprocess.run(["docker", "rm", "-f", "saintvision-control-plane", "saintvision-worker"], capture_output=True)


def journey(owner_engine, app_engine, kernel_dsn, two_tenants, frozen_now, tmp_path, database_url, monkeypatch):  # noqa: F811
    tenant, epoch = str(two_tenants[0]), str(__import__("uuid").uuid4())
    from login_keys import LoginServer, into, step
    login = LoginServer(PRIVATE / "login-server", [])
    jwt = jwt_fixture(tmp_path, tenant, issuer=login.issuer)
    monkeypatch.setattr(deployment, "_subject", jwt.subject)
    with owner_engine.begin() as c:
        seed = _seed(c, tenant_id=two_tenants[0], now=frozen_now, project_code="uploads")
        actors = deployment._quorum(c, two_tenants[0], seed, epoch)
    project, model = seed["project_id"], seed["model_id"]
    box = PRIVATE / "uploads"
    box.mkdir(mode=0o700, parents=True)
    image = run("docker", "image", "inspect", "--format", "{{.Id}}", IMAGE)
    inside = make_conninfo(**{**conninfo_to_dict(kernel_dsn), "host": HOST, "port": "5432"})
    owner = make_conninfo(**{k: v for k, v in dict(host="127.0.0.1", port=5432, dbname=make_url(database_url).database, user=make_url(database_url).username,
                                                   password=make_url(database_url).password).items()})
    business = app_engine.url.set(host=HOST, port=5432).render_as_string(hide_password=False)
    base = dict(line.split("=", 1) for line in (PRIVATE / "data.env").read_text().splitlines())
    root = (base["MINIO_ROOT_USER"], base["MINIO_ROOT_PASSWORD"])
    writer = (os.urandom(9).hex(), os.urandom(20).hex())
    account(writer)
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

    def check(word):
        return {"keys, on, off 가운데 하나": word}

    def serve(file):
        compose(file, "up", "-d", "--no-build", "--pull", "never", "control-plane", "worker")
        for _ in range(60):
            try:
                if call("GET", f"/v1/projects/{project}/runs", actors[0])[0] == 200:
                    return
            except OSError:
                pass
            time.sleep(1)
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
    serve(now)
    login.keys = json.loads(Path(jwt.path).read_bytes())["keys"]
    with Site(pc3=True, login=True) as t:
        login.pinned(t)
        # The end of the bundle in the real server: people are refused, the processes stay, a restart does not come back.
        ended = box / "ended"
        ended.mkdir(mode=0o700)
        put(ended / "jwks.json", dict(json.loads(Path(jwt.path).read_bytes()), expiresAt=int(time.time()) - 60))
        into("now-api", image, ended)
        state = lambda name: run("docker", "inspect", "--format", "{{.State.Running}} {{.State.StartedAt}}", name)
        was = state("saintvision-worker")
        refused = call("GET", f"/v1/projects/{project}/runs", actors[0])[0]
        assert refused in (401, 403, 503) and state("saintvision-control-plane").startswith("true") and state("saintvision-worker") == was
        run("docker", "restart", "-t", "5", "saintvision-control-plane")
        time.sleep(12)
        try:
            urllib.request.urlopen("http://127.0.0.1:8080/readyz", timeout=5)
            raise AssertionError("an ended bundle started the server")
        except OSError:
            note("FACT after the end of the login keys: people get", refused, "- the worker stays - the server does not start again")
        t.ok("NB-198b", step("need", 72), "LOGIN_KEYS_RENEWED")
        serve(now)
        assert state("saintvision-worker") == was
        note("OK one block brought the login back")
    # What the storage preparation leaves behind: the proxy with its certificate, tls.env, audit.env and the writer's own file.
    SHARED.mkdir(parents=True, mode=0o755)
    keys = PRIVATE / "gateway"
    keys.mkdir(mode=0o700)
    store = issue("synthetic storage root", days=400)
    public = put(SHARED / "ca.pem", crt(store), 0o644)
    bundle = put(SHARED / "bundle.pem", Path("/etc/ssl/certs/ca-certificates.crt").read_bytes() + crt(store), 0o644)
    gateway_env = dict(INV_UPLOAD_PROXY_IMAGE=os.environ["PROXY_IMAGE"], INV_UPLOAD_TLS_DIR=str(keys), INV_UPLOAD_NETWORK="sv_saintvision-net", INV_UPLOAD_CA=str(public))

    def gateway(days):
        served = issue("storage.sv.internal", store, days=days)
        put(keys / "fullchain.pem", crt(served))
        put(keys / "key.pem", pem(served[0]))
        tls_env = put(box / "tls.env", "".join(f"{k}={v}\n" for k, v in gateway_env.items()).encode())
        run("docker", "compose", "--env-file", tls_env, "-p", "sv-upload-tls", "-f", REPO / "deploy/intranet/storage/upload-tls.compose.yml", "up", "-d", "--force-recreate")
        time.sleep(3)
    audit = dict(GITHUB_ACTIONS="true", MINIO_IMAGE=os.environ["MINIO_IMAGE"], MINIO_ROOT_USER=root[0], MINIO_ROOT_PASSWORD=root[1], INV_OBJECT_STORE_ACCESS_KEY_ID=writer[0],
                 INV_OBJECT_STORE_ENDPOINT="https://storage.sv.internal:9444", INV_OBJECT_STORE_BUCKET="saintvision-objects", INV_OBJECT_STORE_PREFIX="saintvision/product", INV_UPLOAD_CA=str(public))
    hosts = Path("/etc/hosts")
    hosts.write_text(hosts.read_text() + "127.0.0.1 storage.sv.internal\n")

    def until(days):
        return (NOW + datetime.timedelta(days=days)).astimezone(KST).strftime("%Y-%m-%dT%H:%M+09:00")

    def values(step, tag="on", **change):
        row = dict(env=now, source=source, end=until(3), bundle=bundle)
        row.update(change)
        return {"check, on, off 가운데 하나": step, "지금 서버를 켤 때 쓴 환경 파일의 절대 경로": row["env"], "승인된 backend 이미지의 sha256: ID": image,
                "24시간 관측과 S17이 모두 끝나는 예정 시각. 예 2027-01-31T18:00+09:00": row["end"], "기존 신뢰 루트와 저장소 관문의 공개 CA를 합친 파일의 절대 경로": row["bundle"],
                "지금 서버의 설정 폴더. 마지막 NB-154의 DIR": row["source"], "새로 만들 설정 폴더의 절대 경로": box / tag, "새로 만들 환경 파일의 절대 경로": box / (tag + ".env"),
                "새 API 설정 볼륨 이름": tag + "-api", "새 worker 설정 볼륨 이름": tag + "-worker", "실행용 접속 문자열 파일의 절대 경로": dsn}

    def limits(step, confirm="none", **change):
        return {"check 또는 apply": step, "조직 UUID": tenant, "조직 전체가 올릴 수 있는 바이트 수": change.get("size", 1048576), "동시에 올릴 수 있는 파일 수": 2,
                "check가 낸 confirm 값. check면 none": confirm, "기록에 남길 사유": "synthetic capacity"}

    def allow(*more):
        got = subprocess.run([PY, "-B", str(REPO / "tools/provision_upload_limits.py"), *more, "--tenant", tenant, "--max-bytes", "1048576", "--max-active", "2"],
                             env={"PATH": "/usr/bin:/bin", "INV_PROVISION_DSN": owner}, capture_output=True, text=True, stdin=subprocess.DEVNULL)
        assert got.returncode == 0, got.stderr[-400:]
        return got.stdout

    def start_gate(t, file, tag, good):
        got, out, _ = t.paste("( start || exit\ncd \"${REPO:?}\"; API_VOLUME='" + tag + "-api'; readenv '" + str(file) + "' API_VOLUME\n" + gate() + "echo GATE_PASSED\n)")
        assert (got == 0 and "GATE_PASSED" in out) if good else (got == 3 and "GATE_PASSED" not in out), (tag, got, out[-500:])
        note("GATE", tag, "passed" if good else "refused")
        return out
    with Site(pc3=True, login=True, hide=[root[1], writer[1], conninfo_to_dict(kernel_dsn)["password"]]) as t:
        t.no("uploads still off", "NB-186", check("on"), "정기 작업이 켜져 있지 않습니다", 3)
        t.no("another word", "NB-186", check("yes"), "가운데 하나입니다", 2)
        t.ok("NB-186", check("keys"), "LOGIN_KEYS_OK")
        t.ok("NB-186", check("off"), "UPLOADS_OFF_AS_DECIDED")
        out = t.no("no proxy and no prepared account", "NB-185a", values("check"), "GAP NB-188의 결과")
        assert "GAP 저장소 관문 storage.sv.internal:9444에" in out
        out = t.no("no trust file yet", "NB-185a", values("check", bundle=box / "not-yet.pem"), "GAP 신뢰 루트 파일이 아직 없음")
        assert "GAP NB-188의 결과" in out and "UPLOAD_NOW off" in out
        t.no("no trust file when turning on", "NB-185a", values("on", bundle=box / "not-yet.pem"))
        gateway(3)
        for name, rows in (("tls.env", gateway_env), ("audit.env", audit)):
            put(SHARED / name, "".join(f"{k}={v}\n" for k, v in rows.items()).encode())
        out = t.no("a certificate that ends first", "NB-185a", values("check", end=until(5)), "관측과 S17이 끝나기 전에 끝남")
        assert "14일 안에 끝남" in out and "쓰기 증거의 계정(audit.env)과 다름" in out
        gateway(40)
        t.no("the administrator as the writer", "NB-185a", values("on"), "쓰기 증거의 계정(audit.env)과 다름")
        put(SHARED / "object-store.json", dict(accessKeyId=writer[0], secretAccessKey=writer[1]))
        t.no("an end in the past", "NB-185a", values("check", end=until(-1)), "이미 지난 시각")
        t.no("an end in another form", "NB-185a", values("check", end="tomorrow"), "형식으로", 2)
        assert not (box / "on").exists() and not run("docker", "volume", "ls", "-q", "--filter", "name=on-")
        twice = Path(run("docker", "volume", "inspect", "--format", "{{.Mountpoint}}", "now-worker")) / "api.json"
        twice.write_bytes(b"{}")
        twice.chmod(0o644)
        t.no("one file name in both volumes", "NB-185a", values("check"), "두 볼륨에 같은 이름의 파일이 있어")
        twice.unlink()
        out = t.ok("NB-185a", values("check"), "UPLOAD_CONFIG_USABLE")
        assert "UPLOAD_NOW off nodes 5 credential NB-188" in out
        t.ok("NB-185a", values("on"), "UPLOAD_CONFIG_READY on on-api on-worker", limit=240)
        on = box / "on.env"
        made = json.loads((box / "on/api.json").read_bytes())
        assert made["userUploads"] is True and made["configurationReadiness"]["objectStore"]["endpoint"] == "https://storage.sv.internal:9444"
        assert json.loads((box / "on/object-store.json").read_bytes())["accessKeyId"] == writer[0] and (SHARED / "current.env").read_bytes() == on.read_bytes()
        assert {k: v for k, v in made.items() if k not in ("userUploads", "configurationReadiness")} == {k: v for k, v in api.items() if k != "configurationReadiness"}
        start_gate(t, now, "now", True)  # a server without uploads is never held back by this
        assert "쓰기 증거가 없습니다" in start_gate(t, on, "on", False)
        # The two regular jobs, from the product's own unit files.
        current = Path("/opt/saintvision/current")
        current.exists() or current.symlink_to(REPO)
        for unit in (REPO / "tests/order-units").glob("sv-upload-*"):
            put(Path("/etc/systemd/system") / unit.name, unit.read_bytes(), 0o644)
        put(SHARED / "maintain.sh", (REPO / "tests/order-units/maintain.sh").read_bytes(), 0o700)
        Path("/run/sv-upload-proof").mkdir(mode=0o755, exist_ok=True)
        run("systemctl", "daemon-reload")
        run("systemctl", "start", "sv-upload-writer.service")
        assert subprocess.run(["systemctl", "start", "sv-upload-maintain.service"], capture_output=True, stdin=subprocess.DEVNULL).returncode, "no limits: maintenance must fail"
        assert "UPLOADS_NOT_PROVED" in start_gate(t, on, "on", False)
        # NB-185b itself takes the placed connection file of the real database name: login.py tests it. Here only its product command sets the limits.
        t.no("no connection file", "NB-185b", limits("check"))
        confirm = re.search(r'"confirm": "([0-9a-f]{24})"', allow("--check"))[1]
        allow("--apply", "--confirm", confirm, "--reason", "synthetic capacity")
        note("FACT the limits were set by the product command, not by NB-185b")
        run("systemctl", "start", "sv-upload-writer.service")
        run("systemctl", "start", "sv-upload-maintain.service")
        run("systemctl", "start", "sv-upload-writer.timer", "sv-upload-maintain.timer")
        start_gate(t, on, "on", True)
        serve(on)
        t.ok("NB-186", check("on"), "UPLOADS_ON")
        # A real file, then the stored model of guide 05.
        at, body = f"/v1/projects/{project}/storage", os.urandom(4096)
        status, limit = call("GET", at + "/uploads/limits", actors[0])
        assert status == 200, limit
        status, begun = call("POST", at + "/uploads", actors[0], dict(name="weights.bin", sizeBytes=len(body)), "weights")
        assert status == 201, begun
        url = at + "/uploads/" + begun["uploadId"]
        status, part = call("PUT", url + "/parts/0", actors[0], body, kind="application/octet-stream")
        assert status == 200, part
        assert call("POST", url + "/complete", actors[0], {})[0] in (200, 202)
        for _ in range(30):
            state = call("GET", url, actors[0])[1]
            if state["state"] == "ready":
                break
            time.sleep(1)
        file = state["file"]
        content = f"{at}/files/{file['objectId']}/versions/{file['versionId']}/content"
        assert file["sha256"] == sha256(body).hexdigest() and call("GET", content, actors[0])[1] == body
        note("UPLOADED", len(body))
        versions = f"/v1/projects/{project}/models/{model}/versions"
        status, created = call("POST", versions, actors[1], dict(version="2.0.0", producedByRunId=seed["run_id"], contentSha256=file["sha256"], byteSize=len(body)), "register")
        assert status == 201, created
        status, measured = call("POST", versions + "/2.0.0/storage-measurement", actors[1], dict(fileUri=file["uri"]), "measure")
        assert status == 201 and measured["evidenceKind"] == "stored-object-v1", measured
        with owner_engine.begin() as c:  # as the product's own test: the earlier lineage and retention are supplied
            row = dict(v=created["modelVersionId"], old=seed["version_id"])
            c.execute(sql("INSERT INTO model_lineage(tenant_id,model_version_id,kind,subject_id) SELECT tenant_id,:v,kind,subject_id FROM model_lineage WHERE model_version_id=:old"), row)
            c.execute(sql("UPDATE model_versions SET retention_pinned_until=clock_timestamp()+interval '1 year' WHERE model_version_id=:v"), row)
        status, committed = call("POST", versions + "/2.0.0/storage-commitment", actors[1], DECLARATION, "confirm")
        assert status == 201 and committed["manifestHash"], committed
        note("STORED_MODEL_COMMITTED")
        # The jobs stop: new uploads close, files stay readable, the check says so.
        run("systemctl", "stop", "sv-upload-writer.timer", "sv-upload-maintain.timer")
        time.sleep(65)
        t.no("the regular jobs stopped", "NB-186", check("on"), "정기 작업이 켜져 있지 않습니다", 3)
        status, closed = call("POST", at + "/uploads", actors[0], dict(name="later.bin", sizeBytes=3), "later")
        assert status == 503 and call("GET", content, actors[0])[1] == body, (status, closed)
        run("systemctl", "start", "sv-upload-writer.timer", "sv-upload-maintain.timer", "sv-upload-writer.service", "sv-upload-maintain.service")
        t.ok("NB-186", check("on"), "UPLOADS_ON")
        t.no("on without the decision", "NB-186", check("off"), "UPLOADS_ON_BUT_NOT_DECIDED", 3)
        # Both timers run, but the writer's own job fails: the evidence grows old.
        broken = Path("/etc/systemd/system/sv-upload-writer.service.d")
        broken.mkdir()
        (broken / "fail.conf").write_text("[Service]\nExecStart=\nExecStart=/bin/false\n")
        run("systemctl", "daemon-reload")
        time.sleep(70)
        t.no("old evidence under running timers", "NB-186", check("on"), "UPLOADS_NOT_PROVED", 3)
        (broken / "fail.conf").unlink()
        broken.rmdir()
        run("systemctl", "daemon-reload")
        run("systemctl", "reset-failed", "sv-upload-writer.service")
        run("systemctl", "start", "sv-upload-writer.service", "sv-upload-maintain.service")
        t.ok("NB-186", check("on"), "UPLOADS_ON")
        # Back to the configuration without uploads: stored files are closed too, and open again when it is on again.
        t.no("on again", "NB-185a", values("on", "again", env=on, source=box / "on"), "이미 그 상태입니다")
        t.no("another source folder", "NB-185a", values("off", "off", env=on), "SOURCE가 지금 서버의 설정과 다릅니다")
        t.ok("NB-185a", values("off", "off", env=on, source=box / "on"), "UPLOAD_CONFIG_READY off off-api off-worker", limit=240)
        start_gate(t, box / "off.env", "off", True)
        serve(box / "off.env")
        t.no("turned off", "NB-186", check("on"), "UPLOADS_OFF", 3)
        # The file says on, the running server does not know it: valid evidence must not be enough.
        held = Path(run("docker", "volume", "inspect", "--format", "{{.Mountpoint}}", "off-api")) / "api.json"
        kept = held.read_bytes()
        held.write_bytes((box / "on/api.json").read_bytes())
        assert call("GET", at + "/uploads/limits", actors[0])[0] == 503
        t.no("only the file says on", "NB-186", check("on"), "UPLOADS_CONFIG_CHANGED", 3)
        held.write_bytes(kept)
        # Changed in the very second the server started, after the start: refused for both words.
        for _ in range(8):
            run("docker", "restart", "-t", "5", "saintvision-control-plane")
            held.write_bytes(kept)
            began = run("docker", "inspect", "--format", "{{.State.StartedAt}}", "saintvision-control-plane")
            changed = datetime.datetime.fromtimestamp(held.stat().st_mtime, datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%S")
            if changed == began[:19]:
                break
        else:
            raise AssertionError("no change within the second of the start")
        t.no("changed in the second of the start", "NB-186", check("off"), "UPLOADS_CONFIG_CHANGED", 3)
        t.no("changed in the second of the start", "NB-186", check("on"), "UPLOADS_CONFIG_CHANGED", 3)
        run("docker", "restart", "-t", "5", "saintvision-control-plane")
        serve(box / "off.env")
        t.ok("NB-186", check("off"), "UPLOADS_OFF_AS_DECIDED")
        # The block's own Python with other spellings of the start time: only UTC with Z and one to nine digits is read.
        inner = BLOCKS["NB-186"]["text"].split("<<'PY'", 1)[1].split("\n", 1)[1].split("\nPY\n", 1)[0]
        late = "2099-01-02T03:04:05"
        for start, want in ((late + "Z", 0), (late + ".1Z", 0), (late + ".123456789Z", 0), (late, 4), (late + ".Z", 4), (late + ".1234567890Z", 4),
                            (late + ".123456789+09:00", 4), (late + "+09:00", 4), (late + ".1ZZ", 4), (late + ".1Z\n", 4), (late + ".１Z", 4), ("2099-13-02T03:04:05Z", 4)):
            got = subprocess.run(["docker", "exec", "-i", "saintvision-control-plane", "python", "-B", "-", "off", start], input=inner.encode(), capture_output=True, timeout=60)
            assert got.returncode == want and (b"UPLOADS_NOT_PROVED" in got.stdout) == (want == 4), (start, got.returncode, got.stdout[-200:])
        note("START_TIME_FORMS 12")
        status, closed = call("POST", at + "/uploads", actors[0], dict(name="after.bin", sizeBytes=3), "after")
        read, listed = call("GET", content, actors[0]), call("GET", at + "/files", actors[0])
        assert (status, read[0], listed[0]) == (503, 503, 503), (status, closed, read[0], listed[0])
        serve(on)
        assert call("GET", content, actors[0]) == (200, body)
        note("OFF", status, "ON_AGAIN 200")
        emergency(t, owner_engine, app_engine, kernel_dsn, tenant, project, epoch, now, box, image, ended, compose, call, actors[0])
    note("uploads PASS")
