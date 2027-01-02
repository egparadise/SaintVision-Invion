"""One disposable Windows: every PC5 block of S16 in its own order, each pasted into a PowerShell 5.1 window, with the real observer, its real task and the real link.
Stand-ins: the login server, the API of PC3, sshd on the same machine. In a disposable commit of the product, only the function that names this PC's own addresses is narrowed to
node5's address, because this machine is PC3 and the other nodes too. The window is stopped after a few minutes, so it is never a passed observation."""
import hashlib, json, os, re, shutil, subprocess, sys, time, urllib.request
from pathlib import Path
here = Path(__file__).resolve().parent; sys.path.insert(0, str(here))
from winwindow import Window
from win_stand import CLIENT, ISSUER, PROJECT, SECRET, HOST, TOKEN, NODES, seal
copy, product, own, VERSION = Path(sys.argv[1]), Path(sys.argv[2]), sys.argv[3], "3.14.9"; field = copy / "fieldtrial"; bad = 0
ROOT, LINK = (Path(os.environ["ProgramData"]) / n for n in ("SaintVisionObserver", "SaintVisionObserverLink")); sha = lambda p: hashlib.sha256(Path(p).read_bytes()).hexdigest()
F = ("tools/external_monotonic_observer.py", "tools/pc5_observer_task.py", "deploy/release/pc5-observer.ps1"); TOOL = sha(here / "Initialize-ObserverLink.ps1")


def ok(name, good, seen=""):
    global bad; bad += not good; print(("ok   " if good else "FAIL ") + name, flush=True)
    if not good: print("     " + re.sub(r"\s+", " ", str(seen))[-3000:], flush=True)


def ps(text, must=True):
    p = subprocess.run(["powershell.exe", "-NoProfile", "-Command", text], capture_output=True, text=True, errors="replace", env={k: v for k, v in os.environ.items() if k.upper() != "PSMODULEPATH"}); assert p.returncode == 0 or not must, p.stdout + p.stderr; return p.stdout.strip()


def paste(name, values, answer=None, limit=300):
    """A new window for each block, so nothing is carried over by chance."""
    text = (here / name).read_text("utf-8-sig").replace("@TOOL@", TOOL); holes = re.findall(r"= ('<[^']*>')", text); assert len(holes) == len(values), holes
    w = Window()
    try: return w.paste(text, list(zip(holes, ["'" + str(v) + "'" for v in values])), answer, limit)
    finally: w.close()


def git(where, *a): return subprocess.run(["git", "-C", str(where), "-c", "user.name=t", "-c", "user.email=t@example.invalid", "-c", "core.autocrlf=false", *a], check=True, capture_output=True, text=True).stdout.strip()


# the distribution copy, from a disposable commit
for f in F: (copy / f).parent.mkdir(parents=True, exist_ok=True); shutil.copy(product / f, copy / f)
t = (copy / F[0]).read_text("utf-8"); line = "    return frozenset(normalize_host(value) for value in found)\n"; assert t.count(line) == 1
(copy / F[0]).write_bytes(t.replace(line, f"    return frozenset({{{own!r}, *map(normalize_host, names)}})\n").encode())
repo = Path("C:/disposable"); shutil.copytree(copy, repo); git(repo, "init", "-q"); git(repo, "add", "."); git(repo, "commit", "-qm", "disposable"); commit = git(repo, "rev-parse", "HEAD")
field.mkdir(exist_ok=True)
for f in ("Initialize-ObserverLink.ps1", "observer_link.py", "start/Initialize-Observer.ps1", "start/observer_start.py"): shutil.copy(here / f, field)
parts = Path("C:/parts"); parts.mkdir()
for n in "core", "exe", "lib": urllib.request.urlretrieve(f"https://www.python.org/ftp/python/{VERSION}/amd64/{n}.msi", parts / (n + ".msi"))

good, o = paste("blocks/nb336.ps1", [copy]); ok("NB-336", good and "LINK PREPARED" in o, o)
key = re.search(r"ssh-ed25519 [A-Za-z0-9+/=]+", o)[0] if good else ""; Path("C:/keys/sv-screen").write_bytes((key + "\n").encode())


def give(w, at):
    w.until(r" [0-9a-f]{12}\s", 90, at); w.until(r"\(0/8\)", 30, at); rows = re.findall(r"(?m)^\s*([A-Za-z0-9+/]{64})\s*$", w.text(at)); out = seal("".join(rows), dict(c=CLIENT, i=ISSUER, p=PROJECT, s=SECRET))[1]; w.send("\r".join(out[i:i + 64] for i in range(0, 512, 64)) + "\r")


good, o = paste("blocks/nb306pc5.ps1", [copy], give); ok("NB-306", good and "SECRET PLACED" in o and SECRET not in o, o)
good, o = paste("blocks/nb308.ps1", [copy]); ok("NB-308: 사본이 없을 때", good and "아직 없습니다" in o, o); rows = re.findall(r"(?m)^\s*(\| (?:targets\.json|reader\.json|ca\.pem)의 SHA-256 \| `[0-9a-f]{64}` \|)", o); ok("사전 등록에 넣을 세 줄", len(rows) == 3, o)
# the agent's part: the pin and the filled copy of the product's own preregistration, with only the three lines shown by NB-308
pin = field / "observer-pin.json"; p = subprocess.run([sys.executable, "-I", "-B", str(field / "observer_start.py"), "fill", "--repo", str(repo), "--commit", commit, "--python-version", VERSION, "--self-alias", "NODE-5", "--pin", str(pin)], capture_output=True, text=True, encoding="utf-8"); ok("등록 값 만들기", p.returncode == 0, p.stdout + p.stderr)
doc = next(product.glob("docs/vault/40_Operations/AC-11_external_observer_*.md")).read_text("utf-8"); values = [commit, *(sha(repo / f) for f in F), VERSION, "NODE-5", " ".join(json.loads(pin.read_text("utf-8"))["arguments"]), sha(pin)]
out, n = [], 0
for line in doc.splitlines():
    if re.match(r"\|.*`<확정 뒤 채움[^`]*` \|$", line): line = re.sub(r"`<확정 뒤 채움[^`]*` \|$", lambda m: f"`{values[n]}` |", line); n += 1; out.append(line); out += rows + [f"| {x}.msi의 SHA-256 | `{sha(parts / (x + '.msi'))}` |" for x in ("core", "exe", "lib")] if n == 8 else []
    else: out.append(line)
book = field / "observer-registration.md"; book.write_bytes(("\n".join(out) + "\n").encode()); ok("제품의 사전 등록 문서의 빈칸 여덟 개를 채움", n == 8 and "<확정 뒤 채움" not in book.read_text("utf-8"), n)
good, o = paste("blocks/nb308.ps1", [copy]); ok("NB-308: 채운 사본과 같음", good and "사본과 같습니다" in o, o)


def match(w, at):
    w.until(r"MATCH를 적으세요", 240, at); time.sleep(0.5); w.send("MATCH\r")


good, o = paste("start/nb201.ps1", [copy, sha(book), parts], match, 400); ok("NB-201이 그 파일들을 그대로 받음", good and "OBSERVER PREPARED" in o, o); ok("NB-201이 비밀값을 묻지 않음", "비밀값을 붙여" not in o and SECRET not in o, o); ok("NB-201의 화면에 자기 관측 NODE-5", "자기 관측 별칭: NODE-5" in o, o)
python = re.search(r"(?m)^Python: (.+?)\s*$", o); python = python[1] if python else ""
good, o = paste("blocks/nb337.ps1", ["Start", copy]); ok("NB-337 Start", good and "LINK READY" in o, o)
blank = dict(window="-", keys="-"); gate = lambda do, **m: [do, python, copy, sha(book), m.get("window", "-"), m.get("keys", "-")]
good, o = paste("start/nb189.ps1", gate("check")); ok("NB-189 check", good and f"SAME {commit}" in o, o)
good, o = paste("start/nb189.ps1", gate("start", keys=time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()))); m = re.search(r"STARTED ([0-9a-f]{32})", o); ok("NB-189 start", good and m, o + ps(f"Get-ChildItem '{ROOT}\\windows' -Recurse -Filter status.json | Get-Content", False))
if m:
    folder = ROOT / "windows" / m[1]; time.sleep(60); cut = time.time()
    shut = "Get-CimInstance Win32_Process -Filter \"Name='sshd-session.exe' OR Name='sshd.exe'\" | Where-Object { $_.ProcessId -ne (Get-CimInstance Win32_Service -Filter \"Name='sshd'\").ProcessId } | ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }"
    Path("C:/keys/sv-screen").write_text("# closed\n"); ps("Restart-Service sshd -Force; " + shut); time.sleep(45)
    Path("C:/keys/sv-screen").write_bytes((key + "\n").encode()); back = time.time(); time.sleep(100)
    good, o = paste("blocks/nb337.ps1", ["Check", copy]); ok("NB-337 Check가 끊긴 때를 보여 줌", good and "LINK ON" in o and re.search(r"횟수 [1-9]", o), o); print(o[-900:])
    for do in "Stop", "Remove": good, o = paste("blocks/nb337.ps1", [do, copy]); ok(f"관측 중 NB-337 {do} 거절", not good and "관측이 돌고 있습니다" in o, o)
    # read it while it runs, by the product's own rules
    sys.path.insert(0, str(copy / "tools")); text = next(folder.glob("*.samples.jsonl")).read_text("utf-8").splitlines(); seen = []
    for one in text[1:]:
        r = json.loads(one); beats = next((v for v in r.values() if isinstance(v, dict) and len(v) == 5 and all(isinstance(x, dict) and "authenticated" in x for x in v.values())), None)
        when = next((v for k, v in r.items() if "utc" in k.lower() and isinstance(v, str)), None)
        if beats: seen.append((when, sum(x["authenticated"] for x in beats.values()), sorted({str(x["error"]) for x in beats.values()})))
    print("KEYS", sorted(json.loads(text[1])), *(f"\n  {w} {a} {e}" for w, a, e in seen)); import datetime as dt; at = lambda w: dt.datetime.fromisoformat(w.replace("Z", "+00:00")).timestamp()
    before, during, after = ([a for w, a, e in seen if lo < at(w) < hi] for lo, hi in ((0, cut - 1), (cut + 12, back), (back + 45, 9e9)))
    ok("끊기기 전에는 다섯 대 모두 인증된 하트비트", len(before) >= 3 and set(before) == {5}, before); ok("끊긴 동안은 확인하지 못한 것으로 남음", len(during) >= 2 and set(during) == {0}, during); ok("다시 이은 뒤에는 다시 다섯 대", len(after) >= 2 and set(after) == {5}, after)
    raw = "\n".join(text); ok("기록에 토큰과 비밀값이 없음", TOKEN not in raw and SECRET not in raw)
    p = subprocess.run(["powershell.exe", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(copy / F[2]), "Stop"], capture_output=True, env={k: v for k, v in os.environ.items() if k.upper() != "PSMODULEPATH"}); ok("제품의 Stop", p.returncode == 0, p.stderr)
    good, o = paste("start/nb189.ps1", gate("after", window=m[1])); ok("중간에 세운 창은 통과로 나오지 않음", good and f"SAME {m[1]} Stopped" in o, o)
for do, want in ("Stop", "LINK STOPPED"), ("Remove", "LINK REMOVED"): good, o = paste("blocks/nb337.ps1", [do, copy]); ok(f"NB-337 {do}", good and want in o, o)
ok("비밀값 파일을 지움", not (Path(os.environ["SystemRoot"]) / "ServiceProfiles/LocalService/SaintVisionObserver/client-secret").exists())
print(f"RESULT {'FAIL' if bad else 'PASS'} {bad}"); sys.exit(bool(bad))
