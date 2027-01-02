"""NB-213 and NB-214 on a disposable PostgreSQL 16 with its disk, the archive and the off-site folder on three file systems.

Less than a day of statistics is what a new server really has. A server that ran for a day does not exist here: where a test needs one, a
copy of the product's tool with another threshold stands in, and the note says so. No clock and no statistics are changed."""
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import time

from common import PRIVATE, REPO, Site, note, run

CONTAINER, IMAGE = "saintvision-postgres", os.environ.get("PG_IMAGE", "")
BASE, CONFIG = Path("/srv/wal"), Path("/etc/saintvision/pitr.json")
NAME, STAGE = "운영 PostgreSQL 컨테이너 이름", "S1, S2, S3, S4, 01b, confirm 중 하나"
EVERY, SINCE = "기준 백업을 며칠마다 만드는지. NB-91과 같은 값", "S1이 낸 SINCE. S1이면 none"


def disk(name, mib):
    image, at = BASE / (name + ".img"), BASE / name
    at.mkdir()
    run("truncate", "-s", f"{mib}M", str(image))
    run("mkfs.ext4", "-q", "-m", "0", str(image))
    run("mount", "-o", "loop", str(image), str(at))
    return at


def up(volume):
    run("docker", "run", "-d", "--name", CONTAINER, "--restart", "unless-stopped", "-e", "POSTGRES_PASSWORD=synthetic", "-e", "TZ=UTC",
        "-v", f"{volume}:/var/lib/postgresql/data", IMAGE, "-c", "max_wal_size=64MB", "-c", "min_wal_size=32MB", "-c", "log_timezone=UTC")
    answers()


def answers():
    for _ in range(240):
        if subprocess.run(["docker", "exec", CONTAINER, "pg_isready", "-h", "127.0.0.1", "-U", "postgres"], capture_output=True).returncode == 0:
            return
        time.sleep(0.5)
    raise AssertionError("no answer")


def sql(text):
    return run("docker", "exec", "-u", "postgres", CONTAINER, "psql", "-XqAt", "-v", "ON_ERROR_STOP=1", "-U", "postgres", "-c", text)


def stats():
    return sql("SELECT stats_reset::text || '|' || wal_bytes FROM pg_stat_wal").split("|")


def seen():
    """What the block may never change."""
    return sql("SELECT string_agg(name || setting, ',' ORDER BY name) FROM pg_file_settings"), sorted(str(p) for p in BASE.rglob("*") if "db" not in p.parts), CONFIG.read_bytes()


def main():
    os.chdir("/")
    import store_trial
    store_trial.main()
    BASE.mkdir(mode=0o700)
    db, wal, away = disk("db", 1500), disk("archive", 200000), disk("away", 1000000)
    (db / "data").mkdir()
    for path in (wal / "wal", wal / "bases", away / "wal"):
        path.mkdir(mode=0o700)
    run("age-keygen", "-o", str(BASE / "key"))
    config = dict(container=CONTAINER, archive=str(wal / "wal"), backups=str(wal / "bases"), offsite=str(away / "wal"),
                  recipient=run("age-keygen", "-y", str(BASE / "key")), minFreeGiB=0.1, keepDays=14)
    CONFIG.parent.mkdir(mode=0o755, exist_ok=True)
    CONFIG.write_text(json.dumps(config))
    up(db / "data")
    sql("CREATE TABLE filler AS SELECT g, repeat('x', 200) AS t FROM generate_series(1, 200000) g")
    tool = ["/opt/saintvision/venv/bin/python", "-B", str(REPO / "tools/pitr_archive.py"), "--config", str(CONFIG)]
    run(*tool, "offsite-init")

    def state():  # its exit code is 1 when it only has an alarm to show
        return json.loads(subprocess.run([*tool, "status"], capture_output=True, stdin=subprocess.DEVNULL).stdout)["state"]

    def at(stage, since="none"):
        return {STAGE: stage, EVERY: "7", SINCE: since}
    source = REPO / "tools/pitr_archive.py"
    original = source.read_text(encoding="utf-8")
    shorter = original.replace('round(stats["bytes"] / stats["since"] * 86400) if (stats["since"] or 0) >= 86400 else None', 'stats["bytes"]')
    assert shorter != original

    with Site(pc3=True) as t:
        before = seen()
        t.no("a new server", "NB-213", {NAME: CONTAINER}, "WAL_STATS_SHORT 2", 3)
        t.no("no such container", "NB-213", {NAME: "absent"}, "읽지 못했습니다", 2)
        out = t.no("statistics of less than a day", "NB-214", at("S1"), "시간 더 기다려야 합니다", 3)
        assert re.search(r"통계가 0\.\d시간째입니다\. 2[34]\.\d시간 더", out), out[-400:]
        t.no("a later stage without S1", "NB-214", at("S2"), "STAGE와 SINCE", 2)
        assert seen() == before
        # From here the tool's threshold is a stand-in: the pass with a real day of statistics is not measured here.
        source.write_text(shorter, encoding="utf-8")
        note("STAND-IN the tool takes what the statistics hold so far for one day")
        out = t.ok("NB-214", at("S1"), "CAPACITY_PROVISIONAL_OK SINCE=")
        assert "NULL_REASON 기준 백업이 아직 없음" in out and "DB 디스크와 다름" in out
        note("FACT", *[line for line in out.splitlines() if "GiB" in line])
        since = re.search(r"SINCE=(\S+)", out)[1]
        assert seen() == before
        # Another reason for the same null.
        orphan = wal / "bases/found.tar.age"
        orphan.write_bytes(b"x")
        t.no("null for another reason", "NB-214", at("S1"), "기준 백업 없음이 아닙니다", 3)
        orphan.unlink()
        (db / "wal").mkdir(mode=0o700)
        CONFIG.write_text(json.dumps({**config, "archive": str(db / "wal")}))
        out = t.no("the archive on the database disk", "NB-214", at("S1"), "보관 디스크가", 3)
        assert "DB 디스크와 같음" in out
        CONFIG.write_text(json.dumps(config))
        # Too little room, on each of the three disks.
        for name, place, wanted in (("the archive disk", wal, "보관 디스크가"), ("the off-site folder", away, "복원 PC의 보관 폴더가"), ("the database disk", db, "모자랍니다")):
            filler = place / "filler"
            free = shutil.disk_usage(place).free
            leave = 250 << 20 if place == db else 3 << 30
            run("fallocate", "-l", str(free - leave), str(filler))
            t.no("too little room: " + name, "NB-214", at("S1"), wanted, 3)
            filler.unlink()
        t.no("before it was turned on", "NB-214", at("S2", since), "보관 상태가 off", 3)
        run(*tool, "enable")
        for stage in ("S2", "S3", "S4", "01b"):
            t.ok("NB-214", at(stage, since), "CAPACITY_STILL_OK " + stage)
        t.no("more than the days", "NB-214", at("S3", "2026-01-01T00:00:00Z"), "7일이 지났습니다", 3)
        t.no("confirmed before the restart", "NB-214", at("confirm", since), "보관 상태가 on-after-restart", 3)
        run("umount", str(away))
        t.no("the restore PC is gone", "NB-214", at("S4", since), "", 3)
        run("mount", "-o", "loop", str(BASE / "away.img"), str(away))
        # NB-96 with RESTART=no needs no restart while the setting only waits.
        started = sql("SELECT pg_postmaster_start_time()")
        off = {NAME: CONTAINER, "지금 DB를 재시작해 완전히 끄면 yes, 아니면 no": "no"}
        setting = CONFIG.read_bytes()
        t.no("a wrong answer", "NB-96", off, "", None, answer=lambda code: "yes")
        t.no("neither yes nor no", "NB-96", {**off, list(off)[1]: "maybe"}, "no 또는 yes", 2)
        assert state() == "on-after-restart" and CONFIG.read_bytes() == setting
        out = t.ok("NB-96", off, "DISABLE_DONE RESTART=no", target=CONTAINER)
        assert '"off"' in out and state() == "off" and sql("SELECT pg_postmaster_start_time()") == started
        note("OK turned off before the restart: the database was not restarted")
        run(*tool, "enable")
        # 01b makes the container again on the same volume. Compose gives ten seconds.
        kept = stats()
        run("docker", "stop", "-t", "10", CONTAINER)
        assert run("docker", "inspect", "--format", "{{.State.ExitCode}}", CONTAINER) == "0"
        run("docker", "rm", CONTAINER)
        up(db / "data")
        again = stats()
        assert again[0] == kept[0] and int(again[1]) >= int(kept[1]), (kept, again)
        note("FACT a clean stop and a new container on the same volume keep the WAL statistics")
        t.no("started before the upgrade", "NB-214", at("01b", since), "보관 상태가 on입니다", 3)
        t.no("on, and no base backup yet", "NB-214", at("confirm", since), "NO_BASE_BACKUP", 3)
        # A base backup the product accepts as one, then the confirmation.
        sql("SELECT pg_switch_wal()")
        run(*tool, "verify", "--switch")
        run("docker", "exec", "-u", "postgres", CONTAINER, "pg_basebackup", "-U", "postgres", "-D", "/tmp/base", "-Fp", "-Xs", "-c", "fast")
        home = wal / "bases/base-1"
        home.mkdir(mode=0o700)
        run("docker", "cp", CONTAINER + ":/tmp/base/backup_label", str(home / "backup_label"))
        run("docker", "exec", CONTAINER, "rm", "-rf", "/tmp/base")
        run("age", "-r", config["recipient"], "-o", str(wal / "bases/base-1.tar.age"), str(db / "data/PG_VERSION"))
        run(*tool, "verify", "--switch")
        t.ok("NB-214", at("confirm", since), "CAPACITY_CONFIRMED enough=true")
        import project_limits
        project_limits.trial(t, base=BASE, config=config, disk=disk, seen=seen, tool=tool, container=CONTAINER, image=IMAGE)
        source.write_text(original, encoding="utf-8")
        t.no("the real rule: less than a day after S1", "NB-214", at("confirm", since), "시간 더 기다려야 합니다", 3)
        source.write_text(shorter, encoding="utf-8")
        filler = wal / "filler"
        run("fallocate", "-l", str(shutil.disk_usage(wal).free - (3 << 30)), str(filler))
        t.no("enough is false", "NB-214", at("confirm", since), "enough가 false", 3)
        filler.unlink()
        kept = stats()
        run("docker", "kill", "-s", "KILL", CONTAINER)
        run("docker", "start", CONTAINER)
        answers()
        again = stats()
        assert again[0] != kept[0], (kept, again)
        note("FACT a killed server starts its WAL statistics again")
        source.write_text(original, encoding="utf-8")
        t.no("statistics started again", "NB-214", at("confirm", since), "시간 더 기다려야 합니다", 3)
        # NB-96 once archiving really runs: first only the setting, then with the restart and the timers. The units are stand-ins.
        units = Path("/etc/systemd/system")
        (units / "sv-pitr-collect.timer").write_text("[Timer]\nOnCalendar=daily\n[Install]\nWantedBy=timers.target\n")
        (units / "sv-pitr-collect.service").write_text("[Service]\nType=oneshot\nExecStart=/bin/true\n")
        (units / "sv-pitr-offsite.service").write_text("[Service]\nExecStart=/bin/sleep infinity\n[Install]\nWantedBy=multi-user.target\n")
        run("systemctl", "daemon-reload")
        run("systemctl", "enable", "--now", "sv-pitr-collect.timer", "sv-pitr-offsite.service")
        kept = sorted(p.name for p in (wal / "wal").iterdir())
        started = sql("SELECT pg_postmaster_start_time()")
        t.ok("NB-96", off, "DISABLE_DONE RESTART=no", target=CONTAINER)
        assert state() == "off-after-restart" and sql("SELECT pg_postmaster_start_time()") == started
        assert run("systemctl", "is-active", "sv-pitr-collect.timer") == "active"
        t.ok("NB-96", {**off, list(off)[1]: "yes"}, "DISABLE_DONE RESTART=yes", target=CONTAINER)
        answers()
        assert sql("SHOW archive_mode") == "off" and sql("SELECT pg_postmaster_start_time()") != started
        for unit in ("sv-pitr-collect.timer", "sv-pitr-offsite.service"):
            assert subprocess.run(["systemctl", "is-active", "-q", unit]).returncode and subprocess.run(["systemctl", "is-enabled", "-q", unit]).returncode
        assert set(kept) <= {p.name for p in (wal / "wal").iterdir()}
        note("OK archiving is off after one restart, the timers are off, what was kept is still there")
    note("wal PASS")


if __name__ == "__main__":
    import sys
    from terminal import where
    with where():
        main()
    sys.exit(0)
