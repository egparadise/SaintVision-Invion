"""Paste the site blocks, unchanged, into a real interactive bash and answer its questions."""
from contextlib import contextmanager
import fcntl
import hashlib
import json
import os
from pathlib import Path
import pty
import re
import select
import signal
import struct
import termios
import time
import traceback

SLOT = re.compile(r"'<([^'<>]+)>'")
NUMBER = re.compile(r"번호 (\d{4}): $")
SECRET = "DSN(화면에 나오지 않음): "
PAPER = re.compile(r"같으면 ([A-Z]+) 를 적으세요: $")
CONFIRM = "확인 코드를 적으세요: "
MOVED = "PC3 화면에 나온 해시를 적으세요: "
STEPS = Path("/var/tmp/field-steps")


class Terminal:
    def __init__(self, cwd="/", env=None, hide=()):
        self.hide = [h for h in hide if h]
        self.pid, self.fd = pty.fork()
        if not self.pid:
            keep = {k: os.environ[k] for k in ("PATH", "HOME") if k in os.environ}
            # The operator's PATH has no permanent Python; a block must name it or set it itself.
            keep["PATH"] = ":".join(p for p in keep["PATH"].split(":") if not p.startswith("/opt/saintvision"))
            keep.update(TERM="xterm", LC_ALL="C.UTF-8", PS1="$ ", HISTFILE="/dev/null", PAGER="cat", **(env or {}))
            os.chdir(cwd)
            os.execve("/bin/bash", ["bash", "--noprofile", "--norc", "-i"], keep)
        fcntl.ioctl(self.fd, termios.TIOCSWINSZ, struct.pack("HHHH", 50, 200, 0, 0))
        self.closed = False
        self._run(None, 20)
        self._run("umask 022", 20)

    def _run(self, text, limit, target=None, dsn=None, answer=None, confirm=None, moved=None, paper=None, terminal_answer=None):
        """text=None waits for the first prompt."""
        data = b"\x1b[200~" + text.rstrip("\n").encode() + b"\x1b[201~\r" if text is not None else b""
        got, start, asked, questions = b"", 0 if text is None else None, 0, 0
        end = time.monotonic() + limit
        while time.monotonic() < end:
            r, w, _ = select.select([self.fd], [self.fd] if data else [], [], 0.2)
            if w:
                data = data[os.write(self.fd, data[:512]):]
            if r:
                try:
                    chunk = os.read(self.fd, 65536)
                except OSError:
                    chunk = b""
                if not chunk:
                    self.closed = True
                    _, status = os.waitpid(self.pid, 0)
                    return os.waitstatus_to_exitcode(status), self._clean(got[start or 0:]), questions
                got += chunk
                continue
            if data:
                continue
            if start is None:
                if (m := got.find(b"\x1b[?2004l")) >= 0:
                    start = asked = m
                continue
            # The shell reads a new command only after the whole paste finished.
            if b"\x1b[?2004h" in got[start:]:
                return None, self._clean(got[start:got.index(b"\x1b[?2004h", start)]), questions
            tail = got[asked:].decode("utf-8", "replace")
            if terminal_answer is not None and NUMBER.search(tail):
                assert not questions and not answer and target is None
                data=(terminal_answer(tail)+"\r").encode()
                asked, questions = len(got), questions+1
            elif m := NUMBER.search(tail):
                assert target is not None or answer is not None, "unexpected question: " + self._clean(tail.encode())
                data = ((answer(m[1]) if answer else f"{target} {m[1]}") + "\r").encode()
                asked, questions = len(got), questions + 1
            elif m := PAPER.search(tail):
                assert paper is not None, "unexpected paper question"
                data = (paper(m[1]) + "\r").encode()
                asked, questions = len(got), questions + 1
            elif tail.endswith("FROZEN_74_BACKUP_VERIFIED 입력: "):
                assert confirm is not None
                data=(confirm+"\r").encode()
                asked,questions=len(got),questions+1
            elif tail.endswith(SECRET):
                assert dsn is not None, "unexpected secret question"
                data = (dsn + "\r").encode()
                asked, questions = len(got), questions + 1
            elif tail.endswith(MOVED):
                assert moved is not None, "unexpected result question"
                data = (moved() + "\r").encode()
                asked, questions = len(got), questions + 1
            elif tail.endswith(CONFIRM):
                assert confirm is not None, "unexpected confirmation"
                shown = re.findall(rb"\xed\x99\x95\xec\x9d\xb8 \xec\xbd\x94\xeb\x93\x9c: ([0-9a-f]{8})", got)[-1].decode()
                data = (confirm(shown) + "\r").encode()
                asked, questions = len(got), questions + 1
        os.kill(self.pid, signal.SIGKILL)
        raise TimeoutError("no answer from the block: " + self._clean(got[start or 0:])[-800:])

    def _clean(self, raw):
        text = re.sub(r"\x1b\[[0-9;?]*[a-zA-Z]", "", raw.decode("utf-8", "replace")).replace("\r", "")
        for h in self.hide:
            assert h not in text, "a secret reached the screen"
        return text.strip()

    def paste(self, text, *, target=None, dsn=None, answer=None, confirm=None, moved=None, paper=None, limit=120, terminal_answer=None):
        """Return the exit status as the operator sees it, the output and the number of questions."""
        code, out, questions = self._run(text, limit, target, dsn, answer, confirm, moved, paper, terminal_answer)
        if code is None:
            _, shown, _ = self._run("printf 'STATUS=%s\\n' \"$?\"", 20)
            code = int(re.search(r"STATUS=(\d+)", shown)[1])
        return code, out, questions

    def helper(self, name, values=(), wanted=None):
        """Definitions stay in this shell; the status must be zero."""
        code, out, _ = self.paste(block(name, values))
        assert code == 0 and (wanted is None or wanted in out), (name, code, out)
        return out

    def close(self):
        if not self.closed:
            self.closed = True
            os.kill(self.pid, signal.SIGKILL)
            os.waitpid(self.pid, 0)
        os.close(self.fd)

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.close()
