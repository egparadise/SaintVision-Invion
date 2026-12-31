"""Turn the built Workspace work image into the same reviewed archive as the Node image.

The image built from deploy/workload/Dockerfile is exported without being started,
checked, and written as one layer with fixed times and owners, so that two builds of
the same revision are byte-for-byte equal. evidence.json has the Node image's fields.
"""
import argparse
import io
import json
from pathlib import Path
import re
import subprocess
import tarfile

from package_node_candidate import digest, encode, pack

LABELS = {"ai.saintvision.supervisor": "deadline-v1", "ai.saintvision.output": "bounded-streams-v1",
          "ai.saintvision.workspace": "snapshot-tmpfs-v1", "ai.saintvision.checkpoint": "workspace-v1",
          "ai.saintvision.terminal": "pty-v1"}
BASE = {"org.opencontainers.image.base.name": "docker.io/library/python:3.12-slim-trixie",
        "org.opencontainers.image.base.digest":
            "sha256:c0f2c86bffc717a7b42cb53ff6022ff5f51f25f355ef496fca4b06b316e78fcd"}
PATH = "PATH=/usr/local/bin:/usr/bin:/bin"
SUPERVISOR, PYTHON = "inv-supervisor", "usr/local/bin/python3.12"
CONTENTS = "usr/share/saintvision/contents.json"
# `docker create` adds exactly these empty places to every export; the image has none of them.
FOLDER, EMPTY = (tarfile.DIRTYPE, 0, ""), (tarfile.REGTYPE, 0, "")
ADDED = {".dockerenv": EMPTY, "dev": FOLDER, "dev/console": EMPTY, "dev/pts": FOLDER, "dev/shm": FOLDER,
         "proc": FOLDER, "sys": FOLDER, "etc/hosts": EMPTY, "etc/hostname": EMPTY, "etc/resolv.conf": EMPTY,
         "etc/mtab": (tarfile.SYMTYPE, 0, "/proc/mounts")}
LIBRARY = re.compile(r"\.so(\.[0-9]+)*$|/ld-linux-x86-64\.so\.2$")


def settings(config):
    """The settings to approve, or a refusal when the image asks for anything else."""
    labels = config.get("Labels") or {}
    environment = config.get("Env") or []
    if (config.get("Entrypoint") != ["/inv-supervisor"] or config.get("User") != "65532:65532"
            or config.get("Cmd") or config.get("Volumes") or config.get("ExposedPorts") or config.get("OnBuild")
            or config.get("Healthcheck") or config.get("WorkingDir") not in (None, "", "/")
            or environment != [PATH] or labels != LABELS | BASE):
        raise ValueError("work image settings differ from the reviewed ones")
    return {"Entrypoint": ["/inv-supervisor"], "User": "65532:65532", "Env": environment, "Labels": labels}


def layer(stream):
    """Sorted entries with fixed owner and time, and the hash and bytes of each file."""
    entries, files = {}, {}
    with tarfile.open(fileobj=stream, mode="r|*") as exported:
        for item in exported:
            name = item.name.removeprefix("./").rstrip("/")
            if not name:
                continue
            if name in ADDED:
                if (item.type, item.size, item.linkname) != ADDED[name]:
                    raise ValueError("unexpected content in a place Docker adds: " + name)
                continue
            if name in entries or name.startswith("/") or ".." in name.split("/"):
                raise ValueError("unexpected path in work image")
            if not (item.isreg() or item.isdir() or item.issym()):
                raise ValueError("unexpected file type in work image")
            if not item.issym() and item.mode not in (0o644, 0o755):
                raise ValueError("unexpected permission in work image")
            entry = tarfile.TarInfo(name)
            entry.type, entry.mode, entry.linkname = item.type, item.mode, item.linkname
            raw = b""
            if item.isreg():
                raw = exported.extractfile(item).read()
                entry.size, files[name] = len(raw), raw
            entries[name] = entry, raw
    if not {SUPERVISOR, PYTHON, CONTENTS} <= files.keys():
        raise ValueError("work image is incomplete")
    # Everything that can be started or loaded is what the collector recorded, at that path and with that hash.
    recorded = json.loads(files[CONTENTS])["loadable"]
    if any(name != PYTHON and not LIBRARY.search(name) for name in recorded) or PYTHON not in recorded:
        raise ValueError("unreviewed program recorded in work image")
    found = {name for name in files if entries[name][0].mode == 0o755 or LIBRARY.search(name)}
    if found != {SUPERVISOR, *recorded}:
        raise ValueError("unreviewed program in work image: " + ", ".join(sorted(found ^ {SUPERVISOR, *recorded})))
    for name in found:
        if entries[name][0].mode != 0o755 or name != SUPERVISOR and digest(files[name]) != recorded[name]:
            raise ValueError("program differs from its record in work image: " + name)
    output = io.BytesIO()
    with tarfile.open(fileobj=output, mode="w", format=tarfile.PAX_FORMAT) as target:
        for name in sorted(entries):
            entry, raw = entries[name]
            target.addfile(entry, io.BytesIO(raw))
    return output.getvalue(), files


def package(config, exported, supervisor, revision):
    approved = settings(config)
    rootfs, files = layer(exported)
    if digest(files[SUPERVISOR]) != digest(supervisor):
        raise ValueError("work image has another supervisor")
    data, metadata = pack(rootfs, approved, "sv-workload-candidate", revision)
    return data, dict(metadata, executable=digest(supervisor), python=digest(files[PYTHON]),
                      base=approved["Labels"]["org.opencontainers.image.base.digest"], contents=json.loads(files[CONTENTS]))


def docker(*arguments):
    return subprocess.check_output(["docker", *arguments])


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("image", help="image built from deploy/workload/Dockerfile")
    parser.add_argument("supervisor", type=Path)
    parser.add_argument("revision")
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    built = json.loads(docker("image", "inspect", args.image))[0]
    container = docker("create", "--network", "none", built["Id"]).decode().strip()
    try:
        exported = docker("export", container)
    finally:
        docker("rm", container)
    data, metadata = package(built["Config"], io.BytesIO(exported), args.supervisor.read_bytes(), args.revision)
    args.output.mkdir(exist_ok=False)
    (args.output / "workload-image.tar").write_bytes(data)
    (args.output / "evidence.json").write_bytes(encode(metadata))
