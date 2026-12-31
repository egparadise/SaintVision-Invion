"""Additional source checks for the measured sign-off path."""
import datetime as dt
import hashlib
from copy import deepcopy
from types import SimpleNamespace

import pytest

from saintvision.services.release_observation import Difference, deployment, fingerprint, original

NOW = dt.datetime(2027, 1, 1, tzinfo=dt.timezone.utc)
START = NOW - dt.timedelta(hours=1)
END = NOW - dt.timedelta(minutes=10)


def site():
    names = ["control-plane", "observer", "worker", "postgres", "minio"]
    images = {name: "sha256:" + fingerprint(name) for name in names}
    current = dict(images=images, source="a"*40, policy="b"*64, targets="c"*64)
    before = dict(deployment=current, instances={
        name: dict(id=fingerprint(name), started=START.isoformat()) for name in names})
    window = dict(before=before, after=deepcopy(before), start=START.isoformat(), end=END.isoformat())
    parts = [dict(kind="image", name=k, digest=v) for k, v in images.items()]
    parts.append(dict(kind="source", name=current["source"], digest=hashlib.sha256(b"a"*40).hexdigest()))
    parts.append(dict(kind="observation", name="bounded-deployment-v1", digest=fingerprint(window)))
    release = SimpleNamespace(components=parts, component_count=len(parts), created_at=NOW,
                              manifest_sha256=fingerprint(parts), policy_registry_sha256="b"*64,
                              target_registry_file_sha256="c"*64)
    return window, deepcopy(current), release


@pytest.mark.parametrize("change", ["policy", "targets", "source", "image", "restart", "expired", "absent"])
def test_deployment_change_refuses(change):
    window, current, release = site()
    assert deployment(window, current, release, NOW) == (START, END)
    now = NOW
    if change == "expired":
        now += dt.timedelta(days=14)
    elif change == "absent":
        release.components.pop()
    elif change == "image":
        current["images"]["worker"] = "sha256:" + "f"*64
    elif change == "restart":
        window["after"]["instances"]["worker"]["started"] = END.isoformat()
    else:
        current[change] = "f"*len(current[change])
    with pytest.raises(Difference):
        deployment(window, current, release, now)


@pytest.mark.parametrize("change", ["source", "receipt", "project", "digest", "start", "end", "missing"])
def test_bound_original_change_refuses(change):
    e = dict(tenantId="t", runId="r", evidenceId="e", result="succeeded", outputSha256="a"*64)
    n = dict(tenantId="t", runId="r", projectId="p", nodeId="n", receiptId="s", commandId="c",
             reason="exited", output=dict(sha256=e["outputSha256"]), processStarted=True, stopped=True, exitCode=0)
    commitment = fingerprint(dict(command="c", object="obj", evidence=e))
    origin = dict(origin="transcribed-from-inv.evidence", author="u", projectId="p", runId="r",
                  receiptId="s", receiptSha256=fingerprint(n), outputSha256=e["outputSha256"],
                  sourceEvidenceId="e", sourceSha256=fingerprint(e), commitmentSha256=commitment)
    row = SimpleNamespace(created_at=START, completed_at=END, actual="a"*64, envelope_sha256="a"*64,
                          receipt=n, envelope=e, prepared=deepcopy(e), actor_id="u", origin=origin,
                          project_id="p", run_id="r", commitment=commitment, object_id="obj",
                          command_id="c", node_id="n", receipt_id="s", content_hash=fingerprint(n))
    original(row, "t", START, END)
    if change == "source":
        e["outputSha256"] = "b"*64
    elif change == "receipt":
        n["stopped"] = False
    elif change == "project":
        row.project_id = "another"
    elif change == "digest":
        row.actual = "c"*64
    elif change == "start":
        row.created_at -= dt.timedelta(microseconds=1)
    elif change == "end":
        row.completed_at += dt.timedelta(microseconds=1)
    else:
        row = None
    with pytest.raises(Difference):
        original(row, "t", START, END)
