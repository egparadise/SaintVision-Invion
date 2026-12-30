"""Disposable Linux writer job: detect a socket bound only in a non-Docker network namespace."""
import os
from pathlib import Path
import socket
import subprocess
import sys

sys.path.insert(0, str(Path(__file__).resolve().parent / "cutover-backup"))
import writer_probe

if os.environ.get("GITHUB_ACTIONS") != "true" or os.geteuid() != 0:
    raise SystemExit("Disposable root runner required")


def docker(*args):
    return subprocess.check_output(["docker", *args], text=True).strip()


with socket.socket() as sock:
    sock.bind(("127.0.0.1", 0))
    port = sock.getsockname()[1]
volume = docker("volume", "create")
try:
    cfg = dict(engine=docker("info", "-f", "{{.ID}}"), images=["fixture/unused"], volumes=[volume], ports=[port])
    assert writer_probe.inspect_host(cfg) == "closed"
    child_code = ("import os,socket,sys; s=socket.socket(); s.bind(('0.0.0.0',int(sys.argv[1]))); "
                  "s.listen(); print(os.readlink('/proc/self/ns/net'),flush=True); sys.stdin.read(1)")
    with subprocess.Popen(["unshare", "--net", sys.executable, "-c", child_code, str(port)],
                          text=True, stdin=subprocess.PIPE, stdout=subprocess.PIPE) as child:
        try:
            namespace = child.stdout.readline().strip()
            assert namespace.startswith("net:[") and namespace != os.readlink("/proc/self/ns/net")
            with socket.socket() as host:
                assert host.connect_ex(("127.0.0.1", port)) != 0
            assert writer_probe.inspect_host(cfg) == "active"
        finally:
            child.communicate("\n", timeout=10)
        assert child.returncode == 0
    assert writer_probe.inspect_host(cfg) == "closed"
    print("R13_NON_DOCKER_NETWORK_NAMESPACE_VERIFIED")
finally:
    docker("volume", "rm", volume)
