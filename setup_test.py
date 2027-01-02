"""One-command setup, undo and key-time on a disposable Linux with real accounts, passwords, sudo and sshd."""
import os
from pathlib import Path
import re
import secrets
import subprocess
import sys
import tempfile
import time

from drive import Checks, drive

SLOT, WITH_OWNER = sys.argv[1], sys.argv[1] not in ("node2",)
HERE, H = "127.0.0.1", Path("/home/owner")
D, AK = H / "access", H / ".ssh/authorized_keys"
check = Checks()
word = {"now": secrets.token_hex(12)}
K = Path(tempfile.mkdtemp())


def sh(text, **k):
    return subprocess.run(["bash", "-c", text], capture_output=True, text=True, **k)


def root(text):
    return sh("sudo bash -c " + "'" + text.replace("'", "'\\''") + "'")


def ssh(key, user, command, back=False):
    args = ["ssh", "-F", "none", "-i", str(K / key), "-o", "IdentitiesOnly=yes", "-o", "BatchMode=yes", "-o", "StrictHostKeyChecking=no",
            "-o", "UserKnownHostsFile=/dev/null", "-o", "LogLevel=ERROR", f"{user}@{HERE}", command]
    if back:
        return subprocess.Popen(args, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    done = subprocess.run(args, stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=30)
    return done.stdout + done.stderr


SUDO = (r"\[sudo[^\n]*assword[^\n]*: ?$", lambda: word["now"], True)


def owner(command, answers=(), timeout=150, **env):
    """As the owner at the console. sudo asks for the real password."""
    return drive(["sudo", "-u", "owner", "-H", "env", "-u", "SSH_CONNECTION", *(f"{k}={v}" for k, v in env.items()),
                  "bash", "-c", "cd; " + command], [*answers, SUDO], timeout)


def setup(answers=(), **env):
    return owner(f"bash {D}/sv-access.sh setup {SLOT} {HERE}", answers, **env)


def digest():
    return root(f"sha256sum {AK}").stdout[:64]


# The hosted image ships one sudo file with a loose mode. A real PC with that is refused, which is what we want.
sh("sudo sh -c \"chmod 0440 /etc/sudoers.d/*\"; sudo systemctl enable --now ssh; sudo mkdir -p /run/sshd; sudo adduser --quiet --disabled-password --gecos '' owner; sudo usermod -aG sudo owner")
subprocess.run(["sudo", "chpasswd"], input=f"owner:{word['now']}", text=True, check=True)
names = ["agent-old", "agent-read", "relay", "other", *(["owner"] if WITH_OWNER else []), *(["issue"] if SLOT in ("node2", "node3") else []), *(["screen"] if SLOT == "node3" else [])]
for name in names:
    subprocess.run(["ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-C", name, "-f", str(K / name)], check=True)
sh(f"openssl genpkey -algorithm ed25519 -out {K}/bs.key; openssl pkey -in {K}/bs.key -pubout -out {K}/bootstrap.pub; "
   f"openssl pkey -in {K}/bs.key -pubout -outform DER | sha256sum | cut -c1-64 > {K}/bootstrap.spki-sha256")
pin = (K / "bootstrap.spki-sha256").read_text().strip()
pubs = " ".join(f"{K}/{n}.pub" for n in names if n != "other")
root(f"cp -r access {D}; cp {pubs} {K}/bootstrap.pub {K}/bootstrap.spki-sha256 {D}/; install -d -m 700 {H}/.ssh; cat {K}/other.pub {K}/agent-old.pub > {AK}; "
     f"chmod 600 {AK}; chown -R owner:owner {H}")
root("install -d /opt/saintvision; for e in layout-endpoint issuance-transfer-node2 issuance-transfer-node3; do printf '#!/bin/bash\\necho ENTRY\\n' > /opt/saintvision/$e; chmod 755 /opt/saintvision/$e; done")
before = digest()

code, out = setup([(r"마지막 8글자를 적으세요: ", "00000000")])
check("바꿀 것과 되돌리기를 먼저 보여 줌", all(t in out for t in ("바꿀 것:", "sv-read", "undo", "접속 지문", pin)), out)
check("해시가 다르면 바꾸지 않음", code and "바꾸지 않았습니다" in out and digest() == before and sh("id sv-relay").returncode, out)
code, out = setup([(r"마지막 8글자를 적으세요: ", pin[-8:])], SV_WAIT="0")
check("새 열쇠로 들어온 기록이 없으면 옛 열쇠를 빼지 않음", code and "옛 열쇠는 그대로입니다" in out and "기다리는 중" in out, out)
check("그때 옛 열쇠가 됨", "IN" in ssh("agent-old", "owner", "echo IN"))


def logins():
    for key, user in (("agent-read", "sv-read"), ("relay", "sv-relay"), *((("owner", "owner"),) if WITH_OWNER else ())):
        ssh(key, user, "host")


code, out = setup([(r"기다리는 중: 새 열쇠", logins), (r"CUT 을 적으세요[^:]*: ", "")])
check("같은 명령으로 잇고, 나중을 고르면 옛 열쇠를 둠", code == 0 and "NEW LOGIN OK" in out and "WAITING" in out and "마지막 8글자" not in out and "IN" in ssh("agent-old", "owner", "echo IN"), out)
held = ssh("agent-old", "owner", "sleep 200", back=True)
time.sleep(2)
new = secrets.token_hex(12)
passwords = [(r"(?i)current password: ?$", lambda: word["now"]), (r"(?i)new password: ?$", lambda: new), (r"(?i)retype new password: ?$", lambda: word.update(now=new) or new)]
code, out = setup([(r"CUT 을 적으세요[^:]*: ", "CUT"), (r"CLOSE 를 적으세요: ", "CLOSE"), *passwords], SV_WAIT="0")
check("끊고 비밀번호를 바꾼 뒤, 새 로그인을 보기 전에는 끝내지 않음", code and "OLD KEY REMOVED" in out and "새로 로그인한 기록이 없습니다. 이 창을 닫지 말고" in out and "SETUP OK" not in out, out)
check("옛 열쇠 거절", "Permission denied" in ssh("agent-old", "owner", "echo IN"))
check("열려 있던 옛 접속도 닫힘", held.poll() is not None)
held.kill()


def login():
    if WITH_OWNER:
        ssh("owner", "owner", "echo IN")
    else:
        # As on a real console: login itself leads the session, with no sudo between it and the terminal.
        text = r"""import sys; from drive import drive
code, seen = drive(["login", "owner"], [(r"(?i)password[^\n]*: ?$", sys.stdin.readline().strip()), (r"\$ ", "exit")], 30)
print("console login", code, repr(seen[-300:]))"""
        done = subprocess.run(["sudo", "python3", "-c", text], input=word["now"] + "\n", capture_output=True, text=True)
        if "console login 0" not in done.stdout:
            print(done.stdout, done.stderr, root("journalctl -q --no-pager --since -40s _UID=0 | grep -i 'login\\[' | tail -8").stdout, flush=True)


code, out = setup([(r"기다리는 중: 새로 로그인한", login)])
check("새로 로그인한 것을 본 뒤에만 SETUP OK", code == 0 and f"SETUP OK {SLOT}" in out and "새 비밀번호를 정합니다" not in out, out)
check("다른 열쇠는 그대로", "IN" in ssh("other", "owner", "echo IN"))
check("조회와 중계가 됨", "NTPSynchronized" in ssh("agent-read", "sv-read", "host") and "ENTRY" in ssh("relay", "sv-relay", "sudo -n /opt/saintvision/layout-endpoint"))
code, out = owner(f"bash {D}/sv-access.sh undo", [(r"NO KEYS YET 을 적으세요: ", "NO")])
check("되돌리기도 확인받음", code and "되살리지 않았습니다" in out and "Permission denied" in ssh("agent-old", "owner", "echo IN"), out)
code, out = owner(f"bash {D}/sv-access.sh undo", [(r"NO KEYS YET 을 적으세요: ", "NO KEYS YET")])
check("한 명령으로 되돌림", code == 0 and "UNDO OK" in out, out)
check("열쇠 목록이 처음과 같음", digest() == before)
check("계정과 명령이 없음", all(sh(f"id {u}").returncode for u in ("sv-read", "sv-relay", "sv-issue", "sv-screen")) and
      not root("ls -d /usr/local/bin/sv-* /usr/local/sbin/sv-* /usr/local/share/sv-access /etc/sudoers.d/sv-* /etc/ssh/sshd_config.d/*sv-screen* /etc/saintvision/sv-approval 2>/dev/null").stdout)
check("옛 열쇠가 다시 됨", "IN" in ssh("agent-old", "owner", "echo IN"))
code, out = setup([(r"마지막 8글자를 적으세요: ", pin[-8:]), (r"기다리는 중: 새 열쇠", logins), (r"CUT 을 적으세요[^:]*: ", "CUT"), (r"CLOSE 를 적으세요: ", "CLOSE"),
                   *[(a, b) for a, b in ((r"(?i)current password: ?$", lambda: word["now"]), (r"(?i)new password: ?$", "Q7x" + new), (r"(?i)retype new password: ?$", lambda: word.update(now="Q7x" + new) or "Q7x" + new))],
                   (r"기다리는 중: 새로 로그인한", login)])
check("되돌린 뒤 한 번에 끝까지", code == 0 and "SETUP OK" in out, out)
root(f"install -d -m 700 /etc/saintvision/founding-node; touch /etc/saintvision/founding-node/node-key.pem")
now = digest()
code, out = owner(f"bash {D}/sv-access.sh undo")
check("키가 생기면 되돌리지 않음", code and "이미 키가 있습니다" in out and digest() == now, out)
code, out = setup()
check("키가 생기면 다시 설정하지 않음", code and "이미 키가 있습니다" in out, out)

# ---- the narrow way for the approval screen: one address, one port, nothing else
if SLOT == "node3":
    # A newer sshd answers many refusals in a row by refusing that address for a while. This part refuses on purpose.
    root("! sshd -T | grep -qi ^persourcepenalties || { echo PerSourcePenalties no > /etc/ssh/sshd_config.d/zz-trial.conf; systemctl reload ssh; }")
    for port in (8080, 8081):
        subprocess.Popen(["python3", "-c", f"""
from http.server import *
class H(BaseHTTPRequestHandler):
    def do_GET(s): s.send_response(200); s.end_headers(); s.wfile.write(b'PAGE{port}')
    def log_message(s, *a): pass
ThreadingHTTPServer(('0.0.0.0', {port}), H).serve_forever()"""], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    time.sleep(1)
    me = sh("hostname -I").stdout.split()[0]
    SC = "sudo /usr/local/sbin/sv-screen "
    base = lambda key: ["ssh", "-F", "none", "-i", str(K / key), *(f"-o{x}" for x in ("IdentitiesOnly=yes", "BatchMode=yes", "StrictHostKeyChecking=no", "UserKnownHostsFile=/dev/null", "ExitOnForwardFailure=yes"))]

    def way(*forward, key="screen", source=None):
        """Opens the same kind of connection the approval screen uses. Returns the process."""
        p = subprocess.Popen([*base(key), *(["-b", source] if source else []), "-NT", *forward, f"sv-screen@{HERE}"], stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
        time.sleep(2)
        return p

    def page(port):
        return sh(f"curl -s -m 5 http://127.0.0.1:{port}/").stdout

    def end(p):
        p.kill()
        return p.communicate()[0]

    def tries(name, *forward, get=18081, **k):
        p = way(*forward, **k)
        got = page(get)
        seen = end(p)
        check("통로 거절: " + name, "PAGE" not in got, got + seen)

    good = ("-L", "127.0.0.1:18081:127.0.0.1:8080")
    check("처음에는 닫혀 있음", "Permission denied" in end(way(*good)))
    code, out = owner(SC + "on")
    check("열기", code == 0 and "SCREEN OPEN" in out, out)
    p = way(*good)
    check("통로: 정한 곳 하나는 됨", page(18081) == "PAGE8080" and p.poll() is None, end(p) if p.poll() is not None else "")
    for name, to in (("다른 포트", "127.0.0.1:8081"), ("SSH 포트", "127.0.0.1:22"), ("이 PC의 다른 주소", me + ":8080"), ("다른 이름", "localhost:8080")):
        q = way("-L", "127.0.0.1:18082:" + to)
        got = sh("curl -s -m 5 --http0.9 http://127.0.0.1:18082/").stdout
        check("통로 거절: " + name, got == "", got + end(q)) if q.poll() is None else check("통로 거절: " + name, True)
        q.kill()
    for name, args in (("셸", []), ("명령", ["id"]), ("sftp", ["-s", "sftp"]), ("터미널", ["-tt", "id"])):
        done = subprocess.run([*base("screen"), *([args[0]] if args and args[0].startswith("-") else []), f"sv-screen@{HERE}", *[a for a in args if not a.startswith("-")]], stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=20)
        check("통로 거절: " + name, done.returncode and not done.stdout, done.stdout + done.stderr)
    done = sh(f"timeout 20 scp -F none -i {K}/screen -oBatchMode=yes -oStrictHostKeyChecking=no -oUserKnownHostsFile=/dev/null /etc/hostname sv-screen@{HERE}:/tmp/put; ls /tmp/put")
    check("통로 거절: 파일 전송", "/tmp/put" not in done.stdout, done.stdout + done.stderr)
    q = way("-R", "127.0.0.1:18083:127.0.0.1:8081")
    check("통로 거절: 반대 방향", "PAGE" not in page(18083) and q.poll() is not None, end(q))
    q = way("-D", "127.0.0.1:18084")
    got = sh("curl -s -m 5 --socks5 127.0.0.1:18084 http://127.0.0.1:8081/").stdout
    check("통로 거절: 아무 곳이나 가는 전달", "PAGE" not in got, got + end(q))
    q = way("-L", "127.0.0.1:18085:/run/docker.sock")
    check("통로 거절: 소켓 파일", sh("curl -s -m 5 http://127.0.0.1:18085/version").stdout == "", end(q))
    check("통로 거절: 다른 주소에서 옴", "Permission denied" in end(way(*good[:1], "127.0.0.1:18086:127.0.0.1:8080", source="127.0.0.2")))
    check("통로 거절: 다른 열쇠", "Permission denied" in end(way(*good[:1], "127.0.0.1:18086:127.0.0.1:8080", key="relay")))
    check("화면 열쇠로 다른 계정에 못 들어감", all("Permission denied" in ssh("screen", u, "id") for u in ("owner", "sv-relay", "sv-read", "sv-issue")))

    code, out = owner(f"sudo bash {D}/sv-keytime.sh check")
    check("통로가 열려 있으면 키를 쓰지 말라고 함", code == 3 and "sv-screen" in out, out)
    keep = ssh("other", "owner", "sleep 1500", back=True)     # longer than this whole part
    time.sleep(1)
    code, out = owner(SC + "off")
    check("닫으면 열린 통로도 끊김", code == 0 and "SCREEN CLOSED" in out and p.wait(20) is not None and keep.poll() is None, out)
    check("닫힌 동안 거절", "Permission denied" in end(way(*good)))
    code, out = owner(SC + "off")
    check("다시 닫아도 괜찮음", code == 0 and "SCREEN CLOSED" in out, out)
    code, out = owner(SC + f"add {HERE} {D}/screen.pub")
    check("닫힌 것을 add로 열지 못함", code == 0 and "SCREEN CLOSED" in out, out)
    code, out = owner(SC + "on")
    p = way(*good)
    check("다시 열면 됨", code == 0 and "SCREEN OPEN" in out and page(18081) == "PAGE8080", out)

    # it closes by itself: the two hours are cut to seconds in a copy put in its place for this part only
    tool, live_key, window = "/usr/local/sbin/sv-screen", "/run/sv-screen/authorized_keys", "/run/sv-screen/window"
    code, out = owner(SC + "on")
    check("원래 도구는 2시간", "119분" in out or "120분" in out, out)
    was = root(f"cat {window}").stdout
    code, out = owner(SC + "on 8")
    check("다시 열어도 닫히는 시각은 그대로", code == 0 and "그대로입니다" in out and was and root(f"cat {window}").stdout == was and p.poll() is None, out)
    check("여는 열쇠는 꺼지면 사라지는 자리에만", root(f"stat -f -c %T {live_key}").stdout.strip() == "tmpfs" and not root("ls /home/sv-screen/.ssh/authorized_keys 2>/dev/null").stdout)
    owner(SC + "off")
    end(p)
    for hours in ("9", "0", "08", "1.5", "-1", "24", "x", "''", "8 8"):
        code, out = owner(SC + "on " + hours)
        check("8시간보다 길거나 이상한 시간은 거절: " + hours, code and not re.search(r"(?m)^SCREEN OPEN", out) and "SCREEN CLOSED" in owner(SC + "check")[1] and not root(f"ls {live_key} {window} 2>/dev/null").stdout, out)
    code, out = owner(SC + "on 8")
    made_open = root(f"cat {live_key}").stdout
    left = time.mktime(time.strptime(re.search(r'expiry-time="(\d{14})Z"', made_open)[1], "%Y%m%d%H%M%S")) - time.mktime(time.gmtime())
    check("8시간까지는 됨", code == 0 and ("479분" in out or "480분" in out) and 28700 < left <= 28800, (out, left))
    owner(SC + "off")
    root(f"cp {tool} /root/whole; sed -i 's/^SECS=.*/SECS=25/' {tool}")
    check("시간만 줄인 사본", root(f"diff /root/whole {tool} | grep -c '^>'").stdout.strip() == "1")
    code, out = owner(SC + "on")
    start = time.monotonic()
    p = way(*good)
    check("시간 안", code == 0 and page(18081) == "PAGE8080", out)
    end(p)
    p = way(*good)
    check("시간 안에는 끊겨도 다시 이어짐", page(18081) == "PAGE8080")
    now = root("date +%s").stdout.strip()
    root("timedatectl set-ntp false; date -s '-3 hours'")
    code, out = owner(SC + "on")
    check("시계를 뒤로 돌리고 다시 열어도 그대로", code == 0 and "그대로입니다" in out and "0분" in out, out)
    time.sleep(max(0, 33 - (time.monotonic() - start)))
    code, out = owner(SC + "check")
    check("시간이 되면 스스로 닫고 연결도 끊음", code == 0 and "SCREEN CLOSED" in out and p.poll() is not None and page(18081) == "" and keep.poll() is None, out)
    check("시간이 지난 뒤 거절", "Permission denied" in end(way(*good)))
    root("date -s '+3 hours'; timedatectl set-ntp true")
    check("닫는 일이 남지 않음", "sv-screen-close" not in root("systemctl list-units --all --no-legend 'sv-screen-close*'").stdout)
    # something else holds the lock when the time is up: sshd itself refuses, before anybody has closed
    owner(SC + "on")
    began = time.monotonic()
    p = way(*good)
    holder = subprocess.Popen(["sudo", "flock", "/run/sv-screen.lock", "sleep", "40"])
    time.sleep(max(0, 27 - (time.monotonic() - began)))
    still = root(f"ls {live_key} 2>/dev/null").stdout
    check("닫는 일이 늦어도 기한이 지나면 새 접속은 거절", still and "Permission denied" in end(way(*good[:1], "127.0.0.1:18086:127.0.0.1:8080")), still)
    holder.wait()
    time.sleep(12)
    check("잠금이 풀리면 열린 연결도 끊음", p.poll() is not None and not root(f"ls {live_key} {window} 2>/dev/null").stdout)
    end(p)
    # an old closing job must not close a later window
    owner(SC + "on")
    old = root(f"cat {window}").stdout.split()
    owner(SC + "off")
    root(f"cp /root/whole {tool}")
    owner(SC + "on")
    root(f"{tool} expire {old[0]} 1")
    code, out = owner(SC + "check")
    check("앞 창의 닫는 일이 새 창을 닫지 않음", code == 0 and "SCREEN OPEN" in out, out)
    job = "sv-screen-close-" + root(f"cat {window}").stdout.split()[0]
    root(f"systemctl stop {job}")
    code, out = owner(SC + "check")
    check("닫는 일이 없으면 열렸다고 하지 않음", code and "돌고 있지 않습니다" in out and "SCREEN OPEN" not in out, out)
    code, out = owner(SC + "off")
    check("그래도 off로 닫힘", code == 0 and "SCREEN CLOSED" in out, out)
    # the closing job cannot be started: it stays closed
    root("mv /usr/bin/systemd-run /usr/bin/systemd-run.kept")
    code, out = owner(SC + "on")
    root("mv /usr/bin/systemd-run.kept /usr/bin/systemd-run")
    check("닫는 일을 걸지 못하면 열지 않음", code and "열지 않았습니다" in out and "SCREEN CLOSED" in owner(SC + "check")[1] and "Permission denied" in end(way(*good)), out)
    # a connection that cannot be ended is never reported as closed
    owner(SC + "on")
    p = way(*good)
    root(f"sed -i 's/kill -TERM/true/' {tool}")
    code, out = owner(SC + "off")
    check("연결이 남으면 닫혔다고 하지 않음", code and "닫히지 않았습니다" in out and "SCREEN CLOSED" not in out, out)
    code, out = owner(SC + "check")
    check("그 뒤의 확인도 닫혔다고 하지 않음", code and "SCREEN CLOSED" not in out, out)
    check("그동안 새 접속은 거절", "Permission denied" in end(way(*good[:1], "127.0.0.1:18086:127.0.0.1:8080")))
    root(f"cp /root/whole {tool}")
    code, out = owner(SC + "off")
    check("다시 off로 마침", code == 0 and "SCREEN CLOSED" in out and p.wait(20) is not None, out)
    # a count that failed is not a zero
    owner(SC + "on")
    root("mv /usr/bin/pgrep /usr/bin/pgrep.kept; printf '#!/bin/sh\\nexit 3\\n' > /usr/bin/pgrep; chmod 755 /usr/bin/pgrep")
    said = [owner(SC + word) for word in ("off", "check", "remove")]
    root("mv /usr/bin/pgrep.kept /usr/bin/pgrep")
    check("접속 수를 세지 못하면 닫혔다고 하지 않음", all(code and "SCREEN CLOSED" not in out and "REMOVED" not in out for code, out in said) and not sh("id sv-screen").returncode, said)
    check("세게 되면 닫힘", "SCREEN CLOSED" in owner(SC + "off")[1])
    # only what this tool has made is ever taken away
    made = "/var/lib/sv-screen/made"
    for name, spoil, mend in (("홈에 모르는 파일", "echo x > /home/sv-screen/notes", "rm /home/sv-screen/notes"),
                              ("만든 기록의 번호가 다름", f"cp {made} /root/made; sed -i '1s/.*/77/' {made}", f"cat /root/made > {made}"),
                              ("만든 기록이 없음", f"mv {made} /root/made.kept", f"mv /root/made.kept {made}"),
                              ("등록 원문이 다름", "cp /home/sv-screen/.ssh/registered /root/reg; echo x >> /home/sv-screen/.ssh/registered", "cat /root/reg > /home/sv-screen/.ssh/registered"),
                              ("남이 고친 설정", "echo '# x' >> /etc/ssh/sshd_config.d/00-sv-screen.conf", "sed -i '$d' /etc/ssh/sshd_config.d/00-sv-screen.conf")):
        root(spoil)
        said = [owner(SC + "remove"), owner(SC + f"add {HERE} {D}/screen.pub")]
        root(mend)
        check(name + "이면 지우지도 이어 쓰지도 않음", all(code for code, _ in said) and not sh("id sv-screen").returncode and root("ls /home/sv-screen/.ssh/registered").stdout and "SCREEN CLOSED" in owner(SC + "check")[1], said)
    # what a restart leaves: nothing under /run
    owner(SC + "on")
    root("rm -r /run/sv-screen; systemctl stop 'sv-screen-close-*'")
    code, out = owner(SC + "check")
    check("PC가 다시 켜진 것처럼 비면 닫힘", code == 0 and "SCREEN CLOSED" in out and "Permission denied" in end(way(*good)), out)
    # ---- the 24 hour watch: another key, one fixed length, never together with the screen
    sh(f"ssh-keygen -q -t ed25519 -N '' -C watch -f {K}/watch; ssh-keygen -q -t ed25519 -N '' -C w2 -f {K}/w2; sudo cp {K}/watch.pub {K}/w2.pub {D}/; sudo chown owner: {D}/watch.pub {D}/w2.pub")
    WATCH, REG, LINE = SC + f"watch {D}/watch.pub", "/home/sv-screen/.ssh/registered", "/run/sv-screen/watch"
    shut_now = lambda: "SCREEN CLOSED" in owner(SC + "check")[1]
    for name, arg in (("화면 열쇠", f"{D}/screen.pub"), ("다른 데 쓰는 열쇠", f"{D}/agent-read.pub"), ("없는 파일", f"{D}/none.pub"), ("시간을 붙임", f"{D}/watch.pub 24"), ("파일 없이", "")):
        code, out = owner(SC + "watch " + arg)
        check("관측용 거절: " + name, code == (64 if name in ("시간을 붙임", "파일 없이") else 2) and "WATCH OPEN." not in out and "SCREEN OPEN." not in out and shut_now(), out)
    code, out = owner(SC + "on")
    was = root(f"cat {window} {live_key}").stdout
    code, out = owner(WATCH)
    check("화면이 열려 있으면 관측용으로 열지 않음", code and "먼저 off" in out and root(f"cat {window} {live_key}").stdout == was, out)
    owner(SC + "off")
    code, out = owner(WATCH)
    line = root(f"cat {live_key}").stdout
    left = time.mktime(time.strptime(re.search(r'expiry-time="(\d{14})Z"', line)[1], "%Y%m%d%H%M%S")) - time.mktime(time.gmtime())
    check("관측용은 26시간", code == 0 and "WATCH OPEN" in out and "SCREEN OPEN" not in out and re.search(r"(1559|1560)분", out) and 93500 < left <= 93600, (out, left))
    check("제한은 화면의 등록과 열쇠만 다름", root(f"cat {LINE}").stdout.split()[0] == root(f"cat {REG}").stdout.split()[0] and line == re.search('expiry[^,]*,', line)[0] + root(f"cat {LINE}").stdout, line)
    p = way(*good, key="watch")
    check("관측용 열쇠로 정한 곳 하나는 됨", page(18081) == "PAGE8080" and p.poll() is None)
    for name, to in (("다른 포트", "127.0.0.1:8081"), ("SSH 포트", "127.0.0.1:22"), ("이 PC의 다른 주소", me + ":8080")):
        q = way("-L", "127.0.0.1:18082:" + to, key="watch")
        got = sh("curl -s -m 5 --http0.9 http://127.0.0.1:18082/").stdout
        check("관측용 통로 거절: " + name, got == "", got + end(q))
    check("관측용 통로 거절: 명령", not subprocess.run([*base("watch"), f"sv-screen@{HERE}", "id"], stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=20).stdout)
    check("관측용 통로 거절: 다른 주소에서 옴", "Permission denied" in end(way("-L", "127.0.0.1:18086:127.0.0.1:8080", key="watch", source="127.0.0.2")))
    check("그동안 화면 열쇠는 거절", "Permission denied" in end(way("-L", "127.0.0.1:18086:127.0.0.1:8080")))
    was = root(f"cat {window} {live_key}").stdout
    said = [owner(SC + "on"), owner(SC + "on 8"), owner(SC + f"watch {D}/w2.pub")]
    check("관측용이 열려 있으면 화면이나 다른 열쇠로 바꾸지 않음", all(c and "OPEN" not in o for c, o in said) and root(f"cat {window} {live_key}").stdout == was and p.poll() is None, said)
    code, out = owner(WATCH)
    check("관측용을 다시 해도 닫히는 시각은 그대로", code == 0 and "그대로입니다" in out and root(f"cat {window} {live_key}").stdout == was and p.poll() is None, out)
    code, out = owner(f"sudo bash {D}/sv-keytime.sh check")
    check("관측용이 열려 있어도 키를 쓰지 말라고 함", code == 3 and "sv-screen" in out, out)
    end(p)
    p = way(*good, key="watch")
    check("끊겨도 다시 이어짐", page(18081) == "PAGE8080" and p.poll() is None)
    # the clock is moved on, not the limit: sshd sees the date, the closing job sees the seconds since boot
    number, last = root(f"cat {window}").stdout.split()[:2]
    root("timedatectl set-ntp false; date -s '+25 hours 50 minutes'")
    check("25시간 50분 뒤: 새 접속이 됨", not re.search("Permission denied", end(way("-L", "127.0.0.1:18086:127.0.0.1:8080", key="watch"))) and p.poll() is None)
    root("date -s '+15 minutes'")
    check("26시간이 지난 뒤: 새 접속은 거절", "Permission denied" in end(way("-L", "127.0.0.1:18086:127.0.0.1:8080", key="watch")))
    root("date -s '-26 hours 5 minutes'; timedatectl set-ntp true")
    later = lambda seconds: root(f"timeout 6 unshare --time --boottime {seconds} --fork {tool} expire {number} {last}").returncode
    check("켜진 뒤의 시간으로 25시간 50분: 닫지 않음", later(93000) == 124 and p.poll() is None and "WATCH OPEN" in owner(SC + "check")[1])
    check("켜진 뒤의 시간으로 26시간: 열린 연결까지 끊고 닫음", root(f"unshare --time --boottime 93700 --fork timeout 40 {tool} expire {number} {last}").returncode == 0 and p.wait(20) is not None and shut_now() and not root("ls -A /run/sv-screen").stdout)
    end(p)
    root(f"systemctl stop sv-screen-close-{number}")
    owner(WATCH)
    for name, spoil in (("다른 열쇠로 바꿈", f"cp {REG} {LINE}"), ("주소를 바꿈", f"sed -i s/127.0.0.1/10.0.0.1/ {LINE}"), ("기록이 없음", f"rm {LINE}"), ("관측용 표시를 지움", f"sed -i s/.watch// {window}")):
        root(f"cp -p {LINE} /root/line; cp -p {window} /root/window; " + spoil)
        code, out = owner(SC + "check")
        root(f"cp -p /root/line {LINE}; cp -p /root/window {window}")
        check("관측용 기록이 다르면 열렸다고 하지 않음: " + name, code and "OPEN" not in out, out)
    p = way(*good, key="watch")
    code, out = owner(SC + "off")
    check("off로 관측용도 닫힘", code == 0 and "SCREEN CLOSED" in out and p.wait(20) is not None and not root("ls -A /run/sv-screen").stdout, out)
    check("닫힌 뒤 관측용 열쇠 거절", "Permission denied" in end(way(*good, key="watch")))
    # a lost or unclear record never leaves the way open; a proven newer window is left alone
    empty = lambda: not root("ls -A /run/sv-screen").stdout
    jobs = lambda: root("systemctl list-units --all --no-legend 'sv-screen-close*'").stdout
    other = "0" * 32
    for opened, key in ((SC + "on", "screen"), (WATCH, "watch")):
        for name, spoil in (("기록이 없음", f"rm {window}"), ("기록이 빔", f": > {window}"), ("식별자가 깨짐", f"sed -i 's/^....../zzzzzz/' {window}"), ("다른 식별자이고 열쇠와 맞지 않음", f"sed -i -E 's/^[0-9a-f]+ ([0-9]+) [0-9]+Z/{'1' * 32} \\1 20300101000000Z/' {window}"),
                            ("기록의 권한이 바뀜", f"chmod 644 {window}; sed -i 's/^....../aaaaaa/' {window}"), ("기록과 열쇠가 모두 없고 연결만 남음", f"rm {window} {live_key}")):
            owner(opened); number = root(f"cat {window}").stdout.split()[0]; p = way(*good, key=key); up = p.poll() is None
            root(spoil); code = root(f"timeout 60 {tool} expire {number} 1").returncode
            check(f"시간이 되면 기록을 몰라도 연결까지 닫음: {key}, {name}", up and code == 0 and p.poll() is not None and empty() and shut_now(), (up, code))
            end(p); root("systemctl stop 'sv-screen-close-*'")
        owner(opened); p = way(*good, key=key); was = root(f"cat {window} {live_key}").stdout
        code = root(f"timeout 60 {tool} expire {other} 1").returncode
        check("앞 창의 닫는 일은 정상인 새 창을 닫지 않음: " + key, code == 0 and p.poll() is None and root(f"cat {window} {live_key}").stdout == was and "OPEN." in owner(SC + "check")[1])
        end(p); owner(SC + "off")
        # the same questions while opening: the last look fails, the window is closed, or the program is killed
        for name, act in (("마지막 확인이 실패", "exit 1"), ("창이 닫힘", "kill -HUP $PPID; exit 0"), ("Ctrl+C", "kill -INT $PPID; exit 0")):
            root("rm -f /root/asked; cat > /usr/sbin/systemctl <<E\n#!/bin/bash\nif [ \"\\$1\" = is-active ] && [[ \"\\$*\" = *sv-screen-close* ]]; then echo x >> /root/asked; [ \"\\$(wc -l < /root/asked)\" -lt 2 ] || { " + act.replace("$", "\\$") + "; }; fi\nexec /usr/bin/systemctl \"\\$@\"\nE\nchmod 755 /usr/sbin/systemctl")
            code, out = owner(opened); asked = root("wc -l < /root/asked").stdout.strip(); root("rm /usr/sbin/systemctl")
            check(f"열쇠를 놓은 뒤 {name}: 다시 닫음: {key}", code and asked == "2" and "다시 닫았습니다" in out and empty() and shut_now() and not jobs(), (code, asked, out))
        root("rm -f /root/asked; cat > /usr/sbin/systemctl <<E\n#!/bin/bash\nif [ \"\\$1\" = is-active ] && [[ \"\\$*\" = *sv-screen-close* ]]; then echo x >> /root/asked; [ \"\\$(wc -l < /root/asked)\" -lt 2 ] || kill -KILL \\$PPID; fi\nexec /usr/bin/systemctl \"\\$@\"\nE\nchmod 755 /usr/sbin/systemctl")
        code, out = owner(opened); root("rm /usr/sbin/systemctl"); number = (root(f"cat {window}").stdout.split() or [""])[0]
        p = way(*good, key=key)
        check("열쇠를 놓은 뒤 강제로 죽어도 닫는 일은 돌고 있음: " + key, code and number and number in jobs(), (code, out))
        check("그 창도 시간이 되면 닫힘: " + key, root(f"timeout 60 {tool} expire {number} 1").returncode == 0 and p.poll() is not None and empty() and shut_now())
        end(p); root("systemctl stop 'sv-screen-close-*'")
    # a deletion or a look-up that fails is never taken for closed, and the same job comes back until it is done
    def job(number):   # the closing job as on() starts it, for a window whose time has come
        root(f"systemd-run --quiet --collect --unit=sv-screen-close-{number} --property=Restart=on-failure --property=RestartSec=5 --property=StartLimitIntervalSec=0 {tool} expire {number} 1")
    sick = "printf '#!/bin/sh\\n[ \"$*\" != sv-screen ] || exit 1\\nexec /usr/bin/id \"$@\"\\n' > /usr/sbin/id; chmod 755 /usr/sbin/id"
    for opened, key in ((SC + "on", "screen"), (WATCH, "watch")):
        cases = [("열쇠를 지우지 못함", f"mount --bind {live_key} {live_key}", f"umount {live_key}"), ("기록을 지우지 못함", f"mount --bind {window} {window}", f"umount {window}"), ("계정을 조회하지 못함", sick, "rm /usr/sbin/id")]
        if key == "watch": cases.append(("관측용 열쇠를 지우지 못함", f"mount --bind {LINE} {LINE}", f"umount {LINE}"))
        # with the key still in place the way is open, and check has to say so. Otherwise it says that closing is not finished
        for name, spoil, mend in cases:
            code, out = owner(opened); number = (root(f"cat {window}").stdout.split() or [""])[0]; p = way(*good, key=key); up = code == 0 and p.poll() is None
            done = root(spoil).returncode == 0
            code, out = owner(SC + "off"); second, out2 = owner(SC + "check")
            check(f"닫았다고 하지 않음: {key}, {name}", up and done and code and (" OPEN. " in out2 if "열쇠를 지우지" in name and "관측용" not in name else second) and not re.search("CLOSED|ABSENT|REMOVED", out + out2) and number in jobs(), (up, done, code, second, out, out2, jobs()))
            if "계정" not in name: check(f"그래도 연결은 끊음: {key}, {name}", p.wait(20) is not None)
            root(f"systemctl stop sv-screen-close-{number}"); job(number); time.sleep(13)
            check(f"닫는 일이 끝나지 않고 다시 함: {key}, {name}", number in jobs() and not empty(), jobs())
            fixed = root(mend).returncode == 0
            for _ in range(20):
                if number not in jobs(): break
                time.sleep(1)
            check(f"풀리면 스스로 닫고 끝남: {key}, {name}", fixed and number not in jobs() and empty() and p.wait(5) is not None and shut_now() and "Permission denied" in end(way(*good, key=key)), jobs())
            end(p); root("systemctl stop 'sv-screen-close-*'")
        # the same while opening: what cannot be taken back is said to be open
        root("rm -f /root/asked; cat > /usr/sbin/systemctl <<E\n#!/bin/bash\nif [ \"\\$1\" = is-active ] && [[ \"\\$*\" = *sv-screen-close* ]]; then echo x >> /root/asked; [ \"\\$(wc -l < /root/asked)\" -lt 2 ] || { mount --bind " + f"{live_key} {live_key}" + "; exit 1; }; fi\nexec /usr/bin/systemctl \"\\$@\"\nE\nchmod 755 /usr/sbin/systemctl")
        code, out = owner(opened); root("rm /usr/sbin/systemctl"); number = (root(f"cat {window}").stdout.split() or [""])[0]
        check("되돌리지 못하면 닫았다고 하지 않고 닫는 일을 둠: " + key, code and "닫힌 것도 확인하지 못했습니다" in out and "다시 닫았습니다" not in out and number and number in jobs(), (code, out))
        root(f"umount {live_key}"); check("그 뒤 off로 닫힘: " + key, owner(SC + "off")[0] == 0 and empty() and shut_now() and not jobs())
    root(sick); code, out = owner(SC + "remove"); root("rm /usr/sbin/id")
    check("계정을 조회하지 못하면 지우지 않음", code and "REMOVED" not in out and not sh("id sv-screen").returncode and "SCREEN CLOSED" in owner(SC + "check")[1], out)
    root(f"install -m 0644 {REG} {LINE}")
    check("여는 도중에 끊겨 남은 것은 닫혔다고 하지 않고 off로 정리", owner(SC + "check")[0] and owner(SC + "off")[0] == 0 and shut_now())
    code, out = owner(SC + "on")
    check("관측 뒤에 화면은 전처럼 2시간", code == 0 and "SCREEN OPEN" in out and ("119분" in out or "120분" in out), out)
    owner(SC + "off")
    code, out = owner(SC + "on")
    p = way(*good)
    check("새로 열면 됨", code == 0 and page(18081) == "PAGE8080", out)

    # narrowing the relay account keeps the way as it is
    root(f"cp -p /etc/sudoers.d/sv-relay /root/sv-relay.before; echo ca > {D}/ca.pem; echo {{}} > {D}/scope.json; chown owner: {D}/*")
    code, out = owner(f"bash {D}/sv-access.sh limit", [(r"SAME 을 적으세요: ", "SAME")])
    check("접근을 줄여도 통로는 그대로", code == 0 and "SCREEN OPEN" in out and "RENEWAL ONLY" in out and page(18081) == "PAGE8080", out)
    root("cp -p /root/sv-relay.before /etc/sudoers.d/sv-relay")      # the later part of this trial uses a founding command

    # the service stays active and only its reload fails
    broken = "printf '#!/bin/sh\\n[ \"$1\" != reload ] || exit 1\\nexec /usr/bin/systemctl \"$@\"\\n' > /usr/sbin/systemctl; chmod 755 /usr/sbin/systemctl"
    mended = "rm /usr/sbin/systemctl"
    values = lambda: root(f"for u in owner root sv-relay sv-read; do sshd -T -C user=$u,host={HERE},addr={HERE}; done").stdout
    was = values()
    root(broken)
    check("서비스는 켜져 있고 다시 읽기만 실패하는 대역", root("systemctl is-active ssh.service; /usr/sbin/systemctl reload ssh.service; echo $?").stdout.split() == ["active", "1"])
    for again in ("처음", "다시"):
        code, out = owner(SC + "remove")
        check("회수의 끝에서 sshd가 다시 읽지 못하면 끝났다고 하지 않음: " + again, code and "REMOVED" not in out and root(f"ls {made}").stdout and not root("ls /etc/ssh/sshd_config.d/*sv-screen* 2>/dev/null").stdout, out)
    root(mended)
    code, out = owner(SC + "remove")
    check("회수하면 열린 통로도 끊김", code == 0 and "SCREEN REMOVED" in out and p.wait(20) is not None, out)
    check("회수 뒤 거절", "Permission denied" in end(way(*good)))
    check("회수 뒤 남은 것 없음", sh("id sv-screen").returncode and not root("ls -d /home/sv-screen /var/lib/sv-screen /etc/ssh/sshd_config.d/*sv-screen* 2>/dev/null").stdout)
    check("다른 접속의 설정과 열린 접속은 그대로", was and values() == was and keep.poll() is None)
    code, out = owner(SC + "remove")
    check("다시 회수해도 괜찮음", code == 0, out)

    live = "/etc/ssh/sshd_config.d/00-sv-screen.conf"
    root(f"echo '# mine' > {live}")
    code, out = owner(SC + f"add {HERE} {D}/screen.pub")
    check("이미 있는 다른 설정은 덮어쓰지 않음", code and "다른 내용의 설정" in out and root(f"cat {live}").stdout == "# mine\n" and sh("id sv-screen").returncode, out)
    root(f"rm {live}; echo 'Bogus yes' > /etc/ssh/sshd_config.d/zz.conf")
    code, out = owner(SC + f"add {HERE} {D}/screen.pub")
    check("지금 설정에 오류가 있으면 시작하지 않음", code and "오류" in out and not root(f"ls {live} 2>/dev/null").stdout, out)
    root("rm /etc/ssh/sshd_config.d/zz.conf; cp /etc/ssh/sshd_config /root/keep; grep -v ^Include /root/keep > /etc/ssh/sshd_config")
    code, out = owner(SC + f"add {HERE} {D}/screen.pub")
    check("sshd가 읽지 않는 자리면 되돌림", code and "되돌렸고" in out and not root(f"ls {live} 2>/dev/null").stdout and sh("id sv-screen").returncode, out)
    root("cat /root/keep > /etc/ssh/sshd_config")
    code, out = owner(SC + f"add {HERE} {D}/relay.pub")
    check("다른 데 쓰는 열쇠는 거절", code and "화면 전용 열쇠가 아닙니다" in out and sh("id sv-screen").returncode, out)
    root("adduser --quiet --system --group --home /home/sv-screen --shell /usr/sbin/nologin sv-screen; echo mine > /home/sv-screen/mine")
    said = [owner(SC + "remove"), owner(SC + f"add {HERE} {D}/screen.pub")]
    check("전부터 있던 같은 이름의 계정은 그대로 둠", all(code and "기록이" in out for code, out in said) and root("cat /home/sv-screen/mine").stdout == "mine\n" and not root(f"ls {live} 2>/dev/null").stdout, said)
    root("deluser --quiet sv-screen; rm -r /home/sv-screen")
    root(broken)
    code, out = owner(SC + f"add {HERE} {D}/screen.pub")
    root(mended)
    check("새로 놓다 실패하면 되돌림", code and "방금 놓은" in out and not root(f"ls {live} {made} 2>/dev/null").stdout and sh("id sv-screen").returncode, out)
    # cut off right after the account was made, before its number is on record: nobody can tell whose it is
    root(f"cp /root/whole {tool}; sed -i 's/^    record \"$(id -u .*/    exit 9; fi/' {tool}")
    code, out = owner(SC + f"add {HERE} {D}/screen.pub")
    root(f"cp /root/whole {tool}")
    said = [owner(SC + word) for word in (f"add {HERE} {D}/screen.pub", "remove", "on")]
    check("계정의 번호를 적기 전에 끊기면 이어 쓰지도 지우지도 않음", code == 9 and root(f"head -n 1 {made}").stdout == "making\n" and all(c for c, _ in said) and not sh("id sv-screen").returncode and root("ls -d /home/sv-screen").stdout, (out, said))
    root("deluser --quiet sv-screen; rm -rf /home/sv-screen")
    root(f"sed 's/^  install -d -o root -g root -m 0755 \"$H\".*/  exit 9/' /root/whole > {tool}")
    code, out = owner(SC + f"add {HERE} {D}/screen.pub")
    root(f"cp /root/whole {tool}")
    check("번호를 적은 뒤 끊김", code == 9 and root(f"head -n 1 {made}").stdout == root("id -u sv-screen").stdout and owner(SC + "on")[0], out)
    for again in ("끊긴 데서 이어 등록", "같은 등록은 그대로"):
        code, out = owner(SC + f"add {HERE} {D}/screen.pub")
        check(again, code == 0 and "SCREEN CLOSED" in out, out)
    root(broken)
    code, out = owner(SC + f"add {HERE} {D}/screen.pub")
    root(mended)
    check("전부터 있던 설정은 다시 읽기에 실패해도 지우지 않음", code and "그대로 두었습니다" in out and root(f"ls {live}").stdout and "SCREEN CLOSED" in owner(SC + "check")[1], out)
    code, out = owner(SC + f"add 10.9.9.9 {D}/screen.pub")
    check("다른 주소로 바꾸지 않음", code and "이미 등록되어" in out, out)
    check("등록하는 동안 열린 접속이 끊기지 않음", keep.poll() is None and "IN" in ssh("other", "owner", "echo IN"))
    owner(SC + "on")
    p = way(*good)
    check("따로 등록한 통로가 됨", page(18081) == "PAGE8080", end(p))
    end(keep) if keep.stdout else keep.kill()
    root("pkill -u owner -x sleep; /usr/local/sbin/sv-screen off")

# key time
root("systemctl start apt-daily.timer cron.service snapd.socket 2>/dev/null; printf '[Service]\\nExecStart=/bin/sleep 9999\\n' > /etc/systemd/system/xrdp-trial.service; systemctl daemon-reload; systemctl start xrdp-trial.service")
active = lambda: set(root("systemctl list-units --type=timer,socket,service --state=active --no-legend --plain | awk '{print $1}'").stdout.split())
KT = f"sudo bash {D}/sv-keytime.sh "
code, out = owner(KT + "check")
check("걸리는 것이 있으면 이름을 보여 줌", code == 3 and "NOT CLEAR" in out and "xrdp-trial.service" in out and "apt-daily.timer" in out and "KEY_USE_CLEAR" not in out, out)
was = active()
busy = root("cp /usr/bin/perl /tmp/dpkg; (/tmp/dpkg -e \"sleep 60\" >/dev/null 2>&1 &) ; sleep 1")
code, out = owner(KT + "hold")
check("업데이트가 도는 중이면 아무것도 멈추지 않음", code == 2 and "도는 중" in out and {"xrdp-trial.service", "apt-daily.timer"} <= active(), out)
root("pkill -x dpkg; for i in $(seq 90); do ps -eo comm= | grep -Eqx \"apt|apt-get|dpkg|unattended-upgr\" || break; sleep 1; done")
code, out = owner(KT + "hold")
check("멈추고 확인까지 됨", code == 0 and "KEY_USE_CLEAR" in out, out)
check("정말 멈춤", not {"xrdp-trial.service", "apt-daily.timer", "cron.service"} & active())
p1 = subprocess.Popen(["true"])
root("printf '#!/bin/bash\\nsleep 30\\n' > /opt/saintvision/layout-endpoint")
p1 = ssh("relay", "sv-relay", "sudo -n /opt/saintvision/layout-endpoint", back=True)
time.sleep(2)
code, out = owner(KT + "check")
check("중계 하나는 둠", code == 0 and "중계 접속 1개" in out, out)
p2 = ssh("relay", "sv-relay", "sudo -n /opt/saintvision/layout-endpoint", back=True)
time.sleep(2)
code, out = owner(KT + "check")
check("중계 둘은 거절", code == 3 and "중계 접속이 2개" in out, out)
p1.kill(), p2.kill(), root("pkill -u sv-relay")
p3 = ssh("other", "owner", "sleep 30", back=True)
time.sleep(2)
code, out = owner(KT + "check")
check("다른 접속은 거절", code == 3 and "owner" in out, out)
p3.kill()
root("systemctl start cron.service")
code, out = owner(KT + "hold")
check("도중에 켜진 것도 다시 멈춤", code == 0 and "cron.service" in out, out)
code, out = owner(KT + "release")
missing = {u for u in was - active() if re.search(r"^(apt-daily.*timer|cron\.service|xrdp-trial\.service|snapd\.(socket|service)|.*\.timer)$", u)}
check("멈춘 것만 다시 켬", code == 0 and "RELEASED" in out and not missing, f"{missing} {out}")
code, out = owner(KT + "release")
check("되풀이해도 괜찮음", code == 0 and "멈춘 기록이 없습니다" in out, out)
check.done(f"setup {SLOT}")
