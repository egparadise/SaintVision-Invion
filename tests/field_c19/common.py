"""Paste helpers shared by the field block checks. Synthetic values on a disposable runner only."""
import os
from pathlib import Path
import re
import subprocess

from terminal import BLOCKS, SLOT, Terminal, block, note  # noqa: F401

REPO = Path("/opt/saintvision/repo")
PY = "/opt/saintvision/venv/bin/python"
PRIVATE = Path("/root/field-private")


def run(*args, **kw):
    return subprocess.run(args, check=True, capture_output=True, stdin=subprocess.DEVNULL, timeout=120, **kw).stdout.decode().strip()


SHA = run("git", "-C", str(REPO), "rev-parse", "HEAD")


class Site(Terminal):
    def __init__(self, pc3=False, hide=(), login=False, user=None):
        super().__init__(hide=hide, user=user)
        self.login = login
        self.helper("NB-T0")
        if pc3:
            private = PRIVATE if pc3 is True else pc3
            user or private.mkdir(mode=0o700, exist_ok=True)
            self.helper("NB-T1", {"후보 저장소 폴더": REPO, "최종 승인 SHA 40자": SHA, "비공개 작업 폴더": private})

    def paste(self, text, *args, **kw):
        """The lines about the login server's keys need a pinned login server: tests without one leave them out and say so."""
        if not self.login:
            text = re.sub(r"(?m)^.*# 로그인 공개키$\n", "", text)
        return super().paste(text, *args, **kw)

    def ok(self, name, values=(), wanted="", bare=(), **kw):
        code, out, _ = self.paste(block(name, values, bare=bare), **kw)
        if code or wanted not in out:
            note("FAIL", name, code, re.sub(r"[0-9a-f]{32,}", "<hex>", out)[-900:])
            raise AssertionError(name)
        note("OK", name)
        return out

    def cut(self, name, values=(), at=1, path=None, **kw):
        """The power goes at the nth placing: everything the block started is killed just before that rename.
        path: the search path a block sets for itself. Only there the copy differs from the block, by the stand-in's folder."""
        text = block(name, values)
        if path:
            assert text.count("PATH=" + path) == 1, name
            text = text.replace("PATH=" + path, "PATH=/root/cut-bin:" + path)
        shim = Path("/root/cut-bin")
        shim.mkdir(mode=0o700, exist_ok=True)
        (shim / "mv").write_text('#!/bin/sh\nn=$(( $(cat /root/cut-bin/left) - 1 )); echo $n >/root/cut-bin/left\n[ $n -gt 0 ] || kill -9 0\nexec /usr/bin/mv "$@"\n')
        (shim / "mv").chmod(0o700)
        (shim / "left").write_text(str(at))
        super().paste("PATH=/root/cut-bin:$PATH; hash -r")
        got, out, _ = self.paste(text, **kw)
        super().paste("PATH=${PATH#/root/cut-bin:}; hash -r")
        assert got == 137 and (shim / "left").read_text().strip() == "0", (name, at, got, out[-800:])
        note("CUT", name, "at placing", at)
        return out

    def no(self, label, name, values=(), wanted="", code=None, bare=(), **kw):
        got, out, _ = self.paste(block(name, values, bare=bare), **kw)
        if not got or wanted not in out or (code is not None and got != code):
            note("FAIL", name, label, got, re.sub(r"[0-9a-f]{32,}", "<hex>", out)[-900:])
            raise AssertionError((name, label))
        note("REFUSED", name, label, got)
        return out
