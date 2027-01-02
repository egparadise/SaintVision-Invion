"""The two PC5 blocks in Windows PowerShell with a synthetic profile. Passwords answer the real prompt."""
import json
import os
from pathlib import Path
import subprocess
import sys

BLOCKS = json.loads(Path(__file__).with_name("blocks.json").read_text(encoding="utf-8"))["blocks"]
REPO = Path(os.environ["GITHUB_WORKSPACE"])
TRUST = Path(os.environ["USERPROFILE"]) / "SaintVisionIssuance"
assert os.environ["GITHUB_ACTIONS"] == "true" and not TRUST.exists()


def own_files():
    """A hosted runner is elevated, so Administrators would own new files. PC5 runs as an ordinary account."""
    import ctypes
    from ctypes import wintypes
    api, kernel = ctypes.WinDLL("advapi32", use_last_error=True), ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.GetCurrentProcess.restype = wintypes.HANDLE
    api.OpenProcessToken.argtypes = [wintypes.HANDLE, wintypes.DWORD, ctypes.POINTER(wintypes.HANDLE)]
    api.GetTokenInformation.argtypes = [wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD, ctypes.POINTER(wintypes.DWORD)]
    api.SetTokenInformation.argtypes = [wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD]
    token, size, user = wintypes.HANDLE(), wintypes.DWORD(), ctypes.create_string_buffer(256)
    assert api.OpenProcessToken(kernel.GetCurrentProcess(), 0x0088, ctypes.byref(token)), ctypes.get_last_error()
    assert api.GetTokenInformation(token, 1, user, len(user), ctypes.byref(size)), ctypes.get_last_error()
    owner = ctypes.c_void_p.from_buffer(user)
    assert api.SetTokenInformation(token, 4, ctypes.byref(owner), ctypes.sizeof(owner)), ctypes.get_last_error()


def paste(name, values, answers=()):
    """A console is required by the key tool, so the block runs in a pseudo console."""
    import winpty
    text = BLOCKS[name]["text"]
    for old, new in values.items():
        assert text.count("'<" + old + ">'") == 1, old
        text = text.replace("'<" + old + ">'", "'" + str(new) + "'")
    script = Path(os.environ["RUNNER_TEMP"]) / (name + ".ps1")
    script.write_text(text + "\n'BLOCK_END ' + $?\n", encoding="utf-8-sig")
    child = winpty.PtyProcess.spawn(["powershell.exe", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(script)], dimensions=(50, 250))
    got, left = "", list(answers)
    while child.isalive():
        try:
            got += child.read(4096)
        except EOFError:
            break
        if left and got.count("password: ") > len(answers) - len(left):
            child.write(left.pop(0) + "\r")  # Enter; a second character would answer the next prompt
    child.wait()
    for secret in answers:
        assert secret not in got
    print(name, "exit", child.exitstatus)
    return child.exitstatus, got


def why():
    """Which of the product's own checks refused; synthetic folders only."""
    sys.path.insert(0, str(REPO / "tools"))
    from node_bootstrap_windows import CHECK
    for path in (TRUST, TRUST / "approval-mode", TRUST / "approval-mode/writer-operator"):
        got = subprocess.run(["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", CHECK], capture_output=True,
                             env=dict(os.environ, SV_CHECK_PATH=str(path), SV_OWNER_ONLY="0"))
        acl = subprocess.run(["powershell.exe", "-NoProfile", "-Command", "(Get-Acl -LiteralPath '" + str(path) + "').Sddl"], capture_output=True)
        print("CHECK", path.name, got.returncode, got.stderr.decode(errors="replace")[:200], acl.stdout.decode().strip())


def main():
    own_files()
    os.environ.pop("PSModulePath", None)  # the job shell is PowerShell 7; its module path hides Get-Acl from 5.1
    subprocess.run(["powershell.exe", "-NoProfile", "-Command", r"""
      $r=Join-Path $env:USERPROFILE 'SaintVisionIssuance'; $me=[Security.Principal.WindowsIdentity]::GetCurrent().User.Value
      foreach($d in @($r,(Join-Path $r 'issuance'))){ New-Item -ItemType Directory $d | Out-Null; icacls $d /inheritance:r /grant:r "*${me}:(OI)(CI)F" | Out-Null }"""], check=True)
    at = {"승인된 Python의 절대 경로": sys.executable, "후보 저장소 폴더의 절대 경로": REPO}
    phrase = "synthetic phrase 19"
    code, out = paste("NB-146", at, [phrase, phrase])
    if code:
        why()
    assert code == 0 and "ENABLE_KEY_READY" in out, out[-1500:]
    home = TRUST / "approval-mode/writer-operator"
    assert {p.name for p in home.iterdir()} == {"operator.pk8", "operator.pub", "operator.spki-sha256"}
    assert (home / "operator.pk8").read_bytes().startswith(b"-----BEGIN ENCRYPTED PRIVATE KEY-----")
    code, out = paste("NB-146", at)
    assert code and "이미 만든" in out, out[-800:]
    sys.path[:0] = [str(REPO / "tools"), str(REPO / "deploy/lan")]
    import getpass
    import node_issuance_authority as authority
    real, getpass.getpass = getpass.getpass, lambda *_: phrase
    sys.stdin.isatty = lambda: True
    key = authority.unlock(home / "operator.pk8")
    getpass.getpass = real
    from inv.single_receipt import fingerprint
    assert fingerprint(key) == (home / "operator.spki-sha256").read_text().strip()
    from cryptography.hazmat.primitives import serialization as ser
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
    product = Ed25519PrivateKey.generate()
    src = Path(os.environ["RUNNER_TEMP"]) / "product.pub"
    src.write_bytes(product.public_key().public_bytes(ser.Encoding.PEM, ser.PublicFormat.SubjectPublicKeyInfo))
    values = {**at, "옮겨 온 product.pub의 절대 경로": src, "PC3 화면에서 적은 지문 64자": "0" * 64}
    code, out = paste("NB-147b", values)
    assert code and not (TRUST / "issuance/product.pub").exists(), out[-800:]
    values["PC3 화면에서 적은 지문 64자"] = fingerprint(product)
    code, out = paste("NB-147b", values)
    assert code == 0 and "PUBLIC_KEY_INSTALLED product" in out, out[-1500:]
    code, out = paste("NB-147b", values)
    assert code, out[-800:]
    (TRUST / "issuance/product.spki-sha256").unlink()  # the power went between the two files
    (TRUST / "issuance/product.spki-sha256.new-0123").write_bytes(b"")
    code, out = paste("NB-147b", values)
    assert code == 0 and "PUBLIC_KEY_INSTALLED product" in out, out[-1500:]
    assert (TRUST / "issuance/product.spki-sha256").read_text().strip() == fingerprint(product)
    relay(at)
    resources()
    handoff(at)
    print("windows keys PASS")


def relay(at):
    """Synthetic addresses and keys only. The product's own route check reads the finished file."""
    import hashlib
    ids = {f"node{n}": "nod_" + "0" * 25 + str(n) for n in range(1, 6)}
    import io
    import tarfile
    founding, known, hosts = TRUST / "founding.json", TRUST / "known.txt", TRUST / "hosts.json"
    founding.write_bytes(json.dumps(dict(members={s: dict(id=i) for s, i in ids.items()})).encode())
    known.write_text("synthetic-host ssh-ed25519 AAAAsynthetic\n", encoding="ascii")
    site = dict(host="127.0.0.1", user="synthetic", port=22, alias="synthetic-host", knownHosts=str(known), identity=str(TRUST / "id"))
    hosts.write_text(json.dumps({s: site for s in list(ids)[:4]}), encoding="ascii")
    def bundle(name, parts=("ca.pem", "founding.json", "node-cert.pem", "peer-policy.json", "signer.pub")):
        made = TRUST / name
        with tarfile.open(made, "w") as out:
            folder = tarfile.TarInfo("node5/")
            folder.type, folder.mode = tarfile.DIRTYPE, 0o700
            out.addfile(folder)
            for part in parts:
                raw = founding.read_bytes() if part == "founding.json" else b"synthetic"
                one = tarfile.TarInfo("node5/" + part)
                one.size, one.mode = len(raw), 0o600
                out.addfile(one, io.BytesIO(raw))
        return {"옮겨 온 node5.tar의 절대 경로": made, "PC3 화면에서 적은 이 묶음의 해시": hashlib.sha256(made.read_bytes()).hexdigest()}
    approved, sent = TRUST / "founding-approved", bundle("node5.tar")
    values = {**at, **sent, "따로 적어 둔 창설 원문의 SHA-256 64자": "0" * 64,
              "SaintVisionIssuance 아래 hosts.json의 절대 경로": hosts, "승인된 PC5 관리 이미지의 sha256: ID": "sha256:" + "1" * 64}
    for change in ({"PC3 화면에서 적은 이 묶음의 해시": "0" * 64}, bundle("more.tar", ("ca.pem", "founding.json", "node-cert.pem", "other", "peer-policy.json", "signer.pub"))):
        code, out = paste("NB-151b", {**values, **change})
        assert code and not approved.exists() and not (TRUST / "relay.json").exists(), out[-800:]
    code, out = paste("NB-151b", values)
    assert code and not (TRUST / "relay.json").exists() and "RELAY_READY" not in out, out[-800:]
    values["따로 적어 둔 창설 원문의 SHA-256 64자"] = hashlib.sha256(founding.read_bytes()).hexdigest()
    (TRUST / "founding-approved.new-0123/node5").mkdir(parents=True)  # the power went while either was written
    (TRUST / "founding-approved.new-0123/node5/founding.json").write_bytes(b"{")
    (TRUST / "relay.json.new-0123").write_bytes(b"")
    code, out = paste("NB-151b", values)
    assert code == 0 and "RELAY_READY node1=" + ids["node1"] in out.replace("\r\n", "") and "FOUNDING_COPY" in out, out[-1500:]
    assert [p.name for p in (approved / "node5").iterdir()] == ["founding.json"] and (approved / "node5/founding.json").read_bytes() == founding.read_bytes()
    code, out = paste("NB-151b", values)
    assert code, out[-800:]
    assert json.loads((TRUST / "relay.json").read_bytes())["nodes"] == ids



def resources():
    """NB-190b with a stand-in docker command: Docker Desktop is absent here."""
    fake = Path(os.environ["RUNNER_TEMP"]) / "docker-stand-in"
    fake.mkdir()
    before = os.environ["PATH"]
    os.environ["PATH"] = str(fake) + os.pathsep + before
    try:
        for said, fine in (("8:17179869184:linux", True), ("8:17179869184:windows", False), ("", False)):
            (fake / "docker.cmd").write_text("@echo off\r\n" + ("echo " + said if said else "exit /b 1") + "\r\n", encoding="ascii")
            code, out = paste("NB-190b", {})
            found = __import__("re").search(r"RESOURCE node5 8:17179869184:[1-9]\d{8,}", out)
            assert bool(found) is fine and (code == 0) is fine, out[-800:]
    finally:
        os.environ["PATH"] = before


def handoff(at):
    """Docker Desktop is absent here, so a stand-in records the arguments. Only the blocks' own checks are proved."""
    import hashlib
    fake = Path(os.environ["RUNNER_TEMP"]) / "stand-in"
    (fake / "tools").mkdir(parents=True)
    log = fake / "calls"
    body = f"""import json, sys
from pathlib import Path
with open({str(log)!r}, "a") as out: out.write(json.dumps(sys.argv[1:]) + "\\n")
if sys.argv[1] == "renew":
    out = Path.home() / "SaintVisionIssuance/renewal-node5" / sys.argv[3] / "results"
    sys.argv[2] = sys.argv[2].removeprefix("export-")
    out.mkdir(exist_ok=True)
    (out / (sys.argv[2] + ("-" + sys.argv[5] if len(sys.argv) > 5 else "") + ".json")).write_text("{{}}")
"""
    for name in ("pc5_manager.py", "pc5_volume_check.py", "node_founding_backup_relay.py"):
        (fake / "tools" / name).write_text(body, encoding="ascii")
    calls = lambda: [json.loads(x) for x in log.read_text().splitlines()] if log.exists() else []
    at = {**at, "후보 저장소 폴더의 절대 경로": fake}
    image = "sha256:" + "1" * 64

    def good(name, values, mark, expected):
        before = len(calls())
        code, out = paste(name, values)
        assert code == 0 and mark in out, out[-1500:]
        assert calls()[before:] == [expected], calls()[before:]

    def bad(name, values):
        before = len(calls())
        code, out = paste(name, values)
        assert code and len(calls()) == before, out[-800:]

    copy, node_image = Path(os.environ["RUNNER_TEMP"]) / "copy", "sha256:" + "2" * 64
    (copy / "fieldtrial").mkdir(parents=True)
    (copy / "fieldtrial/pc5_trial.py").write_text(body, encoding="ascii")
    ready = {**at, "fieldtrial이 든 배포 사본 폴더의 절대 경로": copy, "승인된 PC5 관리 이미지의 sha256: ID": image,
             "승인된 노드 이미지의 sha256: ID": node_image, "승인된 node5의 외부 포트": "18555"}
    bad("NB-170a", ready)  # the stand-in is not the reviewed tool
    import re
    block = BLOCKS["NB-170a"]
    block["text"], n = re.subn("-ne '[0-9a-f]{64}'", "-ne '" + hashlib.sha256((copy / "fieldtrial/pc5_trial.py").read_bytes()).hexdigest() + "'", block["text"])
    assert n == 1
    good("NB-170a", ready, "", ["--image", image, "--node-image", node_image, "--port", "18555"])
    for port in ("0", "70000", "18555x"):
        bad("NB-170a", {**ready, "승인된 node5의 외부 포트": port})
    bad("NB-170a", {**ready, "승인된 노드 이미지의 sha256: ID": image})
    (copy / ".git").mkdir()
    bad("NB-170a", ready)

    public = TRUST / "approval-mode/writer-operator/operator.pub"
    operator = {**at, "정지 운영자 공개키 operator.pub의 절대 경로": public, "키를 만들 때 따로 적어 둔 공개키 지문 64자": "4" * 64}
    for _ in range(2):
        good("NB-171", operator, "OPERATOR_KEY_READY node5", ["trust-operator", "--pin", "4" * 64])
    assert (TRUST / "operator-node5/operator.pub").read_bytes() == public.read_bytes()
    (TRUST / "operator-node5/extra").write_text("x")
    bad("NB-171", operator)

    founding, sha = TRUST / "founding.json", hashlib.sha256((TRUST / "founding.json").read_bytes()).hexdigest()
    backup = {**at, "승인된 founding.json의 절대 경로": founding, "따로 적어 둔 창설 원문의 SHA-256 64자": sha, "따로 확인한 공개 수신자 age1...": "age1" + "q" * 58}
    bad("NB-172", {**backup, "따로 적어 둔 창설 원문의 SHA-256 64자": "0" * 64})
    bad("NB-172", {**backup, "따로 확인한 공개 수신자 age1...": "AGE-SECRET-KEY-SYNTHETIC"})
    for _ in range(2):
        good("NB-172", backup, "BACKUP_READY node5", ["backup-setup", "--sha256", sha, "--recipient", "age1" + "q" * 58])

    op, end = "12345678-1234-4234-8234-123456789012", "2027-01-31T00:00:00Z"
    plan = TRUST / "backup-check/founding.json"
    plan.parent.mkdir()
    plan.write_text(json.dumps(dict(operation=op)), encoding="ascii")
    sha = hashlib.sha256(plan.read_bytes()).hexdigest()
    look = {"승인된 founding.json의 절대 경로": plan, "따로 적어 둔 창설 원문의 SHA-256 64자": sha}

    def turn(work, said, copy="none"):
        return {**at, **look, "PC5 백업 작업 폴더의 절대 경로": TRUST / work, "앞 블록의 마지막 줄 전체": said, "COPY 뒤의 글자. 없으면 none": copy}

    def told(wanted):
        code, out = paste("NB-210", look)
        assert code == 0 and wanted in out, out[-1500:]
    ready, head = f"PC4_BACKUP_FOLDER_READY {op} {end}", ["--approval", str(plan), "--sha256", sha, "--expires", end, "--work"]
    told("PC5_BACKUP_NOT_COMPLETE " + op)
    busy = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(600)", "node_founding_backup_relay"])
    bad("NB-210", look)
    bad("NB-212", turn("backup-1", ready))
    busy.kill()
    busy.wait()
    good("NB-212", turn("backup-1", ready), "FOUNDING_BACKUP_PINNED " + op, ["collect", *head, str(TRUST / "backup-1")])
    bad("NB-212", turn("backup-1", ready))
    bad("NB-212", turn("backup-1/deeper", ready))
    bad("NB-212", turn("backup-2", ready.replace("1234-4", "1235-4")))
    for cut in (b"", b"\0" * 40, b'{"backups":{'):  # what a power loss leaves
        (TRUST / "backup-1/backup.json").write_bytes(cut)
        told("PC5_BACKUP_NOT_COMPLETE " + op)
    row = dict(backups={str(i): "a" * 64 for i in range(11)}, expires=end, operation=op, purpose="saintvision/node-fixed-first-finalization/v4")
    raw = json.dumps(row, sort_keys=True, separators=(",", ":")).encode()
    copy64, hashed = __import__("base64").b64encode(raw).decode(), hashlib.sha256(raw).hexdigest()
    whole = f"PC4_BACKUP_COMPLETE {hashed} {op}"
    bad("NB-212", turn("backup-2", whole))
    bad("NB-212", turn("backup-2", whole.replace(hashed, "0" * 64), copy64))
    assert not (TRUST / "backup-2").exists()
    good("NB-212", turn("backup-2", whole, copy64), "FOUNDING_BACKUP_PINNED " + op, ["resume", *head, str(TRUST / "backup-2")])
    assert (TRUST / "backup-2/backup.json").read_bytes() == raw
    told(f"PC5_BACKUP_COMPLETE {hashed} {op}")
    good("NB-212", turn("backup-2", f"PC5_BACKUP_COMPLETE {hashed} {op}"), "FOUNDING_BACKUP_PINNED " + op, ["resume", *head, str(TRUST / "backup-2")])
    (TRUST / "backup-1/backup.json").write_bytes(raw)
    bad("NB-210", look)  # two whole lists
    (TRUST / "backup-1/backup.json").unlink()

    batch, nonce = "5" * 64, "6" * 64
    (TRUST / "renewal-node5" / batch / "finalize").mkdir(parents=True)
    renew = lambda step, n: {**at, "inspect-install, finalize, export-finalize, attest-finalized 가운데 하나": step, "승인한 batch.json의 SHA-256 64자": batch,
                             "inspect-install일 때 PC3가 준 공통 nonce 64자. 다른 단계는 -": n}
    good("NB-173", renew("inspect-install", nonce), "PC5_RENEWAL_STEP_OK inspect-install", ["renew", "inspect-install", batch, "--nonce", nonce])
    for step in ("finalize", "export-finalize"):
        good("NB-173", renew(step, "-"), "PC5_RENEWAL_STEP_OK " + step, ["renew", step, batch])
    good("NB-173", renew("attest-finalized", "-"), "PC5_RENEWAL_STEP_OK attest-finalized", ["renew", "attest-finalized", batch])
    for step, n in (("inspect-install", "-"), ("finalize", nonce), ("install", "-")):
        bad("NB-173", renew(step, n))
    (TRUST / "renewal-node5" / batch / "finalize/scope.json").write_text("{}")
    for step in ("finalize", "export-finalize"):
        bad("NB-173", renew(step, "-"))
    first(at, fake, batch)


def first(at, fake, batch):
    """The reviewed tool itself runs and stops at the missing Docker Desktop; nothing is sent."""
    import shutil
    copy = fake.parent / "deployed"
    for name in ("tools", "deploy/lan", "contracts/proposed/fleet5-node-ca-r3"):
        shutil.copytree(REPO / name, copy / name)
    (copy / "fieldtrial").mkdir()
    tool = copy / "fieldtrial/s14.py"
    python, slot5 = {k: v for k, v in at.items() if k.startswith("승인된")}, "node1부터 node5 가운데 이번 한 자리"
    common = {**python, "fieldtrial이 든 배포 사본 폴더의 절대 경로": copy, "따로 적어 둔 batch.json의 SHA-256 64자": batch}
    install = {**common, slot5 + ". 설치": "node5"}
    sign = {**common, slot5: "node5", "PC4 화면에서 읽은 이번 요청의 SHA-256 64자": "7" * 64}
    for content, said in ((b"changed", "검토된 파일과"), ((REPO / "tests/field_c19/s14.py").read_bytes(), "STOP FileNotFoundError")):
        tool.write_bytes(content)
        for name, values in (("NB-139", install), ("NB-142b", sign)):
            code, out = paste(name, values)
            assert code and said in out and "usage" not in out, out[-1500:]
    (copy / "fieldtrial/renewal_step.py").write_bytes(b"import sys; open('ran','w')")
    later = {**common, "install 또는 finalize": "install", "node1부터 node5 가운데 이번 갱신의 대상 한 자리": "node5"}
    for change, said in (({}, "승인된 파일과 다릅니다"), ({"install 또는 finalize": "close"}, "빈칸을 확인"), ({"node1부터 node5 가운데 이번 갱신의 대상 한 자리": "node6"}, "빈칸을 확인")):
        code, out = paste("NB-187", {**later, **change})
        assert code and said in out and not (copy / "ran").exists(), out[-800:]
    code, out = paste("NB-139", {**install, slot5 + ". 설치": "node6"})
    assert code and "빈칸을 확인" in out, out[-800:]


if __name__ == "__main__":
    main()
