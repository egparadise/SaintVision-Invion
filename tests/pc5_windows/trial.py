"""PC5's Windows blocks, pasted unchanged into a real Windows PowerShell 5.1 window of a disposable machine. Synthetic values only.
OK: the block did its work. REFUSED: it stopped as it should. BLANK: only its first refusal was seen, because the rest needs Docker Desktop."""
import ctypes, hashlib, io, json, os, re, shutil, subprocess as sp, sys, threading, time, traceback, urllib.request, zipfile
from ctypes import wintypes
from pathlib import Path
HERE = Path(__file__).resolve().parent; sys.path.insert(0, str(HERE))
from screen import typed
assert os.environ["RUNNER_ENVIRONMENT"] == "github-hosted" and os.name == "nt"
B = json.loads((HERE / "blocks.json").read_text("utf-8"))["blocks"]
for n, b in B.items(): assert hashlib.sha256(b["text"].encode()).hexdigest() == b["sha256"], n
TEMP, HOME, LOCAL = Path(os.environ["RUNNER_TEMP"]), Path(os.environ["USERPROFILE"]), Path(os.environ["LOCALAPPDATA"])
ROOT, SCREEN, VENV, CLEAN = HOME / "SaintVisionIssuance", LOCAL / "SaintVisionScreen", LOCAL / "SaintVisionFieldVenv", Path(os.environ["GITHUB_WORKSPACE"]) / "clean"
PY = VENV / "Scripts/python.exe"
say = lambda *a: print(*a, flush=True)
sha = lambda p: hashlib.sha256(p if isinstance(p, bytes) else Path(p).read_bytes()).hexdigest()
hide = lambda s: re.sub(r"[0-9a-fA-F]{32,}|(?:\d{1,3}\.){3}\d{1,3}", "#", s)
FAILED = []
def ps(text): return sp.run(["powershell.exe", "-NoProfile", "-Command", text], check=True, capture_output=True, text=True).stdout.strip()
def own_files(administrators=False):
    """The runner is elevated, so Administrators would own new files. PC5's owner is an ordinary account."""
    api, kernel = ctypes.WinDLL("advapi32", use_last_error=True), ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.GetCurrentProcess.restype = wintypes.HANDLE
    api.OpenProcessToken.argtypes = [wintypes.HANDLE, wintypes.DWORD, ctypes.POINTER(wintypes.HANDLE)]
    api.GetTokenInformation.argtypes = [wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD, ctypes.POINTER(wintypes.DWORD)]
    api.SetTokenInformation.argtypes = [wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD]
    token, size, user = wintypes.HANDLE(), wintypes.DWORD(), ctypes.create_string_buffer(256)
    assert api.OpenProcessToken(kernel.GetCurrentProcess(), 0x0088, ctypes.byref(token)) and api.GetTokenInformation(token, 1, user, len(user), ctypes.byref(size))
    owner = ctypes.c_void_p.from_buffer(user)
    if administrators: api.ConvertStringSidToSidW.argtypes = [wintypes.LPCWSTR, ctypes.POINTER(ctypes.c_void_p)]; owner = ctypes.c_void_p(); assert api.ConvertStringSidToSidW("S-1-5-32-544", ctypes.byref(owner))
    assert api.SetTokenInformation(token, 4, ctypes.byref(owner), ctypes.sizeof(owner))
def fill(name, values):
    """A blank is either '<label>' or $Name=''. Nothing else of the text changes."""
    text = B[name]["text"]
    for k, v in values.items():
        old, new = ("$" + k[1:] + "=''", "$" + k[1:] + "='" + str(v) + "'") if k[0] == "$" else (k + "=''", k + "='" + str(v) + "'") if k[0] == "'" else ("'<" + k + ">'", "'" + str(v) + "'")
        assert text.count(old) == 1, (name, k, text.count(old)); text = text.replace(old, new)
    return text
def paste(name, values=(), answers=(), limit=300):
    code, out = typed(fill(name, dict(values)), answers, limit=limit); return code, out.replace("\r", "")
def good(name, label, mark, values=(), answers=(), limit=300):
    code, out = paste(name, values, answers, limit); assert code == 0 and re.search(mark, out), (name, label, code, hide(out)[-1500:]); say("OK", name, B[name]["sha256"][:8], label); return out
def bad(name, label, mark, values=(), answers=()):
    code, out = paste(name, values, answers); flat = out.replace("\n", "")
    assert code and re.search(mark, flat), (name, label, code, hide(out)[-1500:]); say("REFUSED", name, label); return out
def seen(path):
    """Who owns a synthetic folder and who may use it. ME stands for this account."""
    me = ps("[Security.Principal.WindowsIdentity]::GetCurrent().User.Value"); return ps(f"(Get-Acl -LiteralPath '{path}').Sddl").replace(me, "ME") if Path(path).exists() else "absent"
def why():
    """Only after a failure: which condition of the owner checks did not hold."""
    probe = TEMP / f"probe-{time.time_ns()}"; probe.mkdir(); say("WHY made here", seen(probe)[:60]); sp.run(["powershell.exe", "-NoProfile", "-Command", f"New-Item -ItemType Directory '{probe}\\child' | Out-Null"], check=True); say("WHY made by a child", seen(probe / "child")[:60])
    typed(f"New-Item -ItemType Directory '{probe}\\window' | Out-Null"); say("WHY made in the window", seen(probe / "window")[:60])
    say("WHY screen", seen(SCREEN)); source = (CLEAN / "tools/node_bootstrap_windows.py").read_text("utf-8"); check = re.search(r'(?s)CHECK = r"""(.*?)"""', source)[1]
    for d in (ROOT, ROOT / "writer-operator", ROOT / "writer-operator/operator.pk8"):
        if d.exists():
            r = sp.run(["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", check], env=dict(os.environ, SV_CHECK_PATH=str(d), SV_OWNER_ONLY="1"), capture_output=True, text=True, errors="replace"); say("WHY", d.name, r.returncode, seen(d), hide(r.stderr)[:200].replace("\n", " "))
def part(f):
    """One failing block does not hide the others. Any failure fails the job."""
    try: f()
    except Exception as e: FAILED.append(f.__name__); say("WRONG", f.__name__, hide(str(e))[:2600], *(f"{x.lineno}" for x in traceback.extract_tb(e.__traceback__)[-3:])); why()
def tools():
    good("NB-224", "the installed Python", "PY314_READY 3.14.7 x64")
    wheels, kit = TEMP / "wheels", TEMP / "one wheel more"
    names = sorted(wheels.glob("*.whl")); listed = wheels / "SHA256SUMS"; listed.write_bytes("".join(f"{sha(w)}  {w.name}\n" for w in names).encode())
    git = lambda *a: sp.run(["git", "-C", str(CLEAN), *a], check=True, capture_output=True, text=True).stdout.strip()
    v = {"$Sha": git("rev-parse", "HEAD"), "$Tree": git("rev-parse", "HEAD^{tree}"), "$Source": CLEAN, "$Wheels": wheels, "$ListSha": sha(listed)}
    bad("NB-194.2", "no protected folder yet", "입력 또는 기존 설치", v)
    ROOT.mkdir(); me = ps("[Security.Principal.WindowsIdentity]::GetCurrent().User.Value")
    sp.run(["icacls", str(ROOT), "/reset"], check=True, capture_output=True)   # the folder a PC5 owner already has is for that owner alone
    sp.run(["icacls", str(ROOT), "/inheritance:r", "/grant:r", f"*{me}:(OI)(CI)F"], check=True, capture_output=True)
    bad("NB-194.2", "another list", "목록", v | {"$ListSha": "0" * 64}); bad("NB-194.2", "another commit", "checkout", v | {"$Sha": "0" * 40})
    extra = CLEAN / "left-behind.txt"; extra.write_text("x"); bad("NB-194.2", "a changed checkout", "checkout", v); extra.unlink()
    shutil.copytree(wheels, kit); (kit / "other.whl").write_bytes(b"x"); bad("NB-194.2", "a wheel that is not on the list", "wheel", v | {"$Wheels": kit})
    assert not VENV.exists() and not (ROOT / "product").exists()
    good("NB-194.2", f"{len(names)} wheels offline, folder names with a space are in use below", "(?m)^PC5_TOOLS_READY", v, limit=900)
    bad("NB-194.2", "already installed", "입력 또는 기존 설치", v)
OLD = json.loads((HERE / "before.json").read_text("utf-8"))
SID = lambda: ps("[Security.Principal.WindowsIdentity]::GetCurrent().User.Value")
def setacl(path, aces):
    """Exactly these permissions, by the old call, which does not add the mark (AI) that they are handed down. ME stands for this account."""
    api, sd = ctypes.WinDLL("advapi32", use_last_error=True), ctypes.c_void_p()
    assert api.ConvertStringSecurityDescriptorToSecurityDescriptorW(ctypes.c_wchar_p("D:P" + aces.replace("ME", SID())), 1, ctypes.byref(sd), None) and api.SetFileSecurityW(ctypes.c_wchar_p(str(path)), 4, sd)
def unmarked(path): setacl(path, "(A;OICI;FA;;;SY)(A;OICI;FA;;;BA)(A;OICI;FA;;;ME)"); assert "D:P(" in seen(path)
def administrator(): return ps("(New-Object Security.Principal.WindowsPrincipal ([Security.Principal.WindowsIdentity]::GetCurrent())).IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)") == "True"
def own_source():
    """The owner of PC5 fetched the source with this account. A copy that an administrator made cannot be refreshed from here, and git then waits for an answer."""
    global CLEAN
    assert not administrator(); mine = TEMP / "own source"; sp.run(["git", "clone", "-q", "--no-hardlinks", str(CLEAN), str(mine)], check=True, capture_output=True); CLEAN = mine; say("ORDINARY WINDOW, no administrator rights, its own copy of the source")
def ordinary():
    """Run the folder blocks as PC5's owner does: the same account with its administrator rights taken out, as an ordinary window has it."""
    assert administrator(); kit = TEMP / "portal kit"; shutil.copytree(HERE / "portal", kit)
    for owner in (True, False): own_files(owner); bad("NB-199a", "an administrator window, new files owned by " + ("Administrators" if owner else "the account"), "일반 창에서", {"$Src": kit}); assert not SCREEN.exists()
    import msvcrt
    api, kernel = ctypes.WinDLL("advapi32", use_last_error=True), ctypes.WinDLL("kernel32", use_last_error=True); H = wintypes.HANDLE
    class Start(ctypes.Structure): _fields_ = [("cb", wintypes.DWORD), ("r", wintypes.LPWSTR), ("desktop", wintypes.LPWSTR), ("title", wintypes.LPWSTR), *((n, wintypes.DWORD) for n in ("x", "y", "w", "h", "cw", "ch", "fill", "flags")), ("show", wintypes.WORD), ("r2", wintypes.WORD), ("r3", ctypes.c_void_p), ("i", H), ("o", H), ("e", H)]
    class Made(ctypes.Structure): _fields_ = [("process", H), ("thread", H), ("pid", wintypes.DWORD), ("tid", wintypes.DWORD)]
    kernel.GetCurrentProcess.restype = H; api.OpenProcessToken.argtypes = [H, wintypes.DWORD, ctypes.POINTER(H)]; kernel.WaitForSingleObject.argtypes = [H, wintypes.DWORD]; kernel.GetExitCodeProcess.argtypes = [H, ctypes.POINTER(wintypes.DWORD)]
    api.CreateRestrictedToken.argtypes = [H, wintypes.DWORD, *[wintypes.DWORD, ctypes.c_void_p] * 3, ctypes.POINTER(H)]
    api.CreateProcessAsUserW.argtypes = [H, wintypes.LPCWSTR, wintypes.LPWSTR, ctypes.c_void_p, ctypes.c_void_p, wintypes.BOOL, wintypes.DWORD, ctypes.c_void_p, wintypes.LPCWSTR, ctypes.POINTER(Start), ctypes.POINTER(Made)]
    token, less, made, code = H(), H(), Made(), wintypes.DWORD(); start = Start(cb=ctypes.sizeof(Start), flags=0x100)
    log = open(TEMP / "ordinary.log", "wb"); os.set_handle_inheritable(msvcrt.get_osfhandle(log.fileno()), True); none = open(os.devnull, "rb"); os.set_handle_inheritable(msvcrt.get_osfhandle(none.fileno()), True)
    start.i = msvcrt.get_osfhandle(none.fileno()); start.o = start.e = msvcrt.get_osfhandle(log.fileno())
    # An elevated process makes its objects, the new token among them, for Administrators and SYSTEM alone. The ordinary window must be able to open its own.
    sd, dacl, there, default = ctypes.c_void_p(), ctypes.c_void_p(), wintypes.BOOL(), wintypes.BOOL(); api.SetTokenInformation.argtypes = [H, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD]
    assert api.ConvertStringSecurityDescriptorToSecurityDescriptorW(ctypes.c_wchar_p("D:(A;;GA;;;ME)(A;;GA;;;BA)(A;;GA;;;SY)".replace("ME", SID())), 1, ctypes.byref(sd), None) and api.GetSecurityDescriptorDacl(sd, ctypes.byref(there), ctypes.byref(dacl), ctypes.byref(default)) and there
    assert api.OpenProcessToken(kernel.GetCurrentProcess(), 0x00AB, ctypes.byref(token)) and api.SetTokenInformation(token, 6, ctypes.byref(dacl), ctypes.sizeof(dacl)), ctypes.get_last_error()
    assert api.CreateRestrictedToken(token, 4, 0, None, 0, None, 0, None, ctypes.byref(less)), ctypes.get_last_error()
    line = ctypes.create_unicode_buffer(sp.list2cmdline([sys.executable, "-u", "-B", str(Path(__file__).resolve()), "ordinary"]))
    assert api.CreateProcessAsUserW(less, None, line, None, None, True, 0, None, None, ctypes.byref(start), ctypes.byref(made)), ctypes.get_last_error()
    shown = 0; done = False
    while not done:
        done = kernel.WaitForSingleObject(made.process, 2000) == 0; text = (TEMP / "ordinary.log").read_bytes(); print(text[shown:].decode("utf-8", "replace"), end="", flush=True); shown = len(text)
    assert kernel.GetExitCodeProcess(made.process, ctypes.byref(code)) and code.value == 0, "the ordinary window's part failed"
def shared(path): return "(A;OICI;FA;;;SY)" in seen(path)
def mine(path): text = seen(path); return text.startswith("O:LA") and text[text.index("D:"):] in ("D:P(A;OICI;FA;;;LA)", "D:PAI(A;OICI;FA;;;LA)")
def stops(name, label, mark, values=()):
    """It refuses and leaves the folder exactly as it was."""
    at = SCREEN if name == "NB-199a" else ROOT / "approval-mode"; was = (seen(at), sorted(str(p) for p in at.rglob("*")) if at.exists() else []); out = bad(name, label, mark, values)
    assert (seen(at), sorted(str(p) for p in at.rglob("*")) if at.exists() else []) == was; return out
def old_text(name, values, answers=()):
    new, B[name] = B[name], OLD[name]
    try: code, out = paste(name, values, answers); return code, out
    finally: B[name] = new
def keys():
    """NB-146 as approved, under a folder whose permissions carry no mark. Its key folder lies one level deeper than NB-199a's, and that is enough."""
    mode, home = ROOT / "approval-mode", ROOT / "approval-mode/writer-operator"; v = {"승인된 Python의 절대 경로": PY, "후보 저장소 폴더의 절대 경로": CLEAN}; pw = "synthetic phrase 19"; was = seen(ROOT); assert mine(ROOT), was
    try:
        unmarked(ROOT); good("NB-146", "under a folder without the mark", "ENABLE_KEY_READY", v, [("password: ", pw), ("password: ", pw)]); say("SEEN approval-mode also open to SYSTEM and Administrators:", shared(mode), "| key folder for this account alone:", mine(home))
        assert mine(home) and {p.name for p in home.iterdir()} == {"operator.pk8", "operator.pub", "operator.spki-sha256"}; stops("NB-146", "the key exists", "이미 만든 폴더", v)
    finally:
        if mode.exists(): shutil.rmtree(mode)
        ps(f"$a=New-Object Security.AccessControl.DirectorySecurity; $a.SetSecurityDescriptorSddlForm('D:P(A;OICI;FA;;;{SID()})','Access'); [IO.Directory]::SetAccessControl('{ROOT}',$a)"); assert mine(ROOT), seen(ROOT)
def screen():
    say("SEEN local", seen(LOCAL)[seen(LOCAL).index("D:"):][:120]); kit = TEMP / "portal kit"; changed = TEMP / "changed"; shutil.copytree(kit, changed); (changed / "portal_pc5.py").write_bytes(b"#\n")
    code, out = old_text("NB-199a", {"$Src": kit}); assert code and "보호 폴더 확인" in out and not any(SCREEN.iterdir()) and shared(SCREEN), hide(out)[-900:]; say("BEFORE NB-199a", OLD["NB-199a"]["sha256"][:8], "stops at the folder check and leaves an empty folder")
    stops("NB-199a", "an empty folder with other permissions", "보호 폴더 확인", {"$Src": kit}); shutil.rmtree(SCREEN)
    for label, aces in (("the same account, not handed down to files", "(A;;FA;;;ME)"), ("the same account, folders only", "(A;CI;FA;;;ME)"), ("the same account, one level only", "(A;OICINP;FA;;;ME)"), ("the same account, for what is inside only", "(A;OICIIO;FA;;;ME)"),
                        ("the same account, reading only", "(A;OICI;FR;;;ME)"), ("the same account, refused", "(D;OICI;FA;;;ME)")):
        SCREEN.mkdir(); setacl(SCREEN, aces); was = seen(SCREEN); bad("NB-199a", "an empty folder: " + label, "보호 폴더 확인", {"$Src": kit}); assert seen(SCREEN) == was; setacl(SCREEN, "(A;OICI;FA;;;ME)"); assert not any(SCREEN.iterdir()); SCREEN.rmdir()
    other = TEMP / "elsewhere"; other.mkdir(); sp.run(["cmd", "/c", "mklink", "/J", str(SCREEN), str(other)], check=True, capture_output=True); bad("NB-199a", "a link to an empty folder", "보호 폴더 확인", {"$Src": kit}); assert not any(other.iterdir()); os.rmdir(SCREEN)
    bad("NB-199a", "a folder without the files", "screen_setup.py|screen.py|portal_|Cannot find", {"$Src": other}); assert mine(SCREEN) and not any(SCREEN.iterdir()); say("OK NB-199a stopped before the first file: an empty folder of this account alone stays")
    good("NB-199a", "pasted again over the empty folder", "LOCAL LEAF [0-9a-f]{64}", {"$Src": kit}); assert mine(SCREEN); shutil.rmtree(SCREEN)
    bad("NB-199a", "a changed file", "portal_pc5.py", {"$Src": changed}); stops("NB-199a", "files of a stopped try are there", "기존 설치 확인", {"$Src": kit}); shutil.rmtree(SCREEN)
    out = good("NB-199a", "keys and certificate made", "LOCAL LEAF [0-9a-f]{64}", {"$Src": kit})
    assert {"screen.identity", "screen.identity.pub", "localhost.key", "localhost.cer", "ca.pem", "localhost.pem"} <= {p.name for p in SCREEN.iterdir()}
    leaf = re.search("LOCAL LEAF ([0-9a-f]{64})", out)[1]; assert leaf == sha(SCREEN / "localhost.cer")
    bad("NB-199a", "already there", "기존 설치 확인", {"$Src": kit})
    store = lambda: ps("(Get-ChildItem Cert:\\CurrentUser\\Root | Sort-Object Thumbprint | ForEach-Object Thumbprint) -join ','"); was = store()
    bad("NB-199a.2", "another certificate", "인증서 지문", {"$Leaf": "0" * 64}); assert store() == was
    say("FIELD NB-199a.2 the consent window of the current user's trust list needs a person at the desktop")
    raw = urllib.request.urlopen("https://nginx.org/download/nginx-1.30.9.zip", timeout=60).read(); assert sha(raw) == "db2abd0f1a9fcee92a07ecaeb929a721fe40efe1171ea8cecb3317297791559a"
    with zipfile.ZipFile(io.BytesIO(raw)) as z:
        for n in ("nginx.exe", "conf/mime.types"): (SCREEN / Path(n).name).write_bytes(z.read("nginx-1.30.9/" + n))
    for n in ("portal-gateway.conf.template", "nginx.conf"): shutil.copy(CLEAN / "deploy/release/nginx" / n, SCREEN / n)
    (SCREEN / "known_hosts").write_bytes(b"sv-screen-pc3 ssh-ed25519 AAAAsynthetic\n")
    files = {"index.html": b'<script src="/auth-config.js"></script><script src="/assets/a.js"></script>', "auth-config.js": b"1", "assets/a.js": b"1"}
    with zipfile.ZipFile(SCREEN / "1.zip", "w") as z:
        for n, c in files.items(): z.writestr(n, c)
    raw, rev = (SCREEN / "1.zip").read_bytes(), "1" * 40
    (SCREEN / "web.json").write_text(json.dumps(dict(schemaVersion="1.0.0", codeSHA=rev, workflow="frontend.yml", runId=1, runAttempt=1, artifactName="saintvision-web-dist", artifactId=1, zipFile="1.zip",
        zipSHA256=sha(raw), zipBytes=len(raw), fileCount=len(files), files={n: sha(c) for n, c in files.items()})))
    issuer = "https://idp.test/realms/saintvision"
    (SCREEN / "auth-config.js").write_bytes(("window.__SAINTVISION_CONFIG__ = " + json.dumps(dict(issuer=issuer, clientId="sv-portal", scope="openid inv.api", redirectUri="https://127.0.0.1:18443/callback")) + ";").encode())
    v = {"$PC3": ".".join(["10", "0", "0", "3"]), "$Issuer": issuer, "$Revision": rev, "$Web": sha(SCREEN / "web.json"), "$Auth": sha(SCREEN / "auth-config.js"), "$Leaf": leaf,
         **{"'" + n + "'": sha(SCREEN / n) for n in ("known_hosts", "nginx.exe", "mime.types", "portal-gateway.conf.template", "nginx.conf")}}
    bad("NB-199c", "another nginx", "nginx.exe", v | {"'nginx.exe'": "0" * 64}); bad("NB-199c", "another web bundle", "자료 불일치", v | {"$Web": "0" * 64}); assert not (SCREEN / "screen.json").exists()
    good("NB-199c", "sealed", "SCREEN PIN [0-9a-f]{64}", v); bad("NB-199c", "sealed already", "자료 불일치", v)
def unused():
    copy = TEMP / "field copy"; (copy / "fieldtrial").mkdir(parents=True); shutil.copy(HERE / "archive-unused.py", copy / "fieldtrial")
    v = {"$python": PY, "$repo": ROOT / "product", "$copy": copy, "$check": "S3-UNUSED-NO-PLAN-NO-PUBLICATION"}
    def make(folder, names):
        for n in names: (folder / n).parent.mkdir(parents=True, exist_ok=True); (folder / n).write_bytes(b"synthetic")
        return folder
    w = make(ROOT / "writer-operator", ["operator.pk8"]); turn = v | {"$role": "writer", "$dir": w}
    bad("NB-218b", "not attested", "원래 폴더와 보관", turn | {"$check": "other"}); bad("NB-218b", "a blank left", "빈칸이 있습니다", {k: x for k, x in turn.items() if k != "$role"})
    (w / "operator.pub").write_bytes(b"x"); bad("NB-218b", "the key was finished", "원래 폴더와 보관", turn); (w / "operator.pub").unlink()
    (ROOT / "plan.json").write_bytes(b"x"); bad("NB-218b", "a later step exists", "원래 폴더와 보관", turn); (ROOT / "plan.json").unlink(); assert w.exists()
    enable, node = make(ROOT / "approval-mode/writer-operator", ["operator.pk8"]), ["node-key.pem", "public/node5.argv.json", *("public/" + k + s for k in ("bootstrap", "transfer") for s in (".pub", ".spki-sha256"))]
    for role, at in (("writer", w), ("enable", enable), ("node5", None)):
        at = at or make(ROOT / "founding-node", node)
        good("NB-218b", role, "UNUSED_ARCHIVED " + role, v | {"$role": role, "$dir": at}); assert not at.exists() and len(list(at.parent.glob(at.name + ".unused-*"))) == 1
def names():
    hosts = Path(os.environ["SystemRoot"]) / "System32/drivers/etc/hosts"; real = hosts.read_bytes(); right = "127.0.0.9"
    ask = lambda ip: [("DNS 이름:", "login.test"), ("IPv4:", ip)]
    def put(*rows): hosts.write_bytes(real + "".join("\r\n" + r for r in rows).encode() + b"\r\n"); sp.run(["ipconfig", "/flushdns"], capture_output=True)
    try:
        put(right + " login.test"); good("NB-200s", "one address, no portal name", "PC5_LOGIN_DNS_MATCH PORTAL_LOCAL_NONAME REVIEW_ONLY", answers=ask(right))
        bad("NB-200s", "another address", "STOP LOGIN DNS", answers=ask("127.0.0.8"))
        put(right + " login.test", "127.0.0.8 login.test"); bad("NB-200s", "two addresses", "STOP LOGIN DNS", answers=ask(right))
        put(right + " login.test", "127.0.0.7 portal.sv.lan"); bad("NB-200s", "the portal has a name", "STOP DNS|STOP PORTAL DNS", answers=ask(right))
    finally: hosts.write_bytes(real)
def before_install():
    ux = r"HKLM:\SOFTWARE\Microsoft\WindowsUpdate\UX\Settings"; pending = r"HKLM:\SOFTWARE\Microsoft\Windows\CurrentVersion\WindowsUpdate\Auto Update\RebootRequired"
    marks = [ps(f"Test-Path -LiteralPath '{k}'") == "True" for k in (pending, r"HKLM:\SOFTWARE\Microsoft\Windows\CurrentVersion\Component Based Servicing\RebootPending")]
    power = ps("Add-Type -AssemblyName System.Windows.Forms; [Windows.Forms.SystemInformation]::PowerStatus.PowerLineStatus"); mark, off = int(any(marks)), int(power != "Online"); say("SEEN restart marks", marks, "power", power)   # what this machine already has counts too
    def until(hours): ps(f"Set-ItemProperty -LiteralPath '{ux}' -Name PauseUpdatesExpiryTime -Value ([DateTime]::UtcNow.AddHours({hours}).ToString('yyyy-MM-ddTHH:mm:ssZ'))")
    box = "a" * 64; v = {"첫 갱신이면 4, 둘째부터는 6": "4", "창설 때 적은 PC5 노드의 컨테이너 ID 64자": box}
    for k in ("standby-timeout-ac", "hibernate-timeout-ac"): sp.run(["powercfg", "/change", k, "0"], check=True)
    until(3); bad("NB-236b", "updates are paused for too short a time", f"INSTALL_NOT_SAFE {1 + mark + off}", v); until(48)
    sp.run(["powercfg", "/change", "standby-timeout-ac", "30"], check=True); bad("NB-236b", "the PC would sleep", f"INSTALL_NOT_SAFE {1 + mark + off}", v); sp.run(["powercfg", "/change", "standby-timeout-ac", "0"], check=True)
    if not marks[0]: ps(f"New-Item -Path '{pending}' -Force | Out-Null")
    bad("NB-236b", "a restart is waiting", f"INSTALL_NOT_SAFE {1 + off}", v)
    if not marks[0]: ps(f"Remove-Item -LiteralPath '{pending}'")
    if mark or off: say("FIELD NB-236b this machine itself is not safe to install on, so the allowed answer is not seen"); return
    bad("NB-236b", "no such container", "컨테이너가 켜져 있지 않거나", v)
    fake = TEMP / "stand-in"; fake.mkdir(); (fake / "docker.cmd").write_text(f"@echo {box} running 2027-01-01T00:00:00Z\r\n"); old = os.environ["PATH"]; os.environ["PATH"] = str(fake) + os.pathsep + old
    try: code, out = paste("NB-236b", v); assert code == 0 and "INSTALL_WINDOW_OK PC5 4" in out, hide(out)[-900:]; say("STAND-IN NB-236b docker answers running; the rest of the block is real")
    finally: os.environ["PATH"] = old
def memory():
    dest = TEMP / "private/pc5.json"; dest.parent.mkdir(); tool = CLEAN / "tools/pc5_load_memory.py"
    v = {"승인한 Python 절대 경로": PY, "후보의 tools/pc5_load_memory.py 절대 경로": tool, "승인 runId": "run-1", "비공개 pc5.json 절대 경로": dest, "승인한 관측 유효 초": "30"}
    code, out = paste("NB-110", v | {"승인한 관측 유효 초": "0"}); assert "PC5 측정 중단" in out and not dest.exists(), out[-500:]; say("REFUSED NB-110 no validity")
    seen = {}
    def stop():
        for _ in range(300):
            if dest.exists():
                time.sleep(3); seen.update(json.loads(dest.read_text()))
                ps("Get-CimInstance Win32_Process | Where-Object { $_.CommandLine -like '*pc5_load_memory*' -and $_.Name -like 'python*' } | ForEach-Object { Stop-Process -Id $_.ProcessId -Force }"); return
            time.sleep(.2)
    t = threading.Thread(target=stop); t.start(); code, out = paste("NB-110", v); t.join()
    assert seen["runId"] == "run-1" and seen["pc5MemoryFreeMiB"] > 0 and "PC5 측정 중단" in out, (seen, out[-500:]); say("OK NB-110", B["NB-110"]["sha256"][:8], "measures, and says so when it is cut")
def renewal():
    """These reach their reviewed tool. Without Docker Desktop the tool itself must stop, and it does."""
    copy = TEMP / "deployed"; (copy / "fieldtrial").mkdir(parents=True)
    for n in ("tools", "deploy/lan", "contracts/proposed/fleet5-node-ca-r3"): shutil.copytree(CLEAN / n, copy / n)
    slot, batch = "node1부터 node5 가운데 이번 한 자리", "5" * 64
    common = {"승인된 Python의 절대 경로": PY, "fieldtrial이 든 배포 사본 폴더의 절대 경로": copy, "따로 적어 둔 batch.json의 SHA-256 64자": batch}
    rows = (("NB-139", "s14.py", common | {slot + ". 설치": "node5"}), ("NB-142b", "s14.py", common | {slot: "node5", "PC4 화면에서 읽은 이번 요청의 SHA-256 64자": "7" * 64}),
            ("NB-187", "renewal_step.py", common | {"install 또는 finalize": "install", "node1부터 node5 가운데 이번 갱신의 대상 한 자리": "node5"}),
            ("NB-237e", "cut_stop.py", {"승인된 Python의 절대 경로": PY, "후보 저장소 폴더의 절대 경로": copy, "승인한 batch.json의 SHA-256 64자": batch, "NB-237c가 낸 한 줄": f"CUT_STOP_ALLOWED node5 nod_{'0' * 26} {batch} {int(time.time())}"}))
    for name, tool, v in rows:
        at = copy / "fieldtrial" / tool; at.write_bytes(b"changed"); bad(name, "a changed tool", "파일과 다릅니다|승인된 판이 아닙니다", v)
        shutil.copy(HERE / tool, at); code, out = paste(name, v); assert code and "usage" not in out, (name, code, out[-900:])
        say("FIELD", name, B[name]["sha256"][:8], "the reviewed tool ran and stopped without the node:", hide(" ".join(l for l in out.splitlines() if re.search("STOP|중단|미확인", l)))[:160])
def blanks():
    """Pasting the text with its blanks left open: this window reads every line, and nothing is done."""
    for name in json.loads((HERE / "docker.json").read_text()):
        was = sorted(p.name for p in ROOT.iterdir()); code, out = typed(B[name]["text"]); flat = out.replace("\r", "").replace("\n", "")
        ok = code and not re.search("ParserError|ParseException|UnexpectedToken", flat) and sorted(p.name for p in ROOT.iterdir()) == was
        line = next((l for l in out.splitlines() if re.search("중단|throw|입력|확인", l)), out.strip().splitlines()[0] if out.strip() else "")
        say("BLANK" if ok else "WRONG", name, B[name]["sha256"][:8], "code", code, hide(line)[:110]); FAILED.extend([] if ok else [name])
def main():
    own_files(); os.environ.pop("PSModulePath", None)   # the job shell is PowerShell 7; its module path hides 5.1's own
    if sys.argv[1] == "ordinary": own_source()
    say("WINDOWS", ps("$PSVersionTable.PSVersion.ToString()"), sp.run(["py", "-0"], capture_output=True, text=True).stdout.replace("\n", " ")[:300])
    for f in dict(folders=(ordinary,), ordinary=(tools, screen, keys, unused), others=(tools, names, before_install, memory, renewal, blanks))[sys.argv[1]]: t = time.monotonic(); part(f); say("DONE", f.__name__, round(time.monotonic() - t, 1))
    assert not FAILED, FAILED
    say("PC5_WINDOWS_PASS", sys.argv[1])
if __name__ == "__main__": main()
