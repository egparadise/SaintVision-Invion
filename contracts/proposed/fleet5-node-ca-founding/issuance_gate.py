"""FLEET5-NODE-CA-FOUNDING. Verify the installed offline plan and independent evidence."""
from datetime import timedelta, timezone
from ipaddress import IPv4Address
import json
from pathlib import Path
import sys
from urllib.parse import urlsplit

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives import serialization

ROOT = Path(__file__).resolve().parents[3]
sys.path[:0] = [str(ROOT / "tools"), str(ROOT / "deploy/lan")]
from node_overlap_authorization import utc, uuid_text
from node_overlap_recovery import canonical
from node_transition_approval import HEX, NODE, digest, require, secure, unique

PURPOSE = "saintvision/node-fleet-founding/issuance/v1"
SLOTS = {f"node{i}" for i in range(1, 6)}
LIFETIME = timedelta(hours=72)
BACKDATE = timedelta(minutes=5)
FIELDS = {"purpose", "approvalMode", "approvalModeVersion", "operation", "tenant", "epoch", "requester", "expires", "oldChain",
          "forbiddenSpki", "caDigest", "signerSpki", "control", "members", "use01b", "renewal"}


def spki(key):
    return digest(key.public_bytes(serialization.Encoding.DER,
                                   serialization.PublicFormat.SubjectPublicKeyInfo))


def read(path):
    require(secure(path).is_file(), "regular offline file required")
    with path.open("rb") as stream:
        raw = stream.read(65537)
    require(len(raw) <= 65536, "oversized founding evidence")
    return raw


def document(raw, fields):
    require(isinstance(raw, bytes) and len(raw) <= 65536, "invalid founding document")
    value = json.loads(raw, object_pairs_hook=unique)
    require(isinstance(value, dict) and set(value) == fields and canonical(value) == raw,
            "unexpected founding document or noncanonical JSON")
    return value


def directory(trust, operation):
    require(uuid_text(operation).version == 4, "fresh operation UUID required")
    return trust / "founding" / operation


def pins(values):
    require(isinstance(values, list) and all(isinstance(p, str) and HEX.fullmatch(p) for p in values)
            and len(values) == len(set(values)), "invalid or duplicate founding digest")
    return set(values)


def _history(home, plan):
    scope = {k: plan[k] for k in ("operation", "tenant", "epoch")}
    legacy = document(read(home / "legacy.json"), set(scope) | {"oldChain", "forbiddenSpki", "oldNodeIds"})
    require(all(legacy[k] == plan[k] for k in legacy if k != "oldNodeIds"),
            "installed legacy evidence differs")
    old = legacy["oldNodeIds"]
    require(isinstance(old, list) and all(isinstance(n, str) and NODE.fullmatch(n) for n in old)
            and len(old) == len(set(old)), "invalid legacy node history")
    usage = plan["use01b"]
    require(isinstance(usage, dict) and set(usage) == {"status", "recordDigest", "leaves"},
            "01b ledger reference required")
    raw = read(home / "use01b.json")
    leaves = pins(usage["leaves"])
    expected = dict(scope, caDigest=plan["caDigest"], controlSpki=plan["control"]["spki"],
                    status="used" if leaves else "unused", leaves=usage["leaves"])
    require(usage["status"] == expected["status"] and usage["recordDigest"] == digest(raw)
            and raw == canonical(expected), "installed 01b history differs")
    return set(old)


def _reservations(plan, old):
    control = plan["control"]
    require(isinstance(control, dict) and set(control) == {"csr", "spki"}, "invalid control pin")
    members = plan["members"]
    require(isinstance(members, dict) and set(members) == SLOTS, "all five reservations required")
    ids, hosts = set(old), set()
    for row in members.values():
        require(isinstance(row, dict) and set(row) == {"id", "endpoint", "csr", "spki"}
                and NODE.fullmatch(row["id"]) and row["id"] not in ids, "invalid or reused node")
        ids.add(row["id"])
        endpoint = urlsplit(row["endpoint"])
        host = str(IPv4Address(endpoint.hostname))
        require(endpoint.port and row["endpoint"] == f"https://{host}:{endpoint.port}"
                and host not in hosts, "invalid or repeated founding address")
        hosts.add(host)
    roles = [control, *members.values()]
    pins([row["csr"] for row in roles])
    return pins([plan["signerSpki"], *(row["spki"] for row in roles)])


def renewal_times(plan, now):
    from node_founding_enroll import first_renewal_window

    window = plan["renewal"]
    require(isinstance(window, dict) and set(window) == {"controlExpiry", "nodeExpiries", "overlapSeconds"}
            and isinstance(window["nodeExpiries"], dict) and set(window["nodeExpiries"]) == SLOTS,
            "complete founding renewal schedule required")
    control = utc(window["controlExpiry"])
    nodes = {slot: utc(value) for slot, value in window["nodeExpiries"].items()}
    first_renewal_window(control, nodes, now, window["overlapSeconds"])
    maximum = now.replace(microsecond=0) + LIFETIME - BACKDATE
    require(all(not t.microsecond and now < t <= maximum for t in (control, *nodes.values())),
            "whole-second expiries within the 72-hour limit required")
    return dict(nodes, CP=control)


def _verify(plan_raw, signatures, trust, now, initial_01b):
    plan = document(plan_raw, FIELDS)
    require(plan["purpose"] == PURPOSE, "founding issuance plan required")
    home = directory(trust, plan["operation"])
    for k in ("tenant", "epoch", "requester"):
        uuid_text(plan[k])
    require(now.tzinfo is not None and now.astimezone(timezone.utc) < utc(plan["expires"]),
            "expired founding authorization")
    require(read(home / "plan.json") == plan_raw and read(home / "plan-signatures.json") == signatures,
            "founding authorization no longer installed")
    from node_authority import verify_authority

    require(type(plan["approvalModeVersion"]) is int and plan["approvalModeVersion"] >= 0,
            "approval mode version required")
    signers = verify_authority(plan, plan_raw, signatures, trust)
    if plan["approvalMode"] == "single-operator" and plan["renewal"] is not None:
        proof = json.loads(signatures)
        require(utc(proof["receipt"]["usedAt"]) <= now < utc(proof["receipt"]["expires"]),
                "receipt not yet valid or expired")
    pins([plan["oldChain"], plan["caDigest"]])
    forbidden = pins(plan["forbiddenSpki"])
    require(forbidden, "legacy key evidence required")
    fresh = _reservations(plan, _history(home, plan))
    require(fresh.isdisjoint(forbidden | signers), "founding role key reused")
    if initial_01b:
        require(plan["renewal"] is None, "01b-only plan required")
        times = None
    else:
        times = renewal_times(plan, now)
    return plan, fresh | forbidden | signers, times


def verified_roles(plan_raw, signatures, trust, now, *, initial_01b=False):
    try:
        return _verify(plan_raw, signatures, trust, now, initial_01b)
    except (InvalidSignature, TypeError, KeyError, AttributeError, RecursionError) as exc:
        raise ValueError("invalid founding evidence or signature") from exc


def verify_founding(plan_raw, signatures, trust, now):
    return verified_roles(plan_raw, signatures, trust, now)[0]
