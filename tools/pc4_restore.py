"""Host launcher for a single isolated PC4 verification. Python standard library only."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import signal
import socket
import stat
import subprocess
import sys
import tempfile
import time
import uuid


def require(ok, reason):
    if not ok:
        raise ValueError(reason)


def docker(*args):
    return subprocess.check_output(["docker", *args], stdin=subprocess.DEVNULL, timeout=90)


def containers(name):
    return docker("ps", "-aq", "--no-trunc", "--filter", "name=^/" + name + "$").strip()


def volumes(name):
    return docker("volume", "ls", "-q", "--filter", "name=^" + name + "$").strip()


class Target:
    """The peer cannot supply a host path, executable, image, mount or Docker option."""

    def __init__(self, home, image):
        self.image = image
        self.socket = home / "pg"
        self.socket.mkdir()
        self.socket.chmod(0o777)  # enclosed by the host's private 0700 directory
        self.name = "pc3-restore-" + uuid.uuid4().hex
        self.alias = self.cid = None
        self.removed = self.dropped = False

    def request(self, a):
        require(type(a) is list and a and all(type(x) is str for x in a), "request")
        if self.alias is None:
            require(len(a) == 17 and re.fullmatch("pc3-restore-[0-9a-f]{32}", a[4]), "target name")
            alias = a[4]
            head = ["run", "--pull=never", "--network=none", "--name"]
            tail = ["-e", "POSTGRES_HOST_AUTH_METHOD=trust", self.image, "-c", "listen_addresses=",
                    "-c", "unix_socket_directories=/var/run/postgresql,/socket"]
            require(a == head + [alias, "--mount", "type=bind,src=/run/pg,dst=/socket", "-d",
                                  "--mount", f"type=volume,src={alias},dst=/var/lib/postgresql/data"] + tail,
                    "target launch")
            require(not containers(self.name) and not volumes(self.name), "target collision")
            self.alias = alias
            self.cid = docker(*head, self.name, "--mount", f"type=bind,src={self.socket},dst=/socket",
                              "-d", "--mount", f"type=volume,src={self.name},dst=/var/lib/postgresql/data",
                              *tail).decode().strip()
            require(re.fullmatch("[0-9a-f]{64}", self.cid), "container identity")
            return self.cid.encode()
        if self.cid and not self.removed:
            if a == ["inspect", "-f", "{{.HostConfig.NetworkMode}}", self.cid]:
                return docker("inspect", "-f", "{{.HostConfig.NetworkMode}}", self.cid)
            if a == ["exec", self.cid, "cat", "/proc/1/comm"]:
                return docker("exec", self.cid, "cat", "/proc/1/comm")
            if a == ["exec", self.cid, "df", "-Pk", "/var/lib/postgresql/data"]:
                return docker("exec", self.cid, "df", "-Pk", "/var/lib/postgresql/data")
            if a == ["rm", "-fv", self.alias]:
                result = docker("rm", "-fv", self.cid)
                self.removed = True
                return result
        if self.removed and not self.dropped and a == ["volume", "rm", "-f", self.alias]:
            result = docker("volume", "rm", "-f", self.name)
            self.dropped = True
            return result
        if self.dropped and a == ["volume", "ls", "-q", "--filter", "name=" + self.alias]:
            return volumes(self.name)
        if self.dropped and a == ["ps", "-aq", "--filter", "name=^/" + self.alias + "$"]:
            return containers(self.name)
        raise ValueError("unsupported target operation")

    def clean(self):
        if self.alias:
            if containers(self.name):
                docker("rm", "-fv", self.name)
            if volumes(self.name):
                docker("volume", "rm", self.name)
            require(not containers(self.name) and not volumes(self.name), "target cleanup")


def serve(listener, target, proc):
    deadline = time.monotonic() + 3600
    while proc.poll() is None:
        require(time.monotonic() < deadline, "verification timeout")
        try:
            conn, _ = listener.accept()
        except TimeoutError:
            continue
        with conn:
            conn.settimeout(5)
            with conn.makefile("rb") as stream:
                request = stream.read(4097)
            require(len(request) <= 4096, "oversized request")
            conn.sendall(b"OK\n" + target.request(json.loads(request)))


def private(path):
    st = path.lstat()
    require(path.is_absolute() and path == path.resolve() and stat.S_ISDIR(st.st_mode)
            and st.st_uid == os.getuid() and not st.st_mode & 0o077 and "," not in str(path), "directory")


def check_copy(path, pin):
    private(path)
    require({f.name for f in path.iterdir()} == {"manifest.json", "snapshot.dump"}, "copy files")
    for f in path.iterdir():
        st = f.lstat()
        require(stat.S_ISREG(st.st_mode) and st.st_uid == os.getuid() and st.st_nlink == 1
                and not st.st_mode & 0o077, "copy permissions")
    require(hashlib.sha256((path / "manifest.json").read_bytes()).hexdigest() == pin, "manifest pin")


def verify(args, home):
    check_copy(args.copy, args.pin)
    for image in (args.tools, args.postgres):
        require(re.fullmatch("sha256:[0-9a-f]{64}", image)
                and docker("image", "inspect", "-f", "{{.Id}}", image).decode().strip() == image, "image pin")
    target = Target(home, args.postgres)
    name = "pc4-verify-" + uuid.uuid4().hex
    require(not containers(name), "tool collision")
    print("temporary objects", name, target.name, file=sys.stderr, flush=True)
    data = home / "data"
    data.mkdir()
    (data / "snapshot").mkdir()
    bridge = home / "bridge"
    bridge.mkdir()
    cmd = ["docker", "run", "--pull=never", "--network=none", "--read-only", "--cap-drop=ALL",
           "--security-opt=no-new-privileges", "--user", f"{os.getuid()}:{os.getgid()}",
           "--tmpfs", "/tmp:rw,noexec,nosuid,nodev,mode=1777", "--name", name,
           "--mount", f"type=bind,src={bridge},dst=/run/verify,readonly",
           "--mount", f"type=bind,src={target.socket},dst=/run/pg,readonly",
           "--mount", f"type=bind,src={data},dst=/data",
           "--mount", f"type=bind,src={args.copy},dst=/data/snapshot,readonly",
           args.tools, "--directory", "/data/snapshot", "--manifest-sha256", args.pin,
           "--image", args.postgres, "--expect-renewal", args.profile]
    if args.ledger_owner:
        cmd.extend(["--ledger-owner", args.ledger_owner])
    with socket.socket(socket.AF_UNIX) as listener, tempfile.TemporaryFile() as out:
        listener.bind(str(bridge / "control"))
        listener.listen(1)
        listener.settimeout(.25)
        try:
            with subprocess.Popen(cmd, stdin=subprocess.DEVNULL, stdout=out) as proc:
                try:
                    serve(listener, target, proc)
                finally:
                    if proc.poll() is None:
                        proc.kill()
            require(proc.returncode == 0 and target.dropped, "restore rejected")
            require(docker("inspect", "-f", "{{.HostConfig.NetworkMode}}", name).strip() == b"none",
                    "tool network")
            out.seek(0)
            report = json.load(out)
            require(report["manifestSha256"] == args.pin and report["network"] == "none"
                    and report["removed"] is True and report["pinConfirmed"] is True, "restore result")
        finally:
            try:
                if containers(name):
                    docker("rm", "-fv", name)
                require(not containers(name), "tool cleanup")
            finally:
                target.clean()
    return report


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--tools", required=True)
    parser.add_argument("--postgres", required=True)
    parser.add_argument("--copy", type=Path, required=True)
    parser.add_argument("--pin", required=True)
    parser.add_argument("--ledger-owner")
    parser.add_argument("--profile", choices=["extended", "migration-only", "no-ledger"], required=True)
    args = parser.parse_args()
    require(os.getuid() != 0 and not os.environ.get("DOCKER_HOST") and not os.environ.get("DOCKER_CONTEXT")
            and docker("context", "show").strip() == b"default", "local non-root Docker required")
    os.umask(0o077)
    signal.signal(signal.SIGTERM, lambda *_: sys.exit(143))
    with tempfile.TemporaryDirectory(prefix="pc4-verify-", dir="/tmp") as tmp:
        result = verify(args, Path(tmp))
    print(json.dumps(result, sort_keys=True))


if __name__ == "__main__":
    main()
