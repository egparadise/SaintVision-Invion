"""Hosted release rehearsal only. No direct observation, synthetic identities only."""

import json
import os
import signal
import subprocess
import time

import psycopg
import pytest
from fastapi.testclient import TestClient
from inv.app import create_app
from inv.node_channels import node_uri, provision_channel
from jwt_support import jwt_fixture
from pki_support import authority, credentials, issue
from test_approvals import approval
from test_node_delivery import policy, start
from test_node_runtime import node_runtime
from tools import prepare_server_config as config

# An answer the observer received just before the Node stopped can still be stored after it.
# This is how long the test allows for that, not a limit the product promises: the product
# refuses an answer 10 seconds after the probe was issued, and up to four statements of at most
# 2 seconds each follow that check. Scheduling between them is not counted.
LATEST_STORE = 10 + 4 * 2


def docker(*args, check=True, expected=None):
    result = subprocess.run(["docker", *args], capture_output=True, text=True, timeout=80)
    if expected is not None:
        assert result.returncode != 0
        assert expected in result.stderr.splitlines()
        return
    if check and result.returncode:
        pytest.fail("Docker operation failed: " + args[0] + " " + result.stderr[-420:])
    return result.stdout.strip() if check else result.returncode


@pytest.mark.postgres
def test_release_observer(node_runtime, postgres, tmp_path, monkeypatch):
    assert os.environ["RUNNER_ENVIRONMENT"] == "github-hosted"
    a = node_runtime
    monkeypatch.setenv("INV_RECOVERY_EPOCH", a.e.epoch)
    compose = ("compose", "-p", "observercheck", "-f", "docker-compose.prod.yml")
    volume = os.environ["INV_WORKER_CONFIG_VOLUME"] + "-observer"
    image = docker("image", "inspect", "-f", "{{.Id}}", "observercheck-observer")
    for name in ("INV_POSTGRES_VOLUME", "INV_MINIO_VOLUME", "INV_CONFIG_VOLUME", "INV_WORKER_CONFIG_VOLUME"):
        docker("volume", "create", os.environ[name])
    docker("volume", "create", volume)
    run = (*compose, "run", "--rm", "--no-deps", "-T", "--pull", "never", "observer")
    command = ("python", "-B", "-m", "inv.observer_worker", "--release")
    docker(*run, *command, "--check", expected="observer-db")
    network = "observercheck_saintvision-net"
    docker("network", "connect", "--alias", "postgres", network, os.environ["PG_SERVICE"])
    address = docker("network", "inspect", "-f", "{{(index .IPAM.Config 0).Gateway}}", network)
    a.ca = authority()
    a.server_cert = issue(a.ca, node_uri(a.node, a.e.epoch), server=True, address=address)
    control = issue(a.ca, f"spiffe://saintvision.ai/tenant/{a.e.tenant}/control-plane/epoch/{a.e.epoch}")
    a.server_files = credentials(a.path, a.ca, a.server_cert, prefix="server")
    files = credentials(a.path, a.ca, control, prefix="client")
    a.peer_policy = a.path / "peer-policy.json"
    policy(a, 1, [control.fingerprint])
    dsn = tmp_path / "runtime"
    dsn.write_text(psycopg.conninfo.make_conninfo(postgres.runtime, host="postgres"))
    dsn.chmod(0o600)
    worker = {"tenantId": a.e.tenant, "tls": {k: config.WORKER_ROOT + "/" + p.name for k,p in files.items()}}
    payload = config.observer_files({"worker.json": json.dumps(worker).encode(),
                                     **{p.name:p.read_bytes() for p in files.values()}}, dsn)
    config._write_and_verify(volume, image, payload, {"runtime.dsn", "key.pem"},
                             target=config.OBSERVER_ROOT, verify=config.VERIFY_OBSERVER)
    docker("volume", "create", "missing-client")
    config._write_and_verify("missing-client", image, {k:v for k,v in payload.items() if k != "client.pem"},
                             {"runtime.dsn", "key.pem"}, target=config.OBSERVER_ROOT,
                             verify="from pathlib import Path; assert not Path('/run/saintvision-observer/client.pem').exists()")
    docker("run", "--rm", "--network", "none", "--read-only", "-v",
           "missing-client:/run/saintvision-observer:ro", "-e", "INV_RECOVERY_EPOCH",
           image, *command, "--check", expected="observer-certificate")
    identity = jwt_fixture(tmp_path, a.e.tenant)
    with psycopg.connect(postgres.owner, autocommit=True) as db, TestClient(create_app(a.e.db, identity.auth)) as api:
        db.execute("INSERT INTO inv.project_grants(tenant_id,project_id,subject_id,can_request) VALUES(%s,%s,%s,true)",
                   (a.e.tenant, a.e.project, identity.subject("requester")))
        db.execute("INSERT INTO inv.project_nodes(tenant_id,project_id,node_id) VALUES(%s,%s,%s)",
                   (a.e.tenant, a.e.project, a.e.node))
        db.execute("UPDATE inv.nodes SET status='offline',heartbeat_at=clock_timestamp()-interval '5 minutes' WHERE node_id=%s", (a.e.node,))
        headers = {"Authorization": "Bearer " + identity.token()}

        def sample():
            state, stamp, age = db.execute(
                "SELECT status,heartbeat_at,extract(epoch FROM clock_timestamp()-heartbeat_at) FROM inv.nodes WHERE node_id=%s",
                (a.e.node,)).fetchone()
            response = api.get(f"/v1/projects/{a.e.project}/nodes", headers=headers)
            assert response.status_code == 200
            row, = (r for r in response.json()["items"] if r["nodeId"] == a.e.node)
            return state, row["status"], stamp, float(age)

        def wait_for(target, limit, offset=0, original=None):
            began = time.monotonic()
            seen = {}
            while time.monotonic() - began + offset < limit:
                state, reported, stamp, age = sample()
                if original is not None:
                    assert stamp == original
                for key, status in (("db", state), ("api", reported)):
                    if status == target:
                        seen.setdefault(key, time.monotonic() - began + offset)
                if len(seen) == 2:
                    assert max(seen.values()) <= limit
                    return seen
                time.sleep(.15)
            pytest.fail("observer failed to reach " + target + " " + str(seen))

        def settle(stopped):
            """The last heartbeat of a stopped Node, once an earlier answer is no longer expected."""
            def online():
                state, reported, stamp, age = sample()
                assert "offline" not in (state, reported) and age < 45
                return stamp

            stamp, quiet, late = online(), time.monotonic(), 0
            while time.monotonic() - quiet <= LATEST_STORE:
                time.sleep(.15)
                current = online()
                if current != stamp:
                    late += 1
                    assert current > stamp and late == 1 and time.monotonic() - stopped <= LATEST_STORE
                    stamp, quiet = current, time.monotonic()
            return stamp

        start(a, address=address)
        try:
            with db.transaction():
                provision_channel(db, a.node, epoch=a.e.epoch, endpoint=a.endpoint,
                                  certificate_der=a.server_cert.der, expected_version=0)
            docker(*run, *command, "--check")
            docker(*compose, "up", "-d", "--no-build", "--pull=never", "--no-deps", "--wait", "--wait-timeout", "35", "observer")
            wait_for("online", 12)
            docker(*run, *command, expected="observer-duplicate")
            a.daemon.send_signal(signal.SIGSTOP)
            settled = settle(time.monotonic())
            began = time.monotonic()
            _, _, stamp, age = sample()
            # Still before the 45-second line. An offline state until here has already failed.
            assert stamp == settled and age < 45
            offline = wait_for("offline", 60, age + time.monotonic() - began, stamp)
            assert min(offline.values()) >= 45
            a.daemon.send_signal(signal.SIGCONT)
            restored = wait_for("online", 12)
            newer = sample()[2]
            assert newer > stamp
            # Rotate the existing client identity into a new immutable volume.
            rotated = issue(a.ca, f"spiffe://saintvision.ai/tenant/{a.e.tenant}/control-plane/epoch/{a.e.epoch}")
            payload.update({"client.pem": rotated.pem, "key.pem": rotated.private})
            monkeypatch.setenv("INV_WORKER_CONFIG_VOLUME", "rotated-worker")
            docker("volume", "create", "rotated-worker")
            docker("volume", "create", "rotated-worker-observer")
            config._write_and_verify("rotated-worker-observer", image, payload, {"runtime.dsn", "key.pem"},
                                     target=config.OBSERVER_ROOT, verify=config.VERIFY_OBSERVER)
            policy(a, 2, [control.fingerprint, rotated.fingerprint])
            docker(*run, *command, "--check")
            docker(*compose, "up", "-d", "--no-build", "--pull=never", "--no-deps", "--force-recreate",
                   "--wait", "--wait-timeout", "35", "observer")
            policy(a, 3, [rotated.fingerprint])
            after = sample()[2]
            until = time.monotonic() + 16
            while sample()[2] <= after:
                assert time.monotonic() < until
                time.sleep(.2)
            prior = sample()[2]
            pg = os.environ["PG_SERVICE"]
            db.close()
            docker("stop", pg)
            stopped = time.monotonic()
            try:
                time.sleep(121)
            finally:
                began = time.monotonic()
                docker("start", pg)
            downtime = began - stopped
            assert downtime >= 120
            until = began + 45
            while True:
                assert time.monotonic() < until
                try:
                    db = psycopg.connect(postgres.owner, autocommit=True, connect_timeout=2)
                    break
                except psycopg.OperationalError:
                    time.sleep(.2)
            with db:
                ready = time.monotonic()
                while True:
                    state, reported, stamp, age = sample()
                    if stamp > prior and age < 10 and state == reported == "online":
                        break
                    assert time.monotonic() < until
                    time.sleep(.2)
                recovered = time.monotonic()
                assert db.execute(
                    "SELECT count(*) FROM pg_locks WHERE locktype='advisory' AND granted "
                    "AND database=(SELECT oid FROM pg_database WHERE datname=current_database()) "
                    "AND pid IN (SELECT pid FROM pg_stat_activity WHERE usename=%s)",
                    (postgres.runtime_role,),
                ).fetchone()[0] == 1
            logs = [json.loads(line) for line in docker("logs", "saintvision-observer").splitlines()]
            assert any(row.get("certificateExpiring") for row in logs)
            unavailable = [row for row in logs if row.get("status") == "observer-db"]
            assert len(unavailable) > 1 and all(row["overdueOnline"] is None for row in unavailable)
            assert docker("inspect", "-f", "{{.RestartCount}}", "saintvision-observer") == "0"
            print("PC3 DB", json.dumps(dict(stopped=downtime, fromStart=recovered-began,
                                              fromReady=recovered-ready, failures=len(unavailable))))
            print("PC3 observer", json.dumps(dict(fromHeartbeatSeconds=offline, restoredSeconds=restored)))
        finally:
            a.daemon.send_signal(signal.SIGCONT)
            a.daemon.terminate()
            a.daemon.wait(timeout=10)
            docker(*compose, "stop", "observer")


def test_pc3_alarm_roles(env, tmp_path, monkeypatch, capsys):
    from sqlalchemy import create_engine, URL, text
    from tools import alarm_check, pc3_alarm
    params = psycopg.conninfo.conninfo_to_dict(env.runtime)
    url = URL.create("postgresql+psycopg", username=params["user"], password=params["password"],
                     host=params["host"], port=int(params["port"]), database=env.database_name)
    tables = ["inv.tenants", "inv.nodes", "public.storage_checks", "public.storage_contributions",
              "public.backup_records", "public.recovery_drills"]
    for role in ("inv_kernel", "inv_app"):
        source = psycopg.conninfo.conninfo_to_dict(env.owner) if role == "inv_app" else params
        engine = create_engine(url.set(username=source["user"], password=source["password"]))
        try:
            with engine.begin() as conn:
                if role == "inv_app":
                    conn.execute(text("SET LOCAL ROLE inv_app"))
                conn.execute(text("SELECT set_config('inv.tenant_id', :id, true)"), {"id":env.tenant})
                allowed = [table for table in tables if not alarm_check.row_access(conn, table, env.tenant)]
                print("PC3 alarm access", role, allowed)
                for table in allowed:
                    conn.execute(text("SELECT count(*) FROM " + table))
                if role == "inv_kernel":
                    assert set(allowed) == set(tables[:3])
                    assert alarm_check.row_access(conn, tables[3], env.tenant, contribution_counts=True) is None
                    conn.execute(text("SELECT tenant_id, contribution_id, status FROM public.storage_contributions"))
                else:
                    assert set(allowed) == set(tables[2:])
        finally:
            engine.dispose()
    (tmp_path / "dsn").write_text(url.render_as_string(hide_password=False))
    (tmp_path / "tenant").write_text(env.tenant)
    monkeypatch.setenv("CREDENTIALS_DIRECTORY", str(tmp_path))
    previous = capsys.readouterr().out
    code = pc3_alarm.main()
    result = json.loads(capsys.readouterr().out)
    print(previous, "PC3 alarm verdict", result)
    assert code in (0, 1, 2) and len(result["dailyNotEvaluated"]) == 1
    assert [row["status"] for row in result["alarms"][-3:]] == ["ok", "ok", "ok"]


def test_pc3_daily_inventory(env, monkeypatch):
    from pathlib import Path

    monkeypatch.setenv("INV_RECOVERY_EPOCH", env.epoch)
    monkeypatch.setenv("INV_RUNTIME_DSN", psycopg.conninfo.make_conninfo(env.runtime, host="postgres"))
    monkeypatch.setenv("INV_RELEASE_COMPOSE_PROJECT", "observercheck")
    monkeypatch.setenv("TENANT_ID", env.tenant)
    image = docker("image", "inspect", "-f", "{{.Id}}", "observercheck-observer")
    docker("tag", image, "observercheck-control-plane")
    store = dict(providerId="pc3", endpoint="https://minio:9000", bucket="synthetic",
                 region="us-east-1", prefix="parts", credentialFile="/run/saintvision/object-store.json")
    config._write_and_verify(os.environ["INV_CONFIG_VOLUME"], image, {
        "api.json": json.dumps({"configurationReadiness":{"objectStore":store}}).encode(),
        "object-store.json": json.dumps(dict(accessKeyId="fixture",secretAccessKey="fixture")).encode(),
    }, {"object-store.json"}, target=config.API_ROOT, verify="from pathlib import Path; assert Path('/run/saintvision/api.json').is_file()")
    script = Path("deploy/release/pc3-observer.md").read_text().split("<!-- daily-check -->")[1].split("```bash\n")[1].split("```")[0]
    result = subprocess.run(["bash", "-eu", "-c", script], capture_output=True, text=True, timeout=45)
    assert result.returncode == 0, result.stderr[-300:]
    assert json.loads(result.stdout) == {"remaining":0, "byState":{}}
    print("PC3 inventory empty")
