"""Exercise the unmodified admission CLI on a fresh disposable fleet per mutation."""

import argparse
import hashlib
import subprocess
import secrets
from psycopg.conninfo import make_conninfo
import json
import os
from pathlib import Path
import sys
from unittest.mock import patch


import psycopg


def stage(case):
    import five_fleet_first_record as admission
    import five_fleet_initial as initial

    request = json.loads(Path(os.environ["NODE_FIVE_FLEET_INPUT"]).read_bytes())
    dsn = request["database"]["dsn"]
    workspace = Path(request["workspace"])
    if (
        not workspace.is_relative_to("/var/lib/transition-interruption")
        or request["command"] != "three-transition"
    ):
        raise ValueError("disposable transition fixture required")
    from node_transition_approval import TRUST
    from node_first_record import roles

    original = admission.admit
    backup = admission.recovery_set
    captures = []
    outcomes = []
    log = admission.note_attempt

    def exercise_proof(*args):
        from node_first_record_command import verify_prerequisite
        from node_restore_guard import Refused
        from types import SimpleNamespace

        independent(*args)
        d = workspace / "operator/independent"
        a = SimpleNamespace(
            approval=args[1] / "approval.json",
            signature=args[1] / "approval.sig",
            independent_backup=d / "baseline.dump",
            backup_sha256=(d / "backup.sha256").read_text(),
            restore_report=d / "verified.json",
        )
        verify_prerequisite(a)
        for field, value in [
            ("restore_report", d / "absent"),
            ("backup_sha256", "0" * 64),
            ("restore_report", d / "backup.sha256"),
        ]:
            try:
                verify_prerequisite(SimpleNamespace(**(vars(a) | {field: value})))
            except (Refused, OSError):
                continue
            raise AssertionError("missing or mismatched independent restore proof accepted")

    independent = admission.independent_restore

    def report(number, outcome, start):
        outcomes.append((number, outcome))
        log(number, outcome, start)

    def snapshot():
        paths = [workspace / "operator/state", workspace / "control/current"]
        paths.extend(Path(node["config"]) for node in request["nodes"].values())
        files = {
            str(f): (f.stat().st_uid, f.stat().st_mode, hashlib.sha256(f.read_bytes()).digest())
            for directory in paths
            for f in directory.rglob("*")
            if f.is_file()
        }
        with psycopg.connect(dsn) as c:
            channels = c.execute(
                "SELECT * FROM inv.node_channels ORDER BY tenant_id,node_id"
            ).fetchall()
            acl = c.execute(
                """SELECT datconnlimit,x.grantee,x.grantor,x.is_grantable
                 FROM pg_database d CROSS JOIN LATERAL aclexplode(coalesce(d.datacl,acldefault('d',d.datdba))) x
                 WHERE datname=current_database() AND x.privilege_type='CONNECT' ORDER BY 2,3"""
            ).fetchall()
        assert files and channels and acl
        return files, channels, acl

    def capture(*args, **kwargs):
        result = backup(*args, **kwargs)
        captures.append(len(captures) + 1)
        if case == "changed":
            with psycopg.connect(dsn) as conn:
                assert (
                    conn.execute(
                        "INSERT INTO public.fixture_writer_sample VALUES(current_user)"
                    ).rowcount
                    == 1
                )
        if case == "exhaust":
            with psycopg.connect(dsn, autocommit=True) as conn:
                before = conn.execute("SELECT pg_current_wal_insert_lsn()").fetchone()
                conn.execute("SELECT pg_logical_emit_message(false,'fixture','admission boundary')")
                assert conn.execute("SELECT pg_current_wal_insert_lsn()").fetchone() != before
        return result

    class AdmissionChecked(Exception):
        pass

    def check(request, path):
        prior = snapshot()
        report_file = workspace / "operator/attempt-report"
        os.environ["TRANSITION_ADMISSION_LOG"] = str(report_file)
        try:
            original(request, path)
        except admission.FixtureGuardRefusal as error:
            assert case in {"exhaust", "changed"} and error.action == "seal"
            count, reason = (3, "INTERVENING_WAL") if case == "exhaust" else (1, "DATA_CHANGED")
            assert error.code == reason
            assert outcomes == [(n, "REFUSED_seal_" + reason) for n in range(1, count + 1)]
            assert captures == list(range(1, count + 1))
            from first_record_wal_diagnostics import WAL_LINE
            lines = report_file.read_text().splitlines()
            logs = [line for line in lines if not WAL_LINE.fullmatch(line)]
            assert len(logs) == count
            home = workspace / "operator"
            operation = json.loads((path / "approval.json").read_bytes())["operation"]
            seen = set()
            for n in captures:
                assert logs[n - 1].startswith(
                    f"first-record attempt={n} outcome=REFUSED_seal_{reason} seconds="
                )
                folder = home / "first-record" / f"capture-{n}"
                assert (folder / "before").is_file()
                recovery = (folder if n < count else home) / "recovery"
                pin = (
                    folder / "inventory.sha256"
                    if n < count
                    else TRUST / "first-release-inventories" / (operation + ".sha256")
                )
                raw = (recovery / "backup.json").read_bytes()
                assert hashlib.sha256(raw).hexdigest() == pin.read_text().strip()
                hashes = json.loads(raw)["backups"]
                assert "control-db.dump" in hashes and len(hashes) == 11
                for name, digest in hashes.items():
                    assert (
                        hashlib.sha256((recovery / "backups" / name).read_bytes()).hexdigest()
                        == digest
                    )
                seen.add(hashes["control-db.dump"])
            assert len(seen) == count
            assert not any((workspace / "operator/first-record/attempts").iterdir())
        else:
            assert case == "admit" and outcomes[-1][1] == "RECORDED"
            state = workspace / "operator/first-record"
            assert (state/"injected").exists()
            rejected = [n for n, outcome in outcomes if outcome == "REFUSED_insert_HANDOFF_CHANGED"]
            assert len(rejected) == 1 and 2 <= len(outcomes) == len(captures) <= 3
            refused = state / f"capture-{rejected[0]}"
            assert (refused/"refused-scan").is_file()
            assert json.loads((refused/"restart-only").read_bytes()) == {"repeatFrom":"baseline"}
            assert (refused/"before").is_file() and (refused/"sealed").is_file()
            assert (state/f"capture-{len(captures)}"/"before").is_file()
            assert (refused/"recovery/backup.json").read_bytes() != (state.parent/"recovery/backup.json").read_bytes()
            assert len(list((state/"attempts").iterdir())) == 1

        with psycopg.connect(dsn) as conn:
            assert conn.info.server_version // 10000 == 16
            login = roles(conn)[0]
            assert conn.execute(
                "SELECT NOT rolcanlogin AND rolpassword IS NULL FROM pg_authid WHERE rolname=%s",
                (login,),
            ).fetchone() == (True,)
            assert conn.execute("SELECT count(*) FROM sv_transition.first_records").fetchone() == (
                int(case == "admit"),
            )
            assert conn.execute("SELECT count(*) FROM sv_transition.operations").fetchone() == (0,)
            assert conn.execute(
                "SELECT count(*) FROM sv_transition.membership_succession"
            ).fetchone() == (0,)
            assert conn.execute("SELECT count(*) FROM sv_transition.reservations").fetchone() == (
                0,
            )
        if case != "admit":
            assert prior == snapshot()
            from psycopg import sql

            login = "fixture_reconnect_" + secrets.token_hex(8)
            password = secrets.token_urlsafe()
            with psycopg.connect(dsn, autocommit=True) as c:
                c.execute(
                    sql.SQL("CREATE ROLE {} LOGIN PASSWORD {}").format(
                        sql.Identifier(login), sql.Literal(password)
                    )
                )
                try:
                    with psycopg.connect(
                        make_conninfo(dsn, user=login, password=password)
                    ) as ordinary:
                        assert ordinary.execute("SELECT current_user").fetchone() == (login,)
                finally:
                    c.execute(sql.SQL("DROP ROLE {}").format(sql.Identifier(login)))
            initial.continuity(request, workspace / "operator/state")
            # These three original nodes are expired. Even a working writer cannot justify clear.
            writer = "sv5h-" + request["runId"] + "-maintenance-writer"
            subprocess.run(
                ["docker", "start", "-a", writer], check=True, stdout=subprocess.DEVNULL, timeout=30
            )
            with psycopg.connect(dsn) as c:
                assert c.execute(
                    "SELECT count(*) FROM public.fixture_writer_sample WHERE login=%s",
                    ("fixture_writer_" + request["runId"],),
                ).fetchone() == (2,)
            for slot in ("node2", "node3", "node4"):
                container = request["nodes"][slot]["container"]
                subprocess.run(
                    ["docker", "start", container],
                    check=True,
                    stdout=subprocess.DEVNULL,
                    timeout=20,
                )
                assert (
                    subprocess.check_output(["docker", "wait", container], timeout=20).strip()
                    == b"1"
                )
                assert b"NODE-0042" in subprocess.check_output(
                    ["docker", "logs", "--tail", "20", container], stderr=subprocess.STDOUT
                )
            with psycopg.connect(dsn) as c:
                assert c.execute(
                    "SELECT kill_switch FROM inv.tenant_controls WHERE tenant_id=%s",
                    (request["tenant"],),
                ).fetchone() == (True,)
                assert c.execute(
                    "SELECT count(*) FROM inv.node_probes WHERE tenant_id=%s AND consumed_at IS NOT NULL",
                    (request["tenant"],),
                ).fetchone() == (0,)
            print(
                "FIELD CHECK REQUIRED: service health and authenticated heartbeat unavailable, hold retained"
            )
        raise AdmissionChecked()

    with (
        patch.object(admission, "admit", check),
        patch.object(admission, "independent_restore", exercise_proof),
        patch.object(admission, "note_attempt", report),
        patch.object(admission, "recovery_set", capture),
    ):
        try:
            initial.run(request)
        except AdmissionChecked:
            Path(os.environ["NODE_FIVE_FLEET_OUTPUT"]).write_text(
                json.dumps({"case": case, "result": "PASS", "restarts": len(outcomes)-1})
            )
        else:
            raise AssertionError("admission was bypassed")


def main():
    from node_five_fleet_harness import Harness

    parser = argparse.ArgumentParser()
    parser.add_argument("--case", required=True, choices=("admit", "exhaust", "changed"))
    parser.add_argument("--root", required=True, type=Path)
    parser.add_argument("--work", required=True, type=Path)
    parser.add_argument("--node-binary", required=True, type=Path)
    parser.add_argument("--old-node-binary", required=True, type=Path)
    args = parser.parse_args()
    if (
        os.getenv("GITHUB_ACTIONS") != "true"
        or os.geteuid() != 0
        or os.path.samefile("/proc/self/ns/mnt", "/proc/1/ns/mnt")
        or args.work.exists()
        or Path("/etc/saintvision/node-transition-approval").exists()
    ):
        raise RuntimeError("fresh hosted runner required")
    args.output, args.commands, args.socket_gids = args.work.parent / "case.json", None, None
    args.scenario = "cpu-idle-restart"
    args.bootstrap_only = False
    fleet = Harness(args)
    fleet.commands = {
        "three-transition": [sys.executable, str(Path(__file__).resolve()), "_stage", args.case]
    }
    fleet.require_docker()
    try:
        fleet.setup()
        fleet.verify_bootstrap()
        result = fleet.run_external("three-transition")
        assert result["case"] == args.case and result["result"] == "PASS"
        assert result["restarts"] in (1,2)
        (args.work.parent/"summary").write_text("cpu-idle-restart handoff=1 recorded=1 restarts=" + str(result["restarts"]) + "\n")
        print(args.case, "PASS")
    except Exception:
        errors = list((fleet.work / "commands" / "three-transition").glob("*/stderr.txt"))
        if len(errors) == 1:
            private = errors[0].read_text(errors="replace")
            for reason in (
                "DURING_SCAN_CHANGE",
                "DATABASE_NOT_FENCED",
                "INTERVENING_WAL",
                "DATA_CHANGED",
                "INCOMPLETE_DATABASE_READ",
                "ForeignKeyViolation",
                "InsufficientPrivilege",
                "FileExistsError",
                "AssertionError",
            ):
                if reason in private:
                    print("FixtureRefusal", reason, file=sys.stderr)
            import re

            for line in re.findall(r'File "[^"\n]*/test\.py", line ([0-9]{1,5}),', private):
                print("FixtureLine", line, file=sys.stderr)
        raise
    finally:
        fleet.cleanup()


if __name__ == "__main__":
    if sys.argv[1:2] == ["_stage"]:
        stage(sys.argv[2])
    else:
        main()
