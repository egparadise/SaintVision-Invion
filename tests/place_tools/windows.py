"""NB-314 pasted unchanged into an open Windows PowerShell 5.1 window of a disposable machine. The one change is the pinned hash of the synthetic list."""
import ctypes, hashlib, json, os, re, shutil, subprocess as sp, sys
from ctypes import wintypes
from pathlib import Path
HERE = Path(__file__).resolve().parent; sys.path.insert(0, str(HERE))
from screen import typed
from standin import REAL, kit, sha
assert os.environ["RUNNER_ENVIRONMENT"] == "github-hosted" and os.name == "nt"
B = json.loads((HERE / "blocks.json").read_text("utf-8"))["blocks"]["NB-314"]; assert sha(B["text"].encode()) == B["sha256"]
TEMP, HOME, REPO, PY, COMMIT = Path(os.environ["RUNNER_TEMP"]) / "field a b", Path(os.environ["USERPROFILE"]), Path(os.environ["GITHUB_WORKSPACE"]), os.environ["FIELD_PYTHON"], os.environ["GITHUB_SHA"]
ROOT = HOME / "SaintVisionIssuance"; FIELD = ROOT / "field"; KIT = TEMP / "도구 묶음"; say = lambda *a: print(*a, flush=True); hide = lambda s: re.sub(r"[0-9a-fA-F]{32,}", "#", s)
def own_files():
    """The runner is elevated, so Administrators would own new files. PC5's owner is an ordinary account."""
    api, kernel = ctypes.WinDLL("advapi32", use_last_error=True), ctypes.WinDLL("kernel32", use_last_error=True); kernel.GetCurrentProcess.restype = wintypes.HANDLE
    api.OpenProcessToken.argtypes = [wintypes.HANDLE, wintypes.DWORD, ctypes.POINTER(wintypes.HANDLE)]; api.GetTokenInformation.argtypes = [wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD, ctypes.POINTER(wintypes.DWORD)]
    api.SetTokenInformation.argtypes = [wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD]; token, size, user = wintypes.HANDLE(), wintypes.DWORD(), ctypes.create_string_buffer(256)
    assert api.OpenProcessToken(kernel.GetCurrentProcess(), 0x0088, ctypes.byref(token)) and api.GetTokenInformation(token, 1, user, len(user), ctypes.byref(size))
    owner = ctypes.c_void_p.from_buffer(user); assert api.SetTokenInformation(token, 4, ctypes.byref(owner), ctypes.sizeof(owner))
own_files(); TEMP.mkdir(); PIN, ROWS, OUTSIDE = kit(KIT); assert B["text"].count(sha(REAL)) == 1; TEXT = B["text"].replace(sha(REAL), PIN); say("SWAPPED NB-314 only the pinned hash of the list")
def paste(step, src=None, commit=COMMIT, repo=REPO):
    text = TEXT
    for k, v in {"place 또는 check": step, "승인된 Python의 절대 경로": PY, "PC5의 후보 Git 저장소 폴더의 절대 경로": repo, "최종 승인 SHA 40자": commit, "도구 묶음 폴더의 절대 경로. check이면 -": src or ("-" if step == "check" else KIT)}.items():
        assert text.count(f"'<{k}>'") == 1, k; text = text.replace(f"'<{k}>'", f"'{v}'")
    code, out = typed(text.rstrip("\n"), (), "chcp 949 | Out-Null\n[Console]::OutputEncoding=[Text.Encoding]::GetEncoding(949)", 420); return code, out.replace("\r", "")
def good(label, want, *a, **k):
    code, out = paste(*a, **k); assert not code and all(w in out.replace("\n", "") for w in want), (label, code, hide(out)[-1500:]); say("OK NB-314", B["sha256"][:8], label); return out
def bad(label, want, *a, **k):
    code, out = paste(*a, **k); assert code and want in out.replace("\n", "") and "PC5_TOOLS_READY" not in out, (label, code, hide(out)[-1500:]); say("REFUSED NB-314", label)
def state(): return {str(p.relative_to(ROOT)): (p.stat().st_mtime_ns, sha(p.read_bytes())) for p in ROOT.rglob("*") if p.is_file()}
mine = [r.split(" ") for r in ROWS if r[0] == "5"]; custody = {ROOT / p: raw for (pcs, p), (raw, _) in OUTSIDE.items() if pcs == "5"}
product = [n for n in sp.run(["git", "ls-tree", "-r", "-z", "--name-only", COMMIT], check=True, capture_output=True, cwd=REPO).stdout.decode().split("\0") if n and not n.startswith("docs/")]; COUNT = f"{len(mine) + 1} {len(product)}"
def put(): [p.write_bytes(raw) for p, raw in custody.items()]
if sys.argv[1] == "place":
    bad("the private folder is not there", "SaintVisionIssuance 폴더가 없습니다", "place"); ROOT.mkdir()
    bad("check before anything", "the approved list is not here", "check"); bad("an unknown step", "차례, 커밋, 묶음 폴더를", "again"); bad("check with a kit", "차례, 커밋, 묶음 폴더를", "check", KIT); bad("a commit this copy does not have", "git could not read the approved commit", "place", commit="0" * 40)
    bad("the custody files are not placed yet", "missing: issuance_transfer.py", "place"); assert not FIELD.exists() and not (ROOT / "sv-tools").exists(); put(); at = KIT / "screen/screen.py"; keep = at.read_bytes()
    at.write_bytes(b"other"); bad("one file of the kit differs", "not the approved file in the kit: screen/screen.py", "place"); at.unlink(); bad("one file of the kit is missing", "not in the kit: screen/screen.py", "place"); at.write_bytes(keep); assert not FIELD.exists() and not (ROOT / "sv-tools").exists()
    out = good("everything is placed", ["COPY " + str(FIELD), "PC5_TOOLS_READY place " + COUNT], "place"); assert not list(ROOT.glob("field.new-*")) and not list(ROOT.rglob("*.part-*")) and not (FIELD / ".git").exists() and not (FIELD / "docs").exists()
    for _, _, _, want, _, place in mine: assert sha((ROOT / place).read_bytes()) == want, place
    for n in product: assert hashlib.sha1(b"blob %d\0" % (FIELD / n).stat().st_size + (FIELD / n).read_bytes()).hexdigest() == sp.run(["git", "rev-parse", f"{COMMIT}:{n}"], capture_output=True, text=True, cwd=REPO).stdout.strip() if n.startswith("tools/pc5") or n.endswith(".gitattributes") else (FIELD / n).is_file(), n
    acl = sp.run(["powershell.exe", "-NoProfile", "-Command", f"(Get-Acl '{ROOT / 'sv-images'}').Access.IdentityReference.Value; '--'; (Get-Acl '{ROOT / 'sv-images/receive_images.py'}').Access.IdentityReference.Value"], check=True, capture_output=True, text=True).stdout.split()
    assert len(acl) == 3 and acl[0] == acl[2] and acl[1] == "--", "the image folder is not the owner's alone"; say("OK NB-314 the image folder and its tool are the owner's alone")
    done = state(); good("placed again, nothing is written", ["PC5_TOOLS_READY place " + COUNT], "place"); assert state() == done
    good("check", ["PC5_TOOLS_READY check " + COUNT], "check"); assert state() == done
else:
    ROOT.mkdir(); put(); good("everything is placed", ["PC5_TOOLS_READY place " + COUNT], "place"); done = state()
    for label, path, want in (("a tool", ROOT / "sv-tools/boot_sign.py", "sv-tools\\boot_sign.py"), ("a field tool", FIELD / "fieldtrial/sv_round.py", "field\\fieldtrial\\sv_round.py"), ("a product file", FIELD / "tools/pc5_manager.py", "field\\tools\\pc5_manager.py"), ("a custody file", ROOT / "owner_vault.py", "owner_vault.py")):
        raw = path.read_bytes(); path.write_bytes(raw + b"#"); bad(label + " was changed", "another file is already there: " + want, "check"); bad(label + " was changed, place does not repair it", "another file is already there: " + want, "place"); assert path.read_bytes() == raw + b"#"; path.unlink(); bad(label + " is gone", "missing: " + want.replace("field\\tools\\", "field/tools/"), "check"); path.write_bytes(raw)
    (FIELD / "tools/json.py").write_text("x"); bad("a stranger in the copy", "not approved: field\\tools\\json.py", "check"); (FIELD / "tools/json.py").unlink()
    (FIELD / "tools/x.part-1").write_text("x"); bad("a stranger with a working name in the copy", "not approved: field\\tools\\x.part-1", "check"); (FIELD / "tools/x.part-1").unlink()
    os.link(FIELD / "tools/pc5_manager.py", HOME / "second"); bad("a product file with a second name", "a file has a second name", "check"); (HOME / "second").unlink()
    one = str(FIELD / "tools/pc5_manager.py"); sp.run(["icacls", one, "/grant", "*S-1-5-32-545:M"], check=True, capture_output=True); bad("others may change one product file", "STOP Windows owner, ACL or link check failed", "check"); sp.run(["icacls", one, "/remove:g", "*S-1-5-32-545"], check=True, capture_output=True)
    for p in (ROOT / "sv-tools/boot_sign.py", FIELD / "fieldtrial/s14.py", ROOT / "place_public.py"): p.unlink()
    good("after a stop halfway the rest is placed", ["PC5_TOOLS_READY place " + COUNT], "place"); assert {k: v[1] for k, v in state().items()} == {k: v[1] for k, v in done.items()}
    sp.run(["icacls", str(ROOT / "sv-tools"), "/grant", "*S-1-5-32-545:(OI)(CI)M"], check=True, capture_output=True); bad("others may change the tools", "STOP Windows owner, ACL or link check failed", "check"); (ROOT / "sv-tools/boot_sign.py").rename(HOME / "kept"); bad("others may change the tools, nothing is placed", "STOP Windows owner, ACL or link check failed", "place"); assert not (ROOT / "sv-tools/boot_sign.py").exists(); (HOME / "kept").rename(ROOT / "sv-tools/boot_sign.py"); sp.run(["icacls", str(ROOT / "sv-tools"), "/remove:g", "*S-1-5-32-545"], check=True, capture_output=True)
    (ROOT / "sv-tools-work/part-old").write_text("x"); good("a leftover of an earlier stop is shown and kept", ["LEFT FROM AN EARLIER STOP, KEEP IT: sv-tools-work\\part-old", "PC5_TOOLS_READY check " + COUNT], "check"); assert (ROOT / "sv-tools-work/part-old").exists()
    good("check at the end", ["PC5_TOOLS_READY check " + COUNT], "check")
say("PASS", sys.argv[1])
