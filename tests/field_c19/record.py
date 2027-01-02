"""The business login for the backup records: NB-256 record, the common reading, and a real NB-82a and NB-82b by an ordinary account."""
import json
import os
from pathlib import Path
import pwd
import re
import subprocess
import sys
from uuid import uuid4

import psycopg
from psycopg import sql
from psycopg.conninfo import make_conninfo

from common import REPO, Site, note, run
from login import DATA, FILES, digest, placed, put
from terminal import where

WHO, HOME, NB = "fieldop", Path("/run/sv-record-db"), "NB-256"
ROAD = "host=127.0.0.1 port=5432 dbname=saintvision user=sv_business passfile=/run/sv-record-db/pass"


FAR = Path("/srv/archive")
ARCHIVE = """#!/bin/sh
case "$SSH_ORIGINAL_COMMAND" in
  check) echo "ARCHIVE_ACCOUNT_OK sv-archive /srv/archive";;
  *sftp*) exec /usr/lib/openssh/sftp-server;;
  *) exit 126;;
esac
"""


def far_side(own):
    """A stand-in for the archive account on PC4: the same machine over real ssh and sshfs, with a short forced command."""
    run("apt-get", "install", "-qq", "-y", "sshfs", "openssh-server", env={**os.environ, "DEBIAN_FRONTEND": "noninteractive"})
    run("systemctl", "restart", "ssh")
    run("useradd", "-m", "-s", "/bin/sh", "-p", "*", "sv-archive")
    FAR.mkdir(mode=0o755)
    (FAR / "base").mkdir(mode=0o700)
    run("chown", "sv-archive", str(FAR / "base"))
    tool = Path("/usr/local/bin/archive-stand-in")
    tool.write_text(ARCHIVE)
    tool.chmod(0o755)
    keys, far = own / ".ssh", Path("/home/sv-archive/.ssh")
    for home, who in ((keys, WHO), (far, "sv-archive")):
        home.mkdir(mode=0o700)
    run("ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-f", str(keys / "id_ed25519"))
    (far / "authorized_keys").write_text('restrict,command="/usr/local/bin/archive-stand-in" ' + (keys / "id_ed25519.pub").read_text())
    (keys / "known_hosts").write_text(run("ssh-keyscan", "-t", "ed25519", "127.0.0.1") + "\n")
    run("chown", "-R", WHO + ":", str(keys))
    run("chown", "-R", "sv-archive:", str(far))
    for folder in (keys, far):  # the runner's image gives new files wider rights than ssh accepts
        run("setfacl", "-R", "-b", "-k", str(folder))
        run("chmod", "-R", "go-rwx", str(folder))
    run("setfacl", "-b", "-k", "/home/sv-archive")
    run("chmod", "755", "/home/sv-archive")
    seen = Path("/mnt/base-seen")
    seen.mkdir(mode=0o700)
    run("chown", WHO + ":", str(seen))
    note("STAND-IN the archive account answers on this machine; its own blocks are tested elsewhere")
    return seen


def main():
    assert os.environ["GITHUB_ACTIONS"] == "true" and os.geteuid() == 0
    sys.path[:0] = [str(REPO / "tests"), str(REPO / "tools")]
    from pg_full_schema import upgrade
    from inv.ids import new_id
    admin = os.environ["INV_TEST_ADMIN_DSN"]
    secret, business, tenant, actor = os.urandom(32).hex(), os.urandom(32).hex(), str(uuid4()), new_id("usr")
    with psycopg.connect(admin, autocommit=True) as c:
        c.execute("SELECT set_config('log_statement','none',false), set_config('log_min_error_statement','panic',false)")
        c.execute(sql.SQL("ALTER ROLE postgres PASSWORD {}").format(sql.Literal(secret)))
        c.execute("CREATE DATABASE saintvision")
    dsn = make_conninfo(admin, password=secret, dbname="saintvision")
    upgrade(dsn, "0091_single_operator_approval")
    with psycopg.connect(dsn, autocommit=True) as c:
        c.execute("SELECT set_config('log_statement','none',false)")
        c.execute(sql.SQL("CREATE ROLE sv_business LOGIN NOSUPERUSER NOBYPASSRLS NOCREATEDB NOCREATEROLE NOREPLICATION PASSWORD {}").format(sql.Literal(business)))
        c.execute("GRANT inv_app TO sv_business")
        c.execute("INSERT INTO public.tenants(tenant_id,slug,display_name) VALUES(%s,'synthetic','synthetic')", (tenant,))
        c.execute("INSERT INTO public.users(tenant_id,user_id,external_subject,display_name) VALUES(%s,%s,'synthetic','synthetic')", (tenant, actor))
        c.execute("ALTER SYSTEM SET archive_mode=on")
        c.execute("ALTER SYSTEM SET archive_command='true'")
    run("docker", "restart", "saintvision-postgres")
    for _ in range(60):
        if subprocess.run(["docker", "exec", "saintvision-postgres", "pg_isready", "-h", "127.0.0.1", "-U", "postgres"], capture_output=True, stdin=subprocess.DEVNULL).returncode == 0:
            break
        __import__("time").sleep(0.5)
    box = json.loads(run("docker", "inspect", "saintvision-postgres"))[0]
    volume = next(m["Name"] for m in box["Mounts"] if m["Destination"] == "/var/lib/postgresql/data")
    DATA.mkdir(mode=0o700)
    put(DATA / "data-services.json", json.dumps(dict(project="sv-new", postgres=dict(container=box["Id"], image=box["Image"], volume=volume))))
    line = f"INV_BUSINESS_DSN=postgresql+psycopg://sv_business:{business}@postgres:5432/saintvision\n"
    env = f"INV_RELEASE_COMPOSE_PROJECT=sv-new\nINV_POSTGRES_VOLUME={volume}\nPOSTGRES_PASSWORD={secret}\n"
    put(DATA / "server.env", env + line)
    run("useradd", "-m", "-s", "/bin/bash", "-G", "docker", WHO)
    run("useradd", "-m", "-s", "/bin/bash", "second")
    own = Path("/home") / WHO
    own.chmod(0o700)
    for name in ("private", "work", "keep"):
        (own / name).mkdir(mode=0o700)
        os.chown(own / name, pwd.getpwnam(WHO).pw_uid, pwd.getpwnam(WHO).pw_gid)
    key = Path("/root/synthetic-identity")
    run("age-keygen", "-o", str(key))
    recipient = run("age-keygen", "-y", str(key))
    take = {"조직 UUID": tenant, "담당자 사용자 번호 usr_": actor, "운영 PostgreSQL 컨테이너 이름": "saintvision-postgres", "복구용 공개 키 age1": recipient,
            "평문이 잠시 놓이는 PC3 작업 폴더": own / "work", "PC3 보관 폴더": own / "keep", "새 백업 이름. 예: base-20270115.tar.age": "base-1.tar.age"}

    def rows():
        with psycopg.connect(dsn) as c:
            return c.execute("SELECT (SELECT count(*) FROM public.backup_records WHERE tenant_id=%s),(SELECT count(*) FROM public.audit_events WHERE tenant_id=%s AND action='backup.base_recorded' AND actor_id=%s)",
                             (tenant, tenant, actor)).fetchone()
    with Site(pc3=True, hide=[secret, business]) as t, Site(pc3=own / "private", user=WHO, hide=[secret, business]) as o:
        assert o.paste("id -un")[1].endswith(WHO)

        def no(at, kind, label, wanted):
            code, out, _ = at.paste("usedb " + kind + " && echo ROAD")
            if code != 2 or wanted not in out or "ROAD" in out:
                note("FAIL usedb", label, code, out[-600:])
                raise AssertionError(label)
            note("REFUSED usedb", kind, label)
        o.no("before the file", "NB-82a", take, "먼저 NB-256을 붙입니다. STEP=record", 2)
        t.no("an account this PC does not have", NB, placed("record", who="nobody-here"), "읽지 못했습니다")
        for label, text, wanted in (("no business login in the settings", env, "정한 모양이 아닙니다"), ("two of them", env + line + line, "정한 모양이 아닙니다"),
                                    ("the login of the server instead", env + line.replace("sv_business", "sv_runtime"), "정한 모양이 아닙니다"),
                                    ("the installer instead", env + line.replace("sv_business", "postgres"), "정한 모양이 아닙니다"),
                                    ("a wrong password", env + line.replace(business, "0" * 64), "접속하거나 읽지 못했습니다")):
            put(DATA / "server.env", text)
            t.no(label, NB, placed("record", who=WHO), wanted)
        put(DATA / "server.env", env + line)
        t.no("another list than approved", NB, placed("record", who=WHO, **{FILES[2]: "0" * 64}), "승인한 것이 아닙니다")
        assert not HOME.exists()
        # The power can go right after the folder is made and before its last mode is set.
        HOME.mkdir(mode=0o700)
        (HOME / "other").touch()
        t.no("a folder of that mode with a file in it", NB, placed("record", who=WHO), "주인만 여는 것이 아닙니다")
        t.no("a folder of that mode with a file in it, and closing", NB, placed("record-close", who=WHO), "주인만 여는 것이 아닙니다")
        (HOME / "other").unlink()
        os.chown(HOME, pwd.getpwnam(WHO).pw_uid, -1)
        t.no("an empty folder of another account", NB, placed("record", who=WHO), "정한 계정이 소유한")
        t.no("an empty folder of another account, and closing", NB, placed("record-close", who=WHO), "정한 계정이 소유한")
        os.chown(HOME, 0, -1)
        t.ok(NB, placed("record-close", who=WHO), "RECORD_DB_CLOSED")
        assert not HOME.exists()
        HOME.mkdir(mode=0o700)
        t.ok(NB, placed("record", who=WHO), "RECORD_DB_OPEN " + WHO)
        t.ok(NB, placed("record-close", who=WHO), "RECORD_DB_CLOSED")
        assert not HOME.exists()
        for label, give, back in (("can do more through another role", "GRANT inv_kernel TO sv_business", "REVOKE inv_kernel FROM sv_business"),
                                  ("can hand its role on", "GRANT inv_app TO sv_business WITH ADMIN OPTION", "REVOKE ADMIN OPTION FOR inv_app FROM sv_business"),
                                  ("has no role", "REVOKE inv_app FROM sv_business", "GRANT inv_app TO sv_business"),
                                  ("can make accounts", "ALTER ROLE sv_business CREATEROLE", "ALTER ROLE sv_business NOCREATEROLE")):
            with psycopg.connect(dsn, autocommit=True) as c:
                c.execute(give)
                t.no("the business login " + label, NB, placed("record", who=WHO), "권한이 다릅니다")
                c.execute(back)
            assert not HOME.exists()
        t.cut(NB, placed("record", who=WHO), path="/usr/bin:/bin")
        assert [p.name for p in HOME.iterdir()] == [".pass.part"]
        t.no("a file half written", NB, placed("record-close", who=WHO), "쓰다 만 파일이 남았습니다")
        no(o, "record", "a file half written", "먼저 NB-256을 붙입니다. STEP=record")
        t.ok(NB, placed("record", who=WHO), "RECORD_DB_OPEN " + WHO)
        t.ok(NB, placed("record", who=WHO), "RECORD_DB_OPEN " + WHO)
        file = HOME / "pass"
        assert (HOME.stat().st_mode & 0o777, HOME.stat().st_uid, file.stat().st_mode & 0o777, file.stat().st_uid) == (0o711, 0, 0o600, pwd.getpwnam(WHO).pw_uid)
        assert [p.name for p in HOME.iterdir()] == ["pass"]
        t.no("the file of another account", NB, placed("record", who="second"), "정한 계정이 소유한")
        t.no("the file of another account, and closing", NB, placed("record-close", who="second"), "정한 계정이 소유한")
        code, out, _ = o.paste('usedb record && echo "ROAD [$INV_PROVISION_DSN]"')
        assert code == 0 and "ROAD [" + ROAD + "]" in out, (code, out[-600:])
        o.paste("env; set; ps -ef")
        no(t, "record", "another account reads it", "소유자나 권한이 다릅니다")
        no(o, "install", "an ordinary account and the installer", "root 셸에서")
        with psycopg.connect(dsn, autocommit=True) as c:
            c.execute("GRANT inv_kernel TO sv_business")
            no(o, "record", "the login can do more", "정한 계정의 쓰기 접속이 아닙니다")
            c.execute("REVOKE inv_kernel FROM sv_business")
            c.execute("GRANT inv_app TO sv_business WITH ADMIN OPTION")
            no(o, "record", "the login can hand its role on", "정한 계정의 쓰기 접속이 아닙니다")
            c.execute("REVOKE ADMIN OPTION FOR inv_app FROM sv_business")
        kept = file.read_bytes()
        file.write_bytes(kept.replace(b"sv_business", b"postgres").replace(business.encode(), secret.encode()))
        no(o, "record", "the installer inside the file", "접속 파일의 모양이 다릅니다")
        t.no("another content, and closing", NB, placed("record-close", who=WHO), "이 블록이 놓은 내용이 아닙니다")
        file.write_bytes(kept)
        o.no("nobody of this organisation", "NB-82a", {**take, "담당자 사용자 번호 usr_": new_id("usr")}, "is not an active user", 2)
        assert rows() == (0, 0) and not list((own / "work").glob("plain-*"))
        first = o.ok("NB-82a", take, "BASE_BACKUP_OK", limit=240)
        assert "DB 접속 확인 sv_business saintvision" in first and rows() == (1, 1)
        o.no("the same name once more", "NB-82a", take, '"status": "unavailable"', 2, limit=240)
        assert rows() == (1, 1)
        other = o.ok("NB-82a", {**take, "새 백업 이름. 예: base-20270115.tar.age": "base-2.tar.age"}, "BASE_BACKUP_OK", limit=240)
        assert rows() == (2, 2)
        note("OK NB-82a recorded with the business login; the same name changes nothing, a new name makes another")
        made = dict(re.findall(r"([A-Z_0-9]+)='([^']*)'", other.splitlines()[-2]))
        seen = far_side(own)
        domains = own / "private/map.json"
        domains.write_text(json.dumps({"schemaVersion": "inv-off-site-failure-domains:2", "domains": [
            {"id": "control-server", "mounts": [{"locationPrefix": "control-server/base/", "readRoot": str(own / "keep")}]},
            {"id": "restore-host", "mounts": [{"locationPrefix": "restore-host/base/", "readRoot": str(seen)}]}]}))
        domains.chmod(0o600)
        os.chown(domains, pwd.getpwnam(WHO).pw_uid, pwd.getpwnam(WHO).pw_gid)
        move = {**{"NB-82a의 " + k: made[k] for k in ("NAME", "BACKUP", "SHA256")}, "조직 UUID": tenant, "담당자 사용자 번호 usr_": actor,
                "PC3 보관 폴더": own / "keep", "승인된 위치 지도 파일": domains, "PC3의 빈 연결 폴더": seen}
        bare = {"<PC4의 주소>": "127.0.0.1", "<NB-259b의 TOP>": FAR}
        t.ok(NB, placed("record-close", who=WHO), "RECORD_DB_CLOSED")
        o.no("before the file", "NB-82b", move, "먼저 NB-256을 붙입니다. STEP=record", 2, bare=bare, limit=240)
        assert not os.path.ismount(seen) and (FAR / "base" / made["NAME"]).exists()
        t.ok(NB, placed("record", who=WHO), "RECORD_DB_OPEN " + WHO)
        copies = []
        for _ in range(2):
            copies.append(re.search(r"OFFSITE_OK 원본 (\S+) 장비 밖 사본 (\S+)", o.ok("NB-82b", move, "OFFSITE_OK", bare=bare, limit=240)).groups())
            assert not os.path.ismount(seen)
        assert copies[0] == copies[1] and copies[0][0] == made["BACKUP"]
        with psycopg.connect(dsn) as c:
            assert c.execute("SELECT count(*) FROM public.backup_records WHERE tenant_id=%s AND backup_id=%s AND off_site AND verified", (tenant, copies[0][1])).fetchone() == (1,)
        note("OK NB-82b recorded with the business login, twice the same")
        t.ok(NB, placed("record-close", who=WHO), "RECORD_DB_CLOSED")
        t.ok(NB, placed("record-close", who=WHO), "RECORD_DB_CLOSED")
        assert not HOME.exists() and not Path("/run/sv-install-db").exists()
        no(o, "record", "closed", "먼저 NB-256을 붙입니다. STEP=record")
    note("record PASS")


if __name__ == "__main__":
    with where():
        main()
