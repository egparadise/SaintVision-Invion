"""The old stack stops, a new database and store start, the new server's first configuration. One disposable machine, synthetic values only."""
import json
import os
import re
from pathlib import Path
import secrets
import shutil
import subprocess
import sys
import time
from uuid import uuid4

from common import PRIVATE, REPO, Site, note, run
from server_config import ISSUER, PORTAL, TENANT, issue, jwks, pem, put, text
from terminal import where
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

NODES = ["nod_" + "0" * 25 + str(n) for n in (1, 2)]
DB, USER, PROJECT = "olddb", "oldadmin", "sv-new"
LONG = 70  # seconds a left-over query goes on; longer than the block waits
STEP_A, PIN_A = "look, stop, back 가운데 하나", "look이 낸 OLD_NODE_PIN의 64자. look과 back에서는 none"


def docker(*args):
    return run("docker", *args)


def up(name, image, *args, command=("sleep", "infinity"), policy="unless-stopped"):
    return docker("run", "-d", "--pull=never", "--stop-signal", "SIGINT" if "db" in name else "SIGKILL", "--name", name, "--restart", policy, *args, image, *command)


def q(container, user, db, sql):
    return docker("exec", container, "psql", "-XqAt", "-v", "ON_ERROR_STOP=1", "-U", user, "-d", db, "-c", sql)


def word(out, name):
    return next(line.split(" ", 1)[1].strip() for line in out.splitlines() if line.startswith(name + " "))


def state(*names):
    return [docker("inspect", "--format", "{{.Id}} {{.State.Running}} {{.HostConfig.RestartPolicy.Name}}", n) for n in names]


def image_id(name):
    return docker("image", "inspect", "--format", "{{.Id}}", name)


def old_side():
    """Nine separate containers like the site: four screens, API, observer, database, login server, and the node program."""
    sys.path.insert(0, str(REPO / "tests"))
    from pg_full_schema import upgrade
    secret = secrets.token_hex(16)
    docker("network", "create", "old-net")
    db = up("old-db", "postgres:16-alpine", "--network", "old-net", "-e", "POSTGRES_USER=" + USER, "-e", "POSTGRES_DB=" + DB, "-e", "POSTGRES_PASSWORD=" + secret, command=())
    for _ in range(60):
        try:
            q("old-db", USER, DB, "SELECT 1")
            time.sleep(2)
            q("old-db", USER, DB, "SELECT 1")
            break
        except subprocess.CalledProcessError:
            time.sleep(1)
    host = docker("inspect", "--format", "{{range .NetworkSettings.Networks}}{{.IPAddress}}{{end}}", "old-db")
    dsn = f"host={host} port=5432 user={USER} password={secret} dbname={DB}"
    upgrade(dsn, "0067_audit_reader_revoke")
    import psycopg
    epoch = str(uuid4())
    with psycopg.connect(dsn, autocommit=True) as c:
        c.execute("INSERT INTO inv.control_epoch(singleton,epoch) VALUES(true,%s) ON CONFLICT(singleton) DO UPDATE SET epoch=excluded.epoch", (epoch,))
        c.execute("INSERT INTO inv.tenants VALUES(%s,'synthetic')", (TENANT,))
        for node in NODES:
            c.execute("INSERT INTO inv.nodes(tenant_id,node_id,status,recovery_epoch,clock_skew_seconds,heartbeat_at) VALUES(%s,%s,'online',%s,0,now())", (TENANT, node, epoch))
    folders = [Path("/srv/old-api") / name for name in ("working", "objects", "restore")]
    for folder in folders:
        folder.mkdir(parents=True, mode=0o700)
    # The API keeps a database session open until it is stopped, as a server does.
    talk = ("sh", "-c", f"while :; do (echo 'SELECT 1;'; sleep 86400) | psql -h old-db -U {USER} -d {DB}; sleep 1; done")
    api = up("old-api", "postgres:16-alpine", "--network", "old-net", "-e", "PGPASSWORD=" + secret, *(x for f in folders for x in ("-v", f"{f}:/data/{f.name}")), command=talk)
    observer = up("old-observer", "postgres:16-alpine", policy="on-failure:3")
    screens = [up(f"old-screen-{n}", "postgres:16-alpine", policy=p) for n, p in enumerate(("unless-stopped", "always", "no", "unless-stopped"), 1)]
    login = up("login-server", "postgres:16-alpine")
    return dict(db=db, api=api, observer=observer, screens=screens, login=login, dsn=dsn, epoch=epoch, folders=folders)


def nodes(t, old):
    """NB-228b and NB-228a. Two node programs on one machine stand in for the PCs that run one each."""
    work = {"DB 컨테이너의 전체 번호 또는 이름": old["db"], "DB 이름": DB, "DB 관리자 이름": USER, "조직 UUID": TENANT, "멈출 노드의 번호. 여러 대면 한 칸 띄움": " ".join(NODES)}
    t.ok("NB-228b", work, "NODE_WORK_NONE")
    t.no("a node nobody registered", "NB-228b", {**work, "멈출 노드의 번호. 여러 대면 한 칸 띄움": "nod_" + "1" * 26}, "등록되지 않은 노드", 2)
    import psycopg
    import psycopg.sql
    with psycopg.connect(old["dsn"]) as c:
        c.execute("SET session_replication_role=replica")  # a row alone; the checks read only its phase
        cols = c.execute("""SELECT a.attname, format_type(a.atttypid,a.atttypmod) FROM pg_attribute a JOIN pg_class r ON r.oid=a.attrelid
            WHERE r.oid='inv.execution_deliveries'::regclass AND a.attnum>0 AND NOT a.attisdropped AND a.attnotnull AND NOT a.atthasdef""").fetchall()
        fill = dict(tenant_id=TENANT, node_id=NODES[0])
        plain = {"uuid": str(uuid4()), "jsonb": "{}", "timestamp with time zone": "2027-01-01T00:00:00Z", "bytea": b"x", "boolean": False}
        row = {n: fill.get(n, plain.get(k, 1 if "int" in k else "x")) for n, k in cols}
        for name in [n for (n,) in c.execute("SELECT conname FROM pg_constraint WHERE conrelid='inv.execution_deliveries'::regclass AND contype='c'").fetchall()]:
            c.execute(psycopg.sql.SQL("ALTER TABLE inv.execution_deliveries DROP CONSTRAINT {}").format(psycopg.sql.Identifier(name)))
        c.execute(psycopg.sql.SQL("INSERT INTO inv.execution_deliveries ({}) VALUES ({})").format(
            psycopg.sql.SQL(",").join(map(psycopg.sql.Identifier, row)), psycopg.sql.SQL(",").join([psycopg.sql.Placeholder()] * len(row))), list(row.values()))
        c.execute("UPDATE inv.execution_deliveries SET phase='running'")
        c.commit()
        t.no("a delivery without an end", "NB-228b", work, "결과를 기다리는 일", 3)
        c.execute("DELETE FROM inv.execution_deliveries")
        c.commit()
    sock = ["-v", "/var/run/docker.sock:/var/run/docker.sock"]
    one = up("old-node", "old-node:trial", *sock, command=("infinity",))
    step = lambda s, pin="none": {STEP_A: s, PIN_A: pin}
    other = up("helper", "postgres:16-alpine", "-v", "/run:/host-run")
    t.no("another container that can reach Docker", "NB-228a", step("look"), "Docker를 조작할 수 있는 다른 컨테이너", 3)
    docker("rm", "-f", other)
    unit = Path("/etc/systemd/system/old-node.service")
    unit.write_text("[Service]\nType=oneshot\nExecStart=/bin/sh -c 'echo start-node.sh'\n[Install]\nWantedBy=multi-user.target\n")
    run("systemctl", "enable", "old-node.service")
    t.no("a service that starts the node", "NB-228a", step("look"), "노드를 다시 켜는 서비스", 3)
    run("systemctl", "disable", "old-node.service")
    unit.unlink()
    pin = word(t.ok("NB-228a", step("look"), "OLD_NODE_PIN"), "OLD_NODE_PIN")
    t.no("another pin", "NB-228a", step("stop", "0" * 64), "look 뒤에 달라졌습니다", 3)
    assert state(one) == [one + " true unless-stopped"]
    t.no("not confirmed", "NB-228a", step("stop", pin), answer=lambda n: "no")
    assert state(one) == [one + " true unless-stopped"]
    t.ok("NB-228a", step("stop", pin), "OLD_NODE_STOPPED 1", target=os.uname().nodename)
    t.ok("NB-228a", step("stop", pin), "OLD_NODE_STOPPED 1")
    assert state(one) == [one + " false no"]
    run("systemctl", "restart", "docker")
    time.sleep(3)
    assert state(one) == [one + " false no"]
    note("OK the old node stayed off after Docker restarted")
    docker("start", old["db"], old["login"], old["api"], old["observer"], *old["screens"])
    for _ in range(60):
        if subprocess.run(["docker", "exec", "old-db", "pg_isready", "-U", USER], capture_output=True, timeout=30).returncode == 0:
            break
        time.sleep(1)
    key = Path("/etc/saintvision/founding-node")
    key.mkdir(parents=True)
    (key / "key").write_text("synthetic")
    t.no("a new key is here already", "NB-228a", step("back"), "새 키가 있습니다", 3)
    (key / "key").unlink()
    key.rmdir()
    t.ok("NB-228a", step("back"), "OLD_NODE_RESTORED", target=os.uname().nodename)
    assert state(one) == [one + " true unless-stopped"]
    pin = word(t.ok("NB-228a", step("look"), "OLD_NODE_PIN"), "OLD_NODE_PIN")
    t.ok("NB-228a", step("stop", pin), "OLD_NODE_STOPPED 1", target=os.uname().nodename)
    return one


def stack(t, old):
    """NB-230 up to the point where the old database alone still runs."""
    names = ["old-db", "old-api", "old-observer", *(f"old-screen-{n}" for n in range(1, 5)), "login-server"]
    first = state(*names)
    me = os.uname().nodename

    def at(step, pin="none"):
        return {"look, stop, db, back 가운데 하나": step, "look이 낸 OLD_STACK_PIN의 64자. 나머지는 none": pin, "옛 API의 전체 번호 64자": old["api"],
                "옛 관측 프로그램의 전체 번호 64자": old["observer"], "옛 화면 네 개의 전체 번호. 한 칸 띄움": " ".join(old["screens"]), "옛 DB의 전체 번호 64자": old["db"],
                "로그인 서버의 전체 번호 64자. 멈추지 않음": old["login"], "옛 DB 이름": DB, "옛 DB 관리자 이름": USER,
                "옛 API의 working, objects, restore 폴더의 PC3 절대 경로 셋. 이 순서로 한 칸 띄움": " ".join(map(str, old["folders"]))}
    where = "옛 API의 working, objects, restore 폴더의 PC3 절대 경로 셋. 이 순서로 한 칸 띄움"
    one, two, three = map(str, old["folders"])
    t.no("one folder twice", "NB-230", {**at("look"), where: f"{one} {two} {two}"}, "둘이 같은 폴더입니다", 2)
    twin = Path(two).with_name("twin")
    twin.symlink_to(two)
    t.no("one folder under two names", "NB-230", {**at("look"), where: f"{one} {two} {twin}"}, "둘이 같은 폴더입니다", 2)
    twin.unlink()
    left = old["folders"][1] / "left"
    left.write_text("x")
    t.no("a file in an old folder", "NB-230", at("look"), "비어 있지 않습니다", 3)
    left.unlink()
    extra = up("extra", "postgres:16-alpine")
    t.no("a container outside the list", "NB-230", at("look"), "목록에 없는 컨테이너", 3)
    docker("rm", "-f", extra)
    out = t.ok("NB-230", at("look"), "OLD_STACK_PIN")
    pin = word(out, "OLD_STACK_PIN")
    assert word(out, "DB_REVISION").startswith("0067")
    t.no("another pin", "NB-230", at("stop", "0" * 64), "look 뒤에 달라졌습니다", 3)
    t.no("the folders in another order", "NB-230", {**at("stop", pin), where: f"{two} {one} {three}"}, "look 뒤에 달라졌습니다", 3)
    assert state(*names) == first
    shas = [word(t.ok("NB-230", at("stop", pin), "OLD_STACK_STOPPED", limit=300, **more), "OLD_FOLDERS_SHA") for more in (dict(target=me), {})]
    assert shas[0] == shas[1]
    t.no("another order on the way", "NB-230", {**at("stop", pin), where: f"{two} {one} {three}"}, "그 순서가 적어 둔 것과 다릅니다", 3)
    receipt = Path("/var/lib/sv-old-stack/folders-empty").read_text().splitlines()
    assert receipt[0] == "OLD_FOLDERS_EMPTY|1" and receipt[1] == "API|" + old["api"] and [x.split("|")[1] for x in receipt[3:]] == [str(f) for f in old["folders"]], receipt
    assert [s.split()[1] for s in state(*names)] == ["true"] + ["false"] * 6 + ["true"]
    new = up("saintvision-postgres", "postgres:16-alpine")
    t.no("the new database still runs", "NB-230", at("back"), "아직 켜져 있습니다", 3)
    docker("rm", "-f", new)
    t.ok("NB-230", at("back"), "OLD_STACK_RESTORED", target=me, limit=200)
    assert state(*names) == first
    assert not Path("/var/lib/sv-old-stack/folders-empty").exists()
    note("OK every old container returned with its own restart policy")
    pin = word(t.ok("NB-230", at("look"), "OLD_STACK_PIN"), "OLD_STACK_PIN")
    # A query of a killed program goes on in the database. The block must not take that for a quiet database.
    docker("exec", "-d", "old-api", "psql", "-h", "old-db", "-U", USER, "-d", DB, "-c", f"SELECT pg_sleep({LONG})")
    began = time.monotonic()
    out = t.no("a query outlived its program", "NB-230", at("stop", pin), "아직 DB에 붙은 프로그램이 1개", 3, target=me, limit=LONG)
    assert "남은 접속: psql, active" in out and "30분까지 기다렸다가" in out, out
    since = Path("/var/lib/sv-old-stack/stopped-at")
    kept = since.read_text()
    since.write_text(str(int(kept) - 1900))
    t.no("the wait is over", "NB-230", at("stop", pin), "30분이 지났습니다", 3, limit=LONG)
    since.write_text(kept)
    time.sleep(max(0, LONG + 5 - (time.monotonic() - began)))
    t.ok("NB-230", at("stop", pin), "OLD_STACK_STOPPED", limit=300)
    return at, names, first


def fresh(t, old, at):
    """NB-231, the restore stand-in, NB-233, NB-234."""
    home = Path("/root/s4-new")
    home.mkdir(mode=0o700)
    out = home / "data"
    values = {"새 Compose 프로젝트 이름": PROJECT, "새로 만들 자료 폴더의 절대 경로. 부모는 root 소유 0700": out, "승인된 postgres:16-alpine 이미지의 sha256: ID": image_id("postgres:16-alpine"),
              "승인된 저장소 이미지. 저장소@sha256:64자": os.environ["MINIO_IMAGE"], "승인된 nginx 이미지의 sha256: ID. 적재됐는지만 봄": image_id(os.environ["NGINX_IMAGE"]),
              "새 DB 볼륨 이름": "sv-new-pg", "새 저장소 볼륨 이름": "sv-new-minio", "S4에서 만들 API 설정 볼륨 이름": "sv-new-api", "S4에서 만들 worker 설정 볼륨 이름": "sv-new-worker"}
    step = lambda s, **other: {"check 또는 up": s, **values, **other}
    t.no("another image", "NB-231", step("check", **{"승인된 postgres:16-alpine 이미지의 sha256: ID": "sha256:" + "0" * 64}), "승인된 이미지가 아니거나", 2)
    busy = docker("run", "-d", "--name", "busy", "-p", "127.0.0.1:9001:9001", "postgres:16-alpine", "sleep", "infinity")
    t.no("a port in use", "NB-231", step("check"), "포트 9001", 3)
    docker("rm", "-f", busy)
    docker("volume", "create", "sv-new-pg")
    t.no("a volume with that name", "NB-231", step("check"), "이미 있는 볼륨", 2)
    docker("volume", "rm", "sv-new-pg")
    t.ok("NB-231", step("check"), "NEW_DATA_CAN_START")
    assert not out.exists()
    got = t.ok("NB-231", step("up"), "NEW_DATA_READY", limit=300)
    env = dict(line.split("=", 1) for line in (out / "server.env").read_text().splitlines())
    hidden = [env["POSTGRES_PASSWORD"], env["MINIO_ROOT_PASSWORD"], env["INV_RUNTIME_DSN"].split(":")[2].split("@")[0], env["INV_BUSINESS_DSN"].split(":")[2].split("@")[0]]
    assert len(set(hidden)) == 4 and not any(h in got for h in hidden)
    assert {(p.name, oct(p.stat().st_mode & 0o777)) for p in out.iterdir()} == {(n, "0o600") for n in ("server.env", "runtime.dsn", "data-services.json", "volumes-made")}
    record = json.loads((out / "data-services.json").read_bytes())
    for name in ("postgres", "minio"):
        facts = docker("inspect", "--format", "{{.Id}} {{.Image}} {{.State.StartedAt}}", "saintvision-" + name).split()
        assert [record[name][k] for k in ("container", "image", "startedAt")] == facts
    t.ok("NB-231", step("up"), "NEW_DATA_READY", limit=300)
    assert dict(line.split("=", 1) for line in (out / "server.env").read_text().splitlines()) == env
    t.no("other volumes than before", "NB-231", step("up", **{"S4에서 만들 API 설정 볼륨 이름": "sv-other-api"}), "지금 값이 다릅니다", 3)
    t.no("other volumes than before, looking", "NB-231", step("check", **{"S4에서 만들 API 설정 볼륨 이름": "sv-other-api"}), "지금 값이 다릅니다", 3)
    # What was made and is gone must not come back empty.
    docker("rename", "saintvision-minio", "set-aside")
    for word_ in ("check", "up"):
        t.no("a container is gone", "NB-231", step(word_), "컨테이너가 없어졌거나 바뀌었습니다", 3)
    docker("rename", "set-aside", "saintvision-minio")
    marked = (out / "volumes-made").read_text()
    (out / "volumes-made").write_text(re.sub(r"\|\d+:", "|1:", marked, count=1))
    for word_ in ("check", "up"):
        t.no("a volume was replaced", "NB-231", step(word_), "볼륨이 없어졌거나 바뀌었습니다", 3)
    (out / "volumes-made").write_text(marked)
    t.ok("NB-231", step("up"), "NEW_DATA_READY", limit=300)
    # Stand-in for NB-229c, which has its own test: an empty database brought to 0074 with the old epoch.
    from pg_full_schema import upgrade
    dsn = f"host=127.0.0.1 port=5432 user=postgres password={env['POSTGRES_PASSWORD']} dbname=saintvision"
    upgrade(dsn, "0074_device_withdrawal")
    import psycopg
    logins = {"NB-231이 만든 server.env의 절대 경로": out / "server.env"}
    t.no("no epoch yet", "NB-233", logins, "복구 세대가 다릅니다", 3)
    with psycopg.connect(dsn, autocommit=True) as c:
        c.execute("INSERT INTO inv.control_epoch(singleton,epoch) VALUES(true,%s) ON CONFLICT(singleton) DO UPDATE SET epoch=excluded.epoch", (old["epoch"],))
        c.execute("INSERT INTO inv.tenants VALUES(%s,'synthetic')", (TENANT,))
        c.execute("CREATE ROLE carried LOGIN")
        t.no("an old login came along", "NB-233", logins, "옛 로그인 계정이 1개", 3)
        c.execute("DROP ROLE carried")
    for _ in range(2):
        t.ok("NB-233", logins, "NEW_LOGINS_READY")
    with psycopg.connect(dsn, autocommit=True) as c:
        for label, do, undo, said in (("may make databases", "ALTER ROLE sv_runtime CREATEDB", "ALTER ROLE sv_runtime NOCREATEDB", "접속이나 권한이"), ("may copy the cluster", "ALTER ROLE sv_business REPLICATION", "ALTER ROLE sv_business NOREPLICATION", "접속이나 권한이"),
                                      ("one more group", "GRANT pg_read_all_data TO sv_business", "REVOKE pg_read_all_data FROM sv_business", "소속이 정한 것과"), ("a group inside the group", "GRANT pg_monitor TO inv_app", "REVOKE pg_monitor FROM inv_app", "소속이 정한 것과"),
                                      ("may hand the group on", "GRANT inv_kernel TO sv_runtime WITH ADMIN OPTION", "REVOKE ADMIN OPTION FOR inv_kernel FROM sv_runtime", "소속이 정한 것과")):
            c.execute(do)
            t.no(label, "NB-233", logins, said, 3)
            c.execute(undo)
    t.ok("NB-233", logins, "NEW_LOGINS_READY")
    log = subprocess.run(["docker", "logs", "saintvision-postgres"], capture_output=True, timeout=60)
    assert not any(h.encode() in log.stdout + log.stderr for h in hidden)
    note("OK no password in the database log")
    t.ok("NB-230", at("db"), "OLD_DB_STOPPED", limit=200)
    t.ok("NB-230", at("db"), "OLD_DB_STOPPED", limit=200)
    base = Path("/var/lib/saintvision")
    (base / "working").mkdir(parents=True)
    (base / "working/left").write_text("x")
    t.no("old work in the new place", "NB-234", (), "이미 자료가 있습니다", 3)
    shutil.rmtree(base)
    late = old["folders"][0] / "late"
    late.write_text("x")
    t.no("a file in an old folder after the stop", "NB-234", (), "옛 API의 폴더가 바뀌었거나", 3)
    late.unlink()
    was = Path("/var/lib/sv-old-stack/folders-empty")
    lines = was.read_text().splitlines()
    for label, other in (("a folder missing from the receipt", lines[:-1]), ("one folder twice in the receipt", [*lines[:-1], lines[-2]])):
        was.write_text("\n".join(other) + "\n")
        t.no(label, "NB-234", (), "서로 다른 옛 폴더 셋이 없습니다", 3)
    was.write_text("\n".join(lines) + "\n")
    script = REPO / "deploy/release/prepare-workspace-data.sh"
    script.write_text(script.read_text() + "\n")
    t.no("another script than approved", "NB-234", (), "승인된 배포 파일이 아닙니다", 2)
    script.write_text(script.read_text()[:-1])
    assert not base.exists()
    shas = [word(t.ok("NB-234", (), "WORKSPACE_FOLDERS_READY"), "NEW_FOLDERS_SHA") for _ in range(2)]
    kept = Path("/var/lib/sv-old-stack/new-folders")
    lines = kept.read_text().splitlines()
    assert shas[0] == shas[1] and lines[0] == "NEW_FOLDERS_EMPTY|1" and [x.split("|")[1:3] for x in lines[4:]] == [[f"/var/lib/saintvision/{n}", "65532:65532:700"] for n in ("working", "objects", "restore")], lines
    kept.write_text(kept.read_text() + "x\n")
    t.no("the receipt was changed", "NB-234", (), "앞서 남긴", 3)
    kept.write_text("\n".join(lines) + "\n")
    return out, env, dsn, hidden


def config(t, old, out, env, hidden):
    """NB-232. An old api.json in the site's shape; the new server must not inherit its work space."""
    box = PRIVATE / "s4-new"
    box.mkdir(mode=0o700)
    root = issue("root")
    middle = issue("issuing", root)
    leaf = issue("server", middle, ca=False, uri=f"spiffe://saintvision.ai/tenant/{TENANT}/control-plane/epoch/{env['INV_RECOVERY_EPOCH']}")
    signer = Ed25519PrivateKey.generate()
    from cryptography.hazmat.primitives import serialization as ser
    import hashlib
    was = dict(identity=dict(tenant_id=TENANT, issuer=ISSUER, audience="sv-api", client_ids=["sv-portal"], jwks_file="/old/jwks.json"), business=True,
               allowedOrigins=["https://web.invalid"], workspace=dict(nodeId=NODES[0]))
    chain = put(box / "CP.pem", text(leaf[1], middle[1]))
    store = put(box / "object-store.json", dict(accessKeyId="sv-objects", secretAccessKey=secrets.token_hex(20)))
    old_api = put(box / "api.json", was)
    from server_config import IMAGE
    profile = json.loads((REPO / "deploy/release/training-profile.example.json").read_bytes())["version"]
    values = {"옛 API가 쓰던 api.json의 PC3 절대 경로": old_api, "NB-231이 만든 server.env의 절대 경로": out / "server.env", "승인된 backend 이미지의 sha256: ID": image_id(IMAGE),
              "포털 주소. https:// 로 시작하고 끝에 /가 없음": PORTAL, "허가를 갱신할 승인된 정책 이름": "policy-v1", "허가를 갱신할 승인된 실행 프로필 이름": profile,
              "start. 파일 올리기를 켜지 않기로 정했을 때만 local": "start", "start이면 /etc/saintvision/upload/object-store.json. local이면 none": store,
              "S3의 루트 공개 인증서 파일": put(box / "root.pem", text(root[1])), "S3의 임시 서버 인증서 파일. 발급 CA 인증서가 이어져 있음": chain,
              "발급할 때 PC2 화면에서 적은 CP.pem의 SHA-256 64자. NB-229d와 같은 값": hashlib.sha256(chain.read_bytes()).hexdigest(),
              "S3에서 만든 서버 개인키 파일": put(box / "key.pem", pem(leaf[0])),
              "NB-145의 product.pem 절대 경로": put(box / "product.pem", pem(signer)),
              "새로 받아 대조한 로그인 공개키 묶음 jwks.json": put(box / "jwks.json", jwks(3)), "새로 만들 S4 설정 폴더의 절대 경로. 부모는 root 소유 0700": box / "config"}
    made = box / "config"
    wrong = put(box / "wrong-key.pem", pem(Ed25519PrivateKey.generate()))
    for label, change, said in (
            ("another certificate file", {"발급할 때 PC2 화면에서 적은 CP.pem의 SHA-256 64자. NB-229d와 같은 값": "0" * 64}, "그 파일이 아닙니다"),
            ("a key of another certificate", {"S3에서 만든 서버 개인키 파일": wrong}, "짝이 아닙니다"),
            ("another profile", {"허가를 갱신할 승인된 실행 프로필 이름": "other:1"}, "실행 프로필"),
            ("login keys about to end", {"새로 받아 대조한 로그인 공개키 묶음 jwks.json": put(box / "late.json", jwks(0.01))}, "기한이 맞지 않습니다"),
            ("an old server of another shape", {"옛 API가 쓰던 api.json의 PC3 절대 경로": put(box / "odd.json", dict(was, userUploads=True))}, "승인된 넷과"),
            ("the storage administrator", {"start이면 /etc/saintvision/upload/object-store.json. local이면 none": put(box / "admin.json", dict(accessKeyId=env["MINIO_ROOT_USER"], secretAccessKey="x"))}, "관리자 계정")):
        t.no(label, "NB-232", {**values, **change}, said)
        assert not made.exists()
    example = REPO / "deploy/release/training-profile.example.json"
    example.write_text(example.read_text() + "\n")
    t.no("another release file than approved", "NB-232", values, "승인된 배포 파일이 아닙니다", 2)
    example.write_text(example.read_text()[:-1])
    assert not made.exists()
    # Docker answers nothing and fails: silence is not absence.
    shim = Path("/root/deaf-bin")
    shim.mkdir(mode=0o700)
    for label, word in (("the list of volumes cannot be read", "volume ls"), ("the list of containers cannot be read", "ps -aq")):
        (shim / "docker").write_text(f'#!/bin/sh\ncase "$*" in "{word}"*) exit 1;; esac\nexec {shutil.which("docker")} "$@"\n')
        (shim / "docker").chmod(0o700)
        t.paste("PATH=/root/deaf-bin:$PATH; hash -r")
        t.no(label, "NB-232", values, "Docker를 읽지 못했습니다", 2)
        t.paste("PATH=${PATH#/root/deaf-bin:}; hash -r")
        assert not made.exists()
    got = t.ok("NB-232", values, "S4_CONFIG_READY", limit=300)
    assert not any(h in got for h in hidden)
    api, worker = (json.loads((made / n).read_bytes()) for n in ("api.json", "worker.json"))
    assert "workspace" not in api and api["allowedOrigins"] == ["https://web.invalid", PORTAL] and worker["tenantId"] == TENANT
    t.no("a second time", "NB-232", values, "아직 없어야", 2)


def expiry(t, out, env):
    """NB-269 reads the certificate the new server will use out of the two volumes, and refuses whenever it cannot."""
    import hashlib
    from server_config import IMAGE
    worker = env["INV_WORKER_CONFIG_VOLUME"]
    real = (PRIVATE / "s4-new/CP.pem").read_bytes()
    ENV, PIN = "NB-232에 쓴 server.env의 절대 경로", "NB-232에 적은 CP_PIN과 같은 64자"
    values = lambda raw=real, at=out / "server.env": {ENV: at, PIN: hashlib.sha256(raw).hexdigest()}
    back = "옛 서버로 돌아갈 수 있습니다"

    def inside(script, volume, raw=None):
        done = subprocess.run(["docker", "run", "--rm", "-i", "--pull=never", "--network", "none", "--user", "0:0", "--entrypoint", "/bin/sh", "-v", volume + ":/c", IMAGE, "-c", script], input=raw, capture_output=True, timeout=60)
        assert done.returncode == 0, done.stderr[-300:]

    def place(raw, *volumes):
        for volume in volumes or (worker, worker + "-observer"):
            at = "/c/client.pem" if volume.endswith("-observer") else "/c/server-cert.pem"
            inside(f"cat >{at} && chown 65532:65532 {at} && chmod 600 {at}", volume, raw)

    def chain(leaf_end, middle_end=72, start=-1):
        root = issue("root")
        middle = issue("issuing", root, end=middle_end)
        return text(issue("server", middle, ca=False, start=start, end=leaf_end)[1], middle[1])

    def volumes():
        return docker("volume", "ls", "-q").split(), docker("ps", "-aq").split()
    before = volumes()
    got = t.ok("NB-269", values(), "SERVER_CERT_48H_OK")
    assert len(re.findall(r"서버 인증서 끝 \S+Z 남은 시간 7[01]\.\d", got)) == 2, got[-400:]
    t.no("another certificate than approved", "NB-269", values(b"x"), "그 파일이 아닙니다", 3)
    from server_config import NOW
    import datetime
    gone = (datetime.datetime.now(datetime.timezone.utc) - NOW).total_seconds() / 3600
    for label, raw, said in (
            ("one minute less than 48 hours", chain(gone + 48 - 1 / 60), "47.9시간 남았습니다. 48시간보다 적습니다"),
            ("the issuing certificate ends first", chain(72, gone + 30), "48시간보다 적습니다"),
            ("already over", chain(gone - 0.1), "0.0시간 남았습니다"),
            ("not begun", chain(72, start=gone + 1), "아직 시작하지 않았습니다")):
        place(raw)
        assert back in t.no(label, "NB-269", values(raw), said, 3)
    enough = chain(gone + 48 + 5 / 60)
    place(enough)
    assert "남은 시간 48.0" in t.ok("NB-269", values(enough), "SERVER_CERT_48H_OK")
    place(chain(gone + 20), worker + "-observer")
    t.no("only the observer has another one", "NB-269", values(enough), "그 파일이 아닙니다", 3)
    for label, raw in (("half a file", real[:300]), ("no certificate at all", b"nothing\n"), ("an empty file", b"")):
        place(raw)
        assert back in t.no(label, "NB-269", values(raw), "읽지 못했습니다", 2)
    inside("rm /c/server-cert.pem", worker)
    assert back in t.no("no such file", "NB-269", values(), "서버 인증서를 읽지 못했습니다", 2)
    other = out / "other.env"
    other.write_text((out / "server.env").read_text() + "\nINV_WORKER_CONFIG_VOLUME=absent\n")
    other.chmod(0o600)
    assert back in t.no("no such volume", "NB-269", values(at=other), "설정 볼륨을 읽지 못했습니다", 2)
    other.unlink()
    place(real)
    docker("rename", "saintvision-postgres", "postgres-away")
    assert back in t.no("no database container to take the image from", "NB-269", values(), "이미지를 찾지 못했습니다", 2)
    docker("rename", "postgres-away", "saintvision-postgres")
    shim = Path("/root/deaf-bin")
    (shim / "docker").write_text(f'#!/bin/sh\ncase "$*" in run*) exit 125;; esac\nexec {shutil.which("docker")} "$@"\n')
    t.paste("PATH=/root/deaf-bin:$PATH; hash -r")
    assert back in t.no("Docker does not start the reader", "NB-269", values(), "서버 인증서를 읽지 못했습니다", 2)
    t.paste("PATH=${PATH#/root/deaf-bin:}; hash -r")
    t.no("no number to compare with", "NB-269", {ENV: out / "server.env", PIN: "none"}, "CP_PIN은 64자", 2)
    t.ok("NB-269", values(), "SERVER_CERT_48H_OK")
    after = volumes()
    assert sorted(after[0]) == sorted(before[0]) and sorted(after[1]) == sorted(before[1]), "something was left"
    note("OK NB-269 leaves no volume and no container behind")

def serve(out, env, dsn):
    """Not a block: the product's own three servers must start from what the blocks made, after 0091."""
    from pg_full_schema import upgrade
    from server_config import IMAGE
    upgrade(dsn, "0091_single_operator_approval")
    for name in ("control-plane", "worker", "observer"):
        docker("tag", IMAGE, f"{PROJECT}-{name}")
    done = subprocess.run(["docker", "compose", "--project-name", PROJECT, "--env-file", str(out / "server.env"), "-f", "docker-compose.prod.yml", "up", "-d", "--no-build", "--pull=never", "control-plane", "worker", "observer"],
                          cwd=REPO, capture_output=True, text=True, timeout=180, stdin=subprocess.DEVNULL)
    assert done.returncode == 0, done.stderr[-800:]
    for _ in range(60):
        health = docker("inspect", "--format", "{{.State.Health.Status}}", "saintvision-control-plane", "saintvision-observer").split()
        if health == ["healthy", "healthy"]:
            break
        time.sleep(2)
    running = docker("inspect", "--format", "{{.State.Running}} {{.RestartCount}}", "saintvision-worker")
    note("NEW_SERVER", *health, "worker", running)
    if health != ["healthy", "healthy"]:
        print(docker("logs", "--tail", "20", "saintvision-observer")[-1500:])
    assert health == ["healthy", "healthy"] and running == "true 0"


def main():
    PRIVATE.mkdir(mode=0o700, exist_ok=True)
    old = old_side()
    with Site(pc3=True) as t:
        nodes(t, old)
        at, names, first = stack(t, old)
        out, env, dsn, hidden = fresh(t, old, at)
        config(t, old, out, env, hidden)
        expiry(t, out, env)
        serve(out, env, dsn)
        t.no("the new server exists", "NB-230", at("back"), "새 서버를 만든 적이 있습니다", 3)
        assert [s.split()[1] for s in state(*names)] == ["false"] * 7 + ["true"]
    note("move PASS")


if __name__ == "__main__":
    with where():
        main()
