"""Hosted Windows only. The real product files are used for every refusal; only the started
window uses a disposable commit whose power, DNS and TCP calls are synthetic."""
import hashlib
import json
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path

assert os.environ["GITHUB_ACTIONS"] == "true" and os.environ["RUNNER_ENVIRONMENT"] == "github-hosted"
NEW, OLD = sys.argv[1:3]
TEMP = Path(os.environ["RUNNER_TEMP"])
ROOT = Path(os.environ["ProgramData"]) / "SaintVisionObserver"
PRODUCT = Path("product").resolve()
TOOL = TEMP / "현장 도구" / "observer_start.py"
TOOL.parent.mkdir()
shutil.copy("observer_start.py", TOOL)
F = ("tools/external_monotonic_observer.py", "tools/pc5_observer_task.py", "deploy/release/pc5-observer.ps1")
bad = 0
# The owner opens Windows PowerShell 5.1 itself; this job was opened by PowerShell 7.
SHELL = {k: v for k, v in os.environ.items() if k.upper() != "PSMODULEPATH"}


def ok(name, good, note=""):
    global bad
    bad += not good
    print(("ok   " if good else "FAIL ") + name, note if not good else "", flush=True)


def run(*args):
    p = subprocess.run([NEW, "-I", "-B", str(TOOL), *map(str, args)], capture_output=True)
    return p.returncode, (p.stdout + p.stderr).decode("utf-8", "replace")


def task(copy, *args):
    p = subprocess.run(["powershell.exe", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File",
                        str(copy / F[2]), *args], capture_output=True, env=SHELL)
    if p.returncode:
        print("     ", args[0], (p.stdout + p.stderr).decode("utf-8", "replace")[:600], flush=True)
    return p.returncode, (p.stdout + p.stderr).decode("utf-8", "replace")


def status(copy):
    return json.loads(task(copy, "Status")[1])


BLOCK = Path("block.ps1.txt").read_text(encoding="utf-8")


def register(copy, pin_sha):
    """The filled copy of the registration, kept outside the candidate."""
    doc = copy / "fieldtrial/observer-registration.md"
    doc.write_text(f"| 위 값을 담은 등록 값 파일의 SHA-256 | `{pin_sha}` |\n", encoding="utf-8")
    return sha(doc)


def block(copy, pin_sha, do, window=None, tool_sha=None, doc_sha=None, keys=60):
    """The owner's pasted block, in Windows PowerShell 5.1, with only the blanks filled in."""
    values = {"<check, start, after 중 하나>": do, "<NB-201이 낸 Python의 절대 경로>": NEW,
              "<fieldtrial이 든 배포 사본 폴더의 절대 경로>": str(copy),
              "<승인 기록에 적힌 채운 사전 등록 사본의 SHA-256 64자>": doc_sha or register(copy, pin_sha),
              sha(TOOL): tool_sha or sha(TOOL)}
    values["<start에서만. NB-202의 LOGIN_KEYS_CHECKED 뒤의 시각. 예: 2027-01-31T05:00:00Z>"] = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(time.time() - keys)) if isinstance(keys, int) else keys
    if window:
        values["<after에서만. start가 알려 준 창 번호 32자>"] = window
    text = BLOCK
    for blank, value in values.items():
        assert text.count(blank) == 1, blank
        text = text.replace(blank, value)
    file = TEMP / "pasted.ps1"
    file.write_text(text, encoding="utf-8-sig")
    p = subprocess.run(["powershell.exe", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(file)],
                       capture_output=True, env=SHELL)
    return p.returncode, p.stdout.decode("utf-8", "replace") + p.stderr.decode("utf-8", "replace")


def refused(name, text, *args):
    code, out = run(*args)
    ok(name, code == 2 and text in out and "Traceback" not in out, f"{code} {out!r}")


def make_copy(name):
    copy = TEMP / name
    for f in F:
        (copy / f).parent.mkdir(parents=True, exist_ok=True)
        shutil.copy(PRODUCT / f, copy / f)
    return copy


def sha(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def git(where, *args):
    return subprocess.run(["git", "-C", str(where), "-c", "user.name=t", "-c", "user.email=t@example.invalid",
                           "-c", "core.autocrlf=false", *args], check=True, capture_output=True, text=True).stdout.strip()


def fill(repo, commit, version, pin, *more):
    code, out = run("fill", "--repo", repo, "--commit", commit, "--python-version", version, "--pin", pin, *more)
    ok(f"등록 값 만들기 {Path(pin).name}", code == 0 and "FILLED " + sha(pin) in out, out)
    return sha(pin)


version = subprocess.run([NEW, "-c", "import platform;print(platform.python_version())"],
                         capture_output=True, text=True).stdout.strip()
commit = git(PRODUCT, "rev-parse", "HEAD")
for f in F:  # the hosted checkout may have converted line ends; the field copy holds commit bytes
    (PRODUCT / f).write_bytes(subprocess.run(["git", "-C", str(PRODUCT), "show", "HEAD:" + f],
                                             capture_output=True, check=True).stdout)
copy = make_copy("배포 사본 one")
pin = TEMP / "pin real.json"
H = fill(PRODUCT, commit, version, pin)
base = ("--pin", pin, "--pin-sha256", H, "--copy", copy)
code, out = run("fill", "--repo", PRODUCT, "--commit", commit, "--python-version", version, "--pin", pin)
ok("이미 있는 등록 값은 덮어쓰지 않음", code == 2 and sha(pin) == H, out)
code, out = run("fill", "--repo", PRODUCT, "--commit", commit, "--python-version", "3.12.10", "--pin", TEMP / "x.json")
ok("3.12로는 등록 값을 만들지 않음", code == 2 and not (TEMP / "x.json").exists(), out)
refused("작업 등록 전", "먼저 등록하세요" if ROOT.exists() else "읽지 못했습니다", "start", *base)

# Python 3.12 task
ok("3.12로 작업 등록", task(copy, "Register", "-Python", OLD)[0] == 0)
refused("Python 3.12 거절", "3.14로만", "start", *base)
ok("거절 뒤 시작되지 않음", status(copy)["window"] == "Idle")
ok("작업 제거", task(copy, "Remove")[0] == 0)
ok("3.14로 작업 등록", task(copy, "Register", "-Python", NEW)[0] == 0)
code, out = run("check", *base)
ok("맞으면 SAME", code == 0 and f"SAME {commit} Python {version}" in out, out)


def task_arguments(text):
    """Change only what the registered task passes to Python, as another administrator could."""
    say = lambda s: "'" + s.replace("'", "''") + "'"
    subprocess.run(["powershell.exe", "-NoProfile", "-Command", "$ErrorActionPreference='Stop'; Set-ScheduledTask -TaskPath '\\' "
                    f"-TaskName SaintVisionObserver -Action (New-ScheduledTaskAction -Execute {say(NEW)} -Argument {say(text)}) | Out-Null"],
                   check=True, env=SHELL)


GIVEN = f'-I -B "{ROOT}\\pc5_observer_task.py"'


def other_arguments(label, *args):
    for name, text in (("옵션 추가", GIVEN + " --check"), ("-I 빠짐", GIVEN[3:]), ("다른 스크립트", GIVEN.replace("pc5_", "x_"))):
        task_arguments(text)
        refused(f"{label}: 예약 작업의 인자만 다름, {name}", "예약 작업에 적힌 인자", *args)
    task_arguments(GIVEN)


def altered(name, change, text):
    data = json.loads(pin.read_text(encoding="utf-8"))
    change(data)
    other = TEMP / "pin other.json"
    other.write_text(json.dumps(data), encoding="utf-8")
    refused(name, text, "start", "--pin", other, "--pin-sha256", sha(other), "--copy", copy)


other_arguments("check", "check", *base)
other_arguments("start", "start", *base)
ok("인자를 되돌리면 SAME", run("check", *base)[0] == 0)
altered("다른 3.14 판", lambda d: d.update(python="3.14.99"), "3.14.99")
altered("등록한 Python이 3.12", lambda d: d.update(python="3.12.10"), "빈칸")
altered("제품 커밋 빈칸", lambda d: d.update(productCommit=""), "빈칸")
altered("해시 빈칸", lambda d: d["files"].update({F[0]: None}), "빈칸")
altered("항목 빠짐", lambda d: d.pop("arguments"), "빈칸")
altered("인자 다름", lambda d: d["arguments"].extend(["--duration-seconds", "60"]), "인자가")
altered("별칭 다름", lambda d: d.update(selfAlias="PC5"), "인자가")
altered("관측 프로그램 해시 다름", lambda d: d["files"].update({F[0]: "0" * 64}), "다릅니다")
refused("등록 값 해시 다름", "승인된 것과", "start", "--pin", pin, "--pin-sha256", "1" * 64, "--copy", copy)
refused("등록 값 해시 빈칸", "해시를 적으세요", "start", "--pin", pin, "--pin-sha256", "<해시>", "--copy", copy)
for where, label in ((copy / F[0], "배포 사본의 관측 프로그램"), (copy / F[2], "배포 사본의 시작 명령"),
                     (ROOT / "external_monotonic_observer.py", "설치된 관측 프로그램"),
                     (ROOT / "pc5_observer_task.py", "설치된 작업 프로그램")):
    keep = where.read_bytes()
    where.write_bytes(keep + b"\n")
    refused(label + " 한 글자 추가", "다릅니다", "start", *base)
    where.write_bytes(keep)
where = copy / F[0]
keep = where.read_bytes()
where.write_bytes(keep.replace(b"\n", b"\r\n"))
refused("줄바꿈만 바뀐 사본", "다릅니다", "start", *base)
where.write_bytes(keep)
ok("모든 거절 뒤 시작되지 않음", status(copy)["window"] == "Idle" and not (ROOT / "request.json").exists())
ok("되돌리면 다시 SAME", run("check", *base)[0] == 0)
ok("작업 제거", task(copy, "Remove")[0] == 0)

# A start that really runs: a disposable commit with synthetic network and power
hook = '''
def power_check():
    pass
original = observer.main
def short(args):
    args = args[:args.index("--heartbeat-reader")]
    observer.dns_resolver = lambda host: {"192.0.2.15" if host == "portal.example" else host}
    observer.socket.create_connection = lambda *a, **k: (_ for _ in ()).throw(TimeoutError())
    return original(args + ["--duration-seconds", "40", "--cadence-seconds", "2", "--connect-timeout", "1"])
observer.main = short
'''
fixture = make_copy("일회용 사본 two")
text = (fixture / F[1]).read_text(encoding="utf-8")
mark = 'if __name__ == "__main__":'
assert text.count(mark) == 1
(fixture / F[1]).write_bytes(text.replace(mark, hook + "\n" + mark).encode())
repo = TEMP / "repo"
shutil.copytree(fixture, repo)
git(repo, "init", "-q")
git(repo, "add", ".")
git(repo, "commit", "-qm", "disposable")
second = git(repo, "rev-parse", "HEAD")
pin2 = TEMP / "pin two.json"
H2 = fill(repo, second, version, pin2)
base2 = ("--pin", pin2, "--pin-sha256", H2, "--copy", fixture)
ok("일회용 작업 등록", task(fixture, "Register", "-Python", NEW)[0] == 0)
refused("다른 커밋의 등록 값으로 시작", "다릅니다", "start", "--pin", pin, "--pin-sha256", H, "--copy", fixture)
refused("관측 설정 파일이 없음", "Status를 먼저", "start", *base2)
(ROOT / "targets.json").write_bytes((PRODUCT / "tools/external_monotonic_observer.targets.example.json").read_bytes())
(ROOT / "reader.json").write_text("{}")
field = fixture / "fieldtrial"
field.mkdir()
shutil.copy(TOOL, field / "observer_start.py")
shutil.copy(pin2, field / "observer-pin.json")
code, out = block(fixture, H2, "check")
ok("블록 check", code == 0 and f"SAME {second}" in out, out)
ok("아직 요청 없음", not (ROOT / "request.json").exists())
for name, args in (("블록 도구 해시 다름", ("start", None, "0" * 64)), ("블록 after에 창 번호 없음", ("after",)),
                   ("블록 명령 빈칸", ("<빈칸>",))):
    code, out = block(fixture, H2, *args)
    ok(name, code != 0 and "STARTED" not in out, out)
code, out = block(fixture, "0" * 64, "start")
ok("블록 등록 값 해시 다름", code != 0 and "STARTED" not in out, out)
ok("블록 거절 뒤 새 요청 없음", not (ROOT / "request.json").exists())
code, out = block(fixture, H2, "start", doc_sha="0" * 64)
ok("블록 사전 등록 사본 해시 다름", code != 0 and "사본이 승인된 것과 다릅니다" in out and not (ROOT / "request.json").exists(), out)
for name, keys in (("한 시간 넘게 지남", 3700), ("앞선 시각", -600), ("빈칸", "<빈칸>"), ("모양이 다름", "2027-01-31 05:00")):
    code, out = block(fixture, H2, "start", keys=keys)
    ok("블록 로그인 공개키 확인: " + name, code != 0 and "NB-202" in out and not (ROOT / "request.json").exists(), out)
code, out = block(fixture, "없음", "start")
ok("사본에 등록 값 해시가 없음", code != 0 and "해시가 없습니다" in out and not (ROOT / "request.json").exists(), out)
code, out = block(fixture, H2, "start")
ok("맞으면 시작", code == 0 and "STARTED " in out, out)
window = out.split("STARTED ")[-1].split()[0] if "STARTED " in out else "0" * 32
now = status(fixture)
ok("같은 창이 도는 중", now["active"] and now["id"] == window and now["candidate"] == second, str(now))
ok("등록 값을 창에 남김", (ROOT / "windows" / window / "pin.json").read_bytes() == pin2.read_bytes())
refused("도는 중 다시 시작", "Status를 먼저", "start", *base2)
ok("첫 창은 그대로", status(fixture)["id"] == window)
refused("끝나기 전 확인", "아직 끝나지", "after", *base2, "--window", window)
for _ in range(60):
    if status(fixture)["task"] == "Ready":
        break
    time.sleep(2)
code, out = block(fixture, H2, "after", window)
ok("끝난 뒤 같은 프로그램", code == 0 and f"SAME {window} Incomplete" in out, out)
other_arguments("after", "after", *base2, "--window", window)
where = ROOT / "external_monotonic_observer.py"
keep = where.read_bytes()
where.write_bytes(keep + b"#\n")
refused("끝난 뒤 바뀐 프로그램", "다릅니다", "after", *base2, "--window", window)
where.write_bytes(keep)
saved = ROOT / "windows" / window / "pin.json"
saved.write_bytes(saved.read_bytes() + b" ")
refused("남긴 등록 값이 바뀜", "시작할 때의", "after", *base2, "--window", window)
task(fixture, "Remove")
print(f"RESULT bad={bad}")
sys.exit(bool(bad))
