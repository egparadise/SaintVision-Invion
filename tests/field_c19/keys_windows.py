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
            child.write(left.pop(0) + "\r\n")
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
    sys.path.insert(0, str(REPO / "tools"))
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
    assert (TRUST / "issuance/product.spki-sha256").read_text().strip() == fingerprint(product)
    relay(at)
    print("windows keys PASS")


def relay(at):
    """Synthetic addresses and keys only. The product's own route check reads the finished file."""
    import hashlib
    ids = {f"node{n}": "nod_" + "0" * 25 + str(n) for n in range(1, 6)}
    founding, known, hosts = TRUST / "founding.json", TRUST / "known.txt", TRUST / "hosts.json"
    founding.write_bytes(json.dumps(dict(members={s: dict(id=i) for s, i in ids.items()})).encode())
    known.write_text("synthetic-host ssh-ed25519 AAAAsynthetic\n", encoding="ascii")
    site = dict(host="127.0.0.1", user="synthetic", port=22, alias="synthetic-host", knownHosts=str(known), identity=str(TRUST / "id"))
    hosts.write_text(json.dumps({s: site for s in list(ids)[:4]}), encoding="ascii")
    values = {**at, "SaintVisionIssuance 아래 founding.json의 절대 경로": founding, "따로 적어 둔 창설 원문의 SHA-256 64자": "0" * 64,
              "SaintVisionIssuance 아래 hosts.json의 절대 경로": hosts, "승인된 PC5 관리 이미지의 sha256: ID": "sha256:" + "1" * 64}
    code, out = paste("NB-151b", values)
    assert code and not (TRUST / "relay.json").exists(), out[-800:]
    values["따로 적어 둔 창설 원문의 SHA-256 64자"] = hashlib.sha256(founding.read_bytes()).hexdigest()
    code, out = paste("NB-151b", values)
    assert code == 0 and "RELAY_READY node1=" + ids["node1"] in out.replace("\r\n", ""), out[-1500:]
    code, out = paste("NB-151b", values)
    assert code, out[-800:]
    assert json.loads((TRUST / "relay.json").read_bytes())["nodes"] == ids


main()
