"""서명 장비에서 사용자가 직접 시작한다. DB 백업 사본을 제어 서버에서 복원 장비로 옮기고, 복원 결과를 제어 서버로 돌려놓는다.

  python copy_backup.py <접속 목록.json> <제어 서버의 백업 폴더>

복원 장비의 창이 네 파일을 기다릴 때 시작한다. 암호로 잠근 사용자 열쇠만 쓰므로 에이전트의 접속으로는 할 수 없다.
사본은 이 PC의 디스크에 남지 않는다. 새 파일만 만들고, 어느 쪽의 것도 지우지 않는다.
"""
from base64 import b64encode
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import sys

CHUNK, LIMIT = 1 << 20, 1 << 20
HOME = Path.home() / "SvSsh"
SSH = os.path.join(os.environ["SystemRoot"], "System32", "OpenSSH", "ssh.exe") if os.name == "nt" else "/usr/bin/ssh"
COMMON = '''
import hashlib, json, os, select, stat, sys, time
from pathlib import Path
os.umask(0o077)
I, O, NAMES = sys.stdin.buffer.raw, sys.stdout.buffer, ("manifest.json", "snapshot.dump")
def need(ok, why):
    if not ok:
        print("refused: " + why, file=sys.stderr); sys.exit(64)
def line():
    raw = b""
    while not raw.endswith(b"\\n"):
        one = I.read(1)
        need(one and len(raw) < 4096, "connection ended"); raw += one
    return json.loads(raw)
def say(doc):
    O.write(json.dumps(doc).encode() + b"\\n"); O.flush()
def keep(path, size, want):
    done = hashlib.sha256()
    fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, "wb") as out:
        while size:
            part = I.read(min(size, 1 << 20)); need(part, "connection ended")
            out.write(part); done.update(part); size -= len(part)
        out.flush(); os.fsync(out.fileno())
    need(done.hexdigest() == want, "copy differs")
def plain(path):
    info = path.lstat()
    need(stat.S_ISREG(info.st_mode) and info.st_uid == os.getuid() and not info.st_mode & 0o077, "not a private regular file: " + path.name)
    return info.st_size
def sha(path):
    done = hashlib.sha256()
    with open(path, "rb") as f:
        for part in iter(lambda: f.read(1 << 20), b""): done.update(part)
    return done.hexdigest()
'''
SEND = COMMON + '''
top = Path(ARG)
need(top.is_absolute() and top.is_dir() and not top.is_symlink() and {p.name for p in top.iterdir()} == set(NAMES), "not a backup folder")
result = top.with_name(top.name + ".pc4-restore.json")
need(not os.path.lexists(result), "this backup already has a result")
say({n: [plain(top / n), sha(top / n)] for n in NAMES})
for n in NAMES:
    with open(top / n, "rb") as f:
        for part in iter(lambda: f.read(1 << 20), b""): O.write(part)
O.flush()
size, want = line()
need(0 < size <= 1 << 20, "result size")
keep(result, size, want)
say([str(result), sha(result)])
'''
TAKE = COMMON + '''
share = Path.home() / "saintvision-share"
every = [p for p in share.glob("pc4-check.????????") if p.is_dir() and not p.is_symlink() and p.stat().st_uid == os.getuid()]
ready = [p for p in every if (p / "copy").is_dir() and not any((p / "copy").iterdir()) and not (p / "start.utc").exists()]
need(len(ready) == 1, "one waiting WORK folder required, found " + str(len(ready)))
work, tools = ready[0], ("verify.tar", "pc4_restore.py")
if not all((work / n).exists() for n in tools):
    old = sorted((p for p in every if all((p / n).is_file() for n in tools)), key=lambda p: p.stat().st_mtime)
    need(old, "verify.tar and pc4_restore.py are not here")
    for n in tools:
        if not (work / n).exists():
            with open(old[-1] / n, "rb") as f, open(work / n, "xb") as out:
                for part in iter(lambda: f.read(1 << 20), b""): out.write(part)
say(str(work))
doc = line()
need(set(doc) == set(NAMES), "unexpected files")
room = os.statvfs(work); need(room.f_bavail * room.f_frsize > 2 * sum(v[0] for v in doc.values()), "not enough space")
for n in NAMES: keep(work / "copy" / n, *doc[n])
say("COPIED")
found, end = work / "pc4-restore.json", time.monotonic() + 3 * 3600
while not found.exists():
    need(time.monotonic() < end, "no result")
    if select.select([I], [], [], 2)[0]: need(I.read(1), "connection ended")
size = plain(found); need(0 < size <= 1 << 20, "result size")
raw = found.read_bytes(); say([len(raw), hashlib.sha256(raw).hexdigest()]); O.write(raw); O.flush()
'''


def need(ok, why):
    if not ok:
        raise ValueError(why)


def connect(site, script, arg=""):
    body = b64encode(f"ARG = {arg!r}\n{script}".encode()).decode("ascii")
    return subprocess.Popen([SSH, "-F", "none", "-T", "-i", str(HOME / "owner"), *(w for o in (
        "IdentitiesOnly=yes", "IdentityAgent=none", "PreferredAuthentications=publickey", "StrictHostKeyChecking=yes", "HostKeyAlgorithms=ssh-ed25519",
        f"UserKnownHostsFile={HOME / 'known_hosts'}", "GlobalKnownHostsFile=none", "ForwardAgent=no", "ClearAllForwardings=yes", "ConnectTimeout=15",
        "ServerAliveInterval=20") for w in ("-o", o)), f"{site['user']}@{site['host']}",
        f"python3 -I -c \"import base64;exec(base64.b64decode('{body}'))\""], stdin=subprocess.PIPE, stdout=subprocess.PIPE)


def answer(link, name):
    raw = link.stdout.readline(65536)
    need(raw.endswith(b"\n"), name + ": 멈췄습니다. 위의 줄을 알려 주세요")
    return json.loads(raw)


def tell(link, doc):
    link.stdin.write(json.dumps(doc).encode() + b"\n")
    link.stdin.flush()


def carry(source, target, size):
    while size:
        part = source.stdout.read(min(size, CHUNK))
        need(part, "옮기는 도중에 끊겼습니다")
        target.stdin.write(part)
        size -= len(part)
    target.stdin.flush()


def main(listing, folder):
    need(sys.stdin.isatty(), "사용자가 직접 연 창에서만 합니다")
    need(re.fullmatch(r"/[A-Za-z0-9._/-]+", folder) and ".." not in folder, "백업 폴더는 영문 절대 경로입니다")
    sites = {h["slot"]: h for h in json.loads(Path(listing).read_text("utf-8-sig"))}
    for slot in ("node3", "node4"):
        h = sites[slot]
        need(h["owner"] is True and re.fullmatch(r"(\d{1,3}\.){3}\d{1,3}", h["host"]) and re.fullmatch("[a-z_][a-z0-9_-]*", h["user"]), slot + ": 사용자 열쇠로 들어갈 수 없습니다")
    links = []
    try:
        print("사용자 열쇠의 암호를 두 번 묻습니다. 먼저 복원 장비, 다음은 제어 서버입니다.", flush=True)
        target = connect(sites["node4"], TAKE)
        links.append(target)
        work = answer(target, "복원 장비")
        source = connect(sites["node3"], SEND, folder.rstrip("/"))
        links.append(source)
        files = answer(source, "제어 서버")
        need(set(files) == {"manifest.json", "snapshot.dump"}, "백업 폴더가 아닙니다")
        tell(target, files)
        for name in ("manifest.json", "snapshot.dump"):
            carry(source, target, files[name][0])
        need(answer(target, "복원 장비") == "COPIED", "사본을 확인하지 못했습니다")
        print("COPIED", work)
        print("백업의 transferSha256", files["manifest.json"][1])
        print("복원 장비의 창에서 이어 가세요. 이 창은 결과를 기다립니다. 그만두려면 Ctrl+C", flush=True)
        size, want = answer(target, "복원 장비")
        need(0 < size <= LIMIT, "결과가 이상합니다")
        raw = target.stdout.read(size)
        need(hashlib.sha256(raw).hexdigest() == want and json.loads(raw)["manifestSha256"] == files["manifest.json"][1], "이 백업의 결과가 아닙니다")
        tell(source, [size, want])
        source.stdin.write(raw)
        source.stdin.flush()
        path, kept = answer(source, "제어 서버")
        need(kept == want, "제어 서버에 놓인 결과가 다릅니다")
        print("RESULT RETURNED", path)
        print("제어 서버에서 다시 계산한 해시", kept)
    finally:
        for link in links:
            try:
                link.stdin.close()
            except OSError:
                pass
            try:
                link.wait(10)
            except subprocess.TimeoutExpired:
                link.kill()


if __name__ == "__main__":
    for stream in (sys.stdout, sys.stderr):
        stream.reconfigure(encoding="utf-8")
    if len(sys.argv) != 3:
        sys.exit(__doc__)
    try:
        main(*sys.argv[1:])
    except (Exception, KeyboardInterrupt) as error:
        sys.exit("중단: " + (str(error) if type(error) is ValueError else type(error).__name__))
