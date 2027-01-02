"""One PowerShell window of the ordinary account, and the hosts behind it. Taken from the windows round trial."""
import os
from pathlib import Path
import re
import subprocess
import threading
import time

from winpty import PtyProcess

BIN = Path(os.environ["SystemRoot"]) / "System32/OpenSSH"


def far(*args, data=None):
    done = subprocess.run(["wsl", "-d", "far", "-u", "root", "--cd", "/root/h", "--", *args], input=data, capture_output=True)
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


