"""S12 field relay. Only the unchanged founding CLI can issue or close."""
import os
import re
import subprocess as sp
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from uuid import UUID

BASE = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(BASE / "tools"), str(BASE / "deploy/lan")]
import renewal_relay as relay
from node_transition_approval import HEX, NODE, TRUST, digest, require, secure
from node_renewal_stop import canonical

SLOTS = relay.SLOTS
LIMIT = relay.LIMIT


def left(end):
    seconds = end - time.monotonic()
    require(seconds > 0, "expired")
    return seconds


def send(stream, obj):
    raw = canonical(obj)
    require(len(raw) <= LIMIT, "frame")
    stream.write(raw + b"\n")
    stream.flush()


def receive(stream, end):
    raw = relay.line(stream, left(end))
    obj = relay.decode(raw)
    require(type(obj) is dict and canonical(obj) == raw, "frame")
    return obj


def target(q):
    require(set(q) == {"operation","approvalDigest"} and str(UUID(q["operation"])) == q["operation"]
            and HEX.fullmatch(q["approvalDigest"]), "target")
    return q


def public(f, node, nonce):
    require(type(f) is dict and set(f) == relay.DIGESTS | set(
        "schemaVersion tenantId nodeId recoveryEpoch observedAt peerPolicyVersion journalUID "
        "nodeSignature servingPID plainServingProcess".split())
        and f["schemaVersion"] == "saintvision-node-peer-policy-floor:3"
        and NODE.fullmatch(node) and f["nodeId"] == node and f["nonce"] == nonce
        and all(HEX.fullmatch(f[k]) for k in relay.DIGESTS)
        and all(str(UUID(f[k])) == f[k] for k in ("tenantId","recoveryEpoch"))
        and all(type(f[k]) is int for k in ("observedAt","peerPolicyVersion","journalUID","servingPID"))
        and f["plainServingProcess"] is True and f["servingPID"] == 1 and f["journalUID"] == 1000
        and re.fullmatch("[0-9a-f]{128}", f["nodeSignature"]), "public floor")
    return f


def worker():
    import node_fixed_host as host
    from node_layout_endpoint import paths
    q = receive(sys.stdin.buffer, time.monotonic()+10)
    require(set(q) == {"slot","node","nonce"} and q["slot"] in SLOTS[:-1]
            and NODE.fullmatch(q["node"]) and HEX.fullmatch(q["nonce"]), "worker")
    root = paths(q["slot"])[1]
    f = host.observe(root, q["nonce"])
    send(sys.stdout.buffer, public(f, q["node"], q["nonce"]))


def collect(routes, nodes, slot, nonce, end):
    cmd = routes[slot][:-1]
    if slot == "node5":
        from pc5_manager import BASE as vm
        cmd += ["/opt/saintvision/worker","observe-floor","--worker-root",vm+"/worker","--nonce",nonce]
        data = b""
    else:
        cmd += ["/opt/saintvision/s12-observe"]
        data = canonical(dict(slot=slot,node=nodes[slot],nonce=nonce))+b"\n"
    with sp.Popen(cmd, stdin=sp.PIPE, stdout=sp.PIPE, stderr=sp.DEVNULL) as process:
        try:
            process.stdin.write(data)
            process.stdin.close()
            raw = relay.line(process.stdout, min(65,left(end)))
            require(process.wait(timeout=min(10,left(end))) == 0 and not process.stdout.read(1), "observation")
            return public(relay.decode(raw), nodes[slot], nonce)
        finally:
            if process.poll() is None:
                process.kill()


def run(cfg, q):
    routes = relay.routes(cfg)
    target(q)
    end = time.monotonic()+300
    with sp.Popen([*routes["node3"][:-1],"/opt/saintvision/s12-close"],
                  stdin=sp.PIPE,stdout=sp.PIPE,stderr=sp.DEVNULL) as p:
        try:
            send(p.stdin,q)
            ch = receive(p.stdout,end)
            require(set(ch) == set(q)|{"nonce"} and HEX.fullmatch(ch["nonce"])
                    and ch == dict(q,nonce=ch["nonce"]), "challenge")
            with ThreadPoolExecutor(max_workers=5) as pool:
                jobs = {s:pool.submit(collect,routes,cfg["nodes"],s,ch["nonce"],end) for s in SLOTS}
                proofs = {s:jobs[s].result(timeout=left(end)) for s in SLOTS}
            left(end)
            send(p.stdin,dict(challenge=ch,observations=proofs))
            p.stdin.close()
            require(receive(p.stdout,end) == dict(q,action="close")
                    and p.wait(timeout=left(end)) == 0, "check status")
        finally:
            if p.poll() is None:
                p.kill()


def server():
    import fcntl
    import peer_policy_phase as peer
    from node_founding_enroll import _atomic, _read
    from node_founding_approval import parse
    q = target(receive(sys.stdin.buffer,time.monotonic()+15))
    op = q["operation"]
    state = secure(Path(_read(TRUST/"layout-state").decode().strip()))
    approval = TRUST/"founding"/op/"founding.json"
    raw = _read(approval,limit=1<<20)
    doc = parse(raw)
    require(digest(raw) == q["approvalDigest"] and doc["operation"] == op
            and set(doc["members"]) == set(SLOTS), "approval")
    folder = secure(state/"founding"/op)
    lock = os.open(folder,os.O_RDONLY | os.O_DIRECTORY)
    try:
        fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
        end = time.monotonic()+300
        def cli(action):
            args = [sys.executable,"-B",BASE/"tools/node_fleet_founding.py",action,
                    "--approval",approval,"--state",state,"--dsn-file",state/"admin.dsn"]
            if doc["approvalMode"] == "independent-two":
                args.extend(["--signatures",secure(approval.with_name("proof.json"))])
            result = sp.run(args,stdin=sp.DEVNULL,stdout=sp.PIPE,stderr=sp.DEVNULL,
                            check=True,timeout=left(end))
            require(relay.decode(result.stdout) == dict(action=action,operation=op,digest=digest(raw)), "CLI")
        cli("challenge")
        path = folder/"challenge.json"
        ch = parse(_read(path,private=True))
        require(ch == dict(q,nonce=ch["nonce"]) and HEX.fullmatch(ch["nonce"]), "nonce")
        send(sys.stdout.buffer,ch)
        reply = receive(sys.stdin.buffer,end)
        require(set(reply) == {"challenge","observations"} and reply["challenge"] == ch
                and type(reply["observations"]) is dict and set(reply["observations"]) == set(SLOTS), "cohort")
        files = {}
        for s,m in doc["members"].items():
            node = m["id"]
            proof = public(reply["observations"][s],node,ch["nonce"])
            cert = _read(state/"public"/"nodes"/node/"node-cert.pem")
            peer.verify_floor(proof,cert,dict(tenantId=doc["tenant"],nodeId=node,recoveryEpoch=doc["epoch"]),
                              nonce=ch["nonce"])
            require(proof["servingExecutableSHA256"] == m["executable"] and
                    proof["peerPolicySHA256"] == m["policy"], "binding")
            files[node+".json"] = canonical(proof)
        obs = secure(folder/"observations")
        require(len(files)==5, "members")
        for old in obs.iterdir():
            require(old.name in files, "unexpected file")
            prev = parse(_read(old,private=True))
            public(prev,old.stem,prev["nonce"])
        for name,data in files.items():
            _atomic(obs/name,data)
        require(_read(path,private=True) == canonical(ch) and _read(approval,limit=1<<20) == raw, "changed")
        cli("close")
        send(sys.stdout.buffer,dict(q,action="close"))
    finally:
        os.close(lock)


if __name__ == "__main__":
    try:
        if os.name == "nt" and len(sys.argv)==3:
            from node_bootstrap_windows import TRUST as pc5
            cfg = relay.decode(relay.protected(pc5/"relay.json").read_bytes())
            run(cfg,dict(operation=sys.argv[1],approvalDigest=sys.argv[2]))
            print("S12 CLOSED",sys.argv[1])
        elif os.name=="posix" and os.geteuid()==0 and len(sys.argv)==2:
            {"close":server,"observe":worker}[sys.argv[1]]()
        else:
            raise ValueError()
    except Exception:
        raise SystemExit("S12 stopped. Check founding status before retry.") from None
