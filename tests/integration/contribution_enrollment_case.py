"""Disposable Linux rehearsal with real Go mTLS, PostgreSQL, owner API and screen sample route."""
from dataclasses import asdict
from functools import partial
import hashlib
from pathlib import Path
import select
import subprocess
from types import SimpleNamespace
from urllib.parse import urlsplit

import psycopg
from psycopg.rows import dict_row
import pytest

from s12_acceptance_case import (approval, call, deployment, first_sample, heartbeats, node_runtime,
                                 register_node_and_offer, remote, storage)
from contribution_journey import register, finish
import node_contribution_enrollment as enrollment
from node_fixed_files import storage_policy


@pytest.mark.postgres
def test_pending_through_screen_sample(deployment):
    a = deployment
    f = a.node
    register_node_and_offer(a)
    request = partial(call, a)
    cid = register(request, a.e.node)
    folder = Path("/contribution")
    file = folder / "data.bin"
    data = b"synthetic contributed bytes\n" * 64
    with file.open("xb") as stream:
        stream.write(data)
    host = dict(tenant=a.e.tenant, node=a.e.node, epoch=a.e.epoch)
    with psycopg.connect(a.e.owner, row_factory=dict_row) as conn:
        row, proof, status = enrollment.registration(conn.cursor(), host, cid)
        assert status == "pending"
    policy = f.path / "storage-policy.json"
    layout = dict(host, storage=dict(contributionId=cid, rootVersion=row["version"], endpoint=proof.endpoint))
    policy.write_bytes(storage_policy(layout, proof.version, proof.certificate_sha256))
    policy.chmod(0o600)
    args = list(f.daemon.args)
    args[args.index("--listen") + 1] = urlsplit(f.endpoint).netloc
    f.daemon.terminate()
    f.daemon.communicate(timeout=12)
    f.daemon = subprocess.Popen([*args, "--storage-policy", str(policy)], stdout=subprocess.PIPE,
                                stderr=subprocess.DEVNULL, text=True)
    assert select.select([f.daemon.stdout], [], [], 10)[0] and f.daemon.stdout.readline()
    with heartbeats(a):
        run = request("POST", a.base + "/runs", {}, status=201).json()["runId"]
        tls = f.client_files
        probe = SimpleNamespace(ca=tls["ca_file"], cert=tls["certificate_file"], key=tls["key_file"],
                                project=a.project, run=run, path=file.name, size=len(data), sha256="0"*64)
        plan = dict(registration=row, channel=asdict(proof))
        with pytest.raises(ValueError, match="signed sample differs"):
            enrollment.sample(proof, plan, probe)
        probe.sha256 = hashlib.sha256(data).hexdigest()
        assert enrollment.sample(proof, plan, probe).sample_healthy
        activated = request("POST", f"/v1/storage/contributions/{cid}/activation", {}, status=200)
        assert activated.json()["contribution"]["status"] == "active"
        finish(request, a.base, cid, len(data),
               lambda location: first_sample(a, folder, cid, row["version"], location, len(data)))
