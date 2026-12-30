"""Run first-record admission on the backup host using a provisioned inspection login."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import stat
import sys

sys.path.append(str(Path(__file__).resolve().parents[1] / "deploy/lan"))

import psycopg

import node_first_record as record
from node_finalization_release import age_authenticator
from node_fixed_backup import CONFIRM as BACKUP_CONFIRM, check_cutover
from node_restore_guard import Refused, require
from node_transition_approval import TRUST, secure, unique


def private(path):
    entry = secure(path)
    info = entry.stat()
    require(stat.S_ISREG(info.st_mode) and info.st_nlink == 1 and stat.S_IMODE(info.st_mode) in (0o400, 0o600),
            "PROTECTED_INPUT")
    return entry


def save(path, value):
    secure(path.parent)
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, "wb") as output:
        output.write(json.dumps(value, sort_keys=True).encode())
        output.flush()
        os.fsync(output.fileno())


def load(path):
    return json.loads(private(path).read_bytes(), object_pairs_hook=unique)


def run(args):
    inventory = load(args.inventory)
    key = private(args.guard_key).read_bytes()
    with psycopg.connect("", autocommit=True) as conn:
        if args.action == "baseline":
            save(args.output, record.baseline(conn, inventory, args.generation, key))
            return
        recovery = secure(args.recovery)
        with private(recovery / "backups/control-db.dump").open("rb") as archive:
            if args.action == "seal":
                save(args.output, record.seal(conn, inventory, args.generation, key, load(args.before), archive))
                return
            raw = private(args.approval).read_bytes()
            signature = private(args.signature).read_bytes()
            def verify(grant, archive_hash):
                manifest = private(recovery / "backup.json").read_bytes()
                doc = json.loads(manifest, object_pairs_hook=unique)
                require(doc["backups"]["control-db.dump"] == archive_hash, "BACKUP_MISMATCH")
                pin = secure(TRUST / "first-release-inventories" / (grant["operation"] + ".sha256"))
                require(pin.read_text("ascii").strip() == hashlib.sha256(manifest).hexdigest(), "INVENTORY_PIN")
                nodes = [row["id"] for section in ("nodes", "enrollments") for row in grant[section].values()]
                return check_cutover(confirmation=BACKUP_CONFIRM, raw=manifest,
                                     signature=private(recovery / "backup.sig").read_bytes(),
                                     directory=recovery / "backups", operation=grant["operation"],
                                     tenant=grant["tenant"], epoch=grant["epoch"], nodes=nodes,
                                     previous_batch=grant["batch"], authenticate=age_authenticator(recovery / "age-identity"))
            record.insert(conn, inventory, args.generation, key, load(args.sealed), archive, raw, signature,
                          confirmation=args.confirm, trust=TRUST, verify_backups=verify, attempts=args.attempts)


def main():
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    actions = parser.add_subparsers(dest="action", required=True)
    for name in ("baseline", "seal", "insert"):
        sub = actions.add_parser(name, allow_abbrev=False)
        sub.add_argument("--inventory", type=Path, required=True)
        sub.add_argument("--generation", type=int, required=True)
        sub.add_argument("--guard-key", type=Path, required=True)
        if name != "insert":
            sub.add_argument("--output", type=Path, required=True)
        if name != "baseline":
            sub.add_argument("--recovery", type=Path, required=True)
        if name == "seal":
            sub.add_argument("--before", type=Path, required=True)
        if name == "insert":
            for option in ("sealed", "approval", "signature", "attempts"):
                sub.add_argument("--" + option, type=Path, required=True)
            sub.add_argument("--confirm", choices=[record.CONFIRM], required=True)
    args = parser.parse_args()
    try:
        run(args)
    except (Refused, ValueError, KeyError, OSError, psycopg.Error) as error:
        code = error.code if isinstance(error, Refused) else type(error).__name__
        print("First-record admission refused (" + code + ").")
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
