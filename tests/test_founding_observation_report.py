"""S16 supplementary reporting never changes the registered observer verdict."""
from datetime import datetime, timezone
import json
from types import SimpleNamespace
from uuid import uuid4

import pytest

from tools import founding_observation_report as diag
from tests import test_external_monotonic_observer as fixtures


def pair():
    tenant, epoch = str(uuid4()), str(uuid4())
    mapping = {f"PC{i}": "nod_" + str(i)*26 for i in range(1, 6)}
    before = [dict(node=n, tenant=tenant, epoch=epoch, boot=str(uuid4()), container="a"*64,
                   started="2020-01-01T10:00:00Z", at="2020-01-02T10:00:00Z",
                   certificate="c"*64, policy="d"*64) for n in mapping.values()]
    after = [dict(row, at="2035-01-02T10:00:00Z") for row in before]
    return mapping, before, after


def test_five_boundaries_expose_host_and_channel_changes():
    mapping, before, after = pair()
    after[0].update(boot=str(uuid4()), container="b"*64, started="2026-01-02T10:00:00Z",
                    certificate="b"*64, policy="b"*64)
    def run():
        return diag.compare(mapping, before, after, "2026-01-02T00:00:00Z", "2026-01-03T00:00:00Z")
    row = run()["PC1"]
    assert all(row[key] for key in ("hostReboot", "containerChanged", "startedAgain",
                                    "certificateChanged", "peerPolicyChanged"))
    assert not run()["PC2"]["startedAgain"]
    after[-1] = after[0]
    with pytest.raises(ValueError):
        run()


def test_report_keeps_one_missing_reading_in_a_healthy_window(tmp_path):
    mapping, before, after = pair()
    def save(name, data):
        path = tmp_path / name
        path.write_text(json.dumps(data))
        return path
    a, b = fixtures._observe(tmp_path, payload=fixtures._self_payload(),
                             local_addresses={fixtures.HOSTS["PC5"]}, resolver=lambda host: {host},
                             self_observed_target="PC5", reader=fixtures._unauthenticated_on("PC5", [20]))
    args = SimpleNamespace(samples=a, progress=b, reader=save("reader", {"nodes": mapping}),
                           before=[save("a"+str(i), r) for i,r in enumerate(before)],
                           after=[save("b"+str(i), r) for i,r in enumerate(after)])
    data = diag.report(args)
    assert data["observerExit"] == 0 and not data["independent"] and data["diagnosticOnly"]
    node = data["devices"]["PC5"]
    assert node["unverifiedCount"] == node["abnormalCount"] == 1
    assert node["events"][0]["kinds"] == ["unverified"]
    assert datetime.fromisoformat(node["events"][0]["utc"]).tzinfo == timezone.utc
