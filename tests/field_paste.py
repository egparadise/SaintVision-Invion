"""The field blocks as their own text, pasted into a real root terminal. Only the blanks are filled. Disposable machine only."""
import hashlib
import json
import os
from pathlib import Path
import re
import shlex
import shutil
import subprocess as sp
import sys

import pexpect

from install_departure import say
from node_transition_approval import digest

HERE = Path(__file__).resolve().parent
TEXT = json.loads((HERE / "field_blocks.json").read_text("utf8"))
PINS = {"237a": "b1d5f78d", "237c": "91d21b77", "237d": "0807ca27", "T4": "abfb1567", "227": "cbe12361"}
assert all(hashlib.sha256(TEXT[n].encode()).hexdigest().startswith(v) for n, v in PINS.items())
PROMPTS = ("Installation user: ", "Installation password: ")
OPT, ETC, NORMAL = Path("/opt/saintvision"), Path("/etc/saintvision"), Path("/opt/saintvision/normal")
# The field has its own environment there. Here the job's Python stands behind the same path.
PYTHON = OPT / "venv/bin/python"


def ready():
    assert os.environ["RUNNER_ENVIRONMENT"] == "github-hosted" and os.geteuid() == 0
    if not PYTHON.exists():
        PYTHON.parent.mkdir(parents=True, exist_ok=True)
        PYTHON.write_text('#!/bin/sh\nexec ' + sys.executable + ' "$@"\n')
        PYTHON.chmod(0o755)


def filled(text, **blanks):
    for name, value in blanks.items():
        text, count = re.subn(r"(?<![A-Za-z_])" + name + r"='<[^'\n]*>'", lambda _: name + "=" + shlex.quote(str(value)), text)
        assert count == 1, name
    assert not re.search(r"='<[^'\n]*>'", text), "an unfilled blank"
    return text


def paste(parts, answers=(), limit=180, inside=None):
    """Returns the exit code the block itself prints, and everything on the screen."""
    ready()
    env = {"PATH": "/usr/bin:/bin:/usr/sbin:/sbin", "HOME": "/root", "LANG": "C.UTF-8", "LC_ALL": "C.UTF-8", "TERM": "dumb", "PS1": "", "PS2": "", "HISTFILE": "/dev/null"}
    words = ["/bin/bash", "--noprofile", "--norc", "-i"]
    if inside:      # a root terminal on the other machine
        words = ["/usr/bin/docker", "exec", "-it", *[w for k, v in env.items() for w in ("-e", k + "=" + v)], "-w", "/root", inside, "/bin/bash", "-c", "stty -echo; export PS1= PS2=; exec " + " ".join(words)]      # no echo, as on the terminal above
    shell = pexpect.spawn(words[0], words[1:], encoding="utf8", timeout=limit, echo=False, env=env, cwd="/root")
    try:
        shell.sendline("bind 'set enable-bracketed-paste off' 2>/dev/null; echo REA''DY")
        shell.expect("READY")
        for text in parts[:-1]:
            for line in text.split("\n"):
                shell.sendline(line)
        shell.sendline("echo SE''T")
        shell.expect("SET\r")
        seen = shell.before
        assert "중단" not in seen, seen[-800:]
        for line in parts[-1].split("\n"):
            shell.sendline(line)
        for prompt, answer in answers:
            shell.expect(prompt)
            shell.sendline(answer)
        shell.expect(r"종료 코드 (\d+)")
        text = (shell.before + shell.after).replace("\r", "")
        return int(shell.match[1]), text
    finally:
        shell.close(force=True)


def node_terminal(node, root):
    return [TEXT["T0"], filled(TEXT["T4"], THIS_NODE=node, PY=PYTHON, LAN=NORMAL / "deploy/lan", ROOT=root, NORMAL=NORMAL, PRIVATE="/root")]


def caches():
    return sorted(str(p.relative_to(NORMAL)) for p in NORMAL.rglob("__pycache__"))


CHECKER = "/root/pc2_code_check.py"


def pc2_list():
    """Ubuntu 26.04 with this machine's own repo and normal folders, read only. Returns the list NB-227 later compares with."""
    if not sp.run(["docker", "ps", "-q", "-f", "name=^pc2$"], capture_output=True, text=True, check=True).stdout.strip():
        sp.run(["docker", "run", "-d", "--name", "pc2", "--network", "none", "-v", f"{OPT}/repo:{OPT}/repo:ro", "-v", f"{NORMAL}:{NORMAL}:ro",
                "pc2:trial", "sleep", "infinity"], check=True, stdout=sp.DEVNULL)
    done = sp.run(["docker", "exec", "pc2", "/usr/bin/python3", "-ISB", CHECKER, "inventory", "trialuser"], capture_output=True, text=True)
    found = re.fullmatch("INVENTORY_ONLY ([0-9a-f]{64})\n", done.stdout)
    assert found, done.stdout + done.stderr[-600:]
    return found[1]


def pc2_check(known):
    """NB-227."""
    terminal = [TEXT["T0"], filled(TEXT["T1"], REPO=OPT / "repo", APPROVED_SHA="0" * 40, PRIVATE="/root")]
    return paste([*terminal, filled(TEXT["227"], T=CHECKER, CHECK=known, OPERATOR="trialuser")], inside="pc2")


def permit_files(batch, more):
    """What the handover puts on this PC for the closing."""
    at = lambda key: Path(more[more.index(key) + 1])
    folder = ETC / "s14-files" / batch / "finalize"
    folder.mkdir(parents=True, exist_ok=True, mode=0o700)
    for name, key in (("commit-receipt.json", "--commit-receipt"), ("permit.json", "--first-release"), ("permit.sig", "--first-release-signature")):
        (folder / name).write_bytes(at(key).read_bytes())
        (folder / name).chmod(0o600)


def resume(linux, cycle, slot, step, more=()):
    """NB-237a."""
    from cut_stop_trial import place
    place(linux, cycle)
    node, batch = linux.ids[slot], digest((cycle.bundle / "batch.json").read_bytes())
    if step == "finalize":
        permit_files(batch, more)
    terminal = node_terminal(node, cycle.workers[node])
    for path in NORMAL.rglob("__pycache__"):        # the package as NB-250 places it: the one copied here was used before
        shutil.rmtree(path)
    assert not caches()
    known = pc2_list()
    for name, value in (("another renewal", "0" * 64),):
        code, text = paste([*terminal, filled(TEXT["237a"], STEP=step, BATCH=value)])
        assert code == 2 and "묶음이 다릅니다" in text and "RESUMED" not in text, (name, code, text[-600:])
    code, text = paste([*terminal, filled(TEXT["237a"], STEP=step, BATCH=batch)])
    assert code == 0 and re.search("(?m)^RESUMED " + step + "$", text), (code, text[-900:])
    say("BLOCK NB-237a", step, slot, "exit", code, "cache folders it left", *caches())
    assert not caches(), "NB-227 would stop on PC2 after this block"
    code, text = pc2_check(known)
    assert code == 0 and re.search(r"(?m)^PC2_FILES_MATCH [0-9.]+ seconds$", text), (code, text[-900:])
    say("BLOCK NB-227 after NB-237a", step, slot, "exit", code)
    # the same program started without the new line: NB-227 has to see what it leaves
    sp.run([str(PYTHON), str(NORMAL / "deploy/lan/worker_leaf_rotation.py"), "--help"], stdout=sp.DEVNULL, stderr=sp.DEVNULL, cwd="/",
           env={"PATH": "/usr/bin:/bin"})
    assert caches()
    code, text = pc2_check(known)
    assert code and "external inventory mismatch" in text and "PC2_FILES_MATCH" not in text, (code, text[-900:])
    say("BLOCK NB-227 stops on", *caches())
    for path in NORMAL.rglob("__pycache__"):
        shutil.rmtree(path)
    assert pc2_list() == known


def resume_refused(linux, cycle, slot, why, more):
    node, batch = linux.ids[slot], digest((cycle.bundle / "batch.json").read_bytes())
    permit_files(batch, more)
    code, text = paste([*node_terminal(node, cycle.workers[node]), filled(TEXT["237a"], STEP="finalize", BATCH=batch)])
    assert code and why in text and "RESUMED" not in text, (code, text[-600:])
    say("BLOCK NB-237a refused", slot, why)


def allowed(batch, slot, owner):
    """NB-237c. The owner types the login at the terminal."""
    user, password = owner.splitlines()
    terminal = [TEXT["T0"], filled(TEXT["T1"], REPO=OPT / "repo", APPROVED_SHA="0" * 40, PRIVATE="/root")]
    code, text = paste([*terminal, filled(TEXT["237c"], BATCH=batch, SLOT=slot)], answers=[(PROMPTS[0], user), (PROMPTS[1], password)])
    found = re.search(r"(?m)^CUT_STOP_ALLOWED .*$", text)
    assert code == 0 and found and (password == "none" or password not in text), (code, re.sub(re.escape(password), "#", text)[-600:])
    say("BLOCK NB-237c", slot, "exit", code)
    return found[0]


def stop(linux, cycle, slot, line, more, want=0):
    """NB-237d."""
    node, batch = linux.ids[slot], digest((cycle.bundle / "batch.json").read_bytes())
    permit_files(batch, more)
    code, text = paste([*node_terminal(node, cycle.workers[node]), filled(TEXT["237d"], SLOT=slot, BATCH=batch, LINE=line)])
    assert code == want and bool(re.search("(?m)^CUT_STOPPED " + slot, text)) is (want == 0), (code, text[-900:])
    say("BLOCK NB-237d", slot, "exit", code)
