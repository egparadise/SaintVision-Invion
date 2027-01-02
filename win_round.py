"""The owner's PowerShell lines, typed into a real console of an ordinary Windows account, against four real SSH hosts."""
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import threading
import time
from uuid import uuid4

from winpty import PtyProcess

T, LINUX = Path("C:/trial"), ["node1", "node2", "node3", "node4"]
BIN = Path(os.environ["SystemRoot"]) / "System32/OpenSSH"
COPY, HOME, PY = r"C:\Users\pc5\배포 사본 19", r"C:\Users\pc5", r"C:\Program Files\SV Python\Scripts\python.exe"
good = bad = 0
sha = lambda path: hashlib.sha256(Path(path).read_bytes()).hexdigest()


def check(name, passed, detail=""):
    global good, bad
    good, bad = good + bool(passed), bad + (not passed)
    print("ok  " if passed else "FAIL", name, "" if passed else "| " + str(detail)[-1500:], flush=True)


def far(*args, data=None):
    done = subprocess.run(["wsl", "-d", "far", "-u", "root", "--cd", "/root/t", "--", *args], input=data, capture_output=True)
    return (done.stdout + done.stderr).decode("utf-8", "replace")


def at(slot, text, user="root"):
    # the text goes through standard input, so that no Windows quoting rule touches it
    return far("docker", "exec", "-i", "-u", user, slot, "bash", data=text.encode())


CLEAN = re.compile(r"\x1b(\][^\x07\x1b]*(\x07|\x1b\\)|\[[0-9;?]*[ -/]*[@-~]|[=>()][0-9A-Z]?)")
PROMPT = re.compile(r"PS [A-Z]:\\[^<>\r\n]*> ?$")


class Window:
    """One PowerShell window of the ordinary account."""
    def __init__(self, codepage=None):
        self.p = PtyProcess.spawn([str(BIN / "ssh.exe"), "-F", "none", "-tt", "-i", "C:/keys/door", "-o", "StrictHostKeyChecking=no", "-o", "UserKnownHostsFile=C:/trial/door.known",
                                   "-o", "LogLevel=ERROR", "pc5@127.0.0.1"], dimensions=(60, 250))
        self.raw = []
        threading.Thread(target=self.pump, daemon=True).start()
        self.at = 0
        self.wait(PROMPT, 90)
        if codepage:
            self.line(f"chcp {codepage}")

    def pump(self):
        try:
            while True:
                self.raw.append(self.p.read(4096))
        except (EOFError, OSError):
            pass

    def text(self):
        return CLEAN.sub("", "".join(self.raw))

    def wait(self, pattern, timeout):
        end = time.monotonic() + timeout
        while time.monotonic() < end:
            if re.search(pattern, self.text()[self.at:]):
                return True
            time.sleep(0.1)
        return False

    def send(self, value, enter=True):
        self.p.write(value + ("\r" if enter else ""))

    def line(self, text, answers=(), timeout=240):
        """Type one line, answer what it asks, and return everything shown until the prompt is back."""
        start = self.at = len(self.text())
        self.send(text)
        time.sleep(0.5)
        left, end = list(answers), time.monotonic() + timeout
        while time.monotonic() < end:
            now = self.text()[self.at:]
            if left and (found := re.search(left[0][0], now)):
                self.at += found.end()
                value = left.pop(0)[1]
                value = value() if callable(value) else value
                time.sleep(0.4)
                if value is not None:
                    self.send(value)
                time.sleep(0.3)
                continue
            if PROMPT.search(now.rstrip("\r\n")) and len(now) > 3:
                time.sleep(0.4)
                if PROMPT.search(self.text()[self.at:].rstrip("\r\n")):
                    return self.text()[start:]
            time.sleep(0.1)
        return self.text()[start:] + "\nTIMEOUT"

    def code(self):
        found = re.search(r"EXIT=(-?\d+)", self.line('"EXIT=$LASTEXITCODE"'))
        return int(found[1]) if found else None

    def close(self):
        self.p.terminate(force=True)


lines = json.loads(Path("guide_lines.json").read_text("utf-8"))
SELF, COPIER = sha("pc5/sv_round.py"), sha("pc5/copy_backup.py")


def filled(name, **more):
    words = {"<배포 사본>": COPY, "<서명 장비의 python>": PY, "<접속 목록 파일>": HOME + r"\sites.json", "<승인 해시>": COPIER if name == "copy" else SELF, **more}
    out = []
    for text in lines[name]:
        for a, b in words.items():
            text = text.replace(a, b)
        out.append(text)
    return out


def block(step, batch):
    """NB-174 as it stands in the guide, its own pinned hash included. Only the blanks are filled."""
    text = lines["nb174"][0]
    for name, value in (("python", PY), ("copy", COPY), ("step", step), ("batch", batch), ("without", "-")):
        text, n = re.subn(rf"(?m)^\${name} = '<[^']*>'$", lambda _: f"${name} = '{value}'", text)
        assert n == 1, name
    return text.replace("\n", "\r")


def turn(name):
    at("node3", f"umask 077; echo /etc/saintvision/trial-state/{name} > /etc/saintvision/node-transition-approval/layout-state; rm -rf /etc/saintvision/trial-roster; cp -r /etc/saintvision/trial-rosters/{name} /etc/saintvision/trial-roster")


def every(action, slots=("node1", "node2", "node3", "node4")):
    return [at(s, action.replace("SLOT", s)) for s in slots]


opened = lambda: [s for s in LINUX if at(s, "test -e /etc/saintvision/sv-renewal-window && echo yes").strip() == "yes"]


def ready(**k):
    w = Window(**k)
    for text in filled("round"):
        w.line(text)
    return w


PLACE, BACKUP, PHRASE, OWNER = r"PLACE 를 적으세요:", r"BACKUP DONE 를 적으세요:", r"Key passphrase:", r"passphrase for key[^\n]*?:"
part = sys.argv[1]
if part == "carry":
    sys.path[:0] = ["product/tools", "product/deploy/lan"]
    from public_trial import hosts_trial
    def stage5(path,data):
        p = T/"pub"/path.split("/")[1]
        p.write_bytes(data)
        w.line(f"New-Item -ItemType Directory -Force SaintVisionIssuance/handover/{path.split('/')[0]} | Out-Null; Copy-Item '{p}' SaintVisionIssuance/handover/{path}")
    def read5(path):
        out = w.line(f"(Get-FileHash SaintVisionIssuance/handover/{path}).Hash")
        return re.search(r"[A-F0-9]{64}",out)[0].lower()
    def carry5(action):
        out=w.line("Invoke-SvRound "+action)
        return w.code(),out
    exec(Path("win_round_first.py").read_text("utf-8"))
    import placement_trial
    hosts_trial(at,carry5,stage5,read5,check,early_request,
                lambda data,receive: placement_trial.windows(w,T,PY,COPY,HOME,data,check,receive=receive))
    w.close()
if part == "first":
    exec(Path("win_round_first.py").read_text("utf-8"))
    exec(Path("win_round_rest.py").read_text("utf-8"))
if part == "step":
    exec(Path("win_round_first.py").read_text("utf-8"))
    exec(Path("win_round_step.py").read_text("utf-8"))
if part == "confirm":
    exec(Path("win_confirm.py").read_text("utf-8"))
print("RESULT winround", f"ok={good} bad={bad}")
sys.exit(bool(bad))
