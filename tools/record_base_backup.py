"""Take, verify, encrypt and record one physical base backup of the operating database.

``record_off_site_backup.py`` binds an off-site copy to an existing *verified* backup, and on-site
point-in-time evidence accepts only the kind ``base``. This is the command that records that source.
It never accepts a file someone else encrypted: nobody can tell what is inside one without the key.
It makes the encrypted file itself, in one run, so that the chain below has no gap:

1. ``pg_basebackup`` (plain format, WAL included, SHA-256 manifest, a label of this run) from the
   running database container, with the programs of that container's own image;
2. every file of the backup is hashed, then ``pg_verifybackup`` checks the backup against its
   manifest and reads its WAL;
3. the tar stream given to ``age`` is built from those files. While each one is read into the
   stream it is hashed again and has to equal both step 2 and PostgreSQL's manifest, and the file
   list has to be the same. So what is encrypted is what PostgreSQL verified;
4. the output of ``age`` is hashed as it arrives, and the finished file is read again before it is recorded.

The cluster, timeline, WAL range and both times come from PostgreSQL: the control file, the manifest,
``backup_label`` and the backup history file the server wrote for this label have to agree, and the
database that receives the record has to be the server the backup came from.

Only the public recipient of ``age`` is given. This command cannot open its own result; that the
file decrypts to ``plaintextSha256`` is shown where the key is, at the restore.

**Plaintext on disk.** ``pg_verifybackup`` needs the files, so they exist under ``--work`` in
``plain-<id>`` from step 1 to the end of step 3 and are removed before anything is recorded, also after
an error or after termination signals, however many arrive. After a kill or a power loss they stay; the next run with the same
``--work`` removes them first, or remove the ``plain-*`` directories there by hand. Removing a file does
not erase the disk blocks: use a tmpfs for ``--work`` when the database fits in memory.

**What stays.** ``<name>.tar.age`` and, next to it, ``<name>/backup_label``: PostgreSQL's label with the WAL
position and the start time, and no data. WAL archiving has to be on already: without it PostgreSQL drops the history file this command compares, and
the backup could not be recovered to a later time. The directory of ``--out`` is therefore what
``pitr_archive_retention.py --backups`` and the S12 collector's ``--pitr-backups`` read. The label is written
only after the record exists, because WAL is kept or dropped by it; a missing one keeps more WAL, and
repeating the command writes it again. When the retention tool removes an old backup it removes that
directory only; ``<name>.tar.age``, its off-site copy and the records stay and are a separate decision.

**Repeating.** With the same tenant, ``--location-ref`` and ``--out`` the recorded file is read again and
the existing record is returned unchanged (``replayed``). A file at ``--out`` without a record is what an
interrupted run left; it is refused, never adopted. The record, its verification and the audit
event are one transaction.

Linux, as the owner of ``--work`` and of the directory of ``--out`` (both private, 0700), with access to
Docker. The DSN comes from an environment variable (``--dsn-env``). Exit 0: recorded or replayed. 1:
refused. 2: could not run. Neither 1 nor 2 leaves a record, except when the connection was lost during the
commit itself or the label could not be written after it: the message then says to repeat the same command,
which shows whether it was recorded. From the commit on, termination signals are ignored and the run ends by itself; if the
database never answers the commit, only a kill ends it. The plaintext is gone by then.
"""

from __future__ import annotations

import argparse
import datetime as dt
import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import signal
import stat
import subprocess
import sys
import tarfile
import threading
import uuid

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "src"), str(ROOT / "tools")]

from pitr_archive_retention import parse_backup_label  # noqa: E402

CHUNK = 1024 * 1024
RECIPIENT = re.compile(r"age1[02-9ac-hj-np-z]{58}")
NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,199}")
#: What pg_basebackup writes after or outside its manifest (pg_verifybackup's own exceptions).
UNLISTED = ("backup_manifest", "pg_wal/")
AUDIT = "backup.base_recorded"
#: What the command prints, first time and when repeated; the audit event holds the same values.
RESULT = ("systemIdentifier", "timeline", "startLsn", "stopLsn", "startedAt", "completedAt", "backupLabel", "manifestSha256",
          "plaintextSha256", "plaintextBytes", "sha256", "bytes")
FACTS = """SELECT (SELECT system_identifier::text FROM pg_control_system()), pg_postmaster_start_time()::text,
    ('x'||left(pg_walfile_name(pg_current_wal_lsn()),8))::bit(32)::int, pg_is_in_recovery()"""


class Refused(Exception):
    """A fixed sentence that is safe to print."""


class Unavailable(Exception):
    """The run could not be carried out."""


def need(condition, reason: str) -> None:
    if not condition:
        raise Refused(reason)


def private(path: Path) -> Path:
    need(path.is_absolute() and Path(os.path.realpath(path)) == path and path.is_dir(),
         "--work and the directory of --out must be existing absolute directories without links")
    info = path.stat()
    need(info.st_uid == os.geteuid() and not stat.S_IMODE(info.st_mode) & 0o077,
         "--work and the directory of --out must be private directories of this account (0700)")
    return path


def lock(directory: Path):
    handle = os.open(directory / ".record-base-backup.lock", os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600)
    try:
        fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        os.close(handle)
        raise Refused("another run is using that directory") from None
    return handle


def sync(directory: Path) -> None:
    handle = os.open(directory, os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.fsync(handle)
    finally:
        os.close(handle)


# ------------------------------------------------------------------ the database container


def docker(*arguments: str, what: str, check: bool = True) -> str:
    # Its own session: a Ctrl-C or a closed terminal reaches this command only, which then cleans up.
    done = subprocess.run(["docker", *arguments], stdin=subprocess.DEVNULL, capture_output=True, text=True, start_new_session=True)
    if check and done.returncode:
        # File names and PostgreSQL's reason; no password is ever given to these programs.
        print(done.stderr[-1500:], file=sys.stderr)
        raise Refused(f"{what} failed")
    return done.stdout


def helper(work: Path) -> str:
    return "sv-base-backup-" + hashlib.sha256(str(work).encode()).hexdigest()[:16]


def stop_helper(work: Path) -> None:
    docker("rm", "-f", helper(work), what="removing the helper", check=False)


class Server:
    """The running database container, and one-shot programs of the same image in its network."""

    def __init__(self, name: str, work: Path):
        need(NAME.fullmatch(name), "the container name is not valid")
        self.id, self.image, running = docker(
            "inspect", "--type", "container", "-f", "{{.Id}} {{.Image}} {{.State.Running}}", name,
            what="reading the database container").split()
        need(running == "true", "the database container is not running")
        environment = docker("inspect", "--type", "container", "-f", "{{range .Config.Env}}{{println .}}{{end}}",
                             self.id, what="reading the database container").splitlines()
        self.user = next((e.split("=", 1)[1] for e in environment if e.startswith("POSTGRES_USER=")), "postgres")
        self.work = work

    def sql(self, query: str) -> list[str]:
        out = docker("exec", self.id, "psql", "-XAtq", "-v", "ON_ERROR_STOP=1", "-U", self.user, "-d", "postgres", "-c", query,
                     what="asking the database container")
        return out.rstrip("\n").split("|")

    def program(self, *command: str, network: bool = False) -> str:
        stop_helper(self.work)
        return docker("run", "--rm", "--name", helper(self.work), "--pull", "never", "--user", f"{os.geteuid()}:{os.getegid()}",
                      "--network", f"container:{self.id}" if network else "none", "-v", f"{self.work}:/work",
                      "-e", "LC_ALL=C", self.image, *command, what=command[0])


# ------------------------------------------------------------------ the backup's files


def tree(root: Path) -> dict[str, int]:
    """Every file with its size, and every directory (``name/``). Anything else is refused."""
    found: dict[str, int] = {}
    for folder, directories, files in os.walk(root):
        base = Path(folder)
        for name in directories + files:
            path = base / name
            relative, info = path.relative_to(root).as_posix(), path.lstat()
            if stat.S_ISDIR(info.st_mode):
                found[relative + "/"] = 0
            else:
                need(stat.S_ISREG(info.st_mode), "the backup holds a link or a special file (tablespaces are not supported)")
                found[relative] = info.st_size
    return found


class Reader:
    """One file on its way into the tar stream, or to a hash."""

    def __init__(self, path: Path):
        self.stream = os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW), "rb")
        self.digest, self.size = hashlib.sha256(), 0

    def read(self, count: int = CHUNK) -> bytes:
        data = self.stream.read(count)
        self.digest.update(data)
        self.size += len(data)
        return data

    def finish(self) -> str:
        while self.read():
            pass
        self.stream.close()
        return self.digest.hexdigest()


def fingerprint(root: Path) -> dict[str, tuple[int, str]]:
    return {name: (size, "" if name.endswith("/") else Reader(root / name).finish()) for name, size in tree(root).items()}


def listed(manifest: dict, files: dict[str, tuple[int, str]]) -> None:
    """PostgreSQL's manifest and the files agree one to one, byte for byte."""
    named = {}
    for entry in manifest["Files"]:
        name = entry["Path"] if "Path" in entry else bytes.fromhex(entry["Encoded-Path"]).decode("utf-8")
        need(entry.get("Checksum-Algorithm") == "SHA256" and name not in named, "the manifest is not a SHA-256 manifest")
        named[name] = (entry["Size"], entry["Checksum"])
    present = {n: v for n, v in files.items() if not n.endswith("/") and not n.startswith(UNLISTED)}
    need(named == present, "the files are not those of PostgreSQL's manifest")


def lsn(value: str) -> int:
    high, low = value.split("/")
    return (int(high, 16) << 32) + int(low, 16)


def fields(text: str) -> dict[str, str]:
    return dict(line.split(": ", 1) for line in text.splitlines() if ": " in line)


def label_of(out: Path) -> Path:
    return out.with_name(out.name.removesuffix(".tar.age")) / "backup_label"


def keep_label(out: Path, text: str) -> None:
    """Leave PostgreSQL's label where the WAL retention tool looks for a base backup."""
    label = label_of(out)
    if os.path.lexists(label):
        need(label.is_file() and not label.is_symlink() and label.read_text(encoding="utf-8") == text, "the kept backup label is of another backup")
        return
    try:
        label.parent.mkdir(mode=0o700, exist_ok=True)
        fresh = label.with_name(".backup_label.partial")
        with open(fresh, "w", encoding="utf-8", newline="\n") as stream:
            stream.write(text)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(fresh, label)
        sync(label.parent)
        sync(out.parent)
    except OSError:
        raise Unavailable("the backup is recorded, but its label could not be written; repeat the same command") from None


def examine(server: Server, plain: Path, label: str, before: dict) -> dict:
    """What PostgreSQL says about this backup, from four places that have to agree."""
    raw = (plain / "backup_manifest").read_bytes()
    manifest = json.loads(raw)
    ranges = manifest["WAL-Ranges"]
    need(len(ranges) == 1, "the backup spans more than one timeline")
    timeline, start, stop = ranges[0]["Timeline"], ranges[0]["Start-LSN"], ranges[0]["End-LSN"]
    control = {k: v.strip() for k, v in (line.split(":", 1) for line in server.program(
        "pg_controldata", "-D", f"/work/{plain.name}").splitlines() if ":" in line)}
    need(control["Database system identifier"] == before["system"], "the backup is of another cluster")
    need(timeline == before["timeline"], "the backup is of another timeline")

    text = (plain / "backup_label").read_text(encoding="utf-8")
    named = fields(text)
    try:
        parse_backup_label(text)
    except ValueError:
        raise Refused("the start time in the backup label is not in UTC or a numeric offset: see log_timezone") from None
    segment = int(control["Bytes per WAL segment"])
    history_name = (f"{timeline:08X}{lsn(start) // segment // (0x100000000 // segment):08X}"
                    f"{lsn(start) // segment % (0x100000000 // segment):08X}.{lsn(start) % segment:08X}.backup")
    data = server.sql("SELECT current_setting('data_directory')")[0]
    history = fields(docker("exec", server.id, "cat", f"{data}/pg_wal/{history_name}", what="reading the server's backup history file"))
    for source in (named, history):
        need(source["LABEL"] == label and source["BACKUP FROM"] == "primary"
             and source["START WAL LOCATION"].split()[0] == start and int(source["START TIMELINE"]) == timeline,
             "the backup label or the server's backup history is of another backup")
    need(named["START TIME"] == history["START TIME"], "the start time differs from the server's backup history")
    need(history["STOP WAL LOCATION"].split()[0] == stop and int(history["STOP TIMELINE"]) == timeline and lsn(start) < lsn(stop),
         "the WAL range differs from the server's backup history")
    times = [history["START TIME"], history["STOP TIME"]]
    need(all(re.fullmatch(r"[0-9: +A-Za-z-]{19,40}", t) for t in times), "the server's backup times cannot be read")
    begun, ended, now, reached = server.sql(
        f"SELECT extract(epoch FROM '{times[0]}'::timestamptz)::bigint, extract(epoch FROM '{times[1]}'::timestamptz)::bigint,"
        f" extract(epoch FROM clock_timestamp()), pg_current_wal_flush_lsn() >= '{stop}'::pg_lsn")
    # The history file has whole seconds.
    need(int(before["clock"]) <= int(begun) <= int(ended) <= float(now) and reached == "t", "the backup's times or WAL do not fit this run")
    return {"systemIdentifier": before["system"], "timeline": timeline, "startLsn": start, "stopLsn": stop,
            "startedAt": dt.datetime.fromtimestamp(int(begun), dt.timezone.utc),
            "completedAt": dt.datetime.fromtimestamp(int(ended), dt.timezone.utc),
            "backupLabel": text, "manifestSha256": hashlib.sha256(raw).hexdigest(), "manifest": manifest}


# ------------------------------------------------------------------ encryption


class Pipe:
    """What ``age`` is given, hashed on the way."""

    def __init__(self, stream):
        self.stream, self.digest, self.size = stream, hashlib.sha256(), 0

    def write(self, data: bytes) -> int:
        if self.stream is None:  # given up: tarfile still flushes when it is closed after an error
            return len(data)
        self.stream.write(data)
        self.digest.update(data)
        self.size += len(data)
        return len(data)


def encrypt(age: str, recipient: str, plain: Path, verified: dict, partial: Path) -> dict:
    """Stream exactly the verified files through ``age`` into ``partial``."""
    need(tree(plain) == {name: size for name, (size, _sha) in verified.items()}, "the backup changed after PostgreSQL verified it")
    output = os.fdopen(os.open(partial, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600), "wb")
    with output, subprocess.Popen([age, "-r", recipient], stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                                  start_new_session=True) as process:
        sealed = {"digest": hashlib.sha256(), "size": 0, "error": None}

        def drain():
            try:
                while data := process.stdout.read(CHUNK):
                    output.write(data)
                    sealed["digest"].update(data)
                    sealed["size"] += len(data)
                output.flush()
                os.fsync(output.fileno())
            except OSError as error:
                sealed["error"] = error
                process.kill()

        writer = threading.Thread(target=drain)
        writer.start()
        pipe, code = Pipe(process.stdin), None
        try:
            with tarfile.open(fileobj=pipe, mode="w|", format=tarfile.PAX_FORMAT, bufsize=CHUNK) as archive:
                try:
                    for name in sorted(verified):
                        size, digest = verified[name]
                        path = plain / name
                        entry = tarfile.TarInfo(name.rstrip("/"))
                        info = path.lstat()
                        entry.mode, entry.mtime = stat.S_IMODE(info.st_mode), int(info.st_mtime)
                        if name.endswith("/"):
                            entry.type = tarfile.DIRTYPE
                            archive.addfile(entry)
                            continue
                        entry.size, reader = size, Reader(path)
                        archive.addfile(entry, reader)
                        need(reader.finish() == digest and reader.size == size, "the backup changed after PostgreSQL verified it")
                except BaseException:
                    pipe.stream = None
                    process.kill()
                    raise
            process.stdin.close()
            code = process.wait()
        except BrokenPipeError:
            pass  # age is gone: judged below
        except OSError:
            process.kill()
            raise Refused("the backup changed after PostgreSQL verified it") from None
        except BaseException:
            process.kill()
            raise
        finally:
            try:
                process.stdin.close()
            except OSError:
                pass
            writer.join()
        if sealed["error"]:
            raise Unavailable("the encrypted file could not be written")
        need(code == 0 and sealed["size"] > pipe.size, "age failed")
    return {"plaintextSha256": pipe.digest.hexdigest(), "plaintextBytes": pipe.size,
            "sha256": sealed["digest"].hexdigest(), "bytes": sealed["size"]}


# ------------------------------------------------------------------ the record


class Ledger:
    def __init__(self, dsn: str, tenant: uuid.UUID, location: str, actor: str):
        from psycopg.conninfo import conninfo_to_dict
        from sqlalchemy import create_engine
        from sqlalchemy.engine import URL
        from sqlalchemy.orm import sessionmaker

        self.engine = (create_engine(dsn, future=True) if dsn.startswith("postgresql+psycopg://") else
                       create_engine(URL.create("postgresql+psycopg"), connect_args=conninfo_to_dict(dsn), future=True))
        self.factory = sessionmaker(self.engine, future=True, expire_on_commit=False)
        self.tenant, self.location, self.actor = tenant, location, actor

    def begin(self, session):
        """The tenant and location locks of the off-site records, so that neither tool sees half of the other."""
        from sqlalchemy import select, text
        from saintvision.db.models import User
        from saintvision.services import off_site_backup as shared

        need(session.execute(text("SHOW transaction_isolation")).scalar_one() == "read committed", "a READ COMMITTED connection is required")
        session.execute(text("SELECT pg_advisory_xact_lock_shared(:key)"), {"key": shared.tenant_lock_key(self.tenant)})
        session.execute(text("SELECT pg_advisory_xact_lock(:key)"), {"key": shared.location_lock_key(self.tenant, self.location)})
        need(session.scalar(select(User.user_id).where(User.tenant_id == self.tenant, User.user_id == self.actor, User.status == "active")),
             "--actor is not an active user of --tenant")

    def same_server(self, session, facts: dict) -> None:
        from sqlalchemy import text

        system, started, timeline, recovering = session.execute(text(FACTS)).one()
        need((system, timeline, recovering) == (facts["system"], facts["timeline"], False)
             and session.execute(text("SELECT CAST(:t AS timestamptz) = pg_postmaster_start_time()"), {"t": facts["started"]}).scalar_one(),
             "the DSN is not the server of that container")

    def existing(self, session):
        from sqlalchemy import select
        from saintvision.db.models import BackupRecord

        rows = session.scalars(select(BackupRecord).where(
            BackupRecord.tenant_id == self.tenant, BackupRecord.location_ref == self.location)).all()
        need(len(rows) <= 1, "that location has more than one record")
        return rows[0] if rows else None


def replay(ledger: Ledger, session, out: Path) -> dict | None:
    """An earlier record of this location, checked against the file again and never changed."""
    from sqlalchemy import select
    from saintvision.db.models import AuditEvent
    from saintvision.services import verification
    from saintvision.storage.readroot import ReadRoot

    row = ledger.existing(session)
    if row is None:
        need(not os.path.lexists(label_of(out).parent), "a directory of that backup's name is already next to --out")
        need(not os.path.lexists(out), "a file without a record is at --out: an interrupted run left it. Remove it and run again")
        return None
    need(row.kind == "base" and not row.off_site and row.verified, "that location is recorded as another kind of backup")
    need(os.path.lexists(out), "that location is recorded but its file is missing")
    seen = verification.hash_file(out, allowed_root=ReadRoot(out.parent))
    need(seen.matches(expected_sha256=row.checksum_sha256, expected_size=row.byte_size), "the file is not the recorded one")
    details = session.scalars(select(AuditEvent.detail).where(
        AuditEvent.tenant_id == ledger.tenant, AuditEvent.action == AUDIT, AuditEvent.target_id == row.backup_id)).all()
    need(len(details) == 1 and details[0]["sha256"] == row.checksum_sha256, "that backup was not recorded by this command")
    keep_label(out, details[0]["backupLabel"])
    return {"status": "replayed", "backupId": row.backup_id, **{name: details[0][name] for name in RESULT}}


class Leftovers:
    """What an unfinished run has on disk.

    A termination signal raises once and the later ones are ignored (``Stop``), so it can break off one call of
    ``clean`` and no more. Every use is therefore two nested ``finally`` clauses: one of them completes.
    """

    def __init__(self, work: Path, partial: Path, out: Path):
        self.work, self.partial, self.out = work, partial, out
        #: The inode of a file that was published but is not recorded yet.
        self.published: tuple[int, int] | None = None

    def plaintext(self) -> None:
        # The helper first: it could still be writing there.
        try:
            stop_helper(self.work)
        except OSError:
            pass
        for left in self.work.glob("plain-*"):
            shutil.rmtree(left, ignore_errors=True)
        if any(self.work.glob("plain-*")):
            print("plaintext is left: remove the plain-* directories in --work", file=sys.stderr)

    def none(self) -> None:
        need(not any(self.work.glob("plain-*")), "plaintext could not be removed: remove the plain-* directories in --work")

    def clean(self) -> None:
        self.plaintext()
        if self.published and os.path.lexists(self.out) and identity(self.out) == self.published:
            self.out.unlink()
        self.partial.unlink(missing_ok=True)


def identity(path: Path) -> tuple[int, int]:
    info = path.lstat()
    return info.st_dev, info.st_ino


def run(args) -> dict:
    from saintvision.db.session import tenant_scope
    from saintvision.services import off_site_backup

    need(RECIPIENT.fullmatch(args.recipient), "--recipient must be one public age recipient (age1...)")
    need(off_site_backup.MIN_RETENTION_DAYS <= args.retention_days <= off_site_backup.MAX_RETENTION_DAYS, "--retention-days is out of range")
    location, out = args.location_ref, args.out
    need(NAME.fullmatch(out.name) and out.name.endswith(".tar.age"), "--out must be a file name ending in .tar.age")
    need(re.fullmatch(r"[A-Za-z0-9._:/-]{3,1024}", location) and location.endswith("/" + out.name),
         "--location-ref must be a plain reference ending in /<file name of --out>")
    try:
        tenant = uuid.UUID(args.tenant)
    except ValueError:
        raise Refused("--tenant is not a UUID") from None
    dsn = os.environ.get(args.dsn_env)
    if not dsn:
        raise Unavailable(f"{args.dsn_env} is not set")
    work, parent = private(args.work), private(out.parent)
    locks = [lock(directory) for directory in sorted({work, parent})]
    ledger = Ledger(dsn, tenant, location, args.actor)
    left = Leftovers(work, parent / f".{out.name}.partial", out)
    try:
        try:
            # Under the lock these belong to a run that is over.
            left.clean()
            left.none()
            with ledger.factory() as session, session.begin(), tenant_scope(session, tenant):
                ledger.begin(session)
                if found := replay(ledger, session, out):
                    return found
            return take(args, ledger, left)
        finally:
            left.clean()
    finally:
        left.clean()
        ledger.engine.dispose()
        for handle in locks:
            os.close(handle)


def take(args, ledger: Ledger, left: Leftovers) -> dict:
    work, parent = left.work, left.out.parent
    server = Server(args.container, work)
    system, started, timeline, recovering = server.sql(FACTS)
    clock, size = server.sql("SELECT extract(epoch FROM date_trunc('second',clock_timestamp()))::bigint, sum(pg_database_size(oid)) FROM pg_database")
    before = {"system": system, "started": started, "timeline": int(timeline), "clock": clock}
    need(recovering == "f", "the container is a standby")
    with ledger.factory() as session, session.begin():
        ledger.same_server(session, before)
    need(server.sql("SELECT current_setting('archive_mode')") != ["off"], "archive_mode is off: turn on WAL archiving before taking a base backup")
    for directory in (work, parent):
        need(shutil.disk_usage(directory).free > 2 * int(size) + 1024 ** 3, "less than twice the database size plus 1 GiB is free")

    token = uuid.uuid4().hex
    plain, label = work / f"plain-{token}", f"saintvision-base-{token}"
    try:
        plain.mkdir(mode=0o700)
        server.program("pg_basebackup", "-h", "127.0.0.1", "-U", server.user, "--no-password", "-D", f"/work/{plain.name}",
                       "-F", "p", "-X", "stream", "-c", "fast", "--manifest-checksums=SHA256", "-l", label, network=True)
        verified = fingerprint(plain)
        server.program("pg_verifybackup", "--quiet", "--exit-on-error", f"/work/{plain.name}")
        facts = examine(server, plain, label, before)
        listed(facts.pop("manifest"), verified)
        sealed = encrypt(args.age, args.recipient, plain, verified, left.partial)
    finally:
        left.plaintext()  # and again in run()
    left.none()
    return record(args, ledger, before, facts, sealed, label, len(verified), left, server.image)


def record(args, ledger: Ledger, before: dict, facts: dict, sealed: dict, label: str, entries: int, left: Leftovers, image: str) -> dict:
    """Publish the file and write the row, its verification and the audit event together."""
    from saintvision.db.session import tenant_scope
    from saintvision.services import audit as audit_service
    from saintvision.services import pilot, verification
    from saintvision.storage.readroot import ReadRoot

    out, tenant, committing = args.out, ledger.tenant, False
    try:
        with ledger.factory() as session:
            with session.begin(), tenant_scope(session, tenant):
                ledger.begin(session)
                ledger.same_server(session, before)
                need(ledger.existing(session) is None, "that location was recorded meanwhile")
                left.published = identity(left.partial)
                os.link(left.partial, out, follow_symlinks=False)
                left.partial.unlink()
                sync(out.parent)
                now = dt.datetime.now(dt.timezone.utc)
                row = pilot.record_backup(session, tenant_id=tenant, kind="base", location_ref=ledger.location, now=facts["startedAt"],
                                          off_site=False, byte_size=sealed["bytes"], retention_days=args.retention_days)
                row.completed_at = facts["completedAt"]
                verification.verify_backup_bytes(session, tenant_id=tenant, backup_id=row.backup_id, path=out, now=now,
                                                 allowed_root=ReadRoot(out.parent), expected_sha256=sealed["sha256"])
                body = {**facts, **sealed, "startedAt": facts["startedAt"].isoformat(), "completedAt": facts["completedAt"].isoformat()}
                audit_service.record_event(
                    session, now=now, actor_type="user", actor_id=args.actor, action=AUDIT, outcome="allow", tenant_id=tenant,
                    target_type="backup_record", target_id=row.backup_id,
                    detail={**body, "locationRef": ledger.location, "label": label, "entries": entries, "postgresImage": image,
                            "verifiedWith": "pg_verifybackup", "encryptedWith": "age",
                            "recipientSha256": hashlib.sha256(args.recipient.encode()).hexdigest()})
                session.flush()
                Stop.ignored = True  # the few steps left are the commit and the label
                committing, left.published = True, None
    except Exception:
        if committing:
            raise Unavailable("the connection ended during the commit; repeat the same command to see whether it was recorded") from None
        raise
    keep_label(out, body["backupLabel"])
    return {"status": "recorded", "backupId": row.backup_id, **body}


class Stop:
    """Termination signals: the first one ends the run, the later ones must not end its cleaning."""

    ignored = False

    @classmethod
    def handle(cls, _signal, _frame) -> None:
        if not cls.ignored:
            cls.ignored = True
            raise Unavailable("stopped by a signal")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n", 1)[0], allow_abbrev=False)
    parser.add_argument("--tenant", required=True, help="tenant UUID")
    parser.add_argument("--actor", required=True, help="user ID of the operator")
    parser.add_argument("--container", required=True, help="the running database container")
    parser.add_argument("--recipient", required=True, help="public age recipient; never an identity")
    parser.add_argument("--work", required=True, type=Path, help="private directory for the short-lived plaintext")
    parser.add_argument("--out", required=True, type=Path, help="encrypted file to create, <name>.tar.age")
    parser.add_argument("--location-ref", required=True, help="reference of the file, ending in /<name>.tar.age")
    parser.add_argument("--retention-days", type=int, default=35)
    parser.add_argument("--age", default="/usr/bin/age")
    parser.add_argument("--dsn-env", default="INV_BASE_BACKUP_DSN")
    args = parser.parse_args(argv)
    for number in (signal.SIGTERM, signal.SIGHUP, signal.SIGINT):
        signal.signal(number, Stop.handle)
    from sqlalchemy.exc import SQLAlchemyError
    from saintvision.errors import InvError
    try:
        body, code = run(args), 0
    except Refused as error:
        body, code = {"status": "refused", "reason": str(error)}, 1
    except InvError as error:
        body, code = {"status": "refused", "reason": error.message}, 1
    except Unavailable as error:
        body, code = {"status": "unavailable", "reason": str(error)}, 2
    except (SQLAlchemyError, OSError, ValueError, KeyError) as error:
        # Driver messages can carry connection values.
        body, code = {"status": "unavailable", "reason": type(error).__name__}, 2
    print(json.dumps(body, sort_keys=True))
    return code


if __name__ == "__main__":
    raise SystemExit(main())
