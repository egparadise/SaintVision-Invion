"""The S4 server configuration: two volumes of the real 0074 release in, a new folder, three volumes and an environment file out."""
import base64
import datetime
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import time
from uuid import uuid4

from cryptography import x509
from cryptography.hazmat.primitives import serialization as ser
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from cryptography.x509.oid import NameOID, ExtendedKeyUsageOID
import jwt

from common import BLOCKS, PRIVATE, PY, REPO, Site, note, run

API, WORK, BASE, IMAGE = "/run/saintvision", "/run/saintvision-worker", "/var/lib/saintvision/", "founding-api:trial"
# The release that served schema 0074, built from its own commit; its tool made the volumes it used.
OLD, OLD_REPO = "old74:trial", Path("/opt/saintvision/old74")
NOW = datetime.datetime.now(datetime.timezone.utc)
ISSUER, PORTAL, TENANT = "https://login.invalid/realm", "https://portal.invalid", str(uuid4())


def put(path, raw):
    path.touch(0o600)
    path.write_bytes(raw if isinstance(raw, bytes) else json.dumps(raw).encode())
    return path


def pem(key):
    return key.private_bytes(ser.Encoding.PEM, ser.PrivateFormat.PKCS8, ser.NoEncryption())


def issue(name, parent=None, ca=True, start=-1, end=72, uri=None):
    key = Ed25519PrivateKey.generate()
    subject = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, name)])
    made = (x509.CertificateBuilder().subject_name(subject).issuer_name(parent[1].subject if parent else subject).public_key(key.public_key())
            .serial_number(x509.random_serial_number()).not_valid_before(NOW + datetime.timedelta(hours=start)).not_valid_after(NOW + datetime.timedelta(hours=end))
            .add_extension(x509.BasicConstraints(ca=ca, path_length=None), critical=True))
    if uri:  # what the product puts into a control certificate; the observer refuses any other
        made = (made.add_extension(x509.SubjectAlternativeName([x509.UniformResourceIdentifier(uri)]), critical=False)
                .add_extension(x509.ExtendedKeyUsage([ExtendedKeyUsageOID.SERVER_AUTH, ExtendedKeyUsageOID.CLIENT_AUTH]), critical=False))
    return key, made.sign(parent[0] if parent else key, None)


def text(*certs):
    return b"".join(c.public_bytes(ser.Encoding.PEM) for c in certs)


def jwks(days, issuer=ISSUER):
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    row = json.loads(jwt.algorithms.RSAAlgorithm.to_jwk(key.public_key()))
    row.update(kid=uuid4().hex, alg="RS256", use="sig", key_ops=["verify"])
    row.pop("key_ops")
    return dict(issuer=issuer, expiresAt=int(time.time() + days * 86400), keys=[row])


def tree(folder):
    return {p.name: hashlib.sha256(p.read_bytes()).hexdigest() for p in sorted(folder.iterdir())}


def volume(name):
    code = "import hashlib,json,pathlib;print(json.dumps({p.name:hashlib.sha256(p.read_bytes()).hexdigest() for p in pathlib.Path('/v').iterdir()}))"
    return json.loads(run("docker", "run", "--rm", "--network", "none", "--mount", f"type=volume,source={name},target=/v,readonly", IMAGE, "python", "-c", code))


STARTED_EPOCH = str(uuid4())


def started(image, api, worker):
    """Does this image's own start code accept these volumes? It reaches only the synthetic database, over that container's loopback."""
    code = ("import json\n"
            "from inv.app import create_configured_app\n"
            "from inv.identity import trusted_file\n"
            "from inv.worker import validated_worker_configuration\n"
            "def tried(call):\n"
            "    try: call(); return 'ok'\n"
            "    except Exception as e: return 'refused %s / %s' % (type(e).__name__, type(e.__context__).__name__)\n"
            "print('RESULT'+json.dumps([tried(create_configured_app), tried(lambda: validated_worker_configuration(trusted_file('/run/saintvision-worker/worker.json')))]))")
    dsn = "postgresql+psycopg://{}:synthetic@127.0.0.1:5432/saintvision"
    args = ["docker", "run", "--rm", "--network", "container:saintvision-postgres", "--user", "65532:65532", "-e", "INV_API_CONFIG=" + API + "/api.json", "-e", "INV_RUNTIME_DSN=" + dsn.format("runtime").replace("+psycopg", ""),
            "-e", "INV_BUSINESS_DSN=" + dsn.format("business"), "-e", "INV_RECOVERY_EPOCH=" + STARTED_EPOCH]
    for name in ("working", "objects", "restore"):
        args += ["--tmpfs", BASE + name + ":uid=65532,gid=65532,mode=0700"]
    for name, root in ((api, API), (worker, WORK)):
        args += ["--mount", f"type=volume,source={name},target={root},readonly"]
    out = run(*args, image, "python", "-c", code)
    return json.loads(out.rsplit("RESULT", 1)[1])


def main():
    PRIVATE.mkdir(mode=0o700, exist_ok=True)
    box = PRIVATE / "s4"
    box.mkdir(mode=0o700)
    image, before74 = (run("docker", "image", "inspect", "--format", "{{.Id}}", name) for name in (IMAGE, OLD))
    old = box / "old"
    old.mkdir(mode=0o700)
    past = issue("old root")
    before = issue("old server", past, ca=False)

    def tls(root, tag):
        return dict(ca_file=f"{root}/{tag}-ca.pem", certificate_file=f"{root}/{tag}-cert.pem", key_file=f"{root}/{tag}-key.pem")
    target = dict(nodeId="nod_" + "0" * 26, resources=dict(cpu="res_" + "0" * 26, memory="res_" + "0" * 25 + "1"), policyVersion="policy-v1",
                  profile=dict(version="training:1", images=["sha256:" + "a" * 64], executables=["/usr/local/bin/python3"], max_cpu_millis=500, max_memory_bytes=67108864),
                  signingKeyFile=API + "/signer.pem", workingRoot=BASE + "working")
    bare = dict(identity=dict(tenant_id=TENANT, issuer=ISSUER, audience="sv-api", client_ids=["sv-portal"], jwks_file=API + "/jwks.json"), allowedOrigins=["https://web.invalid"])
    full = dict(bare, business=True, workspace=dict(target, tls=tls(API, "api"), snapshotObjectRoot=BASE + "objects", restoreRoot=BASE + "restore"))
    worker = dict(tenantId=TENANT, tls=tls(WORK, "worker"), outputRoot=BASE + "objects")
    put(old / "jwks.json", jwks(2))
    for name in ("signer.pem", "odd-renewal.pem"):
        put(old / name, pem(Ed25519PrivateKey.generate()))
    for tag in ("api", "worker"):
        for kind, raw in (("ca", text(past[1])), ("cert", text(before[1])), ("key", pem(before[0]))):
            put(old / f"{tag}-{kind}.pem", raw)
    dsn = put(box / "runtime.dsn", b"host=saintvision-postgres port=5432 dbname=saintvision user=synthetic password=synthetic-secret-value")

    def prepare(tag, api, worker, root=OLD_REPO, using=before74):
        put(old / "api.json", api)
        put(old / "worker.json", worker)
        done = subprocess.run([PY, "-B", root / "tools/prepare_server_config.py", "--directory", old, "--volume", f"{tag}-api", "--worker-volume", f"{tag}-worker", "--image", using],
                              capture_output=True, timeout=240, stdin=subprocess.DEVNULL)
        return done.returncode == 0

    def containers(tag, api_image=OLD, worker_image=OLD):
        for name, root, part, using in (("control-plane", API, "api", api_image), ("worker", WORK, "worker", worker_image)):
            subprocess.run(["docker", "rm", "-f", "saintvision-" + name], capture_output=True, timeout=60)
            run("docker", "create", "--name", "saintvision-" + name, "--mount", f"type=volume,source={tag}-{part},target={root},readonly", using)
    renewal = dict(keyFiles=[WORK + "/odd-renewal.pem"], policyVersions=["policy-v1"], profileVersions=["training:1"])
    assert prepare("bare", bare, worker) and prepare("now", full, worker)
    assert not prepare("never", full, dict(worker, renewal=renewal)), "the 0074 tool must refuse a renewal"
    assert prepare("odd", full, dict(worker, renewal=renewal), REPO, image) and prepare("early", dict(full, userUploads=False), worker, REPO, image)
    other = lambda **change: dict(full, identity=dict(full["identity"], **change))
    assert prepare("two", other(client_ids=["sv-portal", "synthetic-web"]), worker) and prepare("one", other(client_ids=["synthetic-web"]), worker) and prepare("heard", other(audience="synthetic"), worker)
    assert prepare("shut", dict(full, business=False), worker)
    assert prepare("moved", full, dict(worker, outputRoot=BASE + "elsewhere"))
    # The data services only lend their volume names and the image that is running.
    server, root = os.environ["MINIO_IMAGE"], ("synthetic-root", "synthetic-root-secret")
    donor = json.loads(run("docker", "image", "inspect", "--format", "{{json .RepoDigests}}", server))[0]
    run("docker", "network", "create", "synthetic-net")
    run("docker", "run", "-d", "--name", "saintvision-minio", "--network", "synthetic-net", "--network-alias", "minio", "-e", "MINIO_ROOT_USER=" + root[0], "-e", "MINIO_ROOT_PASSWORD=" + root[1],
        "--mount", "type=volume,source=synthetic_minio_data,target=/data", server, "server", "/data")
    run("docker", "run", "-d", "--name", "saintvision-postgres", "--network", "none", "-e", "POSTGRES_DB=saintvision", "-e", "POSTGRES_PASSWORD=synthetic-other-secret",
        "--mount", "type=volume,source=synthetic_postgres_data,target=/var/lib/postgresql/data", "postgres:16-alpine")
    sql = lambda text: run("docker", "exec", "saintvision-postgres", "psql", "-h", "127.0.0.1", "-U", "postgres", "-d", "saintvision", "-X", "-v", "ON_ERROR_STOP=1", "-Atc", text)
    for _ in range(60):
        try:
            sql("SELECT 1")
            break
        except subprocess.CalledProcessError:
            time.sleep(1)
    sql("CREATE SCHEMA inv; " + " ".join(f"CREATE TABLE inv.workspace_{name}(x int);" for name in ("checkouts", "edits", "restores", "starts", "resumptions")) + " CREATE TABLE inv.storage_objects(provider_id text, state text);")
    wanted = set(re.findall(r"\$\{([A-Z0-9_]+):\?", (OLD_REPO / "docker-compose.prod.yml").read_text("utf-8")))
    later = set(re.findall(r"\$\{([A-Z0-9_]+):\?", (REPO / "docker-compose.prod.yml").read_text("utf-8"))) - wanted
    assert later == {"INV_POSTGRES_VOLUME", "INV_MINIO_VOLUME", "INV_MINIO_IMAGE"}, later
    plain = "".join(f"{name}=synthetic-other-secret\n" for name in sorted(wanted - {"INV_CONFIG_VOLUME", "INV_WORKER_CONFIG_VOLUME"}))
    plain += "INV_RELEASE_COMPOSE_PROJECT=synthetic\n"
    envs = {tag: put(box / (tag + "-old.env"), f"INV_LOCAL_MODELS=0\nINV_CONFIG_VOLUME={tag}-api\nINV_WORKER_CONFIG_VOLUME='{tag}-worker'\n{plain}".encode()) for tag in ("bare", "now", "odd", "early", "moved", "two", "one", "heard", "shut")}
    env = envs["now"]
    twice = put(box / "twice.env", env.read_bytes() + b"INV_CONFIG_VOLUME=now-api\n")
    short = put(box / "short.env", env.read_bytes().replace(b"POSTGRES_PASSWORD=synthetic-other-secret\n", b""))
    wrong = put(box / "wrong.env", env.read_bytes() + b"INV_POSTGRES_VOLUME=another\n")
    added = f"INV_POSTGRES_VOLUME=synthetic_postgres_data\nINV_MINIO_VOLUME=synthetic_minio_data\nINV_MINIO_IMAGE={donor}\n".encode()
    complete = put(box / "complete.env", env.read_bytes() + added)
    root = issue("new root")
    middle = issue("new issuing", root)
    leaf = issue("new server", middle, ca=False)
    late = issue("late server", middle, ca=False, start=-3, end=-1)
    product = Ed25519PrivateKey.generate()
    files = dict(ca=put(box / "ca.pem", text(root[1])), cert=put(box / "cert.pem", text(leaf[1], middle[1])), key=put(box / "key.pem", pem(leaf[0])),
                 product=put(box / "product.pem", pem(product)), jwks=put(box / "jwks.json", jwks(6)))

    def values(step, tag="next", **change):
        row = dict(env=env, policy="policy-v1", profile="training:renewable:2", space="keep", business="keep", minio=donor, store="local", key_file="none", **files)
        row.update(change)
        return {"check, env, make 가운데 하나": step, "지금 서버를 켤 때 쓴 환경 파일의 절대 경로": row["env"], "승인된 backend 이미지의 sha256: ID": image,
                "포털 주소. https:// 로 시작하고 끝에 /가 없음": PORTAL, "허가를 갱신할 승인된 정책 이름": row["policy"], "허가를 갱신할 승인된 실행 프로필 이름": row["profile"],
                "옛 설정에 작업 공간이 있으면 keep, 없으면 later": row["space"], "옛 설정에 업무 기능이 있으면 keep, 없으면 on": row["business"],
                "옛 환경 파일에 INV_MINIO_IMAGE가 있으면 none, 없으면 승인된 저장소@sha256:64자": row["minio"], "S3의 루트 공개 인증서 파일": row["ca"],
                "check가 S0_DECISION에 낸 STORE. remote, start, local 가운데 하나": row["store"], "NB-188이 만든 object-store.json의 절대 경로. 없으면 none": row["key_file"],
                "S3의 임시 서버 인증서 파일. 발급 CA 인증서가 이어져 있음": row["cert"], "S3에서 만든 서버 개인키 파일": row["key"],
                "NB-145의 product.pem 절대 경로": row["product"], "새로 받아 대조한 로그인 공개키 묶음 jwks.json": row["jwks"],
                "실행용 접속 문자열 파일의 절대 경로": dsn, "새로 만들 S4 설정 폴더의 절대 경로": box / tag, "새로 만들 환경 파일의 절대 경로": box / (tag + ".env"),
                "새 API 설정 볼륨 이름": tag + "-api", "새 worker 설정 볼륨 이름": tag + "-worker"}
    with Site(pc3=True, hide=["synthetic-secret-value", "synthetic-other-secret", "synthetic-root-secret", "synthetic-writer-secret"]) as t:
        for tag, words in (("odd", "worker.json renewal"), ("early", "api.json userUploads")):
            containers(tag)
            t.no("a key 0074 never took", "NB-184", values("check", env=envs[tag]), "옛 설정에 있습니다: " + words)
        containers("moved")
        t.no("another output folder", "NB-184", values("check", env=envs["moved"]), "GAP 결과 저장 경로(outputRoot)")
        for tag, label, words in (("two", "a second login client", "GAP 보통 로그인 목록(client_ids)"), ("one", "another login client", "GAP 보통 로그인 목록(client_ids)"),
                                  ("heard", "another audience", "GAP 보통 로그인 목록(client_ids)"), ("shut", "business written as off", "GAP 업무 기능(business)")):
            containers(tag)
            t.no(label, "NB-184", values("check", env=envs[tag]), words)
        t.no("another volume in use", "NB-184", values("check"), "실제로 쓰는 볼륨과 다릅니다")
        containers("now", worker_image=IMAGE)
        t.no("a server that is not 0074", "NB-184", values("check"), "0074와 다릅니다: saintvision-worker")
        containers("bare")
        choice = dict(env=envs["bare"], space="later", business="on")
        out = t.no("no workspace and no business, undecided", "NB-184", values("check", env=envs["bare"]), "GAP SPACE가 옛 설정과 다름")
        assert "GAP BUSINESS가" in out and "S0_DECISION SPACE=later BUSINESS=on STORE=local" in out
        folder = Path(BASE + "restore/generation-synthetic")
        folder.mkdir(parents=True)
        t.no("restored files without a workspace", "NB-184", values("check", **choice), "작업 데이터가 남아 있음: restore")
        folder.rmdir()
        sql("INSERT INTO inv.workspace_edits VALUES (1)")
        t.no("workspace rows without a workspace", "NB-184", values("make", **choice), "작업 데이터가 남아 있음: DB 기록 1개")
        sql("DELETE FROM inv.workspace_edits")
        t.no("made undecided", "NB-184", values("make", env=envs["bare"]), "아무것도 바꾸지 않았습니다")
        assert not (box / "next").exists()
        t.ok("NB-184", values("check", **choice), "OLD_CONFIG_USABLE")
        t.ok("NB-184", values("make", "plain", **choice), "S4_CONFIG_READY plain-api plain-worker", limit=240)
        containers("now")
        for label, change, words, code in (
                ("no policy name", dict(policy=""), "POLICY와 PROFILE", 2), ("no profile name", dict(profile=""), "POLICY와 PROFILE", 2), ("no choice", dict(space=""), "SPACE는", 2),
                ("another policy", dict(policy="policy-v2"), "GAP POLICY가", None), ("another profile", dict(profile="training:1"), "GAP PROFILE이", None),
                ("the workspace left out", dict(space="later"), "GAP SPACE가", None), ("no storage image", dict(minio="none"), "GAP MINIO가", None),
                ("the storage image with another digest", dict(minio=donor.split("@")[0] + "@sha256:" + "b" * 64), "지금 켜진 저장소의 이미지가 아님", None),
                ("another storage image", dict(minio="docker.io/library/other@sha256:" + "b" * 64), "지금 켜진 저장소의 이미지가 아님", None),
                ("a line twice", dict(env=twice), "정확히 한 번", None), ("a missing line", dict(env=short), "요구하는 줄이 없음: POSTGRES_PASSWORD", None),
                ("another data volume", dict(env=wrong), "GAP INV_POSTGRES_VOLUME", None)):
            t.no(label, "NB-184", values("check", **change), words, code)
        out = t.ok("NB-184", values("check"), "S0_DECISION SPACE=keep BUSINESS=keep STORE=local")
        assert "OLD_CONFIG_USABLE" in out
        for row in ("worker.json renewal 0074 no new yes now no", "worker.json lanes 0074 no new yes now no", "api.json approvalLogin 0074 no new yes now no",
                    "api.json userUploads 0074 no new yes now no", "api.json workspace 0074 yes new yes now yes", "api.json business 0074 yes new yes now yes"):
            assert "KEY " + row in out, row
        started_in_store = stores(t, box, values, containers, sql, full, worker, old, prepare, envs)
        # The stop block and the way back call the new release's compose file with the old environment.
        compose = lambda file: subprocess.run(["bash", "-c", "set -a; . \"$1\"; docker compose -f docker-compose.prod.yml config -q", "x", file], cwd=REPO, capture_output=True, stdin=subprocess.DEVNULL).returncode
        t.ok("NB-184", values("check", env=complete, minio="none"), "OLD_CONFIG_USABLE")
        # The same image under both ways Docker writes its own registry.
        bare = donor.removeprefix("docker.io/")
        for written in (bare, "docker.io/" + bare):
            t.ok("NB-184", values("check", minio=written), "OLD_CONFIG_USABLE")
        t.no("a supplement with a gap", "NB-184", values("env", "filled", minio="none"), "GAP MINIO가")
        assert not (box / "filled.env").exists() and not (box / ".filled.env.draft").exists()
        t.ok("NB-184", values("env", "filled"), "ENV_READY")
        t.no("the same supplement again", "NB-184", values("env", "filled"), "아직 없는 절대 경로", 2)
        filled = box / "filled.env"
        assert filled.read_bytes() == env.read_bytes() + added and filled.stat().st_mode & 0o777 == 0o600 and not (box / "filled").exists()
        assert compose(env) and not compose(filled)
        t.ok("NB-184", values("env", "never", env=filled, minio="none"), "ENV_COMPLETE")
        assert not (box / "never.env").exists()
        kept, held = tree(old), (volume("now-api"), volume("now-worker"), env.read_bytes())
        for label, change, words in (
                ("another key", dict(key=put(box / "other.pem", pem(Ed25519PrivateKey.generate()))), "짝이 아닙니다"),
                ("another root", dict(ca=old / "api-ca.pem"), "이어지지 않습니다"),
                ("an ended certificate", dict(cert=put(box / "late.pem", text(late[1], middle[1])), key=put(box / "late-key.pem", pem(late[0]))), "기한이 지났거나"),
                ("an old login key set", dict(jwks=put(box / "ended.json", jwks(0))), "발급자나 기한"),
                ("another login server", dict(jwks=put(box / "foreign.json", jwks(6, "https://other.invalid"))), "발급자나 기한")):
            t.no(label, "NB-184", values("make", **change), words)
            assert not (box / "next").exists() and not (box / "next.env").exists() and not run("docker", "volume", "ls", "-q", "--filter", "name=next-")
        t.no("the signer as the product key", "NB-184", values("make", "same", product=old / "signer.pem"))
        assert not (box / "same.env").exists()
        out = t.ok("NB-184", values("make", env=filled, minio="none"), "S4_CONFIG_READY next-api next-worker", limit=240)
        assert "ENV_ADDED none" in out
        t.no("the same names again", "NB-184", values("make"), "아직 없는 절대 경로", 2)
    assert (tree(old), (volume("now-api"), volume("now-worker"), env.read_bytes())) == (kept, held)
    new, job = (json.loads((box / "next" / name).read_bytes()) for name in ("api.json", "worker.json"))
    assert new["approvalLogin"] == dict(portalOrigin=PORTAL, receiptKeyFile=API + "/product-receipt.pem") and new["allowedOrigins"] == ["https://web.invalid", PORTAL]
    assert {k: v for k, v in new.items() if k not in ("approvalLogin", "allowedOrigins")} == {k: v for k, v in full.items() if k != "allowedOrigins"}
    assert job == dict(worker, renewal=dict(keyFiles=[WORK + "/renewal-key.pem"], policyVersions=["policy-v1"], profileVersions=["training:1", "training:renewable:2"]))
    made = tree(box / "next")
    for name, source in (("api-ca.pem", "ca"), ("worker-ca.pem", "ca"), ("api-cert.pem", "cert"), ("worker-cert.pem", "cert"), ("api-key.pem", "key"),
                         ("worker-key.pem", "key"), ("product-receipt.pem", "product"), ("jwks.json", "jwks")):
        assert made[name] == hashlib.sha256(files[source].read_bytes()).hexdigest(), name
    assert made["signer.pem"] == kept["signer.pem"]
    shown = json.loads((box / "next/renewal-public.json").read_bytes())["renewalPublicKeys"]
    secret = ser.load_pem_private_key((box / "next/renewal-key.pem").read_bytes(), None)
    assert shown == [dict(state="active", publicKey=base64.b64encode(secret.public_key().public_bytes_raw()).decode())]
    first, second = volume("next-api"), volume("next-worker")
    assert {**first, **second} == {k: v for k, v in made.items() if k != "renewal-public.json"} and not set(first) & set(second)
    assert (box / "next.env").read_bytes() == env.read_bytes().replace(b"'now-worker'", b"next-worker").replace(b"now-", b"next-") + added
    assert (box / "next.env").stat().st_mode & 0o777 == 0o600
    # The start code of each release decides, not this check: new takes new, 0074 still takes its own, and never the new one.
    for group, login in (("inv_kernel", "runtime"), ("inv_app", "business")):
        for name, kind in ((group, "NOLOGIN"), (login, "LOGIN PASSWORD 'synthetic'")):
            if not sql(f"SELECT 1 FROM pg_roles WHERE rolname='{name}'"):
                sql(f"CREATE ROLE {name} {kind}")
        sql(f"GRANT {group} TO {login}")
    # What the product's own first transaction reads; the rest of the schema is not needed to accept a configuration.
    sql(f"CREATE TABLE inv.control_epoch(singleton boolean, epoch uuid); INSERT INTO inv.control_epoch VALUES (true, '{STARTED_EPOCH}'); "
        f"CREATE TABLE inv.tenant_controls(tenant_id uuid); INSERT INTO inv.tenant_controls VALUES ('{TENANT}'); "
        "GRANT USAGE ON SCHEMA inv TO inv_kernel; GRANT SELECT, UPDATE ON inv.control_epoch, inv.tenant_controls TO inv_kernel")
    seen = {name: started(*row) for name, row in dict(new=(image, "next-api", "next-worker"), plain=(image, "plain-api", "plain-worker"), store=(image, "first-api", "first-worker"), back=(before74, "now-api", "now-worker"),
                                                      barely=(before74, "bare-api", "bare-worker"), crossed=(before74, "next-api", "next-worker")).items()}
    note("STARTED", json.dumps(seen))
    assert all(seen[name] == ["ok", "ok"] for name in ("new", "plain", "store", "back", "barely")) and all(row.startswith("refused") for row in seen["crossed"])
    assert started_in_store
    five(box, image, dsn, pem(Ed25519PrivateKey.generate()), {k: v.read_bytes() for k, v in files.items()})
    limits(box, image)
    unlogged(image)
    from login_keys import login_keys
    run("bash", "-c", "docker rm -f saintvision-control-plane || true")
    login_keys(image, issue, pem, text, put, jwks)
    note("config PASS")


def unlogged(image):
    """The helper that reads a whole configuration prints it to the caller only. The marker is synthetic."""
    marker, held = "synthetic-" + "q" * 24, {}
    for name, more in (("held", []), ("quiet", ["--log-driver=none"])):
        out = run("docker", "run", *more, "--name", "log-" + name, "--network", "none", "--entrypoint", "python", image, "-c", f"print('{marker}')")
        where = run("docker", "inspect", "--format", "{{.LogPath}}", "log-" + name)
        again = subprocess.run(["docker", "logs", "log-" + name], capture_output=True, stdin=subprocess.DEVNULL)
        held[name] = (out == marker, bool(where) and marker in Path(where).read_text(), marker.encode() in again.stdout)
        run("docker", "rm", "log-" + name)
    assert held == dict(held=(True, True, True), quiet=(True, False, False)), held
    blocks = json.loads((Path(__file__).parent / "blocks.json").read_text("utf-8"))["blocks"]
    for name in ("NB-184", "NB-185a", "NB-155"):  # every block that reads a whole configuration
        text = blocks[name]["text"]
        reads = [text[m.start():m.start() + 420] for m in re.finditer(r'docker(?:\(| )"?run', text)]
        reads = [r for r in reads if "readonly,volume-nocopy" in r and "/bin/grep" not in r]
        assert reads and all("--log-driver=none" in r for r in reads), name
    note("OK configuration readers leave nothing in the engine's logs")


def stores(t, box, values, containers, sql, full, worker, old, prepare, envs):
    """Where results are kept now: the three cases, and a first result in the object store for the second."""
    mc = lambda lines, text="": subprocess.run(["docker", "exec", "-i", "saintvision-minio", "sh", "-ec", 'export MC_HOST_local="http://$MINIO_ROOT_USER:$MINIO_ROOT_PASSWORD@127.0.0.1:9000"; ' + lines],
                                              input=text, text=True, check=True, capture_output=True, timeout=60)
    writer = dict(accessKeyId="synthetic-writer", secretAccessKey="synthetic-writer-secret")
    key = put(box / "object-store.json", writer)
    run("docker", "cp", REPO / "deploy/intranet/storage/product-policy.json", "saintvision-minio:/tmp/product.json")
    mc('read -r user; read -r pass; mc admin policy create local saintvision-product /tmp/product.json; printf "%s\\n%s\\n" "$user" "$pass" | mc admin user add local; mc admin policy attach local saintvision-product --user "$user"',
       "\n".join(writer.values()) + "\n")
    unmet = "S17의 파일 항목과 05의 9~11은 미충족"
    objects = Path(BASE + "objects")
    objects.mkdir(parents=True, exist_ok=True)
    out = t.ok("NB-184", values("check"), "STORE_CASE 2")
    assert "전용 쓰기 계정의 접속 파일이 없음" in out and "STORE=local STORE_PENDING" in out and unmet not in out
    t.no("the store without an account", "NB-184", values("check", store="start"), "GAP STORE가 지금 상태와 다름. 적을 값: local")
    for label, change, words in (("no bucket", {}, "버킷 saintvision-objects가 없음"), ("another secret", dict(key_file=put(box / "wrong-store.json", dict(writer, secretAccessKey="another"))), "저장소를 읽지 못함"),
                                 ("another form", dict(key_file=put(box / "odd-store.json", dict(writer, region="x"))), "접속 파일의 형식이 다름")):
        out = t.no(label, "NB-184", values("check", **dict(dict(store="start", key_file=key), **change)), "적을 값: local")
        assert "저장소로 시작할 수 없음: " in out and words in out, label
    mc("mc mb local/saintvision-objects")
    start = dict(store="start", key_file=key)
    sql("INSERT INTO inv.storage_objects VALUES ('local-bounded-v1','deleted'),('s3-compatible-v1','ready')")
    out = t.ok("NB-184", values("check", **start), "STORE_CASE 2")
    assert "S4에서 저장소로 시작함" in out and "STORE=start" in out and "STORE_PENDING" not in out and unmet not in out
    t.no("the folder kept although the store works", "NB-184", values("check", key_file=key), "적을 값: start")
    # One result anywhere is the third case, also when it appears between S0 and S4.
    sql("INSERT INTO inv.storage_objects VALUES ('local-bounded-v1','ready')")
    out = t.no("a recorded result", "NB-184", values("make", "first", **start), "적을 값: local")
    assert "STORE_CASE 3 로컬 폴더에 결과가 있음. DB 1 파일 0" in out and unmet in out and "STORE_PENDING" not in out and not (box / "first").exists()
    t.ok("NB-184", values("check", key_file=key), "STORE_CASE 3")
    sql("DELETE FROM inv.storage_objects WHERE provider_id='local-bounded-v1' AND state='ready'")
    left = put(objects / ("obj-" + "a" * 32), b"result")
    out = t.no("a result file", "NB-184", values("make", "first", **start), "적을 값: local")
    assert "DB 0 파일 1" in out and left.read_bytes() == b"result"
    left.unlink()
    out = t.ok("NB-184", values("make", "first", **start), "S4_CONFIG_READY first-api first-worker", limit=240)
    assert "STORE start" in out
    api, job = (json.loads((box / "first" / name).read_bytes()) for name in ("api.json", "worker.json"))
    assert "outputRoot" not in job and api["configurationReadiness"]["objectStore"]["bucket"] == "saintvision-objects" and "userUploads" not in api
    # The new worker's own provider, from these volumes, keeps one result and reads it back.
    code = ("import json,hashlib,uuid\n"
            "from inv.worker import _output_provider\n"
            "p=_output_provider(json.load(open('/run/saintvision-worker/worker.json')))\n"
            "at=p.locator(str(uuid.uuid4()),'prj_'+'0'*26,'run-outputs',str(uuid.uuid4())); d=hashlib.sha256(b'abc').hexdigest()\n"
            "p.put(at,b'abc',d); assert p.get(at,d,3)==b'abc'; p.delete(at); print('KEPT',p.provider_id)")
    said = run("docker", "run", "--rm", "--network", "synthetic-net", "--user", "65532:65532", "-e", "INV_API_CONFIG=" + API + "/api.json", "--mount", f"type=volume,source=first-api,target={API},readonly",
               "--mount", f"type=volume,source=first-worker,target={WORK},readonly", IMAGE, "python", "-c", code)
    assert said == "KEPT s3-compatible-v1", said
    # The first case: the old server already used the store.
    remote = dict(full, configurationReadiness=dict(objectStore=dict(api["configurationReadiness"]["objectStore"], credentialFile=API + "/old-store.json")))
    put(old / "old-store.json", writer)
    plain = {k: v for k, v in worker.items() if k != "outputRoot"}
    for tag, prefix, words in (("kept", "saintvision/product", "계획대로 켬"), ("apart", "another", "켤 수 없음")):
        remote["configurationReadiness"]["objectStore"]["prefix"] = prefix
        assert prepare(tag, remote, plain)
        containers(tag)
        file = put(box / (tag + "-old.env"), envs["now"].read_bytes().replace(b"now-", tag.encode() + b"-"))
        out = t.ok("NB-184", values("check", env=file, store="remote"), "STORE_CASE 1 이미 저장소를 씀")
        assert words in out and "STORE=remote" in out
    t.no("a store taken for a folder", "NB-184", values("check", env=file), "적을 값: remote")
    (old / "old-store.json").unlink()
    put(old / "api.json", full)
    put(old / "worker.json", worker)
    containers("now")
    return True


def limits(box, image):
    """NB-190a on this runner, NB-190c against a worker that holds the new configuration's renewal key."""
    from common import PRIVATE
    run("docker", "rm", "-f", "saintvision-worker")
    run("docker", "run", "-d", "--name", "saintvision-worker", "--user", "65532:65532", "--mount", f"type=volume,source=next-worker,target={WORK},readonly", image, "python", "-c", "import time; time.sleep(3600)")
    out = PRIVATE / "limits"
    wide, desk = "8:34359738368", "8:17179869184:34359738368"

    def values(step, sha="none", folder="none", **change):
        row = {**{f"node{n}": wide for n in range(1, 5)}, "node5": desk, "public": box / "next/renewal-public.json", **change}
        return {"table 또는 make": step, "NB-190a가 낸 node1의 값. 프로세서 수:메모리 바이트": row["node1"],
                **{f"NB-190a가 낸 node{n}의 값": row[f"node{n}"] for n in (2, 3, 4)},
                "NB-190b가 낸 node5의 값. 프로세서 수:Docker 메모리:Windows 메모리": row["node5"],
                "NB-232가 만든 설정 폴더의 renewal-public.json 절대 경로": row["public"],
                "승인된 표의 TABLE_SHA256 64자. table이면 none": sha, "파일 다섯 개를 둘 새 보호 폴더의 절대 경로. table이면 none": folder}
    with Site(pc3=True) as t:
        slot = "node1, node2, node3, node4 중 이 PC의 자리"
        said = t.ok("NB-190a", {slot: "node2"}, "RESOURCE node2 ")
        assert re.search(r"RESOURCE node2 [1-9]\d*:[1-9]\d{8,}\b", said)
        t.no("PC5 in the Linux block", "NB-190a", {slot: "node5"}, "자리를 고쳐", 2)
        said = t.ok("NB-190c", values("table"), "NODE_LIMITS_OK table")
        sha = re.search(r"TABLE_SHA256 ([0-9a-f]{64})", said)[1]
        assert "node1 | " + wide + " | 4000 | 전체의 절반 | 17179869184 | 절반 | 3 | 1500 201326592 |" in said and "node3 | " + wide + " | 4000 | 전체의 절반 | 17179869184 | 절반 | 1 | 500 67108864 |" in said and "node5 | " + desk + " | 4000 | 전체의 절반 | 8589934592 | 절반 | 3 | 1500 201326592 |" in said and not out.exists()
        t.no("another renewal key", "NB-190c", values("table", public=put(box / "other-public.json", dict(renewalPublicKeys=[dict(state="active", publicKey=base64.b64encode(b"k" * 32).decode())]))), "갱신 키와 다릅니다")
        t.no("a small PC", "NB-190c", values("table", node3="2:34359738368"), "node3의 한도가 승인된 실행 프로필 1개의 합보다 작습니다")
        t.no("room for two jobs only", "NB-190c", values("table", node2="3:34359738368"), "node2의 한도가 승인된 실행 프로필 3개의 합보다 작습니다")
        t.no("little memory", "NB-190c", values("table", node5="8:2147483648:34359738368"), "node5의 한도가 승인된 실행 프로필 3개의 합보다 작습니다")
        t.no("no Windows memory", "NB-190c", values("table", node5=wide), "NODE5는", 2)
        t.no("made without an approval", "NB-190c", values("make", folder=out), "승인된 표의 해시", 2)
        t.no("a PC changed after the approval", "NB-190c", values("make", sha, out, node4="16:34359738368"), "승인된 표와 다릅니다")
        assert not out.exists()
        t.cut("NB-190c", values("make", sha, out))
        assert not out.exists()
        said = t.ok("NB-190c", values("make", sha, out), "NODE_LIMITS_OK make")
        t.no("the same folder again", "NB-190c", values("make", sha, out), "아직 없는 OUT", 2)
    shown = dict(re.findall(r"LIMITS (node\d) ([0-9a-f]{64})", said))
    assert sorted(shown) == [f"node{n}" for n in range(1, 6)] and out.stat().st_mode & 0o777 == 0o700
    for name, want in shown.items():
        file = out / (name + ".json")
        assert hashlib.sha256(file.read_bytes()).hexdigest() == want and file.stat().st_mode & 0o777 == 0o600
    one = json.loads((out / "node5.json").read_bytes())
    assert one["maxConcurrent"] == 3 and json.loads((out / "node3.json").read_bytes())["maxConcurrent"] == 1 and one["totalMemoryBytes"] == 1 << 33 and one["renewalPublicKeys"] == json.loads((box / "next/renewal-public.json").read_bytes())["renewalPublicKeys"]
    run("docker", "rm", "-f", "saintvision-worker")
    note("OK limits for five nodes from synthetic sizes")


def five(box, image, dsn, signer, files):
    """NB-154's own lines build the workspace a bare 0074 configuration never had; the official tool then judges it."""
    home = box / "five"
    shutil.copytree(box / "plain", home)
    source = BLOCKS["NB-154"]["text"]
    lines = source[source.index("space = api.get(\"workspace\")\n"):source.index("targets = [space, *space[\"destinations\"]]\n")]
    api, worker = (json.loads((home / name).read_bytes()) for name in ("api.json", "worker.json"))
    assert "workspace" not in api
    profile = json.loads((REPO / "deploy/release/training-profile.example.json").read_bytes())
    profile["images"] = ["sha256:" + "c" * 64]
    bindings = {f"node{n}": dict(nodeId="nod_" + str(n) * 26, profile=profile, resources={k: "res_" + str(n) * 25 + d for k, d in (("cpu", "0"), ("memory", "1"))}) for n in range(1, 6)}

    def require(ok, words):
        assert ok, words
    exec(lines, dict(api=api, worker=worker, home=home, bindings=bindings, active={row["nodeId"] for row in bindings.values()}, require=require, renewal=worker["renewal"]))
    for name, raw in (("signer", signer), ("ca", files["ca"]), ("cert", files["cert"]), ("key", files["key"])):
        put(home / f"workspace-{name}.pem", raw)
    put(home / "api.json", api)
    done = subprocess.run([PY, "-B", REPO / "tools/prepare_server_config.py", "--directory", home, "--volume", "five-api", "--worker-volume", "five-worker", "--image", image, "--observer-dsn-file", dsn],
                          capture_output=True, timeout=240, stdin=subprocess.DEVNULL)
    assert not done.returncode, done.stderr.decode()[-400:]
    assert len(api["workspace"]["destinations"]) == 4 and started(image, "five-api", "five-worker") == ["ok", "ok"]


if __name__ == "__main__":
    try:
        main()
    except BaseException as error:
        note("FAIL", type(error).__name__, "line", error.__traceback__.tb_next.tb_lineno, str(error)[:600])
        raise
    sys.exit(0)
