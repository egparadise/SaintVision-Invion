"""Membership invariants shared by withdrawal intake and the recovery receipt consumer."""
from node_transition_approval import HEX, NODE, require

SLOTS = frozenset(f"node{i}" for i in range(1, 6))


def members(rows):
    """Return slot -> identity after checking the entire signed inventory."""
    require(isinstance(rows, dict) and rows and set(rows) <= SLOTS, "invalid fleet slots")
    ids = list(rows.values())
    require(all(isinstance(value, str) and NODE.fullmatch(value) for value in ids),
            "invalid fleet identity")
    require(len(set(ids)) == len(ids), "one device cannot occupy two slots")
    return dict(rows)


def survivors(original, removed, *, predecessor=None):
    fleet = members(original)
    targets = members(removed)
    require(all(fleet.get(slot) == node for slot, node in targets.items()),
            "withdrawal target differs from the original inventory")
    if predecessor is not None:
        prior = members(predecessor)
        require(prior.items() < targets.items(),
                "a successor must retain all prior retirements and add a failed device")
    remaining = {slot: node for slot, node in fleet.items() if slot not in targets}
    require(len(remaining) >= 2, "at least two enrolled survivors required")
    return remaining


def replacement(before, slot, new_id, retired_ids):
    fleet = members(before)
    require(len(fleet) >= 2 and slot in SLOTS and slot not in fleet, "slot unavailable")
    require(isinstance(new_id, str) and NODE.fullmatch(new_id)
            and new_id not in retired_ids and new_id not in fleet.values(),
            "replacement requires a fresh identity")
    return {**fleet, slot: new_id}


def verify_recovery_binding(chain, original, channel_versions, *, previous=None):
    """Validate one batch's withdrawals against the pinned CP inventory and live channels.

    ``previous`` is the last verified receipt of an earlier batch.
    """
    fleet = members(original)
    removed = {}
    parent = previous["receiptSha256"] if previous else None
    scope = None
    for generation, row in enumerate(chain, start=1 + (previous["generation"] if previous else 0)):
        current_scope = (row["tenant"], row["epoch"], row["originalCommitSha256"])
        require(scope is None or current_scope == scope, "withdrawal scope changed")
        require(row["generation"] == generation and row["previousReceiptSha256"] == parent,
                "withdrawal chain discontinuity")
        require(all(isinstance(row[k], str) and HEX.fullmatch(row[k])
                    for k in ("receiptSha256", "approvalSha256", "originalCommitSha256")),
                "invalid withdrawal digest")
        slot = row["removedSlot"]
        require(slot not in removed and fleet.get(slot) == row["removedNodeId"],
                "retirement does not match the original inventory")
        removed[slot] = row["removedNodeId"]
        expected = survivors(fleet, removed)
        entries = row["remaining"]
        require(len(entries) == len(expected) and
                [(e["slot"], e["nodeId"]) for e in entries] == sorted(expected.items()) and
                all(type(e["channelVersion"]) is int and e["channelVersion"] > 0 for e in entries),
                "receipt survivor inventory differs")
        scope = current_scope
        parent = row["receiptSha256"]
    effective = {slot: node for slot, node in fleet.items() if slot not in removed}
    require(set(channel_versions) == set(effective.values()) and all(
        type(v) is int and v > 0 for v in channel_versions.values()), "live inventory differs")
    if chain:
        recorded = {e["nodeId"]: e["channelVersion"] for e in chain[-1]["remaining"]}
        require(recorded == channel_versions, "live survivor channel changed")
    return effective
