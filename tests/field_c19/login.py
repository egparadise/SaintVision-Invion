"""The founding tables and the change of the founding database login, in a disposable database."""
from contextlib import contextmanager
import hashlib
import json
import os
from pathlib import Path
import re
import stat
import subprocess
import sys
import time
from uuid import uuid4

import psycopg
from psycopg import sql
from psycopg.conninfo import conninfo_to_dict, make_conninfo

from common import BLOCKS, SLOT, PRIVATE, PY, REPO, Site, note, run
from terminal import block, where

OWNER, READER = "field_ledger", "field_reader"
STEP, STATE = "read, swap, check, restore 중 하나", "창설 상태 폴더의 절대 경로"
NAME, BEFORE = "NB-138의 창설 표 계정 이름. read면 none", "지금 파일의 해시. read와 check면 none"
DBA = ("swap이면 DBA의 PGSERVICE, 나머지는 none", "swap이면 서비스 파일, 나머지는 none", "swap이면 암호 파일, 나머지는 none")


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def put(path, text):
    path.touch(0o600)
    path.write_text(text)


FILES = ("state, open, close, record, record-close 가운데 하나", "NB-231의 새 자료 폴더", "NB-231의 data-services.json 승인 SHA256",
         "open일 때 지금까지 정해서 만든 로그인 계정. NB-138 뒤에는 그 창설 표 계정. 여럿이면 한 칸씩. 나머지는 none", "record와 record-close일 때 백업 블록을 붙이는 Linux 계정. 나머지는 none")
DATA = Path("/root/new-data")


def placed(step, ledger="none", who="none", **change):
    return {**dict(zip(FILES, (step, DATA, digest(DATA / "data-services.json"), ledger, who))), **change}


def installer_files(dsn, secret, state):
    """NB-256 makes the installer's files from what NB-231 leaves: the approved list of the two data services and server.env."""
    nb, home = "NB-256", Path("/run/sv-install-db")
    box = json.loads(run("docker", "inspect", "saintvision-postgres"))[0]
    volume = next(m["Name"] for m in box["Mounts"] if m["Destination"] == "/var/lib/postgresql/data")
    DATA.mkdir(mode=0o700)
    doc = dict(project="sv-new", postgres=dict(container=box["Id"], image=box["Image"], volume=volume))
    put(DATA / "data-services.json", json.dumps(doc))
    env = f"INV_RELEASE_COMPOSE_PROJECT=sv-new\nINV_POSTGRES_VOLUME={volume}\nPOSTGRES_PASSWORD={secret}\n"
    put(DATA / "server.env", env)
    live = state / "admin.dsn"

    def nothing():
        assert not live.exists() and not home.exists()
    state.parent.mkdir(mode=0o755, exist_ok=True)
    with Site(pc3=True, hide=[secret]) as t:
        for label, values in (("an unknown step", placed("drop")), ("an account for the folder", placed("state", OWNER)), ("not a name", placed("open", "A b")), ("no list when closing", placed("close", **{FILES[2]: "none"})), ("an account when closing", placed("close", OWNER)), ("an operator when opening", placed("open", OWNER, "root")), ("the DBA in the list", placed("open", OWNER + " postgres")), ("nobody to record", placed("record")), ("a list when recording", placed("record", OWNER, "root"))):
            t.no(label, nb, values, "STEP에 맞는 칸만", 2)
        t.no("the server's keys are not there yet", nb, placed("state"), "파일이나 Docker를 읽지 못했습니다")
        assert not state.exists()
        address = run("hostname", "-I").split()[0]
        made = subprocess.run([PY, "-B", str(REPO / "tools/founding_prepare.py"), "server", "--ip", address, "--executable", str(DATA / "server.env"), "--out", str(state)], capture_output=True, stdin=subprocess.DEVNULL)
        assert made.returncode == 0, "the product did not make the server folder"
        product = {"control-key.pem", "signer-key.pem", "signer.pub", "public"}
        keys = {n: digest(state / n) for n in product - {"public"}}
        assert {p.name for p in state.iterdir()} == product
        for step in ("state", "open"):
            t.no("a login nobody decided on, " + step, nb, placed(step), "정하지 않은 로그인 계정")
        t.no("another account than the named one", nb, placed("open", OWNER), "정하지 않은 로그인 계정")
        with psycopg.connect(dsn, autocommit=True) as c:
            c.execute(f"ALTER ROLE {READER} CREATEROLE")
            t.no("the named account can do too much", nb, placed("open", READER), "권한이 큽니다")
            c.execute(f"ALTER ROLE {READER} NOCREATEROLE")
            c.execute(f"GRANT pg_write_all_data TO {READER}")
            t.no("the named account can do too much through another role", nb, placed("open", READER), "권한이 큽니다")
            c.execute(f"REVOKE pg_write_all_data FROM {READER}")
            c.execute(f"GRANT pg_read_all_stats TO {READER}")
        nothing()
        t.ok(nb, placed("open", READER), "INSTALL_DB_OPEN")
        t.ok(nb, placed("close"), "INSTALL_DB_CLOSED")
        nothing()
        with psycopg.connect(dsn, autocommit=True) as c:
            c.execute(f"REVOKE pg_read_all_stats FROM {READER}")
            c.execute(f"ALTER ROLE {READER} NOLOGIN")
        t.no("another list than approved", nb, placed("state", "none", **{FILES[2]: "0" * 64}), "승인한 것이 아닙니다")
        put(DATA / "server.env", env.replace("sv-new", "sv-old"))
        t.no("the settings of other data", nb, placed("state", "none"), "같은 자료의 것이 아닙니다")
        put(DATA / "server.env", env.replace(secret, "0" * 64))
        t.no("a wrong password", nb, placed("open"), "접속하거나 읽지 못했습니다")
        put(DATA / "server.env", env)
        (DATA / "server.env").chmod(0o640)
        t.no("settings others can read", nb, placed("open"), "주인만 여는 것이 아닙니다")
        (DATA / "server.env").chmod(0o600)
        put(DATA / "data-services.json", json.dumps({**doc, "postgres": {**doc["postgres"], "container": "0" * 64}}))
        t.no("another container", nb, placed("open"), "승인한 새 DB가 아닙니다")
        put(DATA / "data-services.json", json.dumps(doc))
        nothing()
        state.parent.chmod(0o777)
        t.no("others can change the folder above", nb, placed("state"), "위의 폴더가 링크이거나")
        state.parent.chmod(0o755)
        (state / "signer.pub").rename(state.parent / "aside")
        t.no("one of the keys is missing", nb, placed("state"), "모두 있지 않습니다")
        (state.parent / "aside").rename(state / "signer.pub")
        for name, words in (("notes", "모르는 파일"), (".admin.dsn.part", "이 블록의 것이 아닙니다")):
            put(state / name, "x")
            t.no("something else is in the folder: " + name, nb, placed("state"), words)
            assert (state / name).read_text() == "x" and not live.exists()
            (state / name).unlink()
        with psycopg.connect(dsn, autocommit=True) as c:
            c.execute("CREATE ROLE none_ LOGIN")  # PostgreSQL itself reserves the name none
            t.no("one more login, no name given", nb, placed("state"), "정하지 않은 로그인 계정")
            c.execute("DROP ROLE none_")
        for at in (1, 2, 2):  # what is placed already is not placed again: each file is cut once
            t.cut(nb, placed("open"), at=at, path="/usr/bin:/bin")
            assert not (home / "login").exists()
            left = {p.name: p.read_bytes() for p in home.iterdir()}
            t.no("a file half written", nb, placed("close"), "쓰다 만 파일이 남았습니다")
            assert left == {p.name: p.read_bytes() for p in home.iterdir()}
        out = t.ok(nb, placed("open"), "INSTALL_DB_OPEN PGSERVICE=sv_install")
        opened = re.search(r"PGSERVICE=(\S+) SERVICE_FILE=(\S+) PASS_FILE=(\S+)", out).groups()
        kept = [Path(p).read_bytes() for p in opened[1:]]
        t.ok(nb, placed("open"), "INSTALL_DB_OPEN")
        assert kept == [Path(p).read_bytes() for p in opened[1:]] and sorted(p.name for p in home.iterdir()) == ["login", "pass", "service.conf"]
        assert out.rstrip().splitlines()[-2].endswith(f"LOGIN_FILE={home}/login") and (home / "login").read_text() == f"postgres\n{secret}\n" and (home / "login").stat().st_mode & 0o777 == 0o600
        import node_departure_session as departing
        assert departing.credentials(home / "login") == ["postgres", secret]  # as the departure commands read it
        assert home.stat().st_mode & 0o777 == 0o700 and all(Path(p).stat().st_mode & 0o777 == 0o600 for p in opened[1:])
        put(home / "pass", "other\n")
        t.no("another file is there", nb, placed("open"), "내용이 다른 파일")
        t.no("another file, and closing", nb, placed("close"), "이 블록이 놓은 내용이 아닙니다")
        assert (home / "pass").read_text() == "other\n"
        put(home / "pass", kept[1].decode().replace(secret, "0" * 64))
        t.no("another password of the same form, and closing", nb, placed("close"), "이 블록이 놓은 내용이 아닙니다")
        assert (home / "pass").read_text() == kept[1].decode().replace(secret, "0" * 64) and (home / "service.conf").read_bytes() == kept[0]
        put(home / "pass", kept[1].decode())
        put(home / "service.conf", kept[0].decode() + "#")
        t.no("another service file, and closing", nb, placed("close"), "이 블록이 놓은 내용이 아닙니다")
        assert (home / "service.conf").read_bytes() == kept[0] + b"#" and (home / "pass").read_bytes() == kept[1]
        put(home / "service.conf", kept[0].decode())
        t.no("another list than approved, and closing", nb, placed("close", **{FILES[2]: "0" * 64}), "승인한 것이 아닙니다")
        put(DATA / "server.env", env.replace(secret, "0" * 64))
        t.no("the settings hold another password, and closing", nb, placed("close"), "이 블록이 놓은 내용이 아닙니다")
        put(DATA / "server.env", env)
        assert kept == [Path(p).read_bytes() for p in opened[1:]]
        put(home / "notes", "x")
        t.no("a file nobody knows", nb, placed("close"), "모르는 파일")
        assert len(list(home.iterdir())) == 4
        (home / "notes").unlink()
        t.ok(nb, placed("close"), "INSTALL_DB_CLOSED")
        t.ok(nb, placed("close"), "INSTALL_DB_CLOSED")
        assert not home.exists()
        t.cut(nb, placed("state", "none"), path="/usr/bin:/bin")
        assert not live.exists()
        out = t.ok(nb, placed("state", "none"), "ADMIN_DSN_PLACED")
        assert digest(live) in out and state.stat().st_mode & 0o777 == 0o700 and live.stat().st_mode & 0o777 == 0o600 and {p.name for p in state.iterdir()} == product | {"admin.dsn"} and keys == {n: digest(state / n) for n in keys}
        t.ok(nb, placed("state", "none"), digest(live))
        t.ok(nb, placed("open"), "INSTALL_DB_OPEN")
        # The read-only files of the backup cannot do this work, which is why the block exists.
        got = subprocess.run(["psql", "-XqAt", "-c", "CREATE ROLE never"], env={**os.environ, "PGSERVICE": opened[0], "PGSERVICEFILE": opened[1], "PGPASSFILE": opened[2], "PGOPTIONS": "-c default_transaction_read_only=on"}, capture_output=True, text=True, stdin=subprocess.DEVNULL)
        assert got.returncode and "read-only" in got.stderr
        note("FACT the same login, read-only as the backup files are, cannot make a role")
    with psycopg.connect(dsn, autocommit=True) as c:
        c.execute(f"ALTER ROLE {READER} LOGIN")
    return opened


KIND = "create, check, revoke 중 하나"
HOME, ROAD = Path("/run/sv-install-db"), "host=127.0.0.1 port=5432 dbname=saintvision user=postgres passfile=/run/sv-install-db/pass"


def stop_login(dsn, secret, epoch, tenant):
    """The real login tool, then the scope block against a stand-in for the scope command and the renewal package."""
    import common
    made = Path("/etc/saintvision/stop-permit/worker.dsn")
    Path("/etc/saintvision").mkdir(mode=0o755, exist_ok=True)
    weak = make_conninfo(dsn, user=READER)
    with psycopg.connect(dsn, autocommit=True) as c:
        c.execute(sql.SQL("ALTER ROLE {} PASSWORD {}").format(sql.Identifier(READER), sql.Literal(secret)))

    def values(step):
        return {KIND: step}
    with Site(pc3=True, hide=[secret]) as t:
        t.no("not created", "NB-181", values("check"), "root만 여는 폴더가 아닙니다", 2)
        reading(t, dsn, secret)
        t.no("not confirmed", "NB-181", values("create"), "실행하지 않았습니다", answer=lambda n: "no " + n)
        t.no("still missing", "NB-181", values("check"), "로그인이 아직 없습니다", 3)
        assert not made.exists()
        named = {}

        def same(number):
            return named["worker"] + " " + number
        out = t.no("another name typed", "NB-181", values("create"), "", answer=lambda n: "x " + n)
        named["worker"] = re.search(r"로그인=(\S+)", out)[1]
        t.ok("NB-181", values("create"), "STOP_LOGIN_READY " + named["worker"], answer=same)
        assert stat.S_IMODE(made.stat().st_mode) == 0o600
        raw = made.read_bytes()
        t.ok("NB-181", values("create"), "STOP_LOGIN_READY", answer=same)
        t.ok("NB-181", values("check"), "STOP_LOGIN_READY")
        assert made.read_bytes() == raw
    with Site(pc3=True, hide=[secret]) as t:
        t.no("a login left out of the list", "NB-256", placed("open", OWNER), "정하지 않은 로그인 계정")
        with psycopg.connect(dsn, autocommit=True) as c:
            c.execute(sql.SQL("GRANT inv_app TO {}").format(sql.Identifier(named["worker"])))
            t.no("the stop login can do more than its work", "NB-256", placed("open", OWNER + " " + READER), "권한이 큽니다")
            c.execute(sql.SQL("REVOKE inv_app FROM {}").format(sql.Identifier(named["worker"])))
        callers(t, True)
        t.ok("NB-256", placed("close"), "INSTALL_DB_CLOSED")
        callers(t, False)
        t.no("closed", "NB-181", values("check"), "먼저 NB-256을 붙입니다. STEP=open", 2)
        t.ok("NB-256", placed("open", OWNER + " " + READER), "INSTALL_DB_OPEN")
        limits(t, tenant)
    scopes(dsn, secret, epoch, tenant, weak)
    with Site(pc3=True, hide=[secret, conninfo_to_dict(raw.decode().strip())["password"]]) as t:
        t.ok("NB-181", values("revoke"), "STOP_LOGIN_RETIRED", answer=same)
        t.no("after the retirement", "NB-181", values("check"), "")
        t.no("made again", "NB-181", values("create"), "")
        t.ok("NB-256", placed("close"), "INSTALL_DB_CLOSED")
    assert common.SHA and not HOME.exists()


def reading(t, dsn, secret):
    """The one way every block reaches the installer's connection: each doubt about the file or the database ends it."""
    ask = "usedb install && echo \"ROAD [$INV_PROVISION_DSN]\""

    def no(label, wanted):
        code, out, _ = t.paste(ask)
        if code != 2 or wanted not in out or "ROAD" in out:
            note("FAIL usedb", label, code, out[-600:])
            raise AssertionError(label)
        assert t.paste("[ -z \"${INV_PROVISION_DSN+x}\" ]")[0] == 0, label
        note("REFUSED usedb", label)

    def ok():
        code, out, asked = t.paste(ask)
        if code or "ROAD [" + ROAD + "]" not in out or asked:
            note("FAIL usedb", code, out[-600:])
            raise AssertionError("usedb")
    no("before the files", "먼저 NB-256을 붙입니다. STEP=open")
    both = placed("open", OWNER + " " + READER)
    with psycopg.connect(dsn, autocommit=True) as c:  # NB-138 made this login; the block knows it only by this database's number
        made, = c.execute("SELECT rolname FROM pg_roles WHERE rolcanlogin AND rolname='sv_overlap_operator_'||(SELECT oid::text FROM pg_database WHERE datname=current_database())").fetchone()
        name = sql.Identifier(made)
        c.execute("CREATE ROLE sv_overlap_operator_1 LOGIN")
        t.no("the overlap login of another database", "NB-256", both, "정하지 않은 로그인 계정")
        c.execute("DROP ROLE sv_overlap_operator_1")
        c.execute(sql.SQL("GRANT inv_kernel TO {}").format(name))
        t.no("the overlap login can do more than its work", "NB-256", both, "권한이 큽니다")
        c.execute(sql.SQL("REVOKE inv_kernel FROM {}").format(name))
    t.ok("NB-256", both, "INSTALL_DB_OPEN")
    ok()
    t.paste("env; set; ps -ef")  # the screen check of this test fails if the password is in any of them
    t.paste("export PGHOST=203.0.113.9 PGSERVICE=none PGOPTIONS='-c role=field_reader' PGPASSWORD=x INV_PROVISION_DSN=other")
    ok()
    code, out, _ = t.paste("env | grep ^PG")
    assert code == 1 and not out, out
    file, kept = HOME / "pass", (HOME / "pass").read_bytes()
    HOME.chmod(0o755)
    no("a folder others can read", "NB-256이 만든 모양이 아닙니다")
    HOME.chmod(0o700)
    file.chmod(0o640)
    no("a file others can read", "소유자나 권한이 다릅니다")
    file.chmod(0o600)
    os.chown(file, 1, -1)
    no("a file of another account", "소유자나 권한이 다릅니다")
    os.chown(file, 0, -1)
    os.link(file, "/run/second-name")
    no("a second name for the file", "소유자나 권한이 다릅니다")
    os.unlink("/run/second-name")
    file.rename("/run/aside")
    file.symlink_to("/run/aside")
    no("a link", "소유자나 권한이 다릅니다")
    file.unlink()
    no("no password file", "먼저 NB-256을 붙입니다. STEP=open")
    Path("/run/aside").rename(file)
    for label, raw in (("another database in the file", kept.replace(b":saintvision:", b":*:")), ("two lines", kept + kept), ("not a password of this form", kept[:-2] + b"\n")):
        file.write_bytes(raw)
        no(label, "접속 파일의 모양이 다릅니다")
    file.write_bytes(kept.replace(secret.encode(), b"0" * 64))
    no("a wrong password", "접속하거나 읽지 못했습니다")
    file.write_bytes(kept)
    with psycopg.connect(dsn, options="-c default_transaction_read_only=off", autocommit=True) as c:
        c.execute("ALTER ROLE postgres SET default_transaction_read_only=on")
        no("a connection that cannot write", "정한 계정의 쓰기 접속이 아닙니다")
        c.execute("ALTER ROLE postgres RESET default_transaction_read_only")
    run("docker", "rename", "saintvision-postgres", "aside-postgres")
    no("no container of that name", "컨테이너의 DB가 아닙니다")
    run("docker", "run", "-d", "--name", "saintvision-postgres", "-e", "POSTGRES_PASSWORD=synthetic", "-e", "POSTGRES_DB=saintvision", "postgres:16")
    for _ in range(60):
        if subprocess.run(["docker", "exec", "saintvision-postgres", "psql", "-h", "127.0.0.1", "-U", "postgres", "-d", "saintvision", "-c", "SELECT 1"], capture_output=True, stdin=subprocess.DEVNULL).returncode == 0:
            break
        time.sleep(1)
    no("another database behind the name", "컨테이너의 DB가 아닙니다")
    run("docker", "rm", "-f", "saintvision-postgres")
    run("docker", "rename", "aside-postgres", "saintvision-postgres")
    ok()
    code, out, _ = t.paste("usedb other")
    assert code == 2 and "알 수 없는 접속" in out, out
    note("OK usedb install: the file only, and nothing of the password in the shell, its environment or the process list")


def limits(t, tenant):
    """NB-185b through the same file."""
    def values(step, confirm="none"):
        return {"check 또는 apply": step, "조직 UUID": tenant, "조직 전체가 올릴 수 있는 바이트 수": "1048576", "동시에 올릴 수 있는 파일 수": "2",
                "check가 낸 confirm 값. check면 none": confirm, "기록에 남길 사유": "field check"}
    with psycopg.connect(ROAD) as c:
        c.execute("INSERT INTO public.tenants(tenant_id,slug,display_name) VALUES(%s,'synthetic','synthetic') ON CONFLICT DO NOTHING", (tenant,))
    out = t.ok("NB-185b", values("check"), "UPLOAD_LIMITS_OK check")
    confirm = re.search(r'"confirm": "([0-9a-f]{24})"', out)[1]
    t.no("another confirmation", "NB-185b", values("apply", "0" * 24))
    t.ok("NB-185b", values("apply", confirm), "UPLOAD_LIMITS_OK apply")
    with psycopg.connect(ROAD) as c:
        assert c.execute("SELECT max_bytes,max_active FROM inv.user_upload_limits WHERE tenant_id=%s", (tenant,)).fetchone() == (1048576, 2)


CALLED = """import json, os, sys
open("/root/called", "a").write(json.dumps([os.path.basename(__file__), os.environ.get("INV_PROVISION_DSN"), [k for k in os.environ if k.startswith("PG")], sys.argv[1:]]) + "\\n")
if "--register" in sys.argv: print(json.dumps(dict(registration="a" * 64, ready=False)))
if "--verify" in sys.argv: print(json.dumps(dict(registration="a" * 64, ready=True)))
"""


def callers(t, opened):
    """The small blocks that only hand the installer's connection to one command. The commands are stand-ins that write down what reached them."""
    log, lan, names = Path("/root/called"), Path("/root/called-lan"), ("install_renewal_departures", "provision_renewal_scope", "provision_project_execution", "provision_storage_baseline")
    lan.mkdir(exist_ok=True)
    log.unlink(missing_ok=True)
    kept = {REPO / f"tools/{n}.py": (REPO / f"tools/{n}.py").read_bytes() for n in names}
    for path in (*kept, lan / "node_contribution_enrollment.py"):
        path.write_text(CALLED)
    paper = PRIVATE / "called-paper"
    put(paper, "x")

    def filled(name, **known):
        return {s: known.get(s, "x") for s in SLOT.findall(BLOCKS[name]["text"])}
    action = {"--check 또는 적용 인자": "--check"}
    store = {**filled("NB-57b"), "표본 정책의 폴더 판본": "1", "위치 판본. 새 위치는 1": "1", "NB-57a의 BYTES": "5", "NB-57a의 SHA256": "b" * 64, "제공 노드 번호 nod_": "nod_x",
             **{k: paper for k in ("제어 서버 CA 파일", "제어 서버 인증서 파일", "제어 서버 비공개키 파일")}}
    t.paste("NORMAL=/root/n STATE=/root/s DIR=/root/d REG=/root/r")
    try:
        for name, values, script, times in (("NB-07", {}, names[0], 1), ("NB-46b", filled("NB-46b", **action), names[1], 1), ("NB-53", filled("NB-53", **action), names[2], 1), ("NB-57b", store, names[3], 2)):
            if opened:
                t.ok(name, values, "", answer=lambda n: "nod_x " + n)
            else:
                t.no("closed", name, values, "먼저 NB-256을 붙입니다. STEP=open", 2)
            rows = [json.loads(line) for line in log.read_text().splitlines()] if log.exists() else []
            assert [r[:3] for r in rows] == ([[script + ".py", ROAD, []]] * times if opened else []), (name, rows)
            log.unlink(missing_ok=True)
        t.ok("NB-60", filled("NB-60"), "ENROLL_HELPERS_DEFINED")
        code, out, _ = t.paste(f"LAN={lan} SITE=/root/site; enroll_run prepare")
        rows = [json.loads(line) for line in log.read_text().splitlines()] if log.exists() else []
        assert (code == 0 and rows == [["node_contribution_enrollment.py", ROAD, [], ["prepare", "--site", "/root/site"]]]) if opened else (code == 2 and not rows and "STEP=open" in out), (code, rows, out[-400:])
    finally:
        for path, raw in kept.items():
            path.write_bytes(raw)
    note("OK NB-07, 46b, 53, 57b and 60", "reach their command with the file's connection only" if opened else "stop before their command without the file", "; the commands are stand-ins")


SLOTS = "install이면 비울 자리. 다섯 대면 all, 아니면 남은 자리를 한 칸씩 띄어서. finalize면 none"
STANDIN = """import argparse, json, os, sys
assert os.environ["INV_PROVISION_DSN"]
p = argparse.ArgumentParser()
for n in ("package", "state", "previous", "node", "worker", "receipt", "reason", "confirm"): p.add_argument("--" + n)
p.add_argument("--check", action="store_true"); p.add_argument("--apply", action="store_true")
a = p.parse_args()
mode = json.load(open(a.state + "/stand-in.json"))
name = a.state + "/made." + mode["publication"] + "." + a.node
old = os.path.exists(name)
plan = dict(publication=mode["publication"], channelVersion=3, policyVersion=7, existing=old, blocked=a.node == mode.get("busy"))
if a.node == mode.get("refuse"): print(json.dumps(dict(refused="CLOSED_STEP_REQUIRED"))); sys.exit(2)
if a.check: print(json.dumps(dict(plan, confirm=None if old or plan["blocked"] else "c" * 24))); sys.exit(int(plan["blocked"]))
assert a.reason and a.receipt and (old or a.confirm == "c" * 24)
open(name, "a").close()
raw = json.dumps(dict(attempt="00000000-0000-4000-8000-" + a.node[-12:].lower().rjust(12, "0"), batch=mode["batch"], publication=mode["publication"]), sort_keys=True)
if os.path.exists(a.receipt): assert open(a.receipt).read() == raw
else:
    with open(a.receipt, "x") as out: out.write(raw)
if a.node == mode.get("lost"): sys.exit(2)
print(json.dumps(dict(plan, applied=not old)))
"""


def scopes(dsn, secret, epoch, tenant, weak):
    import common
    (REPO / "tools/provision_renewal_scope.py").write_text(STANDIN)
    run("git", "-C", str(REPO), "-c", "user.name=field", "-c", "user.email=field@example.invalid", "commit", "-qam", "stand-in")
    real, common.SHA = common.SHA, run("git", "-C", str(REPO), "rev-parse", "HEAD")
    home, state = PRIVATE / "renewal", PRIVATE / "renewal-state"
    bundle, previous = home / "now", home / "before"
    nodes = {f"node{i}": "nod_" + "0" * 25 + str(i) for i in range(1, 6)}
    for folder in (home, state, bundle, previous, bundle / "nodes"):
        folder.mkdir(mode=0o700)
    for name in ("private-state.json", "control-key.pem", "control-cert.pem", "ca.pem"):
        put(state / name, "{}")
    for node in nodes.values():
        (bundle / "nodes" / node).mkdir(mode=0o700)
        for name in ("previous-node-cert.pem", "node-cert.pem", "rotation.json"):
            put(bundle / "nodes" / node / name, node + name)
    put(previous / "batch.json", "{}")
    put(bundle / "batch.json", json.dumps(dict(tenantId=tenant, recoveryEpoch=epoch, nodes=[dict(nodeId=n) for n in nodes.values()])))
    put(home / "founding.json", json.dumps(dict(tenant=tenant, epoch=epoch, members={s: dict(id=n) for s, n in nodes.items()})))
    batch = digest(bundle / "batch.json")

    def mode(stage, **more):
        put(state / "stand-in.json", json.dumps(dict(publication=stage, batch=batch, **more)))

    def values(stage, **change):
        return {"설치 전이면 install, 서버 인증서를 바꾼 뒤면 finalize": stage, "따로 적어 둔 batch.json의 SHA-256 64자": batch, "이번 묶음 폴더의 절대 경로": bundle,
                "바로 앞에서 마감한 묶음 폴더의 절대 경로": previous, "승인된 founding.json의 절대 경로": home / "founding.json",
                "따로 적어 둔 창설 원문의 SHA-256 64자": digest(home / "founding.json"), "창설 상태 폴더의 절대 경로": state, "install이면 sv-drain의 절대 경로, finalize면 none": drain if stage == "install" else "none",
                SLOTS: "all" if stage == "install" else "none", "기록에 남길 사유": "field check", **change}
    relay, same = Path("/etc/saintvision/renewal-relay"), str
    drain, site = PRIVATE / "sv-drain", Path("/etc/saintvision/sv-approval")
    drain.write_bytes((Path(__file__).parent / "sv-drain").read_bytes())
    drain.chmod(0o700)
    site.mkdir(mode=0o700)
    put(site / "slot", "node3")
    (site / "scope.json").write_bytes(json.dumps(dict(tenant=tenant, epoch=epoch, nodes=nodes), sort_keys=True, separators=(",", ":")).encode())
    (site / "scope.json").chmod(0o600)
    with psycopg.connect(dsn, autocommit=True) as c:  # sv-drain looks for the five of the founding in this database
        for node in nodes.values():
            c.execute("INSERT INTO inv.nodes(tenant_id,node_id,status,recovery_epoch,clock_skew_seconds) VALUES(%s,%s,'online',%s,0) ON CONFLICT DO NOTHING", (tenant, node, epoch))
    with Site(pc3=True, hide=[secret]) as t:
        mode("install")
        t.no("another drain tool", "NB-182", values("install", **{"install이면 sv-drain의 절대 경로, finalize면 none": home / "founding.json"}), "승인된 판이 아닙니다", 2)
        t.no("a slot that is not there", "NB-182", values("install", **{SLOTS: "node1 node6"}), "한 칸씩 띄어", 2)
        put(site / "slot", "node2")
        t.no("slots not emptied", "NB-182", values("install"), "자리를 비우지 못해", 2, dsn=ROAD)
        put(site / "slot", "node3")
        t.no("another batch", "NB-182", values("install", **{"따로 적어 둔 batch.json의 SHA-256 64자": "0" * 64}), "묶음의 해시", dsn=ROAD)
        t.no("another login typed to the drain tool", "NB-182", values("install"), "DBA의 접속이어야 합니다", 2, dsn=weak)
        t.no("the other stage", "NB-182", values("finalize"), "지금 단계는 install")
        mode("install", busy=nodes["node4"])
        t.no("a node at work", "NB-182", values("install"), "진행 중인 작업", dsn=ROAD)
        mode("install", refuse=nodes["node2"])
        t.no("refused by the command", "NB-182", values("install"), "CLOSED_STEP_REQUIRED", dsn=ROAD)
        mode("install")
        t.no("wrong code", "NB-182", values("install"), "아무것도 만들지 않았습니다", dsn=ROAD, confirm=lambda code: "00000000")
        assert not relay.exists() and not list(state.glob("made.*"))
        mode("install", lost=nodes["node3"])
        t.no("an answer was lost", "NB-182", values("install"), "승인된 명령이 거절했습니다", dsn=ROAD, confirm=same)
        mode("install")
        assert "DRAINED node1 node2 node3 node4 node5" in t.ok("NB-182", values("install"), "RENEWAL_SCOPES_READY install 5", dsn=ROAD, confirm=same)
        t.ok("NB-182", values("install"), "RENEWAL_SCOPES_READY install 5", dsn=ROAD, confirm=same)
        mode("finalize")
        t.ok("NB-182", values("finalize"), "RENEWAL_SCOPES_READY finalize 5", confirm=same)
    remaining(dsn, secret, home, state, bundle, nodes, tenant, epoch, relay, mode, values)
    for stage, leaf in (("install", "previous-node-cert.pem"), ("finalize", "node-cert.pem")):
        for slot, node in nodes.items():
            place = relay / batch / stage / slot / "issue"
            plan, scope = (json.loads((place / n).read_bytes()) for n in ("plan.json", "scope.json"))
            assert plan["node"] == node and plan["node-cert"].endswith(node + "/" + leaf) and scope["publication"] == stage and scope["batch"] == batch
            assert all(stat.S_IMODE((place / n).stat().st_mode) == 0o600 for n in ("plan.json", "scope.json"))
    note("OK ten scopes and plans; the scope command here is a stand-in")
    common.SHA = real
    run("git", "-C", str(REPO), "reset", "-q", "--hard", real)


def remaining(dsn, secret, home, state, bundle, nodes, tenant, epoch, relay, mode, values):
    """A departed node leaves four, three or two. Only a closed departure lets the rest go on."""
    endpoint, kept, same = Path("/opt/saintvision/renewal-endpoint"), (bundle / "batch.json").read_bytes(), str
    assert not endpoint.exists()

    def batch_of(ids):
        put(bundle / "batch.json", json.dumps(dict(tenantId=tenant, recoveryEpoch=epoch, nodes=[dict(nodeId=n) for n in ids])))
        put(state / "stand-in.json", json.dumps(dict(publication="install", batch=digest(bundle / "batch.json"))))
        for old in state.glob("made.*"):
            old.unlink()
        return digest(bundle / "batch.json")

    def answer(text, code=0):
        endpoint.write_text("#!/bin/sh\n[ -z \"${INV_PROVISION_DSN+x}\" ] || exit 8\n[ \"$1 $3\" = 'roster install' ] || exit 9\nprintf '%s' '" + text + "'\nexit " + str(code) + "\n")
        endpoint.chmod(0o755)
    with Site(pc3=True, hide=[secret]) as t:
        for gone in (["node1"], ["node5"], ["node2", "node4"], ["node1", "node3", "node5"]):
            left = {s: n for s, n in nodes.items() if s not in gone}
            batch = batch_of(left.values())
            here = values("install", **{SLOTS: " ".join(left), "따로 적어 둔 batch.json의 SHA-256 64자": batch})
            reply = dict(batch=batch, action="install", active=sorted(left.values()), closed=sorted(nodes[s] for s in gone))
            wrong = [json.dumps(dict(reply, batch="0" * 64)), json.dumps(dict(reply, closed=[])), json.dumps(dict(reply, active=sorted(nodes.values()))), "", "{}"]
            for text in wrong if gone == ["node1"] else wrong[1:2]:
                answer(text)
                t.no("departure not proved", "NB-182", here, "이탈이 마감된 것을", dsn=ROAD)
            answer(json.dumps(reply), code=1)
            t.no("roster refused", "NB-182", here, "이탈이 마감된 것을", dsn=ROAD)
            assert not (relay / batch).exists() and not list(state.glob("made.*"))
            answer(json.dumps(reply))
            out = t.ok("NB-182", here, "RENEWAL_SCOPES_READY install " + str(len(left)), dsn=ROAD, confirm=same)
            assert "이탈이 마감된 자리 " + " ".join(gone) in out and out.count("SCOPE node") == len(left)
            assert {p.name for p in (relay / batch / "install").iterdir()} == set(left)
        for ids in ([nodes["node1"]], [*list(nodes.values())[:3], nodes["node1"]], [*list(nodes.values())[:3], "nod_" + "0" * 25 + "9"]):
            batch = batch_of(ids)
            t.no("not a part of the five", "NB-182", values("install", **{"따로 적어 둔 batch.json의 SHA-256 64자": batch}), "창설한 다섯 대의 일부", dsn=ROAD)
    endpoint.unlink()
    (bundle / "batch.json").write_bytes(kept)
    note("OK scopes for four, three and two nodes only after a closed departure; the roster answer here is a stand-in")


@contextmanager
def busy(admin):
    """A real, slow autovacuum worker in another database of the cluster. Nothing here is cancelled by the block."""
    with psycopg.connect(admin, autocommit=True) as c:
        c.execute("CREATE DATABASE busy")
        c.execute("ALTER SYSTEM SET autovacuum_naptime='1s'")
        c.execute("SELECT pg_reload_conf()")
        other = make_conninfo(admin, dbname="busy")
        with psycopg.connect(other, autocommit=True) as b:
            b.execute("CREATE TABLE slow(n int, pad text) WITH (autovacuum_vacuum_threshold=0, autovacuum_vacuum_scale_factor=0,"
                      " autovacuum_vacuum_insert_threshold=0, autovacuum_vacuum_insert_scale_factor=0, autovacuum_vacuum_cost_delay=100, autovacuum_vacuum_cost_limit=1)")
            b.execute("INSERT INTO slow SELECT g, repeat('x', 500) FROM generate_series(1, 60000) g")
            b.execute("DELETE FROM slow WHERE n % 2 = 0")
        seen = "SELECT pid FROM pg_stat_activity WHERE backend_type='autovacuum worker' AND datname='busy'"
        for _ in range(60):
            first = c.execute(seen).fetchone()
            if first:
                break
            time.sleep(1)
        assert first
        yield
        assert c.execute("SHOW autovacuum").fetchone() == ("on",) and c.execute(seen).fetchone() == first
        c.execute("DROP DATABASE busy WITH (FORCE)")
        c.execute("ALTER SYSTEM RESET autovacuum_naptime")
        c.execute("SELECT pg_reload_conf()")


def first_record(admin, dsn, service, passwords, secret):
    """NB-131 to NB-133 as pasted: preparation, login, withdrawal, a second round and the normal access again."""
    values = {"원본 DB의 PGSERVICE": "fixture", "서비스 파일": service, "암호 파일": passwords}
    tools = Path("/opt/saintvision/restore-tools")
    run("git", "-c", "safe.directory=*", "clone", "-q", "--no-hardlinks", str(REPO), str(tools))
    with Site(pc3=True, hide=[secret]) as t:
        full = {**values, "승인 SHA 복원 도구 체크아웃 폴더": tools}
        with psycopg.connect(dsn):
            t.no("another session", "NB-131", full, "다른 접속이 있습니다", 2)
        with busy(admin):
            t.no("automatic maintenance is running", "NB-131", full, "자동 정리가 아직 돌고", limit=240)
        t.no("the founding login has its own right to connect", "NB-131", full, "접속 권한을 따로 받은 다른 로그인", target="saintvision", limit=240)
        with psycopg.connect(admin, autocommit=True) as c:  # the rest of the kept blocks without that login
            c.execute(sql.SQL("ALTER ROLE {} NOLOGIN").format(sql.Identifier(OWNER)))
        for turn in ("first", "second"):
            out = t.ok("NB-131", full, "FIRST_RECORD_LOGIN_ISSUED", target="saintvision", limit=240)
            assert out.index("DB_SETTLED") < out.index("FIRST_RECORD_LOGIN_ISSUED")
            t.ok("NB-132", values, "FIRST_RECORD_LOGIN_WITHDRAWN")
            note("OK a", turn, "round starts from the preparation")
        t.ok("NB-133", values, "DATABASE_ACCESS_RESTORED", target="saintvision")
        with psycopg.connect(admin, autocommit=True) as c:
            c.execute(sql.SQL("ALTER ROLE {} LOGIN").format(sql.Identifier(OWNER)))


def main():
    assert os.environ["GITHUB_ACTIONS"] == "true" and os.geteuid() == 0
    sys.path[:0] = [str(REPO / "tests"), str(REPO / "tools")]
    from pg_full_schema import upgrade
    from transition_operator_rights import operator_check, operator_rights
    from inv.ids import new_id
    PRIVATE.mkdir(mode=0o700)
    admin = os.environ["INV_TEST_ADMIN_DSN"]
    secret, reader_secret = os.urandom(32).hex(), uuid4().hex  # the site's own shape: 64 hex digits
    with psycopg.connect(admin, autocommit=True) as c:
        c.execute("SELECT set_config('log_statement','none',false), set_config('log_min_error_statement','panic',false)")
        c.execute(sql.SQL("ALTER ROLE postgres PASSWORD {}").format(sql.Literal(secret)))
        c.execute("CREATE DATABASE saintvision")
        c.execute("ALTER SYSTEM SET log_statement='all'")
        c.execute("SELECT pg_reload_conf()")
    admin = make_conninfo(admin, password=secret)
    dsn = make_conninfo(admin, dbname="saintvision")
    upgrade(dsn, "0091_single_operator_approval")
    tenant, epoch = str(uuid4()), str(uuid4())
    with psycopg.connect(dsn, autocommit=True) as c:
        c.execute("INSERT INTO inv.control_epoch(singleton,epoch) VALUES(true,%s) ON CONFLICT(singleton) DO UPDATE SET epoch=excluded.epoch", (epoch,))
        c.execute("INSERT INTO inv.tenants VALUES(%s,'fixture')", (tenant,))
        c.execute("INSERT INTO inv.nodes(tenant_id,node_id,status,recovery_epoch,clock_skew_seconds) VALUES(%s,%s,'online',%s,0)", (tenant, new_id("nod"), epoch))
        c.execute(sql.SQL("CREATE ROLE {} LOGIN PASSWORD {}").format(sql.Identifier(READER), sql.Literal(reader_secret)))
        c.execute(f"GRANT USAGE ON SCHEMA inv TO {READER}")
        c.execute(f"GRANT SELECT ON inv.nodes,inv.control_epoch TO {READER}")
    service, passwords, state = PRIVATE / "service", PRIVATE / "password", Path("/etc/saintvision/founding-server")
    put(service, "[fixture]\nhost=127.0.0.1\nport=5432\nuser=postgres\ndbname=saintvision\n")
    put(passwords, f"127.0.0.1:5432:*:postgres:{secret}\n")
    live, new, old = (state / n for n in ("admin.dsn", "admin.dsn.new", "admin.dsn.before-founding"))
    opened = installer_files(dsn, secret, state)
    first = digest(live)

    def values(step, **change):
        row = {STEP: step, STATE: state, "조직 UUID": tenant, "복구 세대 UUID": epoch, NAME: "none" if step == "read" else OWNER,
               BEFORE: digest(live) if step in ("swap", "restore") else "none",
               **dict(zip(DBA, opened if step == "swap" else ("none",) * 3))}
        return {**row, **change}

    def unchanged():
        assert digest(live) == first and not old.exists()

    with Site(pc3=True, hide=[secret, reader_secret]) as t:
        def install():
            text = block("NB-138", {"원본 DB의 PGSERVICE": opened[0], "서비스 파일": opened[1], "암호 파일": opened[2], "창설 표 계정 이름": OWNER},
                         bare={"{{C19_INSTALL_GUARDS_SHA256}}": digest(REPO / "tools/install_transition_guards.py")})
            return t.paste(text, target="saintvision", limit=180)
        out = t.ok("NB-180", values("read"), "ADMIN_DSN 계정=postgres")
        assert "sha256=" + first in out
        t.no("no founding login yet", "NB-180", values("check"), "창설 표 계정의 접속이 아닙니다")
        t.no("before the tables", "NB-180", values("swap"), "창설 표 계정이 없습니다", target=OWNER)
        unchanged()
        with psycopg.connect(dsn, autocommit=True) as c:  # the installer itself refuses: another event trigger is there
            c.execute("CREATE FUNCTION public.fixture_event() RETURNS event_trigger LANGUAGE plpgsql AS 'BEGIN END'")
            c.execute("CREATE EVENT TRIGGER fixture_event ON ddl_command_end EXECUTE FUNCTION public.fixture_event()")
        code, out, _ = install()
        assert code == 3 and "다시 붙이지 않습니다" in out and "rollback-01b.md" in out and "FOUNDING_TABLES_INSTALLED" not in out, out[-500:]
        with psycopg.connect(dsn, autocommit=True) as c:
            c.execute("DROP EVENT TRIGGER fixture_event")
            c.execute("DROP FUNCTION public.fixture_event()")
            assert c.execute("SELECT to_regnamespace('sv_transition')").fetchone() == (None,)
            c.execute(sql.SQL("REVOKE CREATE, CONNECT ON DATABASE saintvision FROM {}").format(sql.Identifier(OWNER)))
            c.execute(sql.SQL("DROP ROLE {}").format(sql.Identifier(OWNER)))
        note("REFUSED NB-138 by the installer, with the one next step")
        code, out, _ = install()
        note("NB-138", code, re.sub(r"[0-9a-f]{32,}", "<hex>", out)[-500:])
        assert code == 0 and "FOUNDING_TABLES_INSTALLED" in out
        code, out, _ = install()
        assert code == 2 and "이미 있습니다" in out
        note("OK NB-138 and its refusal the second time")
        t.no("another file", "NB-180", values("swap", **{BEFORE: "0" * 64}), "바꾸지 않았습니다", target=OWNER)
        t.no("a DBA for reading only", "NB-180", values("check", **{DBA[0]: "fixture"}), "swap에서만", 2)
        t.no("unknown step", "NB-180", values("read", **{STEP: "drop"}), "STEP에 맞는", 2)
        put(state / "private-state.json", "{}")
        t.no("founding already started", "NB-180", values("swap"), "창설이 이미 시작됐습니다", target=OWNER)
        (state / "private-state.json").unlink()
        run("docker", "run", "-d", "--name", "saintvision-worker", "postgres:16", "sleep", "600")
        t.no("a running server", "NB-180", values("swap"), "켜진 서버", 2)
        run("docker", "rm", "-f", "saintvision-worker")
        t.no("another organisation", "NB-180", values("swap", **{"조직 UUID": str(uuid4())}), "노드 등록이 보이지", target=OWNER)
        t.no("another recovery epoch", "NB-180", values("swap", **{"복구 세대 UUID": str(uuid4())}), "복구 세대가", target=OWNER)
        t.no("not confirmed", "NB-180", values("swap"), answer=lambda n: "no " + n)
        assert not new.exists()
        unchanged()
        t.cut("NB-180", values("swap"), target=OWNER)
        assert not new.exists()
        unchanged()
        t.no("business rights missing", "NB-180", values("swap"), "DB 명령이 거절", target=OWNER)
        unchanged()
        assert stat.S_IMODE(new.stat().st_mode) == 0o600
        with psycopg.connect(dsn, autocommit=True) as c:
            for line in operator_rights(OWNER):
                c.execute(line)
            c.execute(f"REVOKE pg_read_all_stats FROM {OWNER}")
        t.no("one right missing", "NB-180", values("swap"), "권한이 모자랍니다: 접속 조회", target=OWNER)
        unchanged()
        with psycopg.connect(dsn, autocommit=True) as c:
            c.execute(f"GRANT pg_read_all_stats TO {OWNER} WITH INHERIT TRUE, SET FALSE")
            c.execute(f"GRANT UPDATE ON sv_transition.fleet_foundings TO {OWNER}")
        t.no("one right too many", "NB-180", values("swap"), "지우거나 고칠 수 있는", target=OWNER)
        unchanged()
        with psycopg.connect(dsn, autocommit=True) as c:
            c.execute(f"REVOKE UPDATE ON sv_transition.fleet_foundings FROM {OWNER}")
            query, wanted = operator_check(OWNER)
            found = dict(c.execute(query).fetchall())
            rows = [k + "|" + v for k, v in sorted(found.items())]
            note("FACT rights after the installation", *rows)
            # The guide prints its own seven rows; the installation adds four. Any other set fails.
            assert (len(rows), hashlib.sha256(" ".join(rows).encode()).hexdigest()) == (11, "85fae9f7ef0bf294ed9249aa2af84fa533f21d38ed4228ed7ad3c257dbfdc282")
            assert all(set(v.split(",")) <= set(found[k].split(",")) for k, v in wanted)
        env = {k: v for k, v in os.environ.items() if not k.startswith(("PG", "INV_"))}
        got = subprocess.run([PY, "-B", "tools/check_transition_definer_profile.py", "--expect", "transition", "--operator-role", OWNER], cwd=REPO, capture_output=True, text=True,
                             env=dict(env, PGSERVICE="fixture", PGSERVICEFILE=str(service), PGPASSFILE=str(passwords), INV_AUDIT_DSN=dsn))
        note("FACT definer profile", got.returncode, re.sub(r"[0-9a-f]{32,}", "<hex>", got.stdout + got.stderr).replace(secret, "<>")[-400:])
        t.cut("NB-180", values("swap"), target=OWNER)
        unchanged()
        out = t.ok("NB-180", values("swap"), "FOUNDING_LOGIN_OK 계정=" + OWNER, target=OWNER)
        made = conninfo_to_dict(live.read_text().strip())
        assert made["user"] == OWNER and made["dbname"] == "saintvision" and len(made["password"]) >= 32 and made["password"] not in out
        assert stat.S_IMODE(live.stat().st_mode) == 0o600 and live.stat().st_uid == 0 and digest(old) == first and not new.exists()
        second = digest(live)
        t.ok("NB-180", values("check"), "sha256=" + second)
        t.no("changed already", "NB-180", values("swap"), "이미 창설 표 계정", target=OWNER)
        put(state / "private-state.json", "{}")
        t.no("no return after the start", "NB-180", values("restore"), "창설이 이미 시작됐습니다", target=OWNER)
        t.ok("NB-180", values("check"), "FOUNDING_LOGIN_OK")
        (state / "private-state.json").unlink()
        t.cut("NB-180", values("restore"), target=OWNER)
        assert not new.exists() and digest(live) == second
        t.cut("NB-180", values("restore"), at=2, target=OWNER)
        assert digest(new) == digest(live) == second
        out = t.ok("NB-180", values("restore"), "ADMIN_DSN_RESTORED 계정=postgres", target=OWNER)
        assert digest(live) == first and digest(new) == second
        t.no("the old login", "NB-180", values("check"), "창설 표 계정의 접속이 아닙니다")
        t.ok("NB-180", values("swap"), "FOUNDING_LOGIN_OK", target=OWNER)
        assert digest(live) == second
        t.no("the founding login is there already", "NB-256", placed("state", "none"), "접속 파일을 바꾸는 일이 이미 시작됐습니다")
        t.ok("NB-256", placed("close"), "INSTALL_DB_CLOSED")
        assert not Path("/run/sv-install-db").exists() and digest(live) == second
    logs = subprocess.run(["docker", "logs", "saintvision-postgres"], capture_output=True, stdin=subprocess.DEVNULL)
    text = (logs.stdout + logs.stderr).decode()
    assert "CREATE ROLE" in text and made["password"] not in text and "SCRAM-SHA-256$" not in text
    note("OK the password is on neither the screen nor the database log")
    first_record(admin, dsn, service, passwords, secret)
    from overlap import overlap
    overlap(dsn, tenant, epoch, service, passwords, [secret])
    stop_login(dsn, secret, epoch, tenant)
    note("login PASS")


if __name__ == "__main__":
    with where():
        main()
