"""The receiver, the real sv-screen watch and the real ssh and sshd on one disposable Linux. argv: seconds to hold. Run as root."""
import http.client
import json
import os
from pathlib import Path
import socket
import ssl
import subprocess
import sys
import tempfile
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import observer_link as link

HOLD = int(sys.argv[1])
TOOL, PROJECT = "/usr/local/sbin/sv-screen", "prj_" + "0" * 25 + "1"
PATH, bad = f"/v1/projects/{PROJECT}/nodes", []


def sh(text, ok=True):
    done = subprocess.run(["bash", "-c", text], capture_output=True, text=True)
    assert not ok or done.returncode == 0, text + done.stdout + done.stderr
    return done.stdout + done.stderr


def check(name, ok, seen=""):
    print("ok  " if ok else "FAIL", name, "" if ok else seen, flush=True)
    bad.extend([] if ok else [name])


class Api(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def do_GET(self):
        body = json.dumps({"items": [], "observedAt": link.utc(), "sent": self.headers["Authorization"]}).encode()
        self.send_response(200)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *a):
        pass


def ask():
    c = http.client.HTTPSConnection("127.0.0.1", link.PORT, timeout=2.5, context=ssl.create_default_context(cafile=home / "gate.pem"))
    try:
        c.request("GET", PATH, headers={"Authorization": "Bearer SECRET", "Accept": "application/json"})
        r = c.getresponse()
        return r.status if r.status != 200 or json.loads(r.read())["sent"] == "Bearer SECRET" else 0
    except OSError as error:
        return type(error).__name__
    finally:
        c.close()


def until(ok, seconds):
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        if ok():
            return True
        time.sleep(.3)
    return False


lines = lambda: [json.loads(x) for p in sorted((home / "state").iterdir()) for x in p.read_text().splitlines()]
me = sh("hostname -I").split()[0]
home = Path(tempfile.mkdtemp())
(home / "state").mkdir()
sh("systemctl enable --now ssh; mkdir -p /etc/saintvision/sv-approval /run/sshd; printf node3 > /etc/saintvision/sv-approval/slot; chmod 440 /etc/sudoers.d/*; install -m 0755 access/sv-screen " + TOOL)
sh(f"ssh-keygen -q -t ed25519 -N '' -f {home}/screen; ssh-keygen -q -t ed25519 -N '' -f {home}/link.identity; "
   f"openssl req -x509 -newkey ec -pkeyopt ec_paramgen_curve:P-256 -nodes -days 30 -subj /CN=x -addext subjectAltName=IP:127.0.0.1 -addext basicConstraints=critical,CA:FALSE -keyout {home}/gate.key -out {home}/gate.pem")
(home / "known_hosts").write_text("sv-screen-pc3 " + " ".join(Path("/etc/ssh/ssh_host_ed25519_key.pub").read_text().split()[:2]) + "\n")
(home / "pc3").write_text(me)
(home / "reader.json").write_text(json.dumps({"apiBaseUrl": link.ORIGIN, "projectId": PROJECT}))
threading.Thread(target=ThreadingHTTPServer(("127.0.0.1", 8080), Api).serve_forever, daemon=True).start()
print(sh(f"{TOOL} add {me} {home}/screen.pub"))
code = []
main = threading.Thread(target=lambda: code.append(link.serve(home, home / "reader.json", "ssh", "none")), daemon=True)
main.start()
check("닫힌 동안은 502이고 까닭이 거절로 남음", until(lambda: any(x.get("why") == "denied" for x in lines()), 20) and ask() == 502, lines())
print(sh(f"{TOOL} watch {home}/link.identity.pub"))
check("PC3에서 열면 30초 남짓 안에 스스로 이어짐", until(lambda: ask() == 200, 45), lines())
kids = lambda: sh("pgrep -u sv-screen; pgrep -f '^sshd(-session)?: sv-screen'", ok=False).split()
began = len(lines())
sh("kill -9 " + " ".join(kids()))
check("PC3 쪽 연결이 죽음: 502 뒤에 다시 이어짐", until(lambda: [x["event"] for x in lines()[began:]] == ["down", "up"], 30) and ask() == 200, lines())
began = len(lines())
sh(f"iptables -I INPUT -p tcp --sport 22 -s {me} -j DROP; iptables -I INPUT -p tcp --dport 22 -d {me} -j DROP")
cut = time.monotonic()
check("망이 조용히 끊김: 20초 안에 알아챔", until(lambda: len(lines()) > began, 25) and ask() == 502, lines())
print("noticed after", round(time.monotonic() - cut, 1))
sh(f"iptables -D INPUT -p tcp --sport 22 -s {me} -j DROP; iptables -D INPUT -p tcp --dport 22 -d {me} -j DROP")
check("망이 돌아오면 다시 이어짐", until(lambda: lines()[-1]["event"] == "up", 40) and ask() == 200, lines())
began = len(lines())
sh("systemctl restart ssh")
time.sleep(2)
check("sshd를 다시 시작해도 됨", until(lambda: ask() == 200, 40), lines()[began:])
steady, start, asked, missed, slow = len(lines()), time.monotonic(), 0, [], 0.0
while time.monotonic() - start < HOLD:      # as the observer does: every ten seconds
    t = time.monotonic()
    got = ask()
    asked, slow = asked + 1, max(slow, time.monotonic() - t)
    if got != 200:
        missed.append((round(t - start), got))
    time.sleep(max(0, 10 - (time.monotonic() - t)))
    if asked % 180 == 0:
        print("held", round(time.monotonic() - start), "s, asked", asked, "missed", len(missed), flush=True)
check("건드리지 않은 동안 빠진 것이 없음", not missed and len(lines()) == steady, (missed[:20], lines()[steady:]))
print("HELD", round(time.monotonic() - start), "seconds, asked", asked, "missed", len(missed), "slowest", round(slow, 3), "threads", threading.active_count(), "open files", len(os.listdir("/proc/self/fd")))
print(sh(f"{TOOL} check"))
print(sh(f"{TOOL} off"))
check("PC3에서 닫으면 곧 502이고 거절로 남음", until(lambda: lines()[-1].get("why") == "denied", 40) and ask() == 502, lines()[steady:])
check("기록에 토큰과 번호가 없음", not any(w in p.read_text() for p in (home / "state").iterdir() for w in ("SECRET", "prj_", me)))
print(json.dumps(lines()))
print("RESULT", "FAIL" if bad else "PASS", bad)
sys.exit(bool(bad))
