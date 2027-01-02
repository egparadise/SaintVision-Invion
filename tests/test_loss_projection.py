"""Pure projection tests. Real departure evidence is checked in the hosted trial."""
from copy import deepcopy
import json
from pathlib import Path
import pytest
from founding_blocks import site_inputs as si


def sample(removed):
    t = json.loads(Path("deploy/release/training-profile.example.json").read_text())
    t["images"] = ["sha256:"+"a"*64]
    wanted = {k: dict(nodeId=k, profile=t, resources={"cpu":"c"+k, "memory":"m"+k}) for k in si.fe.SLOTS}
    live = set(wanted) - {removed}
    rows = [deepcopy(r) for k, r in wanted.items() if k in live]
    for row in rows:
        row["policyVersion"] = "trial"
    api = dict(identity=dict(tenant_id="one"),workspace=dict(rows[0],destinations=rows[1:]))
    worker = dict(tenantId="one", renewal=dict(policyVersions=["trial"],profileVersions=[t["version"]]))
    return api, worker, "one", wanted, t, live


@pytest.mark.parametrize("removed", si.fe.SLOTS)
def test_order(removed):
    args = sample(removed)
    t = args[4]
    assert si.four_projection(*args) == si.fe.fingerprint(dict(default=t, destinations=[t]*3))
    assert si.four_projection(*args) != si.fe.fingerprint(dict(default=t, destinations=[t]*4))


@pytest.mark.parametrize("change",["wrong_member","duplicate","order","resource","profile","policy","tenant","incomplete"])
def test_refuse(change):
    api, worker, tenant, wanted, t, live = sample("node5")
    row = api["workspace"]
    dest = row["destinations"]
    if change == "wrong_member":
        live = set(wanted) - {"node1"}
    elif change == "duplicate":
        dest[1] = dest[0]
    elif change == "order":
        dest.reverse()
    elif change == "resource":
        row["resources"]["memory"] = "different"
    elif change == "profile":
        dest[1]["profile"]["max_cpu_millis"] += 1
    elif change == "policy":
        worker["renewal"]["policyVersions"] = ["wrong"]
    elif change == "tenant":
        worker["tenantId"] = "other"
    elif change == "incomplete":
        dest.pop()
    with pytest.raises((ValueError, si.fe.Refused)):
        si.four_projection(api, worker, tenant, wanted, t, live)
