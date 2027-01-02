"""NB-443 and NB-445 as written, pasted into a real Windows PowerShell 5.1 window. The engine behind the named pipe and docker.exe are stand-ins: no Docker Desktop is here. Nothing here is a site value."""
import json, os, subprocess as sp, sys, time, winreg
from pathlib import Path
from screen import typed
assert os.environ["RUNNER_ENVIRONMENT"] == "github-hosted" and os.name == "nt"
HERE = Path(__file__).resolve().parent; say = lambda *a: print(*a, flush=True); TOP = Path(os.environ["RUNNER_TEMP"]) / "store"; TOP.mkdir(); STATE = TOP / "state.json"; ROOT = Path(os.environ["USERPROFILE"]) / "SaintVisionIssuance"; BOX = ROOT / "pc5-store"
def own_files():
    import ctypes; from ctypes import wintypes
    api, kernel = ctypes.WinDLL("advapi32", use_last_error=True), ctypes.WinDLL("kernel32", use_last_error=True); kernel.GetCurrentProcess.restype = wintypes.HANDLE
    api.OpenProcessToken.argtypes = [wintypes.HANDLE, wintypes.DWORD, ctypes.POINTER(wintypes.HANDLE)]; api.GetTokenInformation.argtypes = [wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD, ctypes.POINTER(wintypes.DWORD)]
    api.SetTokenInformation.argtypes = [wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD]; token, size, user = wintypes.HANDLE(), wintypes.DWORD(), ctypes.create_string_buffer(256)
    assert api.OpenProcessToken(kernel.GetCurrentProcess(), 0x0088, ctypes.byref(token)) and api.GetTokenInformation(token, 1, user, len(user), ctypes.byref(size))
    owner = ctypes.c_void_p.from_buffer(user); assert api.SetTokenInformation(token, 4, ctypes.byref(owner), ctypes.sizeof(owner))
own_files()   # the runner is elevated; PC5's owner is an ordinary account
with winreg.CreateKey(winreg.HKEY_CURRENT_USER, r"Software\Python\PythonCore\3.14\InstallPath") as k: winreg.SetValueEx(k, "", 0, winreg.REG_SZ, str(Path(os.environ["FIELD_BASE"]).parent)); winreg.SetValueEx(k, "ExecutablePath", 0, winreg.REG_SZ, os.environ["FIELD_BASE"])
B = json.loads((HERE / "blocks.json").read_text("ascii")); SETUP = "chcp 949 | Out-Null\n[Console]::OutputEncoding=[Text.Encoding]::GetEncoding(949)"
def paste(name, values, want, *marks, answers=()):
    text = B[name]
    for k, v in values.items(): assert text.count(f"'<{k}>'") == 1, k; text = text.replace(f"'<{k}>'", f"'{v}'")
    code, out = typed(text.rstrip("\n"), answers, SETUP, 300); flat = out.replace("\r", "").replace("\n", "")
    if code != want or not all(m in flat for m in marks) or "SECRET-OF-THE-TOOL" in flat: say("FAIL", name, values, code, marks, "\n" + out[-2500:]); raise SystemExit(1)
    say("OK", name, want, *marks)
def step(s, want, *marks, word=None, free="0", inside="none"):
    paste("NB-443", {"record, save, new, check, back, old 중 하나": s, "가상 디스크, 저장 드라이브와 C 드라이브의 여유 바이트 중 최솟값. save가 아니면 0": free, "총괄이 정해 준 PC5_INSIDE의 64자. 없었으면 none": inside}, want, *marks, answers=[(word + "를 적으세요" if s == "new" else word + "을 적으세요", word)] if word and word != "no" else [("적으세요", "no")] if word else ())
image = lambda n: {"Id": "sha256:" + n * 64, "Os": "linux", "Architecture": "amd64", "Size": 1000, "Config": {"Cmd": ["run"]}, "RootFS": {"Layers": ["sha256:" + n * 64]}}
tool = lambda n, i, vol, ref: {"Id": i * 64, "Name": "/" + n, "Path": "/bin/run", "Image": image(i)["Id"], "State": {"Status": "running", "Running": True, "StartedAt": "2027-01-0" + i}, "Config": {"Hostname": i * 12, "Image": ref, "Env": ["PASSWORD=SECRET-OF-THE-TOOL", "이름=값"], "Cmd": ["run"]},
  "HostConfig": {"NetworkMode": "bridge", "Binds": [vol + ":/data", r"C:\Users\x\my folder:/folder:ro"], "PortBindings": {"80/tcp": [{"HostIp": "", "HostPort": "8080"}]}, "RestartPolicy": {"Name": "always"}}, "Mounts": [{"Type": "volume", "Name": vol, "Source": "/v/" + vol, "Destination": "/data", "RW": True}, {"Type": "bind", "Source": r"C:\Users\x\my folder", "Destination": "/folder", "RW": False}], "NetworkSettings": {"Networks": {"bridge": {"Aliases": None}}}, "Changes": [{"Path": "/data", "Kind": 1}]}
state = {"store": "classic", "log": [], "volumes": [{"Name": v, "Driver": "local", "Mountpoint": "/v/" + v, "CreatedAt": "t"} for v in ("one", "two")], "networks": [{"Name": "bridge", "Id": "b"}], "classic": {"containers": [tool("tool-one", "1", "one", "one:5"), tool("tool-two", "2", "two", "two")], "images": {"one:5": image("1"), "two:latest": image("2")}}, "containerd": {"containers": [], "images": {}}}
def put(change): s = json.loads(STATE.read_text("utf-8")); change(s); STATE.write_text(json.dumps(s), "utf-8")
log = lambda: [x for x in json.loads(STATE.read_text("utf-8"))["log"] if not x.startswith("GET")]
STATE.write_text(json.dumps(state), "utf-8"); engine = sp.Popen([sys.executable, "-u", str(HERE / "pipe_engine.py"), str(STATE)]); time.sleep(3); assert engine.poll() is None
step("record", 1, "NB-314의 place가 먼저입니다"); me = sp.run(["whoami", "/user", "/fo", "csv", "/nh"], capture_output=True, text=True, check=True).stdout.strip().split('","')[1].strip('"')
sp.run(["powershell", "-NoProfile", "-Command", f"$a=New-Object Security.AccessControl.DirectorySecurity; $a.SetSecurityDescriptorSddlForm('O:{me}D:P(A;OICI;FA;;;{me})'); [void][IO.Directory]::CreateDirectory('{ROOT}',$a)"], check=True)
step("save", 1, "record가 먼저입니다"); step("record", 0, "PC5_RECORD WRITTEN", "PC5_INSIDE 0 none"); assert log() == []; (BOX / "before.json").rename(TOP / "clean.json")
put(lambda s: s["classic"]["containers"][1]["Changes"].append({"Path": "/opt/자료", "Kind": 1})); step("record", 1, "PC5_INSIDE 1 ", "PC5_INSIDE 줄만 보내고 기다립니다"); inside = json.loads((BOX / "before.json").read_bytes())["inside"]; assert log() == []
step("save", 1, "아무것도 바꾸지 않았습니다", word="no", free="900000000000", inside=inside); assert log() == []; step("save", 1, "was not decided", word="STOP", free="900000000000"); assert log() == []
sp.run(["icacls", str(BOX / "before.json"), "/grant", "*S-1-1-0:R"], check=True, capture_output=True); step("save", 1, "기록을 다른 계정이 볼 수 있습니다", free="900000000000", inside=inside); sp.run(["icacls", str(BOX / "before.json"), "/remove:g", "*S-1-1-0"], check=True, capture_output=True)
step("save", 0, "PC5_TOOLS_SAVED 2 COPIES 3 STOPPED 2", word="STOP", free="900000000000", inside=inside); put(lambda s: s.update(store="containerd")); step("new", 0, "PC5_STORE_NEW containerd TOOLS 2", word="MAKE", inside=inside)
s = json.loads(STATE.read_text("utf-8")); assert [(c["Name"], c["HostConfig"], c["Config"]["Env"]) for c in s["containerd"]["containers"]] == [(c["Name"], c["HostConfig"], c["Config"]["Env"]) for c in s["classic"]["containers"]]; say("OK the same settings went through the pipe, Korean and Windows folders included")
step("check", 0, "PC5_STORE_NEW"); step("back", 0, "PC5_TOOLS_STOPPED 2", word="BACK"); put(lambda s: s.update(store="classic")); step("old", 0, "PC5_STORE_OLD classic TOOLS 2"); assert not any("DELETE" in x or "prune" in x for x in log()); say("LOG", log()); engine.terminate()
# NB-445
REV = os.environ["PRODUCT"]; home = Path(os.environ["ProgramFiles"]) / "Docker/Docker/resources/bin"; assert not (home / "docker.exe").exists(); home.mkdir(parents=True)
sp.run(["powershell", "-NoProfile", "-Command", f"Add-Type -TypeDefinition (Get-Content -Raw -LiteralPath '{HERE / 'five.cs'}') -OutputType ConsoleApplication -OutputAssembly '{home / 'docker.exe'}'"], check=True)
new = ("containerd", "sha256:d5c8091c68557c102431a649c1ec8565f37bad741f4e832ab4f61c1829fbec74", "sha256:3d713bcd8017f0acd15e4db7baa24589f0f77db267fe1ccac216c9d8a5d01b29"); old = ("classic", "sha256:942ac125d978ecdc059846770f4aa938a822bacc00988b19478d6f729e57da24", "sha256:d7157cbfdc5fe3bd5939acc4722a34510fabc57b88130f76ce38eaf71221cddb")
def five(rows, want, *marks):
    os.environ["STUB_FIVE"] = " ".join(rows[4]); paste("NB-445", {f"PC{n}의 SV_IMAGES 줄 전체": f"SV_IMAGES PC{n} {REV[:8]} {r[0]} {r[1][7:15]} {r[2][7:15]}" if r else "" for n, r in enumerate(rows[:4], 1)}, want, *marks)
five([new] * 5, 0, "FIVE_IMAGES_SAME containerd " + new[1] + " " + new[2]); five([old] * 5, 0, "FIVE_IMAGES_SAME classic"); five([new] * 4 + [old], 1, "노드 이미지 번호가 다섯 대에서 하나가 아닙니다"); five([old] + [new] * 4, 1, "하나가 아닙니다"); five([new, None, new, new, new], 1, "PC2의 줄이 없거나 다릅니다")
five([new, new, (new[0], "sha256:" + "1" * 64, new[2]), new, new], 1, "PC3의 노드 이미지가 승인된 것이 아닙니다"); five([new, new, new, (new[0], new[1], old[2]), new], 1, "PC4의 작업 이미지가 승인된 것이 아닙니다"); five([new] * 4 + [(new[0], new[1][:-1] + "0", new[2])], 1, "PC5의 노드 이미지가 승인된 것이 아닙니다"); five([new] * 4 + [(new[0], new[1], "-")], 1, "PC5의 Docker나 이미지를 읽지 못했습니다")
say("SWITCH_WINDOWS_PASSED WITH STAND-INS")
