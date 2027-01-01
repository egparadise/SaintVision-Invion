"""Installed PC3 adapter. All calls run inside the existing leaf writer lock."""
from contextlib import contextmanager
from base64 import b64encode
from datetime import timedelta
import json
from uuid import uuid4

from cryptography import x509
from cryptography.hazmat.primitives import serialization

from node_authority import lock_mode
from node_fleet_preflight import check_time
from node_overlap_authorization import utc
from node_offline_renewal import (
    PURPOSE, SOURCE, TRUST, append, canonical, chain, check_result, digest, fingerprint,
    inventory, now, pem, read, require, serials, sign, stamp, validate, verify_approval,
)


def capture(pilot, args, state, active, csrs, conn):
    path = args.state
    tenant = state["tenantId"]
    conn.execute("SET LOCAL lock_timeout='5s'")
    conn.execute("SELECT set_config('inv.tenant_id',%s,true)", (tenant,))
    require(conn.execute("SELECT epoch::text FROM inv.control_epoch WHERE singleton FOR SHARE").fetchall()
            == [(state["epoch"],)], "wrong recovery epoch")
    mode, version = lock_mode(conn, tenant)
    ca = read(args.ca_chain)
    require(ca == read(path/"ca.pem") and digest(ca) == state["caBundleSHA256"], "wrong pinned chain")
    issuer = chain(ca, now())
    def current(file):
        raw = read(file)
        leaf = pem(x509.load_pem_x509_certificate(raw))
        require(raw in (leaf, leaf+pem(issuer)), "unexpected current leaf chain")
        return leaf
    control = current(path/"control-cert.pem")
    revoked = pilot._load_revocations(args.revocations)
    require(fingerprint(x509.load_pem_x509_certificate(control)) not in revoked, "revoked control")
    nodes = {}
    for node in active:
        slot = node["nodeId"]
        previous = current(pilot.node_certificate_path(path, state, node))
        cert = x509.load_pem_x509_certificate(previous)
        channel, old, until, enabled, endpoint = pilot._channel_row(conn, state, node, lock=True)
        require(enabled and old == fingerprint(cert) and old not in revoked and until == cert.not_valid_after_utc
                and endpoint == f'https://{node["nodeIP"]}:{node["nodePort"]}', "channel changed")
        policy = read(pilot.node_policy_path(path, state, node))
        nodes[slot] = dict(current=previous.decode("ascii"), channel=channel, address=node["nodeIP"],
                           csr=b64encode(read(csrs[slot])).decode("ascii"),
                           policy=digest(policy), policyVersion=pilot.peer_phase.strict(policy)["version"])
    return ca, dict(purpose=PURPOSE, tenant=tenant, epoch=state["epoch"], approvalMode=mode,
                    approvalModeVersion=version, control=control.decode("ascii"), nodes=nodes,
                    caDigest=digest(ca), safetyHours=args.safety_window_hours,
                    leafSeconds=args.leaf_valid_seconds, overlapSeconds=args.overlap_seconds)


@contextmanager
def exchange(pilot, args, state, active, csrs):
    with pilot.psycopg.connect(state["adminDSN"]) as conn:
        ca, expected = capture(pilot, args, state, active, csrs, conn)
        if args.command == "request-leaf-renewal":
            issued = now().replace(microsecond=0)
            b = dict(expected, operation=str(uuid4()), requester=args.requester,
                     created=stamp(issued), expires=stamp(issued+timedelta(hours=4)))
            b["serials"] = serials(b)
            cp = serialization.load_pem_private_key(read(args.state/"control-key.pem"), None)
            raw = canonical(dict(request=b, source=sign(SOURCE, b, cp)))
            validate(raw, ca, issued)
            append(args.state/("renewal-"+b["operation"]+".request"), raw)
            append(args.request, raw)
            print(json.dumps(dict(operation=b["operation"], requestHash=digest(raw),
                                  currentSHA256=inventory(b), approvalMode=b["approvalMode"],
                                  approvalModeVersion=b["approvalModeVersion"])))
            yield None
            return
        raw, response = read(args.request), read(args.response)
        b, issuer, old = validate(raw, ca, now())
        require(read(args.state/("renewal-"+b["operation"]+".request")) == raw
                and canonical({k:b[k] for k in expected}) == canonical(expected), "request or live state changed")
        verify_approval(TRUST, b, raw, read(args.approval), old, issuer)
        _, leaves = check_result(raw, response, ca, now())
        require(not {fingerprint(c) for c in leaves.values()} & pilot._load_revocations(args.revocations),
                "returned certificate revoked")
        # The existing journal and every proposal carry this binding, including crash replay.
        batch_id = digest(canonical([PURPOSE, digest(raw), digest(response)]))[:32]
        yield dict(connection=conn, issuer=issuer, ca=ca, leaves=leaves, previous=old, request=b, batch=batch_id)


def match_material(offline, manifest, bundles):
    leaves = offline["leaves"]
    body = offline["request"]
    require(manifest["batchId"] == offline["batch"] and set(bundles) == set(leaves)-{"CP"}
            and manifest["tenantId"] == body["tenant"] and manifest["recoveryEpoch"] == body["epoch"]
            and manifest["currentControlCertificateSHA256"] == fingerprint(offline["previous"]["CP"])
            and utc(manifest["overlapExpiresAt"]) - utc(manifest["createdAt"]) ==
            timedelta(seconds=body["overlapSeconds"]),
            "batch belongs to another request")
    for slot, (_, proposal, files) in bundles.items():
        expected = body["nodes"][slot]
        require(files["control-cert.pem"] == pem(leaves["CP"]) and files["node-cert.pem"] == pem(leaves[slot])
                and files["ca.pem"] == offline["ca"]
                and proposal["currentNodeCertificateSHA256"] == fingerprint(offline["previous"][slot])
                and proposal["currentPeerPolicyVersion"] == expected["policyVersion"]
                and digest(files["previous-peer-policy.json"]) == expected["policy"]
                and proposal["currentChannelVersion"] == expected["channel"],
                "batch certificate or channel differs")


def match_batch(offline, manifest, bundles):
    match_material(offline, manifest, bundles)
    check_time(manifest["overlapExpiresAt"], len(bundles), len(bundles), initial=True)


def publication_window(offline, manifest):
    """Do not spend a stale approval after assembling or recovering a batch."""
    body = offline["request"]
    count = len(body["nodes"])
    end = utc(manifest["overlapExpiresAt"])
    check_time(manifest["overlapExpiresAt"], count, count, initial=True)
    at = now()
    require(utc(body["created"]) <= at < utc(body["expires"]), "renewal request expired before publication")
    require(at < end and all(c.not_valid_before_utc <= at and end <= c.not_valid_after_utc
                            for group in ("previous", "leaves") for c in offline[group].values()),
            "renewal overlap no longer covered")
