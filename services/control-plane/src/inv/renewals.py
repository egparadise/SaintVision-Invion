"""Signed start admission and execution renewal (protocol 2, ADR-101).

The start key admits one execution instance.  The renewal key can only extend an
instance that a start permit already fixed: Node and PID 1 keep separate trust lists,
separate signature domains and take the total deadline from the start permit.
No database access here; callers seal values they have already committed.
"""

import base64
from copy import deepcopy
from datetime import datetime, timedelta, timezone
import hashlib
import json
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat
from .approvals import digest
from .contracts import validate_contract
from .errors import DomainError

START_DOMAIN = b"SaintVision.NodeStartPermit.v2\x00"
RENEWAL_DOMAIN = b"SaintVision.ExecutionRenewal.v1\x00"
#: Clock error a Node may have; PID 1 stops this much before every deadline.
SKEW_SECONDS = 5
#: No renewal may keep a disconnected execution alive longer than this.
MAX_LEASE_WINDOW_SECONDS = 50
MIN_LEASE_WINDOW_SECONDS = 20
#: Materialisation time allowed on top of the approved workload duration.
PREPARE_SECONDS = 30
MAX_WALL_SECONDS = 93_600


def key_id(public_key):
    """First 16 hex digits of the SHA-256 of the DER SubjectPublicKeyInfo."""
    spki = public_key.public_bytes(Encoding.DER, PublicFormat.SubjectPublicKeyInfo)
    return hashlib.sha256(spki).hexdigest()[:16]


def timestamp(value):
    return datetime.fromisoformat(value.replace("Z", "+00:00"))


def canonical(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()


def _seal(domain, payload, key):
    if not isinstance(key, Ed25519PrivateKey):
        raise ValueError("Ed25519 signing key required")
    raw = canonical(payload)
    return raw, {
        "payload": base64.b64encode(raw).decode(),
        "signature": base64.b64encode(key.sign(domain + raw)).decode(),
    }


def permit_digest(envelope):
    """SHA-256 of the exact signed start payload bytes; binds every renewal to it."""
    return hashlib.sha256(base64.b64decode(envelope["payload"], validate=True)).hexdigest()


def latest_total(claim, launch):
    """The latest total deadline any renewal of this admission may name."""
    return timestamp(claim["notAfter"]) + timedelta(
        seconds=launch["timeoutSeconds"] + PREPARE_SECONDS
    )


def seal_start(claim, launch, allocations, *, instance_id, lease_window_seconds, signing_key, now=None):
    now = now or datetime.now(timezone.utc)
    payload = deepcopy(
        {
            "protocol": 2,
            "claim": claim,
            "launch": launch,
            "allocations": allocations,
            "instanceId": instance_id,
            "leaseWindowSeconds": lease_window_seconds,
            "issuedAt": now.isoformat(),
        }
    )
    validate_contract("NodeStartPermitV2", payload)
    claim, launch = payload["claim"], payload["launch"]
    start_before = timestamp(claim["notAfter"])
    if (
        not now < start_before
        or digest(launch) != claim["planDigest"]
        or launch["profileVersion"] != claim["profileVersion"]
        or launch["timeoutSeconds"] > MAX_WALL_SECONDS
    ):
        raise DomainError("NODE-0001", "Claim does not bind the launch", 403)
    leases = [a["lease"] for a in payload["allocations"]]
    if len({lease["leaseId"] for lease in leases}) != len(leases) or any(
        a["nodeId"] != claim["nodeId"]
        or a["lease"]["tenantId"] != claim["tenantId"]
        or a["lease"]["runId"] != claim["runId"]
        or not a["lease"]["fencingToken"].startswith(claim["recoveryEpoch"] + ":")
        or timestamp(a["lease"]["expiresAt"]) < start_before
        for a in payload["allocations"]
    ):
        raise DomainError("NODE-0001", "Claim allocation differs", 403)
    raw, envelope = _seal(START_DOMAIN, payload, signing_key)
    if len(raw) > 1048576:
        raise DomainError("NODE-0001", "Permit is too large", 422)
    return envelope


def seal_renewal(payload, *, lease_window_seconds, signing_key):
    """Sign values that were committed first.  Never derives a deadline itself."""
    payload = deepcopy(payload)
    validate_contract("ExecutionRenewal", payload)
    issued, not_after, total = (
        timestamp(payload[name]) for name in ("issuedAt", "notAfter", "totalNotAfter")
    )
    if (
        not MIN_LEASE_WINDOW_SECONDS <= lease_window_seconds <= MAX_LEASE_WINDOW_SECONDS
        or not issued < not_after <= total
        or not_after - issued > timedelta(seconds=lease_window_seconds)
    ):
        raise DomainError("NODE-0001", "Renewal exceeds its lease window", 403)
    envelope = _seal(RENEWAL_DOMAIN, payload, signing_key)[1]
    return {"keyId": key_id(signing_key.public_key()), **envelope}
