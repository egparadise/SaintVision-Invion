"""PC3-only membership proof for an existing, approved regular batch."""
from datetime import timedelta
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


def verify_packet(path, manifest, bundles, phase):
    import node_offline_renewal as regular
    from node_renewal_exchange import match_material, match_batch
    from node_renewal_stop import TTL
    raw, approval, response = packet(TRUST/"issuance"/"exchange", manifest["batchId"], regular)
    ca = regular.read(path/"ca.pem")
    # The original publication must have occurred during the signed request window.
    # The current stop still needs its full TTL. Installation preflight and issue
    # independently enforce remaining work, live channels and the DB deadline.
    at = regular.utc(manifest["createdAt"])
    now = regular.now()
    require(at <= now and now + timedelta(seconds=TTL) < regular.utc(manifest["overlapExpiresAt"]),
            "outside stop window")
    body, issuer, previous = regular.validate(raw, ca, at)
    require(regular.read(path/("renewal-"+body["operation"]+".request")) == raw, "wrong CP request")
    regular.verify_approval(TRUST, body, raw, approval, previous, issuer)
    _, leaves = regular.check_result(raw, response, ca, at)
    match = match_batch if phase == "prepared" else match_material
    match(dict(request=body, leaves=leaves, previous=previous, ca=ca, batch=manifest["batchId"]),
          manifest, bundles)
    return body


def membership(conn, pilot, path, state, manifest, bundles, approved, journal=None):
    from node_authority import lock_mode
    from node_renewal_survivors import history, validate_inventory
    records = history(conn, state)
    pending = {n for n, (_, _, archive) in records.items() if archive is None}
    if pending:
        from node_renewal_survivors import check_audit, open_departure, uses_next
        require(len(pending) == 1 and journal is not None and state.get("origin") == "fleet-founding"
                and pending <= set(bundles), "unfinished departure")
        removed, = pending
        live = set(validate_inventory(conn, pilot, path, state, records, pending=removed))
        require(live == set(bundles) - pending, "unexpected surviving nodes")
        doc, _ = open_departure(conn, pilot, state, journal, manifest, bundles, sorted(live),
                                journal["batchDigest"], removed, records[removed])
        tenant = state["tenantId"]
        require(conn.execute("SELECT kill_switch FROM inv.tenant_controls WHERE tenant_id=%s FOR SHARE NOWAIT",
                             (tenant,)).fetchone() == (True,), "assignments must remain closed")
        audit = conn.execute("""SELECT version,action,certificate_sha256,recorded_at
            FROM inv.node_channel_audit WHERE tenant_id=%s AND node_id=%s ORDER BY version""",
                             (tenant, removed)).fetchall()
        require(check_audit(audit, bundles[removed][1], switched=uses_next(doc)) == doc["revokedAt"],
                "revoked channel changed")
    else:
        live = set(validate_inventory(conn, pilot, path, state, records))
    require(lock_mode(conn, state["tenantId"]) == (approved["approvalMode"], approved["approvalModeVersion"]),
            "approval mode changed")
    rows = [row["nodeId"] for row in manifest["nodes"]]
    require(len(rows) == len(bundles) and set(rows) == (live | pending) == set(bundles) == set(approved["nodes"])
            and (state["tenantId"], state["epoch"]) == (approved["tenant"], approved["epoch"])
            and 2 <= len(live) <= 5 and all(NODE.fullmatch(n) for n in live), "approved membership differs")
    # Inventory validation proves every inactive entry by closed departure or verified withdrawal.
    inactive = {row["nodeId"] for row in pilot.configured_nodes(state) if row.get("credentialRevoked")}
    require(not live & inactive and set(records) <= inactive, "revocation mismatch")
    return sorted(live), sorted(inactive)


def channels(conn, pilot, state, manifest, bundles, journal, active=None):
    live = set(bundles) if active is None else set(active)
    from node_overlap_authorization import utc
    staged = set(journal["stagedNodeIds"])
    require(staged <= set(bundles) and (journal["phase"] not in ("staged", "switched")
            or live <= staged), "staged membership changed")
    for name, (_, proposal, _) in sorted(bundles.items()):
        if name not in live:
            continue
        row = pilot.node_by_id(state, name)
        version, pin, until, enabled, endpoint = pilot._channel_row(conn, state, row, lock=True)
        require(enabled and version == proposal["targetChannelVersion" if name in staged else "currentChannelVersion"]
                and pin == proposal["nextNodeCertificateSHA256" if name in staged else "currentNodeCertificateSHA256"]
                and endpoint == f'https://{row["nodeIP"]}:{row["nodePort"]}'
                and until > utc(manifest["overlapExpiresAt"]), "renewal channel changed")


def roster(batch, action, *, local=None):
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
        approved = verify_packet(path, manifest, bundles, journal["phase"])
        if local is None:
            connection = pilot.psycopg.connect(state["adminDSN"], connect_timeout=5)
        else:
            from node_departure_session import publication_session
            phases = ("prepared", "staging", "staged") if action == "install" else ("switched",)
            connection = publication_session(local, state, journal, bundles, pilot, phases)
        with connection as conn:
            active, closed = membership(conn, pilot, path, state, manifest, bundles, approved, journal)
            channels(conn, pilot, state, manifest, bundles, journal, active)
            require(pilot.load(path) == state and pilot._load_batch_journal(path) == journal
                    and secure(folder/"batch.json").read_bytes() == raw, "publication changed")
    return dict(batch=batch, action=action, active=active, closed=closed)
