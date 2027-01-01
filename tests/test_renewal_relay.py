"""The relay is a strict public frame filter, never a signing authority."""
import sys
from pathlib import Path
from uuid import uuid4

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
import renewal_relay as relay

NODE = "nod_" + "0" * 26
BATCH = "a" * 64


def frame():
    tenant, epoch = str(uuid4()), str(uuid4())
    floor = dict.fromkeys(relay.DIGESTS, BATCH)
    floor.update(schemaVersion="saintvision-node-peer-policy-floor:3", nodeId=NODE, tenantId=tenant,
                 recoveryEpoch=epoch, observedAt=1, peerPolicyVersion=1, journalUID=0, servingPID=1,
                 nodeSignature="a" * 128, plainServingProcess=True)
    return dict(attempt=str(uuid4()), tenant=tenant, epoch=epoch, node=NODE, batch=BATCH, publication="install",
                container=BATCH, proposal=BATCH, nonce=BATCH, requestedAt=1, floor=floor)


@pytest.mark.parametrize("change", ["unknown", "floor", "duplicate", "oversize", "target", "nonce", "action"])
def test_closed_request(change):
    doc = frame()
    relay.request(relay.canonical(doc), NODE, BATCH, "install")
    if change == "floor":
        doc["floor"]["other"] = "excluded"
    elif change == "unknown":
        doc["other"] = 1
    elif change == "target":
        doc["node"] = NODE[:-1] + "1"
    elif change == "action":
        doc["publication"] = "finalize"
    elif change == "nonce":
        doc["nonce"] = "not a nonce"
    raw = relay.canonical(doc)
    if change == "duplicate":
        raw = b'{"attempt":"duplicate",' + raw[1:]
    if change == "oversize":
        raw += b" " * relay.LIMIT
    with pytest.raises(ValueError):
        relay.request(raw, NODE, BATCH, "install")


@pytest.mark.parametrize("field", ["nonce", "attempt", "expiresAt", "node", "batch", "publication"])
def test_closed_response(field):
    doc = frame()
    reply = dict(body=dict(doc, issuedAt=2, expiresAt=22), signature="a" * 128)
    relay.response(relay.canonical(reply), doc)
    reply["body"][field] = 99
    with pytest.raises(ValueError):
        relay.response(relay.canonical(reply), doc)


def test_first_failure_stops_fleet(monkeypatch):
    calls = []
    def transfer(cmds, slot, *args):
        calls.append(slot)
        if slot == "node2":
            raise TimeoutError()
    monkeypatch.setattr(relay, "approved_slots", lambda *args: relay.SLOTS)
    monkeypatch.setattr(relay, "routes", lambda *args: {})
    monkeypatch.setattr(relay, "transfer", transfer)
    monkeypatch.setattr(relay, "phase", lambda cmds, role, *a: b"verified" if role == "check" else b"restarting")
    with pytest.raises(TimeoutError):
        relay.run({"nodes": dict.fromkeys(relay.SLOTS, NODE)}, BATCH, "install")
    assert calls == ["node1", "node2"]


def test_pinned_ssh(tmp_path, monkeypatch):
    known = tmp_path / "known hosts"
    known.write_text("local ssh-ed25519 placeholder\n")
    monkeypatch.setattr(relay, "protected", lambda path: path)
    site = dict(host="localhost", port=22, user="operator", alias="local",
                knownHosts=str(known), identity=str(tmp_path / "id"))
    cmd = relay.ssh(site)
    for opt in ("StrictHostKeyChecking=yes", "HostKeyAlias=local", "GlobalKnownHostsFile=none",
                "UpdateHostKeys=no", "ForwardAgent=no", "ClearAllForwardings=yes"):
        assert "-o" + opt in cmd
    known.write_text("wrong ssh-ed25519 placeholder\n")
    with pytest.raises(ValueError):
        relay.ssh(site)
