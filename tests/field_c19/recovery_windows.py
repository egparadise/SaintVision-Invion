"""NB-208 and NB-209 pasted into a real Windows PowerShell 5.1 window. docker.exe and pc5_manager.py are stand-ins that keep what they were given."""
import hashlib
import io
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tarfile

from boot_windows import paste
from keys_windows import REPO, TRUST, own_files

TEMP = Path(os.environ["RUNNER_TEMP"]) / "a b"  # a space in the path, as a person's folder may have
OPERATION, OTHER = "12345678-1234-4234-8234-123456789012", "12345678-1234-4234-8234-123456789013"
IMAGE, MANAGER, WORK, CID = "sha256:" + "a" * 64, "sha256:" + "b" * 64, "sha256:" + "e" * 64, "c" * 64
PIPE = "--host=npipe:////./pipe/dockerDesktopLinuxEngine"
sha = lambda data: hashlib.sha256(data if isinstance(data, bytes) else Path(data).read_bytes()).hexdigest()


def engine():
    """Volumes, containers and the end of the next `run` come from files; every call is kept, one argument a line."""
    exe, here = Path(os.environ["ProgramFiles"]) / "Docker/Docker/resources/bin/docker.exe", TEMP / "engine"
    assert not exe.exists()
    exe.parent.mkdir(parents=True, exist_ok=True)
    here.mkdir()
    source = """using System; using System.IO; class P { static int Main(string[] a) { string h = @"HERE"; string w = a[1];
File.AppendAllText(Path.Combine(h,"log"), string.Join("\\n", a) + "\\n\\n");
if (File.Exists(Path.Combine(h,"down"))) { Console.Error.WriteLine("no engine"); return 1; }
if (w == "volume") Console.Write(File.ReadAllText(Path.Combine(h,"volumes")));
else if (w == "container") Console.Write(File.ReadAllText(Path.Combine(h,"containers")));
else if (w == "run") { if (File.Exists(Path.Combine(h,"stops"))) { Console.Error.WriteLine("STOP synthetic"); return 3; } Console.WriteLine("RECOVERED"); } else return 2; return 0; } }""".replace("HERE", str(here))
    code = TEMP / "engine.cs"
    code.write_text(source, encoding="utf-8")
    subprocess.run(["powershell.exe", "-NoProfile", "-Command", f"Add-Type -TypeDefinition (Get-Content -Raw '{code}') -OutputAssembly '{exe}' -OutputType ConsoleApplication"], check=True)
    (here / "volumes").write_text("other\nsv-pc5-fixed\n")
    (here / "containers").write_text("")
    return here


def bundle(path, files, folder=True):
    with tarfile.open(path, "w") as out:
        if folder:
            entry = tarfile.TarInfo("node5")
            entry.type, entry.mode = tarfile.DIRTYPE, 0o700
            out.addfile(entry)
        for name, data in files.items():
            entry = tarfile.TarInfo("node5/" + name)
            entry.size, entry.mode = len(data), 0o600
            out.addfile(entry, io.BytesIO(data))
    return path


def main():
    own_files()
    os.environ.pop("PSModulePath", None)
    TEMP.mkdir()
    subprocess.run(["powershell.exe", "-NoProfile", "-Command", r"""
      $r=Join-Path $env:USERPROFILE 'SaintVisionIssuance'; $me=[Security.Principal.WindowsIdentity]::GetCurrent().User.Value
      New-Item -ItemType Directory $r | Out-Null; icacls $r /inheritance:r /grant:r "*${me}:(OI)(CI)F" | Out-Null"""], check=True)
    version = subprocess.run(["powershell.exe", "-NoProfile", "-Command", "$PSVersionTable.PSVersion.ToString()"], capture_output=True, text=True, check=True).stdout.strip()
    print("FACT PowerShell", version, flush=True)
    assert version.startswith("5.1.")
    here = engine()
    calls = lambda: [c.split("\n") for c in (here / "log").read_text().split("\n\n") if c] if (here / "log").exists() else []
    runs = lambda: [c for c in calls() if c[1] == "run"]
    tree = lambda: sorted((p.relative_to(TRUST).as_posix(), p.read_bytes() if p.is_file() else None) for p in TRUST.rglob("*"))

    def ok(name, values, wanted):
        code, out = paste(name, values)
        assert code == 0 and wanted in out.replace("\r\n", ""), (name, wanted, out[-1200:])
        print("OK", name, wanted, flush=True)
        return out

    def no(name, label, values, wanted, same=True):
        before, asked = tree(), len(runs())
        code, out = paste(name, values)
        assert code and wanted in out.replace("\r\n", "") and "RECOVERY_" not in out and "NODE_CREATED" not in out, (name, label, out[-1200:])
        assert not same or tree() == before and len(runs()) == asked, (name, label, "something changed")
        print("REFUSED", name, label, flush=True)

    # NB-208
    founding = TEMP / "founding.json"
    founding.write_bytes(json.dumps(dict(operation=OPERATION, note="\ud55c\uae00"), ensure_ascii=False).encode())
    tool = TEMP / "first_start_recovery.py"
    tool.write_bytes((REPO / "tests/first_start_recovery/first_start_recovery.py").read_bytes().replace(b"\r\n", b"\n"))
    STEP = "stop, keep, names 중 하나. 다섯 자리가 모두 같은 단계를 마친 뒤 다음으로"
    step = lambda s, **other: {STEP: s, "NB-206이 낸 작업 번호 UUID": OPERATION, "NB-151c가 낸 컨테이너 번호 64자": CID, "승인된 노드 이미지의 sha256: ID": IMAGE,
                               "승인된 PC5 관리 이미지의 sha256: ID": MANAGER, "NB-151b가 낸 FOUNDING_COPY의 절대 경로": founding,
                               "따로 적어 둔 창설 원문의 SHA-256 64자": sha(founding), "first_start_recovery.py의 절대 경로": tool, **other}
    node, kept = TRUST / "node5", TRUST / f"kept-{OPERATION}-node5"
    no("NB-208", "no node5 folder", step("stop"), "node5 폴더가 없거나 두 곳에")
    node.mkdir()
    (node / "limits.json").write_bytes(b'{"limits":5}')
    no("NB-208", "an unknown step", step("drop"), "빈칸을 확인하세요")
    no("NB-208", "capital letters in the container number", step("stop", **{"NB-151c가 낸 컨테이너 번호 64자": CID.upper()}), "빈칸을 확인하세요")
    no("NB-208", "a name instead of the image number", step("stop", **{"승인된 노드 이미지의 sha256: ID": "node:latest"}), "이미지 번호를 고치세요")
    no("NB-208", "another tool", step("stop", **{"first_start_recovery.py의 절대 경로": founding}), "검토된 파일과 다릅니다")
    no("NB-208", "another founding", step("stop", **{"따로 적어 둔 창설 원문의 SHA-256 64자": "0" * 64}), "창설 원문의 해시가")
    no("NB-208", "names before keep", step("names"), "keep부터 마치세요")
    (here / "volumes").write_text("sv-pc5-fixed-2\n")
    no("NB-208", "no such volume", step("stop"), "노드 볼륨을 확인하지 못했습니다")
    (here / "volumes").write_text("other\nsv-pc5-fixed\n")
    (here / "down").touch()
    no("NB-208", "Docker does not answer", step("stop"), "노드 볼륨을 확인하지 못했습니다")
    (here / "down").unlink()
    (here / "stops").touch()
    for s in ("stop", "keep"):
        no("NB-208", "the tool refuses " + s, step(s), "위 까닭으로 멈췄습니다", same=False)
        assert node.is_dir() and not kept.exists()
    (here / "stops").unlink()
    ok("NB-208", step("stop"), "RECOVERY_STEP_OK stop node5")
    got = runs()[-1]
    number = got[-1]
    place = "/var/lib/docker/volumes/sv-pc5-fixed/_data"
    assert len(number) == 64 and got == [PIPE, "run", "--rm", "--pull=never", "--network=none", "--read-only", "--user=0:0", "--security-opt=no-new-privileges", "--cap-drop=ALL",
        "--cap-add=DAC_OVERRIDE", "--pids-limit=96", "--memory=384m", "--label", "saintvision.first-start-recovery=" + number,
        "--mount", f"type=volume,source=sv-pc5-fixed,target={place},volume-nocopy", "--mount", "type=bind,source=/var/run/docker.sock,target=/var/run/docker.sock",
        "--mount", f"type=bind,source={tool},target=/recover.py,readonly", "--mount", f"type=bind,source={founding},target=/founding.json,readonly",
        "--entrypoint", "/usr/local/bin/python", MANAGER, "-I", "-B", "/recover.py", "stop", "--slot", "node5", "--operation", OPERATION, "--container", CID,
        "--image", IMAGE, "--founding-sha256", sha(founding), "--run", number], got
    print("OK NB-208 every argument reached docker.exe whole, with a space in the paths", flush=True)
    assert node.is_dir() and not kept.exists()
    for _ in range(2):
        ok("NB-208", step("keep"), "RECOVERY_STEP_OK keep node5")
        assert kept.is_dir() and not node.exists()
    node.mkdir()
    no("NB-208", "the folder in both places", step("keep"), "node5 폴더가 없거나 두 곳에")
    node.rmdir()
    come, away = TRUST / "handover", TRUST / "handover-kept" / OPERATION
    (come / "plan-full").mkdir(parents=True)
    (come / "bundles").mkdir()
    (come / "limits").mkdir()
    plan, limit = come / "plan-full/plan.json", come / "limits/node5.json"
    plan.write_bytes(json.dumps(dict(operation=OTHER)).encode())
    bundle(come / "bundles/node5.tar", {"founding.json": founding.read_bytes()})
    limit.write_bytes((kept / "limits.json").read_bytes())
    no("NB-208", "the plan of another founding", step("names"), "plan-full 폴더가 다른 창설의 것입니다")
    plan.write_bytes(founding.read_bytes())
    bundle(come / "bundles/node5.tar", {"founding.json": json.dumps(dict(operation=OTHER)).encode()})
    no("NB-208", "the bundle of another founding", step("names"), "bundles 폴더가 다른 창설의 것입니다")
    bundle(come / "bundles/node5.tar", {"founding.json": founding.read_bytes()})
    limit.write_bytes(b"{}")
    no("NB-208", "other limits", step("names"), "한도 파일이 보관한 노드의 것과 다릅니다")
    limit.write_bytes((kept / "limits.json").read_bytes())
    for _ in range(2):
        ok("NB-208", step("names"), f"RECOVERY_NAMES_FREE node5 {OPERATION} plan-full bundles")
        assert {p.name for p in away.iterdir()} == {"plan-full", "bundles"} and {p.name for p in come.iterdir()} == {"limits"}

    # NB-209: the succession has its own founding, bundle, key and limits.
    repo = TEMP / "repo"
    (repo / "tools").mkdir(parents=True)
    (repo / "tools/pc5_manager.py").write_text(f"""import json, pathlib, sys
here = pathlib.Path({str(here)!r})
with open(here / 'manager', 'a') as f: f.write(json.dumps(sys.argv[1:]) + '\\n')
if (here / ('fail-' + sys.argv[1])).exists(): sys.exit('synthetic stop')
if sys.argv[1] == 'create-founding': (here / 'containers').write_text({CID!r} + '\\n')
""", encoding="utf-8")
    asked = lambda: [json.loads(x) for x in (here / "manager").read_text().splitlines()] if (here / "manager").exists() else []
    parts = {n: n.encode() for n in ("ca.pem", "node-cert.pem", "peer-policy.json", "signer.pub")}
    next_one = json.dumps(dict(operation=OTHER)).encode()
    tar, key, limits = bundle(TEMP / "node5.tar", {"ca.pem": parts["ca.pem"], "founding.json": next_one, **parts}), TEMP / "node-key.pem", TEMP / "limits.json"
    key.write_bytes(b"synthetic key")
    limits.write_bytes(b'{"limits":6}')
    given = {"승인된 Python의 절대 경로": sys.executable, "후보 저장소 폴더의 절대 경로": repo, "새로 옮겨 온 node5.tar의 절대 경로": tar, "PC3 화면에서 적은 새 묶음의 해시": sha(tar),
             "이 PC에서 만든 node-key.pem의 절대 경로": key, "이 노드용으로 승인된 limits.json의 절대 경로": limits, "따로 적어 둔 limits.json의 SHA-256 64자": sha(limits),
             "따로 적어 둔 승계 원문의 SHA-256 64자": sha(next_one), "승인된 노드 이미지의 sha256: ID": IMAGE, "승인된 작업 이미지의 sha256: ID": WORK,
             "서버 설정과 같은 실행 프로필 이름": "training:renewable:2", "작업 이미지 안의 실행 파일 절대 경로": "/probe"}
    TAR, TARSHA = "새로 옮겨 온 node5.tar의 절대 경로", "PC3 화면에서 적은 새 묶음의 해시"
    kept.rename(TRUST / "elsewhere")
    no("NB-209", "nothing was kept", given, "보관한 node5 폴더가 없습니다")
    (TRUST / "elsewhere").rename(kept)
    no("NB-209", "a hash in capitals", {**given, TARSHA: sha(tar).upper()}, "해시는 소문자")
    (here / "volumes").write_text("other\n")
    no("NB-209", "no such volume", given, "노드 볼륨이 없습니다")
    (here / "volumes").write_text("sv-pc5-fixed\n")
    (here / "containers").write_text("d" * 64 + "\n")
    no("NB-209", "a container uses the volume", given, "컨테이너가 이미 있습니다")
    (here / "containers").write_text("")
    no("NB-209", "another bundle", {**given, TARSHA: "0" * 64}, "묶음의 해시가")
    short = bundle(TEMP / "short.tar", {"founding.json": next_one})
    no("NB-209", "a file is missing in the bundle", {**given, TAR: short, TARSHA: sha(short)}, "파일 목록이 다릅니다")
    no("NB-209", "another founding than noted", {**given, "따로 적어 둔 승계 원문의 SHA-256 64자": "0" * 64}, "승계 원문의 해시가", same=False)
    shutil.rmtree(TRUST / ("founding-approved-" + "0" * 16))
    no("NB-209", "other limits than noted", {**given, "따로 적어 둔 limits.json의 SHA-256 64자": "0" * 64}, "준비한 폴더가", same=False)
    assert not node.exists() and not asked()
    (here / "fail-import-node5").touch()
    no("NB-209", "the import fails", given, "자료를 넣지 못했습니다", same=False)
    assert [a[0] for a in asked()] == ["import-node5"]
    (here / "fail-import-node5").unlink()
    (node / "limits.json").write_bytes(b"{}")
    no("NB-209", "the folder is not this succession's", given, "이 승계의 것이 아니거나")
    (node / "limits.json").write_bytes(limits.read_bytes())
    (here / "fail-create-founding").touch()
    no("NB-209", "the creation fails", given, "컨테이너를 만들지 못했습니다", same=False)
    (here / "fail-create-founding").unlink()
    out = ok("NB-209", given, "NODE_CREATED node5")
    copy = TRUST / ("founding-approved-" + sha(next_one)[:16]) / "node5/founding.json"
    assert copy.read_bytes() == next_one and "FOUNDING_COPY " + str(copy) in out.replace("\r\n", "\n")
    once = ["import-node5", "--sha256", sha(next_one), "--image", IMAGE, "--cpu-image", WORK, "--profile", "training:renewable:2", "--executable", "/probe", "--limits-sha256", sha(limits)]
    assert asked() == [once, once, ["create-founding"], ["create-founding"]], asked()
    assert {p.name: p.read_bytes() for p in node.iterdir()} == {**parts, "founding.json": next_one, "node-key.pem": key.read_bytes(), "limits.json": limits.read_bytes()}
    print("OK NB-209 goes on where it stopped; what was imported is not imported again", flush=True)
    no("NB-209", "the second time", given, "컨테이너가 이미 있습니다")
    print("recovery windows PASS")


if __name__ == "__main__":
    main()
