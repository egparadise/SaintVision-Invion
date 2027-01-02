"""NB-276a: the clock and the free space, read on each Linux machine before the old servers are stopped."""
import os
from pathlib import Path
import re
import subprocess

from common import Site, note, run
from terminal import where

PC, OLD, BYTES = "PC1, PC2, PC3, PC4 중 이 PC", "PC3이면 NB-230의 look이 보인 옛 DB의 컨테이너 번호 64자. 다른 PC면 -", "PC4이면 PC3이 낸 OLD_DB_BYTES의 숫자. 다른 PC면 -"
BIN = Path("/root/before-bin")


def stand_in(name, body):
    BIN.mkdir(mode=0o700, exist_ok=True)
    (BIN / name).write_text("#!/bin/bash\n" + body)
    (BIN / name).chmod(0o700)


def main():
    db = run("docker", "run", "-d", "--pull=never", "-e", "POSTGRES_PASSWORD=" + os.urandom(16).hex(), "postgres:16-alpine")
    other = run("docker", "create", "--pull=never", "--entrypoint", "/bin/true", "-v", "/srv:/srv:ro", "postgres:16-alpine")
    for _ in range(60):
        if subprocess.run(["docker", "exec", db, "pg_isready", "-h", "127.0.0.1"], capture_output=True, stdin=subprocess.DEVNULL).returncode == 0:
            break
        run("sleep", "1")
    shown = lambda: (run("docker", "inspect", "--format", "{{.State.Status}} {{.State.StartedAt}}", db), run("docker", "ps", "-aq", "--no-trunc"), run("docker", "volume", "ls", "-q"))
    with Site() as t:
        v = lambda pc, old="-", size="-": {PC: pc, OLD: old, BYTES: size}
        before = shown()
        out = t.ok("NB-276a", v("PC3", db), "BEFORE_STOP_OK PC3 ")
        size = re.search(r"OLD_DB_BYTES (\d+)", out)[1]
        mount = run("docker", "inspect", "--format", '{{range .Mounts}}{{if eq .Destination "/var/lib/postgresql/data"}}{{.Source}}{{end}}{{end}}', db)
        real = int(run("du", "-sxB1", mount).split()[0])
        assert abs(int(size) - real) < 64 << 20 and out.count("빈 공간 /") == 2, out[-800:]
        t.ok("NB-276a", v("PC4", size=size), "BEFORE_STOP_OK PC4 ")
        for pc in ("PC1", "PC2"):
            t.ok("NB-276a", v(pc), "BEFORE_STOP_OK " + pc)
        for label, values in (("PC3 without the old database", v("PC3")), ("PC4 without the size", v("PC4")), ("PC1 with a size", v("PC1", size=size)),
                              ("a number with a sign", v("PC4", size="+" + size)), ("PC5 in a Linux window", v("PC5"))):
            t.no(label, "NB-276a", values, "PC와 그 PC의 두 값", 2)
        full = run("docker", "inspect", "--format", "{{.Id}}", other)
        t.no("a container that is not a database", "NB-276a", v("PC3", full), "DB 폴더를 찾지 못했습니다", 2)
        t.no("a number of no container", "NB-276a", v("PC3", "0" * 64), "DB 폴더를 찾지 못했습니다", 2)
        # What a PC4 that is too small for a much larger database sees: the real free space, a larger number typed.
        t.no("a database that does not fit", "NB-276a", v("PC4", size="9" * 14), "빈 공간이 모자랍니다", 3)
        t.paste("PATH=/root/before-bin:$PATH; hash -r")
        real_ctl = run("sh", "-c", "command -v timedatectl")
        for label, sync, auto in (("a clock not in step", "no", "yes"), ("automatic time switched off", "yes", "no")):
            stand_in("timedatectl", f'case "$*" in *NTPSynchronized*) echo {sync};; *"-p NTP "*) echo {auto};; *) exec {real_ctl} "$@";; esac\n')
            t.no(label, "NB-276a", v("PC1"), "자동으로 맞춰지고 있지 않습니다", 3)
        stand_in("timedatectl", "exit 1\n")
        t.no("a clock that cannot be read", "NB-276a", v("PC1"), "시각 맞춤 상태를 읽지 못했습니다", 2)
        (BIN / "timedatectl").unlink()
        stand_in("du", "echo '123456789\t/x'; echo >>/root/before-bin/du.calls; exit 1\n")
        t.no("a size that was printed and then failed", "NB-276a", v("PC3", db), "다섯 번 재도 읽지 못했습니다", 2)
        calls = BIN / "du.calls"
        assert len(calls.read_text()) == 5
        stand_in("du", 'n=$(wc -l </root/before-bin/du.calls); echo >>/root/before-bin/du.calls; [ $n -ge 7 ] || { echo 123456789; exit 1; }; exec /usr/bin/du "$@"\n')
        out = t.ok("NB-276a", v("PC3", db), "BEFORE_STOP_OK PC3 ")
        assert len(calls.read_text()) == 8 and "OLD_DB_BYTES 123456789" not in out and abs(int(re.search(r"OLD_DB_BYTES (\d+)", out)[1]) - real) < 64 << 20
        (BIN / "du").unlink()
        calls.unlink()
        stand_in("docker", "exit 1\n")
        t.no("Docker not running", "NB-276a", v("PC2"), "Docker를 읽지 못했습니다", 2)
        (BIN / "docker").unlink()
        stand_in("df", 'echo Avail; echo $((5 * 1073741824 - 1))\n')
        t.no("one byte short", "NB-276a", v("PC1"), "빈 공간이 모자랍니다", 3)
        stand_in("df", 'echo Avail; echo $((5 * 1073741824))\n')
        t.ok("NB-276a", v("PC1"), "BEFORE_STOP_OK PC1")
        (BIN / "df").unlink()
        assert shown() == before, "something changed"
    note("before_stop PASS")


if __name__ == "__main__":
    with where():
        main()
