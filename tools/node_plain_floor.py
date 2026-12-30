"""Read-only host entry point for the legacy plain-layout floor observer."""
import argparse
import os
from pathlib import Path
import re
import stat
import subprocess
import sys


def serving_pid(cid):
    if not re.fullmatch("[a-f0-9]{64}", cid):
        raise ValueError("full container ID required")
    raw = subprocess.check_output(
        ["/usr/bin/docker", "--host", "unix:///var/run/docker.sock", "inspect",
         "--format", "{{.State.Pid}}", cid], timeout=5, text=True)
    pid = int(raw)
    if pid < 1:
        raise ValueError("legacy serving process unavailable")
    return pid


def verify_legacy_owner(pid):
    proc = Path("/proc") / str(pid)
    exe = (proc / "exe").stat()
    journal = (proc / "root/state/journal").lstat()
    uid_fields = next(line for line in (proc / "status").read_text().splitlines()
                      if line.startswith("Uid:")).split()[1:]
    if (not stat.S_ISDIR(journal.st_mode) or not stat.S_ISREG(exe.st_mode)
            or uid_fields != [str(journal.st_uid)] * 4 or exe.st_uid != journal.st_uid):
        raise ValueError("legacy plain observer requires matching executable, process and journal owners")
    if not os.path.samestat(exe, (proc / "root/inv-node").stat()):
        raise ValueError("legacy installed executable differs from serving executable")


def observe(cid, tenant, node, epoch, nonce):
    if not re.fullmatch("[0-9a-f]{64}", nonce):
        raise ValueError("fresh observation nonce required")
    pid = serving_pid(cid)
    verify_legacy_owner(pid)
    result = subprocess.check_output([
        "/usr/bin/docker", "--host", "unix:///var/run/docker.sock", "exec", cid, "/inv-node",
        "--observe-peer-policy-floor", "--tenant", tenant, "--node", node, "--epoch", epoch,
        "--state", "/state/journal", "--peer-policy", "/state/peer-policy.json",
        "--tls-cert", "/state/node-cert.pem", "--tls-key", "/state/node-key.pem",
        "--peer-floor-nonce", nonce], timeout=15)
    if serving_pid(cid) != pid:
        raise ValueError("legacy serving process changed")
    verify_legacy_owner(pid)
    return result


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    for key in ("container", "tenant", "node", "epoch", "nonce"):
        parser.add_argument("--" + key, required=True)
    args = parser.parse_args()
    try:
        sys.stdout.buffer.write(observe(args.container, args.tenant, args.node, args.epoch, args.nonce))
    except (ValueError, OSError, StopIteration, subprocess.SubprocessError) as exc:
        parser.exit(1, (str(exc) if isinstance(exc, ValueError) else "legacy observer unavailable") + "\n")
