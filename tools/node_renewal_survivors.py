"""Evidence checks for a revoked regular renewal participant. No network I/O."""
from dataclasses import replace
from datetime import datetime, timezone
from pathlib import Path

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from psycopg.rows import dict_row, tuple_row

from node_transition_approval import digest, require


def key_pin(pem):
    key = x509.load_pem_x509_certificate(pem).public_key()
    return digest(key.public_bytes(serialization.Encoding.DER, serialization.PublicFormat.SubjectPublicKeyInfo))


def revoked_identity(spec, files, revocations):
    old = files["previous-node-cert.pem"]
    new = files["node-cert.pem"]
    pins = [x509.load_pem_x509_certificate(p).fingerprint(hashes.SHA256()).hex() for p in (old, new)]
    require(pins == [spec["currentNodeCertificateSHA256"], spec["nextNodeCertificateSHA256"]]
            and pins[0] != pins[1] and set(pins) <= revocations and key_pin(old) == key_pin(new),
            "both bound leaves must be revoked on the same device key")
    return key_pin(old)


def check_audit(rows, spec, *, switched):
    before = spec["targetChannelVersion"] if switched else spec["currentChannelVersion"]
    pin = spec["nextNodeCertificateSHA256"] if switched else spec["currentNodeCertificateSHA256"]
    require(type(before) is int and before > 0 and len(rows) == before + 1
            and all(v == i for i, (v, *_) in enumerate(rows, 1))
            and all(a[3] < b[3] for a, b in zip(rows, rows[1:]))
            and rows[-2][1:3] == ("provision", pin) and rows[-1][1:3] == ("revoke", pin),
            "incomplete or superseded channel revocation")
    if switched:
        require(before == spec["currentChannelVersion"] + 1 and before >= 2
                and rows[-3][1:3] == ("provision", spec["currentNodeCertificateSHA256"]),
                "revocation does not follow the committed leaf")
    return rows[-1][3].astimezone(timezone.utc).isoformat()


def check_channels(conn, tenant, epoch, specs, removed, *, switched=True, historical=(), staged=None):
    """Caller holds the membership fence. Test both pins against real server authority."""
    from inv.errors import DomainError
    from inv.node_channels import assert_channel, proof

    require(removed in specs and 3 <= len(specs) <= 5, "invalid renewal cohort")
    with conn.cursor(row_factory=dict_row) as cur:
        rows = cur.execute("""
            SELECT c.*, n.status FROM inv.nodes n JOIN inv.node_channels c USING(tenant_id,node_id)
            WHERE n.tenant_id=%s AND n.recovery_epoch=%s AND c.recovery_epoch=n.recovery_epoch
            ORDER BY n.node_id FOR SHARE OF n,c NOWAIT
        """, (tenant, epoch)).fetchall()
        require([row["node_id"] for row in rows] == sorted(set(specs) | set(historical)), "channel inventory differs")
        for row in rows:
            actual = proof(row)
            if actual.node_id not in specs:
                require(not row["enabled"] and row["status"] == "quarantined", "historical channel reactivated")
                continue
            spec = specs[actual.node_id]
            advanced = switched if staged is None else actual.node_id in staged
            version = spec["targetChannelVersion"] if advanced else spec["currentChannelVersion"]
            pin = spec["nextNodeCertificateSHA256"] if advanced else spec["currentNodeCertificateSHA256"]
            require(actual.certificate_sha256 == pin and actual.tenant_id == tenant and actual.recovery_epoch == epoch,
                    "channel identity differs")
            if actual.node_id != removed:
                require(row["status"] != "quarantined" and actual.version == version and row["enabled"],
                        "survivor unavailable")
                assert_channel(cur, actual)
                continue
            require(not row["enabled"] and row["status"] == "quarantined" and actual.version == version + 1,
                    "revoked device must remain isolated")
            for fingerprint in (spec["currentNodeCertificateSHA256"], spec["nextNodeCertificateSHA256"]):
                try:
                    assert_channel(cur, replace(actual, certificate_sha256=fingerprint))
                except DomainError as exc:
                    if (exc.code, exc.status) != ("NODE-0033", 403):
                        raise
                else:
                    raise ValueError("revoked leaf accepted")
    with conn.cursor(row_factory=tuple_row) as cur:
        rows = cur.execute("""SELECT version,action,certificate_sha256,recorded_at
            FROM inv.node_channel_audit WHERE tenant_id=%s AND node_id=%s ORDER BY version""",
                           (tenant, removed)).fetchall()
    return check_audit(rows, specs[removed], switched=switched)


INSTALL = "saintvision/renewal-revoked-install/v1"
SWITCHED = "saintvision/renewal-revoked-switched/v1"
ABORT = "saintvision/renewal-revoked-abort/v1"
CLOSED = "saintvision-lan-post-renewal-departure:1"


def uses_next(doc):
    return doc["purpose"] == SWITCHED or (doc["purpose"] == INSTALL and
            doc["removedNodeId"] in doc["installation"]["stagedNodeIds"])


def installation_progress(pilot, doc, journal, members, *, replay):
    initial = doc["installation"]
    removed = doc["removedNodeId"]
    staged = set(initial["stagedNodeIds"])
    current = set(journal["stagedNodeIds"])
    require(initial["phase"] in ("prepared", "staging", "staged")
            and (initial["phase"] == "prepared") == (not staged)
            and (initial["phase"] == "staged") == (staged == set(members))
            and initial["stagedNodeIds"] == sorted(staged)
            and digest(pilot._canonical_json(initial)) == doc["journalSHA256"]
            and (replay or initial == journal)
            and dict(journal, phase=initial["phase"], stagedNodeIds=sorted(staged)) == initial
            and journal["phase"] in ("prepared","staging","staged","switched","finalized")
            and staged <= current <= set(members) and journal["stagedNodeIds"] == sorted(current)
            and (removed in staged) == (removed in current)
            and (journal["phase"] not in ("switched","finalized") or current >= set(members)-{removed}),
            "installation history changed")


def open_departure(conn, pilot, state, journal, batch, bundles, active, batch_digest, removed, record):
    """The caller has locked and authenticated history and validated the live inventory."""
    doc, pin, closed = record
    expected = [dict(nodeId=n, channelVersion=bundles[n][1]["targetChannelVersion"],
                     certificate=bundles[n][1]["nextNodeCertificateSHA256"]) for n in active]
    proposal = bundles[removed][1]
    require(closed is None and doc["purpose"] in (INSTALL, SWITCHED)
            and doc["batchSHA256"] == batch_digest and doc["batchId"] == batch["batchId"]
            and doc["remaining"] == expected and doc["oldCertificate"] == proposal["currentNodeCertificateSHA256"]
            and doc["nextCertificate"] == proposal["nextNodeCertificateSHA256"]
            and doc["quarantine"]["mode"] == "operator"
            and doc["quarantine"] == isolation(conn, state["tenantId"], state["epoch"], removed, None),
            "open departure evidence differs")
    if doc["purpose"] == INSTALL:
        installation_progress(pilot, doc, journal, bundles, replay=True)
    else:
        require(journal["phase"] == "switched" and journal["stagedNodeIds"] == sorted(bundles)
                and doc["journalSHA256"] == digest(pilot._canonical_json(journal)), "switch history differs")
    require(uses_next(doc) == (removed in journal["stagedNodeIds"]), "revoked stage differs")
    return doc, pin


def verify_document(raw, signatures, when, *, trust=None):
    from node_departure_receipt import verify_custodians
    from node_transition_approval import TRUST
    d = _departure(raw, when, single=False)
    verify_custodians(TRUST if trust is None else trust, d["purpose"], raw, d["requester"], signatures)
    return d


def recorded_departure(conn, raw, signatures, when, *, trust=None):
    from node_departure_receipt import recorded_use, single_document
    if not single_document(raw):
        return verify_document(raw, signatures, when, trust=trust)
    doc = _departure(raw, when, single=True)
    recorded_use(conn, doc, raw, signatures, "node-departure")
    return doc


def _departure(raw, when, *, single):
    import json
    from uuid import UUID
    from node_departure_receipt import MODE_FIELDS, canonical, single_document, stamp
    from node_transition_approval import NODE, HEX, unique

    require(0 < len(raw) <= 32768, "invalid departure document size")
    d = json.loads(raw, object_pairs_hook=unique)
    require(single_document(raw) == single, "departure approval mode differs")
    require(raw == canonical(d) and set(d) == (MODE_FIELDS if single else set()) | {
        "purpose", "authorization", "requester", "tenant", "epoch", "issuedAt", "expires",
        "batchId", "batchSHA256", "originalCommitSHA256", "journalSHA256", "removedNodeId",
        "revokedVersion", "revokedAt", "reason", "oldCertificate", "nextCertificate", "keySHA256",
        "remaining", "generation", "previousApprovalSHA256", "quarantine", "attempts", "workSHA256"
    } | ({"installation"} if d.get("purpose") == INSTALL else set()) and d["purpose"] in (SWITCHED, ABORT, INSTALL), "invalid departure document")
    for name in ("tenant", "epoch", "authorization", "requester"):
        require(str(UUID(d[name])) == d[name], "invalid identity")
    require(UUID(d["authorization"]).version == 4 and NODE.fullmatch(d["removedNodeId"])
            and type(d["generation"]) is int and d["generation"] >= 1
            and (d["previousApprovalSHA256"] is None if d["generation"] == 1
                 else HEX.fullmatch(d["previousApprovalSHA256"]))
            and type(d["revokedVersion"]) is int and d["revokedVersion"] > 1
            and stamp(d["revokedAt"]) <= stamp(d["issuedAt"]) <= when < stamp(d["expires"]),
            "departure identity, chain or validity differs")
    require(all(HEX.fullmatch(d[k]) for k in ("batchSHA256", "originalCommitSHA256", "journalSHA256",
                                             "oldCertificate", "nextCertificate", "keySHA256", "workSHA256"))
            and d["oldCertificate"] != d["nextCertificate"], "invalid departure binding")
    rows = d["remaining"]
    require(type(rows) is list and 2 <= len(rows) <= 4
            and all(set(row) == {"nodeId", "channelVersion", "certificate"}
                    and NODE.fullmatch(row["nodeId"]) and HEX.fullmatch(row["certificate"])
                    and type(row["channelVersion"]) is int and row["channelVersion"] > 0 for row in rows)
            and [r["nodeId"] for r in rows] == sorted({r["nodeId"] for r in rows} - {d["removedNodeId"]}),
            "invalid signed survivor cohort")
    return d


def fence(conn, tenant, epoch):
    from install_renewal_departures import ready
    ready(conn)
    conn.execute("SET LOCAL lock_timeout='250ms'")
    conn.execute("SET LOCAL statement_timeout='3s'")
    conn.execute("SELECT set_config('inv.tenant_id',%s,true)", (tenant,))
    require(conn.execute("SELECT pg_try_advisory_xact_lock(hashtextextended(%s,0))",
                         (tenant + "/" + epoch,)).fetchone() == (True,), "membership writer busy")
    require(conn.execute("SELECT epoch::text FROM inv.control_epoch WHERE singleton FOR SHARE NOWAIT").fetchone()
            == (epoch,), "control epoch changed")


def history(conn, state, *, trust=None):
    """Revalidate every generation, including closed ones after approval expiry."""
    from node_transition_approval import unique
    import json

    tenant, epoch = state["tenantId"], state["epoch"]
    fence(conn, tenant, epoch)
    rows = conn.execute("""SELECT a.approval,a.signatures,a.applied_at,a.approval_sha,a.authorization_id::text,
        a.batch_sha,a.original_commit,a.removed_node,a.revoked_version,a.generation,a.previous_sha,
        z.archive,z.archive_sha FROM inv.renewal_departures a
        LEFT JOIN inv.renewal_departure_closures z USING(tenant,epoch,authorization_id)
        WHERE a.tenant=%s AND a.epoch=%s ORDER BY a.generation""", (tenant, epoch)).fetchall()
    prior = None
    records = {}
    for number, row in enumerate(rows, 1):
        raw, sigs, applied = bytes(row[0]), row[1], row[2]
        doc = recorded_departure(conn, raw, sigs, applied, trust=trust)
        node = doc["removedNodeId"]
        require((doc["tenant"], doc["epoch"], doc["generation"], doc["previousApprovalSHA256"])
                == (tenant, epoch, number, prior)
                and row[3:11] == (digest(raw), doc["authorization"], doc["batchSHA256"],
                                   doc["originalCommitSHA256"], node, doc["revokedVersion"], number, prior),
                "departure ledger differs")
        require(node not in records, "duplicate departure identity")
        prior = digest(raw)
        archive = None
        if row[11] is not None:
            data = bytes(row[11])
            archive = json.loads(data, object_pairs_hook=unique)
            require(digest(data) == row[12] and archive["departureApprovalSHA256"] == prior
                    and digest(archive["batchManifest"].encode()) == doc["batchSHA256"],
                    "departure closure differs")
        else:
            require(number == len(rows), "unfinished departure predecessor")
        records[node] = (doc, prior, archive)
    return records


def require_idle(conn, tenant, names, staging=None):
    from node_work_preflight import check_pending_work
    check_pending_work(conn, tenant, sorted(names))
    require(not conn.execute("""SELECT 1 FROM inv.terminal_connections c JOIN inv.tool_claims t
        USING(tenant_id,command_id) WHERE c.tenant_id=%s AND t.node_id=ANY(%s)
        AND c.connection_id IS NOT NULL AND c.expires_at>clock_timestamp() LIMIT 1""",
                             (tenant, sorted(names))).fetchone(), "active terminal remains")
    require(not conn.execute("""SELECT 1 FROM inv.node_renewal_fences WHERE tenant_id=%s
        AND phase IN ('waiting','restarting') AND NOT (
            phase='restarting' AND node_id IS NOT DISTINCT FROM %s AND EXISTS (
                SELECT FROM inv.node_renewal_scopes s WHERE s.attempt_id=node_renewal_fences.attempt_id
                AND s.batch_sha256=%s AND s.publication='install')) LIMIT 1""",
                         (tenant, *(staging or (None,None)))).fetchone(),
            "complete waiting or restarting handoff first")


def isolation(conn, tenant, epoch, node, reason):
    row = conn.execute("""SELECT r.operation,r.response,a.content_digest,a.quarantine_evidence,r.request_id::text
        FROM inv.containment_requests r JOIN inv.containment_approvals a
          ON a.tenant_id=r.tenant_id AND a.consumed_request_id=r.request_id AND a.node_id=r.node_id
        WHERE r.tenant_id=%s AND r.node_id=%s AND r.operation IN ('resume','quarantine')
          AND r.response IS NOT NULL AND a.status='consumed' AND a.recovery_epoch=%s
        ORDER BY (r.response->'control'->>'version')::bigint DESC LIMIT 1""",(tenant,node,epoch)).fetchone()
    if not row or row[0] != "quarantine":
        require(isinstance(reason, str) and 0 < len(reason.strip()) <= 300 and reason.isprintable(),
                "two custodians must attest the automatic quarantine cause")
        return dict(mode="automatic", status="quarantined", cause=reason)
    receipt = row[1]["quarantineReceipt"]
    require(receipt["evidence"] == row[3] and receipt["approvalDigest"] == row[2]
            and receipt["receiptId"] == row[4] and receipt["nodeId"] == node,
            "quarantine evidence differs")
    return dict(mode="operator", receipt=receipt)


def withdrawn_devices(conn, state):
    tenant, epoch = state["tenantId"], state["epoch"]
    if not conn.execute("SELECT 1 FROM sv_transition.membership_withdrawals "
                        "WHERE tenant=%s AND epoch=%s LIMIT 1", (tenant, epoch)).fetchone():
        return {}
    from node_departure_receipt import read_withdrawn_devices
    return read_withdrawn_devices(conn, tenant=tenant, epoch=epoch)


def validate_inventory(conn, pilot, path, state, records, *, pending=None):
    """No unsigned exclusions. A closed record survives later ordinary rotations."""
    from node_preserved_registration import check_inventory, effective_members
    from node_transition_approval import unique
    import json

    tenant, epoch = state["tenantId"], state["epoch"]
    config = {row["nodeId"]:row for row in pilot.configured_nodes(state)}
    marked = {name for name, row in config.items() if row.get("credentialRevoked")}
    live = {row["nodeId"] for row in pilot.active_configured_nodes(state)}
    withdrawn = withdrawn_devices(conn, state)
    require(marked == set(records) | set(withdrawn) and set(config) == live | marked and len(live) >= 2,
            "revocation marker and approved history differ")
    preserved = check_inventory(conn, tenant, epoch, lock=False)
    from node_founding_legacy import verified_legacy_ids
    retired = verified_legacy_ids(conn, tenant, epoch)
    registered = [r[0] for r in conn.execute("SELECT node_id FROM inv.nodes WHERE tenant_id=%s", (tenant,))]
    require(set(effective_members(registered, [*preserved, *retired])) == set(config), "registration inventory differs")
    for name in withdrawn.keys() - records.keys():
        w = withdrawn[name]
        require(w["departure"] is None and w["withdrawnVersion"] == w["revokedVersion"] + 1,
                "unmatched retirement predecessor")
        row = conn.execute("""SELECT n.status,c.enabled,c.version,c.certificate_sha256 FROM inv.nodes n
            JOIN inv.node_channels c USING(tenant_id,node_id) WHERE n.tenant_id=%s AND n.node_id=%s
            AND n.recovery_epoch=%s AND c.recovery_epoch=n.recovery_epoch FOR SHARE OF n,c NOWAIT""",
                           (tenant, name, epoch)).fetchone()
        require(row == ("quarantined", False, w["withdrawnVersion"], w["certificate"]),
                "retired channel changed")
    for name, (doc, sha, archive) in records.items():
        require(config[name].get("credentialRevocationReason") == doc["reason"],
                "local revocation reason differs")
        expected = doc["nextCertificate"] if uses_next(doc) else doc["oldCertificate"]
        row = conn.execute("""SELECT n.status,c.enabled,c.version,c.certificate_sha256 FROM inv.nodes n
            JOIN inv.node_channels c USING(tenant_id,node_id) WHERE n.tenant_id=%s AND n.node_id=%s
            AND n.recovery_epoch=%s AND c.recovery_epoch=n.recovery_epoch FOR SHARE OF n,c NOWAIT""",
                           (tenant, name, epoch)).fetchone()
        version = doc["revokedVersion"]
        if name in withdrawn:
            w = withdrawn[name]
            require(archive and w["revokedVersion"] == version and w["withdrawnVersion"] == version + 1
                    and w["certificate"] == expected
                    and w["departure"] == dict(approvalSha256=sha,archiveSha256=digest(pilot._canonical_json(archive)),
                                               originalCommitSha256=doc["originalCommitSHA256"]),
                    "retirement differs from the signed departure")
            version += 1
        require(row == ("quarantined", False, version, expected), "revocation no longer current")
        if archive is None:
            require(pending == name, "departure has not been closed")
            continue
        manifest = json.loads(archive["batchManifest"], object_pairs_hook=unique)
        location = pilot._batch_archive_path(path, manifest)
        if archive.get("schemaVersion") == CLOSED:
            location = departure_path(location, doc)
        pilot.worker_rotation._require_settled_archive(location)
        require(pilot.worker_rotation._history_bytes(location, limit=1024*1024) == pilot._canonical_json(archive),
                "signed departure archive differs from ledger")
        journal = json.loads(archive["journalRaw"], object_pairs_hook=unique)
        from node_transition_approval import secure
        raw, old, bundles = pilot._batch_material(secure(Path(journal["bundlePath"])))
        if doc["purpose"] == INSTALL:
            installation_progress(pilot, doc, journal, bundles, replay=True)
        require(digest(raw) == doc["batchSHA256"] and (doc["purpose"] == INSTALL
                or digest(archive["journalRaw"].encode()) == doc["journalSHA256"])
                and key_pin(bundles[name][2]["node-cert.pem"]) == doc["keySHA256"],
                "departure archive predecessor differs")
        aborted = doc["purpose"] == ABORT
        signer = archive["currentControl"].encode() if aborted else bundles[name][2]["control-cert.pem"]
        cert = x509.load_pem_x509_certificate(signer)
        require(cert.fingerprint(hashes.SHA256()).hex() == old[
            "currentControlCertificateSHA256" if aborted else "nextControlCertificateSHA256"],
                "departure signer changed")
        body = dict(archive)
        signature = bytes.fromhex(body.pop("controlSignature"))
        cert.public_key().verify(signature, pilot._canonical_json(body))
    if records:
        blocked = {doc["keySHA256"] for doc, _, _ in records.values()}
        for name in live:
            certificate = pilot.node_certificate_path(path, state, config[name])
            require(key_pin(pilot.worker_rotation._regular(certificate)) not in blocked, "revoked device key")
    return live


def linked_origin(origin, records, raw, removed):
    """A second decision against an already closed batch must bind its predecessor."""
    for node, (doc, sha, saved) in records.items():
        if node == removed:
            break
        if doc["batchSHA256"] == digest(raw):
            require(saved, "previous departure has not closed")
            origin = digest(b"renewal-successor\0" + bytes.fromhex(origin) + bytes.fromhex(sha))
    return origin


def check_material(conn, pilot, path, state, raw, batch, bundles, journal, doc, records, *, revoked_pins, commits, replay=False, staging=None):
    from node_overlap_recovery import committed_fleet
    from node_departure_receipt import canonical
    import peer_policy_phase as phase

    tenant, epoch, removed = state["tenantId"], state["epoch"], doc["removedNodeId"]
    switched = uses_next(doc)
    installing = doc["purpose"] == INSTALL
    if installing:
        installation_progress(pilot, doc, journal, bundles, replay=replay)
        if journal["phase"] not in ("switched","finalized"):
            require(datetime.now(timezone.utc) < pilot.worker_rotation._utc(batch["overlapExpiresAt"]),
                    "installation overlap has expired")
    elif switched:
        require(journal["phase"] in ("switched","finalized") and journal["stagedNodeIds"] == sorted(bundles),
                "not a fully switched batch")
    else:
        require(doc["purpose"] == ABORT and journal["phase"] == "prepared" and journal["stagedNodeIds"] == []
                and pilot.worker_rotation._utc(batch["overlapExpiresAt"]) < datetime.now(timezone.utc),
                "only expired unstaged batches may abort")
    require(removed in bundles
            and batch["schemaVersion"] == phase.BATCH_SCHEMA and batch["batchId"] == doc["batchId"]
            and digest(raw) == doc["batchSHA256"] and batch["tenantId"] == tenant == doc["tenant"]
            and batch["recoveryEpoch"] == epoch == doc["epoch"] and batch["caBundleSHA256"] == state["caBundleSHA256"]
            and (installing or digest(pilot._canonical_json(journal)) == doc["journalSHA256"]
                 or switched and journal["phase"] == "finalized" and records[removed][2] is not None
                 and records[removed][2].get("schemaVersion") == "saintvision-lan-revoked-batch:1"
                 and digest(pilot._canonical_json(dict(journal, phase="switched"))) == doc["journalSHA256"]),
            "not the approved switched batch")
    active = validate_inventory(conn, pilot, path, state, records, pending=removed)
    earlier = (set(records) | set(withdrawn_devices(conn, state))) - {removed}
    require(not earlier.intersection(bundles) or journal["phase"] == "finalized",
            "unfinished predecessor departure")
    require(active == set(bundles) - earlier - {removed}, "unapproved cohort difference")
    selected = bundles[removed][1]
    version = "targetChannelVersion" if switched else "currentChannelVersion"
    pin = "nextNodeCertificateSHA256" if switched else "currentNodeCertificateSHA256"
    require(doc["revokedVersion"] == selected[version] + 1
            and doc["oldCertificate"] == selected["currentNodeCertificateSHA256"]
            and doc["nextCertificate"] == selected["nextNodeCertificateSHA256"]
            and doc["keySHA256"] == revoked_identity(selected, bundles[removed][2], revoked_pins),
            "revoked identity differs")
    if installing:
        version, pin = "targetChannelVersion", "nextNodeCertificateSHA256"
    expected = [dict(nodeId=n, channelVersion=bundles[n][1][version],
                     certificate=bundles[n][1][pin]) for n in sorted(active)]
    require(canonical(doc["remaining"]) == canonical(expected), "approved survivors differ")
    control = pilot.worker_rotation._regular(path/"control-cert.pem")
    if installing or switched:
        if installing:
            target = bundles[removed][2]["control-cert.pem"]
            allowed = {batch["nextControlCertificateSHA256"]}
            if journal["phase"] not in ("switched","finalized"):
                allowed.add(batch["currentControlCertificateSHA256"])
            require(pilot.fingerprint(x509.load_pem_x509_certificate(control)) in allowed, "control changed")
            control = target
        origin, _ = committed_fleet(raw, bundles, commits, control)
    else:
        origin = abort_origin(raw, commits["previous"])
    require(linked_origin(origin, records, raw, removed) == doc["originalCommitSHA256"], "original commitment differs")
    require(conn.execute("SELECT kill_switch FROM inv.tenant_controls WHERE tenant_id=%s FOR SHARE NOWAIT",
                         (tenant,)).fetchone() == (True,), "close assignments before recovery")
    require(staging is None or replay and installing and staging in active,
            "only a surviving installer can stage")
    require_idle(conn, tenant, active, (staging,digest(raw)) if staging else None)
    specs = {n:b[1] for n,b in bundles.items() if n not in earlier}
    revoked = check_channels(conn, tenant, epoch, specs, removed, switched=switched, historical=set(records) - {removed},
                             staged=journal["stagedNodeIds"] if installing else None)
    require(revoked == doc["revokedAt"], "actual revocation time differs")
    q = isolation(conn, tenant, epoch, removed, doc["quarantine"].get("cause"))
    require(canonical(q) == canonical(doc["quarantine"]), "isolation proof differs")
    if q["mode"] == "operator":
        require(q["receipt"]["evidence"]["certificate"] == (doc["nextCertificate"] if switched else doc["oldCertificate"]), "quarantine leaf differs")
    attempts = removed_attempts(conn,tenant,epoch,removed,digest(raw),origin)
    require(canonical(attempts) == canonical(doc["attempts"]), "removed device attempts changed")
    return active, commits


def commit_bytes(pilot, path, folder, members, journal, *, installing=False):
    """An interrupted switched publication can lack files. Never replace an existing receipt."""
    import peer_policy_phase as phase
    from node_transition_approval import secure

    result = {}
    key = None
    for name, (raw, spec, _) in members.items():
        target = folder / (name + ".json")
        if target.exists() or target.is_symlink():
            result[name] = pilot.worker_rotation._regular(secure(target))
            continue
        require(installing or journal["phase"] == "switched" and journal["stagedNodeIds"] == sorted(members),
                "missing original commit receipt")
        if key is None:
            key = serialization.load_pem_private_key(
                pilot.worker_rotation._regular(path / "control-key.pem"), password=None)
        body = phase.commit_body(spec, raw)
        signature = key.sign(pilot._canonical_json(body))
        result[name] = pilot._canonical_json(dict(body, controlSignature=signature.hex()))
    return result


def require_no_withdrawal(conn, state):
    # history() has acquired the transaction's membership fence, including on replay.
    require(conn.execute("""SELECT 1 FROM sv_transition.membership_withdrawals
        WHERE tenant=%s AND epoch=%s LIMIT 1""", (state["tenantId"],state["epoch"])).fetchone() is None,
        "permanent withdrawal history is not supported by the restricted renewal")


def authorize(conn, pilot, path, state, journal, batch_material, folder, revocations, *, apply, abort=None, persisted=False, staging=None, exceptional=False):
    """Validate a proposed or applied decision in the caller's transaction."""
    import json
    from node_transition_approval import secure, unique
    from psycopg.types.json import Jsonb

    from node_departure_receipt import draft_mode, single_document
    raw, batch, members = batch_material
    if not persisted:
        conn.execute("SET LOCAL lock_timeout=250")
        conn.execute("SELECT set_config('inv.tenant_id',%s,true)", (state["tenantId"],))
        mode_fields = draft_mode(conn, state["tenantId"])
    records = history(conn, state)
    if exceptional:
        require_no_withdrawal(conn, state)
    root = secure(folder)
    approval = secure(root / "approval.json").read_bytes()
    single = single_document(approval)
    detached = root / "signatures.json"
    if single:
        require(not detached.exists() and not detached.is_symlink(), "unexpected detached signatures")
        signatures = {}
    else:
        signatures = json.loads(secure(detached).read_bytes(), object_pairs_hook=unique)
    pins = pilot._load_revocations(secure(revocations))
    sha = digest(approval)
    existing = [n for n, (_, saved, _) in records.items() if saved == sha]
    require(existing or not persisted, "apply departure before publishing evidence")
    if existing:
        node, = existing
        doc, _, closed = records[node]
        stored = conn.execute("SELECT signatures FROM inv.renewal_departures WHERE approval_sha=%s "
                              "AND tenant=%s AND epoch=%s AND removed_node=%s",
                              (sha,state["tenantId"],state["epoch"],node)).fetchone()
        require(stored == (signatures,), "departure signatures differ")
    else:
        when = conn.execute("SELECT clock_timestamp()").fetchone()[0]
        require(single == bool(mode_fields), "departure approval mode changed")
        if single:
            doc = _departure(approval, when, single=True)
        else:
            doc = verify_document(approval, signatures, when)
        node = doc["removedNodeId"]
        previous = list(records.values())
        require(node not in records and doc["generation"] == len(records) + 1
                and doc["previousApprovalSHA256"] == (previous[-1][1] if previous else None),
                "stale departure chain")
        records[node] = (doc, sha, None)
    require((doc["purpose"] == ABORT) == (abort is not None), "departure purpose differs")
    commits = abort if abort is not None else commit_bytes(pilot, path, root, members, journal,
                                                          installing=doc["purpose"] == INSTALL)
    active, _ = check_material(conn, pilot, path, state, raw, batch, members, journal, doc, records,
                               revoked_pins=pins, commits=commits, replay=bool(existing), staging=staging)
    if abort is not None:
        verify_abort(conn, pilot, path, state, batch_material, active, abort, node)
    import node_renewal_unknown as work
    if existing:
        work.require_closed(conn, state["tenantId"], node, doc["workSHA256"])
    else:
        require(work.snapshot(conn, state["tenantId"], node) == doc["workSHA256"],
                "pending work differs from signed departure")
    if not existing:
        # A dry run checks the real authorization but cannot retain its use.
        with conn.transaction(force_rollback=not apply):
            if single:
                from node_authority import authorize_operation
                from node_transition_approval import TRUST
                authorize_operation(conn, doc, approval, None, TRUST, "node-departure", None)
            if apply:
                work.close_work(conn, state["tenantId"], node, doc["workSHA256"])
                conn.execute("""INSERT INTO inv.renewal_departures
                    (authorization_id,tenant,epoch,batch_sha,original_commit,removed_node,revoked_version,
                     generation,previous_sha,approval,signatures,approval_sha)
                    VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)""",
                    (doc["authorization"], doc["tenant"], doc["epoch"], digest(raw), doc["originalCommitSHA256"],
                     node, doc["revokedVersion"], doc["generation"], doc["previousApprovalSHA256"],
                     approval, Jsonb(signatures), sha))
    return doc, sha, active, commits


def retained_limits(conn, doc):
    """Count outstanding allocations just as project admission does, including expired ones."""
    rows = conn.execute("""
        SELECT l.project_id,r.kind,count(*),sum(l.amount)
        FROM inv.resource_leases l JOIN inv.resources r USING(tenant_id,resource_id)
        WHERE l.tenant_id=%s AND r.node_id=%s AND l.released_at IS NULL
        GROUP BY l.project_id,r.kind ORDER BY l.project_id,r.kind
        """, (doc["tenant"], doc["removedNodeId"])).fetchall()
    return dict(retainedLeases=[dict(projectId=p, kind=k, count=n, amount=int(total))
                                for p, k, n, total in rows],
                projectLimitReviewRequired=bool(rows),
                projectLimitNotice=("Review project limits before resuming assignment. "
                                    "Unreleased leases still count against project limits.") if rows else None)


def close_record(conn, doc, archive):
    key = doc["authorization"]
    conn.execute("""INSERT INTO inv.renewal_departure_closures
        (authorization_id,tenant,epoch,archive,archive_sha) VALUES(%s,%s,%s,%s,%s)
        ON CONFLICT(authorization_id) DO NOTHING""", (key, doc["tenant"], doc["epoch"], archive, digest(archive)))
    row = conn.execute("""SELECT archive,archive_sha FROM inv.renewal_departure_closures
        WHERE authorization_id=%s AND tenant=%s AND epoch=%s""", (key, doc["tenant"], doc["epoch"])).fetchone()
    require(row and bytes(row[0]) == archive and row[1] == digest(archive), "different departure archive on replay")


def recovery_members(conn, pilot, state, origin, batch_raw, bundles, journal, versions):
    """Only the restricted recovery projection is available to this login."""
    from node_departure_receipt import canonical
    from install_renewal_departures import ready
    tenant, epoch = state["tenantId"], state["epoch"]
    ready(conn)
    row = conn.execute("SELECT * FROM sv_transition.renewal_departure_read(%s,%s,%s)",
                       (tenant,epoch,origin)).fetchone()
    require(row and row[4] is None and row[5] is None, "open approved departure required")
    raw = bytes(row[0])
    d = recorded_departure(conn, raw, row[1], row[2])
    removed = d["removedNodeId"]
    if d["purpose"] == INSTALL:
        installation_progress(pilot, d, journal, bundles, replay=True)
    advanced = uses_next(d)
    require(d["purpose"] in (INSTALL, SWITCHED) and d["originalCommitSHA256"] == origin
            and d["tenant"] == tenant and d["epoch"] == epoch and d["previousApprovalSHA256"] == row[3]
            and d["batchSHA256"] == digest(batch_raw) and (d["purpose"] == INSTALL or d["journalSHA256"] == digest(pilot._canonical_json(journal)))
            and removed in versions and row[6:10] == ("quarantined", versions[removed]+int(advanced), False,
                    d["nextCertificate"] if advanced else d["oldCertificate"])
            and row[7] == d["revokedVersion"], "recovery departure binding differs")
    spec = bundles[removed][1]
    require(d["oldCertificate"] == spec["currentNodeCertificateSHA256"]
            and d["nextCertificate"] == spec["nextNodeCertificateSHA256"]
            and d["keySHA256"] == key_pin(bundles[removed][2]["node-cert.pem"])
            and d["revokedAt"] == check_audit([(v,a,p,datetime.fromisoformat(t)) for v,a,p,t in row[10]],
                                               spec, switched=advanced), "recovery audit differs")
    remaining = {n:v for n,v in versions.items() if n != removed}
    expected = [dict(nodeId=n,channelVersion=remaining[n],certificate=bundles[n][1]["nextNodeCertificateSHA256"])
                for n in sorted(remaining)]
    require(canonical(expected) == canonical(d["remaining"])
            and sorted(remaining) == sorted(n["nodeId"] for n in pilot.active_configured_nodes(state))
            and any(n["nodeId"] == removed and n.get("credentialRevoked") is True
                    for n in pilot.configured_nodes(state)), "recovery roster differs")
    actual = conn.execute("SELECT node_id,version FROM sv_transition.overlap_lock_fleet(%s,%s) ORDER BY node_id",
                          (tenant,epoch)).fetchall()
    require(actual == sorted(remaining.items()), "unexpected active recovery channel")
    return remaining, digest(raw)



def abort_origin(raw, previous):
    return digest(ABORT.encode() + b"\0" + bytes.fromhex(digest(raw)) + bytes.fromhex(digest(previous)))


def verify_abort(conn, pilot, path, state, material, active, evidence, removed):
    """Stage flags alone cannot establish that an install never started."""
    from node_transition_approval import secure, unique
    from node_transition_closure import verify_device_finalization
    import json
    import peer_policy_phase as phase

    raw, batch, members = material
    old = json.loads(evidence["previous"], object_pairs_hook=unique)
    terminal = json.loads(old["terminalJournalRaw"], object_pairs_hook=unique)
    folder = secure(Path(terminal["bundlePath"]))
    prior_raw, prior, prior_members = pilot._batch_material(folder)
    pilot._assert_batch_journal(terminal, manifest_raw=prior_raw, manifest=prior, bundle=folder)
    # The predecessor still included this member even if its abort closure
    # committed just before the journal replacement was interrupted.
    require(set(members) - active == {removed}, "unexpected abort subject")
    exclusions = {node for node, (_, _, saved) in history(conn, state).items()
                  if saved and node != removed}
    location = pilot._batch_archive_path(path, prior)
    pilot.worker_rotation._require_settled_archive(location)
    require(terminal["phase"] == "finalized" and prior_raw == old["batchManifest"].encode()
            and pilot.worker_rotation._history_bytes(location, limit=1024*1024) == evidence["previous"]
            and pilot._canonical_json(old) == evidence["previous"]
            and prior["nextControlCertificateSHA256"] == batch["currentControlCertificateSHA256"]
            and all(prior[k] == batch[k] for k in ("tenantId","recoveryEpoch","caBundleSHA256"))
            and set(old["nodeFinalizations"]) - exclusions == set(members)
            and prior["batchId"] != batch["batchId"], "unverified predecessor")
    control = pilot.worker_rotation._regular(path / "control-cert.pem")
    cert = x509.load_pem_x509_certificate(control)
    require(cert.fingerprint(hashes.SHA256()).hex() == batch["currentControlCertificateSHA256"],
            "control certificate has switched")
    signature = bytes.fromhex(old.pop("controlSignature"))
    cert.public_key().verify(signature, pilot._canonical_json(old))
    now = datetime.now(timezone.utc)
    deadline = pilot.worker_rotation._utc(batch["overlapExpiresAt"])
    require(set(evidence["floors"]) == active and now > deadline, "missing current floor or live overlap")
    for name, (_, spec, files) in members.items():
        prior_proposal, previous, previous_files = prior_members[name]
        require(previous["targetChannelVersion"] == spec["currentChannelVersion"]
                and previous_files["node-cert.pem"] == files["previous-node-cert.pem"]
                and previous_files["peer-policy-final.json"] == files["previous-peer-policy.json"],
                "not the current predecessor")
        verify_device_finalization(conn, state, json.loads(old["nodeFinalizations"][name]),
                                   prior_proposal, previous_files)
        if name in active:
            node = pilot.node_by_id(state, name)
            observed = evidence["floors"][name]
            pilot._plain_cp_floor(path, state, node, pilot._channel_row(conn,state,node),
                                  observed, evidence["nonce"], now)
            phase.match_floor(observed, spec, "current")
            require(observed["observedAt"] > deadline.timestamp(), "floor predates overlap expiry")
    return terminal


def after_abort(conn, pilot, path, state, archive_raw, bundles):
    """Project only the signed, immediately preceding archive of a completed abort."""
    active = {n["nodeId"] for n in pilot.active_configured_nodes(state)}
    if set(bundles) == active:
        return bundles
    records = history(conn, state)
    require(active == validate_inventory(conn, pilot, path, state, records), "unverified inventory")
    projected = set(bundles)
    for removed, (doc, _, archive) in records.items():
        if removed not in projected:
            continue
        projected.remove(removed)
        verify_projection(archive_raw, doc, archive, projected)
    require(projected == active, "unapproved predecessor change")
    return {n: bundles[n] for n in active}


def verify_projection(archive_raw, doc, archive, active):
    require(archive["previousArchiveSHA256"] == digest(archive_raw)
            and ((doc["purpose"] == ABORT and
                  doc["originalCommitSHA256"] == abort_origin(archive["batchManifest"].encode(), archive_raw))
                 or (doc["purpose"] == SWITCHED and archive["schemaVersion"] == CLOSED))
            and active == {n["nodeId"] for n in doc["remaining"]}, "different abort predecessor")


def installation_clock(pilot, batch):
    """Keep countdowns outside the signed proposal and machine-readable stdout."""
    import math
    import sys

    deadline = pilot.worker_rotation._utc(batch["overlapExpiresAt"])
    remaining = (deadline - datetime.now(timezone.utc)).total_seconds()
    if remaining <= 0:
        message = "Installation overlap expired. Stop renewal. Do not collect signatures."
        print(message, file=sys.stderr)
        raise ValueError(message)
    print(f"Installation overlap ends {deadline.astimezone(timezone.utc).isoformat()} "
          f"({math.floor(remaining)} whole seconds remaining).", file=sys.stderr)


def command(pilot, args):
    import json
    from node_departure_session import departure_connection, admission
    from node_transition_approval import secure, unique

    path = secure(args.state)
    with pilot.leaf_writer(path / "leaf-rotation.lock"):
        state = pilot.load(path)
        journal = pilot._load_batch_journal(path)
        folder = secure(args.bundle)
        material = pilot._batch_material(folder)
        raw, batch, members = material
        pilot._assert_batch_journal(journal, manifest_raw=raw, manifest=batch, bundle=folder)
        require(journal["phase"] in ("prepared","staging","staged","switched","finalized"), "unsupported departure phase")
        if args.previous_archive is None and journal["phase"] in ("prepared", "staging", "staged"):
            installation_clock(pilot, batch)
        if args.inspect:
            with departure_connection(args, state, journal, members, pilot) as conn:
                proposal = draft(conn, pilot, path, state, journal, material, args)
            from node_departure_receipt import canonical
            print(canonical(proposal).decode())
            return
        sha = digest(secure(args.departure / "approval.json").read_bytes())
        abort = None
        if args.previous_archive is not None:
            previous = pilot.worker_rotation._history_bytes(secure(args.previous_archive), limit=1024*1024)
            source = secure(args.peer_floor_observations)
            floors = {p.stem: pilot.peer_phase.strict(pilot.worker_rotation._regular(secure(p)))
                      for p in source.iterdir() if p.suffix == ".json"}
            require({p.name for p in source.iterdir()} == {n+".json" for n in floors}, "unexpected floor files")
            abort = dict(previous=previous, floors=floors, nonce=sha)
        require(not args.apply or args.confirm == sha, "confirm exact departure digest")
        with departure_connection(args, state, journal, members, pilot) as conn:
            doc, actual, live, commits = authorize(conn,pilot,path,state,journal,material,args.departure,
                                             args.revocations,apply=args.apply,abort=abort,
                                             exceptional=getattr(args, "installation_login", None) is not None)
            require(actual == sha, "approval changed")
            if getattr(args, "installation_login", None) is not None:
                require(doc["removedNodeId"] == args.stopped_node, "stop confirmation differs")
            if args.apply and (abort or journal["phase"] == "finalized"):
                if not abort:
                    close_after_finalized(conn,pilot,path,state,journal,material,doc,sha,live,apply=False)
                # Publish only after the ledger has assigned its durable approval time.
                conn.commit()
                if getattr(args, "installation_login", None) is not None:
                    admission(conn, state, args.stopped_node)
                require(pilot.load(path) == state and pilot._load_batch_journal(path) == journal,
                        "renewal changed during approval")
                doc, actual, live, commits = authorize(conn,pilot,path,state,journal,material,args.departure,
                    args.revocations,apply=False,abort=abort,persisted=True,
                    exceptional=getattr(args, "installation_login", None) is not None)
                require(actual == sha, "approval changed during publication")
            if journal["phase"] == "finalized":
                close_after_finalized(conn,pilot,path,state,journal,material,doc,sha,live,apply=args.apply)
            if abort and args.apply:
                from node_transition_closure import require_settled_recoveries
                require_settled_recoveries(conn, state, live)
                prior = json.loads(previous, object_pairs_hook=unique)
                restored = prior["terminalJournalRaw"].encode()
                control = pilot.worker_rotation._regular(path / "control-cert.pem")
                key = serialization.load_pem_private_key(pilot.worker_rotation._regular(path / "control-key.pem"),
                                                         password=None)
                body = dict(schemaVersion="saintvision-lan-revoked-abort:1", batchManifest=raw.decode(),
                            journalRaw=pilot._canonical_json(journal).decode(), currentControl=control.decode(),
                            departureApprovalSHA256=sha, previousArchiveSHA256=digest(previous),
                            terminalJournalRaw=restored.decode(), floors=floors)
                location = pilot._batch_archive_path(path, batch)
                if location.exists():
                    saved = json.loads(pilot.worker_rotation._history_bytes(location,limit=1024*1024),
                                       object_pairs_hook=unique)
                    body["floors"] = saved["floors"]
                    require(set(body["floors"]) == live, "aborted archive cohort differs")
                    for name, observation in body["floors"].items():
                        _, spec, files = members[name]
                        pilot.peer_phase.verify_floor(observation, files["previous-node-cert.pem"], spec,
                                                      nonce=sha, fresh=False)
                        pilot.peer_phase.match_floor(observation, spec, "current")
                signed = pilot._canonical_json(body)
                signature = key.sign(signed)
                x509.load_pem_x509_certificate(control).public_key().verify(signature, signed)
                data = pilot._canonical_json(dict(body,controlSignature=signature.hex()))
                pilot.worker_rotation._immutable(location, data, publish=True)
                close_record(conn, doc, data)
            limits = retained_limits(conn, doc) if args.apply and (abort or journal["phase"] == "finalized") else {}
        if args.apply and journal["phase"] == "switched":
            # Retain the full set on the CP without delivering it to any worker.
            for name in sorted(commits):
                target = secure(args.departure) / (name + ".json")
                pilot.worker_rotation._immutable(target, commits[name], publish=True)
        if abort and args.apply:
            pilot.atomic_write(pilot._batch_journal_path(path), restored)
        print(json.dumps(dict(applied=args.apply, confirm=sha, remaining=sorted(live), purpose=doc["purpose"], **limits)))



def draft(conn, pilot, path, state, journal, material, args):
    """Produce unsigned facts. Never consume an approval or switch a certificate."""
    from datetime import timedelta
    from uuid import UUID, uuid4
    from node_transition_approval import secure
    from node_overlap_recovery import committed_fleet

    from node_departure_receipt import draft_mode
    raw, batch, members = material
    conn.execute("SET LOCAL lock_timeout=250")
    conn.execute("SELECT set_config('inv.tenant_id',%s,true)", (state["tenantId"],))
    mode_fields = draft_mode(conn, state["tenantId"])
    records = history(conn, state)
    if getattr(args, "installation_login", None) is not None:
        require_no_withdrawal(conn, state)
    live = {row["nodeId"] for row in pilot.active_configured_nodes(state)}
    excluded = set(records) | set(withdrawn_devices(conn, state))
    missing = set(members) - live - excluded
    require(len(missing) == 1 and live <= set(members) and all(r[2] for r in records.values()),
            "one new revocation after a completed departure required")
    removed, = missing
    prior = list(records.values())
    require(removed not in records and str(UUID(args.requester)) == args.requester,
            "invalid departure requester or node")
    config = {row["nodeId"]:row for row in pilot.configured_nodes(state)}
    spec, files = members[removed][1:]
    tenant, epoch = state["tenantId"], state["epoch"]
    installing = args.previous_archive is None and journal["phase"] in ("prepared","staging","staged")
    switched = args.previous_archive is None and (not installing or removed in journal["stagedNodeIds"])
    if args.previous_archive is None:
        commits = commit_bytes(pilot, path, secure(args.departure), members, journal, installing=installing)
        control = files["control-cert.pem"] if installing else pilot.worker_rotation._regular(path/"control-cert.pem")
        origin, _ = committed_fleet(raw, members, commits, control)
    else:
        commits = {"previous":pilot.worker_rotation._history_bytes(secure(args.previous_archive),limit=1024*1024)}
        origin = abort_origin(raw, commits["previous"])
    version = "targetChannelVersion" if switched else "currentChannelVersion"
    pin = "nextNodeCertificateSHA256" if switched else "currentNodeCertificateSHA256"
    revoked = check_channels(conn,tenant,epoch,{n:b[1] for n,b in members.items() if n not in excluded},removed,
                             switched=switched,historical=excluded,
                             staged=journal["stagedNodeIds"] if installing else None)
    attempts = removed_attempts(conn,tenant,epoch,removed,digest(raw),origin)
    now = conn.execute("SELECT clock_timestamp()").fetchone()[0].astimezone(timezone.utc)
    from node_renewal_unknown import snapshot
    doc = dict(workSHA256=snapshot(conn,tenant,removed), purpose=SWITCHED if switched else ABORT, authorization=str(uuid4()), requester=args.requester,
               tenant=tenant,epoch=epoch,issuedAt=now.isoformat(),expires=(now+timedelta(minutes=15)).isoformat(),
               batchId=batch["batchId"],batchSHA256=digest(raw),journalSHA256=digest(pilot._canonical_json(journal)),
               originalCommitSHA256=linked_origin(origin,records,raw,removed),removedNodeId=removed,revokedAt=revoked,revokedVersion=spec[version]+1,
               reason=config[removed]["credentialRevocationReason"],oldCertificate=spec["currentNodeCertificateSHA256"],
               nextCertificate=spec["nextNodeCertificateSHA256"],keySHA256=key_pin(files["node-cert.pem"]),
               remaining=[dict(nodeId=n,channelVersion=members[n][1][version],certificate=members[n][1][pin])
                          for n in sorted(live)],generation=len(records)+1,
               previousApprovalSHA256=prior[-1][1] if prior else None,attempts=attempts,
               quarantine=isolation(conn,tenant,epoch,removed,args.automatic_cause))
    if installing:
        doc.update(purpose=INSTALL, installation=journal,
                   remaining=[dict(nodeId=n,channelVersion=members[n][1]["targetChannelVersion"],
                                   certificate=members[n][1]["nextNodeCertificateSHA256"]) for n in sorted(live)])
    doc.update(mode_fields)
    records[removed] = (doc,None,None)
    check_material(conn,pilot,path,state,raw,batch,members,journal,doc,records,
                   revoked_pins=pilot._load_revocations(secure(args.revocations)), commits=commits)
    return doc



def removed_attempts(conn,tenant,epoch,removed,batch_sha,origin):
    attempts = conn.execute("""SELECT s.attempt_id::text,s.publication,f.phase FROM inv.node_renewal_scopes s
        LEFT JOIN inv.node_renewal_fences f USING(attempt_id,tenant_id,node_id)
        WHERE s.tenant_id=%s AND s.epoch=%s AND s.node_id=%s AND s.batch_sha256=%s ORDER BY s.publication""",
        (tenant,epoch,removed,batch_sha)).fetchall()
    pending = conn.execute("""SELECT a.attempt_id::text,a.grant_sha
        FROM sv_transition.overlap_attempts a
        WHERE a.tenant=%s AND a.epoch=%s AND a.node_id=%s AND a.original_commit=%s
          AND a.archive_sha IS NULL AND a.superseded_by IS NULL
          AND NOT EXISTS (SELECT FROM sv_transition.overlap_withdrawal_closures c
                          WHERE c.attempt_id=a.attempt_id)
        ORDER BY a.attempt_id""", (tenant,epoch,removed,origin)).fetchall()
    return attempts + [(key, "overlap", sha) for key,sha in pending]


def departure_path(location, doc):
    return location.with_suffix("." + doc["authorization"] + ".departure.json")


def close_after_finalized(conn,pilot,path,state,journal,material,doc,sha,live,*,apply):
    """Bind a later exclusion to the intact ordinary all-node retirement."""
    import json
    from node_transition_approval import unique
    from node_transition_closure import require_settled_recoveries, verify_device_finalization

    require_settled_recoveries(conn, state, live)
    raw,batch,members = material
    location = pilot._batch_archive_path(path,batch)
    pilot.worker_rotation._require_settled_archive(location)
    prior = pilot.worker_rotation._history_bytes(location,limit=1024*1024)
    old = json.loads(prior,object_pairs_hook=unique)
    terminal = pilot.worker_rotation._regular(pilot._batch_journal_path(path))
    finalized = set(old["nodeFinalizations"])
    if old["schemaVersion"] == "saintvision-lan-revoked-batch:1":
        records = history(conn, state)
        excluded = set(members) - finalized
        require(len(excluded) == 1 and records[next(iter(excluded))][2] == old,
                "unverified earlier departure")
    else:
        require(old["schemaVersion"] == "saintvision-lan-finalized-batch:3" and finalized == set(members),
                "ordinary finalized archive required")
    require(live | {doc["removedNodeId"]} <= finalized
            and terminal == pilot._canonical_json(journal) == old["terminalJournalRaw"].encode()
            and digest(terminal) == doc["journalSHA256"]
            and pilot._canonical_json(old) == prior and old["batchManifest"].encode() == raw
            and json.loads(old["journalRaw"],object_pairs_hook=unique) == dict(journal,phase="switched"),
            "ordinary finalized archive required")
    key = pilot._current_finalized_batch(path,state,batch,{n:members[n] for n in live},conn)
    sig = bytes.fromhex(old.pop("controlSignature"))
    key.public_key().verify(sig,pilot._canonical_json(old))
    for node,(proposal,spec,files) in members.items():
        if node not in finalized:
            continue
        receipt = old["nodeFinalizations"][node]
        verify_device_finalization(conn,state,json.loads(receipt,object_pairs_hook=unique),proposal,files)
        row = conn.execute("""SELECT channel_version,certificate_sha256,evidence_digest
            FROM sv_transition.closed_node_steps JOIN sv_transition.operations USING(operation)
            WHERE scope=%s AND node_id=%s ORDER BY channel_version DESC LIMIT 1""",
            (state["tenantId"]+"/"+state["epoch"],node)).fetchone()
        require(row == (spec["targetChannelVersion"],spec["nextNodeCertificateSHA256"],digest(receipt.encode())),
                "finalization ledger differs")
    if apply:
        body = dict(schemaVersion=CLOSED, journalRaw=terminal.decode(), batchManifest=raw.decode(),
                    departureApprovalSHA256=sha,previousArchiveSHA256=digest(prior))
        data = pilot._canonical_json(dict(body,controlSignature=key.sign(pilot._canonical_json(body)).hex()))
        pilot.worker_rotation._immutable(departure_path(location, doc),data,publish=True)
        close_record(conn,doc,data)
