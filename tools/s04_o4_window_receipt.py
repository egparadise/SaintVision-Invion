"""O4 evidence for serial requests through a disposable in-process contribution API.

Wrap the test app with ContributionWindow before sending requests. The denominator
comes from authenticated ASGI exchanges. A separate tenant-scoped read captures
the original ledger generation for each key before subsequent requests can replace
it. The receipt describes the supplied fixture clock and the half-open window.
Only schema-valid retries against the observed original, through its exact expiry,
enter the replay and conflict counts. Validation and unbacked business rejections
withhold the combined rate claim. Unexpected unbacked outcomes fail the check.
Verify a published receipt with python -m tools.s04_o4_window_receipt RECEIPT.json.
"""
from __future__ import annotations

import argparse
import datetime as dt
import hashlib
import hmac
import json
import re
import secrets
import subprocess
import threading
from pathlib import Path
from uuid import UUID

from pydantic import ValidationError
from sqlalchemy import text
from sqlalchemy.orm import Session
from starlette.datastructures import Headers

from tools.operational_evidence import LABEL_PATTERN, input_binding_sha256, write_evidence
from tools.s04_o4_synthetic_probe import PATH, TTL

ROUTE = "POST " + PATH
SCHEMA = "s04-o4-disposable-window:3"
CLIENT_REJECTION_STATUS = {"RES-0004": 404, "VAL-PATH-UNSAFE": 422}
HEX = re.compile(r"[0-9a-f]{64}")
ROOT = Path(__file__).resolve().parents[1]


def source_hash(commit):
    require(isinstance(commit, str) and re.fullmatch(r"[0-9a-f]{40}", commit))
    data = subprocess.run(["git", "show", commit + ":tools/s04_o4_window_receipt.py"],
                          cwd=ROOT, capture_output=True, check=False)
    require(data.returncode == 0)
    return hashlib.sha256(data.stdout.replace(b"\r\n", b"\n")).hexdigest()


def stamp(value):
    if not isinstance(value, dt.datetime) or value.utcoffset() is None:
        raise ValueError("an offset-aware time is required")
    return value.astimezone(dt.timezone.utc).isoformat(timespec="microseconds")


def instant(value):
    if not isinstance(value, str):
        raise ValueError("invalid UTC timestamp")
    result = dt.datetime.fromisoformat(value)
    if stamp(result) != value:
        raise ValueError("invalid UTC timestamp")
    return result


def require(condition):
    if not condition:
        raise ValueError("invalid O4 evidence")


def keys(obj, names):
    require(isinstance(obj, dict) and set(obj) == set(names.split()))


class ContributionWindow:
    """ASGI recorder for a single disposable database, verified tenant and route."""

    def __init__(self, app, *, database, tenant, start, end):
        if not re.fullmatch(r"inv_backend_test_[0-9a-f]{32}", database):
            raise ValueError("explicit disposable database required")
        if app.state.engine.url.database != database or start >= end:
            raise ValueError("fixture scope mismatch")
        if app.state.settings.idempotency_ttl_seconds != TTL.total_seconds():
            raise ValueError("fixture TTL mismatch")
        self.app = app
        self.tenant = UUID(str(tenant))
        self.start, self.end = stamp(start), stamp(end)
        if stamp(app.state.clock()) > self.start:
            raise ValueError("capture must start before the window opens")
        self.database = database
        self.salt = secrets.token_bytes(32)
        self.requests = []
        self.ledger = {}
        self.lock = threading.Lock()
        self.incomplete = False

    def _snapshot(self, key):
        from saintvision.api.deps import request_digest
        from saintvision.db.session import tenant_scope

        with Session(self.app.state.engine) as session, session.begin():
            session.execute(text("SET TRANSACTION READ ONLY"))
            if session.scalar(text("SELECT current_database()")) != self.database:
                raise ValueError("fixture scope mismatch")
            with tenant_scope(session, self.tenant):
                rows = session.execute(text("""
                    SELECT created_at, expires_at, request_sha256, response_status, response_body
                    FROM public.idempotency_records
                    WHERE tenant_id = :tenant AND project_id IS NULL
                      AND endpoint = :route AND idempotency_key = :key
                """), {"tenant": self.tenant, "route": ROUTE, "key": key})
                return [dict(created=stamp(r.created_at), expires=stamp(r.expires_at),
                             request=r.request_sha256, status=r.response_status,
                             response=request_digest(r.response_body)) for r in rows]

    async def __call__(self, scope, receive, send):
        if (scope["type"] != "http" or scope["method"] != "POST" or scope["path"] != PATH):
            return await self.app(scope, receive, send)
        from saintvision.api.deps import request_digest
        from saintvision.api.schemas import ContributionRequest

        at = stamp(self.app.state.clock())
        headers = Headers(scope=scope)
        key = headers.get("idempotency-key")
        if key is None or not self.start <= at < self.end:
            return await self.app(scope, receive, send)
        # Use the same credential verifier even when the route never resolves
        # dependencies (e.g. JSON decoding fails). Keep its request state private.
        from saintvision.api.deps import get_principal
        from saintvision.errors import AUTH_INVALID_CREDENTIAL, AUTH_MISSING_CREDENTIAL, InvError
        from starlette.requests import Request

        try:
            principal = get_principal(Request(dict(scope, app=self.app, state={})), headers.get("authorization"))
        except InvError as exc:
            if exc.code in (AUTH_INVALID_CREDENTIAL, AUTH_MISSING_CREDENTIAL):
                return await self.app(scope, receive, send)
            self.incomplete = True
            raise ValueError("O4 credential verification unavailable") from None
        except Exception:
            self.incomplete = True
            raise ValueError("O4 credential verification unavailable") from None
        if principal.tenant_id != self.tenant:
            return await self.app(scope, receive, send)
        if not self.lock.acquire(blocking=False):
            self.incomplete = True
            raise ValueError("O4 fixture requests must be serial")
        body, reply = bytearray(), bytearray()
        status = None

        async def capture_request():
            message = await receive()
            if message["type"] == "http.request":
                body.extend(message.get("body", b""))
            return message

        async def capture_response(message):
            nonlocal status
            if message["type"] == "http.response.start":
                status = message["status"]
            elif message["type"] == "http.response.body":
                reply.extend(message.get("body", b""))
            await send(message)

        try:
            await self.app(scope, capture_request, capture_response)
            fingerprint = hmac.digest(self.salt, key.encode(), "sha256").hex()
            try:
                model = ContributionRequest.model_validate_json(bytes(body))
                digest = request_digest(model.model_dump(by_alias=True, mode="json"))
            except ValidationError:
                # Malformed requests still belong in the denominator.
                digest = None
            response = json.loads(reply)
            code = response.get("code") if isinstance(response, dict) else None
            # The request-validation handler returns field locations. A JSON
            # body sent as text/plain can also be rejected before the handler.
            rejected = status == 422 and code == "VAL-SCHEMA" and isinstance(response.get("fields"), list)
            if rejected:
                digest = None
            first_observation = False
            if not self.ledger.get(fingerprint):
                try:
                    self.ledger[fingerprint] = self._snapshot(key)
                except Exception:
                    raise ValueError("O4 ledger observation unavailable") from None
                first_observation = bool(self.ledger[fingerprint])
            self.requests.append(dict(at=at, key=fingerprint, request=digest, status=status,
                                      response=request_digest(response), firstLedger=first_observation,
                                      conflict=status == 409 and code == "GRAPH-IDEMPOTENCY-CONFLICT",
                                      validationRejected=rejected,
                                      clientRejection=(code if isinstance(code, str)
                                                       and CLIENT_REJECTION_STATUS.get(code) == status else None),
                                      businessConflict=status == 409 and code == "GRAPH-INVALID-TRANSITION"))
        except BaseException:
            self.incomplete = True
            raise
        finally:
            self.lock.release()

    def receipt(self):
        from saintvision.api.deps import request_digest

        with self.lock:
            if self.incomplete or stamp(self.app.state.clock()) < self.end:
                raise ValueError("incomplete O4 fixture capture")
            sha = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=ROOT, text=True).strip()
            producer = source_hash(sha)
            require(producer == hashlib.sha256(Path(__file__).read_bytes().replace(b"\r\n", b"\n")).hexdigest())
            evidence = dict(codeSha=sha, producerSha256=producer, schema=SCHEMA, target="disposable_in_process", acceptanceClaim=False,
                            tenant=str(self.tenant), route=ROUTE, databaseSha256=request_digest(self.database),
                            start=self.start, end=self.end, requests=list(self.requests), ledger=dict(self.ledger))
            evidence["counts"], evidence["status"] = evaluate(evidence)
            evidence["inputBindingSha256"] = input_binding_sha256(evidence)
            return evidence


def evaluate(evidence):
    start, end = instant(evidence["start"]), instant(evidence["end"])
    require(start < end)
    require(isinstance(evidence["requests"], list) and isinstance(evidence["ledger"], dict))
    groups = {}
    previous = start
    for row in evidence["requests"]:
        keys(row, "at key request status response conflict firstLedger validationRejected businessConflict clientRejection")
        at = instant(row["at"])
        require(start <= previous <= at < end)
        previous = at
        for name in ("key", "response"):
            require(isinstance(row[name], str) and HEX.fullmatch(row[name]))
        require(type(row["status"]) is int and 100 <= row["status"] <= 599)
        require(type(row["conflict"]) is bool and (not row["conflict"] or row["status"] == 409))
        require(row["request"] is None or isinstance(row["request"], str) and HEX.fullmatch(row["request"]))
        for name in ("firstLedger", "validationRejected", "businessConflict"):
            require(type(row[name]) is bool)
        require(not row["validationRejected"] or row["status"] == 422 and row["request"] is None)
        require(not row["businessConflict"] or row["status"] == 409 and not row["conflict"])
        reason = row["clientRejection"]
        require(reason is None or isinstance(reason, str) and CLIENT_REJECTION_STATUS.get(reason) == row["status"]
                and not row["validationRejected"])
        groups.setdefault(row["key"], []).append(row)
    require(groups.keys() == evidence["ledger"].keys())
    counts = dict(requests=len(evidence["requests"]), keys=len(groups), ledgerRows=0, matchedOriginals=0,
                  sameDigestRetries=0, storedResponseReplays=0, differentDigestRetries=0,
                  idempotencyConflicts=0, postTtlRetries=0, preLedgerRejections=0,
                  unbackedBusinessConflicts=0, unbackedClientRejections=0, unbackedFailures=0, unmatchedOriginals=0,
                  unclassifiableRetries=0)
    for fingerprint, attempts in groups.items():
        rows = evidence["ledger"][fingerprint]
        require(isinstance(rows, list))
        counts["ledgerRows"] += len(rows)
        for rec in rows:
            keys(rec, "created expires request status response")
            require(instant(rec["created"]) <= instant(rec["expires"]))
            require(type(rec["status"]) is int and 100 <= rec["status"] <= 599)
            require(all(isinstance(rec[k], str) and HEX.fullmatch(rec[k]) for k in ("request", "response")))
        first = None
        deadline = None
        for row in attempts:
            # This count can overlap with the post-expiry count.
            if row["validationRejected"]:
                counts["preLedgerRejections"] += 1
            if row["firstLedger"]:
                require(first is None and rows)
                first = row
                deadline = instant(first["at"]) + TTL
                matched = (len(rows) == 1 and rows[0]["created"] == first["at"]
                           and instant(rows[0]["expires"]) == deadline and first["status"] == 201
                           and all(first[k] == rows[0][k] for k in ("request", "status", "response")))
                counts["matchedOriginals" if matched else "unmatchedOriginals"] += 1
            elif first is not None and instant(row["at"]) > deadline:
                counts["postTtlRetries"] += 1
            elif row["validationRejected"]:
                continue
            elif first is None and row["clientRejection"] is not None:
                counts["unbackedClientRejections"] += 1
            elif first is None:
                name = "unbackedBusinessConflicts" if row["businessConflict"] else "unbackedFailures"
                counts[name] += 1
            elif row["request"] is None:
                counts["unclassifiableRetries"] += 1
            elif row["request"] == first["request"]:
                counts["sameDigestRetries"] += 1
                counts["storedResponseReplays"] += int(matched and row["status"] == first["status"]
                                                       and row["response"] == first["response"])
            else:
                counts["differentDigestRetries"] += 1
                counts["idempotencyConflicts"] += int(matched and row["conflict"])
        require(bool(rows) == (first is not None))
    if (counts["unbackedFailures"] or counts["unmatchedOriginals"] or counts["unclassifiableRetries"]
            or counts["sameDigestRetries"] != counts["storedResponseReplays"]
            or counts["differentDigestRetries"] != counts["idempotencyConflicts"]):
        status = "FAIL"
    elif (counts["sameDigestRetries"] and counts["differentDigestRetries"]
          and not counts["unbackedClientRejections"] and not counts["preLedgerRejections"] and not counts["unbackedBusinessConflicts"]):
        status = "RECORDED_ONLY"
    else:
        status = "NOT_OBSERVED"
    return counts, status


def validate(evidence):
    keys(evidence, "codeSha producerSha256 schema target acceptanceClaim tenant route databaseSha256 start end requests ledger counts status inputBindingSha256")
    require(evidence["schema"] == SCHEMA and evidence["target"] == "disposable_in_process"
            and evidence["acceptanceClaim"] is False and evidence["route"] == ROUTE)
    require(source_hash(evidence["codeSha"]) == evidence["producerSha256"])
    require(str(UUID(evidence["tenant"])) == evidence["tenant"])
    require(isinstance(evidence["databaseSha256"], str) and HEX.fullmatch(evidence["databaseSha256"]))
    counts, status = evaluate(evidence)
    require(evidence["status"] == status and evidence["counts"] == counts
            and all(type(v) is int for v in evidence["counts"].values()))
    require(evidence["inputBindingSha256"] == input_binding_sha256(
        {k: v for k, v in evidence.items() if k != "inputBindingSha256"}))


def publish(evidence, directory, label):
    validate(evidence)
    require(LABEL_PATTERN.fullmatch(label))
    return write_evidence(evidence, directory, label, render_markdown=lambda r: "\n".join([
        "# O4 disposable contribution requests", "", f"{r['status']} \u00b7 {ROUTE}",
        f"UTC window [{r['start']}, {r['end']})", "", *[f"- {k}: {v}" for k, v in r["counts"].items()],
        "", f"Input SHA-256: {r['inputBindingSha256']}", "",
    ]))


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("receipt", type=Path)
    args = parser.parse_args(argv)
    try:
        evidence = json.loads(args.receipt.read_text(encoding="utf-8"))
        validate(evidence)
    except (ValueError, KeyError, TypeError, AttributeError, OSError, OverflowError, RecursionError):
        print("Invalid O4 receipt")
        return 2
    print(evidence["status"])
    return 1 if evidence["status"] == "FAIL" else 3


if __name__ == "__main__":
    raise SystemExit(main())
