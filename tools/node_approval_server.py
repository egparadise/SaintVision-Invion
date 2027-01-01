"""Manage the approval-only companion of the stopped production Compose API on PC3."""

import argparse
import json
import secrets
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time

from node_transition_approval import TRUST, require, secure, unique
from node_writer_window import inspect_stopped

MAIN = "saintvision-control-plane"
NAME = "control-plane-approval-only"
ROOT = TRUST / "approval-only"
LATEST = ROOT / "latest.json"
PORT = {"8080/tcp": [{"HostIp": "127.0.0.1", "HostPort": "8080"}]}
CONFIG = "/run/saintvision"
TARGET = "/run/approval-only"


def docker(*args, env=None, timeout=15):
    result = subprocess.run(
        ["/usr/bin/docker", "--host=unix:///var/run/docker.sock", *args],
        env={"PATH": "/usr/bin:/bin", "HOME": "/nonexistent", **(env or {})},
        stdin=subprocess.DEVNULL,
        capture_output=True,
        timeout=timeout,
        check=False,
    )
    require(result.returncode == 0, "container command failed")
    return result.stdout.decode().strip()


def read(path):
    return json.loads(secure(path).read_bytes(), object_pairs_hook=unique)


def write(path, value, mode=0o600):
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as stream:
        stream.write(json.dumps(value, sort_keys=True, separators=(",", ":")).encode())
        os.fchmod(stream.fileno(), mode)
        stream.flush()
        os.fsync(stream.fileno())
    os.replace(stream.name, path)
    fd = os.open(path.parent, os.O_DIRECTORY | os.O_RDONLY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def inspect(name):
    (row,) = json.loads(docker("container", "inspect", name))
    require(row["Name"] == "/" + name, "wrong container")
    return row


def stopped(name):
    row = inspect_stopped(name)
    require(
        row[1:5] == ["exited", 0, False, False] and row[8] in ("no", "unless-stopped"),
        "writer must already be stopped",
    )
    return row


def environment(row):
    return dict(item.split("=", 1) for item in row["Config"]["Env"])


def deployment_config(directory):
    """prepare_server_config.py installs the volume as 65532:65532, 0700/0600."""
    import stat

    secure(directory.parent)
    fd = os.open(directory, os.O_DIRECTORY | os.O_NOFOLLOW | os.O_RDONLY)
    try:
        root = os.fstat(fd)
        require(
            root.st_uid == root.st_gid == 65532 and stat.S_IMODE(root.st_mode) == 0o700,
            "unexpected volume owner",
        )
        with os.fdopen(
            os.open("api.json", os.O_NOFOLLOW | os.O_NONBLOCK | os.O_RDONLY, dir_fd=fd), "rb"
        ) as stream:
            entry = os.fstat(stream.fileno())
            require(
                stat.S_ISREG(entry.st_mode)
                and entry.st_uid == entry.st_gid == 65532
                and stat.S_IMODE(entry.st_mode) == 0o600
                and entry.st_nlink == 1
                and entry.st_size <= 65536,
                "unexpected API config",
            )
            return json.loads(stream.read(65537), object_pairs_hook=unique)
    finally:
        os.close(fd)


def settings(main, target):
    from uuid import UUID

    # The deployed backend checks the complete target and locked DB context before serving.
    require(
        isinstance(target, dict)
        and set(target)
        == {
            "epoch",
            "kill",
            "approvalMode",
            "approvalModeVersion",
            "operation",
            "predecessor",
            "purpose",
            "documentDigest",
            "planDigest",
            "newLeaf",
        }
        and str(UUID(target["operation"])) == target["operation"]
        and target["purpose"] in ("leaf-issuance", "founding-succeed", "founding-cancel")
        and target["approvalMode"] in ("single-operator", "independent-two"),
        "invalid target",
    )
    require(main["HostConfig"]["PortBindings"] == PORT, "unexpected API binding")
    (mount,) = [m for m in main["Mounts"] if m["Destination"] == CONFIG]
    require(
        mount["Type"] == "volume" and not mount["RW"] and mount["Driver"] == "local",
        "expected the read-only configuration volume",
    )
    (network,) = main["NetworkSettings"]["Networks"]
    original = environment(main)
    require(
        original["INV_API_CONFIG"] == CONFIG + "/api.json"
        and target["epoch"] == original["INV_RECOVERY_EPOCH"],
        "API scope differs",
    )
    # Read only the public identity and paths. Never copy login or receipt secrets to the journal.
    config = deployment_config(Path(mount["Source"]))
    restricted = {k: config[k] for k in ("identity", "allowedOrigins")}
    if target["approvalMode"] == "single-operator":
        restricted["approvalLogin"] = config["approvalLogin"]
    restricted["approvalOnly"] = target
    return (
        restricted,
        network,
        mount["Name"],
        {k: original[k] for k in ("INV_RUNTIME_DSN", "INV_RECOVERY_EPOCH")},
    )


def start(target):
    before = stopped(MAIN)
    main = inspect(MAIN)
    require(main["Id"] == before[0], "API replaced")
    config, network, volume, env = settings(main, target)
    root = ROOT / "active"
    root.mkdir(exist_ok=True, mode=0o755)
    secure(root)
    root.chmod(0o755)
    target_id = dict(operation=target["operation"], purpose=target["purpose"])
    previous = read(LATEST) if os.path.lexists(LATEST) else None
    cid = None
    if previous and previous["stopped"] is not None:
        require(previous["stopped"] == stopped(NAME), "previous approval server unresolved")
        cid = previous["stopped"][0]
        intent = secrets.token_hex(16)
    elif previous:
        require(
            previous["started"] is None and previous["target"] == target and previous["main"] == before,
            "unresolved operation or target changed",
        )
        intent = previous["intent"]
        if previous["prior"] is not None:
            require(
                previous["prior"] == inspect_stopped(NAME), "recover the interrupted start with stop"
            )
            cid = previous["prior"][0]
        elif docker("container", "ls", "-aq", "--no-trunc", "--filter", "name=^/" + NAME + "$"):
            existing = inspect(NAME)
            require(
                existing["Config"]["Labels"]["sv.approval.intent"] == intent
                and inspect_stopped(NAME)[1] == "created",
                "unrecognized existing companion",
            )
            cid = existing["Id"]
    else:
        intent = secrets.token_hex(16)
        write(
            LATEST,
            dict(
                **target_id,
                target=target,
                intent=intent,
                main=before,
                prior=None,
                started=None,
                stopped=None,
            ),
        )
    if cid is None:
        cid = docker(
            "create",
            "--name",
            NAME,
            "--label",
            "sv.approval.intent=" + intent,
            "--restart=no",
            "--network",
            network,
            "--publish",
            "127.0.0.1:8080:8080",
            "--read-only",
            "--cap-drop=ALL",
            "--security-opt=no-new-privileges",
            "--env",
            "INV_RUNTIME_DSN",
            "--env",
            "INV_RECOVERY_EPOCH",
            "--env",
            "INV_API_CONFIG=" + TARGET + "/api.json",
            "--mount",
            f"type=volume,source={volume},target={CONFIG},readonly,volume-nocopy",
            "--mount",
            f"type=bind,source={root},target={TARGET},readonly",
            main["Image"],
            env=env,
        )
    child = inspect(NAME)
    child_env = environment(child)
    require(
        child["Id"] == cid
        and child["Image"] == main["Image"]
        and child["HostConfig"]["PortBindings"] == PORT
        and child["HostConfig"]["RestartPolicy"]["Name"] == "no"
        and child_env["INV_API_CONFIG"] == TARGET + "/api.json"
        and all(child_env[k] == v for k, v in env.items())
        and list(child["NetworkSettings"]["Networks"]) == [network]
        and {(m["Destination"], m.get("Name") or m["Source"], m["RW"]) for m in child["Mounts"]}
        == {(CONFIG, volume, False), (TARGET, str(root), False)},
        "companion differs",
    )
    write(root / "api.json", config, 0o444)
    prior = inspect_stopped(NAME)
    require(
        prior[0] == cid and prior[1] in ("created", "exited") and not any(prior[2:5]), "already started"
    )
    record = dict(
        **target_id, target=target, intent=intent, prior=prior, main=before, started=None, stopped=None
    )
    write(LATEST, record)
    require(stopped(MAIN) == before, "API changed")
    try:
        docker("start", cid)
        record["started"] = inspect_stopped(NAME)
        require(record["started"][0] == cid and record["started"][1] == "running", "start failed")
        write(ROOT / "observed.json", record)
        write(LATEST, record)
        for _ in range(30):
            try:
                health = docker(
                    "exec",
                    cid,
                    "curl",
                    "-fsS",
                    "--noproxy",
                    "*",
                    "--max-time",
                    "2",
                    "http://127.0.0.1:8080/healthz",
                    timeout=5,
                )
            except ValueError:
                time.sleep(1)
                continue
            require(
                json.loads(health) == {"approvalOnly": True, "status": "ok"} and stopped(MAIN) == before,
                "restricted API unavailable",
            )
            return
        raise ValueError("health timeout")
    except BaseException:
        # A failed journal write must not leave a live service behind.
        try:
            stop()
        finally:
            if inspect_stopped(NAME)[0] == cid and inspect_stopped(NAME)[3]:
                docker("stop", cid, timeout=40)
        raise


def stop():
    record = read(LATEST)
    current = inspect_stopped(NAME)
    started = record["started"]
    if started is None:
        prior = record["prior"]
        require(
            prior
            and current[0] == prior[0]
            and current[5] != prior[5]
            and current[8] == "no"
            and stopped(MAIN) == record["main"],
            "no matching new start",
        )
        if current[1] == "running" and current[3] and not current[4] and current[2] > 0:
            started = current
            record["started"] = started
            write(ROOT / "observed.json", record)
        else:
            seen = read(ROOT / "observed.json")
            require(seen["intent"] == record["intent"] and seen["prior"] == prior, "unobserved startup")
            started = seen["started"]
        require(started[1] == "running" and started[3] is True, "no live observation")
        record["started"] = started
    require(current[0] == started[0] and current[5] == started[5], "server changed")
    if current[3]:
        docker("stop", current[0], timeout=40)
    end = stopped(NAME)
    require(end[0] == started[0] and end[5] == started[5], "stop mismatch")
    stopped(MAIN)
    record = {k: record[k] for k in ("operation", "purpose", "started")}
    record["stopped"] = end
    write(ROOT / (str(end[0]) + "-" + str(end[5]).replace(":", "-") + ".json"), record)
    write(LATEST, record)


def main():
    import fcntl

    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    commands = parser.add_subparsers(required=True)
    commands.add_parser("start").add_argument("--target", type=Path, required=True)
    commands.add_parser("stop")
    args = parser.parse_args()
    try:
        require(os.geteuid() == 0, "root required")
        secure(TRUST)
        ROOT.mkdir(exist_ok=True, mode=0o700)
        fd = os.open(secure(ROOT), os.O_DIRECTORY | os.O_RDONLY)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            if hasattr(args, "target"):
                start(read(args.target))
                print("APPROVAL_ONLY_READY")
            else:
                stop()
                print("APPROVAL_ONLY_STOPPED")
        finally:
            os.close(fd)
    except Exception:
        sys.exit("APPROVAL_ONLY_BLOCKED: verify both containers and the stop record before continuing.")


if __name__ == "__main__":
    main()
