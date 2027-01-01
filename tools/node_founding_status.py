"""Read-only PC3 founding snapshot. Use before the first regular rotation."""

import argparse
import json
import sys
from pathlib import Path
from uuid import UUID

import psycopg
from cryptography.exceptions import InvalidSignature
from cryptography import x509
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

from node_authority import SINGLE, TWO, verify_document_use
from node_fleet_founding import current, scope, verify_history
from node_founding_approval import ACTIONS, canonical, parse, plan_operation
from node_founding_enroll import SLOTS
from node_founding_legacy import verified_legacy_ids
from node_overlap_authorization import utc
from node_transition_approval import TRUST, NODE, digest, require, secure
from node_transition_material import fingerprint, spki


def lineage(conn, doc):
    """A switched succession increments the entire cohort, never just one slot."""
    seen = {doc["operation"]}
    version = 1
    while doc["predecessor"] and doc["predecessor"]["phase"] == "switched":
        prior = doc["predecessor"]
        require(prior["operation"] not in seen, "cycle")
        seen.add(prior["operation"])
        (raw,) = conn.execute(
            """SELECT approval FROM sv_transition.fleet_foundings
            WHERE scope=%s AND operation=%s""",
            (scope(doc), prior["operation"]),
        ).fetchone()
        require(digest(bytes(raw)) == prior["digest"], "prior digest")
        doc = parse(bytes(raw))
        version += 1
    return version, digest(canonical(doc))


def archive_matches(doc, trust, closure, version, checksum):
    if not closure or not closure[1]:
        return False
    nonce, raw, pin = closure
    raw = bytes(raw)
    if digest(raw) != pin:
        return False
    archive = parse(raw)
    signature = bytes.fromhex(archive.pop("controlSignature"))
    path = trust / "founding" / doc["operation"] / "material/control-cert.pem"
    cert = x509.load_pem_x509_certificates(secure(path).read_bytes())[0]
    key = cert.public_key()
    if not (
        isinstance(key, Ed25519PublicKey)
        and fingerprint(cert) == doc["controlCertificate"]
        and spki(key) == doc["controlSpki"]
    ):
        return False
    kind = "saintvision/closed-fleet-founding/v1"
    key.verify(signature, kind.encode() + b"\0" + canonical(archive))
    obs = archive["observations"]
    return (
        archive
        == dict(
            kind=kind,
            operation=doc["operation"],
            approval=checksum,
            channelVersion=version,
            observations=obs,
        )
        and set(obs) == {m["id"] for m in doc["members"].values()}
        and all(
            all(
                obs[m["id"]][k] == v
                for k, v in dict(
                    nodeId=m["id"],
                    nonce=nonce,
                    tenantId=doc["tenant"],
                    recoveryEpoch=doc["epoch"],
                    certificateDER_SHA256=m["leaf"],
                    peerPolicyVersion=version,
                    peerPolicySHA256=m["policy"],
                    servingExecutableSHA256=m["executable"],
                ).items()
            )
            for m in doc["members"].values()
        )
    )


def inspect(conn, raw, expected, trust):
    conn.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
    conn.execute("SET LOCAL statement_timeout='10s'")
    doc = parse(raw)
    tenant, epoch, op = (doc[k] for k in ("tenant", "epoch", "operation"))
    mode = doc["approvalMode"]
    members = doc["members"]
    require(
        all(str(UUID(k)) == k for k in (tenant, epoch, op))
        and mode in (SINGLE, TWO)
        and type(doc["approvalModeVersion"]) is int
        and set(members) == set(SLOTS)
        and len({m["id"] for m in members.values()}) == 5
        and all(NODE.fullmatch(m["id"]) for m in members.values()),
        "invalid input",
    )
    conn.execute("SELECT set_config('inv.tenant_id',%s,true)", (tenant,))
    (tip,) = current(conn, doc)
    checksum = digest(raw)
    phase = tip[2]
    require(
        tip[0] == op
        and tip[1] == checksum
        and bytes(tip[5]) == raw
        and tip[4] == ACTIONS[doc["purpose"]] in ("begin", "succeed")
        and phase in ("prepared", "switched", "complete"),
        "wrong operation",
    )
    errors = []

    def check(ok, code):
        if not ok:
            errors.append(code)
        return bool(ok)

    check(phase == expected, "PHASE")
    origins = conn.execute(
        """
        SELECT f.operation::text,f.origin_operation::text,f.approval,o.digest
        FROM sv_transition.fleet_foundings f JOIN sv_transition.operations o USING(operation,scope)
        WHERE f.scope=%s AND f.kind='begin'""",
        (scope(doc),),
    ).fetchall()
    if len(origins) == 1:
        first, source, original, pin = origins[0]
        original = bytes(original)
        start = parse(original)
        check(
            tip[3] == first == source == start["operation"]
            and digest(original) == pin
            and scope(start) == scope(doc)
            and ACTIONS[start["purpose"]] == "begin"
            and start["predecessor"] is None,
            "ORIGIN",
        )
    else:
        errors.append("ORIGIN")

    metadata = conn.execute(
        """SELECT o.batch,o.plan_digest,o.predecessor::text,f.ca_digest,f.control_certificate,
            f.control_spki,f.signer_spki,f.backup_digest,f.restore_receipt_digest
        FROM sv_transition.operations o JOIN sv_transition.fleet_foundings f USING(operation,scope)
        WHERE o.operation=%s""",
        (op,),
    ).fetchone()
    check(
        metadata
        == (
            doc["planDigest"],
            digest(canonical(members)),
            doc["predecessor"] and doc["predecessor"]["operation"],
            doc["caDigest"],
            doc["controlCertificate"],
            doc["controlSpki"],
            doc["signerSpki"],
            doc["backupDigest"],
            doc["restoreReceiptDigest"],
        ),
        "OPERATION",
    )

    check(
        conn.execute("SELECT epoch::text FROM inv.control_epoch WHERE singleton").fetchall()
        == [(epoch,)],
        "EPOCH",
    )
    try:
        verify_history(conn, tip, trust)
        authority = "CONSUMED" if mode == SINGLE else "TWO_SIGNATURES"
    except (ValueError, OSError):
        authority = "UNVERIFIED"
        errors.append("APPROVAL")
    owner = plan_operation(conn, doc)
    plan_raw = secure(trust / "founding" / owner / "plan.json").read_bytes()
    plan = parse(plan_raw)
    require(
        digest(plan_raw) == doc["planDigest"]
        and plan["operation"] == owner
        and plan["tenant"] == tenant
        and plan["epoch"] == epoch,
        "plan mismatch",
    )
    if plan["approvalMode"] == SINGLE:
        verify_document_use(conn, plan, plan_raw, "leaf-issuance")
        issuance = "CONSUMED"
    else:
        require(plan["approvalMode"] == TWO, "plan mode")
        issuance = "NOT_APPLICABLE"
    legacy = {r["id"] for r in doc["legacy"]}
    require(legacy and all(NODE.fullmatch(i) for i in legacy), "legacy")
    try:
        retired = verified_legacy_ids(conn, tenant, epoch)
    except ValueError:
        retired = set()
    check(legacy == retired, "RETIRED")
    version, layout_hash = lineage(conn, doc)
    registered = dict(
        conn.execute(
            """SELECT node_id,(recovery_epoch=%s AND status IN ('offline','online'))
        FROM inv.nodes WHERE tenant_id=%s""",
            (epoch, tenant),
        ).fetchall()
    )
    active = phase != "prepared"
    ids = {m["id"] for m in members.values()}
    check(not ids & legacy and set(registered) == (legacy | ids if active else legacy), "POPULATION")
    records = {
        r[0]: r[1:]
        for r in conn.execute(
            """SELECT slot,node_id,endpoint,csr_digest,spki_digest,
        leaf_digest,executable_digest,fixed_layout FROM sv_transition.founding_members
        WHERE operation=%s AND scope=%s""",
            (op, scope(doc)),
        )
    }
    channels = {
        r[0]: r[1:]
        for r in conn.execute(
            """SELECT node_id,version,certificate_sha256,endpoint,
        certificate_not_after, enabled AND recovery_epoch=%s AND certificate_not_after>clock_timestamp()
        FROM inv.node_channels WHERE tenant_id=%s""",
            (epoch, tenant),
        )
    }
    layouts = {
        r[0]: r[1:]
        for r in conn.execute(
            """SELECT node_id,fixed,authority_digest
        FROM sv_transition.renewal_layouts WHERE scope=%s""",
            (scope(doc),),
        )
    }
    closure = conn.execute(
        """SELECT nonce,archive,digest FROM sv_transition.transition_closures
        WHERE operation=%s""",
        (op,),
    ).fetchone()
    done = phase == "complete"
    try:
        archive_ok = (
            archive_matches(doc, trust, closure, version, checksum)
            if done
            else (closure is None or (active and closure[1:] == (None, None)))
        )
    except (ValueError, KeyError, TypeError, OSError, InvalidSignature):
        archive_ok = False
    check(archive_ok, "ARCHIVE")
    steps = conn.execute(
        """SELECT node_id,channel_version,certificate_sha256,evidence_digest
        FROM sv_transition.closed_node_steps WHERE operation=%s""",
        (op,),
    ).fetchall()
    check(len(steps) == (5 if done else 0), "STEP_COUNT")
    rows = []
    for slot in SLOTS:
        m = members[slot]
        n = m["id"]
        channel = channels.get(n)
        record = records.get(slot) == tuple(
            m[k] for k in ("id", "endpoint", "csr", "spki", "leaf", "executable", "layout")
        )
        reg = registered.get(n) is True if active else n not in registered
        link = (
            (
                channel
                == (version, m["leaf"], m["endpoint"], utc(doc["renewal"]["nodeExpiries"][slot]), True)
                and layouts.get(n) == ("policyDirectory" in m["layout"], layout_hash)
            )
            if active
            else (channel is None and n not in layouts)
        )
        found = [r for r in steps if r[0] == n]
        matched = (archive_ok and found == [(n, version, m["leaf"], closure[2])]) if done else not found
        check(record and reg and link and matched, slot)
        rows.append(
            dict(
                slot=slot,
                node=n[:12],
                member=record,
                registered=n in registered,
                registrationOK=reg,
                channelVersion=channel[0] if channel else None,
                channelOK=link,
                leafPrefix=channel[1][:10] if channel and link else None,
                closedRows=len(found),
                hashOK=matched if done else None,
            )
        )
    return dict(
        ok=not errors,
        operation=op[:8],
        phase=phase,
        expected=expected,
        approvalMode=mode,
        approvalModeVersion=doc["approvalModeVersion"],
        approval=authority,
        issuance=issuance,
        retired=[dict(node=n[:12], verified=n in retired) for n in sorted(legacy)],
        archiveOK=archive_ok if done else None,
        nodes=rows,
        errors=errors,
    )


def table(report):
    print(
        report["operation"],
        report["phase"],
        "expected",
        report["expected"],
        report["approvalMode"],
        report["approvalModeVersion"],
        report["approval"],
        "issuance",
        report["issuance"],
        "archive",
        report["archiveOK"],
    )
    print("PC     NODE         MEMBER REGISTERED REG_OK VERSION CHANNEL_OK LEAF       CLOSED HASH_OK")
    for row in report["nodes"]:
        print(
            " ".join(
                str(v if v is not None else "-").ljust(w)
                for v, w in zip(row.values(), (6, 12, 6, 10, 6, 7, 10, 10, 6, 7))
            )
        )
    for item in report["retired"]:
        print("RETIRED", item["node"], "verified", item["verified"])
    print("OK" if report["ok"] else "FAILED", *report["errors"])


def main():
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--approval", required=True, type=Path)
    parser.add_argument("--dsn-file", required=True, type=Path)
    parser.add_argument("--expect", choices=("prepared", "switched", "complete"), default="complete")
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args()
    try:
        dsn = secure(args.dsn_file)
        require(dsn.is_file() and not dsn.stat().st_mode & 0o077, "private DSN")
        raw = secure(args.approval).read_bytes()
        settings = dsn.read_text("utf-8").strip()
        require(settings and len(settings.splitlines()) == 1, "one operator connection required")
        with psycopg.connect(settings, connect_timeout=5) as conn:
            report = inspect(conn, raw, args.expect, TRUST)
    except Exception:
        print('{"ok":false,"errors":["UNVERIFIED"]}' if args.json else "FAILED UNVERIFIED")
        return 2
    if args.json:
        print(json.dumps(report, sort_keys=True))
    else:
        table(report)
    return 0 if report["ok"] else 1


if __name__ == "__main__":
    sys.exit(main())
