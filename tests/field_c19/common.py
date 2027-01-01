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
    def __init__(self, pc3=False, hide=()):
        super().__init__(hide=hide)
        self.helper("NB-T0")
        if pc3:
            PRIVATE.mkdir(mode=0o700, exist_ok=True)
            self.helper("NB-T1", {"후보 저장소 폴더": REPO, "최종 승인 SHA 40자": SHA, "비공개 작업 폴더": PRIVATE})

    def ok(self, name, values=(), wanted="", **kw):
        code, out, _ = self.paste(block(name, values), **kw)
        if code or wanted not in out:
            note("FAIL", name, code, re.sub(r"[0-9a-f]{32,}", "<hex>", out)[-900:])
            raise AssertionError(name)
        note("OK", name)
        return out

    def no(self, label, name, values=(), wanted="", code=None, **kw):
        got, out, _ = self.paste(block(name, values), **kw)
        if not got or wanted not in out or (code is not None and got != code):
            note("FAIL", name, label, got, re.sub(r"[0-9a-f]{32,}", "<hex>", out)[-900:])
            raise AssertionError((name, label))
        note("REFUSED", name, label, got)
        return out
