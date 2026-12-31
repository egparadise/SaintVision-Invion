"""What an operator may state in a quarantine request is wider than what counts as stop evidence."""
import json
from pathlib import Path
from uuid import uuid4

import pytest

import node_departure_receipt as departure

ROOT = Path(__file__).resolve().parents[1]
STATED = json.loads((ROOT / "contracts/v1alpha1/core.schema.json").read_text(encoding="utf-8"))[
    "$defs"]["OperatorQuarantineEvidence"]["properties"]["stoppedInterval"]["enum"]
STOPPED = {"after-policy-replacement-without-floor", "after-container-stop-without-floor"}


def test_only_the_two_measured_stops_are_evidence():
    assert departure.STOPPED_INTERVALS == STOPPED
    assert set(STATED) - STOPPED == {"no-renewal-in-progress", "stop-not-confirmed"}


@pytest.mark.parametrize("interval", STATED)
def test_a_withdrawal_takes_no_unconfirmed_stop(interval):
    document = dict.fromkeys(departure.FIELDS, "")
    document.update(purpose=departure.INTERRUPTED_PURPOSE, overlapTermination=dict(
        attemptId=str(uuid4()), grantSha256="a" * 64, stoppedInterval=interval))
    signatures = dict(requester="", approvals={"one": "", "two": ""})
    # A measured stop passes this check and is refused later, for the identities left empty here.
    reason = "badly formed hexadecimal UUID" if interval in STOPPED else "interrupted attempt evidence required"
    with pytest.raises(ValueError, match=reason):
        departure.receipt_for(departure.canonical(document), signatures, None)
