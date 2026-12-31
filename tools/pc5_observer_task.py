"""Windows scheduled task entry. No targets, tokens or private exceptions on stdout."""
import contextlib
import ctypes
import json
import os
import re
import sys
import uuid
from pathlib import Path

ROOT = Path(os.environ["ProgramData"]) / "SaintVisionObserver"
sys.path.insert(0, str(Path(__file__).resolve().parent))
import external_monotonic_observer as observer


def boot_id():
    # SystemBootEnvironmentInformation starts with the boot identifier GUID.
    data = ctypes.create_string_buffer(64)
    if ctypes.windll.ntdll.NtQuerySystemInformation(90, data, len(data), None):
        raise OSError("boot identity unavailable")
    return str(uuid.UUID(bytes_le=data.raw[:16]))


def power_check():
    # Read both plugged-in and battery policies, without changing the active plan.
    power = ctypes.windll.powrprof
    scheme = ctypes.c_void_p()
    if power.PowerGetActiveScheme(None, ctypes.byref(scheme)):
        raise OSError("power scheme unavailable")
    try:
        group = uuid.UUID("238c9fa8-0aad-41ed-83f4-97be242c8f20").bytes_le
        for key in ("29f6c1db-86da-48c5-9fdb-f2b67b1f44da", "9d7815a6-7ee4-497e-8888-515a05f02364"):
            for read in (power.PowerReadACValueIndex, power.PowerReadDCValueIndex):
                value = ctypes.c_uint32()
                if read(None, scheme, group, uuid.UUID(key).bytes_le, ctypes.byref(value)) or value.value:
                    raise OSError("sleep or hibernation enabled or unknown")
    finally:
        ctypes.windll.kernel32.LocalFree(scheme)


def write(folder, state, **fields):
    tmp = folder / (uuid.uuid4().hex + ".tmp")
    tmp.write_text(json.dumps(dict(state=state, **fields)), encoding="utf-8")
    os.replace(tmp, folder / "status.json")


def observe(folder, request):
    progress = folder / "progress.jsonl"
    label = request["candidate"]
    args = ["run", "--label", label, "--out-dir", str(folder), "--progress-log", str(progress),
            "--targets", str(ROOT / "targets.json"), "--heartbeat-reader", str(ROOT / "reader.json")]
    if request.get("selfAlias"):
        args.extend(["--allow-self-target", request["selfAlias"]])
    code = observer.main(args)
    if code not in (0, 1, 3, 4):
        write(folder, "Refused", exitCode=code)
        return 2
    result = observer.verify_progress(folder / (label + ".samples.jsonl"), progress)
    full = result["verified"] and all(result[key] == 144 for key in
                                      ("progressRecords", "expectedIntervals", "verifiedIntervals"))
    if not full or code not in (0, 1):
        code = 3
    write(folder, {0: "Passed", 1: "Failed", 3: "Incomplete"}[code],
          records=result["progressRecords"], verifiedIntervals=result["verifiedIntervals"], exitCode=code)
    return code


def run():
    path = ROOT / "request.json"
    if not path.exists():
        return 0
    req = json.loads(path.read_text(encoding="utf-8-sig"))
    if (req.get("approved") is not True or not re.fullmatch("[0-9a-f]{40}", req["candidate"])
            or not re.fullmatch("[0-9a-f]{32}", req["id"])):
        return 2
    folder = ROOT / "windows" / req["id"]
    # mkdir is the one-time claim. A boot trigger only closes a previous window.
    try:
        folder.mkdir()
    except FileExistsError:
        status = folder / "status.json"
        if not status.exists() or json.loads(status.read_text())["state"] == "Running":
            write(folder, "InterruptedByReboot" if req["boot"] != boot_id() else "Interrupted")
        return 0
    try:
        (folder / "request.json").write_bytes(path.read_bytes())
        if req["boot"] != boot_id():
            write(folder, "InterruptedByReboot")
            return 3
        power_check()
        write(folder, "Running")
        return observe(folder, req)
    except Exception:
        write(folder, "Refused")
        return 2


if __name__ == "__main__":
    try:
        if sys.argv[1:] == ["--check"]:
            power_check()
            print(boot_id())
        elif not sys.argv[1:]:
            with open(os.devnull, "w") as sink, contextlib.redirect_stdout(sink), contextlib.redirect_stderr(sink):
                sys.exit(run())
        else:
            sys.exit(2)
    except Exception:
        sys.exit(2)
