"""No release, profile or authority may be substituted by a CLI value."""
from copy import deepcopy
import json
from pathlib import Path

import pytest

from tools import founding_execution as f


SHA = "a"*40


def images(tmp_path, monkeypatch, *, omit=None):
    monkeypatch.setattr(f, "secure", lambda path: path)
    data = dict(sha=SHA)
    for name in ("node", "workload"):
        label = f"reviewed-{name}-linux-amd64"
        item = dict(revision=SHA, tag=f"localhost/sv-{name}-candidate:{SHA}", platform="linux/amd64",
                    archive="b"*64, imageId="sha256:"+"c"*64, manifest="sha256:"+"d"*64,
                    executable="e"*64, python="f"*64)
        if name == "workload" and omit:
            del item[omit]
        raw = json.dumps(item).encode()
        (tmp_path / label).mkdir()
        (tmp_path / label / "evidence.json").write_bytes(raw)
        data[label] = dict(item, evidenceSHA256=f.digest(raw))
    index = json.dumps(data).encode()
    (tmp_path / "images.json").write_bytes(index)
    return f.digest(index)


def test_release_image_missing_is_not_a_manual_override(tmp_path, monkeypatch):
    with pytest.raises(f.Refused, match="INVALID_RELEASE_IMAGE"):
        f.release(tmp_path, SHA, images(tmp_path, monkeypatch, omit="imageId"))


def test_profile_from_evidence_matches_reviewed_bytes_only(tmp_path, monkeypatch):
    pin = images(tmp_path, monkeypatch)
    _, item = f.release(tmp_path, SHA, pin)
    template = json.loads((f.ROOT / f.PROFILE).read_bytes())
    profile = dict(template, images=[item["manifest"]])
    baseline = f.fingerprint(dict(default=profile, destinations=[profile]*4))
    assert f.approved_profile(template, item, baseline) == profile
    with pytest.raises(f.Refused, match="BASELINE"):
        f.approved_profile(template, item, "0"*64)
    with pytest.raises(f.Refused, match="BASELINE"):
        f.approved_profile(dict(template, max_cpu_millis=501), item, baseline)
    with pytest.raises(f.Refused, match="PIN"):
        f.release(tmp_path, SHA, "0"*64)
    (tmp_path / "reviewed-node-linux-amd64" / "evidence.json").write_bytes(b"{}")
    with pytest.raises(f.Refused, match="EVIDENCE"):
        f.release(tmp_path, SHA, pin)


def test_policy_conflict_shows_both_values_and_never_rewrites():
    nodes = {slot: dict(nodeId=slot, profile=dict(version="training"), resources={
        k:f.resource_id("tenant/epoch", slot, k) for k in ("cpu","memory")}) for slot in f.SLOTS}
    assert len({v for r in nodes.values() for v in r["resources"].values()}) == 10
    rows = [dict(deepcopy(row), policyVersion="work:1") for row in nodes.values()]
    api = dict(identity=dict(tenant_id="t"), workspace=dict(rows[0], destinations=rows[1:]))
    worker = dict(tenantId="t", renewal=dict(profileVersions=["training"], policyVersions=["work:1"]))
    assert len(f.verify_settings(api, worker, "t", nodes)) == 5
    rows[-1]["policyVersion"] = "work:2"
    old = deepcopy(api)
    with pytest.raises(f.Refused, match="work:2.*work:1"):
        f.verify_settings(api, worker, "t", nodes)
    assert api == old


@pytest.mark.parametrize("old", [None, dict(protocol_max=1, max_concurrent=1), dict(protocol_max=2, max_concurrent=2)])
def test_limits_are_required_and_never_created(old):
    plan = dict(before=old, after=dict(protocol_max=2, max_concurrent=1), confirm="not-authority")
    with pytest.raises(f.Refused, match="protocol_max=2 and max_concurrent=1"):
        f.check_limits("node1", plan)
    f.check_limits("node1", dict(plan, before=plan["after"], confirm=None))
