"""Stop one node of an unfinished founding, and keep its folders while its container record leaves Docker.

Used only on the coordinator's separate order. Never starts a node, never changes the database, never uses a force or volume option.
Linux node PCs run it as root; on PC5 the approved manager image runs it with the node's volume and no network.
Nothing here prints what a file, a log or an inspection holds: only names, numbers and fixed reasons.
"""
import argparse
import base64
import contextlib
import hashlib
import json
import os
from pathlib import Path
import re
import stat
import subprocess
import tarfile

HEX = re.compile(r"[0-9a-f]{64}")
UUID = re.compile(r"[0-9a-f]{8}(-[0-9a-f]{4}){3}-[0-9a-f]{12}")
SOCK = "/var/run/docker.sock"
TOP = Path("/srv/saintvision-node")
VOLUME = "sv-pc5-fixed"
PC5 = Path("/var/lib/docker/volumes") / VOLUME / "_data"
TRUST = "etc/node-transition-approval"
MARK = ".sv-founding-id"
LABEL = "saintvision.first-start-recovery"
WORKER = {"boot.lock", "fixed-host.json", "fixed-host.sig", "founding-start.json", "founding-start.sig", "founding-start.done"}
LOCK = "leaf-rotation.lock.v4"  # the product's own lock: it is left behind, empty, by a mere look at the node
JOURNAL = {MARK, ".lock", ".peer-policy", "identity.json"}
EVIDENCE = ("target.json", "inspect.json", "stdout.log", "stderr.log", "diff.txt", "tree.json")
SECRET = re.compile(rb"PRIVATE KEY|postgres(ql)?://|(password|passwd|secret|token|dsn)[\"']?\s*[=:]|Bearer [A-Za-z0-9]", re.I)
HANDOVER, HANDED = Path("/etc/saintvision/handover"), ("plan-full", "history-full", "bundles")


class Stop(Exception):
    """A fixed reason that may be shown."""


def need(good, reason):
    if not good:
        raise Stop(reason)


def sha(raw):
    return hashlib.sha256(raw).hexdigest()


def canonical(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=True).encode()


def docker(*args, both=False):
    got = subprocess.run(["/usr/bin/docker", "--host=unix://" + SOCK, *args], stdin=subprocess.DEVNULL, capture_output=True, timeout=90,
                         env={"PATH": "/usr/bin:/bin", "HOME": "/nonexistent"})
    need(got.returncode == 0, "docker " + args[0] + " failed")
    return (got.stdout, got.stderr) if both else got.stdout


def owned(path, kind, uid=0):
    """Every step of the path is a real entry of root; the last one has the wanted kind and owner."""
    for step in [*reversed(path.parents), path]:
        need(os.path.lexists(step), "missing " + path.name)
        info = step.lstat()
        last = step == path
        need(info.st_uid in ((uid,) if last else (0, 1000)) and not info.st_mode & 0o022
             and (stat.S_ISREG(info.st_mode) and info.st_nlink == 1 if last and kind == "file" else stat.S_ISDIR(info.st_mode)),
             "unsafe owner or kind: " + path.name)
    return path


def read(path, uid=0, limit=1 << 20):
    info = owned(path, "file", uid).lstat()
    need(info.st_size <= limit, "too large: " + path.name)
    return path.read_bytes()


def leaf(pem):
    body = re.match(rb"-----BEGIN CERTIFICATE-----\s+(.+?)-----END CERTIFICATE-----", pem, re.S)
    need(body, "certificate unreadable")
    return sha(base64.b64decode(body[1]))


class Place:
    def __init__(self, slot, operation):
        self.slot, self.pc5 = slot, slot == "node5"
        self.root = PC5 if self.pc5 else TOP
        self.base = PC5 if self.pc5 else TOP / slot
        self.config, self.worker = self.base / "config", self.base / "worker"
        self.keep = self.root / f"kept-{operation}-{slot}"
        self.partial = self.root / f".keeping-{operation}-{slot}"
        # Renames inside one filesystem: nothing is copied, and owners and modes stay.
        self.moves = [(self.config, self.keep / "config"), (self.worker, self.keep / "worker"),
                      (PC5 / TRUST / "create-founding.json", self.keep / "create-founding.json")] if self.pc5 else [(self.base, self.keep / "node")]


def inspect(cid):
    (row,) = json.loads(docker("container", "inspect", cid))
    need(row["Id"] == cid, "another container")
    return row


def facts(row):
    """What must stay the same from the record until the container leaves."""
    state = {k: row["State"][k] for k in ("Status", "Running", "Paused", "Restarting", "Dead", "Pid", "ExitCode", "OOMKilled", "StartedAt", "FinishedAt")}
    return dict(Id=row["Id"], Name=row["Name"], Created=row["Created"], Image=row["Image"], Config=row["Config"], HostConfig=row["HostConfig"],
                Mounts=sorted(row["Mounts"], key=lambda m: m["Destination"]), RestartCount=row["RestartCount"], State=state)


def founding(place, args):
    """The approved record of this founding, as it was written when the node was made."""
    if place.pc5:
        raw = Path("/founding.json").read_bytes()
        need(sha(raw) == args.founding_sha256, "another founding record")
        doc = json.loads(raw)
        row = doc["members"]["node5"]
        plan = json.loads(read(PC5 / TRUST / "create-founding.json"))
        address, port = row["endpoint"].removeprefix("https://").rsplit(":", 1)
        one = dict(operation=doc["operation"], tenant=doc["tenant"], epoch=doc["epoch"], node=row["id"], address=address, port=int(port),
                   policy=row["policy"], leaf=row["leaf"])
    else:
        record = place.base / "record"
        doc = json.loads(read(record / "node.json"))
        plan = json.loads(read(record / "create.json"))
        need(doc["slot"] == plan.pop("slot") == place.slot, "another slot")
        need(read(record / "container").decode().strip() == args.container, "another container was recorded")
        need(sha(read(place.config / "node-cert.pem")) == doc["files"]["node-cert.pem"], "certificate differs from the record")
        one = dict(operation=doc["operation"], tenant=doc["tenant"], epoch=doc["epoch"], node=doc["node"], address=doc["ip"], port=doc["port"],
                   policy=doc["files"]["peer-policy.json"], leaf=leaf(read(place.config / "node-cert.pem")))
    need(one["operation"] == args.operation, "another founding operation")
    need((plan["address"], plan["port"], plan["image"]) == (one["address"], one["port"], args.image), "address, port or image differs from the record")
    need(leaf(read(place.config / "node-cert.pem")) == one["leaf"] and sha(read(place.config / "state/peer-policy.json")) == one["policy"],
         "certificate or policy is not of this founding")
    return dict(one, image=plan["image"], command=plan["command"])


def bound(place, args, one):
    """The signed binding that NB-152 installed for this very container and these very folders."""
    fixed = json.loads(read(place.worker / "fixed-host.json"))
    need(fixed["container"] == args.container and all(fixed[k] == one[k] for k in ("node", "tenant", "epoch"))
         and fixed["configSource"] == str(place.config) and fixed["stateSource"] == str(place.config / "state")
         and fixed["workerRoot"] == str(place.worker), "signed binding differs")
    for name, folder, uid in (("config", place.config, 0), ("state", place.config / "state", 1000), ("journal", place.config / "state/journal", 1000)):
        owned(folder, "directory", uid)
        want = fixed[name + "Object"]
        mark = folder / MARK
        need(folder.lstat().st_ino == want["inode"] and sha(read(mark)) == want["markerSha256"] and mark.lstat().st_ino == want["markerInode"],
             "folder is not the signed one: " + name)
    names = set(os.listdir(owned(place.worker, "directory")))
    need(names <= WORKER | {LOCK}, "this node went further than its first start")
    if LOCK in names:
        info = owned(place.worker / LOCK, "file").lstat()
        need(info.st_size == 0 and stat.S_IMODE(info.st_mode) == 0o600, "the lock file is not the product's empty one")
    if "founding-start.json" in names:
        start = json.loads(read(place.worker / "founding-start.json"))
        need((start["operation"], start["container"], start["slot"]) == (args.operation, args.container, place.slot), "another first start")
    need(set(os.listdir(place.config / "state/journal")) <= JOURNAL, "this node already has work records")


def matches(place, args, one, row):
    need(row["Name"] == "/saintvision-" + one["node"].lower() and row["Image"] == args.image and row["Config"]["Entrypoint"] == ["/inv-node"]
         and row["Config"]["Cmd"] == one["command"], "container differs from the record")
    flags = dict(zip(one["command"][1::2], one["command"][2::2]))
    need(one["command"][0] == "--serve" and all(flags["--" + k] == one[k] for k in ("node", "tenant", "epoch")), "command is of another node")
    host = row["HostConfig"]
    need(host["RestartPolicy"]["Name"] == "no" and not host["AutoRemove"] and not host["Privileged"] and row["RestartCount"] == 0, "restart policy differs")
    need(host["PortBindings"] == {"8443/tcp": [{"HostIp": one["address"], "HostPort": str(one["port"])}]}, "port differs")
    # Everything the container could write to must be what is kept.
    need(host["ReadonlyRootfs"] is True and not host.get("Tmpfs") and not host.get("VolumesFrom") and not host.get("Binds"), "it could write elsewhere")
    seen = {m["Destination"]: m for m in row["Mounts"]}
    need(len(row["Mounts"]) == 3 and set(seen) == {"/config", "/state", SOCK}, "unexpected mounts")
    need(seen[SOCK]["Type"] == "bind" and seen[SOCK]["Source"] == SOCK, "unexpected socket")
    for target, source, sub in (("/config", place.config, "config"), ("/state", place.config / "state", "config/state")):
        m = seen[target]
        need(m["RW"] is (target == "/state"), "unexpected mount mode")
        if place.pc5:
            (spec,) = [s for s in host["Mounts"] if s["Target"] == target]
            need((m["Type"], m["Name"], m["Driver"]) == ("volume", VOLUME, "local") and spec["Source"] == VOLUME
                 and spec["VolumeOptions"]["Subpath"] == sub, "unexpected volume")
        else:
            need((m["Type"], m["Source"]) == ("bind", str(source)), "mount is not this node's folder")


def overlap(a, b):
    a, b = Path(os.path.normpath(a)), Path(os.path.normpath(b))
    return a == b or a in b.parents or b in a.parents


def others(place, args, node):
    """No other container may reach these folders, from above or below, or hold this identity; it is never touched, only reported."""
    ids = docker("container", "ls", "-aq", "--no-trunc").decode().split()
    for other in ids:
        if other == args.container:
            continue
        row = inspect(other)
        if place.pc5 and args.run and (row["Config"]["Labels"] or {}).get(LABEL) == args.run:
            continue
        for m in row["Mounts"]:
            sources = [m.get("Source")]
            if m["Type"] == "volume":  # a local volume may itself stand for a folder of the host
                sources.append((json.loads(docker("volume", "inspect", m["Name"]))[0].get("Options") or {}).get("device"))
            for source in filter(None, sources):
                # On PC5 the engine's own paths are only compared as they are written: this process cannot follow their links.
                seen = {source} if place.pc5 else {source, os.path.realpath(source)}
                need(not (place.pc5 and m.get("Name") == VOLUME) and not any(s.startswith("/") and overlap(s, mine) for s in seen for mine in (place.base, place.keep)),
                     "another container uses this node's folders")
        command = row["Config"]["Cmd"] or []
        need("--node" not in command or node not in command, "another container has this node's number")
    return args.container in ids


def still(row):
    s = row["State"]
    need(s["Status"] in ("created", "exited") and not s["Running"] and not s["Paused"] and not s["Restarting"] and not s["Dead"] and s["Pid"] == 0,
         "the container is not stopped")


def verified(place, args):
    one = founding(place, args)
    need(others(place, args, one["node"]), "the container is not in Docker")
    bound(place, args, one)
    row = inspect(args.container)
    matches(place, args, one, row)
    return one, row


def tree(folder, name):
    rows = {}
    for path in [folder, *sorted(folder.rglob("*"))] if folder.is_dir() and not folder.is_symlink() else [folder]:
        i = path.lstat()
        rows[name + path.as_posix()[len(folder.as_posix()):]] = [i.st_ino, i.st_mode, i.st_uid, i.st_gid, i.st_size if stat.S_ISREG(i.st_mode) else 0]
    return rows


def trees(place, at):
    rows = {}
    for pair in place.moves:
        here = [p for p in pair if os.path.lexists(p)]
        need(len(here) == 1, "a folder is missing or in both places: " + pair[1].name)
        rows.update(tree(here[0], pair[1].name))
    return rows


def sync(folder):
    fd = os.open(folder, os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def write(path, raw):
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, "wb") as out:
        out.write(raw)
        out.flush()
        os.fsync(out.fileno())


def record(place, args, one, row):
    """Inspection, logs, changed paths and state, written, synced and read back before anything leaves Docker."""
    out, err = docker("container", "logs", "--timestamps", args.container, both=True)
    changed = docker("container", "diff", args.container)
    roads = {"/"}
    for m in row["Mounts"]:
        roads.update(str(p) for p in [Path(m["Destination"]), *Path(m["Destination"]).parents])
    real = {str(Path(p.replace("/var/run/", "/run/"))) for p in roads} | roads | {"/run"}
    for line in changed.decode().splitlines():
        need(line[:2] in ("A ", "C ") and line[2:] in real, "the container changed a file outside its folders")
    data = {"inspect.json": canonical(row), "stdout.log": out, "stderr.log": err, "diff.txt": changed}
    key = read(place.config / "node-key.pem", 1000).splitlines()
    for raw in data.values():
        need(not SECRET.search(raw) and not any(line in raw for line in key if len(line) > 20), "a secret may be in the record; nothing was removed")
    data["tree.json"] = canonical(trees(place, None))
    data["target.json"] = canonical(dict(slot=place.slot, operation=args.operation, container=args.container, image=args.image, node=one["node"],
                                         state=facts(row)["State"], files={k: sha(v) for k, v in data.items()}))
    if not os.path.lexists(place.partial):
        place.partial.mkdir(mode=0o700)
    owned(place.partial, "directory")
    need(set(os.listdir(place.partial)) <= set(EVIDENCE), "unexpected file in the unfinished record")
    for name in EVIDENCE:
        write(place.partial / name, data[name])
    sync(place.partial)
    need(all(read(place.partial / n, limit=1 << 30) == data[n] for n in EVIDENCE), "the record was not stored")
    need(facts(inspect(args.container)) == facts(row), "the container changed while it was recorded")
    os.rename(place.partial, place.keep)
    sync(place.root)


def recorded(place, args):
    owned(place.keep, "directory")
    need(stat.S_IMODE(place.keep.lstat().st_mode) == 0o700, "the kept folder is open")
    target = json.loads(read(place.keep / "target.json"))
    need((target["slot"], target["operation"], target["container"], target["image"]) == (place.slot, args.operation, args.container, args.image),
         "another node was kept here")
    need(set(target["files"]) == set(EVIDENCE) - {"target.json"}
         and all(sha(read(place.keep / n, limit=1 << 30)) == want for n, want in target["files"].items()), "the stored record differs")
    return target


@contextlib.contextmanager
def alone(place, args):
    """Hold the product's two node locks, in its order, until every change of this step is done.

    Nothing is made in a node that was not verified. Once a record exists its locks exist too, in the first or in the kept place."""
    import fcntl
    began = os.path.lexists(place.keep)
    if began:
        recorded(place, args)
    elif args.mode == "keep":
        still(verified(place, args)[1])
    else:
        verified(place, args)
    here = [p for p in (place.worker, place.keep / ("worker" if place.pc5 else "node/worker")) if os.path.lexists(p)]
    need(len(here) == 1, "the worker folder is missing or in both places")
    worker, held = owned(here[0], "directory"), []
    try:
        for name in (LOCK, "boot.lock"):
            path = worker / name
            need(os.path.lexists(path) or not began, "a lock of the recorded node is missing")
            fd = os.open(path, os.O_RDWR | os.O_NOFOLLOW | os.O_CLOEXEC | (0 if began else os.O_CREAT), 0o600)
            held.append(fd)
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                raise Stop("another tool is working on this node") from None
            owned(path, "file")
            need(os.path.samestat(os.fstat(fd), path.lstat()) and not os.path.lexists(worker / "leaf-rotation.lock"), "a lock changed")
        sync(worker)
        yield
    finally:
        for fd in reversed(held):
            os.close(fd)


def stop(place, args):
    _, row = verified(place, args)
    if row["State"]["Status"] == "running":
        docker("container", "stop", "-t", "30", args.container)
    _, row = verified(place, args)
    still(row)
    print("RECOVERY_STOPPED", place.slot, args.container, row["State"]["Status"], "exit", row["State"]["ExitCode"])


def keep(place, args):
    if os.path.lexists(place.keep):
        target = recorded(place, args)
        present = others(place, args, target["node"])
    else:
        target, present = None, True
    if present:
        one, row = verified(place, args)
        still(row)
        if target is None:
            record(place, args, one, row)
            target = recorded(place, args)
        row = inspect(args.container)
        still(row)
        need(facts(row) == facts(json.loads(read(place.keep / "inspect.json"))), "the container differs from the stored record")
        docker("container", "rm", args.container)  # no force, no volumes: Docker itself refuses a running one
        need(not others(place, args, target["node"]), "the container is still there")
    for source, kept in place.moves:
        if os.path.lexists(source):
            need(not os.path.lexists(kept), "a folder is in both places: " + kept.name)
            os.rename(source, kept)
            sync(source.parent)
            sync(place.keep)
    done(place, args)


def done(place, args):
    target = recorded(place, args)
    need(not others(place, args, target["node"]), "the container is still there")
    need(not any(os.path.lexists(source) for source, _ in place.moves), "a folder is still in its first place")
    need(canonical(trees(place, None)) == read(place.keep / "tree.json", limit=1 << 30), "a kept file, owner or mode differs")
    print("RECOVERY_KEPT", place.slot, args.operation, args.container, place.keep)


def names(place, args):
    """The fixed hand-over names of the founding before, set aside so that the next round cannot meet two contents."""
    target = recorded(place, args)
    need(not others(place, args, target["node"]), "the container is still there")
    old = HANDOVER.parent / "handover-kept" / args.operation
    here = {name: [p for p in (HANDOVER / name, old / name) if os.path.lexists(p)] for name in HANDED}
    need(all(len(found) <= 1 for found in here.values()), "a hand-over folder is in both places")
    for found in here.values():
        for folder in found:
            owned(folder, "directory")
    for folder in here["plan-full"]:
        need(json.loads(read(folder / "plan.json"))["operation"] == args.operation, "the plan is of another founding")
    need(here["plan-full"] or not here["history-full"], "the history cannot be matched without its plan")
    for folder in here["bundles"]:
        for path in folder.glob("*.tar"):
            owned(path, "file")
            inner = path.stem + ("/founding.json" if path.stem == "node5" else "/node.json")
            with tarfile.open(path, "r:") as tar:
                need(json.loads(tar.extractfile(inner).read(1 << 20))["operation"] == args.operation, "a bundle is of another founding")
    if os.path.lexists(HANDOVER / "limits"):  # it keeps its name: the next round must use the very limits the kept node had
        mine = owned(HANDOVER / "limits", "directory") / (place.slot + ".json")
        kept = place.keep / ("config" if place.pc5 else "node/config") / "limits.json"
        need(os.path.lexists(mine) and read(owned(mine, "file")) == read(owned(kept, "file")), "the limits differ from the kept node")
    for folder in (old.parent, old):
        if not os.path.lexists(folder):
            folder.mkdir(mode=0o700)
            sync(folder.parent)
        need(stat.S_IMODE(owned(folder, "directory").lstat().st_mode) == 0o700, "the kept hand-over folder is open")
    for name in HANDED:
        if os.path.lexists(HANDOVER / name):
            os.rename(HANDOVER / name, old / name)
            sync(HANDOVER)
            sync(old)
    print("RECOVERY_NAMES_FREE", place.slot, args.operation, *[name for name in HANDED if here[name]])


def main():
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("mode", choices=("stop", "keep", "names"))
    parser.add_argument("--slot", choices=[f"node{n}" for n in range(1, 6)], required=True)
    for name in ("operation", "container", "image"):
        parser.add_argument("--" + name, required=True)
    parser.add_argument("--founding-sha256", default="")
    parser.add_argument("--run", default="")
    args = parser.parse_args()
    need(os.geteuid() == 0 and UUID.fullmatch(args.operation) and HEX.fullmatch(args.container) and re.fullmatch("sha256:[0-9a-f]{64}", args.image)
         and (args.slot != "node5" or HEX.fullmatch(args.founding_sha256) and HEX.fullmatch(args.run)), "root and full numbers required")
    os.umask(0o077)
    place = Place(args.slot, args.operation)
    import fcntl
    fd = os.open(owned(place.root, "directory"), os.O_RDONLY | os.O_DIRECTORY)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        if args.mode == "names":  # the container is gone and the folders are kept: nothing of the node is changed here
            names(place, args)
        else:
            need(args.mode == "keep" or not os.path.lexists(place.keep), "this node is already being kept")
            with alone(place, args):
                dict(stop=stop, keep=keep)[args.mode](place, args)
    finally:
        os.close(fd)


if __name__ == "__main__":
    try:
        main()
    except Stop as reason:
        raise SystemExit("STOP " + str(reason))
    except Exception as error:
        raise SystemExit("STOP " + type(error).__name__)
