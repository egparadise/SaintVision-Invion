"""Admit the single signed non-root bind layout for node credential maintenance."""
from datetime import datetime, timezone
import json
from ipaddress import ip_address
from pathlib import PurePosixPath
from uuid import UUID

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

from node_transition_approval import HEX, NODE, digest, require, secure, unique

PURPOSE = "saintvision/node-nonroot-bind-layout/v1"
DOMAIN = PURPOSE.encode("ascii") + b"\0"


def canonical(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()


PC5_VOLUME = "sv-pc5-fixed"
PC5_ROOT = "/var/lib/docker/volumes/" + PC5_VOLUME + "/_data"


def volume_binding(config):
    if str(config) != PC5_ROOT + "/config":
        return {}
    return {"volume": dict(name=PC5_VOLUME, driver="local", options={}, scope="local",
                           mountpoint=PC5_ROOT, noCopy=True, mounts=[
                               dict(target="/config", subpath="config", readOnly=True),
                               dict(target="/state", subpath="config/state", readOnly=False)])}


def check_volume():
    from node_host_container import docker
    v, = json.loads(docker("volume","inspect",PC5_VOLUME), object_pairs_hook=unique)
    require(v["Name"] == PC5_VOLUME and v["Driver"] == "local" and v["Scope"] == "local"
            and v["Options"] in (None,{}) and v["Mountpoint"] == PC5_ROOT, "wrong PC5 volume")


def check_volume_mount(mount, host, name):
    root = PC5_ROOT
    sub = "config" if name == "/config" else "config/state"
    ro = name == "/config"
    specs = [m for m in host["Mounts"] if m["Target"] == name]
    require(len(specs)==1 and len(host["Mounts"])==3 and not host["Binds"], "mount count")
    spec, = specs
    require(set(spec) <= {"Source","Target","Type","ReadOnly","VolumeOptions"}
            and spec["Type"] == "volume" and spec["Source"] == PC5_VOLUME
            and spec.get("ReadOnly",False) is ro and canonical(spec["VolumeOptions"]) ==
            canonical({"Subpath":sub,"NoCopy":True}), "volume options")
    require(mount["Type"] == "volume" and mount["Name"] == PC5_VOLUME
            and mount["Driver"] == "local" and mount["Source"] == root
            and mount.get("Subpath",sub) == sub and mount["RW"] is (not ro)
            and mount.get("Propagation","") == "", "volume mount")


def source_path(text):
    path = PurePosixPath(text)
    require(path.is_absolute() and len(path.parts) >= 3 and str(path) == text
            and ".." not in path.parts and not text.startswith("//"),
            "invalid signed bind source")
    return path


STORAGE_BASE = PurePosixPath("/srv/saintvision-contributions")
STORAGE_ARG = "/config/storage-by-cert"


def check_storage_source(storage, *protected):
    """Resolve only a dedicated, owner-controlled directory. Never follow a link."""
    import re

    require(isinstance(storage, dict) and set(storage) == {
        "contributionId", "rootVersion", "source", "device", "inode", "endpoint"
    }, "invalid signed storage fields")
    cid = storage["contributionId"]
    require(isinstance(cid, str) and re.fullmatch(r"stc_[0-9A-HJKMNP-TV-Z]{26}", cid)
            and storage["source"] == str(STORAGE_BASE / cid), "invalid signed storage source")
    require(all(type(storage[k]) is int and 0 < storage[k] <= 2**53-1
                for k in ("device", "inode", "rootVersion")), "invalid storage identity")
    path = STORAGE_BASE / cid
    for item in protected:
        other = source_path(str(item))
        require(not path.is_relative_to(other) and not other.is_relative_to(path),
                "storage overlaps protected directory")
    inspect_storage_directory(path, storage)


def inspect_storage_directory(path, storage):
    from contextlib import ExitStack
    import os
    from pathlib import Path

    flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC
    with ExitStack() as stack:
        fd = os.open("/", flags)
        stack.callback(os.close, fd)
        for part in path.parts[1:]:
            fd = os.open(part, flags, dir_fd=fd)
            stack.callback(os.close, fd)
            info = os.fstat(fd)
            require(info.st_uid == 0 and not info.st_mode & 0o022,
                    "storage path must be controlled by host owner")
        require((info.st_dev, info.st_ino) == (storage["device"], storage["inode"]),
                "storage directory identity changed")
        # Reject bind aliases, including nested mounts Docker would otherwise copy.
        for line in Path("/proc/self/mountinfo").read_text("utf8").splitlines():
            target = PurePosixPath(line.split()[4])
            require(not target.is_relative_to(path) and target != STORAGE_BASE
                    and target != STORAGE_BASE.parent, "unexpected storage mount")


def storage_mount(layout, host, argv):
    flags = [i for i, arg in enumerate(argv) if arg.lstrip("-").partition("=")[0] == "storage-policy"]
    if "storage" not in layout:
        require(not flags, "unsigned storage argument")
        return {}
    end = len(argv) - (2 if "--limits" in argv else 0)
    require(flags == [end-2] and argv[end-2:end] == ["--storage-policy", STORAGE_ARG],
            "signed storage argument differs")
    storage = layout["storage"]
    check_storage_source(storage, layout["configSource"], layout["stateSource"])
    binding = next(iter(host["PortBindings"].values()))[0]
    address = ip_address(binding["HostIp"])
    port = binding["HostPort"]
    require(address.version == 4 and isinstance(port, str) and port.isascii() and port.isdecimal()
            and 1 <= int(port) <= 65535 and storage["endpoint"] == f"https://{address}:{int(port)}",
            "signed storage endpoint differs")
    return {"/contribution": (storage["source"], False)}


def verify_host_limits(host, argv):
    masked = {"/proc/kcore", "/proc/keys", "/proc/timer_list", "/sys/firmware"}
    readonly = {"/proc/bus", "/proc/fs", "/proc/irq", "/proc/sys", "/proc/sysrq-trigger"}
    require(masked.issubset(host.get("MaskedPaths") or [])
            and readonly.issubset(host.get("ReadonlyPaths") or []), "kernel path protection differs")
    require(all(type(host.get(field)) is int and host[field] > 0
                for field in ("Memory", "NanoCpus", "PidsLimit")), "finite resource limits required")
    require(host.get("CgroupParent") == "" and not host.get("ExtraHosts")
            and host.get("PublishAllPorts") is False, "unexpected host access")
    ports = host.get("PortBindings")
    require(isinstance(ports, dict) and len(ports) == 1, "single node port required")
    target, bindings = next(iter(ports.items()))
    require(target.endswith("/tcp") and len(bindings or ()) == 1, "single TCP binding required")
    port = target.removesuffix("/tcp")
    require(port.isascii() and port.isdecimal() and 1 <= int(port) <= 65535, "invalid node port")
    require(argv.count("--listen") == 1 and argv[argv.index("--listen")+1:][:1] == ["0.0.0.0:" + port],
            "port differs from node listener")
    address = ip_address(bindings[0]["HostIp"])
    require(not address.is_unspecified and not address.is_multicast, "specific host address required")


def validate(raw, signature, trust, *, node, tenant, epoch, generation, container, socket_gid=None, admitted_at=None):
    require(len(raw) <= 16384, "oversized signed layout")
    key = serialization.load_pem_public_key(secure(trust / "operator.pub").read_bytes())
    spki = key.public_bytes(serialization.Encoding.DER, serialization.PublicFormat.SubjectPublicKeyInfo)
    require(isinstance(key, Ed25519PublicKey)
            and secure(trust / "operator.spki-sha256").read_text("ascii").strip() == digest(spki),
            "installed layout approval key differs")
    key.verify(signature, DOMAIN + raw)
    return check_projection(raw, node=node, tenant=tenant, epoch=epoch, generation=generation,
                            container=container, socket_gid=socket_gid, admitted_at=admitted_at)


def check_projection(raw, *, node, tenant, epoch, generation, container, socket_gid, admitted_at=None):
    """Check a measurement. Only validate authenticates an installed approval."""
    require(len(raw) <= 16384, "oversized layout")
    layout = json.loads(raw, object_pairs_hook=unique)
    required = {"purpose", "tenant", "epoch", "node", "generation", "expires", "image",
                "configSource", "stateSource", "containerSpec", "socket", "cpuArgs"}
    require(isinstance(layout, dict) and set(layout) in (required, required | {"storage"}) and layout["purpose"] == PURPOSE,
            "layout purpose or fields differ")
    require((layout["tenant"], layout["epoch"], layout["node"]) == (tenant, epoch, node)
            and str(UUID(tenant)) == tenant and str(UUID(epoch)) == epoch and NODE.fullmatch(node),
            "signed layout identity differs")
    require(type(generation) is int and type(layout["generation"]) is int
            and generation == layout["generation"] > 0, "signed layout generation differs")
    end = datetime.fromisoformat(layout["expires"].replace("Z", "+00:00"))
    require(end.tzinfo == timezone.utc and (admitted_at or datetime.now(timezone.utc)) < end, "signed layout expired")
    config_source = source_path(layout["configSource"])
    state_source = source_path(layout["stateSource"])
    require(state_source == config_source / "state", "state bind must be the approved child directory")
    image = layout["image"]
    require(image.startswith("sha256:") and HEX.fullmatch(image[7:])
            and container["Image"] == image, "signed image digest differs")
    config = container["Config"]
    host = container["HostConfig"]
    require(host.get("Tmpfs") is None or host["Tmpfs"] == {}, "unexpected fixed-layout tmpfs")
    cpu = layout["cpuArgs"]
    require(isinstance(cpu, dict) and set(cpu) == {"profile", "image", "executable"}
            and all(isinstance(v, str) and v for v in cpu.values()), "invalid signed CPU arguments")
    argv = config["Cmd"]
    limit_flags = [i for i, arg in enumerate(argv) if arg.lstrip("-").partition("=")[0] == "limits"]
    if limit_flags:
        require(limit_flags == [len(argv) - 2] and argv[-2:] == ["--limits", "/config/limits.json"]
                and layout["socket"] is not None, "invalid fixed execution limits arguments")
    for name, expected in cpu.items():
        matches = [i for i, arg in enumerate(argv) if arg.lstrip("-").partition("=")[0] == name]
        require(len(matches) == 1 and argv[matches[0]:matches[0] + 2] == ["--" + name, expected],
                "CPU execution arguments differ")
    require(config["User"] == "1000:1000" and host["ReadonlyRootfs"] is True,
            "non-root user and read-only root required")
    require(host["Privileged"] is False and not host["CapAdd"] and host["CapDrop"] == ["ALL"]
            and not host["Devices"] and not host["DeviceRequests"]
            and not host["DeviceCgroupRules"] and not host["VolumesFrom"] and not host.get("Tmpfs")
            and not host.get("Sysctls") and host["NetworkMode"] == "bridge"
            and host["PidMode"] == "" and host["UTSMode"] == "" and host["IpcMode"] == "private"
            and host["UsernsMode"] == "" and host["CgroupnsMode"] == "private"
            and host.get("Runtime") in (None, "", "runc") and not host.get("Links")
            and host["SecurityOpt"] in (["no-new-privileges"], ["no-new-privileges=true"]),
            "unsafe node isolation or permissions")
    verify_host_limits(host, argv)
    require(container.get("networks") == ["bridge"], "unexpected network attachment")
    require(container.get("envNames") in ([], ["PATH"]), "unexpected node environment")
    mounts = container["Mounts"]
    wanted = {"/config": (str(config_source), False), "/state": (str(state_source), True)}
    if "storage" in layout:
        require(raw == canonical(layout), "signed storage layout must be canonical")
    wanted.update(storage_mount(layout, host, argv))
    socket = layout["socket"]
    if socket is None:
        require(not host["GroupAdd"], "extra groups require an approved socket")
    else:
        require(isinstance(socket, dict) and set(socket) == {"source", "target", "writable", "group"}
                and socket["source"] == socket["target"] == "/var/run/docker.sock"
                and socket["writable"] is True and type(socket["group"]) is int
                and 0 < socket["group"] < 2**32 - 1 and socket_gid == socket["group"]
                and host["GroupAdd"] == [str(socket_gid)], "signed Docker socket group or binding differs")
        wanted[socket["target"]] = (socket["source"], True)
    require(len(mounts) == len(wanted) and {m["Destination"] for m in mounts} == set(wanted),
            "exact signed mount set required")
    pc5 = volume_binding(config_source)
    if pc5:
        require("storage" not in layout and socket is not None, "fixed PC5 mounts only")
    for mount in mounts:
        name = mount["Destination"]
        if pc5 and name in ("/config","/state"):
            check_volume_mount(mount, host, name)
            continue
        source, writable = wanted[name]
        require(mount["Type"] == "bind" and mount["Source"] == source and mount["RW"] is writable
                and mount["Propagation"] == "rprivate", "signed bind mount differs")
    # Only its digest leaves the operator's protected approval directory.
    measured = {"image": container["Image"], "config": config, "host": host,
                "mounts": sorted(mounts, key=lambda item: item["Destination"])}
    # Docker versions represent an absent tmpfs map as an omitted key, null or {}.
    # Compare only those three equivalent encodings, with every other byte fixed.
    without_tmpfs = {k:v for k,v in host.items() if k != "Tmpfs"}
    encodings = (without_tmpfs, dict(without_tmpfs,Tmpfs=None), dict(without_tmpfs,Tmpfs={}))
    require(HEX.fullmatch(layout["containerSpec"]) and any(
            digest(canonical(dict(measured,host=candidate))) == layout["containerSpec"] for candidate in encodings),
            "container configuration differs from signed layout")
    return layout


def inspect_projection(container_id):
    """Validate the local daemon's inspected object, including the effective exec arguments."""
    import os
    import stat
    import subprocess

    require(HEX.fullmatch(container_id), "immutable inspected container ID required")
    # Project only container identity, process, mount and resource/isolation fields at the daemon.
    # Config.Env, labels and log-driver credentials must never enter an approval or diagnostic.
    fields = {
        "Id": ".Id", "Image": ".Image", "Path": ".Path", "Args": ".Args", "Mounts": ".Mounts",
        "started": ".State.StartedAt", "running": ".State.Running", "restarting": ".State.Restarting",
        "status": ".State.Status", "restartCount": ".RestartCount",
        "Config": {k: ".Config."+k for k in ("User", "Cmd", "Entrypoint", "WorkingDir")},
        "HostConfig": {k: ".HostConfig."+k for k in (
            "Privileged", "CapAdd", "CapDrop", "Devices", "DeviceRequests", "DeviceCgroupRules",
            "VolumesFrom", "Tmpfs", "Sysctls", "NetworkMode", "PidMode", "UTSMode", "IpcMode",
            "UsernsMode", "CgroupnsMode", "Runtime", "Links", "SecurityOpt", "GroupAdd", "ReadonlyRootfs",
            "MaskedPaths", "ReadonlyPaths", "PortBindings", "PublishAllPorts", "CgroupParent",
            "Memory", "NanoCpus", "PidsLimit", "RestartPolicy", "Binds", "Mounts", "ExtraHosts")},
    }

    def template(value):
        if isinstance(value, str):
            # Docker omits empty optional HostConfig collections in its JSON map.
            # The projection always emits these fields (null when absent). Mandatory
            # isolation and identity fields retain strict Docker template lookup.
            optional = {"Tmpfs","Sysctls","Mounts","DeviceRequests","DeviceCgroupRules",
                        "VolumesFrom","Links","ExtraHosts","CapAdd","GroupAdd","Devices","Binds"}
            parent, _, key = value.rpartition(".")
            if parent == ".HostConfig" and key in optional:
                return '{{json (index .HostConfig "' + key + '")}}'
            return "{{json " + value + "}}"
        return "{" + ",".join(json.dumps(key) + ":" + template(item) for key, item in value.items()) + "}"

    inspect_format = (template(fields)[:-1] + ',"networks":[{{range $i,$v := .NetworkSettings.Networks}}'
                      '{{json $i}},{{end}}null],"envNames":[{{range $i,$e := .Config.Env}}{{if $i}},{{end}}'
                      '{{json (index (split $e "=") 0)}}{{end}}]}')
    process = subprocess.run(
        ["/usr/bin/docker", "--host", "unix:///var/run/docker.sock", "container", "inspect",
         "--format", inspect_format, container_id],
        stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
        timeout=10, check=False, env={"PATH": "/usr/bin:/bin", "HOME": "/nonexistent"})
    require(process.returncode == 0 and len(process.stdout) <= 1048576, "local container inspection failed")
    entry = json.loads(process.stdout, object_pairs_hook=unique)
    require(entry["networks"].pop() is None, "invalid network inspection")
    require(entry["Id"] == container_id, "inspected container differs")
    require(entry["Path"] == "/inv-node" and entry["Args"] == entry["Config"]["Cmd"],
            "effective node command differs")
    # Mount order is not an identity property. Preserve every mount field and
    # every entry; validate() rejects duplicate or unexpected destinations.
    if any(m.get("Name") == PC5_VOLUME for m in entry["Mounts"]):
        check_volume()
    entry["Mounts"].sort(key=lambda mount: mount["Destination"])
    socket_gid = None
    if any(m["Destination"] == "/var/run/docker.sock" for m in entry["Mounts"]):
        info = os.stat("/var/run/docker.sock", follow_symlinks=False)
        require(stat.S_ISSOCK(info.st_mode), "approved daemon source must be a local socket")
        socket_gid = info.st_gid
    return entry, socket_gid


def inspect_installed(raw, signature, trust, *, node, tenant, epoch, generation, container_id):
    entry, socket_gid = inspect_projection(container_id)
    layout = validate(raw, signature, trust, node=node, tenant=tenant, epoch=epoch,
                      generation=generation, container=entry, socket_gid=socket_gid)
    verify_credential_directory(layout, entry["Config"]["Cmd"])
    return layout


def verify_credential_directory(layout, argv=()):
    """Inspect inode metadata without opening the private key for reading."""
    from contextlib import ExitStack
    import os
    import stat

    source = source_path(layout["configSource"])
    flags = os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC | os.O_RDONLY
    with ExitStack() as stack:
        fd = os.open("/", flags)
        stack.callback(os.close, fd)
        for component in source.parts[1:]:
            fd = os.open(component, flags, dir_fd=fd)
            stack.callback(os.close, fd)
            directory = os.fstat(fd)
            require(directory.st_uid == 0 and not directory.st_mode & 0o022,
                    "credential directory must be controlled by the host owner")
        key = os.open("node-key.pem", os.O_NOFOLLOW | os.O_PATH | os.O_CLOEXEC, dir_fd=fd)
        stack.callback(os.close, key)
        item = os.fstat(key)
        require(stat.S_ISREG(item.st_mode) and item.st_uid == 1000 and item.st_nlink == 1
                and stat.S_IMODE(item.st_mode) in (0o400, 0o600),
                "private key must be a single regular file accessible only to UID 1000")
        if "--limits" in argv:
            limits = os.open("limits.json", os.O_NOFOLLOW | os.O_PATH | os.O_CLOEXEC, dir_fd=fd)
            stack.callback(os.close, limits)
            item = os.fstat(limits)
            require(stat.S_ISREG(item.st_mode) and item.st_uid == 0 and item.st_nlink == 1
                    and stat.S_IMODE(item.st_mode) in (0o444, 0o644) and 0 < item.st_size <= 65536,
                    "invalid fixed execution limits file")

def main():
    import argparse
    from pathlib import Path
    from node_transition_approval import TRUST
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("node", "tenant", "epoch", "container-id"):
        parser.add_argument("--" + name, required=True)
    parser.add_argument("--generation", type=int, required=True)
    parser.add_argument("--approval", type=Path, required=True)
    parser.add_argument("--signature", type=Path, required=True)
    args = parser.parse_args()
    inspect_installed(secure(args.approval).read_bytes(), secure(args.signature).read_bytes(), TRUST,
                      node=args.node, tenant=args.tenant, epoch=args.epoch,
                      generation=args.generation, container_id=args.container_id)
    print("Signed container layout verified.")


if __name__ == "__main__":
    try:
        main()
    except Exception as error:
        raise SystemExit(f"Container layout verification failed ({type(error).__name__}).") from None
