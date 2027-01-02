"""Paste the field blocks as their own text into real terminals. Disposable GitHub machines only."""
import fcntl, os, pty, re, select, struct, subprocess, sys, termios, time
from pathlib import Path
assert os.environ.get("RUNNER_ENVIRONMENT") == "github-hosted"
HERE = Path(__file__).resolve().parent
B = {p.stem[3:]: p.read_text("utf-8") for p in (HERE / "founding_blocks").glob("NB-*.bash")}


def text(name, **values):
    """Only the blanks are filled. EXTRA=None is the documented empty list. --name stands for the blank after that option."""
    body = B[name]
    for key, value in values.items():
        if value is None: body, n = re.subn(rf"(?m)^{key}=\('<[^']*>'\)$", key + "=()", body)
        else:
            head = rf"{key} " if key.startswith("--") else rf"(?<![A-Za-z_]){key}="
            body, n = re.subn(head + r"'(?:<[^']*>|/opt/saintvision/venv/bin/python)'", lambda m: m[0].split("'")[0] + "'" + str(value) + "'", body)
        assert n == 1, (name, key, n)
    assert not re.search(r"='<[^']*>'|\('<[^']*>'\)| '<[^']*>'", body), (name, "blank left")
    return body


class Shell:
    def __init__(self, *argv):
        self.pid, self.fd = pty.fork()
        if not self.pid:
            for key in list(os.environ):
                if key.startswith(("GITHUB", "RUNNER", "ACTIONS", "INV_", "PG", "PITR", "SSH_", "PYTHONPATH")): del os.environ[key]
            os.environ.update(TERM="xterm", LC_ALL="C.UTF-8", HISTFILE="/dev/null")
            os.execvp(argv[0], argv)
        fcntl.ioctl(self.fd, termios.TIOCSWINSZ, struct.pack("HHHH", 40, 200, 0, 0))
        self.n = 0; time.sleep(1)
        self.paste("PS1='$ '; bind 'set enable-bracketed-paste on'"); self.paste(B["T0"])

    def close(self):
        os.close(self.fd); os.waitpid(self.pid, 0)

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


