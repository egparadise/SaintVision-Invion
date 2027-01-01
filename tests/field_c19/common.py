"""Paste helpers shared by the field block checks. Synthetic values on a disposable runner only."""
import os
from pathlib import Path
import re
import subprocess

from terminal import BLOCKS, SLOT, Terminal, block, note  # noqa: F401

REPO = Path(os.environ["GITHUB_WORKSPACE"])
PRIVATE = Path("/root/field-private")


def run(*args, **kw):
    return subprocess.run(args, check=True, capture_output=True, stdin=subprocess.DEVNULL, timeout=120, **kw).stdout.decode().strip()


def fill(name, values, action=None):
    """ACTION is an argument list; the operator replaces the whole quoted blank."""
    text = BLOCKS[name]["text"]
    if action is None:
        return block(name, values)
    blank = "'<--check 또는 적용 인자>'"
    assert text.count(blank) == 1
    text, used = text.replace(blank, " ".join("'" + a + "'" for a in action)), set()

    def put(match):
        used.add(match[1])
        return "'" + str(values[match[1]]) + "'"
    text = SLOT.sub(put, text)
    assert used == set(values), used ^ set(values)
    return text


class Site(Terminal):
    def __init__(self, pc3=False, hide=()):
        super().__init__(hide=hide)
        self.helper("NB-T0")
        if pc3:
            PRIVATE.mkdir(mode=0o700, exist_ok=True)
            import sys
            self.helper("NB-T1", {"후보 저장소 폴더": REPO, "최종 승인 SHA 40자": run("git", "-c", "safe.directory=*", "-C", str(REPO), "rev-parse", "HEAD"),
                                  "비공개 작업 폴더": PRIVATE}) if sys.executable == "/opt/saintvision/venv/bin/python" else self.setup(sys.executable)

    def setup(self, python):
        sha = run("git", "-c", "safe.directory=*", "-C", str(REPO), "rev-parse", "HEAD")
        code, out, _ = self.paste(f"export REPO='{REPO}' PYTHON_BIN='{python}' APPROVED_SHA='{sha}' PRIVATE='{PRIVATE}'; ready REPO PYTHON_BIN APPROVED_SHA PRIVATE")
        assert code == 0 and "중단" not in out, out

    def ok(self, name, values=(), wanted="", action=None, **kw):
        code, out, _ = self.paste(fill(name, dict(values), action), **kw)
        if code or wanted not in out:
            note("FAIL", name, code, re.sub(r"[0-9a-f]{32,}", "<hex>", out)[-900:])
            raise AssertionError(name)
        note("OK", name, *([" ".join(action)[:8]] if action else []))
        return out

    def no(self, label, name, values=(), wanted="", code=None, action=None, **kw):
        got, out, _ = self.paste(fill(name, dict(values), action), **kw)
        if not got or wanted not in out or (code is not None and got != code):
            note("FAIL", name, label, got, re.sub(r"[0-9a-f]{32,}", "<hex>", out)[-900:])
            raise AssertionError((name, label))
        note("REFUSED", name, label, got)
        return out
