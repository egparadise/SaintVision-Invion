"""Hosted Windows only: the one pasted block that prepares the observation, with a real installer, task and console."""
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import threading
import time
import urllib.request
from pathlib import Path

from winpty import PtyProcess

assert os.environ["GITHUB_ACTIONS"] == "true" and os.environ["RUNNER_ENVIRONMENT"] == "github-hosted"
VERSION = sys.argv[1]
TEMP, PD = Path(os.environ["RUNNER_TEMP"]), Path(os.environ["ProgramData"])
ROOT, PRODUCT = PD / "SaintVisionObserver", Path("product").resolve()
COPY = TEMP / "배포 사본 3"
FIELD = COPY / "fieldtrial"
SERVICE = Path(os.environ["SystemRoot"]) / "ServiceProfiles/LocalService/SaintVisionObserver"
SECRET = "trial-only-" + os.urandom(12).hex()
bad = 0


def ok(name, good, note=""):
    global bad
    bad += not good
    print(("ok   " if good else "FAIL ") + name, str(note)[-900:] if not good else "", flush=True)


def sha(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


for f in ("tools/external_monotonic_observer.py", "tools/pc5_observer_task.py", "deploy/release/pc5-observer.ps1"):
    (COPY / f).parent.mkdir(parents=True, exist_ok=True)
    (COPY / f).write_bytes(subprocess.run(["git", "-C", str(PRODUCT), "show", "HEAD:" + f], capture_output=True, check=True).stdout)
FIELD.mkdir()
shutil.copy("Initialize-Observer.ps1", FIELD)
installer = TEMP / "python 꾸러미"


def packages(folder, version, only=("core", "exe", "lib")):
    folder.mkdir(exist_ok=True)
    for part in only:
        urllib.request.urlretrieve(f"https://www.python.org/ftp/python/{version}/amd64/{part}.msi", folder / (part + ".msi"))
    return folder


packages(installer, VERSION)
names = ["NODE-A", "NODE-B", "NODE-C", "NODE-D", "NODE-E"]
ids = ["nod_" + c * 26 for c in "ABCDE"]
ca = str(ROOT / "ca.pem")
targets = json.loads((PRODUCT / "tools/external_monotonic_observer.targets.example.json").read_bytes())
targets["inventoryRevision"] = "sha256:" + "1" * 64
targets["service"]["caFile"] = ca
reader = dict(tokenUrl="https://login.example/token", apiBaseUrl="https://portal.example", projectId=None, clientId="node-observer",
              clientSecretFile=str(SERVICE / "client-secret"), caFile=ca, nodes=dict(zip(names, ids)))
pattern = re.search(r"_PROJECT_ID = re\.compile\(r?\"([^\"]+)\"", (COPY / "tools/external_monotonic_observer.py").read_text("utf-8"))
reader["projectId"] = next(x for x in ("prj_" + "A" * 26, "11111111-1111-4111-8111-111111111111", "project-a") if re.fullmatch(pattern[1], x))
relay = Path.home() / "SaintVisionIssuance/relay.json"
relay.parent.mkdir(exist_ok=True)
relay.write_text(json.dumps(dict(nodes={f"node{i + 1}": n for i, n in enumerate(ids)})))
subprocess.run(["openssl", "req", "-x509", "-newkey", "ed25519", "-nodes", "-keyout", str(TEMP / "x.key"), "-out", str(TEMP / "x.pem"), "-subj", "/CN=trial", "-days", "2"], check=True)      # the bundled openssl does not take a Korean path
(FIELD / "observer-ca.pem").write_bytes((TEMP / "x.pem").read_bytes())


def place(version=VERSION, alias="없음", more=(), t=None, r=None, bom=False, parts=None):
    """What the agent leaves on the disk, with the hashes in the filled copy. Returns the hash the owner types."""
    (FIELD / "observer-targets.json").write_bytes((b"\xef\xbb\xbf" if bom else b"") + json.dumps(t or targets).encode())
    (FIELD / "observer-reader.json").write_bytes(json.dumps(r or reader).encode())
    rows = {"Python 판 (64비트 CPython 3.14의 정확한 판)": version, "자기 관측 별칭 (승인받은 경우만. 없으면 `없음`)": alias,
            "`deploy/release/pc5-observer.ps1`의 SHA-256": sha(COPY / "deploy/release/pc5-observer.ps1"),
            **{n + "의 SHA-256": sha(FIELD / ("observer-" + n)) for n in ("targets.json", "reader.json", "ca.pem")},
            **{f.name + "의 SHA-256": sha(f) for f in (parts or installer).iterdir()}, **dict(more)}
    doc = FIELD / "observer-registration.md"
    doc.write_text("".join(f"| {k} | `{v}` |\n" for k, v in rows.items()), encoding="utf-8")
    return sha(doc)


BLOCK = Path("prepare.ps1.txt").read_text("utf-8")


def block(doc, answers=(), setup="-", timeout=400, **other):
    text = BLOCK
    for blank, value in {"<fieldtrial이 든 배포 사본 폴더의 절대 경로>": str(COPY), "<승인 기록에 적힌 채운 사전 등록 사본의 SHA-256 64자>": doc,
                         "<python.org 꾸러미 세 개가 든 폴더의 절대 경로. 관측용 Python이 이미 있으면 ->": str(setup)}.items():
        assert text.count(blank) == 1, blank
        text = text.replace(blank, value)
    for a, b in other.items():
        text = text.replace(sha(FIELD / "Initialize-Observer.ps1"), b)
    file = TEMP / "pasted.ps1"
    file.write_text(text, encoding="utf-8-sig")
    env = {k: v for k, v in os.environ.items() if k.upper() != "PSMODULEPATH"}
    child, seen = PtyProcess.spawn(["powershell.exe", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(file)], dimensions=(60, 220), env=env), []

    def pump():
        try:
            while True:
                seen.append(child.read(4096))
        except EOFError:
            pass
    threading.Thread(target=pump, daemon=True).start()
    show = lambda: re.sub(r"\x1b(\][^\x07]*\x07|\[[0-9;?]*[ -/]*[@-~])", "", "".join(seen))
    at, left, end = 0, list(answers), time.monotonic() + timeout
    while child.isalive() and time.monotonic() < end:
        found = left and re.search(left[0][0], show()[at:])
        if found:
            at += found.end()
            time.sleep(0.4)
            child.write(left.pop(0)[1] + "\r\n")
        time.sleep(0.1)
    alive = child.isalive()
    if alive:
        child.terminate(force=True)
    time.sleep(0.5)
    return None if alive else child.exitstatus, show()


MATCH, PASTE = (r"MATCH를 적으세요: ?", "MATCH"), (r"비밀값을 붙여[^\n]*: ?", SECRET)
untouched = lambda: not ROOT.exists() and not SERVICE.exists()
good = place()
code, out = block("0" * 64)
ok("사본 해시가 다르면 시작 안 함", code and "승인된 것과 다릅니다" in out and untouched(), out)
code, out = block(place(more={"관측 명령의 인자": "<확정 뒤 채움>"}))
ok("빈칸이 남은 사본 거절", code and "빈칸이 남아" in out and untouched(), out)
code, out = block(place(version="3.12.10"))
ok("3.14가 아닌 등록 거절", code and "3.14가 아닙니다" in out and untouched(), out)
code, out = block(place())
ok("Python이 없으면 설치 파일을 달라고 함", code and "관측용 Python이 없습니다" in out and untouched(), out)
KEYS = """$k='HKLM:/SOFTWARE/Microsoft/Windows/CurrentVersion/Uninstall','HKLM:/SOFTWARE/WOW6432Node/Microsoft/Windows/CurrentVersion/Uninstall','HKCU:/SOFTWARE/Microsoft/Windows/CurrentVersion/Uninstall'
Get-ChildItem $k | Get-ItemProperty | Where-Object DisplayName -like 'Python 3*' | ForEach-Object { $_.PSChildName + $_.DisplayName + $_.DisplayVersion }
Get-ChildItem HKLM:/SOFTWARE/Python,HKCU:/SOFTWARE/Python -Recurse | Get-ItemProperty | Out-String"""
ps = lambda text: subprocess.run(["powershell.exe", "-NoProfile", "-Command", text], capture_output=True, text=True, env={k: v for k, v in os.environ.items() if k.upper() != "PSMODULEPATH"}).stdout
mine = TEMP / "mine.exe"        # and has one for its user only, as that PC does
urllib.request.urlretrieve("https://www.python.org/ftp/python/3.14.7/python-3.14.7-amd64.exe", mine)
print("per-user 3.14.7:", subprocess.run([mine, "/quiet", "InstallAllUsers=0", "Include_launcher=0", "Include_test=0", "Include_doc=0"]).returncode)
MINE = Path(os.environ["LOCALAPPDATA"]) / "Programs/Python/Python314/python.exe"
assert MINE.exists()
before = ps(KEYS)
assert "3.14.7" in before
fake = TEMP / "fake"
shutil.copytree(installer, fake)
raw = bytearray((fake / "lib.msi").read_bytes())
raw[len(raw) // 2:len(raw) // 2 + 16] = os.urandom(16)
(fake / "lib.msi").write_bytes(raw)
code, out = block(place(), setup=fake)
ok("등록한 해시와 다른 꾸러미 거절", code and "lib.msi이 사전 등록의 해시와 다릅니다" in out and untouched(), out)
code, out = block(place(parts=fake), setup=fake)
ok("서명이 깨진 설치 파일 거절", code and "서명이" in out and untouched(), out)
mixed = TEMP / "mixed"
shutil.copytree(installer, mixed)
packages(mixed, "3.14.7", ["lib"])
code, out = block(place(parts=mixed), setup=mixed)
ok("한 꾸러미만 다른 판이어도 거절", code and "lib.msi" in out and "등록한 판" in out and untouched(), out)
(mixed / "lib.msi").unlink()
code, out = block(place(), setup=mixed)
ok("꾸러미가 빠지면 거절", code and "파일이 없습니다" in out and untouched(), out)
code, out = block(place(version="3.14.0"), setup=installer)
ok("등록과 다른 판의 설치 파일 거절", code and "등록한 판" in out and untouched(), out)
theirs = Path(os.environ["ProgramFiles"]) / "SaintVisionPython314.new"        # whose it is nobody knows
theirs.mkdir()
(theirs / "keep.txt").write_text("keep")
code, out = block(place(bom=True), setup=installer)
ok("모르는 .new 폴더는 그대로 두고, 이번에 쓴 임시 폴더만 없어짐", [x.name for x in theirs.parent.glob("SaintVisionPython314*")] == ["SaintVisionPython314", theirs.name] and (theirs / "keep.txt").read_text() == "keep", list(theirs.parent.glob("SaintVisionPython314*")))
ok("설치한 뒤 BOM 있는 설정 거절", code and "BOM" in out and not ROOT.exists(), out)
ok("다른 Python의 등록은 하나도 바뀌지 않음", ps(KEYS) == before)
ok("사용자별 3.14.7은 그대로", "3.14.7" in subprocess.run([MINE, "-V"], capture_output=True, text=True).stdout)
python = Path(os.environ["ProgramFiles"]) / "SaintVisionPython314/python.exe"
ok("관측용 Python이 생김", python.exists() and VERSION in subprocess.run([python, "-V"], capture_output=True, text=True).stdout)
other = dict(reader, nodes=dict(zip(names, ids[:4] + ["nod_" + "F" * 26])))
code, out = block(place(r=other))
ok("창설한 노드와 다르면 거절", code and "다섯 노드와 다릅니다" in out and not ROOT.exists(), out)
code, out = block(place(r=dict(reader, clientSecretFile="C:\\secret.txt")))
ok("비밀값의 자리가 다르면 거절", code and "clientSecretFile" in out and not ROOT.exists(), out)
subprocess.run(["icacls", str(python.parent), "/grant", "*S-1-5-32-545:(OI)(CI)M"], check=True, capture_output=True)
code, out = block(place())
ok("일반 사용자가 바꿀 수 있는 Python 거절", code and "일반 사용자가 바꿀 수 있는" in out and not ROOT.exists(), out)
subprocess.run(["icacls", str(python.parent), "/remove:g", "*S-1-5-32-545"], check=True, capture_output=True)
dll = next(python.parent.glob("python314.dll"))
subprocess.run(["icacls", str(dll), "/grant", "*S-1-5-32-545:M"], check=True, capture_output=True)
code, out = block(place())
ok("DLL 하나만 바꿀 수 있어도 거절", code and "python314.dll" in out and "일반 사용자가 바꿀 수 있는" in out and not ROOT.exists(), out)
subprocess.run(["icacls", str(dll), "/remove:g", "*S-1-5-32-545"], check=True, capture_output=True)
subprocess.run(["icacls", str(python.parent / "Lib/json/decoder.py"), "/setowner", "*S-1-5-32-545"], check=True, capture_output=True)
code, out = block(place())
ok("Lib 안의 파일 하나가 관리자 소유가 아니어도 거절", code and "decoder.py" in out and "관리자 소유가 아닙니다" in out and not ROOT.exists(), out)
subprocess.run(["icacls", str(python.parent / "Lib/json/decoder.py"), "/setowner", "*S-1-5-32-544"], check=True, capture_output=True)
link = python.parent / "Lib/linked"
subprocess.run(["cmd", "/c", "mklink", "/J", str(link), str(TEMP)], check=True, capture_output=True)
code, out = block(place())
ok("Lib 안의 연결된 폴더 거절", code and "연결된 경로입니다" in out and not ROOT.exists(), out)
link.rmdir()
code, out = block(place(), [(MATCH[0], "no")])
ok("화면의 값을 확인하지 않으면 멈춤", code and "놓지 않았습니다" in out and not ROOT.exists(), out)
ok("프로젝트와 다섯 줄을 보여 줌", reader["projectId"] in out and all(a in out and i in out for a, i in zip(names, ids)), out)
code, out = block(place(), [MATCH, (PASTE[0], "short")])
ok("짧은 비밀값은 적지 않음", code and "모양이 이상" in out and not (SERVICE / "client-secret").exists(), out)
HIDDEN = SERVICE / "client-secret"
icacls = lambda path: subprocess.run(["icacls", str(path)], capture_output=True).stdout


def kept(name, why="권한이 정한 것과 다릅니다"):
    """Refused twice before the secret is asked for, with nothing written, removed or given other rights."""
    look = lambda: (icacls(SERVICE), sorted((x.name, x.read_bytes(), icacls(x)) for x in SERVICE.iterdir()))
    was = look()
    for turn in ("", " 다시 해도"):
        code, out = block(place(), [MATCH])
        ok(name + turn, code and why in out and "붙여 넣으세요" not in out and look() == was, out)


shutil.rmtree(SERVICE)
SERVICE.mkdir()
(SERVICE / "theirs.txt").write_text("theirs")
kept("권한을 물려받은 전부터 있던 폴더는 보존하고 거절")
shutil.rmtree(SERVICE)
ok("폴더를 새로 만드는 데까지 감", "모양이 이상" in block(place(), [MATCH, (PASTE[0], "short")])[1] and SERVICE.exists())
subprocess.run(["icacls", str(SERVICE), "/grant", "*S-1-5-32-545:R"], check=True, capture_output=True)
kept("다른 계정이 읽는 폴더 거절")
subprocess.run(["icacls", str(SERVICE), "/remove:g", "*S-1-5-32-545", "*S-1-5-19"], check=True, capture_output=True)
kept("관측 계정이 읽지 못하는 폴더 거절")
SERVICE.rmdir()
subprocess.run(["cmd", "/c", "mklink", "/J", str(SERVICE), str(theirs)], check=True, capture_output=True)
kept("연결된 폴더 거절", "연결된 경로입니다")
SERVICE.rmdir()
code, out = block(place(), [MATCH, PASTE])
ok("없으면 새로 만들어 끝냄", code == 0 and "OBSERVER PREPARED" in out and HIDDEN.read_bytes() == SECRET.encode(), out)
subprocess.run(["icacls", str(HIDDEN), "/grant", "*S-1-5-32-545:R"], check=True, capture_output=True)
kept("다른 계정이 읽는 비밀값 파일 거절")
subprocess.run(["icacls", str(HIDDEN), "/remove:g", "*S-1-5-32-545"], check=True, capture_output=True)
os.link(HIDDEN, TEMP / "second-name")
kept("다른 이름으로도 연결된 비밀값 파일 거절", "다른 이름으로도")
(TEMP / "second-name").unlink()
HIDDEN.write_bytes(b"")     # the window was closed between the empty file and its content
code, out = block(place(), [MATCH, PASTE])
ok("같은 블록으로 이어서 끝냄", code == 0 and "OBSERVER PREPARED" in out and str(python) in out, out)
ok("비밀값이 화면에 나오지 않음", SECRET not in out)
ok("비밀값이 그대로 들어감", (SERVICE / "client-secret").read_bytes() == SECRET.encode())
acl = subprocess.run(["powershell.exe", "-NoProfile", "-Command", f"(Get-Acl '{SERVICE}\\client-secret').GetAccessRules($true,$true,[Security.Principal.SecurityIdentifier]) | % {{ $_.IdentityReference.Value + ':' + $_.FileSystemRights }}"],
                     capture_output=True, text=True, env={k: v for k, v in os.environ.items() if k.upper() != "PSMODULEPATH"}).stdout.split("\n")
ok("관리자, SYSTEM, Local Service만 읽음", sorted({a.split(":")[0].strip() for a in acl if a.strip()}) == ["S-1-5-18", "S-1-5-19", "S-1-5-32-544"] and not any(a.startswith("S-1-5-19:") and re.search("Write|Modify|Full", a) for a in acl), acl)
ok("설정이 그대로 놓임", all((ROOT / n).read_bytes() == (FIELD / ("observer-" + n)).read_bytes() for n in ("targets.json", "reader.json", "ca.pem")))
ok("관측은 시작되지 않음", not (ROOT / "request.json").exists() and not list((ROOT / "windows").iterdir()))
code, out = block(place(), [MATCH])
ok("다시 해도 괜찮음", code == 0 and "OBSERVER PREPARED" in out, out)
changed = json.loads(json.dumps(targets))
changed["targets"][0]["port"] += 1
code, out = block(place(t=changed), [MATCH])
ok("놓인 것과 다르면 덮어쓰지 않음", code and "다른 내용이 이미" in out and json.loads((ROOT / "targets.json").read_bytes()) == targets, out)
code, out = block(place(), answers=[], init="0" * 64)
ok("도구 해시가 다르면 실행 안 함", code and "검토된 파일과 다릅니다" in out, out)
# The account that will really observe reads the files and the secret once.
probe = TEMP.parent / "probe.txt"
subprocess.run(["icacls", str(ROOT / "windows"), "/grant", "*S-1-5-19:(OI)(CI)M"], capture_output=True)
script = ROOT / "windows/read.py"
script.write_text(f"import sys; sys.path.insert(0, {str(ROOT)!r})\nimport json, external_monotonic_observer as o\nfrom pathlib import Path\nr = Path({str(ROOT)!r})\np = o.load_plan(json.loads((r/'targets.json').read_text('utf-8')))\n"
                  f"c = o.load_reader_config(json.loads((r/'reader.json').read_text('utf-8')), tuple(t.alias for t in p.targets))\nopen(r/'windows/read.txt', 'w').write('READ %d' % len(Path({str(SERVICE / 'client-secret')!r}).read_bytes()))")
task = f"""Register-ScheduledTask -TaskName trial-read -Action (New-ScheduledTaskAction -Execute '{python}' -Argument '-I -B "{script}"') -Principal (New-ScheduledTaskPrincipal -UserId S-1-5-19 -LogonType ServiceAccount) | Out-Null; Start-ScheduledTask trial-read; Start-Sleep 8; Unregister-ScheduledTask trial-read -Confirm:$false"""
subprocess.run(["powershell.exe", "-NoProfile", "-Command", task], env={k: v for k, v in os.environ.items() if k.upper() != "PSMODULEPATH"})
done = ROOT / "windows/read.txt"
ok("관측 계정이 설정과 비밀값을 읽음", done.exists() and done.read_text() == f"READ {len(SECRET)}", done.exists())
print(f"RESULT bad={bad}")
sys.exit(bool(bad))
