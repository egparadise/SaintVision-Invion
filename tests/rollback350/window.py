"""The unchanged NB-351b in a real Windows PowerShell 5.1 console window, pasted line by line."""
import hashlib, json, os, re, sys, time, uuid
from pathlib import Path
from winpty import PtyProcess
here = Path(__file__).resolve().parent; text = (here / "NB-351b.ps1").read_text("utf8"); home = Path(sys.argv[1]); folder = home / "SaintVisionIssuance/issuance/sealed"
def box(name): raw = (here / (name + ".json")).read_bytes(); return hashlib.sha256(raw).hexdigest(), raw
p = PtyProcess.spawn(["powershell.exe", "-NoProfile", "-NoLogo", "-ExecutionPolicy", "Bypass"], dimensions=(200, 220), env={**os.environ, "USERPROFILE": str(home)})
seen = ""
import threading
def pump():
    global seen
    try:
        while True: seen += p.read(65536)
    except EOFError: pass
threading.Thread(target=pump, daemon=True).start()
def clean(): return re.sub(r"\x1b\[[0-9;?]*[A-Za-z]|\x1b\][^\x07]*\x07", "\n", seen)
def until(pattern, limit=60):
    end = time.monotonic() + limit
    while not (m := re.search(pattern, clean())):
        if time.monotonic() > end: raise SystemExit("TIMEOUT " + clean()[-4000:])
        time.sleep(0.2)
    return m
p.write("$PSVersionTable.PSVersion.Major; 'READ'+'Y0'\r"); until("READY0"); assert re.search(r"(?m)^5\s*$", clean()), clean()
turn = 0
def run(want):
    global seen, turn
    turn += 1; seen = ""
    p.write(re.sub(r"\$want = '<[^']*>'", f"$want = '{want}'", text).replace("\n", "\r") + "\r"); p.write(f"'READ'+'Y{turn}'\r"); until(f"READY{turn}"); return clean()
def check(what, out, word): assert word in out, (what, out); print("PASS", what, flush=True)
mine, raw = box("box-pc5-a"); more, rawm = box("box-pc5-b"); other, rawx = box("box-pc2-a")
check("nothing yet", run("none"), "SEALED_NOT_YET pc5"); check("lost", run(mine), "이 PC에 없습니다. 다시 만들지 말고")
folder.mkdir(parents=True); (folder / (mine + ".box")).write_bytes(raw)
out = run(mine); check("done", out, f"SEALED_DONE pc5 {mine}"); check("end", out, "S8_ONCE_READ node5"); out = run("none"); check("no record", out, f"SEALED_UNKNOWN pc5 {mine}"); check("says so", out, "어느 것이 맞는지 정하지"); check("paper", run("paper:" + mine), f"SEALED_DONE pc5 {mine}")
(folder / (more + ".box")).write_bytes(rawm); out = run("paper:" + mine); check("two copies, paper does not choose", out, f"SEALED_UNKNOWN pc5 {mine}"); check("two copies, both named", out, f"SEALED_UNKNOWN pc5 {more}")
out = run(mine); check("two copies, PC3 chooses", out, f"SEALED_DONE pc5 {mine}"); check("the other is extra", out, f"SEALED_EXTRA pc5 {more}"); (folder / (more + ".box")).unlink()
bad = json.dumps(dict(format="sv-recovery-1", role="pc5", tenant="11111111-1111-4111-8111-111111111111", blob="AAAA")).encode(); odd = folder / (hashlib.sha256(bad).hexdigest() + ".box"); odd.write_bytes(bad); check("only looks like a copy", run(mine), "봉인 도구가 만든 모양이 아닙니다"); odd.unlink()
(folder / (mine + ".box")).write_bytes(raw + b" "); check("changed", run(mine), "다른 봉인본입니다. 지우지 말고 알립니다: " + mine)
(folder / (mine + ".box")).unlink(); (folder / (other + ".box")).write_bytes(rawx); check("another key", run("none"), "다른 키의 봉인본입니다. 지우지 말고 알립니다: " + other)
print("WINDOW_TRIAL_DONE", flush=True); os._exit(0)
