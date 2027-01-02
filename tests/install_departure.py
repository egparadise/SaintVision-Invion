"""Disposable hosted trial. One member of a founded fleet stops during a renewal and the other four go on.

The crash is a real SIGKILL of the packaged worker. Commands, database, containers, approvals and the ten
minute approval wait are real. Test keys and logins are synthetic, and one host stands in for five.
"""
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
import json
import os
import re
from pathlib import Path
import secrets
import subprocess as sp
import sys
import time
from uuid import uuid4

import psycopg
from cryptography import x509
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.serialization import load_pem_private_key
from psycopg.conninfo import conninfo_to_dict

import single_operator_db as auth
from five_fleet_regular_cycle import RegularCycle, checked_json, publish_json, retain_control_certificate
from five_fleet_stop import provision_scope, publication
from fixed_renewal_interruptions import command, inspect
from inv.approvals import Principal
from inv.containment import Containment
from inv.containment_approvals import ControlApprovals
from inv.db import Database
from inv.errors import DomainError
from inv.node_transport import NodeTLSClient
from inv.observation import NodeObservation
from inv.tooling import NodePrincipal
from node_departure_receipt import canonical
from node_transition_approval import digest
from tools.node_renewal_control import read_message
from tools.node_renewal_stop import issue, publish

# The worker writes its journal, then the certificate, then the policy, and only then stops the container.
KILL = {"recorded": "write-before", "placed": "write-after", "stopped": "stopped", "started": "started"}
CASES = {**{name: (1, "install", name) for name in (*KILL, "staged")},
         "prepared": (1, "install", "prepared"),
         "switched": (1, "finalize", "stopped"),
         "held": (1, "finalize", "stopped"),  # a survivor already holds an unused permit
         "regular-install": (2, "install", "stopped"),
         "regular-switched": (2, "finalize", "stopped")}
STUCK = os.environ.get("INV_STUCK_SLOT", "node5")


def say(*words):
    print("DEPART", *words, flush=True)


def read(path):
    return json.loads(Path(path).read_bytes())


def journal(cycle):
    return cycle.state / "leaf-rotation-batch.json"


def refused(label, program, *args):
    result = sp.run([sys.executable, str(program), *map(str, args)], stdin=sp.DEVNULL, capture_output=True, timeout=180)
    assert result.returncode and not result.stdout, label + " was accepted"
    kind = re.search(rb"[(]([A-Za-z]+)[)]|([A-Za-z]+): [^\n]*\s*$", result.stderr)
    say("REFUSED", label, "reason", digest(kind[1] or kind[2])[:8] if kind else "none")


PIPED = {"placed", "staged", "held", "regular-install", "regular-switched"}  # the others keep the login file


def flags(cycle):
    return [*getattr(cycle, "departure_options", ()), *getattr(cycle, "departure_login", ())]


def product(cycle, program, *args):
    """After a departure the login goes in by an anonymous pipe in half of the cases, by a file in the rest."""
    args = list(map(str, args))
    if not hasattr(cycle, "departure_login") or os.environ["INV_STUCK"] not in PIPED:
        return checked_json(program, *args)
    at = args.index("--installation-login") + 1
    login, args[at] = Path(args[at]).read_bytes(), "-"
    if program == cycle.pilot:  # a login from a file given as standard input is not one typed by the owner
        with open(cycle.departure_login[1], "rb") as source:
            wrong = sp.run([sys.executable, str(program), *args], stdin=source, capture_output=True, timeout=180)
        assert wrong.returncode and not wrong.stdout, "login from a redirected file was accepted"
    done = sp.run([sys.executable, str(program), *args], input=login, capture_output=True, timeout=180)
    assert done.returncode == 0, "refused " + args[2] + " " + digest(done.stderr)[:8]
    assert login.splitlines()[1] not in done.stdout + done.stderr
    say("PIPED", args[2] if program == cycle.pilot else "fleet-check")
    return json.loads(done.stdout)


def kind_of(text):
    """The type of the last exception and its SQLSTATE. Never its text."""
    import psycopg.errors as known
    name = (re.findall(rb"(?m)^(?:[A-Za-z_]+[.])*([A-Z][A-Za-z]+)(?:: |$)", text) or [b"unknown"])[-1].decode()
    return name + " " + str(getattr(getattr(known, name, None), "sqlstate", None))


def local_login(cycle):
    """After a departure: the three local options, and the login in one more anonymous pipe that only this child gets."""
    if not hasattr(cycle, "departure_login"):
        return [], {}, lambda: None
    get, give = os.pipe()
    departure = read(cycle.departure_options[1] / "approval.json")["authorization"]

    def hand_over():
        os.close(get)
        os.write(give, Path(cycle.departure_login[1]).read_bytes())
        os.close(give)
    return ["--installation-fd", str(get), "--stopped-node", cycle.departure_login[3], "--departure-id", departure], \
        dict(pass_fds=(get,)), hand_over


def variants(cycle):
    """Every wrong local input: another departure, another stopped node, a file, standard input, a missing option."""
    good = ["--stopped-node", cycle.departure_login[3], "--departure-id", read(cycle.departure_options[1] / "approval.json")["authorization"]]
    other = next(iter(cycle.workers))
    yield "other departure", [*good[:3], str(uuid4())], "pipe"
    yield "other node", ["--stopped-node", other, *good[2:]], "pipe"
    yield "a file", good, "file"
    yield "no departure number", good[:2], "pipe"
    yield "wrong login", good, "wrong"


def tried(cycle, program, options, source, talk):
    """One product command with one wrong thing. talk drives its standard input. Returns the exit code and the output."""
    raw = Path(cycle.departure_login[1]).read_bytes()
    if source == "file":
        get = os.open(cycle.departure_login[1], os.O_RDONLY)
    else:
        get, give = os.pipe()
    with sp.Popen([sys.executable, *map(str, program), "--installation-fd", str(get), *options], stdin=sp.PIPE, stdout=sp.PIPE,
                  stderr=sp.PIPE, pass_fds=(get,)) as child:
        os.close(get)
        if source != "file":
            os.write(give, raw if source == "pipe" else raw.replace(b"\n", b"x\n"))
            os.close(give)
        try:
            out = talk(child)
        except BrokenPipeError:
            out = b""
        try:
            more, err = child.communicate(timeout=60)
        except (BrokenPipeError, ValueError):
            more, err = b"", b""
    assert raw.splitlines()[1] not in out + more + err, "the login was shown"
    return child.returncode, out + more


def refuses_roster(cycle, program, batch, action):
    if not hasattr(cycle, "departure_login") or getattr(cycle, "roster_tried", False):
        return
    cycle.roster_tried = True
    silent = lambda child: b""
    for label, options, source in variants(cycle):
        code, out = tried(cycle, [program, "roster", batch, action], options, source, silent)
        assert code and not out, "roster accepted " + label
        say("LOCAL REFUSED roster", label)
    good = next(o for name, o, _ in variants(cycle) if name == "a file")
    for label, one, step in (("other batch", "0" * 64, action), ("other step", batch, "finalize" if action == "install" else "install")):
        code, out = tried(cycle, [program, "roster", one, step], good, "pipe", silent)
        assert code and not out, "roster accepted " + label
        say("LOCAL REFUSED roster", label)


def refuses_measurement(cycle, program, commits, scope):
    if not hasattr(cycle, "departure_login") or getattr(cycle, "measure_tried", False):
        return
    cycle.measure_tried = True
    serve = [program, "serve", "--state", cycle.state, "--batch", cycle.bundle, "--commits", commits]

    def once(doc, *words, change=None):
        def talk(child):
            got = b""
            child.stdin.write(canonical(doc) + b"\n")
            for n, word in enumerate(words):
                if n and change:
                    change()
                child.stdin.write(canonical(word) + b"\n")
                child.stdin.flush()
                line = child.stdout.readline()
                got += b"+" if line else b"-"
            return got
        return talk
    for label, options, source in variants(cycle):
        code, out = tried(cycle, serve, options, source, once(scope, "measure"))
        assert code and out in (b"", b"-"), "measurement accepted " + label
        say("LOCAL REFUSED measurement", label)
    good = next(o for name, o, _ in variants(cycle) if name == "a file")
    for label, doc in (("other batch", dict(scope, batch="0" * 64)), ("the removed node", dict(scope, node=cycle.departure_login[3]))):
        code, out = tried(cycle, serve, good, "pipe", once(doc, "measure"))
        assert code and out in (b"", b"-"), "measurement accepted " + label
        say("LOCAL REFUSED measurement", label)
    # Something changes between two samples: another publisher starts, and then the journal itself differs.
    lock, kept = cycle.state / "leaf-rotation.lock", journal(cycle).read_bytes()
    code, out = tried(cycle, serve, good, "pipe", once(scope, "measure", "final", change=lambda: lock.touch(mode=0o600)))
    lock.unlink()
    assert code and out == b"+-", "a second publisher was not seen"
    say("LOCAL REFUSED measurement after another publisher started")
    moved = canonical(dict(json.loads(kept), phase="finalized"))
    try:
        code, out = tried(cycle, serve, good, "pipe", once(scope, "measure", "final", change=lambda: journal(cycle).write_bytes(moved)))
    finally:
        journal(cycle).write_bytes(kept)
    assert code and out == b"+-", "a changed journal was not seen"
    say("LOCAL REFUSED measurement after the journal changed")


def roster(cycle, action, gone=None):
    """What the relay gate asks before every stop permit: the product's own list from the ledger."""
    from node_transition_approval import TRUST
    import node_offline_renewal as regular
    job = TRUST / "issuance/exchange" / str(uuid4())
    papers = {name: (cycle.output / (name + ".json")).read_bytes() for name in ("request", "approval", "response")}
    batch = (cycle.bundle / "batch.json").read_bytes()
    job.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    if not any((p / "response.json").exists() and (p / "response.json").read_bytes() == papers["response"]
               for p in job.parent.iterdir()):
        job.mkdir(mode=0o700)
        for name, raw in papers.items():
            (job / (name + ".json")).write_bytes(raw)
            (job / (name + ".json")).chmod(0o600)
    assert digest(regular.canonical([regular.PURPOSE, digest(papers["request"]), digest(papers["response"])]))[:32] \
        == json.loads(batch)["batchId"]
    for name, value in (("renewal-package", cycle.pilot.parents[1]), ("layout-state", cycle.state)):
        path = TRUST / name
        if not path.exists():
            path.write_text(str(value))
            path.chmod(0o600)
    refuses_roster(cycle, Path(__file__).resolve().parents[1] / "tools/renewal_endpoint.py", digest(batch), action)
    more, extra, hand_over = local_login(cycle)
    with sp.Popen([sys.executable, str(Path(__file__).resolve().parents[1] / "tools/renewal_endpoint.py"), "roster",
                   digest(batch), action, *more], stdin=sp.DEVNULL, stdout=sp.PIPE, stderr=sp.PIPE, **extra) as child:
        hand_over()
        out, err = child.communicate(timeout=90)
    if child.returncode:
        if gone:
            say("ROSTER REFUSED", *[w for w in err.decode(errors="replace").split()[:2] if w.isidentifier()])
        return None
    doc = json.loads(out)
    assert doc["active"] == sorted(cycle.workers) and set(doc["closed"]) >= ({gone} if gone else set())
    say("ROSTER", action, "active", len(doc["active"]), "closed", len(doc["closed"]))
    return doc


def check_fleet(cycle):
    """A new whole-fleet check. Ten minutes of waiting always outlive the previous one."""
    nonce = secrets.token_hex(32)
    folder = cycle.output / ("inspection-" + nonce[:8])
    for node, root in cycle.workers.items():
        publish_json(folder / (node + ".json"), checked_json(
            cycle.worker, "inspect-install", "--worker-root", root, "--bundle", cycle.bundle / "nodes" / node,
            "--nonce", nonce))
    doc = product(cycle, cycle.pilot.with_name("node_fleet_preflight.py"), "--state", cycle.state, "--bundle", cycle.bundle,
                       "--proofs", folder, "--nonce", nonce, *flags(cycle))
    (cycle.output / "fleet-checked.json").unlink(missing_ok=True)
    publish_json(cycle.output / "fleet-checked.json", doc)


def permit(cycle, node):
    doc = product(cycle, cycle.pilot.with_name("node_fleet_preflight.py"), "--state", cycle.state, "--bundle", cycle.bundle,
                       "--checked", cycle.output / "fleet-checked.json", "--node", node, *flags(cycle))
    path = cycle.output / "checks" / (node + "-" + secrets.token_hex(4) + ".json")
    publish_json(path, doc)
    return path


def quarantine(r, node):
    """The product's own single-operator path: proposal, protective decision, then the quarantine."""
    db = Database(r.runtime, recovery_epoch=r.epoch)
    actor = Principal(r.tenant, r.jwt.subject("requester"))
    ops, approvals = Containment(db), ControlApprovals(db)
    with psycopg.connect(r.owner) as conn:
        auth.tenant_scope(conn, r.tenant)
        version, pin = conn.execute("SELECT version,certificate_sha256 FROM inv.node_channels WHERE tenant_id=%s AND node_id=%s",
                                    (r.tenant, node)).fetchone()
    body = dict(expectedVersion=ops.get(actor, node)["version"], reasonCode="incident", quarantine=dict(
        mode="quarantine-before-revoke", stoppedInterval="after-container-stop-without-floor",
        certificate=pin, channelVersion=version))
    ref = approvals.propose(actor, dict(body, operation="quarantine", nodeId=node), str(uuid4()))
    # Isolating a node is protective: one decision of the operator in the ordinary login, without a wait or a code.
    decided = approvals.decide(actor, ref["approvalId"], dict(
        decision="protective", contentDigest=ref["contentDigest"]), str(uuid4()))
    assert decided["status"] == "approved"
    result = ops.change(actor, "quarantine", dict(body, approvalId=ref["approvalId"]), str(uuid4()), node)
    assert result["control"]["nodeStatus"] == "quarantined"
    return result["quarantineReceipt"]["receiptId"]


def counts(r):
    with psycopg.connect(r.owner) as db:
        auth.tenant_scope(db, r.tenant)
        return tuple(db.execute("SELECT count(*) FROM inv." + name + " WHERE tenant=%s", (r.tenant,)).fetchone()[0]
                     for name in ("renewal_departures", "renewal_departure_closures"))


def depart(linux, cycle, node, phase, attempt=None):
    """Isolate and revoke the stopped member, then take it out of the unfinished renewal."""
    r = linux.r
    began = time.monotonic()
    cid = linux.live[STUCK][0]
    sp.run(["docker", "stop", cid], check=True, capture_output=True)
    assert not inspect(cid)["State"]["Running"] and read(journal(cycle))["phase"] == phase
    receipt = quarantine(r, node)
    say("QUARANTINED", phase)
    if attempt is not None:
        assert attempt.status()["phase"] == "restarting" and attempt.handoff() == "isolated"
        say("STOP_RECORD_ISOLATED")
    assert cycle.cp("revoke-node-certificate", "--node-id", node, "--reason", "cessation-of-operation")["channel"] == "revoked"
    del cycle.workers[node]
    registry = r.tmp / "revoked"
    rows = read(registry)
    for name in ("previous-node-cert.pem", "node-cert.pem"):
        leaf = x509.load_pem_x509_certificate((cycle.bundle / "nodes" / node / name).read_bytes())
        rows.append(dict(certificateSHA256=leaf.fingerprint(hashes.SHA256()).hex(), serialNumber=str(leaf.serial_number),
                         reason="cessation-of-operation", revokedAt=datetime.now(timezone.utc).isoformat()))
    r.put(registry, canonical(rows))
    folder = cycle.output / "commits"
    folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    options = ["--departure", folder, "--revocations", registry]
    login = r.tmp / "one-off"
    access = conninfo_to_dict(r.owner)
    r.put(login, (access["user"] + "\n" + access["password"] + "\n").encode())
    login.chmod(0o600)
    extra = ["--installation-login", login, "--stopped-node", node]
    base = ["--state", cycle.state, "authorize-renewal-departure", "--bundle", cycle.bundle, *options]
    inspect_args = ["--inspect", "--requester", r.person]
    before, held = journal(cycle).read_bytes(), counts(r)
    refused("first form " + phase, cycle.pilot, *base, *inspect_args)
    if os.environ["INV_EXPECT"] == "refused":
        refused("second form " + phase, cycle.pilot, *base, *extra, *inspect_args)
        if phase == "prepared":
            refused("commit without departure", cycle.pilot, "--state", cycle.state, "commit-leaf-rotation-batch",
                    "--bundle", cycle.bundle, "--output", cycle.output / "other")
        elif phase == "switched":
            pass  # closing without a departure is refused later, with the receipts of the four
        else:
            refused("new fleet check without departure", cycle.pilot.with_name("node_fleet_preflight.py"),
                    "--state", cycle.state, "--bundle", cycle.bundle, "--checked", cycle.output / "fleet-checked.json",
                    "--node", next(iter(cycle.workers)))
            refused("commit without departure", cycle.pilot, "--state", cycle.state, "commit-leaf-rotation-batch",
                    "--bundle", cycle.bundle, "--output", cycle.output / "other")
        assert journal(cycle).read_bytes() == before and counts(r) == held == (0, 0)
        login.unlink()
        say("NOT_AVAILABLE", phase)
        return None
    action = "finalize" if phase == "switched" else "install"
    assert roster(cycle, action) is None, "an unapproved departure passed the roster"
    command_args = ["authorize-renewal-departure", "--bundle", cycle.bundle, *options, *extra]
    doc = cycle.cp(*command_args, *inspect_args)
    raw = canonical(doc)
    staged = node in read(journal(cycle))["stagedNodeIds"]
    assert doc["removedNodeId"] == node and len(doc["remaining"]) == 4
    assert doc["purpose"].split("/")[1] == ("renewal-revoked-switched" if phase == "switched" else "renewal-revoked-install")
    r.put(folder / "approval.json", raw)
    with psycopg.connect(r.owner) as db:
        auth.tenant_scope(db, r.tenant)
        ref, = db.execute("SELECT request_id FROM inv.register_single_document(%s,%s,%s,%s)",
                          (r.tenant, "node-departure", doc["authorization"], raw)).fetchone()
        db.commit()
        auth.tenant_scope(db, r.tenant)
        wait, total = db.execute("""SELECT extract(epoch FROM not_before-clock_timestamp()),extract(epoch FROM not_before-created_at)
            FROM inv.single_requests WHERE tenant_id=%s AND request_id=%s""", (r.tenant, ref)).fetchone()
        db.commit()
        assert total == 600 and 0 < wait <= 600
        refused("before the approval wait", cycle.pilot, "--state", cycle.state, *command_args, "--check")
        time.sleep(float(wait) + 0.3)
        auth.approve_single(db, r.tenant, ref)
    say("REAL_WAIT_SECONDS", int(total))
    plan = cycle.cp(*command_args, "--check")
    assert plan["confirm"] == digest(raw) and counts(r) == (0, 0)
    for _ in range(2):  # the same approval again must change nothing
        assert cycle.cp(*command_args, "--apply", "--confirm", plan["confirm"])["applied"]
        assert counts(r) == (1, 0) and journal(cycle).read_bytes() == before
    cycle.departure_options, cycle.departure_login = options, extra
    if cycle.bundle.name != "round-1":  # the gate asks for it from the second renewal on
        assert roster(cycle, action, node), "the roster refused the applied departure"
    say("APPLIED", phase, "staged" if staged else "unstaged", "seconds", int(time.monotonic() - began))
    return receipt


def crash(cycle, req, node, action, point, *args):
    """Kill the worker at the exact point. From the second renewal on, a stop permit comes first."""
    root, bundle = cycle.workers[node], cycle.bundle / "nodes" / node
    argv = [action, "--worker-root", root, "--bundle", bundle, *args]
    if not (root / "first-fixed-finalized.json").exists():
        command(cycle.worker, argv, case=KILL[point], output=cycle.output)
        return None
    attempt = provision_scope(cycle, req, node, action)
    client = NodeTLSClient(ca_file=cycle.state / "ca.pem", certificate_file=cycle.state / "control-cert.pem",
                           key_file=cycle.state / "control-key.pem")
    assert attempt.publish(lambda *_: None, client=client, seconds=90) == "restarting"
    folder = cycle.output / "relay" / str(attempt.key[0])
    folder.mkdir(mode=0o700, parents=True)
    signer = load_pem_private_key((cycle.state / "control-key.pem").read_bytes(), None)
    prior = bundle / ("previous-node-cert.pem" if action == "install" else "node-cert.pem")
    with ThreadPoolExecutor(max_workers=1) as pool:
        task = pool.submit(command, cycle.worker, [*argv, "--renewal-attempt", attempt.key[0], "--renewal-batch",
                           cycle.bundle / "batch.json", "--stop-exchange", folder], case=KILL[point], output=cycle.output)
        until = time.monotonic() + 80
        while not (found := list(folder.glob("*.request.json"))):
            assert not task.done() and time.monotonic() < until, "no stop request"
            time.sleep(0.05)
        reply = issue(attempt, read_message(found[0]), prior.read_bytes(), signer)
        publish(folder / (reply["body"]["nonce"] + ".reply.json"), reply)
        task.result()
    return attempt


def renew(linux, doc, req, csrs, secret, normal, number, stop=None):
    """One whole renewal. Returns the cycle, or None when the departure is not available."""
    from first_founding_real import authorize, split
    import node_first_release_cli as cli

    r, ids = linux.r, linux.ids
    cycle = RegularCycle(pilot=normal / "tools/lan_pilot.py", worker=normal / "deploy/lan/worker_leaf_rotation.py",
                         state=linux.state, worker_roots={n: linux.workers[s] for s, n in ids.items() if n in csrs},
                         output=r.tmp / f"output-{number}", bundle=r.tmp / f"round-{number}")
    cycle.previous_bundle = r.tmp / f"round-{number - 1}"
    split(linux, cycle, csrs, number, secret)
    batch = read(cycle.bundle / "batch.json")
    start, end = (datetime.fromisoformat(batch[k].replace("Z", "+00:00")).timestamp() for k in ("createdAt", "overlapExpiresAt"))
    stuck = ids[STUCK]
    action, point = stop or (None, None)
    order = sorted(cycle.workers, key=lambda n: (n != ids["node1"], n != stuck, n))
    receipt = None
    if point == "prepared":  # the import alone already commits the fleet to this batch
        receipt = depart(linux, cycle, stuck, "prepared")
        if receipt is None:
            return None
        order.remove(stuck)
    check_fleet(cycle)
    if number > 1:  # nobody left in this renewal yet: the ordinary call with the stored login, as the gate makes it
        assert roster(cycle, "install"), "the ordinary roster was refused"

    def stage(node, value):
        path = cycle.output / "installed" / (node + ".json")
        publish_json(path, value)
        product(cycle, cycle.pilot, "--state", cycle.state, "stage-leaf-rotation-batch", "--bundle", cycle.bundle, "--node-receipt", path, *flags(cycle))

    for node in order:
        hit = node == stuck and action == "install"
        grant = permit(cycle, node)
        common = ["--fleet-check", grant]
        attempt = None
        if hit and point != "staged":
            attempt = crash(cycle, req, node, "install", point, *common)
            say("KILLED install", point, "running", inspect(linux.live[STUCK][0])["State"]["Running"])
        else:
            root, bundle = cycle.workers[node], cycle.bundle / "nodes" / node
            publication(cycle, req, node, "install", lambda *extra: checked_json(
                cycle.worker, "install", "--worker-root", root, "--bundle", bundle, *common, *extra),
                lambda value: stage(node, value))
        if hit:
            receipt = depart(linux, cycle, node, "staging", attempt)
            if receipt is None:
                return None
            check_fleet(cycle)
            refused("stage without the departure", cycle.pilot, "--state", cycle.state, "stage-leaf-rotation-batch",
                    "--bundle", cycle.bundle, "--node-receipt", cycle.output / "installed" / (ids["node1"] + ".json"))
    commits = cycle.output / "commits"
    retain_control_certificate(cycle.state, r.tmp / "retired-control")
    product(cycle, cycle.pilot, "--state", cycle.state, "commit-leaf-rotation-batch", "--bundle", cycle.bundle, "--output", commits, *flags(cycle))
    assert read(journal(cycle))["phase"] == "switched"
    say("SWITCHED", number, "minutes", round((time.time() - start) / 60, 1))
    if number > 1 and not hasattr(cycle, "departure_login"):
        assert roster(cycle, "finalize"), "the ordinary roster was refused"
    issuing = cli.issue

    def first_permit(node):
        def call(args):
            args.isolated_receipt = receipt
            return issuing(args)
        cli.issue = call
        try:
            return authorize(linux, doc, cycle, node, commits)
        finally:
            cli.issue = issuing

    settled = []
    for node in [n for n in order if n in cycle.workers]:
        root, bundle = cycle.workers[node], cycle.bundle / "nodes" / node
        more = ["--commit-receipt", commits / (node + ".json"), *(first_permit(node) if number == 1 else [])]
        if node == stuck and action == "finalize":
            if os.environ["INV_STUCK"] == "held":
                first_permit(order[-1])
                (r.tmp / ("permit-" + order[-1])).rename(r.tmp / ("held-" + order[-1]))
                say("PERMIT_HELD")
            attempt = crash(cycle, req, node, "finalize", point, *more)
            say("KILLED finalize", point)
            receipt = depart(linux, cycle, node, "switched", attempt)
            if receipt is None:
                return None
            continue
        publication(cycle, req, node, "finalize", lambda *extra: checked_json(
            cycle.worker, "finalize", "--worker-root", root, "--bundle", bundle, *more, *extra), lambda value: value)
        path = cycle.output / "settled" / (node + ".json")
        publish_json(path, checked_json(cycle.worker, "attest-finalized", "--worker-root", root, "--bundle", bundle))
        settled.extend(["--finalized-receipt", path])
    if stop:
        refused("retire without the departure", cycle.pilot, "--state", cycle.state, "retire-leaf-rotation-batch",
                "--bundle", cycle.bundle, *settled)
    for _ in range(2):
        product(cycle, cycle.pilot, "--state", cycle.state, "retire-leaf-rotation-batch", "--bundle", cycle.bundle, *settled, *flags(cycle))
    assert read(journal(cycle))["phase"] == "finalized" and time.time() < end
    with psycopg.connect(r.owner) as db:
        seen, = db.execute("SELECT count(DISTINCT node_id) FROM sv_transition.closed_node_steps WHERE operation=%s AND channel_version=%s",
                           (doc["operation"], number + 1)).fetchone()
    assert seen == len(cycle.workers)
    say("RETIRED", number, "nodes", seen, "minutes", round((time.time() - start) / 60, 1),
        "overlap minutes left", round((end - time.time()) / 60, 1))
    if stop:
        assert counts(r) == (1, 1)
        (r.tmp / "one-off").unlink()
    return cycle


def comes_back(linux, cycle, node):
    """The removed machine is switched on again. The server must not take it back."""
    r = linux.r
    db = Database(r.runtime, recovery_epoch=r.epoch)
    watch = NodeObservation(db, NodeTLSClient(ca_file=cycle.state / "ca.pem", certificate_file=cycle.state / "control-cert.pem",
                                              key_file=cycle.state / "control-key.pem"))

    def row():
        with psycopg.connect(r.owner) as conn:
            auth.tenant_scope(conn, r.tenant)
            return conn.execute("""SELECT n.status,c.enabled,c.version,c.certificate_sha256 FROM inv.nodes n
                JOIN inv.node_channels c USING(tenant_id,node_id) WHERE n.tenant_id=%s AND n.node_id=%s""",
                                (r.tenant, node)).fetchone()
    before = row()
    assert before[:2] == ("quarantined", False)
    watch.poll(NodePrincipal(r.tenant, next(iter(cycle.workers))))  # the same call works for a member that stayed
    cid = linux.live[STUCK][0]
    sp.run(["docker", "start", cid], check=True, capture_output=True)
    time.sleep(5)
    running = inspect(cid)["State"]["Running"]
    try:
        watch.poll(NodePrincipal(r.tenant, node))
    except DomainError as exc:
        say("RETURNED_REFUSED", exc.code, exc.status, "running", running)
    else:
        raise AssertionError("removed node accepted")
    assert row() == before
    sp.run(["docker", "stop", cid], check=True, capture_output=True)


def run(linux, doc, csrs, secret, normal):
    r = linux.r
    number, action, point = CASES[os.environ["INV_STUCK"]]
    req = dict(command="five-rerenew", scenario="founding", tenant=r.tenant, epoch=r.epoch, database=dict(dsn=r.owner))
    if number == 2:
        renew(linux, doc, dict(req, command="five-renew"), csrs, secret, normal, 1)
    cycle = renew(linux, doc, req if number == 2 else dict(req, command="five-renew"), csrs, secret, normal, number, (action, point))
    if cycle is None:
        assert os.environ["INV_EXPECT"] == "refused"
        say("DONE refused", os.environ["INV_STUCK"])
        return
    assert os.environ["INV_EXPECT"] == "done"
    node = linux.ids[STUCK]
    comes_back(linux, cycle, node)
    del csrs[node]
    renew(linux, doc, req, csrs, secret, normal, number + 1)
    say("DONE", os.environ["INV_STUCK"])
