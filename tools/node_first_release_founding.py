"""Historical founding proof for the first regular publication only."""
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization

from node_authority import canonical, verify_recorded_operation
from node_founding_approval import parse, SLOTS
from node_transition_approval import digest, require, secure


def _history(conn, key, operation, trust):
    seen = set()
    current = operation
    child = None
    version = 1
    enrollment = None
    history = []
    while True:
        require(current not in seen, "founding cycle")
        seen.add(current)
        row, = conn.execute("""
            SELECT o.phase,o.batch,o.plan_digest,o.predecessor::text,o.digest,
                   f.kind,f.origin_operation::text,f.approval_mode,f.approval_mode_version,
                   f.approval,f.signatures,f.control_certificate,f.control_spki
            FROM sv_transition.operations o JOIN sv_transition.fleet_foundings f USING(operation,scope)
            WHERE o.scope=%s AND o.operation=%s FOR SHARE OF o
        """, (key, current)).fetchall()
        phase, batch, plan, parent, checksum, kind, origin, mode, number, raw, signatures, cert, spki = row
        doc = parse(bytes(raw))
        verify_recorded_operation(conn, dict(approval=bytes(raw), signatures=signatures, trust=trust,
            scope=key, operation=current, digest=checksum, kind=kind, approval_mode=mode,
            approval_mode_version=number), doc["kill"])
        require((batch, plan, cert, spki) == (doc["planDigest"], digest(canonical(doc["members"])),
                doc["controlCertificate"], doc["controlSpki"]), "founding plan differs")
        children = conn.execute("SELECT operation::text FROM sv_transition.operations "
                                "WHERE predecessor=%s FOR SHARE", (current,)).fetchall()
        if child is None:
            require(phase == "complete" and kind in ("begin", "succeed") and not children,
                    "completed founding tip required")
            tip, root = doc, origin
        else:
            prior = child["predecessor"]
            require(all(doc[k] == child[k] for k in ("tenant", "epoch", "legacy", "caDigest",
                    "controlSpki", "signerSpki", "serverIP", "searchDigest", "provenanceDigest"))
                    and set(doc["members"]) == SLOTS and all(
                        m[k] == child["members"][slot][k] for slot, m in doc["members"].items()
                        for k in ("id", "spki", "endpoint", "layout")), "founding identity changed")
            require(phase == "superseded" and origin == root and children == [(child["operation"],)]
                    and prior["digest"] == checksum and prior["phase"] in ("prepared", "switched", "superseded")
                    and (prior["phase"] == "superseded") == (kind == "cancel"), "founding ancestry differs")
        history.extend((current, checksum))
        prior = doc["predecessor"]
        if enrollment is None:
            if prior and prior["phase"] == "switched":
                version += 1
            else:
                enrollment = checksum
        if parent is None:
            require(current == root and kind == "begin" and prior is None, "founding origin differs")
            return tip, history, version, enrollment
        require(kind in ("succeed", "cancel") and prior["operation"] == parent, "founding predecessor differs")
        child, current = doc, parent


def _certificate(raw, pin, spki):
    cert = x509.load_pem_x509_certificates(raw)[0]
    key = cert.public_key()
    require(cert.fingerprint(hashes.SHA256()).hex() == pin and digest(key.public_bytes(
        serialization.Encoding.DER, serialization.PublicFormat.SubjectPublicKeyInfo)) == spki,
        "founding certificate differs")
    return key


def founding(conn, scope, members, bundles, trust):
    from peer_policy_phase import verify_floor

    tenant, epoch, op = scope["tenant"], scope["epoch"], scope["operation"]
    key = tenant + "/" + epoch
    require(conn.execute("SELECT pg_try_advisory_xact_lock(hashtextextended(%s,0))",
                         (key,)).fetchone() == (True,), "founding writer busy")
    require(conn.execute("SELECT epoch::text FROM inv.control_epoch WHERE singleton FOR SHARE").fetchall()
            == [(epoch,)], "founding epoch changed")
    doc, history, version, enrollment = _history(conn, key, op, trust)
    fleet = doc["members"]
    require(set(fleet) == SLOTS and len(set(members)) == 5 and scope["node"] in members
            and sorted(m["id"] for m in fleet.values()) == members == sorted(bundles),
            "founding roster differs")
    # The operator has SELECT/INSERT only on immutable records. The scope
    # lock spans all reads and mutable operation/channel rows are locked.
    rows = conn.execute("""SELECT slot,node_id,endpoint,csr_digest,spki_digest,leaf_digest,
        executable_digest,fixed_layout FROM sv_transition.founding_members
        WHERE operation=%s AND scope=%s ORDER BY slot""", (op, key)).fetchall()
    require(rows == [(s,m["id"],m["endpoint"],m["csr"],m["spki"],m["leaf"],m["executable"],m["layout"])
                     for s,m in sorted(fleet.items())], "founding identities differ")
    layouts = conn.execute("""SELECT node_id,fixed,authority_digest FROM sv_transition.renewal_layouts
        WHERE scope=%s ORDER BY node_id COLLATE "C" """, (key,)).fetchall()
    require(layouts == sorted((m["id"], "policyDirectory" in m["layout"], enrollment)
                              for m in fleet.values()), "founding layout differs")
    (nonce, raw, pin), = conn.execute("""SELECT nonce,archive,digest FROM sv_transition.transition_closures
        WHERE operation=%s FOR SHARE""", (op,)).fetchall()
    require(raw and digest(bytes(raw)) == pin, "founding archive digest differs")
    archive = parse(bytes(raw))
    signature = bytes.fromhex(archive.pop("controlSignature"))
    kind = "saintvision/closed-fleet-founding/v1"
    observations = archive["observations"]
    require(archive == dict(kind=kind, operation=op, approval=history[1], channelVersion=version,
                            observations=observations) and type(archive["channelVersion"]) is int
            and sorted(observations) == members, "founding archive differs")
    material = trust / "founding" / op / "material"
    control = _certificate(secure(material / "control-cert.pem").read_bytes(),
                           doc["controlCertificate"], doc["controlSpki"])
    control.verify(signature, kind.encode() + b"\0" + canonical(archive))
    steps = conn.execute("""SELECT node_id,certificate_sha256,channel_version,evidence_digest
        FROM sv_transition.closed_node_steps WHERE operation=%s ORDER BY node_id COLLATE "C" """,
        (op,)).fetchall()
    require(steps == sorted((m["id"],m["leaf"],version,pin) for m in fleet.values()),
            "not the first founding renewal")
    for slot, m in fleet.items():
        node = m["id"]
        observation = observations[node]
        leaf = secure(material / slot / "node-cert.pem").read_bytes()
        _certificate(leaf, m["leaf"], m["spki"])
        verify_floor(observation, leaf, dict(tenantId=tenant,nodeId=node,recoveryEpoch=epoch),
                     nonce=nonce, fresh=False)
        require((observation["servingPID"],observation["servingExecutableSHA256"],
                 observation["peerPolicyVersion"],observation["peerPolicySHA256"]) ==
                (1,m["executable"],version,m["policy"]), "founding floor differs")
        _, proposal, files = bundles[node]
        require((proposal["tenantId"],proposal["nodeId"],proposal["recoveryEpoch"],
                 proposal["currentChannelVersion"],proposal["targetChannelVersion"],
                 proposal["currentNodeCertificateSHA256"],proposal["currentControlCertificateSHA256"],
                 proposal["currentPeerPolicyVersion"],proposal["currentPeerPolicySHA256"]) ==
                (tenant,node,epoch,version,version+1,m["leaf"],doc["controlCertificate"],version,m["policy"]),
                "first rotation does not continue founding")
        _certificate(files["node-cert.pem"], proposal["nextNodeCertificateSHA256"], m["spki"])
        _certificate(files["control-cert.pem"], proposal["nextControlCertificateSHA256"], doc["controlSpki"])
        require(conn.execute("""SELECT endpoint FROM inv.node_channels
            WHERE tenant_id=%s AND node_id=%s AND recovery_epoch=%s FOR SHARE""",
            (tenant,node,epoch)).fetchall() == [(m["endpoint"],)], "founding endpoint differs")
    return doc["planDigest"], members, [*history, pin, doc["planDigest"], scope["batch"]]
