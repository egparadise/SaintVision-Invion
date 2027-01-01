"""A linked project's first work: requested, approved by two people and run on a real Node."""

import base64
import sys

import pytest

from business_start_support import approve, call, execution, linked_project, new_request, own, prepare, readiness
from inv.dispatch import DeliveryWorker
from provision_project_execution import Refused
from inv.object_store import LocalObjectStore, ObjectStoreRegistry
from inv.workspace_api import WorkspaceAPI
from test_node_delivery import remote  # noqa: F401
from test_node_runtime import active, node_runtime  # noqa: F401
from test_approvals import approval  # noqa: F401
from test_snapshots import storage  # noqa: F401
from test_workspace_start import first  # noqa: F401

pytestmark = [
    pytest.mark.postgres,
    pytest.mark.skipif(sys.platform != "linux", reason="Linux first Workspace execution"),
]


@pytest.fixture
def operated(first, monkeypatch, tmp_path):  # noqa: F811
    """The real Node of the first-start suite, in a project linked by its operator."""
    f = first
    # The operator's observation loop keeps the heartbeat that the screen's reading needs.
    f.runtime.observe()
    from jwt_support import jwt_fixture
    realm = tmp_path / "business"
    realm.mkdir()
    jwt = jwt_fixture(realm, f.e.tenant, issuer=f"https://synthetic-idp.invalid/{f.e.tenant}")
    from inv.workspace_recovery import WorkspaceRecovery
    from inv.workspace_files import RestoreGenerations
    root = tmp_path / "restore"
    root.mkdir(mode=0o700)
    api = WorkspaceAPI(f.e.db, f.working, f.runtime)
    api.recovery = WorkspaceRecovery(f.storage, RestoreGenerations(root))
    with linked_project(f.e, jwt, monkeypatch, api,
                        object_stores=ObjectStoreRegistry([LocalObjectStore(f.storage.provider)])) as a:
        a.node, a.memory, a.run = f, f.memory, None
        yield a


def test_work_requested_with_shown_values_runs_on_the_node(operated):
    a = operated
    f = a.node
    assert readiness(a)["canPrepare"] is True
    program = b"print('started by a person')\n"
    run, body = new_request(a, files={"src/app.py": program})
    body["workload"]["command"].append("src/app.py")
    body["workload"]["resources"] = f.workload["resources"]
    body["workload"]["timeoutSeconds"] = 10
    prepared = prepare(a, run, body, status=201).json()
    request = {"startId": body["startId"], "approvalId": prepared["approval"]["approvalId"],
               "expectedVersion": prepared["run"]["version"]}
    assert call(a, "POST", f"{a.base}/runs/{run}/start/enqueue", request).status_code == 403
    approve(a, prepared["approval"])
    call(a, "POST", f"{a.base}/runs/{run}/start/enqueue", request, status=202)
    # The operator cannot take the Node away while it holds this project's work.
    with pytest.raises(Refused) as busy:
        execution(a, unassign=a.e.node)
    assert [b["code"] for b in busy.value.blockers] == ["NODE_BUSY"]
    worker = DeliveryWorker(a.e.db, f.delivery, output_provider=f.storage.provider)
    assert worker.once(a.e.tenant) == "stopped"
    assert call(a, "GET", f"{a.base}/runs/{run}", status=200).json()["state"] == "succeeded"
    result = call(a, "GET", f"/v1/runs/{run}/result", status=200).json()
    assert result["sealed"] is True, result
    assert own(a, "SELECT count(*) FROM inv.business_runs WHERE run_id=%s", (run,)) == [(1,)]
    assert own(a, "SELECT count(*) FROM inv.resource_leases WHERE run_id=%s AND released_at IS NULL", (run,)) == [(0,)]
    check_model_lineage(a, run)
    assert execution(a, unassign=a.e.node)["applied"] is True
    assert readiness(a)["blockedBy"] == ["node_not_in_project"]
    assert base64.b64encode(program).decode() not in str(result)


@pytest.mark.parametrize("env", ["empty_resources"], indirect=True)
def test_screen_renewable_python_work(operated):
    import time
    from inv.long_runs import RenewalWorker
    from inv.node_transport import NodeDelivery
    from inv.sessions import RenewalAuthority

    a, f = operated, operated.node
    key = renewable_node(a)
    program = b"import time\ntime.sleep(22)\nprint('renewal-continuity-complete')\n"
    run, body = new_request(a, files={"src/app.py": program})
    body["workload"]["command"].append("src/app.py")
    body["workload"]["resources"] = f.workload["resources"]
    from dataclasses import replace
    # A later server configuration change must not bypass the live per-run limit.
    f.runtime.profile = replace(f.runtime.profile, max_cpu_millis=1000, max_memory_bytes=2**29)
    for field in ("cpuMillis", "memoryBytes"):
        resources = dict(f.workload["resources"])
        resources[field] += 1
        body["workload"]["resources"] = resources
        error = prepare(a, run, body, key="same-prepare", status=422).json()
        assert error["code"] == "SANDBOX-0002" and "500 mCPU, 67108864" in error["detail"]
        for table in ("business_runs", "workspace_starts", "approval_requests"):
            assert own(a, f"SELECT count(*) FROM inv.{table} WHERE run_id=%s", (run,)) == [(0,)]
    body["workload"]["resources"] = f.workload["resources"]
    prepared = prepare(a, run, body, key="same-prepare", status=201).json()
    assert prepare(a, run, body, key="same-prepare", status=201).json() == prepared
    request = {"startId": body["startId"], "approvalId": prepared["approval"]["approvalId"],
               "expectedVersion": prepared["run"]["version"]}
    approve(a, prepared["approval"])
    answer = call(a, "POST", f"{a.base}/runs/{run}/start/enqueue", request, status=202).json()
    authority = RenewalAuthority((key,), frozenset({f.runtime.policy_version}), frozenset({f.profile.version}))
    delivery = NodeDelivery(a.e.db, f.client, authority=authority)
    worker = DeliveryWorker(a.e.db, delivery, output_provider=f.storage.provider)
    renewer = RenewalWorker(a.e.db, f.client, delivery.channels, authority)
    began = time.monotonic()
    confirmed = 0
    try:
        while time.monotonic() - began < 45:
            status = worker.once(a.e.tenant, command_id=answer["commandId"])
            if status == "stopped":
                break
            confirmed += sum(future.result(timeout=5) for future in renewer.sweep(a.e.tenant))
            time.sleep(.3)
        else:
            pytest.fail("renewable start did not finish")
    finally:
        renewer.close()
    assert time.monotonic() - began >= 22 and confirmed >= 1
    assert own(a, "SELECT acked_sequence >= 2, node_state FROM inv.execution_sessions WHERE command_id=%s",
               (answer["commandId"],)) == [(True, "stopped")]
    assert call(a, "GET", f"{a.base}/runs/{run}", status=200).json()["state"] == "succeeded"
    assert call(a, "GET", f"/v1/runs/{run}/result", status=200).json()["sealed"]
    assert own(a, "SELECT count(*) FROM inv.execution_attempts WHERE run_id=%s", (run,)) == [(1,)]


def check_model_lineage(a, run):
    model = call(a, "POST", a.base + "/models", {"name": "training", "task": "ranking"},
                 "alice", status=201).json()["modelId"]
    root = f"{a.base}/models/{model}/versions"
    digest = "c" * 64
    registered = call(a, "POST", root, {"version": "1.0.0", "contentSha256": digest, "byteSize": 3,
                                       "producedByRunId": run}, "alice", status=201).json()
    path = root + "/1.0.0/deployment-approvals"
    decision = call(a, "POST", path, {"environment": "lab", "contentSha256": digest}, status=201).json()
    for i, actor in enumerate(("alice", "bob"), 1):
        vote = call(a, "POST", path + "/" + decision["approvalId"] + "/votes",
                    {"approvalDigest": decision["approvalDigest"]}, actor, status=201)
        assert vote.json()["voteCount"] == i
    response = call(a, "GET", root + "/1.0.0/lineage", actor="alice", status=200)
    assert "approval" not in response.json()["missing"]
    assert response.json()["producedByRunId"] == run
    assert registered["modelVersionId"] == response.json()["modelVersionId"]


def renewable_node(operated):
    import json
    import subprocess
    from dataclasses import replace
    import psycopg
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
    from inv.node_channels import provision_channel
    from test_node_delivery import start

    a, f = operated, operated.node
    f.daemon.terminate()
    f.daemon.communicate(timeout=12)
    key = Ed25519PrivateKey.generate()
    f.runtime.profile = replace(f.profile, renewable=True, max_timeout_seconds=90,
                                          max_cpu_millis=500, max_memory_bytes=64 * 1024**2)
    limits = f.path / "limits.json"
    limits.write_text(json.dumps(dict(
        protocols=[1, 2], maxConcurrent=1, totalCpuMillis=1000,
        maxCpuMillisPerExecution=500, totalMemoryBytes=1024**3,
        maxMemoryBytesPerExecution=64*1024**2, maxWallSeconds=600,
        maxLeaseWindowSeconds=50, renewalPublicKeys=[dict(
            state="active", publicKey=base64.b64encode(key.public_key().public_bytes_raw()).decode())])))
    subprocess.run(["sudo", "chown", "root:root", str(limits)], check=True)
    f.args.extend(["--limits", str(limits)])
    start(f)
    with psycopg.connect(a.e.owner) as conn:
        provision_channel(conn, f.node, epoch=a.e.epoch, endpoint=f.endpoint,
                          certificate_der=f.server_cert.der, expected_version=2)
    f.runtime.observe()
    assert "long_runs_unsupported" in readiness(a)["blockedBy"]
    from node_provision_support import operate
    operate(f, "--limits", str(limits))
    view = readiness(a)
    assert view["canPrepare"] and view["profile"]["renewable"]
    return key
