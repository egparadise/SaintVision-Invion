"""A registered model through the delivery worker as it is deployed.

The worker here is ``inv.worker.main`` with its two configuration files and its own
Database: nothing in this file hands it a registry policy. The Node, mTLS and Docker
are real and isolated; this is not physical-PC acceptance.
"""

from functools import partial
import hashlib
import json
import sys
from uuid import uuid4

import psycopg
import pytest
import inv.model_execution_registry as execution_registry
import inv.worker as worker_module
from inv.errors import DomainError
from inv.model_manifest import canonical
from inv.model_registry_binding import ModelRegistryBindingStore
from inv.model_registry_config import configured_registry_policy
from measurement_support import insert_measurement_psycopg
from saintvision.ids import new_id
from test_approvals import approval, count
from test_model_node import enqueue_model, model_extra, model_node, run
from test_node_delivery import remote
from test_node_runtime import node_runtime, active, container
from test_snapshots import storage
from test_workspace_start import first

pytestmark = [
    pytest.mark.postgres,
    pytest.mark.skipif(sys.platform != "linux", reason="Real Linux Node model execution"),
]


@pytest.fixture
def registered(model_node):
    """The control plane's side: a released registry version, bound, approved and queued."""
    a = model_node
    a.setting = {
        "version": "worker:1",
        "allowed": [
            {
                "licensePolicy": a.body["licensePolicy"],
                "classification": a.body["classification"],
            }
        ],
    }
    model, version = new_id("model"), new_id("model_version")
    with psycopg.connect(a.e.owner) as c:
        c.execute(
            "INSERT INTO public.models(tenant_id,project_id,model_id,name) VALUES(%s,%s,%s,%s)",
            (a.e.tenant, a.e.project, model, uuid4().hex),
        )
        measured = insert_measurement_psycopg(
            c,
            tenant_id=a.e.tenant,
            model_version_id=version,
            sha256=a.body["contentHash"],
            byte_size=a.body["totalBytes"],
            project_id=a.e.project,
            uri="inv://models/synthetic@1",
        )
        c.execute(
            """INSERT INTO public.model_versions(tenant_id,model_id,model_version_id,version,
            stage,content_sha256,byte_size,uri,verified_at,verified_measurement_id,retention_pinned_until)
            VALUES(%s,%s,%s,'registered','released',%s,%s,'inv://synthetic',
            clock_timestamp()-interval '1 second',%s,clock_timestamp()+interval '1 hour')""",
            (
                a.e.tenant,
                model,
                version,
                a.body["contentHash"],
                a.body["totalBytes"],
                measured,
            ),
        )
    policy = configured_registry_policy(a.setting)
    a.e.db.registry_binding_policy = policy
    ModelRegistryBindingStore(a.e.db, policy).bind(
        a.principal,
        a.e.project,
        version,
        a.body["modelId"],
        a.body["version"],
        manifest_hash=hashlib.sha256(canonical(a.body)).hexdigest(),
    )
    a.model_runtime.prepare = partial(a.model_runtime.prepare, registry_version_id=version)
    enqueue_model(a)
    yield a
    a.e.db.registry_binding_policy = None


@pytest.fixture
def deployed_worker(registered, monkeypatch, capsys):
    """Run the worker's own entry point once; report its outcome and any registry refusal."""
    a = registered
    refusals = []
    original = execution_registry.current_registry

    def observed(*args):
        try:
            return original(*args)
        except DomainError as error:
            refusals.append(error.code)
            raise

    monkeypatch.setattr(execution_registry, "current_registry", observed)

    def write(name, value):
        path = a.path / name
        path.write_text(json.dumps(value, default=str), "utf-8")
        path.chmod(0o600)
        return str(path)

    def once(api):
        monkeypatch.setenv(
            "INV_WORKER_CONFIG",
            write("worker.json", {"tenantId": a.e.tenant, "tls": a.client_files}),
        )
        if api is None:
            monkeypatch.delenv("INV_API_CONFIG", raising=False)
        else:
            monkeypatch.setenv("INV_API_CONFIG", write("api.json", api))
        monkeypatch.setenv("INV_RUNTIME_DSN", a.e.runtime)
        monkeypatch.setenv("INV_RECOVERY_EPOCH", a.e.epoch)
        monkeypatch.setattr(sys, "argv", ["inv.worker", "--once"])
        capsys.readouterr()
        worker_module.main()
        return capsys.readouterr().out.strip(), refusals

    return a, once


def receipt(a):
    with a.e.db.transaction(a.e.tenant) as c:
        return c.execute(
            "SELECT envelope FROM inv.node_stop_receipts WHERE command_id=%s",
            (a.command["commandId"],),
        ).fetchone()["envelope"]


def test_deployed_worker_starts_a_registered_model(deployed_worker):
    a, once = deployed_worker
    outcome, refusals = once({"modelRegistryPolicy": a.setting})
    assert refusals == []
    assert outcome == "stopped"
    stopped = receipt(a)
    assert stopped["processStarted"] is True and stopped["exitCode"] == 0
    assert run(a)["state"] == "running" and count(a, "execution_attempts") == 1
    assert active(a) == 0 and container(a) is None


@pytest.mark.parametrize("case", ["no-api-configuration", "no-policy", "other-policy"])
def test_worker_without_the_bound_policy_never_starts_a_registered_model(deployed_worker, case):
    a, once = deployed_worker
    api = {
        "no-api-configuration": None,
        "no-policy": {},
        "other-policy": {"modelRegistryPolicy": {**a.setting, "version": "worker:2"}},
    }[case]
    outcome, refusals = once(api)
    if case != "other-policy":
        assert refusals == ["MODEL-0008"]
    assert outcome == "stopped" and run(a)["state"] == "failed"
    assert receipt(a)["processStarted"] is False
    assert count(a, "execution_attempts") == 0
    assert active(a) == 0 and container(a) is None


@pytest.mark.parametrize("value", [None, {}, {"version": "worker:1", "allowed": []}])
def test_worker_refuses_to_serve_with_an_invalid_policy(deployed_worker, value):
    a, once = deployed_worker
    with pytest.raises(SystemExit, match="Explicit delivery worker configuration unavailable"):
        once({"modelRegistryPolicy": value})
    with a.e.db.transaction(a.e.tenant) as c:
        delivery = c.execute(
            "SELECT phase,attempts FROM inv.execution_deliveries WHERE command_id=%s",
            (a.command["commandId"],),
        ).fetchone()
    assert delivery == {"phase": "queued", "attempts": 0}
    assert run(a)["state"] == "scheduled" and count(a, "node_stop_receipts") == 0
