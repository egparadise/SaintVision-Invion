"""Paste the unchanged blocks into a real interactive bash on a terminal and answer as a person would."""
import os, pty, re, select, struct, termios, fcntl, time
from pathlib import Path
HERE = Path(__file__).resolve().parent
ANSI = re.compile(rb"\x1b\[[0-9;?]*[A-Za-z]|\x1b[=>]")
class Term:
    def __init__(self, exports, bracketed=True):
        self.bracketed = bracketed
        self.pid, self.fd = pty.fork()
        if not self.pid:
            os.execvpe("bash", ["bash", "--noprofile", "--norc", "-i"], {"PATH": "/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin", "HOME": "/root", "TERM": "xterm", "LC_ALL": "C.UTF-8", "PS1": "$ "})
        fcntl.ioctl(self.fd, termios.TIOCSWINSZ, struct.pack("HHHH", 50, 400, 0, 0))
        self.paste((HERE / "t0.bash").read_text() + "".join(f"export {k}='{v}'\n" for k, v in exports.items()) + "echo T0''_READY\n")
        self.until(rb"^T0_READY", 30)
    def paste(self, text):
        raw = text.encode()
        if self.bracketed: raw = b"\x1b[200~" + raw.rstrip(b"\n") + b"\x1b[201~\r"
        else: raw = raw.replace(b"\n", b"\r")
        for i in range(0, len(raw), 512):
            sent = raw[i:i + 512]
            while sent:
                if select.select([self.fd], [], [], 0)[0]: self.take()
                sent = sent[os.write(self.fd, sent):]
    buf = b""
    def broken(self, command, how="return 1"): self.paste(f"{command}() {{ {how}; }}\n")
    def again(self): self.paste((HERE / "t0.bash").read_text())
    def mended(self, command): self.paste(f"unset -f {command}\n")
    def take(self): self.buf += os.read(self.fd, 65536)
    def clean(self): return ANSI.sub(b"", self.buf).replace(b"\r\n", b"\n").replace(b"\r", b"\n")
    def until(self, pattern, limit):
        end = time.monotonic() + limit
        while not (m := re.search(pattern, self.clean(), re.M)):
            if time.monotonic() > end: raise SystemExit("TIMEOUT\n" + self.clean().decode("utf8", "replace")[-6000:])
            if select.select([self.fd], [], [], 1)[0]: self.take()
        return m
    def run(self, name, answer=True, limit=150, **values):
        text = (HERE / name).read_text()
        for key, value in values.items():
            text, n = re.subn(rf"^{key}='<[^']*>'", lambda m: f"{key}='{value}'", text, flags=re.M); assert n == 1, (name, key, n)
        assert not re.search(r"='<[^']*>'", text), "blank left in " + name
        self.buf = b""; self.paste(text)
        ask = "번호 (\\d{4}): ".encode(); done = "^종료 코드 (\\d+)$".encode()
        m = self.until(ask + b"|" + done, limit)
        if m[1]:
            target = re.findall(r"^  대상: (.*)$", self.clean().decode(), re.M)[-1]
            os.write(self.fd, (f"{target} {m[1].decode()}" if answer else "no").encode() + b"\r")
            m = self.until(done, limit)
        lines = self.clean().decode("utf8", "replace").split("\n")
        said = [x for x in lines if re.match(r"(중단: |  아직 안 됨|[A-Z0-9]+_[A-Z0-9_]+\b|  어느 것이|  (pc2|pc5|saintvision|/etc))", x)]
        return int(m[m.lastindex]), "\n".join(said)
def expect(what, result, code, *words):
    rc, text = result
    assert rc == code and all(re.search(w, text, re.M) for w in words), (what, rc, text)
    print("PASS", what, flush=True)
