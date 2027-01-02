"""A root window of its own: an interactive bash on a real terminal, into which a block is pasted as on the site."""
import os, pty, re, select, signal, subprocess, sys, time
HERE = os.path.dirname(os.path.abspath(__file__))


class Window:
    def __init__(self, values, user=None):
        self.main, side = pty.openpty()
        argv = ["bash", "--noprofile", "--norc", "-i"]
        if user: argv = ["setpriv", "--reuid", user, "--regid", user, "--clear-groups", *argv]
        self.child = subprocess.Popen(argv, stdin=side, stdout=side, stderr=side, start_new_session=True, env={"PATH": "/usr/sbin:/usr/bin:/sbin:/bin", "HOME": "/root", "TERM": "xterm", "LC_ALL": "C.UTF-8"},
                                      preexec_fn=lambda: __import__("fcntl").ioctl(0, __import__("termios").TIOCSCTTY, 0))
        os.close(side); self.all = ""
        self.send(open(HERE + "/t0.sh", encoding="utf8").read())
        self.send("".join(f"export {k}='{v}'\n" for k, v in values.items()) + "echo window-is-re''ady\n"); self.until("window-is-ready", 60)

    def read(self, wait=0.05):
        out = ""
        while select.select([self.main], [], [], wait)[0]:
            try: data = os.read(self.main, 65536)
            except OSError: break
            if not data: break
            out += data.decode("utf8", "replace"); wait = 0
        self.all += out; return out

    def send(self, text):
        raw = text.encode()
        for i in range(0, len(raw), 512): os.write(self.main, raw[i:i + 512]); self.read(0.01)

    def until(self, pattern, limit, start=0):
        end = time.monotonic() + limit
        while time.monotonic() < end:
            self.read(0.3); found = re.search(pattern, self.all[start:])
            if found: return found
        raise SystemExit("NO ANSWER " + pattern + "\n" + self.all[-1500:])

    def paste(self, block, changes=(), sure=None, limit=300):
        """The screen after the block, and its exit code. sure: what the person types, given the number shown."""
        for old, new in changes:
            assert block.count(old) == 1, old
            block = block.replace(old, new)
        at = len(self.all); self.send(block + "\n")
        if sure is not None:
            n = self.until(r"번호 (\d{4}): ", limit, at)[1]; time.sleep(0.3); self.send(sure.replace("#", n) + "\n")
        code = self.until(r"종료 코드 (\d+)", limit, at); self.read(0.5)
        return int(code[1]), self.all[at:]

    def close(self):
        os.close(self.main)
        try: os.killpg(self.child.pid, signal.SIGKILL)
        except ProcessLookupError: pass
        self.child.wait()


def tail(seen):
    text = seen[1] if isinstance(seen, tuple) and len(seen) == 2 and isinstance(seen[1], str) else str(seen)
    text = re.sub(r"\x1b\[[0-9;?]*[A-Za-z]", "", text).replace("\r", "")
    return "\n".join(text.split("\n")[-9:])[-900:]


class Checks:
    ok = bad = 0

    def __call__(self, name, passed, seen=""):
        if passed: self.ok += 1; print("ok  ", name, flush=True)
        else: self.bad += 1; print("FAIL", name, "|", tail(seen), flush=True)

    def done(self, label): print("RESULT", label, f"ok={self.ok} bad={self.bad}"); sys.exit(bool(self.bad))
