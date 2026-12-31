"""Test branch only. 01b-1 rolled back while WAL archiving is stored or on: the real field blocks and the real restore script."""
import json, os, subprocess, sys, time
from pathlib import Path
ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "tests"), str(ROOT / "tools")]
import psycopg
import pg_pitr_archive as lab
import pc3_restore

OLD = "0074_device_withdrawal"
real_run = lab.run
lab.run = lambda *a, **k: real_run(*[OLD if x == "head" else x for x in a], **k)   # the server starts at the old revision
setup = (ROOT / "ci-only/paste_ci.py").read_text(encoding="utf-8").split('for name in ("NB-90a"')[0]
exec(compile(setup, str(ROOT / "ci-only/paste_ci.py"), "exec"))
lab.run = real_run
C, WAL = lab.CONTAINER, place.base / "wal"


def started():
    return json.loads(lab.docker("container", "inspect", C))[0]["State"]["StartedAt"]


def utcnow():
    return dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%fZ")


def revision():
    return lab.query("SELECT version_num FROM public.alembic_version")[0][0]


def spool():
    names = subprocess.run(["sudo", "ls", str(place.data / "volume" / lab.tool.SPOOL)], capture_output=True, text=True)
    return names.stdout.split() if names.returncode == 0 else None


def backup(name):
    """The same manifest fields the restore script reads, from the product's own functions."""
    here = HERE / "private" / name
    here.mkdir(mode=0o700)
    with (here / "snapshot.dump").open("wb") as out:
        subprocess.run(["docker", "exec", C, "pg_dump", "-U", "postgres", "-Fc", "saintvision"], stdout=out, check=True)
    with psycopg.connect(lab.DSN) as conn:
        oid, size = conn.execute("SELECT oid::bigint,pg_database_size(oid) FROM pg_database WHERE datname=current_database()").fetchone()
        manifest = dict(format="pc3-pg16-v1", revision=OLD, sourceOid=oid, databaseBytes=size, properties=pc3_restore.database_properties(conn),
                        operational=pc3_restore.operational_settings(conn), inventory=pc3_restore.inventory(conn),
                        archiveSha256=hashlib.sha256((here / "snapshot.dump").read_bytes()).hexdigest(), archiveBytes=(here / "snapshot.dump").stat().st_size)
    (here / "manifest.json").write_text(json.dumps(manifest, sort_keys=True))
    return here, utcnow()


def upgrade():
    lab.run(sys.executable, "-m", "alembic", "upgrade", "head", cwd=ROOT,
            env={**place.environment, "INV_MIGRATION_DSN": lab.DSN.replace("postgresql:", "postgresql+psycopg:")})


def recreate():
    place.compose("up", "-d", "--pull=never", "--no-deps", "--force-recreate", "postgres")
    lab.answering()


def restore(here):
    done = lab.run("bash", ROOT / "ci-only/rollback-01b1-restore.sh", ok=False, env={
        **os.environ, "BACKUP_DIR": str(here), "EXPECTED_MANIFEST_SHA256": hashlib.sha256((here / "manifest.json").read_bytes()).hexdigest(),
        "EXPECTED_RECOVERY_EPOCH": str(lab.EPOCH)})
    preserved = re.search(r"preserved=(\w+)", done.stdout)
    check("2 the real restore script swaps the old database in", done.returncode == 0 and preserved and revision() == OLD, (done.returncode, done.stdout[-300:], done.stderr[-600:]))
    lab.query("ALTER DATABASE saintvision CONNECTION LIMIT -1")
    return preserved[1]


def drop(name):
    with psycopg.connect(lab.DSN, autocommit=True) as conn:
        conn.execute(f'DROP DATABASE "{name}"')


def units():
    return subprocess.run(["systemctl", "is-active", "sv-pitr-collect.timer", "sv-pitr-offsite.service"], capture_output=True, text=True).stdout.split()


def off(restart):
    rc, out = pc3.paste(fill("NB-96", CONTAINER=C, RESTART=restart), answer=C)
    lab.answering()
    check(f"NB-96 RESTART={restart} ends off", rc == 0 and state() == "off" and spool() is None, (rc, out, state(), spool()))


def on_later():
    rc, out = pc3.paste(fill("NB-92", CONTAINER=C, RESTART="no"), answer=C)
    check("NB-92 stores the settings", rc == 0 and state() == "on-after-restart", (rc, out))


def connect():
    rc, out = pc3.paste(fill("NB-90b", CONFIG=config, FAR_HOST=os.environ["USER"] + "@127.0.0.1", FAR_WAL=FAR, SEEN=HERE / "seen"))
    check("NB-90b connects", rc == 0 and "OFFSITE_READY" in out, (rc, out))


rc, out = far_pc.paste(fill("NB-90a", FAR_WAL=FAR))
check("NB-90a", rc == 0, (rc, out))
connect()

print("== A: rolled back before the container was replaced")
on_later()
here, finished = backup("a")
began = started()
upgrade()
off("no")
check("A the database was not restarted and the first receipt stays valid", started() == began and began < finished)
gone = restore(here)
recreate()
check("A off after step 4 replaces the container", state() == "off" and spool() is None)
drop(gone)

print("== B: archiving on, NB-93 not done, step 4 replaces PostgreSQL")
on_later()
here, finished = backup("b")
upgrade()
recreate()
check("B on, and the replacement already made the first receipt too old", state() == "on" and started() > finished)
place.wal(160)
time.sleep(5)
filled_spool = len(spool() or ())
check("B nobody empties the spool", filled_spool >= 5, filled_spool)
subprocess.run(["sudo", "systemctl", "stop", "sv-pitr-offsite.service"], check=True)
rc, out = pc3.paste(fill("NB-96", CONTAINER=C, RESTART="yes"), answer=C)
lab.answering()
once = started()
check("B with the recovery PC away NB-96 stops, already off", rc not in (0, None) and state() == "off" and "off-site folder" in out, (rc, out, state()))
subprocess.run(["sudo", "systemctl", "start", "sv-pitr-offsite.service"], check=True)
lab.wait("no mount", lambda: subprocess.run(["mountpoint", "-q", str(HERE / "seen")]).returncode == 0)
off("yes")
check("B the second NB-96 finishes without another restart", started() == once)
kept = len([p for p in WAL.iterdir() if lab.tool.SEGMENT.fullmatch(p.name)])
check("B what waited in the spool is in the archive", kept >= filled_spool, (kept, filled_spool))
check("B nothing is left running", "active" not in units(), units())
rc, out = pc3.paste(fill("NB-96", CONTAINER=C, RESTART="yes"), answer=C)
again = started()
check("B NB-96 after a finished NB-96 refuses and changes nothing", rc not in (0, None) and state() == "off" and spool() is None and started() == again == once, (rc, out))
gone = restore(here)
check("B the restore leaves no WAL behind", spool() is None and len([p for p in WAL.iterdir() if lab.tool.SEGMENT.fullmatch(p.name)]) == kept)
recreate()
check("B off after step 4 replaces the container", state() == "off" and revision() == OLD)
drop(gone)

print("== C: once more, this time through NB-93 and a base backup; step 4 does not replace PostgreSQL")
connect()
on_later()
here, finished = backup("c")
upgrade()
recreate()
rc, out = pc3.paste(B["NB-93"], limit=300)
check("C NB-93 passes when no earlier base backup exists", rc == 0 and "ARCHIVING_OK" in out, (rc, out))
place.base_backup("first")
lab.run(sys.executable, ROOT / "tools/pitr_archive.py", "--config", "/etc/saintvision/pitr.json", "verify", "--switch")
check("C the timer runs", units() == ["active", "active"], units())
off("yes")
check("C NB-96 stopped the timer itself", "active" not in units(), units())
gone = restore(here)
time.sleep(70)
check("C no timer comes back and archiving stays off without a replacement", state() == "off" and spool() is None and "active" not in units())
drop(gone)

print("== D: 01b-1 again when an earlier base backup exists")
connect()
on_later()
upgrade()
recreate()
rc, out = pc3.paste(B["NB-93"], limit=300)
check("D NB-93 before a new base backup stops at the gap", rc not in (0, None) and "WAL_MISSING_AFTER_BACKUP" in out, (rc, out))
place.base_backup("second")
rc, out = pc3.paste(B["NB-93"], limit=300)
check("D NB-93 passes after a new base backup", rc == 0 and "ARCHIVING_OK" in out, (rc, out))
lab.note(step="rollback", failed=len(bad))
print("FAILED" if bad else "ALL OK", bad)
raise SystemExit(bool(bad))
