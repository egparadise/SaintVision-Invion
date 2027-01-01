"""The recovery rehearsal as an operator runs it: command line, installed ledger, recorded result."""
import json
import os
from pathlib import Path
import subprocess
import sys
import threading
import time
from uuid import uuid4

import psycopg
from psycopg.conninfo import conninfo_to_dict, make_conninfo
import pytest
from inv.dispatch import DeliveryQueue
from inv.ids import new_id
from test_approvals import approval  # noqa: F401
from test_dispatch_queue import queued
from test_tool_admission import gateway  # noqa: F401

ROOT = Path(__file__).resolve().parents[2]
OPERATOR = "sv_transition_op"
pytestmark = [pytest.mark.postgres, pytest.mark.parametrize("postgres", ["head"], indirect=True, scope="function")]


def query(dsn, text, params=None):
    with psycopg.connect(dsn, autocommit=True) as conn:
        cursor = conn.execute(text, params)
        return cursor.fetchall() if cursor.description else None


def command(dsn, *args, **env):
    detail = conninfo_to_dict(dsn)
    full = {**os.environ, "PGHOST": detail["host"], "PGPORT": str(detail["port"]), "PGUSER": detail["user"],
            "PGPASSWORD": detail["password"], "PGDATABASE": detail["dbname"], **env}
    return subprocess.run([sys.executable, *map(str, args)], cwd=ROOT, env=full, capture_output=True, text=True)


def installed(a):
    """The database after the ledger installation, with one approved and delivered execution in it."""
    queued(a)
    assert DeliveryQueue(a.e.db).acquire(a.e.tenant, command_id=a.command["commandId"]).operation == "execute"
    if not query(a.e.owner, "SELECT 1 FROM pg_roles WHERE rolname=%s", (OPERATOR,)):
        query(a.e.owner, f"CREATE ROLE {OPERATOR} LOGIN NOINHERIT")
    name = conninfo_to_dict(a.e.owner)["dbname"]
    query(a.e.owner, f'GRANT CREATE ON DATABASE "{name}" TO {OPERATOR}')
    for action in ("install", "sync-reader"):
        done = command(a.e.owner, "tools/install_transition_guards.py", action, "--ledger-owner", OPERATOR)
        assert done.returncode == 0, (action, done.stderr[-1500:])
    ready = query(a.e.owner, "SELECT to_regprocedure('sv_transition.renewal_departure_read(uuid,uuid,text)') IS NOT NULL")
    print("revision", query(a.e.owner, "SELECT version_num FROM public.alembic_version"), "extension", ready)
    assert ready == [(True,)]


def separate():
    """An empty server of its own; only the role list is copied, without passwords."""
    name = "rehearsal-" + uuid4().hex[:8]
    subprocess.run(["docker", "run", "-d", "--name", name, "-e", "POSTGRES_PASSWORD=isolated", "-p", "127.0.0.1:5544:5432",
                    "postgres:16"], check=True, capture_output=True)
    dsn = "postgresql://postgres:isolated@127.0.0.1:5544/postgres"
    for _ in range(60):
        try:
            query(dsn, "SELECT 1"); break
        except psycopg.OperationalError:
            time.sleep(1)
    source = os.environ["INV_TEST_ADMIN_DSN"]
    roles = subprocess.run(["pg_dumpall", "--roles-only", "--no-role-passwords", "-d", source], check=True, capture_output=True, text=True).stdout
    roles = "\n".join(line for line in roles.splitlines() if line != "CREATE ROLE postgres;")
    subprocess.run(["psql", "-X", "-q", "-v", "ON_ERROR_STOP=1", dsn], input=roles, check=True, text=True, stdout=subprocess.DEVNULL)
    return name, dsn


SHOWN = ("restoreExitCode", "restoreError", "transitionRebound", "transitionRebindError", "integrityVerified", "fencingVerified",
         "privilegesRestored", "authorisationChanged", "definerFunctionsSafe", "serviceResumed", "tablesWithDifferentCounts",
         "tablesWithDifferentContent", "tablesUnreadable", "measuredRpoSeconds", "measuredRtoSeconds", "backupBytes",
         "rehearsalCleanupProblems", "leftoverRoles", "abandonedRehearsals", "drillId", "acceptance", "status", "error")


def drill(source, admin, *extra, profile="transition"):
    done = command(source, "tools/recovery_drill.py", "--json", "--definer-profile", profile, "--transition-operator", OPERATOR, *extra,
                   INV_RECOVERY_SOURCE_DSN=source, INV_RECOVERY_ADMIN_DSN=admin)
    report = json.loads(done.stdout)
    print(done.returncode, json.dumps({k: report[k] for k in SHOWN if k in report}, ensure_ascii=False), flush=True)
    print("   definer", report.get("definerFunctions"), done.stderr[-300:])
    return done.returncode, report


def traces(admin):
    return (query(admin, "SELECT datname FROM pg_database WHERE datname LIKE 'inv_drill%'"),
            query(admin, "SELECT rolname FROM pg_roles ORDER BY 1"))


def readiness(a):
    done = command(a.e.owner, "tools/operational_readiness.py", "--dsn-env", "INV_READINESS_DSN", "--tenant", a.e.tenant,
                   "--acceptance-evidence", "--json", INV_READINESS_DSN=a.e.owner)
    return json.loads(done.stdout)["acceptanceEvidence"]["blockers"]


def test_rehearsal_and_record(gateway):  # noqa: F811
    a = gateway
    installed(a)
    source, admin = a.e.owner, os.environ["INV_TEST_ADMIN_DSN"]
    before = traces(admin)
    print("== the server of the source")
    code, report = drill(source, admin)
    same = code == 0 and report["acceptance"]["passed"]
    assert traces(admin) == before
    print("== another server with the same roles")
    name, other = separate()
    try:
        start = traces(other)
        code, report = drill(source, other)
        apart = code == 0 and report["acceptance"]["passed"]
        assert traces(other) == start and traces(admin) == before
        assert "recovery drill" in " ".join(readiness(a))
        print("== recorded while a Node keeps updating its row")
        stop = threading.Event()

        def beat():
            while not stop.is_set():
                query(source, "UPDATE inv.nodes SET heartbeat_at=clock_timestamp()"); time.sleep(.05)
        thread = threading.Thread(target=beat); thread.start()
        user = new_id("usr")
        try:
            code, report = drill(source, other, "--tenant", a.e.tenant, "--user", user)
        finally:
            stop.set(); thread.join()
        rows = query(source, "SELECT drill_id,outcome,met_targets,measured_rpo_seconds,measured_rto_seconds,integrity_verified,fencing_verified,"
                             "performed_by_user_id,backup_id,evidence_id,notes FROM public.recovery_drills")
        print("recorded", code, rows)
        blockers = readiness(a)
        print("remaining blockers", blockers)
        recorded = code == 0 and len(rows) == 1 and rows[0][1:3] == ("passed", True) and rows[0][0] == report["drillId"] \
            and not [b for b in blockers if "recovery drill" in b]
        print("== wrong profile, no record")
        code, report = drill(source, other, profile="base")
        wrong = code == 1 and not report["acceptance"]["passed"]
        print("== a table that gains rows during the rehearsal")
        stop.clear()

        def grow():
            while not stop.is_set():
                query(source, "INSERT INTO inv.tenants VALUES (%s,'growing')", (str(uuid4()),)); time.sleep(.02)
        thread = threading.Thread(target=grow); thread.start()
        try:
            code, report = drill(source, other)
        finally:
            stop.set(); thread.join()
        growing = code == 1 and "inv.tenants" in report["tablesWithDifferentCounts"]
        assert len(query(source, "SELECT 1 FROM public.recovery_drills")) == 1
        print(dict(same=same, apart=apart, recorded=recorded, wrong=wrong, growing=growing))
        assert same and apart and recorded and wrong and growing
    finally:
        subprocess.run(["docker", "rm", "-f", "-v", name], capture_output=True)


# ---- the pasted blocks -------------------------------------------------------------------------

def containers():
    return subprocess.run(["docker", "ps", "-aq", "--filter", "name=recovery-rehearsal-"], capture_output=True, text=True).stdout.split()


def volumes():
    return sorted(subprocess.run(["docker", "volume", "ls", "-q"], capture_output=True, text=True).stdout.split())


@pytest.fixture
def outside():
    """The blocks refuse folders under /tmp, so the operator's folders live in the home directory."""
    import shutil
    import tempfile
    path = Path(tempfile.mkdtemp(prefix="field-", dir=Path.home()))
    yield path
    shutil.rmtree(path, ignore_errors=True)


def test_pasted_blocks(gateway, outside):  # noqa: F811
    import re
    import shutil
    tmp_path = outside
    sys.path.insert(0, str(ROOT / "tests/fixtures"))
    import shell_blocks as paste
    blocks = json.loads((ROOT / "tests/fixtures/field_blocks.json").read_text())
    a = gateway
    source, admin = a.e.owner, os.environ["INV_TEST_ADMIN_DSN"]
    detail = conninfo_to_dict(source)
    database = detail["dbname"]
    image = subprocess.run(["docker", "image", "inspect", "-f", "{{.Id}}", os.environ["FIELD_IMAGE"]], check=True, capture_output=True, text=True).stdout.strip()
    sha = subprocess.run(["git", "rev-parse", "HEAD"], check=True, capture_output=True, text=True).stdout.strip()
    checkout, private, repo = tmp_path / "checkout", tmp_path / "private", tmp_path / "repo"
    subprocess.run(["git", "clone", "-q", "--no-hardlinks", str(ROOT), str(checkout)], check=True)
    subprocess.run(["git", "-C", str(checkout), "checkout", "-q", "--detach", sha], check=True)
    private.mkdir(mode=0o700); repo.mkdir()
    service, passwords = tmp_path / "service", tmp_path / "pass"
    service.write_text(f"[field]\nhost={detail['host']}\nport={detail['port']}\nuser=postgres\ndbname={database}\n")
    passwords.write_text(f"{detail['host']}:{detail['port']}:{database}:postgres:{detail['password']}\n"); passwords.chmod(0o600)
    person = new_id("usr")
    query(source, "INSERT INTO public.tenants(tenant_id,slug,display_name) VALUES (%s,'field','field') ON CONFLICT DO NOTHING", (a.e.tenant,))
    query(source, "INSERT INTO public.users(user_id,tenant_id,external_subject,display_name,status) VALUES (%s,%s,'field','field','active')", (person, a.e.tenant))
    good = dict(SERVICE="field", SERVICE_FILE=service, PASS_FILE=passwords, OWNER=OPERATOR, IMAGE=image, TENANT=a.e.tenant, USER_ID=person,
                EXECUTOR="operator", FOLDER=checkout)
    failures = []

    def check(name, ok, detail=""):
        print("ok  " if ok else "FAIL", name, "" if ok else str(detail)[-2500:], flush=True)
        if not ok: failures.append(name)

    def fill(key, **changes):
        text = blocks[key].replace("tooldir '<p", "tooldir FOLDER='<p")
        for name, value in {**good, **changes}.items():
            text = re.sub(rf"\b{name}='<p\d+>'", lambda m: m[0] if value is None else f"{name}='{value}'", text)
        text = text.replace("KNOWN='none'", f"KNOWN='{changes.get('KNOWN', 'none')}'")
        return text.replace("tooldir FOLDER=", "tooldir ")

    def shell(python=sys.executable, first=""):
        s = paste.Shell(); s.paste(blocks["T0"])
        if first: s.paste(f"export PATH='{first}':\"$PATH\"")
        _, shown = s.paste(f"export REPO='{repo}' PYTHON_BIN='{python}' PRIVATE='{private}' APPROVED_SHA={sha}; ready REPO PYTHON_BIN APPROVED_SHA PRIVATE")
        assert "STOP" not in shown.split("PRIVATE=")[-1] and f"PRIVATE={private}" in shown and f"REPO={repo}" in shown, shown
        return s

    def run(s, key, answer=database, crlf=False, limit=240, **changes):
        text = fill(key, **changes)
        rc, out = s.paste(text.replace("\n", "\r\n") if crlf else text, answer if key == "58" else None, limit=limit)
        check("  no secret shown", detail["password"] not in out and "password=" not in out[out.find("RETYPE"):], out)
        # The terminal shows the pasted text too; what the block itself printed follows the answered question.
        return rc, out[out.rindex("RETYPE"):] if "RETYPE" in out else out

    def drills():
        return query(source, "SELECT outcome,met_targets,integrity_verified,fencing_verified FROM public.recovery_drills ORDER BY performed_at")

    sh, kept = shell(), volumes()
    rc, out = run(sh, "59"); check("59 without an execution stops", rc == 1 and "C1K_STOP" in out and "K1=NOT_OBSERVED" in out, (rc, out))
    installed(a)
    before = traces(admin)

    for key in ("58", "58a", "59"):
        for name in good:
            if name + "='<p" in blocks[key].replace("tooldir '<p", "tooldir FOLDER='<p"):
                rc, out = run(sh, key, **{name: None}); check(f"{key} {name} not filled in", rc == 2 and not containers() and "C1K" not in out[-300:], (rc, out))
    for name, value in (("OWNER", "another_role"), ("TENANT", str(uuid4())), ("USER_ID", new_id("usr")), ("IMAGE", "sha256:" + "0" * 64)):
        rc, out = run(sh, "58", **{name: value}); check(f"58 wrong {name}", rc not in (0, None) and "RETYPE" not in out and not containers(), (rc, out))
    query(source, "UPDATE public.users SET status='suspended' WHERE user_id=%s", (person,))
    rc, out = run(sh, "58"); check("58 suspended person", rc == 2 and not containers(), (rc, out))
    query(source, "UPDATE public.users SET status='active' WHERE user_id=%s", (person,))
    (checkout / "src/changed.py").write_text("")
    for key in ("58", "59"):
        rc, out = run(sh, key); check(f"{key} changed checkout", rc == 2 and not containers(), (rc, out))
    (checkout / "src/changed.py").unlink()
    rc, out = run(sh, "58", answer="postgres"); check("58 wrong answer", rc == 2 and not containers(), (rc, out))
    check("58 nothing was recorded", drills() == [], drills())

    print("== a table grows during the rehearsal")
    stop = threading.Event()

    def grow():
        while not stop.is_set():
            query(source, "INSERT INTO inv.tenants VALUES (%s,'growing')", (str(uuid4()),)); time.sleep(.02)
    thread = threading.Thread(target=grow); thread.start()
    try: rc, out = run(sh, "58")
    finally: stop.set(); thread.join()
    check("58 growing table", rc == 1 and "DRILL_FAIL" in out and "inv.tenants" in out and drills() == [] and not containers(), (rc, out))

    print("== interrupted")
    def interrupt():
        for _ in range(600):
            if containers(): break
            time.sleep(.1)
        time.sleep(4); os.write(sh.fd, b"\x03"); time.sleep(.3); os.write(sh.fd, b"\x03")
    thread = threading.Thread(target=interrupt); thread.start()
    rc, out = run(sh, "58", limit=60); thread.join()
    check("58 interrupted leaves no server and no record", "EXIT 130" in out and "DRILL_" not in out and not containers() and drills() == [], (rc, out))

    print("== only the recording stage goes wrong")
    def python(name, action):
        """The real interpreter with one thing changed when the drill records."""
        path = private / name
        path.write_text(f"#!/bin/bash\nreal={sys.executable}\n[[ \" $* \" == *' --tenant '* ]] || exec \"$real\" \"$@\"\n{action}\n"); path.chmod(0o755)
        return shell(path)

    def newest():
        return query(source, "SELECT drill_id,outcome,met_targets FROM public.recovery_drills ORDER BY performed_at DESC LIMIT 1")[0]
    wrong = python("python-failed", 'exec "$real" "$@" --definer-profile base')
    rc, out = run(wrong, "58"); failed = newest()
    check("58 failed record", rc == 1 and out.count("DRILL_OK") == 1 and "DRILL_FAIL" in out and f": {failed[0]}|failed|not_met" in out
          and "DRILL_RECORDED" not in out and not containers() and drills() == [("failed", False, False, True)], (rc, out, drills()))
    rc, out = run(sh, "58"); check("58 does not start after a failed record", rc == 2 and f"DRILL_NOT_PASSED {failed[0]}|failed|not_met" in out
                                   and "RETYPE" not in out and len(drills()) == 1 and not containers(), (rc, out))
    rc, out = run(sh, "58", KNOWN=new_id("drl")); check("58 another number does not start it", rc == 2 and len(drills()) == 1 and not containers(), (rc, out))
    rc, out = run(sh, "58a"); check("58a shows the failed record", rc == 0 and failed[0] in out and "failed" in out, (rc, out))

    rc, out = run(python("python-crash", "echo '{\"status\": \"unavailable\", \"error\": \"X\"}'; exit 2"), "58", KNOWN=failed[0])
    check("58 no record", rc == 1 and "DRILL_FAIL" in out and failed[0] not in out[out.index("DRILL_FAIL"):] and "DRILL_RECORDED" not in out
          and len(drills()) == 1 and not containers(), (rc, out))

    late = f"\"$real\" \"$@\"; code=$?\nPGPASSWORD='{detail['password']}' psql -Xqc \"UPDATE public.recovery_drills SET met_targets=false WHERE outcome='passed'\" " \
           f"'host={detail['host']} port={detail['port']} user=postgres dbname={database}' >&2\nexit $code"
    rc, out = run(python("python-late", late), "58", KNOWN=failed[0]); missed = newest()
    check("58 passed without meeting the target", rc == 1 and missed[1:] == ("passed", False) and f": {missed[0]}|passed|not_met" in out
          and "DRILL_RECORDED" not in out and not containers(), (rc, out, missed))
    rc, out = run(sh, "58"); check("58 does not start after a missed target", rc == 2 and f"DRILL_NOT_PASSED {missed[0]}|passed|not_met" in out, (rc, out))

    other = new_id("drl")
    rc, out = run(python("python-other", f'"$real" "$@" | sed -E \'s/("drillId": ")[^"]+/\\1{other}/\'; exit "${{PIPESTATUS[0]}}"'), "58", KNOWN=missed[0])
    check("58 the file and the record differ", rc == 1 and out.count("DRILL_OK") == 2 and "STOP: " in out and other in out
          and f": {newest()[0]}|passed|ok" in out and "DRILL_RECORDED" not in out and not containers(), (rc, out))
    query(source, "DELETE FROM public.recovery_drills WHERE outcome='passed'")

    print("== the throwaway server cannot be removed")
    shims = private / "shims"; shims.mkdir()
    (shims / "docker").write_text(f"#!/bin/bash\n[ \"$1\" != rm ] || exit 1\nexec {shutil.which('docker')} \"$@\"\n"); (shims / "docker").chmod(0o755)
    rc, out = run(shell(first=shims), "58", KNOWN=failed[0])
    check("58 cleanup fails after a success", rc == 3 and "DRILL_RECORDED" in out and "recovery-rehearsal-" in out and len(containers()) == 1, (rc, out))
    for box in containers(): subprocess.run(["docker", "rm", "-f", "-v", box], capture_output=True)
    query(source, "DELETE FROM public.recovery_drills WHERE outcome='passed'")
    print("== the whole block")
    rc, out = run(sh, "58", KNOWN=failed[0]); print(out)
    check("58 passes and records", rc == 0 and out.count("DRILL_OK") == 2 and f"DRILL_RECORDED {newest()[0]}" in out and len(drills()) == 2
          and drills()[-1] == ("passed", True, True, True), (rc, out, drills()))
    rc, out = run(sh, "58a"); print(out); check("58a shows the passed record", rc == 0 and newest()[0] in out and "passed" in out, (rc, out))
    check("58 satisfies the readiness item", not [b for b in readiness(a) if "recovery drill" in b], readiness(a))
    rc, out = run(sh, "58"); check("58 again changes nothing", rc == 0 and "DRILL_ALREADY_RECORDED drl_" in out and len(drills()) == 2, (rc, out))
    query(source, "UPDATE public.recovery_drills SET performed_at=now()-interval '2 days'")
    rc, out = run(sh, "58", crlf=True); check("58 CRLF", rc == 0 and out.count("DRILL_OK") == 2 and len(drills()) == 3, (rc, out))
    check("the source server is unchanged", traces(admin) == before, traces(admin))
    check("no server and no volume is left", not containers() and volumes() == kept, volumes())
    for crlf in (False, True):
        rc, out = run(sh, "59", crlf=crlf); print(out[-900:])
        check(f"59 collects crlf={crlf}", rc == 0 and "C1K_COLLECTED" in out and "K4=NOT_REGISTERED" in out and "=NOT_OBSERVED" in out, (rc, out))
    rc, out = sh.paste('echo "left=${SERVICE-}${PGSERVICEFILE-}${INV_AUDIT_DSN-}${SECRET-}$(umask)"'); check("nothing is left in the terminal", "left=0022" in out, out)
    check("private files", not [p for p in private.rglob("*.json") if p.stat().st_mode & 0o077 and p.name != "c1-k.json"], "mode")
    modes = {p.name: oct(p.stat().st_mode & 0o777) for p in private.rglob("*") if p.is_file() or p.is_dir()}; print(modes)
    assert not failures, failures
