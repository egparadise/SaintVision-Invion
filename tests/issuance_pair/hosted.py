"""Public command extraction and module-independent fixture checks for hosted runners."""
import json
import os
from pathlib import Path
import re
import shlex
import subprocess
import sys
import time

START = time.monotonic()


def ok(label):
    print("OK", label, "elapsed", round(time.monotonic() - START, 2), flush=True)


def safe(raw):
    if isinstance(raw, str):
        raw = raw.encode()
    if re.search(rb"PRIVATE KEY|BEGIN OPENSSH|encrypted[.]key|github_pat_|gh[pousr]_[a-zA-Z0-9]{30}|://[^ /]+:[^ /]+@", raw, re.I):
        raise ValueError("output withheld")


def documented(step, answers=None, **values):
    """Execute only literal argv templates from the checked-in operator instructions."""
    lines = [shlex.split(line) for line in Path("docs/founding-prepare.md").read_text(encoding="utf-8-sig").splitlines()
             if line.startswith("python tools/founding_prepare.py ")]
    choices = [v for v in lines if v[2] == step
               and ("--local" in v) == ("local" in values)
               and ("--temporary" in v) == ("temporary" in values)]
    (template,) = choices
    argv = [str(values[x.strip("<>")]) if x.startswith("<") or x in ("P","D","E") else x for x in template]
    assert argv[:2] == ["python", "tools/founding_prepare.py"]
    ok("start " + step)
    if answers:
        import pexpect
        proc = pexpect.spawn(argv[0], argv[1:], echo=False, encoding="utf-8", timeout=90)
        for slot, value in sorted(answers.items()):
            proc.expect_exact("Confirm " + slot + " SHA256: ")
            safe(proc.before)
            proc.sendline(value)
        proc.expect(pexpect.EOF)
        out = proc.before
        proc.close()
        safe(out)
        assert proc.exitstatus == 0
    else:
        result = subprocess.run(argv, capture_output=True, timeout=420)
        safe(result.stdout + result.stderr)
        if result.returncode:
            for tag in ("ValueError","RuntimeError","FileNotFoundError","PermissionError","ModuleNotFoundError",
                        "RehearsalFailure","UndefinedTable","UndefinedFunction","InsufficientPrivilege",
                        "InvalidSignature","KeyError","TypeError","ImportError","OperationalError","OSError"):
                if tag.encode() in result.stderr:
                    ok(tag)
            if os.name=="nt":
                from node_bootstrap_windows import secure, CHECK
                for path in [values["node"],*(values["node"]).rglob("*")]:
                    if not path.exists():
                        ok("before state creation")
                        continue
                    ok("checking "+path.name)
                    try:
                        secure(path)
                    except ValueError:
                        reason=subprocess.run(["powershell.exe","-NoProfile","-NonInteractive","-Command",CHECK],
                                     env=dict(os.environ,SV_CHECK_PATH=str(path)),capture_output=True)
                        for tag in ("untrusted ACL","owner","unsupported ACL","reparse point","null ACL","local NTFS required"):
                            if tag.encode() in reason.stderr: ok(tag)
                        raise
            raise RuntimeError("documented command stopped")
        out = result.stdout.decode()
    assert "Next:" in out
    ok("finished " + step)
    if step in ("server", "node"):
        return re.search(r"Review (?:CP|node[1-5]) ([a-f0-9]{64})", out)[1]


def node(root, index, argv, local=None):
    slot = "node"+str(index)
    binary = root/(slot+".bin")
    binary.write_bytes(("disposable-"+slot).encode())
    layout = root/(slot+".argv")
    layout.write_bytes(argv)
    state = root/slot
    if os.name=="nt":
        from node_bootstrap_windows import secure
        for path in (binary,layout,local/"bootstrap.pub",local/"transfer.pub"):
            secure(path)
        ok("Windows node inputs ACL verified")
    pin = documented("node", slot=slot, ip="192.0.2."+str(index), argv=layout, port=18443, binary=binary,
                     node=state, **({"local":local} if local else {}))
    secret = state/"node-key.pem"
    if os.name == "nt":
        from node_bootstrap_windows import secure
        secure(secret)
    else:
        assert secret.stat().st_uid == 0 and secret.stat().st_mode & 0o077 == 0
    files = {p.name:p.read_bytes().decode() for p in (state/"public").iterdir() if p.name != "signer.pub"}
    for value in files.values():
        safe(value)
    return files, pin
