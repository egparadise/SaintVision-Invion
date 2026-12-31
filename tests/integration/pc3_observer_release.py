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


def docker(*args, check=True):
    result = subprocess.run(["docker", *args], capture_output=True, text=True, timeout=80)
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
    assert docker(*run, *command, "--check", check=False) != 0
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

        start(a, address=address)
        try:
            with db.transaction():
                provision_channel(db, a.node, epoch=a.e.epoch, endpoint=a.endpoint,
                                  certificate_der=a.server_cert.der, expected_version=0)
            docker(*run, *command, "--check")
            docker(*compose, "up", "-d", "--no-build", "--pull=never", "--no-deps", "--wait", "--wait-timeout", "35", "observer")
            wait_for("online", 12)
            assert docker(*run, *command, check=False) != 0
            a.daemon.send_signal(signal.SIGSTOP)
            began = time.monotonic()
            _, _, stamp, age = sample()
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
            # End only this disposable database's singleton lock session.
            # Docker must restore the service after the observer exits.
            prior = sample()[2]
            terminated = db.execute(
                "SELECT pg_terminate_backend(pid) FROM pg_locks WHERE locktype='advisory' AND granted "
                "AND database=(SELECT oid FROM pg_database WHERE datname=current_database()) "
                "AND pid IN (SELECT pid FROM pg_stat_activity WHERE usename=%s)",
                (postgres.runtime_role,),
            ).fetchall()
            assert terminated == [(True,)]
            until = time.monotonic() + 30
            while True:
                status = docker("inspect", "-f", "{{.RestartCount}} {{.State.Health.Status}}", "saintvision-observer")
                if status == "1 healthy" and sample()[2] > prior:
                    break
                assert time.monotonic() < until, status
                time.sleep(1)
            print("PC3 observer", json.dumps(dict(fromHeartbeatSeconds=offline, restoredSeconds=restored)))
        finally:
            a.daemon.send_signal(signal.SIGCONT)
            a.daemon.terminate()
            a.daemon.wait(timeout=10)
            docker(*compose, "stop", "observer")
