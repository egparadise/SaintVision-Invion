"""The administrator's read block on a disposable GitHub machine: what it says, what it changes (nothing), and that unread is never shown as absent."""
import os, subprocess, sys
from pathlib import Path
if os.environ.get("GITHUB_ACTIONS") != "true" or os.geteuid(): sys.exit("disposable hosted machine only")
TEXT = (Path(__file__).resolve().parent / "NB-365.bash").read_text("utf-8")
WATCH = ("/etc", "/root", "/home/runner/.ssh", "/var/spool/cron", "/usr/local")
def state(): return subprocess.run(["find", *WATCH, "-printf", "%p %m %U:%G %s %T@\n"], capture_output=True, text=True).stdout
def run(pc="PC3", user=None, path=None):
    text = TEXT.replace("<PC1, PC2, PC3, PC4 중 이 PC>", pc)
    if path: text = text.replace("PATH=/usr/sbin", f"PATH={path}:/usr/sbin")
    before = state(); done = subprocess.run((["sudo", "-u", user] if user else []) + ["bash", "-c", text], capture_output=True, text=True, timeout=60)
    assert state() == before, "changed files"
    return done.stdout + done.stderr
def see(name, out, *want, without=()):
    assert all(w in out for w in want) and not any(w in out for w in without), (name, out)
    print("PASS", name, flush=True)
keys = Path("/home/runner/.ssh"); keys.mkdir(mode=0o700, exist_ok=True); f = keys / "authorized_keys"
f.write_text('# note\nssh-ed25519 AAAA one\nfrom="192.0.2.1" ssh-ed25519 AAAA two\nrestrict,from="192.0.2.1" ssh-ed25519 AAAA from="x"\n\n')
Path("/run/sshd").mkdir(exist_ok=True)
out = run(); print(out); see("whole", out, "SITE_READ_OK PC3", "종료 코드 0", "runner 3 2", "pubkeyauthentication", "== 6", without=("못 읽음", "AAAA", "192.0.2.1"))
see("placeholder", run("<PC>"), "PC를 고치세요", "종료 코드 2"); see("not root", run(user="runner"), "root 창", "종료 코드 2", without=("== 1",))
fake = Path("/tmp/fake"); fake.mkdir()
def broken(name, *want, without=()):
    p = fake / name; p.write_text("#!/bin/sh\necho private-detail >&2\nexit 2\n"); p.chmod(0o755)
    see(name + " fails", run(path=str(fake)), *want, "SITE_READ_PARTIAL PC3", "종료 코드 3", without=(*without, "private-detail", "SITE_READ_OK")); p.unlink()
broken("sshd", "못 읽음: SSH 설정"); broken("ufw", "못 읽음: 방화벽"); broken("lsblk", "못 읽음: 디스크"); broken("docker", "못 읽음: Docker", without=("Compose 없음",))
broken("python3", "못 읽음: python3"); broken("df", "못 읽음: 빈 공간")
p = Path("/etc/cron.d/trial"); p.write_text("0 4 * * * root /sbin/reboot\n"); see("planned restart", run(), "있음: /etc/cron.d/trial"); p.unlink()
print("NB365_PASS")
