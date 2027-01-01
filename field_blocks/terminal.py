"""Paste operator blocks into a real interactive root bash and report the exit code it shows."""
import fcntl, json, os, pathlib, pty, re, select, struct, sys, termios, time

BLOCKS = json.loads((pathlib.Path(__file__).parent / "blocks.json").read_text(encoding="utf-8"))
failures = []
# A login terminal of the field PC: the python found first is not the permanent one, and it says so when called.
WRONG = pathlib.Path("/opt/field/wrong/python")
LOGIN_PATH = f"{WRONG.parent}:/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin"


def block(name, values=()):
    """The exact text, with only the operator's <...> values filled in."""
    text = BLOCKS[name]["text"]
    for old, new in dict(values).items():
        assert old in text, (name, old)
        text = text.replace(old, new)
    return text


def check(name, ok, output=""):
    print(("ok   " if ok else "FAIL ") + name, flush=True)
    if not ok:
        failures.append(name)
        print("\n".join("     | " + line for line in str(output).splitlines()[-25:]), flush=True)


def finish():
    print(f"{len(failures)} failed", flush=True)
    sys.exit(bool(failures))


class Terminal:
    """Nothing is inherited, as after a new login."""
    def __init__(self, **environment):
        assert os.geteuid() == 0
        env = dict(PATH=LOGIN_PATH, HOME="/root", TERM="xterm", LC_ALL="C.UTF-8", HISTFILE="/dev/null", **environment)
        self.pid, self.fd = pty.fork()
        if not self.pid:
            os.chdir("/root")
            os.execve("/bin/bash", ["bash", "--noprofile", "--norc", "-i"], env)
        fcntl.ioctl(self.fd, termios.TIOCSWINSZ, struct.pack("HHHH", 50, 200, 0, 0))
        self.turn = 0
        os.write(self.fd, b"bind 'set enable-bracketed-paste on'; PS1='[[rc=$?]] '\r")
        self.read(20)

    def read(self, limit, answer=None):
        """Until the prompt returns. answer(text) gives the reply to the question on the terminal."""
        got, end = b"", time.monotonic() + limit
        while time.monotonic() < end:
            if select.select([self.fd], [], [], .2)[0]:
                try: got += os.read(self.fd, 65536)
                except OSError: return None, got.decode("utf-8", "replace") + "\nTERMINAL CLOSED"
                continue
            text = re.sub(r"\x1b\[[0-9;?]*[a-zA-Z]", "", got.decode("utf-8", "replace")).replace("\r", "")
            if answer and (ask := re.search(r"번호 (\d{4}): $", text)):
                os.write(self.fd, (answer(ask[1]) + "\r").encode()); answer = None
                continue
            done = re.search(r"\[\[rc=(\d+)\]\] $", text)
            if done: return int(done[1]), text
        return None, text + "\nTIMEOUT"

    def paste(self, text, *, answer=None, limit=240):
        data = ("\x1b[200~" + text.rstrip("\n") + "\x1b[201~").encode()
        # The terminal echoes while it reads. Drain it, or a long paste blocks.
        while data:
            r, w, _ = select.select([self.fd], [self.fd], [], 5)
            if w: data = data[os.write(self.fd, data[:512]):]
            if r: os.read(self.fd, 65536)
        while select.select([self.fd], [], [], .3)[0]: os.read(self.fd, 65536)
        os.write(self.fd, b"\r")
        return self.read(limit, answer)

    def untouched(self):
        """The block left the command path alone and never reached the other python."""
        _, out = self.paste('printf "PATH=%s\\n" "$PATH"', limit=20)
        return f"\nPATH={LOGIN_PATH}\n" in out and not (WRONG.parent / "called").exists()

    def close(self):
        os.close(self.fd); os.waitpid(self.pid, 0)
