"""PC5 on a disposable Windows: the real files of its folder, the blocks as written. Docker Desktop is not here, so the two image files are read by the same tool but not loaded."""
import json, os, re, shutil, subprocess as sp, sys, winreg, zipfile
from pathlib import Path
from assemble import HERE, assemble, pool, digest, sha
from screen import typed
assert os.environ["RUNNER_ENVIRONMENT"] == "github-hosted" and os.name == "nt"
say = lambda *a: print(*a, flush=True); SHA, TREE = os.environ["PRODUCT"], os.environ["PRODUCT_TREE"]; TOP = Path(os.environ["RUNNER_TEMP"]) / "field"; TOP.mkdir(); HOME = Path(os.environ["USERPROFILE"]); ROOT = HOME / "SaintVisionIssuance"
def own_files():
    import ctypes; from ctypes import wintypes
    api, kernel = ctypes.WinDLL("advapi32", use_last_error=True), ctypes.WinDLL("kernel32", use_last_error=True); kernel.GetCurrentProcess.restype = wintypes.HANDLE
    api.OpenProcessToken.argtypes = [wintypes.HANDLE, wintypes.DWORD, ctypes.POINTER(wintypes.HANDLE)]; api.GetTokenInformation.argtypes = [wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD, ctypes.POINTER(wintypes.DWORD)]
    api.SetTokenInformation.argtypes = [wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD]; token, size, user = wintypes.HANDLE(), wintypes.DWORD(), ctypes.create_string_buffer(256)
    assert api.OpenProcessToken(kernel.GetCurrentProcess(), 0x0088, ctypes.byref(token)) and api.GetTokenInformation(token, 1, user, len(user), ctypes.byref(size))
    owner = ctypes.c_void_p.from_buffer(user); assert api.SetTokenInformation(token, 4, ctypes.byref(owner), ctypes.sizeof(owner))
own_files()   # the runner is elevated; PC5's owner is an ordinary account
B = json.loads((HERE / "blocks.json").read_text("utf-8"))["blocks"]
def go(name, *marks, values=(), put=(), cwd=None, limit=600):
    assert sha(B[name]["text"].encode()) == B[name]["sha256"]; text = B[name]["text"]
    for k, v in [*((f"'<{k}>'", f"'{v}'") for k, v in dict(values).items()), *dict(put).items()]: assert text.count(k) == 1, (name, k); text = text.replace(k, v)
    code, out = typed(text.rstrip("\n"), (), "chcp 949 | Out-Null\n[Console]::OutputEncoding=[Text.Encoding]::GetEncoding(949)" + (f"\nSet-Location -LiteralPath '{cwd}'" if cwd else ""), limit); flat = out.replace("\r", "").replace("\n", "")
    if code or not all(m in flat for m in marks): say("FAIL", name, code, marks, "\n" + re.sub(r"[0-9a-fA-F]{40,}", "#", out)[-2500:]); raise SystemExit(1)
    say("OK", name, B[name]["sha256"][:8], *marks)
with zipfile.ZipFile(TOP.parent / "nginx.zip") as z:
    assert digest(TOP.parent / "nginx.zip") == os.environ["NGINX"]; (TOP.parent / "in/nginx").mkdir()
    for n in ("nginx.exe", "conf/mime.types"): (TOP.parent / "in/nginx" / Path(n).name).write_bytes(z.read("nginx-1.30.9/" + n))
have = pool(TOP.parent / "in", HERE); PC5, PC1 = TOP / "PC5", TOP / "PC1"; pin = assemble("5", have, PC5); pin1 = assemble("1", have, PC1)
L5, L1 = ({l.split("  ")[1]: l.split("  ")[0] for l in (HERE / f"lists/PC{n}.sha256").read_text("utf-8").splitlines()} for n in "51")
import importlib.util; spec = importlib.util.spec_from_file_location("sender", PC5 / "pc1-delivery/pc1_delivery.py"); d = importlib.util.module_from_spec(spec); spec.loader.exec_module(d); work = TOP / "work"; work.mkdir()   # the sender runs on PC5
rows = d.prepare([PC1 / "kit", PC1 / "wheels", PC1 / "renewal/normal.tar", PC1 / "images", PC1 / "sv-access", PC1 / "guide"], dict(d.PINS, kit=pin1, guide=digest(PC1 / "guide/SHA256SUMS"), wheels=L1["wheels/SHA256SUMS"], approval=L1["images/approval.json"], renewal=L1["renewal/normal.tar"]), work); assert {r[0] for r in rows} == set(L1); say("OK the sender on Windows takes exactly the", len(rows), "files of PC1's list")
with winreg.CreateKey(winreg.HKEY_CURRENT_USER, r"Software\Python\PythonCore\3.14\InstallPath") as k: winreg.SetValueEx(k, "", 0, winreg.REG_SZ, str(Path(os.environ["FIELD_BASE"]).parent)); winreg.SetValueEx(k, "ExecutablePath", 0, winreg.REG_SZ, os.environ["FIELD_BASE"])
git = lambda *a: sp.run(["git", "-c", "core.autocrlf=false", *a], check=True, capture_output=True, text=True).stdout.strip(); src = TOP / "product"
git("clone", "-q", "--no-checkout", "--single-branch", "--no-tags", "--branch", "trial/next-final-19", "https://github.com/egparadise/SaintVision-Invion.git", str(src)); git("-C", str(src), "config", "core.autocrlf", "false"); git("-C", str(src), "checkout", "-q", "--detach", SHA)
ROOT.mkdir()
go("NB-194-2", "PC5_TOOLS_READY", put={"$Sha=''; $Tree=''; $Source=''; $Wheels=''; $ListSha=''": f"$Sha='{SHA}'; $Tree='{TREE}'; $Source='{src}'; $Wheels='{PC5 / 'wheels'}'; $ListSha='{L5['wheels/SHA256SUMS']}'"}, limit=900)
go("NB-INSTALL-4", "KIT_READY 6", cwd=PC5 / "custody"); python = Path(os.environ["LOCALAPPDATA"]) / "SaintVisionFieldVenv/Scripts/python.exe"
v = {"승인된 Python의 절대 경로": python, "PC5의 후보 Git 저장소 폴더의 절대 경로": src, "최종 승인 SHA 40자": SHA}
go("NB-314", "PC5_TOOLS_READY place", values=dict(v, **{"place 또는 check": "place", "도구 묶음 폴더의 절대 경로. check이면 -": PC5 / "kit"})); go("NB-314", "PC5_TOOLS_READY check", values=dict(v, **{"place 또는 check": "check", "도구 묶음 폴더의 절대 경로. check이면 -": "-"}))
I = ROOT / "sv-images"; [shutil.copyfile(p, I / p.name) for p in (PC5 / "images").iterdir()]
code = "import json,sys; from pathlib import Path; sys.path.insert(0,sys.argv[1]); import receive_images as r; d=Path(sys.argv[1]); a=json.loads((d/'approval.json').read_bytes()); assert r.archive(d/'node-image.tar',a['node']['tag'],a['revision'])==a['node'] and r.archive(d/'pc5-manager.tar',r.MANAGER['tag'],a['revision'])==a['manager']==r.MANAGER; print('IMAGE_FILES_AS_APPROVED 2, NOT LOADED')"
say(sp.run([python, "-B", "-c", code, str(I)], check=True, capture_output=True, text=True).stdout.strip())
# NB-442 as written; the engine behind it is a stand-in
home = Path(os.environ["ProgramFiles"]) / "Docker/Docker/resources/bin"; assert not (home / "docker.exe").exists(); home.mkdir(parents=True); want = json.loads((HERE / "workload.json").read_text())
sp.run(["powershell", "-NoProfile", "-Command", f"Add-Type -TypeDefinition (Get-Content -Raw -LiteralPath '{HERE / 'engine.cs'}') -OutputType ConsoleApplication -OutputAssembly '{home / 'docker.exe'}'"], check=True)
state = TOP / "engine.txt"; os.environ.update(STUB_STATE=str(state), STUB_ID=want["manifest"]); tag = "localhost/sv-workload-candidate:" + SHA; first = "other:1 sha256:" + "1" * 64 + "\n"; v442 = {"NB-255에 쓴 인수 폴더의 절대 경로": I, "가상 디스크, 저장 드라이브와 인수 드라이브의 여유 바이트 중 최솟값": "500000000000"}
def refuse(*marks, **more):
    text = B["NB-442"]["text"]
    for k, x in dict(v442, **more).items(): assert text.count(f"'<{k}>'") == 1; text = text.replace(f"'<{k}>'", f"'{x}'")
    code, out = typed(text.rstrip("\n"), (), "", 300); flat = out.replace("\r", "").replace("\n", "")
    if code != 1 or not all(m in flat for m in marks): say("FAIL NB-442 was to refuse", marks, code, out[-1500:]); raise SystemExit(1)
    say("OK NB-442 refuses", *marks)
state.write_text(first + f"{tag} sha256:{'2' * 64}\n", newline="\n"); kept = state.read_bytes(); refuse("WORKLOAD_STOP ValueError unapproved ID or revision"); assert state.read_bytes() == kept
state.write_text(first, newline="\n"); tar = I / "workload-image.tar"; raw = bytearray(tar.read_bytes()); raw[30_000_000] ^= 1; good = tar.read_bytes(); tar.write_bytes(raw); refuse("WORKLOAD_STOP"); assert state.read_text() == first; tar.write_bytes(good)
sp.run(["icacls", str(tar), "/grant", "*S-1-1-0:R"], check=True, capture_output=True); refuse("소유자 외 접근 권한이 있습니다"); sp.run(["icacls", str(tar), "/remove:g", "*S-1-1-0"], check=True, capture_output=True); assert state.read_text() == first
go("NB-442", f"WORKLOAD_IMAGE LOADED manifest {want['manifest']}", f"WORKLOAD_READY PC5 {SHA}", values=v442); assert state.read_text() == first + f"{tag} {want['manifest']}\n"; go("NB-442", f"WORKLOAD_IMAGE KEPT manifest {want['manifest']}", values=v442); assert state.read_text().count(tag) == 1; say("NB-442 PASSED WITH A STAND-IN ENGINE")
say("FIELD_FOLDER_PASSED PC5 list", pin)
