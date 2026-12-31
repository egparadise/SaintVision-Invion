"""ADR-044. A real linked Workspace, two durable savepoints and a new approved attempt."""

import json
import os
import subprocess
import sys
import time
from uuid import uuid4

from cryptography.hazmat.primitives.serialization import Encoding, PrivateFormat, NoEncryption
import pytest

from business_start_support import approve, call, new_request, own, prepare
from inv.workspace_files import decode_snapshot
from test_business_start_node import (
    operated,
    renewable_node,
    first,
    remote,
    storage,
    node_runtime,
    approval,
)  # noqa: F401

pytestmark = [
    pytest.mark.postgres,
    pytest.mark.skipif(sys.platform != "linux", reason="Linux Workspace Node"),
]


PROGRAM = b"""import base64,hashlib,json,time
from pathlib import Path
root = Path('/tmp/inv-checkpoint-v1')
root.mkdir(mode=0o700)
def entry(name, data):
    return dict(path=name, executable=False, sizeBytes=len(data),
                sha256=hashlib.sha256(data).hexdigest(), dataBase64=base64.b64encode(data).decode())
progress = Path('progress')
if progress.exists():
    n,total = map(int,progress.read_text().split())
else:
    n,total = 0,0
for i in range(n+1,101):
    total += i*i
    if i in (20,40) and not Path('continuous').exists():
        files = [entry('app.py',Path(__file__).read_bytes()),entry('inv-checkpoint-v1.enabled',b'1'),
                 entry('progress',f'{i} {total}'.encode())]
        raw = json.dumps(dict(format='workspace-snapshot:1',workspaceId='WORKSPACE',
            directories=[],files=files),sort_keys=True,separators=(',',':')).encode()
        seq = str(i//20)
        (root/(seq+'.json')).write_bytes(raw)
        temp = root/'publishing'
        temp.write_text(hashlib.sha256(raw).hexdigest())
        temp.rename(root/(seq+'.ready'))
        if i == 40:
            (root/'3.json').write_bytes(raw[:10])
            time.sleep(80)
Path('result').write_text(str(total))
Path('started-at').write_text(str(n))
"""


def worker_env(a, key, root):
    f = a.node
    private = root / "renew.pem"
    private.write_bytes(key.private_bytes(Encoding.PEM, PrivateFormat.PKCS8, NoEncryption()))
    private.chmod(0o600)
    config = root / "worker.json"
    config.write_text(
        json.dumps(
            dict(
                tls=f.client_files,
                tenantId=str(a.e.tenant),
                outputRoot=str(f.storage.provider.root),
                renewal=dict(
                    keyFiles=[str(private)],
                    policyVersions=[f.runtime.policy_version],
                    profileVersions=[f.profile.version],
                ),
            ),
            default=str,
        )
    )
    config.chmod(0o600)
    return dict(
        os.environ,
        PYTHONPATH=os.pathsep.join(sys.path),
        INV_WORKER_CONFIG=str(config),
        INV_RUNTIME_DSN=a.e.runtime,
        INV_RECOVERY_EPOCH=str(a.e.epoch),
    )


def dispatch(a, continuous=False):
    files = {
        "app.py": PROGRAM.replace(b"WORKSPACE", a.workspace.encode()),
        "inv-checkpoint-v1.enabled": b"1",
    }
    if continuous:
        files["continuous"] = b"1"
    run, body = new_request(a, files=files)
    body["workload"]["command"].append("app.py")
    body["workload"]["resources"] = a.node.workload["resources"]
    prepared = prepare(a, run, body, status=201).json()
    approve(a, prepared["approval"])
    request = dict(
        startId=body["startId"],
        approvalId=prepared["approval"]["approvalId"],
        expectedVersion=prepared["run"]["version"],
    )
    path = f"{a.base}/runs/{run}"
    call(a, "POST", path + "/start/enqueue", request, status=202)
    return run, path, body["workload"]


def until(a, env, path, target, seconds):
    # Each invocation is a new control-plane worker process. No renewal sweeper
    # remains alive across process exits. The Node must stop on its own.
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        a.node.runtime.observe()
        outcome = subprocess.run(
            [sys.executable, "-m", "inv.worker", "--once"],
            env=env,
            check=True,
            timeout=25,
            capture_output=True,
            text=True,
        )
        current = call(a, "GET", path, status=200).json()
        if current["state"] == target:
            return current
        assert current["state"] in {"running", "scheduled", "verifying"}, (current, outcome.stdout)
        time.sleep(1)
    pytest.fail(f"Did not reach {target}")


def result(a, run, attempt, step):
    raw = a.node.storage.restore(a.e.tenant, a.project, run, attempt, step)
    return decode_snapshot(raw, a.workspace)[1]


@pytest.mark.parametrize("env", ["empty_resources"], indirect=True)
def test_two_published_checkpoints_restart_and_fresh_approval(operated, tmp_path):
    a = operated
    env = worker_env(a, renewable_node(a), tmp_path)
    run, path, workload = dispatch(a)
    state = until(a, env, path, "recovering", 95)
    assert state["attempt"] == 1
    assert own(
        a,
        "SELECT count(*) FROM inv.resource_leases WHERE run_id=%s AND released_at IS NULL",
        (run,),
    ) == [(0,)]
    assert own(a, "SELECT count(*) FROM inv.checkpoints WHERE run_id=%s", (run,)) == [(2,)]
    source = call(a, "GET", path + "/start", status=200).json()
    point = source["liveCheckpoint"]
    assert source["businessRun"] and point["sequence"] == 2 and point["uncollectedExcluded"]
    version = state["version"]
    restore = path + "/restores/" + str(uuid4())
    view = call(
        a,
        "POST",
        restore,
        dict(
            workspaceId=a.workspace,
            sourceAttempt=1,
            stepId=point["stepId"],
            expectedVersion=version,
        ),
        status=201,
    ).json()
    assert point["sha256"] == view["sha256"]
    checkout = str(uuid4())
    call(a, "POST", restore + "/checkouts/" + checkout, dict(expectedVersion=version), status=201)
    data = dict(
        checkoutId=checkout,
        resumeId=str(uuid4()),
        stepId="next",
        workload=workload,
        expectedVersion=version,
    )
    call(a, "POST", path + "/resume/prepare", data, status=403)
    lock = call(
        a,
        "POST",
        f"/v1/workspaces/{a.workspace}/edit-lock",
        dict(projectId=a.project, runId=run, checkoutId=checkout, expectedVersion=version),
        status=201,
    ).json()
    binding = call(
        a,
        "POST",
        f"/v1/runs/{run}/bindings",
        dict(projectId=a.project, lockId=lock["lockId"], prepare=data),
        status=201,
    ).json()
    assert binding["approval"]["approvalId"] != source["approval"]["approvalId"]
    approval_url = f"{a.base}/approvals/{binding['approval']['approvalId']}"
    comparison = call(a, "GET", approval_url + "/changes", actor="alice", status=200).json()
    assert comparison["comparable"] and comparison["files"] == comparison["directories"] == []
    assert comparison["source"] == dict(attempt=1, stepId=point["stepId"], sha256=point["sha256"])
    assert comparison["actionDigest"] == binding["approval"]["actionDigest"]
    assert comparison["inputSha256"] == point["sha256"]
    enqueue = "/v1/bindings/" + binding["bindingId"] + "/enqueue"
    call(a, "POST", enqueue, {}, status=403)
    approve(a, binding["approval"])
    key = uuid4().hex
    response = call(a, "POST", enqueue, {}, key=key, status=202).json()
    assert call(a, "POST", enqueue, {}, key=key, status=202).json() == response
    assert until(a, env, path, "succeeded", 45)["attempt"] == 2
    assert own(
        a,
        "SELECT count(DISTINCT command_id),count(*) FROM inv.execution_attempts WHERE run_id=%s",
        (run,),
    ) == [(2, 2)]
    assert own(a, "SELECT count(*) FROM inv.result_completions WHERE run_id=%s", (run,)) == [(1,)]
    assert own(
        a,
        "SELECT count(*) FROM inv.outbox WHERE run_id=%s AND event_type='inv.execution.delivery_reserved' AND payload->>'operation'='execute'",
        (run,),
    ) == [(2,)]
    assert (
        own(
            a,
            """SELECT count(*),count(DISTINCT lease_id),count(DISTINCT stop_receipt)
                FROM inv.resource_leases WHERE run_id=%s AND released_at IS NOT NULL""",
            (run,),
        )
        == [(4, 4, 2)]
    )
    assert (
        own(
            a,
            """SELECT count(*) FROM inv.node_stop_receipts r
                JOIN inv.execution_attempts a USING(tenant_id,command_id)
                WHERE a.run_id=%s AND r.peer_sha256 IS NOT NULL AND r.channel_version IS NOT NULL""",
            (run,),
        )
        == [(2,)]
    )
    resumed = result(a, run, 2, "next")
    assert resumed["started-at"] == b"40"
    call(a, "POST", "/v1/bindings/" + binding["bindingId"] + "/reconcile", {}, status=200)
    baseline, route, _ = dispatch(a, continuous=True)
    until(a, env, route, "succeeded", 45)
    original = result(a, baseline, 1, "first")
    assert original["started-at"] == b"0"
    assert resumed["result"] == original["result"] == b"338350"


@pytest.fixture
def without_checkpoint_label(operated):
    """Keep the local filesystem and other capabilities, omit only the checkpoint label."""
    from dataclasses import replace

    f = operated.node
    source = next(iter(f.profile.images))
    name = "inv-checkpoint-test:" + uuid4().hex
    base = name + "-base"
    recipe = f"""FROM scratch
COPY --from={base} / /
LABEL ai.saintvision.supervisor="deadline-v1"
LABEL ai.saintvision.output="bounded-streams-v1"
LABEL ai.saintvision.workspace="snapshot-tmpfs-v1"
LABEL ai.saintvision.terminal="pty-v1"
USER 65532:65532
ENTRYPOINT ["/inv-supervisor"]
"""
    subprocess.run(["docker", "image", "tag", source, base], check=True, timeout=10)
    try:
        subprocess.run(
            ["docker", "build", "--network=none", "--pull=false", "-t", name, "-"],
            input=recipe, text=True, check=True, timeout=90,
        )
        try:
            image = json.loads(subprocess.check_output(["docker", "image", "inspect", name], timeout=10))[0]
            assert "ai.saintvision.checkpoint" not in image["Config"]["Labels"]
            digest = image["Id"]
            f.profile = replace(f.profile, images=frozenset({digest}))
            f.args[f.args.index("--image") + 1] = digest
            f.workload["imageDigest"] = digest
            yield operated, digest
        finally:
            subprocess.run(["docker", "image", "rm", name], check=True, timeout=30)
    finally:
        subprocess.run(["docker", "image", "rm", base], check=True, timeout=30)


@pytest.mark.parametrize("env", ["empty_resources"], indirect=True)
def test_unlabelled_image_is_refused_before_start(without_checkpoint_label, tmp_path):
    a, image = without_checkpoint_label
    env = worker_env(a, renewable_node(a), tmp_path)
    f = a.node
    channel = f.delivery.channels.snapshot(f.node)
    assert f.client.checkpoint_support(channel, image) == {"imageDigest": image, "supported": False}
    run, path, _ = dispatch(a)
    until(a, env, path, "cancelled", 30)
    route = f"/v1/runs/{run}/result"
    result = call(a, "GET", route, status=200).json()
    assert result["evidence"]["action"] == "before-execution.checkpoint-unsupported"
    assert result["evidence"]["result"] == "denied"
    end = time.monotonic() + 30
    while result["resourceReleasePending"] and time.monotonic() < end:
        subprocess.run([sys.executable, "-m", "inv.worker", "--once"], env=env,
                       check=True, timeout=25, capture_output=True)
        result = call(a, "GET", route, status=200).json()
        time.sleep(.3)
    assert result["resourceReleasePending"] is False
    assert result["stopReceipt"]["processStarted"] is False
    assert result["evidence"]["action"] == "before-execution.checkpoint-unsupported"
    assert result["output"] is None and not result["executionConfirmed"]
