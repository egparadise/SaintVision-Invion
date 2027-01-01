"""Linux side of the disposable PC5 manager. Never registers or starts a supervisor."""
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import re
import select
import stat
import sys
import time

from cryptography import x509
from node_fixed_files import read
from node_fixed_host import inspect_target
from node_fixed_runtime import docker_action, exclusive
from node_host_boot import blocked, pin
from node_host_container import boot_lock, require_paused
from node_transition_approval import HEX, NODE, TRUST, require, secure, unique
from pc5_manager import BASE, MANUAL, PREFIX, SOCKET

HOME = Path(BASE)
ROOT = HOME / "worker"
CONFIG = HOME / "config"


def prepare():
    secure(HOME)
    for path, uid, gid, mode in ((ROOT, 0, 0, 0o700), (HOME / "etc", 0, 0, 0o700),
                                 (CONFIG, 0, 1000, 0o750), (CONFIG / "state", 1000, 1000, 0o700)):
        if not os.path.lexists(path):
            path.mkdir(mode=0o700)
            os.chown(path, uid, gid, follow_symlinks=False)
            path.chmod(mode)
        info = path.lstat()
        require(stat.S_ISDIR(info.st_mode) and (info.st_uid, info.st_gid, stat.S_IMODE(info.st_mode))
                == (uid, gid, mode), "prior directory differs")


def target(node, generation, previous):
    require(not blocked(ROOT), "blocked")
    require_paused(ROOT)
    binding, _ = inspect_target(ROOT)
    require((binding["node"], binding["generation"], binding["configSource"], binding["stateSource"])
            == (node, generation, str(CONFIG), str(CONFIG / "state")), "wrong PC5 target")
    facts, entry = pin(ROOT, previous)
    require(facts["container"] == binding["container"] and facts["layout"] == binding["layout"],
            "target changed")
    leaf = x509.load_pem_x509_certificate(read(binding, "node-cert.pem"))
    scope = f'spiffe://saintvision.ai/tenant/{binding["tenant"]}/node/{node}/epoch/{binding["epoch"]}'
    require(leaf.extensions.get_extension_for_class(x509.SubjectAlternativeName).value
            .get_values_for_type(x509.UniformResourceIdentifier) == [scope], "certificate scope differs")
    policy = json.loads(read(binding, "peer-policy.json"), object_pairs_hook=unique)
    expires = datetime.fromisoformat(policy["expiresAt"].replace("Z", "+00:00"))
    require(expires.tzinfo == timezone.utc and datetime.now(timezone.utc) < expires
            and (policy["nodeId"], policy["tenantId"], policy["recoveryEpoch"])
            == (node, binding["tenant"], binding["epoch"]), "policy scope or expiry")
    require(entry["status"] in ("running", "exited") and not entry["restarting"]
            and entry["running"] == (entry["status"] == "running"), "not a resumable container")
    return facts, entry["status"]


def time_check(raw, since):
    require(re.fullmatch(rb"[0-9]{19}\n", raw) and 0 <= time.monotonic() - since <= 5
            and abs(time.time_ns() - int(raw)) <= 5_000_000_000, "PC3 time differs")


def manual(action, node, generation, previous):
    require(action in ("start", "status", "capture") and NODE.fullmatch(node) and generation.isdecimal()
            and int(generation) > 0 and (previous == "--founding-without-predecessor" or HEX.fullmatch(previous)), "invalid manual request")
    args = node, int(generation), None if previous == "--founding-without-predecessor" else previous
    with exclusive(secure(ROOT) / "leaf-rotation.lock"), boot_lock(ROOT):
        facts, state = target(*args)
        since = time.monotonic()
        print("clock", flush=True)
        require(select.select([sys.stdin], [], [], 5)[0], "missing clock")
        raw = sys.stdin.buffer.readline(21)
        time_check(raw, since)
        require(target(*args) == (facts, state) and not blocked(ROOT), "changed during check")
        time_check(raw, since)
        if action == "capture":
            from founding_observation_report import boundary
            require(state == "running", "running node required")
            current, entry = pin(ROOT, args[2])
            require(current == facts, "target changed")
            print(json.dumps(boundary(current, entry), sort_keys=True), flush=True)
            return
        if state == "exited" and action == "start":
            docker_action("start", facts["container"])
            require(target(*args) == (facts, "running"), "start not confirmed")
            state = "running"
        print(state, flush=True)


def main(entry, *args):
    os.umask(0o077)
    if entry == PREFIX + "prepare" and not args:
        prepare()
        return
    if entry in (PREFIX + "trust-operator", PREFIX + "backup-setup"):
        from pc5_material import receive_public
        require(not os.path.lexists(SOCKET), "offline import only")
        return receive_public(HOME, entry[len(PREFIX):], *args)
    if entry == PREFIX + "import-node5":
        from pc5_material import receive
        require(not os.path.lexists(SOCKET), "offline import only")
        prepare()
        receive(HOME, *args)
        return
    if entry == PREFIX + "renew-import" or (entry == PREFIX + "renew-worker" and args[0].startswith("export-")):
        from pc5_renewal import receive, execute
        require(not os.path.lexists(SOCKET), "offline transfer only")
        return (receive if entry.endswith("import") else execute)(*args)
    info = os.stat(SOCKET, follow_symlinks=False)
    require(stat.S_ISSOCK(info.st_mode) and 0 < info.st_gid < 2**32 - 1, "invalid Docker socket group")
    require(os.path.samefile(HOME / "etc", "/etc/saintvision"), "trust mount differs")
    if entry == PREFIX + "renew-worker":
        from pc5_renewal import execute
        return execute(*args)
    if entry == MANUAL:
        manual(*args)
    elif entry == PREFIX + "layout-endpoint" and not args:
        os.execv(sys.executable, [sys.executable, "-I", "-B", PREFIX + "tools/node_layout_endpoint.py"])
    elif entry == PREFIX + "founding-backup-endpoint":
        require(len(args) == 4 and args[0] == "send" and HEX.fullmatch(args[1])
                and args[2] == "node5" and args[3] in ("config", "state"), "PC5 backup source only")
        from node_founding_backup import endpoint
        endpoint(args)
    elif entry == PREFIX + "worker" and args and args[0] in (
            "inspect-source", "inspect-install", "install", "finalize", "resume-publication",
            "attest-finalized", "observe-floor", "verify-settled"):
        require(args.count("--worker-root") == 1 and args[args.index("--worker-root")+1] == str(ROOT)
                and not any(v.startswith("--worker-root=") for v in args), "fixed worker root required")
        os.execv(sys.executable, [sys.executable, "-B", PREFIX + "worker/worker_leaf_rotation.py", *args])
    elif entry == PREFIX + "create-founding" and not args:
        from node_host_container import create_founding
        plan = json.loads(secure(TRUST / "create-founding.json").read_bytes(), object_pairs_hook=unique)
        require(set(plan) == {"address", "port", "image", "command"}, "unexpected founding inputs")
        print(create_founding(slot="node5", **plan))
    elif entry == PREFIX + "create" and not args:
        from node_host_container import create
        plan = json.loads(secure(ROOT / "create.json").read_bytes(), object_pairs_hook=unique)
        require(plan["config"] == str(CONFIG), "wrong configuration path")
        print(create(**plan))
    elif entry == PREFIX + "initial" and not args:
        from node_created_start import start
        print(json.dumps(start(ROOT, ROOT / "initial.json", ROOT / "initial.sig")))
    elif entry == PREFIX + "renewal-endpoint" and args[:2] == ("worker", "node5"):
        from renewal_endpoint import main as renewal
        renewal(*args)
    else:
        raise ValueError("unknown manager operation")


if __name__ == "__main__":
    try:
        main(*sys.argv[1:])
    except Exception as exc:
        import traceback
        for frame in traceback.extract_tb(exc.__traceback__):
            print(Path(frame.filename).name, frame.lineno, file=sys.stderr)
        print("PC5 refused", type(exc).__name__, file=sys.stderr)
        for line in (getattr(exc,"stderr",None) or b"").decode(errors="ignore").splitlines():
            match = re.fullmatch(r' *File ".*/([a-z_0-9]+\.py)", line ([0-9]+), in .+',line)
            if match:
                print(match[1], match[2], file=sys.stderr)
        sys.exit(1)
