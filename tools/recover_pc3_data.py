"""Start only previously approved Compose data containers, by immutable ID."""
import json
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
    check(host["PortBindings"] == {
        f"{port}/tcp": [{"HostIp": "127.0.0.1", "HostPort": str(port)}] for port in ports
    } and not host["PublishAllPorts"] and host["NetworkMode"] == project + "_saintvision-net", "ports/network")
    check(container["State"]["Status"] in ("running", "exited"), "state")


def recover(env):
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
        recover(os.environ)
    except (KeyError, TypeError, ValueError, OSError, subprocess.SubprocessError):
        sys.exit("Data recovery refused or incomplete. Check both approved identities, volumes and port bindings.")
