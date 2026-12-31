"""Per-device, dual-approved authorization for an already committed final peer policy."""
from datetime import datetime, timedelta, timezone
from uuid import UUID

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

import peer_policy_phase as phase
from node_requester_identity import verify_request
from node_overlap_recovery import canonical, recovery_window
from node_transition_approval import HEX, TRUST, digest, require, secure

PURPOSE = "saintvision/node-expired-overlap-final-publication/v2"
VOTE = PURPOSE + "/approve"
MAX_AGE = timedelta(minutes=5)
FIELDS = {"purpose", "attemptId", "supersedes", "tenant", "epoch", "nodeId", "requester",
          "originalCommitSha256", "withdrawalTip", "proposalSha256", "commitSha256",
          "installationSha256", "finalPolicySha256", "channelVersion", "certificateSha256",
          "hostContextSha256", "approvalStateSha256", "certificateNotAfter", "issuedAt", "expiresAt", "approvalFloor"}


def utc(value):
    moment = datetime.fromisoformat(value.replace("Z", "+00:00"))
    require(moment.tzinfo == timezone.utc, "explicit UTC time required")
    return moment


def uuid_text(value):
    require(isinstance(value, str) and str(UUID(value)) == value, "canonical UUID required")
    return UUID(value)


def public_key(directory, name, pin):
    key = serialization.load_pem_public_key(secure(directory / name).read_bytes())
    require(isinstance(key, Ed25519PublicKey), "unexpected public key type")
    der = key.public_bytes(serialization.Encoding.DER, serialization.PublicFormat.SubjectPublicKeyInfo)
    fingerprint = digest(der)
    require(secure(directory / pin).read_text("ascii").strip() == fingerprint, "key pin differs")
    return key, fingerprint


def authorized(raw, signatures, trust):
    require(len(raw) <= 32768 and len(signatures) <= 4096, "oversized recovery authorization")
    grant = phase.strict(raw)
    sig = phase.strict(signatures)
    require(set(grant) == FIELDS and raw == canonical(grant) and grant["purpose"] == PURPOSE,
            "unexpected recovery authorization")
    require(set(sig) == {"issuer", "requester", "approvals"} and isinstance(sig["approvals"], dict)
            and len(sig["approvals"]) == 2, "two independent approvals required")
    require(uuid_text(grant["attemptId"]).version == 4,
            "fresh recovery attempt required")
    prior = grant["supersedes"]
    if prior is not None:
        require(isinstance(prior, dict) and set(prior) == {"attemptId", "recordSha256", "hostStateSha256"}
                and uuid_text(prior["attemptId"]).version == 4 and prior["attemptId"] != grant["attemptId"]
                and all(HEX.fullmatch(prior[k]) for k in ("recordSha256", "hostStateSha256")),
                "invalid supersession")
    uuid_text(grant["requester"])
    for field in ("originalCommitSha256", "approvalStateSha256", "proposalSha256", "commitSha256", "installationSha256",
                  "finalPolicySha256", "certificateSha256", "hostContextSha256"):
        require(isinstance(grant[field], str) and HEX.fullmatch(grant[field]), "missing recovery digest")
    require(grant["withdrawalTip"] is None or HEX.fullmatch(grant["withdrawalTip"]), "invalid withdrawal tip")
    issuer, issuer_pin = public_key(trust, "operator.pub", "operator.spki-sha256")
    issuer.verify(bytes.fromhex(sig["issuer"]), PURPOSE.encode() + b"\0" + raw)
    requester_pin = verify_request(trust, PURPOSE, raw, grant["requester"], sig["requester"])
    operator = secure(trust / "operator.person-id").read_text("ascii").strip()
    uuid_text(operator)
    require(operator != grant["requester"] and operator not in sig["approvals"],
            "issuer cannot request or approve the same recovery")
    seen = verify_votes(grant, raw, sig["approvals"], trust)
    require(issuer_pin not in seen and requester_pin not in seen | {issuer_pin}, "issuer must be independent of both voters")
    return grant, seen | {issuer_pin, requester_pin}


def verify_votes(grant, raw, votes, trust, *, domain=VOTE):
    require(isinstance(votes,dict) and len(votes)==2,"two distinct votes required")
    requester=uuid_text(grant["requester"])
    seen = set()
    for person, signature in votes.items():
        require(uuid_text(person) != requester, "requester cannot approve recovery")
        directory = trust / "overlap-approvers" / person
        key, pin = public_key(directory, "approver.pub", "approver.spki-sha256")
        require(pin not in seen and secure(directory / "custody").read_text("ascii").strip() == "offline-independent",
                "distinct offline approvers required")
        key.verify(bytes.fromhex(signature), domain.encode() + b"\0" + raw)
        seen.add(pin)
    return seen


IDLE_DOMAIN = b"saintvision/overlap/idle-stop/v1\0"


class OverlapGrantExpired(ValueError):
    """Stable refusal category. Never propagate grant contents."""


def check_time(grant, leaf_end, now):
    issued, end = utc(grant["issuedAt"]), utc(grant["expiresAt"])
    if now >= end:
        raise OverlapGrantExpired("recovery authorization expired or outside leaf safety margin")
    require(issued <= now < end <= issued + MAX_AGE and end <= leaf_end - timedelta(seconds=630),
            "recovery authorization expired or outside leaf safety margin")
    require(now + timedelta(seconds=630) < leaf_end <= now + timedelta(days=7, seconds=-30),
            "unsafe publication time")


def verify_host(grant_raw, signature_raw, *, manifest_raw, commit_raw, journal, floor,
                node_certificate, control_certificate):
    """Verify a current, caller-challenged observation before each irreversible host action."""
    grant, signers = authorized(grant_raw, signature_raw, TRUST)
    return verify_observation(grant, signers, manifest_raw=manifest_raw, commit_raw=commit_raw,
                              journal=journal, floor=floor, node_certificate=node_certificate,
                              control_certificate=control_certificate)


def verify_observation(grant, signers, *, manifest_raw, commit_raw, journal, floor,
                       node_certificate, control_certificate):
    manifest, commit = phase.strict(manifest_raw), phase.strict(commit_raw)
    leaf_end = recovery_window(manifest, node_certificate)
    now = datetime.now(timezone.utc)
    check_time(grant, leaf_end, now)
    require(utc(grant["issuedAt"]) >= utc(manifest["overlapExpiresAt"]), "grant issued before overlap expiry")
    current = x509.load_pem_x509_certificate(control_certificate)
    cp = current.public_key()
    require(isinstance(cp, Ed25519PublicKey) and current.not_valid_before_utc <= now < current.not_valid_after_utc
            and current.fingerprint(hashes.SHA256()).hex() == manifest["nextControlCertificateSHA256"],
            "current committed CP certificate required")
    der = cp.public_bytes(serialization.Encoding.DER, serialization.PublicFormat.SubjectPublicKeyInfo)
    require(digest(der) not in signers, "CP key cannot approve offline recovery")
    body = phase.commit_body(manifest, manifest_raw)
    require(phase.signed_shape(commit, body, "controlSignature"), "CP commitment body differs")
    cp.verify(bytes.fromhex(commit["controlSignature"]), phase.canonical(body) + b"\n")
    expected = dict(hostContextSha256=digest(phase.canonical(journal["targetContext"])), tenant=manifest["tenantId"], epoch=manifest["recoveryEpoch"], nodeId=manifest["nodeId"],
                    proposalSha256=digest(manifest_raw), commitSha256=digest(commit_raw),
                    installationSha256=digest(phase.canonical(journal["receipt"])),
                    finalPolicySha256=manifest["finalPeerPolicySHA256"],
                    channelVersion=manifest["targetChannelVersion"], certificateSha256=manifest["nextNodeCertificateSHA256"],
                    certificateNotAfter=manifest["certificateNotAfter"])
    require(type(grant["channelVersion"]) is int and all(grant[k] == v for k,v in expected.items()),
            "grant not issued for this device and commitment")
    require(journal["peerSchemaVersion"] == 4 and journal["publicationIntent"] is True
            and journal["proposalDigest"] == expected["proposalSha256"]
            and journal["rotationId"] == manifest["rotationId"]
            and journal["targetChannelVersion"] == grant["channelVersion"]
            and journal["peerPhaseBinding"] == phase.binding(manifest)
            and journal["phase"] in ("restarted", "finalizing", "finalized"), "journal scope or phase differs")
    install = journal["receipt"]
    installed = dict(schemaVersion=phase.SCHEMA, rotationId=manifest["rotationId"], proposalDigest=digest(manifest_raw),
                     targetChannelVersion=grant["channelVersion"], nodeId=grant["nodeId"],
                     installedNodeCertificateSHA256=grant["certificateSha256"], installedAt=install["installedAt"],
                     restartObserved=True, prePeerFloor=journal["prePeerFloor"], postPeerFloor=install["postPeerFloor"],
                     **phase.binding(manifest))
    require(phase.signed_shape(install, installed, "nodeSignature")
            and utc(install["installedAt"]) < utc(manifest["overlapExpiresAt"]), "invalid original installation receipt")
    leaf = x509.load_pem_x509_certificate(node_certificate)
    leaf.public_key().verify(bytes.fromhex(install["nodeSignature"]), phase.canonical(installed) + b"\n")
    phase.verify_floor(install["postPeerFloor"],node_certificate,manifest,fresh=False)
    phase.match_floor(install["postPeerFloor"],manifest,"overlap")
    at_issue = grant["approvalFloor"]
    phase.verify_floor(at_issue, node_certificate, manifest, nonce=at_issue["nonce"], now=utc(grant["issuedAt"]))
    issue_phase = "overlap" if at_issue["peerPolicyVersion"] == manifest["overlapPeerPolicyVersion"] else "final"
    require(issue_phase == "overlap" or grant["supersedes"] is not None, "initial grant requires overlap floor")
    phase.match_floor(at_issue, manifest, issue_phase)
    phase.verify_floor(floor, node_certificate, manifest)
    name = "overlap" if floor["peerPolicyVersion"] == manifest["overlapPeerPolicyVersion"] else "final"
    phase.match_floor(floor, manifest, name)
    require(journal["phase"] != "restarted" or name == "overlap", "final policy without durable intent")
    require(journal["phase"] != "finalized" or name == "final", "finalized floor differs")
    for item in (at_issue, floor):
        require(item["servingPID"] == 1 and item["journalUID"] == 1000
                and all(item[k] == install["postPeerFloor"][k] for k in
                        ("journalIdentitySHA256","servingExecutableSHA256")), "serving process or journal differs")
    require(host_state_sha256(journal, floor) == grant["approvalStateSha256"],
            "device no longer in approved state")
    if grant["supersedes"] is None:
        require(journal["phase"] == "restarted" and name == "overlap", "initial recovery requires installed overlap")
    return grant


def host_state_sha256(journal, floor):
    """Stable between nonce challenges; the journal includes the signed target context and installation."""
    fields = (phase.FLOOR_KEYS | ({"servingInstanceSHA256"} if "servingInstanceSHA256" in floor else set())) - {"nonce", "observedAt", "nodeSignature"}
    return digest(canonical(dict(journalSha256=digest(phase.canonical(journal)),
                                 floor={k:floor[k] for k in fields})))


def attempt_record_sha256(raw, signature):
    grant = phase.strict(raw)
    return digest(canonical(dict(attemptId=grant["attemptId"], grantSha256=digest(raw),
                                 signatureSha256=digest(signature), disposition="unsettled")))
