"""One real Windows PowerShell 5.1 window (ConPTY). A block is typed in as a paste, a person's answers follow."""
import re, time
import winpty


class Window:
    def __init__(self):
        self.p = winpty.PtyProcess.spawn("powershell.exe -NoProfile -NoLogo -ExecutionPolicy Bypass", dimensions=(60, 400)); self.all = ""; self.n = 0
        import threading; threading.Thread(target=self.pump, daemon=True).start(); self.send("$PSVersionTable.PSVersion.Major.ToString() + '-is-the-version'\r"); self.until("5-is-the-version", 60)

    def pump(self):
        while True:
            try: self.all += self.p.read(65536)
            except (EOFError, OSError): return

    def text(self, at=0): return re.sub(r"\x1b\][^\x07]*\x07|\x1b\[[0-9;?]*[ -/]*[@-~]|\x1b[=>()][0-9A-B]?", "", self.all[at:]).replace("\r", "")

    def until(self, pattern, limit, at=0):
        end = time.monotonic() + limit
        while time.monotonic() < end:
            m = re.search(pattern, self.text(at))
            if m: return m
            time.sleep(0.2)
        raise SystemExit("NO ANSWER " + pattern + "\n" + self.text(at)[-2500:])

    def send(self, text):
        for i in range(0, len(text), 400): self.p.write(text[i:i + 400]); time.sleep(0.02)

    def paste(self, block, changes=(), answer=None, limit=240):
        """(went well, screen). answer: called with the window and the place where this block began."""
        for old, new in changes:
            assert block.count(old) == 1, (old, block.count(old)); block = block.replace(old, new)
        assert not re.search("= '<[^']*>'", block), "blank left"
        at = len(self.all); self.n += 1; self.send(block.replace("\r", "").rstrip("\n").replace("\n", "\r") + "\r")
        if answer: answer(self, at)
        self.send(f"\"END{self.n}-$?-\"\r"); m = self.until(rf"END{self.n}-(True|False)-", limit, at); time.sleep(0.3)
        return m[1] == "True", self.text(at)

    def close(self): self.p.terminate(force=True)
