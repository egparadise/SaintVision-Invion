"""Order and scope checks shared by operator quarantine and first-release verification."""
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Literal
from uuid import UUID
import re


@dataclass(frozen=True)
class ChannelEvent:
    tenant: UUID
    node: str
    epoch: UUID
    version: int
    fingerprint: str
    action: Literal["provision", "revoke"]
    at: datetime

    def reference(self):
        # node_channel_audit has a composite primary key, not an independent UUID.
        return {"tenant": str(self.tenant), "node": self.node, "version": self.version,
                "recordedAt": self.at.isoformat(), "certificate": self.fingerprint}


def validate_event(event):
    if (event.at.utcoffset() != timedelta(0) or type(event.version) is not int
            or event.version < 1 or not re.fullmatch(r"[0-9a-f]{64}", event.fingerprint)):
        raise ValueError("invalid channel audit evidence")


def validate_quarantine_order(*, approved_event, revoked_event, mode, quarantined_at):
    """Call only with scope-locked audit records and timestamps from the irreversible clock."""
    validate_event(approved_event)
    validate_event(revoked_event)
    if (quarantined_at.utcoffset() != timedelta(0) or revoked_event.action != "revoke"
            or (approved_event.tenant, approved_event.node, approved_event.epoch, approved_event.fingerprint)
            != (revoked_event.tenant, revoked_event.node, revoked_event.epoch, revoked_event.fingerprint)):
        raise ValueError("quarantine and revocation concern different channel evidence")
    if mode == "quarantine-before-revoke":
        if (approved_event.action == "provision" and revoked_event.version == approved_event.version + 1
                and approved_event.at < quarantined_at < revoked_event.at):
            return
    elif mode == "already-revoked":
        if approved_event == revoked_event and revoked_event.at < quarantined_at:
            return
    raise ValueError("quarantine and revocation order differs from approval")


def verify_channel_history(channel, events):
    """Compare all audit rows in per-channel primary-key order under the caller's node lock."""
    if not events:
        raise ValueError("channel audit history is missing")
    previous = None
    for expected_version, event in enumerate(events, 1):
        validate_event(event)
        if ((event.tenant, event.node, event.epoch) != (channel.tenant, channel.node, channel.epoch)
                or event.version != expected_version or event.action not in {"provision", "revoke"}):
            raise ValueError("channel audit scope or version differs")
        if previous is not None and event.at <= previous.at:
            raise ValueError("channel audit time conflicts with version order")
        previous = event
    if events[-1] != channel:
        raise ValueError("current channel differs from last audit record")
    return events[-1]


def confirm_revoked_channel(*, channel, events, approved_event, quarantined_at, mode):
    last = verify_channel_history(channel, events)
    if approved_event not in events or last.action != "revoke":
        raise ValueError("approved channel evidence is missing or active")
    validate_quarantine_order(approved_event=approved_event, revoked_event=last,
                              quarantined_at=quarantined_at, mode=mode)
