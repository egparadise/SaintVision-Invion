"""NB-271b pasted into a real Windows PowerShell 5.1 window."""
import os
from pathlib import Path
import subprocess
import sys

from boot_windows import paste
from keys_windows import REPO, TRUST, own_files

PY, AT = "승인된 Python의 절대 경로", "후보 저장소 폴더의 절대 경로"


def main():
    own_files()
    os.environ.pop("PSModulePath", None)
    home = TRUST / "issuance"
    want = [home / n for n in ("exchange", "sealed", "rescue")]
    values = {PY: sys.executable, AT: REPO}

    def tree():
        return sorted((str(p), p.stat().st_ino) for p in TRUST.rglob("*")) if TRUST.exists() else None

    def no(label, said, given=values):
        before = tree()
        code, out = paste("NB-271b", given)
        assert code and said in out.replace("\r\n", "") and "ISSUANCE_FOLDERS_READY" not in out and tree() == before, (label, code, out[-1200:])
        print("REFUSED NB-271b", label, flush=True)
    no("no private folder yet", "STOP")
    subprocess.run(["powershell.exe", "-NoProfile", "-Command", r"""
      $r=Join-Path $env:USERPROFILE 'SaintVisionIssuance'; $me=[Security.Principal.WindowsIdentity]::GetCurrent().User.Value
      New-Item -ItemType Directory $r | Out-Null; icacls $r /inheritance:r /grant:r "*${me}:(OI)(CI)F" | Out-Null"""], check=True)
    home.mkdir()
    want[0].mkdir()  # what a stop after the first folder leaves
    for _ in range(2):
        code, out = paste("NB-271b", values)
        assert code == 0 and "ISSUANCE_FOLDERS_READY node5 3" in out, (code, out[-1200:])
        print("OK NB-271b", flush=True)
    assert sorted(home.iterdir()) == sorted(want)
    (want[1] / "kept.box").write_text("x")
    no("a folder in use", "not empty, already in use")
    (want[1] / "kept.box").unlink()
    want[2].rmdir()
    subprocess.run(["icacls", str(want[1]), "/grant", "*S-1-1-0:(M)"], check=True, capture_output=True)
    no("open to everyone, another one missing", "STOP")
    want[1].rmdir()
    subprocess.run(["cmd", "/c", "mklink", "/J", str(want[1]), str(want[0])], check=True, capture_output=True)
    no("a junction", "STOP")
    want[1].rmdir()
    want[1].write_text("")
    no("a file of that name", "not a folder")
    sys.path[:0] = [str(REPO / "tools"), str(REPO / "deploy/lan")]
    want[1].unlink()
    code, out = paste("NB-271b", values)
    assert code == 0, out[-900:]
    from node_bootstrap_issuance import secure
    import node_bootstrap_exchange  # noqa: F401  the product's own module that leaves its request there
    assert all(secure(p).is_dir() for p in want)
    print("OK the product accepts the folders", flush=True)
    print("folders windows PASS", flush=True)


if __name__ == "__main__":
    main()
