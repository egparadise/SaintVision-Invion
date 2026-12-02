"""Synthetic O4 evidence with an independent client transcript and real PG ledger."""

import datetime as dt
import json

import pytest
from sqlalchemy import text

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


@pytest.mark.postgres
def test_o4_reuse_after_expiry(client, seeded, app_engine, owner_engine):
    node = register_node(client, app_engine, seeded)
    for cleaned in (True, False):
        probe = ContributionProbe(seeded["tenant_a"])
        prefix = f"/srv/inv/expiry-{cleaned}"

        def send(seconds, suffix):
            now = NOW + dt.timedelta(seconds=seconds)
            client.app.state.clock = lambda: now
            body = {"nodeId": node, "declaredPath": prefix + suffix}
            probe.post(client, "Bearer token-a", body, now)
            return probe.requests[-1]

        original = send(0, "/first")
        assert original["status"] == 201
        assert send(86400, "/second")["idempotencyConflict"]
        if cleaned:
            # Model a completed sweep, restricted to this disposable fixture.
            with owner_engine.begin() as conn:
                deleted = conn.execute(
                    text(
                        "DELETE FROM idempotency_records WHERE tenant_id = :tenant "
                        "AND project_id IS NULL AND endpoint = :endpoint "
                        "AND idempotency_key = :key AND expires_at < :cutoff"
                    ),
                    {
                        "tenant": seeded["tenant_a"],
                        "endpoint": "POST /v1/storage/contributions",
                        "key": probe._key,
                        "cutoff": NOW + dt.timedelta(seconds=86401),
                    },
                )
                assert deleted.rowcount == 1
                assert probe.ledger_snapshot(conn) == []

        # A fresh execution of the old body encounters the business uniqueness rule.
        duplicate = send(86401, "/first")
        assert duplicate["status"] == 409 and not duplicate["idempotencyConflict"]
        new = send(86402, "/second")
        assert new["status"] == 201 and new["responseSha256"] != original["responseSha256"]
        replay = send(86403, "/second")
        assert replay["status"] == 201 and replay["responseSha256"] == new["responseSha256"]
        with owner_engine.connect() as conn:
            rows = probe.ledger_snapshot(conn)
        assert len(rows) == 1 and rows[0]["responseSha256"] == new["responseSha256"]
