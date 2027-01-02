"""Exercise the shipped SQL on an empty disposable PG16 installation, without printing credentials."""
import ast
import os
from pathlib import Path
from uuid import uuid4

import psycopg
from pg_founding_enroll import database

ROOT = Path(__file__).resolve().parents[1]
QUERIES = {
    "node_first_release_cli": "measure isolated_peer",
    "node_first_release_founding": "_history founding",
    "node_renewal_survivors": "check_channels fence history require_idle isolation withdrawn_devices validate_inventory check_material require_no_withdrawal authorize retained_limits close_record removed_attempts close_after_finalized",
    "node_departure_session": "source admission _verified_session publication_session",
    "renewal_roster": "membership",
    "node_work_preflight": "check_pending_work",
    "node_transition_closure": "require_settled_recoveries verify_device_finalization _renewal_operation record_renewed_devices",
    "node_founding_legacy": "verified_legacy_ids",
    "node_fleet_preflight": "probe run",
    "node_renewal_unknown": "require_closed _begin",
}


def queries():
    for module, names in QUERIES.items():
        tree = ast.parse((ROOT / "tools" / (module + ".py")).read_bytes())
        for fn in tree.body:
            if not isinstance(fn, ast.FunctionDef) or fn.name not in names.split():
                continue
            for call in ast.walk(fn):
                if isinstance(call, ast.Call) and getattr(call.func, "attr", "") == "execute":
                    query = ast.literal_eval(call.args[0]).strip()
                    if not query.startswith(("SET", "SELECT set_config")):
                        yield module, fn.name, call.lineno, query


def test_read_paths(database):
    import node_renewal_unknown as work
    setup, runtime, epoch = database
    assert setup.info.server_version // 10000 == 16
    tenant = str(uuid4())
    failures = []
    total = 0
    denied = 0
    with psycopg.connect(runtime) as restricted, psycopg.connect(setup.info.dsn, password=psycopg.conninfo.conninfo_to_dict(os.environ["INV_TEST_ADMIN_DSN"])["password"]) as local:
        assert restricted.info.user != local.info.user
        for conn in (restricted, local):
            conn.execute("SELECT set_config('inv.tenant_id',%s,true)", (tenant,))
        for module, name, line, query in queries():
            witness = name == "source"
            negative = name in ("isolated_peer", "isolation", "membership") and any(
                t in query for t in ("inv.containment_requests", "inv.tenant_controls"))
            for conn in ([restricted, local] if witness or negative else [local]):
                try:
                    with conn.transaction():
                        # Run reads, including row locks. Plan writes only. Never alter application data.
                        sql = query if query.startswith("SELECT") else "EXPLAIN " + query
                        with psycopg.ClientCursor(conn) as cur:
                            cur.execute(sql, [None] * sql.count("%s"))
                            cur.fetchall()
                        if negative and conn is restricted:
                            failures.append((module, line, "unexpected success"))
                except psycopg.Error as exc:
                    if negative and conn is restricted and exc.sqlstate == "42501":
                        denied += 1
                    else:
                        failures.append((module, line, exc.sqlstate))
                total += 1
        with local.cursor() as cur:
            work._rows(cur, tenant, "nod_" + "1"*26, ["absent"], True, closed=True)
        local.rollback()
        restricted.rollback()
    print("PATH_CHECK", total, "EXPECTED_REFUSALS", denied, "DIAGNOSTICS", failures, flush=True)
    assert not failures and total > 40 and denied >= 4


def test_local_pipe():
    import subprocess
    import sys
    slot = "nod_" + "2"*26
    key = str(uuid4())
    for sample, ok in [(b"one\ntwo\n", True), (b"one\ntwo", False),
                       (b"one\ntwo\nmore\n", False), (b"\ntwo\n", False)]:
        r, w = os.pipe()
        os.write(w, sample)
        os.close(w)
        try:
            result = subprocess.run([sys.executable, "-c", """
import os,sys
from types import SimpleNamespace
from node_departure_session import publication_input
fd = int(sys.argv[1])
args = SimpleNamespace(installation_fd=fd, stopped_node=sys.argv[2], departure_id=sys.argv[3])
try:
    local = publication_input(args)
except ValueError:
    local = None
try:
    os.fstat(fd)
except OSError:
    pass
else:
    raise AssertionError
sys.exit(0 if local == (sys.argv[2],sys.argv[3],["one","two"]) else 3 if local is None else 4)
""", str(r), slot, key], pass_fds=(r,), stdin=subprocess.PIPE, capture_output=True, timeout=12)
            assert result.returncode == (0 if ok else 3) and not result.stdout and not result.stderr
        finally:
            os.close(r)
    print("LOCAL_PIPE_OK", flush=True)


def test_pipe_boundaries_and_disconnect(database):
    import time
    import pytest
    import threading
    from types import SimpleNamespace
    from node_first_release_cli import timed_command
    from node_departure_session import publication_input

    for held in (True, False):
        read, write = os.pipe()
        with os.fdopen(write, 'wb', buffering=0) as out:
            thread = threading.Thread(target=out.write, args=(b"a\nb\n" if held else b"a\n"+b"b"*8190+b"\n",))
            thread.start()
            with pytest.raises(ValueError, match="timed out" if held else "invalid publication input"):
                publication_input(SimpleNamespace(installation_fd=read, stopped_node="nod_" + "2"*26,
                                                  departure_id=str(uuid4())))
            thread.join(3)
            assert not thread.is_alive()
            with pytest.raises(OSError):
                os.fstat(read)
    setup, runtime, epoch = database
    read, write = os.pipe()
    with os.fdopen(read, "rb", buffering=0) as incoming, os.fdopen(write, "wb", buffering=0) as out:
        out.write(b'"cl')
        with pytest.raises(ValueError, match="deadline"):
            with psycopg.connect(runtime) as witness, psycopg.connect(
                    setup.info.dsn, password=psycopg.conninfo.conninfo_to_dict(os.environ["INV_TEST_ADMIN_DSN"])["password"]) as local:
                ids = [witness.info.backend_pid, local.info.backend_pid]
                for conn in (witness,local):
                    conn.execute("SELECT epoch FROM inv.control_epoch WHERE singleton FOR SHARE")
                start = time.monotonic()
                timed_command(incoming, 2)
        assert 1.95 <= time.monotonic() - start < 5
        for _ in range(50):
            if not setup.execute("SELECT FROM pg_stat_activity WHERE pid=ANY(%s)", (ids,)).fetchall():
                break
            time.sleep(.05)
        else:
            pytest.fail("sessions still open")
    print("PIPE_LIMITS_AND_DB_DISCONNECT_OK", flush=True)
