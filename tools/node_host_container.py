"""Create a stopped final Node. Never enroll, sign or start it here."""
import argparse
import json
import os
from ipaddress import ip_address
from pathlib import Path
import re
import subprocess

from node_transition_approval import HEX, require, secure, unique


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


def create(*, name, hostname, config, address, port, reference, image, command, previous):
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
    cid = docker("create", "--pull=never", "--name", name, "--hostname", hostname, "--network", "bridge",
                 "--user", "1000:1000", "--read-only", "--cap-drop", "ALL", "--security-opt", "no-new-privileges",
                 "--restart=no", "--log-driver=json-file", "--log-opt=max-size=5m", "--log-opt=max-file=3",
                 "--memory", "128m", "--cpus", "0.5", "--pids-limit", "64", "--group-add", str(gid),
                 "--mount", f"type=bind,src={config},dst=/config,readonly",
                 "--mount", f"type=bind,src={state},dst=/state",
                 "--mount", "type=bind,src=/var/run/docker.sock,dst=/var/run/docker.sock",
                 "-p", f"{ip}:{port}:8443", reference, *command)
    check_policy(cid)
    require(docker("inspect", "--format", "{{.Image}} {{.State.Status}} {{json .Config.Entrypoint}}", cid)
            == image + ' created ["/inv-node"]', "created image, state or entrypoint differs")
    stopped(previous)
    return cid


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--plan", type=Path, required=True)
    print(create(**json.loads(secure(parser.parse_args().plan).read_bytes(), object_pairs_hook=unique)))
