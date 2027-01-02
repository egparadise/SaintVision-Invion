"""NB-225b pasted into a real Windows PowerShell 5.1 window, with Windows' own ssh.exe.
The other end is an SSH server on this machine that keeps what it was asked and gives a fixed answer. What the script itself reads on a Linux is tested in plans.py."""
import base64
import os
from pathlib import Path
import re
import socket
import subprocess
import threading
import time

import paramiko

from boot_windows import paste
from keys_windows import BLOCKS

TEMP = Path(os.environ["RUNNER_TEMP"]) / "first read"
TOOLS = Path(os.environ["SystemRoot"]) / "System32/OpenSSH"
ADDRESS, USER, KEY, PINNED = "PC1의 내부망 IPv4 주소", "NB-225a 화면의 계정", "PC5 접속 열쇠(개인키) 파일의 절대 경로", "PC1의 호스트 키를 보관한 known_hosts의 절대 경로"
PRINT, PORTS, CHECK = "보관해 둔 PC1 호스트 키 지문. SHA256:으로 시작", "PC1 노드와 탐색에 쓸 포트. 쉼표로 나눔", "first 또는 again. 준비일은 first, 준비일 도구를 놓은 뒤의 재점검은 again"
STATES = {11: "OK", 12: "OK", 13: "OK", 14: "OK", 15: "INSTALL", 16: "OK", 17: "OK", 18: "VALUE", 19: "OK", 20: "OK", 21: "VALUE"}


class End(paramiko.ServerInterface):
    def __init__(self, side):
        self.side, self.ran = side, threading.Event()

    def get_allowed_auths(self, username):
        return "publickey"

    def check_auth_publickey(self, username, key):
        good = username == "reader" and self.side.allowed and key.asbytes() == self.side.client
        return paramiko.AUTH_SUCCESSFUL if good else paramiko.AUTH_FAILED

    def check_channel_request(self, kind, chanid):
        return paramiko.OPEN_SUCCEEDED if kind == "session" else paramiko.OPEN_FAILED_ADMINISTRATIVELY_PROHIBITED

    def check_channel_exec_request(self, channel, command):
        self.side.asked.append(command.decode("ascii"))
        self.ran.set()
        return True


class Side:
    """One SSH server on 127.0.0.1:22."""
    def __init__(self, host, client):
        self.host, self.client, self.allowed, self.asked, self.calls, self.answer = host, client, True, [], 0, ""
        self.listener = socket.create_server(("127.0.0.1", 22))
        threading.Thread(target=self.loop, daemon=True).start()

    def loop(self):
        while True:
            link, _ = self.listener.accept()
            self.calls += 1
            threading.Thread(target=self.serve, args=(link,), daemon=True).start()

    def serve(self, link):
        way = paramiko.Transport(link)
        try:
            way.add_server_key(self.host)
            end = End(self)
            way.start_server(server=end)
            channel = way.accept(20)
            if channel and end.ran.wait(20):
                self.gave = self.answer.replace("NOW", str(int(time.time())))  # the clock of the moment it is asked
                channel.sendall(self.gave.encode())
                channel.send_exit_status(0)
                channel.close()
                way.join(5)
        except (paramiko.SSHException, EOFError, OSError):
            pass
        finally:
            way.close()


def key(name):
    path = TEMP / name
    subprocess.run([str(TOOLS / "ssh-keygen.exe"), "-q", "-t", "ed25519", "-N", "", "-C", "trial", "-f", str(path)], check=True)
    who = subprocess.run(["whoami"], capture_output=True, text=True, check=True).stdout.strip()
    subprocess.run(["icacls", str(path), "/inheritance:r", "/grant:r", who + ":F"], check=True, capture_output=True)
    return path


def finger(path):
    return subprocess.run([str(TOOLS / "ssh-keygen.exe"), "-l", "-f", str(path) + ".pub"], capture_output=True, text=True, check=True).stdout.split()[1]


def rows(skip=(), **change):
    states = {**STATES, **{int(k[1:]): v for k, v in change.items()}}
    return "".join(f"R|{n}|{s}|{'epoch=NOW zone=UTC' if n == 17 else 'value %d | with a bar' % n}\n" for n, s in states.items() if n not in skip)


def main():
    TEMP.mkdir()
    host, other_host, mine, stranger = (key(n) for n in ("host", "other-host", "mine", "stranger"))
    raw = lambda path: (Path(str(path) + ".pub")).read_text().split()
    known, wrong = TEMP / "known hosts", TEMP / "other hosts"
    known.write_text("127.0.0.1 " + " ".join(raw(host)[:2]) + "\n", encoding="ascii")
    wrong.write_text("127.0.0.1 " + " ".join(raw(other_host)[:2]) + "\n", encoding="ascii")
    side = Side(paramiko.Ed25519Key.from_private_key_file(str(host)), base64.b64decode(raw(mine)[1]))
    kept = Path(os.environ["LOCALAPPDATA"]) / "SaintVisionFirstRead"
    assert not kept.exists()
    files = lambda: sorted(p.name for p in kept.iterdir()) if kept.exists() else []
    script = re.search(r"(?ms)^\$script=@'\n(.*?)\n'@$", BLOCKS["NB-225b"]["text"])[1]

    def v(**kw):
        base = {ADDRESS: "127.0.0.1", USER: "reader", KEY: mine, PINNED: known, PRINT: finger(host), PORTS: "18443,18447", CHECK: "first"}
        return {**base, **{globals()[k]: x for k, x in kw.items()}}

    def turn(label, good, values, *said, calls=None):
        before, called = files(), side.calls
        code, out = paste("NB-225b", values)
        flat = out.replace("\r\n", "").replace("\n", "")
        fresh = len(files()) - len(before)
        right = (code == 0) == good and all(x in flat for x in said) and ("PC1_FIRST_READ_DONE" in flat) == good and fresh == int(good) and calls in (None, side.calls - called)
        print("OK" if good and right else "REFUSED" if right else "FAIL", "NB-225b", label, code, flush=True)
        assert right, (label, code, fresh, side.calls - called, out[-1500:])
        return flat
    side.answer = rows() + "END\n"
    turn("another host key was written down", False, v(PRINT=finger(other_host)), "접속하지 않았습니다", calls=0)
    turn("neither first nor again", False, v(CHECK="later"), "빈칸을 확인하세요", calls=0)
    turn("a key that is not there", False, v(KEY=TEMP / "none"), "파일이 없습니다", calls=0)
    turn("the server has another host key", False, v(PINNED=wrong, PRINT=finger(other_host)), "PC1을 읽지 못했습니다(종료 255)", calls=1)
    turn("a key PC1 does not know", False, v(KEY=stranger), "Permission denied (publickey)", "PC1을 읽지 못했습니다(종료 255)", calls=1)
    assert not side.asked
    flat = turn("first", True, v(), "첫 읽기에서 막는 것 없음", "15번 설치한 뒤 NB-243으로 다시 확인", "18번 값만 적음", calls=1)
    assert all(f"{n}번 " in flat for n in range(11, 22)) and int(re.search(r"시각 차이 (\d+) 초", flat)[1]) <= 2
    sent = re.fullmatch(r"echo ([A-Za-z0-9+/=]+) \| base64 -d \| bash", side.asked[-1])
    assert base64.b64decode(sent[1]).decode() == "PORTS=18443,18447\nCHECK=first\n" + script
    print("OK the other end received the block's own script, byte for byte", len(sent[1]), flush=True)
    assert (kept / files()[-1]).read_text(encoding="utf-8-sig").replace("\r\n", "\n") == side.gave
    print("OK the record holds every line of the answer", flush=True)
    side.answer = rows().replace("NOW", str(int(time.time()) - 3600)) + "END\n"
    flat = turn("a clock an hour behind", True, v(), calls=1)
    assert 3590 < int(re.search(r"시각 차이 (\d+) 초", flat)[1]) < 3700
    side.answer = rows(n15="OK", n19="PLACED") + "END\n"
    turn("again", True, v(CHECK="again"), "재점검에서 막는 것 없음", "19번 PC1 앞에서 NB-254로 대조", calls=1)
    assert base64.b64decode(side.asked[-1].split()[1]).decode() == "PORTS=18443,18447\nCHECK=again\n" + script
    side.answer = rows(n16="DIFF", n12="UNREAD") + "END\n"
    turn("two that stop the day", True, v(), "22번 다름 또는 읽지 못함: 12, 16번", "12번 읽지 못함", "16번 다름", calls=1)
    side.answer = rows()
    turn("an answer without its end", False, v(), "PC1을 읽지 못했습니다(종료 0)", calls=1)
    side.answer = rows(skip=(14,)) + "END\n"
    turn("a line is missing", False, v(), "결과 줄이 빠지거나 겹칩니다", calls=1)
    side.allowed = False
    side.answer = rows() + "END\n"
    turn("the key was taken away", False, v(), "Permission denied (publickey)", "PC1을 읽지 못했습니다(종료 255)", calls=1)
    print("first read windows PASS", flush=True)


if __name__ == "__main__":
    main()
