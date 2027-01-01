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


LABEL = "org.saintvision.pc4.run"


class Owned:
    """Never adopt a name after create failed or the original ID disappeared."""

    def __init__(self, prefix):
        self.name = prefix + uuid.uuid4().hex
        self.token = uuid.uuid4().hex
        self.cid = None
        self.removed = self.dropped = self.linked = False

    def volume_owned(self):
        meta = json.loads(docker("volume", "inspect", self.name))[0]
        require(meta["Name"] == self.name and meta["Labels"].get(LABEL) == self.token, "volume identity")

    def create(self, args, *, volume=False, peer=None, password=None):
        require(not containers(self.name) and not volumes(self.name), "object collision")
        label = LABEL + "=" + self.token
        if volume:
            require(docker("volume", "create", "--label", label, self.name).strip() == self.name.encode(),
                    "volume creation")
            self.volume_owned()
        network = "none"
        if peer:
            require(re.fullmatch("[a-f0-9]{64}", peer) and password and not volume, "private peer")
            network = "container:" + peer
        command = ["create", "--pull=never", "--network=" + network, "--label", label,
                   "--name", self.name, *args]
        if peer:
            raw = subprocess.check_output(["docker", *command], stdin=subprocess.DEVNULL, timeout=90,
                                          env=dict(os.environ, POSTGRES_PASSWORD=password))
        else:
            raw = docker(*command)
        cid = raw.decode().strip()
        require(re.fullmatch("[0-9a-f]{64}", cid), "container ID")
        self.cid = cid
        info = self.inspect()
        require(info["HostConfig"]["NetworkMode"] == network, "network")
        if volume:
            self.volume_owned()
            require(any(m["Type"] == "volume" and m["Name"] == self.name
                        and m["Destination"] == "/var/lib/postgresql/data" for m in info["Mounts"]),
                    "volume binding")
            self.linked = True

    def inspect(self):
        require(self.cid and containers(self.name) == self.cid.encode(), "container replaced or absent")
        info = json.loads(docker("inspect", self.cid))[0]
        require(info["Id"] == self.cid and info["Name"] == "/" + self.name
                and info["Config"]["Labels"].get(LABEL) == self.token, "container identity")
        return info

    def remove(self):
        self.inspect()
        answer = docker("rm", "-fv", self.cid)
        self.removed = True
        return answer

    def drop(self):
        require(self.linked and self.removed and not self.dropped and not containers(self.name),
                "volume ownership uncertain")
        self.volume_owned()
        require(not docker("ps", "-aq", "--filter", "volume=" + self.name).strip(), "volume attached")
        result = docker("volume", "rm", self.name)
        self.dropped = True
        return result

    def clean(self):
        if self.cid and not self.removed:
            self.remove()
        if self.linked and not self.dropped:
            self.drop()
        require(not containers(self.name) and not volumes(self.name), "unconfirmed resource retained")


class Target(Owned):
    """The peer cannot supply a host path, executable, image, mount or Docker option."""

    def __init__(self, home, image):
        self.image = image
        self.socket = home / "pg"
        self.socket.mkdir()
        self.socket.chmod(0o777)  # enclosed by the host's private 0700 directory
        super().__init__("pc3-restore-")
        self.alias = None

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
            self.create(["--mount", f"type=bind,src={self.socket},dst=/socket",
                         "--mount", f"type=volume,src={self.name},dst=/var/lib/postgresql/data", *tail],
                        volume=True)
            self.alias = alias
            docker("start", self.cid)
            return self.cid.encode()
        if self.cid and not self.removed:
            if a == ["inspect", "-f", "{{.HostConfig.NetworkMode}}", self.cid]:
                return docker("inspect", "-f", "{{.HostConfig.NetworkMode}}", self.cid)
            if a == ["exec", self.cid, "cat", "/proc/1/comm"]:
                return docker("exec", self.cid, "cat", "/proc/1/comm")
            if a == ["exec", self.cid, "df", "-Pk", "/var/lib/postgresql/data"]:
                return docker("exec", self.cid, "df", "-Pk", "/var/lib/postgresql/data")
            if a == ["rm", "-fv", self.alias]:
                return self.remove()
        if self.removed and not self.dropped and a == ["volume", "rm", "-f", self.alias]:
            return self.drop()
        if self.dropped and a == ["volume", "ls", "-q", "--filter", "name=" + self.alias]:
            return volumes(self.name)
        if self.dropped and a == ["ps", "-aq", "--filter", "name=^/" + self.alias + "$"]:
            return containers(self.name)
        raise ValueError("unsupported target operation")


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
    tool = Owned("pc4-verify-")
    print("temporary objects", tool.name, target.name, file=sys.stderr, flush=True)
    data = home / "data"
    data.mkdir()
    (data / "snapshot").mkdir()
    bridge = home / "bridge"
    bridge.mkdir()
    cmd = ["--read-only", "--tmpfs", "/var/lib/postgresql/data:rw,noexec,nosuid,nodev", "--cap-drop=ALL",
           "--security-opt=no-new-privileges", "--user", f"{os.getuid()}:{os.getgid()}",
           "--tmpfs", "/tmp:rw,noexec,nosuid,nodev,mode=1777",
           "--mount", f"type=bind,src={bridge},dst=/run/verify,readonly",
           "--mount", f"type=bind,src={target.socket},dst=/run/pg,readonly",
           "--mount", f"type=bind,src={data},dst=/data",
           "--mount", f"type=bind,src={args.copy},dst=/data/snapshot,readonly",
           args.tools, "--directory", "/data/snapshot", "--manifest-sha256", args.pin,
           "--image", args.postgres]
    if args.profile == "0074":
        require(json.loads((args.copy / "manifest.json").read_bytes())["revision"] == "0074_device_withdrawal",
                "S1 revision required")
    else:
        cmd.extend(["--expect-renewal", args.profile])
    if args.ledger_owner:
        cmd.extend(["--ledger-owner", args.ledger_owner])
    with socket.socket(socket.AF_UNIX) as listener, tempfile.TemporaryFile() as out:
        listener.bind(str(bridge / "control"))
        listener.listen(1)
        listener.settimeout(.25)
        try:
            tool.create(cmd)
            with subprocess.Popen(["docker", "start", "-a", tool.cid], stdin=subprocess.DEVNULL, stdout=out) as proc:
                try:
                    serve(listener, target, proc)
                finally:
                    if proc.poll() is None:
                        proc.kill()
            require(proc.returncode == 0 and target.dropped, "restore rejected")
            state = tool.inspect()["State"]
            require(state["Status"] == "exited" and state["ExitCode"] == 0, "tool failed")
            out.seek(0)
            report = json.load(out)
            if args.profile == "0074":
                require(report["revision"] == "0074_device_withdrawal", "S1 restored revision differs")
            require(report["manifestSha256"] == args.pin and report["network"] == "none"
                    and report["removed"] is True and report["pinConfirmed"] is True, "restore result")
        finally:
            try:
                tool.clean()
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
    parser.add_argument("--profile", choices=["0074", "extended", "migration-only", "no-ledger"], required=True)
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
