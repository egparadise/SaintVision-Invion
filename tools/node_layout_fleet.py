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
    require(set(docs) == {"layout", "host"} and set(b) == host.FIELDS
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
    require(all(type(o) is list and len(o) == 2 and all(type(i) is int and i > 0 for i in o)
                for o in objects) and objects[0] != objects[1] and HEX.fullmatch(b["container"])
            and canonical(b) == canonical(dict(common, purpose=host.PURPOSE, workerRoot=root.as_posix(),
                executable=q["executable"], layout=digest(canonical(a)), container=b["container"],
                configObject=objects[0], stateObject=objects[1])), "binding differs")


def call(command, frame):
    raw = canonical(frame)
    require(len(raw) <= LIMIT and command[-1] == ENTRY, "invalid request")
    result = subprocess.run(command, input=raw, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                            timeout=150, check=True)
    return decode(result.stdout)


def run(doc, nodes, commands, image, expires):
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
        scope(q)
        docs = call(commands[slot], {"query": q})
        check(q, docs)
        frames[slot] = dict(query=q, documents=docs)
    require(len({f["documents"]["host"]["container"] for f in frames.values()}) == 5, "repeated ID")
    print(json.dumps(frames, sort_keys=True, ensure_ascii=True, indent=2))
    print("Writable Docker sockets grant daemon control on all five hosts.")
    require(input("Confirm all five with SIGN FIVE: ") == "SIGN FIVE", "not confirmed")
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


def main():
    import renewal_relay as relay
    parser = argparse.ArgumentParser()
    parser.add_argument("--founding", type=Path, required=True)
    for name in ("sha256", "image", "expires"):
        parser.add_argument("--"+name, required=True)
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
    run(doc, cfg["nodes"], {s: [*c[:-1], ENTRY] for s,c in routes.items()}, args.image, args.expires)


if __name__ == "__main__":
    try:
        main()
    except Exception as exc:
        raise SystemExit("Layout workflow refused (" + type(exc).__name__ + ")") from None
