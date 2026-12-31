"""Run first-record admission on the backup host using a provisioned inspection login."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import stat
import sys
import time

sys.path.append(str(Path(__file__).resolve().parents[1] / "deploy/lan"))

import psycopg
from cryptography.exceptions import InvalidSignature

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


def verify_prerequisite(args):
    from uuid import UUID
    from node_transition_approval import read_approval
    raw = private(args.approval).read_bytes()
    grant = read_approval(raw, private(args.signature).read_bytes())
    operation = str(UUID(grant["operation"]))
    report = private(args.restore_report).read_bytes()
    pin = private(TRUST / "restore-verifications" / (operation + ".sha256"))
    require(pin.read_text("ascii").strip() == hashlib.sha256(report).hexdigest(), "RESTORE_REPORT_PIN")
    with private(args.independent_backup).open("rb") as stream:
        digest = hashlib.file_digest(stream, "sha256").hexdigest()
        require(os.fstat(stream.fileno()).st_size > 0, "EMPTY_INDEPENDENT_BACKUP")
    require(digest == args.backup_sha256, "INDEPENDENT_BACKUP_HASH")
    doc = json.loads(report, object_pairs_hook=unique)
    require(doc == dict(purpose="pc3-independent-restore/v1", operation=operation,
                        approvalSHA256=hashlib.sha256(raw).hexdigest(), backupSHA256=digest,
                        restoreResult="verified", databaseOid=doc["databaseOid"],
                        systemIdentifier=doc["systemIdentifier"]), "RESTORE_REPORT")
    return doc


SCAN_DOMAIN = b"first-record-refused-scan-v1"


def capture_slot(directory):
    directory = secure(directory)
    require(directory.name in {"capture-1", "capture-2"} and ".." not in directory.parts,
            "CAPTURE_LIMIT")
    attempts = secure(directory.parent / "attempts")
    require(all(stat.S_IMODE(p.stat().st_mode) == 0o700 and p.is_dir()
                for p in (directory, attempts)) and not any(attempts.iterdir()), "RECONCILE_FIRST_RECORD")
    return directory


def wait_for_flush(conn, end):
    # The scan captures insert LSN, whereas pg_walinspect can only see durable WAL.
    # Never move the requested endpoint or force a write to make it readable.
    deadline = time.monotonic() + 2
    while time.monotonic() < deadline:
        ready = conn.execute("SELECT pg_current_wal_flush_lsn() >= %s::pg_lsn", (end,)).fetchone()
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            return False
        if ready == (True,):
            return True
        time.sleep(min(0.05, remaining))
    return False


def single_standby_record(conn, window):
    """Inspect an already refused interval from another DB on the same primary."""
    from psycopg import sql
    db, start, end = window
    conn.execute("SET LOCAL search_path = pg_catalog")
    conn.execute("SET LOCAL statement_timeout = '4s'")
    source = conn.execute("""
        SELECT oid, (pg_control_system()).system_identifier::text,
               (pg_control_checkpoint()).timeline_id, extract(epoch FROM pg_postmaster_start_time())::text,
               NOT pg_is_in_recovery() AND pg_current_wal_insert_lsn() >= %s::pg_lsn
               AND %s::pg_lsn < %s::pg_lsn
        FROM pg_database WHERE datname=current_database()
    """, (end, start, end)).fetchone()
    if not source or source[0] == db[0] or list(source[1:4]) != db[1:] or not source[4]:
        return False
    schema = conn.execute("""
        SELECT n.nspname FROM pg_extension e JOIN pg_namespace n ON n.oid=e.extnamespace
        WHERE e.extname='pg_walinspect'
    """).fetchone()
    if not schema or not wait_for_flush(conn, end):
        return False
    rows = conn.execute(sql.SQL("""
        SELECT start_lsn=%s::pg_lsn, end_lsn=%s::pg_lsn, resource_manager, record_type,
               xid='0'::xid, coalesce(block_ref,'')=''
        FROM {}.pg_get_wal_records_info(%s::pg_lsn, %s::pg_lsn) LIMIT 2
    """).format(sql.Identifier(schema[0])), (start, end, start, end)).fetchall()
    return rows == [(True, True, "Standby", "RUNNING_XACTS", True, True)]


def review_scan(conn, directory, key, approval):
    from node_restore_guard import authentic
    slot = capture_slot(directory)
    note = authentic(key, SCAN_DOMAIN, load(slot / "refused-scan"))
    require(note["slot"] == str(slot) and note["approval"] == hashlib.sha256(approval).hexdigest()
            and single_standby_record(conn, note["window"]), "DURING_SCAN_CHANGE")
    # A one-use recommendation to discard the entire capture. Never an insert permit.
    save(capture_slot(slot) / "restart-only", {"repeatFrom": "baseline"})


def run(args):
    from node_restore_guard import envelope
    proof = verify_prerequisite(args)
    key = private(args.guard_key).read_bytes()
    try:
        _run(args, proof, key)
    except Refused as error:
        # _run has unwound the transaction and closed the connection. No output
        # for failed rollbacks, lost replies or a possibly attempted INSERT.
        directory = getattr(args, "capture_dir", None)
        reviewable = error.code == "DURING_SCAN_CHANGE" or (
            args.action == "insert" and error.code == "HANDOFF_CHANGED"
        )
        if directory and reviewable and hasattr(error, "scan_window"):
            slot = capture_slot(directory)
            if args.action == "insert":
                require(args.attempts == slot.parent / "attempts", "RECONCILE_FIRST_RECORD")
            save(slot / "refused-scan", envelope(key, SCAN_DOMAIN, {
                "window": error.scan_window, "slot": str(slot),
                "approval": proof["approvalSHA256"],
            }))
        raise


def _run(args, proof, key):
    inventory = load(args.inventory)
    with psycopg.connect("", autocommit=True) as conn:
        with conn.transaction():
            from psycopg import sql
            names = record.roles(conn)
            record.login_contract(conn, names)
            conn.execute(sql.SQL("SET LOCAL ROLE {}").format(sql.Identifier(names[1])))
            identity = conn.execute("SELECT oid,(pg_catalog.pg_control_system()).system_identifier::text "
                                    "FROM pg_catalog.pg_database WHERE datname=current_database()").fetchone()
            require(identity == (proof["databaseOid"],proof["systemIdentifier"]), "RESTORE_SOURCE")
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


def check_record(args):
    from uuid import UUID

    # The independently pinned verification binds the exact bytes even after
    # the original approval expires. No new admission is authorised here.
    raw = private(args.approval).read_bytes()
    operation = str(UUID(json.loads(raw, object_pairs_hook=unique)["operation"]))
    report = private(args.restore_report).read_bytes()
    pin = private(TRUST / "restore-verifications" / (operation + ".sha256"))
    require(pin.read_text("ascii").strip() == hashlib.sha256(report).hexdigest(), "RESTORE_REPORT_PIN")
    doc = json.loads(report, object_pairs_hook=unique)
    digest = hashlib.sha256(raw).hexdigest()
    require(doc["purpose"] == "pc3-independent-restore/v1" and doc["operation"] == operation
            and doc["approvalSHA256"] == digest and doc["restoreResult"] == "verified", "RESTORE_REPORT")
    with psycopg.connect("", autocommit=True, connect_timeout=5) as conn:
        return record.reconcile(conn, operation, digest, source=(doc["databaseOid"], doc["systemIdentifier"]))


class CheckParser(argparse.ArgumentParser):
    def error(self, message):
        print("INDETERMINATE")
        raise SystemExit(2)


def main():
    parser_type = CheckParser if sys.argv[1:2] == ["reconcile"] else argparse.ArgumentParser
    parser = parser_type(description=__doc__, allow_abbrev=False)
    actions = parser.add_subparsers(dest="action", required=True)
    check = actions.add_parser("reconcile", allow_abbrev=False,
                               help="Read the first record after closing the inspection window.")
    check.add_argument("--approval", type=Path, required=True)
    check.add_argument("--restore-report", type=Path, required=True)
    review = actions.add_parser("review-scan", allow_abbrev=False)
    for option in ("approval", "guard-key", "capture-dir"):
        review.add_argument("--" + option, type=Path, required=True)
    for name in ("baseline", "seal", "insert"):
        sub = actions.add_parser(name, allow_abbrev=False)
        sub.add_argument("--capture-dir", type=Path)
        sub.add_argument("--inventory", type=Path, required=True)
        sub.add_argument("--generation", type=int, required=True)
        sub.add_argument("--guard-key", type=Path, required=True)
        for option in ("approval", "signature", "restore-report", "independent-backup"):
            sub.add_argument("--" + option, type=Path, required=True)
        sub.add_argument("--backup-sha256", required=True)
        if name != "insert":
            sub.add_argument("--output", type=Path, required=True)
        if name != "baseline":
            sub.add_argument("--recovery", type=Path, required=True)
        if name == "seal":
            sub.add_argument("--before", type=Path, required=True)
        if name == "insert":
            for option in ("sealed", "attempts"):
                sub.add_argument("--" + option, type=Path, required=True)
            sub.add_argument("--confirm", choices=[record.CONFIRM], required=True)
    args = parser.parse_args()
    if args.action == "reconcile":
        try:
            result = check_record(args)
            status = {"RECORDED_FULL_RESTORE_CLOSED": 0, "ABSENT_REQUIRES_NEW_ATTEMPT": 10}[result]
        except Exception:
            # Do not expose identifiers, paths or database diagnostics.
            print("INDETERMINATE")
            return 2
        print(result)
        return status
    try:
        if args.action == "review-scan":
            with psycopg.connect("", connect_timeout=5) as inspector:
                inspector.execute("SET TRANSACTION READ ONLY")
                review_scan(inspector, args.capture_dir, private(args.guard_key).read_bytes(),
                            private(args.approval).read_bytes())
            print("RESTART_FROM_BASELINE_ONLY")
            return 0
        run(args)
    except (Refused, InvalidSignature, ValueError, KeyError, OSError, psycopg.Error) as error:
        code = error.code if isinstance(error, Refused) else type(error).__name__
        print("First-record admission refused (" + code + ").")
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
