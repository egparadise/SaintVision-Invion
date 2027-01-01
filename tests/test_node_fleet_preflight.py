"""The whole-fleet decision precedes the first device and every stop."""
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace
import sys

import pytest
from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "tools"), str(ROOT / "deploy/lan"), str(ROOT / "services/control-plane/src")]
import node_fleet_preflight as fleet


def stamp(seconds):
    return datetime.fromtimestamp(seconds, timezone.utc).isoformat()


def test_requested_overlap_is_checked_before_writing(tmp_path):
    output = tmp_path / "unused"
    args = SimpleNamespace(output=output, leaf_valid_seconds=258900, overlap_seconds=720)
    with pytest.raises(ValueError, match="requested fleet"):
        fleet.before_prepare(args, 5)
    assert not output.exists()
    args.overlap_seconds = 960
    fleet.before_prepare(args, 5)
    args.overlap_seconds = 14400
    fleet.before_prepare(args, 5)
    args.overlap_seconds = 720
    with pytest.raises(ValueError, match="requested fleet"):
        fleet.before_prepare(args, 3)
    args.bridge_kind = "closure"
    fleet.before_prepare(args, 3)


@pytest.mark.parametrize("remaining", [1, 2, 3, 4, 5])
def test_every_install_counts_all_remaining(monkeypatch, remaining):
    monkeypatch.setattr(fleet.time, "time", lambda: 10000)
    threshold = 630 + 45 * remaining
    with pytest.raises(ValueError, match="insufficient"):
        fleet.check_time(stamp(10000 + threshold), 5, remaining)
    fleet.check_time(stamp(10001 + threshold), 5, remaining)


def test_stale_or_altered_check_is_not_a_permit(monkeypatch):
    monkeypatch.setattr(fleet.time, "time", lambda: 10000)
    key = Ed25519PrivateKey.generate()
    doc = fleet.sign(key, dict(kind="install", issued=9941, remaining=5))
    assert fleet.checked(doc, key.public_key(), "install")["remaining"] == 5
    with pytest.raises(ValueError):
        fleet.checked(doc, key.public_key(), "fleet")
    with pytest.raises(ValueError):
        fleet.checked(fleet.sign(key, dict(kind="install", issued=9939)), key.public_key(), "install")
    doc["body"]["remaining"] = 1
    with pytest.raises(InvalidSignature):
        fleet.checked(doc, key.public_key(), "install")


def test_missing_inspection_and_low_disk_stop_before_network(tmp_path, monkeypatch):
    import peer_policy_phase
    monkeypatch.setattr(fleet, "secure", lambda p: p)
    monkeypatch.setattr(fleet.shutil, "disk_usage", lambda p: SimpleNamespace(free=fleet.SPACE))
    pilot = SimpleNamespace(peer_phase=peer_policy_phase)
    with pytest.raises(ValueError, match="inspection"):
        fleet.verify_all(pilot, tmp_path, {}, {}, dict.fromkeys("abcde"), tmp_path, "0"*64, set())
    monkeypatch.setattr(fleet.shutil, "disk_usage", lambda p: SimpleNamespace(free=fleet.SPACE - 1))
    with pytest.raises(ValueError, match="space"):
        fleet.capacity(tmp_path)


def test_nonce_is_bound_to_proposal():
    assert fleet.challenge("a"*64, "b"*64) != fleet.challenge("a"*64, "c"*64)


def test_cold_probe_validates_catalog_before_timing():
    import subprocess
    subprocess.run([sys.executable, "-I", "-c", """
import sys, time
from datetime import datetime, timezone
from types import SimpleNamespace
sys.path[:0] = ["tools", "services/control-plane/src"]
import node_fleet_preflight as fleet
from inv import contracts
assert contracts.catalog.cache_info().currsize == 0
def stamp():
    return datetime.now(timezone.utc)
db = SimpleNamespace(execute=lambda sql: SimpleNamespace(fetchone=lambda: (stamp(),)))
scope = dict(tenantId="tenant", nodeId="node", recoveryEpoch="epoch")
def measured_time():
    assert contracts.catalog.cache_info().currsize == 1
    return time.time()
fleet.time = SimpleNamespace(time=measured_time)
def probe(channel, request):
    contracts.validate_contract("NodeProbeInput", request)
    return dict(scope, **request, observedAt=stamp().isoformat())
fleet.probe(db, SimpleNamespace(probe=probe), scope, 1, "endpoint", "pin", [0.0])
"""], cwd=ROOT, check=True)


def test_catalog_failure_precedes_measurement(monkeypatch):
    from inv import contracts
    def invalid():
        raise ValueError("bad schema")
    monkeypatch.setattr(contracts, "catalog", invalid)
    monkeypatch.setattr(fleet, "time", SimpleNamespace(time=lambda: pytest.fail("clock started")))
    with pytest.raises(ValueError, match="bad schema"):
        fleet.probe(None, None, {}, 1, "", "", [0.0])


@pytest.mark.parametrize("delay,skew", [(2.05, 0), (0, 3), (0, -3)])
def test_probe_retains_real_latency_and_skew_limit(delay, skew):
    import time
    scope = dict(tenantId="tenant", nodeId="node", recoveryEpoch="epoch")
    def reply(channel, request):
        time.sleep(delay)
        return dict(scope, **request, observedAt=stamp(time.time()+skew))
    db = SimpleNamespace(execute=lambda sql: SimpleNamespace(
        fetchone=lambda: (datetime.now(timezone.utc),)))
    with pytest.raises(ValueError, match="fleet clock or heartbeat differs"):
        fleet.probe(db, SimpleNamespace(probe=reply), scope, 1, "endpoint", "pin", [0.0])
