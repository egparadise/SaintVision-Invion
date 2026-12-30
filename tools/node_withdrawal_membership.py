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


def verify_recovery_binding(receipt, committed, original, channel_versions):
    """Caller obtains committed from the locked DB, original from the CP archive."""
    require(receipt == committed, "withdrawal differs from committed receipt")
    require(all(isinstance(receipt[k], str) and HEX.fullmatch(receipt[k])
                for k in ("cpCommit", "approval")), "invalid checkpoint digest")
    remaining = survivors(original, receipt["removed"])
    require(remaining == receipt["remaining"], "survivor inventory differs")
    require(set(channel_versions) == set(remaining.values())
            and all(type(v) is int and v > 0 for v in channel_versions.values())
            and all(type(v) is int for v in receipt["versions"].values())
            and receipt["versions"] == channel_versions, "survivor channel versions differ")
    return remaining
