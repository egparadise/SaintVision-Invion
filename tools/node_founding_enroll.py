"""First enrollment of an approved five-device fleet. No CA or private node keys."""

import hashlib
import json
import os
import secrets
import stat
import tempfile
from ipaddress import IPv4Address
from pathlib import Path
from uuid import UUID
from datetime import datetime, timedelta, timezone

SLOTS = tuple(f"node{i}" for i in range(1, 6))


def first_renewal_window(control_expiry, node_expiries, now, overlap_seconds):
    """UTC window for the unchanged regular pilot (48 h safety, strict overlap)."""
    # Keep the issuance-side import standalone. Tests compare these limits with
    # node_fleet_preflight.budget(5, 5, initial=True) and the worker maximum.
    if (
        not isinstance(node_expiries, dict)
        or set(node_expiries) != set(SLOTS)
        or type(overlap_seconds) is not int
        or not 870 < overlap_seconds <= 21600
    ):
        raise ValueError("invalid founding cohort or renewal overlap")
    if any(
        not isinstance(t, datetime) or t.utcoffset() != timedelta(0)
        for t in (now, control_expiry, *node_expiries.values())
    ):
        raise ValueError("UTC founding times required")
    limits = [min(control_expiry, expiry) for expiry in node_expiries.values()]
    start = max(now, max(limits) - timedelta(hours=48))
    earliest = min(limits)
    end = earliest - timedelta(seconds=overlap_seconds)
    if start >= end:
        raise ValueError("no common first renewal window")
    return {
        "opensAt": start.isoformat(),
        "startBefore": end.isoformat(),
        "earliestExpiry": earliest.isoformat(),
        "secondsToExpiry": (earliest - start).total_seconds(),
        "usableSeconds": (end - start).total_seconds(),
    }


def _require(ok, message):
    if not ok:
        raise ValueError(message)


def _read(path, *, private=False, limit=65536):
    from node_transition_approval import secure

    secure(path)
    st = path.lstat()
    _require(
        stat.S_ISREG(st.st_mode)
        and st.st_nlink == 1
        and 0 < st.st_size <= limit
        and (not private or not st.st_mode & 0o077),
        "unsafe founding material",
    )
    return path.read_bytes()


def _sync(path):
    if os.name == "posix":
        fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)


def _folder(path):
    from node_transition_approval import secure

    if not path.exists():
        _folder(path.parent)
        path.mkdir(mode=0o700)
        _sync(path.parent)
    secure(path)
    _require(path.is_dir(), "founding directory required")
    return path


def _atomic(path, raw):
    _folder(path.parent)
    fd, name = tempfile.mkstemp(dir=path.parent)
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(raw)
            f.flush()
            os.fsync(f.fileno())
        os.replace(name, path)
        _sync(path.parent)
    finally:
        Path(name).unlink(missing_ok=True)


def _canon(value):
    return json.dumps(
        value, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False
    ).encode()


def _sha(data):
    return hashlib.sha256(data).hexdigest()


def _time(value):
    t = datetime.fromisoformat(value.replace("Z", "+00:00"))
    _require(t.utcoffset() == timedelta(0), "expected UTC")
    return t


def _now(conn, doc):
    now = conn.execute("SELECT clock_timestamp()").fetchone()[0].astimezone(timezone.utc)
    _require(now < _time(doc["expires"]), "founding approval expired")
    return now


def _scope(doc):
    return doc["tenant"] + "/" + doc["epoch"]


def _operation(conn, doc, raw):
    from node_transition_approval import NODE
    from node_authority import BASE, SINGLE, identity

    # The CLI verifies the recorded use/signatures and the kill barrier. These
    # steps never consume another grant or compare against the current mode.
    purpose = {BASE: "founding-begin", BASE + "/succeed": "founding-succeed"}.get(doc["purpose"])
    _require(purpose, "operation cannot enroll a fleet")
    identity(doc, raw, purpose)
    mode, number = doc["approvalMode"], doc["approvalModeVersion"]

    _require(
        (mode != SINGLE or number > 0)
        and str(UUID(doc["operation"])) == doc["operation"]
        and set(doc["members"]) == set(SLOTS)
        and all(NODE.fullmatch(v["id"]) for v in doc["members"].values()),
        "invalid founding scope",
    )
    row = conn.execute(
        """
        SELECT o.phase,(SELECT origin.recorded_at FROM sv_transition.fleet_foundings origin
          WHERE origin.operation=f.origin_operation AND origin.scope=f.scope AND origin.kind='begin') FROM sv_transition.operations o JOIN sv_transition.fleet_foundings f
        USING(operation,scope) WHERE o.operation=%s AND o.scope=%s AND o.digest=%s
        AND f.approval=%s AND f.approval_mode=%s AND f.approval_mode_version=%s AND f.kind=%s
        AND NOT EXISTS (SELECT FROM sv_transition.operations n WHERE n.predecessor=o.operation)
        FOR UPDATE OF o NOWAIT""",
        (doc["operation"], _scope(doc), _sha(raw), raw, mode, number, purpose.removeprefix("founding-")),
    ).fetchone()
    _require(
        row and row[1] and row[0] in ("prepared", "switched", "complete"), "unexpected founding operation"
    )
    registered = conn.execute(
        """
        SELECT slot,node_id,endpoint,csr_digest,spki_digest,leaf_digest,executable_digest,fixed_layout
        FROM sv_transition.founding_members WHERE operation=%s ORDER BY slot""",
        (doc["operation"],),
    ).fetchall()
    _require(
        registered
        == [
            (slot, *(member[k] for k in ("id", "endpoint", "csr", "spki", "leaf", "executable", "layout")))
            for slot, member in sorted(doc["members"].items())
        ],
        "founding member records differ",
    )
    return row


def _material(state_dir, trust, doc, now):
    from cryptography import x509
    from cryptography.hazmat.primitives import serialization as ser
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
    from cryptography.x509.oid import ExtendedKeyUsageOID as Usage
    from inv.node_channels import endpoint_parts
    from node_transition_material import spki, validate_ca, _leaf
    from peer_policy_phase import version as valid_version
    from node_transition_approval import unique
    import lan_pilot as pilot

    source = trust / "founding" / doc["operation"] / "material"
    files = {name: _read(source / name) for name in ("ca.pem", "control-cert.pem")}
    _require(_sha(files["ca.pem"]) == doc["caDigest"], "issuing chain differs")
    issuer, root = x509.load_pem_x509_certificates(files["ca.pem"])
    issuer.verify_directly_issued_by(root)
    root.verify_directly_issued_by(root)
    validate_ca(root, 1, now)
    validate_ca(issuer, 0, now)
    keys = {}
    for role in ("control", "signer"):
        key = ser.load_pem_private_key(_read(state_dir / (role + "-key.pem"), private=True), password=None)
        _require(
            isinstance(key, Ed25519PrivateKey) and spki(key.public_key()) == doc[role + "Spki"],
            "installed key differs",
        )
        keys[role] = key
    _require(
        _read(state_dir / "signer.pub") == keys["signer"].public_key().public_bytes_raw(),
        "signer public key differs",
    )
    tenant, epoch = doc["tenant"], doc["epoch"]

    def leaf(data, identity, usage, pin, key_pin, expiry, address=None):
        uri = f"spiffe://saintvision.ai/tenant/{tenant}/{identity}/epoch/{epoch}"
        cert = _leaf(data, intermediate=issuer, uri=uri, usage=usage, now=now, address=address)
        chain = x509.load_pem_x509_certificates(data)
        _require(
            chain in ([cert], [cert, issuer])
            and pilot.fingerprint(cert) == pin
            and spki(cert.public_key()) == key_pin
            and cert.not_valid_after_utc == _time(expiry)
            and cert.not_valid_after_utc <= issuer.not_valid_after_utc
            and cert.not_valid_after_utc - cert.not_valid_before_utc <= timedelta(hours=72),
            "approved leaf or expiry differs",
        )
        return cert

    renewal = doc["renewal"]
    control = leaf(
        files["control-cert.pem"],
        "control-plane",
        Usage.CLIENT_AUTH,
        doc["controlCertificate"],
        doc["controlSpki"],
        renewal["controlExpiry"],
    )
    _require(
        _sha(_read(trust / "executables" / "cp", limit=256 << 20)) == doc["controlExecutable"],
        "control executable differs",
    )
    nodes, certs, policies = [], {}, {}
    for slot in SLOTS:
        entry = doc["members"][slot]
        node_id = entry["id"]
        host, port = endpoint_parts(entry["endpoint"])
        _require(f"https://{IPv4Address(host)}:{port}" == entry["endpoint"], "noncanonical endpoint")
        nodes.append(dict(nodeId=node_id, nodeIP=host, nodePort=port, provisioned=True))
        raw = _read(source / slot / "node-cert.pem")
        cert = leaf(
            raw,
            "node/" + node_id,
            Usage.SERVER_AUTH,
            entry["leaf"],
            entry["spki"],
            renewal["nodeExpiries"][slot],
            host,
        )
        certs[slot] = cert
        files[f"public/nodes/{node_id}/node-cert.pem"] = raw
        data = _read(source / slot / "peer-policy.json")
        policy = json.loads(data, object_pairs_hook=unique)
        expiry = min(control.not_valid_after_utc, cert.not_valid_after_utc)
        _require(
            _sha(data) == entry["policy"]
            and type(policy["version"]) is int
            and policy["version"] > 0
            and policy
            == dict(
                version=policy["version"],
                tenantId=tenant,
                nodeId=node_id,
                recoveryEpoch=epoch,
                expiresAt=expiry.isoformat().replace("+00:00", "Z"),
                clientFingerprints=[doc["controlCertificate"]],
            ),
            "peer policy differs",
        )
        valid_version(policy["version"], 2)
        policies[slot] = policy["version"]
        files[("" if slot == "node1" else f"nodes/{node_id}/") + "peer-policy.json"] = data
        _require(
            _sha(_read(trust / "executables" / slot, limit=256 << 20)) == entry["executable"],
            "approved executable differs",
        )
    window = first_renewal_window(
        control.not_valid_after_utc,
        {slot: c.not_valid_after_utc for slot, c in certs.items()},
        now,
        renewal["overlapSeconds"],
    )
    return files, nodes, certs, policies, keys["control"], window


def _state_files(state_dir, doc, raw, recorded_at, files, nodes):
    import lan_pilot as pilot

    dsn = _read(state_dir / "admin.dsn", private=True).decode().strip()
    _require(dsn and "\n" not in dsn, "invalid operator DSN file")
    state = pilot.normalized_state(
        dict(
            tenantId=doc["tenant"],
            epoch=doc["epoch"],
            adminDSN=dsn,
            initialized=True,
            serverIP=doc["serverIP"],
            serverNodeColocationAllowed=any(n["nodeIP"] == doc["serverIP"] for n in nodes),
            nodes=nodes,
            caMode="external-intermediate",
            caBundleSHA256=doc["caDigest"],
            origin="fleet-founding",
            operation=doc["operation"],
            approvalDigest=_sha(raw),
            createdAt=recorded_at.astimezone(timezone.utc).isoformat(),
        )
    )
    return {**files, "private-state.json": _canon(state)}


def _journal(state_dir, doc):
    return state_dir / "founding" / doc["operation"] / "publication.json"


def _installed(path, name):
    target = path / name
    if not target.exists() and not target.is_symlink():
        return None
    return _sha(_read(target, private=name == "private-state.json"))


def _publication(state_dir, doc, files, *, stage=False, complete=False):
    """Durably stage before COMMIT. Only the CLI holding the writer lock publishes."""
    journal = _journal(state_dir, doc)
    hashes = {k: _sha(v) for k, v in files.items()}
    old = dict.fromkeys(files)
    previous = doc.get("predecessor")
    if previous and previous["phase"] == "switched":
        prior = json.loads(
            _read(state_dir / "founding" / previous["operation"] / "publication.json", private=True)
        )
        _require(
            prior["approval"] == previous["digest"] and prior["files"].keys() == hashes.keys(),
            "previous publication differs",
        )
        old = prior["files"]
    marker = _canon(dict(approval=json.loads(files["private-state.json"])["approvalDigest"], files=hashes))
    if not stage or journal.exists():
        _require(_read(journal, private=True) == marker, "founding publication differs")
    for name, data in files.items():
        source = journal.parent / "pending" / name
        if stage and not source.exists():
            _atomic(source, data)
        _require(_read(source, private=True) == data, "staged founding bytes differ")
        valid = (old[name],) if stage else (hashes[name],) if complete else (old[name], hashes[name])
        _require(_installed(state_dir, name) in valid, "installed founding bytes differ")
    if stage and not journal.exists():
        _atomic(journal, marker)

    def publish():
        _require(_read(journal, private=True) == marker, "publication marker changed")
        for name, data in files.items():  # private-state.json is published last
            actual = _installed(state_dir, name)
            if actual != hashes[name]:
                _require(
                    actual == old[name] and _read(journal.parent / "pending" / name, private=True) == data,
                    "interrupted publication differs",
                )
                _atomic(state_dir / name, data)

    return publish


def _channels(conn, doc, certs, policies, *, historical=False):
    rows = conn.execute(
        """
        SELECT n.node_id,c.version,c.certificate_sha256,c.certificate_not_after,c.endpoint,l.fixed
        FROM inv.nodes n JOIN inv.node_channels c USING(tenant_id,node_id,recovery_epoch)
        JOIN sv_transition.renewal_layouts l ON l.node_id=n.node_id AND l.scope=%s
        WHERE n.tenant_id=%s AND n.recovery_epoch=%s AND c.enabled
          AND (%s OR c.certificate_not_after>clock_timestamp()) AND n.status IN ('offline','online')
        FOR UPDATE OF n,c""",
        (_scope(doc), doc["tenant"], doc["epoch"], historical),
    ).fetchall()
    versions = {r[1] for r in rows}
    _require(
        len(versions) == 1
        and versions == set(policies.values())
        and len(rows) == 5
        and {(n, pin, expiry, ep, fixed) for n, _, pin, expiry, ep, fixed in rows}
        == {
            (
                m["id"],
                m["leaf"],
                certs[s].not_valid_after_utc,
                m["endpoint"],
                "policyDirectory" in m["layout"],
            )
            for s, m in doc["members"].items()
        },
        "founding channel inventory differs",
    )
    return versions.pop()


def _switch(conn, state_dir, doc, raw, trust, *, successor):
    from cryptography.hazmat.primitives.serialization import Encoding
    from inv.node_channels import provision_channel
    from inv.tooling import NodePrincipal

    phase, recorded = _operation(conn, doc, raw)
    _require(phase == ("switched" if successor else "prepared"), "wrong founding phase")
    _require(not (state_dir / "leaf-rotation-batch.json").exists(), "existing renewal journal")
    previous = doc.get("predecessor")
    _require(bool(previous and previous["phase"] == "switched") == successor, "wrong enrollment phase")
    now = _now(conn, doc)
    files, nodes, certs, policies, _, _ = _material(state_dir, trust, doc, now)
    files = _state_files(state_dir, doc, raw, recorded, files, nodes)
    version = 0
    if successor:
        row = conn.execute(
            """SELECT f.approval FROM sv_transition.fleet_foundings f
            JOIN sv_transition.operations o USING(operation) WHERE o.operation=%s AND o.digest=%s
            AND o.phase='superseded' AND o.scope=%s""",
            (previous["operation"], previous["digest"], _scope(doc)),
        ).fetchone()
        _require(row and _sha(bytes(row[0])) == previous["digest"], "predecessor approval differs")
        old = json.loads(bytes(row[0]))
        from cryptography import x509
        import lan_pilot as pilot

        prior = json.loads(_read(state_dir / "private-state.json", private=True))

        def installed_pin(path):
            return pilot.fingerprint(x509.load_pem_x509_certificate(_read(path)))

        _require(
            installed_pin(state_dir / "control-cert.pem") == old["controlCertificate"]
            and _sha(_read(state_dir / "ca.pem")) == old["caDigest"]
            and prior["tenantId"] == old["tenant"]
            and prior["epoch"] == old["epoch"]
            and prior["caBundleSHA256"] == old["caDigest"]
            and prior["nodes"] == json.loads(files["private-state.json"])["nodes"],
            "installed predecessor material differs",
        )
        _require(
            prior["approvalDigest"] == previous["digest"]
            and prior["operation"] == old["operation"]
            and prior["origin"] == "fleet-founding"
            and all(
                old[k] == doc[k]
                for k in ("tenant", "epoch", "caDigest", "controlSpki", "signerSpki", "serverIP")
            )
            and old["controlCertificate"] != doc["controlCertificate"],
            "previous control state differs",
        )
        for slot, m in doc["members"].items():
            before = old["members"][slot]
            policy = _read(state_dir / ("" if slot == "node1" else "nodes/" + m["id"]) / "peer-policy.json")
            _require(
                all(before[k] == m[k] for k in ("id", "endpoint", "spki", "layout"))
                and installed_pin(state_dir / "public" / "nodes" / m["id"] / "node-cert.pem")
                == before["leaf"]
                and m["leaf"] != before["leaf"]
                and _sha(policy) == before["policy"]
                and policies[slot] > json.loads(policy)["version"],
                "successor policy or identity differs",
            )
            current = conn.execute(
                """SELECT version,certificate_sha256,endpoint,enabled FROM inv.node_channels
                WHERE tenant_id=%s AND node_id=%s AND recovery_epoch=%s FOR UPDATE""",
                (doc["tenant"], m["id"], doc["epoch"]),
            ).fetchone()
            _require(
                current
                and current[1:] == (before["leaf"], m["endpoint"], True)
                and (not version or current[0] == version),
                "previous channel differs",
            )
            version = current[0]
    _require(set(policies.values()) == {version + 1}, "unexpected founding policy sequence")
    publish = _publication(state_dir, doc, files, stage=True)
    conn.execute("SELECT set_config('sv.transition_operation',%s,true)", (doc["operation"],))
    for slot in SLOTS:
        m = doc["members"][slot]
        _now(conn, doc)
        if not successor:
            conn.execute(
                "INSERT INTO inv.nodes(tenant_id,node_id,status,recovery_epoch) VALUES(%s,%s,'offline',%s)",
                (doc["tenant"], m["id"], doc["epoch"]),
            )
        provision_channel(
            conn,
            NodePrincipal(doc["tenant"], m["id"]),
            epoch=doc["epoch"],
            endpoint=m["endpoint"],
            certificate_der=certs[slot].public_bytes(Encoding.DER),
            expected_version=version,
        )
        if not successor:
            conn.execute(
                "INSERT INTO sv_transition.renewal_layouts VALUES(%s,%s,%s,%s)",
                (_scope(doc), m["id"], "policyDirectory" in m["layout"], _sha(raw)),
            )
    _require(_channels(conn, doc, certs, policies) == version + 1, "channel version differs")
    _now(conn, doc)
    if not successor:
        conn.execute(
            "UPDATE sv_transition.operations SET phase='switched' WHERE operation=%s", (doc["operation"],)
        )
    return publish


def enroll(conn, state_dir, doc, raw, trust):
    return _switch(conn, state_dir, doc, raw, trust, successor=False)


def renew_enrolled(conn, state_dir, doc, raw, trust):
    return _switch(conn, state_dir, doc, raw, trust, successor=True)


def resume(conn, state_dir, doc, raw, trust):
    phase, recorded = _operation(conn, doc, raw)
    if phase == "prepared":
        previous = doc.get("predecessor")
        return _switch(
            conn, state_dir, doc, raw, trust, successor=bool(previous and previous["phase"] == "switched")
        )
    _require(phase == "switched", "completed founding cannot be republished")
    files, nodes, certs, policies, _, _ = _material(state_dir, trust, doc, _now(conn, doc))
    _channels(conn, doc, certs, policies)
    return _publication(state_dir, doc, _state_files(state_dir, doc, raw, recorded, files, nodes))


def _ready(conn, state_dir, doc, raw, trust):
    phase, recorded = _operation(conn, doc, raw)
    _require(phase == "switched", "switched founding required")
    files, nodes, certs, policies, key, _ = _material(state_dir, trust, doc, _now(conn, doc))
    files = _state_files(state_dir, doc, raw, recorded, files, nodes)
    _publication(state_dir, doc, files, complete=True)
    version = _channels(conn, doc, certs, policies)
    return files, policies, key, version


def status(conn, state_dir, doc, raw, trust):
    phase, _ = _operation(conn, doc, raw)
    return dict(operation=doc["operation"], phase=phase, approvalDigest=_sha(raw), count=5)


def challenge(conn, state_dir, doc, raw, trust):
    _ready(conn, state_dir, doc, raw, trust)
    nonce = secrets.token_hex(32)
    row = conn.execute(
        """INSERT INTO sv_transition.transition_closures(operation,nonce)
        VALUES(%s,%s) ON CONFLICT(operation) DO UPDATE SET nonce=excluded.nonce
        WHERE sv_transition.transition_closures.archive IS NULL RETURNING nonce""",
        (doc["operation"], nonce),
    ).fetchone()
    _require(row == (nonce,), "challenge already consumed")
    target = _folder(_journal(state_dir, doc).parent / "observations")
    data = _canon(dict(operation=doc["operation"], approvalDigest=_sha(raw), nonce=nonce))
    return lambda: _atomic(target.parent / "challenge.json", data)


def close(conn, state_dir, doc, raw, trust):
    from inv.node_transport import NodeTLSClient
    from node_fleet_preflight import probe
    import lan_pilot as pilot
    import peer_policy_phase as peer

    files, policies, key, version = _ready(conn, state_dir, doc, raw, trust)
    folder = _journal(state_dir, doc).parent
    row = conn.execute(
        "SELECT nonce,archive FROM sv_transition.transition_closures " "WHERE operation=%s FOR UPDATE",
        (doc["operation"],),
    ).fetchone()
    _require(
        row
        and row[1] is None
        and _read(folder / "challenge.json", private=True)
        == _canon(dict(operation=doc["operation"], approvalDigest=_sha(raw), nonce=row[0])),
        "unused challenge required",
    )
    observed = {}
    client = NodeTLSClient(**pilot.tls(state_dir))
    offsets = [0.0]
    for slot, m in sorted(doc["members"].items()):
        identity = m["id"]
        scope = dict(tenantId=doc["tenant"], nodeId=identity, recoveryEpoch=doc["epoch"])
        value = peer.strict(_read(folder / "observations" / (identity + ".json")))
        peer.verify_floor(
            value, files[f"public/nodes/{identity}/node-cert.pem"], scope, nonce=row[0], now=_now(conn, doc)
        )
        _require(
            (
                value["servingPID"],
                value["servingExecutableSHA256"],
                value["peerPolicyVersion"],
                value["peerPolicySHA256"],
            )
            == (1, m["executable"], policies[slot], m["policy"]),
            "founding evidence differs",
        )
        probe(conn, client, scope, version, m["endpoint"], m["leaf"], offsets)
        observed[identity] = value
    now = _now(conn, doc)
    _require(
        all(now.timestamp() - v["observedAt"] <= peer.FRESH_SECONDS for v in observed.values()),
        "founding evidence aged out",
    )
    renewal = doc["renewal"]
    first_renewal_window(
        _time(renewal["controlExpiry"]),
        {k: _time(v) for k, v in renewal["nodeExpiries"].items()},
        now,
        renewal["overlapSeconds"],
    )
    body = dict(
        kind="saintvision/closed-fleet-founding/v1",
        operation=doc["operation"],
        approval=_sha(raw),
        channelVersion=version,
        observations=observed,
    )
    signature = key.sign(body["kind"].encode() + b"\0" + _canon(body))
    archive = _canon(dict(body, controlSignature=signature.hex()))
    conn.execute(
        "UPDATE sv_transition.transition_closures SET archive=%s,digest=%s WHERE operation=%s",
        (archive, _sha(archive), doc["operation"]),
    )
    for m in doc["members"].values():
        conn.execute(
            "INSERT INTO sv_transition.closed_node_steps VALUES(%s,%s,%s,%s,%s)",
            (doc["operation"], m["id"], m["leaf"], version, _sha(archive)),
        )
    _now(conn, doc)
    conn.execute(
        "UPDATE sv_transition.operations SET phase='complete' WHERE operation=%s", (doc["operation"],)
    )


def recover_committed(conn, state_dir, old_doc, old_raw, trust):
    """Finish only a committed publication under the freshly approved successor lock."""
    phase, recorded = _operation(conn, old_doc, old_raw)
    _require(phase == "switched", "only switched founding can be recovered")
    at, count = conn.execute(
        """
        SELECT max(a.recorded_at), count(*) FROM inv.node_channels c
        JOIN inv.node_channel_audit a USING(tenant_id,node_id,version,certificate_sha256)
        WHERE c.tenant_id=%s AND c.recovery_epoch=%s AND c.enabled
          AND a.action='provision' AND c.node_id=ANY(%s)
    """,
        (old_doc["tenant"], old_doc["epoch"], [m["id"] for m in old_doc["members"].values()]),
    ).fetchone()
    _require(
        count == 5 and recorded <= at < _time(old_doc["expires"]),
        "missing or out-of-window committed audit",
    )
    files, nodes, certs, policies, _, _ = _material(state_dir, trust, old_doc, at.astimezone(timezone.utc))
    _channels(conn, old_doc, certs, policies, historical=True)
    files = _state_files(state_dir, old_doc, old_raw, recorded, files, nodes)
    _publication(state_dir, old_doc, files)()
