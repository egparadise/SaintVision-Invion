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


def verified_target(conn, previous, raw, trust):
    """Resolve the sole interrupted founding without locking or changing a DB row."""
    from uuid import UUID
    from node_authority import SINGLE, PURPOSES, identity
    from node_founding_approval import parse, canonical, plan_operation, read_approval, check_policies
    from node_founding_status import inspect as verify_status
    from node_founding_legacy import snapshot, pins
    from node_overlap_authorization import utc
    from node_transition_approval import digest

    report = verify_status(conn, previous, "switched", trust)
    require(report["ok"], "inconsistent founding")
    doc = parse(raw)
    purpose = PURPOSES[doc["purpose"]]
    tenant, operation, checksum, _ = identity(doc, raw, purpose)
    require(
        purpose in ("leaf-issuance", "founding-succeed")
        and UUID(operation).version == 4
        and doc["approvalMode"] == SINGLE
        and doc["approvalModeVersion"] > 0,
        "wrong target",
    )
    ((recorded, phase),) = conn.execute("""
        SELECT f.approval,o.phase FROM sv_transition.fleet_foundings f
        JOIN sv_transition.operations o USING(operation,scope)
        WHERE o.phase IN ('prepared','switched') LIMIT 2""").fetchall()
    require(bytes(recorded) == previous, "different active operation")
    old = parse(previous)
    require(
        phase == "switched"
        and old["operation"] != operation
        and all(old[k] == doc[k] for k in ("tenant", "epoch", "caDigest", "signerSpki")),
        "wrong previous scope",
    )
    predecessor = dict(
        operation=old["operation"],
        digest=digest(previous),
        phase=phase,
        checkpoint=digest(canonical(pins(snapshot(conn, tenant)))),
    )
    now = db_time(conn)
    owner = plan_operation(conn, old)
    home = trust / "founding" / owner
    old_plan = secure(home / "plan.json").read_bytes()
    require(digest(old_plan) == old["planDigest"], "prior plan changed")
    prior = parse(old_plan)
    end = min(utc(old["expires"]), utc(prior["expires"]))
    if end > now and prior["approvalMode"] == SINGLE:
        from node_issuance_authority import verify_issuance

        proof = secure(home / "plan-signatures.json").read_bytes()
        verify_issuance(prior, old_plan, proof, trust)
        end = min(end, utc(parse(proof)["receipt"]["expires"]))
    require(end <= now < utc(doc["expires"]), "expiration not established")
    require(
        conn.execute(
            "SELECT 1 FROM sv_transition.operations WHERE operation=%s", (operation,)
        ).fetchone()
        is None,
        "operation already used",
    )
    require(
        set(doc["members"]) == set(old["members"])
        and all(
            all(doc["members"][slot][k] == member[k] for k in ("id", "endpoint", "spki"))
            for slot, member in old["members"].items()
        ),
        "member changed",
    )
    if purpose == "leaf-issuance":
        from founding_prepare import gate

        gate.document(raw, gate.FIELDS)
        directory = gate.directory(trust, operation)
        require(gate.read(directory / "plan.json") == raw, "plan not installed")
        retired = gate._history(directory, doc)
        forbidden = gate.pins(doc["forbiddenSpki"])
        require(
            retired == {row["id"] for row in old["legacy"]}
            and forbidden
            and doc["control"]["spki"] == old["controlSpki"]
            and gate._reservations(doc, retired).isdisjoint(forbidden),
            "invalid reservations",
        )
        gate.renewal_times(doc, now)
        plan_digest = checksum
    else:
        require(
            doc["predecessor"] == predecessor
            and doc["kill"] == old["kill"]
            and all(
                old[k] == doc[k]
                for k in ("legacy", "controlSpki", "serverIP", "searchDigest", "provenanceDigest")
            )
            and old["controlCertificate"] != doc["controlCertificate"]
            and all(
                doc["members"][slot]["layout"] == member["layout"]
                and doc["members"][slot]["leaf"] != member["leaf"]
                for slot, member in old["members"].items()
            ),
            "successor differs",
        )
        read_approval(raw, b"{}", trust, now, conn=conn)
        check_policies(
            doc,
            trust,
            {old["members"][row["slot"]]["id"]: row["channelVersion"] for row in report["nodes"]},
        )
        plan_digest = doc["planDigest"]
    require(
        plan_digest != old["planDigest"] and db_time(conn) < utc(doc["expires"]), "new plan required"
    )
    # The server rechecks the current gate and mode with row locks at startup and
    # on each request. Such locks are deliberately unavailable to this snapshot.
    return dict(
        epoch=doc["epoch"],
        kill=old["kill"],
        approvalMode=SINGLE,
        approvalModeVersion=doc["approvalModeVersion"],
        operation=operation,
        predecessor=predecessor,
        purpose=purpose,
        documentDigest=checksum,
        planDigest=plan_digest,
        newLeaf=True,
    )


def db_time(conn):
    return conn.execute("SELECT clock_timestamp()").fetchone()[0]


def make_target(approval, document, dsn_file, out):
    import psycopg

    dsn = secure(dsn_file)
    require(dsn.is_file() and not dsn.stat().st_mode & 0o077, "private DSN")
    settings = dsn.read_text("utf-8").strip()
    require(settings and len(settings.splitlines()) == 1, "one operator connection required")
    secure(out.parent)
    previous = secure(approval).read_bytes()
    raw = secure(document).read_bytes()
    with psycopg.connect(settings, connect_timeout=5) as conn:
        value = verified_target(conn, previous, raw, TRUST)
    require(
        secure(approval).read_bytes() == previous and secure(document).read_bytes() == raw,
        "document changed",
    )
    with tempfile.TemporaryDirectory(dir=out.parent) as tmp:
        staged = Path(tmp) / "target"
        write(staged, value)
        os.link(staged, out)
    fd = os.open(out.parent, os.O_DIRECTORY | os.O_RDONLY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)
    print(
        "APPROVAL_TARGET_READY",
        value["purpose"],
        value["operation"][:8],
        value["documentDigest"][:12],
        "switched",
        value["predecessor"]["operation"][:8],
        value["predecessor"]["checkpoint"][:12],
        value["approvalMode"],
        value["approvalModeVersion"],
    )


def main():
    import fcntl

    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    commands = parser.add_subparsers(required=True)
    commands.add_parser("start").add_argument("--target", type=Path, required=True)
    commands.add_parser("stop")
    target = commands.add_parser("target", allow_abbrev=False)
    for flag in ("--approval", "--document", "--dsn-file", "--out"):
        target.add_argument(flag, required=True, type=Path)
    args = parser.parse_args()
    if hasattr(args, "document"):
        try:
            require(os.geteuid() == 0, "root required")
            make_target(args.approval, args.document, args.dsn_file, args.out)
        except Exception:
            sys.exit(
                "APPROVAL_TARGET_BLOCKED: check the unique switched operation, expiration, document and new output path."
            )
        return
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
