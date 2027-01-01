"""Run the regular renewal commands on one disposable fleet without resetting its state."""
import hashlib
import json
import os
import re
from pathlib import Path
import secrets
import subprocess
import sys
from tempfile import NamedTemporaryFile

from cryptography import x509
from cryptography.hazmat.primitives import serialization


def checked_json(program, *args):
    import fleet_child
    argv = [sys.executable, str(program), *map(str, args)]
    stage = "handover"
    if Path(program).name == "worker_leaf_rotation.py":
        stage = args[0] if args[0] in fleet_child.STAGES else "worker"
    elif Path(program).name == "node_fleet_preflight.py":
        stage = "fleet-check"
    elif Path(program).name == "lan_pilot.py":
        stage = args[2] if len(args) > 2 and args[2] in fleet_child.STAGES else "control"
    elif Path(program).name == "five_fleet_cpu_boundary.py":
        stage = "cpu"
    if Path(program).name == "worker_leaf_rotation.py" and args and args[0] in ("inspect-source", "inspect-install", "install", "finalize", "observe-floor", "attest-finalized"):
        argv.insert(1, str(Path(__file__).with_name("renewal_worker_diagnostics.py")))
    if Path(program).name == "worker_leaf_rotation.py" and "--worker-root" in args:
        root = Path(args[args.index("--worker-root")+1])
        if root.name == "node5":
            image = Path("/var/lib/transition-interruption/manager-id").read_text().strip()
            assert re.fullmatch("sha256:[a-f0-9]{64}", image)
            mounts = {root, root.parents[2] / "nodes/node5/config", Path("/etc/saintvision/node-transition-approval")}
            for i, item in enumerate(args):
                if item in ("--bundle", "--fleet-check", "--commit-receipt", "--first-release",
                            "--first-release-signature", "--first-batch-manifest", "--renewal-batch", "--stop-exchange"):
                    mounts.add(Path(args[i+1]))
            docker = ["/usr/bin/docker", "run", "--rm", "--pull=never", "--network=none", "--read-only",
                      "--cap-drop=ALL", "--cap-add=CHOWN", "--cap-add=FOWNER", "--cap-add=DAC_OVERRIDE",
                      "--security-opt=no-new-privileges", "--tmpfs=/tmp:rw,noexec,nosuid,nodev,size=64m",
                      "--mount", "type=bind,src=/var/run/docker.sock,dst=/var/run/docker.sock"]
            for path in sorted(mounts):
                assert path.exists() and path.is_absolute()
                docker.extend(["--mount", f"type=bind,src={path},dst={path}"])
            argv = [*docker, "--entrypoint", "/usr/local/bin/python", image,
                    "/opt/saintvision/worker/worker_leaf_rotation.py", *map(str, args)]
    result = fleet_child.run(stage, argv, check=False,
                            capture_output=True, stdin=subprocess.DEVNULL, timeout=180)
    if not result.returncode and argv[0] == "/usr/bin/docker":
        with Path("/var/tmp/pc5-steps").open("a") as trace:
            print(args[0], file=trace)
    if result.returncode:
        from transition_failure_location import public_refusal
        for line in result.stderr.decode("ascii", errors="replace").splitlines():
            if fleet_child.public_child(line) or public_refusal(line):
                print(line, file=sys.stderr)
        if program.name in ("node_created_start.py", "node_fleet_preflight.py"):
            from transition_failure_location import CHILD_ERRORS
            sources = {p.name for p in (Path(__file__).resolve().parents[1] / "tools").glob("*.py")}
            for line in result.stderr.decode("utf-8", errors="replace").splitlines():
                frame = re.fullmatch(r' *File "([^"]+)", line ([0-9]{1,6}), in .+', line)
                if frame and Path(frame[1]).parent == program.parent and Path(frame[1]).name in sources:
                    print(f"worker-frame {Path(frame[1]).name}:{frame[2]}", file=sys.stderr)
                kind = line.partition(":")[0].rsplit(".", 1)[-1]
                if ":" in line and kind in CHILD_ERRORS:
                    print(f"worker-error {kind}", file=sys.stderr)
        for line in result.stderr.decode("ascii", errors="replace").splitlines():
            if re.fullmatch(r"worker-observer (docker|arguments|floor|floor-(?:identity|ctime|length|links|mode|type|owner|open|missing|prior|target|repeat|version)|response|unknown)", line):
                print(line, file=sys.stderr)
            if re.fullmatch(r"worker-frame [a-z_][a-z_0-9]*\.py:[0-9]{1,5}", line):
                print(line, file=sys.stderr)
        raise RuntimeError(f"{program.name} exited {result.returncode}")
    try:
        value = json.loads(result.stdout)
    except (ValueError, UnicodeError):
        fleet_child.report(stage, "invalid-output")
        raise
    if not isinstance(value, dict):
        fleet_child.report(stage, "invalid-output")
        raise ValueError("operator command returned an invalid result")
    return value


def publish_json(path, value):
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    with NamedTemporaryFile("w", encoding="utf-8", dir=path.parent, delete=False) as fp:
        temporary = Path(fp.name)
        try:
            json.dump(value, fp, sort_keys=True, separators=(",", ":"), allow_nan=False)
            fp.flush()
            os.fsync(fp.fileno())
        except BaseException:
            fp.close()
            temporary.unlink()
            raise
    try:
        try:
            os.link(temporary, path)
        except FileExistsError:
            if path.is_symlink() or path.read_bytes() != temporary.read_bytes():
                raise ValueError("existing stage receipt differs")
    finally:
        temporary.unlink()


def retain_control_certificate(state, archive):
    """The control private key is continuous. Archive only the old public chain."""
    chain = (state / "control-cert.pem").read_bytes()
    leaf = x509.load_pem_x509_certificate(chain)
    pin = hashlib.sha256(leaf.public_bytes(serialization.Encoding.DER)).hexdigest()
    target = archive / pin / "cert.pem"
    target.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    try:
        with target.open("xb") as stream:
            stream.write(chain)
    except FileExistsError:
        if target.read_bytes() != chain:
            raise ValueError("retired control certificate history differs")
    return target.parent


class RegularCycle:
    def __init__(self, *, pilot, worker, state, worker_roots, output, bundle):
        self.pilot = Path(pilot)
        self.worker = Path(worker)
        self.state = Path(state)
        self.workers = dict(sorted(worker_roots.items()))
        self.output = Path(output)
        self.bundle = Path(bundle)
        self.prepared_scopes = {}

    def cp(self, command, *args):
        return checked_json(self.pilot, "--state", self.state, command, *args)

    def floors(self, *, busy=False):
        nonce = secrets.token_hex(32)
        folder = self.output / "floors"
        for identity, root in self.workers.items():
            proof = checked_json(self.worker, "observe-floor" if busy else "inspect-source",
                                 "--worker-root", root, "--nonce", nonce)
            if (proof.get("nodeId"), proof.get("nonce")) != (identity, nonce if busy else hashlib.sha256(
                    b'saintvision/fleet-install-check/v1\0source\0' + bytes.fromhex(nonce)).hexdigest()):
                raise ValueError("floor identity or challenge differs")
            publish_json(folder / (identity + ".json"), proof)
        return folder, nonce

    def preparation_args(self, csrs, authority, *, busy=False):
        if set(csrs) != set(self.workers):
            raise ValueError("renewal requires one CSR for every active node")
        folder, nonce = self.floors(busy=busy)
        args = []
        for identity in self.workers:
            args.extend(("--csr", csrs[identity]))
        for name in ("ca-key", "ca-key-password-file", "ca-chain", "revocations"):
            args.extend(("--" + name, authority[name]))
        lifetimes = {"three-renew": 258900, "four-renew": 258900,
                     "five-renew": 258900, "five-rerenew": 518100}
        return [*args, "--output", self.bundle, "--peer-floor-observations", folder,
                "--peer-floor-nonce", nonce, "--safety-window-hours", 72,
                "--leaf-valid-seconds", lifetimes[self.bundle.name]]

    def preflight(self):
        nonce = secrets.token_hex(32)
        folder = self.output / "inspection"
        for node, root in self.workers.items():
            proof = checked_json(self.worker, "inspect-install", "--worker-root", root,
                                 "--bundle", self.bundle / "nodes" / node, "--nonce", nonce)
            publish_json(folder / (node + ".json"), proof)
        doc = checked_json(self.pilot.with_name("node_fleet_preflight.py"), "--state", self.state,
                           "--bundle", self.bundle, "--proofs", folder, "--nonce", nonce,
                           *getattr(self, "departure_options", ()))
        publish_json(self.output / "fleet-checked.json", doc)

    def install_check(self, node):
        doc = checked_json(self.pilot.with_name("node_fleet_preflight.py"), "--state", self.state,
                           "--bundle", self.bundle, "--checked", self.output / "fleet-checked.json",
                           "--node", node, *getattr(self, "departure_options", ()))
        path = self.output / "checks" / (node + ".json")
        publish_json(path, doc)
        return path

    def prepare(self, csrs, authority, *, closure=None, cpu_start=None, request=None):
        args = self.preparation_args(csrs, authority)
        if cpu_start is not None:
            if closure is not None:
                raise ValueError("CPU boundary requires an ordinary renewal")
            contract = self.output / "cpu-contract.json"
            publish_json(contract, cpu_start)
            self.cp("prepare-leaf-rotation-batch", *args)
            self.preflight()
            from five_fleet_stop import provision_scope
            target = request["nodes"]["node2"]["nodeId"]
            self.prepared_scopes[target, "install"] = provision_scope(self, request, target, "install")
            # Keep the workload strictly after the last successful fleet-wide
            # idle check and before any per-host hold or restart.
            from five_fleet_cpu_boundary import launch
            launch(json.loads(contract.read_bytes()))
        elif closure is None:
            self.cp("prepare-leaf-rotation-batch", *args)
        else:
            approval, signature = closure
            self.cp("prepare-authorized-batch", "--bridge-kind", "closure", "--authorization", approval,
                    "--authorization-signature", signature, *args)

    def settle(self, request, *, interruptions=None):
        # Each command below verifies the previous signed receipt in the real pilot or worker.
        if not (request.get("extra") or {}).get("cpuStart"):
            self.preflight()
        workers = list(self.workers.items())
        if request.get("scenario") == "cpu-short-restart" and (request.get("extra") or {}).get("cpuStart"):
            # Install the measured node first while its bounded workload is running.
            first = request["nodes"]["node2"]["nodeId"]
            workers.sort(key=lambda entry: entry[0] != first)
        from five_fleet_stop import publication
        for identity, root in workers:
            permit = self.install_check(identity)
            interruption = (interruptions or {}).get(identity)
            def install(*extra):
                if interruption is not None and identity == interruption[0].identity:
                    return interruption[0].install(interruption[1], *extra)
                return checked_json(self.worker, "install", "--worker-root", root,
                                    "--bundle", self.bundle / "nodes" / identity,"--fleet-check",permit,*extra)
            def stage(installed):
                receipt = self.output / "installed" / (identity + ".json")
                publish_json(receipt, installed)
                self.cp("stage-leaf-rotation-batch", "--bundle", self.bundle, "--node-receipt", receipt)
            publication(self,request,identity,"install",install,stage,
                        interrupted=interruption is not None and identity == interruption[0].identity)
        commits = self.output / "commits"
        retain_control_certificate(self.state, self.state.parent / "retired-control")
        self.cp("commit-leaf-rotation-batch", "--bundle", self.bundle, "--output", commits)
        if request["command"] == "five-renew" and request.get("extra",{}).get("survivorProbe"):
            if request["extra"].get("replacement"):
                from five_fleet_replacement_sequence import run
            else:
                from five_fleet_survivor_probe import run
            run(request,self,commits)
            return
        receipts = []
        from contextlib import nullcontext
        from first_release_two_hosts import first_finalization_arguments
        if request["command"] == "five-rerenew":
            permits = nullcontext(lambda identity: [])
        else:
            permits = first_finalization_arguments(request, self, commits)
        with permits as flags:
            for identity, root in self.workers.items():
                node_bundle = self.bundle / "nodes" / identity
                def finalize(*extra):
                    return checked_json(self.worker, "finalize", "--worker-root", root, "--bundle", node_bundle,
                             "--commit-receipt", commits / (identity + ".json"), *flags(identity),*extra)
                publication(self,request,identity,"finalize",finalize,lambda value:value)
                proof = checked_json(self.worker, "attest-finalized", "--worker-root", root, "--bundle", node_bundle)
                receipt = self.output / "settled" / (identity + ".json")
                publish_json(receipt, proof)
                receipts.extend(("--finalized-receipt", receipt))
        self.cp("retire-leaf-rotation-batch", "--bundle", self.bundle, *receipts)
