"""Opt-in disposable Docker + systemd + NodeTLSClient + PostgreSQL acceptance."""
import base64
from dataclasses import replace
from datetime import datetime, timedelta, timezone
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
from inv.long_runs import RenewalWorker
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
    trial_ip = getattr(a, "trial_ip", "127.0.0.1")
    server = issue(ca, node_uri(a.node, a.e.epoch), server=True, address=trial_ip)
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
        sock.bind((trial_ip, 0))
        address = sock.getsockname()
    listen = f"{trial_ip}:{address[1]}"
    a.ca, a.endpoint = ca, "https://" + listen
    a.service_args = [*a.args, "--serve", "--listen", listen,
                      "--tls-cert", files["certificate_file"], "--tls-key", files["key_file"],
                      "--client-ca", files["ca_file"], "--peer-policy", a.peer_policy, "--limits", limits]
    start_transient(a)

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


def start_transient(a):
    # A stopped transient unit may already have been garbage-collected.
    a.unit = f"inv-ci-{uuid4().hex}.service"
    command("sudo", "systemd-run", "--unit="+a.unit, "--uid="+str(os.getuid()),
            "--property=SupplementaryGroups=docker", *a.service_args)


def stop_service(a):
    if hasattr(a, "unit"):
        subprocess.run(["sudo", "systemctl", "stop", a.unit], timeout=15, check=False)


@pytest.fixture
def live(node_runtime, storage, request):
    a = node_runtime
    if "engine_barrier" in request.fixturenames:
        request.getfixturevalue("engine_barrier")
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
    if signal == "SIGKILL":
        proof = verify_candidate(a)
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
    if signal == "SIGKILL":
        after = json.loads(command(*a.args, "--adoption-check", "--limits", a.path/"limits.json"))
        assert proof == after
    assert identity(a) == before
    wait_until(lambda: poll(a) == "stopped", 35)
    assert 22 <= monotonic() - began < 40
    assert state(a) == "succeeded" and active(a) == 0 and container(a) is None
    assert a.worker.once(a.e.tenant) == "idle"
    for table in ("execution_attempts", "node_stop_receipts", "result_completions"):
        assert count(a, table) == 1
    if signal == "SIGTERM":
        limits = a.path / "limits.json"
        reduced = json.loads(limits.read_text())
        reduced.update(maxWallSeconds=30, maxCpuMillisPerExecution=250)
        staging = a.path / "reduced.json"
        staging.write_text(json.dumps(reduced))
        command("sudo", "install", "-m", "0644", str(staging), str(limits))
        command("sudo", "systemctl", "restart", a.unit)
        wait_until(a.ready)
        assert count(a, "node_stop_receipts") == 1
    print(signal, "unchanged container, one execution, one receipt, one successful result")



@pytest.fixture
def engine_barrier(node_runtime):
    """Hold only the selected engine request. Never let a late create race a retry."""
    import http.client
    import http.server
    import socketserver
    import tempfile
    from threading import Thread, Event
    from types import SimpleNamespace

    b = SimpleNamespace(reached=Event(), release=Event(), creates=0, starts=0, mode="")

    class Proxy(http.server.BaseHTTPRequestHandler):
        def log_message(self, *_):
            pass

        def relay(self):
            create = "/containers/create?" in self.path
            if self.path.endswith("/start"):
                b.starts += 1
            body = self.rfile.read(int(self.headers.get("Content-Length", 0)))
            if create:
                b.creates += 1
                if b.mode in ("reject", "lost"):
                    self.send_error(400 if b.mode == "reject" else 500)
                    return
            if (b.mode == "before" and "/images/" in self.path) or (create and b.mode == "late"):
                b.reached.set()
                assert b.release.wait(15)
            with socket.socket(socket.AF_UNIX) as sock:
                sock.settimeout(10)
                sock.connect(getattr(b, "endpoint", "/var/run/docker.sock"))
                upstream = http.client.HTTPConnection("docker")
                upstream.sock = sock
                upstream.request(self.command, self.path, body, {"Content-Type": "application/json"})
                response = upstream.getresponse()
                data = response.read()
            if create and b.mode == "after" and response.status == 201:
                b.reached.set()
                assert b.release.wait(15)
            try:
                self.send_response(response.status)
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)
            except (BrokenPipeError, ConnectionResetError):
                pass

        do_GET = do_POST = do_DELETE = relay

    with tempfile.TemporaryDirectory() as root:
        path = root + "/engine.sock"
        with socketserver.ThreadingUnixStreamServer(path, Proxy) as server:
            node_runtime.args.extend(["--socket", path])
            thread = Thread(target=server.serve_forever, daemon=True)
            thread.start()
            try:
                yield b
            finally:
                b.release.set()
                server.shutdown()
                thread.join()


def test_authenticated_adoption(live, storage):
    import select
    import tempfile
    from time import time_ns

    a = live
    since = time_ns()
    a.workload.update(command=["/probe", "renewal-continuity"], timeoutSeconds=90)
    prepare_queue(a)
    assert a.worker.once(a.e.tenant) == "progress"

    def running():
        poll(a)
        row = session(a)
        return row["node_state"] == "running" and row["acked_sequence"] == 1

    wait_until(running)
    before = identity(a)
    command("sudo", "systemctl", "stop", a.unit)
    root = a.path / "state"

    def records():
        return {p.relative_to(root): (p.stat().st_mtime_ns, p.read_bytes())
                for p in root.rglob("*") if p.is_file()}

    baseline = records()
    assert any(p.suffix == ".intent" for p in baseline)

    def rejected(code):
        # Only rejected starts use a listening canary. Even a connect followed
        # immediately by process exit remains in the kernel accept queue.
        with tempfile.TemporaryDirectory() as tmp, socket.socket(socket.AF_UNIX) as probe:
            path = tmp + "/engine.sock"
            probe.bind(path)
            probe.listen()
            result = subprocess.run([*a.service_args, "--socket", path], capture_output=True, timeout=5)
            assert not select.select([probe], [], [], 0)[0]
        assert result.returncode == 1 and code in result.stderr and not result.stdout
        assert identity(a) == before
        assert records() == baseline

    peer = issue(a.ca, f"spiffe://saintvision.ai/tenant/{a.e.tenant}/control-plane/epoch/{a.e.epoch}")
    policy(a, 2, [peer.fingerprint], expiry=datetime.now(timezone.utc) - timedelta(minutes=1))
    rejected(b"NODE-0041")
    policy(a, 2, [peer.fingerprint])
    credentials(a.path, a.ca, issue(a.ca, node_uri(a.node, a.e.epoch), server=True, expired=True),
                prefix="server")
    rejected(b"NODE-0042")
    server = issue(a.ca, node_uri(a.node, a.e.epoch), server=True)
    credentials(a.path, a.ca, server, prefix="server")
    policy(a, 1, [peer.fingerprint])
    rejected(b"NODE-0041")
    policy(a, 2, [peer.fingerprint])
    with psycopg.connect(a.e.owner) as conn:
        assert provision_channel(conn, a.node, epoch=a.e.epoch, endpoint=a.endpoint,
                                 certificate_der=server.der, expected_version=1) == 2
    a.client = NodeTLSClient(**credentials(a.path, a.ca, peer, prefix="replacement"))
    a.delivery = NodeDelivery(a.e.db, a.client, authority=a.authority)
    a.worker = DeliveryWorker(a.e.db, a.delivery, output_provider=storage.provider)
    start_transient(a)
    wait_until(a.ready)
    wait_until(running)
    assert identity(a) == before
    renewer = RenewalWorker(a.e.db, a.client, a.delivery.channels, a.authority)
    try:
        own(a, "UPDATE inv.nodes SET heartbeat_at=clock_timestamp()")
        own(a, "UPDATE inv.execution_sessions SET next_renew_at=clock_timestamp()")
        assert sum(f.result(timeout=5) for f in renewer.sweep(a.e.tenant)) == 1
        assert session(a)["acked_sequence"] == 2 and identity(a) == before
    finally:
        renewer.close()
    wait_until(lambda: poll(a) == "stopped", 35)
    assert state(a) == "succeeded" and active(a) == 0 and container(a) is None
    def timestamp(ns):
        return f"{ns // 10**9}.{ns % 10**9:09d}"

    events = command("docker", "events", "--since", timestamp(since), "--until", timestamp(time_ns()),
                     "--filter", "type=container", "--filter", "container=" + before[0],
                     "--format", "{{.Action}}").splitlines()
    assert events.count("create") == events.count("start") == 1
    assert a.worker.once(a.e.tenant) == "idle"
    for table in ("execution_attempts", "node_stop_receipts", "result_completions"):
        assert count(a, table) == 1


@pytest.mark.parametrize("boundary", ["before", "after", "late", "reject"])
def test_create_interruption(engine_barrier, live, boundary):
    b, a = engine_barrier, live
    b.mode = boundary
    a.workload.update(command=["/probe", "renewal-continuity"], timeoutSeconds=90)
    prepare_queue(a)
    assert a.worker.once(a.e.tenant) == "progress"
    if boundary != "reject":
        assert b.reached.wait(5)
        command("sudo", "systemctl", "kill", "--kill-whom=main", "--signal=SIGKILL", a.unit)
        wait_until(lambda: subprocess.run(["systemctl","is-failed","--quiet",a.unit]).returncode == 0)
        command("sudo", "systemctl", "restart", a.unit)
        wait_until(a.ready)
        if boundary == "late":
            for _ in range(3):
                assert poll(a) != "stopped"
                assert active(a) == 2 and count(a, "node_stop_receipts") == 0
                sleep(.2)
        b.release.set()
    wait_until(lambda: poll(a) == "stopped")
    assert b.starts == 0 and b.creates == int(boundary != "before")
    assert container(a) is None and active(a) == 0
    assert session(a)["stop_cause"] == "not_started"
    assert count(a, "node_stop_receipts") == 1


def verify_candidate(a):
    import hashlib
    import copy
    limits = a.path / "limits.json"
    root = a.path / "state"

    def snapshot():
        return {p.name: (p.stat().st_ino, p.stat().st_mtime_ns, hashlib.sha256(p.read_bytes()).digest())
                for p in root.iterdir() if p.is_file()}

    def preview(args, path, accepted):
        result = subprocess.run([*args, "--limits", path, "--adoption-check"],
                                timeout=5, capture_output=True)
        data = json.loads(result.stdout)
        assert (result.returncode == 0) == data["Ready"] == accepted
        assert data["LimitsSHA256"] == hashlib.sha256(path.read_bytes()).hexdigest()
        assert data["BinarySHA256"] == hashlib.sha256(a.path.joinpath(a.binary).read_bytes()).hexdigest()
        return data

    initial = snapshot()
    proof = preview(a.args, limits, True)
    assert proof["Items"][0]["Decision"] == "adopt"
    different = list(a.args)
    different[different.index("--image")+1] = "sha256:" + "1"*64
    assert preview(different, limits, False)["Items"][0]["Reason"] == "image_not_allowed"
    for mode in ["retiring", "revoked", "unsupported", "only"]:
        candidate = copy.deepcopy(json.loads(limits.read_text()))
        if mode == "unsupported":
            candidate["protocols"] = [1, 3]
        elif mode == "only":
            candidate["adoptOnlyImages"] = [a.args[a.args.index("--image")+1]]
        else:
            candidate["renewalPublicKeys"][0]["state"] = mode
        path = a.path / mode
        path.write_text(json.dumps(candidate))
        command("sudo", "chown", "root:root", path)
        preview(different if mode == "only" else a.args, path, mode in ("retiring", "only"))
    assert initial == snapshot()
    return proof


def test_operator_resolution(engine_barrier, live):
    """Only the nested disposable daemon is restarted. The runner engine and PG stay up."""
    import tempfile
    a, b = live, engine_barrier
    with tempfile.TemporaryDirectory() as root:
        endpoint = root+"/daemon.sock"
        unit = "private-docker-"+uuid4().hex+".service"

        def engine(*args):
            return command("docker", "--host", "unix://"+endpoint, *args)

        def ready():
            try:
                return bool(engine("info", "--format", "{{.ID}}"))
            except subprocess.CalledProcessError:
                return False

        try:
            command("sudo", "systemd-run", "--unit="+unit, "--property=PrivateNetwork=yes",
                    "/usr/bin/dockerd",
                    "--host=unix://"+endpoint, "--group=docker", "--data-root="+root+"/data",
                    "--exec-root="+root+"/exec", "--pidfile="+root+"/pid", "--bridge=none",
                    "--iptables=false", "--ip6tables=false", "--storage-driver=vfs")
            wait_until(ready, 25)
            command("docker", "save", "-o", root+"/image.tar", "inv-live:ci")
            engine("load", "-i", root+"/image.tar")
            b.endpoint, b.mode = endpoint, "lost"
            a.workload.update(command=["/probe", "renewal-continuity"], timeoutSeconds=90)
            prepare_queue(a)
            assert a.worker.once(a.e.tenant) == "progress"
            wait_until(lambda: b.creates == 1)
            cid = a.command["commandId"]
            args = list(a.args)
            args[args.index("--socket")+1] = endpoint
            args.extend(["--limits", a.path/"limits.json"])

            def offline(flag, ok):
                result = subprocess.run([*args, flag, cid], capture_output=True, timeout=15)
                assert (result.returncode == 0) == ok, (flag, result.stderr[:180])

            offline("--witness-create", False)
            command("sudo", "systemctl", "kill", "--kill-whom=main", "--signal=SIGKILL", a.unit)
            wait_until(lambda: not a.ready())
            offline("--witness-create", True)
            offline("--resolve-create", False)
            command("sudo", "systemctl", "restart", unit)
            wait_until(ready, 25)
            name = json.loads((a.path/"state"/(cid+".intent")).read_text())["name"]
            for flags in (["--name",name], ["--label","ai.saintvision.command="+cid]):
                late = engine("create", *flags, "inv-live:ci", "/probe")
                offline("--resolve-create", False)
                assert engine("inspect","-f","{{.State.Status}}",late) == "created"
                engine("rm",late)
            offline("--resolve-create", True)
            proof = a.path/"state"/(cid+".resolution")
            initial = proof.read_bytes()
            offline("--resolve-create", False)
            assert proof.read_bytes() == initial
            command("sudo","systemctl","restart",a.unit)
            wait_until(a.ready)
            wait_until(lambda: poll(a) == "stopped")
            assert session(a)["stop_cause"] == "unknown"
            assert state(a) == "failed" and active(a) == 0
            assert count(a, "node_stop_receipts") == 1 and b.starts == 0 and b.creates == 1
        finally:
            subprocess.run(["sudo", "systemctl", "stop", unit], timeout=45)
            # The daemon owns files below this unique test-only directory.
            subprocess.run(["sudo", "chown", "-R", str(os.getuid()), root], check=True)
