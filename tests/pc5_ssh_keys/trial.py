"""PC5's SSH key helper, called by the guide's own line in a Windows PowerShell 5.1 window without administrator rights. Disposable machine, synthetic keys.
What it makes is read back: who owns it, who may use it, whether ssh.exe can go on with it, and what happens after a stop."""
import ctypes, hashlib, json, os, re, shutil, subprocess as sp, sys, time, traceback
from ctypes import wintypes
from pathlib import Path
HERE = Path(__file__).resolve().parent; sys.path.insert(0, str(HERE))
from screen import typed
assert os.environ["RUNNER_ENVIRONMENT"] == "github-hosted" and os.name == "nt"
TEMP, HOME, TOOL = Path(os.environ["RUNNER_TEMP"]), Path(os.environ["USERPROFILE"]), HERE / "New-SvSsh.ps1"
LINE = (HERE / "guide-line.txt").read_text("utf-8").strip()
SSH = Path(os.environ["SystemRoot"]) / "System32/OpenSSH"
H = wintypes.HANDLE; PW = "synthetic phrase 19"; FAILED = []
say = lambda *a: print(*a, flush=True)
sha = lambda p: hashlib.sha256(Path(p).read_bytes()).hexdigest()
hide = lambda s: re.sub(r"SHA256:\S+|[0-9a-fA-F]{32,}|(?:\d{1,3}\.){3}\d{1,3}", "#", s)
def ps(text, **env): return sp.run(["powershell.exe", "-NoProfile", "-Command", text], check=True, capture_output=True, text=True, env=dict(os.environ, **env)).stdout.strip()
SID = ps("[Security.Principal.WindowsIdentity]::GetCurrent().User.Value")
NAME = {SID: "ME", "S-1-5-18": "SYSTEM", "S-1-5-32-544": "Administrators"}
def administrator(): return ps("(New-Object Security.Principal.WindowsPrincipal ([Security.Principal.WindowsIdentity]::GetCurrent())).IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)") == "True"
def own_files():
    """New files belong to the account, as in an ordinary window."""
    api, kernel = ctypes.WinDLL("advapi32"), ctypes.WinDLL("kernel32"); kernel.GetCurrentProcess.restype = H
    api.OpenProcessToken.argtypes = [H, wintypes.DWORD, ctypes.POINTER(H)]; api.GetTokenInformation.argtypes = [H, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD, ctypes.POINTER(wintypes.DWORD)]
    api.SetTokenInformation.argtypes = [H, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD]; token, size, user = H(), wintypes.DWORD(), ctypes.create_string_buffer(256)
    assert api.OpenProcessToken(kernel.GetCurrentProcess(), 0x0088, ctypes.byref(token)) and api.GetTokenInformation(token, 1, user, 256, ctypes.byref(size))
    owner = ctypes.c_void_p.from_buffer(user); assert api.SetTokenInformation(token, 4, ctypes.byref(owner), ctypes.sizeof(owner))
def access(path):
    """(owner, {account: rights}, handed down from above or not)"""
    row = json.loads(ps("$a=Get-Acl -LiteralPath $env:P; $s=[Security.Principal.SecurityIdentifier]; ConvertTo-Json -Compress -Depth 4 @{o=$a.GetOwner($s).Value; r=@($a.GetAccessRules($true,$true,$s) | ForEach-Object { ,@($_.IdentityReference.Value,[string]$_.FileSystemRights,[string]$_.AccessControlType,$_.IsInherited) })}", P=str(path)))
    rows = row["r"] if isinstance(row["r"][0], list) else [row["r"]]
    return NAME.get(row["o"], row["o"]), sorted({(NAME.get(a, a), r, t, "inherited" if i else "direct") for a, r, t, i in rows})
CHECK = re.search(r'(?s)CHECK = r"""(.*?)"""', (HERE.parents[1] / "tools/node_bootstrap_windows.py").read_text("utf-8"))[1]
def product(path, only="0"):
    """The product's own rule for a private file on PC5: owned by this account, open to it, SYSTEM and Administrators alone."""
    r = sp.run(["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", CHECK], env=dict(os.environ, SV_CHECK_PATH=str(path), SV_OWNER_ONLY=only), capture_output=True, text=True, errors="replace")
    return r.returncode == 0
def line(owner=True, digest=None):
    """The guide's line. Only its two blanks are filled, and -Owner goes when the owner said no."""
    text = LINE
    for blank, v in (("<New-SvSsh.ps1의 경로>", str(TOOL)), ("<승인 해시>", digest or sha(TOOL))): assert text.count(blank) == 1; text = text.replace(blank, v)
    assert text.endswith(" -Owner"); return text if owner else text[:-7]
ASK = lambda a, b: [("(empty for no passphrase): ", a), ("same passphrase again: ", b)]
def guide(profile, owner=True, answers=None, digest=None):
    code, out = typed(line(owner, digest), (ASK(PW, PW) if answers is None else answers) if owner else (), setup=f"$env:USERPROFILE='{profile}'", limit=120); return code, out.replace("\r", "")
def names(profile): d = profile / "SvSsh"; return sorted(p.name for p in d.iterdir()) if d.exists() else None
FULL = ["issue", "issue.pub", "owner", "owner.pub", "relay", "relay.pub"]
def same(profile): return [(p.name, sha(p), access(p)) for p in sorted((profile / "SvSsh").iterdir())]
def refused(profile, label, **more):
    was = names(profile), same(profile); code, out = guide(profile, answers=(), **more); assert code and "SvSsh 폴더가 이미 있습니다. 바꾸지 않았습니다" in out.replace("\n", ""), hide(out)[-700:]
    assert (names(profile), same(profile)) == was; say("REFUSED", label, "| nothing changed")
def good(profile, label, owner=True):
    code, out = guide(profile, owner); assert code == 0 and re.search("(?m)^SSH KEYS OK$", out) and names(profile) == (FULL if owner else [n for n in FULL if "owner" not in n]), (code, hide(out)[-900:], names(profile)); say("OK", label)
def judge(profile, label):
    """The folder and the private keys: the product's rule. A public key may be read by anyone, but changed by these three alone."""
    d = profile / "SvSsh"; wide, wrong = False, []; seen = [(p, *access(p)) for p in (d, *sorted(d.iterdir()))]
    for p, owner, rows in seen: say("SEEN", label, p.name, "owner", owner, "|", "; ".join(" ".join((NAME.get(r[0], "Everyone" if r[0] == "S-1-1-0" else r[0]), *r[1:])) for r in rows))
    for p, owner, rows in seen:
        who = sorted({r[0] for r in rows}); others = [r for r in rows if r[0] not in NAME.values()]
        if owner != "ME" or any(r[2] != "Allow" for r in rows) or not any(r[0] == "ME" and r[1] in ("FullControl", "Modify, Synchronize") for r in rows): wrong.append((p.name, "owner or rights")); continue
        if p.suffix == ".pub":
            if any(r[0] != "S-1-1-0" or r[1] not in ("ReadAndExecute, Synchronize", "Read, Synchronize") for r in others): wrong.append((p.name, "others may change it"))
            continue
        ok, alone = product(p), product(p, "1"); wide |= not alone
        if others or not ok or alone != (who == ["ME"]): wrong.append((p.name, "the product's rule", ok, alone))
    assert not wrong, wrong
    say("RULE", label, "the product's rule for private files accepts the folder and each private key | also open to SYSTEM and Administrators:", wide); return wide
def setacl(path, aces):
    """Exactly these permissions, without the mark that they are handed down."""
    api, sd = ctypes.WinDLL("advapi32", use_last_error=True), ctypes.c_void_p()
    assert api.ConvertStringSecurityDescriptorToSecurityDescriptorW(ctypes.c_wchar_p("D:P" + aces.replace("ME", SID)), 1, ctypes.byref(sd), None) and api.SetFileSecurityW(ctypes.c_wchar_p(str(path)), 4, sd)
def remove(profile, label):
    """The guide's way back before anything went to the other PCs: the owner deletes the folder."""
    ps("Remove-Item -Recurse -LiteralPath $env:P", P=str(profile / "SvSsh")); assert names(profile) is None; say("OK", label, "the owner could delete the folder")
def profile(name, unmarked=False):
    d = HOME / name; d.mkdir(); setacl(d, "(A;OICI;FA;;;SY)(A;OICI;FA;;;BA)(A;OICI;FA;;;ME)") if unmarked else sp.run(["icacls", str(d), "/reset"], check=True, capture_output=True); return d
def parents():
    say("SEEN the account's own folder", access(HOME)); code, out = guide(HOME, answers=(), digest="0" * 64); assert code and "승인된 파일이 아닙니다" in out and names(HOME) is None; say("REFUSED another file than the approved one")
    good(HOME, "the account's own folder"); judge(HOME, "own folder"); refused(HOME, "a second time")
    plain = profile("pc5 marked"); good(plain, "a folder whose permissions are handed down, name with a space"); a = judge(plain, "marked")
    bare = profile("pc5 unmarked", True); good(bare, "a folder without that mark", owner=False); b = judge(bare, "unmarked"); say("SEEN SYSTEM and Administrators stay: marked", a, "unmarked", b)
    r = sp.run([str(SSH / "ssh-keygen.exe"), "-y", "-P", "", "-f", str(HOME / "SvSsh/relay")], capture_output=True, text=True); assert r.returncode == 0 and r.stdout.startswith("ssh-ed25519 "), (r.returncode, r.stderr[-200:])
    r = sp.run([str(SSH / "ssh-keygen.exe"), "-y", "-P", "", "-f", str(HOME / "SvSsh/owner")], capture_output=True); assert r.returncode; say("OK relay opens without a phrase, owner does not")
def use():
    """A real SSH server on this machine. The options are those of Test-NewLogin.ps1."""
    d = HOME / "SvSsh"; (TEMP / "keys-made").write_text("".join((d / n).read_text() for n in ("relay.pub", "owner.pub", "issue.pub"))); end = time.monotonic() + 150
    while not (TEMP / "server.pub").exists(): assert time.monotonic() < end, "no server"; time.sleep(1)
    time.sleep(1); host = (TEMP / "server.pub").read_text().split(); known = d / "known_hosts"
    ps("[IO.File]::WriteAllText($env:P + '\\scan.tmp',''); Remove-Item -LiteralPath ($env:P + '\\scan.tmp'); [IO.File]::AppendAllText($env:P + '\\known_hosts', $env:L + \"`n\")", P=str(d), L=f"127.0.0.1 {host[0]} {host[1]}"); say("OK the same account goes on writing in the folder, owner", access(known)[0])
    opts = lambda key, batch="yes": ["-F", "none", "-i", str(key), *(w for o in ("IdentitiesOnly=yes", "IdentityAgent=none", "BatchMode=" + batch, "PreferredAuthentications=publickey", "ConnectTimeout=10", "StrictHostKeyChecking=yes", "HostKeyAlgorithms=ssh-ed25519", f"UserKnownHostsFile={known}", "GlobalKnownHostsFile=none") for w in ("-o", o)), os.environ["USERNAME"] + "@127.0.0.1", "echo WAY-IN"]
    def enter(key): r = sp.run([str(SSH / "ssh.exe"), *opts(key)], input=b"", capture_output=True, timeout=60); return r.returncode, (r.stdout + r.stderr).decode("utf-8", "replace")
    for n in ("relay", "issue"): code, out = enter(d / n); assert code == 0 and "WAY-IN" in out, hide(out)[-600:]; say("OK", n, "enters a real SSH server")
    code, out = typed("& '" + str(SSH / "ssh.exe") + "' " + " ".join("'" + o + "'" for o in opts(d / "owner", "no")), [("Enter passphrase for key", PW)], limit=60); assert code == 0 and "WAY-IN" in out, hide(out)[-600:]; say("OK owner enters with its phrase")
    code, out = enter(HOME / "pc5 marked/SvSsh/relay"); assert code == 255 and "Permission denied" in out; say("REFUSED a key the server does not know")
    loose = TEMP / "loose"; shutil.copy(d / "relay", loose); sp.run(["icacls", str(loose), "/grant", "*S-1-5-32-545:R"], check=True, capture_output=True); code, out = enter(loose); assert code and re.search("UNPROTECTED|bad permissions", out), hide(out)[-600:]; say("REFUSED ssh.exe itself, a copy that other users can read. So it does look at the permissions above")
def stops():
    a = profile("pc5 stop one"); d = a / "SvSsh"   # the script's own first two steps, and then nothing more
    ps("New-Item -ItemType Directory $env:P | Out-Null; icacls $env:P /inheritance:r /grant:r \"*${env:M}:(OI)(CI)F\" | Out-Null", P=str(d), M=SID); refused(a, "an empty folder after a stop"); remove(a, "empty folder"); good(a, "the same line again after that"); remove(a, "finished folder")
    import winpty
    child = winpty.PtyProcess.spawn(["powershell.exe", "-NoLogo", "-NoProfile", "-ExecutionPolicy", "Bypass"], dimensions=(50, 2000)); got = ""; child.write(f"$env:USERPROFILE='{a}'\r"); child.write(line() + "\r"); end = time.monotonic() + 60
    while "(empty for no passphrase): " not in got: assert time.monotonic() < end, hide(got)[-600:]; got += child.read(4096)
    sp.run(["taskkill", "/T", "/F", "/PID", str(child.pid)], capture_output=True); end   # the window and everything in it, as when it is closed or the PC stops = time.monotonic() + 20
    while "ssh-keygen.exe" in sp.run(["tasklist"], capture_output=True, text=True, errors="replace").stdout:
        assert time.monotonic() < end, "ssh-keygen still runs after its window closed"; time.sleep(1)
    left = names(a); assert left == ["issue", "issue.pub", "relay", "relay.pub"], left; say("SEEN the window closed at the phrase. Left:", *left); refused(a, "keys without the owner's after a stop"); remove(a, "half made folder"); good(a, "the same line again after that"); remove(a, "finished folder")
    code, out = guide(a, answers=ASK("", "")); assert code and "암호가 비어 있어 owner를 지웠습니다. SvSsh 폴더를 지우고 다시 하세요" in out.replace("\n", "") and names(a) == ["issue", "issue.pub", "relay", "relay.pub"], hide(out)[-700:]; say("REFUSED an empty phrase, and the owner's key is gone"); refused(a, "after an empty phrase"); remove(a, "that folder"); good(a, "the same line again after that")
def server():
    """By the elevated part of the trial, never by the helper."""
    pub = (TEMP / "keys-made").read_text(); ps("Start-Service sshd"); conf = Path(os.environ["ProgramData"]) / "ssh"; f = conf / "administrators_authorized_keys"; f.write_text(pub)
    sp.run(["icacls", str(f), "/inheritance:r", "/grant:r", "*S-1-5-18:F", "*S-1-5-32-544:F"], check=True, capture_output=True); shutil.copy(conf / "ssh_host_ed25519_key.pub", TEMP / "server.tmp"); os.replace(TEMP / "server.tmp", TEMP / "server.pub"); say("SERVER Windows' own sshd runs here")
def ordinary():
    """The same account with its administrator rights taken out, as an ordinary window has it."""
    assert administrator(); import msvcrt
    api, kernel = ctypes.WinDLL("advapi32", use_last_error=True), ctypes.WinDLL("kernel32", use_last_error=True)
    class Start(ctypes.Structure): _fields_ = [("cb", wintypes.DWORD), ("r", wintypes.LPWSTR), ("desktop", wintypes.LPWSTR), ("title", wintypes.LPWSTR), *((n, wintypes.DWORD) for n in ("x", "y", "w", "h", "cw", "ch", "fill", "flags")), ("show", wintypes.WORD), ("r2", wintypes.WORD), ("r3", ctypes.c_void_p), ("i", H), ("o", H), ("e", H)]
    class Made(ctypes.Structure): _fields_ = [("process", H), ("thread", H), ("pid", wintypes.DWORD), ("tid", wintypes.DWORD)]
    kernel.GetCurrentProcess.restype = H; api.OpenProcessToken.argtypes = [H, wintypes.DWORD, ctypes.POINTER(H)]; kernel.WaitForSingleObject.argtypes = [H, wintypes.DWORD]; kernel.GetExitCodeProcess.argtypes = [H, ctypes.POINTER(wintypes.DWORD)]
    api.CreateRestrictedToken.argtypes = [H, wintypes.DWORD, *[wintypes.DWORD, ctypes.c_void_p] * 3, ctypes.POINTER(H)]; api.SetTokenInformation.argtypes = [H, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD]
    api.CreateProcessAsUserW.argtypes = [H, wintypes.LPCWSTR, wintypes.LPWSTR, ctypes.c_void_p, ctypes.c_void_p, wintypes.BOOL, wintypes.DWORD, ctypes.c_void_p, wintypes.LPCWSTR, ctypes.POINTER(Start), ctypes.POINTER(Made)]
    token, less, made, code = H(), H(), Made(), wintypes.DWORD(); start = Start(cb=ctypes.sizeof(Start), flags=0x100)
    log = open(TEMP / "ordinary.log", "wb"); none = open(os.devnull, "rb")
    for f in (log, none): os.set_handle_inheritable(msvcrt.get_osfhandle(f.fileno()), True)
    start.i = msvcrt.get_osfhandle(none.fileno()); start.o = start.e = msvcrt.get_osfhandle(log.fileno())
    sd, dacl, there, default = ctypes.c_void_p(), ctypes.c_void_p(), wintypes.BOOL(), wintypes.BOOL()
    assert api.ConvertStringSecurityDescriptorToSecurityDescriptorW(ctypes.c_wchar_p("D:(A;;GA;;;ME)(A;;GA;;;BA)(A;;GA;;;SY)".replace("ME", SID)), 1, ctypes.byref(sd), None) and api.GetSecurityDescriptorDacl(sd, ctypes.byref(there), ctypes.byref(dacl), ctypes.byref(default)) and there
    assert api.OpenProcessToken(kernel.GetCurrentProcess(), 0x00AB, ctypes.byref(token)) and api.SetTokenInformation(token, 6, ctypes.byref(dacl), ctypes.sizeof(dacl)), ctypes.get_last_error()
    assert api.CreateRestrictedToken(token, 4, 0, None, 0, None, 0, None, ctypes.byref(less)), ctypes.get_last_error()
    cmd = ctypes.create_unicode_buffer(sp.list2cmdline([sys.executable, "-u", "-B", str(Path(__file__).resolve()), "ordinary"]))
    assert api.CreateProcessAsUserW(less, None, cmd, None, None, True, 0, None, None, ctypes.byref(start), ctypes.byref(made)), ctypes.get_last_error()
    shown, done, served = 0, False, False
    while not done:
        done = kernel.WaitForSingleObject(made.process, 1000) == 0; text = (TEMP / "ordinary.log").read_bytes(); print(text[shown:].decode("utf-8", "replace").replace("\r", ""), end="", flush=True); shown = len(text)
        if not served and (TEMP / "keys-made").exists(): time.sleep(1); served = True; server()
    assert kernel.GetExitCodeProcess(made.process, ctypes.byref(code)) and code.value == 0, "the ordinary window's part failed"
def main():
    own_files(); os.environ.pop("PSModulePath", None)
    if sys.argv[1] == "start": ordinary(); say("PC5_SSH_KEYS_PASS"); return
    assert not administrator(); say("WINDOWS", ps("$PSVersionTable.PSVersion.ToString()"), "ssh", ps("(Get-Item $env:P).VersionInfo.FileVersion", P=str(SSH / "ssh.exe")), "| ordinary window, no administrator rights | helper", sha(TOOL)[:8])
    for f in (parents, use, stops):
        t = time.monotonic()
        try: f()
        except Exception as e: FAILED.append(f.__name__); say("WRONG", f.__name__, hide(str(e))[:1800], *(f"{x.lineno}" for x in traceback.extract_tb(e.__traceback__)[-3:]))
        say("DONE", f.__name__, round(time.monotonic() - t, 1))
    assert not FAILED, FAILED
if __name__ == "__main__": main()
