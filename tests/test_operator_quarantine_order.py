from dataclasses import replace
from datetime import datetime, timedelta, timezone
from uuid import UUID

import pytest
from inv.quarantine_order import ChannelEvent, validate_quarantine_order

START = datetime(2030, 1, 1, tzinfo=timezone.utc)
ACTIVE = ChannelEvent(UUID(int=1), "test-node", UUID(int=2), 4, "a" * 64, "provision", START)
REVOKED = replace(ACTIVE, version=5, action="revoke", at=START + timedelta(seconds=2))


def verify(mode, event, when, revoked=REVOKED):
    validate_quarantine_order(approved_event=event, revoked_event=revoked, mode=mode,
                              quarantined_at=START + timedelta(seconds=when))


def test_both_quarantine_sequences():
    verify("quarantine-before-revoke", ACTIVE, 1)
    verify("already-revoked", REVOKED, 3)


@pytest.mark.parametrize("mode,event,when", [
    ("quarantine-before-revoke", ACTIVE, 3), ("already-revoked", REVOKED, 1),
    ("already-revoked", ACTIVE, 3), ("quarantine-before-revoke", REVOKED, 1),
    ("already-revoked", REVOKED, 2), ("quarantine-before-revoke", ACTIVE, 2),
])
def test_false_or_ambiguous_order(mode,event,when):
    with pytest.raises(ValueError):
        verify(mode,event,when)


@pytest.mark.parametrize("change", [
    {"tenant": UUID(int=3)}, {"epoch": UUID(int=3)}, {"node": "other"},
    {"fingerprint": "b" * 64}, {"version": 7}, {"action": "provision"},
])
def test_other_audit_record(change):
    with pytest.raises(ValueError):
        verify("quarantine-before-revoke", ACTIVE, 1, replace(REVOKED, **change))


def test_history_refuses_reprovision_and_revoke_even_with_original_key():
    from inv.quarantine_order import confirm_revoked_channel

    first = replace(ACTIVE, version=1)
    revoked = replace(REVOKED, version=2)
    reactivated = replace(first, version=3, at=START + timedelta(seconds=4))
    again = replace(revoked, version=4, at=START + timedelta(seconds=5))
    kwargs = dict(approved_event=revoked, quarantined_at=START + timedelta(seconds=3),
                  mode="already-revoked")
    confirm_revoked_channel(channel=revoked, events=[first, revoked], **kwargs)
    for events in ([first, revoked, reactivated], [first, revoked, reactivated, again],
                   [first, again], [replace(first, at=again.at), revoked]):
        with pytest.raises(ValueError):
            confirm_revoked_channel(channel=events[-1], events=events, **kwargs)
