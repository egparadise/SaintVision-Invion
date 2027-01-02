"""NB-262: the folder for used issuance slots, with the product's own reservation before and after it. Synthetic plan."""
import os
from pathlib import Path
import sys

from common import REPO, Site, note
from terminal import where

sys.path[:0] = [str(REPO / "tools"), str(REPO / "deploy/lan")]
from node_issuance_authority import reserve  # noqa: E402

TRUST = Path("/etc/saintvision/node-transition-approval")
SPENT = TRUST / "issuance/spent"


def refused(plan, slot, kind):
    try:
        reserve(TRUST, plan, slot)
    except kind as error:
        note("REFUSED the product's reservation", type(error).__name__)
    else:
        raise AssertionError("reserved")


with where():
    assert os.environ["GITHUB_ACTIONS"] == "true" and os.geteuid() == 0 and not TRUST.exists()
    nb = "NB-262"
    with Site() as t:
        t.no("before the public key", nb, (), "NB-147a의 product를 먼저", 2)
        (TRUST / "issuance").mkdir(mode=0o700, parents=True)
        TRUST.chmod(0o700)
        refused(b"plan", "CP", OSError)
        for name in ("founding", "issuance/bootstrap", "issuance/regular", "issuance/exchange"):
            (TRUST / name).mkdir(mode=0o700)
            t.no("issuance had begun: " + name, nb, (), "발급을 시작한 흔적", 3)
            (TRUST / name).rmdir()
        TRUST.chmod(0o770)
        t.no("others can change a parent", nb, (), "root만 바꿀 수 있는", 2)
        TRUST.chmod(0o700)
        SPENT.symlink_to("/root")
        t.no("a link", nb, (), "소유자나 권한이 다릅니다", 3)
        SPENT.unlink()
        t.ok(nb, (), "SPENT_READY 0")
        assert SPENT.stat().st_mode & 0o7777 == 0o700 and not list(SPENT.iterdir())
        t.ok(nb, (), "SPENT_READY 0")
        reserve(TRUST, b"plan", "CP")
        note("OK the product reserves a slot")
        (TRUST / "founding").mkdir(mode=0o700)
        kept = {p.name: p.read_bytes() for p in SPENT.iterdir()}
        t.ok(nb, (), "SPENT_READY 1")
        assert len(kept) == 1 and kept == {p.name: p.read_bytes() for p in SPENT.iterdir()}
        refused(b"plan", "CP", FileExistsError)
        SPENT.chmod(0o755)
        t.no("a folder others can read", nb, (), "소유자나 권한이 다릅니다", 3)
        assert SPENT.stat().st_mode & 0o7777 == 0o755 and kept == {p.name: p.read_bytes() for p in SPENT.iterdir()}
    note("spent PASS")
