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
        elif len(sys.argv) == 1:
            recover(os.environ)
        else:
            sys.exit(2)
    except (KeyError, TypeError, ValueError, OSError, subprocess.SubprocessError):
        sys.exit("Data recovery refused or incomplete. Check both approved identities, volumes and port bindings.")
