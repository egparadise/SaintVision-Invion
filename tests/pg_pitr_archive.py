"""``tools/pitr_archive.py`` on the PostgreSQL of docker-compose.prod.yml, end to end.

Only on a disposable GitHub-hosted Linux runner: it restarts Docker, fills a disk and starts services.
The caller mounts two separate file systems, ``PITR_DATA`` (the database volume) and ``PITR_OFFSITE``.
One runner plays every PC, so a pass says that the tools and the procedure work, not that PC3 is ready.
"""

import contextlib
import datetime as dt
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tarfile
import threading
import time
from uuid import UUID, uuid4

import psycopg
import pytest

ROOT = Path(__file__).resolve().parents[1]
for entry in (ROOT / "tools", ROOT / "src", ROOT / "services/control-plane/src"):
    sys.path.insert(0, str(entry))
import on_site_evidence  # noqa: E402
import pitr_archive as tool  # noqa: E402

UTC = dt.timezone.utc
CONTAINER, PROJECT = "saintvision-postgres", "pitrcheck"
PASSWORD, TENANT, EPOCH = uuid4().hex, uuid4(), uuid4()
DSN = f"postgresql://postgres:{PASSWORD}@127.0.0.1:5432/saintvision"
RESULT = ROOT / "dist"


def run(*args, ok=True, **options):
    done = subprocess.run(list(map(str, args)), capture_output=True, text=True, timeout=options.pop("timeout", 300), **options)
    assert not ok or done.returncode == 0, (args[:3], done.returncode, done.stderr[-800:])
    return done


def docker(*args):
    return run("docker", *args).stdout.strip()


def note(**facts):
    """Only numbers, times and fixed words: this file is uploaded from a public repository."""
    RESULT.mkdir(exist_ok=True)
    with (RESULT / "pitr-measured.jsonl").open("a", encoding="utf-8") as out:
        out.write(json.dumps(facts, sort_keys=True) + "\n")
    print(json.dumps(facts, sort_keys=True), flush=True)


def query(text, *values, dsn=DSN):
    with psycopg.connect(dsn, connect_timeout=5) as conn:
        cursor = conn.execute(text, values or None)
        return cursor.fetchall() if cursor.description else None


def wait(what, check, seconds=90):
    deadline = time.monotonic() + seconds
    while True:
        with contextlib.suppress(psycopg.OperationalError, tool.Refused):
            if value := check():
                return value
        assert time.monotonic() < deadline, what
        time.sleep(.3)


def answering():
    return wait("the database does not answer", lambda: query("SELECT 1"))


class Place:
    def __init__(self, base: Path):
        assert os.environ["GITHUB_ACTIONS"] == "true" and os.environ["RUNNER_ENVIRONMENT"] == "github-hosted"
        self.base, self.data = base, Path(os.environ["PITR_DATA"])
        self.offsite, self.bases = Path(os.environ["PITR_OFFSITE"]) / "wal", base / "bases"
        for path in (base / "wal", self.bases, self.offsite, base / "restore-pc"):
            path.mkdir(mode=0o700, parents=True)
        run("age-keygen", "-o", base / "restore-pc" / "key")
        self.recipient = run("age-keygen", "-y", base / "restore-pc" / "key").stdout.strip()
        self.image = run(sys.executable, ROOT / "tools/ci_images.py", "--ref", "postgres:16-alpine").stdout.strip()
        self.image = docker("image", "inspect", "-f", "{{.Id}}", self.image)
        self.environment = {**os.environ, "POSTGRES_PASSWORD": PASSWORD, "INV_RECOVERY_EPOCH": str(EPOCH),
                            "INV_POSTGRES_VOLUME": "pitrcheck-db", "SAINTVISION_DEV_CERT_DIR": str(base),
                            **{name: "unused" for name in ("INV_WEB_AUTH_CONFIG", "INV_BUSINESS_DSN", "INV_RUNTIME_DSN", "MINIO_ROOT_USER",
                                                           "MINIO_ROOT_PASSWORD", "INV_MINIO_IMAGE", "INV_MINIO_VOLUME", "INV_CONFIG_VOLUME",
                                                           "INV_WORKER_CONFIG_VOLUME")}}
        (self.data / "volume").mkdir()
        docker("volume", "create", "--opt", "type=none", "--opt", "o=bind", "--opt", f"device={self.data / 'volume'}", "pitrcheck-db")
        self.compose("up", "-d", "--pull=never", "--no-deps", "postgres")
        answering()
        run(sys.executable, "-m", "alembic", "upgrade", "head", cwd=ROOT,
            env={**self.environment, "INV_MIGRATION_DSN": DSN.replace("postgresql:", "postgresql+psycopg:")})
        query("INSERT INTO inv.control_epoch(singleton,epoch) VALUES (true,%s)", str(EPOCH))
        query("INSERT INTO public.tenants(tenant_id,slug,display_name,created_at) VALUES (%s,'synthetic','Synthetic',now())", TENANT)
        self.user = "usr_" + "0" * 25 + "1"
        query("INSERT INTO public.users(user_id,tenant_id,external_subject,display_name,status,created_at,updated_at,version)"
              " VALUES (%s,%s,'sub','Operator','active',now(),now(),1)", self.user, TENANT)
        self.config()
        self.count = 0

    def compose(self, *args):
        return run("docker", "compose", "-p", PROJECT, "-f", ROOT / "docker-compose.prod.yml", *args, env=self.environment, cwd=ROOT)

    def config(self, **changes):
        self.path = self.base / "pitr.json"
        self.path.write_text(json.dumps({"container": CONTAINER, "archive": str(self.base / "wal"), "backups": str(self.bases),
                                         "offsite": str(self.offsite), "recipient": self.recipient, "minFreeGiB": 1.5, "keepDays": 7, **changes}))
        self.site = tool.Site(self.path)
        return self.site

    def cli(self, *args, expect=0):
        done = run(sys.executable, ROOT / "tools/pitr_archive.py", "--config", self.path, *args, ok=False)
        value = json.loads(done.stdout)
        assert done.returncode == expect, value
        assert CONTAINER not in done.stdout and str(self.base) not in done.stdout and self.recipient not in done.stdout
        return value

    def identity(self):
        """What the release tool compares: the same container, configuration and mounts."""
        one = json.loads(docker("container", "inspect", CONTAINER))[0]
        return one["Id"], one["Config"]["Labels"]["com.docker.compose.config-hash"], one["Mounts"], one["Image"]

    def base_backup(self, name):
        """The layout of the base backup command: NAME.tar.age and NAME/backup_label; the plain copy is dropped."""
        plain = self.base / "plain"
        plain.mkdir()
        docker("run", "--rm", "--pull=never", "--network", "container:" + CONTAINER, "--user", f"{os.getuid()}:{os.getgid()}",
               "-v", f"{plain}:/out", self.image, "pg_basebackup", "-h", "127.0.0.1", "-U", "postgres", "-D", "/out/" + name, "-X", "stream", "-c", "fast")
        with tarfile.open(self.base / "base.tar", "w") as tar:
            tar.add(plain / name, arcname=name)
        run("age", "-r", self.recipient, "-o", self.bases / (name + ".tar.age"), self.base / "base.tar")
        (self.bases / name).mkdir()
        shutil.copy(plain / name / "backup_label", self.bases / name)
        shutil.rmtree(plain)
        (self.base / "base.tar").unlink()

    def open_backup(self, name):
        """On the recovery PC, with the key that never was on the database's PC."""
        where = self.base / "restore-pc" / "base"
        shutil.rmtree(where, ignore_errors=True)
        where.mkdir()
        run("bash", "-c", 'set -o pipefail; age -d -i "$1" "$2" | tar -xf - -C "$3"', "_", self.base / "restore-pc" / "key", self.bases / (name + ".tar.age"), where)
        return where / name

    def recover(self, base, target, port=55433):
        """Only what is off-site and the key are used."""
        self.count += 1
        here = self.base / "restore-pc"
        wal, data, name = here / f"wal-{self.count}", here / f"data-{self.count}", f"pitrcheck-restore-{self.count}"
        steps = [["unpack", "--source", self.offsite, "--identity", here / "key", "--out", wal],
                 ["recover", "--base", base, "--wal", wal, "--data", data, "--target-time", target, "--image", self.image, "--name", name, "--port", port]]
        for step in steps:
            done = run(sys.executable, ROOT / "tools/pitr_archive.py", *step, ok=False, timeout=900)
            if done.returncode:
                break
        return name, json.loads(done.stdout)

    def wal(self, megabytes):
        with psycopg.connect(DSN, autocommit=True) as conn:
            for _ in range(megabytes // 8):
                conn.execute("SELECT pg_logical_emit_message(false, 'fill', repeat('x', 8*1024*1024))")


@pytest.fixture(scope="module")
def place(tmp_path_factory):
    return Place(tmp_path_factory.mktemp("pitr"))


def codes(report):
    return {row["code"]: row["level"] for row in report["alarms"]}


# ------------------------------------------------------------------ turning it on

def stored(place):
    return run("sudo", "cat", place.data / "volume" / "postgresql.auto.conf").stdout


def test_check_changes_nothing_and_says_what_is_wrong(place):
    place.cli("offsite-init")
    before = stored(place), place.identity(), query("SELECT pg_postmaster_start_time()")
    found = place.cli("check")
    assert found["ready"] and found["state"] == "off", found
    assert "ARCHIVING_NOT_ON" in codes(place.cli("status", expect=1))
    size = place.cli("capacity", expect=1)  # a new server: nothing can be measured yet, and nothing is guessed
    assert size["unmeasured"] == ["walPerDay", "backup", "keptWithoutBreakSince", "recoverableSince"] and size["enough"] is None
    assert [row["keepDays"] for row in size["needs"]] == [7, 35] and all(row["totalBytes"] is None for row in size["needs"])
    place.config(minFreeGiB=1.2)
    assert any("max_wal_size" in reason for reason in place.cli("check", expect=1)["problems"])
    place.config(minFreeGiB=500)
    assert "refused" in place.cli("enable", expect=2)
    place.config()
    assert before == (stored(place), place.identity(), query("SELECT pg_postmaster_start_time()"))
    assert not run("sudo", "ls", place.data / "volume" / tool.SPOOL, ok=False).stdout
    # Someone else's setting is refused, and stays.
    tool.store(place.site, "archive_timeout", "77")
    assert "refused" in place.cli("enable", expect=2) and "77" in stored(place)
    tool.store(place.site, "archive_timeout", None)
    # wal_level=minimal together with archive_mode=on would keep the server from starting.
    tool.store(place.site, "wal_level", "minimal")
    tool.store(place.site, "max_wal_senders", "0")
    docker("restart", CONTAINER)
    answering()
    assert any("wal_level" in reason for reason in place.cli("check", expect=1)["problems"])
    tool.store(place.site, "wal_level", None)
    tool.store(place.site, "max_wal_senders", None)
    docker("restart", CONTAINER)
    answering()


@pytest.mark.parametrize("after", [0, 1, 2, 3])
def test_an_interruption_at_any_step_leaves_a_server_that_starts(place, monkeypatch, after):
    real, done = tool.store, []

    def store(site, name, value):
        if len(done) == after:
            raise KeyboardInterrupt
        real(site, name, value)
        done.append(name)
    monkeypatch.setattr(tool, "store", store)
    if after == 3:  # everything stored, stopped before the restart
        tool.enable(place.site, with_restart=False)
    else:
        with pytest.raises(KeyboardInterrupt):
            tool.enable(place.site, with_restart=True)
    monkeypatch.undo()
    docker("kill", CONTAINER)
    docker("start", CONTAINER)
    answering()
    assert tool.state(place.site.server()) == ("on" if after == 3 else "off")
    assert place.cli("disable", "--restart")["state"] == "off"
    assert "archive" not in stored(place)


def test_enable_without_restart_can_be_taken_back_without_one(place):
    began = query("SELECT pg_postmaster_start_time()")
    assert place.cli("enable")["state"] == "on-after-restart"
    assert "refused" in place.cli("verify", expect=2)
    assert place.cli("disable") == {"restarted": False, "state": "off"}
    assert query("SELECT pg_postmaster_start_time()") == began


def test_enable_restarts_the_same_container_and_survives_its_replacement(place):
    before = place.identity()
    # Stored first, then activated by the container replacement that the release tool does anyway.
    assert place.cli("enable")["state"] == "on-after-restart"
    place.compose("up", "-d", "--pull=never", "--no-deps", "--force-recreate", "postgres")
    answering()
    assert tool.state(place.site.server()) == "on" and place.identity()[1:] == before[1:]
    assert place.cli("disable", "--restart")["state"] == "off"
    before = place.identity()
    enabled = place.cli("enable", "--restart")
    assert enabled["restarted"] and enabled["state"] == "on" and place.identity() == before
    note(step="enable", outageSeconds=enabled["outageSeconds"])
    assert place.cli("enable", "--restart") == {"restarted": False, "state": "on"}  # repeated: nothing happens
    assert "NO_BASE_BACKUP" in codes(place.cli("status", expect=1))
    checked = place.cli("verify", "--switch")
    assert checked["verified"] and checked["sentOffSite"] >= 1


def test_what_a_reading_account_needs(place):
    """The collector's PITR questions with an account that has no special rights."""
    query("CREATE ROLE pitr_reader LOGIN PASSWORD 'x'")
    reader = DSN.replace(f"postgres:{PASSWORD}", "pitr_reader:x")
    done = run(sys.executable, ROOT / "tools/pitr_readiness.py", "--json", ok=False, env={**os.environ, "INV_PITR_DSN": reader})
    note(step="plain-account-reads-settings", verdict=json.loads(done.stdout)["verdict"])
    query("DROP ROLE pitr_reader")
    assert json.loads(done.stdout)["verdict"] == "possible"


# ------------------------------------------------------------------ recovery and the judge

def record_backup(place, name):
    """With the product's own services: the record, its bytes, and the copy on the other disk."""
    from sqlalchemy import create_engine
    from sqlalchemy.orm import Session
    from saintvision.db.session import tenant_scope
    from saintvision.services import off_site_backup, pilot, verification
    from saintvision.storage.readroot import ReadRoot
    copies = place.offsite.parent / "bases"
    copies.mkdir(exist_ok=True)
    file = place.bases / (name + ".tar.age")
    shutil.copy(file, copies)
    domains = off_site_backup.FailureDomains.from_document({"schemaVersion": off_site_backup.DOMAINS_SCHEMA, "domains": [
        {"id": "database-pc", "mounts": [{"locationPrefix": "host://database-pc/", "readRoot": str(place.bases)}]},
        {"id": "restore-pc", "mounts": [{"locationPrefix": "nas://restore-pc/", "readRoot": str(copies)}]}]})
    engine = create_engine(DSN.replace("postgresql:", "postgresql+psycopg:"))
    now = dt.datetime.now(UTC)
    with Session(engine, expire_on_commit=False) as session, session.begin(), tenant_scope(session, TENANT):
        row = pilot.record_backup(session, tenant_id=TENANT, kind="base", location_ref="host://database-pc/" + file.name, now=now, byte_size=file.stat().st_size)
        verification.verify_backup_bytes(session, tenant_id=TENANT, backup_id=row.backup_id, path=file, now=now, allowed_root=ReadRoot(place.bases))
        source = row.backup_id
    with Session(engine, expire_on_commit=False) as session, session.begin(), tenant_scope(session, TENANT):
        copy = off_site_backup.record_off_site_copy(session, tenant_id=TENANT, source_backup_id=source, location_ref="nas://restore-pc/" + file.name,
                                                    domains=domains, actor_id=place.user, now=dt.datetime.now(UTC)).as_dict()
    engine.dispose()
    return next(value for key, value in copy.items() if key.lower() in ("backupid", "backup_id"))


def test_recovery_to_a_target_time_from_off_site_copies_passes_the_judge(place):
    place.base_backup("base-1")
    backup = record_backup(place, "base-1")
    opened = place.open_backup("base-1")  # copied before the window, as the procedure says
    sha = os.environ["GITHUB_SHA"]
    began, shots = query("SELECT clock_timestamp()")[0][0], {}
    shots["before"] = on_site_evidence.snapshot(DSN)
    time.sleep(.5)
    target = query("SELECT clock_timestamp()")[0][0]
    time.sleep(.5)
    query("INSERT INTO public.tenants(tenant_id,slug,display_name,created_at) VALUES (%s,'after','After',now())", uuid4())
    shots["after"] = on_site_evidence.snapshot(DSN)
    failed = time.monotonic()
    place.cli("verify", "--switch")
    collected = time.monotonic()
    name, found = place.recover(opened, target.isoformat())
    assert found.get("recovered"), (found, docker("logs", "--tail", "20", name))
    copy = DSN.replace(":5432", ":55433")
    assert query("SELECT count(*) FROM public.tenants WHERE slug='after'", dsn=copy) == [(0,)]
    shots["target"] = on_site_evidence.snapshot(copy)
    ready = time.monotonic()
    shots["still"] = on_site_evidence.snapshot(DSN)
    ended = query("SELECT clock_timestamp()")[0][0]

    folder, item = place.base / "evidence", on_site_evidence.RECOVERY
    folder.mkdir()
    facts = {"targetTime": target.isoformat(), "backup": backup}
    for shot, value in shots.items():
        raw = json.dumps(value).encode()
        (folder / f"{shot}.json").write_bytes(raw)
        facts[shot] = {"file": f"{shot}.json", "sha256": hashlib.sha256(raw).hexdigest()}
    site = on_site_evidence.Site(DSN, str(TENANT))
    database = site.identity()
    images = {name: "sha256:" + "1" * 64 for name in ("postgres", "minio", "control-plane", "worker", "observer")}
    manifest = place.base / "release.json"
    from role_release_manifest import SCHEMA
    manifest.write_text(json.dumps({
        "schemaVersion": SCHEMA, "sourceSha": sha, "composeProject": PROJECT, "alembicVersion": database["revision"], "controlEpoch": database["epoch"],
        "services": {name: {"container": "saintvision-" + name, "imageId": image} for name, image in images.items()}, "configFiles": {}}))
    (folder / f"{item}.json").write_text(json.dumps({
        "schemaVersion": on_site_evidence.SCHEMA, "item": item, "codeSha": sha, "images": images, "environment": "production", "syntheticData": False,
        "systemIdSha256": database["system"], "startedAt": began.isoformat(), "finishedAt": ended.isoformat(), "facts": facts}))
    committed = dt.datetime.fromisoformat(run("git", "show", "-s", "--format=%cI", sha, cwd=ROOT).stdout.strip())

    def judge(hosted):
        return on_site_evidence.judge(folder, manifest=manifest, site=site, code_sha=sha, committed=committed, now=dt.datetime.now(UTC), hosted=hosted)[item]
    # The unchanged judge. hosted=False asks it to read the measurements; as a CI run it has to refuse them.
    judged = judge(False)
    assert judged["status"] == "PASS", judged
    assert judge(True)["status"] == "FAIL"
    note(step="target-time-recovery", judge=judged["status"], rpoSeconds=judged["automatic"]["rpoSeconds"], tables=judged["automatic"]["tables"],
         collectSeconds=round(collected - failed, 1), recoverSeconds=found["seconds"], failureToDatabaseReadySeconds=round(ready - failed, 1))
    docker("rm", "-f", name)


def test_the_collector_passes_both_pitr_items(place):
    out = place.base / "collected"
    done = run(sys.executable, ROOT / "tools/collect_s12_acceptance_evidence.py", "--tenant", TENANT, "--pitr-archive", place.base / "wal",
               "--pitr-backups", place.bases, "--out-dir", out, "--executor", "github-actions", "--allow-unpushed-head", cwd=ROOT, ok=False,
               env={**os.environ, "INV_PITR_DSN": DSN, "INV_READINESS_DSN": DSN})
    bundle = json.loads(next(out.glob("*.json")).read_text(encoding="utf-8"))
    items = {key: bundle["items"][key]["status"] for key in ("pitr-configuration-possible", "pitr-rehearsal-dry-run-observed", "verified-backup-in-retention",
                                                           "verified-off-site-backup", "real-pitr-target-time-recovery")}
    note(step="collector", exit=done.returncode, **items)
    assert items["pitr-configuration-possible"] == items["pitr-rehearsal-dry-run-observed"] == "PASS"
    assert items["verified-off-site-backup"] == "PASS" and items["real-pitr-target-time-recovery"] == "BLOCKED_EXTERNAL"


def test_a_target_the_wal_does_not_reach_fails_and_says_so(place):
    name, found = place.recover(place.open_backup("base-1"), (dt.datetime.now(UTC) + dt.timedelta(days=1)).isoformat(), port=55434)
    assert "does not reach" in found["refused"]
    docker("rm", "-f", name)


# ------------------------------------------------------------------ failures

def late(place):
    """The files look twenty minutes old instead of waiting twenty minutes."""
    run("sudo", "sh", "-c", f"touch -d '-20 minutes' {place.data}/volume/{tool.SPOOL}/0*")


def test_a_failing_archive_folder_keeps_wal_in_the_spool_and_the_database_running(place):
    assert place.cli("status")["alarms"] == []
    (place.base / "wal").chmod(0o500)
    place.wal(64)
    query("SELECT pg_switch_wal()")
    wait("the spool fills", lambda: len(place.site.files()["spool"]) >= 4)
    assert "written" in place.cli("collect", expect=2)["refused"]
    late(place)
    assert codes(place.cli("status", expect=1)) == {"WAL_NOT_COLLECTED": "critical"}
    query("INSERT INTO public.tenants(tenant_id,slug,display_name,created_at) VALUES (%s,'during','During',now())", uuid4())
    (place.base / "wal").chmod(0o700)
    assert place.cli("collect")["moved"] >= 4
    assert place.cli("status")["alarms"] == [] and place.site.files()["spool"] == {}
    # "Archived" according to the server, and nothing there.
    last = place.base / "wal" / place.cli("status")["lastArchived"]
    last.rename(place.base / "aside")
    assert codes(place.cli("status", expect=1)) == {"LAST_WAL_NOT_KEPT": "critical"}
    (place.base / "aside").rename(last)


def test_a_missing_off_site_mount_is_not_filled_locally(place):
    mount = place.offsite.parent
    device = run("findmnt", "-no", "SOURCE", mount).stdout.strip()
    run("sudo", "umount", mount)
    place.wal(32)
    query("SELECT pg_switch_wal()")
    wait("the spool fills", lambda: len(place.site.files()["spool"]) >= 2)
    assert "refused" in place.cli("collect", expect=2)
    assert place.site.files()["spool"] == {} and list(mount.iterdir()) == []  # kept in the archive, nothing under the mount point
    assert codes(place.cli("status", expect=1)) == {"OFF_SITE_UNAVAILABLE": "critical"}
    run("sudo", "mount", device, mount)
    assert place.cli("collect")["sentOffSite"] >= 2
    assert place.cli("status")["alarms"] == []


def test_a_full_data_disk_lets_wal_go_and_the_database_live(place):
    already = len(place.cli("status")["gaps"])
    free = place.site.files()["free"]
    filler = place.data / "filler"
    run("sudo", "fallocate", "-l", free - int(1.35 * tool.GIB), filler)
    left = place.site.files()["free"]
    assert left < place.site.floor
    place.wal(2560)  # nearly twice what is left on the disk
    query("SELECT pg_switch_wal()")
    query("INSERT INTO public.tenants(tenant_id,slug,display_name,created_at) VALUES (%s,'full','Full',now())", uuid4())
    wait("the archive command keeps up", lambda: not place.site.files()["waiting"], 180)
    lowest = place.site.files()["free"]
    found = codes(place.cli("status", expect=1))
    assert found["DATA_DISK_LOW"] == "critical" and found["WAL_MISSING_AFTER_BACKUP"] == "critical", found
    gap, = place.cli("status", expect=1)["gaps"][already:]  # while WAL is let go: the start is known, the end is open
    assert gap["lastKeptAt"] and gap["keptAgainAt"] is None and gap["firstMissing"] < gap["lastMissing"]
    note(step="full-data-disk", freeBeforeGiB=round(left / tool.GIB, 2), walWrittenGiB=2.5, freeAfterGiB=round(lowest / tool.GIB, 2), databaseAnswered=True)
    run("sudo", "rm", filler)
    place.cli("verify", "--switch")
    # Free space alone does not repair the row of WAL; a target after the gap is refused, a new base backup ends the alarm.
    assert codes(place.cli("status", expect=1)) == {"WAL_MISSING_AFTER_BACKUP": "critical"}
    ended, = place.cli("status", expect=1)["gaps"][already:]
    assert ended["keptAgainAt"] > ended["lastKeptAt"] == gap["lastKeptAt"] and ended["firstMissing"] == gap["firstMissing"]
    name, refused = place.recover(place.open_backup("base-1"), dt.datetime.now(UTC).isoformat(), port=55434)
    assert "does not reach" in refused["refused"]
    docker("rm", "-f", name)
    time.sleep(1.1)
    place.base_backup("base-2")
    place.cli("verify", "--switch")
    assert place.cli("status")["alarms"] == []
    assert place.cli("status")["gaps"][already:] == [ended]  # a new base backup ends the alarm, not the record
    size = place.cli("capacity", expect=1)
    assert size["backupBytes"] and size["keptWithoutBreakSince"] and size["recoverableSince"] and size["unmeasured"] == ["walPerDay"]


def test_a_crash_and_a_docker_restart_keep_archiving(place):
    began = query("SELECT pg_postmaster_start_time()")
    run("sudo", "kill", "-9", docker("inspect", "-f", "{{.State.Pid}}", CONTAINER))
    wait("the server comes back by itself", lambda: query("SELECT pg_postmaster_start_time()") > began)
    place.cli("verify", "--switch")
    began, counted = query("SELECT pg_postmaster_start_time()"), time.monotonic()
    run("sudo", "systemctl", "restart", "docker")
    wait("the server comes back after Docker", lambda: query("SELECT pg_postmaster_start_time()") > began, 180)
    note(step="docker-restart", secondsUntilDatabaseAnswered=round(time.monotonic() - counted, 1))
    place.cli("verify", "--switch")
    assert place.cli("status")["alarms"] == []


def test_the_installed_timer_unit_collects_and_reports(place):
    """The unit file itself, run by systemd under the account that owns the folders."""
    unit = (ROOT / "deploy/release/sv-pitr-collect.service").read_text(encoding="utf-8")
    unit = unit.replace("/opt/saintvision/venv/bin/python", sys.executable).replace("/opt/saintvision/current", str(ROOT)).replace("ProtectHome=yes\n", "").replace("PrivateTmp=yes\n", "")
    (place.base / "unit").write_text(unit)
    (place.base / "account").write_text(f"[Service]\nUser={os.getuid()}\nGroup={os.getgid()}\n")
    run("sudo", "install", "-D", "-m", "0644", place.base / "account", "/etc/systemd/system/sv-pitr-collect.service.d/account.conf")
    run("sudo", "install", "-D", "-m", "0644", place.path, "/etc/saintvision/pitr.json")
    run("sudo", "install", "-m", "0644", place.base / "unit", "/etc/systemd/system/sv-pitr-collect.service")
    run("sudo", "install", "-m", "0644", ROOT / "deploy/release/sv-pitr-collect.timer", "/etc/systemd/system/")
    run("sudo", "systemd-analyze", "verify", "/etc/systemd/system/sv-pitr-collect.service", "/etc/systemd/system/sv-pitr-collect.timer")
    try:
        query("SELECT pg_logical_emit_message(false,'x','y'); ")
        query("SELECT pg_switch_wal()")
        wait("the segment is in the spool", lambda: place.site.files()["spool"])
        run("sudo", "systemctl", "daemon-reload")
        run("sudo", "systemctl", "enable", "--now", "sv-pitr-collect.timer")
        # Two different minutes, started by the timer and not by hand.
        reports = wait("two timer runs", lambda: (rows := [json.loads(line) for line in run(
            "sudo", "journalctl", "-u", "sv-pitr-collect.service", "-o", "cat", "--no-pager").stdout.splitlines() if line.startswith("{")])
            and sum("alarms" in row for row in rows) >= 2 and rows, 200)
        assert all(row["alarms"] == [] for row in reports if "alarms" in row) and sum(row.get("moved") or 0 for row in reports) >= 1, reports
        assert run("systemctl", "is-failed", "sv-pitr-collect.service", ok=False).stdout.strip() != "failed"
    finally:
        run("sudo", "systemctl", "disable", "--now", "sv-pitr-collect.timer", ok=False)


def test_prune_leaves_a_recoverable_archive(place, monkeypatch):
    recorded = place.cli("status")["gaps"]
    assert recorded
    def aged(name, days):
        """The label and what PostgreSQL archived about the same backup, both as if it had been taken then."""
        start = next(b.start_segment for b in tool.backups(place.site) if b.name == name)
        history, = (place.base / "wal").glob(start + ".*.backup")
        for path in (place.bases / name / "backup_label", history):
            path.write_text(re.sub(r"(?m)^(START|STOP) TIME: .*$", rf"\1 TIME: {dt.datetime.now(UTC) - dt.timedelta(days=days):%Y-%m-%d %H:%M:%S} UTC", path.read_text()))
        return next(b.start_segment for b in tool.backups(place.site) if b.name == name)
    time.sleep(1.1)
    place.base_backup("base-3")
    place.cli("verify", "--switch")
    # The only backup that reaches seven days back is 20 days old: its WAL stays, and it still recovers after prune.
    first = aged("base-1", 20)
    assert place.cli("prune")["keepFrom"] == first
    assert place.cli("prune", "--apply")["deleteWal"] > 0
    name, found = place.recover(place.open_backup("base-1"), "latest")
    assert found.get("recovered"), found
    docker("rm", "-f", name)
    second = aged("base-2", 8)
    place.config(keepDays=35)
    longer = place.cli("prune")
    assert longer["keepFrom"] is None and longer["deleteWal"] == longer["deleteOffSite"] == 0
    place.config()
    planned = place.cli("prune")
    assert planned["keepFrom"] == second
    assert not planned["applied"] and planned["deleteWal"] > 0 and planned["deleteOffSite"] > 0
    real, calls = Path.unlink, []

    def stop_at_the_second(path, **options):
        if path.parent == place.base / "wal":
            calls.append(path)
            if len(calls) == 2:
                raise KeyboardInterrupt
        real(path, **options)
    with monkeypatch.context() as patched:
        patched.setattr(Path, "unlink", stop_at_the_second)
        with pytest.raises(KeyboardInterrupt):
            tool.prune(place.site, apply=True)
    assert codes(place.cli("status", expect=1)) == {"PRUNE_UNFINISHED": "warning"}
    assert place.cli("prune", "--apply")["deleteWal"] == planned["deleteWal"] - 1
    record = json.loads(sorted((place.base / "wal").glob(".pruned-*.json"))[-1].read_text())
    assert len(record["wal"]) == planned["deleteWal"]
    assert place.cli("prune")["deleteWal"] == 0 and (place.bases / "base-1.tar.age").is_file()
    assert place.cli("status")["alarms"] == []
    assert place.cli("status")["gaps"] == recorded
    name, found = place.recover(place.open_backup("base-2"), "latest")
    assert found.get("recovered"), found
    docker("rm", "-f", name)


def test_disable_and_go_back(place):
    kept = len(list((place.base / "wal").iterdir()))
    assert place.cli("disable")["state"] == "off-after-restart"
    place.cli("collect")
    assert place.cli("status", expect=1)["state"] == "off-after-restart"
    ended = place.cli("disable", "--restart")
    assert ended["state"] == "off" and "archive" not in stored(place)
    note(step="disable", outageSeconds=ended["outageSeconds"])
    assert query("SHOW archive_mode") == [("off",)] and query("SHOW archive_timeout") == [("0",)]
    assert not run("sudo", "ls", place.data / "volume" / tool.SPOOL, ok=False).stdout
    assert len(list((place.base / "wal").iterdir())) >= kept  # what was archived stays
    place.wal(64)
    docker("restart", CONTAINER)
    answering()
    assert place.cli("enable", "--restart")["state"] == "on"  # and on again


def test_the_loss_when_the_database_disk_is_gone(place):
    """Continuous writing, the one-minute collection, then the database and its disk are lost without warning."""
    if tool.state(place.site.server()) != "on":
        place.cli("offsite-init")
        place.cli("enable", "--restart")
    query("CREATE TABLE IF NOT EXISTS public.pitr_ticks(at timestamptz PRIMARY KEY)")
    place.base_backup("base-loss")
    stop, last = threading.Event(), []

    def write():
        with psycopg.connect(DSN, autocommit=True) as conn:
            while not stop.is_set():
                try:
                    last.append(conn.execute("INSERT INTO public.pitr_ticks VALUES (clock_timestamp()) RETURNING at").fetchone()[0])
                except psycopg.Error:
                    return
                time.sleep(.5)
    writer = threading.Thread(target=write)
    writer.start()
    try:
        for _ in range(int(os.environ.get("PITR_LOSS_MINUTES", "1"))):
            time.sleep(60)
            place.cli("collect")
        time.sleep(50)  # the worst moment: just before the next collection
        docker("kill", CONTAINER)
    finally:
        stop.set()
        writer.join(30)
    began = time.monotonic()
    name, found = place.recover(place.open_backup("base-loss"), "latest")
    assert found.get("recovered"), found
    kept = query("SELECT max(at), count(*) FROM public.pitr_ticks", dsn=DSN.replace(":5432", ":55433"))[0]
    assert kept[0], "nothing written after the base backup was recovered"
    lost = (last[-1] - kept[0]).total_seconds()
    note(step="database-disk-lost", minutes=os.environ.get("PITR_LOSS_MINUTES", "1"), lostSeconds=round(lost, 1),
         rowsWritten=len(last), rowsRecovered=kept[1], unpackAndRecoverSeconds=round(time.monotonic() - began, 1))
    assert 0 <= lost <= on_site_evidence.TARGET_RPO_SECONDS
    docker("rm", "-f", name)


UNIT = "sv-pitr-offsite.service"


def far_side():
    """The folder on the recovery PC that the installed service connects. Only the loss job has that service."""
    return Path(re.search(r"(?m)^FAR=[^:]+:(.+)$", Path("/etc/saintvision/pitr-offsite.env").read_text())[1])


def connected(mount):
    """The installed service is up and both sides show the same new file."""
    run("sudo", "systemctl", "start", UNIT)
    sign, there = mount / f"sign-{uuid4().hex}", far_side()

    def same():
        if not os.path.ismount(mount):
            return False
        sign.touch()
        return (there / sign.name).exists()

    def quietly():
        with contextlib.suppress(OSError):
            return same()
    wait("the off-site folder is connected", quietly)
    sign.unlink()


def cut(mount, how):
    """Returns when the path names a plain folder of this PC again."""
    run("sudo", "systemctl", *(["stop"] if how == "stop" else ["kill", "-s", "KILL"]), UNIT)
    until = time.monotonic() + 60
    while time.monotonic() < until:  # without a pause: the service connects again by itself
        with contextlib.suppress(OSError):
            os.stat(mount)
            if not os.path.ismount(mount):
                return
    raise AssertionError("the connection did not go down")


def under(mount, tmp_path):
    """What lies on this PC's own disk below the connection point, whether something is connected over it or not."""
    view = tmp_path / "view"
    view.mkdir(exist_ok=True)
    run("sudo", "mount", "--bind", "/", view)
    try:
        return sorted(str(p.relative_to(view / mount.relative_to("/"))) for p in (view / mount.relative_to("/")).rglob("*"))
    finally:
        run("sudo", "umount", view)


@pytest.fixture
def remote(request, tmp_path):
    """A site that sends over the installed connection: into the connection point itself, or into a folder below it."""
    mount, far = Path(os.environ["PITR_OFFSITE"]), far_side()
    run("sudo", "systemctl", "stop", UNIT)  # the far side is set up and cleared while nothing here remembers what it held
    before = {p.name for p in far.iterdir()}
    below = "." if request.param[1] == "itself" else "cut"
    offsite = mount / below
    (far / below).mkdir(exist_ok=True)
    (far / below / tool.OFFSITE_MARK).touch()  # as a site that was set up before offsite-init refused the connection point
    connected(mount)
    for name in ("wal", "bases"):
        (tmp_path / name).mkdir(mode=0o700)
    run("age-keygen", "-o", tmp_path / "key")
    (tmp_path / "pitr.json").write_text(json.dumps({
        "container": "none", "archive": str(tmp_path / "wal"), "backups": str(tmp_path / "bases"), "offsite": str(offsite),
        "recipient": run("age-keygen", "-y", tmp_path / "key").stdout.strip(), "minFreeGiB": 1, "keepDays": 7}))
    site = tool.Site(tmp_path / "pitr.json")
    for n in range(1, 7):
        (site.archive / f"{1:08X}{0:08X}{n:08X}").write_bytes(os.urandom(1 << 20))
    clean = under(mount, tmp_path)
    yield site, mount, request.param[0], lambda: [name for name in under(mount, tmp_path) if name not in clean]
    run("sudo", "systemctl", "stop", UNIT)
    for path in far.iterdir():
        if path.name not in before:
            shutil.rmtree(path) if path.is_dir() else path.unlink()
    connected(mount)


@pytest.mark.parametrize("remote", [(how, where) for where in ("itself", "below") for how in ("stop", "kill")], indirect=True, ids="-".join)
def test_a_connection_loss_between_two_files_writes_nothing_on_this_pc(remote, monkeypatch):
    site, mount, how, written_here = remote
    there = far_side() / site.offsite.relative_to(mount)

    class BeforeTheThird:
        """In the place of the name pattern: ``send`` asks it once per file, right before it opens that file."""
        asked = 0

        def fullmatch(self, name, real=tool.WANTED):
            self.asked += 1
            if self.asked == 3:
                cut(mount, how)
            return real.fullmatch(name)
    with monkeypatch.context() as patched:
        patched.setattr(tool, "WANTED", BeforeTheThird())
        with pytest.raises(tool.Refused, match="could not be written"):
            tool.send(site)
    connected(mount)
    assert written_here() == []
    assert len(list(there.glob("*.gz.age"))) == 2
    assert tool.send(site) == 4  # what did not arrive, and only that
    assert len(list(there.glob("*.gz.age"))) == 6 and list(there.glob("*.tmp")) == []


@pytest.mark.parametrize("remote", [("stop", "itself")], indirect=True, ids="-".join)
def test_prune_after_a_connection_loss_says_so_and_can_be_finished(remote, monkeypatch):
    site, mount, how, _ = remote
    edge = f"{1:08X}{0:08X}{4:08X}"
    assert tool.send(site) == 6
    monkeypatch.setattr(tool.Site, "server", lambda site: {"segment": 1 << 20})
    monkeypatch.setattr(tool, "keep_from", lambda *_: edge)
    with monkeypatch.context() as patched:
        patched.setattr(tool, "record_gaps", lambda *_: cut(mount, how))  # the list is made, nothing is removed yet
        with pytest.raises(tool.Refused, match="run prune again"):
            tool.prune(site, apply=True)
    connected(mount)
    assert (site.archive / tool.PRUNING).is_file() and len(list(far_side().glob("0*.gz.age"))) == 6
    assert tool.prune(site, apply=True)["deleteOffSite"] == 3
    assert not (site.archive / tool.PRUNING).exists() and min(p.name for p in far_side().glob("0*.gz.age"))[:24] == edge
