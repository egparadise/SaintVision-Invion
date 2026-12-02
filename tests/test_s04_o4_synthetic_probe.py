"""Synthetic O4 evidence with an independent client transcript and real PG ledger."""

import datetime as dt
import json

import pytest

from test_api import NOW, client, register_node, seeded  # noqa: F401
from tools.s04_o4_synthetic_probe import ContributionProbe, compare


@pytest.mark.postgres
def test_synthetic_o4_disposable_ledger(client, seeded, app_engine, owner_engine, tmp_path):
    node = register_node(client, app_engine, seeded)
    probe = ContributionProbe(seeded["tenant_a"])
    payload = {"nodeId": node, "declaredPath": "/srv/inv/o4"}

    def send(seconds, body):
        now = NOW + dt.timedelta(seconds=seconds)
        client.app.state.clock = lambda: now
        probe.post(client, "Bearer token-a", body, client.app.state.clock())

    send(0, payload)
    send(86399, payload)
    send(86400, {**payload, "declaredPath": "/srv/inv/o4-other"})
    with owner_engine.connect() as conn:
        ledger = probe.ledger_snapshot(conn)
    send(86401, payload)
    evidence = compare(probe.requests, ledger)
    assert evidence["criteriaMetInFixture"]
    assert [
        evidence[name]
        for name in (
            "ledgerRows",
            "sameDigestRetries",
            "storedResponseReplays",
            "differentDigestRetries",
            "idempotencyConflicts",
            "postTtlRetries",
        )
    ] == [1] * 6
    serialized = json.dumps(evidence, indent=2)
    assert probe._key not in serialized and probe._salt.hex() not in serialized
    assert "token-a" not in serialized
    (tmp_path / "o4-synthetic.json").write_text(serialized, encoding="utf-8")

    for wrong in ([], ledger * 2, [{**ledger[0], "fingerprint": "different"}]):
        assert not compare(probe.requests, wrong)["criteriaMetInFixture"]
    for index, change in [
        (1, {"responseSha256": "different"}),
        (2, {"idempotencyConflict": False}),
    ]:
        broken = [row.copy() for row in probe.requests]
        broken[index].update(change)
        assert not compare(broken, ledger)["criteriaMetInFixture"]
    assert not compare(probe.requests[:1], ledger)["criteriaMetInFixture"]
