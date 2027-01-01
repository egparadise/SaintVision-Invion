"""Review, sign and install five measured first bindings from the Windows operator station."""
import argparse
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import re
import subprocess
import sys
from uuid import UUID

sys.path.insert(0, str(Path(__file__).resolve().parent))
from node_layout_endpoint import (ENTRY, HEX, LIMIT, SLOTS, SOCK, canonical, decode, digest,
                                  host, layout, paths, require, scope)
from node_bootstrap_windows import TRUST, secure
from node_writer_evidence import password


def unlock():
    from cryptography.hazmat.primitives import serialization as ser
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

    home = secure(TRUST / "writer-operator", owner_only=True)
    data = secure(home / "operator.pk8", owner_only=True).read_bytes()
    require(data.startswith(b"-----BEGIN ENCRYPTED PRIVATE KEY-----"), "encrypted key required")
    key = ser.load_pem_private_key(data, password=password())
    require(isinstance(key, Ed25519PrivateKey), "unexpected key")
    fmt = ser.PublicFormat.SubjectPublicKeyInfo
    public = key.public_key()
    require(secure(home / "operator.pub").read_bytes() == public.public_bytes(ser.Encoding.PEM, fmt)
            and secure(home / "operator.spki-sha256").read_text("ascii").strip()
            == digest(public.public_bytes(ser.Encoding.DER, fmt)), "operator key mismatch")
    return key


def check(q, docs):
    identity = scope(q)
    config, root = paths(q["slot"])
    a, b = docs["layout"], docs["host"]
    common = dict(identity, generation=1, expires=q["expires"], configSource=config.as_posix(),
                  stateSource=(config / "state").as_posix())
    extra = layout.volume_binding(config.as_posix())
    host.check_binding(b)
    require(("operation" in q)==("journalObject" in b),"wrong host format")
    if "operation" in q:
        extra["journalObject"]=b["journalObject"]
    require(set(docs) == {"layout", "host"}
            and all(str(UUID(q[k])) == q[k] for k in ("tenant", "epoch"))
            and datetime.strptime(q["expires"], "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
            > datetime.now(timezone.utc), "invalid scope or expiry")
    gid = a["socket"]["group"]
    cpu = a["cpuArgs"]
    require(type(gid) is int and 0 < gid < 2**32-1 and HEX.fullmatch(a["containerSpec"])
            and set(cpu) == {"profile", "image", "executable"}
            and all(re.fullmatch(r"[A-Za-z0-9_./:@-]{1,256}", v) for v in cpu.values())
            and canonical(a) == canonical(dict(common, purpose=layout.PURPOSE, cpuArgs=cpu,
                containerSpec=a["containerSpec"], image=q["image"],
                socket=dict(group=gid, source=SOCK, target=SOCK, writable=True))), "layout differs")
    objects = [b["configObject"], b["stateObject"]]
    require(objects[0] != objects[1] and HEX.fullmatch(b["container"])
            and canonical(b) == canonical(dict(common, purpose=host.PURPOSE, workerRoot=root.as_posix(),
                executable=q["executable"], layout=digest(canonical(a)), container=b["container"],
                configObject=objects[0], stateObject=objects[1], **extra)), "binding differs")


def call(command, frame):
    raw = canonical(frame)
    require(len(raw) <= LIMIT and command[-1] == ENTRY, "invalid request")
    result = subprocess.run(command, input=raw, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                            timeout=150, check=True)
    return decode(result.stdout)


def launch(command, gate, frame, key):
    from contextlib import contextmanager
    from datetime import timedelta
    from renewal_relay import line
    from node_first_launch import LIVE, first_grant

    @contextmanager
    def child(cmd, msg):
        p = subprocess.Popen(cmd, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
        try:
            p.stdin.write(canonical(msg)+b"\n")
            p.stdin.flush()
            yield p
        finally:
            if p.poll() is None:
                p.kill()
            p.wait()
            p.stdin.close()
            p.stdout.close()

    q = frame["query"]
    grant = first_grant(q, frame["documents"]["host"])
    raw = canonical(grant)
    sig = key.sign(grant["purpose"].encode()+b"\0"+raw).hex()
    with child(command, dict(frame, grant=grant, sig=sig)) as node:
        nonce = line(node.stdout, 60).decode("ascii")
        require(HEX.fullmatch(nonce), "challenge")
        query = {k:q[k] for k in ("operation","tenant","epoch","founding","slot")}
        with child(gate, dict(query,nonce=nonce)) as db:
            permit = decode(line(db.stdout, 45))
            require(set(permit) == {"nonce","expires"} and permit["nonce"] == nonce, "gate refused")
            now = datetime.now(timezone.utc)
            end = min(datetime.fromisoformat(permit["expires"]), now+timedelta(seconds=30),
                      datetime.fromisoformat(q["expires"].replace("Z","+00:00")))
            require(now < end, "expired gate")
            live = dict(purpose=LIVE, nonce=nonce, intent=digest(raw),
                        expires=end.isoformat())
            sig = key.sign(LIVE.encode()+b"\0"+canonical(live)).hex()
            node.stdin.write(canonical(dict(live=live,sig=sig))+b"\n")
            node.stdin.flush()
            require(node.wait(timeout=90) == 0 and decode(node.stdout.read(LIMIT+1)) == {"running": digest(raw)},
                    "launch unconfirmed")
            db.stdin.write(b"done\n")
            db.stdin.flush()
            require(line(db.stdout,15) == b"closed" and db.wait(timeout=10) == 0, "gate closure")
    print(q["slot"], "running", digest(raw), flush=True)


def run(doc, nodes, commands, image, expires, *, gate=None, founding=None):
    purpose = "saintvision/node-fleet-founding/v1"
    require(doc["purpose"] in (purpose, purpose+"/succeed")
            and set(doc["members"]) == set(nodes) == set(commands) == set(SLOTS)
            and len(set(nodes.values())) == 5, "five founding members required")
    frames = {}
    for slot in SLOTS:
        row = doc["members"][slot]
        require(row["id"] == nodes[slot] and row["layout"] == dict(directory="/config", ca="client-ca.pem",
                leaf="node-cert.pem", policyDirectory="/state", policy="peer-policy.json"), "wrong assignment")
        q = dict(slot=slot, node=row["id"], tenant=doc["tenant"], epoch=doc["epoch"], expires=expires,
                 executable=row["executable"], image=image, endpoint=row["endpoint"], leaf=row["leaf"])
        if gate:
            q.update(operation=doc["operation"], founding=founding, policy=row["policy"])
        scope(q)
        docs = call(commands[slot], {"query": q})
        check(q, docs)
        frames[slot] = dict(query=q, documents=docs)
    require(len({f["documents"]["host"]["container"] for f in frames.values()}) == 5, "repeated ID")
    print(json.dumps(frames, sort_keys=True, ensure_ascii=True, indent=2))
    print("Writable Docker sockets grant daemon control on all five hosts.")
    word = "START FIVE" if gate else "SIGN FIVE"
    require(input("Confirm all five with "+word+": ") == word, "not confirmed")
    key = unlock()
    for slot, frame in frames.items():
        check(frame["query"], frame["documents"])
        require(canonical(call(commands[slot], {"query": frame["query"]})) == canonical(frame["documents"]),
                "changed since review")
    for slot, frame in frames.items():
        docs = frame["documents"]
        check(frame["query"], docs)
        signatures = {k: key.sign(d["purpose"].encode("ascii")+b"\0"+canonical(d)).hex()
                      for k,d in docs.items()}
        require(call(commands[slot], dict(frame, signatures=signatures)) == {"verified": digest(canonical(docs))},
                "installation unconfirmed")
        print(slot, "verified", digest(canonical(docs)), flush=True)


    if gate:
        for slot, frame in frames.items():
            launch(commands[slot], gate, frame, key)


def main():
    import renewal_relay as relay
    parser = argparse.ArgumentParser()
    parser.add_argument("--founding", type=Path, required=True)
    for name in ("sha256", "image", "expires"):
        parser.add_argument("--"+name, required=True)
    parser.add_argument("--first", action="store_true")
    args = parser.parse_args()
    require(os.name == "nt" and sys.stdin.isatty() and sys.stdout.isatty(), "PC5 console required")
    path = secure(args.founding)
    require(not path.is_relative_to(TRUST / "writer-operator") and path.stat().st_size <= 1 << 20,
            "separate founding file required")
    raw = path.read_bytes()
    require(digest(raw) == args.sha256, "independent founding hash required")
    from node_transition_approval import unique
    doc = json.loads(raw, object_pairs_hook=unique)
    cfg = relay.decode(relay.protected(TRUST / "relay.json").read_bytes())
    routes = relay.routes(cfg)
    require(Path(routes["node5"][0]).name.lower() == "docker.exe", "pinned Desktop route required")
    run(doc, cfg["nodes"], {s: [*c[:-1], ENTRY] for s,c in routes.items()}, args.image, args.expires,
        gate=[*routes["node3"][:-1], "/opt/saintvision/layout-gate"] if args.first else None,
        founding=args.sha256)


if __name__ == "__main__":
    try:
        main()
    except Exception as exc:
        raise SystemExit("Layout workflow refused (" + type(exc).__name__ + ")") from None
