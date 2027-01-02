"""NB-249 beside the WAL test: real file systems, a real archive and a base backup; the storage server is a container that only holds the volume."""
import json
import math
import os
from pathlib import Path
import re
import shutil
import subprocess

from common import PRIVATE, REPO, note, run

GIB, WHO = 1 << 30, "sv-wal-test"
CONF = Path("/etc/systemd/system/sv-pitr-offsite.service.d/account.conf")
EVERY, LIMITS, STORE = "기준 백업을 며칠마다 만드는지. NB-91과 같은 값", "NB-160에 적을 node1.json부터 node5.json까지 있는 폴더의 절대 경로", "NB-232에 적은 STORE와 같은 값. start 또는 local"


def free(path):
    got = os.statvfs(path)
    return got.f_bavail * got.f_frsize


def storage(place, image):
    subprocess.run(["docker", "rm", "-f", "saintvision-minio"], capture_output=True)
    run("docker", "run", "-d", "--name", "saintvision-minio", "--entrypoint", "sleep", "-v", f"{place}:/data", image, "infinity")


def trial(t, *, base, config, disk, seen, tool, container, image):
    db, wal, away = base / "db", base / "archive", base / "away"
    store, local = disk("store", 120000), Path("/var/lib/saintvision/objects")
    disk("objects", 1000000)
    local.mkdir(parents=True)
    run("mount", "--bind", str(base / "objects"), str(local))
    run("useradd", "--system", "--no-create-home", "--shell", "/usr/sbin/nologin", "-G", "docker", WHO)
    mine = [wal / "wal", wal / "bases", away / "wal"]
    for path in mine:
        run("chown", "-R", WHO, str(path))
    base.chmod(0o711)
    Path("/etc/saintvision/pitr.json").chmod(0o644)
    limits = PRIVATE / "project-limits"
    limits.mkdir(mode=0o700)
    sizes = {n: (1000 * (n + 3), (8 + n) * GIB) for n in range(1, 6)}

    def write(n, **change):
        path = limits / f"node{n}.json"
        path.touch(0o600)
        path.write_text(json.dumps({"totalCpuMillis": sizes[n][0], "totalMemoryBytes": sizes[n][1], **change}))
    for n in sizes:
        write(n)
    values = {EVERY: "7", LIMITS: limits, STORE: "start"}
    no = lambda label, said, code, **change: refuse(t, label, {**values, **{dict(every=EVERY, limits=LIMITS, store=STORE)[k]: v for k, v in change.items()}}, said, code)

    def held(path):
        return sum(p.stat().st_size for p in path.iterdir() if p.is_file())
    # The product's own numbers, read apart from the block.
    room = json.loads(run("runuser", "-u", WHO, "--", *tool, "capacity", "--backup-every-days", "7"))
    want = next(n for n in room["needs"] if n["keepDays"] == config["keepDays"])
    size = int(run("docker", "exec", "-u", "postgres", container, "psql", "-XqAt", "-U", "postgres", "-c", "SELECT sum(pg_database_size(oid)) FROM pg_database"))
    note("FACT needs", want["walBytes"] >> 20, want["backupBytes"] >> 20, "MiB, database", size >> 20)

    def quota(out):
        got = dict(re.findall(r"^(PROJECT_[A-Z]+) (\d+)", out.replace("\r", ""), re.M))
        assert int(got["PROJECT_CPU"]) == sum(c for c, _ in sizes.values()) and int(got["PROJECT_MEMORY"]) == sum(m for _, m in sizes.values()), got
        assert int(got["PROJECT_QUOTA"]) % GIB == 0
        return int(got["PROJECT_QUOTA"]) // GIB

    def rule(free_bytes, kept):
        return math.floor((free_bytes - kept) / 4 / GIB)
    away_kept = max(0, 1.2 * want["walBytes"] - held(away / "wal")) + 1.2 * want["backupBytes"] + 2 * size + GIB
    before = seen()
    try:
        CONF.parent.mkdir(parents=True, exist_ok=True)
        no("the WAL account is not set", "WAL 보관 계정을 읽지 못했습니다", 2)
        CONF.write_text("[Service]\nUser=root\n")
        no("the WAL account is root", "WAL 보관 계정을 읽지 못했습니다", 2)
        CONF.write_text(f"[Service]\nUser={WHO}\n")
        no("no storage server", "읽지 못했습니다", 2)
        storage(store, image)

        out = t.ok("NB-249", values, "PROJECT_QUOTA")
        note("FACT", *[line for line in out.splitlines() if "GiB" in line])
        assert quota(out) == min(100, rule(free(store), 0), rule(free(away), away_kept)) == rule(free(store), 0), out[-600:]
        note("OK the storage disk is the smaller one")
        out = t.ok("NB-249", {**values, STORE: "local"}, "PROJECT_QUOTA")
        assert quota(out) == 100 and min(rule(free(local), 0), rule(free(away), away_kept)) > 100, out[-600:]
        note("OK never more than 100 GiB")
        filler = away / "filler"
        run("fallocate", "-l", str(free(away) - int(away_kept) - 80 * GIB), str(filler))
        out = t.ok("NB-249", values, "PROJECT_QUOTA")
        assert quota(out) == rule(free(away), away_kept) < rule(free(store), 0), out[-600:]
        note("OK the restore PC's disk is the smaller one")
        filler.unlink()
        run("fallocate", "-l", str(free(away) - 90 * GIB), str(filler))
        no("the restore PC has less than what it will still take", "10GiB보다 작습니다", 3)
        filler.unlink()
        # The volume on the disk of the archive: what the archive will still take is not room for results.
        shared = wal / "objects"
        shared.mkdir()
        storage(shared, image)
        kept = max(0, 1.2 * (want["walBytes"] + want["backupBytes"]) - held(wal / "wal") - held(wal / "bases")) + 2 * size + GIB
        out = t.ok("NB-249", values, "PROJECT_QUOTA")
        assert quota(out) == min(100, rule(free(wal), kept), rule(free(away), away_kept)) and kept > GIB, out[-600:]
        note("OK the storage volume shares the archive's disk")
        shared_db = db / "objects"
        shared_db.mkdir()
        storage(shared_db, image)
        no("the storage volume on the small database disk", "10GiB보다 작습니다", 3)
        storage(store, image)
        shared.rmdir()
        shared_db.rmdir()

        filler = store / "filler"
        run("fallocate", "-l", str(free(store) - 39 * GIB), str(filler))
        no("less than 10 GiB", "넣지 말고 총괄에게 알립니다", 3)
        filler.unlink()
        (limits / "node4.json").rename(limits / "aside")
        no("one node without limits", "절대 경로의 파일이 아닙니다", 2)
        (limits / "aside").rename(limits / "node4.json")
        for label, change, said in (("no memory limit", dict(totalMemoryBytes=None), "node4의 메모리 한도"), ("memory in GiB", dict(totalMemoryBytes=16), "node4의 메모리 한도"), ("a limit in words", dict(totalCpuMillis="4000"), "node4의 프로세서 한도"),
                                    ("cores, not millicores", dict(totalCpuMillis=8), "node4의 프로세서 한도"), ("a true for a number", dict(totalCpuMillis=True), "node4의 프로세서 한도")):
            write(4, **change)
            no(label, said, 3)
        (limits / "node4.json").write_text("{}")
        no("limits without the two numbers", "node4의 한도가 없습니다", 3)
        write(4)
        no("days in words", "숫자로 적으세요", 2, every="7d")
        no("another kind of storage", "start나 local입니다", 2, store="minio")
        run("docker", "stop", "-t", "1", "saintvision-minio")
        no("the storage server is off", "꺼져 있거나", 2)
        run("docker", "start", "saintvision-minio")
        run("umount", str(local))
        local.rmdir()
        no("the folder of results is missing", "디스크를 읽지 못했습니다", 2, store="local")
        run("umount", str(away))
        no("the restore PC is gone", "읽지 못했습니다", 2)
        run("mount", "-o", "loop", str(base / "away.img"), str(away))
        filler = wal / "filler"
        run("fallocate", "-l", str(shutil.disk_usage(wal).free - (3 << 30)), str(filler))
        no("the archive has too little room", "enough가 true가 아닙니다", 2)
        filler.unlink()
        shim = Path("/root/deaf-bin")
        shim.mkdir(mode=0o700, exist_ok=True)
        (shim / "docker").write_text("#!/bin/sh\nexit 1\n")
        (shim / "docker").chmod(0o700)
        t.paste("PATH=/root/deaf-bin:$PATH; hash -r")
        no("Docker does not answer", "읽지 못했습니다", 2)
        t.paste("PATH=${PATH#/root/deaf-bin:}; hash -r")
        t.ok("NB-249", values, "PROJECT_QUOTA")
        assert seen() == before, "something was changed"
        note("OK the settings, the archive and the off-site folder are as before")
    finally:
        subprocess.run(["docker", "rm", "-f", "saintvision-minio"], capture_output=True)
        for path in mine:
            run("chown", "-R", "root:root", str(path))
        base.chmod(0o700)
    note("project limits PASS")


def refuse(t, label, values, said, code):
    out = t.no(label, "NB-249", values, said, code)
    assert "PROJECT_" not in out, out[-400:]
