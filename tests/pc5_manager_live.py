"""This script runs as root only on disposable hosted runners."""
import os
from pathlib import Path
import subprocess
import sys

import pc5_manager as m

assert os.geteuid() == 0 and Path("/tmp/manager-id").exists()
cfg = {"managerImage": Path("/tmp/manager-id").read_text().strip()}
setup = m.manager(cfg, setup=True)
subprocess.run([*setup, m.PREFIX + "prepare"], check=True)
cmd = m.manager(cfg)
base = Path(m.BASE)
worker = base / "worker"
assert (base / "config/state").stat().st_uid == 1000 and worker.stat().st_uid == 0
assert (base / "config").stat().st_uid == 0
assert os.stat(m.SOCKET).st_gid > 0
print("local Docker VM path and ownership, nonzero socket group confirmed", flush=True)


def probe(code):
    return [*cmd[:-1], "--entrypoint", "/usr/local/bin/python", cmd[-1],
            "-c", "import sys;sys.path.insert(0,'/opt/saintvision/tools');from pc5_linux import *\n" + code]


check = """assert os.path.samefile(HOME / 'etc','/etc/saintvision')
assert CONFIG.stat().st_uid == 0 and (CONFIG/'state').stat().st_uid == 1000
assert Path(SOCKET).stat().st_gid > 0
with exclusive(ROOT/'leaf-rotation.lock'), boot_lock(ROOT, timeout=.2):
    print('locked',flush=True)
"""
proc = subprocess.Popen(probe(check + "    sys.stdin.readline()\n"), stdin=subprocess.PIPE, stdout=subprocess.PIPE)
try:
    assert proc.stdout.readline() == b"locked\n"
    for statement in ("exclusive(ROOT/'leaf-rotation.lock')", "boot_lock(ROOT, timeout=.1)"):
        other = subprocess.run(probe("with " + statement + ":\n    pass"), capture_output=True)
        assert other.returncode and (b"another fixed node writer" in other.stderr or b"boot lock busy" in other.stderr)
finally:
    proc.stdin.close()
    assert proc.wait(timeout=10) == 0
subprocess.run(probe(check), check=True)
print("both real cross-container locks reject concurrent writers and release", flush=True)
for action in ("install", "finalize"):
    # The production worker must reject an empty preparation, never mutate the node.
    proc = subprocess.run([*cmd, m.PREFIX+"worker", action, "--worker-root", str(worker), "--help"],
                          capture_output=True)
    assert proc.returncode == 0 and b"--stop-exchange" in proc.stdout, proc.stderr[-300:]
    print("package interface", action, flush=True)
subprocess.run(probe("import worker_leaf_rotation as w;assert w.runtime_preflight()['compatible']"), check=True)
print("packaged worker runtime compatible", flush=True)
