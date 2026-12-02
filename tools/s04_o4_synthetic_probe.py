"""O4 synthetic client probe for the tenant-wide contribution registration route.

Use one instance per disposable key and tenant with an in-process test client.
Only hashes, test-clock times, status codes and counts leave the probe. The
caller supplies the disposable API clock, which must also drive the requests.
"""

from __future__ import annotations

import datetime as dt
import hashlib
import hmac
import json
import secrets

from sqlalchemy import text


PATH = "/v1/storage/contributions"
TTL = dt.timedelta(days=1)


def _digest(value):
    encoded = json.dumps(value, sort_keys=True, separators=(",", ":")).encode()
    return hashlib.sha256(encoded).hexdigest()


class ContributionProbe:
    def __init__(self, tenant_id):
        self.tenant_id = tenant_id
        self._salt = secrets.token_bytes(32)
        self._key = secrets.token_hex(32)
        self.requests = []

    def _fingerprint(self, key):
        return hmac.digest(self._salt, key.encode(), "sha256").hex()

    def post(self, client, authorization, payload, now):
        # Send all fields, including defaults, so the wire JSON is directly
        # comparable to the canonical body stored by the registration route.
        body = {"mode": "read_only", "capacityBytes": None, "availableBytes": None, **payload}
        response = client.post(
            PATH, json=body, headers={"Authorization": authorization, "Idempotency-Key": self._key}
        )
        request = response.request
        self.requests.append(
            {
                "at": now.isoformat(),
                "fingerprint": self._fingerprint(request.headers["Idempotency-Key"]),
                "requestSha256": _digest(json.loads(request.content)),
                "status": response.status_code,
                "responseSha256": _digest(response.json()),
                "idempotencyConflict": (
                    response.status_code == 409
                    and response.json().get("code") == "GRAPH-IDEMPOTENCY-CONFLICT"
                ),
            }
        )

    def ledger_snapshot(self, connection):
        """Capture the original durable response before simulating expiry."""
        rows = connection.execute(
            text(
                """
            SELECT idempotency_key, request_sha256, response_status, response_body
            FROM idempotency_records
            WHERE tenant_id = :tenant AND project_id IS NULL
              AND endpoint = :endpoint AND idempotency_key = :key
        """
            ),
            {"tenant": self.tenant_id, "endpoint": "POST " + PATH, "key": self._key},
        ).mappings()
        return [
            {
                "fingerprint": self._fingerprint(row["idempotency_key"]),
                "requestSha256": row["request_sha256"],
                "status": row["response_status"],
                "responseSha256": _digest(row["response_body"]),
            }
            for row in rows
        ]


def compare(requests, ledger):
    """Compare a single synthetic key's attempts to its in-window snapshot."""
    first = requests[0]
    start = dt.datetime.fromisoformat(first["at"])
    times = [dt.datetime.fromisoformat(row["at"]) for row in requests]
    if start.utcoffset() is None or times != sorted(times):
        raise ValueError("ordered, timezone-aware request times required")
    if any(row["fingerprint"] != first["fingerprint"] for row in requests):
        raise ValueError("mixed fingerprints in one probe")
    within = [row for row, at in zip(requests[1:], times[1:]) if at - start <= TTL]
    same = [row for row in within if row["requestSha256"] == first["requestSha256"]]
    different = [row for row in within if row["requestSha256"] != first["requestSha256"]]
    matched = (
        len(ledger) == 1
        and first["status"] == 201
        and all(
            ledger[0][field] == first[field]
            for field in ("fingerprint", "requestSha256", "status", "responseSha256")
        )
    )
    replayed = sum(
        matched
        and row["status"] == first["status"]
        and row["responseSha256"] == first["responseSha256"]
        for row in same
    )
    conflicts = sum(row["status"] == 409 and row["idempotencyConflict"] for row in different)
    return {
        "scope": "synthetic contribution registration",
        "endpoint": "POST " + PATH,
        "requests": requests,
        "inWindowLedger": ledger,
        "ledgerRows": len(ledger),
        "sameDigestRetries": len(same),
        "storedResponseReplays": replayed,
        "differentDigestRetries": len(different),
        "idempotencyConflicts": conflicts,
        "postTtlRetries": len(requests) - 1 - len(within),
        "criteriaMetInFixture": bool(
            matched and same and different and replayed == len(same) and conflicts == len(different)
        ),
    }
