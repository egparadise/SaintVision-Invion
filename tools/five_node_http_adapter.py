"""Approved, idempotent HTTP connector for the synthetic five-node release-load harness."""

from __future__ import annotations

from datetime import datetime, timezone
import base64
import http.client
import ipaddress
import json
from pathlib import Path
import socket
import ssl
import time
from typing import Any, Callable
from urllib import error, parse, request

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey


APPROVAL_SCHEMA = "five-node-live-load-approval:1"
GATEWAY_SCHEMA = "portal-gateway-access:1"
MAX_RESPONSE_BYTES = 1_048_576


class _NoRedirect(request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


class ConnectorError(RuntimeError):
    pass


class ApprovalError(ConnectorError):
    pass


class ApiError(ConnectorError):
    def __init__(self, status: int, code: str | None = None):
        super().__init__(f"API request failed with status {status}" + (f" and code {code}" if code else ""))
        self.status = status
        self.code = code


def _json(path: Path) -> dict[str, Any]:
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError) as error:
        raise ApprovalError("approval must be readable UTF-8 JSON") from error
    if not isinstance(value, dict):
        raise ApprovalError("approval must be an object")
    return value


def _origin(value: str, *, allow_loopback_http: bool = True) -> str:
    try:
        parsed = parse.urlsplit(value)
    except ValueError as error:
        raise ApprovalError("invalid endpoint origin") from error
    if parsed.scheme not in {"http", "https"} or not parsed.hostname:
        raise ApprovalError("endpoint must be HTTP(S)")
    if parsed.username or parsed.password or parsed.query or parsed.fragment:
        raise ApprovalError("endpoint credentials, query and fragment are forbidden")
    if parsed.path not in {"", "/"}:
        raise ApprovalError("endpoint must not contain a path")
    if parsed.scheme == "http":
        try:
            loopback = ipaddress.ip_address(parsed.hostname).is_loopback
        except ValueError:
            loopback = parsed.hostname == "localhost"
        if not allow_loopback_http or not loopback:
            raise ApprovalError("plain HTTP is limited to approved loopback endpoints")
    try:
        port = parsed.port or (443 if parsed.scheme == "https" else 80)
    except ValueError as error:
        raise ApprovalError("invalid endpoint port") from error
    return f"{parsed.scheme}://{parsed.hostname}:{port}"


def _time(value: Any) -> datetime:
    if not isinstance(value, str):
        raise ApprovalError("timestamp is required")
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError as error:
        raise ApprovalError("invalid timestamp") from error
    if parsed.tzinfo is None:
        raise ApprovalError("timestamp timezone is required")
    return parsed.astimezone(timezone.utc)


def validate_gateway_record(value: dict[str, Any]) -> dict[str, Any]:
    required = {"schema", "endedAtEpoch", "requestSeconds", "requestId", "traceId", "traceOrigin",
                "upstreamTraceId", "method", "path", "status", "upstreamStatus", "upstreamSeconds", "completion"}
    if not isinstance(value, dict) or set(value) != required or value.get("schema") != GATEWAY_SCHEMA:
        raise ConnectorError("gateway access record shape differs")
    if any(not isinstance(item, str) for item in value.values()):
        raise ConnectorError("gateway access record values must be strings")
    return value


class TokenSource:
    def __init__(self, provider: Callable[[], str | dict[str, Any]]):
        self.provider = provider
        self.token: str | None = None
        self.expires_at: datetime | None = None
        self.refreshes = 0

    def current(self, *, refresh: bool = False) -> str:
        now = datetime.now(timezone.utc)
        expired = self.expires_at is not None and now >= self.expires_at
        if refresh or self.token is None or expired:
            value = self.provider()
            if isinstance(value, str):
                token, expiry = value, None
            elif isinstance(value, dict):
                token = value.get("accessToken")
                expiry = _time(value["expiresAt"]) if value.get("expiresAt") is not None else None
            else:
                raise ConnectorError("token provider returned an invalid value")
            if not isinstance(token, str) or not token.strip() or any(ord(char) < 33 for char in token):
                raise ConnectorError("token provider returned an invalid token")
            self.token, self.expires_at = token, expiry
            if self.token is not None and refresh:
                self.refreshes += 1
        return self.token


class ApprovedHttpAdapter:
    def __init__(self, *, base_url: str, project_id: str, tenant_id: str, source_sha: str,
                 approval_path: Path, approval_public_key: Path,
                 token_provider: Callable[[], str | dict[str, Any]],
                 timeout: float = 5.0, retry_delay: float = 0.05,
                 clock: Callable[[], datetime] | None = None, cleanup_only: bool = False):
        self.cleanup_only = cleanup_only
        self.base_url = _origin(base_url)
        self.project_id = project_id
        self.tenant_id = tenant_id
        self.source_sha = source_sha
        self.timeout = timeout
        self.retry_delay = retry_delay
        self.clock = clock or (lambda: datetime.now(timezone.utc))
        self.tokens = TokenSource(token_provider)
        self.approval = self._approval(approval_path, approval_public_key)
        self.expires_at = _time(self.approval["expiresAt"])
        self.stats = {"attempts": 0, "failures": 0, "lostResponses": 0, "retries": 0,
                      "tokenRefreshes": 0, "requestsByOperation": {}, "approvalExpiryBlocks": 0,
                      "approvalExpiryBlockedOperations": [], "postExpiryRecoveryOperations": []}
        self.run_keys: dict[str, str] = {}
        self.receipts: list[dict[str, Any]] = []
        self.open_request = None

    def _approval(self, path: Path, public_key_path: Path) -> dict[str, Any]:
        document = _json(Path(path))
        try:
            if set(document) != {"schemaVersion", "payload", "signature"}:
                raise ApprovalError("signed approval envelope is required")
            if document["schemaVersion"] != APPROVAL_SCHEMA:
                raise ApprovalError("synthetic execution approval is required")
            value = document["payload"]
            if not isinstance(value, dict):
                raise ApprovalError("approval payload must be an object")
            required = {"dataClass", "sourceSha", "projectId", "tenantId", "approvedBy",
                        "approvedAt", "expiresAt", "allowedBaseUrls"}
            if set(value) != required:
                raise ApprovalError("approval payload scope differs")
            signature = base64.b64decode(document["signature"], validate=True)
            raw = Path(public_key_path).read_bytes()
            if len(raw) == 32:
                public_key = Ed25519PublicKey.from_public_bytes(raw)
            else:
                public_key = serialization.load_pem_public_key(raw)
                if not isinstance(public_key, Ed25519PublicKey):
                    raise ApprovalError("approval public key must be Ed25519")
            public_key.verify(signature, json.dumps(
                value, ensure_ascii=False, sort_keys=True, separators=(",", ":"),
            ).encode("utf-8"))
        except (OSError, ValueError, TypeError, InvalidSignature) as error:
            raise ApprovalError("approval signature or document is invalid") from error
        if value.get("dataClass") != "synthetic":
            raise ApprovalError("synthetic execution approval is required")
        if value.get("sourceSha") != self.source_sha or value.get("projectId") != self.project_id:
            raise ApprovalError("approval source or project differs")
        approved_by = value.get("approvedBy")
        if value.get("tenantId") != self.tenant_id or not isinstance(approved_by, str) or not approved_by.strip():
            raise ApprovalError("approval tenant or owner differs")
        now = self.clock()
        start, end = _time(value.get("approvedAt")), _time(value.get("expiresAt"))
        if not (start <= now and start < end and (self.cleanup_only or now < end)):
            raise ApprovalError("approval is expired or not yet valid")
        allowed = value.get("allowedBaseUrls")
        if not isinstance(allowed, list) or not allowed:
            raise ApprovalError("approved endpoint allowlist is required")
        origins = {_origin(item) for item in allowed}
        if self.base_url not in origins:
            raise ApprovalError("endpoint is not in the approval allowlist")
        return value

    def _approval_for_operation(self, operation: str) -> None:
        if self.cleanup_only and operation not in {"session", "run", "cancel"}:
            raise ApprovalError("cleanup only")
        if self.clock() < self.expires_at:
            return
        if operation not in {"create_run", "prepare_model_retry", "prepare_model_run", "screen_create", "screen_prepare"}:
            self.stats["postExpiryRecoveryOperations"].append(operation)
            return
        self.stats["approvalExpiryBlocks"] += 1
        self.stats["approvalExpiryBlockedOperations"].append(operation)
        raise ApprovalError("approval expired; new load is blocked while cancel and recovery reads remain available")

    def _count(self, operation: str) -> None:
        self.stats["requestsByOperation"].setdefault(operation, 0)
        self.stats["requestsByOperation"][operation] += 1

    def _validate_common_response(self, value: dict[str, Any], operation: str, path: str) -> None:
        if operation == "result":
            run_id = path.split("/runs/", 1)[1].split("/", 1)[0]
            self._run_response(value, "result", run_id)
            if type(value.get("attemptCount")) is not int or value["attemptCount"] < 0:
                raise ConnectorError("result attemptCount differs")
            if any(type(value.get(key)) is not bool
                   for key in ("sealed", "executionConfirmed", "resourceReleasePending")):
                raise ConnectorError("result flags differ")
            evidence = value.get("evidence")
            if evidence is not None and (
                not isinstance(evidence, dict)
                or not isinstance(evidence.get("evidenceId"), str) or not evidence["evidenceId"].strip()
            ):
                raise ConnectorError("result evidence differs")
        elif operation == "logs" and type(value.get("redacted")) is not bool:
            raise ConnectorError("logs response differs")
        elif operation == "artifacts":
            count = value.get("count")
            artifacts = value.get("artifacts")
            if type(count) is not int or count < 0 or not isinstance(artifacts, list) or len(artifacts) != count:
                raise ConnectorError("artifacts response differs")
            if any(not isinstance(artifact, dict) for artifact in artifacts):
                raise ConnectorError("artifact entry differs")
        elif operation == "nodes":
            if not isinstance(value.get("items"), list) or not isinstance(value.get("observedAt"), str):
                raise ConnectorError("nodes response differs")
            for node in value["items"]:
                if not isinstance(node, dict) or not isinstance(node.get("nodeId"), str) or not node["nodeId"].strip():
                    raise ConnectorError("node entry differs")

    def _request(self, method: str, path: str, operation: str, *, body: dict[str, Any] | None = None,
                 idempotency_key: str | None = None) -> Any:
        if not path.startswith("/v1/") or ".." in path or "//" in path:
            raise ConnectorError("invalid API path")
        if method == "POST" and (not isinstance(idempotency_key, str) or not idempotency_key.strip()):
            raise ConnectorError("every POST requires a stable Idempotency-Key")
        payload = None if body is None else json.dumps(body, separators=(",", ":")).encode()
        max_attempts = 1 if operation in {"prepare_model_run", "screen_create", "screen_prepare"} else 3
        refreshed = False
        for attempt in range(max_attempts):
            self._approval_for_operation(operation)
            self.stats["attempts"] += 1
            self._count(operation)
            token = self.tokens.current()
            headers = {"Accept": "application/json", "Authorization": "Bearer " + token}
            if payload is not None:
                headers["Content-Type"] = "application/json"
            if idempotency_key is not None:
                headers["Idempotency-Key"] = idempotency_key
            req = request.Request(self.base_url + path, data=payload, headers=headers, method=method)
            try:
                with (self.open_request or request.urlopen)(req, timeout=self.timeout) as response:
                    raw = response.read(MAX_RESPONSE_BYTES + 1)
                    if len(raw) > MAX_RESPONSE_BYTES:
                        raise ConnectorError("API response exceeds bounds")
                    if not raw:
                        raise ConnectorError("API response body was empty")
                    try:
                        result = json.loads(raw)
                    except (UnicodeError, json.JSONDecodeError) as exc:
                        raise ConnectorError("API response was not valid JSON") from exc
                    if not isinstance(result, dict):
                        raise ConnectorError("API response must be a JSON object")
                    self._validate_common_response(result, operation, path)
                    self.receipts.append({"operation": operation, "method": method, "path": path,
                                          "status": response.status,
                                          "traceparent": response.headers.get("traceparent")})
                    return result
            except error.HTTPError as exc:
                if exc.code == 401 and not refreshed and attempt + 1 < max_attempts:
                    refreshed = True
                    self.tokens.current(refresh=True)
                    self.stats["tokenRefreshes"] += 1
                    self.stats["retries"] += 1
                    continue
                self.stats["failures"] += 1
                if exc.code in {502, 503, 504} and attempt + 1 < max_attempts:
                    self.stats["retries"] += 1
                    time.sleep(self.retry_delay)
                    continue
                try:
                    detail = json.loads(exc.read(MAX_RESPONSE_BYTES))
                    code = detail.get("code") if isinstance(detail, dict) else None
                except Exception:
                    code = None
                raise ApiError(exc.code, code) from None
            except (error.URLError, TimeoutError, socket.timeout, http.client.HTTPException,
                    ConnectionError, ssl.SSLError) as exc:
                self.stats["failures"] += 1
                self.stats["lostResponses"] += 1
                if attempt + 1 >= max_attempts:
                    raise ConnectorError("API response was lost; retry only with the same idempotency key") from exc
                self.stats["retries"] += 1
                time.sleep(self.retry_delay)
        raise ConnectorError("API request exhausted its bounded retries")

    @staticmethod
    def _run_response(value: dict[str, Any], operation: str, expected_run_id: str | None = None) -> None:
        run_id = value.get("runId")
        if not isinstance(run_id, str) or not run_id.strip() or (expected_run_id is not None and run_id != expected_run_id):
            raise ConnectorError(f"{operation} response runId differs")
        if not isinstance(value.get("state"), str) or not value["state"].strip():
            raise ConnectorError(f"{operation} response state differs")
        if type(value.get("version")) is not int or value["version"] < 1:
            raise ConnectorError(f"{operation} response version differs")

    def create_run(self, *, idempotency_key: str) -> dict[str, Any]:
        result = self._request("POST", f"/v1/projects/{self.project_id}/runs", "create_run",
                               body={}, idempotency_key=idempotency_key)
        self._run_response(result, "create Run")
        self.run_keys[result["runId"]] = idempotency_key
        return result

    def disable_redirects(self):
        self.open_request = request.build_opener(_NoRedirect()).open

    def session(self):
        return self._request("GET", "/v1/session", "session")

    def screen_create(self, key):
        return self._request("POST", f"/v1/projects/{self.project_id}/runs",
                             "screen_create", body={}, idempotency_key=key)

    def screen_prepare(self, rid, body, key):
        return self._request("POST", f"/v1/projects/{self.project_id}/runs/{rid}/start/prepare",
                             "screen_prepare", body=body, idempotency_key=key)

    def prepare_model_run(self, payload: dict[str, Any], *, idempotency_key: str) -> dict[str, Any]:
        return self._request("POST", f"/v1/projects/{self.project_id}/model-runs/prepare",
                             "prepare_model_run", body=payload, idempotency_key=idempotency_key)

    def resource_usage(self, node_id: str) -> dict[str, Any]:
        return self._request("GET", f"/v1/projects/{self.project_id}/nodes/{node_id}/resource-usage",
                             "resource_usage")

    def prepare_model_retry(self, parent_run_id: str, payload: dict[str, Any], *,
                            idempotency_key: str) -> dict[str, Any]:
        path = f"/v1/projects/{self.project_id}/runs/{parent_run_id}/model-retries"
        result = self._request("POST", path, "prepare_model_retry", body=payload,
                               idempotency_key=idempotency_key)
        run = result.get("run")
        placement = result.get("placement")
        if not isinstance(run, dict) or not isinstance(placement, dict):
            raise ConnectorError("model retry response differs")
        self._run_response(run, "model retry")
        if any(not isinstance(placement.get(key), str) or not placement[key].strip()
               for key in ("nodeId", "snapshotId")):
            raise ConnectorError("model retry placement differs")
        return result

    def cancel(self, run_id: str, expected_version: int, *, idempotency_key: str) -> dict[str, Any]:
        path = f"/v1/projects/{self.project_id}/runs/{run_id}/cancel"
        result = self._request("POST", path, "cancel", body={"expectedVersion": expected_version},
                               idempotency_key=idempotency_key)
        self._run_response(result, "cancel", run_id)
        if result.get("state") != "cancelled" or type(result.get("resourceReleasePending")) is not bool:
            raise ConnectorError("cancel response differs")
        return result

    def run(self, run_id: str) -> dict[str, Any]:
        result = self._request("GET", f"/v1/projects/{self.project_id}/runs/{run_id}", "run")
        self._run_response(result, "run", run_id)
        return result

    def attempts(self, run_id: str) -> dict[str, Any]:
        result = self._request("GET", f"/v1/projects/{self.project_id}/runs/{run_id}/attempts", "attempts")
        count = result.get("count")
        attempts = result.get("attempts")
        if type(count) is not int or count < 0 or not isinstance(attempts, list) or len(attempts) != count:
            raise ConnectorError("attempts response differs")
        for attempt in attempts:
            if not isinstance(attempt, dict):
                raise ConnectorError("attempt entry differs")
            for key in ("nodeId", "evidenceId"):
                if key in attempt and attempt[key] is not None and (
                    not isinstance(attempt[key], str) or not attempt[key].strip()
                ):
                    raise ConnectorError("attempt identifier differs")
        return result

    def result(self, run_id: str) -> dict[str, Any]:
        return self._request("GET", f"/v1/projects/{self.project_id}/runs/{run_id}/result", "result")

    def logs(self, run_id: str) -> dict[str, Any]:
        return self._request("GET", f"/v1/projects/{self.project_id}/runs/{run_id}/logs", "logs")

    def artifacts(self, run_id: str) -> dict[str, Any]:
        return self._request("GET", f"/v1/projects/{self.project_id}/runs/{run_id}/artifacts", "artifacts")

    def nodes(self) -> dict[str, Any]:
        return self._request("GET", f"/v1/projects/{self.project_id}/nodes", "nodes")
