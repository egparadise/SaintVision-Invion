"""Paste the two first-record blocks against a real refused scan and a real signed first record."""
import argparse
from concurrent.futures import ThreadPoolExecutor
import json
import os
from pathlib import Path
import signal
import sys
import time
from unittest.mock import patch

import psycopg
from psycopg import sql
from psycopg.conninfo import conninfo_to_dict

from terminal import Terminal, block, expect, note

INSIDE = ("guard_rows", "record_send")


def service_file(path, dsn, names):
    info = conninfo_to_dict(dsn)
    text = "".join(f"[{name}]\nhost={info['host']}\nport={info['port']}\nuser={info['user']}\n"
                   f"password={info['password']}\ndbname={db}\n" for name, db in names.items())
    with os.fdopen(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "w") as out:
        out.write(text)
    return info["password"]


def reader_process():
    for entry in Path("/proc").iterdir():
        if entry.name.isdigit():
            try:
                words = (entry / "cmdline").read_bytes().split(b"\0")
            except OSError:
                continue
            if len(words) > 2 and words[1].endswith((b"first_record_wal_diagnostics.py", b"node_first_record_command.py")) and words[2] == b"baseline":
                return int(entry.name)
    return None


def interrupt_scan(execute, attempt, dsn, login):
    """One ordinary server record lands while the real reader is between two of its queries."""
    import five_fleet_first_record as admission

    with ThreadPoolExecutor(1) as pool, psycopg.connect(dsn, dbname="template1", autocommit=True) as watch:
        running = pool.submit(execute, "baseline", "--output", attempt / "before", "--capture-dir", attempt)
        placed = False
        while not running.done() and not placed:
            def inside():
                row = watch.execute("SELECT query FROM pg_stat_activity WHERE usename=%s", (login,)).fetchone()
                return row and any(word in row[0] for word in INSIDE)
            if not inside() or not (pid := reader_process()):
                continue
            os.kill(pid, signal.SIGSTOP)
            try:
                time.sleep(0.05)
                if inside():
                    watch.execute("SELECT pg_log_standby_snapshot()")
                    placed = True
            finally:
                os.kill(pid, signal.SIGCONT)
        try:
            running.result(timeout=180)
        except admission.FixtureGuardRefusal as error:
            note("real refusal", error.action, error.code, "inside-scan" if placed else "not-placed")
            return placed and error.code == "DURING_SCAN_CHANGE" and (attempt / "refused-scan").is_file()
    assert not placed, "a changed scan was accepted"
    return False


def only_one_record(dsn, attempt, reader="pg_get_wal_records_info"):
    window = json.loads((attempt / "refused-scan").read_bytes())["body"]["window"]
    with psycopg.connect(dsn, dbname="field_review", autocommit=True) as conn:
        for _ in range(40):
            if conn.execute("SELECT pg_current_wal_flush_lsn()>=%s::pg_lsn", (window[2],)).fetchone()[0]:
                break
            time.sleep(0.05)
        rows = conn.execute(f"SELECT record_type FROM {reader}(%s::pg_lsn,%s::pg_lsn)",
                            window[1:]).fetchall()
    return rows == [("RUNNING_XACTS",)]


def stage():
    import five_fleet_first_record as admission
    import five_fleet_initial as initial
    from node_first_record import roles

    request = json.loads(Path(os.environ["NODE_FIVE_FLEET_INPUT"]).read_bytes())
    dsn, workspace = request["database"]["dsn"], Path(request["workspace"])
    product = Path(request["repository"])
    original, attempts = admission.admit, admission.capture_attempts
    private = workspace / "field-dba"
    private.mkdir(mode=0o700)
    info = conninfo_to_dict(dsn)
    password = service_file(private / "services", dsn, {
        "source": info["dbname"], "review": "field_review", "bare": "template1"})

    def terminal(service):
        return Terminal(product, {"PGSERVICEFILE": str(private / "services"), "PGSERVICE": service}, (password,))

    def reconcile(name, approval, report, code, word):
        with terminal("source") as t:
            expect("reconcile " + name, t.paste(block("reconcile", bare={
                "<승인파일>": approval, "<복원보고서>": report})), code, word, asked=0)
            assert not t.closed

    def count():
        with psycopg.connect(dsn) as conn:
            return conn.execute("SELECT count(*) FROM sv_transition.first_records").fetchone()[0]

    class Checked(Exception):
        pass

    def with_refusal(state, home, folder, trust, execute, capture, limit, review=None):
        approval, report = folder / "approval.json", home / "independent/verified.json"
        with psycopg.connect(dsn, autocommit=True) as admin:
            login = roles(admin)[0]
            verifier, = admin.execute("SELECT rolpassword FROM pg_authid WHERE rolname=%s", (login,)).fetchone()
        for trial in range(1, 5):
            attempt = state / "capture-1"
            attempt.mkdir(mode=0o700)
            if interrupt_scan(execute, attempt, dsn, login) and only_one_record(dsn, attempt):
                break
            # Another server record shared the interval. That refusal must stay refused.
            attempt.rename(state / f"unused-{trial}")
        else:
            raise AssertionError("no single-record interval in four real scans")
        ident = sql.Identifier(login)
        reconcile("while the inspection login is open", approval, report, 2, "INDETERMINATE")
        with psycopg.connect(dsn, autocommit=True) as admin:
            admin.execute(sql.SQL("ALTER ROLE {} NOLOGIN PASSWORD NULL").format(ident))
            admin.execute("SELECT pg_terminate_backend(pid,5000) FROM pg_stat_activity WHERE usename=%s", (login,))

        def scan(name, service, code, word, key=state / "key"):
            with terminal(service) as t:
                expect("review-scan " + name, t.paste(block("review-scan", bare={
                    "STATE/capture-N": attempt, "APPROVAL": approval, "KEY": key})), code, word, asked=0)
        wrong = private / "other-key"
        with os.fdopen(os.open(wrong, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "wb") as out:
            out.write(os.urandom(32))
        scan("on the source database", "source", 1, "refused (DURING_SCAN_CHANGE)")
        scan("without pg_walinspect", "bare", 1, "refused (DURING_SCAN_CHANGE)")
        scan("with another key", "review", 1, "refused (CHECKPOINT_AUTH)", wrong)
        mark = state / "attempts/possible"
        mark.touch(mode=0o600)
        scan("after a possible insert", "review", 1, "refused (RECONCILE_FIRST_RECORD)")
        mark.unlink()
        assert not (attempt / "restart-only").exists()
        scan("real interval", "review", 0, "RESTART_FROM_BASELINE_ONLY")
        assert json.loads((attempt / "restart-only").read_bytes()) == {"repeatFrom": "baseline"}
        scan("used twice", "review", 1, "refused (FileExistsError)")
        with psycopg.connect(dsn):
            reconcile("with a second connection", approval, report, 2, "INDETERMINATE")
        reconcile("with another report", approval, approval, 2, "INDETERMINATE")
        reconcile("before the record", approval, report, 10, "ABSENT_REQUIRES_NEW_ATTEMPT")
        assert count() == 0
        # The site starts again from a new capture. Keep the refused one apart in this fixture.
        attempt.rename(state / "refused-1")
        with psycopg.connect(dsn, autocommit=True) as admin:
            admin.execute(sql.SQL("ALTER ROLE {} LOGIN PASSWORD {}").format(ident, sql.Literal(verifier)))
        attempts(state, home, folder, trust, execute, capture, limit, review=review)

    def check(request, path):
        with psycopg.connect(dsn, autocommit=True) as admin:
            admin.execute("CREATE DATABASE field_review")
        with psycopg.connect(dsn, dbname="field_review", autocommit=True) as conn:
            conn.execute("CREATE EXTENSION pg_walinspect")
        original(request, path)
        assert count() == 1
        reconcile("after the record", path / "approval.json",
                  workspace / "operator/independent/verified.json", 0, "RECORDED_FULL_RESTORE_CLOSED")
        raise Checked

    with patch.object(admission, "admit", check), patch.object(admission, "capture_attempts", with_refusal):
        try:
            initial.run(request)
        except Checked:
            Path(os.environ["NODE_FIVE_FLEET_OUTPUT"]).write_text(json.dumps({"result": "PASS"}))
            return
    raise AssertionError("admission was bypassed")


def main(script=__file__, label="first-record", postgres=()):
    from node_five_fleet_harness import Harness

    parser = argparse.ArgumentParser()
    for name in ("root", "work", "node-binary", "old-node-binary"):
        parser.add_argument("--" + name, required=True, type=Path)
    args = parser.parse_args()
    assert (os.environ.get("GITHUB_ACTIONS") == "true" and os.geteuid() == 0 and not args.work.exists()
            and not os.path.samefile("/proc/self/ns/mnt", "/proc/1/ns/mnt")
            and not Path("/etc/saintvision/node-transition-approval").exists()), "disposable runner required"
    args.output, args.commands, args.socket_gids = args.work.parent / "case.json", None, None
    args.scenario, args.bootstrap_only = "rollout", False
    fleet = Harness(args)
    fleet.commands = {"three-transition": [sys.executable, str(Path(script).resolve()), "_stage"]}
    docker = fleet.docker
    fleet.docker = lambda *words, **options: docker(
        *words, *(postgres if words[0] == "run" and words[-1] == "postgres:16" else ()), **options)
    fleet.require_docker()
    try:
        fleet.setup()
        fleet.verify_bootstrap()
        assert fleet.run_external("three-transition") == {"result": "PASS"}
        note(label, "PASS")
    finally:
        fleet.cleanup()


if __name__ == "__main__":
    stage() if sys.argv[1:2] == ["_stage"] else main()
