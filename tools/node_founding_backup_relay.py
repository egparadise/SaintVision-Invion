"""PC5 uses the approved relay routes, streams ciphertext, signs only a checked PC4 draft."""
import argparse
import hashlib
from pathlib import Path
import subprocess
import sys

from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat

from node_founding_backup import DB, PURPOSE, ROLES, SLOTS, canonical, digest, parse, require, scope, validate
from node_transition_approval import HEX

ENTRY = "/opt/saintvision/founding-backup-endpoint"


def commands(cfg):
    import renewal_relay
    routes = renewal_relay.routes(cfg)
    for cmd in routes.values():
        require(cmd[-1] == renewal_relay.ENTRY, "unexpected endpoint")
        cmd[-1] = ENTRY
    return routes


def transfer(source, destination):
    h = hashlib.sha256()
    with subprocess.Popen(source, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL) as sender:
        with sender.stdout:
            with subprocess.Popen(destination, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                  stderr=subprocess.DEVNULL) as receiver:
                with receiver.stdin:
                    header = sender.stdout.read(22)
                    require(header == b"age-encryption.org/v1\n", "refuse non-age stream")
                    receiver.stdin.write(header)
                    h.update(header)
                    while chunk := sender.stdout.read(65536):
                        h.update(chunk)
                        receiver.stdin.write(chunk)
                with receiver.stdout:
                    actual = receiver.stdout.read(66).decode().strip()
                require(sender.wait() == receiver.wait() == 0 and actual == h.hexdigest(),
                        "incomplete transfer")
    return actual


def contact(command, data):
    return subprocess.run(command, input=data, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                          check=True, timeout=43200).stdout


def collect(routes, doc, pin, expires):
    expected = {}
    for slot, member in sorted(doc["members"].items()):
        for role in (*ROLES, "db") if slot == "node3" else ROLES:
            name = DB if role == "db" else member["id"]+"-"+role+".tar"
            tail = [pin, slot, role]
            expected[name] = transfer(routes[slot]+["send", *tail], routes["node4"]+["receive", *tail])
            print(slot, role, "received", flush=True)
    raw = contact(routes["node4"]+["draft", pin, "node4", "all"], canonical(expected))
    validate(raw, doc, expected, expires)
    return raw


def sign(raw, doc, key, pin, expires):
    validate(raw, doc, parse(raw)["backups"], expires)
    pub = key.public_key().public_bytes(Encoding.DER, PublicFormat.SubjectPublicKeyInfo)
    require(HEX.fullmatch(pin) and digest(pub) == pin, "wrong operator key")
    return key.sign(PURPOSE.encode()+b"\0"+raw)


def main():
    from node_bootstrap_windows import TRUST, secure
    from node_issuance_authority import unlock, append
    parser = argparse.ArgumentParser()
    parser.add_argument("action", choices=("collect", "resume"))
    parser.add_argument("--approval", type=Path, required=True)
    parser.add_argument("--sha256", required=True)
    parser.add_argument("--expires", required=True)
    parser.add_argument("--operator-key", type=Path, required=True)
    parser.add_argument("--work", type=Path, required=True)
    args = parser.parse_args()
    cfg = parse(secure(TRUST/"relay.json").read_bytes())
    routes = commands(cfg)
    data = secure(args.approval).read_bytes()
    require(digest(data) == args.sha256, "wrong founding digest")
    doc = parse(data)
    scope(doc)
    require(cfg["nodes"] == {k:v["id"] for k,v in doc["members"].items()}, "wrong relay roster")
    work = secure(args.work)
    path = work/"backup.json"
    if args.action == "collect":
        require(not any(work.iterdir()), "empty work folder required")
        raw = collect(routes, doc, args.sha256, args.expires)
        append(path, raw)
    else:
        raw = secure(path).read_bytes()
        checked = contact(routes["node4"]+["draft", args.sha256, "node4", "all"],
                          canonical(parse(raw)["backups"]))
        require(raw == checked, "inventory changed")
    validate(raw, doc, parse(raw)["backups"], args.expires)
    print(canonical(parse(raw)).decode())
    print("Inventory SHA256", digest(raw))
    require(input("Retype inventory SHA256: ") == digest(raw), "not confirmed")
    key = unlock(secure(args.operator_key, owner_only=True))
    pin = secure(TRUST/"operator.spki-sha256").read_text("ascii").strip()
    signature = sign(raw, doc, key, pin, args.expires)
    result = contact(routes["node4"]+["finish", args.sha256, "node4", "all"], signature)
    require(result.decode().strip() == digest(raw), "pin not confirmed")
    print("Verified and pinned", digest(raw))


if __name__ == "__main__":
    try:
        main()
    except Exception as exc:
        sys.exit("Backup not confirmed: "+type(exc).__name__)
