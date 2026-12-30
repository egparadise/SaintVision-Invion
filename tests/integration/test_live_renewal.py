"""Opt-in disposable Docker + systemd + NodeTLSClient + PostgreSQL acceptance."""
import base64
from dataclasses import replace
import json
import os
import socket
import subprocess
from time import monotonic, sleep
from uuid import uuid4

import psycopg
import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from inv.dispatch import DeliveryWorker
from inv.node_channels import node_uri, provision_channel
from inv.node_transport import NodeTLSClient, NodeDelivery
from inv.sessions import RenewalAuthority
from inv.tooling import ToolGateway
from pki_support import authority, credentials, issue
from test_approvals import approval, count  # noqa: F401
from test_dispatch_node import prepare_queue
from test_long_runs_real_pg import own, poll, session, state
from test_node_delivery import policy
from test_node_runtime import node_runtime, active, container  # noqa: F401
from test_snapshots import storage  # noqa: F401

pytestmark = [pytest.mark.postgres, pytest.mark.skipif(
    os.getenv("INV_LIVE_RENEWAL") != "1", reason="disposable Linux runner only")]


def command(*args):
    return subprocess.check_output(args, text=True, timeout=12).strip()


def wait_until(check, seconds=8):
    end = monotonic() + seconds
    while monotonic() < end:
        if check():
            return
        sleep(.15)
    pytest.fail("deadline waiting for " + check.__name__)


def launch_service(a, ca, client_cert, renewal_key, concurrent=1):
    server = issue(ca, node_uri(a.node, a.e.epoch), server=True)
    files = credentials(a.path, ca, server, prefix="server")
    a.peer_policy = a.path / "peer-policy.json"
    policy(a, 1, [client_cert.fingerprint])
    limits = a.path / "limits.json"
    limits.write_text(json.dumps(dict(
        protocols=[1, 2], maxConcurrent=concurrent, totalCpuMillis=max(1000, concurrent * 150),
        maxCpuMillisPerExecution=500, totalMemoryBytes=1024**3,
        maxMemoryBytesPerExecution=64*1024**2, maxWallSeconds=600,
        maxLeaseWindowSeconds=50, renewalPublicKeys=[dict(
            state="active", publicKey=base64.b64encode(renewal_key.public_bytes_raw()).decode())])))
    command("sudo", "chown", "root:root", str(limits))
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        address = sock.getsockname()
    listen = f"127.0.0.1:{address[1]}"
    a.unit = f"inv-ci-{uuid4().hex}.service"
    command("sudo", "systemd-run", "--unit="+a.unit, "--uid="+str(os.getuid()),
            "--property=SupplementaryGroups=docker", *a.args, "--serve", "--listen", listen,
            "--tls-cert", files["certificate_file"], "--tls-key", files["key_file"],
            "--client-ca", files["ca_file"], "--peer-policy", a.peer_policy, "--limits", limits)

    def ready():
        with socket.socket() as s:
            s.settimeout(.5)
            return s.connect_ex(address) == 0

    a.ready = ready
    wait_until(ready)
    with psycopg.connect(a.e.owner) as conn:
        provision_channel(conn, a.node, epoch=a.e.epoch, endpoint="https://"+listen,
                          certificate_der=server.der, expected_version=0)
    own(a, """INSERT INTO inv.node_execution_limits(tenant_id,node_id,protocol_max,max_concurrent,changed_by)
        VALUES(%s,%s,2,%s,'operator')""", (a.e.tenant, a.e.node, concurrent))


def stop_service(a):
    if hasattr(a, "unit"):
        subprocess.run(["sudo", "systemctl", "stop", a.unit], timeout=15, check=False)


@pytest.fixture
def live(node_runtime, storage):
    a = node_runtime
    a.profile = replace(a.profile, renewable=True, max_timeout_seconds=120)
    a.gateway = ToolGateway(a.e.db, a.profile)
    ca = authority()
    cert = issue(ca, f"spiffe://saintvision.ai/tenant/{a.e.tenant}/control-plane/epoch/{a.e.epoch}")
    a.client = NodeTLSClient(**credentials(a.path, ca, cert, prefix="client"))
    key = Ed25519PrivateKey.generate()
    a.authority = RenewalAuthority((key,), frozenset({"roof:test:1"}), frozenset({a.profile.version}))
    a.delivery = NodeDelivery(a.e.db, a.client, authority=a.authority)
    a.worker = DeliveryWorker(a.e.db, a.delivery, output_provider=storage.provider)
    try:
        launch_service(a, ca, cert, key.public_key())
        yield a
    finally:
        stop_service(a)


def identity(a):
    info = container(a)
    assert info and info["State"]["Running"]
    return info["Id"], info["State"]["StartedAt"], info["RestartCount"]


@pytest.mark.parametrize("signal", ["SIGTERM", "SIGKILL", "disconnect"])
def test_real_adoption(live, signal):
    a = live
    offline = signal == "disconnect"
    a.workload.update(command=["/probe", "sleep" if offline else "renewal-continuity"], timeoutSeconds=90)
    prepare_queue(a)
    began = monotonic()
    assert a.worker.once(a.e.tenant) == "progress"

    def confirmed():
        poll(a)
        row = session(a)
        if getattr(a, "last_progress", None) != (row["node_state"], row["acked_sequence"]):
            a.last_progress = (row["node_state"], row["acked_sequence"])
            info = container(a)
            print("session", a.last_progress, "docker", (info["State"]["Status"], info["State"]["ExitCode"]) if info else "absent")
        return row["node_state"] == "running" and row["acked_sequence"] == 1

    wait_until(confirmed)
    before = identity(a)
    assert before[2] == 0
    if offline:
        command("sudo", "systemctl", "stop", a.unit)
        wait_until(lambda: not container(a)["State"]["Running"], 60)
        elapsed = monotonic() - began
        print("isolated PID 1 physical exit seconds", elapsed)
        assert elapsed <= 60 and container(a)["State"]["ExitCode"] == 123
        return
    if signal == "SIGKILL":
        command("sudo", "systemctl", "kill", "--kill-whom=main", "--signal=SIGKILL", a.unit)
        wait_until(lambda: not a.ready())
        wait_until(lambda: subprocess.run(["systemctl","is-failed","--quiet",a.unit]).returncode == 0)
    command("sudo", "systemctl", "restart", a.unit)
    wait_until(a.ready)
    assert identity(a) == before
    wait_until(confirmed)
    assert identity(a) == before
    wait_until(lambda: poll(a) == "stopped", 35)
    assert 22 <= monotonic() - began < 40
    assert state(a) == "succeeded" and active(a) == 0 and container(a) is None
    assert a.worker.once(a.e.tenant) == "idle"
    for table in ("execution_attempts", "node_stop_receipts", "result_completions"):
        assert count(a, table) == 1
    print(signal, "unchanged container, one execution, one receipt, one successful result")

