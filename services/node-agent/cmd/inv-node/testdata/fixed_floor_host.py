"""Disposable Linux contract test for the packaged host CLI and scratch node image."""
from contextlib import ExitStack
from datetime import datetime, timedelta, timezone
from hashlib import sha256
import json
import os
from pathlib import Path
import secrets
import subprocess
import sys
import tarfile
import tempfile
import time
from uuid import uuid4

from cryptography import x509
from cryptography.hazmat.primitives import serialization as ser
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from cryptography.x509.oid import ExtendedKeyUsageOID


def write(path, data, mode, uid=0, gid=0):
    path.write_bytes(data)
    os.chown(path, uid, gid)
    path.chmod(mode)


def directory(path, mode, uid=0, gid=0):
    path.mkdir(parents=True)
    os.chown(path, uid, gid)
    path.chmod(mode)
    return path


def docker(*args, check=True):
    return subprocess.run(["/usr/bin/docker", "--host", "unix:///var/run/docker.sock", *args],
                          capture_output=True, check=check, timeout=45)


def main(repo, binary, package):
    sys.path.insert(0, str(repo / "tools"))
    import node_fixed_host as host
    import node_signed_layout as layout
    from package_node_candidate import image

    if os.geteuid() != 0 or os.path.samefile("/proc/self/ns/mnt", "/proc/1/ns/mnt"):
        raise RuntimeError("a private mount namespace with root privileges is required")
    subprocess.run(["mount", "-t", "tmpfs", "-o", "mode=0755", "tmpfs", "/etc"], check=True)
    trust = directory(host.TRUST, 0o755)
    with tempfile.TemporaryDirectory(prefix="fixed-floor-", dir="/var/lib") as tmp, ExitStack() as cleanup:
        root = Path(tmp)
        cli = root / "deploy/lan/worker_leaf_rotation.py"
        with tarfile.open(package) as archive:
            archive.extractall(root, filter="data")
        config = directory(root / "config", 0o755)
        state = directory(config / "state", 0o755, 1000, 1000)
        directory(state / "journal", 0o700, 1000, 1000)
        approval = directory(config / "transition-approval", 0o750, 0, 1000)
        installed = directory(config / "transition-layout", 0o750, 0, 1000)
        operator = Ed25519PrivateKey.generate()
        for dest, mode, gid in ((trust, 0o644, 0), (approval, 0o440, 1000)):
            pub = operator.public_key()
            write(dest / "operator.pub", pub.public_bytes(ser.Encoding.PEM, ser.PublicFormat.SubjectPublicKeyInfo), mode, gid=gid)
            pin = sha256(pub.public_bytes(ser.Encoding.DER, ser.PublicFormat.SubjectPublicKeyInfo)).hexdigest()
            write(dest / "operator.spki-sha256", pin.encode(), mode, gid=gid)
        now = datetime.now(timezone.utc)
        end = (now + timedelta(hours=1)).isoformat(timespec="seconds")
        tenant, epoch, node = str(uuid4()), str(uuid4()), "nod_" + "0" * 26
        leaf_key = Ed25519PrivateKey.generate()
        uri = f"spiffe://saintvision.ai/tenant/{tenant}/node/{node}/epoch/{epoch}"
        cert = (x509.CertificateBuilder().subject_name(x509.Name([])).issuer_name(x509.Name([]))
                .serial_number(x509.random_serial_number()).public_key(leaf_key.public_key())
                .not_valid_before(now - timedelta(hours=1)).not_valid_after(now + timedelta(hours=1))
                .add_extension(x509.BasicConstraints(False, None), True)
                .add_extension(x509.SubjectAlternativeName([x509.UniformResourceIdentifier(uri)]), True)
                .add_extension(x509.ExtendedKeyUsage([ExtendedKeyUsageOID.SERVER_AUTH]), False)
                .sign(leaf_key, None))
        for name in ("node-cert.pem", "client-ca.pem"):
            write(config / name, cert.public_bytes(ser.Encoding.PEM), 0o644)
        write(config / "node-key.pem", leaf_key.private_bytes(ser.Encoding.PEM, ser.PrivateFormat.PKCS8,
                                                             ser.NoEncryption()), 0o600, 1000, 1000)
        write(config / "launch-signer.pub", Ed25519PrivateKey.generate().public_key().public_bytes_raw(), 0o644)
        policy = dict(version=1, tenantId=tenant, recoveryEpoch=epoch, nodeId=node, expiresAt=end,
                      clientFingerprints=["1" * 64])
        write(state / "peer-policy.json", layout.canonical(policy), 0o644)
        executable = binary.read_bytes()
        archive, meta = image(executable, secrets.token_hex(20))
        artifact = root / "image.tar"
        artifact.write_bytes(archive)
        docker("load", "-i", str(artifact))
        cleanup.callback(docker, "image", "rm", meta["tag"])
        cpu = dict(profile="lan-test-v1", image="sha256:" + "3" * 64, executable="/probe")
        name = "floor-observe-" + secrets.token_hex(8)
        def start():
            result = docker("run", "-d", "--name", name, "--user", "1000:1000", "--network", "bridge",
                            "--read-only", "--cap-drop", "ALL", "--security-opt", "no-new-privileges",
                            "--memory", "128m", "--cpus", "0.5", "--pids-limit", "64",
                            "-p", "127.0.0.1::8443", "--mount", f"type=bind,source={config},target=/config,readonly",
                            "--mount", f"type=bind,source={state},target=/state", meta["tag"], "--serve",
                            "--tenant", tenant, "--node", node, "--epoch", epoch, "--state", "/state/journal",
                            "--peer-policy", "/state/peer-policy.json", "--tls-cert", "/config/node-cert.pem",
                            "--tls-key", "/config/node-key.pem", "--client-ca", "/config/client-ca.pem",
                            "--public-key", "/config/launch-signer.pub", "--profile", cpu["profile"],
                            "--image", cpu["image"], "--executable", cpu["executable"], "--listen", "0.0.0.0:8443")
            cid = result.stdout.decode().strip()
            cleanup.callback(docker, "rm", "-f", cid, check=False)
            deadline = time.monotonic() + 15
            while time.monotonic() < deadline:
                logs = docker("logs", cid)
                if b'"listening"' in logs.stdout + logs.stderr:
                    return cid
                time.sleep(0.1)
            raise RuntimeError("node listener did not start")
        original = start()
        try:
            entry, _ = layout.inspect_projection(original)
        except ValueError as error:
            # Only this synthetic container may emit the original CLI diagnostic.
            trace = error.__traceback__
            while trace is not None:
                frame = trace.tb_frame
                if frame.f_code is layout.inspect_projection.__code__ and "process" in frame.f_locals:
                    failed = frame.f_locals["process"]
                    diagnostic = subprocess.run(failed.args, capture_output=True, timeout=10,
                                                env={"PATH": "/usr/bin:/bin", "HOME": "/nonexistent"})
                    print("synthetic inspect:", diagnostic.returncode, diagnostic.stderr.decode()[:500], flush=True)
                    break
                trace = trace.tb_next
            raise
        spec = dict(image=entry["Image"], config=entry["Config"], host=entry["HostConfig"],
                    mounts=sorted(entry["Mounts"], key=lambda item: item["Destination"]))
        common = dict(node=node, tenant=tenant, epoch=epoch, generation=1, expires=end,
                      configSource=str(config), stateSource=str(state))
        doc = dict(common, purpose=layout.PURPOSE, cpuArgs=cpu, socket=None, image=entry["Image"],
                   containerSpec=sha256(layout.canonical(spec)).hexdigest())
        def identity(path):
            info = path.stat()
            return [info.st_dev, info.st_ino]
        binding = dict(common, purpose=host.PURPOSE, workerRoot=str(root), container=original,
                       configObject=identity(config), stateObject=identity(state), executable=sha256(executable).hexdigest())
        def install(document, generation=1, corrupt=False):
            raw = layout.canonical(document)
            signature = bytearray(operator.sign(layout.DOMAIN + raw))
            if corrupt:
                signature[0] ^= 1
            write(installed / "layout.json", raw, 0o440, gid=1000)
            write(installed / "layout.sig", signature, 0o440, gid=1000)
            signed = layout.canonical(dict(binding, generation=generation, layout=sha256(raw).hexdigest()))
            write(root / "fixed-host.json", signed, 0o600)
            write(root / "fixed-host.sig", operator.sign(host.PURPOSE.encode() + b"\0" + signed), 0o600)
        def observe(case, accept):
            # Preserve the packaged command's own exit and stdout. Record the first
            # redacted verifier rejection in this synthetic run for CI diagnosis.
            wrapper = """
import os, runpy, sys
args = sys.argv[1:]
sys.path.insert(0, os.path.dirname(args[0]))
sys.argv = args
errors = []
def trace(frame, event, arg):
    if event == "exception" and frame.f_code.co_name in {"require", "verify_floor", "observe"}:
        error = arg[1]
        errors.append(f"{frame.f_code.co_name}:{frame.f_lineno}: {error}")
    return trace
sys.settrace(trace)
try:
    runpy.run_path(args[0], run_name="__main__")
except SystemExit:
    if errors:
        print(errors[0], file=sys.stderr)
    raise
"""
            nonce = secrets.token_hex(32)
            result = subprocess.run([sys.executable, "-B", "-c", wrapper, str(cli), "observe-floor", "--worker-root",
                                     str(root), "--nonce", nonce], capture_output=True, timeout=30)
            if accept:
                if result.returncode:
                    # Same verifier with diagnostic exceptions, exclusively on these synthetic inputs.
                    host.inspect_target(root)
                    raise AssertionError(f"{case}: packaged observation rejected: {result.stderr.decode()}")
                proof = json.loads(result.stdout)
                assert (proof["nonce"], proof["servingPID"], proof["journalUID"], proof["servingExecutableSHA256"]) == (
                    nonce, 1, 1000, binding["executable"])
            else:
                assert result.returncode == 1 and not result.stdout and b"Node leaf rotation rejected" in result.stderr, case
            print(case, "PASS", flush=True)
        install(doc)
        for i in range(3):
            observe(f"normal-{i}", True)
        install(doc, corrupt=True)
        observe("altered-signature", False)
        install(doc, generation=2)
        observe("different-generation", False)
        install(dict(doc, cpuArgs=dict(cpu, executable="/different")))
        observe("different-arguments", False)
        install(doc)
        for i in range(3):
            observe(f"restored-{i}", True)
        docker("rm", "-f", original)
        assert start() != original
        observe("replaced-container", False)


if __name__ == "__main__":
    main(*(Path(arg) for arg in sys.argv[1:]))
