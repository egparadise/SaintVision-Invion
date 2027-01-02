"""SYNTHETIC ONLY. RealLogin H2 fixture for the hosted field-linkage job."""
import datetime as dt
import hashlib
import json
import os
from pathlib import Path
import re
import secrets
import socket
import subprocess as sp
import tempfile
import time

BASE = Path(__file__).resolve().parent
INSTALL = Path("/opt/saintvision")
TOOL = INSTALL / "cold-backup-r7"
LIST = INSTALL / "r7.sha256"
IMAGE = "quay.io/keycloak/keycloak@sha256:4ee8200b0fd00de0e3743b48220f4feadbdb52deb29730ed804f9364bc2be23f"
ISSUER = "https://idp.test:8443/realms/saintvision"
PINS = {
    "list": "bbcd62cffa405a5348de5be2adfe71b5681fe85ada8d4ef166767dfb646002ee",
    "NB-156a": "4b804b11dc38c4fc0f912372e05d4d358d249e0a30aaa667c80c4490c23eaf51",
    "NB-156b": "93461caae0c55ae138bb18951a7eacae458afc4f92811ac043a792040b4519b0",
    "NB-156c": "9e6f975239e6f071222a4115df0fb9fe3c0a2a2bdcfa6aa8f2ebc36e7fcf337e",
}


def need(ok):
    if not ok:
        raise RuntimeError("R7_SYNTHETIC_ONLY gate failed")


def run(*args, data=b"", timeout=150):
    p = sp.run(args, input=data, capture_output=True, timeout=timeout)
    if p.returncode:
        raise RuntimeError(f"R7_SYNTHETIC_ONLY {args[0]} exit {p.returncode}")
    return p.stdout


def root(*args, **kw):
    return run("sudo", "-n", *args, **kw)


def guard():
    expected = dict(GITHUB_ACTIONS="true", RUNNER_ENVIRONMENT="github-hosted", RUNNER_OS="Linux",
                    GITHUB_REPOSITORY="egparadise/SaintVision-Invion",
                    GITHUB_REF="refs/heads/ci/codex/field-linkage", R7_SYNTHETIC_ONLY="1")
    need(all(os.getenv(k) == v for k, v in expected.items()))
    need(os.getenv("GITHUB_RUN_ID", "").isdigit() and os.uname().sysname == "Linux")
    need(not os.getenv("DOCKER_HOST") and not os.getenv("DOCKER_CONTEXT"))
    need(run("docker", "context", "inspect", "--format", "{{.Endpoints.docker.Host}}").strip()
         == b"unix:///var/run/docker.sock")
    need({x[4][0] for x in socket.getaddrinfo("idp.test", 8443)} == {"127.0.0.1"})


def sha(data):
    return hashlib.sha256(data).hexdigest()


def template(name):
    raw = (BASE / (name + ".in")).read_bytes()
    need(sha(raw) == PINS[name])
    return raw


def build(site):
    raw = json.dumps(site, sort_keys=True).encode() + b"\n"
    listing = template("list").replace(b"@SITE@", sha(raw).encode())
    contents = {"site.json": raw}
    for line in listing.decode().splitlines():
        digest, name = line.split()
        if name != "site.json":
            contents[name] = (BASE / "package" / name).read_bytes()
        need(sha(contents[name]) == digest)
    need(len(contents) == 19)
    return listing, contents


def server(self):
    guard()
    self.step("R7_SYNTHETIC_ONLY_H2")
    need(self.issuer == ISSUER)
    for path in (TOOL, LIST):
        root("test", "!", "-e", path)
        root("test", "!", "-L", path)
    need("sv-idp" not in run("docker", "ps", "-a", "--format", "{{.Names}}").decode().split())
    tag = "r7-synthetic-" + secrets.token_hex(10)
    home = "/dev/shm/" + tag
    self.r7_tag = tag
    self.r7_user = "admin"
    self.r7_password = self.secret(secrets.token_hex(32))
    self.r7_checks = {}
    root("mkdir", "-m700", home)
    root("install", "-o", "1000", "-m700", "-d", home + "/cert")
    for name in ("server-chain.pem", "server-key.pem"):
        root("install", "-o", "1000", "-m400", self.tls["idp.test"] / name, home + "/cert/" + name)
    run("openssl", "x509", "-in", self.tls["idp.test"] / "server-chain.pem", "-checkend", "86400", "-noout")
    env = f"KC_BOOTSTRAP_ADMIN_USERNAME={self.r7_user}\nKC_BOOTSTRAP_ADMIN_PASSWORD={self.r7_password}\n"
    root("install", "-o", "1000", "-m400", "/dev/stdin", home + "/keycloak.env", data=env.encode())
    label = "r7.synthetic=" + tag
    run("docker", "volume", "create", "--label", label, tag)
    mount = tag + ":/opt/keycloak/data"
    run("docker", "run", "--rm", "--network", "none", "--user", "0", "-v", mount,
        "--entrypoint", "/bin/sh", IMAGE, "-ec", "chown 1000:0 /opt/keycloak/data")
    for name in (tag + "-old", "sv-idp"):
        cid = run("docker", "run", "-d", "--name", name, "--label", label, "--restart", "unless-stopped",
                  "-p", "127.0.0.1:8443:8443", "-v", mount, "-v", home + "/cert:/run/certs:ro",
                  "-v", home + "/keycloak.env:/run/secrets/keycloak.env:ro", "-e", "KC_DB=dev-file",
                  "-e", "KC_HEALTH_ENABLED=true", "--entrypoint", "/bin/bash", IMAGE, "-ec",
                  "set -a; . /run/secrets/keycloak.env; set +a; exec /opt/keycloak/bin/kc.sh start "
                  "--hostname=https://idp.test:8443 --hostname-strict=true --http-enabled=true "
                  "--https-certificate-file=/run/certs/server-chain.pem "
                  "--https-certificate-key-file=/run/certs/server-key.pem").decode().strip()
        need(re.fullmatch("[0-9a-f]{64}", cid))
        for _ in range(120):
            probe = sp.run(["curl", "-fsS", "--max-time", "2", "--noproxy", "*", "--cacert", self.ca,
                            "https://idp.test:8443/realms/master/.well-known/openid-configuration"],
                           capture_output=True)
            if probe.returncode == 0 and json.loads(probe.stdout)["issuer"] == "https://idp.test:8443/realms/master":
                break
            time.sleep(1)
        else:
            raise RuntimeError("R7_SYNTHETIC_ONLY H2 readiness")
        run("docker", "exec", cid, "sh", "-c", "test -s /opt/keycloak/data/h2/keycloakdb.mv.db")
        if name != "sv-idp":
            run("docker", "stop", "--time", "60", cid)
            self.r7_old = cid
        else:
            self.r7_id = cid
    verify(self)
    print("R7_SYNTHETIC_ONLY H2_READY OLD_EXITED", flush=True)



def verify(login):
    guard()
    tag = login.r7_tag
    need(re.fullmatch(r"r7-synthetic-[a-f0-9]{20}", tag))
    vol = json.loads(run("docker", "volume", "inspect", tag))[0]
    need(vol["Labels"].get("r7.synthetic") == tag and vol["Driver"] == "local" and not vol["Options"])
    for name, cid, state in (("sv-idp", login.r7_id, "running"), (tag + "-old", login.r7_old, "exited")):
        obj = json.loads(run("docker", "inspect", "--type", "container", name))[0]
        need(obj["Id"] == cid and obj["Config"]["Labels"].get("r7.synthetic") == tag)
        need(obj["Config"]["Image"] == IMAGE and obj["State"]["Status"] == state)
        need([m.get("Name") for m in obj["Mounts"] if m["Destination"] == "/opt/keycloak/data"] == [tag])


def prepare(login, jwks, portal):
    tag = login.r7_tag
    site = dict(id=login.r7_id, old=tag + "-old", volume=tag, container="sv-idp", issuer=ISSUER,
                tls_mount="/run/certs", cert_file="server-chain.pem", key_file="server-key.pem",
                jwks=jwks, endpoints=[["127.0.0.1", 8443]], portal=portal, seconds=180,
                realm="saintvision", lock="/run/" + tag + ".lock", prefix="sv-idp-cold-synthetic-",
                database_file="h2/keycloakdb.mv.db")
    listing, contents = build(site)
    if not login.r7_checks:
        root("mkdir", "-p", INSTALL)
        root("mkdir", "-m700", TOOL)
        for name, data in contents.items():
            root("install", "-m600", "/dev/stdin", TOOL / name, data=data)
        root("test", "!", "-e", LIST)
        root("install", "-m600", "/dev/stdin", LIST, data=listing)
    need(root("cat", LIST) == listing)
    for name, data in contents.items():
        need(root("cat", TOOL / name) == data)
    print("R7_SYNTHETIC_ONLY IDENTICAL_18 SITE_AND_LIST_ONLY", sha(listing), flush=True)
    return sha(listing)


def render(name, **values):
    body = template(name).decode()
    for key, value in values.items():
        need(re.fullmatch(r"[A-Za-z0-9/.:_-]+", value))
        if key == "pin":
            need(body.count("@LIST@") == 1)
            body = body.replace("@LIST@", value)
        else:
            body, count = re.subn(r"(?m)^" + key + "='<[^'\n]+>'", key + "='" + value + "'", body)
            need(count == 1)
    need("@LIST@" not in body and not re.search(r"(?m)^\w+='<", body))
    return body


def recheck(login, run_block, phase="S1"):
    verify(login)
    run_block("NB-156c", login.r7_checks[phase])
    verify(login)
    print("R7_SYNTHETIC_ONLY", phase, "RECHECK_OK", flush=True)


def backup(login, phase, api_container, jwks, ready, portal, run_block):
    verify(login)
    need((phase, list(login.r7_checks)) in [("S1", []), ("S2", ["S1"])])
    need(ready == "http://127.0.0.1:8080/readyz" and api_container == "saintvision-control-plane")
    need(jwks == "/run/saintvision/jwks.json")
    need(re.fullmatch(r"https://portal\.test:[0-9]{1,5}(/[A-Za-z0-9./_-]*)?", portal))
    need({x[4][0] for x in socket.getaddrinfo("portal.test", 443)} == {"127.0.0.1"})
    pin = prepare(login, jwks, portal)
    out = "/var/tmp/" + login.r7_tag + "-" + phase
    root("mkdir", "-m700", out)
    form = out + "/synthetic.json"
    with tempfile.TemporaryDirectory(prefix="r7-synthetic-", dir="/dev/shm") as stage:
        sec, pub = (Path(stage) / n for n in ("secret", "public"))
        sec.mkdir(mode=0o700)
        pub.mkdir(mode=0o700)
        try:
            g = ["gpg", "--homedir", sec, "--batch", "--pinentry-mode", "loopback", "--passphrase", ""]
            run(*g, "--quick-gen-key", "synthetic-only", "rsa2048", "cert", "3d")

            def fps():
                return [line.split(":")[9] for line in run(*g, "--with-colons", "--list-keys").decode().splitlines()
                        if line.startswith("fpr:")]

            primary, = fps()
            run(*g, "--quick-add-key", primary, "rsa2048", "encrypt", "3d")
            primary, enc = fps()
            root("chown", "0:0", pub)
            root("gpg", "--homedir", pub, "--batch", "--import", data=run(*g, "--export", primary))
            root("gpg", "--homedir", pub, "--import-ownertrust", data=(primary + ":6:\n").encode())
            now = dt.datetime.now(dt.timezone(dt.timedelta(hours=9)))
            conf = dict.fromkeys(json.loads((BASE / "package/approval.json").read_bytes()), "synthetic-only")
            conf.update(window_start=(now-dt.timedelta(minutes=1)).isoformat(),
                        window_end=(now+dt.timedelta(hours=1)).isoformat(),
                        cipher_medium="synthetic-disk", key_medium="synthetic-tmpfs", public_key_home=str(pub),
                        primary_fpr=primary, enc_fpr=enc, ca=str(login.ca), api_ready=ready,
                        api_container=api_container, api_jwks_path=jwks, backup_dir=out)
            root("install", "-m600", "/dev/stdin", form, data=json.dumps(conf).encode())
            print("R7_SYNTHETIC_ONLY", phase, "BEGIN", flush=True)
            run_block("NB-156a", render("NB-156a", FORM=form, pin=pin))
            verify(login)
            run_block("NB-156b", render("NB-156b", FORM=form))
            verify(login)
            job, = root("find", out, "-maxdepth", "1", "-type", "d", "-name", "cold-job-*").decode().splitlines()
            check = render("NB-156c", JOB=job, BEFORE=login.r7_id, READY=ready)
            run_block("NB-156c", check)
            cipher = root("cat", job + "/data.tar.gpg")
            plain_hash = root("cat", job + "/plain.sha256").decode().split()[0]
            need(sha(run(*g, "--decrypt", data=cipher)) == plain_hash)
            verify(login)
            login.r7_checks[phase] = check
        finally:
            try:
                root("gpgconf", "--homedir", pub, "--kill", "all")
            finally:
                root("chown", "-R", str(os.getuid()), pub)
                run("gpgconf", "--homedir", sec, "--kill", "all")
    need(not os.path.lexists(stage))
    print("R7_SYNTHETIC_ONLY", phase, "DECRYPT_HASH_OK SAME_ID KEYS_REMOVED", flush=True)
