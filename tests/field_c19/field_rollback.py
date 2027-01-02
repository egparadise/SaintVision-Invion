"""pytest plugin: the measured founding, taken back to just before begin and then forward again by the pasted blocks."""
import json
import os
from pathlib import Path
import signal
import subprocess
import threading
import time

import psycopg
from psycopg import sql
from psycopg.conninfo import conninfo_to_dict

from common import PY, REPO, SHA, Site, note, run
from founding_linux import Linux, docker, digest
from pg_founding_restricted import Recovery

TOOL = Path(__file__).with_name("begin_rollback_field.py").resolve()
from terminal import BLOCKS
import hashlib

# Apply the reviewed executable guard to the public templates. Check the
# template's pinned tool before substituting the trial executable.
for key in ("NB-137a", "NB-137b", "NB-137c", "NB-244"):
    template = BLOCKS[key]["text"]
    old_pin, = [line.split('"')[1].split()[0] for line in template.splitlines() if '  $ROLLBACK"' in line]
    assert len(old_pin) == 64 and template.count(old_pin) == 1
    old_guard = 'filled "$OWNER" "$EPOCH" "$OPERATION" "$BACKUP" "$PIN"; files'
    assert template.count(old_guard) == 1
    updated = template.replace(old_pin, hashlib.sha256(TOOL.read_bytes()).hexdigest())
    updated = updated.replace(old_guard, '''filled "$OWNER" "$EPOCH" "$OPERATION" "$BACKUP" "$PIN" "$TOOL_PYTHON" || exit 3
[[ "$TOOL_PYTHON" == /* && -f "$TOOL_PYTHON" && -x "$TOOL_PYTHON" ]] || { echo '중단: 복원 도구 python의 실행 가능한 절대 경로를 확인하세요' >&2; exit 3; }
files''')
    BLOCKS[key] = dict(text=updated, sha256=hashlib.sha256(updated.encode()).hexdigest())

ROOT, PLACE, CHECKOUT = Path("/root/begin-backup"), Path("/root/sv-backup-db"), Path("/root/restore-checkout")
plain = Linux.documents, Linux.backup, Recovery.mark
STEP = "look 또는 discard"


def admin():
    return psycopg.connect(os.environ["INV_TEST_ADMIN_DSN"], autocommit=True)


def rename(old, new):
    with admin() as db:
        for _ in range(30):
            db.execute("SELECT pg_stat_clear_snapshot()")
            if db.execute("SELECT count(*) FROM pg_stat_activity WHERE datname=%s", (old,)).fetchone() == (0,):
                break
            time.sleep(1)
        db.execute(sql.SQL("ALTER DATABASE {} RENAME TO {}").format(sql.Identifier(old), sql.Identifier(new)))


def names():
    with admin() as db:
        return dict(db.execute("SELECT datname,oid FROM pg_database WHERE datname LIKE 'saintvision%' OR datname='pc3_verify'"))


def documents(self, doc, cli, leaves):
    self.rolled = dict(doc=doc)
    return plain[0](self, doc, cli, leaves)


def bare():
    return {"{{C19_PC3_RESTORE_SHA256}}": digest((CHECKOUT / "tools/pc3_restore.py").read_bytes())}


def given(self, **other):
    f = self.rolled
    return {"승인된 운영자 역할": f["operator"], "복구 세대 UUID": self.r.epoch, "본 발급 계획과 창설 원문의 작업 번호": f["doc"]["operation"], "begin 직전 백업 폴더": ROOT / "first",
            "transferSha256": f["pin"], "begin_rollback.py의 절대 경로": TOOL, "복원 도구 python": PY, "승인 SHA 복원 도구 체크아웃 폴더": CHECKOUT, **other}


def killed(t, self, name, **kw):
    """The power goes while the copy is being restored: the tool is killed as soon as its copy has tables."""
    def watch():
        end = time.monotonic() + 100
        while time.monotonic() < end:
            if (ROOT / f"begin-stage-{self.rolled['pin']}.json").exists():
                subprocess.run(["pkill", "-KILL", "-f", "[b]egin_rollback_field.py (check|restore)"])
                return
            time.sleep(0.01)
    thread = threading.Thread(target=watch)
    thread.start()
    t.no("killed while it restored", name, given(self), bare=bare(), **kw)
    thread.join(110)
    # pg_restore outlives its parent and keeps the lock: until it ends the block says that something still runs.
    for _ in range(100):
        if subprocess.run(["pgrep", "-x", "pg_restore"], capture_output=True).returncode:
            break
        time.sleep(1)
    assert set(names()) == {"saintvision", "pc3_verify"} and Path("/run/sv-begin-restore/pass").exists()


def recover(t, self, *, committed=False):
    out = t.ok("NB-244", given(self, **{STEP: "look"}), "ROLLBACK_STATE_READ", bare=bare(), limit=180)
    assert "DB pc3_verify" in out and not Path("/run/sv-begin-restore").exists()
    t.no("an earlier copy remains", "NB-137a", given(self), "begin already committed" if committed else "earlier stage database remains", bare=bare())
    t.no("another database name", "NB-244", given(self, **{STEP: "discard"}), "대상이나 번호가 다릅니다", bare=bare(), target="saintvision")
    assert "pc3_verify" in names()
    t.ok("NB-244", given(self, **{STEP: "discard"}), "STAGE_DISCARDED", bare=bare(), target="pc3_verify")
    assert set(names()) == {"saintvision"}


def leftovers(t, self):
    """What cannot be told apart is not dropped; what the tool itself left is."""
    discard = given(self, **{STEP: "discard"})
    t.no("nothing was left", "NB-244", discard, "nothing was left", bare=bare(), target="pc3_verify")
    with admin() as db:
        db.execute("CREATE DATABASE pc3_verify")
    with psycopg.connect(os.environ["INV_TEST_ADMIN_DSN"], dbname="pc3_verify", autocommit=True) as db:
        db.execute("CREATE TABLE somebody(x int)")
        kept = names()
    t.no("somebody's data", "NB-244", discard, "unrecorded stage database", bare=bare(), target="pc3_verify")
    assert names() == kept
    record = ROOT / f"begin-stage-{self.rolled['pin']}.json"
    with admin() as db:
        system, = db.execute("SELECT system_identifier::text FROM pg_control_system()").fetchone()
    same = dict(source=self.rolled["oid"], manifest=self.rolled["pin"], system=system)
    self.r.put(record, (json.dumps(dict(same, stage=1)) + "\n").encode())
    t.no("another number than the recorded one", "NB-244", discard, "not the recorded one", bare=bare(), target="pc3_verify")
    record.unlink()
    with psycopg.connect(os.environ["INV_TEST_ADMIN_DSN"], dbname="pc3_verify", autocommit=True) as db:
        db.execute("DROP TABLE somebody")
    t.no("unrecorded empty stage", "NB-244", discard, "unrecorded stage database", bare=bare(), target="pc3_verify")
    assert names() == kept
    proof = ROOT / f"begin-swap-{self.rolled['pin']}.json"  # cut after the record of the exchange, before the exchange
    self.r.put(proof, (json.dumps(dict(same, stage=names()["pc3_verify"], preserved="saintvision_preserved_20200101_000000", replaced="saintvision_replaced_20200101_000000")) + "\n").encode())
    t.ok("NB-244", discard, "STAGE_DISCARDED", bare=bare(), target="pc3_verify")
    assert set(names()) == {"saintvision"} and not proof.exists() and len(list(ROOT.glob("begin-swap-*.json.discarded-*"))) == 1


def backup(self):
    r, login = self.r, conninfo_to_dict(os.environ["INV_TEST_ADMIN_DSN"])
    live, = {conninfo_to_dict(r.owner)["dbname"]}
    self.rolled.update(live=live, operator=conninfo_to_dict(self.dsn.read_text())["user"])
    for folder in (ROOT, PLACE):
        folder.mkdir(mode=0o700)
    for path, text in ((PLACE / "service.conf", "[sv_backup]\nhost=127.0.0.1\nport=5432\ndbname=saintvision\nuser=postgres\npassfile=/root/sv-backup-db/pass\noptions=-c default_transaction_read_only=on\n"),
                       (PLACE / "pass", f"127.0.0.1:5432:saintvision:postgres:{login['password']}\n")):
        r.put(path, text.encode())
    run("git", "clone", "-q", "--no-hardlinks", str(REPO), str(CHECKOUT))
    run("git", "-C", str(CHECKOUT), "checkout", "-q", SHA)
    rename(live, "saintvision")
    try:
        self.rolled["oid"] = names()["saintvision"]
        env = {k: v for k, v in os.environ.items() if not k.startswith(("PG", "INV_"))}
        env.update(PGSERVICEFILE=str(PLACE / "service.conf"), PGPASSFILE=str(PLACE / "pass"), PGSERVICE="sv_backup")
        done = subprocess.run([PY, "-B", "tools/pc3_restore.py", "backup", "--directory", str(ROOT / "first"), "--ledger-owner", self.rolled["operator"], "--revision", "0091_single_operator_approval", "--expect-renewal", "extended"],
                              cwd=CHECKOUT, env=env, capture_output=True, stdin=subprocess.DEVNULL, timeout=100, check=True)
        self.rolled["pin"] = json.loads(done.stdout)["transferSha256"]
        with Site(pc3=True) as t:
            t.no("another backup hash", "NB-137a", given(self, transferSha256="0" * 64), "Stopped: ", bare=bare())
            t.no("another operation", "NB-137a", given(self, **{"본 발급 계획과 창설 원문의 작업 번호": r.epoch}), "approval state is not", bare=bare())
            assert set(names()) == {"saintvision"}
            killed(t, self, "NB-137a")
            recover(t, self)
            t.ok("NB-137a", given(self), "RESTORE_CHECK_OK", bare=bare())
            leftovers(t, self)
            t.no("begin is not committed", "NB-137b", given(self), "this begin is not committed", bare=bare(), target="saintvision")
            name = "saintvision-worker"
            there = name in docker("ps", "-a", "--format", "{{.Names}}").splitlines()
            if there:
                docker("rename", name, name + "-kept")
            try:
                docker("run", "-d", "--name", name, "--network", "none", "--entrypoint", "sleep", "postgres:16", "600")
                t.no("a server is on", "NB-137a", given(self), "켜진 서버가 있습니다", 2, bare=bare())
            finally:
                docker("rm", "-f", name)
                if there:
                    docker("rename", name + "-kept", name)
            assert names() == {"saintvision": self.rolled["oid"]} and not Path("/run/sv-begin-restore").exists()
    finally:
        rename("saintvision", live)
    plain[1](self)


def phases():
    with psycopg.connect(os.environ["INV_TEST_ADMIN_DSN"], dbname="saintvision", autocommit=True) as db:
        db.execute("SET default_transaction_read_only=on")
        return [x for x, in db.execute("SELECT o.phase FROM sv_transition.fleet_foundings f JOIN sv_transition.operations o USING(operation,scope)")]


def there_and_back(self):
    """begin is committed, enroll is not."""
    f = self.rolled
    rename(f["live"], "saintvision")
    try:
        assert phases() == ["prepared"]
        with Site(pc3=True) as t:
            t.no("begin is already there", "NB-137a", given(self), "begin already committed", bare=bare())
            t.no("the wrong word", "NB-137b", given(self), "대상이나 번호가 다릅니다", bare=bare(), target="pc3_verify")
            killed(t, self, "NB-137b", target="saintvision")
            recover(t, self, committed=True)
            begun = time.monotonic()
            t.ok("NB-137b", given(self), "BEGIN_ROLLBACK_OK", bare=bare(), target="saintvision", limit=180)
            note("FACT NB-137b seconds", round(time.monotonic() - begun, 1))
            now = names()
            kept, = (n for n in now if n.startswith("saintvision_preserved_"))
            assert now[kept] == f["oid"] and now["saintvision"] != f["oid"] and len(now) == 2 and phases() == []
            t.no("already exchanged", "NB-244", given(self, **{STEP: "discard"}), "already exchanged", bare=bare(), target="pc3_verify")
            t.no("a second time", "NB-137b", given(self), "not the source of this backup", bare=bare(), target="saintvision")
            assert names() == now
            out = t.ok("NB-244", given(self, **{STEP: "look"}), "ROLLBACK_STATE_READ", bare=bare())
            assert f"DB {kept} {f['oid']} f 0" in out
            t.ok("NB-137c", given(self), "ROLLBACK_SWAPBACK_OK", bare=bare(), target="saintvision")
            other = names()
            replaced, = (n for n in other if n.startswith("saintvision_replaced_"))
            assert other == {"saintvision": f["oid"], replaced: now["saintvision"]} and phases() == ["prepared"]
            t.no("taken back twice", "NB-137c", given(self), "Stopped: ", bare=bare(), target="saintvision")
            assert names() == other and not Path("/run/sv-begin-restore").exists()
    finally:
        rename("saintvision", f["live"])
    # Only this disposable machine: the copy goes, so that the founding's own cleanup finds its roles free.
    import sys
    sys.path.insert(0, str(CHECKOUT / "tools"))
    import node_restore_rebind as rebind
    with admin() as db:
        db.execute(sql.SQL("DROP DATABASE {}").format(sql.Identifier(replaced)))
        for name in reversed(rebind.existing_roles(db, rebind.role_names(other[replaced]))):
            db.execute(sql.SQL("DROP ROLE {}").format(sql.Identifier(name)))
    for path in PLACE.iterdir():
        path.unlink()
    PLACE.rmdir()
    note("rollback PASS")


def mark(self, label):
    plain[2](self, label)
    if label == "begin committed":
        there_and_back(self.linux)
        plain[2](self, "taken back and forward again")
    if label == "enroll committed":
        note("OK enroll went on with the database that came back")


Linux.documents, Linux.backup, Recovery.mark = documents, backup, mark
