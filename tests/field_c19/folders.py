"""NB-271a on a disposable Linux: the empty folders the exchange and the key keeping need, on PC2 and on PC3. Synthetic values only."""
import os
from pathlib import Path
import subprocess

from chain_case import TENANT
from common import PRIVATE, PY, REPO, Site, note, run
from terminal import where

TRUST, HERE = Path("/etc/saintvision/node-transition-approval"), Path("/etc/saintvision/sv-approval/slot")
ISSUANCE, WHO = TRUST / "issuance", "PC3이면 조직 UUID. PC2면 -"
OTHER = "12345678-1234-4234-8234-123456789099"


def main():
    PRIVATE.mkdir(mode=0o700, exist_ok=True)
    for path in (TRUST.parent, TRUST, ISSUANCE, HERE.parent):
        path.mkdir(mode=0o700, parents=True, exist_ok=True)
    TRUST.parent.chmod(0o755)

    def slot(name):
        HERE.write_text(name + "\n")
        HERE.chmod(0o600)

    def tree():
        return sorted((str(p), p.lstat().st_mode, p.lstat().st_ino) for p in ISSUANCE.rglob("*"))

    def clear():
        for path in sorted(ISSUANCE.rglob("*"), key=lambda p: -len(p.parts)):
            path.rmdir() if path.is_dir() and not path.is_symlink() else path.unlink()
    with Site(pc3=True) as t:
        def no(label, value, said, code=None):
            before = tree()
            t.no(label, "NB-271a", {WHO: value}, said, code)
            assert tree() == before, label
        no("no record of the slot", "-", "", None)
        slot("node1")
        no("another PC", "-", "맞지 않습니다", 2)
        slot("node2")
        no("PC2 with a tenant", TENANT, "맞지 않습니다", 2)
        two = [ISSUANCE / n for n in ("exchange", "sealed", "rescue")]
        two[0].mkdir(mode=0o700)  # what a stop after the first folder leaves
        for _ in range(2):
            t.ok("NB-271a", {WHO: "-"}, "ISSUANCE_FOLDERS_READY node2 3")
        assert sorted(ISSUANCE.iterdir()) == sorted(two) and all(p.stat().st_mode & 0o7777 == 0o700 for p in two)
        (two[1] / "kept.box").write_text("x")
        no("a folder in use", "-", "비어 있지 않습니다", 3)
        (two[1] / "kept.box").unlink()
        (two[1] / "\n").write_text("")
        no("a name that is only a line end", "-", "비어 있지 않습니다", 3)
        (two[1] / "\n").unlink()
        two[2].rmdir()
        two[1].chmod(0o750)
        no("open to a group, another one missing", "-", "소유자나 권한이 다릅니다", 3)
        two[1].chmod(0o700)
        os.chown(two[1], 1000, 1000)
        no("someone else's", "-", "소유자나 권한이 다릅니다", 3)
        two[1].rmdir()
        two[1].symlink_to(two[0])
        no("a link", "-", "폴더가 아니거나", 3)
        two[1].unlink()
        two[1].write_text("")
        no("a file of that name", "-", "폴더가 아니거나", 3)
        ISSUANCE.chmod(0o770)
        no("a folder above that others can change", "-", "root만 바꿀 수 있는 폴더가 아닙니다", 2)
        ISSUANCE.chmod(0o700)
        clear()
        slot("node3")
        no("PC3 without a tenant", "-", "조직 UUID를 확인하세요", 2)
        no("a path for a tenant", "../../x", "조직 UUID를 확인하세요", 2)
        no("no plan of this tenant here", TENANT, "설치 계획이 이 PC에 없습니다", 2)
        plan = ISSUANCE / "bootstrap" / TENANT / "installation.json"
        plan.parent.mkdir(mode=0o700, parents=True)
        plan.write_text("{}")
        home = ISSUANCE / "recovery"
        home.mkdir(mode=0o700)
        (home / OTHER).mkdir(mode=0o700)
        no("the record of another tenant", TENANT, "비어 있지 않습니다", 3)
        (home / OTHER).rmdir()
        (home / TENANT).mkdir(mode=0o700)
        for name in ("\n", TENANT + "\n"):
            (home / name).mkdir(mode=0o700)
            no("this tenant and a name with a line end", TENANT, "비어 있지 않습니다", 3)
            (home / name).rmdir()
        (home / TENANT).rmdir()
        tools = Path("/opt/saintvision")
        for name in ("tools", "deploy"):
            (tools / name).symlink_to(REPO / name)
        for name in ("issuance_transfer.py", "owner_custody.py", "owner_recovery.py", "owner_vault.py", "owner_catalog.py", "owner_restore.py"):
            (tools / name).write_bytes(Path(os.environ["GITHUB_WORKSPACE"], "custody", name).read_bytes())
        origin = [PY, "-B", str(tools / "owner_custody.py"), "origin", TENANT, OTHER, "1" * 64, "2" * 64]
        call = lambda: subprocess.run(origin, capture_output=True, text=True, stdin=subprocess.DEVNULL, timeout=60)
        early = call()
        assert early.returncode and "New origin" not in early.stdout
        note("OK the key keeping stops before the block", early.returncode)
        for _ in range(2):
            t.ok("NB-271a", {WHO: TENANT}, "ISSUANCE_FOLDERS_READY node3 5")
        assert {p.name for p in ISSUANCE.iterdir()} == {"bootstrap", "exchange", "rescue", "founding-plan", "recovery"}
        done = call()
        assert done.returncode == 0 and "New origin" in done.stdout, (done.stdout, done.stderr)
        note("OK the key keeping starts after the block")
        no("after the key keeping began", TENANT, "비어 있지 않습니다", 3)
        assert (home / TENANT / "origin.json").is_file()
    note("folders PASS")


if __name__ == "__main__":
    with where():
        main()
