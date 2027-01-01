"""The S4 server configuration: two existing volumes in, a new folder, three new volumes and a new environment file out."""
import datetime
import hashlib
import json
from pathlib import Path
import subprocess
import sys
import time
from uuid import uuid4

from cryptography import x509
from cryptography.hazmat.primitives import serialization as ser
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from cryptography.x509.oid import NameOID
import jwt

from common import PRIVATE, PY, REPO, Site, note, run

API, WORK, BASE, IMAGE = "/run/saintvision", "/run/saintvision-worker", "/var/lib/saintvision/", "founding-api:trial"
NOW = datetime.datetime.now(datetime.timezone.utc)
ISSUER, PORTAL, TENANT = "https://login.invalid/realm", "https://portal.invalid", str(uuid4())


def put(path, raw):
    path.touch(0o600)
    path.write_bytes(raw if isinstance(raw, bytes) else json.dumps(raw).encode())
    return path


def pem(key):
    return key.private_bytes(ser.Encoding.PEM, ser.PrivateFormat.PKCS8, ser.NoEncryption())


def issue(name, parent=None, ca=True, start=-1, end=72):
    key = Ed25519PrivateKey.generate()
    subject = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, name)])
    cert = (x509.CertificateBuilder().subject_name(subject).issuer_name(parent[1].subject if parent else subject).public_key(key.public_key())
            .serial_number(x509.random_serial_number()).not_valid_before(NOW + datetime.timedelta(hours=start)).not_valid_after(NOW + datetime.timedelta(hours=end))
            .add_extension(x509.BasicConstraints(ca=ca, path_length=None), critical=True).sign(parent[0] if parent else key, None))
    return key, cert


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


def main():
    PRIVATE.mkdir(mode=0o700, exist_ok=True)
    box = PRIVATE / "s4"
    box.mkdir(mode=0o700)
    image = run("docker", "image", "inspect", "--format", "{{.Id}}", IMAGE)
    old = box / "old"
    old.mkdir(mode=0o700)
    past = issue("old root")
    before = issue("old server", past, ca=False)

    def tls(root, tag):
        return dict(ca_file=f"{root}/{tag}-ca.pem", certificate_file=f"{root}/{tag}-cert.pem", key_file=f"{root}/{tag}-key.pem")
    target = dict(nodeId="nod_" + "0" * 26, resources=dict(cpu="c", memory="m"), profile=dict(version="training:renewable:2"), policyVersion="policy-v1",
                  signingKeyFile=API + "/signer.pem", workingRoot=BASE + "working")
    api = dict(identity=dict(tenant_id=TENANT, issuer=ISSUER, audience="synthetic", client_ids=["synthetic-web"], jwks_file=API + "/jwks.json"),
               allowedOrigins=["https://web.invalid"], business=True, workspace=dict(target, tls=tls(API, "api"), snapshotObjectRoot=BASE + "objects", restoreRoot=BASE + "restore"))
    worker = dict(tenantId=TENANT, tls=tls(WORK, "worker"), outputRoot=BASE + "objects",
                  renewal=dict(keyFiles=[WORK + "/renewal.pem"], policyVersions=["policy-v1"], profileVersions=["training:renewable:2"]))
    put(old / "jwks.json", jwks(2))
    for name in ("signer.pem", "renewal.pem"):
        put(old / name, pem(Ed25519PrivateKey.generate()))
    for tag in ("api", "worker"):
        for kind, raw in (("ca", text(past[1])), ("cert", text(before[1])), ("key", pem(before[0]))):
            put(old / f"{tag}-{kind}.pem", raw)
    dsn = put(box / "runtime.dsn", b"host=saintvision-postgres port=5432 dbname=saintvision user=synthetic password=synthetic-secret-value")

    def prepare(tag, api, worker):
        put(old / "api.json", api)
        put(old / "worker.json", worker)
        done = subprocess.run([PY, "-B", REPO / "tools/prepare_server_config.py", "--directory", old, "--volume", f"{tag}-api", "--worker-volume", f"{tag}-worker",
                               "--image", image, "--observer-dsn-file", dsn], capture_output=True, timeout=240, stdin=subprocess.DEVNULL)
        if done.returncode:
            note("FAIL prepare", tag, done.stderr.decode()[-600:])
            raise AssertionError(tag)

    def containers(tag):
        for name, root, part in (("control-plane", API, "api"), ("worker", WORK, "worker")):
            subprocess.run(["docker", "rm", "-f", "saintvision-" + name], capture_output=True, timeout=60)
            run("docker", "create", "--name", "saintvision-" + name, "--mount", f"type=volume,source={tag}-{part},target={root},readonly", IMAGE)
    prepare("bare", {k: v for k, v in api.items() if k not in ("workspace", "business")}, worker)
    prepare("poor", api, {k: v for k, v in worker.items() if k != "renewal"})
    prepare("now", api, worker)
    env = put(box / "now.env", b"INV_LOCAL_MODELS=0\nINV_CONFIG_VOLUME=now-api\nINV_WORKER_CONFIG_VOLUME='now-worker'\nPOSTGRES_PASSWORD=synthetic-other-secret\n")
    poor = put(box / "poor.env", env.read_bytes().replace(b"now-", b"poor-"))
    bare = put(box / "bare.env", env.read_bytes().replace(b"now-", b"bare-"))
    twice = put(box / "twice.env", env.read_bytes() + b"INV_CONFIG_VOLUME=now-api\n")
    root = issue("new root")
    middle = issue("new issuing", root)
    leaf = issue("new server", middle, ca=False)
    late = issue("late server", middle, ca=False, start=-3, end=-1)
    product = Ed25519PrivateKey.generate()
    files = dict(ca=put(box / "ca.pem", text(root[1])), cert=put(box / "cert.pem", text(leaf[1], middle[1])), key=put(box / "key.pem", pem(leaf[0])),
                 product=put(box / "product.pem", pem(product)), jwks=put(box / "jwks.json", jwks(6)))

    def values(step, tag="next", **change):
        row = dict(env=env, **files)
        row.update(change)
        return {"check 또는 make": step, "지금 서버를 켤 때 쓴 환경 파일의 절대 경로": row["env"], "승인된 backend 이미지의 sha256: ID": image,
                "포털 주소. https:// 로 시작하고 끝에 /가 없음": PORTAL, "S3의 루트 공개 인증서 파일": row["ca"],
                "S3의 임시 서버 인증서 파일. 발급 CA 인증서가 이어져 있음": row["cert"], "S3에서 만든 서버 개인키 파일": row["key"],
                "NB-145의 product.pem 절대 경로": row["product"], "새로 받아 대조한 로그인 공개키 묶음 jwks.json": row["jwks"],
                "실행용 접속 문자열 파일의 절대 경로": dsn, "새로 만들 S4 설정 폴더의 절대 경로": box / tag, "새로 만들 환경 파일의 절대 경로": box / (tag + ".env"),
                "새 API 설정 볼륨 이름": tag + "-api", "새 worker 설정 볼륨 이름": tag + "-worker"}
    with Site(pc3=True, hide=["synthetic-secret-value", "synthetic-other-secret"]) as t:
        containers("poor")
        out = t.no("no renewal list", "NB-184", values("check", env=poor), "GAP worker.json에 허가 갱신 키가 없음")
        assert "GAP worker.json의 갱신 목록" in out
        t.no("another volume in use", "NB-184", values("check"), "실제로 쓰는 볼륨과 다릅니다")
        containers("bare")
        out = t.no("no workspace and no business", "NB-184", values("check", env=bare), "(workspace) 설정이 없음")
        assert "(business) 설정이 없음" in out
        t.no("made without them", "NB-184", values("make", env=bare), "아무것도 바꾸지 않았습니다")
        assert not (box / "next").exists()
        containers("now")
        t.no("a line twice", "NB-184", values("check", env=twice), "정확히 한 번")
        t.ok("NB-184", values("check"), "OLD_CONFIG_USABLE")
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
        t.ok("NB-184", values("make"), "S4_CONFIG_READY next-api next-worker", limit=240)
        t.no("the same names again", "NB-184", values("make"), "아직 없는 절대 경로", 2)
    assert (tree(old), (volume("now-api"), volume("now-worker"), env.read_bytes())) == (kept, held)
    new = json.loads((box / "next/api.json").read_bytes())
    assert new["approvalLogin"] == dict(portalOrigin=PORTAL, receiptKeyFile=API + "/product-receipt.pem") and new["allowedOrigins"] == ["https://web.invalid", PORTAL]
    assert {k: v for k, v in new.items() if k not in ("approvalLogin", "allowedOrigins")} == {k: v for k, v in api.items() if k != "allowedOrigins"}
    made = tree(box / "next")
    for name, source in (("api-ca.pem", "ca"), ("worker-ca.pem", "ca"), ("api-cert.pem", "cert"), ("worker-cert.pem", "cert"), ("api-key.pem", "key"),
                         ("worker-key.pem", "key"), ("product-receipt.pem", "product"), ("jwks.json", "jwks")):
        assert made[name] == hashlib.sha256(files[source].read_bytes()).hexdigest(), name
    assert {n: made[n] for n in ("signer.pem", "renewal.pem")} == {n: kept[n] for n in ("signer.pem", "renewal.pem")}
    first, second = volume("next-api"), volume("next-worker")
    assert {**first, **second} == made and not set(first) & set(second)
    assert (box / "next.env").read_bytes() == env.read_bytes().replace(b"'now-worker'", b"next-worker").replace(b"now-", b"next-")
    assert (box / "next.env").stat().st_mode & 0o777 == 0o600
    note("config PASS")


if __name__ == "__main__":
    try:
        main()
    except BaseException as error:
        note("FAIL", type(error).__name__, "line", error.__traceback__.tb_next.tb_lineno, str(error)[:600])
        raise
    sys.exit(0)
