"""Disposable stand-ins for docker, ss, curl, pgrep, timeout, free, df and sleep.

The PC3 cutover programs are replayed against a JSON state file instead of a host. Every
call is appended to ``calls.log`` beside the state, so a test can assert what the program
would have done. Nothing here opens a socket or reaches a Docker engine.

``/readyz`` follows the deployed ``ready()`` order (``inv/app.py:353-364`` at 96afd799):
the trust bundle is checked first with the real ``inv.identity.AccessTokens._keys()``,
and only then the database, modelled as "the serving container runs and 127.0.0.1:15461
listens".
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import sys
from pathlib import Path

STATE = Path(os.environ["FAKEOPS_STATE"])
SERVING_PORT = "127.0.0.1:15461"


def load() -> dict:
    return json.loads(STATE.read_text(encoding="utf-8"))


def save(state: dict) -> None:
    STATE.write_text(json.dumps(state, indent=1, sort_keys=True), encoding="utf-8")


def log(tool: str, argv: list[str]) -> None:
    with (STATE.parent / "calls.log").open("a", encoding="utf-8") as handle:
        handle.write(json.dumps([tool, *argv]) + "\n")


def mounts(argv: list[str]) -> dict[str, str]:
    """-v SOURCE:DEST[:ro] -> {DEST: SOURCE}"""
    found = {}
    for flag, value in zip(argv, argv[1:]):
        if flag == "-v":
            source, dest = value.split(":")[:2]
            found[dest] = source
    return found


def option(argv: list[str], name: str) -> str | None:
    for flag, value in zip(argv, argv[1:]):
        if flag == name:
            return value
    return None


def controldata(volume: dict) -> str:
    return (
        f"pg_control version number:            1300\n"
        f"Catalog version number:               202307071\n"
        f"Database system identifier:           {volume['sysid']}\n"
        f"Database cluster state:               {volume['state']}\n"
        f"Latest checkpoint location:           {volume['checkpoint']}\n"
        f"Latest checkpoint's TimeLineID:       1\n"
    )


def serving_running(state: dict) -> bool:
    container = state["containers"].get(state["servingName"])
    return bool(container and container["status"] == "running")


def readyz(state: dict) -> tuple[int, str]:
    sys.path.insert(0, state["controlPlaneSrc"])
    from inv.identity import AccessTokens  # the deployed verifier, unmodified

    identity = state["identity"]
    try:
        AccessTokens(
            tenant_id=identity["tenant"],
            issuer=identity["issuer"],
            audience=identity["audience"],
            client_ids=identity["clients"],
            jwks_file=state["bundlePath"],
        )._keys()
    except ValueError as error:
        return 503, json.dumps({"code": "SYS-0001", "detail": type(error).__name__})
    if not (serving_running(state) and SERVING_PORT in state["listeners"]):
        return 503, json.dumps({"code": "SYS-0001", "detail": "OperationalError"})
    return 200, json.dumps({"status": "ready"})


def find(containers: dict, ref: str) -> tuple[str | None, dict | None]:
    """A container by name or by (a prefix of at least 12 characters of) its ID."""
    if ref in containers:
        return ref, containers[ref]
    for name, box in containers.items():
        if len(ref) >= 12 and str(box.get("id", "")).startswith(ref):
            return name, box
    return None, None


def label_of(fmt: str) -> str | None:
    match = re.search(r'index \.(?:Config\.)?Labels "([^"]+)"', fmt)
    return match.group(1) if match else None


def docker(argv: list[str]) -> int:
    state = load()
    try:
        return _docker(state, argv)
    finally:
        save(state)


def _docker(state: dict, argv: list[str]) -> int:
    cmd, rest = argv[0], argv[1:]
    images, volumes, containers = state["images"], state["volumes"], state["containers"]
    if cmd == "info":
        print("/var/lib/docker")
        return 0
    if cmd == "image":
        image = rest[-1]
        if image not in images:
            print(f"Error: No such image: {image}", file=sys.stderr)
            return 1
        fmt = option(rest, "--format") or ""
        print(
            images[image]
            if fmt == "{{.Id}}"
            else f'repoDigests=["{image}"] created=2026-08-13T19:18:09Z os=linux/amd64'
        )
        return 0
    if cmd == "volume":
        sub, args = rest[0], rest[1:]
        if sub == "ls":
            print("\n".join(volumes))
            return 0
        if sub == "create":
            name = args[-1]
            labels = dict(v.split("=", 1) for f, v in zip(args, args[1:]) if f == "--label")
            volumes.setdefault(
                name,
                {
                    "files": 0,
                    "manifest": None,
                    "sysid": None,
                    "state": None,
                    "checkpoint": None,
                    "labels": labels,
                },
            )
            print(name)
            return 0
        if sub == "inspect":
            fmt = option(args, "--format")
            names = [a for a in args if a != "--format" and a != fmt]
            missing = [n for n in names if n not in volumes]
            for name in names:
                if name not in volumes or not fmt:
                    continue
                if fmt.startswith("kept"):
                    print(f"kept {name}")
                elif label_of(fmt):
                    print(volumes[name]["labels"].get(label_of(fmt), ""))
                else:
                    print(
                        f"{name} labels={json.dumps(volumes[name]['labels'])} created=2026-11-19T00:00:00Z"
                    )
            if missing:
                print(f"Error: No such volume: {missing[0]}", file=sys.stderr)
                return 1
            return 0
    if cmd == "inspect":
        fmt = option(rest, "--format") or ""
        names = [a for a in rest if a not in ("--format", fmt)]
        for ref in names:
            name, box = find(containers, ref)
            if box is None:
                print(f"Error: No such object: {ref}", file=sys.stderr)
                return 1
            if label_of(fmt):
                print(box.get("labels", {}).get(label_of(fmt), ""))
            elif fmt == "{{.Id}}":
                print(box["id"])
            elif fmt == "{{.State.Status}}":
                print(box["status"])
            elif fmt == "{{.Image}}":
                print(box["image"])
            elif fmt.startswith("{{range .Mounts}}{{.Name}}"):
                print("".join(f"{m} " for m in box["mounts"]))
            else:
                print(
                    f"/{name} {box['id']} {box['status']} started={box['started']} restarts={box['restarts']}"
                    f" mounts={' '.join(box['mounts'])} ports={json.dumps(box.get('ports', {}))}"
                )
        return 0
    if cmd == "ps":
        flt = option(rest, "--filter")
        listing = (
            containers.items()
            if "-a" in rest
            else [(n, c) for n, c in containers.items() if c["status"] == "running"]
        )
        for name, box in listing:
            if flt and flt.startswith("volume=") and flt[7:] not in box["mounts"]:
                continue
            if flt and flt.startswith("name=") and not re.search(flt[5:], "/" + name):
                continue
            if flt and flt.startswith("label="):
                key, _, value = flt[6:].partition("=")
                if box.get("labels", {}).get(key) != value:
                    continue
            fmt = option(rest, "--format") or "{{.Names}}"
            if fmt == "{{.ID}}":
                print(box["id"])
                continue
            ports = "127.0.0.1:15461->5432/tcp" if box.get("ports") else ""
            print(
                name
                if fmt == "{{.Names}}"
                else f"{name} {ports}".rstrip() if "Ports" in fmt else f"{name} {box['status']}"
            )
        return 0
    if cmd == "run":
        return _run(state, rest)
    if cmd == "exec":
        args = [a for a in rest if a != "-i"]
        name, tool = args[0], args[1]
        _, box = find(containers, name)
        if box is None or box["status"] != "running":
            return 1
        if tool == "pg_isready":
            box["readyPolls"] = box.get("readyPolls", 0) + 1
            ok = box["readyPolls"] > state["pgReadyAfterPolls"]
            if "-q" not in args:
                print("127.0.0.1:5432 - " + ("accepting connections" if ok else "no response"))
            return 0 if ok else 2
        if tool == "psql":
            sys.stdin.read()
            volume = volumes[box["mounts"][0]]
            if state["psqlExit"] != 0:
                print("psql: error: connection to server failed", file=sys.stderr)
                return state["psqlExit"]
            print(
                f"ctx|on|off|160015|f|{state.get('psqlSysid', volume['sysid'])}|{state['db']}|0/25747D00"
            )
            for version in state.get("alembicRows", ["0042"]):
                print(f"alembic|{version}")
            for epoch in state.get("epochRows", [state["epoch"]]):
                print(f"epoch|t|{epoch}")
            for tenant in state.get("tenantRows", [state["identity"]["tenant"]]):
                print(f"inv_tenant|{tenant}")
            print("ctx_end|on")
            return 0
    if cmd == "stop":
        _, box = find(containers, rest[-1])
        if box is None:
            return 1
        box["status"] = "exited"
        if box.get("ports"):
            state["listeners"] = [l for l in state["listeners"] if l != SERVING_PORT]
        volume = volumes[box["mounts"][0]]
        volume["state"], volume["checkpoint"] = "shut down", "0/25747C20"
        return 0
    if cmd == "rm":
        name, box = find(containers, rest[-1])
        if box is None or box.get("status") == "running":
            return 1
        containers.pop(name)
        return 0
    if cmd == "logs":
        print("LOG:  database system is ready to accept connections")
        return 0
    print(f"fakeops: unsupported docker {argv}", file=sys.stderr)
    return 99


def _run(state: dict, rest: list[str]) -> int:
    volumes, containers = state["volumes"], state["containers"]
    vols = mounts(rest)
    entry = option(rest, "--entrypoint")
    if "--network" in rest and option(rest, "--network") != "none":
        print("fakeops: helper must run with --network none", file=sys.stderr)
        return 98
    if "-d" in rest:  # the serving container
        name = option(rest, "--name")
        if name in containers:
            return 125
        volume = vols["/var/lib/postgresql/data"]
        labels = dict(v.split("=", 1) for f, v in zip(rest, rest[1:]) if f == "--label")
        containers[name] = {
            "id": hashlib.sha256((name + json.dumps(labels, sort_keys=True)).encode()).hexdigest(),
            "labels": labels,
            "status": "running",
            "image": state["images"][rest[-1]],
            "mounts": [volume],
            "started": "2026-12-04T00:00:00Z",
            "restarts": 0,
            "ports": {"5432/tcp": [{"HostIp": "127.0.0.1", "HostPort": "15461"}]},
        }
        if state.get("bindFails"):
            containers[name]["status"] = "exited"
            return 125
        state["listeners"].append(SERVING_PORT)
        v = volumes[volume]
        v["state"], v["manifest"] = (
            "in production",
            hashlib.sha256(("diverged" + str(v["manifest"])).encode()).hexdigest(),
        )
        print(containers[name]["id"])
        return 0
    if entry == "du":
        print("98\t/v")
        return 0
    if entry == "postgres":
        print("postgres (PostgreSQL) 16.15")
        return 0
    if entry == "pg_controldata":
        print(controldata(volumes[vols["/v"]]), end="")
        return 0
    script = rest[rest.index("-c") + 1] if "-c" in rest else ""
    if "sha256sum" in script:
        v = volumes[vols["/v"]]
        print(
            f"{v['manifest']} {v['files']}"
            if v["files"]
            else "e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855 0"
        )
        return 0
    if "find /d -mindepth 1" in script:
        print(volumes[vols["/d"]]["files"])
        return 0
    if "cp -a /b/. /d/" in script:
        source, dest = volumes[vols["/b"]], volumes[vols["/d"]]
        for key in ("files", "manifest", "sysid", "state", "checkpoint"):
            dest[key] = source[key]
        return 0
    if "PG_VERSION" in script:
        print("16\n70:70 755 /d\n70:70 700 /d/pgdata\npgdata\nno-postmaster-pid\nhba-rules=6")
        return 0
    if "pg_hba.conf" in script:
        print(
            "local all all trust\nhost all all 127.0.0.1/32 trust\nhost all all all scram-sha-256"
        )
        return 0
    print(f"fakeops: unsupported docker run {rest}", file=sys.stderr)
    return 99


def ss(argv: list[str]) -> int:
    state = load()
    match = re.search(r":(\d+)", " ".join(argv[1:]))
    port = f":{match.group(1)}" if match else None
    for listener in state["listeners"]:
        if port is None or listener.endswith(port):
            print(f"LISTEN 0 244 {listener} 0.0.0.0:*")
    return 0


def curl(argv: list[str]) -> int:
    state = load()
    url = argv[-1]
    out, fmt = option(argv, "-o"), option(argv, "-w") or ""
    if url.endswith("/readyz"):
        code, body = readyz(state)
    elif url.endswith("/healthz"):
        code, body = 200, '{"status":"ok"}'
    else:
        code, body = 000, ""
    if out and out != "/dev/null":
        Path(out).write_text(body, encoding="utf-8")
    elif not out:
        sys.stdout.write(body)
    sys.stdout.write(fmt.replace("%{http_code}", f"{code:03d}").replace("\\n", "\n"))
    return 0


def timeout(argv: list[str]) -> int:
    script = argv[-1]
    if "/dev/tcp/127.0.0.1/15461" in script:
        return 0 if SERVING_PORT in load()["listeners"] else 1
    print(f"fakeops: unsupported timeout {argv}", file=sys.stderr)
    return 99


def pgrep(argv: list[str]) -> int:
    return 1  # no host postgres process


def main() -> int:
    tool, argv = sys.argv[1], sys.argv[2:]
    log(tool, argv)
    if tool == "free":
        print("               total        used        free      shared  buff/cache   available")
        print("Mem:          15199        4455        1200          10        9544       10744")
        return 0
    if tool == "clock":
        print(int(load()["clock"]))
        return 0
    if tool == "df":
        print("195155M 238221M /")
        return 0
    if tool == "sleep":  # simulated time: the C3 poll window passes without waiting
        state = load()
        state["clock"] += float(argv[0])
        save(state)
        return 0
    return {"docker": docker, "ss": ss, "curl": curl, "timeout": timeout, "pgrep": pgrep}[tool](
        argv
    )


if __name__ == "__main__":
    raise SystemExit(main())
