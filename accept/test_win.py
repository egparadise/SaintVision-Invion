"""NB-401 and NB-405 pasted into a real Windows PowerShell 5.1 window of an ordinary account. Disposable GitHub machine only."""
import os, re, subprocess as sp, sys, time
from pathlib import Path
from winwindow import Window
assert os.environ["RUNNER_ENVIRONMENT"] == "github-hosted"
HERE = Path(__file__).resolve().parent; B = {n: (HERE / f"founding_blocks/NB-{n}.ps1").read_text("utf-8") for n in (401, 405)}; ROOT = Path("D:/SaintVision-Private-Evidence-825de23c"); T = Path(os.environ["USERPROFILE"]); count = 0
def ps(text): r = sp.run(["powershell.exe", "-NoProfile", "-Command", "$ErrorActionPreference='Stop'; " + text], capture_output=True, text=True, errors="replace"); assert r.returncode == 0, text + r.stdout + r.stderr; return r.stdout.strip()
w = Window()
def fill(n, **kw):
    body = B[n]
    for k, v in kw.items(): body, c = re.subn(rf"(?m)^\${k} = '<[^']*>'$", lambda m: f"${k} = '{v}'", body); assert c == 1, k
    return body
def tree(): return {str(p): p.read_bytes() if p.is_file() else None for p in sorted(ROOT.rglob("*"))} if ROOT.exists() else {}
def run(label, fine, want, n=401, **kw):
    global count; before = tree(); ok, seen = w.paste(fill(n, **kw)); hit = re.search(want, seen)
    if ok != fine or not hit or not fine and tree() != before: print("FAIL", label, ok, seen[-2500:], flush=True); sys.exit(1)
    count += 1; print("OK" if fine else "REFUSED", label, flush=True); return seen
N = dict(src="none", name="none"); add = lambda src, name: dict(step="add", src=src, name=name); pasted = lambda name: dict(step="paste", src="none", name=name); ok = lambda n: rf"(?m)^EVIDENCE_OK PC5 {n}\b"
f = T / "report.json"; f.write_text('{"result": "Passed", "tokenStatus": 200}', "utf-8")
run("401 check before make", False, "step=make", step="check", **N); run("401 make", True, ok(0), step="make", **N); run("401 make again", True, ok(0), step="make", **N)
run("401 add", True, r"(?m)^EVIDENCE_ADDED D8-pc5-observation.json [0-9a-f]{64}", **add(f, "D8-pc5-observation.json")); run("401 same name", False, "덮지 않습니다", **add(f, "D8-pc5-observation.json")); run("401 bad name", False, "맞는 칸만", **add(f, "report.json"))
for label, text in {"private key": "-----BEGIN PRIVATE KEY-----", "token": "eyJhbGciOiJS.eyJzdWIiOiIx.c2ln", "address": "postgresql://a:b1234567@h/d", "json": '{"password": "abcdefghij"}'}.items():
    for enc in ("utf-8", "utf-16"): (T / "s.txt").write_text(text, enc); run(f"401 secret {label} {enc}", False, "넣지 않았습니다", **add(T / "s.txt", "D8-s.txt"))
run("405 blank", False, "예, 아니요, 못 봄", 405, who="소유자", login="예", nodes="yes", logout="예")
run("405", True, r"(?m)^EYE_CHECK_COPIED", 405, who="소유자", login="예", nodes="못 봄", logout="예"); run("401 paste", True, r"(?m)^EVIDENCE_ADDED D8-eye-check.txt", **pasted("D8-eye-check.txt"))
text = (ROOT / "D8-eye-check.txt").read_text("utf-8"); assert "14번의 통과가 아니다" in text and "다섯 노드: 못 봄" in text and "적은 사람: 소유자" in text and not text.startswith("\ufeff"), text
ps("Set-Clipboard -Value 'password: abcdefghij'"); run("401 paste a secret", False, "넣지 않았습니다", **pasted("D8-x.txt")); ps("Set-Clipboard -Value $null"); run("401 paste nothing", False, "비었습니다", **pasted("D8-x.txt"))
(ROOT / "D8-cut.json").write_bytes(f.read_bytes()); run("401 unlisted", False, "목록과 다른", step="check", **N); run("401 cut off before the list", True, ok(3), **add(f, "D8-cut.json"))
old = (ROOT / "D8-cut.json").read_bytes(); (ROOT / "D8-cut.json").write_text("x"); run("401 changed", False, "D8-cut.json", step="check", **N); (ROOT / "D8-cut.json").write_bytes(old)
sp.run(["icacls", str(ROOT / "D8-cut.json"), "/grant", "*S-1-5-32-545:R"], check=True, capture_output=True); run("401 others may read", False, "소유자만 읽는", step="check", **N); sp.run(["icacls", str(ROOT / "D8-cut.json"), "/remove", "*S-1-5-32-545"], check=True, capture_output=True); run("401 check", True, ok(3), step="check", **N)
print("WINDOWS_TRIAL_DONE", count, flush=True)
