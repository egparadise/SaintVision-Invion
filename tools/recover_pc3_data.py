"""Start only previously approved Compose data containers, by immutable ID."""
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import stat
import os
import re
import subprocess
import sys


def docker(*args):
    return subprocess.check_output(["docker", *args], text=True, stderr=subprocess.DEVNULL,
                                   timeout=90).strip()


def check(value, label):
    if not value:
        raise ValueError(label)


def approval(env, action):
    check(env.get("INV_RELEASE_EXECUTE") == "1", "execution approval")
    sha = env.get("INV_RELEASE_SOURCE_SHA", "")
    check(re.fullmatch("[0-9a-f]{40}", sha) and sha == env.get("INV_RELEASE_APPROVED_SHA"), "approved SHA")
    path = Path(env["INV_RELEASE_BACKUP_RECEIPT"])
    receipt = json.loads(path.read_text(encoding="utf-8"))
    expected = {
        "schemaVersion": "role-release-backup:1", "status": "completed",
        "sourceSha": sha, "database": "saintvision",
        "postgresVolume": env["INV_POSTGRES_VOLUME"], "minioVolume": env["INV_MINIO_VOLUME"],
    }
    check(isinstance(receipt, dict) and all(v and receipt.get(k) == v for k, v in expected.items()), "receipt")
    trees = receipt.get("workspaceData")
    check(isinstance(trees, dict) and set(trees) == {"objects", "working", "restore"}, "inventory")
    directory = Path(env.get("INV_WORKSPACE_BACKUP_DIR") or path.parent)
    for name, entry in trees.items():
        if entry == {"state": "absent-before-first-upgrade"}:
            # A historical receipt can only bring up data services for a new backup.
            check(action == "recover-data", "historical receipt")
            continue
        check(isinstance(entry, dict) and set(entry) == {"state", "archiveSha256"}
              and entry["state"] == "backed-up" and re.fullmatch("[0-9a-f]{64}", entry["archiveSha256"]), "archive")
        file = directory / (name + ".tar")
        try:
            info = file.lstat()
        except FileNotFoundError:
            print(f"{name}.tar unavailable locally: SHA-256 NOT verified", file=sys.stderr)
            continue
        check(stat.S_ISREG(info.st_mode) and info.st_size > 0, "archive file")
        with file.open("rb") as source:
            check(hashlib.file_digest(source, "sha256").hexdigest() == entry["archiveSha256"], "archive digest")
    if action in ("up", "rollback"):
        end = datetime.fromisoformat(receipt["backupCompletedAt"])
        check(end.tzinfo and end <= datetime.now(timezone.utc), "backup time")
        for service in ("postgres", "minio"):
            started = docker("inspect", "--type", "container", "--format", "{{.State.StartedAt}}", "saintvision-" + service)
            check(datetime.fromisoformat(started) <= end, "new backup after data recovery required")


def validate(container, project, service, image, volume):
    name = "saintvision-" + service
    mount, ports = {
        "postgres": ("/var/lib/postgresql/data", (5432,)),
        "minio": ("/data", (9000, 9001)),
    }[service]
    check(container["Name"] == "/" + name and re.fullmatch("[0-9a-f]{64}", container["Id"]), "identity")
    check(re.fullmatch("sha256:[0-9a-f]{64}", image) and container["Image"] == image, "image")
    labels = container["Config"]["Labels"]
    check(labels.get("com.docker.compose.project") == project
          and labels.get("com.docker.compose.service") == service
          and labels.get("com.docker.compose.oneoff") == "False", "Compose owner")
    mounts = [m for m in container["Mounts"] if m["Destination"] == mount]
    check(len(mounts) == 1 and mounts[0]["Type"] == "volume"
          and mounts[0]["Name"] == volume and mounts[0]["RW"] is True, "volume")
    host = container["HostConfig"]
    extra = [m for m in container["Mounts"] if m["Destination"] != mount]
    check(not host["Privileged"] and not host.get("Tmpfs"), "isolation")
    check(not extra or (service == "postgres" and len(extra) == 1
          and extra[0]["Type"] == "bind" and extra[0]["RW"] is False
          and extra[0]["Destination"] == "/docker-entrypoint-initdb.d/init-db.sql"
          and extra[0]["Source"].endswith("/deploy/init-db.sql")), "unexpected mount")
    check(host["PortBindings"] == {
        f"{port}/tcp": [{"HostIp": "127.0.0.1", "HostPort": str(port)}] for port in ports
    } and not host["PublishAllPorts"] and host["NetworkMode"] == project + "_saintvision-net", "ports/network")
    check(container["State"]["Status"] in ("running", "exited"), "state")


def differences(service):
    """Explain a changed Compose fingerprint without emitting configuration values."""
    check(service in {"postgres", "minio"}, "service")
    desired = json.load(sys.stdin)["services"][service]
    old, = json.loads(docker("container", "inspect", "saintvision-" + service))
    config = old["Config"]
    environment = dict(pair.split("=", 1) for pair in config["Env"] if "=" in pair)
    fields = []
    for name in ("POSTGRES_DB", "POSTGRES_USER", "POSTGRES_PASSWORD", "MINIO_ROOT_USER", "MINIO_ROOT_PASSWORD"):
        if desired.get("environment", {}).get(name) != environment.get(name):
            fields.append(name)
    if desired["image"] != config["Image"]:
        fields.append("image reference")
    if desired.get("command") and desired["command"] != config["Cmd"]:
        fields.append("command")
    if desired.get("restart") != old["HostConfig"]["RestartPolicy"]["Name"]:
        fields.append("restart policy")
    if {v["target"] for v in desired["volumes"]} != {m["Destination"] for m in old["Mounts"]}:
        fields.append("mount destinations")
    if fields:
        print("Changed fields: " + ", ".join(fields), file=sys.stderr)
    else:
        print("Review Compose fingerprint, healthcheck and network settings", file=sys.stderr)


def recover(env):
    approval(env, "recover-data")
    check(re.fullmatch("[a-z0-9][a-z0-9_-]*", env["INV_RELEASE_COMPOSE_PROJECT"]), "project")
    check(re.fullmatch("[a-z0-9][a-z0-9._:/-]*@sha256:[a-f0-9]{64}", env["INV_MINIO_IMAGE"])
          and ":" not in env["INV_MINIO_IMAGE"].split("@")[0].split("/")[-1], "server pin")
    project = env["INV_RELEASE_COMPOSE_PROJECT"]
    specs = [
        ("postgres", env["INV_POSTGRES_IMAGE_ID"], env["INV_POSTGRES_VOLUME"]),
        ("minio", docker("image", "inspect", "--format", "{{.Id}}", env["INV_MINIO_IMAGE"]), env["INV_MINIO_VOLUME"]),
    ]
    check(specs[0][2] != specs[1][2], "distinct volumes")
    plan = []
    for service, image, volume in specs:
        check(re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_.-]*", volume), "volume name")
        check(docker("volume", "inspect", "--format", "{{.Name}}", volume) == volume, "existing volume")
        container, = json.loads(docker("container", "inspect", "saintvision-" + service))
        validate(container, project, service, image, volume)
        if container["State"]["Status"] == "exited":
            plan.append(container["Id"])
    for identity in plan:
        docker("start", identity)
    print(f"Started {len(plan)} existing data containers. Wait for readiness, then run preflight before up.")


if __name__ == "__main__":
    try:
        if len(sys.argv) == 3 and sys.argv[1] == "--differences":
            differences(sys.argv[2])
        elif len(sys.argv) == 3 and sys.argv[1] == "--approve":
            approval(os.environ, sys.argv[2])
        elif len(sys.argv) == 1:
            recover(os.environ)
        else:
            sys.exit(2)
    except (KeyError, TypeError, ValueError, OSError, subprocess.SubprocessError):
        sys.exit("PC3 refused: check execution approval, workspace backup hashes and freshness, identities, volumes and ports.")
