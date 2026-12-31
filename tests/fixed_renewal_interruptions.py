"""Crash boundaries for a disposable, prepared five-fleet rehearsal.

Run each boundary on a fresh fixture. Each operator command executes its packaged
entry point in a separate Python process. The tracer observes the real code and
kills its own process; it does not replace database, signing or Docker calls.
"""
import dis
import hashlib
import json
import linecache
import os
from pathlib import Path
import re
import runpy
import secrets
import signal
import subprocess
import sys

import psycopg
from psycopg.conninfo import conninfo_to_dict


def returned(frame, event):
    return event == "return" and dis.opname[frame.f_code.co_code[frame.f_lasti]] in {"RETURN_VALUE", "RETURN_CONST"}


def at_boundary(frame, event, case, program):
    file = Path(frame.f_code.co_filename)
    name = frame.f_code.co_name
    if file.parent != program.parent:
        return False
    if case == "final-before":
        return file.name=="node_fixed_files.py" and name=="publish" and frame.f_locals.get("name")=="peer-policy.json" and event=="call"
    if case == "installed":
        return file.name == "node_fixed_runtime.py" and name == "restart" and event == "call"
    if case in {"write-before", "write-after"}:
        return (file.name == "node_fixed_files.py" and name == "publish" and
                frame.f_locals.get("name") == "node-cert.pem" and
                (event == "call" if case == "write-before" else returned(frame, event)))
    if case == "final-policy-replaced":
        return (file.name == "node_fixed_files.py" and name == "publish"
                and frame.f_locals.get("name") == "peer-policy.json" and returned(frame, event))
    if case in {"stopped", "started"}:
        action = "stop" if case == "stopped" else "start"
        return (file.name == "node_fixed_runtime.py" and name == "docker_action" and
                frame.f_locals.get("action") == action and returned(frame, event))
    if case == "archive-before-completed":
        return file.name == "node_overlap_worker.py" and name == "complete" and event == "call"
    if case == "created":
        return (file.name == "five_fleet_install.py" and name == "docker" and
                frame.f_locals.get("args", ())[:1] == ("create",) and returned(frame, event))
    if file != program or event != "line":
        return False
    source = linecache.getline(str(file), frame.f_lineno).strip()
    if case in {"db-before", "db-after"} and name == "stage_leaf_rotation_batch":
        # The first line is inside the real transaction after CAS and before
        # __exit__ commits it. The second is immediately after that with-block.
        return source == ("replay = False" if case == "db-before" else 'staged = set(journal["stagedNodeIds"])')
    return case == "response-lost" and name == "main" and source.startswith("print(json.dumps(result,")


def db_location(frame):
    """Only static source coordinates, never frame data or argument strings."""
    layer = "python"
    while frame is not None:
        filename = frame.f_code.co_filename
        if filename.endswith("/lan_pilot.py"):
            return f"{layer} pilot={frame.f_lineno}"
        if "/psycopg/" in filename:
            layer = "postgres"
        elif filename.endswith("/subprocess.py"):
            layer = "subprocess"
        elif "importlib" in filename:
            layer = "import"
        frame = frame.f_back
    return f"{layer} pilot=0"


def traced(case, marker, program, args):
    def trace(frame, event, value):
        if at_boundary(frame, event, case, program):
            with marker.open("xb") as out:
                out.write(case.encode("ascii"))
                out.flush()
                os.fsync(out.fileno())
            os.kill(os.getpid(), signal.SIGKILL)
        return trace
    sys.argv = [str(program), *args]
    sys.path.insert(0, str(program.parent))
    if case in {"db-before", "db-after"}:
        # No per-line tracing of imports, drivers, signature checks or helpers.
        # The only kill points for these two cases are lines in this function.
        path = str(program)
        def select(frame, event, value):
            if frame.f_code.co_name == "stage_leaf_rotation_batch" and frame.f_code.co_filename == path:
                return trace
            return None

        def sample(signum, frame):
            os.write(2, f"db-sample {db_location(frame)}\n".encode("ascii"))

        signal.signal(signal.SIGALRM, sample)
        signal.setitimer(signal.ITIMER_REAL, 15, 15)
        sys.settrace(select)
    else:
        sys.settrace(trace)
    runpy.run_path(str(program), run_name="__main__")


def trace_refusal(program,args):
    # Observe only product frame locations, never exception text or arguments.
    def trace(frame,event,value):
        if event=="exception" and frame.f_code.co_name=="main":
            tracebacks=value[2]
            names=[]
            while tracebacks:
                source=Path(tracebacks.tb_frame.f_code.co_filename)
                if source.parent==program.parent and re.fullmatch(r"[a-z_]+[.]py",source.name):
                    names.append(f"{source.name}:{tracebacks.tb_lineno}")
                tracebacks=tracebacks.tb_next
            if names:
                with Path("/var/tmp/sv-survivor-checkpoints").open("a",encoding="ascii") as stream:
                    print("worker-coordinate",*names,file=stream)
        return trace
    sys.argv=[str(program),*args]
    sys.path.insert(0,str(program.parent))
    sys.settrace(trace)
    runpy.run_path(str(program),run_name="__main__")


def command(program, args, *, case=None, output=None, reject=False, coordinates=False):
    import fleet_child
    stage = args[0] if args[0] in fleet_child.STAGES else "rotation"
    argv = [sys.executable, "-B", str(program), *map(str, args)]
    if case is not None:
        marker = output / (case + "-" + secrets.token_hex(8))
        argv = [sys.executable, "-B", str(Path(__file__).resolve()), "_kill", case, str(marker), *argv[2:]]
    if case is None and args[0] == "install" and "--stop-exchange" in args:
        argv.insert(2, str(Path(__file__).with_name("renewal_worker_diagnostics.py")))
    if coordinates:
        assert case is None and not reject and args[0]=="recover-final-publication"
        argv=[sys.executable,"-B",str(Path(__file__).resolve()),"_locations",*argv[2:]]
    try:
        result = fleet_child.run(stage, argv, expected=-signal.SIGKILL if case else int(reject), capture_output=True, stdin=subprocess.DEVNULL, timeout=180)
    except subprocess.TimeoutExpired as exc:
        if case in {"db-before", "db-after"}:
            from transition_failure_location import DB_SAMPLE
            print(f"node2 stage-leaf-rotation-batch {case} marker={int(marker.is_file())}", file=sys.stderr)
            for line in (exc.stderr or b"").decode("ascii", "replace").splitlines()[-12:]:
                if DB_SAMPLE.fullmatch(line):
                    print(line, file=sys.stderr)
        raise
    if args[0]=="recover-final-publication" and result.returncode==1:
        category = "expired-grant" if b"(OverlapGrantExpired)" in result.stderr else "worker-refused"
        with Path("/var/tmp/sv-survivor-checkpoints").open("a",encoding="ascii") as stream:
            print("recovery-refusal",category,file=stream)
    if case is not None:
        if result.returncode != -signal.SIGKILL or not marker.is_file() or marker.read_bytes() != case.encode():
            raise AssertionError(f"{case} interruption not reached; operator exit {result.returncode}")
        return
    if reject:
        assert result.returncode == 1 and not result.stdout, "expected operator refusal"
        return
    if result.returncode:
        for line in result.stderr.decode("ascii", errors="replace").splitlines():
            if re.fullmatch(r"worker-frame [a-z_][a-z_0-9]*\.py:[0-9]{1,5}", line):
                print(line, file=sys.stderr)
        raise AssertionError(f"{program.name} rejected with exit {result.returncode}")
    return json.loads(result.stdout)


def inspect(cid):
    process = subprocess.run(["/usr/bin/docker", "--host", "unix:///var/run/docker.sock", "inspect", cid],
                             check=True, capture_output=True, timeout=10)
    return json.loads(process.stdout)[0]


def stable(entry):
    # Keep env values inside the test process, including when an assertion fails.
    value = [entry["Id"], entry["Image"], entry["Config"], entry["HostConfig"],
             sorted(entry["Mounts"], key=lambda m: m["Destination"])]
    return hashlib.sha256(json.dumps(value, sort_keys=True).encode()).digest()


class Scenario:
    def __init__(self, request, slot, batch, output):
        assert os.environ.get("GITHUB_ACTIONS") == "true" and os.geteuid() == 0
        assert re.fullmatch("[0-9a-f]{12}", request["runId"])
        self.work = Path(request["workspace"]).resolve()
        assert self.work.is_relative_to("/var/lib") and self.work.stat().st_uid == 0
        node = request["nodes"][slot]
        self.name = node["container"]
        assert self.name == "sv5h-" + request["runId"] + "-" + slot
        self.identity, self.tenant = node["nodeId"], request["tenant"]
        self.dsn = request["database"]["dsn"]
        address = conninfo_to_dict(self.dsn)
        db = inspect("sv5h-" + request["runId"] + "-pg")
        endpoint = db["NetworkSettings"]["Ports"]["5432/tcp"]
        assert endpoint == [{"HostIp": "127.0.0.1", "HostPort": address["port"]}]
        assert address["host"] == "127.0.0.1"
        self.home = self.work / "operator"
        self.root = self.home / "workers" / slot
        self.worker = self.home / "normal/deploy/lan/worker_leaf_rotation.py"
        self.pilot = self.home / "normal/tools/lan_pilot.py"
        self.batch = Path(batch).resolve()
        self.bundle = self.batch / "nodes" / self.identity
        self.output = Path(output).resolve()
        assert self.batch.is_relative_to(self.home) and self.output.is_relative_to(self.home)
        self.output.mkdir(mode=0o700, parents=True, exist_ok=True)
        self.state = Path(node["state"])
        assert self.state == self.work / "nodes" / slot / "config/state"
        self.sentinel = self.state / "interrupt-fixture-work.bin"
        if not self.sentinel.exists():
            with self.sentinel.open("xb") as f:
                f.write(secrets.token_bytes(64))
                f.flush()
                os.fsync(f.fileno())
        self.original = stable(inspect(self.name))
        self.work_id = self.work_identity()

    def work_identity(self):
        info = self.sentinel.stat()
        return info.st_dev, info.st_ino, hashlib.sha256(self.sentinel.read_bytes()).digest()

    def verify_preserved(self):
        if self.original != stable(inspect(self.name)) or self.work_id != self.work_identity():
            raise AssertionError("container, environment, mounts or retained work changed")

    def worker_call(self, action, *args, **opts):
        common = ["--worker-root", self.root]
        if action == "install":
            common.extend(["--fleet-check", self.output / "checks" / (self.identity + ".json")])
        if action not in {"verify-settled", "observe-floor"}:
            common.extend(["--bundle", self.bundle])
        if action=="recover-final-publication" and "--fence-only" not in args and not opts.get("reject"):
            # The root fixture connection can select the installed recovery role;
            # measurement, signing and the synchronous command run under that role.
            from psycopg import sql
            from node_overlap_command import idle_proof
            from node_overlap_recovery import canonical
            raw = Path(args[args.index("--recovery-grant")+1]).read_bytes()
            with psycopg.connect(self.dsn) as ledger:
                oid = ledger.execute("SELECT oid FROM pg_database WHERE datname=current_database()").fetchone()[0]
                ledger.execute(sql.SQL("SET LOCAL ROLE {}").format(sql.Identifier(f"sv_overlap_operator_{oid}")))
                ledger.execute("SELECT set_config('inv.tenant_id',%s,true)",(self.tenant,))
                proof = idle_proof(ledger,raw,self.home/"state/control-key.pem")
                path = self.output/("idle-"+proof["body"]["nonce"]+".json")
                with path.open("xb") as stream:
                    os.fchmod(stream.fileno(),0o600)
                    stream.write(canonical(proof))
                return command(self.worker,[action,*common,*args,"--idle-proof",path],output=self.output,**opts)
        return command(self.worker, [action, *common, *args], output=self.output, **opts)

    def floor(self):
        nonce = secrets.token_hex(32)
        evidence = self.worker_call("observe-floor", "--nonce", nonce)
        assert evidence["nonce"] == nonce and evidence["nodeId"] == self.identity
        assert evidence["journalUID"] == 1000 and evidence["servingPID"] == 1
        return evidence

    def channel_version(self):
        with psycopg.connect(self.dsn) as conn:
            conn.execute("SELECT set_config('inv.tenant_id',%s,true)", (self.tenant,))
            return conn.execute("SELECT version FROM inv.node_channels WHERE tenant_id=%s AND node_id=%s",
                                (self.tenant, self.identity)).fetchone()[0]

    def install(self, case, *permit):
        initial = self.floor()
        manifest = json.loads((self.bundle / "rotation.json").read_bytes())
        assert initial["peerPolicySHA256"] == manifest["currentPeerPolicySHA256"]
        path = self.state.parent / "node-cert.pem"
        old_cert = path.read_bytes()
        proposed = (self.bundle / "node-cert.pem").read_bytes()
        assert old_cert != proposed
        self.worker_call("install", *permit, case=case)
        self.verify_preserved()
        if case in {"write-before", "write-after"}:
            assert path.read_bytes() == (old_cert if case == "write-before" else proposed)
        elif case in {"stopped", "started"}:
            assert inspect(self.name)["State"]["Running"] == (case == "started")
            self.worker_call("resume-publication")
        if permit:
            # A killed worker cannot reuse its first nonce or its stop reply.
            import time
            assert case in {"write-before", "write-after", "final-policy-replaced","installed"} and permit[-2] == "--stop-exchange"
            from five_fleet_storage import checkpoint
            checkpoint("interrupted-" + case)
            first, = Path(permit[-1]).glob("*.reply.json")
            expiry = json.loads(first.read_bytes())["body"]["expiresAt"]
            assert 0 < expiry <= time.time() + 22
            self.worker_call("install", *permit, reject=True)
            assert time.time()<expiry
            checkpoint("early-refused-"+case)
            time.sleep(max(0, expiry - time.time() + 0.2))
        receipt = self.worker_call("install", *permit)
        if permit:
            checkpoint("resumed-install")
        after = self.floor()
        self.verify_preserved()
        assert after["peerPolicyVersion"] >= initial["peerPolicyVersion"]
        assert after["servingExecutableSHA256"] == initial["servingExecutableSHA256"]
        assert path.read_bytes() == proposed and receipt["nodeId"] == self.identity
        return receipt

    def stage(self, case, receipt):
        manifest = json.loads((self.bundle / "rotation.json").read_bytes())
        old, target = manifest["currentChannelVersion"], manifest["targetChannelVersion"]
        assert self.channel_version() == old and target == old + 1
        args = ["--state", self.home / "state", "stage-leaf-rotation-batch",
                "--bundle", self.batch, "--node-receipt", receipt]
        command(self.pilot, args, case=case, output=self.output)
        assert self.channel_version() == (old if case == "db-before" else target)
        replay = command(self.pilot, args)
        assert replay["idempotentReplay"] == (case == "db-after")
        assert self.channel_version() == target
        self.verify_preserved()

    def finalize(self, commit, release, successor=None):
        initial = self.floor()
        args = ["--commit-receipt", commit, *release]
        if successor is not None:
            self.worker_call("finalize", *args, reject=True)
            args = ["--commit-receipt", commit, *successor]
        self.worker_call("finalize", *args, case="response-lost")
        settled = self.worker_call("verify-settled")
        receipt = self.worker_call("attest-finalized")
        after = self.floor()
        assert settled["archiveSHA256"] and receipt["nodeId"] == self.identity
        manifest = json.loads((self.bundle / "rotation.json").read_bytes())
        assert initial["peerPolicyVersion"] <= after["peerPolicyVersion"]
        assert after["peerPolicySHA256"] == manifest["finalPeerPolicySHA256"]
        assert after["peerPolicyVersion"] == manifest["finalPeerPolicyVersion"]
        self.verify_preserved()
        return receipt


if __name__ == "__main__" and sys.argv[1:2] == ["_kill"]:
    traced(sys.argv[2], Path(sys.argv[3]), Path(sys.argv[4]).resolve(), sys.argv[5:])

if __name__ == "__main__" and sys.argv[1:2] == ["_locations"]:
    trace_refusal(Path(sys.argv[2]).resolve(),sys.argv[3:])
