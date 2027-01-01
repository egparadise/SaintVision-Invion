"""Create a stopped final Node. Never enroll, sign or start it here."""
import argparse
from contextlib import contextmanager
import stat
import time
import json
import os
from ipaddress import ip_address
from pathlib import Path
import re
import subprocess

from node_transition_approval import HEX, require, secure, unique


UNIT = "saintvision-node.service"


class BootRefusal(ValueError):
    """Only fixed public reasons may cross the operator CLI boundary."""


@contextmanager
def boot_lock(root, *, timeout=5):
    """Innermost lock. No rotation or created-start locks may be taken inside."""
    import fcntl
    path = root / "boot.lock"
    fd = os.open(path, os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600)
    try:
        info = os.fstat(fd)
        require(stat.S_ISREG(info.st_mode) and info.st_uid == os.geteuid()
                and info.st_nlink == 1 and not info.st_mode & 0o022, "unsafe boot lock")
        deadline = time.monotonic() + timeout
        while True:
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except BlockingIOError:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise BootRefusal("boot lock busy; stop not confirmed") from None
                time.sleep(min(remaining, 0.05))
        require(os.path.samestat(info, path.lstat()), "boot lock changed")
        yield
    finally:
        os.close(fd)


def start_paused(root, cid, action, *, check=None):
    # Do not hold the lock while waiting for publication or checking live state.
    with boot_lock(root):
        require_paused(root)
        admitted = root / "boot-container"
        if os.path.lexists(admitted):
            require(secure(admitted).read_text("ascii") == cid, "supervision target differs")
        if check is not None:
            check()
        action("start", cid)


def require_paused(root=None):
    if root is not None:
        require(not os.path.lexists(root/"boot-pin.json"), "pause node supervision first")
        for marker in ("boot-retired", "boot-isolated"):
            if os.path.lexists(root / marker):
                raise BootRefusal("blocked node cannot transition: " + marker)
    if Path("/run/systemd/system").is_dir():
        state = subprocess.run(["/usr/bin/systemctl","show",UNIT,"-p","LoadState",
                                         "-p","ActiveState","-p","UnitFileState"], timeout=10, text=True, capture_output=True)
        require(state.returncode in (0,4), "systemd status unavailable")
        fields = dict(line.split("=", 1) for line in state.stdout.splitlines())
        require(fields.get("ActiveState") == "inactive" and
                ((fields.get("LoadState") == "not-found" and not fields.get("UnitFileState"))
                 or (fields.get("LoadState") == "loaded" and fields.get("UnitFileState") == "disabled")),
                "disable and stop node supervision first")
    else:
        require(not os.path.lexists(Path("/etc/systemd/system")/UNIT), "cannot verify supervision")
    if os.path.lexists(Path("/etc/systemd/system")/UNIT):
        require(root is None or (root/"boot-paused").is_file(), "official pause required")


def docker(*args):
    result = subprocess.run(["/usr/bin/docker", "--host=unix:///var/run/docker.sock", *args],
                            capture_output=True, stdin=subprocess.DEVNULL, timeout=40,
                            env={"PATH": "/usr/bin:/bin", "HOME": "/nonexistent"})
    require(result.returncode == 0, "local Docker operation failed")
    return result.stdout.decode().strip()


def check_policy(cid):
    require(HEX.fullmatch(cid), "immutable container ID required")
    fmt = "{{json .HostConfig.RestartPolicy}} {{json .HostConfig.LogConfig}}"
    # Never print daemon options, which may contain driver credentials.
    raw = docker("inspect", "--type=container", "--format", fmt, cid)
    restart, end = json.JSONDecoder().raw_decode(raw)
    log = json.loads(raw[end:])
    require(restart == {"Name": "no", "MaximumRetryCount": 0}, "Docker restart must be disabled")
    require(log == {"Type": "json-file", "Config": {"max-size": "5m", "max-file": "3"}},
            "bounded local log configuration required")


def stopped(cid):
    require(HEX.fullmatch(cid), "immutable previous ID required")
    require(docker("inspect", "--type=container", "--format",
                   "{{.State.Status}} {{.HostConfig.RestartPolicy.Name}}", cid)
            in ("created no", "exited no"), "previous node must remain stopped without restart")


def local_image(image):
    require(re.fullmatch("sha256:[0-9a-f]{64}", image)
            and docker("image", "inspect", "--format", "{{.Id}}", image) == image,
            "approved local image required")


def create(*, name, hostname, config, address, port, reference, image, command, previous, storage=None):
    require(previous is not None, "previous required for replacement")
    return _create(name=name, hostname=hostname, config=config, address=address, port=port,
                   reference=reference, image=image, command=command, previous=previous, storage=storage)


def create_founding(*, slot, address, port, image, command):
    from node_layout_endpoint import paths, cpu
    from node_transition_approval import NODE
    from uuid import UUID
    config, root = paths(slot)
    require(secure(root).is_dir() and not any(root.iterdir()), "previous worker state")
    identity = {key: command[command.index("--"+key)+1] for key in ("node","tenant","epoch")}
    require(NODE.fullmatch(identity["node"]) and all(str(UUID(identity[k])) == identity[k]
            for k in ("tenant","epoch")), "invalid initial identity")
    cpu(command, identity)
    from node_fixed_host import founding_objects
    from node_fixed_files import MARKER
    require(not os.path.lexists(config/"transition-layout")
            and not os.path.lexists(config/"transition-approval"), "existing signed custody")
    require({p.name for p in (config/"state"/"journal").iterdir()} <= {MARKER},"nonempty journal")
    founding_objects(config,create=True)
    name = "saintvision-" + identity["node"].lower()
    return _create(name=name, hostname=name, config=config, address=address, port=port,
                   reference=image, image=image, command=command, previous=None, storage=None)


def _create(*, name, hostname, config, address, port, reference, image, command, previous, storage):
    require_paused()
    if previous is not None:
        stopped(previous)
    config = secure(Path(config))
    state = config / "state"
    require(config.is_dir() and not state.is_symlink() and state.is_dir() and state.stat().st_uid == 1000
            and "," not in str(config) and ".." not in config.parts, "invalid persistent directories")
    ip = ip_address(address)
    require(ip.version == 4 and not ip.is_unspecified and not ip.is_multicast and 0 < int(port) <= 65535,
            "specific IPv4 listener required")
    require(all(re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_.-]*", x) for x in (name, hostname))
            and re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_./:@-]*", reference), "invalid Docker name")
    require(command[0] == "--serve" and command.count("--image") == 1, "serving command required")
    local_image(image)
    local_image(command[command.index("--image") + 1])
    require(docker("image", "inspect", "--format", "{{.Id}}", reference) == image, "image differs")
    gid = os.stat("/var/run/docker.sock").st_gid
    mounts = []
    if storage is not None:
        from node_signed_layout import check_storage_source
        check_storage_source(storage, config, state)
        require(storage["endpoint"] == f"https://{ip}:{port}", "storage listener differs")
        mounts = ["--mount", f"type=bind,src={storage['source']},dst=/contribution,readonly,bind-propagation=rprivate"]
        index = command.index("--limits") if "--limits" in command else len(command)
        command = [*command[:index], "--storage-policy", "/config/storage-by-cert", *command[index:]]
    from node_signed_layout import volume_binding, check_volume
    pc5 = volume_binding(config)
    sources = ["--mount", f"type=bind,src={config},dst=/config,readonly,bind-propagation=rprivate",
               "--mount", f"type=bind,src={state},dst=/state,bind-propagation=rprivate"]
    if pc5:
        check_volume()
        require(storage is None and secure(config/"node-cert.pem").is_file()
                and (state/"peer-policy.json").is_file() and not (state/"peer-policy.json").is_symlink()
                and (state/"journal").is_dir() and not (state/"journal").is_symlink(), "unprepared volume")
        sources = []
        for m in pc5["volume"]["mounts"]:
            spec = (f"type=volume,src={pc5['volume']['name']},dst={m['target']},"
                    f"volume-nocopy,volume-subpath={m['subpath']}")
            sources.extend(["--mount",spec + (",readonly" if m["readOnly"] else "")])
    cid = docker("create", "--pull=never", "--name", name, "--hostname", hostname, "--network", "bridge",
                 "--user", "1000:1000", "--read-only", "--cap-drop", "ALL", "--security-opt", "no-new-privileges",
                 "--restart=no", "--log-driver=json-file", "--log-opt=max-size=5m", "--log-opt=max-file=3",
                 "--memory", "128m", "--cpus", "0.5", "--pids-limit", "64", "--group-add", str(gid),
                 *sources,
                 "--mount", "type=bind,src=/var/run/docker.sock,dst=/var/run/docker.sock,bind-propagation=rprivate",
                 *mounts, "-p", f"{ip}:{port}:8443", reference, *command)
    check_policy(cid)
    require(docker("inspect", "--format", "{{.Image}} {{.State.Status}} {{json .Config.Entrypoint}}", cid)
            == image + ' created ["/inv-node"]', "created image, state or entrypoint differs")
    if previous is not None:
        stopped(previous)
    return cid


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--plan", type=Path, required=True)
    parser.add_argument("--founding-first", action="store_true")
    args = parser.parse_args()
    fn = create_founding if args.founding_first else create
    print(fn(**json.loads(secure(args.plan).read_bytes(), object_pairs_hook=unique)))
