"""Start the PC5 24-hour observation only with the program written in the preregistration.

fill   make the registration values from an approved commit (any PC with the repository)
check  compare the values with PC5, change nothing
start  check, then call the product's own start command once
after  when the window is over, check again and compare with the values kept at the start
"""
import argparse
import hashlib
import json
import os
import re
import subprocess
import sys
import tempfile
from pathlib import Path

TASK = "SaintVisionObserver"
FILES = ("tools/external_monotonic_observer.py", "tools/pc5_observer_task.py",
         "deploy/release/pc5-observer.ps1")
KEYS = {"schema", "productCommit", "files", "python", "selfAlias", "arguments"}
VERSION = re.compile(r"3\.14\.\d+")
# Runs the registered task module with the observer replaced, so the real argument list is seen.
ARGUMENTS = r"""
import json, pathlib, sys, tempfile
sys.path.insert(0, sys.argv[1])
import pc5_observer_task as task
seen = []
task.observer.main = lambda args: seen.append(args) or 2
with tempfile.TemporaryDirectory() as folder:
    task.observe(pathlib.Path(folder), {"candidate": "0" * 40, "selfAlias": sys.argv[2] or None})
    names = ((folder, "{window}"), (str(task.ROOT), "{root}"), ("0" * 40, "{commit}"))
    out = []
    for arg in seen[0]:
        for value, name in names:
            arg = arg.replace(value, name)
        out.append(arg.replace("\\", "/"))
print(json.dumps(out))
"""
PYTHON = ("import json, platform, sys; print(json.dumps([platform.python_implementation(), "
          "platform.python_version(), sys.maxsize > 2**32]))")


def windows_shell():
    """Windows PowerShell 5.1 cannot load its own modules with a PowerShell 7 module path."""
    return {k: v for k, v in os.environ.items() if k.upper() != "PSMODULEPATH"}


class Stop(Exception):
    pass


def need(ok, text):
    if not ok:
        raise Stop(text)


def digest(data):
    return hashlib.sha256(data).hexdigest()


def read(path, text):
    try:
        return Path(path).read_bytes()
    except OSError:
        raise Stop(text + ": 읽지 못했습니다") from None


def call(args, text, **more):
    try:
        done = subprocess.run(args, capture_output=True, timeout=120, **more)
    except (OSError, subprocess.TimeoutExpired):
        raise Stop(text) from None
    need(done.returncode == 0, text)
    return done.stdout


def python_of(exe):
    kind, version, wide = json.loads(call([exe, "-I", "-B", "-c", PYTHON],
                                          "관측에 쓰는 Python을 실행하지 못했습니다"))
    need(kind == "CPython" and wide and VERSION.fullmatch(version),
         f"관측은 64비트 Python 3.14로만 합니다. 지금은 {kind} {version}입니다")
    return version


def arguments(exe, folder, alias):
    env = dict(os.environ)
    env.setdefault("ProgramData", tempfile.gettempdir())
    return json.loads(call([exe, "-I", "-B", "-c", ARGUMENTS, str(folder), alias or ""],
                           "관측 명령의 인자를 확인하지 못했습니다", env=env))


def load(path, sha256):
    need(re.fullmatch("[0-9a-f]{64}", sha256), "승인된 등록 값 파일의 해시를 적으세요")
    raw = read(path, "등록 값 파일")
    need(digest(raw) == sha256, "등록 값 파일이 승인된 것과 다릅니다")
    try:
        pin = json.loads(raw)
        good = (set(pin) == KEYS and pin["schema"] == "observer-pin-v1"
                and re.fullmatch("[0-9a-f]{40}", pin["productCommit"])
                and set(pin["files"]) == set(FILES)
                and all(re.fullmatch("[0-9a-f]{64}", v) for v in pin["files"].values())
                and VERSION.fullmatch(pin["python"])
                and (pin["selfAlias"] is None
                     or re.fullmatch("[A-Za-z0-9._-]{1,64}", pin["selfAlias"]))
                and pin["arguments"] and all(type(a) is str for a in pin["arguments"]))
    except (ValueError, TypeError, KeyError, AttributeError):
        good = False
    need(good, "등록 값 파일에 빈칸이 있거나 모양이 다릅니다")
    return pin, raw


def fill(args):
    need(re.fullmatch("[0-9a-f]{40}", args.commit), "제품 커밋 40자리를 적으세요")
    files = {}
    with tempfile.TemporaryDirectory() as folder:
        for name in FILES:
            data = call(["git", "-C", args.repo, "show", f"{args.commit}:{name}"],
                        "그 커밋에서 관측 파일을 읽지 못했습니다")
            files[name] = digest(data)
            (Path(folder) / Path(name).name).write_bytes(data)
        need(VERSION.fullmatch(args.python_version), "Python 판을 3.14.숫자로 적으세요")
        pin = {"schema": "observer-pin-v1", "productCommit": args.commit, "files": files,
               "python": args.python_version, "selfAlias": args.self_alias,
               "arguments": arguments(sys.executable, folder, args.self_alias)}
    raw = (json.dumps(pin, ensure_ascii=False, indent=1, sort_keys=True) + "\n").encode()
    try:
        with open(args.pin, "xb") as handle:
            handle.write(raw)
    except OSError:
        raise Stop("등록 값 파일을 새로 만들지 못했습니다. 같은 이름이 있으면 지우지 말고 확인하세요") from None
    load(args.pin, digest(raw))
    print(raw.decode(), end="")
    print("FILLED " + digest(raw))


def compare(pin, copy):
    root = Path(os.environ["ProgramData"]) / TASK
    copy = Path(copy)
    for name in FILES:
        need(digest(read(copy / name, "배포 사본의 " + name)) == pin["files"][name],
             f"배포 사본의 {name}이 등록한 것과 다릅니다")
    for name in FILES[:2]:
        need(digest(read(root / Path(name).name, "등록된 " + Path(name).name)) == pin["files"][name],
             f"예약 작업이 쓰는 {Path(name).name}이 등록한 것과 다릅니다")
    shell = ["powershell.exe", "-NoProfile", "-NonInteractive", "-Command"]
    out = call(shell + ["[Console]::OutputEncoding=[Text.Encoding]::UTF8; $a=@((Get-ScheduledTask "
                        f"-TaskPath '\\' -TaskName '{TASK}' -ErrorAction Stop).Actions); "
                        "if ($a.Count -ne 1) { exit 3 }; ConvertTo-Json @($a[0].Execute, $a[0].Arguments)"],
               "관측 예약 작업을 찾지 못했습니다. 먼저 등록하세요", env=windows_shell())
    exe, given = json.loads(out.decode("utf-8-sig"))
    need(given == f'-I -B "{root / "pc5_observer_task.py"}"', "예약 작업에 적힌 인자가 제품이 정한 것과 다릅니다")
    exe = (exe or "").strip('"')
    need(Path(exe).is_absolute(), "관측 예약 작업의 Python 경로가 절대 경로가 아닙니다")
    version = python_of(exe)
    need(version == pin["python"], f"등록한 Python은 {pin['python']}인데 지금은 {version}입니다")
    need(arguments(exe, root, pin["selfAlias"]) == pin["arguments"], "관측 명령의 인자가 등록한 것과 다릅니다")
    return root, digest(read(exe, "관측에 쓰는 Python"))


def check(args):
    pin, _ = load(args.pin, args.pin_sha256)
    compare(pin, args.copy)
    print(f"SAME {pin['productCommit']} Python {pin['python']}")


def start(args):
    pin, raw = load(args.pin, args.pin_sha256)
    root, exe = compare(pin, args.copy)
    script = Path(args.copy) / FILES[2]
    command = ["powershell.exe", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass",
               "-File", str(script), "Start", "-Candidate", pin["productCommit"], "-ApproveStart"]
    if pin["selfAlias"]:
        command += ["-ApprovedSelfAlias", pin["selfAlias"]]
    done = subprocess.run(command, stdout=subprocess.PIPE, env=windows_shell())
    found = re.search(rb"^Running ([0-9a-f]{32})\s*$", done.stdout, re.M)
    need(done.returncode == 0 and found, "관측이 시작됐는지 확인하지 못했습니다. 다시 시작하지 말고 Status를 먼저 보세요")
    window = root / "windows" / found[1].decode()
    try:
        (window / "pin.json").write_bytes(raw)
        (window / "pin-python.txt").write_text(exe + "\n", encoding="ascii")
    except OSError:
        raise Stop("관측은 돌고 있지만 등록 값을 창 폴더에 남기지 못했습니다. 관측을 끄지 말고 알려 주세요") from None
    print("STARTED " + found[1].decode())


def after(args):
    need(re.fullmatch("[0-9a-f]{32}", args.window), "창 번호 32자리를 적으세요")
    pin, raw = load(args.pin, args.pin_sha256)
    root, exe = compare(pin, args.copy)
    window = root / "windows" / args.window
    need(read(window / "pin.json", "시작할 때 남긴 등록 값") == raw, "시작할 때의 등록 값과 다릅니다")
    need(read(window / "pin-python.txt", "시작할 때 남긴 Python 해시").decode().strip() == exe,
         "시작한 뒤 Python 실행 파일이 바뀌었습니다")
    request = json.loads(read(window / "request.json", "관측 요청").decode("utf-8-sig"))
    need(request["id"] == args.window and request["candidate"] == pin["productCommit"]
         and (request.get("selfAlias") or None) == pin["selfAlias"], "관측 요청이 등록한 값과 다릅니다")
    state = json.loads(read(window / "status.json", "관측 상태"))["state"]
    need(state not in ("Running", "Pending"), "관측이 아직 끝나지 않았습니다")
    print(f"SAME {args.window} {state}")


def main(argv=None):
    for stream in (sys.stdout, sys.stderr):
        stream.reconfigure(encoding="utf-8", errors="replace")
    parser = argparse.ArgumentParser(allow_abbrev=False)
    sub = parser.add_subparsers(dest="action", required=True)
    for name, run in (("fill", fill), ("check", check), ("start", start), ("after", after)):
        one = sub.add_parser(name, allow_abbrev=False)
        one.set_defaults(run=run)
        one.add_argument("--pin", required=True)
        if name == "fill":
            one.add_argument("--repo", required=True)
            one.add_argument("--commit", required=True)
            one.add_argument("--python-version", required=True)
            one.add_argument("--self-alias")
        else:
            one.add_argument("--pin-sha256", required=True)
            one.add_argument("--copy", required=True)
        if name == "after":
            one.add_argument("--window", required=True)
    args = parser.parse_args(argv)
    try:
        args.run(args)
    except Stop as stop:
        print(f"중단: {stop}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
