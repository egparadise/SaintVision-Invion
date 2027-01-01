"""Verify a retained founding snapshot in one disposable, networkless namespace."""
import argparse
import base64
import hashlib
import json
import os
from pathlib import Path
import re
import signal
import socket
import subprocess
import sys
import tempfile
import time

sys.path.insert(0, str(Path(__file__).resolve().parent))
from pc4_restore import Owned, check_copy, docker, private, require, serve


class Founding(Owned):
    def __init__(self, tool, image):
        super().__init__("sv-independent-restore-")
        self.tool = tool
        self.image = image
        self.alias = None
        self.confirmed = False

    def request(self, request):
        a, password = request
        require(type(a) is list and all(type(x) is str for x in a), "invalid request")
        if a == ["image", "inspect", "--format", "{{.Id}}", self.image]:
            return docker(*a)
        if self.alias is None:
            require(len(a) > 3 and re.fullmatch("sv-independent-restore-[a-f0-9]{32}", a[3]), "name")
            name = a[3]
            limits = ["--memory", "768m", "--cpus", "1", "--pids-limit", "256", "--tmpfs",
                      "/var/lib/postgresql/data:rw,size=536870912"]
            label = ["--label", "ai.saintvision.restore=" + name]
            env = ["--env", "POSTGRES_PASSWORD", "--env", "POSTGRES_DB=restore_snapshot"]
            require(a == ["run", "-d", "--name", name, *label, *limits, "--publish",
                          "127.0.0.1::5432", *env, self.image] and re.fullmatch("[a-zA-Z0-9_-]{43}", password),
                    "unexpected launch")
            require(self.tool.inspect()["HostConfig"]["NetworkMode"] == "none", "tool network")
            # Share only the networkless verifier's loopback. Never publish a port.
            self.create([*label, *limits, *env, self.image, "-c", "listen_addresses=127.0.0.1"],
                        peer=self.tool.cid, password=password)
            self.alias = name
            docker("start", self.cid)
            return self.cid.encode()
        if a == ["inspect", "--format", "{{json .NetworkSettings.Ports}}", self.alias]:
            info = self.inspect()
            require(not info["HostConfig"]["PortBindings"] and not info["NetworkSettings"]["Ports"]
                    and info["HostConfig"]["NetworkMode"] == "container:" + self.tool.cid, "network")
            deadline = time.monotonic() + 20
            while time.monotonic() < deadline:
                pid = subprocess.check_output(["docker", "exec", self.cid, "cat", "/proc/1/comm"],
                                              stdin=subprocess.DEVNULL, timeout=max(.01, deadline - time.monotonic()))
                if pid.strip() == b"postgres":
                    # Classify readiness inside the container. Docker failures never become retries.
                    reply = subprocess.check_output(
                        ["docker", "exec", self.cid, "sh", "-ec",
                         """pg_isready -q -t 1 -U postgres || {
                            case $? in 1|2) echo starting; exit 0;; *) exit 3;; esac
                         }
                         exec psql -XwAt -U postgres -c "SELECT current_setting('listen_addresses'),current_setting('port')" """],
                        stdin=subprocess.DEVNULL, timeout=max(.01, deadline - time.monotonic())).strip()
                    if reply != b"starting":
                        require(reply == b"127.0.0.1|5432", "loopback")
                        return reply
                time.sleep(.2)
            raise ValueError("database not ready")
        if a == ["inspect", "--format", '{{index .Config.Labels "ai.saintvision.restore"}}', self.alias]:
            if self.removed:
                result = subprocess.run(["docker", "inspect", "--format", "{{.Id}}", self.name],
                                        capture_output=True, timeout=30)
                require(result.returncode != 0 and b"no such object" in result.stderr.lower(),
                        "target still present or unknown")
                self.confirmed = True
                return b"ABSENT:" + result.stderr
            return self.inspect()["Config"]["Labels"]["ai.saintvision.restore"].encode()
        if a == ["rm", "-f", self.alias] and not self.removed:
            return self.remove()
        raise ValueError("unsupported founding operation")


def verify(args, home):
    check_copy(args.copy, args.pin)
    private(args.out.parent)
    require(not os.path.lexists(args.out) and re.fullmatch(r"/(?:root|srv)(?:/[A-Za-z0-9_][A-Za-z0-9._-]*)+",
                                                         args.original), "output or original path")
    raw = (args.copy / "snapshot.dump").read_bytes()
    require(0 < len(raw) <= 256 << 20 and hashlib.sha256(raw).hexdigest() == args.archive, "archive")
    for image in (args.tools, args.postgres):
        require(re.fullmatch("sha256:[0-9a-f]{64}", image)
                and docker("image", "inspect", "-f", "{{.Id}}", image).decode().strip() == image, "image")
    tool = Owned("pc4-verify-")
    db = Founding(tool, args.postgres)
    print("temporary objects", tool.name, db.name, file=sys.stderr, flush=True)
    with socket.socket(socket.AF_UNIX) as listener, tempfile.TemporaryFile() as out:
        listener.bind(str(home / "control"))
        listener.listen(1)
        listener.settimeout(.25)
        try:
            tool.create(["--user", "0:0", "--read-only", "--cap-drop=ALL", "--cap-add=DAC_OVERRIDE",
                         "--security-opt=no-new-privileges", "--tmpfs", "/tmp:rw,noexec,nosuid,nodev,mode=1777",
                         "--tmpfs", "/var/lib/postgresql/data:rw,noexec,nosuid,nodev",
                         "--tmpfs", "/" + args.original.split("/")[1] + ":rw,noexec,nosuid,nodev,mode=0700",
                         "--tmpfs", "/proof:rw,noexec,nosuid,nodev,mode=0700",
                         "--mount", f"type=bind,src={home},dst=/run/verify,readonly",
                         "--mount", f"type=bind,src={args.copy},dst=/copy,readonly",
                         "--entrypoint", "/opt/verify/bin/python", args.tools,
                         "/app/tools/pc4_founding_inner.py", args.original, args.pin, args.archive, args.postgres])
            with subprocess.Popen(["docker", "start", "-a", tool.cid], stdin=subprocess.DEVNULL, stdout=out) as proc:
                try:
                    serve(listener, db, proc)
                finally:
                    if proc.poll() is None:
                        proc.kill()
            require(proc.returncode == 0 and db.confirmed and tool.inspect()["State"]["ExitCode"] == 0,
                    "verification not confirmed")
            out.seek(0)
            payload = json.load(out)
        finally:
            try:
                db.clean()
            finally:
                tool.clean()
    check_copy(args.copy, args.pin)
    require((args.copy / "snapshot.dump").read_bytes() == raw, "source changed")
    result, witness = [base64.b64decode(payload[n], validate=True) for n in ("result.json", "witness.json")]
    require(json.loads(witness) == dict(backup=args.original, manifest=args.pin, archive=args.archive,
                                        result=hashlib.sha256(result).hexdigest()), "witness")
    args.out.mkdir(mode=0o700)
    for name, data in (("result.json", result), ("witness.json", witness)):
        with (args.out / name).open("xb") as stream:
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
    print("verified_restore OK, target and verifier removed")


def main():
    parser = argparse.ArgumentParser()
    for name in ("tools", "postgres", "original", "pin", "archive"):
        parser.add_argument("--" + name, required=True)
    for name in ("copy", "out"):
        parser.add_argument("--" + name, required=True, type=Path)
    args = parser.parse_args()
    require(os.getuid() != 0 and not os.environ.get("DOCKER_HOST") and not os.environ.get("DOCKER_CONTEXT")
            and docker("context", "show").strip() == b"default", "local non-root Docker required")
    os.umask(0o077)
    signal.signal(signal.SIGTERM, lambda *_: sys.exit(143))
    with tempfile.TemporaryDirectory(prefix="pc4-verify-", dir="/tmp") as tmp:
        verify(args, Path(tmp))


if __name__ == "__main__":
    main()
