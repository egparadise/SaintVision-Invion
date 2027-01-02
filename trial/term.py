"""Paste the field blocks as their own text into real terminals. Disposable GitHub machines only."""
import fcntl, json, os, pty, re, select, struct, subprocess, sys, termios, time
from pathlib import Path
assert os.environ.get("RUNNER_ENVIRONMENT") == "github-hosted"
HERE = Path(__file__).resolve().parent
B = json.loads((HERE / "blocks.json").read_text("utf-8"))
bad = []


def sh(*a, ok=True, **k):
    done = subprocess.run(list(map(str, a)), capture_output=True, text=True, timeout=k.pop("timeout", 300), **k)
    assert not ok or done.returncode == 0, (a[:6], done.returncode, done.stderr[-600:])
    return done


def fill(name, **values):
    text = B[name]
    for key, value in values.items():
        text, n = re.subn(rf"(?<![A-Za-z_]){key}='<[^']*'", lambda m: f"{key}='{value}'", text, count=1)
        if not n: text, n = re.subn(rf"(?<![A-Za-z_]){key}='[^']*<[^']*'", lambda m: f"{key}='{value}'", text, count=1)
        assert n == 1, (name, key)
    return text


class Shell:
    def __init__(self, *argv):
        self.pid, self.fd = pty.fork()
        if not self.pid:
            for key in list(os.environ):
                if key.startswith(("GITHUB", "RUNNER", "ACTIONS", "INV_", "PG", "PITR", "SSH_")): del os.environ[key]
            os.environ.update(TERM="xterm", LC_ALL="C.UTF-8", HISTFILE="/dev/null")
            os.execvp(argv[0], argv)
        fcntl.ioctl(self.fd, termios.TIOCSWINSZ, struct.pack("HHHH", 40, 200, 0, 0))
        self.n = 0; time.sleep(1)
        self.paste("PS1='$ '; bind 'set enable-bracketed-paste on'"); self.paste(B["T0"])

    def paste(self, text, answers=(), limit=180, during=None, ask=None):
        """answers: each is typed at the next question; %N stands for the number on the screen."""
        self.n += 1; mark = f"END{self.n}"
        data = ("\x1b[200~" + text.rstrip("\n") + "\x1b[201~\r").encode()
        got, pos, end, left, sent = b"", 0, time.time() + limit, list(answers), False
        while time.time() < end:
            r, w, _ = select.select([self.fd], [self.fd] if data else [], [], .2)
            if w: data = data[os.write(self.fd, data[:512]):]
            if r:
                try: got += os.read(self.fd, 65536)
                except OSError: return None, "SHELL CLOSED"
            if during and not data and during(): during = None
            if not data and not r and not sent:
                over = re.search("종료 코드 \\d+[\r\n](?!.*번호 \\d{4}: $)".encode(), got[pos:]) or "종료 코드" not in text and "start ||" not in text
                q = re.search("(?:번호 (\\d{4})|않음\\)|적으세요): $".encode(), got[pos:])
                if q and left:
                    if ask: ask(); ask = None  # something happens while the question stands
                    data, pos = (left.pop(0).replace("%N", (q[1] or b"").decode()) + "\r").encode(), len(got)
                elif over: data, sent = f"printf '\\n{mark}=%s=\\n' \"$?\"\r".encode(), True
            m = re.search(rf"\n{mark}=(\d+)=".encode(), got)
            if m:
                seen = got[:m.start()].split(b"\x1b[?2004l", 1)[-1]  # only what came after Enter, never the echoed block
                out = re.sub(r"\x1b\[[0-9;?]*[a-zA-Z]", "", seen.decode("utf-8", "replace")).replace("\r", "")
                shown = re.findall(r"^종료 코드 (\d+)", out, re.M)
                return int(shown[-1]) if shown else int(m[1]), out
        return None, "TIMEOUT " + got[-900:].decode("utf-8", "replace")


def block(shell, what, text, code, mark="", absent=None, **k):
    rc, out = shell.paste(text, **k)
    fine = rc == code and mark in out and not (absent and absent in out)
    print(("ok   " if fine else "FAIL ") + what, "exit", rc, flush=True)
    if not fine:
        bad.append(what); print("  wanted", code, mark, "\n  " + "\n  ".join(out.strip().splitlines()[-14:])[-1800:], flush=True)
    return out


def check(what, ok, why=""):
    print(("ok   " if ok else "FAIL ") + what, "" if ok else str(why)[-600:], flush=True)
    if not ok: bad.append(what)


def done(name):
    print(name, "FAILED " + str(len(bad)) if bad else "DONE"); sys.exit(bool(bad))
