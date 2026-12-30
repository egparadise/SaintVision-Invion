"""Protocol 2 messages and contracts/fixtures/long-running-v2.json (ADR-101)."""

import base64
from datetime import timedelta
import importlib.util
import json
from pathlib import Path

import pytest

from inv import renewals as r
from inv.contracts import validate_contract
from inv.errors import DomainError

ROOT = Path(__file__).resolve().parents[2]
FIXTURE = ROOT / "contracts/fixtures/long-running-v2.json"
spec = importlib.util.spec_from_file_location(
    "build_long_run_vectors", ROOT / "tools/build_long_run_vectors.py"
)
v = importlib.util.module_from_spec(spec)
spec.loader.exec_module(v)

#: Written by hand from DESIGN.md sections 2 and 3.2, not taken from the builder.
EXPECTED = {
    "renewed-with-a-gap": [("accepted", 45000), ("accepted", 45000), ("accepted", 45000)],
    "retransmission-does-not-rearm": [
        ("accepted", 45000), ("duplicate", 35000), ("duplicate", 15000)],
    "same-sequence-other-bytes": [("accepted", 45000), ("rejected", 44000)],
    "lower-sequence": [("accepted", 45000), ("accepted", 45000), ("stale", 44000)],
    "signed-by-start-key": [("accepted", 45000), ("rejected", 35000)],
    "signed-by-unlisted-key": [("accepted", 45000), ("rejected", 35000)],
    "wrong-domain": [("accepted", 45000), ("rejected", 35000)],
    "other-instance": [("accepted", 45000), ("rejected", 35000)],
    "other-permit-digest": [("accepted", 45000), ("rejected", 35000)],
    "other-command": [("accepted", 45000), ("rejected", 35000)],
    "window-exceeded": [("accepted", 45000), ("rejected", 35000)],
    "total-extended": [("accepted", 45000), ("rejected", 35000)],
    "total-beyond-permit": [("rejected", 0)],
    "total-at-permit-limit": [("accepted", 45000)],
    "deadline-moved-earlier": [("accepted", 45000), ("rejected", 35000)],
    "higher-sequence-after-expiry": [("accepted", 45000), ("terminal", 0)],
    "wall-clock-stepped-back": [("accepted", 45000), ("terminal", 0)],
    "held-renewal-on-slow-clock": [("accepted", 45000), ("stale", 7000)],
    "late-by-five-seconds": [("accepted", 45000), ("accepted", 40000)],
    "late-by-more-than-five": [("accepted", 45000), ("stale", 29999)],
    "issued-in-the-future": [("rejected", 0)],
    "clock-five-seconds-slow": [("accepted", 45000)],
    "clock-five-seconds-fast": [("accepted", 40000), ("accepted", 40000)],
    "workload-limit-caps-renewal": [("accepted", 45000)] * 8
    + [("accepted", 40000), ("accepted", 30000), ("accepted", 20000), ("accepted", 10000)],
}


def fixture():
    return json.loads(FIXTURE.read_text("utf-8"))


def test_fixture_is_exactly_what_the_builder_produces():
    assert FIXTURE.read_text("utf-8") == v.text()


def test_every_pid1_decision_matches_the_written_design():
    actual = {
        s["name"]: [(x["result"], x["stopInMillis"]) for x in s["steps"]]
        for s in fixture()["renewalScenarios"]
    }
    assert actual == EXPECTED


def test_no_accepted_renewal_can_outlive_its_window():
    for scenario in fixture()["renewalScenarios"]:
        for step in scenario["steps"]:
            payload = v.body(step["renewal"])
            if step["result"] == "accepted":
                assert step["stopInMillis"] <= 45000
                assert r.timestamp(payload["notAfter"]) - r.timestamp(
                    payload["issuedAt"]
                ) <= timedelta(seconds=50)


def test_start_vectors_separate_keys_domains_and_versions():
    data = fixture()
    keys = {"start": v.START.public_key()}
    for case in data["startCases"]:
        payload = v.verified(case["envelope"] | {"keyId": "start"}, r.START_DOMAIN, keys)
        try:
            validate_contract("SignedNodeStartPermitV2", case["envelope"])
            validate_contract("NodeStartPermitV2", payload)
            valid = True
        except DomainError:
            valid = False
        assert valid is case["valid"], case["name"]
    valid = data["startCases"][0]["envelope"]
    assert v.verified(valid | {"keyId": "start"}, v.V1_DOMAIN, keys) is None
    assert v.verified(data["v1Permit"] | {"keyId": "start"}, v.V1_DOMAIN, keys) is not None
    assert r.permit_digest(valid) == data["permitDigest"]


def sealed(**changes):
    claim, launch, allocations = v.start_payload(changes.pop("timeout", 120))
    options = {
        "instance_id": v.uid(5), "lease_window_seconds": 50, "signing_key": v.START, "now": v.T0,
    } | changes
    return r.seal_start(claim, launch, allocations, **options)


@pytest.mark.parametrize(
    "changes",
    [
        {"lease_window_seconds": 51},
        {"lease_window_seconds": 19},
        {"instance_id": "not-a-uuid"},
        {"now": v.T0 + timedelta(seconds=20)},
        {"timeout": 93_601},
    ],
)
def test_start_permit_refuses_values_outside_the_design(changes):
    with pytest.raises(DomainError):
        sealed(**changes)
    assert sealed(timeout=93_600)


@pytest.mark.parametrize("field", ["tenantId", "runId", "expiresAt", "fencingToken", "leaseId"])
def test_start_permit_refuses_foreign_or_expiring_allocations(field):
    claim, launch, allocations = v.start_payload()
    allocations[1]["lease"][field] = {
        "tenantId": v.uid(8),
        "runId": v.ulid("run", 8),
        "expiresAt": v.at(19),
        "fencingToken": v.uid(8) + ":2",
        "leaseId": allocations[0]["lease"]["leaseId"],
    }[field]
    with pytest.raises(DomainError):
        r.seal_start(
            claim, launch, allocations,
            instance_id=v.uid(5), lease_window_seconds=50, signing_key=v.START, now=v.T0,
        )


def test_renewal_signer_refuses_a_deadline_beyond_window_or_total():
    payload = v.body(v.renewal(sealed(), 1, 2))
    options = {"lease_window_seconds": 50, "signing_key": v.RENEW}
    envelope = r.seal_renewal(payload, **options)
    validate_contract("SignedExecutionRenewal", envelope)
    assert envelope == v.renewal(sealed(), 1, 2)
    for change in (
        {"notAfter": v.at(52.001)},
        {"notAfter": v.at(2)},
        {"totalNotAfter": v.at(51)},
        {"sequence": 0},
    ):
        with pytest.raises(DomainError):
            r.seal_renewal(payload | change, **options)
    with pytest.raises(DomainError):
        r.seal_renewal(payload, lease_window_seconds=51, signing_key=v.RENEW)


def test_key_id_names_the_public_key_and_payload_is_canonical():
    data = fixture()
    assert data["renewalKeyId"] == r.key_id(v.RENEW.public_key())
    raw = base64.b64decode(data["startCases"][0]["envelope"]["payload"])
    assert raw == r.canonical(json.loads(raw)) and b"\\ud559" in raw


def stop_report(cause="unknown", **changes):
    """A stop after a start that Docker never confirmed; ``changes`` alter its receipt."""
    start = next(case for case in fixture()["startCases"] if case["valid"])
    permit = json.loads(base64.b64decode(start["envelope"]["payload"]))
    claim = permit["claim"]
    receipt = {name: claim[name] for name in (
        "claimId", "commandId", "tenantId", "projectId", "runId", "nodeId", "recoveryEpoch",
        "planDigest")}
    receipt |= {
        "receiptId": "00000000-0000-4000-8000-000000000001", "containerId": "", "stopped": True,
        "processStarted": False, "exitCode": -1, "reason": "recovered",
        "finishedAt": "2026-01-01T00:00:00Z", "allocations": permit["allocations"]}
    return {"receipt": receipt | changes, "instanceId": permit["instanceId"], "stopCause": cause}


def test_only_protocol_two_reports_an_unconfirmed_start():
    report = stop_report()
    validate_contract("NodeStopReportV2", report)
    with pytest.raises(DomainError):
        validate_contract("NodeExecutionResult", {
            "receipt": report["receipt"], "duplicate": False, "cleanupPending": False})
    for cause, changes in (("unknown", {"containerId": "c" * 64}), ("not_started", {"reason": "not_started"})):
        report = stop_report(cause, **changes)
        validate_contract("NodeStopReportV2", report)
        validate_contract("NodeExecutionResult", {
            "receipt": report["receipt"], "duplicate": False, "cleanupPending": False})


@pytest.mark.parametrize("cause,changes", [
    *((cause, {}) for cause in (
        "exited", "total_limit", "renewal_expired", "cancelled", "peer_revoked", "recovered", "not_started")),
    ("unknown", {"processStarted": True}),
    ("unknown", {"exitCode": 0}),
    ("unknown", {"reason": "exited"}),
    ("unknown", {"reason": "cancelled"}),
    ("unknown", {"output": {"data": "YQ==", "sha256": "a" * 64, "sizeBytes": 1}}),
])
def test_an_unconfirmed_start_has_exactly_one_form(cause, changes):
    with pytest.raises(DomainError):
        validate_contract("NodeStopReportV2", stop_report(cause, **changes))
