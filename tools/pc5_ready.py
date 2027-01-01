"""Interactive Desktop gate. The operator, never this process, restarts Desktop."""
import hashlib
import json
import re
from pathlib import PurePosixPath
import os
from pathlib import Path
import subprocess
import time
from datetime import datetime, timezone

from node_transition_approval import HEX, require
from pc5_manager import BASE, SOCKET, VOLUME


def updates(path):
    def unique(pairs):
        result = {}
        for key, value in pairs:
            name = key.casefold()
            require(name not in result, "ambiguous update settings")
            result[name] = value
        return result
    data = json.loads(path.read_text(encoding="utf-8-sig"), object_pairs_hook=unique)
    require(data.get("disableupdate") is True and data.get("silentmodulesupdate") is False
            and data.get("autodownloadupdates") is False, "disable update checks, downloads and component updates")


def desktop():
    # A process query failure must never count as observing shutdown.
    ps = Path(os.environ["SystemRoot"])/"System32/WindowsPowerShell/v1.0/powershell.exe"
    script = ("$ErrorActionPreference='Stop'; Get-Process | Where-Object { $_.ProcessName -eq 'com.docker.backend' } "
              "| ForEach-Object { $_.StartTime.ToUniversalTime().Ticks }")
    raw = subprocess.run([str(ps), "-NoProfile", "-NonInteractive", "-Command", script],
                         capture_output=True, check=True, timeout=15).stdout.decode("ascii")
    return {int(n) for n in raw.split()}


def wait(predicate, seconds=300):
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        if predicate():
            return
        time.sleep(1)
    raise TimeoutError("Desktop transition not observed")


def check_socket(run):
    # Only this short-lived, pinned probe can access the daemon. Read-only bind
    # does not restrict the socket protocol. Send a single fixed GET /_ping.
    mount = ["--mount", f"type=bind,src={SOCKET},dst={SOCKET},readonly"]
    group = run(mount, "import os,stat;s=os.stat('/var/run/docker.sock');"
                "print(s.st_gid if stat.S_ISSOCK(s.st_mode) else 0)")
    require(group.isdecimal() and 0 < int(group) < 2**32-1, "invalid socket group")
    reply = run([*mount, "--user=1000:1000", "--group-add", group],
                "import socket,http.client;s=socket.socket(socket.AF_UNIX);s.settimeout(5);"
                "s.connect('/var/run/docker.sock');s.sendall(b'GET /_ping HTTP/1.0\\r\\n\\r\\n');"
                "r=http.client.HTTPResponse(s);r.begin();print(r.status,r.read(3).decode('ascii'))")
    require(reply == "200 OK", "daemon ping failed")
    return group


def settings():
    require(os.name == "nt", "Windows Desktop required")
    require(not (Path(os.environ["ProgramData"])/"DockerDesktop/admin-settings.json").exists(),
            "centrally managed settings require separate verification")
    updates(Path(os.environ["APPDATA"])/"Docker/settings-store.json")


def inventory(docker, port, exclude=None, show=False):
    require(type(port) is int and 1 <= port <= 65535, "approved node port required")
    require(VOLUME not in docker("volume","ls","-q").splitlines(), "node volume already exists")
    result = {}
    for cid in docker("ps", "-aq", "--no-trunc").split():
        if cid == exclude:
            continue
        require(HEX.fullmatch(cid) and cid not in result, "ambiguous container")
        doc, = json.loads(docker("inspect", "--type=container", cid))
        name = doc["Name"]
        require(doc["Id"] == cid and re.fullmatch(r"/[a-zA-Z0-9_.-]+", name)
                and not name.lower().startswith(("/saintvision-nod_", "/sv-pc5-")), "node name collision")
        host, state = doc["HostConfig"], doc["State"]
        policy = host["RestartPolicy"]["Name"]
        status = state["Status"]
        require(not state["Paused"] and not state["Restarting"] and not state["Dead"]
                and ((status=="running" and state["Running"] is True and policy=="always")
                     or (status in ("created","exited") and state["Running"] is False and policy in ("no",""))),
                "existing workload cannot safely resume")
        require(host["NetworkMode"] != "host" and not host["Privileged"] and not host.get("PublishAllPorts"),
                "cannot establish port or socket isolation")
        for bindings in (host["PortBindings"], doc["NetworkSettings"]["Ports"]):
            for entries in (bindings or {}).values():
                for entry in entries or ():
                    value = entry["HostPort"]
                    require(value.isdecimal() and 1 <= int(value) <= 65535 and int(value)!=port, "port collision")
        for mount in doc["Mounts"]:
            source = PurePosixPath(mount["Source"])
            require(mount["Type"] != "npipe" and mount.get("Name") != VOLUME
                    and "docker.sock" not in str(mount).lower() and "docker_engine" not in str(mount).lower()
                    and source not in PurePosixPath(SOCKET).parents and source not in PurePosixPath("/run/docker.sock").parents
                    and source not in PurePosixPath(BASE).parents and PurePosixPath(BASE) not in (source,*source.parents),
                    "reserved volume or socket")
        # Keep only the digest in process memory. Never echo configuration or environment values.
        stable = [name, doc["Image"], doc["Config"], host, doc["Mounts"], status]
        result[cid] = hashlib.sha256(json.dumps(stable,sort_keys=True).encode()).digest()
        if show:
            print(name, status, policy, flush=True)
    return result


def prepare(docker, port):
    settings()
    before = desktop()
    require(before, "Desktop backend required")
    existing = inventory(docker,port,show=True)
    require(input("Updates OFF, work saved, temporary interruption and isolated node trial accepted? Type RESTART: ") == "RESTART",
            "restart not confirmed")
    return before, existing, port


def restart(docker, image, label, token, baseline):
    before, existing, port = baseline
    require(inventory(docker,port) == existing, "workloads changed before restart")
    cid = docker("run", "-d", "--pull=never", "--restart=no", "--network=none", "--read-only",
                 "--security-opt=no-new-privileges", "--cap-drop=ALL", "--label", label+"="+token,
                 "--entrypoint", "/usr/local/bin/python", image, "-I", "-B", "-c", "import time;time.sleep(1800)")
    require(HEX.fullmatch(cid), "probe creation failed")
    def state(status):
        info, = json.loads(docker("inspect", "--type=container", cid))
        require(info["Id"] == cid and info["Image"] == image and info["Config"]["Labels"][label] == token
                and info["HostConfig"]["RestartPolicy"]["Name"] == "no" and info["RestartCount"] == 0
                and info["State"]["Status"] == status and info["State"]["Running"] is (status=="running"),
                "unexpected probe state")
        return info["State"]["StartedAt"]
    started = state("running")
    require(desktop() == before, "backend changed before restart")
    print("Quit Docker Desktop completely now. Wait for the next instruction.", flush=True)
    wait(lambda: not desktop())
    down = datetime.now(timezone.utc).isoformat(timespec="seconds")
    print("Start Docker Desktop now.", flush=True)
    def online():
        current = desktop()
        if not current or not current.isdisjoint(before):
            return False
        try:
            return docker("info", "--format", "{{.OSType}}") == "linux"
        except (subprocess.CalledProcessError, subprocess.TimeoutExpired):
            return False
    wait(online)
    up = datetime.now(timezone.utc).isoformat(timespec="seconds")
    settings()
    require(state("exited") == started, "probe restarted")
    require(inventory(docker,port,cid) == existing, "existing workloads did not return unchanged")
    require(docker("rm", cid) == cid, "probe cleanup failed")
    return down, up
