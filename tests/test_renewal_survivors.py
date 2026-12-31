"""A local revocation marker alone never authorizes a smaller renewal cohort."""
from pathlib import Path
from types import SimpleNamespace

import pytest


@pytest.fixture
def renewal_batch(monkeypatch, tmp_path):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1] / "tools"))
    import provision_renewal_scope as command

    names = [f"nod_{i:026d}" for i in range(1, 6)]
    nodes = [dict(nodeId=name) for name in names]
    state = dict(nodes=nodes, tenantId="tenant", epoch="epoch", caBundleSHA256="a" * 64)
    batch = dict(schemaVersion="fixture", tenantId=state["tenantId"], recoveryEpoch=state["epoch"],
                 caBundleSHA256=state["caBundleSHA256"])
    folder = tmp_path / "batch"
    folder.mkdir()
    journal = dict(bundlePath=str(folder), phase="switched", stagedNodeIds=names.copy())

    def load_batch(path):
        assert path == folder, "unexpected request for predecessor material"
        return b"fixture", batch, dict.fromkeys(names)

    def secure(path):
        assert path == folder
        return path

    monkeypatch.setattr(command, "secure", secure)
    pilot = SimpleNamespace(
        load=lambda path: state,
        _load_batch_journal=lambda path: journal,
        _batch_material=load_batch,
        _assert_batch_journal=lambda *args, **kwargs: None,
        active_configured_nodes=lambda s: [n for n in s["nodes"]
                                           if not n.get("disabled") and not n.get("credentialRevoked")],
        peer_phase=SimpleNamespace(BATCH_SCHEMA=batch["schemaVersion"]),
    )
    return command, pilot, nodes, journal, tmp_path


@pytest.mark.parametrize("phase", ["prepared", "staging", "switched"])
@pytest.mark.parametrize("target", [0, 1], ids=["survivor", "revoked"])
def test_unapproved_revocation_never_opens_scope(renewal_batch, target, phase):
    command, pilot, nodes, journal, path = renewal_batch
    journal["phase"] = phase
    journal["stagedNodeIds"] = journal["stagedNodeIds"][:{"prepared": 0, "staging": 1, "switched": 5}[phase]]
    nodes[1].update(credentialRevoked=True, credentialRevocationReason="cessation-of-operation",
                    credentialRevokedAt="2026-12-31T00:00:00+00:00")
    with pytest.raises(command.Refused, match="^BATCH_DIFFERS$"):
        command.material(pilot, path, path / "previous", nodes[target]["nodeId"])


@pytest.mark.parametrize("change", ["disabled", "missing", "added", "replacement"])
def test_other_inventory_changes_do_not_open_scope(renewal_batch, change):
    command, pilot, nodes, _, path = renewal_batch
    if change == "disabled":
        nodes[-1]["disabled"] = True
    if change in ("missing", "replacement"):
        nodes.pop()
    if change in ("added", "replacement"):
        nodes.append(dict(nodeId="nod_" + "9" * 26))
    with pytest.raises(command.Refused, match="^BATCH_DIFFERS$"):
        command.material(pilot, path, path / "previous", nodes[0]["nodeId"])

@pytest.mark.parametrize("change", ["gap", "earlier", "wrong_leaf", "reactivated", "old_only"])
def test_revocation_requires_exact_audit_chain(monkeypatch, change):
    from datetime import datetime, timedelta, timezone

    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1] / "tools"))
    from node_renewal_survivors import check_audit

    now = datetime.now(timezone.utc)
    old, new = "a" * 64, "b" * 64
    spec = dict(currentChannelVersion=1, targetChannelVersion=2,
                currentNodeCertificateSHA256=old, nextNodeCertificateSHA256=new)
    events = [(1, "provision", old, now - timedelta(seconds=2)),
              (2, "provision", new, now - timedelta(seconds=1)), (3, "revoke", new, now)]
    assert check_audit(events, spec, switched=True) == now.isoformat()
    if change == "gap":
        events.pop(1)
    elif change == "earlier":
        events[-1] = (3, "revoke", new, now - timedelta(seconds=1))
    elif change == "wrong_leaf":
        events[-1] = (3, "revoke", old, now)
    elif change == "reactivated":
        events.append((4, "provision", new, now + timedelta(seconds=1)))
    else:
        events = [events[0], (2, "revoke", old, now)]
        assert check_audit(events, spec, switched=False) == now.isoformat()
    with pytest.raises(ValueError):
        check_audit(events, spec, switched=True)


@pytest.mark.parametrize("initial,final,accepted", [
    ([], ["a","b"], True),
    (["a"], ["a","b"], True),
    (["a","c"], ["a","b","c"], True),
    (["a","b","c"], ["a","b","c"], True),
    (["a"], ["a"], False),
    (["a"], ["b"], False),
    (["a"], ["a","b","c"], False),
    (["a","c"], ["a","b"], False),
    (["a"], ["a","b","x"], False),
    (["a"], ["a","b","b"], False),
])
def test_installation_only_advances_signed_survivors(monkeypatch, initial, final, accepted):
    import json
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1] / "tools"))
    from node_renewal_survivors import installation_progress, digest

    pilot = SimpleNamespace(_canonical_json=lambda doc: json.dumps(doc,sort_keys=True).encode())
    phase = "prepared" if not initial else "staged" if len(initial)==3 else "staging"
    journal = dict(phase=phase,stagedNodeIds=initial,batchId="test")
    doc = dict(installation=journal,removedNodeId="c",journalSHA256=digest(pilot._canonical_json(journal)))
    current = dict(journal,phase="switched",stagedNodeIds=final)
    with pytest.raises(ValueError):
        installation_progress(pilot,doc,current,"abc",replay=False)
    with pytest.raises(ValueError):
        installation_progress(pilot,doc,dict(current,batchId="other"),"abc",replay=True)
    if accepted:
        installation_progress(pilot,doc,current,"abc",replay=True)
    else:
        with pytest.raises(ValueError):
            installation_progress(pilot,doc,current,"abc",replay=True)
