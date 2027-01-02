"""Field-only, one slot per invocation. No transport of directories or user-selected files."""
import argparse
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import time

BASE = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(BASE / "tools"), str(BASE / "deploy/lan")]
import renewal_relay as relay
import first_release_relay as release
import node_first_release_signing as signing
from node_transition_approval import HEX, NODE, digest, require, secure
from node_renewal_stop import canonical

ROOT = Path("/etc/saintvision/s14")
NORMAL = Path("/opt/saintvision/normal")
ISSUE = "/opt/saintvision/s14-check"
INSTALL = "/opt/saintvision/s14-install"


def read(path):
    source = relay.protected(path)
    require(source.is_file() and source.stat().st_nlink == 1, "one regular file required")
    with source.open("rb") as stream:
        raw = stream.read(relay.LIMIT + 1)
    require(0 < len(raw) <= relay.LIMIT, "invalid size")
    return raw


def run(cmd, data=b"", timeout=15):
    result = subprocess.run(cmd, input=data, capture_output=True, check=True, timeout=timeout)
    require(len(result.stdout) <= relay.LIMIT, "oversized reply")
    return result.stdout


def publish(path, raw):
    # No clobber. A crash can leave a scratch file but never a partial published file.
    parent = relay.protected(path.parent)
    with tempfile.NamedTemporaryFile(dir=parent, delete=False) as f:
        tmp = Path(f.name)
        f.write(raw)
        f.flush()
        os.fsync(f.fileno())
    try:
        if os.name == "nt":
            tmp.rename(path)
        else:
            import ctypes
            rename = ctypes.CDLL(None, use_errno=True).renameat2
            rename.argtypes = (ctypes.c_int, ctypes.c_char_p, ctypes.c_int, ctypes.c_char_p, ctypes.c_uint)
            fd = os.open(parent, os.O_DIRECTORY | os.O_NOFOLLOW)
            try:
                # RENAME_NOREPLACE keeps a published receipt at exactly one link.
                if rename(fd, os.fsencode(tmp.name), fd, os.fsencode(path.name), 1):
                    code = ctypes.get_errno()
                    raise OSError(code, os.strerror(code))
                os.fsync(fd)
            finally:
                os.close(fd)
    finally:
        tmp.unlink(missing_ok=True)
    require(read(path) == raw, "publication differs")


def permit(raw, proposal=None, *, expired=False, count=(5, 4)):
    # Only the controller sees whether one member left during this renewal. It signs the number of the others.
    obj = relay.decode(raw)
    body = obj["body"]
    age = time.time() - body["issued"]
    require(set(obj) == {"body", "signature"} and re.fullmatch("[0-9a-f]{128}", obj["signature"])
            and set(body) == {"kind", "issued", "count", "remaining", "closure", "proposal"}
            and body["kind"] == "install" and body["closure"] is False
            and type(body["count"]) is int and body["count"] in count
            and type(body["remaining"]) is int and 1 <= body["remaining"] <= body["count"]
            and type(body["issued"]) in (int, float) and (age > 60 if expired else -2 <= age <= 60)
            and HEX.fullmatch(body["proposal"]) and (proposal is None or proposal == body["proposal"]),
            "wrong installation grant")
    return canonical(obj)


def sign(home, cmd, node, batch, expected):
    require(HEX.fullmatch(expected), "PC4 digest required")
    raw = run([*cmd, "fetch", expected])
    grant = release.checked(raw, expected)
    require((grant["node"], grant["batch"]) == (node, batch), "wrong node or batch")
    directory = home / ("first-" + expected)
    if os.name == "nt":
        relay.protected(home)
        directory.mkdir(exist_ok=True)
    else:
        directory.mkdir(mode=0o700, exist_ok=True)
    folder = relay.protected(directory)
    require({p.name for p in folder.iterdir()} <= {"request.json", "response.json"}, "unexpected file")
    request, response = folder / "request.json", folder / "response.json"
    if not request.exists():
        publish(request, raw)
    require(read(request) == raw, "different local request")
    if not response.exists():
        signing.sign(folder, expected)
    answer = read(response)
    signing.check_response(answer, expected)
    require(read(request) == raw, "request changed")
    release.checked(raw, expected)
    require(not run([*cmd, "return", expected], answer), "unexpected reply")
    print("Sealed response delivered. Check the PC4 issue result before finalize.")


def linux(role, slot, batch, node):
    import fcntl
    require(role in ("check", "install") and slot in relay.SLOTS and HEX.fullmatch(batch)
            and NODE.fullmatch(node), "invalid scope")
    os.umask(0o077)
    folder = secure(ROOT / batch / slot / role)
    plan = relay.decode(read(folder / "plan.json"))
    require(plan["node"] == node and plan["slot"] == slot and plan["batch"] == batch, "wrong plan")
    bundle = secure(Path(plan["bundle"]))
    manifest = read(bundle / "batch.json")
    require(digest(manifest) == batch, "wrong manifest")
    rows = relay.decode(manifest)["nodes"]
    require(len(rows) == len({row["nodeId"] for row in rows}) == 5, "wrong fleet")
    row, = [row for row in rows if row["nodeId"] == node]
    target = bundle / "nodes" / node
    proposal = digest(read(target / "rotation.json"))
    require(proposal == row["proposalDigest"], "wrong proposal")
    fd = os.open(folder/"lock", os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, "rb+") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        if role == "check":
            require(not sys.stdin.buffer.read(1), "no input allowed")
            from departure_note import ask, departed
            left = departed(batch)
            if left:
                require(node != left["node"], "node left during this renewal")
                raw = ask("permit", batch, slot, wait=13)
            else:
                raw = run([sys.executable, "-B", secure(NORMAL/"tools/node_fleet_preflight.py"),
                           "--state", secure(Path(plan["state"])), "--bundle", bundle,
                           "--checked", secure(Path(plan["checked"])), "--node", node])
            sys.stdout.buffer.write(permit(raw, proposal, count=(4,) if left else (5,)))
            return
        require(slot != "node5", "use PC5 manager")
        root = secure(Path(plan["worker-root"]))
        require(not (root/"first-fixed-finalized.json").exists(), "first renewal only")
        raw = sys.stdin.buffer.read(relay.LIMIT + 1)
        require(permit(raw, proposal) == raw, "noncanonical check")
        receipt = folder / "installed.json"
        if not receipt.exists():
            with tempfile.TemporaryDirectory(dir=folder) as stage:
                check = Path(stage) / "fleet-check.json"
                publish(check, raw)
                result = subprocess.run([sys.executable, "-B", secure(NORMAL/"deploy/lan/worker_leaf_rotation.py"),
                                         "install", "--worker-root", root, "--bundle", target,
                                         "--fleet-check", check], stdin=subprocess.DEVNULL,
                                        capture_output=True, check=True)
                publish(receipt, canonical(relay.decode(result.stdout)))
        saved = read(receipt)
        record = relay.decode(saved)
        require(record["nodeId"] == node and record["proposalDigest"] == proposal
                and record["restartObserved"] is True, "receipt differs")
        sys.stdout.buffer.write(digest(saved).encode("ascii"))


def install5(home, batch, node, raw):
    # Only the manager owns node5 import, installation and receipt export.
    root = relay.protected(home / "renewal-node5" / batch)
    source = relay.protected(root / "inspect-install")
    manifest = read(source / "batch.json")
    require(digest(manifest) == batch, "different PC5 batch")
    row, = [r for r in relay.decode(manifest)["nodes"] if r["nodeId"] == node]
    proposal = digest(read(source / "rotation.json"))
    require(row["proposalDigest"] == proposal and permit(raw, proposal) == raw, "wrong node5 grant")
    target = root / "install"
    if os.name == "nt":
        relay.protected(root)
        target.mkdir(exist_ok=True)
    else:
        target.mkdir(mode=0o700, exist_ok=True)
    path = relay.protected(target) / "fleet-check.json"
    require({p.name for p in target.iterdir()} <= {path.name}, "unexpected PC5 input")
    if path.exists():
        previous = read(path)
        if previous != raw:
            require(permit(previous, proposal, expired=True) == previous, "invalid old grant")
            path.rename(target.with_name("expired-" + digest(previous) + ".json"))
    if not path.exists():
        publish(path, raw)
    require(read(path) == raw and permit(raw) == raw, "changed grant")
    subprocess.run([sys.executable, BASE/"tools/pc5_manager.py", "renew", "install", batch],
                   stdin=subprocess.DEVNULL, check=True)


def client(home, action, slot, batch, expected=None):
    require(slot in relay.SLOTS and HEX.fullmatch(batch), "invalid target")
    cfg = relay.decode(read(home / "relay.json"))
    cmds = relay.routes(cfg)
    node = cfg["nodes"][slot]
    print(action, slot, node, batch, flush=True)
    if action == "sign":
        return sign(home, [*cmds["node4"][:-1], release.ENTRY], node, batch, expected)
    require(action == "install" and expected is None, "invalid action")
    tail = [slot, batch, node]
    raw = run([*cmds["node3"][:-1], ISSUE, *tail])
    require(permit(raw) == raw, "noncanonical grant")
    if slot == "node5":
        install5(home, batch, node, raw)
    else:
        result = run([*cmds[slot][:-1], INSTALL, *tail], raw, timeout=300)
        require(HEX.fullmatch(result.decode("ascii")), "receipt not confirmed")
        print("Check installed.json and stage on PC3. Receipt SHA256", result.decode("ascii"))


def main():
    if os.name != "nt":
        role, slot, batch, node = sys.argv[1:]
        return linux(role, slot, batch, node)
    from node_bootstrap_windows import TRUST
    parser = argparse.ArgumentParser(allow_abbrev=False)
    parser.add_argument("action", choices=("sign", "install"))
    parser.add_argument("slot", choices=relay.SLOTS)
    parser.add_argument("batch")
    parser.add_argument("expected", nargs="?")
    args = parser.parse_args()
    client(TRUST, **vars(args))


if __name__ == "__main__":
    try:
        main()
    except (Exception, KeyboardInterrupt) as error:
        # One fixed sentence of our own may come from the controller. Nothing else of its output is shown.
        text = (error.stderr or b"").decode("utf-8", "replace") if isinstance(error, subprocess.CalledProcessError) else str(error)
        for line in re.findall(r"^DEPARTURE: [ -~]{1,160}$", text, re.M)[-1:]:
            print(line, file=sys.stderr)
        print("STOP", type(error).__name__, "Check PC4 issue or the worker receipt and PC3 stage before retry.",
              file=sys.stderr)
        print("For a spent nonce without a complete reply or a leftover signing scratch file, start a fresh PC4 issue.", file=sys.stderr)
        sys.exit(1)
