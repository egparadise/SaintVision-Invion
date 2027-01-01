"""Installer transactions on PG. The Linux workspace tests exercise the real TLS endpoint."""
import base64
from dataclasses import replace
from datetime import datetime, timezone
import hashlib
import json

import psycopg
import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from inv.sandbox import SandboxProfile
from inv.ids import new_id
from tools.provision_node_execution import provision, Refused
from test_regular_renewal_fence import scope

pytestmark = pytest.mark.postgres


class Node:
    capacity = 2000
    count = 0
    protocols = [1, 2]

    def response(self, proof, nonce):
        return dict(nodeId=proof.node_id, tenantId=proof.tenant_id, recoveryEpoch=proof.recovery_epoch,
                    profileVersion="training", nonce=nonce, observedAt=datetime.now(timezone.utc).isoformat())

    def resource_snapshot(self, proof, request, *, timeout):
        assert 0 < timeout <= 10
        return dict(self.response(proof, request["nonce"]), cpuCapacityMillis=self.capacity,
                    cpuBusyMillis=1, memoryCapacityBytes=2**30, memoryAvailableBytes=1024)

    def capabilities(self, proof, nonce):
        return dict(self.response(proof, nonce), limits=self.settings, protocols=self.protocols,
                    active=dict(executions=self.count), renewalKeys=[dict(keyId=self.kid, state="active")])


def test_initial_capacity(env):
    node = new_id("nod")
    scope(env, node)
    client = Node()
    with psycopg.connect(env.owner) as conn:
        data = dict(cpu=(new_id("res"), 1000), memory=(new_id("res"), 2**29))

        def run(**kw):
            return provision(conn, env.tenant, node, client, resources=data, **kw)

        token = run()["confirm"]
        args = dict(apply=True, confirm=token, reason="install")
        client.capacity = 999
        with pytest.raises(Refused, match="ABOVE_CAPACITY"):
            run(**args)
        client.capacity = 1500
        with pytest.raises(Refused, match="CHECK_AGAIN"):
            run(**args)
        client.capacity = 2000
        assert run(**args)["applied"]
        assert not run(**args)["applied"]
        data["cpu"] = (new_id("res"), 500)
        assert run()["blocked"]
        with pytest.raises(Refused, match="EXISTING"):
            run(**args)
        assert conn.execute("SELECT count(*) FROM public.audit_events WHERE target_id=%s", (node,)).fetchone() == (1,)
    with psycopg.connect(env.runtime) as conn, pytest.raises(Refused, match="INSTALLER_REQUIRED"):
        run()


def test_confirm_live_limits(env, tmp_path):
    scope(env)
    client = Node()
    key = Ed25519PrivateKey.generate().public_key()
    der = key.public_bytes(serialization.Encoding.DER, serialization.PublicFormat.SubjectPublicKeyInfo)
    client.kid = hashlib.sha256(der).hexdigest()[:16]
    profile = SandboxProfile("training", frozenset({"sha256:" + "a"*64}), frozenset({"/python"}),
                             max_cpu_millis=500, max_memory_bytes=2**26, renewable=True)
    client.settings = dict(maxConcurrent=2, maxCpuMillisPerExecution=500, maxMemoryBytesPerExecution=2**26)
    limits = tmp_path / "limits.json"
    limits.write_text(json.dumps(dict(protocols=[1, 2], **client.settings, renewalPublicKeys=[dict(
        publicKey=base64.b64encode(key.public_bytes_raw()).decode(), state="active")])))
    with psycopg.connect(env.owner) as conn:
        def run(profile=profile, **kw):
            return provision(conn, env.tenant, env.node, client, limits=limits, profile=profile, **kw)

        args = dict(apply=True, confirm=run()["confirm"], reason="activate")
        for field in ("max_cpu_millis", "max_memory_bytes"):
            larger = replace(profile, **{field: getattr(profile, field) + 1})
            for mode in ({}, args):
                with pytest.raises(Refused, match="PROFILE_EXCEEDS_NODE server=.*node=500mCPU/67108864B"):
                    run(profile=larger, **mode)
        with pytest.raises(Refused, match="CHECK_AGAIN"):
            run(profile=replace(profile, max_cpu_millis=499), **args)
        assert not run()["existing"]
        client.count = 1
        with pytest.raises(Refused, match="BUSY"):
            run(**args)
        client.count = 0
        client.protocols = [1]
        with pytest.raises(Refused, match="DIFFER"):
            run(**args)
        client.protocols = [1, 2]
        client.settings["maxConcurrent"] = 1
        with pytest.raises(Refused, match="DIFFER"):
            run(**args)
        client.settings["maxConcurrent"] = 2
        assert run(**args)["applied"]
        assert not run(**args)["applied"]
        assert run()["before"] == dict(protocol_max=2, max_concurrent=2, version=1)
