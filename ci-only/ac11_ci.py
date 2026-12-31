"""Test branch only. Real restores and the three faults on a disposable server; then the AC-11 validator."""
import datetime as dt, json, os, re, shutil, signal, subprocess, sys, time
from pathlib import Path
from uuid import uuid4
ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tests"))
import pg_pitr_archive as lab
tool, query, docker, run = lab.tool, lab.query, lab.docker, lab.run
UTC = dt.timezone.utc
base = Path(os.environ["RUNNER_TEMP"]).resolve() / "ac11"
base.mkdir(mode=0o700)
records, field_tree = Path(os.environ["RECORDS"]), Path(os.environ["AC11_TREE"])
place = lab.Place(base / "lab")
inbox = base / "in"
inbox.mkdir()
began = dt.datetime.now(UTC)


def rec(*args, cwd=ROOT, expect=(0,)):
    done = subprocess.run([sys.executable, "-B", records / "pitr_records.py", *map(str, args)], cwd=cwd, capture_output=True, text=True)
    assert done.returncode in expect, (args[0], done.returncode, done.stdout[-500:], done.stderr[-500:])
    return done


def restore(folder, backup):
    here = inbox / folder
    here.mkdir(exist_ok=True)
    opened = place.open_backup(backup)
    query("INSERT INTO public.tenants(tenant_id,slug,display_name,created_at) VALUES (%s,%s,'Row',now())", uuid4(), "row-" + folder)
    (here / "before.json").write_text(json.dumps(lab.on_site_evidence.snapshot(lab.DSN)))
    time.sleep(.3)
    target = query("SELECT clock_timestamp()")[0][0]
    time.sleep(.3)
    query("INSERT INTO public.tenants(tenant_id,slug,display_name,created_at) VALUES (%s,%s,'After',now())", uuid4(), "after-" + folder)
    (here / "after.json").write_text(json.dumps(lab.on_site_evidence.snapshot(lab.DSN)))
    place.cli("verify", "--switch")
    name, found = place.recover(opened, target.isoformat())
    assert found.get("recovered"), found
    (here / "recover.json").write_text(json.dumps(found))
    (here / "target.json").write_text(json.dumps(lab.on_site_evidence.snapshot(lab.DSN.replace(":5432", ":55433"))))
    docker("rm", "-f", name)
    print("restored", folder, flush=True)


def status_record(folder):
    rec("run", "--out", inbox / folder / "verifier.json", "--", sys.executable, "tools/pitr_archive.py", "--config", place.path, "status", expect=(1,))


def command(value):
    tool.store(place.site, "archive_command", value)
    query("SELECT pg_reload_conf()")
    lab.wait("the setting is in force", lambda: place.site.server()["settings"]["archive_command"]["value"] == value)


place.cli("offsite-init")
place.cli("enable", "--restart")
place.base_backup("base-1")
place.cli("verify", "--switch")
restore("smoke-1", "base-1")
restore("smoke-2", "base-1")
real = tool.archive_command(place.site.floor)

# 1. PostgreSQL's archive command ends with an error: nothing is lost, and the check says so
(inbox / "fault-nonzero").mkdir()
since = dt.datetime.now(UTC)
command("false")
query("SELECT pg_logical_emit_message(false,'x','y')"); query("SELECT pg_switch_wal()")
lab.wait("the archive command fails", lambda: (place.site.server()["archiver"]["failedAt"] or 0) > since.timestamp())
rec("archiver", "--config", place.path, "--since", since.isoformat(), "--out", inbox / "fault-nonzero/source.json")
status_record("fault-nonzero")
command(real)
restore("fault-nonzero", "base-1")

# 2. It ends well and keeps nothing: WAL is lost, only a new base backup helps
(inbox / "fault-silent-empty").mkdir()
since = dt.datetime.now(UTC)
command("true")
query("SELECT pg_logical_emit_message(false,'x','y')"); query("SELECT pg_switch_wal()")
lab.wait("the empty archive command succeeds", lambda: (place.site.server()["archiver"]["lastAt"] or 0) > since.timestamp())
rec("archiver", "--config", place.path, "--since", since.isoformat(), "--out", inbox / "fault-silent-empty/source.json")
command(real)  # the setting looks right again: the check has to find the loss itself
found = place.cli("status", expect=1)
assert {row["code"] for row in found["alarms"]} & {"LAST_WAL_NOT_KEPT", "WAL_MISSING_AFTER_BACKUP"}, found
status_record("fault-silent-empty")
place.cli("verify", "--switch")
time.sleep(1.1)
place.base_backup("base-2")
restore("fault-silent-empty", "base-2")

# 3. The removal of old WAL is killed half-way
(inbox / "fault-retention").mkdir()
time.sleep(1.1)
place.base_backup("base-3")
place.cli("verify", "--switch")
start = next(b.start_segment for b in tool.backups(place.site) if b.name == "base-2")
history, = (place.base / "wal").glob(start + ".*.backup")
for path in (place.bases / "base-2" / "backup_label", history):
    path.write_text(re.sub(r"(?m)^(START|STOP) TIME: .*$", rf"\1 TIME: {dt.datetime.now(UTC) - dt.timedelta(days=8):%Y-%m-%d %H:%M:%S} UTC", path.read_text()))
killer = ("import os, signal, sys; from pathlib import Path; sys.path.insert(0, 'tools'); import pitr_archive as t\n"
          "real, seen = Path.unlink, []\n"
          "def stop(p, **o):\n    seen.append(p)\n    if len(seen) == 3: os.kill(os.getpid(), signal.SIGKILL)\n    real(p, **o)\n"
          "Path.unlink = stop\nt.main(['--config', sys.argv[1], 'prune', '--apply'])")
rec("run", "--out", inbox / "fault-retention/source.json", "--", sys.executable, "-c", killer, place.path, expect=(137,))
status_record("fault-retention")
assert {row["code"] for row in place.cli("status", expect=1)["alarms"]} == {"PRUNE_UNFINISHED"}
place.cli("prune", "--apply")
restore("fault-retention", "base-2")

time.sleep(1.1)
place.cli("verify", "--switch")
rec("capture", "--config", place.path, "--out", inbox / "capture.json")
wal = base / "readback"
place_key = place.base / "restore-pc" / "key"
run(sys.executable, ROOT / "tools/pitr_archive.py", "unpack", "--source", place.offsite, "--identity", place_key, "--out", wal)
rec("copies", "--wal", wal, "--out", inbox / "copies.json")
ended = json.loads((inbox / "capture.json").read_text())["wal"][-1]["closedAt"]

# The catalogue, with an environment that says what this is
import hashlib
h = lambda text: hashlib.sha256(text.encode()).hexdigest()
field_sha = run("git", "rev-parse", "HEAD", cwd=field_tree).stdout.strip()
common = {"sourceHeadSha": field_sha, "checkoutTreeSha": run("git", "rev-parse", "HEAD^{tree}", cwd=field_tree).stdout.strip(), "cleanCheckout": True,
          "sourceRunId": "disposable-1", "nodes": {n: h("synthetic-" + n) for n in ("worker1", "worker2", "worker3", "worker4", "colocated")},
          "inventoryRevision": h("synthetic"), "environment": {"topology": "disposable-github-runner", "comparableGroup": h("synthetic")},
          "startedAt": began.isoformat(), "finishedAt": ended, "residue": []}


def catalogue(name, row):
    rec("digests", "--in-dir", inbox, "--out", base / (name + ".files"))
    (base / name).write_text(json.dumps({"common": {**row, "sourceRunId": name}, **json.loads((base / (name + ".files")).read_text())}))
    run("sudo", "install", "-D", "-o", "root", "-m", "0644", base / name, f"/etc/saintvision/ac11-captures/{name}.json")


def convert(name, ready, expect):
    done = rec("convert", "--run", name, "--sha", field_sha, "--in-dir", inbox, "--out", base / ("out-" + name), "--smokes", "2", "--ready", ready, cwd=field_tree, expect=(expect,))
    return done.stdout.strip(), json.loads(next((base / ("out-" + name)).glob("pitr-axis*.json")).read_text()), json.loads((base / ("out-" + name) / "missing.json").read_text())


catalogue("disposable-1", common)
said, axis, missing = convert("disposable-1", "database", 1)
assert said.startswith("DATABASE_ONLY") and missing == [], (said, missing)
# No service was started here: with the service as the measure the time stays empty.
catalogue("disposable-1b", common)
said, empty, missing = convert("disposable-1b", "service", 1)
assert said.startswith("INCOMPLETE") and len(missing) == 5 and all(row["ready"] is None for row in empty["raw"]["smokes"]), (said, missing)

# The same, claimed as the field: refused, nothing is written.
catalogue("claimed-field", {**common, "environment": {**common["environment"], "topology": "physical"}})
rec("convert", "--run", "claimed-field", "--sha", field_sha, "--in-dir", inbox, "--out", base / "out-claimed", "--smokes", "2", "--ready", "database", cwd=field_tree, expect=(2,))
assert not (base / "out-claimed").exists()
# Another content and an empty value at once: both are said.
target = inbox / "smoke-1/target.json"
true_text = target.read_text()
target.write_text(json.dumps({**json.loads(true_text), "revision": "other"}))
catalogue("disposable-1c", common)
said, _, missing = convert("disposable-1c", "service", 1)
assert said.startswith("OBSERVED_FAILURE") and len(missing) == 5, (said, missing)
target.write_text(true_text)

# The row of WAL starts after the last gap, although the files around it are gone by now. Then the same over 40 days.
taken = json.loads((inbox / "capture.json").read_text())
assert taken["gaps"] and taken["gaps"][-1]["keptAgainAt"] and axis["raw"]["archive"][0]["from"] >= taken["gaps"][-1]["keptAgainAt"], taken["gaps"]
sys.path.insert(0, str(records))
import pitr_records
start = dt.datetime(2027, 1, 1, tzinfo=UTC)
hourly = [{"name": f"00000001{n // 256:08X}{n % 256:08X}", "closedAt": (start + dt.timedelta(hours=n)).isoformat(), "sha256": h(str(n))} for n in range(40 * 24)]
for hole, days in ((None, 39), (20 * 24, 19)):
    row = pitr_records.intervals({"segmentBytes": 16 << 20, "wal": [r for n, r in enumerate(hourly) if n != hole]}, {r["name"]: r["sha256"] for r in hourly}, [], [])
    length = dt.datetime.fromisoformat(row[-1]["through"]) - dt.datetime.fromisoformat(row[0]["from"])
    assert length.days == days, (hole, length)

check = '''
import json, sys
sys.path.insert(0, ".")
from tools import ac11_field_input as field
axis, empty = (json.load(open(p)) for p in sys.argv[1:3])
start, end = field.utc(axis["startedAt"]), field.utc(axis["finishedAt"])
values = field.pitr(axis["raw"], start, end)
git = field.gate.RepositoryGit(field.gate.ROOT)
target, = [t for t in field.read(git.show(axis["sourceHeadSha"], field.gate.TARGET_REGISTRY_PATH).encode())["targets"] if t["axis"] == field.PITR]
expires = "2099-01-01T00:00:00+00:00"
def refused(row, call):
    try:
        call(row)
    except (ValueError, KeyError, TypeError):
        return True
    return False
as_field = lambda row: field.physical(field.PITR, row, axis["sourceHeadSha"], git, target, expires, "0" * 64)
assert refused(axis, as_field)                                                   # the environment says it is not the field
assert refused(empty, lambda row: field.pitr(row["raw"], start, end))            # an empty value is not accepted
claimed = dict(axis, environment={**target["requiredEnvironment"], "comparableGroup": axis["inventoryRevision"]})
verdict = as_field(claimed)["verdict"]                                           # even with a false environment the measures are too short
assert verdict == "MEASURED_FAIL", verdict
print(json.dumps({"step": "ac11-axis", "format": "accepted", "asFieldEvidence": "refused", "withFalseEnvironment": verdict, **values}))
'''
done = subprocess.run([sys.executable, "-B", "-c", check, base / "out-disposable-1/pitr-axis.database-only.json", base / "out-disposable-1b/pitr-axis.json"],
                      cwd=field_tree, capture_output=True, text=True)
assert done.returncode == 0, done.stderr[-1500:]
print(done.stdout)
lab.note(**json.loads(done.stdout), sourceExits=[row["sourceExit"] for row in axis["raw"]["faults"].values()],
         verifierExits=[row["verifierExit"] for row in axis["raw"]["faults"].values()], archiveIntervals=len(axis["raw"]["archive"]), deleted=len(axis["raw"]["deleted"]))
