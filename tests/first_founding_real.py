"""Disposable, real /inv-node, normal package, real PostgreSQL. No generated worker receipts."""

import json
import os
import sys
import secrets
import subprocess
import tarfile
from contextlib import contextmanager
from pathlib import Path
from types import SimpleNamespace

import psycopg
from cryptography.hazmat.primitives import serialization as ser
from node_transition_approval import TRUST, digest
from node_founding_approval import canonical
from five_fleet_regular_cycle import RegularCycle, checked_json, publish_json, retain_control_certificate
from five_fleet_stop import publication, stop_login
from package_normal_renewal import package
import node_fixed_backup as backup
import node_first_release_cli as cli


def archives(linux, doc):
    import tempfile
    import node_founding_backup as b
    import node_founding_backup_relay as relay
    from unittest.mock import patch

    r = linux.r
    path = r.tmp / "sealed"
    path.mkdir(mode=0o700)
    identity = r.tmp / "custody/age.key"
    identity.parent.mkdir(mode=0o700)
    records = {}
    with patch.dict(os.environ, PGSERVICEFILE=str(r.tmp / "service.conf")):
        target = b.recipient(identity, create=True)
        for slot, node in linux.ids.items():
            opts = dict(slot=slot, workerRoot=str(linux.workers[slot]), service="trial", recipient=target)
            for role in (["db"] if slot == "node3" else []) + ["config", "state"]:
                name = b.DB if role == "db" else node + "-" + role + ".tar"
                with tempfile.TemporaryFile() as spool:
                    b.produce(opts, doc, canonical(doc), slot, role, spool)
                    spool.seek(0)
                    records[name] = b.receive(path, name, spool)
                    if role != "db":
                        spool.seek(0)
                        with tempfile.TemporaryFile() as stream:
                            subprocess.run([b.AGE, "-d", "-i", str(identity)], stdin=spool, stdout=stream,
                                           env=b.ENV, check=True, timeout=30)
                            stream.seek(0)
                            binding = json.loads((linux.workers[slot]/"fixed-host.json").read_bytes())
                            with tarfile.open(fileobj=stream) as tar:
                                targets = [(role, ".sv-founding-id")]
                                if role == "state":
                                    targets.append(("journal", "journal/.sv-founding-id"))
                                for key, member in targets:
                                    item = tar.getmember(member)
                                    assert item.isfile() and (item.uid,item.gid,item.mode,item.size)==(0,0,0o400,32)
                                    assert digest(tar.extractfile(item).read()) == binding[key+"Object"]["markerSha256"]
    assert len(records) == 11
    expires = doc["expires"]
    data = b.draft(path, identity, doc, records, expires)
    pin = (TRUST / "operator.spki-sha256").read_text().strip()
    signature = relay.sign(data, doc, r.operator, pin, expires)
    (TRUST/"first-release-inventories").mkdir(mode=0o700,exist_ok=True)
    assert b.finish(path, identity, doc, signature) == digest(data)
    print("BACKUP_11_OK MARKERS_15_OK", flush=True)


@contextmanager
def relay_signing(r):
    import contextlib, io, time
    from concurrent.futures import ThreadPoolExecutor
    from unittest.mock import patch
    import first_release_relay as relay
    import node_first_release_signing as signing
    import node_bootstrap_windows as pc5
    import node_writer_evidence as writer
    from node_transition_approval import secure

    home = r.tmp / "signer"
    home.mkdir(mode=0o700, exist_ok=True)
    r.put(home / "relay.json", canonical({"hosts": {"node4": {}}}))
    secret = secrets.token_hex(32)
    key = home / writer.OPERATOR
    r.put(
        key / "operator.pk8",
        r.operator.private_bytes(
            ser.Encoding.PEM, ser.PrivateFormat.PKCS8, ser.BestAvailableEncryption(secret.encode())
        ),
    )
    for part in ("operator.pub", "operator.spki-sha256"):
        r.put(key / part, (TRUST / part).read_bytes())

    def local(path, owner_only=False):
        assert path.is_relative_to(home)
        return secure(path)

    original = cli.publish

    def publish(path, data):
        original(path, data)
        if path.name != "request.json":
            return
        expected = digest(data)
        folder = home / ("first-" + expected)
        with ThreadPoolExecutor(max_workers=1) as pool:
            future = pool.submit(relay.transfer, home, expected)
            for _ in range(100):
                if future.done():
                    future.result()
                if (folder / "request.json").exists() and (folder / "request.json").read_bytes() == data:
                    break
                time.sleep(0.05)
            with contextlib.redirect_stdout(io.StringIO()):
                signing.sign(folder, expected)
            future.result(timeout=20)
            print("FIRST_RELAY_SEALED", flush=True)

    # Exercise both endpoint subprocesses. Only cross-host SSH, NTFS ACLs and human prompts are substituted.
    with (
        patch.object(cli, "publish", publish),
        patch.object(relay, "protected", local),
        patch.object(pc5, "TRUST", home),
        patch.object(pc5, "secure", local),
        patch.object(writer, "password", lambda: secret.encode()),
        patch("builtins.input", return_value="SIGN"),
        patch.object(relay, "ssh", lambda site: [sys.executable, "endpoint"]),
        patch.object(relay, "ENTRY", str(Path(relay.__file__).resolve())),
    ):
        with contextlib.redirect_stderr(io.StringIO()):
            yield relay.EXCHANGE


def authorize(linux, doc, cycle, node, commits):
    r = linux.r
    layout = linux.configs[next(s for s, n in linux.ids.items() if n == node)] / "transition-layout"
    name = cycle.worker.with_name("node_first_release_cli.py")

    # Local pipes replace the cross-machine SSH transport only. Use the packaged
    # CP process and the real durable issuer, including its final locked sample.
    @contextmanager
    def pipes(args, scope):
        from install_departure import local_login, refuses_measurement
        if os.getenv("INV_WINDOW") and hasattr(cycle, "departure_login") and not hasattr(cycle, "window_measured"):
            from window_times import measure_all
            cycle.window_measured = True
            measure_all(linux, cycle, commits, scope)
        refuses_measurement(cycle, name, commits, scope)
        command, extra, kept = local_login(cycle)
        with subprocess.Popen(
            [sys.executable, str(name), "serve", "--state", cycle.state, "--batch", cycle.bundle, "--commits", commits, *command]
            if command else [
                sys.executable,
                "-c",
                "import sys;sys.path.insert(0,sys.argv.pop(1));import node_first_release_cli as c;"
                "from types import SimpleNamespace as S;from pathlib import Path as P;"
                "c.serve(S(state=P(sys.argv[1]),batch=P(sys.argv[2]),commits=P(sys.argv[3])))",
                str(name.parent),
                cycle.state,
                cycle.bundle,
                commits,
            ],
            **extra,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
        ) as proc:
            try:
                kept()
                cli.send_frame(proc.stdin, scope)

                def sample(action="measure"):
                    cli.send_frame(proc.stdin, action)
                    return cli.read_frame(proc.stdout)

                yield sample
                cli.send_frame(proc.stdin, "close")
                assert proc.wait(timeout=5) == 0
            finally:
                proc.stdin.close()
                if proc.poll() is None:
                    proc.terminate()
                import re

                trouble = proc.stderr.read()
                if trouble:
                    from install_departure import kind_of
                    print("measure error", kind_of(trouble), flush=True)
                for filename, line in re.findall(
                    rb'File ".*?/([a-z_]+.py)", line ([0-9]+)', trouble
                ):
                    print("measure frame", filename, line, flush=True)

    original = cli.observer
    cli.observer = pipes
    output = r.tmp / ("permit-" + node)
    try:
        with relay_signing(r) as exchange:
            cli.issue(
                SimpleNamespace(
                    confirm=backup.CONFIRM,
                    layout=layout / "layout.json",
                    layout_signature=layout / "layout.sig",
                    inventory=r.tmp / "sealed/backup.json",
                    inventory_signature=r.tmp / "sealed/backup.sig",
                    backup_directory=r.tmp / "sealed",
                    age_identity=r.tmp / "custody/age.key",
                    sign_exchange=exchange,
                    operator_key_password_file=None,
                    operation=doc["operation"],
                    node=node,
                    batch_digest=digest((cycle.bundle / "batch.json").read_bytes()),
                    output_root=output,
                )
            )
    finally:
        cli.observer = original
    (permit,) = output.glob("*/permit.json")
    return [
        "--first-operation",
        doc["operation"],
        "--first-batch-manifest",
        cycle.bundle / "batch.json",
        "--first-release",
        permit,
        "--first-release-signature",
        permit.with_suffix(".sig"),
    ]


def split(linux, cycle, csrs, number, secret):
    from unittest.mock import patch
    import importlib.util
    import node_renewal_exchange as exchange
    import node_offline_renewal as renewal

    r = linux.r
    spec = importlib.util.spec_from_file_location("real_pilot", cycle.pilot)
    pilot = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = pilot
    spec.loader.exec_module(pilot)
    state = pilot.load(cycle.state)
    active = sorted(pilot.active_configured_nodes(state), key=lambda n: n["nodeId"])
    args = SimpleNamespace(
        state=cycle.state,
        ca_chain=cycle.state / "ca.pem",
        revocations=r.tmp / "revoked",
        safety_window_hours=48,
        # a trial of a stopped member may renew once more, which is allowed only in the last 48 hours
        leaf_valid_seconds=171000 if number == 1 or os.getenv("INV_STUCK") else 258900,
        overlap_seconds=14400 if number == 1 else 21600,
    )
    with psycopg.connect(state["adminDSN"]) as locked:
        ca, expected = exchange.capture(pilot, args, state, active, csrs, locked)
    loc = TRUST / "issuance" / "regular" / r.tenant
    loc.mkdir(mode=0o700, parents=True, exist_ok=True)
    r.put(loc / "ca.pem", ca)
    r.put(loc / "current.sha256", renewal.inventory(expected).encode())
    key = r.tmp / "owner-renew.key"
    if number == 1:
        r.put(
            key,
            r.bootstrap.private_bytes(
                ser.Encoding.PEM, ser.PrivateFormat.PKCS8, ser.BestAvailableEncryption(secret)
            ),
        )
    cycle.output.mkdir(parents=True, mode=0o700, exist_ok=True)
    request = cycle.output / "request.json"

    def inputs():
        from copy import copy
        sample = copy(cycle)
        sample.output = cycle.output / secrets.token_hex(8)
        folder, nonce = sample.floors()
        return [
            "--request",
            request,
            "--ca-chain",
            args.ca_chain,
            "--revocations",
            args.revocations,
            "--peer-floor-observations",
            folder,
            "--peer-floor-nonce",
            nonce,
            "--safety-window-hours",
            args.safety_window_hours,
            "--overlap-seconds",
            args.overlap_seconds,
            "--leaf-valid-seconds",
            args.leaf_valid_seconds,
            *[v for file in csrs.values() for v in ("--csr", file)],
        ]

    if os.getenv("INV_STUCK"):      # the product accepts a request only when this is at most the safety window
        from datetime import datetime, timezone
        until = min(pilot.x509.load_pem_x509_certificate(pilot.node_certificate_path(cycle.state, state, n).read_bytes()).not_valid_after_utc for n in active)
        print("DEPART RENEWAL", number, "hours left", round((until - datetime.now(timezone.utc)).total_seconds() / 3600, 1),
              "safety window", args.safety_window_hours, flush=True)
    cycle.cp("request-leaf-renewal", *inputs())
    raw = request.read_bytes()
    if os.getenv("INV_FOUR_RELAY") == "1" and number == 2:
        # Synthetic CP fixture only. Shorten before any confirmation or issuance;
        # the normal validators, DB, stop TTL and clocks are unchanged.
        from datetime import timedelta
        body = renewal.parse(raw)["request"]
        body["expires"] = renewal.stamp(renewal.utc(body["created"])+timedelta(minutes=5))
        body["serials"] = renewal.serials(body)
        key_cp = ser.load_pem_private_key((cycle.state/"control-key.pem").read_bytes(), None)
        raw = renewal.canonical(dict(request=body, source=renewal.sign(renewal.SOURCE, body, key_cp)))
        r.put(cycle.state/("renewal-"+body["operation"]+".request"), raw)
        r.put(request, raw)
        r.mark("FOUR_SYNTHETIC_FIVE_MINUTE_REQUEST")
    import io, contextlib
    r.mark("renewal request and confirmation wait start")
    with (
        contextlib.redirect_stdout(io.StringIO()),
        patch.object(sys, "stdin", SimpleNamespace(isatty=lambda: True)),
        patch("getpass.getpass", return_value=secret.decode()),
        patch("builtins.input", return_value=digest(raw)),
    ):
        proof = renewal.confirm(TRUST, raw, key)
    r.mark("renewal confirmed after real 60 seconds")
    with contextlib.redirect_stdout(io.StringIO()),patch("getpass.getpass",return_value=secret.decode()),patch.object(sys,"stdin",SimpleNamespace(isatty=lambda:True)):
        answer = renewal.authorize(TRUST, raw, proof, r.tmp / "ca.key")
    r.mark("renewal issued")
    response = cycle.output / "response.json"
    approval = cycle.output / "approval.json"
    r.put(response, answer)
    r.put(approval, proof)
    assert json.loads(raw)["request"]["overlapSeconds"] == args.overlap_seconds
    if number == 2:
        journal = cycle.state / "leaf-rotation-batch.json"
        before = journal.read_bytes() if journal.exists() else None
        assert not cycle.bundle.exists()
        wrong = inputs()
        wrong[wrong.index("--overlap-seconds") + 1] = 14400
        attempt = subprocess.run(
            [sys.executable, cycle.pilot, "--state", cycle.state, "import-leaf-renewal",
             *map(str, wrong), "--approval", approval, "--response", response, "--output", cycle.bundle],
            stdin=subprocess.DEVNULL, capture_output=True, timeout=180,
        )
        assert attempt.returncode == 1 and not attempt.stdout
        assert b"LAN import-leaf-renewal failed (ValueError)" in attempt.stderr
        assert (journal.read_bytes() if journal.exists() else None) == before
        assert not cycle.bundle.exists()
        print("OVERLAP_14400_REJECTED_NO_CHANGE", flush=True)
    for retry in range(2):
        cycle.cp(
            "import-leaf-renewal",
            *inputs(),
            "--approval",
            approval,
            "--response",
            response,
            "--output",
            cycle.bundle,
        )
        if not retry:
            first = (cycle.bundle / "batch.json").read_bytes()
        assert first == (cycle.bundle / "batch.json").read_bytes()
    from node_overlap_authorization import utc
    manifest = json.loads(first)
    assert (utc(manifest["overlapExpiresAt"]) - utc(manifest["createdAt"])).total_seconds() == args.overlap_seconds
    print("OVERLAP_SECONDS_OK", number, args.overlap_seconds, flush=True)
    r.mark(cycle.bundle.name + " split import and retry")


def run(linux, doc):
    r, home = linux.r, linux.r.tmp
    assert linux.initial and len(linux.ids) == 5
    package(Path("baseline").resolve(), home / "regular.tar")
    normal = home / "normal"
    with tarfile.open(home / "regular.tar") as tar:
        tar.extractall(normal, filter="data")
    handover = getattr(r, "handover", None)
    if handover:
        stop_dsn = handover.stop_login("create")
        handover.stop_login("check")
    old = os.umask(0o077)
    try:
        archives(linux, doc)
    finally:
        os.umask(old)
    r.mark("encrypted recovery set")
    if handover:
        handover.restart()
    secret = secrets.token_hex(32).encode()
    r.put(home / "ca.pw", secret)
    r.put(
        home / "ca.key",
        linux.issuer[0].private_bytes(
            ser.Encoding.PEM, ser.PrivateFormat.PKCS8, ser.BestAvailableEncryption(secret)
        ),
    )
    r.put(home / "revoked", b"[]")
    csrs = {}
    for slot, node in linux.ids.items():
        csrs[node] = home / (slot + ".csr")
        r.put(csrs[node], linux.csrs[slot])
    if not handover:
        _, stop_dsn = stop_login(linux.state, r.owner)
    if os.getenv("INV_STUCK"):
        from install_departure import run as stuck
        return stuck(linux, doc, csrs, secret, normal)
    labels = ["five-renew"] if handover else ["five-renew", "five-rerenew"]
    for number, label in enumerate(labels, 1):
        cycle = RegularCycle(
            pilot=normal / "tools/lan_pilot.py",
            worker=normal / "deploy/lan/worker_leaf_rotation.py",
            state=linux.state,
            worker_roots={n: linux.workers[s] for s, n in linux.ids.items() if n in csrs},
            output=home / ("output-" + label),
            bundle=home / label,
        )
        req = dict(
            command=label, scenario="founding", tenant=r.tenant, epoch=r.epoch, database=dict(dsn=linux.dsn.read_text().strip() if handover else r.owner)
        )
        split(linux, cycle, csrs, number, secret)
        r.mark(label + " prepared")
        if os.getenv("INV_FOUR_RELAY") == "1" and number == 2:
            from four_live import journey
            linux.operation = doc["operation"]
            journey(linux, cycle, req)
            break
        cycle.preflight()
        for node, root in cycle.workers.items():
            print("INSTALL_SLOT", number, next(k for k,v in linux.ids.items() if v == node), flush=True)
            permit = cycle.install_check(node)

            if number == 1 and node == linux.ids["node5"]:
                from fixed_renewal_interruptions import command, inspect
                common = ["--worker-root",root,"--bundle",cycle.bundle/"nodes"/node]
                command(cycle.worker, ["install",*common,"--fleet-check",permit], case="stopped", output=cycle.output)
                cid=linux.live["node5"][0]
                assert not inspect(cid)["State"]["Running"]
                command(cycle.worker, ["rollback",*common], reject=True)
                assert not inspect(cid)["State"]["Running"]
                command(cycle.worker, ["resume-publication",*common])
                assert inspect(cid)["State"]["Running"]
                r.mark("PC5 stopped SIGKILL rollback refused publication resumed")
            def install(*extra):
                return checked_json(
                    cycle.worker,
                    "install",
                    "--worker-root",
                    root,
                    "--bundle",
                    cycle.bundle / "nodes" / node,
                    "--fleet-check",
                    permit,
                    *extra,
                )

            def stage(value):
                receipt = cycle.output / "installed" / (node + ".json")
                publish_json(receipt, value)
                cycle.cp("stage-leaf-rotation-batch", "--bundle", cycle.bundle, "--node-receipt", receipt)

            publication(cycle, req, node, "install", install, stage)
        r.mark(label + " five installed")
        commits = cycle.output / "commits"
        retain_control_certificate(linux.state, home / "retired-control")
        cycle.cp("commit-leaf-rotation-batch", "--bundle", cycle.bundle, "--output", commits)
        r.mark(label + " switched")
        receipts = []
        for node, root in cycle.workers.items():
            flags = []
            if number == 1:
                flags = authorize(linux, doc, cycle, node, commits)
                r.mark("first sealed release " + str(len(receipts) // 2 + 1))
            target = cycle.bundle / "nodes" / node

            def finalize(*extra):
                return checked_json(
                    cycle.worker,
                    "finalize",
                    "--worker-root",
                    root,
                    "--bundle",
                    target,
                    "--commit-receipt",
                    commits / (node + ".json"),
                    *flags,
                    *extra,
                )

            publication(cycle, req, node, "finalize", finalize, lambda result: result)
            assert (root / "first-fixed-finalized.json").is_file()
            proof = checked_json(
                cycle.worker, "attest-finalized", "--worker-root", root, "--bundle", target
            )
            receipt = cycle.output / "settled" / (node + ".json")
            publish_json(receipt, proof)
            receipts.extend(["--finalized-receipt", receipt])
        cycle.cp("retire-leaf-rotation-batch", "--bundle", cycle.bundle, *receipts)
        with psycopg.connect(linux.dsn.read_text().strip() if handover else r.owner) as db:
            assert (
                db.execute(
                    """SELECT channel_version,count(DISTINCT node_id) FROM sv_transition.closed_node_steps
                WHERE operation=%s GROUP BY 1 ORDER BY 1""",
                    (doc["operation"],),
                ).fetchall()
                == [(i, 5) for i in range(1, number + 2)]
            )
        r.mark(label + " five finalized and retired")
        if os.getenv("INV_FOUR_RELAY") == "1":
            from four_live import depart
            depart(linux, cycle)
            del csrs[linux.ids["node5"]]

    if handover:
        handover.stop_login("revoke")
    else:
        stop_login(linux.state, r.owner, "revoke")
        stop_login(linux.state, r.owner, "revoke")
        stop_login(linux.state, r.owner, reject=True)
    try:
        with psycopg.connect(stop_dsn, connect_timeout=5):
            raise AssertionError("retired connection accepted")
    except psycopg.OperationalError:
        pass
    r.mark("RENEWAL_LOGIN_LIFECYCLE_OK")
