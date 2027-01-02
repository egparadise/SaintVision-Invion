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

def test_parent_exit_and_partial_frame(database):
    import json
    import select
    import subprocess
    import sys
    import time
    from psycopg.conninfo import conninfo_to_dict

    setup, runtime, epoch = database
    tenant, op, node = str(uuid4()), str(uuid4()), "nod_" + "3"*26
    scope, pin = tenant + "/" + epoch, "9"*64
    setup.execute("INSERT INTO inv.tenants VALUES(%s,'test')", (tenant,))
    setup.execute("UPDATE inv.tenant_controls SET kill_switch=true,version=version+1 WHERE tenant_id=%s", (tenant,))
    setup.execute("INSERT INTO inv.nodes(tenant_id,node_id,status,recovery_epoch) VALUES(%s,%s,'quarantined',%s)",
                  (tenant,node,epoch))
    setup.execute("""INSERT INTO inv.node_channels
        (tenant_id,node_id,recovery_epoch,version,endpoint,certificate_sha256,certificate_not_after,enabled)
        VALUES(%s,%s,%s,1,'https://192.0.2.3:443',%s,now()+interval '2 days',false)""",(tenant,node,epoch,pin))
    setup.execute("""INSERT INTO sv_transition.operations(operation,scope,batch,plan_digest,digest,phase)
        VALUES(%s,%s,%s,%s,%s,'complete')""",(op,scope,pin,pin,pin))
    setup.execute("""INSERT INTO sv_transition.fleet_foundings
        (operation,scope,kind,origin_operation,approval_mode,approval_mode_version,approval,signatures,ca_digest,
         control_certificate,control_spki,signer_spki,backup_digest,restore_receipt_digest)
        VALUES(%s,%s,'begin',%s,'independent-two',0,%s,'{}',%s,%s,%s,%s,%s,%s)""",
        (op,scope,op,b'{"approvalMode":"independent-two","approvalModeVersion":0}',*(pin,)*6))
    tag = "local-" + uuid4().hex
    state = dict(tenantId=tenant, epoch=epoch, operation=op, approvalDigest=pin,
                 adminDSN=psycopg.conninfo.make_conninfo(runtime, application_name=tag))
    child = """
import json,sys
from types import SimpleNamespace
from node_departure_session import publication_input, _verified_session
from node_first_release_cli import timed_command
state, node, key = json.loads(sys.stdin.buffer.raw.readline())
options = SimpleNamespace(installation_fd=int(sys.argv[1]), stopped_node=node, departure_id=key)
local = publication_input(options)
try:
    with _verified_session(state,node,lambda:local[2],timeout=5) as conn:
        conn.execute("SELECT epoch FROM inv.control_epoch WHERE singleton FOR SHARE")
        print("LOCKED",flush=True)
        timed_command(sys.stdin.buffer.raw,2)
except ValueError as exc:
    if str(exc) not in ("measurement request deadline exceeded","incomplete measurement request"):
        raise
    print("RELEASED",flush=True)
"""
    parent = """
import json, os, subprocess, sys, time
state, node, key, data, child = json.loads(sys.stdin.readline())
r, w = os.pipe()
p = subprocess.Popen([sys.executable, "-c", child, str(r)], stdin=subprocess.PIPE, pass_fds=(r,))
os.close(r)
os.write(w,data.encode())
os.close(w)
p.stdin.write((json.dumps([state,node,key])+"\\n").encode()+b'"cl')
p.stdin.flush()
p.wait(timeout=12)
sys.exit(p.returncode)
"""
    info = conninfo_to_dict(os.environ["INV_TEST_ADMIN_DSN"])
    for kill in (False,True):
        with subprocess.Popen([sys.executable,"-c",parent], stdin=subprocess.PIPE,stdout=subprocess.PIPE,
                              stderr=subprocess.PIPE,env={k:v for k,v in os.environ.items() if k!="INV_TEST_ADMIN_DSN"}) as p:
            p.stdin.write((json.dumps([state,node,str(uuid4()),info["user"]+"\n"+info["password"]+"\n",child])+"\n").encode())
            p.stdin.flush()
            assert select.select([p.stdout], [], [], 10)[0] and p.stdout.readline() == b"LOCKED\n"
            def sessions():
                return setup.execute("SELECT pid FROM pg_stat_activity WHERE application_name=%s",(tag,)).fetchall()
            assert len(sessions()) == 2
            try:
                setup.execute("SELECT epoch FROM inv.control_epoch WHERE singleton FOR UPDATE NOWAIT")
            except psycopg.errors.LockNotAvailable:
                pass
            else:
                raise AssertionError("lock absent")
            if kill:
                p.kill()
            assert select.select([p.stdout], [], [], 6)[0] and p.stdout.readline() == b"RELEASED\n"
            stdout,stderr = p.communicate(timeout=5)
            assert not stdout and not stderr and p.returncode == (-9 if kill else 0)
            for _ in range(50):
                if not sessions():
                    break
                time.sleep(.05)
            assert not sessions()
            assert setup.execute("SELECT epoch::text FROM inv.control_epoch WHERE singleton FOR UPDATE NOWAIT").fetchone() == (epoch,)
            print("PIPE_PARENT_EXIT_OK" if kill else "PIPE_PARTIAL_CLOSE_OK",flush=True)
