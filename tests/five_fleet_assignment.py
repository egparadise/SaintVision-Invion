"""Open the synthetic assignment writer only after checking all live cohort receipts."""
import json
import os
from pathlib import Path
import subprocess
import fleet_child
import sys
from datetime import timedelta

import psycopg
from psycopg import sql
from cryptography import x509
from five_fleet_measurements import measure
from five_fleet_regular_cycle import publish_json
from node_transition_approval import TRUST
from node_writer_window import check_window, load_window


def closed_window(request):
    spec = load_window(TRUST,request["tenant"],request["epoch"])
    with psycopg.connect(request["database"]["dsn"]) as conn:
        check_window(conn, spec)
    return spec


def database_contents(conn):
    """Compare logical rows and sequence values without exporting fixture contents."""
    relations = conn.execute("""
        SELECT n.nspname, c.relname, c.relkind FROM pg_class c
        JOIN pg_namespace n ON n.oid=c.relnamespace
        WHERE c.relkind IN ('r','p','S') AND n.nspname NOT LIKE 'pg@_%' ESCAPE '@'
          AND n.nspname <> 'information_schema' ORDER BY 1,2
    """).fetchall()
    snapshot = {}
    for schema, name, kind in relations:
        relation = sql.Identifier(schema, name)
        if kind == "S":
            sequence = sql.SQL("SELECT last_value, log_cnt, is_called FROM {}").format(relation)
            snapshot[(schema, name)] = conn.execute(sequence).fetchone()
            continue
        query = sql.SQL("""
            SELECT count(*), sha256(convert_to(coalesce(string_agg(fingerprint, ''
                    ORDER BY fingerprint COLLATE "C"), ''), 'UTF8'))
            FROM (SELECT encode(sha256(convert_to(to_jsonb(t)::text,'UTF8')), 'hex') AS fingerprint
                  FROM ONLY {} AS t) AS rows
        """).format(relation)
        snapshot[(schema, name)] = conn.execute(query).fetchone()
    return snapshot


def load_installed_pilot(home):
    sys.path.insert(0, str(home/"normal/tools"))
    import importlib.util
    # Load the pinned deployed pilot even if the bootstrap fixture imported the source-tree pilot.
    spec = importlib.util.spec_from_file_location("assignment_installed_pilot", home/"normal/tools/lan_pilot.py")
    pilot = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = pilot
    spec.loader.exec_module(pilot)
    for module in (pilot.worker_rotation, pilot.peer_phase):
        if Path(module.__file__).resolve().parent != (home/"normal/deploy/lan").resolve():
            raise ValueError("assignment verifier loaded a worker module outside the installed package")
    return pilot


def check_ready(request, cohort):
    home = Path(request["workspace"])/"operator"
    pilot = load_installed_pilot(home)
    state_dir = home/"state"
    state = pilot.load(state_dir)
    journal = pilot._load_batch_journal(state_dir)
    wanted = "five-renew" if cohort == "short-cohort" else "five-rerenew"
    expected_bundle = home/"batches"/wanted
    if not journal or journal["phase"] != "finalized" or Path(journal["bundlePath"]) != expected_bundle:
        raise ValueError("five-device finalized batch required")
    raw, batch, bundles = pilot._batch_material(expected_bundle)
    channels, _ = measure(request)
    if set(channels) != {f"node{i}" for i in range(1, 6)} or set(bundles) != {c.node_id for c in channels.values()}:
        raise ValueError("assignment requires the complete verified five-device cohort")
    with psycopg.connect(request["database"]["dsn"], autocommit=True) as conn:
        # Row locks require a writable transaction. Discard its changes on every exit.
        with conn.transaction(force_rollback=True):
            conn.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ WRITE")
            conn.execute("SELECT set_config('inv.tenant_id',%s,true)", (request["tenant"],))
            before = database_contents(conn)
            pilot._verify_batch_archive(state_dir, state, journal, raw, batch, bundles, conn)
            if database_contents(conn) != before:
                raise ValueError("assignment archive verification changed database contents")
    expected = timedelta(hours=72) if cohort == "short-cohort" else timedelta(days=6)
    leaves = [state_dir/"control-cert.pem"] + [
        pilot.node_certificate_path(state_dir, state, row) for row in pilot.active_configured_nodes(state)]
    for leaf in leaves:
        cert = x509.load_pem_x509_certificate(leaf.read_bytes())
        if cert.not_valid_after_utc - cert.not_valid_before_utc != expected:
            raise ValueError("finalized certificate duration differs")
    from five_fleet_backup import recovery_set
    recovery_set(request)


def run(request):
    root = Path(request["workspace"])
    name = "sv5h-" + request["runId"] + "-maintenance-writer"
    if os.environ.get("GITHUB_ACTIONS") != "true" or os.geteuid() != 0:
        raise ValueError("disposable hosted writer required")
    action = request["command"]
    if action == "assignment-closed":
        closed_window(request)
        try:
            check_ready(request, "six-day-cohort")
        except ValueError as exc:
            if str(exc) != "five-device finalized batch required":
                raise
        else:
            raise ValueError("premature assignment opening permitted")
        return {"status":"CLOSED"}
    if action == "assignment-open":
        cohort = request["extra"]["cohort"]
        if cohort != {"cpu-idle-restart":"short-cohort", "cpu-short-restart":"short-cohort", "cpu-continuity":"short-cohort", "rollout":"six-day-cohort"}[request["scenario"]]:
            raise ValueError("unknown cohort")
        spec = closed_window(request)
        check_ready(request, cohort)
        from five_fleet_workload_setup import provision
        from five_fleet_workload import database
        from five_fleet_containment import vote_gate
        provision(request)
        db = database(request)
        vote_gate(db, request["tenant"], "clear")
        container_id = spec["writers"][name][0]
        fleet_child.run("admission", ["docker", "start", "-a", container_id], check=True, stdout=subprocess.DEVNULL,
                       stderr=subprocess.DEVNULL, timeout=30)
        with db.transaction(request["tenant"]) as conn:
            count = conn.execute("SELECT count(*) AS total FROM public.fixture_writer_sample WHERE login=%s",
                                 (spec["logins"][0],)).fetchone()["total"]
            if count != 2:
                raise ValueError("writer did not perform exactly one newly admitted transaction")
        return {"status":"OPEN","cohort":cohort}
    if action != "assignment-job":
        raise ValueError("unknown assignment action")
    slot = request["extra"]["nodeSlot"]
    from five_fleet_cpu import client, docker, fixture_signer, verify_profile
    from five_fleet_workload import database, deliver, enqueue, observe, require_terminal
    from lan_execution import verify_result
    node = request["nodes"][slot]
    profile = request["execution"]
    argv = json.loads(docker("inspect","--format","{{json .Config.Cmd}}",node["container"]))
    verify_profile(profile, request, argv, docker("image","inspect","--format","{{.Id}}",profile["imageDigest"]))
    signer = fixture_signer(root/"policy-signing"/"cpu-policy-key.pem", node)
    transport = client(root)
    command, envelope = enqueue(request, slot, database(request), transport, signer, "output")
    if deliver(request, command, transport) != "stopped":
        raise ValueError("post-opening execution did not stop with a recorded receipt")
    result = verify_result(request, envelope, observe(request, slot, envelope, transport))
    receipt = result["receipt"]
    if (receipt["exitCode"], result["stdout"], result["stderr"]) != (0,"actual-node-output\n","actual-node-stderr\n"):
        raise ValueError("post-opening probe output differs")
    require_terminal(request, command, receipt, "succeeded")
    return {"status":"PASS", "jobId":command, "nodeSlot":slot}



if __name__ == "__main__":
    request = json.loads(Path(os.environ["NODE_FIVE_FLEET_INPUT"]).read_bytes())
    publish_json(Path(os.environ["NODE_FIVE_FLEET_OUTPUT"]), run(request))
