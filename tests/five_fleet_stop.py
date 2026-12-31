"""One-shot relay for the disposable fleet. Only scope setup uses its installer."""

from concurrent.futures import ThreadPoolExecutor
import hashlib
import json
import os
from pathlib import Path
import secrets
import sys
import subprocess
import time
from uuid import UUID, uuid4

import psycopg
from psycopg import sql
from psycopg.conninfo import make_conninfo
from cryptography.hazmat.primitives.serialization import load_pem_private_key

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / "tools")]
from inv.db import Database
from inv.node_renewal import Renewal
from inv.node_transport import NodeTLSClient
from inv.tooling import NodePrincipal
from tools.node_renewal_stop import issue, publish
from tools.node_renewal_control import read_message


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
    login = "fixture_renew_" + uuid4().hex
    password = secrets.token_urlsafe(32)
    dsn = request["database"]["dsn"]
    with psycopg.connect(dsn) as conn:
        role = sql.Identifier(login)
        conn.execute(
            sql.SQL("CREATE ROLE {} LOGIN IN ROLE inv_kernel PASSWORD {}").format(
                role, sql.Literal(password)
            )
        )
        conn.execute(sql.SQL("GRANT inv_renewal_worker TO {} WITH INHERIT FALSE").format(role))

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
    db = Database(
        make_conninfo(dsn, user=login, password=password), recovery_epoch=request["epoch"]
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
            from deploy.lan.peer_policy_phase import verify_floor
            from tools.node_renewal_stop import digest
            from five_fleet_storage import checkpoint
            req = read_message(second)
            floor = req["floor"]
            kwargs = dict(scope=dict(tenantId=req["tenant"],nodeId=node,epoch=req["epoch"]),
                          nonce=digest({k:v for k,v in req.items() if k!="floor"}))
            verify_floor(floor, (bundle/"node-cert.pem").read_bytes(), **kwargs)
            assert floor["certificateDER_SHA256"] == r.status()["certificate_sha256"]
            assert floor["servingInstanceSHA256"] == reply["body"]["floor"]["servingInstanceSHA256"]
            assert floor["peerPolicySHA256"] == reply["body"]["floor"]["peerPolicySHA256"]
            checkpoint("fresh-floor-target-certificate-same-instance-and-policy")
            try:
                renewed = issue(r, req, prior.read_bytes(), signer)
            except ValueError as exc:
                import traceback
                frame=traceback.extract_tb(exc.__traceback__)[-1]
                checkpoint("refused-"+Path(frame.filename).name+"-"+str(frame.lineno))
                raise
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
