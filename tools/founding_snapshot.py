"""PC3 before 01b: read one 0074 snapshot for the independent PC4 rehearsal.

Run as root on Linux, with a private parent outside Git. Only the two published
files travel. Keep the printed hashes separately. A capture never creates a DB,
a role or a container. After an interruption, status --backup PATH shows the
partial directory and a confirmation for cleanup --backup PATH --confirm HASH.
Cleanup never removes the published backup. PC4 owns its restore and cleanup.
"""
import argparse
from contextlib import contextmanager
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import re
import signal
import stat
import subprocess
import sys
import time
from uuid import UUID

import psycopg

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
from node_transition_approval import require, secure
from rehearse_lan_upgrade import inventory, retain_snapshot, SNAPSHOT_LIMITS

SECONDS = 30
DUMP = "/usr/lib/postgresql/16/bin/pg_dump"
REVISION = "0074_device_withdrawal"
PART = ".s3-partial"


def private(path, directory=False):
    info = secure(path).lstat()
    kind = stat.S_ISDIR(info.st_mode) if directory else stat.S_ISREG(info.st_mode) and info.st_nlink == 1
    require(kind and stat.S_IMODE(info.st_mode) == (0o700 if directory else 0o600), "private input required")
    return info


def staging(backup):
    require(backup.is_absolute() and backup.parts[1:2] in (("root",), ("srv",))
            and len(backup.parts) >= 4 and ROOT not in backup.parents
            and all(re.fullmatch("[A-Za-z0-9_.-]+", s) and s not in ("..", "public")
                    for s in backup.parts[1:]) and not backup.name.endswith(PART), "backup path")
    private(backup.parent, True)
    return backup.with_name(backup.name + PART)


def ownership(partial):
    info = private(partial, True)
    return json.dumps(["founding-snapshot-v1", str(partial), info.st_dev, info.st_ino]).encode()


def publish(partial, backup, archive, metadata, fd):
    partial.mkdir(mode=0o700)
    with (partial / "owner").open("xb") as marker:
        marker.write(ownership(partial))
        marker.flush()
        os.fsync(marker.fileno())
    payload = partial / "payload"
    retain_snapshot(payload, archive, metadata)
    pin = hashlib.sha256((payload / "manifest.json").read_bytes()).hexdigest()
    require(not os.path.lexists(backup), "destination appeared")
    payload.rename(backup)
    os.fsync(fd)
    (partial / "owner").unlink()
    partial.rmdir()
    os.fsync(fd)
    return pin


def leftovers(backup, partial, confirm=None):
    published = os.path.lexists(backup)
    result = dict(published=published, partial=False)
    if not os.path.lexists(partial):
        require(confirm is None, "nothing to clean")
        return result
    expected = ownership(partial)
    marker = partial / "owner"
    require(private(marker).st_size == len(expected) and marker.read_bytes() == expected,
            "unrecognized staging area")
    payload = partial / "payload"
    require(set(partial.iterdir()) <= {marker, payload}, "unknown staging contents")
    files = []
    identity = [expected.decode(), partial.stat().st_ctime_ns, marker.stat().st_ino]
    if os.path.lexists(payload):
        require(not published, "unexpected payload after publication")
        info = private(payload, True)
        identity.extend([info.st_ino, info.st_ctime_ns])
        files = sorted(payload.iterdir())
        require({f.name for f in files} <= SNAPSHOT_LIMITS.keys(), "unknown partial contents")
        for f in files:
            item = private(f)
            identity.append([f.name, item.st_ino, item.st_size, item.st_ctime_ns])
    token = hashlib.sha256(json.dumps(identity).encode()).hexdigest()
    if confirm is None:
        return dict(result, partial=True, path=str(partial), files=[f.name for f in files], confirm=token)
    require(confirm == token, "cleanup selection changed")
    for f in files:
        f.unlink()
    if payload.exists():
        payload.rmdir()
    marker.unlink()
    partial.rmdir()
    return dict(result, cleaned=True)


@contextmanager
def deadline():
    def expired(*_):
        raise TimeoutError("snapshot deadline")

    previous = signal.signal(signal.SIGALRM, expired)
    signal.alarm(SECONDS)
    try:
        yield time.monotonic() + SECONDS
    finally:
        signal.alarm(0)
        signal.signal(signal.SIGALRM, previous)


def dump(snapshot, until):
    # Stream a bounded archive through a pipe. GNU timeout also
    # bounds the independent pg_dump session if its Python parent disappears.
    remaining = until - time.monotonic()
    require(remaining > 1, "snapshot deadline")
    limit = SNAPSHOT_LIMITS["snapshot.dump"]
    with subprocess.Popen(["/usr/bin/timeout", "-k", "1s", f"{remaining:.3f}s", DUMP, "-w", "-Fc",
                           "--lock-wait-timeout=2s", "--snapshot", snapshot],
                          stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                          stderr=subprocess.DEVNULL, start_new_session=True) as proc:
        try:
            data = proc.stdout.read(limit + 1)
            require(0 < len(data) <= limit, "archive size")
            require(proc.wait() == 0 and data.startswith(b"PGDMP"), "dump failed")
            return data
        finally:
            if proc.poll() is None:
                try:
                    os.killpg(proc.pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass


def extract(args):
    require(re.fullmatch("[A-Za-z0-9_.-]{1,64}", args.service), "service name")
    for path in (args.service_file, args.pass_file):
        private(path)
    for value in (args.tenant, args.epoch):
        require(str(UUID(value)) == value, "invalid scope")
    for key in list(os.environ):
        if key.startswith("PG"):
            del os.environ[key]
    os.environ.update(PGSERVICE=args.service, PGSERVICEFILE=str(args.service_file),
                      PGPASSFILE=str(args.pass_file), PGCONNECT_TIMEOUT="5",
                      PGOPTIONS="-c default_transaction_read_only=on -c lock_timeout=2s -c statement_timeout=30s")
    version = subprocess.check_output([DUMP, "--version"], stderr=subprocess.DEVNULL, timeout=5)
    require(b" 16." in version, "PG16 client")
    started = datetime.now(timezone.utc)
    with deadline() as until, psycopg.connect("", connect_timeout=5) as conn:
        conn.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
        conn.execute("SET LOCAL lock_timeout='2s'")
        conn.execute("SET LOCAL statement_timeout='10s'")
        conn.execute("SET LOCAL idle_in_transaction_session_timeout='30s'")
        conn.execute("SET LOCAL temp_file_limit='128MB'")
        require(conn.info.host in ("127.0.0.1", "::1") and conn.info.server_version // 10000 == 16
                and conn.execute("""
            SELECT current_database(),current_user,session_user,pg_is_in_recovery(),
                   current_setting('transaction_read_only'),to_regnamespace('sv_transition')
        """).fetchone() == ("saintvision", "postgres", "postgres", False, "on", None), "unexpected source")
        require(conn.execute("SELECT version_num FROM public.alembic_version").fetchall() == [(REVISION,)],
                "unexpected revision")
        require(conn.execute("SELECT epoch::text FROM inv.control_epoch WHERE singleton").fetchall()
                == [(args.epoch,)] and conn.execute(
                    "SELECT 1 FROM inv.nodes WHERE tenant_id=%s AND recovery_epoch=%s LIMIT 1",
                    (args.tenant, args.epoch)).fetchone(), "wrong tenant or epoch")
        snapshot = conn.execute("SELECT pg_export_snapshot()").fetchone()[0]
        columns, rows = inventory(conn)
        archive = dump(snapshot, until)
    return archive, dict(scope="local-pilot-database-snapshot", sourceHeads=[REVISION],
                         createdAt=started.isoformat(), columns=columns, sourceInventory=rows,
                         tenantId=args.tenant, recoveryEpoch=args.epoch)


def work(args):
    import fcntl

    require(os.geteuid() == 0, "root required")
    backup = args.backup
    partial = staging(backup)
    fd = os.open(backup.parent, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        if args.action != "capture":
            result = leftovers(backup, partial, getattr(args, "confirm", None))
            os.fsync(fd)
            return result
        require(not os.path.lexists(backup) and not os.path.lexists(partial), "new backup required")
        space = os.fstatvfs(fd)
        require(space.f_bavail * space.f_frsize >= sum(SNAPSHOT_LIMITS.values()) + 512 * 1024**2,
                "insufficient backup space")
        archive, metadata = extract(args)
        pin = publish(partial, backup, archive, metadata, fd)
        return dict(backup=str(backup), manifestSha256=pin, archiveSha256=hashlib.sha256(archive).hexdigest(),
                    archiveBytes=len(archive), restoreVerified=False)
    finally:
        os.close(fd)


def main():
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    actions = parser.add_subparsers(dest="action", required=True)
    for action in ("capture", "status", "cleanup"):
        sub = actions.add_parser(action, allow_abbrev=False)
        sub.add_argument("--backup", type=Path, required=True)
        if action == "capture":
            for key in ("service", "tenant", "epoch", "service-file", "pass-file"):
                sub.add_argument("--" + key, type=Path if key.endswith("-file") else str, required=True)
        if action == "cleanup":
            sub.add_argument("--confirm", required=True)
    args = parser.parse_args()
    os.umask(0o077)
    try:
        print(json.dumps(work(args), sort_keys=True))
    except Exception as exc:
        # Driver errors can contain private service data.
        print(f"Snapshot {args.action} stopped ({type(exc).__name__}). Check status before retry.", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
