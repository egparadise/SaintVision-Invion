"""Paste operator shell blocks into a real interactive bash and record what happens."""
import fcntl, hashlib, json, os, pathlib, pty, re, select, shutil, struct, subprocess, sys, termios, time

class Shell:
    def __init__(self, *setup, uid=0):
        self.pid, self.fd = pty.fork()
        if not self.pid:
            os.environ.update(TERM="xterm", LC_ALL="C.UTF-8", PS1="$ ", HISTFILE="/dev/null", HOME="/root")
            for k in list(os.environ):
                if k.startswith(("GITHUB", "RUNNER", "ACTIONS", "INV_", "PG")): del os.environ[k]
            if uid: os.setgroups([]); os.setgid(uid); os.environ.update(HOME="/tmp", GIT_CONFIG_COUNT="1", GIT_CONFIG_KEY_0="safe.directory", GIT_CONFIG_VALUE_0="*"); os.setuid(uid)
            os.execv("/bin/bash", ["bash", "--noprofile", "--norc", "-i"])
        fcntl.ioctl(self.fd, termios.TIOCSWINSZ, struct.pack("HHHH", 40, 160, 0, 0))
        self.n = 0
        self.paste("bind 'set enable-bracketed-paste on'; umask 022")
        for s in setup: self.paste(fill(s))

    def paste(self, text, answer=None, limit=100, raw=False, early=""):
        """The number shown by the question is added to the answer unless raw; early is typed while the block already runs, a second before the question.
        Returns (code printed by the block or by the shell, output after the pasted text)."""
        self.n += 1; mark = f"END{self.n}"
        if early: text, n = re.subn(r"(?m)^((?:PGSERVICE=\S+ )?sure ')", r"sleep 1; \1", text); assert n == 1
        data = ("\x1b[200~" + text.rstrip("\n") + "\x1b[201~\r").encode()
        tail = f"printf '\\n{mark}=%s=\\n' \"$?\"\r".encode()
        answers = [answer] if isinstance(answer, str) else list(answer or []); pos = 0
        got, end, state = b"", time.time() + limit, "answer" if answers else "mark"
        if early: after, state = state, "early"
        while time.time() < end:
            r, w, _ = select.select([self.fd], [self.fd] if data else [], [], 0.2)
            if w: data = data[os.write(self.fd, data[:512]):]
            if r:
                try: got += os.read(self.fd, 65536)
                except OSError: return None, "SHELL CLOSED"
            if not data and not r:
                if state == "early":
                    if b"\x1b[?2004l" in got: data, state = early.encode(), after  # the shell stopped reading; the block runs
                elif state == "answer":
                    q = re.search(r"(?:번호 (\d{4}):|TYPE) $".encode(), got[pos:])
                    if b"synthetic-registration-start" in got[pos:]:
                        os.write(self.fd, bytes([3]) if answers.pop(0)=="interrupt" else b"yes"+bytes([13]))
                        time.sleep(.6)
                        state="mark"
                        continue
                    if q:
                        self.code = q[1].decode() if q[1] else None
                        data, pos = (answers.pop(0) + (f" {self.code}" if q[1] and not raw else "") + "\r").encode(), len(got); state = "answer" if answers else "mark"
                    elif re.search(r"\n종료 코드 \d+".encode(), got): state = "mark"
                elif state == "mark": data, state = tail, "done"
            m = re.search(rf"\n{mark}=(\d+)=".encode(), got)
            if m:
                out = re.sub(r"\x1b\[[0-9;?]*[a-zA-Z]", "", got[:m.start()].decode("utf-8", "replace")).replace("\r", "")
                e = re.findall(r"종료 코드 (\d+)", out)
                self.actual_rc=int(m[1]); return int(e[-1]) if e else int(m[1]), out.split("\n)\n")[-1] if "\n)\n" in out else out
        return None, "TIMEOUT " + got[-400:].decode("utf-8", "replace")


