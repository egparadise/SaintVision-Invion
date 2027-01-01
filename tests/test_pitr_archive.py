"""The archive command and the arithmetic of ``tools/pitr_archive.py``; the servers are in tests/pg_pitr_archive.py."""
import datetime as dt
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
from uuid import uuid4

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
import pitr_archive as tool  # noqa: E402

ONE = "000000010000000000000001"
SIZE = 16 * 1024 ** 2
KEY = "age1" + "q" * 58


@pytest.fixture
def pgdata(tmp_path):
    if os.name == "nt" or not shutil.which("sh"):
        pytest.skip("the archive command needs a POSIX shell with df and sync; the Linux lanes run it")
    (tmp_path / "pg_wal").mkdir()
    (tmp_path / "pg_wal" / ONE).write_bytes(b"one")
    return tmp_path


def archive(pgdata, floor=0):
    command = tool.archive_command(floor).replace("%p", "pg_wal/" + ONE).replace("%f", ONE)
    return subprocess.run(["sh", "-c", command], cwd=pgdata, capture_output=True, timeout=60).returncode


def test_the_command_keeps_a_file_once_and_never_overwrites_another(pgdata):
    kept = pgdata / tool.SPOOL / ONE
    assert archive(pgdata) == 0 and kept.read_bytes() == b"one"
    assert archive(pgdata) == 0  # PostgreSQL asks again after a crash
    kept.write_bytes(b"two")
    assert archive(pgdata) != 0 and kept.read_bytes() == b"two"
    assert sorted(p.name for p in kept.parent.iterdir()) == [ONE]


def test_with_too_little_disk_the_file_is_let_go_and_named(pgdata):
    assert archive(pgdata, floor=2 ** 60) == 0
    assert [p.name for p in (pgdata / tool.SPOOL).iterdir()] == [ONE + ".gap"]


def test_the_command_has_nothing_postgresql_would_expand():
    command = tool.archive_command(5 * tool.GIB)
    assert set(__import__("re").findall("%.", command)) == {"%p", "%f"} and "'" not in command
    assert command.startswith(tool.MARK)


def test_a_hole_is_found_across_the_end_of_a_log_file():
    names = {"0000000100000000000000FE", "000000010000000100000000", "000000010000000100000001", "00000002.history",
             "000000020000000100000005"}
    assert tool.missing(names, "0000000100000000000000FE", SIZE) == [255]
    assert tool.missing(names | {"0000000100000000000000FF"}, "0000000100000000000000FE", SIZE) == []
    assert tool.missing(set(), ONE, SIZE) == []
    assert tool.missing(names, "0000000100000000000000FD", SIZE) == [253, 255]


def config(tmp_path, **changes):
    for name in ("wal", "bases"):
        (tmp_path / name).mkdir(mode=0o700, exist_ok=True)
    path = tmp_path / "pitr.json"
    path.write_text(json.dumps({"container": "db", "archive": str(tmp_path / "wal"), "backups": str(tmp_path / "bases"),
                                "offsite": None, "recipient": None, "minFreeGiB": 5, "keepDays": 7, **changes}))
    return path


@pytest.mark.parametrize("changes", [
    {"extra": 1}, {"container": "a b"}, {"container": "--privileged"}, {"minFreeGiB": 0}, {"minFreeGiB": True}, {"archive": "wal"},
    {"keepDays": 6}, {"keepDays": "7"},
    {"offsite": "/mnt/x"}, {"offsite": "/mnt/x", "recipient": "AGE-SECRET-KEY-1ABC"}, {"recipient": KEY}])
def test_a_wrong_configuration_is_refused(tmp_path, changes):
    with pytest.raises(tool.Refused):
        tool.Site(config(tmp_path, **changes))


def label(folder, name, start, when, encrypted=True, lasted=0, history=True):
    if history:
        (folder.parent / "wal" / f"{start}.00000028.backup").write_text(
            f"START WAL LOCATION: 0/1 (file {start})\nSTOP WAL LOCATION: 0/2 (file {start})\nSTART TIME: {when:%Y-%m-%d %H:%M:%S} UTC\n"
            f"STOP TIME: {when + dt.timedelta(minutes=lasted):%Y-%m-%d %H:%M:%S} UTC\n")
    (folder / name).mkdir()
    (folder / name / "backup_label").write_text(
        f"START WAL LOCATION: 0/1 (file {start})\nSTART TIME: {when:%Y-%m-%d %H:%M:%S} UTC\n")
    if encrypted:
        (folder / (name + ".tar.age")).write_bytes(b"x")


def segment(n):
    return f"00000001{0:08X}{n:08X}"


def test_a_gap_is_recorded_with_both_ends_and_the_record_outlives_the_files(tmp_path, monkeypatch):
    monkeypatch.setattr(tool, "flush_folder", lambda path: None)
    site = tool.Site(config(tmp_path))

    def put(name, at):
        (site.archive / name).write_bytes(b"")
        os.utime(site.archive / name, (at, at))
    for n in (1, 2):
        put(segment(n), n * 100)
    tool.record_gaps(site, SIZE)
    assert tool.gaps(site, SIZE) == [] and not (site.archive / tool.GAPS).exists()
    # Let go for want of disk: still open, first seen in the spool.
    assert tool.gaps(site, SIZE, {segment(3) + ".gap": 300})[0]["keptAgainAt"] is None
    for n in (3, 4):
        put(segment(n) + ".gap", n * 100)
        tool.record_gaps(site, SIZE)
    row, = tool.gaps(site, SIZE)
    assert row == {"firstMissing": segment(3), "lastMissing": segment(4), "lastKeptAt": tool.utc(200), "keptAgainAt": None}
    put(segment(5), 500)
    tool.record_gaps(site, SIZE)
    closed = {**row, "keptAgainAt": tool.utc(500)}
    assert tool.gaps(site, SIZE) == [closed]
    # A second one that nothing announced, then the files before it are removed.
    put(segment(8), 800)
    tool.record_gaps(site, SIZE)
    second = {"firstMissing": segment(6), "lastMissing": segment(7), "lastKeptAt": tool.utc(500), "keptAgainAt": tool.utc(800)}
    assert tool.gaps(site, SIZE) == [closed, second]
    for path in site.archive.iterdir():
        if path.name not in (segment(8), tool.GAPS):
            path.unlink()
    tool.record_gaps(site, SIZE)
    assert tool.gaps(site, SIZE) == [closed, second]
    put(segment(9) + ".gap", 900)
    assert tool.gaps(site, SIZE)[2] == {"firstMissing": segment(9), "lastMissing": segment(9), "lastKeptAt": tool.utc(800), "keptAgainAt": None}
    (site.archive / tool.GAPS).write_text("{")
    with pytest.raises(tool.Refused, match="gaps"):
        tool.gaps(site, SIZE)


def test_prune_deletes_only_wal_that_no_existing_kept_backup_needs(tmp_path, monkeypatch):
    monkeypatch.setattr(tool.Site, "server", lambda site: {"segment": SIZE})
    monkeypatch.setattr(tool, "flush_folder", lambda path: None)
    monkeypatch.setattr(tool, "only_one", lambda site: __import__("contextlib").nullcontext())
    site, now = tool.Site(config(tmp_path)), dt.datetime.now(dt.timezone.utc)
    for n in range(1, 9):
        (site.archive / segment(n)).write_bytes(b"w")
    label(site.backups, "old", segment(2), now - dt.timedelta(days=20))
    label(site.backups, "kept", segment(4), now - dt.timedelta(days=8))
    label(site.backups, "new", segment(6), now - dt.timedelta(days=1))
    # A label whose encrypted file is gone is no backup: it must not move the boundary.
    label(site.backups, "gone", segment(7), now - dt.timedelta(days=1), encrypted=False, history=False)
    assert tool.prune(site, apply=False) == {"applied": False, "keepDays": 7, "usableBackups": 2, "deleteWal": 4, "deleteOffSite": 0, "keepFrom": segment(4)}
    assert tool.prune(tool.Site(config(tmp_path, keepDays=10)), apply=False)["keepFrom"] == segment(2)
    longer = tool.prune(tool.Site(config(tmp_path, keepDays=35)), apply=False)
    assert longer["keepFrom"] is None and longer["deleteWal"] == 0  # no backup is that old
    assert len(list(site.archive.iterdir())) == 8 + 3  # the WAL and what PostgreSQL wrote about three backups
    real, calls = Path.unlink, []

    def stop_at_the_second(path, **options):
        calls.append(path)
        if len(calls) == 2:
            raise KeyboardInterrupt
        real(path, **options)
    monkeypatch.setattr(Path, "unlink", stop_at_the_second)
    with pytest.raises(KeyboardInterrupt):
        tool.prune(site, apply=True)
    monkeypatch.setattr(Path, "unlink", real)
    assert (site.archive / tool.PRUNING).is_file() and tool.kept_since(site, SIZE)[0]
    # Listed for removal, then kept for longer: it is still there and must not be recorded as gone.
    tool.prune(tool.Site(config(tmp_path, keepDays=35)), apply=True)
    first = next(site.archive.glob(".pruned-*"))
    assert [row["name"] for row in json.loads(first.read_text())["wal"]] == [segment(1)]
    first.unlink()
    tool.prune(site, apply=True)
    record, *left = sorted(p.name for p in site.archive.iterdir())
    assert [name for name in left if tool.SEGMENT.fullmatch(name)] == [segment(n) for n in range(4, 9)]
    assert [row["name"] for row in json.loads((site.archive / record).read_text())["wal"]] == [segment(2), segment(2) + ".00000028.backup", segment(3)]
    assert {p.name for p in site.backups.iterdir()} == {"old", "old.tar.age", "kept", "kept.tar.age", "new", "new.tar.age", "gone"}


@pytest.mark.parametrize("days", [7, 35])
@pytest.mark.parametrize("every", [1, 7])
@pytest.mark.parametrize("age_hours", [1, 23])
def test_after_prune_every_moment_of_the_kept_days_can_still_be_reached(tmp_path, monkeypatch, days, every, age_hours):
    monkeypatch.setattr(tool, "flush_folder", lambda path: None)
    monkeypatch.setattr(tool, "only_one", lambda site: __import__("contextlib").nullcontext())
    monkeypatch.setattr(tool, "record_gaps", lambda site, size: None)
    monkeypatch.setattr(tool.Site, "server", lambda site: {"segment": SIZE})
    site, now = tool.Site(config(tmp_path, keepDays=days)), dt.datetime.now(dt.timezone.utc)
    hours = (days + 20) * 24  # one WAL file an hour, the newest just now
    closed = {segment(n): now - dt.timedelta(hours=hours - n) for n in range(1, hours + 1)}
    for name in closed:
        (site.archive / name).write_bytes(b"w")
    for n, back in enumerate(range(age_hours, hours - 24, every * 24)):
        label(site.backups, f"b{n}", segment(hours - back), now - dt.timedelta(hours=back))
    assert tool.prune(site, apply=True)["deleteWal"] > 0
    left = {p.name for p in site.archive.iterdir() if tool.SEGMENT.fullmatch(p.name)}
    for back in (days * 24, (days - 1) * 24, 25, 1):
        moment = now - dt.timedelta(hours=back)
        reach = [b for b in tool.backups(site) if b.taken_at <= moment]
        start = max(reach, key=lambda b: b.taken_at).start_segment
        assert {name for name, at in closed.items() if name >= start} <= left, back
    assert tool.missing(left, min(left), SIZE) == []
    assert len(left) <= (days + every) * 24 + 1  # and no more than capacity plans for


def test_nothing_is_measured_from_less_than_a_day_and_a_hole_starts_the_row_again(tmp_path):
    hour = 3600
    assert tool.busiest_day([]) is None and tool.busiest_day([(0, 5), (23 * hour, 5)]) is None
    assert tool.busiest_day([(0, 1), (hour, 2), (24 * hour, 4), (25 * hour, 8), (60 * hour, 9)]) == 12
    site = tool.Site(config(tmp_path))
    assert tool.kept_since(site, SIZE) == (None, None, None)
    for n in (1, 2, 4, 5, 6):
        (site.archive / segment(n)).write_bytes(b"w")
        os.utime(site.archive / segment(n), (n * hour, n * hour))
    label(site.backups, "before", segment(2), dt.datetime.fromtimestamp(2 * hour, dt.timezone.utc))
    assert tool.kept_since(site, SIZE) == (4 * hour, 6 * hour, None)  # that backup is before the hole
    label(site.backups, "after", segment(5), dt.datetime.fromtimestamp(5 * hour, dt.timezone.utc), lasted=30)
    assert tool.kept_since(site, SIZE) == (4 * hour, 6 * hour, 5.5 * hour + 1)  # from its end on, not from its start


@pytest.mark.parametrize("days", [7, 35])
def test_a_backup_that_was_still_running_when_the_kept_days_begin_does_not_count(tmp_path, monkeypatch, days):
    monkeypatch.setattr(tool, "only_one", lambda site: __import__("contextlib").nullcontext())
    site, now = tool.Site(config(tmp_path, keepDays=days)), dt.datetime.now(dt.timezone.utc)
    for n in range(1, 9):
        (site.archive / segment(n)).write_bytes(b"w")
    label(site.backups, "before", segment(3), now - dt.timedelta(days=days + 1), lasted=30)
    label(site.backups, "across", segment(5), now - dt.timedelta(days=days, minutes=5), lasted=30)
    assert tool.prune(site, apply=False)["keepFrom"] == segment(3)
    # It ended in time, but nothing says so: the older one stays.
    label(tmp_path / "bases", "unsaid", segment(6), now - dt.timedelta(days=days, hours=2), lasted=30, history=False)
    assert tool.prune(site, apply=False)["keepFrom"] == segment(3)
    history = site.archive / (segment(5) + ".00000028.backup")
    text = history.read_text()
    history.write_text(text.replace("UTC", "KST"))
    assert tool.prune(site, apply=False)["keepFrom"] == segment(3)
    (site.archive / (segment(3) + ".00000028.backup")).unlink()
    assert tool.prune(site, apply=False)["keepFrom"] is None


def test_a_base_backup_from_another_timeline_is_an_alarm(tmp_path, monkeypatch):
    site, now = tool.Site(config(tmp_path)), dt.datetime.now(dt.timezone.utc)
    label(site.backups, "one", segment(3), now)
    settings = {name: {"value": "on" if name == "archive_mode" else tool.archive_command(site.floor), "source": "", "pending": False}
                for name in ("wal_level", "archive_mode", "archive_command", "archive_library", "archive_timeout")}
    server = {"timeline": 1, "segment": SIZE, "now": now.timestamp(), "settings": settings, "stored": {}, "archiver": {"last": None, "lastAt": None, "failed": 0, "failedAt": None}}
    monkeypatch.setattr(tool.Site, "server", lambda site: server)
    monkeypatch.setattr(tool.Site, "files", lambda site: {"free": 2 ** 50, "spool": {}, "waiting": {}})
    alarms = lambda: {row["code"]: row["level"] for row in tool.status(site)["alarms"]}
    assert "BASE_BACKUP_FROM_ANOTHER_TIMELINE" not in alarms()
    server["timeline"] = 2
    assert alarms()["BASE_BACKUP_FROM_ANOTHER_TIMELINE"] == "critical"


def test_an_unreadable_label_time_stops_prune(tmp_path, monkeypatch):
    monkeypatch.setattr(tool, "only_one", lambda site: __import__("contextlib").nullcontext())
    site = tool.Site(config(tmp_path))
    label(site.backups, "kept", segment(4), dt.datetime.now())
    text = site.backups / "kept" / "backup_label"
    text.write_text(text.read_text().replace("UTC", "KST"))
    with pytest.raises(tool.Refused, match="label"):
        tool.prune(site, apply=True)


@pytest.fixture
def away(tmp_path, monkeypatch):
    """A site whose off-site folder is on another file system. ``age`` only passes its input on."""
    if os.name == "nt" or not Path("/dev/shm").is_dir():
        pytest.skip("folders are held open by handle; the Linux lanes run it")
    programs, mount = tmp_path / "bin", Path("/dev/shm") / f"pitr-{uuid4().hex}"
    programs.mkdir()
    (programs / "age").write_text("#!/bin/sh\nexec cat\n")
    (programs / "age").chmod(0o755)
    monkeypatch.setenv("PATH", f"{programs}{os.pathsep}{os.environ['PATH']}")
    (mount / "wal").mkdir(parents=True)
    site = tool.Site(config(tmp_path, offsite=str(mount / "wal"), recipient=KEY))
    assert site.archive.stat().st_dev != mount.stat().st_dev
    try:
        assert tool.offsite_init(site) == {"marked": True}
        for n in range(1, 7):
            (site.archive / segment(n)).write_bytes(b"w%d" % n)
        yield site
    finally:
        shutil.rmtree(mount)


class BeforeTheThird:
    """In the place of the name pattern: ``send`` asks it once per file, right before it opens that file."""
    def __init__(self, happens):
        self.real, self.happens, self.asked = tool.WANTED, happens, 0

    def fullmatch(self, name):
        self.asked += 1
        if self.asked == 3:
            self.happens()
        return self.real.fullmatch(name)


def replaced(site):
    """The path names another folder from now on, as it does when a connection goes down. Returns the folder it named."""
    real = site.offsite.rename(site.offsite.with_name("real"))
    site.offsite.mkdir()
    return real


def test_send_stays_with_the_folder_it_opened_and_counts_what_arrived(away, monkeypatch):
    found = []
    monkeypatch.setattr(tool, "WANTED", BeforeTheThird(lambda: found.append(replaced(away))))
    assert tool.send(away) == 6
    assert {p.name for p in found[0].glob("*")} == {tool.OFFSITE_MARK} | {segment(n) + ".gz.age" for n in range(1, 7)}
    assert list(away.offsite.iterdir()) == []


def test_send_does_not_count_a_file_that_is_gone_again(away, monkeypatch):
    monkeypatch.setattr(tool, "WANTED", BeforeTheThird((away.offsite / (segment(1) + ".gz.age")).unlink))
    with pytest.raises(tool.Refused, match="not in the off-site folder"):
        tool.send(away)


def test_prune_removes_only_from_the_folder_it_listed(away, monkeypatch):
    monkeypatch.setattr(tool.Site, "server", lambda site: {"segment": SIZE})
    monkeypatch.setattr(tool, "keep_from", lambda *_: segment(4))
    assert tool.send(away) == 6
    found, names = [], {segment(n) + ".gz.age" for n in range(1, 7)}

    def another_folder(*_):  # after the list was made, before anything is removed
        found.append(replaced(away))
        for name in names:
            (away.offsite / name).write_bytes(b"someone else's")
    monkeypatch.setattr(tool, "record_gaps", another_folder)
    assert tool.prune(away, apply=True)["deleteOffSite"] == 3
    assert {p.name for p in away.offsite.iterdir()} == names
    assert {p.name for p in found[0].glob("0*")} == {segment(n) + ".gz.age" for n in range(4, 7)}


@pytest.mark.parametrize("arrived", [True, False])
def test_verify_asks_the_folder_that_was_written_to(away, monkeypatch, arrived):
    """Right after ``send`` the path names another marked folder that says the opposite about the closed file."""
    last, name = segment(6), segment(6) + ".gz.age"
    monkeypatch.setattr(tool, "state", lambda server: "on")
    monkeypatch.setattr(tool.Site, "server", lambda site: {"segment": SIZE, "archiver": {"last": last}, "settings": {
        "archive_command": {"value": tool.archive_command(site.floor)}, "archive_timeout": {"value": str(tool.ARCHIVE_TIMEOUT)}}})
    monkeypatch.setattr(tool.Site, "files", lambda site: {"spool": {}})
    if not arrived:  # it was there when send listed the folder, so it is not sent again, and it is gone at the end
        (away.offsite / name).write_bytes(b"earlier")
        monkeypatch.setattr(tool, "WANTED", BeforeTheThird((away.offsite / name).unlink))
    real = tool.send

    def then_another_folder(*args):
        try:
            return real(*args)
        finally:
            replaced(away)
            (away.offsite / tool.OFFSITE_MARK).touch()
            if not arrived:
                (away.offsite / name).write_bytes(b"someone else's")
    monkeypatch.setattr(tool, "send", then_another_folder)
    if arrived:
        assert tool.verify(away, switch=False) == {"verified": True, "segment": last, "moved": 0, "sentOffSite": 6}
    else:
        with pytest.raises(tool.Refused, match="did not reach the off-site folder"):
            tool.verify(away, switch=False)


def test_the_mark_goes_only_below_a_connection_point(away, tmp_path):
    with pytest.raises(tool.Refused, match="connection point itself"):
        tool.offsite_init(tool.Site(config(tmp_path, offsite="/dev/shm", recipient=KEY)))
    assert not (Path("/dev/shm") / tool.OFFSITE_MARK).exists()
    # The connection is down: what the path names is a folder of the system disk, and the archive is on another one.
    (tmp_path / "plain").mkdir()
    assert (tmp_path / "plain").stat().st_dev == Path("/").stat().st_dev
    other = away.offsite.parent / "archive"
    other.mkdir(mode=0o700)
    with pytest.raises(tool.Refused, match="system disk"):
        tool.offsite_init(tool.Site(config(tmp_path, archive=str(other), offsite=str(tmp_path / "plain"), recipient=KEY)))
    assert list((tmp_path / "plain").iterdir()) == []
