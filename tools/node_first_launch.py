"""First launch of a new founding identity. Never starts an exited node."""
import json
import os
import secrets
import signal
import stat
import sys

from node_fixed_files import read, MARKER
from node_fixed_host import inspect_target, observe
from node_fixed_runtime import docker_action, expected_floor, wait_for_published_floor
from node_fixed_backup import signed_document
from node_host_boot import FIRST, confirm_first
from node_host_container import boot_lock, check_policy, local_image, require_paused
from node_signed_layout import canonical
from node_transition_approval import TRUST, digest, require, secure

LIVE = FIRST + "/live"


def exclusive(q, cid, config):
    from node_layout_endpoint import docker
    # No state-sharing predecessor or second container for this slot, even if stopped.
    ids = docker("ps", "-aq", "--no-trunc").decode().splitlines()
    require(cid in ids, "target missing")
    fmt = '{{json .Name}} {{json .Mounts}} {{json .Config.Entrypoint}}'
    for other in ids:
        if other == cid:
            continue
        header = docker("container","inspect","--format",fmt,other).decode()
        dec = json.JSONDecoder()
        name, end = dec.raw_decode(header)
        mounts, end = dec.raw_decode(header, end+1)
        binary = json.loads(header[end:].strip())
        require(name != "/saintvision-"+q["node"].lower(), "duplicate name")
        for m in mounts or ():
            source = m.get("Source")
            if source and source.startswith("/"):
                from pathlib import Path
                path = Path(source)
                require(not path.is_relative_to(config), "shared node mount")
        if binary == ["/inv-node"]:
            # Other slots can share the synthetic daemon, never an identity.
            args = json.loads(docker("container","inspect","--format","{{json .Config.Cmd}}",other))
            require(args.count("--node") == 1 and args[args.index("--node")+1] != q["node"]
                    and any(m["Destination"] == "/config" for m in mounts), "other node or unknown slot")


def preflight(q, root, entry):
    from node_layout_endpoint import paths
    config, _ = paths(q["slot"])
    allowed = {"fixed-host.json","fixed-host.sig","boot.lock","founding-start.sig",
               "founding-start.json","founding-start.done"}
    require({p.name for p in root.iterdir()} <= allowed, "prior worker history")
    require_paused(root)
    check_policy(entry["Id"])
    argv = entry["Config"]["Cmd"]
    local_image(argv[argv.index("--image")+1])
    exclusive(q, entry["Id"], config)
    require(entry["restartCount"] == 0 and not entry["restarting"], "restarted")
    if entry["status"] == "created":
        require(entry["started"].startswith("0001-") and entry["running"] is False
                and not os.path.lexists(root/"founding-start.done"), "previous start")
        state = config/"state"
        journal = state/"journal"
        info = journal.lstat()
        require({p.name for p in state.iterdir()} == {"journal","peer-policy.json",MARKER}
                and stat.S_ISDIR(info.st_mode) and info.st_uid == 1000
                and stat.S_IMODE(info.st_mode) == 0o700 and {p.name for p in journal.iterdir()} == {MARKER}, "prior state")
    else:
        require(entry["status"] == "running" and entry["running"] is True
                and secure(root/"founding-start.json").is_file(), "no durable first-start intent")


def launch(q, docs, grant, sig):
    from node_layout_endpoint import paths, measure, publish, decode
    _, root = paths(q["slot"])
    raw = canonical(grant)
    binding = docs["host"]
    require(signed_document(raw, sig, FIRST, TRUST) == grant and grant == first_grant(q, binding), "grant")
    with boot_lock(root):
        require(measure(q) == docs, "changed")
        installed, entry = inspect_target(root)
        require(installed == binding, "wrong binding")
        preflight(q, root, entry)
        policy = read(binding,"peer-policy.json")
        require(digest(policy) == q["policy"], "policy differs")
        wanted = expected_floor(policy)
        publish(root,"founding-start.sig",sig,0,0o400)
        publish(root,"founding-start.json",raw,0,0o400)
        nonce = secrets.token_hex(32)
        print(nonce, flush=True)
        signal.alarm(55)
        reply = decode(sys.stdin.buffer.readline(4096).removesuffix(b"\n"))
        signal.alarm(0)
        live = canonical(reply["live"])
        decision = signed_document(live, bytes.fromhex(reply["sig"]), LIVE, TRUST)
        require(set(decision) == {"purpose","expires","intent","nonce"}
                and decision["intent"] == digest(raw) and decision["nonce"] == nonce, "live gate")
        require(measure(q) == docs, "changed before launch")
        bound, target = inspect_target(root)
        require(bound == binding and target == entry and read(bound,"peer-policy.json") == policy, "changed")
        preflight(q, root, target)
        signed_document(live, bytes.fromhex(reply["sig"]), LIVE, TRUST)
        if target["status"] == "created":
            docker_action("start", binding["container"])
    wait_for_published_floor(binding, wanted if (root/"founding-start.done").exists() else None, wanted)
    proof = observe(root,secrets.token_hex(32))
    require(proof["peerPolicySHA256"] == digest(policy) and proof["peerPolicyVersion"] == json.loads(policy)["version"]
            and measure(q) == docs and inspect_target(root)[1]["status"] == "running", "running differs")
    publish(root,"founding-start.done",raw,0,0o400)
    confirm_first(root,binding)
    return {"running":digest(raw)}


def first_grant(q, binding):
    return dict(purpose=FIRST, host=digest(canonical(binding)), container=binding["container"],
                **{k:q[k] for k in ("operation","founding","tenant","epoch","node","slot","expires")})
