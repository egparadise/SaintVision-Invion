"""The PC4 restore blocks with real backups: PC3 is root with its own database, PC4 is the plain account."""
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
from uuid import uuid4

from common import PY, REPO, SHA, Site, note, run
from terminal import last_json, where

SENT, HOME3 = Path("/var/tmp/sent"), Path("/root/pc3")  # what travels between the two machines
ORIGINAL = "/root/s3/original"


def digest(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def source():
    import psycopg
    password = os.environ["POSTGRES_PASSWORD"]
    HOME3.mkdir(mode=0o700)
    service, secret = HOME3 / "service", HOME3 / "password"
    for path, text in ((service, "[fixture]\nhost=127.0.0.1\nport=55432\nuser=postgres\ndbname=saintvision\n"),
                       (secret, f"127.0.0.1:55432:*:postgres:{password}\n")):
        path.touch(0o600)
        path.write_text(text)
    dsn = f"host=127.0.0.1 port=55432 user=postgres password={password} dbname="
    with psycopg.connect(dsn + "postgres", autocommit=True) as c:
        c.execute("CREATE DATABASE saintvision")
    env = dict(os.environ, PGHOST="127.0.0.1", PGPORT="55432", PGUSER="postgres", PGPASSWORD=password, PGDATABASE="saintvision")
    sys.path.insert(0, str(REPO / "tests"))
    from pg_full_schema import upgrade
    upgrade(dsn + "saintvision", "0074_device_withdrawal")
    tenant, epoch = str(uuid4()), str(uuid4())
    with psycopg.connect(dsn + "saintvision", autocommit=True) as c:
        c.execute("INSERT INTO inv.control_epoch(singleton,epoch) VALUES(true,%s) ON CONFLICT(singleton) DO UPDATE SET epoch=excluded.epoch", (epoch,))
        c.execute("INSERT INTO inv.tenants VALUES(%s,'pc3-fixture')", (tenant,))
        from inv.ids import new_id
        c.execute("INSERT INTO inv.nodes(tenant_id,node_id,status,recovery_epoch,clock_skew_seconds) VALUES(%s,%s,'online',%s,0)", (tenant, new_id("nod"), epoch))
    backup = subprocess.run([PY, "tools/pc3_restore.py", "backup", "--directory", "/root/s1-backup", "--revision", "0074_device_withdrawal"],
                            cwd=REPO, check=True, capture_output=True, text=True,
                            env={k: v for k, v in env.items() if not k.startswith("PG")} | dict(PGSERVICE="fixture", PGSERVICEFILE=str(service), PGPASSFILE=str(secret)))
    pins = dict(s1=json.loads(backup.stdout)["transferSha256"])
    with Site(pc3=True, hide=[password]) as t:
        values = {"NB-54a의 서비스 이름": "fixture", "root만 읽는 서비스 파일의 절대 경로": service, "root만 읽는 암호 파일의 절대 경로": secret,
                  "조직 UUID": tenant, "복구 세대 UUID": epoch, "/root 또는 /srv 아래 0700 폴더 안의 아직 없는 절대 경로": ORIGINAL}
        t.no("no private folder yet", "NB-162a", values, "미리 만든", 2)
        Path(ORIGINAL).parent.mkdir(mode=0o700)
        t.no("one step too high", "NB-162a", {**values, "/root 또는 /srv 아래 0700 폴더 안의 아직 없는 절대 경로": "/root/s3-original"}, "두 단계", 2)
        t.no("another organisation", "NB-162a", {**values, "조직 UUID": str(uuid4())})
        got = last_json(t.ok("NB-162a", values, "archiveSha256"))
        t.no("the same place again", "NB-162a", values)
    pins.update(manifest=got["manifestSha256"], archive=got["archiveSha256"])
    account = int(os.environ["SUDO_UID"]), int(os.environ["SUDO_GID"])
    SENT.mkdir(mode=0o700)
    for name, folder in (("s1", "/root/s1-backup"), ("s3", ORIGINAL)):
        shutil.copytree(folder, SENT / name)
    (SENT / "pins").write_text(json.dumps(pins))
    for path in (SENT, *SENT.rglob("*")):
        os.chown(path, *account)
        path.chmod(0o700 if path.is_dir() else 0o600)
    note("source PASS")


def pc4():
    assert os.getuid()
    share, export = Path.home() / "saintvision-share", Path.home() / "export"
    share.mkdir(mode=0o700)
    pins = json.loads((SENT / "pins").read_text())
    with Site() as t:
        build = {"후보 커밋의 깨끗한 체크아웃 폴더": os.environ["GITHUB_WORKSPACE"], "아직 없는 새 전달 폴더의 절대 경로": export}
        t.no("another commit", "NB-163a", {**build, "최종 승인 SHA 40자": "0" * 40})
        out = t.ok("NB-163a", {**build, "최종 승인 SHA 40자": SHA}, "TOOLS sha256:", limit=900)
        tools = [x.split()[1] for x in out.splitlines() if x.startswith("TOOLS sha256:")][-1]
        common = {"승인 기록의 도구 이미지 sha256: ID": tools,
                  "승인 기록의 postgres:16-alpine 이미지 sha256: ID": run("docker", "image", "inspect", "-f", "{{.Id}}", "postgres:16-alpine"),
                  "승인 기록의 verify.tar 해시": digest(export / "verify.tar"), "승인 기록의 pc4_restore.py 해시": digest(export / "pc4_restore.py")}
        values = {**common, "0074 또는 extended": "0074", "백업 때 적은 역할. S1에서 비웠으면 비움": "", "PC3 백업이 낸 transferSha256": pins["s1"]}

        def deliver(work, kind="s1"):
            for name in ("verify.tar", "pc4_restore.py", "pc4_founding_restore.py"):
                shutil.copy(export / name, work / name)
            for name in ("manifest.json", "snapshot.dump"):
                shutil.copy(SENT / kind / name, work / "copy" / name)
                (work / "copy" / name).chmod(0o600)

        def newest():
            return max(share.glob("pc4-check.*"), key=lambda p: p.stat().st_mtime_ns)

        def copied(number):
            deliver(newest())
            return f"COPIED {number}"

        def clean():
            assert not run("docker", "ps", "-aq", "--filter", "name=pc3-restore-") and not run("docker", "ps", "-aq", "--filter", "name=pc4-verify-")
            assert not run("docker", "volume", "ls", "-q", "--filter", "name=restore-")

        # One block for the whole of it.
        t.no("an unknown profile", "NB-178", {**values, "0074 또는 extended": "0091"}, "0074 또는 extended만", 2)
        t.no("another database image", "NB-178", {**values, "승인 기록의 postgres:16-alpine 이미지 sha256: ID": "sha256:" + "0" * 64}, "승인 기록과 다릅니다", 2)
        assert not list(share.iterdir())
        t.no("nothing copied yet", "NB-178", values, answer=lambda n: "no " + n, wanted="실행하지 않았습니다", code=2)
        t.no("said copied but it was not", "NB-178", values, answer=lambda n: "COPIED " + n)
        t.no("another backup arrived", "NB-178", {**values, "PC3 백업이 낸 transferSha256": "0" * 64}, answer=copied)
        assert (newest() / "copy/snapshot.dump").exists() and not (newest() / "pc4-restore.json").exists()
        out = t.no("the result did not arrive on PC3", "NB-178", values, "사본을 지우지 않았습니다", 3, answer=copied, moved=lambda: "0" * 64, limit=600)
        work = newest()
        assert "PC4_RESTORE_OK" in out and (work / "copy/snapshot.dump").exists()
        names = [x for x in out.splitlines() if x.startswith("temporary objects ")][-1].split()[2:]
        done = {"정리할 WORK": work, "화면의 pc4-verify- 이름": names[0], "화면의 pc3-restore- 또는 sv-independent-restore- 이름": names[1], "그 복원의 PIN": pins["s1"]}
        t.ok("NB-165", done, "PC4_COPY_REMOVED")
        t.ok("NB-178", values, "PC4_COPY_REMOVED", answer=copied, moved=lambda: digest(newest() / "pc4-restore.json"), limit=600)
        work = newest()
        assert not (work / "copy").exists() and (work / "pc4-restore.json").stat().st_size
        clean()

        # The separate blocks, for a stop in the middle.
        def workspace():
            out = t.ok("NB-163b", (), "WORK ")
            return Path([x.split()[1] for x in out.splitlines() if x.startswith("WORK ")][-1])
        work = workspace()
        deliver(work)
        out = t.ok("NB-164a", {**values, "NB-163b의 WORK": work}, "PC4_RESTORE_OK", limit=600)
        names = [x for x in out.splitlines() if x.startswith("temporary objects ")][-1].split()[2:]
        t.ok("NB-165", {**done, "정리할 WORK": work, "화면의 pc4-verify- 이름": names[0], "화면의 pc3-restore- 또는 sv-independent-restore- 이름": names[1]}, "PC4_COPY_REMOVED")

        # The founding evidence.
        work = workspace()
        deliver(work, "s3")
        founding = {**common, "S3용으로 새로 만든 WORK": work, "PC3의 NB-162a ORIGINAL 경로": ORIGINAL, "승인 기록의 pc4_founding_restore.py 해시": digest(export / "pc4_founding_restore.py"),
                    "NB-162a의 manifestSha256": pins["manifest"], "NB-162a의 archiveSha256": pins["archive"]}
        t.no("another archive", "NB-164b", {**founding, "NB-162a의 archiveSha256": "0" * 64})
        assert not (work / "verified").exists()
        (work / "start.utc").unlink(missing_ok=True)
        out = t.ok("NB-164b", founding, "PC4_FOUNDING_RESTORE_OK", limit=600)
        names = [x for x in out.splitlines() if x.startswith("temporary objects ")][-1].split()[2:]
        (SENT / "result").mkdir(mode=0o700)
        for name in ("result.json", "witness.json"):
            shutil.copy(work / "verified" / name, SENT / "result" / name)
            pins[name] = digest(work / "verified" / name)
        (SENT / "pins").write_text(json.dumps(pins))
        t.ok("NB-165", {"정리할 WORK": work, "화면의 pc4-verify- 이름": names[0], "화면의 pc3-restore- 또는 sv-independent-restore- 이름": names[1], "그 복원의 PIN": pins["manifest"]}, "PC4_COPY_REMOVED")
        clean()
    note("pc4 PASS")


def back():
    pins = json.loads((SENT / "pins").read_text())
    place = HOME3 / "restore"
    place.mkdir(mode=0o700)
    for name in ("result.json", "witness.json"):
        shutil.copyfile(SENT / "result" / name, place / name)
        (place / name).chmod(0o600)
    values = {"result.json과 witness.json만 있는 root 전용 폴더의 절대 경로": place, "PC4 화면에서 적은 result.json 해시": pins["result.json"],
              "PC4 화면에서 적은 witness.json 해시": pins["witness.json"]}
    with Site(pc3=True) as t:
        t.no("another result", "NB-162b", {**values, "PC4 화면에서 적은 result.json 해시": "0" * 64})
        t.ok("NB-162b", values, "RESTORE_FILES_READY")
    note("back PASS")


if __name__ == "__main__":
    with where():
        {"source": source, "pc4": pc4, "back": back}[sys.argv[1]]()
