"""Installed Linux endpoints. Only pre-positioned, protected local plans are executable."""
import fcntl
import hashlib
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time
from uuid import UUID

from renewal_relay import HEX, LIMIT, NODE, SLOTS, TTL, decode, request, require, response, secure

ROOT = Path("/etc/saintvision/renewal-relay")


def put(path, raw):
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as out:
        out.write(raw)
        out.flush()
        os.fsync(out.fileno())
    try:
        os.link(out.name, path)
        fd = os.open(path.parent, os.O_DIRECTORY)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)
    finally:
        os.unlink(out.name)


def read(path):
    with secure(path).open("rb") as f:
        raw = f.read(LIMIT + 1)
    require(len(raw) <= LIMIT, "oversize")
    return raw


def control(plan, scope, operation, *extra):
    args = [sys.executable, str(Path(__file__).with_name("node_renewal_control.py")), operation, *extra]
    keys = ["node", "tenant", "epoch", "dsn-file"]
    if operation == "issue":
        keys += ["control-key", "control-cert", "node-cert", "proposal"]
    if operation == "hold":
        keys += ["control-key", "control-cert", "ca"]
    for k in keys:
        args.extend(["--" + k, plan[k]])
    for k in ("attempt", "batch", "publication"):
        args.extend(["--" + k, scope[k]])
    result = subprocess.run(args, stdin=subprocess.DEVNULL, capture_output=True,
                            timeout=100 if operation == "hold" else TTL - 2, check=True)
    return decode(result.stdout)["result"]


def issue(plan, scope, folder, raw):
    q = request(raw, plan["node"], scope["batch"], scope["publication"])
    require(q["attempt"] == scope["attempt"], "unexpected attempt")
    path = folder / (q["nonce"] + ".request.json")
    put(path, raw)
    require(control(plan, scope, "issue", "--request", str(path), "--exchange", str(folder)) == "issued",
            "missing issue result")
    signed = read(folder / (q["nonce"] + ".reply.json"))
    response(signed, q)
    sys.stdout.buffer.write(signed)


def launch(plan, scope, folder, output):
    action = scope["publication"]
    root = secure(Path(plan["worker-root"]))
    secure(root / "first-fixed-finalized.json")
    batch = secure(Path(plan["renewal-batch"]))
    require(hashlib.sha256(batch.read_bytes()).hexdigest() == scope["batch"], "batch differs")
    permit = "fleet-check" if action == "install" else "commit-receipt"
    return subprocess.Popen([sys.executable, str(secure(Path(plan["worker"]))), action,
                             "--worker-root", str(root), "--bundle", str(secure(Path(plan["bundle"]))),
                             "--" + permit, str(secure(Path(plan[permit]))),
                             "--renewal-attempt", scope["attempt"], "--renewal-batch", str(batch),
                             "--stop-exchange", str(folder)], stdin=subprocess.DEVNULL,
                            stdout=output, stderr=subprocess.DEVNULL)


def worker(plan, scope, folder, base):
    done = base / "completed"
    pending = base / "delivering"
    if done.exists():
        require(read(done) == scope["attempt"].encode(), "completion differs")
        print("completed", flush=True)
        return
    require(not pending.exists(), "inspect interrupted publication")
    with (folder / "receipt").open("xb") as output:
        child = launch(plan, scope, folder, output)
        try:
            until = time.monotonic() + 110
            while not (paths := list(folder.glob("*.request.json"))):
                require(child.poll() is None and time.monotonic() < until, "no challenge")
                time.sleep(0.04)
            path, = paths
            raw = read(path)
            q = request(raw, plan["node"], scope["batch"], scope["publication"])
            require(q["attempt"] == scope["attempt"] and path.name == q["nonce"] + ".request.json",
                    "unexpected challenge")
            sys.stdout.buffer.write(raw + b"\n")
            sys.stdout.buffer.flush()
            import select
            require(select.select([sys.stdin], [], [], TTL)[0], "disconnected")
            signed = sys.stdin.buffer.read(LIMIT + 1)
            response(signed, q)
            require(child.poll() is None and -2 <= time.time() - q["requestedAt"] < TTL,
                    "expired challenge")
            put(pending, folder.name.encode())
            put(folder / (q["nonce"] + ".reply.json"), signed)
            require(child.wait(timeout=280) == 0, "publication failed")
            os.fsync(output.fileno())
            put(done, scope["attempt"].encode())
            print("completed", flush=True)
        finally:
            # Never terminate a worker that could be inside a restart.
            if child.poll() is None and not pending.exists():
                child.terminate()
                child.wait(timeout=10)


def main(role, slot, batch, action, node):
    require(role in ("issue", "worker", "begin", "check") and slot in SLOTS and HEX.fullmatch(batch)
            and action in ("install", "finalize"), "unknown operation")
    os.umask(0o077)
    base = secure(ROOT / batch / action / slot / ("worker" if role == "worker" else "issue"))
    plan = decode(read(base / "plan.json"))
    scope = decode(read(base / "scope.json"))
    require(NODE.fullmatch(node) and plan["node"] == node and scope["batch"] == batch and scope["publication"] == action
            and str(UUID(scope["attempt"])) == scope["attempt"], "wrong local scope")
    with (base / "lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        if role in ("begin", "check"):
            phase = control(plan, scope, "status")["phase"]
            if role == "begin" and phase in (None, "waiting"):
                phase = control(plan, scope, "hold")
            require(phase in ("restarting", "verified"), "fence not ready")
            print(phase)
            return
        folder = Path(tempfile.mkdtemp(dir=base))
        if role == "issue":
            issue(plan, scope, folder, sys.stdin.buffer.read(LIMIT + 1))
        else:
            worker(plan, scope, folder, base)


if __name__ == "__main__":
    try:
        if len(sys.argv) in (4, 10) and sys.argv[1] == "roster":
            from renewal_roster import roster
            from node_renewal_stop import canonical
            local = None
            if len(sys.argv) != 4:
                import argparse
                from node_departure_session import publication_input, publication_options
                parser = argparse.ArgumentParser(allow_abbrev=False, add_help=False)
                publication_options(parser)
                local = publication_input(parser.parse_args(sys.argv[4:]))
                require(local is not None, "local publication required")
            result = roster(*sys.argv[2:4]) if local is None else roster(*sys.argv[2:4], local=local)
            sys.stdout.buffer.write(canonical(result))
        else:
            main(*sys.argv[1:])
    except Exception as error:
        print("refused", type(error).__name__, file=sys.stderr)
        sys.exit(1)
