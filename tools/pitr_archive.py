"""Turn continuous WAL archiving on for one operating PostgreSQL container, watch it, and turn it off.

The settings live inside the database (``ALTER SYSTEM``), so neither the container nor its Compose
definition changes: ``pc3-services.sh`` and ``recover_pc3_data.py`` keep recognising the container,
and a container recreated on the same volume keeps archiving.

    PostgreSQL --archive_command--> spool in the data volume --collect--> archive folder
                                                                     \\--age--> off-site folder

* The spool copy is removed only when the archive copy is on disk and hashes the same.
* The database comes first. When its disk has less than ``minFreeGiB`` left, the archive command
  stops keeping WAL and leaves ``<segment>.gap``. The database runs on; recovery across the gap is
  impossible, and ``status`` stays critical until a newer base backup exists.
* Every step of ``enable`` and ``disable`` leaves settings the server starts with.

Commands (all read ``--config``, a JSON file; docs/pitr-operations.md):

  check     what would stop ``enable``; changes nothing
  capacity  the disk that 7, 35 and the configured ``keepDays`` need, and since when WAL is unbroken; changes nothing
  enable    prepare the spool and store the settings; ``--restart`` also restarts the database
  verify    settings in force and WAL arriving; ``--switch`` closes a segment to see it arrive
  collect   move finished WAL out of the data volume and off-site (the timer runs this)
  status    alarms; exit 0 none, 1 alarm, 2 could not be read
  prune     WAL no kept base backup needs; ``--apply`` deletes it (WAL only, never a base backup)
  disable   remove the settings; ``--restart`` also restarts the database
  offsite-init   mark the off-site folder once; it must lie below the connection point, not be it

On the recovery PC, without a config:

  unpack    decrypt off-site WAL into a new folder
  recover   start a separate server from a base backup and WAL, at a target time or at ``latest``

No connection string, account or permission is needed: SQL runs inside the container over its own
socket. Output holds counts, times and WAL file names, never names of containers or folders.
"""

from __future__ import annotations

import argparse
import contextlib
import datetime as dt
import errno
import gzip
import hashlib
import json
import math
import os
from pathlib import Path
import re
import shutil
import stat
import subprocess
import sys
import time

sys.path.insert(0, str(Path(__file__).resolve().parent))
import pitr_archive_retention as retention  # noqa: E402

SPOOL = "sv_wal_spool"
MARK = ": sv-pitr-1;"
ARCHIVE_TIMEOUT = 300
SETTINGS = ("archive_command", "archive_timeout", "archive_mode")  # archive_mode last: it is what takes effect
OFFSITE_MARK = ".sv-wal-offsite"
GIB = 1024 ** 3
WARN_AGE, CRITICAL_AGE = 600, 900  # seconds; the recovery objective allows 15 minutes of loss
SEGMENT = retention.SEGMENT
WANTED = re.compile(r"[0-9A-F]{24}(\.[0-9A-F]{8}\.backup|\.partial)?|[0-9A-F]{8}\.history")
GAP = re.compile(r"([0-9A-F]{24})(\.[0-9A-F]{8}\.backup|\.partial)?\.gap|[0-9A-F]{8}\.history\.gap")
PRUNING = ".prune-unfinished"
GAPS = ".gaps.json"
CONFIG = {"container", "archive", "backups", "offsite", "recipient", "minFreeGiB", "keepDays"}


class Refused(Exception):
    """A fixed sentence. Never a name, a path or text from another program."""


def need(condition, reason: str) -> None:
    if not condition:
        raise Refused(reason)


def utc(seconds: float | None) -> str | None:
    return None if seconds is None else dt.datetime.fromtimestamp(seconds, dt.timezone.utc).isoformat()


def now() -> dt.datetime:
    return dt.datetime.now(dt.timezone.utc)


# ------------------------------------------------------------------ configuration and the container

def folder(value, what: str, *, private: bool = True) -> Path:
    path = Path(value)
    need(isinstance(value, str) and path.is_absolute() and path.is_dir() and not path.is_symlink(),
         f"{what}: an existing folder with an absolute path is required")
    if private and os.name != "nt":
        info = path.stat()
        need(info.st_uid == os.geteuid() and not info.st_mode & 0o077, f"{what}: must be owned by this account with mode 0700")
    return path


class Site:
    def __init__(self, path: Path):
        try:
            value = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            raise Refused("the configuration file cannot be read") from None
        need(isinstance(value, dict) and set(value) == CONFIG, "the configuration needs exactly: " + ", ".join(sorted(CONFIG)))
        need(isinstance(value["container"], str) and re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]*", value["container"]), "container name")
        floor = value["minFreeGiB"]
        need(type(floor) in (int, float) and 0 < floor < 10240, "minFreeGiB must be a positive number")
        self.keep_days = value["keepDays"]  # the only place that sets how long WAL is kept
        need(type(self.keep_days) is int and retention.DEFAULT_DAYS <= self.keep_days <= 366, "keepDays must be a whole number of days, seven or more")
        self.container, self.floor = value["container"], int(floor * GIB)
        self.archive, self.backups = folder(value["archive"], "archive"), folder(value["backups"], "backups")
        need(self.archive != self.backups, "archive and backups must be two folders")
        need((value["offsite"] is None) == (value["recipient"] is None), "offsite and recipient go together")
        need(value["recipient"] is None or re.fullmatch(r"age1[0-9a-z]{50,}", str(value["recipient"])), "recipient must be one public age key")
        # The off-site folder is judged when it is used: a missing mount must not stop the local archive.
        self.offsite = Path(value["offsite"]) if value["offsite"] else None
        self.recipient = value["recipient"]

    # -- docker

    def inspect(self) -> dict:
        done = subprocess.run(["docker", "container", "inspect", self.container], capture_output=True, timeout=30)
        need(done.returncode == 0, "the database container was not found")
        return json.loads(done.stdout)[0]

    def inside(self, *command: str, text: str | None = None, timeout: int = 60) -> str:
        try:
            done = subprocess.run(["docker", "exec", "-i", "-u", "postgres", self.container, *command], input=(text or "").encode(),
                                  capture_output=True, timeout=timeout)
        except subprocess.TimeoutExpired:
            raise Refused("the database container did not answer in time") from None
        need(done.returncode == 0, "a command inside the database container failed")
        return done.stdout.decode("utf-8", "replace")

    def sql(self, text: str) -> str:
        return self.inside("psql", "-X", "-qAt", "-v", "ON_ERROR_STOP=1", "-U", "postgres", "-d", "postgres", text=text).strip()

    def shell(self, script: str, *arguments: str, timeout: int = 60) -> str:
        return self.inside("sh", "-c", script, "sh", *arguments, timeout=timeout)

    # -- what the server says

    def server(self) -> dict:
        return json.loads(self.sql("""SELECT json_build_object(
            'version', current_setting('server_version_num')::int, 'recovering', pg_is_in_recovery(),
            'timeline', (SELECT timeline_id FROM pg_control_checkpoint()), 'data', current_setting('data_directory'), 'segment', pg_size_bytes(current_setting('wal_segment_size')),
            'maxWal', pg_size_bytes(current_setting('max_wal_size')),
            'logZone', current_setting('log_timezone'), 'tablespaces', (SELECT count(*) FROM pg_tablespace) - 2,
            'cluster', (SELECT sum(pg_database_size(oid)) FROM pg_database),
            'clients', (SELECT count(*) FROM pg_stat_activity WHERE backend_type='client backend' AND pid<>pg_backend_pid()),
            'now', extract(epoch FROM clock_timestamp()), 'started', extract(epoch FROM pg_postmaster_start_time()),
            'settings', (SELECT json_object_agg(name, json_build_object('value', setting, 'source', source, 'pending', pending_restart))
               FROM pg_settings WHERE name IN ('wal_level','archive_mode','archive_command','archive_library','archive_timeout')),
            'stored', (SELECT coalesce(json_object_agg(name, setting), '{}') FROM pg_file_settings
               WHERE sourcefile LIKE '%postgresql.auto.conf' AND name LIKE 'archive\\_%'),
            'fileErrors', (SELECT count(*) FROM pg_file_settings f WHERE error IS NOT NULL
               AND error NOT LIKE 'parameter "archive%" cannot be changed without restarting the server' AND NOT EXISTS (
               SELECT FROM pg_settings s WHERE s.name=f.name AND s.context='postmaster')),
            'archiver', (SELECT json_build_object('count', archived_count, 'last', last_archived_wal,
               'lastAt', extract(epoch FROM last_archived_time), 'failed', failed_count,
               'failedAt', extract(epoch FROM last_failed_time)) FROM pg_stat_archiver))"""))

    def files(self) -> dict:
        """Free space on the data disk, the spool, and WAL still waiting for the archive command."""
        out = self.shell("""cd "$1" && set -- $(df -Pk . | tail -n 1) && echo "free $4"
            for f in sv_wal_spool/* pg_wal/archive_status/*.ready; do [ -e "$f" ] && stat -c '%Y %n' "$f"; done; true""", self.data())
        rows = [line.split(" ", 1) for line in out.splitlines()]
        need(rows and rows[0][0] == "free" and rows[0][1].isdigit(), "the data disk could not be measured")
        found = {name: int(age) for age, name in rows[1:]}
        return {"free": int(rows[0][1]) * 1024,
                "spool": {name.split("/", 1)[1]: at for name, at in found.items() if name.startswith(SPOOL + "/")},
                "waiting": {Path(name).name[:-6]: at for name, at in found.items() if name.endswith(".ready")}}

    def data(self) -> str:
        if not hasattr(self, "_data"):
            self._data = self.sql("SHOW data_directory")
        return self._data


def archive_command(floor: int) -> str:
    """PostgreSQL runs this in the data directory. ``%p`` is the WAL file, ``%f`` its name.

    1. Already kept and identical: done (a repeated call after a crash is normal).
    2. Too little disk: let the WAL go, say which, and answer success so that PostgreSQL can reuse the file.
    3. Kept but different: fail and overwrite nothing.
    4. Copy, flush, rename, flush the folder.
    """
    return (f'{MARK} d={SPOOL}; mkdir -p "$d"; if [ -f "$d/%f" ] && cmp -s "%p" "$d/%f"; then exit 0; fi; '
            f'set -- $(df -Pk . | tail -n 1); if [ "$4" -lt {floor // 1024} ]; then rm -f "$d/%f.tmp"; : > "$d/%f.gap"; exit 0; fi; '
            f'[ ! -e "$d/%f" ] && cp "%p" "$d/%f.tmp" && sync "$d/%f.tmp" && mv "$d/%f.tmp" "$d/%f" && sync "$d"')


# ------------------------------------------------------------------ check, enable, disable

def check(site: Site) -> dict:
    """Everything that would make ``enable`` refuse, all at once. Reads only."""
    container, problems = site.inspect(), []

    def want(condition, reason):
        if not condition:
            problems.append(reason)
    want(container["State"]["Running"], "the database container is not running")
    if problems:
        return {"ready": False, "problems": problems}
    server, files = site.server(), site.files()
    mounts = [m for m in container["Mounts"] if server["data"].startswith(m["Destination"])]
    want(len(mounts) == 1 and mounts[0]["RW"], "the data directory is not on one writable volume")
    want(container["HostConfig"]["RestartPolicy"]["Name"] in ("always", "unless-stopped"), "the container does not start again after a reboot")
    want(server["version"] // 10000 == 16, "PostgreSQL 16 is required")
    want(not server["recovering"], "the server is in recovery")
    want(server["tablespaces"] == 0, "tablespaces outside the data directory are not supported")
    want(server["fileErrors"] == 0, "the server's configuration files contain an error; a restart could fail")
    want(server["logZone"].upper() in ("UTC", "GMT", "ETC/UTC"), "log_timezone must be UTC, or the backup label's time is refused later")
    settings, ours = server["settings"], enabled(server)
    # With wal_level=minimal the server refuses to start once archive_mode is on.
    want(settings["wal_level"]["value"] in ("replica", "logical") and not settings["wal_level"]["pending"], "wal_level must already be replica")
    want(not settings["archive_library"]["value"], "archive_library is already used")
    for name in SETTINGS:
        want(settings[name]["source"] in ("default", "configuration file"), f"{name} is fixed on the server's command line")
        want(ours or name not in server["stored"], f"{name} is already set by someone else")
    want(ours or settings["archive_mode"]["value"] == "off", "another archiving setup is already on")
    want(files["free"] >= 2 * site.floor, "the data disk has less than twice minFreeGiB free")
    # Between two checkpoints PostgreSQL itself may fill this much, whatever the archive command does.
    want(site.floor >= 1.5 * server["maxWal"], "minFreeGiB must be at least 1.5 times max_wal_size")
    try:
        site.shell("command -v df tail cmp cp mv sync stat sha256sum >/dev/null")
    except Refused:
        problems.append("the container lacks a tool the archive command uses")
    with collected(problems):
        readable(site)
    if site.offsite:
        with collected(problems):
            offsite_ready(site)
    return {"ready": not problems, "problems": problems, "state": state(server), "clientsConnected": server["clients"],
            "dataDiskFreeGiB": round(files["free"] / GIB, 2), "minFreeGiB": round(site.floor / GIB, 2),
            "archiveOnDataDisk": same_disk(site, mounts)}


@contextlib.contextmanager
def collected(problems: list):
    try:
        yield
    except Refused as error:
        problems.append(str(error))


def same_disk(site: Site, mounts: list) -> bool | None:
    try:
        return os.stat(mounts[0]["Source"]).st_dev == site.archive.stat().st_dev
    except (OSError, IndexError):
        return None  # only root can look into a Docker volume


def enabled(server: dict) -> bool:
    return server["stored"].get("archive_command", "").startswith(MARK)


def state(server: dict) -> str:
    running, stored = server["settings"]["archive_mode"]["value"] == "on", server["stored"].get("archive_mode")
    if running:
        return "on" if stored == "on" else "off-after-restart"
    return "on-after-restart" if stored == "on" else "off"


def store(site: Site, name: str, value: str | None) -> None:
    """One setting, written by PostgreSQL itself as a whole new file. An interruption leaves the old file or the new one."""
    site.sql(f"ALTER SYSTEM RESET {name};" if value is None else
             f"ALTER SYSTEM SET {name} = '" + value.replace("'", "''") + "';")


def readable(site: Site) -> None:
    """The server program itself reads the stored files, before anything is restarted."""
    site.shell('postgres -D "$1" -C archive_mode >/dev/null', site.data())
    need(site.server()["fileErrors"] == 0, "the stored settings contain an error; nothing was restarted")


def restart(site: Site) -> dict:
    """Restart the same container and measure how long the database did not answer."""
    readable(site)
    site.sql("CHECKPOINT")
    before, began = site.server()["started"], time.monotonic()
    done = subprocess.run(["docker", "restart", "-t", "120", site.container], capture_output=True, timeout=300)
    need(done.returncode == 0, "docker could not restart the database; start the same container and run status")
    while time.monotonic() - began < 300:
        with contextlib.suppress(Refused):
            if site.server()["started"] > before:
                return {"restarted": True, "outageSeconds": round(time.monotonic() - began, 1)}
        time.sleep(.2)
    raise Refused("the database did not answer within 300 seconds; do not remove the container")


def enable(site: Site, *, with_restart: bool) -> dict:
    report = check(site)
    need(report["ready"], "check failed: " + "; ".join(report["problems"]))
    site.shell('cd "$1" && mkdir -p sv_wal_spool && chmod 700 sv_wal_spool && sync .', site.data())
    for name, value in zip(SETTINGS, (archive_command(site.floor), str(ARCHIVE_TIMEOUT), "on")):
        store(site, name, value)
    readable(site)
    site.sql("SELECT pg_reload_conf()")
    result = restart(site) if with_restart and state(site.server()) != "on" else {"restarted": False}
    return {**result, "state": state(site.server())}


def disable(site: Site, *, with_restart: bool) -> dict:
    """While archive_mode is on its command has to stay, or PostgreSQL would keep every WAL file."""
    server, result = site.server(), {"restarted": False}
    need(enabled(server) or state(server) == "off", "archiving was set up by someone else")
    if server["settings"]["archive_mode"]["value"] == "on":
        store(site, "archive_mode", "off")
        if not with_restart:
            return {**result, "state": state(site.server()), "next": "archiving continues until the restart; run disable again after it"}
        result = restart(site)
    for name in reversed(SETTINGS):
        store(site, name, None)
    site.sql("SELECT pg_reload_conf()")
    collect(site)
    site.shell('cd "$1" && if [ -d sv_wal_spool ]; then rm -f sv_wal_spool/*.tmp && rmdir sv_wal_spool; fi', site.data())
    return {**result, "state": state(site.server())}


# ------------------------------------------------------------------ collect

def flush_folder(path: Path) -> None:
    if os.name == "nt":
        return
    descriptor = os.open(path, os.O_RDONLY)
    try:
        flush_handle(descriptor)
    finally:
        os.close(descriptor)


def flush_handle(descriptor: int) -> None:
    try:
        os.fsync(descriptor)
    except OSError as error:
        if error.errno not in (errno.EINVAL, errno.ENOTSUP, errno.ENOSYS):  # some network file systems cannot flush a folder
            raise


def digest(path: Path) -> str:
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


@contextlib.contextmanager
def only_one(site: Site):
    import fcntl
    with (site.archive / ".collect.lock").open("w") as lock:
        for left in reversed(range(180)):
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except OSError:
                need(left, "another collect is running")
                time.sleep(.5)
        yield


def keep(site: Site, name: str, segment: int, closed: int) -> None:
    """Copy one spool file, make it durable, and only then drop it from the data volume."""
    final, partial = site.archive / name, site.archive / (name + ".tmp")
    need(shutil.disk_usage(site.archive).free > 4 * segment, "the archive disk is full")
    try:
        with partial.open("wb") as out:
            done = subprocess.run(["docker", "exec", "-u", "postgres", site.container, "cat", f"{site.data()}/{SPOOL}/{name}"],
                                  stdout=out, stderr=subprocess.DEVNULL, timeout=300)
            out.flush()
            os.fsync(out.fileno())
        need(done.returncode == 0, "a WAL file could not be read from the data volume")
        need(not SEGMENT.fullmatch(name) or partial.stat().st_size == segment, "a WAL file has the wrong size")
        value = digest(partial)
        os.utime(partial, (closed, closed))  # when the archive command copied it, not when it was collected
        if final.exists():
            need(digest(final) == value, "the archive already holds a different file with the same name")
        else:
            partial.replace(final)
            flush_folder(site.archive)
    except OSError:
        raise Refused("the archive folder could not be written") from None
    finally:
        partial.unlink(missing_ok=True)
    site.shell('cd "$1/sv_wal_spool" && set -- "$2" "$3" $(sha256sum < "$2") && [ "$3" = "$2" ] && rm "$1" && sync .', site.data(), name, value)


class Away:
    """One folder, opened once. Every later look, write, rename and removal goes through that handle.

    A path is looked up anew each time. When a connection is lost, the same path names a plain folder of this PC, and a
    write there succeeds. The handle stays with the folder it was opened on, so a lost connection is an error instead."""

    def __init__(self, path: Path):
        self.handle = os.open(path, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC)

    def __enter__(self):
        return self

    def __exit__(self, *_):
        os.close(self.handle)

    def device(self) -> int:
        return os.fstat(self.handle).st_dev

    def names(self) -> set[str]:
        """Opened again from the handle each time: sshfs answers a folder that stays open with its first list for good."""
        again = os.open(".", os.O_RDONLY | os.O_DIRECTORY | os.O_CLOEXEC, dir_fd=self.handle)
        try:
            return set(os.listdir(again))
        finally:
            os.close(again)

    def holds(self, name: str) -> bool:
        try:
            return stat.S_ISREG(os.stat(name, dir_fd=self.handle, follow_symlinks=False).st_mode)
        except FileNotFoundError:
            return False

    def open(self, name: str, mode: str):
        kind = {"rb": os.O_RDONLY, "wb": os.O_WRONLY | os.O_CREAT | os.O_TRUNC}[mode]
        return os.fdopen(os.open(name, kind | os.O_NOFOLLOW | os.O_CLOEXEC, 0o666, dir_fd=self.handle), mode)

    def rename(self, old: str, new: str) -> None:
        os.replace(old, new, src_dir_fd=self.handle, dst_dir_fd=self.handle)

    def remove(self, name: str) -> None:
        with contextlib.suppress(FileNotFoundError):
            os.unlink(name, dir_fd=self.handle)


@contextlib.contextmanager
def offsite_folder(site: Site, *, marked: bool = True):
    """The off-site folder, judged through the handle that is then used. The mark is what tells it from an unmounted one."""
    try:
        away = Away(folder(str(site.offsite), "offsite", private=False))
    except OSError:
        raise Refused("the off-site folder cannot be opened") from None
    with away:
        try:
            need(not marked or away.holds(OFFSITE_MARK), "the off-site folder is not mounted, or offsite-init was never run")
            need(away.device() != site.archive.stat().st_dev, "the off-site folder is on the same disk as the archive")
        except OSError:
            raise Refused("the off-site folder cannot be read") from None
        need(shutil.which("age"), "age is not installed")
        yield away


def offsite_ready(site: Site) -> None:
    with offsite_folder(site):
        pass


def send(site: Site, expected: str | None = None) -> int:
    """Encrypt what the archive holds and the off-site folder does not. Safe to repeat. Counts what is there at the end.

    ``expected`` names a WAL file that must be there then, sent now or earlier: asked of the folder that was written to."""
    sent = set()
    with offsite_folder(site) as away:
        try:
            there = away.names()
            for source in sorted(site.archive.iterdir()):
                name = source.name + ".gz.age"
                if not WANTED.fullmatch(source.name) or name in there:
                    continue
                partial = name + ".tmp"
                try:
                    with away.open(partial, "wb") as out:
                        age = subprocess.Popen(["age", "-r", site.recipient], stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
                        packed, _ = age.communicate(gzip.compress(source.read_bytes(), 6, mtime=0), timeout=300)
                        need(age.returncode == 0 and packed, "encryption failed")
                        out.write(packed)
                        out.flush()
                        os.fsync(out.fileno())
                    with away.open(partial, "rb") as back:
                        need(hashlib.file_digest(back, "sha256").digest() == hashlib.sha256(packed).digest(), "the off-site copy reads back differently")
                    away.rename(partial, name)
                    sent.add(name)
                finally:
                    with contextlib.suppress(OSError):
                        away.remove(partial)
            if sent:
                flush_handle(away.handle)
                need(sent <= away.names(), "a file that was sent is not in the off-site folder")
            need(expected is None or away.holds(expected + ".gz.age"), "the closed WAL file did not reach the off-site folder")
        except OSError:
            raise Refused("the off-site folder could not be written") from None
    return len(sent)


def collect(site: Site, expected: str | None = None) -> dict:
    with only_one(site):
        segment, moved = site.server()["segment"], 0
        for name, closed in sorted(site.files()["spool"].items()):
            if GAP.fullmatch(name):
                (site.archive / name).touch()
                os.utime(site.archive / name, (closed, closed))
                flush_folder(site.archive)
                site.shell('rm "$1/sv_wal_spool/$2"', site.data(), name)
            elif WANTED.fullmatch(name):
                keep(site, name, segment, closed)
                moved += 1
        record_gaps(site, segment)
        need(expected is None or (site.archive / expected).is_file(), "the closed WAL file did not reach the archive")
        return {"moved": moved, "sentOffSite": send(site, expected) if site.offsite else None}


# ------------------------------------------------------------------ status, verify, capacity, prune

def number(segment: str, size: int) -> int:
    return int(segment[8:16], 16) * (2 ** 32 // size) + int(segment[16:], 16)


def missing(names: set[str], start: str, size: int) -> list[int]:
    """Holes in the WAL of ``start``'s timeline, from ``start`` to the newest file kept."""
    kept = {number(name, size) for name in names if SEGMENT.fullmatch(name) and name[:8] == start[:8]}
    kept = {n for n in kept if n >= number(start, size)}
    return [n for n in range(number(start, size), max(kept, default=number(start, size) - 1) + 1) if n not in kept]


def gaps(site: Site, size: int, spool: dict[str, int] | None = None) -> list[dict]:
    """Every time WAL was not kept: the first and last missing file, when WAL was last kept before, and when it was kept again.

    What the record already says stays, also after a new base backup or ``prune``. ``keptAgainAt`` is null while WAL is still let go."""
    found = {p.name: p.stat().st_mtime for p in site.archive.iterdir()} | (spool or {})
    try:
        said = {row["firstMissing"]: row for row in json.loads((site.archive / GAPS).read_text())}
    except FileNotFoundError:
        said = {}
    except (OSError, ValueError, KeyError, TypeError):
        raise Refused("the record of gaps cannot be read") from None
    # A file that arrived late was never missing.
    said = {first: row for first, row in said.items() if first not in found}
    per_log = 2 ** 32 // size

    def name_of(line, n):
        return f"{line}{n // per_log:08X}{n % per_log:08X}"
    for line in {name[:8] for name in found if SEGMENT.fullmatch(name) or GAP.fullmatch(name) and name[8:9] != "."}:
        kept = {number(name, size): at for name, at in found.items() if SEGMENT.fullmatch(name) and name[:8] == line}
        dropped = {number(match[1], size) for name in found if (match := GAP.fullmatch(name)) and match[1] and match[1][:8] == line} - set(kept)
        every = sorted({*kept, *dropped})
        before = None
        for n, following in zip(every, [*every[1:], None]):
            if n in kept:
                before = n
                if following is None or following == n + 1:
                    continue
                first = n + 1
            elif before is not None and n != before + 1 or before is None and n != every[0]:
                continue  # inside a gap that has been counted from its start
            else:
                first = n
            after = min((k for k in kept if k > first), default=None)
            last = after - 1 if after is not None else every[-1]
            if last < first:
                continue
            row = said.get(name_of(line, first))
            if row is None or row["keptAgainAt"] is None:
                said[name_of(line, first)] = {"firstMissing": name_of(line, first), "lastMissing": name_of(line, last),
                                              "lastKeptAt": row["lastKeptAt"] if row else utc(kept.get(first - 1)),
                                              "keptAgainAt": utc(kept.get(after)) if after is not None else None}
    return [said[first] for first in sorted(said)]


def record_gaps(site: Site, size: int) -> None:
    rows, path = gaps(site, size), site.archive / GAPS
    if rows != (json.loads(path.read_text()) if path.exists() else []):
        partial = site.archive / (GAPS + ".tmp")
        partial.write_text(json.dumps(rows))
        partial.replace(path)
        flush_folder(site.archive)


def backups(site: Site) -> list:
    """Base backups that exist: a label counts only beside its encrypted file or inside the plain backup."""
    try:
        return [b for b in retention.load_backups(site.backups) if (site.backups / b.name / "PG_VERSION").is_file()
                or (file := site.backups / (b.name + ".tar.age")).is_file() and file.stat().st_size]
    except ValueError:
        raise Refused("a base backup label cannot be read") from None


def known(site: Site, backup) -> dict | None:
    """The backup ``missingAfterBackup`` counts from: its start time and size are also in ``backup_records``."""
    if backup is None:
        return None
    file = site.backups / (backup.name + ".tar.age")
    return {"startedAt": backup.taken_at.isoformat(), "startSegment": backup.start_segment,
            "encryptedBytes": file.stat().st_size if file.is_file() else None}


def status(site: Site) -> dict:
    server, files, alarms = site.server(), site.files(), []

    def alarm(level, code):
        alarms.append({"level": level, "code": code})
    # Listed after the spool: a file that is being moved is then seen in at least one of the two.
    archiver, names = server["archiver"], {p.name for p in site.archive.iterdir()}
    if state(server) != "on" or not server["settings"]["archive_command"]["value"].startswith(MARK):
        alarm("critical", "ARCHIVING_NOT_ON")
    if (archiver["failedAt"] or 0) > (archiver["lastAt"] or 0):
        alarm("critical", "ARCHIVE_COMMAND_FAILING")
    last = archiver["last"]
    if last and state(server) == "on" and not {last, last + ".gap"} & (names | set(files["spool"])):
        alarm("critical", "LAST_WAL_NOT_KEPT")  # the server was told "archived", and nothing is there
    if PRUNING in names:
        alarm("warning", "PRUNE_UNFINISHED")
    if files["free"] < 2 * site.floor:
        alarm("critical" if files["free"] < site.floor else "warning", "DATA_DISK_LOW")
    # WAL that exists only on the database's own disk is what a lost disk would take along.
    waiting = [at for name, at in {**files["waiting"], **files["spool"]}.items() if not name.endswith((".tmp", ".gap"))]
    oldest = max(0, int(server["now"]) - min(waiting)) if waiting else 0
    if oldest > WARN_AGE:
        alarm("critical" if oldest > CRITICAL_AGE else "warning", "WAL_NOT_COLLECTED")
    free = shutil.disk_usage(site.archive).free
    if free < max(site.floor, 64 * server["segment"]):
        alarm("critical", "ARCHIVE_DISK_LOW")
    backup, holes = max((b for b in backups(site) if b.taken_at), key=lambda b: b.taken_at, default=None), None
    if backup is None:
        alarm("warning", "NO_BASE_BACKUP")
    else:
        dropped = {match[1] for name in names | set(files["spool"]) if (match := GAP.fullmatch(name)) and match[1]}
        holes = len(set(missing(names, backup.start_segment, server["segment"]))
                    | {number(n, server["segment"]) for n in dropped if n[:8] == backup.start_segment[:8] and n >= backup.start_segment})
        if int(backup.start_segment[:8], 16) != server["timeline"]:
            alarm("critical", "BASE_BACKUP_FROM_ANOTHER_TIMELINE")  # its WAL ends where the server branched off
        elif holes:
            alarm("critical", "WAL_MISSING_AFTER_BACKUP")
        elif (now() - backup.taken_at).days >= retention.DEFAULT_DAYS:
            alarm("warning", "BASE_BACKUP_OLD")
    unsent = None
    if site.offsite:
        try:
            with offsite_folder(site) as away:
                there = away.names()
            late = [time.time() - (site.archive / n).stat().st_mtime for n in names if WANTED.fullmatch(n) and n + ".gz.age" not in there]
            unsent = len(late)
            if late and max(late) > WARN_AGE:
                alarm("critical" if max(late) > CRITICAL_AGE else "warning", "WAL_NOT_OFF_SITE")
        except (Refused, OSError):
            alarm("critical", "OFF_SITE_UNAVAILABLE")
    else:
        alarm("warning", "OFF_SITE_NOT_CONFIGURED")
    return {"at": now().isoformat(timespec="seconds"), "state": state(server), "alarms": alarms,
            "lastArchived": archiver["last"], "failedCount": archiver["failed"], "oldestUncollectedSeconds": oldest,
            "uncollected": len(waiting), "archived": sum(bool(SEGMENT.fullmatch(n)) for n in names), "notOffSite": unsent,
            "missingAfterBackup": holes, "gaps": gaps(site, server["segment"], files["spool"]), "newestBackup": known(site, backup), "dataDiskFreeBytes": files["free"], "dataDiskFloorBytes": site.floor, "archiveDiskFreeBytes": free}


def verify(site: Site, *, switch: bool) -> dict:
    server = site.server()
    need(state(server) == "on", "archiving is not on")
    need(server["settings"]["archive_command"]["value"] == archive_command(site.floor), "the running archive command is not the one this configuration makes")
    need(server["settings"]["archive_timeout"]["value"] == str(ARCHIVE_TIMEOUT), "archive_timeout is not 300 seconds")
    segment = server["archiver"]["last"]
    if switch:  # a harmless record first, so that there is something to close
        segment = site.sql("SELECT pg_logical_emit_message(false, 'sv-pitr', ''::text) IS NULL; SELECT pg_walfile_name(pg_switch_wal())").split("\n")[-1]
        for _ in range(120):
            files = site.files()
            if segment in files["spool"] or segment + ".gap" in files["spool"] or (site.archive / segment).exists():
                break
            time.sleep(.5)
    need(segment, "no WAL has been archived yet; wait five minutes or use --switch")
    moved = collect(site, segment[:24])
    return {"verified": True, "segment": segment[:24], **moved}


def busiest_day(files: list[tuple[float, int]]) -> int | None:
    """Bytes of the busiest 24 hours. Nothing when the files cover less than a day."""
    files = sorted(files)
    if not files or files[-1][0] - files[0][0] < 86400:
        return None
    best = total = first = 0
    for at, size in files:
        total += size
        while at - files[first][0] >= 86400:
            total -= files[first][1]
            first += 1
        best = max(best, total)
    return best


def kept_since(site: Site, size: int) -> tuple[float | None, float | None, float | None]:
    """Since when WAL is kept without a hole, up to when, and since when a base backup makes it usable."""
    closed = {p.name: p.stat().st_mtime for p in site.archive.iterdir() if SEGMENT.fullmatch(p.name)}
    if not closed:
        return None, None, None
    newest = max(closed)
    row = {number(name, size): at for name, at in closed.items() if name[:8] == newest[:8]}
    first = number(newest, size)
    while first - 1 in row:
        first -= 1
    kept = backups(site)
    ends = backup_ends(site, kept)
    usable = [ends[b.name].timestamp() for b in kept if b.name in ends and b.start_segment[:8] == newest[:8]
              and first <= number(b.start_segment, size) <= number(newest, size)]
    return row[first], closed[newest], min(usable, default=None)


def capacity(site: Site, *, backup_days: int) -> dict:
    """Disk for seven days, for 35 and for the configured days. What was not measured is null, never guessed."""
    server = site.server()
    stats = json.loads(site.sql("SELECT json_build_object('bytes', wal_bytes::bigint, 'since', extract(epoch FROM clock_timestamp()-stats_reset)) FROM pg_stat_wal"))
    archived = busiest_day([(p.stat().st_mtime, p.stat().st_size) for p in site.archive.iterdir() if SEGMENT.fullmatch(p.name)])
    # Less than a day of statistics holds one-time work, such as a migration, and is no daily amount.
    written = round(stats["bytes"] / stats["since"] * 86400) if (stats["since"] or 0) >= 86400 else None
    # archive_timeout closes files that are not full, and a kept file always has full size.
    ceiling = 86400 // ARCHIVE_TIMEOUT * server["segment"]
    daily, basis = (archived, "archived") if archived is not None else (written + ceiling, "written-plus-timeout-ceiling") if written is not None else (None, None)
    sizes = [p.stat().st_size for b in backups(site) if (p := site.backups / (b.name + ".tar.age")).is_file()]
    backup, disks = max(sizes, default=None), {}
    for place in (site.archive, site.backups):  # room there is: free now, plus what these two folders already hold
        disk = disks.setdefault(place.stat().st_dev, [shutil.disk_usage(place).free, []])
        disk[0] += sum(p.stat().st_size for p in place.iterdir() if p.is_file())
        disk[1].append(place)
    needs = []
    for days in sorted({7, 35, site.keep_days}):
        # The oldest backup that is needed can be a whole interval older than the kept days.
        span, copies = days + backup_days, math.ceil((days + backup_days) / backup_days)
        need_of = {site.archive: None if daily is None else daily * span, site.backups: None if backup is None else backup * copies}
        known_all = None not in need_of.values()
        needs.append({"keepDays": days, "walBytes": need_of[site.archive], "backupBytes": need_of[site.backups],
                      "totalBytes": sum(need_of.values()) if known_all else None,
                      "enough": all(room > 1.2 * sum(need_of[p] for p in places) for room, places in disks.values()) if known_all else None})
    since, until, usable = kept_since(site, server["segment"])
    return {"keepDays": site.keep_days, "backupEveryDays": backup_days, "walPerDayBytes": daily, "walPerDayBasis": basis,
            "walWrittenPerDayBytes": written, "backupBytes": backup, "needs": needs, "archiveDiskFreeBytes": shutil.disk_usage(site.archive).free,
            "keptWithoutBreakSince": utc(since), "keptUntil": utc(until), "recoverableSince": utc(usable),
            "unmeasured": [name for name, value in (("walPerDay", daily), ("backup", backup), ("keptWithoutBreakSince", since), ("recoverableSince", usable)) if value is None],
            "enough": next(row["enough"] for row in needs if row["keepDays"] == site.keep_days)}


def backup_ends(site: Site, kept: list) -> dict[str, dt.datetime]:
    """When each base backup ended: nothing earlier can be recovered from it. ``backup_label`` only says when it started.

    PostgreSQL archives ``<start file>.<offset>.backup`` with both. A backup whose end cannot be read is left out."""
    ends = {}
    for backup in kept:
        try:
            label = (site.backups / backup.name / "backup_label").read_text(encoding="utf-8")
            start = next(line for line in label.splitlines() if line.startswith("START WAL LOCATION:"))
            for path in site.archive.glob(backup.start_segment + ".*.backup"):
                lines = path.read_text(encoding="utf-8").splitlines()
                if start in lines:
                    said = next(line for line in lines if line.startswith("STOP TIME: ")).removeprefix("STOP TIME: ")
                    need(said.endswith((" UTC", " GMT")), "a backup history file is not in UTC")
                    # Whole seconds are written: the end is at most one second later.
                    end = dt.datetime.fromisoformat(said[:-4]).replace(tzinfo=dt.timezone.utc) + dt.timedelta(seconds=1)
                    ends[backup.name] = max(end, ends.get(backup.name, end))
        except (OSError, ValueError, StopIteration, Refused):
            ends.pop(backup.name, None)
    return ends


def keep_from(kept: list, ends: dict[str, dt.datetime], days: int, at: dt.datetime) -> str | None:
    """The first WAL file that is needed to return to any moment of the last ``days`` days.

    The moment ``days`` ago is reached from the newest backup that had ended by then, so everything from its start stays.
    ``pitr_archive_retention.plan`` counts only backups inside the period and would give that backup's WAL away.
    None: no backup is known to have ended by then, and nothing may go."""
    old = [b for b in kept if b.name in ends and ends[b.name] <= at - dt.timedelta(days=days)]
    if not old:
        return None
    # A backup of unknown age may be the one someone needs: its WAL stays as well.
    return min([max(old, key=lambda b: ends[b.name]).start_segment, *(b.start_segment for b in kept if not b.taken_at)])


def prune(site: Site, *, apply: bool) -> dict:
    """WAL that no moment of the kept days needs. Base backups, their labels and records are never touched here."""
    with only_one(site), contextlib.ExitStack() as opened:
        kept = backups(site)
        edge, gone, old = keep_from(kept, backup_ends(site, kept), site.keep_days, now()), [], []

        def needless(name):
            return edge and WANTED.fullmatch(name) and SEGMENT.fullmatch(name[:24]) and name[:8] == edge[:8] and name[:24] < edge
        gone = sorted(p.name for p in site.archive.iterdir() if needless(p.name))
        if edge and site.offsite:
            # What is removed below is removed from the very folder that was listed here.
            away = opened.enter_context(offsite_folder(site))
            old = sorted(name for name in away.names() if name.endswith(".gz.age") and needless(name[:-7]))
        pending = site.archive / PRUNING
        if apply:
            record_gaps(site, site.server()["segment"])  # before the files around a gap go
        if apply and (gone or old or pending.exists()):
            # Written first and kept as a record: an interruption leaves an alarm and the list of what was to go.
            listed = json.loads(pending.read_text()) if pending.exists() else {"startedAt": now().isoformat(), "wal": []}
            known_names = {row["name"] for row in listed["wal"]}
            listed["wal"] += [{"name": name, "closedAt": utc((site.archive / name).stat().st_mtime)} for name in gone if name not in known_names]

            def save():
                partial = site.archive / (PRUNING + ".tmp")
                partial.write_text(json.dumps(listed))
                partial.replace(pending)
                flush_folder(site.archive)
            save()
            for name in gone:  # oldest first: what is left stays unbroken
                (site.archive / name).unlink(missing_ok=True)
            try:
                for name in old:
                    away.remove(name)
            except OSError:
                raise Refused("the off-site folder was lost while it was pruned; run prune again") from None
            # What an earlier, interrupted run had listed can be kept by now: the record names only what is gone.
            listed["wal"] = [row for row in listed["wal"] if not (site.archive / row["name"]).exists()]
            save()
            pending.replace(site.archive / f".pruned-{now():%Y%m%dT%H%M%S%fZ}.json")
            flush_folder(site.archive)
        return {"applied": apply, "keepDays": site.keep_days, "usableBackups": sum(not edge or b.start_segment >= edge for b in kept), "deleteWal": len(gone),
                "deleteOffSite": len(old), "keepFrom": edge}


def offsite_init(site: Site) -> dict:
    """The mark goes into a folder below the connection point: when the connection is down, that folder does not exist."""
    need(site.offsite is not None, "the configuration names no off-site folder")
    with offsite_folder(site, marked=False) as away:
        need(not os.path.ismount(site.offsite), "the off-site folder is the connection point itself; use a folder below it")
        need(away.device() != os.stat("/").st_dev, "the off-site folder is on this PC's system disk; is it connected?")
        try:
            names = away.names()
            need(OFFSITE_MARK in names or not names, "the off-site folder is not empty")
            with away.open(OFFSITE_MARK, "wb") as mark:
                os.fchmod(mark.fileno(), 0o600)
        except OSError:
            raise Refused("the off-site folder could not be written") from None
    offsite_ready(site)
    return {"marked": True}


# ------------------------------------------------------------------ the recovery PC

def unpack(source: Path, identity: Path, out: Path) -> dict:
    need(source.is_dir() and identity.is_file(), "the encrypted folder and the key file are required")
    need(not out.exists(), "the output folder must not exist yet")
    out.mkdir(mode=0o700)
    count = 0
    with Away(source.resolve()) as encrypted:  # listed and read as one folder, also when it is a connected one
        for path in sorted(name for name in encrypted.names() if name.endswith(".gz.age")):
            name = path[:-7]
            need(WANTED.fullmatch(name), "an unexpected file is in the encrypted folder")
            with encrypted.open(path, "rb") as stream:
                done = subprocess.run(["age", "-d", "-i", str(identity)], stdin=stream, capture_output=True, timeout=300)
            need(done.returncode == 0, "a file could not be decrypted")
            try:
                (out / name).write_bytes(gzip.decompress(done.stdout))
            except (OSError, EOFError):
                raise Refused("a decrypted file is damaged or could not be written") from None
            count += 1
    need(count, "the encrypted folder holds no WAL")
    names = {p.name for p in out.iterdir() if SEGMENT.fullmatch(p.name)}
    size = max(((out / name).stat().st_size for name in names), default=1)
    # Recovery to "latest" ends quietly before the first hole, so the holes are said here.
    holes = sum(len(missing(names, min(n for n in names if n[:8] == line), size)) for line in {n[:8] for n in names})
    return {"unpacked": count, "missingBetween": holes}


def recover(base: Path, wal: Path, data: Path, *, target: str, image: str, name: str, port: int, wait: int = 3600) -> dict:
    """A separate server on this PC, open to this PC only. The base backup and the WAL are not changed."""
    need(re.fullmatch(r"sha256:[0-9a-f]{64}", image), "the image must be given by its sha256 ID")
    goal = []  # "latest": everything the WAL holds
    if target != "latest":
        try:
            moment = dt.datetime.fromisoformat(target.replace("Z", "+00:00"))
        except ValueError:
            raise Refused("the target time cannot be read") from None
        need(moment.tzinfo is not None, "the target time needs a time zone")
        target = moment.isoformat()
        goal = ["-c", f"recovery_target_time={moment.isoformat(sep=' ')}", "-c", "recovery_target_action=promote"]
    need((base / "backup_label").is_file() and not (base / "tablespace_map").exists(), "a plain base backup without tablespaces is required")
    need(wal.is_dir() and not data.exists(), "the WAL folder must exist and the new data folder must not")
    began, started = time.monotonic(), now()
    shutil.copytree(base, data, symlinks=True)
    data.chmod(0o700)
    shutil.rmtree(data / SPOOL, ignore_errors=True)
    (data / "recovery.signal").touch()
    psql = ["docker", "exec", name, "psql", "-X", "-qAt", "-h", "/tmp", "-U", "postgres", "-d", "postgres", "-c"]
    done = subprocess.run(["docker", "run", "-d", "--pull=never", "--name", name, "--user", f"{os.getuid()}:{os.getgid()}",
                           "-p", f"127.0.0.1:{port}:5432", "-v", f"{data}:/var/lib/postgresql/data", "-v", f"{wal}:/wal:ro", image,
                           "postgres", "-k", "/tmp", "-c", "archive_mode=off", "-c", "restore_command=cp /wal/%f %p", *goal],
                          capture_output=True, timeout=120)
    need(done.returncode == 0, "the recovery server could not be created")
    while time.monotonic() - began < wait:
        got = subprocess.run([*psql, "SELECT NOT pg_is_in_recovery(), pg_last_xact_replay_timestamp()"], capture_output=True, text=True, timeout=60)
        if got.stdout.startswith("t|"):
            return {"recovered": True, "targetTime": target, "recoveredTo": got.stdout.strip()[2:],
                    "startedAt": started.isoformat(), "databaseReadyAt": now().isoformat(), "seconds": round(time.monotonic() - began, 1)}
        running = subprocess.run(["docker", "inspect", "-f", "{{.State.Running}}", name], capture_output=True, text=True, timeout=30)
        need(running.stdout.strip() == "true", "the recovery server stopped: the WAL does not reach the target time, or the backup is newer than it")
        time.sleep(.3)
    raise Refused("the recovery did not finish in time")


# ------------------------------------------------------------------ command line

def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0], allow_abbrev=False)
    parser.add_argument("--config", type=Path)
    commands = parser.add_subparsers(dest="command", required=True)
    for name in ("check", "collect", "status", "offsite-init"):
        commands.add_parser(name)
    for name in ("enable", "disable"):
        commands.add_parser(name).add_argument("--restart", action="store_true")
    commands.add_parser("verify").add_argument("--switch", action="store_true")
    commands.add_parser("prune").add_argument("--apply", action="store_true")
    commands.add_parser("capacity").add_argument("--backup-every-days", type=int, default=1)
    one = commands.add_parser("unpack")
    for option in ("--source", "--identity", "--out"):
        one.add_argument(option, type=Path, required=True)
    two = commands.add_parser("recover")
    for option in ("--base", "--wal", "--data"):
        two.add_argument(option, type=Path, required=True)
    for option in ("--target-time", "--image", "--name"):
        two.add_argument(option, required=True)
    two.add_argument("--port", type=int, default=55433)
    args = parser.parse_args(argv)
    try:
        if args.command == "unpack":
            result = unpack(args.source, args.identity, args.out)
        elif args.command == "recover":
            result = recover(args.base, args.wal, args.data, target=args.target_time, image=args.image, name=args.name, port=args.port)
        else:
            need(args.config, "--config is required")
            site = Site(args.config)
            result = {"check": lambda: check(site), "collect": lambda: collect(site), "status": lambda: status(site),
                      "offsite-init": lambda: offsite_init(site), "enable": lambda: enable(site, with_restart=args.restart),
                      "disable": lambda: disable(site, with_restart=args.restart), "verify": lambda: verify(site, switch=args.switch),
                      "prune": lambda: prune(site, apply=args.apply),
                      "capacity": lambda: capacity(site, backup_days=args.backup_every_days)}[args.command]()
    except Refused as error:
        print(json.dumps({"refused": str(error)}))
        return 2
    except (OSError, ValueError, KeyError, subprocess.SubprocessError) as error:
        print(json.dumps({"refused": "unexpected " + type(error).__name__}))
        return 2
    print(json.dumps(result))
    return 1 if result.get("alarms") or result.get("ready") is False or result.get("enough", True) is not True else 0


if __name__ == "__main__":
    raise SystemExit(main())
