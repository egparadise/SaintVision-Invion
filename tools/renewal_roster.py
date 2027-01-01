"""PC3-only membership proof for an existing, approved regular batch."""
from pathlib import Path
import re
import sys

from node_transition_approval import HEX, NODE, TRUST, digest, require, secure


def packet(exchange, batch_id, regular):
    """The issuance transfer already stores all three public files under its job UUID."""
    found = []
    for folder in secure(exchange).iterdir():
        if not re.fullmatch("[a-f0-9]{8}-[a-f0-9]{4}-4[a-f0-9]{3}-[89ab][a-f0-9]{3}-[a-f0-9]{12}", folder.name):
            continue
        if not (secure(folder)/"response.json").exists():
            continue
        raw = regular.read(folder/"request.json")
        response = regular.read(folder/"response.json")
        if digest(regular.canonical([regular.PURPOSE, digest(raw), digest(response)]))[:32] == batch_id:
            found.append((raw, regular.read(folder/"approval.json"), response))
    require(len(found) == 1, "expected one completed issuance for this batch")
    return found[0]


def verify_packet(path, manifest, bundles):
    import node_offline_renewal as regular
    from node_renewal_exchange import match_batch
    raw, approval, response = packet(TRUST/"issuance"/"exchange", manifest["batchId"], regular)
    ca = regular.read(path/"ca.pem")
    at = regular.now()
    body, issuer, previous = regular.validate(raw, ca, at)
    require(regular.read(path/("renewal-"+body["operation"]+".request")) == raw, "wrong CP request")
    regular.verify_approval(TRUST, body, raw, approval, previous, issuer)
    _, leaves = regular.check_result(raw, response, ca, at)
    match_batch(dict(request=body, leaves=leaves, previous=previous, ca=ca, batch=manifest["batchId"]),
                manifest, bundles)
    return body


def membership(conn, pilot, path, state, manifest, bundles, approved):
    from node_authority import lock_mode
    from node_renewal_survivors import history, validate_inventory
    records = history(conn, state)
    require(all(archive is not None for _, _, archive in records.values()), "unfinished departure")
    live = set(validate_inventory(conn, pilot, path, state, records))
    require(lock_mode(conn, state["tenantId"]) == (approved["approvalMode"], approved["approvalModeVersion"]),
            "approval mode changed")
    rows = [row["nodeId"] for row in manifest["nodes"]]
    require(len(rows) == len(live) and set(rows) == live == set(bundles) == set(approved["nodes"])
            and (state["tenantId"], state["epoch"]) == (approved["tenant"], approved["epoch"])
            and 2 <= len(live) <= 5 and all(NODE.fullmatch(n) for n in live), "approved membership differs")
    # Inventory validation proves every inactive entry by closed departure or verified withdrawal.
    inactive = {row["nodeId"] for row in pilot.configured_nodes(state) if row.get("credentialRevoked")}
    require(not live & inactive and set(records) <= inactive, "revocation mismatch")
    return sorted(live), sorted(inactive)


def roster(batch, action):
    from build_normal_renewal_pilot import RESULT
    require(HEX.fullmatch(batch) and action in ("install", "finalize"), "invalid batch selection")
    # Only the installed, pinned normal renewal pilot understands the current journal and peer schema.
    root = secure(Path(secure(TRUST/"renewal-package").read_text("utf8").strip()))
    script = secure(root/"tools/lan_pilot.py")
    require(digest(script.read_bytes()) == RESULT, "normal renewal package differs")
    sys.path.insert(0, str(script.parent))
    import lan_pilot as pilot
    require(Path(pilot.__file__) == script, "wrong installed pilot")
    path = secure(Path(secure(TRUST/"layout-state").read_text("utf8").strip()))
    with pilot.leaf_writer(path/"leaf-rotation.lock"):
        state = pilot.load(path)
        journal = pilot._load_batch_journal(path)
        require(journal["batchDigest"] == batch and journal["phase"] in
                (("prepared", "staging", "staged") if action == "install" else ("switched",)),
                "wrong active publication")
        folder = secure(Path(journal["bundlePath"]))
        raw, manifest, bundles = pilot._batch_material(folder)
        pilot._assert_batch_journal(journal, manifest_raw=raw, manifest=manifest, bundle=folder)
        require(digest(raw) == batch, "batch changed")
        approved = verify_packet(path, manifest, bundles)
        with pilot.psycopg.connect(state["adminDSN"], connect_timeout=5) as conn:
            active, closed = membership(conn, pilot, path, state, manifest, bundles, approved)
            require(pilot.load(path) == state and pilot._load_batch_journal(path) == journal
                    and secure(folder/"batch.json").read_bytes() == raw, "publication changed")
    return dict(batch=batch, action=action, active=active, closed=closed)
