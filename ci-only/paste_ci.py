"""Test branch only. The field blocks themselves, pasted into a real terminal, against a disposable server.
The terminal part follows tests/fixtures/shell_blocks.py of ci/claude/paste-check-11."""
import datetime as dt, fcntl, hashlib, json, os, pty, re, select, shutil, stat, struct, subprocess, sys, termios, time
from pathlib import Path
ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tests"))
import pg_pitr_archive as lab
HERE, FAR = Path("/srv/pitr-field"), Path(os.environ["PITR_OFFSITE"]) / "far"
VENV = "/opt/saintvision/venv/bin/python"
bad = []


def blocks(name):
    text = (ROOT / "ci-only" / name).read_text(encoding="utf-8")
    return dict(re.findall(r"^### (NB-\w+).*?\n```bash\n(.*?)\n```", text, re.S | re.M))


B = {**blocks("00-terminal.md"), **blocks("13-pitr.md")}


def check(name, ok, detail=""):
    print(("ok   " if ok else "FAIL ") + name, "" if ok else str(detail)[-1200:], flush=True)
    if not ok:
        bad.append(name)


def fill(name, **values):
    def value(m):
        assert m[1] in values, (name, m[1])
        return f"{m[1]}='{values[m[1]]}'"
    return re.sub(r"\b(\w+)='<[^']*'", value, B[name])


class Shell:
    def __init__(self, *setup):
        self.pid, self.fd = pty.fork()
        if not self.pid:
            os.environ.update(TERM="xterm", LC_ALL="C.UTF-8", PS1="$ ", HISTFILE="/dev/null")
            for key in list(os.environ):
                if key.startswith(("GITHUB", "RUNNER", "ACTIONS", "INV_", "PG", "PITR")):
                    del os.environ[key]
            os.execv("/bin/bash", ["bash", "--noprofile", "--norc", "-i"])
        fcntl.ioctl(self.fd, termios.TIOCSWINSZ, struct.pack("HHHH", 40, 200, 0, 0))
        self.n = 0
        self.paste("bind 'set enable-bracketed-paste on'")
        for text in setup:
            self.paste(text)

    def paste(self, text, answer=None, number=True, limit=240, when=None):
        """``when=(file, bytes)`` types the bytes once the file exists. Returns the shown exit code and the output after the paste."""
        self.n += 1
        mark, data = f"END{self.n}", ("\x1b[200~" + text.rstrip("\n") + "\x1b[201~\r").encode()
        got, until, asked, sent = b"", time.time() + limit, answer is None, False
        while time.time() < until:
            r, w, _ = select.select([self.fd], [self.fd] if data else [], [], .2)
            if w:
                data = data[os.write(self.fd, data[:512]):]
            if r:
                try:
                    got += os.read(self.fd, 65536)
                except OSError:
                    return None, "SHELL CLOSED"
            if when and when[0].exists():
                os.write(self.fd, when[1]); when = None
            if not data and not r and not when:
                if not asked:
                    q = re.search("번호 (\\d{4}): $".encode(), got)
                    if q:
                        data, asked = (answer + (" " + q[1].decode() if number else "") + "\r").encode(), True
                    elif re.search("\n종료 코드 \\d+".encode(), got):
                        asked = True
                elif not sent:
                    data, sent = f"printf '\\n{mark}=%s=\\n' \"$?\"\r".encode(), True
            m = re.search(rf"\n{mark}=(\d+)=".encode(), got)
            if m:
                out = re.sub(r"\x1b\[[0-9;?]*[a-zA-Z]", "", got[:m.start()].decode("utf-8", "replace")).replace("\r", "")
                shown = re.findall(r"^종료 코드 (\d+)", out, re.M)
                return int(shown[-1]) if shown else int(m[1]), out.split("\n)\n")[-1]
        return None, "TIMEOUT " + got[-800:].decode("utf-8", "replace")


def sudo(*args):
    return subprocess.run(["sudo", *map(str, args)], check=True, capture_output=True, text=True).stdout


sudo("install", "-d", "-o", os.getuid(), "-g", os.getgid(), HERE)
for name in ("private", "seen"):
    (HERE / name).mkdir(mode=0o700)
sudo("install", "-d", "-o", os.getuid(), "/opt/saintvision", "/opt/saintvision/venv/bin")
Path(VENV).symlink_to(sys.executable)
for target in (HERE / "repo", Path("/opt/saintvision/current")):
    lab.run("git", "clone", "-q", "--no-local", ROOT, target)
sha = lab.run("git", "rev-parse", "HEAD", cwd=HERE / "repo").stdout.strip()
place = lab.Place(HERE / "lab")
records = HERE / "pitr_records.py"
shutil.copy(ROOT / "ci-only/pitr_records.py", records)
pin = hashlib.sha256(records.read_bytes()).hexdigest()
config = HERE / "private/pitr.json"


def configure(**changes):
    config.write_text(json.dumps({"container": lab.CONTAINER, "archive": str(place.base / "wal"), "backups": str(place.bases), "offsite": str(HERE / "seen"),
                                  "recipient": place.recipient, "minFreeGiB": 1.5, "keepDays": 7, **changes}))


configure()
state = lambda: lab.tool.state(place.site.server())
T1 = fill("NB-T1", REPO=HERE / "repo", APPROVED_SHA=sha, PRIVATE=HERE / "private") if "PYTHON_BIN='<" not in B["NB-T1"] else ""
far_pc, pc3 = Shell(B["NB-T0"]), Shell(B["NB-T0"], T1)

for name in ("NB-90a", "NB-90b", "NB-91", "NB-92", "NB-95", "NB-96", "NB-97", "NB-98a", "NB-98b"):
    rc, out = Shell(B["NB-T0"], T1).paste(B[name])
    check(name + " with nothing filled in stops", rc not in (0, None) and "중단" in out, (rc, out))

rc, out = far_pc.paste(fill("NB-90a", FAR_WAL=FAR))
check("90a makes a private folder", rc == 0 and "FAR_WAL_OK" in out and stat.S_IMODE(FAR.stat().st_mode) == 0o700, (rc, out))
rc, out = far_pc.paste(fill("NB-90a", FAR_WAL=FAR))
check("90a leaves an existing folder alone", rc == 2, (rc, out))
b90 = fill("NB-90b", CONFIG=config, FAR_HOST=os.environ["USER"] + "@127.0.0.1", FAR_WAL=FAR, SEEN=HERE / "seen")
configure(archive="/home/runner")
rc, out = pc3.paste(b90)
check("90b refuses a folder the timer cannot read", rc == 2 and "/home" in out and not Path("/etc/saintvision/pitr.json").exists(), (rc, out))
configure()
rc, out = pc3.paste(b90)
check("90b connects the recovery PC", rc == 0 and "OFFSITE_READY" in out and (FAR / lab.tool.OFFSITE_MARK).is_file(), (rc, out))

rc, out = pc3.paste(fill("NB-91", EVERY=7))
check("91 reads only and says what is not measured", rc == 0 and "CHECK_OK" in out and "CAPACITY_NOT_CONFIRMED" in out and '"keepDays": 35' in out and state() == "off", (rc, out))
on = fill("NB-92", CONTAINER=lab.CONTAINER, RESTART="no")
rc, out = pc3.paste(on, answer=lab.CONTAINER, number=False)
check("92 without the number changes nothing", rc == 2 and state() == "off", (rc, out))
rc, out = pc3.paste(fill("NB-92", CONTAINER="another", RESTART="no"))
check("92 for another container stops", rc == 2 and state() == "off", (rc, out))
rc, out = pc3.paste(on, answer=lab.CONTAINER)
check("92 stores the settings", rc == 0 and "ENABLE_DONE" in out and state() == "on-after-restart", (rc, out))
rc, out = pc3.paste(fill("NB-96", CONTAINER=lab.CONTAINER, RESTART="no"), answer=lab.CONTAINER)
check("96 takes them back without a restart", rc == 0 and state() == "off", (rc, out))
pc3.paste(on, answer=lab.CONTAINER)
place.compose("up", "-d", "--pull=never", "--no-deps", "--force-recreate", "postgres")
lab.answering()
check("the release step turns it on", state() == "on")

rc, out = pc3.paste(B["NB-93"], limit=400)
check("93 passes with only the missing base backup", rc == 0 and "ARCHIVING_OK" in out and "NO_BASE_BACKUP" in out.split("ARCHIVING_OK")[-1], (rc, out))
# Only the timer cannot reach the off-site folder; by hand everything works.
drop = Path("/etc/systemd/system/sv-pitr-collect.service.d/broken.conf")
(HERE / "broken").write_text(f"[Service]\nInaccessiblePaths={HERE / 'seen'}\n")
sudo("install", "-m", "0644", HERE / "broken", drop)
rc, out = pc3.paste(B["NB-93"], limit=400)
check("93 stops when only the timer fails", rc not in (0, None) and "ARCHIVING_OK" not in out.split("print(")[-1].split("\n", 1)[-1], (rc, out))
sudo("rm", drop); sudo("systemctl", "daemon-reload")

place.base_backup("base-1")
hand = [VENV, "-B", HERE / "repo/tools/pitr_archive.py", "--config", "/etc/saintvision/pitr.json"]
lab.run(*hand, "verify", "--switch")
rc, out = pc3.paste(B["NB-94"])
check("94 shows no alarm", rc == 0 and "NO_ALARM" in out, (rc, out))
rc, out = pc3.paste(fill("NB-95", CONTAINER=lab.CONTAINER), answer=lab.CONTAINER)
check("95 removes nothing while no backup is old enough", rc == 0 and "PRUNE_DONE" in out and '"deleteWal": 0' in out, (rc, out))

work = HERE / "work"
work.mkdir()
values = dict(TOOLS=HERE / "repo", PYTHON_BIN=VENV, KEY=place.base / "restore-pc/key", FAR_WAL=FAR)
rc, out = far_pc.paste(fill("NB-97", **values, BASE=place.open_backup("base-1"), WORK=work / "one", IMAGE=place.image, TARGET="latest", NAME="pitrcheck-pasted"))
check("97 recovers a separate server", rc == 0 and "RECOVERED_OK" in out and '"missingBetween": 0' in out and lab.query("SELECT count(*) FROM public.tenants", dsn=lab.DSN.replace(":5432", ":55433"))[0][0] >= 1, (rc, out))
lab.docker("rm", "-f", "pitrcheck-pasted")

rc, out = pc3.paste(fill("NB-98a", TOOL=records, PIN="0" * 64))
check("98a stops at another tool", rc not in (0, None) and "CAPTURE_OK" not in out.split("print(")[-1].split("\n", 1)[-1], (rc, out))
rc, out = pc3.paste(fill("NB-98a", TOOL=records, PIN=pin))
check("98a writes the archive records", rc == 0 and len(list((HERE / "private").glob("ac11-pitr.*/capture.json"))) == 1, (rc, out))
values.update(TOOL=records, PIN=pin)
rc, out = far_pc.paste(fill("NB-98b", **values, WORK=work / "two", OUT=work / "copies.json"))
check("98b hashes the copies and removes the plaintext", rc == 0 and "COPIES_OK" in out and (work / "copies.json").is_file() and not (work / "two").exists(), (rc, out))
slow = work / "python"
slow.write_text(f'#!/bin/bash\n{VENV} "$@" || exit\n[[ " $* " != *" unpack "* ]] || {{ touch {work}/reached; sleep 30; }}\n')
slow.chmod(0o755)
rc, out = far_pc.paste(fill("NB-98b", **{**values, "PYTHON_BIN": slow}, WORK=work / "three", OUT=work / "copies-3.json"), when=(work / "reached", b"\x03\x03\x03"))
check("98b stopped by Ctrl-C leaves no plaintext", rc == 130 and not (work / "three").exists(), (rc, out))
slow.write_text(f'#!/bin/bash\n{VENV} "$@" || exit\n[[ " $* " != *" copies "* ]] || sudo chattr +i {work}/four/wal\n')
rc, out = far_pc.paste(fill("NB-98b", **{**values, "PYTHON_BIN": slow}, WORK=work / "four", OUT=work / "copies-4.json"))
check("98b says which plaintext it could not remove", rc == 3 and str(work / "four") in out and "평문이 남았습니다" in out, (rc, out))
sudo("chattr", "-i", work / "four/wal")

rc, out = pc3.paste(fill("NB-96", CONTAINER=lab.CONTAINER, RESTART="yes"), answer=lab.CONTAINER)
lab.answering()
active = subprocess.run(["systemctl", "is-active", "sv-pitr-collect.timer", "sv-pitr-offsite.service"], capture_output=True, text=True).stdout.split()
check("96 turns everything off", rc == 0 and state() == "off" and "active" not in active, (rc, out, active))
again = fill("NB-92", CONTAINER=lab.CONTAINER, RESTART="yes")
rc, out = pc3.paste(again)
check("92 stops while the recovery PC is not connected", rc == 1 and state() == "off" and "ENABLE_DONE RESTART=yes" not in out, (rc, out))
rc, out = pc3.paste(b90)
check("90b connects it again", rc == 0 and "OFFSITE_READY" in out, (rc, out))
began = lab.query("SELECT pg_postmaster_start_time()")
rc, out = pc3.paste(again, answer=lab.CONTAINER)
lab.answering()
check("92 with a restart turns it on now", rc == 0 and "ENABLE_DONE RESTART=yes" in out and state() == "on" and lab.query("SELECT pg_postmaster_start_time()") > began, (rc, out))
rc, out = pc3.paste(fill("NB-96", CONTAINER=lab.CONTAINER, RESTART="no"), answer=lab.CONTAINER)
check("96 without a restart waits for the next one", rc == 0 and state() == "off-after-restart", (rc, out))
lab.note(step="pasted-blocks", failed=len(bad))
print("FAILED" if bad else "ALL OK", bad)
raise SystemExit(bool(bad))
