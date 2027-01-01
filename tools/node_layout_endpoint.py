"""Fixed Linux endpoint for first node binding. Only public documents cross the relay."""
import json
import os
from pathlib import Path
import re
import stat
import subprocess
import sys

sys.path.insert(0, str(Path(__file__).resolve().parent))
import node_fixed_host as host
import node_signed_layout as layout
from node_fixed_backup import signed_document
from node_signed_layout import canonical
from node_transition_approval import HEX, NODE, TRUST, digest, require, secure, unique

ENTRY = "/opt/saintvision/layout-endpoint"
SOCK = "/var/run/docker.sock"
SLOTS = tuple(f"node{i}" for i in range(1, 6))
LIMIT = 65536
PC5 = Path("/var/lib/docker/volumes/sv-pc5-fixed/_data")
LINUX = Path("/srv/saintvision-node")
FIELDS = set("slot node tenant epoch expires executable image endpoint leaf".split())


def paths(slot):
    require(slot in SLOTS, "unknown slot")
    base = PC5 if slot == "node5" else LINUX / slot
    return base / "config", base / "worker"


def decode(raw):
    require(0 < len(raw) <= LIMIT, "frame size")
    doc = json.loads(raw, object_pairs_hook=unique)
    require(type(doc) is dict and canonical(doc) == raw, "noncanonical frame")
    return doc


def scope(q):
    extra = {"operation", "founding", "policy"} if "operation" in q else set()
    if extra:
        from uuid import UUID
        require(str(UUID(q["operation"])) == q["operation"] and HEX.fullmatch(q["founding"])
                and HEX.fullmatch(q["policy"]), "invalid founding identity")
    require(set(q) == FIELDS | extra and all(type(v) is str for v in q.values())
            and NODE.fullmatch(q["node"]) and HEX.fullmatch(q["executable"])
            and HEX.fullmatch(q["leaf"]) and re.fullmatch("sha256:[a-f0-9]{64}", q["image"])
            and re.fullmatch(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ", q["expires"]), "request")
    return {k: q[k] for k in ("tenant", "epoch", "node")}


def cpu(args, identity):
    require(args[:1] == ["--serve"] and len(args) % 2 == 1, "serve arguments")
    flags = dict(zip(args[1::2], args[2::2]))
    fixed = {"--" + k: v for k, v in identity.items()}
    fixed.update({"--state": "/state/journal", "--peer-policy": "/state/peer-policy.json",
                  "--tls-cert": "/config/node-cert.pem", "--tls-key": "/config/node-key.pem",
                  "--client-ca": "/config/client-ca.pem", "--public-key": "/config/launch-signer.pub",
                  "--socket": SOCK})
    if "--limits" in flags:
        fixed["--limits"] = "/config/limits.json"
    keys = ("profile", "image", "executable")
    require(len(flags) * 2 + 1 == len(args) and all(flags[k] == v for k,v in fixed.items())
            and set(flags) == set(fixed) | {"--listen", "--profile", "--image", "--executable"},
            "unexpected command")
    result = {k: flags["--"+k] for k in keys}
    require(all(re.fullmatch(r"[A-Za-z0-9_./:@-]{1,256}", v) for v in result.values()), "CPU arguments")
    return result


def documents(q, entry, gid, objects):
    identity = scope(q)
    config, root = paths(q["slot"])
    if "operation" in q and entry["status"] == "created":
        require(entry["running"] is False and entry["started"].startswith("0001-")
                and entry["restartCount"] == 0, "previously started")
    else:
        require(entry["status"] == "running" and entry["running"] is True, "not running")
    require(entry["restarting"] is False
            and HEX.fullmatch(entry["Id"]) and entry["Config"]["Entrypoint"] == ["/inv-node"],
            "not serving")
    binding, = entry["HostConfig"]["PortBindings"].values()
    port, = binding
    require(q["endpoint"] == "https://" + port["HostIp"] + ":" + port["HostPort"], "endpoint")
    measured = dict(image=entry["Image"], config=entry["Config"], host=entry["HostConfig"],
                    mounts=sorted(entry["Mounts"], key=lambda m: m["Destination"]))
    common = dict(identity, generation=1, expires=q["expires"], configSource=config.as_posix(),
                  stateSource=(config / "state").as_posix())
    doc = dict(common, purpose=layout.PURPOSE, image=q["image"], containerSpec=digest(canonical(measured)),
               cpuArgs=cpu(entry["Config"]["Cmd"], identity),
               socket=dict(source=SOCK, target=SOCK, writable=True, group=gid))
    layout.check_projection(canonical(doc), **identity, generation=1, container=entry, socket_gid=gid)
    fixed = dict(common, purpose=host.PURPOSE, workerRoot=root.as_posix(), container=entry["Id"],
                 layout=digest(canonical(doc)), configObject=objects[0], stateObject=objects[1],
                 executable=q["executable"], **layout.volume_binding(config.as_posix()))
    if "operation" in q:
        host.check_objects(objects)
        fixed["journalObject"] = objects[2]
    return dict(layout=doc, host=fixed)


def docker(*args):
    return subprocess.check_output(["/usr/bin/docker", "--host", "unix://" + SOCK, *args],
                                   env={"HOME": "/nonexistent", "PATH": "/usr/bin:/bin"},
                                   stdin=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=20)


def executable(cid):
    import tarfile
    import io
    # Never extract archive paths. Only hash the immutable node binary.
    data = docker("cp", cid + ":/inv-node", "-")
    with tarfile.open(fileobj=io.BytesIO(data), mode="r:") as archive:
        item, = archive.getmembers()
        require(item.name == "inv-node" and item.isfile() and 0 < item.size <= 256 << 20, "node binary")
        return digest(archive.extractfile(item).read())


def measure(q):
    from cryptography import x509
    from cryptography.hazmat.primitives import hashes
    scope(q)
    config, root = paths(q["slot"])
    secure(root)
    require(root.is_dir() and stat.S_IMODE(root.stat().st_mode) == 0o700, "worker root")
    objects = (host.founding_objects(config) if "operation" in q else
               [host.object_id(config, 0), host.object_id(config / "state", 1000)])
    others = [secure(TRUST), config, config / "state"]
    require(all(not root.is_relative_to(p) and not p.is_relative_to(root)
                and not os.path.samefile(root, p) for p in others), "overlapping worker root")
    name = "saintvision-" + q["node"].lower()
    cid = docker("container", "inspect", "--format", "{{.Id}}", name).decode("ascii").strip()
    entry, gid = layout.inspect_projection(cid)
    result = documents(q, entry, gid, objects)
    if "operation" in q:
        from node_first_launch import preflight
        preflight(q, root, entry)
    layout.verify_credential_directory(result["layout"], entry["Config"]["Cmd"])
    cert = secure(config / "node-cert.pem")
    require(cert.is_file() and cert.stat().st_size <= 65536 and
            x509.load_pem_x509_certificate(cert.read_bytes()).fingerprint(hashes.SHA256()).hex() == q["leaf"]
            and executable(cid) == q["executable"], "founding material differs")
    require((entry, gid) == layout.inspect_projection(cid), "container changed")
    return result


def publish(directory, name, data, group, mode):
    path = directory / name
    if os.path.lexists(path):
        info = secure(path).lstat()
        require(stat.S_ISREG(info.st_mode) and info.st_nlink == 1 and info.st_gid == group
                and stat.S_IMODE(info.st_mode) == mode and info.st_size == len(data)
                and path.read_bytes() == data, "existing file differs")
        return
    import tempfile
    fd, tmp = tempfile.mkstemp(dir=directory)
    try:
        with os.fdopen(fd, "wb") as stream:
            stream.write(data)
            stream.flush()
            os.fchown(fd, 0, group)
            os.fchmod(fd, mode)
            os.fsync(fd)
        import ctypes
        rename = ctypes.CDLL(None, use_errno=True).renameat2
        require(rename(-100, os.fsencode(tmp), -100, os.fsencode(path), 1) == 0, "publication failed")
    finally:
        if os.path.lexists(tmp):
            os.unlink(tmp)
    fd = os.open(directory, os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def layout_directory(dest):
    if not os.path.lexists(dest):
        dest.mkdir(mode=0o700)
    if secure(dest).is_dir() and stat.S_IMODE(dest.stat().st_mode) == 0o700 and not any(dest.iterdir()):
        os.chown(dest, 0, 1000)
        dest.chmod(0o750)
    info = secure(dest).lstat()
    require(stat.S_ISDIR(info.st_mode) and info.st_gid == 1000 and stat.S_IMODE(info.st_mode) == 0o750,
            "layout directory")
    return dest


def install(q, docs, signatures):
    a, b = canonical(docs["layout"]), canonical(docs["host"])
    ls, hs = (bytes.fromhex(signatures[k]) for k in ("layout", "host"))
    require(set(signatures) == {"layout", "host"}, "signature set")
    signed_document(b, hs, host.PURPOSE, TRUST)
    layout.inspect_installed(a, ls, TRUST, **scope(q), generation=1, container_id=docs["host"]["container"])
    require(measure(q) == docs, "stale approval")
    config, root = paths(q["slot"])
    trust_dir = layout_directory(config / "transition-approval")
    for name in ("operator.pub", "operator.spki-sha256"):
        publish(trust_dir, name, secure(TRUST/name).read_bytes(), 1000, 0o440)
    dest = layout_directory(config / "transition-layout")
    for directory, stem, raw, sig, group, mode in (
        (dest, "layout", a, ls, 1000, 0o440), (root, "fixed-host", b, hs, 0, 0o400)
    ):
        publish(directory, stem+".sig", sig, group, mode)
        publish(directory, stem+".json", raw, group, mode)
    require(host.inspect_target(root)[0] == docs["host"] and measure(q) == docs, "installed state differs")
    return {"verified": digest(canonical(docs))}


def main():
    import fcntl
    require(os.geteuid() == 0 and len(sys.argv) == 1, "fixed endpoint")
    request = decode(sys.stdin.buffer.readline(LIMIT + 1).removesuffix(b"\n"))
    q = request["query"]
    scope(q)
    fd = os.open(secure(paths(q["slot"])[1]), os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        if set(request) == {"query","documents","grant","sig"}:
            from node_first_launch import launch
            result = launch(q, request["documents"], request["grant"], bytes.fromhex(request["sig"]))
        elif set(request) == {"query"}:
            result = measure(q)
        else:
            require(set(request) == {"query", "documents", "signatures"}, "invalid frame")
            result = install(q, request["documents"], request["signatures"])
        sys.stdout.buffer.write(canonical(result))
    finally:
        os.close(fd)


if __name__ == "__main__":
    try:
        main()
    except Exception as exc:
        raise SystemExit("Layout endpoint refused (" + type(exc).__name__ + ")") from None
