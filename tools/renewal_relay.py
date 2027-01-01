"""PC5 transports only canonical stop frames. The endpoints own all authority."""
import argparse
import json
import os
from pathlib import Path
import queue
import re
import subprocess
import sys
import threading
import time
from uuid import UUID

from node_transition_approval import HEX, NODE, require, secure, unique
from node_renewal_stop import TTL, canonical

SLOTS = tuple(f"node{i}" for i in range(1, 6))
LIMIT = 65536
ENTRY = "/opt/saintvision/renewal-endpoint"
FIELDS = set("attempt tenant node epoch batch publication container proposal nonce requestedAt floor".split())
DIGESTS = set("nonce certificateDER_SHA256 peerPolicySHA256 floorSHA256 journalIdentitySHA256 "
              "servingProcessSHA256 servingExecutableSHA256 servingInstanceSHA256".split())


def decode(raw):
    require(0 < len(raw) <= LIMIT, "frame size")
    return json.loads(raw, object_pairs_hook=unique)


def request(raw, node, batch, action):
    q = decode(raw)
    require(set(q) == FIELDS and canonical(q) == raw and NODE.fullmatch(node)
            and (q["node"], q["batch"], q["publication"]) == (node, batch, action)
            and all(str(UUID(q[k])) == q[k] for k in ("attempt", "tenant", "epoch"))
            and all(HEX.fullmatch(q[k]) for k in ("container", "proposal", "nonce", "batch"))
            and type(q["requestedAt"]) is int, "request scope")
    f = q["floor"]
    require(set(f) == DIGESTS | set("schemaVersion tenantId nodeId recoveryEpoch observedAt "
                                    "peerPolicyVersion journalUID nodeSignature servingPID plainServingProcess".split())
            and all(HEX.fullmatch(f[k]) for k in DIGESTS)
            and all(type(f[k]) is int for k in ("observedAt", "peerPolicyVersion", "journalUID", "servingPID"))
            and f["schemaVersion"] == "saintvision-node-peer-policy-floor:3"
            and (f["tenantId"], f["nodeId"], f["recoveryEpoch"]) == (q["tenant"], node, q["epoch"])
            and re.fullmatch("[0-9a-f]{128}", f["nodeSignature"])
            and f["plainServingProcess"] is True, "invalid public floor")
    return q


def response(raw, q):
    doc = decode(raw)
    issued = doc["body"]["issuedAt"]
    require(set(doc) == {"body", "signature"} and canonical(doc) == raw
            and type(issued) is int and re.fullmatch("[0-9a-f]{128}", doc["signature"])
            and canonical(doc["body"]) == canonical(dict(q, issuedAt=issued, expiresAt=issued + TTL)),
            "response scope")


def protected(path):
    if os.name == "nt":
        from node_bootstrap_windows import secure as windows_secure
        return windows_secure(path)
    return secure(path)


def ssh(site):
    host, user, port, alias = (site[k] for k in ("host", "user", "port", "alias"))
    require(re.fullmatch("[a-zA-Z0-9][a-zA-Z0-9.:-]*", host)
            and re.fullmatch("[a-zA-Z_][a-zA-Z0-9_-]*", user)
            and type(port) is int and 1 <= port <= 65535
            and re.fullmatch("[a-zA-Z0-9][a-zA-Z0-9._-]*", alias), "invalid SSH target")
    known = protected(Path(site["knownHosts"]))
    line, = known.read_text("ascii").splitlines()
    require(line.split()[:2] == [alias, "ssh-ed25519"] and len(line.split()) >= 3
            and not any(c in str(known) for c in '"%$\r\n'), "one fixed SSH pin required")
    identity = Path(site["identity"])
    require(identity.is_absolute(), "existing identity required")
    binary = Path(os.environ["SystemRoot"]) / "System32/OpenSSH/ssh.exe" if os.name == "nt" else "/usr/bin/ssh"
    options = ["BatchMode=yes", "IdentitiesOnly=yes", "IdentityAgent=none", "ClearAllForwardings=yes",
               "ForwardAgent=no", "StrictHostKeyChecking=yes", "UpdateHostKeys=no", "ConnectTimeout=5",
               "GlobalKnownHostsFile=none", "HostKeyAlgorithms=ssh-ed25519", "HostKeyAlias=" + alias,
               'UserKnownHostsFile="' + known.as_posix() + '"']
    return [str(binary), "-F", "none", "-T", *("-o" + v for v in options), "-i", str(identity),
            "-p", str(port), user + "@" + host, "sudo", "-n", ENTRY]


def routes(cfg, slots=SLOTS):
    require(set(cfg["nodes"]) == set(SLOTS) and len(set(cfg["nodes"].values())) == 5
            and all(NODE.fullmatch(n) for n in cfg["nodes"].values())
            and set(cfg["hosts"]) == set(SLOTS[:-1]), "five distinct fixed slots required")
    cmds = {s: ssh(cfg["hosts"][s]) for s in SLOTS[:-1] if s in slots or s == "node3"}
    if "node5" not in slots:
        return cmds
    if os.name == "nt" or "managerImage" in cfg:
        from pc5_manager import manager
        cmds["node5"] = [*manager(cfg), ENTRY]
    else:
        cmds["node5"] = [ENTRY]
    return cmds


def line(stream, timeout):
    result = queue.Queue()
    def read():
        result.put(stream.readline(LIMIT + 2))
    threading.Thread(target=read, daemon=True).start()
    raw = result.get(timeout=timeout)
    require(raw.endswith(b"\n") and len(raw) <= LIMIT + 1, "missing frame")
    return raw[:-1]


def transfer(cmds, slot, node, batch, action):
    tail = [slot, batch, action, node]
    worker = subprocess.Popen([*cmds[slot], "worker", *tail], stdin=subprocess.PIPE,
                              stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
    try:
        raw = line(worker.stdout, 120)
        if raw != b"completed":
            q = request(raw, node, batch, action)
            signed = subprocess.run([*cmds["node3"], "issue", *tail], input=raw,
                                    capture_output=True, timeout=TTL - 2, check=True).stdout
            response(signed, q)
            worker.stdin.write(signed)
            worker.stdin.close()
            require(line(worker.stdout, 300) == b"completed", "worker unconfirmed")
        require(worker.wait(timeout=10) == 0, "node failed")
    finally:
        if worker.poll() is None:
            worker.kill()
        worker.wait()
        worker.stdin.close()
        worker.stdout.close()


def phase(cmds, role, slot, batch, action, node):
    raw = subprocess.run([*cmds["node3"], role, slot, batch, action, node], stdin=subprocess.DEVNULL,
                         capture_output=True, timeout=130, check=True).stdout
    require(raw in (b"verified\n", b"restarting\n"), "invalid CP state")
    return raw.strip()


def approved_slots(cfg, batch, action):
    require(HEX.fullmatch(batch) and action in ("install", "finalize"), "wrong roster request")
    cp = ssh(cfg["hosts"]["node3"])
    raw = subprocess.run([*cp, "roster", batch, action], stdin=subprocess.DEVNULL,
                         capture_output=True, check=True, timeout=45).stdout
    proof = decode(raw)
    active, closed = proof["active"], proof["closed"]
    require(proof == dict(batch=batch, action=action, active=active, closed=closed)
            and canonical(proof) == raw and type(active) is list and type(closed) is list
            and 2 <= len(active) <= len(SLOTS) and all(NODE.fullmatch(n) for n in active + closed)
            and active == sorted(set(active)) and closed == sorted(set(closed))
            and not set(active).intersection(closed), "invalid PC3 roster")
    slots = tuple(s for s in SLOTS if cfg["nodes"][s] in active)
    require({cfg["nodes"][s] for s in slots} == set(active)
            and all(cfg["nodes"][s] in closed for s in SLOTS if s not in slots), "unconfirmed exclusion")
    return slots


def run(cfg, batch, action):
    slots = approved_slots(cfg, batch, action)
    cmds = routes(cfg, slots)
    for slot in slots:
        if slot != slots[0]:
            require(approved_slots(cfg, batch, action) == slots, "membership changed")
        print(slot, "pending", flush=True)
        start = time.monotonic()
        node = cfg["nodes"][slot]
        if phase(cmds, "begin", slot, batch, action, node) == b"verified":
            print(slot, "already verified", flush=True)
            continue
        transfer(cmds, slot, node, batch, action)
        print(slot, "worker completed", round(time.monotonic() - start, 2), "s", flush=True)


        print(slot, "waiting for PC3 stage (install only) and verify", flush=True)
        until = time.monotonic() + 900
        while phase(cmds, "check", slot, batch, action, node) != b"verified":
            require(time.monotonic() < until, "verification missing")
            time.sleep(5)
        print(slot, "verified", flush=True)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("action", choices=("install", "finalize"))
    parser.add_argument("batch", type=lambda s: s if HEX.fullmatch(s) else parser.error("batch SHA-256 required"))
    args = parser.parse_args()
    try:
        path = (Path.home() / "SaintVisionIssuance" if os.name == "nt" else Path("/etc/saintvision")) / "relay.json"
        run(decode(protected(path).read_bytes()), args.batch, args.action)
    except (Exception, KeyboardInterrupt) as exc:
        print("STOP", type(exc).__name__, "Unconfirmed. Inspect pending node and PC3 status. "
              "Wait for outstanding grant expiry before retry. Retry: python tools/renewal_relay.py",
              args.action, args.batch, file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
