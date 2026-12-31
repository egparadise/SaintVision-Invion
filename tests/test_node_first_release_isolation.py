"""Signed survivor evidence is specific to one quarantined device and four live peers."""
from uuid import uuid4

import pytest

from node_finalization_release import validate_isolation


def node(letter):
    return "nod_" + letter * 26


@pytest.fixture
def evidence():
    return dict(device=node("E"), reasonCode="incident", interval="after-container-stop-without-floor",
                receiptId=str(uuid4()), recordedAt="2026-01-10T00:01:00+00:00",
                approvalDigest="1" * 64, mode="quarantine-before-revoke", certificate="2" * 64,
                revocationVersion=3, revokedAt="2026-01-10T00:02:00+00:00",
                survivors=[node(letter) for letter in "ABCD"])


def test_signed_orders(evidence):
    scope = {"node": node("A")}
    validate_isolation(evidence, scope)
    validate_isolation(dict(evidence, mode="already-revoked", revokedAt="2026-01-10T00:00:00+00:00"), scope)


@pytest.mark.parametrize("field,value", [
    ("survivors", [node(letter) for letter in "AABC"]),
    ("survivors", [node(letter) for letter in "BCDE"]),
    ("survivors", [node(letter) for letter in "ABC"]),
    ("mode", "already-revoked"),
    ("revokedAt", "2026-01-10T00:01:00+00:00"),
    ("device", node("A")),
    ("interval", "unknown"),
    # An operator may state these to quarantine a device, but neither says that it stopped.
    ("interval", "no-renewal-in-progress"),
    ("interval", "stop-not-confirmed"),
    ("certificate", "invalid"),
    ("revocationVersion", 1),
])
def test_reject_misbound_isolation(evidence, field, value):
    with pytest.raises(ValueError):
        validate_isolation(dict(evidence, **{field: value}), {"node": node("A")})


@pytest.mark.parametrize("field", ["receiptId", "certificate", "approvalDigest", "interval", "recordedAt"])
def test_required_measurements(evidence, field):
    del evidence[field]
    with pytest.raises(ValueError):
        validate_isolation(evidence, {"node": node("A")})
