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
    with linked_project(f.e, jwt, monkeypatch, WorkspaceAPI(f.e.db, f.working, f.runtime),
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
    import json
    import subprocess
    import time
    from dataclasses import replace
    import psycopg
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
    from inv.long_runs import RenewalWorker
    from inv.node_channels import provision_channel
    from inv.node_transport import NodeDelivery
    from inv.sessions import RenewalAuthority
    from test_node_delivery import start

    a, f = operated, operated.node
    f.daemon.terminate()
    f.daemon.communicate(timeout=12)
    key = Ed25519PrivateKey.generate()
    f.runtime.profile = replace(f.profile, renewable=True, max_timeout_seconds=90)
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
    import os,re
    mode=os.environ["LOAD"]
    failures=0
    def run_one(slow,turn):
        paused=False
        f.runtime.observe()
        program=b"import time\ntime.sleep(80)" if slow else b"from pathlib import Path\nPath('outputs').mkdir(exist_ok=True)\nPath('outputs/post_reconnect.txt').write_text('final-journey-post-reconnect-ok\\n', encoding='utf-8')\nprint('final-journey-post-reconnect-complete', flush=True)\n"
        run, body = new_request(a, files={"scripts/run_post_reconnect.py": program})
        body["workload"]["command"].append("scripts/run_post_reconnect.py")
        body["workload"]["resources"] = f.workload["resources"]
        prepared = prepare(a, run, body, status=201).json()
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
            while time.monotonic() - began < 85:
                status = worker.once(a.e.tenant, command_id=answer["commandId"])
                if status == "stopped":
                    break
                if slow and not paused and own(a,"SELECT node_state FROM inv.execution_sessions WHERE command_id=%s",(answer["commandId"],)) == [("running",)]:
                    paused=True
                    if mode=="restart":
                        f.daemon.kill()
                        f.daemon.wait(timeout=5)
                    time.sleep(51)
                    if mode=="restart":
                        f.repeat_listen=f.endpoint.removeprefix("https://")
                        start(f)
                        assert f.endpoint=="https://"+f.repeat_listen
                    f.runtime.observe()
                if not slow:
                    confirmed += sum(future.result(timeout=5) for future in renewer.sweep(a.e.tenant))
                time.sleep(.3)
            else:
                pytest.fail("renewable start did not finish")
        finally:
            renewer.close()
        got=own(a,"""SELECT s.node_state,s.ended_reason,s.stop_cause,s.acked_sequence,
            (r.envelope->>'exitCode')::integer,(r.envelope->>'processStarted')::boolean,
            (SELECT count(*) FROM inv.resource_leases l WHERE l.run_id=s.run_id AND released_at IS NULL)
            FROM inv.execution_sessions s LEFT JOIN inv.node_stop_receipts r USING(tenant_id,command_id)
            WHERE s.command_id=%s""",(answer["commandId"],))
        state=call(a,"GET",f"{a.base}/runs/{run}",status=200).json()["state"]
        diag=(f.path / f"node-stderr-{f.daemon_starts}.log").read_text(errors="replace")
        print("frame",re.findall(r"^local-frame [-0-9]+ [0-9]+ [0-9]+ (?:true|false)$",diag,re.M)[-1:],flush=True)
        print("successor-sample",turn,slow,got,state,round(time.monotonic()-began,2),re.findall(r"^supervisor125:[a-z_]{1,22}$",diag,re.M)[-1:],flush=True)
        if slow:
            assert got[0][2]=="renewal_expired" and got[0][-1]==0
            return True
        result=call(a,"GET",f"/v1/runs/{run}/result",status=200).json()
        stop=result.get("stopReceipt") or {}
        print("receipt", stop.get("exitCode"),stop.get("processStarted"),stop.get("reason"),flush=True)
        return state=="succeeded" and result["sealed"]
    for turn in range(5):
        run_one(True,turn)
        for j in range(3):
            failures+=not run_one(False,turn)
    assert failures==0
