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
    out = done.stdout + done.stderr
    assert f"종료 코드 {done.returncode}\n" in out, ("exit code shown is not the real one", done.returncode, out)
    return out
def see(name, out, *want, without=()):
    assert all(w in out for w in want) and not any(w in out for w in without), (name, out)
    print("PASS", name, flush=True)
keys = Path("/home/runner/.ssh"); keys.mkdir(mode=0o700, exist_ok=True); f = keys / "authorized_keys"
f.write_text('# note\nssh-ed25519 AAAA one\nfrom="192.0.2.1" ssh-ed25519 AAAA two\nrestrict,from="192.0.2.1" ssh-ed25519 AAAA from="x"\n\n')
Path("/run/sshd").mkdir(exist_ok=True)
check = lambda: subprocess.run(["visudo", "-c"], capture_output=True, text=True)
first = check(); print("sudo check of this machine", first.returncode, first.stdout + first.stderr)
if first.returncode:  # the hosted image itself does not pass: the block has to say so, then the machine is put right
    see("the machine's own fault", run(), "못 읽음: sudo 설정", "SITE_READ_PARTIAL PC3", "종료 코드 3", without=("  정상",))
    for p in [Path("/etc/sudoers"), *Path("/etc/sudoers.d").iterdir()]: os.chown(p, 0, 0); p.chmod(0o440)
    assert check().returncode == 0, check()
out = run(); print(out); see("whole", out, "SITE_READ_OK PC3", "종료 코드 0", "runner 3 2", "pubkeyauthentication", "== 6", without=("못 읽음", "AAAA", "192.0.2.1"))
see("placeholder", run("<PC>"), "PC를 고치세요", "종료 코드 2"); see("not root", run(user="runner"), "root 창", "종료 코드 2", without=("== 1",))
fake = Path("/tmp/fake"); fake.mkdir()
def broken(name, *want, without=(), body="echo private-detail >&2\nexit 2\n"):
    p = fake / name; p.write_text("#!/bin/sh\n" + body); p.chmod(0o755)
    see(name + " fails", run(path=str(fake)), *want, "SITE_READ_PARTIAL PC3", "종료 코드 3", without=(*without, "private-detail", "SITE_READ_OK")); p.unlink()
broken("sshd", "못 읽음: SSH 설정"); broken("ufw", "못 읽음: 방화벽"); broken("lsblk", "못 읽음: 디스크"); broken("docker", "못 읽음: Docker", without=("Compose 없음",))
broken("python3", "못 읽음: python3"); broken("df", "못 읽음: 빈 공간")
real = "/usr/bin/docker"
broken("docker", "못 읽음: Compose의 판", without=("Compose 없음",), body=f'[ "$1" != compose ] || {{ echo private-detail >&2; exit 1; }}\nexec {real} "$@"\n')
broken("visudo", "못 읽음: sudo 설정", without=("  정상",))
broken("getent", "못 읽음: 계정 목록", without=("runner 3 2", "그 파일이 있는 계정이 없음"), body="echo root:x:0:0::/root:/bin/sh\necho private-detail >&2\nexit 2\n")
broken("getent", "못 읽음: 계정 목록", without=("그 파일이 있는 계정이 없음",), body="exit 0\n")
p = fake / "docker"; p.write_text('#!/bin/sh\ncase "$1" in info) echo "buildx ";; *) exit 1;; esac\n'); p.chmod(0o755)
see("no Compose", run(path=str(fake)), "Compose 없음", "SITE_READ_OK", "종료 코드 0"); p.unlink()
calls = fake / "calls"  # a stopped service: the socket would start it, so nobody may ask
subprocess.run(["systemctl", "stop", "docker.service"], check=True, capture_output=True)
broken("docker", "Docker 서비스가 켜져 있지 않아 묻지 않음", body=f'echo x >>{calls}\nexec {real} "$@"\n')
assert not calls.exists() and subprocess.run(["systemctl", "is-active", "--quiet", "docker.service"]).returncode, "Docker was asked or started"
print("PASS stopped Docker was asked 0 times and stayed stopped")
subprocess.run(["systemctl", "start", "docker.service"], check=True)
aside = keys / "aside"; f.rename(aside)  # root follows no link of another account and waits for no pipe
for name, make in (("dangling link", lambda: f.symlink_to("/nowhere")), ("link", lambda: f.symlink_to(aside)), ("pipe", lambda: os.mkfifo(f))):
    make(); see("keys are a " + name, run(), "못 읽음: runner의 열쇠", "SITE_READ_PARTIAL PC3", "종료 코드 3", without=("runner 3 2",)); f.unlink()
aside.rename(f); moved = keys.with_name("ssh-aside"); keys.rename(moved); empty = keys.with_name("ssh-empty"); empty.mkdir()
for name, make in (("link", lambda: keys.symlink_to(moved)), ("dangling link", lambda: keys.symlink_to("/nowhere")), ("link to an empty folder", lambda: keys.symlink_to(empty)), ("file", lambda: keys.write_text("x")), ("pipe", lambda: os.mkfifo(keys))):
    make(); see("the folder is a " + name, run(), "못 읽음: runner의 열쇠 폴더", "SITE_READ_PARTIAL PC3", "종료 코드 3", without=("runner 3 2", "SITE_READ_OK")); keys.unlink()
empty.rename(keys); see("a folder without the file", run(), "SITE_READ_OK PC3", "종료 코드 0", without=("runner",)); keys.rmdir(); moved.rename(keys); see("put back", run(), "runner 3 2", "SITE_READ_OK PC3")
conf = Path("/etc/ssh/sshd_config.d/00-trial.conf"); conf.write_text("ForceCommand /bin/echo hidden-word\nAuthorizedKeysCommand /bin/echo hidden-word\nAuthorizedKeysCommandUser nobody\n")
see("commands are not shown", run(), "forcecommand 있음", "authorizedkeyscommand 있음", without=("hidden-word",)); conf.unlink()
p = Path("/etc/cron.d/trial"); p.write_text("0 4 * * * root /sbin/reboot\n"); see("planned restart", run(), "있음: /etc/cron.d/trial"); p.unlink()
print("NB365_PASS")
