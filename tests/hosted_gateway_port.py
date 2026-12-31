"""Host port 443 policy for disposable Linux rehearsals only."""
import ipaddress
import os
import re
import subprocess
import sys

UNIT = "egress-outbound-proxy.service"
LOCAL = "127.0.0.1"


def output(*args):
    return subprocess.run(args, check=True, timeout=5, capture_output=True, text=True).stdout


def owner():
    if (os.getenv("GITHUB_ACTIONS"), os.getenv("RUNNER_ENVIRONMENT"), os.getenv("RUNNER_OS")) != (
        "true", "github-hosted", "Linux"
    ):
        raise RuntimeError("requires a disposable GitHub-hosted Linux runner")
    rows = output("sudo", "-n", "ss", "-H", "-lntp", "sport = :443").splitlines()
    if not rows:
        return None
    refused = RuntimeError("hosted-gateway-port-443-in-use: unexpected owner")
    if len(rows) != 1:
        raise refused
    fields = rows[0].split(maxsplit=5)
    if len(fields) != 6 or fields[0] != "LISTEN":
        raise refused
    endpoint = re.fullmatch(r"(127[.][0-9.]+):443", fields[3])
    process = re.fullmatch(r'users:\(\("outbound-proxy",pid=([1-9][0-9]*),fd=[0-9]+\)\)', fields[5].strip())
    if not endpoint or not process:
        raise refused
    address = ipaddress.IPv4Address(endpoint[1])
    if not address.is_loopback or str(address) == LOCAL:
        raise refused
    service = output("systemctl", "show", UNIT, "--property=Id,ActiveState,MainPID").splitlines()
    if sorted(service) != sorted([f"Id={UNIT}", "ActiveState=active", f"MainPID={process[1]}"]):
        raise refused
    return address, process[1]


def probe(target, expected):
    address = ipaddress.IPv4Address(target)
    if expected and address == expected[0]:
        raise RuntimeError("hosted proxy overlaps fixture")
    # The socket is closed before the real service starts. Never retry a collision.
    output("sudo", "-n", "/usr/bin/python3", "-I", "-c",
           "import socket,sys; s=socket.socket(); s.bind((sys.argv[1],443)); s.close()", str(address))
    if owner() != expected:
        raise RuntimeError("hosted port 443 ownership changed")


def report(mode, proxy):
    message = f"Hosted gateway 443 bind={mode} runner-proxy={'present' if proxy else 'absent'}"
    print(message, flush=True)
    if os.getenv("GITHUB_STEP_SUMMARY"):
        with open(os.environ["GITHUB_STEP_SUMMARY"], "a", encoding="utf8") as log:
            print(message, file=log)


def configure(live, candidate, require_unoccupied):
    proxy = owner()
    if proxy is None:
        require_unoccupied()
        report("wildcard", False)
        return
    paths = [live / "idp.conf", live / "cp-gateway.conf",
             candidate / "default-gateway.conf", candidate / "portal-gateway.conf"]
    old, new = b"listen 443 ssl", b"listen 127.0.0.1:443 ssl"
    originals = {p: p.read_bytes() for p in paths}
    for path, data in originals.items():
        if data.count(old) != 1 or new in data:
            raise RuntimeError("unexpected fixture listener")
        path.write_bytes(data.replace(old, new))
        changed = path.read_bytes()
        if changed.count(new) != 1 or changed.replace(new, old) != data:
            raise RuntimeError("fixture changed beyond listener address")
    probe(LOCAL, proxy)
    report("loopback-only", True)


if __name__ == "__main__":
    # Other rehearsals already use an explicit host address. Keep it unchanged.
    proxy = owner()
    probe(sys.argv[1], proxy)
    report("loopback-only" if sys.argv[1] == LOCAL else "bridge-only", proxy is not None)
