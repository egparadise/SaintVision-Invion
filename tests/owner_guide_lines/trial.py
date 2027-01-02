"""The owner guide's PowerShell boxes, pasted in a real Windows PowerShell 5.1 window on a disposable machine.
The called files are stand-ins that only say what they were given. The real tools have their own trials."""
import hashlib, json, os, re, subprocess as sp, sys, traceback
from pathlib import Path
HERE = Path(__file__).resolve().parent; sys.path.insert(0, str(HERE))
from screen import typed
assert os.environ["RUNNER_ENVIRONMENT"] == "github-hosted" and os.name == "nt"
DATA = json.loads((HERE / "boxes.json").read_text("utf-8")); P1, A0, K1STOP, K1LOOK, K3, K4 = DATA["boxes"]
TEMP = Path(os.environ["RUNNER_TEMP"]); FAILED = []; say = lambda *a: print(*a, flush=True)
sha = lambda p: hashlib.sha256(Path(p).read_bytes()).hexdigest()
def ps(text, **env): return sp.run(["powershell.exe", "-NoProfile", "-Command", text], check=True, capture_output=True, text=True, env=dict(os.environ, **env)).stdout.strip()
def put(text, **blanks):
    for k, v in blanks.items():
        k = "<" + k.replace("_", " ") + ">"; assert text.count(k) == 1, k; text = text.replace(k, v)
    assert "<" not in text, text; return text
def paste(text, setup="", limit=120):
    """The window places its next prompt by moving the cursor. Without those codes it would stick to the last line, so it goes on a line of its own."""
    code, out = typed(text, setup=setup, limit=limit); out = out.replace("\r", ""); return code, re.sub(r"(PS [A-Z]:\\[^<>\n]*> ?)$", r"\n\1", out)
def syntax():
    assert ps("$PSVersionTable.PSVersion.ToString()").startswith("5.1")
    for i, box in enumerate(DATA["boxes"]):
        (TEMP / "box.txt").write_text(box, "utf-8")
        n = ps("$e=$null;$t=$null; [void][Management.Automation.Language.Parser]::ParseInput([IO.File]::ReadAllText($env:P),[ref]$t,[ref]$e); $e.Count", P=str(TEMP / "box.txt")); assert n == "0", (i, n)
    say("OK all six boxes parse in 5.1")
def folder(name): d = TEMP / name; d.mkdir(); return d
def helpers():
    """-LiteralPath: a folder with brackets is taken as written."""
    for name in ("plain", "space and [brackets]"):
        d = folder(name); tool = d / "tool.ps1"; tool.write_text("\ufeff'RAN ' + ($args -join '|')\n", "utf-8")
        for label, box, more, want in (("P1", P1, {}, "RAN -Owner"), ("A0", A0, {"접속_목록_파일": "list one", "조회_열쇠_파일": "key one"}, "RAN -List|list one|-ReadKey|key one"), ("K1-4", K1LOOK, {}, "RAN ")):
            blank = {"P1": "New-SvSsh.ps1의_경로", "A0": "Test-NewLogin.ps1의_경로", "K1-4": "Test-AgentsStopped.ps1의_경로"}[label]
            code, out = paste(put(box, **{blank: str(tool), "승인_해시": sha(tool)}, **more)); assert code == 0 and want.strip() in [l.strip() for l in out.split("\n")], (label, code, out[-600:])
            code, out = paste(put(box, **{blank: str(tool), "승인_해시": "0" * 64}, **more)); assert code and "승인된 파일이 아닙니다" in out and not any(l.startswith("RAN") for l in out.split("\n")), (label, code, out[-600:])
            say("OK", label, name, "| REFUSED another hash, nothing ran")
def python_lines():
    d = folder("python [lines]"); (d / "fieldtrial").mkdir()
    for n in ("sv_round.py", "copy_backup.py"): (d / "fieldtrial" / n).write_text("import sys; print('RAN', '|'.join(sys.argv[1:]))\n", "utf-8")
    ready = lambda h: put(K3, 배포_사본=str(d), 승인_해시=h, PC5의_python=sys.executable).strip()
    good = sha(d / "fieldtrial/sv_round.py")
    code, out = paste("Invoke-SvRound scope install abc", setup=ready(good)); assert code == 0 and "RAN scope|install|abc" in out.split("\n"), (code, out[-600:])
    code, out = paste("Invoke-SvRound carry", setup=ready("0" * 64)); assert code and "승인된 파일이 아닙니다" in out and "RAN carry" not in out.split("\n"), (code, out[-600:]); say("OK K3 | REFUSED another hash")
    k4 = lambda h: put(K4, 배포_사본=str(d), 승인_해시=h, PC5의_python=sys.executable, 접속_목록_파일="list one", PC3의_백업_폴더="/root/one two")
    code, out = paste(k4(sha(d / "fieldtrial/copy_backup.py"))); assert code == 0 and "RAN list one|/root/one two" in out.split("\n"), (code, out[-600:])
    code, out = paste(k4("0" * 64)); assert code and "승인된 파일이 아닙니다" in out and not any(l.startswith("RAN") for l in out.split("\n")), (code, out[-600:]); say("OK K4 | REFUSED another hash")
HOST = "using System.ServiceProcess; public class H : ServiceBase { public static void Main() { Run(new H()); } protected override void OnStart(string[] a) {} protected override void OnStop() {} }"
def services():
    exe = TEMP / "stand-in-service.exe"; ps("Add-Type -TypeDefinition $env:C -ReferencedAssemblies System.ServiceProcess -OutputAssembly $env:P -OutputType ConsoleApplication", C=HOST, P=str(exe))
    names = ["SvStandA", "SvStandB", "SvStand.With.Dots"]; state = lambda: {n: ps("(Get-Service -Name $env:N).Status", N=n) for n in names}
    for n in names: ps("New-Service -Name $env:N -BinaryPathName ('\"' + $env:P + '\"') | Start-Service", N=n, P=str(exe))
    other = ps("(Get-Service | Where-Object Status -eq Running).Name -join ','"); assert set(state().values()) == {"Running"}, state()
    code, out = paste(K1STOP); say("SEEN the window says after the box", code); assert set(state().values()) == {"Stopped"}, (code, state(), out[-800:])
    rows = [l.split() for l in out.split("\n") if l.startswith("SvStand")]; assert rows and sorted(r[0] for r in rows) == sorted(names) and {r[1] for r in rows} == {"Stopped"}, rows
    lost = set(other.split(",")) - set(names) - set(ps("(Get-Service | Where-Object Status -eq Running).Name -join ','").split(",")); say("SEEN other services that stopped by themselves meanwhile", sorted(lost))
    say("OK K1-2 pasted as one box: one table with the three that exist, all Stopped; two absent names made no error")
    code, out = paste(K1STOP); assert out.count("Stopped") >= 3, (code, out[-600:]); say("OK K1-2 a second time")
say("GUIDE", DATA["guide"])
for f in (syntax, helpers, python_lines, services):
    try: f()
    except Exception: FAILED.append(f.__name__); traceback.print_exc(); sys.stderr.flush(); say("WRONG", f.__name__)
if FAILED: say("OWNER_GUIDE_LINES_STOP", FAILED); sys.exit(1)
say("OWNER_GUIDE_LINES_PASS")
