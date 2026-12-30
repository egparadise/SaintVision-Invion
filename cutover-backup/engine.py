"""Assert the complete configured Docker volume inventory, including stopped holders."""
import json
import re
import subprocess
import sys


def command(*args):
    return subprocess.check_output(args, text=True, timeout=12, stderr=subprocess.DEVNULL).strip()


def inventory(cfg):
    engine = command("docker", "info", "-f", "{{.ID}}")
    if not engine or engine != cfg["engine"] or not cfg["containers"]:
        raise ValueError("engine identity or inventory")
    volume = cfg["volume"]
    source = command("docker", "volume", "inspect", "-f", "{{.Mountpoint}}", volume)
    if not source.startswith("/"):
        raise ValueError("volume")
    ids = command("docker", "ps", "-aq", "--no-trunc").split()
    observed = {}
    for cid in ids:
        mounts = json.loads(command("docker", "inspect", "-f", "{{json .Mounts}}", cid))
        for m in mounts:
            path = m.get("Source", "").rstrip("/")
            if path and (path == source or source.startswith(path + "/") or path.startswith(source + "/")):
                if m.get("Name") != volume:
                    raise ValueError("unapproved overlapping mount")
                if not re.fullmatch("[0-9a-f]{64}", cid):
                    raise ValueError("container identity")
                facts = command("docker", "inspect", "-f",
                    "{{.State.Status}} {{.State.Pid}} {{.State.OOMKilled}} {{.State.ExitCode}} {{.HostConfig.RestartPolicy.Name}} {{.HostConfig.AutoRemove}} {{.RestartCount}} {{.State.StartedAt}}",cid).split()
                if len(facts) != 8 or facts[5] != "false":
                    raise ValueError("ambiguous state")
                observed[cid] = facts
    if set(observed) != set(cfg["containers"]):
        raise ValueError("inventory drift")
    return {"engine":engine, "containers":observed}


if __name__ == "__main__":
    try:
        with open(sys.argv[1]) as config:
            print(json.dumps(inventory(json.load(config))))
    except Exception:
        sys.exit("DOCKER_INVENTORY_UNVERIFIED")

