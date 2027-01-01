"""Use the public installer entry point against a running mTLS node."""
from dataclasses import asdict
import json
import os
from pathlib import Path
import subprocess
import sys


def operate(a, *args):
    cmd = [sys.executable, str(Path(__file__).resolve().parents[2] / "tools/provision_node_execution.py"),
           "--tenant", a.e.tenant, "--node", a.e.node, "--ca", a.client_files["ca_file"],
           "--cert", a.client_files["certificate_file"], "--key", a.client_files["key_file"], *args]

    if "--limits" in args:
        path = a.path / "server-profile.json"
        path.write_text(json.dumps(asdict(a.runtime.profile), default=sorted))
        cmd.extend(["--profile", str(path)])

    def run(*mode):
        p = subprocess.run([*cmd, *mode], capture_output=True, timeout=30,
                           env=dict(os.environ, INV_PROVISION_DSN=a.e.owner))
        assert p.returncode == 0, p.stdout
        assert a.e.tenant.encode() not in p.stdout and a.e.node.encode() not in p.stdout
        return json.loads(p.stdout)

    plan = run("--check")
    assert not plan["existing"]
    apply = ("--apply", "--reason", "initial configuration", "--confirm", plan["confirm"])
    assert run(*apply)["applied"]
    assert not run(*apply)["applied"]
