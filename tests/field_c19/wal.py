"""NB-213, NB-267a, NB-267b and NB-214 on a disposable PostgreSQL 16 with its disk, the archive and the off-site folder on three file systems.

Less than a day of statistics is what a new server really has. A server that ran for a day does not exist here: where a test needs one, a
copy of the product's tool with another threshold stands in, and the note says so. No clock and no statistics are changed."""
import contextlib
import datetime
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import time

from common import PRIVATE, REPO, Site, block, note, run

CONTAINER, IMAGE = "saintvision-postgres", os.environ.get("PG_IMAGE", "")
BASE, CONFIG = Path("/srv/wal"), Path("/etc/saintvision/pitr.json")
NAME, STAGE = "운영 PostgreSQL 컨테이너 이름", "S1, S2, S3, S4, 01b, open, confirm 중 하나"
EVERY, SINCE = "기준 백업을 며칠마다 만드는지. NB-91과 같은 값", "S1이 낸 SINCE. S1이면 none"
KEPT = "S4의 NB-214에 적은 OLD_DAILY"
FROM = "시작할 때는 none, 끝날 때는 시작 때 나온 DAY_START의 = 뒤"
OLD, MOVED = "S0의 NB-267a가 낸 OLD_DAILY의 = 뒤", "NB-229c 바로 뒤 NB-213이 낸 쌓인 WAL의 GiB 숫자. 예: 0.42"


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


PC3 = dict(box="지금 쓰는 운영 PostgreSQL 컨테이너 이름", every="기준 백업을 며칠마다 만드는지. 예: 7", floor="설정 파일에 적을 minFreeGiB. 정수",
           wal="PC3의 WAL 보관 폴더를 둘 자리. 이미 있는 폴더", base="PC3의 기준 백업 폴더를 둘 자리. 이미 있는 폴더")
PC4 = dict(at="PC4의 WAL 보관 폴더를 둘 자리. 이미 있는 폴더", need="NB-267a가 낸 FAR_NEED의 = 뒤")
ROOM = re.compile(r"^(.+?) 실제 여유 (-?[0-9.]+)GiB 필요 ([0-9.]+)GiB", re.M)


def fill(place, leave):
    filler = place / "filler"
    run("fallocate", "-l", str(shutil.disk_usage(place).free - leave), str(filler))
    return filler


@contextlib.contextmanager
def broken_du(times=10 ** 6):
    """du in the container prints a number and still fails, as it does when a file goes away under it."""
    at = run("docker", "exec", CONTAINER, "sh", "-c", "command -v du")
    real = "busybox du" if run("docker", "exec", CONTAINER, "sh", "-c", f"readlink {at} || true").endswith("busybox") else at + ".real"
    fake = f"""#!/bin/sh
n=$(cat /tmp/du-calls 2>/dev/null || echo 0); echo $((n + 1)) >/tmp/du-calls
{real} "$@"; s=$?
[ "$n" -ge {times} ] || exit 1
exit $s
"""
    (BASE / "du").write_text(fake)
    run("docker", "exec", "-u", "root", CONTAINER, "mv", at, at + ".real")
    run("docker", "cp", str(BASE / "du"), f"{CONTAINER}:{at}")
    run("docker", "exec", "-u", "root", CONTAINER, "sh", "-c", f"chmod 755 {at}; rm -f /tmp/du-calls")
    (BASE / "du").unlink()
    try:
        yield
        assert int(run("docker", "exec", CONTAINER, "cat", "/tmp/du-calls")) >= min(times, 5)
    finally:
        run("docker", "exec", "-u", "root", CONTAINER, "sh", "-c", f"mv {at}.real {at}; rm -f /tmp/du-calls")


@contextlib.contextmanager
def other_name():
    global CONTAINER
    kept, CONTAINER = CONTAINER, "trial-old-db"
    run("docker", "rename", kept, CONTAINER)
    try:
        yield
    finally:
        run("docker", "rename", CONTAINER, kept)
        CONTAINER = kept


def written(t):
    """NB-213 on less than a day, and with that bound taken away for its answer."""
    t.no("a new server", "NB-213", {NAME: CONTAINER}, "WAL_STATS_SHORT 2", 3)
    text = block("NB-213", {NAME: CONTAINER})
    assert text.count("if hours < 24:") == 1
    code, out, _ = t.paste(text.replace("if hours < 24:", "if hours < 0:"))
    assert code == 0 and re.search(r"^WAL_STATS_OK 하루 평균 [0-9.]+GiB", out, re.M), (code, out[-600:])
    note("STAND-IN NB-213 takes what the statistics hold so far for one day", CONTAINER, code)


def early(t, db, wal, away):
    """NB-267a and NB-267b before anything is prepared. Returns what the archive disk needs, to compare with NB-214."""
    def a(**kw):
        return {PC3[k]: v for k, v in {**dict(box=CONTAINER, every="7", floor="1", wal=wal, base=wal), **kw}.items()}

    def b(need, at=away):
        return {PC4["at"]: at, PC4["need"]: need}

    def rows(out, *names):
        found = {m[0]: (float(m[1]), float(m[2])) for m in ROOM.findall(out)}
        assert set(found) == set(names), (names, out[-600:])
        return found
    both, disks = "PC3 WAL 보관 + 기준 백업 디스크", "PC3 DB 디스크"
    out = t.no("less than a day, seen early", "NB-267a", a(), "PREP_CAPACITY_UNMEASURED", 4)
    least = re.search(r"FAR_NEED=(least:\d+)", out)[1]
    assert rows(out, both, disks)[both][1] > 113.4 and int(least[6:]) > 113.4 * 2 ** 30, out[-600:]
    out = t.no("only the least, on PC4", "NB-267b", b(least), "PREP_CAPACITY_UNMEASURED", 4)
    rows(out, "PC4 WAL 보관 디스크")
    for label, change in (("no such container", dict(box="absent")), ("no such folder", dict(wal=wal / "absent")), ("a relative folder", dict(base="srv")), ("another way to the folder", dict(wal=str(wal) + "/../archive")),
                          ("no number of days", dict(every="0")), ("no whole number", dict(floor="0.5"))):
        t.no(label, "NB-267a", a(**change), "No such container" if label == "no such container" else "중단", 2)
    for label, need in (("nothing from PC3", "none"), ("another word", "OK:" + least[6:]), ("a number alone", least[6:]), ("a number too small to be one", "full:1000")):
        t.no(label, "NB-267b", b(need), "FAR_NEED가 아닙니다", 2)
    t.no("no such folder on PC4", "NB-267b", b(least, away / "absent"), "이미 있는 폴더", 2)
    # A day of statistics does not exist here: the same block with what was written so far taken for one day.
    real = block("NB-267a", a())

    def day(**kw):
        text = block("NB-267a", a(**kw))
        for old, new in (("clock_timestamp()-stats_reset >= interval '1 day'", "true"), ("/extract(epoch FROM clock_timestamp()-stats_reset)*86400", ""), ('"$AGE" -ge 86400', '"$AGE" -ge 0')):
            assert text.count(old) == 1, old
            text = text.replace(old, new)
        code, out, _ = t.paste(text)
        return code, out
    note("STAND-IN NB-267a takes what the statistics hold so far for one day")
    code, out = day()
    assert code == 0 and "PREP_CAPACITY_OK PC3" in out, (code, out[-600:])
    full, wanted, old = re.search(r"FAR_NEED=(full:\d+)", out)[1], rows(out, both, disks), re.search(r"OLD_DAILY=(\d+)", out)[1]
    assert int(full[5:]) > int(least[6:])
    t.ok("NB-267b", b(full), "PREP_CAPACITY_OK PC4")
    code, out = day(base=away)
    assert code == 0 and len(rows(out, "PC3 WAL 보관 디스크", "PC3 기준 백업 디스크", disks)) == 3, (code, out[-600:])
    # What shares a disk is added up: every way to lay out the three.
    wants = lambda out: {name: need for name, (_, need) in {m[0]: (float(m[1]), float(m[2])) for m in ROOM.findall(out)}.items()}
    apart = wants(day(base=away)[1])
    d, w, b_ = (apart["PC3 %s 디스크" % n] for n in ("DB", "WAL 보관", "기준 백업"))
    for label, change, expected, wanted_code in (
            ("the archive on the database disk", dict(wal=db), {"DB + WAL 보관": d + w, "기준 백업": b_}, 3),
            ("the base backups on the database disk", dict(base=db), {"DB + 기준 백업": d + b_, "WAL 보관": w}, None),
            ("all three on one disk", dict(wal=db, base=db), {"DB + WAL 보관 + 기준 백업": d + w + b_}, 3)):
        code, out = day(**change)
        got = wants(out)
        assert set(got) == {"PC3 %s 디스크" % n for n in expected} and all(abs(got["PC3 %s 디스크" % n] - v) < 0.1 for n, v in expected.items()), (label, got, expected)
        assert code == (3 if "부족" in out else 0) and wanted_code in (None, code) and "FAR_NEED=full:" in out, (label, code, out[-600:])
        note("FACT NB-267a", label, code, got)
    # Each of the two fits alone on the database disk, both together do not.
    filler = fill(db, int((d + b_) * (1 << 30)) - (100 << 20))
    code, out = day(base=away)
    assert code == 0, (code, out[-600:])
    code, out = day(base=db)
    assert code == 3 and "PC3 DB + 기준 백업 디스크" in out and out.count("부족") == 1, (code, out[-600:])
    note("REFUSED NB-267a the database and the base backups fit alone and not together", code)
    filler.unlink()
    with broken_du():
        t.no("du fails after it printed a number", "NB-267a", a(), "DB 폴더의 크기를 다섯 번 읽지 못했습니다", 2)
    with broken_du(2):
        assert "FAR_NEED=" in t.no("du fails twice, then works", "NB-267a", a(), "PREP_CAPACITY_UNMEASURED", 4)
    for label, place, leave in (("the archive disk", wal, 3 << 30), ("the database disk", db, 250 << 20)):
        filler = fill(place, leave)
        code, out = day()
        assert code == 3 and "PREP_CAPACITY_SHORT PC3" in out and "OK" not in out and out.count("부족") == 1 and "FAR_NEED=full:" in out, (label, code, out[-600:])
        rows(out, both, disks)
        out = t.no("too little even for the least: " + label, "NB-267a", a(), "PREP_CAPACITY_SHORT PC3", 3)
        assert "FAR_NEED=least:" in out
        filler.unlink()
        note("REFUSED NB-267a too little room:", label, code)
    filler = fill(away, 3 << 30)
    for need in (full, least):
        out = t.no("too little room on PC4", "NB-267b", b(need), "PREP_CAPACITY_SHORT PC4", 3)
        rows(out, "PC4 WAL 보관 디스크")
    filler.unlink()
    assert real == block("NB-267a", a())
    return wanted[both][1], old


def rates(t, at, usual):
    """NB-214 asks for the larger of the two days and for what the move really wrote; neither number can ask for less than before."""
    gib, places = 1 << 30, ("WAL 보관 + 기준 백업 디스크", "복원 PC의 보관 폴더", "DB 디스크")
    need = lambda out: {m[0]: float(m[2]) for m in ROOM.findall(out)}
    day = lambda out: [float(x) for x in re.search(r"새 DB (\S+)GiB \(.*?옛 DB (\S+)GiB\. 큰 쪽 (\S+)GiB", out).groups()]
    base, (new, _, top) = need(usual), day(usual)
    for label, bad in (("no old day", dict(old="none")), ("an old day of nothing", dict(old="0")), ("an old day in GiB", dict(old="4.55")), ("what moved, cut short", dict(moved="0.4")), ("what moved, as a word", dict(moved="none"))):
        t.no(label, "NB-214", at("S1", **bad), "OLD_DAILY는 바이트 숫자", 2)
    out = t.ok("NB-214", at("S1", old="1"), "CAPACITY_PROVISIONAL_OK")
    assert day(out)[0] == day(out)[2] >= new and need(out)["WAL 보관 + 기준 백업 디스크"] >= base["WAL 보관 + 기준 백업 디스크"] - 0.1, out[-800:]
    note("OK an idle old server never asks for less than the new one's own statistics")
    least = 288 * 16 / 1024
    out = t.ok("NB-214", at("S1", old=str(1 * gib)), "CAPACITY_PROVISIONAL_OK")
    now = need(out)
    assert abs(day(out)[2] - (1 + least)) < 0.011, out[-800:]
    for place in places[:2]:
        assert abs(now[place] - base[place] - 1.2 * 21 * (1 + least - top)) < 0.3, (place, now, base, top)
    note("OK the busier old server sets the day", base["WAL 보관 + 기준 백업 디스크"], now["WAL 보관 + 기준 백업 디스크"])
    size = float(re.search(r"한꺼번에 생기는 양 (\S+)GiB", usual)[1])
    out = t.ok("NB-214", at("S1", moved="1.00"), "CAPACITY_PROVISIONAL_OK")
    now = need(out)
    assert "한꺼번에 생기는 양 1.01GiB" in out and size < 1, out[-800:]
    for place in places:
        assert abs(now[place] - base[place] - 1.2 * (1.01 - size)) < 0.1, (place, now, base, size)
    note("OK what the move wrote is added once", size, "1.01")
    out = t.no("too little room for the old server's day", "NB-214", at("S1", old=str(5 * gib)), "기준 백업 디스크가", 3)
    assert "enough가 false" not in out and day(out)[2] > 9
    t.no("too little room for what moved", "NB-214", at("S1", moved="9.00"), "DB 디스크가", 3)


def days(out, wal, away):
    """How long the free room lasts. What is stored already is no room, and what NB-214 calls room is more."""
    near, far, short = map(float, re.search(r"남은 날 WAL 보관 디스크 ([0-9.]+) 복원 PC ([0-9.]+) 짧은 쪽 ([0-9.]+)", out).groups())
    rate = float(re.search(r"큰 쪽 ([0-9.]+)GiB", out)[1])
    one, copies = re.search(r"기준 백업 ([0-9.]+)GiB x (\d+)", out).groups()
    gib = 1 << 30
    assert abs(far - shutil.disk_usage(away).free / gib / rate) < 0.3 and short == min(near, far), out[-900:]
    assert abs(near - max(0, shutil.disk_usage(wal).free / gib - float(one) * int(copies)) / rate) < 0.3, out[-900:]
    note("FACT days left", near, far)
    return near


def measured(t):
    """NB-268: only what was written between two readings a day apart. The day itself is a stand-in: the first reading is given an earlier time."""
    v = lambda start, old="1": {NAME: CONTAINER, FROM: start, KEPT: old}
    t.no("no such container", "NB-268", {NAME: "absent", FROM: "none", KEPT: "1"}, "통계를 읽지 못했습니다", 2)
    for bad in ("yes", "1:2:3:4", "DAY_START=none"):
        t.no("no first reading", "NB-268", v(bad), "FROM은", 2)
    for bad in ("none", "0", "4.55"):
        t.no("no earlier day", "NB-268", v("none", bad), "OLD는", 2)
    line = re.search(r"DAY_START=(\S+)", t.ok("NB-268", v("none"), "DAY_START="))[1]
    db, reset, at, was = map(int, line.split(":"))
    t.no("less than a day", "NB-268", v(line), "DAY_SHORT", 3)
    make = lambda **kw: "%d:%016d:%016d:%d" % tuple(kw.get(k, x) for k, x in zip(("db", "reset", "at", "was"), (db, reset, at - 2 * 86400 * 10 ** 6, was)))
    sql("CREATE TABLE later AS SELECT g, repeat('y', 200) AS t FROM generate_series(1, 50000) g")
    sql("SELECT pg_switch_wal()")
    time.sleep(2)
    t.no("another database", "NB-268", v(make(db=db + 1)), "다른 DB", 3)
    t.no("statistics started again", "NB-268", v(make(reset=reset - 1)), "처음부터 다시 쌓였습니다", 3)
    t.no("fewer bytes than before", "NB-268", v(make(was=10 ** 15)), "처음부터 다시 쌓였습니다", 3)
    t.no("one minute short of a day", "NB-268", v(make(at=(int(time.time()) - 86400 + 60) * 10 ** 6)), "DAY_SHORT", 3)
    # Less than one second short of a day, with the clock of the statement itself as the stand-in: whole seconds would let it pass.
    text = block("NB-268", v(make()))
    for over, wanted in ((-500000, 3), (0, 0)):
        edited = text.replace("(extract(epoch FROM clock_timestamp())*1000000)::bigint", str(at + 86400 * 10 ** 6 + over))
        edited = edited.replace(make(), make(at=at))
        assert edited != text
        code, out, _ = t.paste(edited)
        assert code == wanted and ("DAY_SHORT 24시간까지 1초" in out) == (wanted == 3), (over, code, out[-400:])
    note("REFUSED NB-268 half a second short of a day; exactly a day passes")
    now = lambda: int(sql("SELECT wal_bytes::bigint FROM pg_stat_wal"))
    low = now()
    out = t.ok("NB-268", v(make()), "DAY_MEASURED")
    day, high = int(re.search(r"OLD_DAILY=(\d+)", out)[1]), now()
    assert (low - was) / 2 * 0.99 <= day <= (high - was) / 2 + 1 and low > was, (day, low, high, was)
    out = t.ok("NB-268", v(make(), str(day * 1000)), "DAY_MEASURED")
    assert int(re.search(r"OLD_DAILY=(\d+)", out)[1]) == day * 1000, out
    note("OK a quiet day never lowers the earlier amount")
    note("STAND-IN the first reading of NB-268 was given a time two days earlier; the amount is the real difference", day)
    return str(day)


def main():
    os.chdir("/")
    import store_trial
    store_trial.main()
    BASE.mkdir(mode=0o700)
    db, wal, away = disk("db", 6000), disk("archive", 200000), disk("away", 1000000)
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

    def at(stage, since="none", old=None, moved="0.00"):
        return {STAGE: stage, EVERY: "7", SINCE: since, OLD: old or held[0], MOVED: moved}
    held = ["1"]  # what the old server wrote in a day, as NB-267a prints it
    source = REPO / "tools/pitr_archive.py"
    original = source.read_text(encoding="utf-8")
    shorter = original.replace('round(stats["bytes"] / stats["since"] * 86400) if (stats["since"] or 0) >= 86400 else None', 'stats["bytes"]')
    assert shorter != original
    # NB-214 reads the hours itself: the same stand-in says a day has gone by.
    ask = '        return self.inside("psql", "-X", "-qAt"'
    assert shorter.count(ask) == 1
    shorter = shorter.replace(ask, '        if text == "SELECT extract(epoch FROM clock_timestamp()-stats_reset)/3600 FROM pg_stat_wal": return "24.5"\n' + ask)

    with Site(pc3=True) as t:
        before = seen()
        t.no("no such container", "NB-213", {NAME: "absent"}, "No such container", 2)
        with other_name():  # the old server: its own name, so the block reads the port and the socket from its record
            written(t)
            early_need, held[0] = early(t, db, wal, away)
        written(t)
        note("OK the same blocks under the name of the old server and, for NB-213, of the new one")
        out = t.no("statistics of less than a day", "NB-214", at("S1"), "시간 더 기다려야 합니다", 3)
        assert len(re.findall(r"실제 여유 \S+GiB 필요 \S+GiB 이상", out)) == 3, out[-800:]
        assert re.search(r"통계가 0\.\d시간째입니다\. 2[34]\.\d시간 더", out), out[-400:]
        t.no("a later stage without S1", "NB-214", at("S2"), "STAGE와 SINCE", 2)
        assert seen() == before
        # From here the tool's threshold is a stand-in: the pass with a real day of statistics is not measured here.
        source.write_text(shorter, encoding="utf-8")
        note("STAND-IN the tool takes what the statistics hold so far for one day")
        out = t.ok("NB-214", at("S1"), "CAPACITY_PROVISIONAL_OK SINCE=")
        assert "NULL_REASON 기준 백업이 아직 없음" in out and "DB 디스크와 다름" in out
        note("FACT", *[line for line in out.splitlines() if "GiB" in line])
        need = {m[0]: float(m[2]) for m in ROOM.findall(out)}
        assert set(need) == {"WAL 보관 + 기준 백업 디스크", "복원 PC의 보관 폴더", "DB 디스크"} and abs(need["WAL 보관 + 기준 백업 디스크"] - early_need) < 0.02 * early_need, (need, early_need)
        note("FACT the early look and NB-214 ask for the same room", early_need, need["WAL 보관 + 기준 백업 디스크"])
        since = re.search(r"SINCE=(\S+)", out)[1]
        assert seen() == before
        rates(t, at, out)
        assert seen() == before
        # Another reason for the same null.
        orphan = wal / "bases/found.tar.age"
        orphan.write_bytes(b"x")
        t.no("null for another reason", "NB-214", at("S1"), "기준 백업 없음이 아닙니다", 3)
        orphan.unlink()
        (db / "wal").mkdir(mode=0o700)
        CONFIG.write_text(json.dumps({**config, "archive": str(db / "wal")}))
        out = t.no("the archive on the database disk", "NB-214", at("S1"), "DB + WAL 보관 디스크가", 3)
        assert "DB 디스크와 같음" in out
        together = {m[0]: float(m[2]) for m in ROOM.findall(out)}
        assert abs(together["DB + WAL 보관 디스크"] - need["DB 디스크"] - need["복원 PC의 보관 폴더"]) < 0.3, (together, need)
        (db / "bases").mkdir(mode=0o700)
        CONFIG.write_text(json.dumps({**config, "backups": str(db / "bases")}))
        out = t.ok("NB-214", at("S1"), "CAPACITY_PROVISIONAL_OK")
        together = {m[0]: float(m[2]) for m in ROOM.findall(out)}
        assert set(together) == {"DB + 기준 백업 디스크", "WAL 보관 디스크", "복원 PC의 보관 폴더"}, together
        base_need = need["WAL 보관 + 기준 백업 디스크"] - together["WAL 보관 디스크"]
        assert abs(together["DB + 기준 백업 디스크"] - need["DB 디스크"] - base_need) < 0.3, (together, need)
        # Each of the two fits alone on that disk, both together do not.
        filler = fill(db, int(together["DB + 기준 백업 디스크"] * (1 << 30)) - (100 << 20))
        t.no("the database and the base backups fit alone and not together", "NB-214", at("S1"), "DB + 기준 백업 디스크가", 3)
        filler.unlink()  # a disk this full would raise an alarm about the archive before its room is judged
        CONFIG.write_text(json.dumps({**config, "archive": str(db / "wal"), "backups": str(db / "bases")}))
        out = t.no("all three on one disk", "NB-214", at("S1"), "DB + WAL 보관 + 기준 백업 디스크가", 3)
        assert len(ROOM.findall(out)) == 2, out[-800:]
        CONFIG.write_text(json.dumps(config))
        with broken_du():
            t.no("du fails after it printed a number", "NB-214", at("S1"), "중단", 3)
        # Too little room, on each of the three disks.
        for name, place, wanted in (("the archive disk", wal, "기준 백업 디스크가"), ("the off-site folder", away, "복원 PC의 보관 폴더가"), ("the database disk", db, "모자랍니다")):
            filler = place / "filler"
            free = shutil.disk_usage(place).free
            leave = 250 << 20 if place == db else 3 << 30
            run("fallocate", "-l", str(free - leave), str(filler))
            out = t.no("too little room: " + name, "NB-214", at("S1"), wanted, 3)
            assert len(ROOM.findall(out)) == 3, out[-800:]  # the other two are seen as well
            filler.unlink()
        t.no("before it was turned on", "NB-214", at("S2", since), "보관 상태가 off", 3)
        run(*tool, "enable")
        for stage in ("S2", "S3", "S4", "01b"):
            t.ok("NB-214", at(stage, since), "CAPACITY_STILL_OK " + stage)
        t.no("more than the days", "NB-214", at("S3", "2026-01-01T00:00:00Z"), "7일이 지났습니다", 3)
        t.no("about to open before the restart", "NB-214", at("open", since), "보관 상태가 on-after-restart", 3)
        t.no("confirmed before the restart", "NB-214", at("confirm", since), "보관 상태가 on-after-restart", 3)
        run("umount", str(away))
        out = t.no("the restore PC is gone", "NB-214", at("S4", since), "복원 PC의 보관 폴더 실제 여유 읽지 못함", 3)
        assert len(ROOM.findall(out)) == 2, out[-800:]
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
        days(t.ok("NB-214", at("open", since), "CAPACITY_STILL_OK open"), wal, away)
        t.no("about to open, without S1", "NB-214", at("open"), "STAGE와 SINCE", 2)
        t.no("about to open, more than the days", "NB-214", at("open", "2026-01-01T00:00:00Z"), "7일이 지났습니다", 3)
        past = (datetime.datetime.now(datetime.timezone.utc) - datetime.timedelta(days=2)).strftime("%Y-%m-%dT%H:%M:%SZ")
        t.no("about to open, the statistics began after S1", "NB-214", at("open", past), "통계가 처음부터 다시 쌓였습니다", 3)
        # A kept archive of more than a day gives the product a daily amount, and the statistics are still too young.
        source.write_text(original, encoding="utf-8")
        for _ in range(2):
            run(*tool, "verify", "--switch")
        files = sorted(p for p in (wal / "wal").iterdir() if re.fullmatch("[0-9A-F]{24}", p.name))
        assert len(files) > 1, files
        when = files[0].stat()
        copy = away / "wal" / (files[0].name + ".gz.age")
        assert copy.stat().st_size > 0  # sent by the product itself: an old file without its copy would raise an alarm first
        os.utime(files[0], (when.st_atime, when.st_mtime - 2 * 86400))
        out = t.no("about to open, a day in the archive and less than a day of statistics", "NB-214", at("open", since), "시간 더 기다려야 합니다", 3)
        assert "(archived)" in out, out[-800:]
        os.utime(files[0], (when.st_atime, when.st_mtime))
        source.write_text(shorter, encoding="utf-8")
        filler = fill(wal, 300 << 20)
        out = t.no("about to open, the archive disk almost full", "NB-214", at("open", since), "경보가 있습니다: ARCHIVE_DISK_LOW", 3)  # the alarm speaks before the room does
        assert days(out, wal, away) == 0, out[-800:]  # what is free now is less than the base backups still to come
        filler.unlink()
        filler = fill(wal, 3 << 30)
        out = t.no("about to open, the archive disk filled since", "NB-214", at("open", since), "기준 백업 디스크가", 3)
        assert 0 < days(out, wal, away) < 1, out[-800:]
        filler.unlink()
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
        t.ok("NB-214", at("confirm", since, old=measured(t)), "CAPACITY_CONFIRMED enough=true")
        t.no("the measured day asks for more than there is", "NB-214", at("confirm", since, old=str(6 << 30)), "기준 백업 디스크가", 3)
        import project_limits
        project_limits.trial(t, base=BASE, config=config, disk=disk, seen=seen, tool=tool, container=CONTAINER, image=IMAGE)
        source.write_text(original, encoding="utf-8")
        t.no("the real rule: less than a day after S1", "NB-214", at("confirm", since), "시간 더 기다려야 합니다", 3)
        source.write_text(shorter, encoding="utf-8")
        filler = wal / "filler"
        run("fallocate", "-l", str(shutil.disk_usage(wal).free - (3 << 30)), str(filler))
        out = t.no("enough is false", "NB-214", at("confirm", since), "enough가 false", 3)
        assert len(ROOM.findall(out)) == 3 and "기준 백업 디스크가" in out, out[-800:]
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
