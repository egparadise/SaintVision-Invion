"""Single-use local transport between the packaged CLI and its packaged receiver."""
import asyncio
import json
import os
import subprocess
import sys
import socket
import tempfile
from pathlib import Path

import asyncssh
from node_transition_approval import TRUST, digest
import shell_trial as shell


def private(path, data):
    with path.open("xb") as stream:
        os.fchmod(stream.fileno(), 0o600)
        stream.write(data)


async def exercise(cycle, target, commits, dsn, grant, signature):
    assert os.environ["RUNNER_ENVIRONMENT"] == "github-hosted" and os.geteuid() == 0
    assert not os.path.samefile("/proc/self/ns/mnt", "/proc/1/ns/mnt")
    shell.setup(cycle)
    shell.bind(PYTHONPATH=os.pathsep.join([str(cycle.pilot.parents[1] / part) for part in ("deploy/lan", "tools")] +
                                          [str(shell.ROOT / part) for part in (".", "src", "services/control-plane/src")]))
    shell.bind(SURVIVOR_NODE=target.identity)
    host = asyncssh.generate_private_key("ssh-ed25519")
    client = asyncssh.generate_private_key("ssh-ed25519")
    received = []

    class Local(asyncssh.SSHServer):
        def begin_auth(self, username):
            return True

        def public_key_auth_supported(self):
            return True

        def validate_public_key(self, username, key):
            return username == "fixture" and key == client.convert_to_public()

    async def handler(proc):
        if proc.command != "overlap-fixed" or received:
            proc.exit(1)
            return
        payload = await proc.stdin.read(1024 * 1024)
        if json.loads(payload)["action"] != "settle":
            proc.exit(1)
            return
        received.append(1)
        receiver = target.worker.with_name("node_overlap_receiver.py")
        result = await asyncio.to_thread(subprocess.run, [sys.executable, "-B", receiver],
            input=payload, capture_output=True, timeout=110,
            env=dict(os.environ, SSH_ORIGINAL_COMMAND=proc.command, **shell.bindings))
        proc.stdout.write(result.stdout)
        proc.exit(result.returncode)

    with tempfile.TemporaryDirectory(dir=cycle.output) as temp:
        root = Path(temp)
        identity, known = root / "identity", root / "known"
        private(identity, client.export_private_key("openssh"))
        private(known, ("overlap-" + target.identity + " ").encode() + host.export_public_key())
        worker = TRUST / "overlap-worker.json"
        control = TRUST / "overlap-cp.json"
        async with asyncssh.listen("localhost", 0, family=socket.AF_INET,
                server_factory=Local, server_host_keys=[host], process_factory=handler,
                encoding=None, login_timeout=15) as server:
            site = dict(host="localhost", port=server.get_port(), user="fixture",
                        knownHosts=str(known), identity=str(identity))
            private(worker, json.dumps(dict(worker=str(target.worker), workerRoot=str(target.root),
                    bundle=str(target.bundle), workerSha256=digest(target.worker.read_bytes()))).encode())
            try:
                private(control, json.dumps(dict(state=str(cycle.state), batch=str(cycle.bundle),
                        commits=str(commits), recoveryDSN=dsn, hosts={target.identity:site})).encode())
                try:
                    result = await asyncio.to_thread(shell.execute, "settle", grant=grant, signature=signature)
                    assert received == [1]
                    return result
                finally:
                    control.unlink()
            finally:
                worker.unlink()
