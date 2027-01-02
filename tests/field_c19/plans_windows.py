"""NB-221b on Windows PowerShell 5.1 with a synthetic profile."""
from datetime import datetime, timedelta, timezone
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
from uuid import uuid4

BLOCK = json.loads(Path(__file__).with_name("blocks.json").read_text(encoding="utf-8"))["blocks"]["NB-221b"]["text"]
ISSUE, TEMP = Path(os.environ["USERPROFILE"]) / "SaintVisionIssuance", Path(os.environ["RUNNER_TEMP"])
assert os.environ["GITHUB_ACTIONS"] == "true" and not ISSUE.exists()
os.environ.pop("PSModulePath", None)  # the job shell is PowerShell 7


def paste(label, good, words, operation, sha, before):
    text = BLOCK
    for old, new in {"앞 계획의 작업 번호": operation, "앞 plan.json의 SHA-256 64자": sha, "PC2에서 나온 PLAN_ARCHIVED 줄 전체": before}.items():
        assert text.count("'<" + old + ">'") == 1, old
        text = text.replace("'<" + old + ">'", "'" + new + "'")
    script = TEMP / "b.ps1"
    script.write_text("[Console]::OutputEncoding = [Text.Encoding]::UTF8\n" + text, encoding="utf-8-sig")
    done = subprocess.run(["powershell.exe", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(script)], capture_output=True, stdin=subprocess.DEVNULL, timeout=120)
    out = (done.stdout + done.stderr).decode("utf-8", "replace").replace("\r\n", "")
    print("OK" if good else "REFUSED", "NB-221b", label, done.returncode, flush=True)
    assert (done.returncode == 0) == good and words in out, out[-900:]


def tree(folder):
    return {p.name: p.read_bytes() for p in folder.iterdir()}


def delivered(operation, hours):
    raw = json.dumps(dict(expires=(datetime.now(timezone.utc) + timedelta(hours=hours)).strftime("%Y-%m-%dT%H:%M:%SZ"), operation=operation), separators=(",", ":")).encode()
    folder = ISSUE / "handover/plan-full"
    folder.mkdir(parents=True)
    for name, data in {"plan.json": raw, "operator.sig": b"s", "owner.sig": b"o"}.items():
        (folder / name).write_bytes(data)
    return hashlib.sha256(raw).hexdigest()


def main():
    source, live, old = ISSUE / "handover/plan-full", str(uuid4()), str(uuid4())
    line = lambda op, sha: f"PLAN_ARCHIVED {op} {sha} node2"
    sha = delivered(live, 1)
    paste("a plan that is still good", False, "아직 쓸 수 있는 계획", live, sha, line(live, sha))
    shutil.rmtree(source)
    sha = delivered(old, -1)
    before, home = tree(source), ISSUE / "founding-plans" / old
    paste("PC2 not done", False, "PC2까지", old, sha, line(live, sha))
    paste("another hash", False, "앞 계획과 다릅니다", old, "0" * 64, line(old, "0" * 64))
    carrier = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(600)", "sv_round"])
    try:
        paste("files are being carried", False, "나르는 명령이 돌고 있습니다", old, sha, line(old, sha))
    finally:
        carrier.kill()
        carrier.wait()
    assert tree(source) == before and not home.exists()
    paste("put away", True, f"PLAN_ARCHIVED {old} {sha} node5", old, sha, line(old, sha))
    kept = home / "handover/plan-full"
    assert tree(kept) == before and not source.exists()
    paste("once more", True, f"PLAN_ARCHIVED {old} {sha} node5", old, sha, line(old, sha))
    kept.rename(source)  # the power went after the list and before the move
    (source / "owner.sig").write_bytes(b"x")
    paste("a file changed in between", False, "적어 둔 해시와 다릅니다", old, sha, line(old, sha))
    (source / "owner.sig").write_bytes(b"o")
    paste("continued", True, f"PLAN_ARCHIVED {old} {sha} node5", old, sha, line(old, sha))
    assert tree(kept) == before
    delivered(live, 1)
    paste("a new plan is there already", False, "함께 있습니다", old, sha, line(old, sha))
    assert tree(kept) == before
    print("archive windows PASS")


if __name__ == "__main__":
    main()
