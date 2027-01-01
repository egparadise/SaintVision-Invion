"""Offline fleet preparation. See docs/founding-prepare.md for custody and inputs."""

import argparse
from datetime import datetime, timedelta, timezone
from importlib.util import module_from_spec, spec_from_file_location
from ipaddress import IPv4Address
import json
import os
from pathlib import Path, PurePosixPath
import socket
import sys
from uuid import uuid4

from cryptography import x509
from cryptography.hazmat.primitives import serialization as ser
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey, Ed25519PublicKey

import node_founding_approval as approval
import node_bootstrap_exchange as exchange
import node_bootstrap_issuance as bootstrap
from lan_pki import csr_public_key, fingerprint
from node_authority import lock_mode, SINGLE
from node_founding_approval import canonical, parse, SLOTS
from node_founding_legacy import pins, snapshot, verified_legacy_ids
from node_issuance_authority import append
from node_overlap_authorization import utc, uuid_text
from node_transition_approval import TRUST, digest, require, secure, unique, NODE

if os.name == "nt":
    from node_bootstrap_windows import secure

# R3 has an unrelated issuance_gate.py. Never occupy its top-level name or search path.
_gate_path = Path(__file__).resolve().parents[1] / "contracts/proposed/fleet5-node-ca-founding/issuance_gate.py"
_gate_spec = spec_from_file_location("_deployment_founding_issuance_gate", _gate_path)
gate = module_from_spec(_gate_spec)
_gate_spec.loader.exec_module(gate)

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "services/control-plane/src"))
from inv.ids import new_id

LAYOUT = dict(
    directory="/config",
    ca="client-ca.pem",
    leaf="node-cert.pem",
    policyDirectory="/state",
    policy="peer-policy.json",
)
ROLES = ["CP", *sorted(SLOTS)]


def read(path, limit=65536):
    secure(path)
    info = path.stat()
    require(path.is_file() and info.st_nlink == 1 and 0 < info.st_size <= limit, "invalid input")
    data = path.read_bytes()
    require(len(data) == info.st_size, "input changed")
    return data


def folder(path):
    secure(path.parent)
    # On Windows Python special-cases 0700 with a new DACL. Inherit the
    # verified PC5 parent ACL instead, then check the child before any write.
    if os.name == "nt":
        path.mkdir()
    else:
        path.mkdir(mode=0o700)
    return secure(path)


def save(path, raw):
    if path.exists():
        require(read(path, max(65536, len(raw))) == raw, "existing output differs")
    else:
        append(path, raw)


def observed_layout(raw):
    argv = json.loads(raw)
    require(isinstance(argv, list) and all(isinstance(x, str) for x in argv), "container command required")

    def path(flag):
        require(
            argv.count(flag) == 1 and not any(x.startswith(flag + "=") for x in argv), "ambiguous deployment"
        )
        value = argv[argv.index(flag) + 1]
        require(str(PurePosixPath(value)) == value, "noncanonical deployment")
        return PurePosixPath(value)

    ca, leaf, policy = map(path, ("--client-ca", "--tls-cert", "--peer-policy"))
    layout = dict(
        directory=str(ca.parent),
        ca=ca.name,
        leaf=leaf.name,
        policyDirectory=str(policy.parent),
        policy=policy.name,
    )
    require(
        layout == LAYOUT and leaf.parent == ca.parent and path("--tls-key") == ca.parent / "node-key.pem",
        "unsupported deployment",
    )
    return layout


def bundle(public, slot):
    names = [slot + ".csr", slot + ".json"]
    if slot == "CP":
        names.append("signer.pub")
    else:
        names.append(slot + ".argv.json")
    extras = {
        "node2": ["root.pub", "issuer.pub"],
        "node3": ["CP.json", "CP.csr", "signer.pub"],
        "node5": ["bootstrap.pub", "transfer.pub"],
    }
    return digest(canonical({n: digest(read(public / n)) for n in names + extras.get(slot, [])}))


def confirm(public):
    require(sys.stdin.isatty(), "operator terminal required")
    values = {}
    for slot in sorted(SLOTS):
        values[slot] = input("Confirm " + slot + " SHA256: ").strip()
        require(values[slot] == bundle(public, slot), "independent confirmation differs")
    return values


def local_identity(args):
    ip = IPv4Address(args.ip)
    require(not (ip.is_loopback or ip.is_multicast or ip.is_unspecified), "invalid interface")
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind((str(ip), 0))
    server = args.command == "server"
    slot = "CP" if server else args.slot
    name = "control-plane" if server else new_id("nod")
    doc = dict(id=name, ip=str(ip), executable=digest(read(args.executable, 256 << 20)))
    if not server:
        require(0 < args.port <= 65535, "invalid port")
        doc["port"] = args.port
        argv = read(args.layout)
        doc["layout"] = observed_layout(argv)
        # Retain only the measured path arguments, never publish arbitrary process arguments.
        args_list = json.loads(argv)
        selected = []
        for flag in ("--client-ca", "--tls-cert", "--tls-key", "--peer-policy"):
            selected.extend((flag, args_list[args_list.index(flag) + 1]))
        doc["commandDigest"] = digest(argv)
        require(bool(args.local) == (slot in ("node2", "node3", "node5")), "local role directory required")
    state = folder(args.out)
    public = folder(state / "public")

    if not server:
        append(public / (slot + ".argv.json"), canonical(selected))
        if slot == "node3":
            for name_ in ("CP.json", "CP.csr", "signer.pub"):
                raw = read(args.local / name_)
                if name_ == "CP.csr":
                    csr_public_key(raw, "control-plane")
                    require(
                        x509.load_pem_x509_csr(raw).public_bytes(ser.Encoding.PEM) == raw,
                        "unexpected CSR bytes",
                    )
                if name_ == "CP.json":
                    require(set(parse(raw)) == {"id", "ip", "executable"}, "unexpected observation")
                if name_ == "signer.pub":
                    Ed25519PublicKey.from_public_bytes(raw)
                append(public / name_, raw)
        for role in {"node2": ["root", "issuer"], "node5": ["bootstrap", "transfer"]}.get(slot, []):
            source = args.local / role if slot == "node2" else args.local
            raw = read(source / (role + ".pub"))
            key = ser.load_pem_public_key(raw)
            require(
                raw == key.public_bytes(ser.Encoding.PEM, ser.PublicFormat.SubjectPublicKeyInfo),
                "invalid public file",
            )
            pin = bootstrap.pin(key)
            require(read(source / (role + ".spki-sha256")).decode().strip() == pin, "wrong local pin")
            append(public / (role + ".pub"), raw)
            append(public / (role + ".spki-sha256"), pin.encode())

    def create(role):
        key = Ed25519PrivateKey.generate()
        append(
            state / (role + "-key.pem"),
            key.private_bytes(ser.Encoding.PEM, ser.PrivateFormat.PKCS8, ser.NoEncryption()),
        )
        return key

    key = create("control" if server else "node")
    if server:
        signer = create("signer").public_key().public_bytes_raw()
        append(state / "signer.pub", signer)
        append(public / "signer.pub", signer)
    subject = x509.Name([x509.NameAttribute(x509.NameOID.COMMON_NAME, name)])
    csr = x509.CertificateSigningRequestBuilder().subject_name(subject).sign(key, None)
    raw = csr.public_bytes(ser.Encoding.PEM)
    csr_public_key(raw, name)
    append(public / (slot + ".csr"), raw)
    append(public / (slot + ".json"), canonical(doc))
    print("Review", slot, bundle(public, slot))


def load_json(path):
    return json.loads(read(path, 8 << 20), object_pairs_hook=unique)


def restore(args):
    # Only a successful live rehearsal can publish this separate, local witness.
    sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
    from rehearse_independent_restore import rehearse

    out = folder(args.out)
    manifest = read(args.backup / "manifest.json", 8 << 20)
    archive_hash = digest(read(args.backup / "snapshot.dump", 256 << 20))
    report = rehearse(args.backup, archive_hash, args.image)
    require(
        read(args.backup / "manifest.json", 8 << 20) == manifest and report["status"] == "passed"
        and report["cleanup"]["status"] == "confirmed-removed"
        and report["disposableClusterRemoved"] is True,
        "restore incomplete or snapshot changed",
    )
    raw = canonical(report)
    append(out / "result.json", raw)
    append(
        out / "witness.json",
        canonical(
            dict(backup=str(args.backup), manifest=digest(manifest), archive=archive_hash, result=digest(raw))
        ),
    )


def verified_restore(directory):
    witness = parse(read(directory / "witness.json"))
    backup = Path(witness["backup"])
    manifest_raw = read(backup / "manifest.json", 8 << 20)
    archive = read(backup / "snapshot.dump", 256 << 20)
    raw = read(directory / "result.json", 8 << 20)
    require(
        witness
        == dict(
            backup=str(backup), manifest=digest(manifest_raw), archive=digest(archive), result=digest(raw)
        ),
        "independent restore record differs",
    )
    manifest = json.loads(manifest_raw, object_pairs_hook=unique)
    receipt = json.loads(raw, object_pairs_hook=unique)
    require(
        manifest["scope"] == "local-pilot-database-snapshot"
        and manifest["sourceInventory"]
        and manifest["sourceHeads"]
        and archive.startswith(b"PGDMP")
        and manifest["archiveSha256"] == digest(archive) == receipt["archiveSha256"]
        and manifest["archiveBytes"] == len(archive) == receipt["archiveBytes"],
        "backup and restore differ",
    )
    require(
        receipt["scope"] == "independent-disposable-cluster-retained-backup-restore"
        and receipt["status"] == "passed"
        and receipt["finalHeads"]
        and receipt["differentTenantNodesVisible"] == 0
        and receipt["cleanup"]["status"] == "confirmed-removed"
        and all(
            receipt[k] is True
            for k in (
                "independentClusterRestore",
                "securitySchemaMatched",
                "restoreExactRows",
                "oldColumnRowsPreserved",
                "replayExactRows",
                "permissionGroupsSafe",
                "runtimeTransactionPassed",
                "sourceBackupUnchanged",
                "disposableClusterRemoved",
            )
        )
        and utc(manifest["createdAt"])
        <= utc(receipt["startedAt"])
        <= utc(receipt["completedAt"])
        <= datetime.now(timezone.utc),
        "restore not verified",
    )
    scope = dict(tenant=manifest["tenantId"], epoch=manifest["recoveryEpoch"])
    for value in scope.values():
        uuid_text(value)
    return scope, manifest, receipt, witness


def evidence(args):
    scope, manifest, receipt, witness = verified_restore(args.restore)
    report = read(args.search)
    require(report.strip() and args.confirm_not_found == digest(report), "search conclusion not confirmed")
    report.decode("utf-8")
    out = folder(args.out)
    append(out / "sources.json", canonical(dict(restore=str(args.restore), legacy=str(args.legacy))))
    append(out / "search.md", report)
    append(
        out / "search.json",
        canonical(dict(scope, originalLedger="not-found", completed=True, reportDigest=digest(report))),
    )
    append(
        out / "backup.json",
        canonical(
            dict(
                scope,
                archiveSha256=witness["archive"],
                archiveBytes=manifest["archiveBytes"],
                manifestDigest=witness["manifest"],
                resultDigest=witness["result"],
            )
        ),
    )
    append(out / "restore.json", canonical(receipt))
    append(
        out / "provenance.json",
        canonical(
            dict(
                scope,
                inventoryDigest=digest(canonical(manifest["sourceInventory"])),
                createdAt=manifest["createdAt"],
                sourceHeads=manifest["sourceHeads"],
            )
        ),
    )


def collect(public):
    members, observations = {}, {}
    for slot in ROLES:
        row = observations[slot] = parse(read(public / (slot + ".json")))
        cp = slot == "CP"
        require(
            set(row)
            == (
                {"id", "ip", "executable"}
                if cp
                else {"id", "ip", "port", "executable", "layout", "commandDigest"}
            )
            and (row["id"] == "control-plane" if cp else NODE.fullmatch(row["id"]))
            and gate.HEX.fullmatch(row["executable"])
            and str(IPv4Address(row["ip"])) == row["ip"],
            "invalid observation",
        )
        if not cp:
            require(
                row["layout"] == observed_layout(read(public / (slot + ".argv.json")))
                and gate.HEX.fullmatch(row["commandDigest"]),
                "layout differs",
            )
        csr = read(public / (slot + ".csr"))
        role = dict(csr=digest(csr), spki=bootstrap.pin(csr_public_key(csr, row["id"])))
        if cp:
            control = role
        else:
            members[slot] = dict(role, id=row["id"], endpoint=f'https://{row["ip"]}:{row["port"]}')
    signer = Ed25519PublicKey.from_public_bytes(read(public / "signer.pub"))
    roles = dict(control=control, members=members, signerSpki=bootstrap.pin(signer))
    gate._reservations(roles, set())
    return roles, observations


def evidence_pins(evidence_dir, scope):
    backup = parse(read(evidence_dir / "backup.json"))
    source = parse(read(evidence_dir / "sources.json"))
    recorded, manifest, result, witness = verified_restore(Path(source["restore"]))
    require(
        backup
        == dict(
            recorded,
            archiveSha256=witness["archive"],
            archiveBytes=manifest["archiveBytes"],
            manifestDigest=witness["manifest"],
            resultDigest=witness["result"],
        )
        and read(evidence_dir / "restore.json", 8 << 20) == canonical(result),
        "restore evidence differs",
    )
    search = parse(read(evidence_dir / "search.json"))
    restore = load_json(evidence_dir / "restore.json")
    provenance = parse(read(evidence_dir / "provenance.json"))
    require(
        all(row[k] == scope[k] for row in (backup, search, provenance) for k in ("tenant", "epoch"))
        and search["completed"] is True
        and search["originalLedger"] == "not-found"
        and search["reportDigest"] == digest(read(evidence_dir / "search.md"))
        and restore["status"] == "passed"
        and restore["disposableClusterRemoved"] is True
        and all(backup[k] == restore[k] for k in ("archiveSha256", "archiveBytes")),
        "evidence changed or incomplete",
    )
    return {
        key: digest(canonical(row))
        for key, row in (
            ("backup", backup),
            ("restore", restore),
            ("search", search),
            ("provenance", provenance),
        )
    }


def installation(public, scope, evidence_dir, now):
    roles, observations = collect(public)
    targets = {"CP": dict(count=3, spki=roles["control"]["spki"])}
    for role in ("root", "issuer", "bootstrap"):
        key = ser.load_pem_public_key(read(public / (role + ".pub")))
        value = bootstrap.pin(key)
        require(value == read(public / (role + ".spki-sha256")).decode().strip(), "public pin differs")
        if role != "bootstrap":
            targets[role] = dict(count=1, spki=value)
    require(
        len({value, targets["issuer"]["spki"], targets["root"]["spki"]} | gate._reservations(roles, set()))
        == 10,
        "role collision",
    )
    backup = parse(read(evidence_dir / "backup.json"))
    require(all(backup[k] == scope[k] for k in ("tenant", "epoch")), "wrong backup")
    evidence_hashes = evidence_pins(evidence_dir, scope)
    source = parse(read(evidence_dir / "sources.json"))
    originals = Path(source["legacy"])
    original_pins = {}
    for source_name, target in (
        ("ca.pem", "old-chain.pem"),
        ("signer.pub", "old-signer.pub"),
        ("devices.pem", "old-devices.pem"),
    ):
        raw = read(originals / source_name, 1 << 20)
        require(
            raw == read(public / target, 1 << 20) and not (originals / source_name).samefile(public / target),
            "original legacy material differs",
        )
        original_pins[source_name] = digest(raw)
    confirmed = parse(read(evidence_dir / "confirmed.json"))
    require(confirmed == {slot: bundle(public, slot) for slot in sorted(SLOTS)}, "collected material changed")
    inventory = canonical(
        dict(
            roles=roles,
            observations=observations,
            evidence=evidence_hashes,
            confirmations=confirmed,
            legacySources=original_pins,
        )
    )
    return (
        dict(
            scope,
            purpose=bootstrap.DOMAIN[:-1].decode(),
            planId=str(uuid4()),
            inventorySha256=digest(inventory),
            backupSha256=backup["archiveSha256"],
            targets=targets,
            expires=(now + timedelta(hours=24)).isoformat(),
        ),
        inventory,
    )


def history(trust, tenant, temporary, public):
    home, grant, _ = bootstrap.installation(trust, tenant)
    if temporary:
        records = parse(read(public / "history.json"))["history"]
    else:
        grant, checksum = exchange.verify_closure(trust, tenant)
        raw = read(home / "closure.json")
        require(digest(raw) == checksum, "closure changed")
        records = parse(raw)["body"]["history"]
    certs, leaves = exchange.replay(trust, grant, records)
    chain = read(public / "chain.pem")
    require(
        chain == b"".join(certs[k].public_bytes(ser.Encoding.PEM) for k in ("issuer", "root")),
        "chain differs from bootstrap",
    )
    return grant, leaves, chain


def legacy_keys(public, rows):
    chain = read(public / "old-chain.pem")
    certs = x509.load_pem_x509_certificates(chain)
    devices = x509.load_pem_x509_certificates(read(public / "old-devices.pem", 1 << 20))
    known = {fingerprint(cert) for cert in devices}
    for _, _, channel, audit in rows:
        for record in ([json.loads(channel)] if channel else []) + json.loads(audit):
            require(record["certificate_sha256"] in known, "missing legacy certificate")
    signer = Ed25519PublicKey.from_public_bytes(read(public / "old-signer.pub"))
    forbidden = {bootstrap.pin(c.public_key()) for c in certs + devices} | {bootstrap.pin(signer)}
    return digest(chain), sorted(forbidden)


def make_plan(scope, roles, grant, leaves, chain, old, ids, requester, version, now):
    uuid_text(requester)
    require(
        all(grant[k] == v for k, v in scope.items())
        and grant["targets"]["CP"]["spki"] == roles["control"]["spki"]
        and ids,
        "installation or legacy scope differs",
    )
    fields = dict(tenant=scope["tenant"], epoch=scope["epoch"], operation=str(uuid4()))
    legacy = dict(fields, oldChain=old[0], forbiddenSpki=old[1], oldNodeIds=sorted(ids))
    status = "used" if leaves else "unused"
    usage = dict(
        fields, caDigest=digest(chain), controlSpki=roles["control"]["spki"], status=status, leaves=leaves
    )
    end = now + timedelta(hours=4)
    renewal = None
    if version:
        require(leaves, "missing temporary control")
        expiry = (now + timedelta(hours=71)).isoformat()
        renewal = dict(
            controlExpiry=expiry, nodeExpiries=dict.fromkeys(sorted(SLOTS), expiry), overlapSeconds=14400
        )
    else:
        end = min(end, utc(grant["expires"]))
        require(now < end and len(leaves) < grant["targets"]["CP"]["count"], "bootstrap exhausted")
    plan = dict(
        fields,
        **roles,
        purpose=gate.PURPOSE,
        approvalMode=SINGLE,
        approvalModeVersion=version,
        requester=requester,
        expires=end.isoformat(),
        oldChain=old[0],
        forbiddenSpki=old[1],
        caDigest=digest(chain),
        renewal=renewal,
        use01b=dict(status=status, leaves=leaves, recordDigest=digest(canonical(usage))),
    )
    require(old[1] and all(NODE.fullmatch(identity) for identity in ids), "legacy evidence missing")
    gate.pins([old[0], digest(chain)])
    gate.pins(leaves)
    ca_keys = {bootstrap.pin(cert.public_key()) for cert in x509.load_pem_x509_certificates(chain)}
    require(
        len(ca_keys) == 2 and ca_keys.isdisjoint(set(old[1]) | gate._reservations(plan, set(ids))),
        "CA key reused",
    )
    require(gate._reservations(plan, set(ids)).isdisjoint(gate.pins(old[1])), "legacy key reused")
    if version:
        gate.renewal_times(plan, now)
    for document in (plan, legacy, usage):
        parse(canonical(document))
    return plan, legacy, usage


def ensure(path):
    return secure(path) if path.exists() else folder(path)


def assemble(
    plan,
    public,
    evidence_dir,
    trust,
    observations,
    legacy,
    kill,
    now,
    *,
    previous=None,
    predecessor=None,
    versions=None,
    conn=None,
):
    evidence_pins(evidence_dir, plan)
    home = gate.directory(trust, plan["operation"])
    ensure(trust / "founding")
    ensure(home)
    for name in ("plan.json", "legacy.json", "use01b.json", "plan-signatures.json"):
        save(home / name, read(public / name))
    raw = canonical(plan)
    require(read(home / "plan.json") == raw, "plan changed")
    signatures = read(home / "plan-signatures.json")
    gate.verify_founding(raw, signatures, trust, now)
    doc = {
        k: plan[k]
        for k in (
            "tenant",
            "epoch",
            "operation",
            "requester",
            "approvalMode",
            "approvalModeVersion",
            "renewal",
            "caDigest",
            "signerSpki",
        )
    }
    doc.update(
        purpose=approval.PURPOSE + ("/succeed" if previous else ""),
        predecessor=predecessor,
        legacy=legacy,
        kill=kill,
        serverIP=observations["CP"]["ip"],
        planDigest=digest(raw),
        controlSpki=plan["control"]["spki"],
        members={},
        expires=plan["expires"],
    )
    for name in ("search.md", "search.json", "backup.json", "restore.json", "provenance.json"):
        data = read(evidence_dir / name, 8 << 20)
        save(home / name, data)
        if name.endswith(".json"):
            doc[("restoreReceipt" if name == "restore.json" else name[:-5]) + "Digest"] = digest(data)
    material = ensure(home / "material")
    save(material / "ca.pem", read(public / "chain.pem"))
    for slot in ROLES:
        data = read(public / (plan["operation"] + "-" + slot + ".pem"))
        certificates = x509.load_pem_x509_certificates(data)
        require(
            data == b"".join(c.public_bytes(ser.Encoding.PEM) for c in certificates),
            "unexpected leaf encoding",
        )
        cert = certificates[0]
        pin = fingerprint(cert)
        executable = observations[slot]["executable"]
        if slot == "CP":
            save(material / "control-cert.pem", data)
            doc.update(controlCertificate=pin, controlExecutable=executable)
            control = cert
            continue
        target = ensure(material / slot)
        save(target / "node-cert.pem", data)
        row = plan["members"][slot]
        expiry = min(control.not_valid_after_utc, cert.not_valid_after_utc)
        policy = canonical(
            dict(
                version=versions[row["id"]] + 1 if previous else 1,
                tenantId=plan["tenant"],
                recoveryEpoch=plan["epoch"],
                nodeId=row["id"],
                clientFingerprints=[doc["controlCertificate"]],
                expiresAt=expiry.isoformat().replace("+00:00", "Z"),
            )
        )
        save(target / "peer-policy.json", policy)
        doc["members"][slot] = dict(
            row,
            leaf=pin,
            policy=digest(policy),
            executable=executable,
            layout=observations[slot]["layout"],
        )
    if previous:
        require(
            all(
                previous[k] == doc[k]
                for k in (
                    "tenant",
                    "epoch",
                    "legacy",
                    "caDigest",
                    "controlSpki",
                    "signerSpki",
                    "serverIP",
                    "searchDigest",
                    "provenanceDigest",
                )
            )
            and previous["controlCertificate"] != doc["controlCertificate"]
            and all(previous["members"][s]["leaf"] != doc["members"][s]["leaf"] for s in SLOTS),
            "successor changed scope or reused leaf",
        )
        approval.check_policies(doc, trust, versions)
        require(conn is not None, "successor requires ledger")
    approval.read_approval(canonical(doc), b"{}", trust, now, conn=conn)
    return doc


def database(args, conn):
    from node_fleet_founding import current

    backup = parse(read(args.evidence / "backup.json"))
    tenant = backup["tenant"]
    uuid_text(tenant)
    conn.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ")
    conn.execute("SET LOCAL statement_timeout='30s'")
    conn.execute("SELECT set_config('inv.tenant_id',%s,true)", (tenant,))
    ((system, db, epoch, clock),) = conn.execute(
        """
        SELECT system_identifier::text,current_database(),epoch::text,clock_timestamp()
        FROM pg_control_system(), inv.control_epoch WHERE singleton"""
    ).fetchall()
    scope = dict(tenant=tenant, epoch=epoch, systemIdentifier=system, database=db)
    require(epoch == backup["epoch"], "backup epoch differs")
    now = clock.astimezone(timezone.utc).replace(microsecond=0)
    public = args.public
    rows = snapshot(conn, tenant)
    require(rows, "no legacy registrations")
    if args.command == "installation":
        require(
            not (TRUST / "issuance/bootstrap" / tenant).exists()
            and conn.execute("SELECT to_regclass('inv.bootstrap_closures')").fetchone() == (None,),
            "installation already present or migrated",
        )
        legacy_keys(public, rows)
        save(args.evidence / "confirmed.json", canonical(confirm(public)))
        grant, inventory = installation(public, scope, args.evidence, now)
        out = folder(args.out)
        append(out / "inventory.json", inventory)
        append(out / "installation.json", canonical(grant))
        append(out / "installation.sha256", digest(canonical(grant)).encode())
        print("Expires UTC", grant["expires"])
        return
    roles, observations = collect(public)
    temporary = args.command == "plan" and args.temporary
    grant, leaves, chain = history(TRUST, tenant, temporary, public)
    require(
        bootstrap.pin(ser.load_pem_public_key(read(public / "bootstrap.pub")))
        == read(TRUST / "issuance/bootstrap.spki-sha256").decode().strip(),
        "wrong installed bootstrap pin",
    )
    expected, _ = installation(public, scope, args.evidence, now)
    require(
        all(grant[k] == expected[k] for k in expected if k not in ("planId", "expires")),
        "installation inventory changed",
    )
    previous = predecessor = versions = None
    legacy = pins(rows)
    version = 0
    if temporary:
        require(
            not args.previous
            and conn.execute("SELECT to_regclass('inv.bootstrap_closures')").fetchone() == (None,),
            "not pre-01b",
        )
    else:
        mode, version = lock_mode(conn, tenant)
        require(mode == SINGLE, "single mode required")
        tips = current(conn, scope)
        if args.previous:
            ((op, checksum, phase, _, _, recorded),) = tips
            raw = read(args.previous)
            previous = parse(raw)
            require(
                bytes(recorded) == raw
                and digest(raw) == checksum
                and phase == "switched"
                and op == previous["operation"],
                "not current switched operation",
            )
            predecessor = dict(
                operation=op, digest=checksum, phase=phase, checkpoint=digest(canonical(legacy))
            )
            legacy = previous["legacy"]
            ids = {r["id"] for r in roles["members"].values()}
            retired = verified_legacy_ids(conn, tenant, epoch)
            require(
                retired == {r["id"] for r in legacy}
                and {r[0] for r in rows} == retired | ids
                and all(
                    all(previous["members"][s][k] == v for k, v in role.items())
                    for s, role in roles["members"].items()
                ),
                "previous cohort differs",
            )
            rows = [r for r in rows if r[0] in retired]
            versions = dict(
                conn.execute(
                    """SELECT node_id,version FROM inv.node_channels
                WHERE tenant_id=%s AND recovery_epoch=%s AND enabled AND node_id=ANY(%s)""",
                    (tenant, epoch, sorted(ids)),
                ).fetchall()
            )
            require(set(versions) == ids and len(set(versions.values())) == 1, "channel versions differ")
        else:
            require(not tips, "existing founding requires predecessor")
    if not previous:
        for _, node, channel, _ in rows:
            original = json.loads(node)
            require(
                original["recovery_epoch"] == epoch
                and (not channel or json.loads(channel)["recovery_epoch"] == epoch)
                and (args.command != "assemble" or original["status"] == "offline"),
                "legacy registration differs",
            )
    old = legacy_keys(public, rows)
    if args.command == "plan":
        plan, census, use = make_plan(
            scope, roles, grant, leaves, chain, old, [r["id"] for r in legacy], args.requester, version, now
        )
        out = folder(args.out)
        for name, value in (("plan", plan), ("legacy", census), ("use01b", use)):
            append(out / (name + ".json"), canonical(value))
        print("Expires UTC", plan["expires"], "operation", plan["operation"])
        return
    plan = parse(read(public / "plan.json"))
    signatures = parse(read(public / "plan-signatures.json"))
    require(
        min(utc(plan["expires"]), utc(signatures["receipt"]["expires"])) > now + timedelta(minutes=10),
        "insufficient approval window",
    )
    require(
        all(plan[k] == v for k, v in roles.items())
        and plan["approvalModeVersion"] == version
        and (plan["tenant"], plan["epoch"]) == (tenant, epoch)
        and plan["use01b"]["leaves"] == leaves
        and (plan["oldChain"], plan["forbiddenSpki"]) == old,
        "plan inputs changed",
    )
    ((number, approval_id, gate_mode, gate_version),) = conn.execute(
        """
        SELECT gate_version,approval_id::text,gate_mode,gate_mode_version
        FROM sv_transition.approved_kill(%s,%s)""",
        (tenant, epoch),
    ).fetchall()
    require((gate_mode, gate_version) == (SINGLE, version), "kill mode differs")
    doc = assemble(
        plan,
        public,
        args.evidence,
        TRUST,
        observations,
        legacy,
        [number, approval_id],
        now,
        previous=previous,
        predecessor=predecessor,
        versions=versions,
        conn=conn,
    )
    require(
        installation(public, scope, args.evidence, now)[0]["inventorySha256"] == grant["inventorySha256"],
        "installation evidence changed",
    )
    append(folder(args.out) / "founding.json", canonical(doc))
    print("Expires UTC", doc["expires"])


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    for name in ("server", "node", "restore", "evidence", "installation", "history", "plan", "assemble"):
        sub = commands.add_parser(name)
        sub.add_argument("--out", type=Path, required=True)
        if name in ("server", "node"):
            sub.add_argument("--ip", required=True)
            sub.add_argument("--executable", type=Path, required=True)
            if name == "node":
                sub.add_argument("--slot", choices=sorted(SLOTS), required=True)
                sub.add_argument("--port", type=int, required=True)
                sub.add_argument("--local", type=Path)
                sub.add_argument("--layout", type=Path, required=True)
        elif name == "restore":
            sub.add_argument("--backup", type=Path, required=True)
            sub.add_argument("--image", default="postgres:16")
        elif name == "evidence":
            for field in ("search", "legacy", "restore"):
                sub.add_argument("--" + field, type=Path, required=True)
            sub.add_argument("--confirm-not-found", required=True, help="reviewed search report SHA256")
        elif name == "history":
            sub.add_argument("--installation", type=Path, required=True)
        else:
            for field in ("public", "dsn-file", "evidence"):
                sub.add_argument("--" + field, type=Path, required=True)
            if name != "installation":
                sub.add_argument("--previous", type=Path)
            if name == "plan":
                sub.add_argument("--temporary", action="store_true")
                sub.add_argument("--requester", required=True)
    args = parser.parse_args()
    require(os.name == "posix" or args.command == "node", "Linux required")
    if args.command in ("node", "server"):
        local_identity(args)
    elif args.command == "restore":
        restore(args)
    elif args.command == "evidence":
        evidence(args)
    elif args.command == "history":
        tenant = parse(read(args.installation))["tenant"]
        with bootstrap.locked(TRUST, tenant) as (home, grant, _):
            records, closing = exchange.local_state(home)
            require(
                closing is None and canonical(grant) == read(args.installation),
                "closed or wrong installation",
            )
            exchange.replay(TRUST, grant, records)
            append(folder(args.out) / "history.json", canonical(dict(history=records)))
    else:
        import psycopg

        dsn = read(args.dsn_file).decode().strip()
        require(dsn and not args.dsn_file.stat().st_mode & 0o077, "private DSN required")
        with psycopg.connect(dsn) as conn:
            database(args, conn)
            conn.rollback()
    tool = "python tools/founding_prepare.py "
    sign = "python contracts/proposed/fleet5-node-ca-founding/sign_issuance.py "
    shared = "--public <public> --evidence <evidence> --dsn-file <admin.dsn> --out <new>"
    register = "PC3: python tools/node_authority.py register --document <{}> --dsn-file <admin.dsn> --confirm <reviewed-sha256>"
    print(
        "Next:",
        {
            "server": "PC1-PC5: "
            + tool
            + "node --slot <nodeN> --ip <local-ip> --port <approved-port> --layout <argv> [--local <role-dir>] --executable <binary> --out <new>",
            "node": "After five nodes, PC3: " + tool + "restore --backup <directory> --out <new>",
            "restore": "PC3: "
            + tool
            + "evidence --legacy <originals> --restore <witness-directory> --search <report.md> --confirm-not-found <reviewed-sha256> --out <new>",
            "evidence": "PC3: " + tool + "installation " + shared,
            "installation": "PC5: "
            + sign
            + "installation --plan <installation.json> --key <bootstrap-key> --reviewed-sha256 <reviewed-sha256> --output <installation.sig>",
            "history": "PC3: " + tool + "plan --temporary --requester <uuid> " + shared,
            "plan": (
                "PC5: "
                + sign
                + "control --plan <plan.json> --installation <installation.json> --key <bootstrap-key> --reviewed-sha256 <reviewed-sha256> --output <plan-signatures.json>"
                if getattr(args, "temporary", False)
                else register.format("plan.json")
            ),
            "assemble": register.format("founding.json"),
        }[args.command],
    )


if __name__ == "__main__":
    try:
        main()
    except Exception as error:
        # Never echo parser, path, DSN, or certificate input from raised exceptions.
        print("Preparation stopped:", type(error).__name__, file=sys.stderr)
        raise SystemExit(1)
