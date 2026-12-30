"""Exercise the unmodified admission CLI on a fresh disposable fleet per mutation."""

import argparse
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
    from five_fleet_containment import change_gate
    from node_first_record import roles

    original = admission.admit
    backup = admission.recovery_set
    captures = []
    outcomes = []
    log = admission.note_attempt

    def report(number, outcome, start):
        outcomes.append((number, outcome))
        log(number, outcome, start)

    def capture(*args, **kwargs):
        result = backup(*args, **kwargs)
        captures.append(len(captures) + 1)
        if case == "exhaust":
            with psycopg.connect(dsn, autocommit=True) as conn:
                before = conn.execute("SELECT pg_current_wal_insert_lsn()").fetchone()
                conn.execute("SELECT pg_logical_emit_message(false,'fixture','admission boundary')")
                assert conn.execute("SELECT pg_current_wal_insert_lsn()").fetchone() != before
        return result

    class AdmissionChecked(Exception):
        pass

    def check(request, path):
        try:
            original(request, path)
        except admission.FixtureGuardRefusal as error:
            assert case == "exhaust" and error.action == "seal" and error.code == "INTERVENING_WAL"
            assert outcomes == [(n, "REFUSED_seal_INTERVENING_WAL") for n in range(1, 4)]
            assert captures == [1, 2, 3]
            assert not any((workspace / "operator/first-record/attempts").iterdir())
        else:
            assert case == "admit" and outcomes[-1][1] == "RECORDED"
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
        if case == "exhaust":
            change_gate(dsn, request["tenant"], request["epoch"], "clear")
        raise AdmissionChecked()

    with (
        patch.object(admission, "admit", check),
        patch.object(admission, "note_attempt", report),
        patch.object(admission, "recovery_set", capture),
    ):
        try:
            initial.run(request)
        except AdmissionChecked:
            Path(os.environ["NODE_FIVE_FLEET_OUTPUT"]).write_text(
                json.dumps({"case": case, "result": "PASS"})
            )
        else:
            raise AssertionError("admission was bypassed")


def main():
    from node_five_fleet_harness import Harness

    parser = argparse.ArgumentParser()
    parser.add_argument("--case", required=True, choices=("admit", "exhaust"))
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
    args.scenario = "rollout"
    args.bootstrap_only = False
    fleet = Harness(args)
    fleet.commands = {
        "three-transition": [sys.executable, str(Path(__file__).resolve()), "_stage", args.case]
    }
    fleet.require_docker()
    try:
        fleet.setup()
        fleet.verify_bootstrap()
        assert fleet.run_external("three-transition") == {"case": args.case, "result": "PASS"}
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
