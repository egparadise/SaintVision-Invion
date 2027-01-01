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


def main():
    subprocess.run(["powershell.exe", "-NoProfile", "-Command", r"""
      $r=Join-Path $env:USERPROFILE 'SaintVisionIssuance'; $me=[Security.Principal.WindowsIdentity]::GetCurrent().User.Value
      foreach($d in @($r,(Join-Path $r 'issuance'))){ New-Item -ItemType Directory $d | Out-Null; icacls $d /inheritance:r /grant:r "*${me}:(OI)(CI)F" | Out-Null }"""], check=True)
    at = {"승인된 Python의 절대 경로": sys.executable, "후보 저장소 폴더의 절대 경로": REPO}
    phrase = "synthetic phrase 19"
    code, out = paste("NB-146", at, [phrase, phrase])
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
    print("windows keys PASS")


main()
