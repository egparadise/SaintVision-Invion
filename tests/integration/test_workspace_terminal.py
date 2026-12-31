"""Actual PTY/mTLS/DB boundary, with isolated synthetic identities and containers."""

import base64
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
import hashlib
import secrets
import sys
import time
from uuid import uuid4

import psycopg
import pytest
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect
from inv.app import create_app
from inv.dispatch import DeliveryWorker
from inv.errors import DomainError
from inv.terminal import TerminalService
from inv.workspace_api import WorkspaceAPI
from inv.workspace_files import canonical
from test_workspace_start import first, prepare, approve, enqueue, run
from test_approvals import approval, count
from test_node_delivery import remote
from test_node_runtime import node_runtime, active, container
from test_snapshots import storage

pytestmark = [pytest.mark.postgres, pytest.mark.skipif(sys.platform != "linux", reason="Linux PTY")]
ORIGIN = "https://studio.test"


def frame(operation="poll", *, sequence=0, cursor=0, text=""):
    return dict(
        operation=operation,
        sequence=sequence,
        cursor=cursor,
        dataBase64=base64.b64encode(text.encode()).decode(),
        rows=24,
        columns=80,
        nonce=secrets.token_hex(32),
    )


@pytest.fixture
def terminal(first, request):
    import json
    import subprocess
    import time
    from dataclasses import replace
    import psycopg
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
    from inv.long_runs import RenewalWorker
    from inv.node_channels import provision_channel
    from inv.node_transport import NodeDelivery
    from inv.sessions import RenewalAuthority
    from test_node_delivery import start

    a = f = first
    f.daemon.terminate()
    f.daemon.communicate(timeout=12)
    key = Ed25519PrivateKey.generate()
    f.profile = f.runtime.profile = replace(f.profile, allow_terminal=True, renewable=True, max_timeout_seconds=90)
    limits = f.path / "limits.json"
    limits.write_text(json.dumps(dict(
        protocols=[1, 2], maxConcurrent=1, totalCpuMillis=1000,
        maxCpuMillisPerExecution=500, totalMemoryBytes=1024**3,
        maxMemoryBytesPerExecution=64*1024**2, maxWallSeconds=600,
        maxLeaseWindowSeconds=50, renewalPublicKeys=[dict(
            state="active", publicKey=base64.b64encode(key.public_key().public_bytes_raw()).decode())])))
    subprocess.run(["sudo", "chown", "root:root", str(limits)], check=True)
    f.args.extend(["--limits", str(limits)])
    start(f)
    with psycopg.connect(a.e.owner) as conn:
        provision_channel(conn, f.node, epoch=a.e.epoch, endpoint=f.endpoint,
                          certificate_der=f.server_cert.der, expected_version=2)
    f.runtime.observe()
    from node_provision_support import operate
    operate(f, "--limits", str(limits))
    authority = RenewalAuthority((key,), frozenset({a.runtime.policy_version}), frozenset({a.profile.version}))
    a.delivery = NodeDelivery(a.e.db, a.client, authority=authority)
    a.service = WorkspaceAPI(a.e.db, a.working, a.runtime)
    a.http.close()
    a.http = TestClient(
        create_app(a.e.db, a.jwt.auth, workspace=a.service, allowed_origins=(ORIGIN,)),
        raise_server_exceptions=False,
    )
    script = b"import sys\nprint('ready', flush=True)\nfor line in sys.stdin:\n print('ACK:' + line.strip(), flush=True)\n"
    if getattr(request, "param", None) in ("finish", "error"):
        a.terminal_exit = 1 if request.param == "error" else 0
        script = (
            b"import sys\nprint('ready', flush=True)\ninput()\n"
            b"print('X'*4500)\nprint('token=fixture-only')\n"
            b"sys.stderr.write('last-without-newline')\n"
            + f"sys.exit({a.terminal_exit})\n".encode()
        )
    snapshot = canonical(
        dict(
            format="workspace-snapshot:1",
            workspaceId=a.workspace_id,
            directories=["src"],
            files=[
                dict(
                    path="src/app.py",
                    executable=False,
                    sha256=hashlib.sha256(script).hexdigest(),
                    sizeBytes=len(script),
                    dataBase64=base64.b64encode(script).decode(),
                )
            ],
        )
    )
    a.prepare_input["snapshotBase64"] = base64.b64encode(snapshot).decode()
    a.prepare_input["workload"].update(
        timeoutSeconds=90,
        terminal=dict(
            sessionId=str(uuid4()), rows=24, columns=80, maxInputBytes=4096, maxOutputBytes=8192
        ),
    )
    prepare(a)
    approve(a)
    assert enqueue(a).status_code == 202
    a.terminal = TerminalService(a.service, (ORIGIN,))
    def serve():
        worker = DeliveryWorker(a.e.db, a.delivery, output_provider=a.storage.provider)
        renewer = RenewalWorker(a.e.db, a.client, a.delivery.channels, authority)
        try:
            deadline = time.monotonic() + 100
            while time.monotonic() < deadline:
                if worker.once(a.e.tenant, command_id=a.command["commandId"]) == "stopped":
                    return
                for pending in renewer.sweep(a.e.tenant):
                    pending.result(timeout=5)
                time.sleep(.25)
            pytest.fail("Terminal execution did not stop")
        finally:
            renewer.close()

    with ThreadPoolExecutor(max_workers=1) as pool:
        future = pool.submit(serve)
        try:
            deadline = time.monotonic() + 8
            while time.monotonic() < deadline:
                state = container(a)
                if run(a)["state"] == "running" and state and state["State"]["Running"]:
                    with a.e.db.transaction(a.e.tenant) as conn:
                        if conn.execute(
                            "SELECT 1 FROM inv.execution_sessions WHERE command_id=%s AND acked_sequence>0 "
                            "AND node_state IN ('accepted','running') AND ended_reason IS NULL", (a.command["commandId"],)
                        ).fetchone():
                            break
                if future.done():
                    future.result()
                    pytest.fail("PTY execution stopped before attachment")
                time.sleep(0.05)
            else:
                pytest.fail("PTY execution did not start")
            yield a
        finally:
            cleanup_terminal(a)
            # The renewable delivery loop owns cancellation and the final receipt.
            future.result(timeout=40)
    # Physical deletion and reservation release must follow the signed stop receipt.
    worker = DeliveryWorker(a.e.db, a.delivery, output_provider=a.storage.provider)
    for _ in range(3):
        if active(a) == 0:
            break
        worker.once(a.e.tenant)
    assert container(a) is None and active(a) == 0


def cleanup_terminal(a):
    actor = getattr(a, "cleanup_actor", "requester")
    for _ in range(3):
        response = a.http.get(a.url, headers=a.headers(actor))
        assert response.status_code == 200, response.text
        current = response.json()
        if current["state"] != "running":
            return
        # A committed stop can precede output verification. Let the delivery
        # worker finish that transition instead of cancelling a completed Run.
        with a.e.db.transaction(a.e.tenant) as conn:
            if conn.execute(
                "SELECT 1 FROM inv.node_stop_receipts WHERE command_id=%s",
                (a.command["commandId"],),
            ).fetchone():
                return
        response = a.http.post(
            a.url + "/cancel",
            json={"expectedVersion": current["version"]},
            headers=a.headers(actor, key=f"terminal-cleanup-{current['version']}"),
        )
        if response.status_code == 200:
            return
        assert response.status_code == 409 and response.json()["code"] == "GRAPH-0003", response.text
    # Only a completed transition may resolve the final version conflict.
    response = a.http.get(a.url, headers=a.headers(actor))
    assert response.status_code == 200 and response.json()["state"] != "running", response.text


def ticket(a, *, actor="requester", origin=ORIGIN):
    return a.http.post(
        f"/v1/workspaces/{a.workspace_id}/terminal-tickets",
        json=a.command,
        headers={**a.headers(actor), "Origin": origin},
    )


def redeem(a, value):
    return a.terminal.redeem(
        a.e.tenant, a.workspace_id, value["sessionId"], value["ticket"], ORIGIN
    )


@pytest.mark.parametrize("env", ["empty_resources"], indirect=True)
def test_actual_terminal_input_replay_reconnect_and_cancel(terminal):
    a = terminal
    response = ticket(a)
    assert response.status_code == 201, response.text
    value = response.json()
    attached = redeem(a, value)
    with pytest.raises(DomainError):
        redeem(a, value)
    # Like the browser, refresh the five-second attachment while the execution renews.
    until = time.monotonic() + 31
    while time.monotonic() < until:
        a.terminal.frame(attached, frame())
        time.sleep(.5)
    with a.e.db.transaction(a.e.tenant) as conn:
        assert conn.execute("SELECT acked_sequence FROM inv.execution_sessions WHERE command_id=%s",
                            (a.command["commandId"],)).fetchone()["acked_sequence"] >= 2
    request = frame("input", sequence=1, text="one\n")
    first_result = a.terminal.frame(attached, request)
    assert a.terminal.frame(attached, request) == first_result
    with pytest.raises(DomainError):
        a.terminal.frame(attached, frame("input", sequence=1, text="different\n"))
    a.terminal.release(attached)
    second_ticket = ticket(a).json()
    attached2 = redeem(a, second_ticket)
    assert attached2.session_id == attached.session_id
    a.terminal.release(attached)  # Old disconnect must not evict the new attachment.
    output = b""
    deadline = time.monotonic() + 4
    while time.monotonic() < deadline:
        part = a.terminal.frame(attached2, frame(cursor=len(output)))
        output += base64.b64decode(part["dataBase64"])
        if b"ACK:one" in output:
            break
        time.sleep(0.05)
    assert output.count(b"ACK:one") == 1 and b"different" not in output
    with a.e.db.transaction(a.e.tenant) as conn:
        assert (
            conn.execute("SELECT count(*) AS n FROM inv.terminal_frame_audit").fetchone()["n"] == 1
        )
        assert conn.execute("SELECT count(*) AS n FROM inv.execution_attempts").fetchone()["n"] == 1
    cancelled = a.http.post(
        a.url + "/cancel",
        json={"expectedVersion": run(a)["version"]},
        headers=a.headers(key="terminal-cancel"),
    )
    assert cancelled.status_code == 200, cancelled.text
    with pytest.raises(DomainError):
        a.terminal.frame(attached2, frame("input", sequence=2, text="after-cancel\n"))
    assert ticket(a).status_code == 403


def test_terminal_ticket_scope_expiry_and_current_grant(terminal):
    a = terminal
    assert ticket(a, origin="https://untrusted.test").status_code == 403
    assert ticket(a, actor="alice").status_code == 403
    # Expiry must be tested without mutating an immutable ticket row.
    value = a.terminal.issue(
        a.jwt.auth.verify(a.jwt.token("requester", claims={"exp": int(time.time()) + 2})),
        a.workspace_id,
        a.command,
        ORIGIN,
    )
    with pytest.raises(DomainError):
        a.terminal.redeem(a.e.tenant, "ws_other", value["sessionId"], value["ticket"], ORIGIN)
    time.sleep(2.1)
    with pytest.raises(DomainError):
        redeem(a, value)
    value = ticket(a).json()
    attached = redeem(a, value)
    second = ticket(a).json()
    # Renewable sessions hand over to the new requester connection atomically.
    previous, attached = attached, redeem(a, second)
    with pytest.raises(DomainError) as superseded:
        a.terminal.frame(previous, frame())
    assert superseded.value.status == 403
    with pytest.raises(DomainError, match="AUTH-0070"):
        a.terminal.final_output(previous)
    with pytest.raises(DomainError, match="AUTH-0070"):
        a.terminal.final_output(replace(attached, expires_at=attached.expires_at.replace(year=2001)))
    assert a.terminal.final_output(attached) is None
    a.terminal.frame(attached, frame())
    with psycopg.connect(a.e.owner) as conn:
        conn.execute(
            "UPDATE inv.project_grants SET enabled=false WHERE tenant_id=%s AND subject_id=%s",
            (a.e.tenant, a.jwt.subject("requester")),
        )
    try:
        assert ticket(a).status_code == 403
        with pytest.raises(DomainError) as revoked:
            a.terminal.final_output(attached)
        assert revoked.value.status == 403
        with pytest.raises(DomainError):
            a.terminal.frame(attached, frame("input", sequence=1, text="revoked\n"))
        assert count(a, "terminal_frame_audit") == 0
    finally:
        with psycopg.connect(a.e.owner) as conn:
            conn.execute(
                "UPDATE inv.project_grants SET enabled=true WHERE tenant_id=%s AND subject_id=%s",
                (a.e.tenant, a.jwt.subject("requester")),
            )


def test_actual_terminal_websocket_uses_single_use_ticket(terminal):
    a = terminal
    value = ticket(a).json()
    with a.http.websocket_connect(
        value["websocketPath"], headers={"Origin": ORIGIN}, subprotocols=["inv-terminal-v1"]
    ) as ws:
        ws.send_json({"ticket": value["ticket"]})
        received = ws.receive_json()
        assert received["outputMode"] == "redacted-complete-lines"
        ws.send_json(frame("input", sequence=1, cursor=received["cursor"], text="browser\n"))
        output = ""
        for _ in range(8):
            received = ws.receive_json()
            output += received["text"]
            if "ACK:browser" in output:
                break
        assert "ACK:browser" in output
    with pytest.raises(WebSocketDisconnect):
        with a.http.websocket_connect(
            value["websocketPath"], headers={"Origin": ORIGIN}, subprotocols=["inv-terminal-v1"]
        ) as ws:
            ws.send_json({"ticket": value["ticket"]})
            ws.receive_json()


@pytest.mark.parametrize("fault", ["before_send", "lost_response", "wrong_scope"])
def test_terminal_intent_survives_uncertain_dispatch_and_pins_replay(terminal, monkeypatch, fault):
    a = terminal
    attached = redeem(a, ticket(a).json())
    request = frame("input", sequence=1, text="intent-once\n")
    original = a.runtime.client.long_terminal_frame
    calls = []

    def uncertain(channel, payload):
        calls.append(payload)
        # A separate transaction can see the committed intent before transport.
        assert count(a, "terminal_frame_intents") == 1
        assert count(a, "terminal_frame_audit") == 0
        if fault == "before_send":
            raise TimeoutError("test transport unavailable")
        result = original(channel, payload)
        if fault == "lost_response":
            raise TimeoutError("test response lost after Node accepted input")
        return {**result, "nonce": "0" * 64}

    monkeypatch.setattr(a.runtime.client, "long_terminal_frame", uncertain)
    with pytest.raises((TimeoutError, DomainError)):
        a.terminal.frame(attached, request)
    assert count(a, "terminal_frame_intents") == 1
    assert count(a, "terminal_frame_audit") == 0
    # A fresh service object must respect durable intent, not process memory.
    service = TerminalService(a.service, (ORIGIN,))
    for invalid in [
        frame("input", sequence=1, text="changed\n"),
        frame("input", sequence=2, text="overtake\n"),
    ]:
        with pytest.raises(DomainError):
            service.frame(attached, invalid)
    assert len(calls) == 1  # Rejections occur before contacting the Node.
    monkeypatch.setattr(a.runtime.client, "long_terminal_frame", original)
    service.frame(attached, frame())  # Reading alone is not completion evidence.
    assert count(a, "terminal_frame_audit") == 0
    service.frame(attached, request)
    assert count(a, "terminal_frame_audit") == 1
    assert count(a, "terminal_frame_intents") == 1
    with a.e.db.transaction(a.e.tenant) as conn:
        events = conn.execute(
            "SELECT event_type,payload FROM inv.outbox WHERE run_id=%s AND event_type IN ('inv.terminal.frame_intended','inv.terminal.frame')",
            (run(a)["runId"],),
        ).fetchall()
    assert sorted(e["event_type"] for e in events) == [
        "inv.terminal.frame",
        "inv.terminal.frame_intended",
    ]
    assert all("dataBase64" not in e["payload"] and "nonce" not in e["payload"] for e in events)
    output = b""
    deadline = time.monotonic() + 4
    while time.monotonic() < deadline:
        result = service.frame(attached, frame(cursor=len(output)))
        output += base64.b64decode(result["dataBase64"])
        if b"ACK:intent-once" in output:
            break
        time.sleep(0.02)
    assert output.count(b"ACK:intent-once") == 1
    assert b"changed" not in output and b"overtake" not in output
    with a.e.db.transaction(a.e.other) as conn:
        assert (
            conn.execute("SELECT count(*) AS n FROM inv.terminal_frame_intents").fetchone()["n"]
            == 0
        )
    with psycopg.connect(a.e.owner) as conn, pytest.raises(psycopg.Error):
        conn.execute("DELETE FROM inv.terminal_frame_intents")


def test_terminal_failed_intent_transaction_never_dispatches(terminal, monkeypatch):
    import inv.terminal as module

    a = terminal
    attached = redeem(a, ticket(a).json())
    original_event = module.event
    calls = []

    def fail_event(conn, tenant, run_id, event_type, payload):
        if event_type == "inv.terminal.frame_intended":
            raise RuntimeError("test intent transaction failure")
        return original_event(conn, tenant, run_id, event_type, payload)

    monkeypatch.setattr(module, "event", fail_event)
    monkeypatch.setattr(a.runtime.client, "long_terminal_frame", lambda *args: calls.append(args))
    with pytest.raises(RuntimeError, match="intent transaction failure"):
        a.terminal.frame(attached, frame("input", sequence=1, text="not-dispatched\n"))
    assert calls == []
    assert count(a, "terminal_frame_intents") == count(a, "terminal_frame_audit") == 0


def test_project_terminal_lifecycle(terminal):
    from test_studio_browser import link_studio_members
    from tools.provision_project_role import provision

    a = terminal
    attached = redeem(a, ticket(a).json())
    users = link_studio_members(a)
    with psycopg.connect(a.e.owner, autocommit=True) as db:
        who = dict(project=a.e.project, user=users["alice"], role="owner")
        plan = provision(db, a.e.tenant, **who)
        provision(db, a.e.tenant, **who, apply=True, confirm=plan["confirm"], reason="administration")
        a.cleanup_actor = "alice"
        a.terminal.frame(attached, frame())
        db.execute("DELETE FROM public.project_members WHERE user_id=%s", (users["requester"],))
    assert ticket(a).status_code == 403
    with pytest.raises(DomainError) as exc:
        a.terminal.frame(attached, frame())
    assert exc.value.status == 403
    current = a.http.get(a.url, headers=a.headers("alice")).json()
    assert current["state"] == "running"
    cancelled = a.http.post(a.url + "/cancel", json={"expectedVersion": current["version"]},
                            headers=a.headers("alice", key="owner-cancel"))
    assert cancelled.status_code == 200, cancelled.text


def test_membership_during_renewal(terminal, monkeypatch):
    from threading import Event
    from inv import dispatch
    from test_studio_browser import link_studio_members
    a = terminal
    users = link_studio_members(a)
    entered, proceed = Event(), Event()
    current = dispatch.current_authority

    def synchronized(*args, **kw):
        if not kw["starting"]:
            entered.set()
            assert proceed.wait(6)
        return current(*args, **kw)

    monkeypatch.setattr(dispatch, "current_authority", synchronized)
    with psycopg.connect(a.e.owner, autocommit=True) as db:
        try:
            assert entered.wait(35)
            db.execute("DELETE FROM public.project_members WHERE user_id=%s", (users["requester"],))
            a.cleanup_actor = "alice"
        finally:
            proceed.set()
        deadline = time.monotonic()+8
        while time.monotonic()<deadline:
            reason=db.execute("SELECT ended_reason FROM inv.execution_sessions WHERE command_id=%s", (a.command["commandId"],)).fetchone()[0]
            if reason:
                break
            time.sleep(.1)
        assert reason=="authority_lost"
        assert a.http.get(a.url,headers=a.headers("alice")).json()["state"]=="failed"


@pytest.mark.parametrize("terminal", ["finish", "error"] * 3, indirect=True)
def test_terminal_drains_confirmed_exit(terminal):
    a = terminal
    value = ticket(a).json()
    with a.http.websocket_connect(
        value["websocketPath"], headers={"Origin": ORIGIN}, subprotocols=["inv-terminal-v1"]
    ) as ws:
        ws.send_json({"ticket": value["ticket"]})
        received = ws.receive_json()
        output = received["text"]
        ws.send_json(frame("input", sequence=1, cursor=received["cursor"], text="finish\n"))
        with pytest.raises(WebSocketDisconnect) as closed:
            for _ in range(40):
                output += ws.receive_json()["text"]
        assert closed.value.code == 1000
        assert output.count("X") == 4500
        assert "fixture-only" not in output and "[redacted]" in output
        assert output.count("last-without-newline") == 1
        assert output.endswith("last-without-newline")
    with a.e.db.transaction(a.e.tenant) as conn:
        receipt = conn.execute(
            "SELECT envelope FROM inv.node_stop_receipts WHERE command_id=%s",
            (a.command["commandId"],),
        ).fetchone()["envelope"]
        assert receipt["reason"] == "exited" and receipt["exitCode"] == a.terminal_exit
