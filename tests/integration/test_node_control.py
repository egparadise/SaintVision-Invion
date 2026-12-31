from concurrent.futures import ThreadPoolExecutor
import time
import psycopg
import pytest
from fastapi.testclient import TestClient
from inv.app import create_app
from jwt_support import jwt_fixture
from inv.control import Control
from inv.ids import new_id
from inv.errors import DomainError
from inv.node_channels import revoke_channel
from inv.observation import NodeObservation
from test_approvals import approval
from test_node_runtime import node_runtime, prepare, active, container
from test_node_delivery import remote

pytestmark = pytest.mark.postgres


def test_real_mtls_probe_restores_offline_node_and_rejects_replay(remote):
    a = remote
    observer = NodeObservation(a.e.db, a.client)
    with psycopg.connect(a.e.owner) as conn:
        conn.execute(
            "UPDATE inv.nodes SET status='offline',heartbeat_at=clock_timestamp()-interval '5 minutes' WHERE tenant_id=%s AND node_id=%s",
            (a.e.tenant, a.e.node),
        )
    proof, request = observer.begin(a.node)
    response = a.client.probe(proof, request)
    result = observer.accept(a.node, proof, request, response)
    assert result["status"] == "online" and result["profileVersion"] == a.profile.version
    with pytest.raises(DomainError):
        observer.accept(a.node, proof, request, response)
    assert not list((a.path / "state").glob("*.intent"))


def test_heartbeat_policy_controls_cannot_be_overridden_by_liveness(remote):
    a = remote
    observer = NodeObservation(a.e.db, a.client)
    for status in ["quarantined", "draining"]:
        with psycopg.connect(a.e.owner) as conn:
            conn.execute(
                "UPDATE inv.nodes SET status=%s WHERE tenant_id=%s AND node_id=%s",
                (status, a.e.tenant, a.e.node),
            )
        assert observer.poll(a.node)["status"] == status


def test_late_probe_and_revoked_certificate_cannot_refresh_heartbeat(remote):
    a = remote
    observer = NodeObservation(a.e.db, a.client)
    first = observer.begin(a.node)
    second = observer.begin(a.node)
    r1 = a.client.probe(*first)
    r2 = a.client.probe(*second)
    observer.accept(a.node, *second, r2)
    with pytest.raises(DomainError):
        observer.accept(a.node, *first, r1)
    third = observer.begin(a.node)
    r3 = a.client.probe(*third)
    with psycopg.connect(a.e.owner) as conn:
        revoke_channel(conn, a.node, expected_version=1)
    with pytest.raises(DomainError):
        observer.accept(a.node, *third, r3)


@pytest.mark.parametrize("age", [46, 61])
def test_missing_heartbeats_preserve_reserved_resources(remote, age):
    a = remote
    prepare(a)
    observer = NodeObservation(a.e.db, a.client)
    # One missed probe before a 30s outage plus a full polling interval.
    with psycopg.connect(a.e.owner) as conn:
        conn.execute(
            "UPDATE inv.nodes SET heartbeat_at=clock_timestamp()-interval '40 seconds' WHERE tenant_id=%s AND node_id=%s",
            (a.e.tenant, a.e.node),
        )
    assert observer.mark_offline(a.e.tenant) == []
    assert active(a) == 2
    with psycopg.connect(a.e.owner) as conn:
        conn.execute(
            "UPDATE inv.nodes SET heartbeat_at=clock_timestamp()-make_interval(secs => %s) WHERE tenant_id=%s AND node_id=%s",
            (age, a.e.tenant, a.e.node),
        )
    assert observer.mark_offline(a.e.tenant) == [a.e.node]
    assert active(a) == 2
    assert observer.mark_offline(a.e.tenant) == []


@pytest.mark.parametrize("refresh", [False, True])
def test_offline_sweep_revisits_contended_node_without_blocking_peer(remote, refresh):
    a = remote
    observer = NodeObservation(a.e.db, a.client)
    peer = new_id("nod")
    with psycopg.connect(a.e.owner) as conn:
        conn.execute(
            "INSERT INTO inv.nodes(tenant_id,node_id,status,heartbeat_at) "
            "VALUES(%s,%s,'online',clock_timestamp()-interval '50 seconds')", (a.e.tenant, peer),
        )
        conn.execute(
            "UPDATE inv.nodes SET heartbeat_at=clock_timestamp()-interval '61 seconds' "
            "WHERE tenant_id=%s AND node_id=%s", (a.e.tenant, a.e.node),
        )
    with psycopg.connect(a.e.owner) as holder:
        holder.execute("SELECT node_id FROM inv.nodes WHERE tenant_id=%s AND node_id=%s FOR UPDATE",
                       (a.e.tenant, a.e.node)).fetchone()
        assert observer.mark_offline(a.e.tenant) == [peer]
        assert observer.online_counts(a.e.tenant, [peer, a.e.node]) == {"overdue": 1, "failed": 1}
        assert observer.mark_offline(a.e.tenant) == []
        if refresh:
            holder.execute("UPDATE inv.nodes SET heartbeat_at=clock_timestamp() WHERE tenant_id=%s AND node_id=%s",
                           (a.e.tenant, a.e.node))
    assert observer.mark_offline(a.e.tenant) == ([] if refresh else [a.e.node])
    assert observer.online_counts(a.e.tenant, [peer, a.e.node]) == {"overdue": 0, "failed": int(refresh)}
    assert observer.mark_offline(a.e.tenant) == []


def test_authenticated_browser_cancel_then_mtls_stop_returns_resources(remote, tmp_path):
    a = remote
    a.workload.update(command=["/probe", "sleep", "10"], timeoutSeconds=15)
    prepare(a)
    with ThreadPoolExecutor(max_workers=2) as pool:
        execution = pool.submit(a.delivery.deliver, a.node, a.permit)
        until = time.monotonic() + 10
        while time.monotonic() < until:
            observed = container(a)
            if observed and observed["State"]["Running"]:
                break
            time.sleep(0.05)
        else:
            pytest.fail("Synthetic container did not start")
        run = a.e.runs.get(a.e.tenant, a.run["runId"])
        identity = jwt_fixture(tmp_path, a.e.tenant)
        with psycopg.connect(a.e.owner) as conn:
            conn.execute(
                "INSERT INTO inv.project_grants(tenant_id,project_id,subject_id,can_request) VALUES(%s,%s,%s,true)",
                (a.e.tenant, a.e.project, identity.subject("requester")),
            )
        with TestClient(create_app(a.e.db, identity.auth)) as client:
            response = client.post(
                "/v1/projects/" + a.e.project + "/runs/" + run["runId"] + "/cancel",
                json={"expectedVersion": run["version"]},
                headers={
                    "Authorization": "Bearer " + identity.token(),
                    "Idempotency-Key": "cancel-active",
                },
            )
        assert response.status_code == 200
        cancelled = response.json()
        assert cancelled["state"] == "cancelled" and cancelled["resourceReleasePending"]
        started = time.monotonic()
        stopped = a.delivery.deliver(a.node, a.permit, cancel_only=True)
        execution.result(timeout=10)
        assert time.monotonic() - started < 10 and stopped["receipt"]["reason"] == "cancelled"
        assert active(a) == 0 and container(a) is None
    assert a.e.runs.get(a.e.tenant, a.run["runId"])["state"] == "cancelled"


def test_cancel_unseen_command_persists_nonexecution_proof_and_releases(remote):
    a = remote
    prepare(a)
    result = a.delivery.deliver(a.node, a.permit, cancel_only=True)
    assert container(a) is None and active(a) == 0 and list((a.path / "state").glob("*.intent"))
    assert result["receipt"]["reason"] == "not_started"
    assert not result["receipt"]["processStarted"]

def test_revocation_blocks_old_and_unprovisioned_same_identity(remote):
    from inv.node_channels import NodeChannels, node_uri
    from pki_support import issue
    import os

    a = remote
    observer = NodeObservation(a.e.db, a.client)
    proof, request = observer.begin(a.node)
    pending = a.client.probe(proof, request)
    replacement = issue(a.ca, node_uri(a.node, a.e.epoch), server=True)
    assert replacement.fingerprint != a.server_cert.fingerprint

    def present(cert):
        for name, value in (("certificate_file", cert.pem), ("key_file", cert.private)):
            path = a.server_files[name]
            temporary = path.with_suffix(".new")
            temporary.write_bytes(value)
            temporary.chmod(0o600)
            os.replace(temporary, path)

    # The peer has a CA-signed certificate for the correct tenant, epoch and Node.
    # Verify its rejection while the original channel still exists.
    present(replacement)
    with pytest.raises(DomainError, match="NODE-0032"):
        observer.poll(a.node)
    present(a.server_cert)
    with psycopg.connect(a.e.owner) as conn:
        prior = conn.execute("SELECT heartbeat_at FROM inv.nodes WHERE tenant_id=%s AND node_id=%s",
                             (a.e.tenant, a.e.node)).fetchone()
        revoke_channel(conn, a.node, expected_version=1)
    for cert in (a.server_cert, replacement):
        present(cert)
        with pytest.raises(DomainError, match="NODE-0033"):
            NodeChannels(a.e.db).snapshot(a.node)
        with pytest.raises(DomainError, match="NODE-0033"):
            observer.poll(a.node)
        with pytest.raises(DomainError, match="NODE-0033"):
            observer.accept(a.node, proof, request, pending)
    with psycopg.connect(a.e.owner) as conn:
        assert conn.execute("SELECT heartbeat_at FROM inv.nodes WHERE tenant_id=%s AND node_id=%s",
                            (a.e.tenant, a.e.node)).fetchone() == prior
        assert conn.execute("SELECT version,enabled,certificate_sha256 FROM inv.node_channels "
                            "WHERE tenant_id=%s AND node_id=%s", (a.e.tenant, a.e.node)).fetchone() == (
                                2, False, a.server_cert.fingerprint)


def test_lan_silent_node_ac07(remote, tmp_path, monkeypatch):
    # Only the disposable Linux fixture's real inv-node is suspended. Its
    # listening socket stays open, so every TLS handshake uses its deadline.
    import json
    import signal
    from threading import Event
    from types import SimpleNamespace
    from pathlib import Path

    # Match the script entry point even when this test runs alone.
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[2] / "tools"))
    import lan_pilot

    a = remote
    identity = jwt_fixture(tmp_path, a.e.tenant)
    with psycopg.connect(a.e.owner) as conn:
        conn.execute(
            "INSERT INTO inv.project_grants(tenant_id,project_id,subject_id,can_request) VALUES(%s,%s,%s,true)",
            (a.e.tenant, a.e.project, identity.subject("requester")),
        )
        conn.execute("INSERT INTO inv.project_nodes(tenant_id,project_id,node_id) VALUES(%s,%s,%s)",
                     (a.e.tenant, a.e.project, a.e.node))
    headers = {"Authorization": "Bearer " + identity.token()}
    url = f"/v1/projects/{a.e.project}/nodes"
    ready, stop, offline_wait = Event(), Event(), Event()
    waits, probes, logs = [], [], []
    configured_tls = lan_pilot.tls(tmp_path)
    assert configured_tls["timeout"] == 5
    monkeypatch.setattr(lan_pilot, "load", lambda _: {"tenantId": a.e.tenant})
    monkeypatch.setattr(lan_pilot, "runtime", lambda _: a.e.db)
    monkeypatch.setattr(lan_pilot, "tls", lambda _: {**configured_tls, **a.client_files})
    original = lan_pilot.NodeTLSClient.resource_snapshot

    def timed_probe(client, *args):
        started = time.monotonic()
        try:
            return original(client, *args)
        finally:
            probes.append(time.monotonic() - started)

    class Finished(Exception):
        pass

    def wait(seconds):
        waits.append(seconds)
        if len(waits) > 1 and seconds == 5:
            offline_wait.set()
        ready.set()
        if stop.wait(seconds):
            raise Finished

    monkeypatch.setattr(lan_pilot.NodeTLSClient, "resource_snapshot", timed_probe)
    monkeypatch.setattr(lan_pilot, "time", SimpleNamespace(sleep=wait))
    monkeypatch.setattr(lan_pilot, "print", lambda line, **kw: logs.append(json.loads(line)), raising=False)

    def api_status():
        response = client.get(url, headers=headers)
        assert response.status_code == 200
        row, = (r for r in response.json()["items"] if r["nodeId"] == a.e.node)
        return row["status"]

    first = {}
    with (TestClient(create_app(a.e.db, identity.auth)) as client,
          psycopg.connect(a.e.owner, autocommit=True) as db, ThreadPoolExecutor(max_workers=1) as pool):
        task = pool.submit(lan_pilot.observe, SimpleNamespace(state=tmp_path, once=False))
        try:
            assert ready.wait(12) and waits == [5] and logs[0]["observed"] == 1
            assert api_status() == "online"
            a.daemon.send_signal(signal.SIGSTOP)
            start = time.monotonic()
            heartbeat, age = db.execute(
                "SELECT heartbeat_at, extract(epoch FROM clock_timestamp()-heartbeat_at) "
                "FROM inv.nodes WHERE tenant_id=%s AND node_id=%s", (a.e.tenant, a.e.node),
            ).fetchone()
            while time.monotonic() - start < 65:
                state, current = db.execute(
                    "SELECT status, heartbeat_at FROM inv.nodes WHERE tenant_id=%s AND node_id=%s",
                    (a.e.tenant, a.e.node),
                ).fetchone()
                assert current == heartbeat
                if state == "offline":
                    first.setdefault("db", float(age) + (time.monotonic() - start))
                if api_status() == "offline":
                    first.setdefault("api", float(age) + (time.monotonic() - start))
                if len(first) == 2:
                    break
                time.sleep(0.2)
            assert set(first) == {"db", "api"} and all(45 < value <= 60 for value in first.values()), first
            # Resume just as the normal wait begins, not immediately before
            # the next poll. The first successful probe must restore online.
            assert offline_wait.wait(8)
            silent_count = len(probes) - 1
            resumed = time.monotonic()
            a.daemon.send_signal(signal.SIGCONT)
            restored = {}
            while time.monotonic() - resumed < 11:
                state, current = db.execute(
                    "SELECT status, heartbeat_at FROM inv.nodes WHERE tenant_id=%s AND node_id=%s",
                    (a.e.tenant, a.e.node),
                ).fetchone()
                if state == "online":
                    assert current > heartbeat
                    restored.setdefault("db", time.monotonic() - resumed)
                if api_status() == "online":
                    restored.setdefault("api", time.monotonic() - resumed)
                if len(restored) == 2:
                    break
                time.sleep(0.1)
        finally:
            stop.set()
            try:
                with pytest.raises(Finished):
                    task.result(timeout=12)
            finally:
                a.daemon.send_signal(signal.SIGCONT)
    print("AC07-silent", json.dumps({"fromHeartbeatSeconds": first, "probeSeconds": probes[1:-1],
                                     "waitSeconds": waits, "restoredSeconds": restored}))
    assert set(restored) == {"db", "api"} and max(restored.values()) <= 10
    assert silent_count >= 1 and len(probes) == silent_count + 2
    assert all(seconds >= 4.95 for seconds in probes[1:-1])
    assert waits == [5] + [1] * (silent_count - 1) + [5, 5]
    assert all(row["unavailable"] == 1 and row["overdueOnline"] == 0 for row in logs[1:-1])
    assert logs[-2]["unavailableOnline"] == 0 and logs[-1]["observed"] == 1
