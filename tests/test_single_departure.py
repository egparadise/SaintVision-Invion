"""A historical decision proves only the exact operation and bytes it consumed."""
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4

import pytest


@pytest.fixture
def approval(monkeypatch, request):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1] / "tools"))
    import node_departure_receipt as receipt
    import node_renewal_survivors as departure

    now = datetime.now(timezone.utc)
    fleet = {f"node{i}": f"nod_{i:026d}" for i in range(1, 6)}
    left = [dict(nodeId=node, channelVersion=1, slot=slot)
            for slot, node in fleet.items() if slot != "node1"]
    doc = dict(approvalMode="single-operator", approvalModeVersion=3, authorization=str(uuid4()),
               tenant=str(uuid4()), epoch=str(uuid4()), requester=str(uuid4()),
               expires=(now + timedelta(minutes=15)).isoformat())
    if request.param == "node-withdrawal":
        doc.update(purpose=receipt.PURPOSE, clockAnchor=dict(bootId=str(uuid4()), bootNs=1, utc=now.isoformat()),
                   certificate="a"*64, workDigest="b"*64, onsiteEvidence="c"*64, firstProbe="d"*64,
                   secondProbe="e"*64, lastHeartbeat=now.isoformat(), isolatedAt=now.isoformat(),
                   channelVersion=2, original=fleet, previouslyRemoved={},
                   receipt=dict(tenant=doc["tenant"], epoch=doc["epoch"], generation=1,
                                originalCommitSha256="f"*64, previousReceiptSha256=None,
                                removedNodeId=fleet["node1"], removedSlot="node1", remaining=left))
        read = receipt.recorded_receipt
    else:
        doc.update(purpose=departure.SWITCHED, issuedAt=now.isoformat(), batchId=uuid4().hex,
                   batchSHA256="a"*64, originalCommitSHA256="b"*64, journalSHA256="c"*64,
                   removedNodeId=fleet["node1"], revokedVersion=2, revokedAt=now.isoformat(),
                   reason="cessation-of-operation", oldCertificate="d"*64, nextCertificate="e"*64,
                   keySHA256="f"*64, workSHA256="1"*64, generation=1, previousApprovalSHA256=None,
                   quarantine=dict(mode="automatic", status="quarantined", cause="fixture"), attempts=[],
                   remaining=[dict(nodeId=r["nodeId"], channelVersion=1, certificate="2"*64) for r in left])
        read = departure.recorded_departure
    return request.param, doc, now, read


@pytest.mark.parametrize("approval", ["node-departure", "node-withdrawal"], indirect=True)
@pytest.mark.parametrize("change", ["none", "missing", "wrong-version", "wrong-use", "rejected",
                                    "wrong-bytes", "signature", "partial-mode", "boolean", "expired"])
def test_historical_use_is_specific_to_document(approval, change):
    from node_departure_receipt import canonical, digest
    purpose, doc, now, read = approval
    op = doc["authorization"]
    proof = (digest(canonical(doc)), 4 if change == "wrong-version" else 3,
             "reject" if change == "rejected" else "approve",
             str(uuid4()) if change == "wrong-use" else op, False)

    def execute(sql, params):
        # A read after restore-two must not consult today's mode or consume again.
        assert "inv.single_use_proof" in sql and "'document'" in sql
        assert params == (doc["tenant"], purpose + "/" + op)
        return SimpleNamespace(fetchall=lambda: [] if change == "missing" else [proof])

    if change == "wrong-bytes":
        doc["requester"] = str(uuid4())
    elif change == "partial-mode":
        del doc["approvalModeVersion"]
    elif change == "boolean":
        doc["approvalModeVersion"] = True
    elif change == "expired":
        now += timedelta(minutes=15)
    raw = canonical(doc)
    conn = SimpleNamespace(execute=execute)
    if change == "none":
        result = read(conn, raw, {}, now)
        if purpose == "node-withdrawal":
            result, value = result
            assert value["approvalSha256"] == digest(raw)
        assert result == doc
    else:
        with pytest.raises(ValueError):
            read(conn, raw, {"approvals": {}} if change == "signature" else {}, now)


@pytest.mark.parametrize("approval", ["node-departure", "node-withdrawal"], indirect=True)
def test_legacy_document_still_uses_detached_approvals(approval, monkeypatch):
    import node_departure_receipt as receipt
    purpose, doc, now, read = approval
    del doc["approvalMode"], doc["approvalModeVersion"]
    raw = receipt.canonical(doc)
    signatures = dict(requester="signature", approvals={"first": "one", "second": "two"})
    calls = []
    monkeypatch.setattr(receipt, "verify_custodians", lambda *args: calls.append(args))
    read(None, raw, signatures, now)
    assert calls == [(receipt.TRUST, doc["purpose"], raw, doc["requester"], signatures)]


@pytest.mark.parametrize("mode,version,expected", [
    ("independent-two", 0, {}), ("independent-two", 4, {}),
    ("single-operator", 3, dict(approvalMode="single-operator", approvalModeVersion=3)),
    ("single-operator", 0, None), ("unknown", 1, None)])
def test_draft_binds_active_mode_only(monkeypatch, mode, version, expected):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1] / "tools"))
    from node_departure_receipt import draft_mode
    conn = SimpleNamespace(autocommit=False, execute=lambda *args: SimpleNamespace(fetchall=lambda: [(mode, version)]))
    if expected is None:
        with pytest.raises(ValueError):
            draft_mode(conn, str(uuid4()))
    else:
        assert draft_mode(conn, str(uuid4())) == expected


@pytest.mark.parametrize("approval", ["node-departure"], indirect=True)
@pytest.mark.parametrize("case", ["apply", "preview", "restore-two", "wrong-version", "old-use",
                                  "unapproved", "insert-error", "detached"])
def test_new_departure_consumes_only_with_ledger(approval, case, monkeypatch, tmp_path):
    from contextlib import contextmanager
    import node_departure_receipt as receipt
    import node_renewal_survivors as departure
    import node_renewal_unknown as work
    import node_transition_approval as transition

    purpose, doc, now, _ = approval
    raw = receipt.canonical(doc)
    sha = receipt.digest(raw)
    tenant, op = doc["tenant"], doc["authorization"]
    (tmp_path / "approval.json").write_bytes(raw)
    if case == "detached":
        (tmp_path / "signatures.json").write_bytes(b"{}")
    monkeypatch.setattr(transition, "secure", lambda path: path)
    monkeypatch.setattr(departure, "history", lambda *_: {})
    monkeypatch.setattr(departure, "commit_bytes", lambda *a, **kw: {})
    monkeypatch.setattr(departure, "check_material", lambda *a, **kw: (set(), None))
    monkeypatch.setattr(work, "snapshot", lambda *_: doc["workSHA256"])
    monkeypatch.setattr(work, "close_work", lambda *_: writes.append("close"))
    writes = []
    attempts = []

    @contextmanager
    def transaction(*, force_rollback):
        try:
            yield
        except Exception:
            writes.clear()
            raise
        if force_rollback:
            writes.clear()

    def execute(sql, params=()):
        if "set_config" in sql or "SET LOCAL lock_timeout" in sql:
            return
        if "clock_timestamp()" in sql:
            return SimpleNamespace(fetchone=lambda: (now,))
        if "lock_approval_mode" in sql:
            mode = ("independent-two", 4) if case == "restore-two" else (
                "single-operator", 5 if case == "wrong-version" else 3)
            return SimpleNamespace(fetchall=lambda: [mode])
        if "consume_single_document" in sql:
            assert params == (tenant, purpose, op, sha, op)
            attempts.append(op)
            if case == "unapproved":
                raise ValueError("no decision")
            writes.append("use")
            return SimpleNamespace(fetchall=lambda: [(3,)])
        if "single_use_proof" in sql:
            assert writes == ["use"] and params == (tenant, purpose + "/" + op)
            return SimpleNamespace(fetchall=lambda: [(sha, 3, "approve", op, case != "old-use")])
        assert "INSERT INTO inv.renewal_departures" in sql and writes == ["use", "close"]
        assert params[:2] == (op, tenant) and params[-3] == raw and params[-2].obj == {} and params[-1] == sha
        if case == "insert-error":
            raise ValueError("ledger rejected")
        writes.append("insert")

    conn = SimpleNamespace(execute=execute, transaction=transaction, autocommit=False)
    pilot = SimpleNamespace(_load_revocations=lambda _: set())

    def admit():
        return departure.authorize(conn, pilot, tmp_path, {"tenantId": tenant}, {}, (b"batch", {}, {}),
                                   tmp_path, tmp_path, apply=case != "preview")

    if case in {"apply", "preview"}:
        assert admit()[:2] == (doc, sha)
        assert attempts == [op]
    else:
        with pytest.raises(ValueError):
            admit()
    assert writes == (["use", "close", "insert"] if case == "apply" else [])
    if case in {"restore-two", "wrong-version", "detached"}:
        assert attempts == []
