"""Exercise the production loaders without a source mount or a privileged user."""

import hashlib
import os
from pathlib import Path
import subprocess


PROBE = """
import hashlib
import os
from pathlib import Path
import stat
import sys

from inv.contracts import catalog
from saintvision.services import release_acceptance_policy as policy
from saintvision.services import release_acceptance_resolver as targets

assert (os.geteuid(), os.getegid()) == (65532, 65532)
directory = Path("/app/contracts")
assert directory.is_dir(), "missing release registry directory"
assert stat.S_IMODE(directory.stat().st_mode) == 0o555
assert set(directory.iterdir()) == {policy.REGISTRY_PATH, targets.REGISTRY_PATH}
for path, digest in zip((policy.REGISTRY_PATH, targets.REGISTRY_PATH), sys.argv[1:], strict=True):
    info = path.lstat()
    assert stat.S_ISREG(info.st_mode) and info.st_uid == 0
    assert stat.S_IMODE(info.st_mode) == 0o444
    assert hashlib.sha256(path.read_bytes()).hexdigest() == digest
assert policy.load(pinned_sha256=sys.argv[1], pinned_version=1).usable
assert targets.load_target_registry().file_sha256 == sys.argv[2]
assert catalog()["$defs"]
print("release registries loaded")
"""


def test_api_image_loads_release_registries_as_runtime_user():
    contracts = Path(__file__).resolve().parents[1] / "contracts"
    digests = [
        hashlib.sha256((contracts / f"release-acceptance-{kind}-registry-v1.json").read_bytes()).hexdigest()
        for kind in ("policy", "target")
    ]
    check = subprocess.run(
        ["docker", "run", "--rm", "--network=none", "--read-only", os.environ["INV_TEST_SERVER_IMAGE"],
         "python", "-B", "-c", PROBE, *digests],
        capture_output=True, text=True, timeout=90,
    )
    assert check.returncode == 0, check.stderr
    assert check.stdout.strip() == "release registries loaded"
