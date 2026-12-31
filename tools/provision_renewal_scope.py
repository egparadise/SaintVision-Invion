"""Derive one immutable publication scope from the installed CP and a closed node step."""
from datetime import datetime, timezone
from hashlib import sha256
import json
import os
from pathlib import Path
import sys
from uuid import uuid4

import psycopg
from psycopg.rows import dict_row
from cryptography import x509

from build_normal_renewal_pilot import RESULT
from node_transition_approval import HEX, secure, unique
from provision_node_execution import Parser, Refused, audit, busy, channel, digest, installer, require


def material(pilot, state_dir, previous, node, *, departure=None):
    state = pilot.load(state_dir)
    journal = pilot._load_batch_journal(state_dir)
    current = secure(Path(journal["bundlePath"]))
    raw, batch, members = pilot._batch_material(current)
    pilot._assert_batch_journal(journal, manifest_raw=raw, manifest=batch, bundle=current)
    active = {n["nodeId"] for n in pilot.active_configured_nodes(state)}
    excluded = set()
    if departure is not None:
        doc, sha, survivors, _ = departure
        require(doc["batchSHA256"] == sha256(raw).hexdigest() and survivors == active
                and (journal["phase"] == "switched" or doc.get("installation")
                     and journal["phase"] in ("prepared","staging","staged")), "DEPARTURE_DIFFERS")
        excluded = {doc["removedNodeId"]}
    require(active == set(members) - excluded and node in active and batch["schemaVersion"] == pilot.peer_phase.BATCH_SCHEMA
            and (batch["tenantId"], batch["recoveryEpoch"], batch["caBundleSHA256"]) ==
            (state["tenantId"], state["epoch"], state["caBundleSHA256"]), "BATCH_DIFFERS")
    phase = journal["phase"]
    staged = set(journal["stagedNodeIds"])
    if phase == "switched" and active <= staged <= set(members):
        action, prefix = "finalize", "final"
    elif (phase == "prepared" and not staged or phase == "staging" and staged & active < active) and node not in staged:
        action, prefix = "install", "overlap"
    else:
        raise Refused("PUBLICATION_NOT_READY")
    now = datetime.now(timezone.utc)
    require(pilot.worker_rotation._utc(batch["createdAt"]) <= now <
            pilot.worker_rotation._utc(batch["overlapExpiresAt"]), "OVERLAP_REQUIRED")
    old_raw, old, prior = pilot._batch_material(previous)
    require(node in prior and old["batchId"] != batch["batchId"]
            and old["nextControlCertificateSHA256"] == batch["currentControlCertificateSHA256"]
            and all(old[k] == batch[k] for k in ("tenantId", "recoveryEpoch", "caBundleSHA256")),
            "PREDECESSOR_DIFFERS")
    archive_path = secure(pilot._batch_archive_path(state_dir, old))
    pilot.worker_rotation._require_settled_archive(archive_path)
    archive = json.loads(pilot.worker_rotation._history_bytes(archive_path, limit=1024*1024), object_pairs_hook=unique)
    signature = bytes.fromhex(archive.pop("controlSignature"))
    old_proposal, prior_spec, old_files = prior[node]
    control = x509.load_pem_x509_certificate(old_files["control-cert.pem"])
    control.public_key().verify(signature, pilot._canonical_json(archive))
    terminal = json.loads(archive["terminalJournalRaw"], object_pairs_hook=unique)
    pilot._assert_batch_journal(terminal, manifest_raw=old_raw, manifest=old, bundle=previous)
    require(terminal["phase"] == "finalized" and archive["batchManifest"].encode() == old_raw
            and (set(terminal["stagedNodeIds"]) == set(prior) or
                 archive["schemaVersion"] == "saintvision-lan-revoked-batch:1"
                 and set(archive["nodeFinalizations"]) <= set(terminal["stagedNodeIds"]) <= set(prior)), "PREDECESSOR_NOT_CLOSED")
    attestation = archive["nodeFinalizations"][node]
    import fixed_worker_leaf_rotation as fixed
    record = fixed.verify_finalized_attestation(json.loads(attestation, object_pairs_hook=unique),
                                                old_proposal, old_files)
    host = json.loads(record["journal"]["targetContext"]["host"], object_pairs_hook=unique)
    proposal, spec, files = members[node]
    require(HEX.fullmatch(host["container"]) and spec["currentChannelVersion"] == prior_spec["targetChannelVersion"]
            and spec["currentNodeCertificateSHA256"] == prior_spec["nextNodeCertificateSHA256"]
            and files["previous-node-cert.pem"] == old_files["node-cert.pem"]
            and files["previous-peer-policy.json"] == old_files["peer-policy-final.json"]
            and files["ca.pem"] == old_files["ca.pem"] == secure(state_dir / "ca.pem").read_bytes(),
            "PREDECESSOR_DIFFERS")
    return dict(tenant_id=state["tenantId"], node_id=node, epoch=state["epoch"],
                batch_sha256=sha256(raw).hexdigest(), publication=action,
                policy_version=spec[prefix + "PeerPolicyVersion"],
                certificate_sha256=spec["nextNodeCertificateSHA256"],
                policy_sha256=spec[prefix + "PeerPolicySHA256"], channel_version=spec["targetChannelVersion"],
                container_id=host["container"], proposal_sha256=sha256(proposal).hexdigest()), (
                    spec["currentChannelVersion"], spec["currentNodeCertificateSHA256"], sha256(attestation.encode()).hexdigest())


def provision(conn, data, prior, login, *, apply=False, confirm=None, reason=None, departure=None):
    identity = data["tenant_id"], data["node_id"]
    tenant, node = identity
    with conn.transaction(), conn.cursor(row_factory=dict_row) as cur:
        actor = installer(cur, tenant, apply or departure is not None)
        if departure is not None:
            cur.execute("SET LOCAL lock_timeout='250ms'")
        ch, status = channel(cur, identity, apply)
        expected = prior[:2] if data["publication"] == "install" else (data["channel_version"], data["certificate_sha256"])
        require((ch.version, ch.certificate_sha256) == expected and ch.recovery_epoch == data["epoch"],
                "CHANNEL_DIFFERS")
        proof = cur.execute("""SELECT s.channel_version,s.certificate_sha256,s.evidence_digest
            FROM sv_transition.closed_node_steps s JOIN sv_transition.operations o USING(operation)
            WHERE o.scope=%s AND s.node_id=%s ORDER BY s.channel_version DESC LIMIT 1"""
            + (" FOR SHARE OF s,o" if apply else ""), (tenant + "/" + data["epoch"], node)).fetchone()
        require(proof and tuple(proof.values()) == prior, "CLOSED_STEP_REQUIRED")
        role = cur.execute("""SELECT oid FROM pg_roles WHERE rolname=%s AND rolcanlogin
            AND NOT (rolsuper OR rolcreaterole OR rolcreatedb OR rolreplication OR rolbypassrls)
            AND pg_has_role(oid,'inv_kernel','USAGE') AND pg_has_role(oid,'inv_renewal_worker','SET')
            AND NOT pg_has_role(oid,'inv_renewal_worker','USAGE')""", (login,)).fetchone()
        require(role, "DEDICATED_WORKER_REQUIRED")
        from node_contribution_history import resolve
        current = resolve(cur, tenant, node, data["epoch"], prior, data["container_id"])
        values = dict(data, worker_oid=role["oid"], container_id=current)
        old = cur.execute("""SELECT * FROM inv.node_renewal_scopes WHERE tenant_id=%(tenant_id)s
            AND node_id=%(node_id)s AND epoch=%(epoch)s AND batch_sha256=%(batch_sha256)s
            AND publication=%(publication)s""", values).fetchone()
        require(not old or all(str(old[k]) == str(v) for k, v in values.items()), "EXISTING_SCOPE_DIFFERS")
        plan = dict(publication=data["publication"], channelVersion=data["channel_version"],
                    policyVersion=data["policy_version"], existing=bool(old), blocked=not old and busy(cur, identity))
        if departure is not None:
            plan["departureApprovalSHA256"] = departure[1]
        token = digest([values, prior, ch, status, plan])[:24]
        if not apply:
            return dict(plan, confirm=None if (old and departure is None) or plan["blocked"] else token), None
        require(reason and reason.isprintable() and 1 <= len(reason.strip()) <= 300, "REASON_REQUIRED")
        if old:
            require(departure is None or token == confirm, "CHECK_AGAIN")
            return dict(plan, applied=False), old["attempt_id"]
        require(not plan["blocked"], "BUSY")
        require(token == confirm, "CHECK_AGAIN")
        attempt = uuid4()
        cur.execute("""INSERT INTO inv.node_renewal_scopes(attempt_id,tenant_id,node_id,epoch,batch_sha256,
            publication,policy_version,certificate_sha256,policy_sha256,channel_version,worker_oid,container_id,
            proposal_sha256) VALUES(%(attempt)s,%(tenant_id)s,%(node_id)s,%(epoch)s,%(batch_sha256)s,
            %(publication)s,%(policy_version)s,%(certificate_sha256)s,%(policy_sha256)s,%(channel_version)s,
            %(worker_oid)s,%(container_id)s,%(proposal_sha256)s)""", dict(values, attempt=attempt))
        audit(cur, actor, identity, "renewal", reason, dict(plan, attempt=str(attempt)))
        return dict(plan, applied=True), attempt


def main():
    p = Parser(description=__doc__, allow_abbrev=False)
    for name in ("package", "state", "previous"):
        p.add_argument("--" + name, type=Path, required=True)
    p.add_argument("--receipt", type=Path)
    for name in ("node", "worker"):
        p.add_argument("--" + name, required=True)
    p.add_argument("--departure", type=Path)
    p.add_argument("--revocations", type=Path)
    p.add_argument("--reason")
    p.add_argument("--confirm")
    mode = p.add_mutually_exclusive_group(required=True)
    mode.add_argument("--check", action="store_true")
    mode.add_argument("--apply", action="store_true")
    try:
        a = p.parse_args()
        require(os.geteuid() == 0 and a.apply == bool(a.receipt), "CHECK_INPUT")
        package = secure(a.package / "tools")
        secure(a.package / "deploy/lan")
        require(sha256(secure(package / "lan_pilot.py").read_bytes()).hexdigest() == RESULT, "PACKAGE_DIFFERS")
        sys.path.insert(0, str(package))
        import lan_pilot as pilot
        require(Path(pilot.__file__) == package / "lan_pilot.py", "PACKAGE_DIFFERS")
        with pilot.leaf_writer(secure(a.state) / "leaf-rotation.lock"):
            # Withdrawal history is only readable on an ordinary transactional connection.
            with psycopg.connect(os.environ["INV_PROVISION_DSN"], autocommit=not a.departure) as conn:
                require(bool(a.departure) == bool(a.revocations), "DEPARTURE_INPUT_REQUIRED")
                from contextlib import nullcontext
                with conn.transaction() if a.departure else nullcontext():
                    departure = None
                    if a.departure:
                        from node_renewal_survivors import authorize
                        state = pilot.load(a.state)
                        journal = pilot._load_batch_journal(a.state)
                        batch = pilot._batch_material(secure(Path(journal["bundlePath"])))
                        departure = authorize(conn, pilot, a.state, state, journal, batch, a.departure,
                                              a.revocations, apply=a.apply)
                        require(a.node in departure[2], "REVOKED_TARGET")
                    data, prior = material(pilot, a.state, secure(a.previous), a.node, departure=departure)
                    plan, attempt = provision(conn, data, prior, a.worker, apply=a.apply,
                                              reason=a.reason, confirm=a.confirm, departure=departure)
            if attempt:
                secure(a.receipt.parent)
                raw = json.dumps(dict(attempt=str(attempt), batch=data["batch_sha256"],
                                      publication=data["publication"]), sort_keys=True).encode()
                try:
                    fd = os.open(a.receipt, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
                except FileExistsError:
                    require(not secure(a.receipt).stat().st_mode & 0o077 and a.receipt.read_bytes() == raw,
                            "RECEIPT_DIFFERS")
                else:
                    with os.fdopen(fd, "wb") as stream:
                        stream.write(raw)
                        stream.flush()
                        os.fsync(stream.fileno())
        print(json.dumps(plan))
        return int(plan["blocked"])
    except Refused as exc:
        print(json.dumps({"refused": str(exc)}))
    except ValueError as exc:
        if str(exc) in ("renewal continuation requires migration 0090",
                        "missing or mismatched renewal transition extension 0090", "incomplete departure guards"):
            print(json.dumps({"refused": str(exc)}))
        else:
            print('{"refused":"DEPARTURE_OR_BATCH_DIFFERS"}')
    except Exception:
        print('{"refused":"CHECK_INPUT_AND_EXISTING_SCOPE"}')
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
