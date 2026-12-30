"""Exercise the unmodified admission CLI on a fresh disposable fleet per mutation."""
import argparse
import json
import os
from pathlib import Path
import sys
from unittest.mock import patch
from uuid import uuid4

import psycopg


def stage(case):
    import five_fleet_first_record as admission
    import five_fleet_initial as initial

    request = json.loads(Path(os.environ["NODE_FIVE_FLEET_INPUT"]).read_bytes())
    dsn = request["database"]["dsn"]
    workspace = Path(request["workspace"])
    if not workspace.is_relative_to("/var/lib/transition-interruption") or request["command"] != "three-transition":
        raise ValueError("disposable transition fixture required")
    prepare = initial.prepare_services
    backup = admission.recovery_set
    tenant = uuid4()
    nonce = uuid4().hex + uuid4().hex
    mutated = []

    def prepare_rows(*args):
        prepare(*args)
        if case == "change":
            with psycopg.connect(dsn) as conn:
                conn.execute("INSERT INTO inv.tenants(tenant_id,name) VALUES (%s,'before')", (tenant,))
        elif case == "delete":
            with psycopg.connect(dsn) as conn:
                conn.execute("INSERT INTO inv.node_probes(tenant_id,node_id,nonce) VALUES (%s,%s,%s)",
                             (request["tenant"],request["nodes"]["node2"]["nodeId"],nonce))

    def capture_then_change(*args, **kwargs):
        result = backup(*args, **kwargs)
        statements = {
            "add": "INSERT INTO inv.tenants(tenant_id,name) VALUES (%s,'after')",
            "change": "UPDATE inv.tenants SET name='after' WHERE tenant_id=%s",
            "delete": "DELETE FROM inv.node_probes WHERE tenant_id=%s AND nonce=%s",
        }
        with psycopg.connect(dsn) as conn:
            values = (request["tenant"],nonce) if case == "delete" else (tenant,)
            assert conn.execute(statements[case], values).rowcount == 1
        if case == "delete":
            with psycopg.connect(dsn) as verify:
                assert verify.execute("SELECT count(*) FROM inv.node_probes WHERE tenant_id=%s AND nonce=%s",
                                      values).fetchone() == (0,)
        mutated.append(case)
        return result

    with patch.object(initial, "prepare_services", prepare_rows), patch.object(admission, "recovery_set", capture_then_change):
        try:
            initial.run(request)
        except ValueError as error:
            if str(error) != "First-record admission refused (DATA_CHANGED).":
                raise
        else:
            raise AssertionError("changed backup admitted")
    assert mutated == [case]
    with psycopg.connect(dsn) as conn:
        assert conn.execute("SELECT count(*) FROM sv_transition.first_records").fetchone() == (0,)
        expected = [] if case == "delete" else [("after",)]
        assert conn.execute("SELECT name FROM inv.tenants WHERE tenant_id=%s", (tenant,)).fetchall() == expected
    Path(os.environ["NODE_FIVE_FLEET_OUTPUT"]).write_text(json.dumps({"case": case, "refusal": "DATA_CHANGED"}))


def main():
    from node_five_fleet_harness import Harness

    parser = argparse.ArgumentParser()
    parser.add_argument("--case", required=True, choices=("add", "change", "delete"))
    parser.add_argument("--root", required=True, type=Path)
    parser.add_argument("--work", required=True, type=Path)
    parser.add_argument("--node-binary", required=True, type=Path)
    parser.add_argument("--old-node-binary", required=True, type=Path)
    args = parser.parse_args()
    if (os.getenv("GITHUB_ACTIONS") != "true" or os.geteuid() != 0 or
            os.path.samefile("/proc/self/ns/mnt", "/proc/1/ns/mnt") or args.work.exists() or
            Path("/etc/saintvision/node-transition-approval").exists()):
        raise RuntimeError("fresh hosted runner required")
    args.output, args.commands, args.socket_gids = args.work.parent/"case.json", None, None
    fleet = Harness(args)
    fleet.commands = {"three-transition": [sys.executable, str(Path(__file__).resolve()), "_stage", args.case]}
    fleet.require_docker()
    try:
        fleet.setup()
        fleet.verify_bootstrap()
        assert fleet.run_external("three-transition") == {"case": args.case, "refusal": "DATA_CHANGED"}
        print(f"{args.case}: DATA_CHANGED; first records: 0")
    except Exception:
        errors = list((fleet.work/"commands"/"three-transition").glob("*/stderr.txt"))
        if len(errors) == 1:
            private = errors[0].read_text(errors="replace")
            for reason in ("DURING_SCAN_CHANGE","DATABASE_NOT_FENCED","INTERVENING_WAL","DATA_CHANGED",
                           "INCOMPLETE_DATABASE_READ","ForeignKeyViolation","InsufficientPrivilege",
                           "FileExistsError","AssertionError"):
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
