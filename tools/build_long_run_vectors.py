"""Fixed signature and PID 1 decision vectors for protocol 2 (ADR-101).

    python tools/build_long_run_vectors.py --check|--write

The keys are derived from public labels and must never be trusted by a real Node.
``decide`` is the reference for the order in which PID 1 judges a renewal; Go must
return the same result, sequence and remaining time for every step.
"""

import base64
from datetime import datetime, timedelta, timezone
import hashlib
import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "services/control-plane/src"))

from cryptography.exceptions import InvalidSignature  # noqa: E402
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey  # noqa: E402
from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat  # noqa: E402
from inv import renewals as r  # noqa: E402
from inv.approvals import digest  # noqa: E402
from inv.node_execution import DOMAIN as V1_DOMAIN  # noqa: E402

TARGET = ROOT / "contracts/fixtures/long-running-v2.json"
T0 = datetime(2030, 1, 2, 3, 4, 5, 678901, timezone.utc)
SKEW = timedelta(seconds=r.SKEW_SECONDS)
WINDOW = 50
BINDING = ("tenantId", "nodeId", "recoveryEpoch", "runId", "commandId", "claimId")


def key(label):
    return Ed25519PrivateKey.from_private_bytes(
        hashlib.sha256(b"SaintVision public test vector: " + label.encode()).digest()
    )


START, RENEW, RETIRED = key("start"), key("renewal"), key("unlisted renewal")


def public(k):
    raw = k.public_key().public_bytes(Encoding.Raw, PublicFormat.Raw)
    return base64.b64encode(raw).decode()


def at(seconds):
    return (T0 + timedelta(seconds=seconds)).isoformat()


def uid(n):
    return f"00000000-0000-4000-8000-{n:012d}"


def ulid(prefix, n):
    return prefix + "_" + str(n).zfill(26)


def start_payload(timeout=120):
    launch = {
        "profileVersion": "long-run-vector:v1",
        "imageDigest": "sha256:" + "a" * 64,
        "argv": ["/probe", "sleep", "학습 작업", 'quote " and \\ slash'],
        "workspaceId": ulid("wsp", 1),
        "workingDirectory": "/workspace",
        "workspaceMode": "ephemeral",
        "cpuMillis": 500,
        "memoryBytes": 134217728,
        "timeoutSeconds": timeout,
        "pidsLimit": 64,
        "userId": 65532,
        "network": "none",
        "rootfsReadOnly": True,
        "capDropAll": True,
        "noNewPrivileges": True,
        "privileged": False,
        "hostAccess": False,
    }
    claim = {
        "commandId": uid(1),
        "claimId": uid(2),
        "runId": ulid("run", 1),
        "tenantId": uid(3),
        "projectId": ulid("prj", 1),
        "nodeId": ulid("nod", 1),
        "actionDigest": "b" * 64,
        "planDigest": digest(launch),
        "policyVersion": "policy:v1",
        "profileVersion": "long-run-vector:v1",
        "recoveryEpoch": uid(4),
        "notAfter": at(20),
    }
    allocations = [
        {
            "nodeId": claim["nodeId"],
            "kind": kind,
            "lease": {
                "leaseId": ulid("lse", n),
                "tenantId": claim["tenantId"],
                "runId": claim["runId"],
                "resourceId": ulid("res", n),
                "amount": amount,
                "fencingToken": f"{claim['recoveryEpoch']}:{n}",
                "grantedAt": at(-1),
                "expiresAt": at(60),
            },
        }
        for n, kind, amount in ((1, "cpu", 500), (2, "memory", 134217728))
    ]
    return claim, launch, allocations


def raw_sign(domain, payload, k):
    raw = payload if isinstance(payload, bytes) else r.canonical(payload)
    return {
        "payload": base64.b64encode(raw).decode(),
        "signature": base64.b64encode(k.sign(domain + raw)).decode(),
    }


def body(envelope):
    return json.loads(base64.b64decode(envelope["payload"]))


def renewal(permit, sequence, issued, *, window=WINDOW, total=None, k=RENEW, domain=None, **changes):
    start = body(permit)
    limit = 2 + start["launch"]["timeoutSeconds"] + r.PREPARE_SECONDS
    total = limit if total is None else total
    payload = {name: start["claim"][name] for name in BINDING} | {
        "instanceId": start["instanceId"],
        "permitDigest": r.permit_digest(permit),
        "sequence": sequence,
        "issuedAt": at(issued),
        "notAfter": at(min(issued + window, total)),
        "totalNotAfter": at(total),
        **changes,
    }
    return {
        "keyId": r.key_id(k.public_key()),
        **raw_sign(domain or r.RENEWAL_DOMAIN, payload, k),
    }


def verified(envelope, domain, keys):
    raw = base64.b64decode(envelope["payload"])
    try:
        keys[envelope["keyId"]].verify(base64.b64decode(envelope["signature"]), domain + raw)
    except (KeyError, InvalidSignature):
        return None
    return json.loads(raw)


class Reference:
    """PID 1's judgement.  ``boot`` is CLOCK_BOOTTIME seconds, ``wall`` the Node clock."""

    def __init__(self, permit):
        self.permit, self.start = permit, body(permit)
        self.keys = {r.key_id(RENEW.public_key()): RENEW.public_key()}
        self.sequence, self.last, self.raw = 0, None, None
        self.anchors, self.stop, self.began, self.terminal = [], None, None, False

    def floor(self, boot):
        return max((i + timedelta(seconds=boot - b) for i, b in self.anchors), default=None)

    def clock(self, wall, boot):
        floor = self.floor(boot)
        return wall if floor is None else max(wall, floor)

    def expired(self, wall, boot):
        return self.last is not None and (
            boot >= self.stop or self.clock(wall, boot) >= r.timestamp(self.last["notAfter"]) - SKEW
        )

    def remaining(self, wall, boot):
        if self.last is None or self.terminal:
            return 0
        by_clock = r.timestamp(self.last["notAfter"]) - SKEW - self.clock(wall, boot)
        return max(0, round(1000 * min(self.stop - boot, by_clock.total_seconds())))

    def decide(self, envelope, wall, boot):
        # 1 terminal and expiry win over everything, including a valid higher sequence
        if self.terminal or self.expired(wall, boot):
            self.terminal = True
            return "terminal"
        # 2 trusted key and domain
        p = verified(envelope, r.RENEWAL_DOMAIN, self.keys)
        if p is None:
            return "rejected"
        # 3 exact instance
        claim, launch = self.start["claim"], self.start["launch"]
        if (
            any(p[n] != claim[n] for n in BINDING)
            or p["instanceId"] != self.start["instanceId"]
            or p["permitDigest"] != r.permit_digest(self.permit)
        ):
            return "rejected"
        # 4 sequence: retransmission only reports, it never re-arms the timer
        if p["sequence"] == self.sequence:
            return "duplicate" if envelope["payload"] == self.raw else "rejected"
        if p["sequence"] < self.sequence:
            return "stale"
        # 5 bounds
        issued, end, total = (r.timestamp(p[n]) for n in ("issuedAt", "notAfter", "totalNotAfter"))
        now = self.clock(wall, boot)
        if (
            not issued < end <= total
            or end - issued > timedelta(seconds=self.start["leaseWindowSeconds"])
            or total > r.latest_total(claim, launch)
            or (self.last and p["totalNotAfter"] != self.last["totalNotAfter"])
            or (self.last and end < r.timestamp(self.last["notAfter"]))
            or issued > now + SKEW
        ):
            return "rejected"
        # 6 late delivery
        floor = self.floor(boot)
        if (floor is not None and issued < floor - SKEW) or end - SKEW <= now:
            return "stale"
        self.anchors.append((issued, boot))
        self.sequence, self.last, self.raw = p["sequence"], p, envelope["payload"]
        self.began = boot if self.began is None else self.began
        self.stop = min(
            boot + self.start["leaseWindowSeconds"] - r.SKEW_SECONDS,
            self.began + launch["timeoutSeconds"],
        )
        return "accepted"


def build():
    claim, launch, allocations = start_payload()
    sealed = dict(instance_id=uid(5), lease_window_seconds=WINDOW, signing_key=START, now=T0)
    permit = r.seal_start(claim, launch, allocations, **sealed)
    v1 = raw_sign(
        V1_DOMAIN,
        {"claim": claim, "launch": launch, "allocations": allocations, "issuedAt": at(0)},
        START,
    )
    payload = body(permit)
    other = r.seal_start(claim, launch, allocations, **(sealed | {"instance_id": uid(6)}))
    starts = [
        ("valid", permit, True),
        ("signed-by-renewal-key", raw_sign(r.START_DOMAIN, payload, RENEW), False),
        ("signed-under-v1-domain", raw_sign(V1_DOMAIN, payload, START), False),
        ("signed-under-renewal-domain", raw_sign(r.RENEWAL_DOMAIN, payload, START), False),
        ("v1-permit", v1, False),
        ("payload-changed", permit | {"payload": other["payload"]}, False),
        ("window-over-50", raw_sign(r.START_DOMAIN, payload | {"leaseWindowSeconds": 51}, START), False),
        ("unknown-field", raw_sign(r.START_DOMAIN, payload | {"extra": 1}, START), False),
    ]
    first, second = renewal(permit, 1, 2), renewal(permit, 2, 12)
    # name, start permit, [(renewal, node wall offset, boot seconds)]
    scenarios = [
        ("renewed-with-a-gap", permit, [(first, 2, 0), (second, 12, 10), (renewal(permit, 5, 22), 22, 20)]),
        ("retransmission-does-not-rearm", permit, [(first, 2, 0), (first, 12, 10), (first, 32, 30)]),
        ("same-sequence-other-bytes", permit, [(first, 2, 0), (renewal(permit, 1, 3), 3, 1)]),
        ("lower-sequence", permit, [(first, 2, 0), (renewal(permit, 3, 12), 12, 10), (second, 13, 11)]),
        ("signed-by-start-key", permit, [(first, 2, 0), (renewal(permit, 2, 12, k=START), 12, 10)]),
        ("signed-by-unlisted-key", permit, [(first, 2, 0), (renewal(permit, 2, 12, k=RETIRED), 12, 10)]),
        ("wrong-domain", permit, [(first, 2, 0), (renewal(permit, 2, 12, domain=r.START_DOMAIN), 12, 10)]),
        ("other-instance", permit, [(first, 2, 0), (renewal(other, 2, 12), 12, 10)]),
        ("other-permit-digest", permit, [(first, 2, 0), (renewal(permit, 2, 12, permitDigest="c" * 64), 12, 10)]),
        ("other-command", permit, [(first, 2, 0), (renewal(permit, 2, 12, commandId=uid(9)), 12, 10)]),
        ("window-exceeded", permit, [(first, 2, 0), (renewal(permit, 2, 12, window=51), 12, 10)]),
        ("total-extended", permit, [(first, 2, 0), (renewal(permit, 2, 12, total=160), 12, 10)]),
        ("total-beyond-permit", permit, [(renewal(permit, 1, 2, total=171), 2, 0)]),
        ("total-at-permit-limit", permit, [(renewal(permit, 1, 2, total=170), 2, 0)]),
        ("deadline-moved-earlier", permit, [(first, 2, 0), (renewal(permit, 2, 12, window=20), 12, 10)]),
        ("higher-sequence-after-expiry", permit, [(first, 2, 0), (renewal(permit, 2, 46), 47, 45)]),
        ("wall-clock-stepped-back", permit, [(first, 2, 0), (renewal(permit, 2, 46), -554, 45)]),
        ("held-renewal-on-slow-clock", permit, [(first, 2, 0), (second, -560, 38)]),
        ("late-by-five-seconds", permit, [(first, 2, 0), (second, 17, 15)]),
        ("late-by-more-than-five", permit, [(first, 2, 0), (second, 17.001, 15.001)]),
        ("issued-in-the-future", permit, [(first, -3.001, 0)]),
        ("clock-five-seconds-slow", permit, [(first, -3, 0)]),
        ("clock-five-seconds-fast", permit, [(first, 7, 0), (second, 17, 10)]),
        ("workload-limit-caps-renewal", permit, [
            (renewal(permit, n + 1, 2 + 10 * n), 2 + 10 * n, 10 * n) for n in range(12)
        ]),
    ]
    results = []
    for name, start, steps in scenarios:
        model, rows = Reference(start), []
        for envelope, wall, boot in steps:
            clock = T0 + timedelta(seconds=wall)
            result = model.decide(envelope, clock, boot)
            rows.append(
                {
                    "wall": clock.isoformat(),
                    "bootMillis": round(boot * 1000),
                    "renewal": envelope,
                    "result": result,
                    "sequence": model.sequence,
                    "stopInMillis": model.remaining(clock, boot),
                }
            )
        results.append({"name": name, "steps": rows})
    return {
        "warning": "Public test keys. A Node must never trust them.",
        "startPublicKey": public(START),
        "renewalPublicKey": public(RENEW),
        "renewalKeyId": r.key_id(RENEW.public_key()),
        "permitDigest": r.permit_digest(permit),
        "startCases": [{"name": n, "envelope": e, "valid": ok} for n, e, ok in starts],
        "v1Permit": v1,
        "renewalScenarios": results,
    }


def text():
    return json.dumps(build(), indent=1, ensure_ascii=True) + "\n"


if __name__ == "__main__":
    if sys.argv[1:] == ["--write"]:
        TARGET.write_text(text(), encoding="utf-8", newline="\n")
    elif sys.argv[1:] != ["--check"]:
        raise SystemExit("Usage: build_long_run_vectors.py --check|--write")
    if TARGET.read_text("utf-8") != text():
        raise SystemExit("FAIL: long-running-v2.json differs from its builder")
    print("PASS: long-running-v2 vectors")
