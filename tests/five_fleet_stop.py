"""One-shot relay for the disposable fleet. Only scope setup uses its installer."""

from concurrent.futures import ThreadPoolExecutor
import hashlib
import json
import os
from pathlib import Path
import sys
import subprocess
import time
from uuid import UUID

from psycopg.conninfo import conninfo_to_dict
from cryptography.hazmat.primitives.serialization import load_pem_private_key

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / "tools")]
from inv.db import Database
from inv.node_renewal import Renewal
from inv.node_transport import NodeTLSClient
from inv.tooling import NodePrincipal
from tools.node_renewal_stop import issue, publish
from tools.node_renewal_control import read_message


def stop_login(state, admin, action="create", *, reject=False):
    folder = state.parent / "stop-login"
    folder.mkdir(mode=0o700, exist_ok=True)
    path = folder / "worker.dsn"
    program = ROOT / "tools/provision_renewal_login.py"

    def call(*args, fail=False):
        proc = subprocess.run([sys.executable, program, action, "--dsn-file", path, *args],
                              env=dict(os.environ, INV_PROVISION_DSN=admin),
                              capture_output=True, timeout=20)
        if fail:
            assert proc.returncode and not proc.stdout
            return
        if proc.returncode:
            raise ValueError("stop setup failed " + action + " " + args[0])
        assert b"password" not in proc.stdout and not proc.stderr
        return json.loads(proc.stdout)

    if reject:
        return call("--check", fail=True)
    before = path.read_bytes() if path.exists() else None
    plan = call("--check")
    reason = "renew" if action == "create" else "retire"
    if not before:
        call("--apply", "--reason", reason, "--confirm", "0"*24, fail=True)
        assert not path.exists()
    result = call("--apply", "--reason", reason, "--confirm", plan["confirm"])
    assert result["state"] == ("active" if action == "create" else "retired")
    assert path.stat().st_mode & 0o777 == 0o600 and path.stat().st_nlink == 1
    assert not before or before == path.read_bytes()
    dsn = path.read_text().strip()
    assert conninfo_to_dict(dsn)["user"] == result["worker"]
    return result["worker"], dsn


def provision_scope(cycle, request, node, action):
    if os.getenv("GITHUB_ACTIONS") != "true" or os.getuid() != 0:
        raise RuntimeError("disposable hosted fixture required")
    batch = hashlib.sha256((cycle.bundle / "batch.json").read_bytes()).hexdigest()
    proposal = (cycle.bundle / "nodes" / node / "rotation.json").read_bytes()
    spec = json.loads(proposal)
    if (spec["nodeId"], spec["tenantId"], spec["recoveryEpoch"]) != (
        node,
        request["tenant"],
        request["epoch"],
    ):
        raise ValueError("wrong fixture scope")
    dsn = request["database"]["dsn"]
    login, worker_dsn = stop_login(cycle.state, dsn)

    previous = {"four-renew": "three-renew", "five-renew": "four-renew",
                "five-rerenew": "five-renew"}[request["command"]]
    previous = getattr(cycle, "previous_bundle", cycle.bundle.parent / previous)
    options = getattr(cycle, "departure_options", ())
    receipt = cycle.output / (node + "-" + action + "-scope.json")
    receipt.parent.mkdir(exist_ok=True, parents=True)

    def call(*flags):
        program = ROOT / "tools/provision_renewal_scope.py"
        argv = ["--package", cycle.pilot.parents[1], "--state", cycle.state,
                "--previous", previous, "--node", node, "--worker", login, *options, *flags]
        env = dict(os.environ, INV_PROVISION_DSN=dsn)
        proc = subprocess.run([sys.executable, str(program), *argv], env=env, capture_output=True, timeout=30)
        if proc.returncode:
            from renewal_scope_refusal import report
            report(program, argv, proc.stdout, env)
            raise ValueError("scope provisioning failed")
        return json.loads(proc.stdout)

    plan = call("--check")
    if plan["publication"] != action or plan["existing"] or plan["blocked"]:
        raise ValueError("scope is not ready for publication")
    result = call("--apply", "--confirm", plan["confirm"], "--reason", "renew", "--receipt", receipt)
    value = json.loads(receipt.read_bytes())
    if not result["applied"] or value["batch"] != batch or value["publication"] != action:
        raise ValueError("scope differs from publication")
    attempt = UUID(value["attempt"])
    stop_login(cycle.state, dsn, "revoke", reject=True)
    db = Database(
        worker_dsn, recovery_epoch=request["epoch"]
    )
    return Renewal(db, NodePrincipal(request["tenant"], node), attempt, batch, action)


def publication(cycle, request, node, action, run, stage, *, interrupted=False):
    """After the first protected rollout, every restart has its own grant."""
    root = cycle.workers[node]
    if not (root / "first-fixed-finalized.json").exists():
        if request["command"] == "five-rerenew":
            raise ValueError("regular worker lost its first completion")
        return stage(run())
    r = cycle.prepared_scopes.pop((node, action), None) or provision_scope(cycle, request, node, action)
    client = NodeTLSClient(
        ca_file=cycle.state / "ca.pem",
        certificate_file=cycle.state / "control-cert.pem",
        key_file=cycle.state / "control-key.pem",
    )
    check = None
    if (
        request["command"] == "five-rerenew"
        and request["scenario"] == "cpu-idle-restart"
        and node == request["nodes"]["node2"]["nodeId"]
        and action == "install"
    ):
        check = drain_real_work(request, r, client)
    try:
        phase = r.publish(lambda *_: None, client=client, seconds=90)
    except Exception as exc:
        from transition_failure_location import report_refusal
        report_refusal(exc, "publish")
        raise
    if phase != "restarting":
        raise ValueError("busy renewal abandoned")
    folder = cycle.output / "relay" / str(r.key[0])
    folder.mkdir(mode=0o700, parents=True)
    bundle = cycle.bundle / "nodes" / node
    prior = bundle / ("previous-node-cert.pem" if action == "install" else "node-cert.pem")
    signer = load_pem_private_key((cycle.state / "control-key.pem").read_bytes(), None)
    with ThreadPoolExecutor(max_workers=1) as pool:
        task = pool.submit(
            run,
            "--renewal-attempt",
            r.key[0],
            "--renewal-batch",
            cycle.bundle / "batch.json",
            "--stop-exchange",
            folder,
        )
        until = time.monotonic() + 80
        while not (paths := list(folder.glob("*.request.json"))):
            if task.done():
                task.result()
                raise ValueError("worker omitted stop request")
            if time.monotonic() >= until:
                raise TimeoutError("worker request")
            time.sleep(0.05)
        (path,) = paths
        reply = issue(r, read_message(path), prior.read_bytes(), signer)
        publish(folder / (reply["body"]["nonce"] + ".reply.json"), reply)
        if interrupted:
            assert action == "install" and request["command"] == "five-rerenew"
            while not (remaining := set(folder.glob("*.request.json")) - {path}):
                if task.done():
                    task.result()
                    raise ValueError("missing fresh restart challenge")
                if time.monotonic() >= until:
                    raise TimeoutError("second worker request")
                time.sleep(0.05)
            second, = remaining
            renewed = issue(r, read_message(second), prior.read_bytes(), signer,
                            proposal=(bundle / "rotation.json").read_bytes())
            for field in ("certificateDER_SHA256", "servingInstanceSHA256", "peerPolicySHA256",
                          "journalIdentitySHA256", "servingExecutableSHA256"):
                assert renewed["body"]["floor"][field] == reply["body"]["floor"][field]
            assert renewed["body"]["nonce"] != reply["body"]["nonce"]
            assert renewed["body"]["issuedAt"] >= reply["body"]["expiresAt"]
            reply = renewed
            publish(folder / (reply["body"]["nonce"] + ".reply.json"), reply)
        result = stage(task.result())
    time.sleep(max(0, reply["body"]["expiresAt"] - time.time() + 0.2))
    from five_fleet_regular_cycle import checked_json

    def observe(nonce):
        return checked_json(cycle.worker, "observe-floor", "--worker-root", root, "--nonce", nonce)

    if r.verify(observe, (bundle / "node-cert.pem").read_bytes(), client) != "verified":
        raise ValueError("missing signed restart proof")
    # verify() accepted a fresh heartbeat for the newly installed channel.
    # Earlier, staging alone does not establish the new observation.
    with r.db.transaction(r.node.tenant_id) as conn:
        observed = conn.execute(
            """SELECT n.*,c.version AS expected_version,c.certificate_sha256 AS expected_certificate
               FROM inv.nodes n JOIN inv.node_channels c USING(tenant_id,node_id)
               WHERE n.node_id=%s AND c.enabled""", (r.node.node_id,)
        ).fetchone()
        if not observed or (observed["observed_version"], observed["observed_certificate"], observed["link_guard"]) != (
            observed["expected_version"], observed["expected_certificate"], True
        ):
            raise ValueError("authenticated renewal observation differs")
    if check:
        check()
    return result


def drain_real_work(request, r, observer):
    from five_fleet_cpu import client, docker, fixture_signer
    from five_fleet_workload import database, deliver, enqueue, observe, require_terminal
    from lan_execution import verify_result

    root = Path(request["workspace"])
    node = request["nodes"]["node2"]
    signer = fixture_signer(root / "policy-signing" / "cpu-policy-key.pem", node)
    job, envelope = enqueue(
        request, "node2", database(request), client(root), signer, "short-restart"
    )
    since = int(time.time()) - 1
    with ThreadPoolExecutor(max_workers=1) as pool:
        sent = pool.submit(deliver, request, job, client(root))
        until = time.monotonic() + 12
        while time.monotonic() < until:
            cid = docker(
                "ps",
                "--no-trunc",
                "--filter",
                "label=ai.saintvision.command=" + job,
                "--format",
                "{{.ID}}",
            )
            if cid:
                break
            time.sleep(0.1)
        if not cid or len(cid) != 64:
            raise ValueError("one running job required")
        if (
            r.observe_and_hold(observer, seconds=60) != "waiting"
            or docker("inspect", "--format", "{{.State.Running}}", cid) != "true"
        ):
            raise ValueError("renewal must encounter the active job")
        from inv.errors import DomainError

        try:
            r.begin_restart()
        except DomainError as exc:
            if exc.code != "LEASE-0003":
                raise
        else:
            raise ValueError("active job did not prevent node stop")
        if sent.result(timeout=35) != "stopped":
            raise ValueError("job did not complete")

    def receipt():
        result = observe(request, "node2", envelope, client(root))
        checked = verify_result(
            dict(tenantId=request["tenant"], epoch=request["epoch"], nodeId=node["nodeId"]),
            envelope,
            result,
        )
        actual = checked["receipt"]
        if (actual["containerId"], actual["exitCode"], checked["stdout"]) != (
            cid,
            0,
            "short-restart-complete\n",
        ):
            raise ValueError("job result differs")
        require_terminal(request, job, actual, "succeeded")
        return actual

    before = receipt()

    def after():
        from five_fleet_cpu import events

        if receipt() != before:
            raise ValueError("receipt changed across renewal")
        (ended,) = [
            e["timeNano"]
            for e in events(since, "type=container", "container=" + cid)
            if e["Action"] == "die"
        ]
        stops = [
            e["timeNano"]
            for e in events(since, "type=container", "container=" + node["container"])
            if e["Action"] in ("kill", "stop", "die")
        ]
        if not stops or min(stops) <= ended:
            raise ValueError("node stop must follow physical job termination")

    return after
