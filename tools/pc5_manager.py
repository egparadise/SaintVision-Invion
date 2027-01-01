"""Start a fixed PC5 manager by image ID. Never select a default remote Docker context."""
import os
from pathlib import Path
import re
import subprocess
import sys
import time

from node_transition_approval import HEX, NODE, require

VOLUME = "sv-pc5-fixed"
BASE = "/var/lib/docker/volumes/" + VOLUME + "/_data"
SOCKET = "/var/run/docker.sock"
PREFIX = "/opt/saintvision/"
MANUAL = PREFIX + "manual"
NOTICE = "PC5 automatic return disabled (restart=no). After restart: python tools/pc5_manager.py start"


def engine():
    if os.name == "nt":
        exe = Path(os.environ["ProgramFiles"]) / "Docker/Docker/resources/bin/docker.exe"
        return [str(exe), "--host=npipe:////./pipe/dockerDesktopLinuxEngine"]
    return ["/usr/bin/docker", "--host=unix://" + SOCKET]


def inspect_volume(cmd):
    from renewal_relay import decode
    result = subprocess.run([*cmd, "volume", "inspect", VOLUME], capture_output=True, check=True, timeout=10)
    volume, = decode(result.stdout)
    require(volume["Name"] == VOLUME and volume["Driver"] == "local" and volume["Scope"] == "local"
            and volume["Mountpoint"] == BASE and volume["Options"] in (None, {}), "unexpected Docker volume")


def manager(cfg, *, setup=False, source=None):
    image = cfg["managerImage"]
    require(re.fullmatch(r"sha256:[0-9a-f]{64}", image), "pinned manager image ID required")
    cmd = engine()
    inspect_volume(cmd)
    cmd += ["run", "--rm", "-i", "--pull=never", "--network=none", "--read-only", "--user=0:0",
            "--security-opt=no-new-privileges", "--cap-drop=ALL", "--cap-add=CHOWN",
            "--cap-add=DAC_OVERRIDE", "--cap-add=FOWNER", "--pids-limit=96", "--memory=384m",
            "--tmpfs=/tmp:rw,noexec,nosuid,nodev,size=64m",
            "--mount", f"type=volume,source={VOLUME},target={BASE},volume-nocopy"]
    if source is not None:
        round_input = (source.name in ("inspect-install", "install", "finalize")
                       and HEX.fullmatch(source.parent.name) and source.parent.parent.name == "renewal-node5")
        require(setup and (round_input or source.name in ("node5", "operator-node5", "backup-node5")) and not any(c in str(source) for c in ',\r\n"'),
                "fixed offline input only")
        cmd = [v for v in cmd if not v.startswith(("--cap-add=", "--cap-drop="))]
        cmd.extend("--cap-drop=" + cap for cap in ("AUDIT_WRITE", "FSETID", "KILL", "MKNOD",
                   "NET_BIND_SERVICE", "NET_RAW", "SETFCAP", "SETGID", "SETPCAP", "SETUID", "SYS_CHROOT"))
        cmd += ["--mount", f"type=bind,source={source},target=/input-node5,readonly"]
    if not setup:
        cmd += ["--mount", f"type=volume,source={VOLUME},target=/etc/saintvision,volume-subpath=etc,volume-nocopy",
                "--mount", f"type=bind,src={SOCKET},dst={SOCKET}"]
    return [*cmd, image]


def clock(site):
    from renewal_relay import ssh
    args = [*ssh(site)[:-3], "/usr/bin/date", "+%s%N"]
    before = time.monotonic()
    raw = subprocess.run(args, stdin=subprocess.DEVNULL, capture_output=True, timeout=4, check=True).stdout
    require(re.fullmatch(rb"[0-9]{19}\n", raw) and time.monotonic() - before < 4, "PC3 time unavailable")
    return raw


def manual(cfg, action):
    from renewal_relay import line
    node, generation, previous = cfg["nodes"]["node5"], cfg["generation"], cfg["previous"]
    require(NODE.fullmatch(node) and type(generation) is int and generation > 0
            and (previous is None or HEX.fullmatch(previous)), "approved PC5 binding required")
    cmd = [*manager(cfg), MANUAL, action, node, str(generation), "--founding-without-predecessor" if previous is None else previous]
    child = subprocess.Popen(cmd, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
    try:
        require(line(child.stdout, 30) == b"clock", "preflight refused")
        child.stdin.write(clock(cfg["hosts"]["node3"]))
        child.stdin.close()
        state = line(child.stdout, 100)
        if action == "capture":
            from founding_observation_report import validate_boundary
            from renewal_relay import decode
            row = decode(state)
            validate_boundary(row)
            require(row["node"] == node and child.wait(timeout=10) == 0, "unconfirmed capture")
            print(state.decode("ascii"))
            return
        require(state in (b"running", b"exited") and child.wait(timeout=10) == 0, "unconfirmed state")
        print("PC5", state.decode())
    finally:
        if child.poll() is None:
            child.kill()
        child.wait()
        child.stdin.close()
        child.stdout.close()


def import_node(cfg, home, args):
    import argparse
    from renewal_relay import protected
    from pc5_material import inputs, check
    parser = argparse.ArgumentParser()
    for key in ("sha256", "image", "cpu-image", "profile", "executable"):
        parser.add_argument("--" + key, required=True)
    parser.add_argument("--limits-sha256", default="-")
    opts = parser.parse_args(args)
    source = home / "node5"
    values = [cfg["nodes"]["node5"], opts.sha256, opts.image, opts.cpu_image,
              opts.profile, opts.executable, opts.limits_sha256]
    require(cfg["previous"] is None, "founding only")
    check(inputs(source, opts.limits_sha256, protected), *values)
    subprocess.run([*manager(cfg, setup=True, source=source), PREFIX + "import-node5", *values],
                   stdin=subprocess.DEVNULL, capture_output=True, timeout=60, check=True)
    print("PC5 material verified. Original key retained in protected node5 folder.")


def main():
    from renewal_relay import protected, decode
    print(NOTICE, file=sys.stderr, flush=True)
    action, *args = sys.argv[1:]
    home = Path.home() / "SaintVisionIssuance" if os.name == "nt" else Path("/etc/saintvision")
    cfg = decode(protected(home / "relay.json").read_bytes())
    if action == "renew":
        from pc5_renewal import run
        return run(cfg, home, args)
    if action in ("trust-operator", "backup-setup"):
        from pc5_material import provision
        return provision(cfg, home, action, args)
    if action == "import-node5":
        return import_node(cfg, home, args)
    require(not args or action == "worker", "unexpected arguments")
    if action in ("worker", "create", "create-founding", "initial"):
        subprocess.run([*manager(cfg), PREFIX + action, *args], stdin=subprocess.DEVNULL, check=True)
    elif action == "prepare":
        subprocess.run([*manager(cfg, setup=True), PREFIX + "prepare"], stdin=subprocess.DEVNULL,
                       timeout=30, check=True)
    else:
        require(action in ("status", "start", "capture"), "unknown operation")
        manual(cfg, action)


if __name__ == "__main__":
    try:
        main()
    except Exception as exc:
        import traceback
        for frame in traceback.extract_tb(exc.__traceback__):
            print(Path(frame.filename).name,frame.lineno,file=sys.stderr)
        for line in (getattr(exc,"stderr",None) or b"").decode(errors="ignore").splitlines():
            if re.fullmatch(r"[a-z_0-9]+\.py [0-9]+|PC5 refused [a-zA-Z]+",line):
                print(line,file=sys.stderr)
        print("PC5 unconfirmed. Check Docker Desktop, clock, signed binding and blocks.",
              type(exc).__name__, file=sys.stderr)
        sys.exit(1)
