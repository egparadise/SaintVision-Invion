"""Read-only external monotonic observer (``external-monotonic-v1``) for the AC-11 long-soak window.

The observer runs by default on a host outside the measured population and outside the Control Plane
failure domain (ADR-100, ``S11_AC11_composite_long_soak_설계.md`` §2.1). An explicit
``--allow-self-target ALIAS`` option permits exactly one own-host target for the owner-approved PC5
exception; every other externality check remains closed. Self-observed headers, summaries and
receipts identify the target and state that the observation is not independent external evidence.
On a fixed monotonic cadence it records one sample: a monotonic offset, the UTC wall time, for
each registered target one TCP connect-and-close, and one read-only heartbeat reading per target
from an injected heartbeat reader. It opens no session to a target, sends no bytes to a target,
and injects no fault. On the first sample at or after each progress boundary it also resolves the
service name (DNS) and completes one verified TLS handshake with the service endpoint, then
closes without sending application data.

Every progress boundary (600 s, preregistered) produces a ten-minute record: the exact samples
byte prefix, whether it was written on time (within ``onTimeGraceSeconds`` after the boundary),
the DNS and TLS results, and for each of the five fixed targets the latest authenticated
heartbeat, its age, the longest age observed in the interval, and a verdict. The thresholds are
fixed in the samples header before the first sample and the verifier refuses any other value.
``verify-progress`` recomputes every record from the original samples and reports record
integrity and service health separately; the final verdict needs both.

The heartbeat reader is a seam. ``run --heartbeat-reader FILE`` configures the read-only API reader
(``api-service-account``): one confidential IdP client whose service account may only list one
project's nodes; the API answers ``heartbeatAuthenticated`` (a heartbeat accepted over the node's
current mTLS channel, never a registration default) and the database clock of the same query. The
client secret is read from an owner-only file outside the repository and the access token is kept
in memory only; neither reaches a sample, record or console line. Without a configured reader the
CLI records every heartbeat as ``UNVERIFIED`` and no final verdict can pass.

Coverage is the observer's own continuity over the window: an interval between consecutive samples
counts as covered only when it is at most ``maxGapSeconds``; a longer interval is a
``TELEMETRY_GAP`` and contributes nothing (gaps are never filled). Target reachability is reported
per alias, separately from coverage.

Inputs with host names, addresses and ports live only in the private targets file. Every written
artefact names targets by alias only. ``summarize`` revalidates the persisted header and every
typed sample against the preregistration and ADR-100 and recomputes the public summary, so a
reviewer can verify a summary without trusting the run that wrote it.

Publication: a receipt is emitted only for a *publishable* window, i.e. a complete window whose
header carries exactly the preregistered values (24 h, 10 s cadence, 60 s max gap, 3 s timeout)
and whose monotonic and UTC lengths both reach 24 h. Everything else is a diagnostic without a
receipt.

Exit codes of ``run`` and ``summarize``: 0 publishable, coverage >= 990000 ppm, every ten-minute
record on time and every interval HEALTHY; 1 publishable but coverage or service health fails;
2 refused input (invalid plan, samples or progress log; nothing is written); 3 incomplete,
early-ended, interrupted window or a missing/late ten-minute record; 4 complete but not
publishable (a short or non-preregistered dry run). ``verify-progress`` adds 5: still running,
verified so far, not final.
"""

from __future__ import annotations

import argparse
import base64
import bisect
import copy
import hashlib
import ipaddress
import json
import os
import re
import socket
import ssl
import stat
import sys
import time
from concurrent.futures import Future, ThreadPoolExecutor
from concurrent.futures import TimeoutError as FutureTimeout
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable, Iterable, Mapping, Protocol
from urllib import error as urlerror
from urllib import parse as urlparse
from urllib import request as urlrequest

SCHEMA_VERSION = "external-monotonic-observer:4"
KIND = "external-monotonic-v1"
COVERAGE_THRESHOLD_PPM = 990_000  # registry criterion externalObserverCoveragePpm >= 990000
MAX_CADENCE_SECONDS = 60  # design §2.1: cadence at most 60 s
QUALIFYING_WINDOW_SECONDS = 86_400  # importer: finishedAt - startedAt >= 24 h
# Values fixed by docs/vault/40_Operations/AC-11_external_observer_사전등록.md §2.
PREREGISTERED = {
    "durationSeconds": 86_400,
    "cadenceSeconds": 10,
    "maxGapSeconds": 60,
    "connectTimeoutSeconds": 3.0,
}
DEFAULT_CADENCE_SECONDS = PREREGISTERED["cadenceSeconds"]
DEFAULT_MAX_GAP_SECONDS = PREREGISTERED["maxGapSeconds"]
DEFAULT_CONNECT_TIMEOUT_SECONDS = PREREGISTERED["connectTimeoutSeconds"]
DEFAULT_DURATION_SECONDS = PREREGISTERED["durationSeconds"]
# A backward wall-clock step can leave UTC elapsed short of 24 h when monotonic elapsed reaches it.
# A qualifying window keeps sampling until UTC elapsed also reaches 24 h, at most this much longer.
UTC_EXTENSION_LIMIT_SECONDS = 3_600
REGISTERED_NODE_COUNT = 5  # ADR-100: registered 5, CP-independent 4, CP-colocated 1
_ALIAS = re.compile(r"^[A-Za-z][A-Za-z0-9._-]{0,31}$")
_REVISION = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:-]{0,127}$")
_HOSTNAME = re.compile(
    r"^[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?(?:\.[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?)*\.?$"
)
_ERROR = re.compile(r"^[A-Za-z][A-Za-z0-9_]{0,63}$")
_NS = 1_000_000_000
_HEADER_KEYS = frozenset(
    {
        "schemaVersion",
        "kind",
        "inventoryRevision",
        "observerHostAlias",
        "cadenceSeconds",
        "maxGapSeconds",
        "durationSeconds",
        "connectTimeoutSeconds",
        "targets",
        "startedAt",
        "nonDisruptive",
        "faultInjection",
        "selfObserved",
        "selfObservedTargetAlias",
        "independentExternalObservation",
        "progressPolicy",
        "heartbeatReader",
        "serviceAlias",
    }
)
_HEADER_TARGET_KEYS = frozenset({"alias", "measurementEligible", "coLocatedWithControlPlane"})
_SAMPLE_KEYS = frozenset(
    {"seq", "monoOffsetNs", "utc", "wallMinusMonoNs", "probes", "heartbeats", "service"}
)
_HEARTBEAT_KEYS = frozenset({"heartbeatAt", "sourceNow", "authenticated", "error"})
_END_KEYS = frozenset({"monoOffsetNs", "utc"})
_READER_KIND = re.compile(r"^[a-z][a-z0-9-]{0,63}$")
PROGRESS_SCHEMA_VERSION = "external-monotonic-progress:4"
PROGRESS_INTERVAL_SECONDS = 600  # preregistered ten-minute record interval
PROGRESS_INTERVAL_NS = PROGRESS_INTERVAL_SECONDS * _NS
# Fixed before the first sample and written into the header; _validate_header refuses any other
# value, so neither the running observer nor the verifier can change them after the fact.
PROGRESS_POLICY = {
    "onTimeGraceSeconds": 60,
    "heartbeatFreshSeconds": 15,
    "heartbeatDepartureSeconds": 60,
    "heartbeatSourceClockBoundSeconds": 5,
    "failureRunSeconds": 60,
    "intervalAbnormalSampleLimit": 3,
    "windowAbnormalSamplePpmLimit": 10_000,
    "basis": {
        "onTimeGraceSeconds": "owner decision 2026-12-30 (task_f38c085decda); "
        "docs/vault/40_Operations/AC-11_external_observer_사전등록.md §7",
        "heartbeatFreshSeconds": "docs/vault/30_Development/Codex ToolGateway 실행 허가와 Sandbox "
        "계약.md (heartbeat 15초 이내·미래 아님); tools/five_node_lab_preflight.py "
        "FIVE_NODE_FRESHNESS_SECONDS",
        "heartbeatDepartureSeconds": "AC-07 노드 Heartbeat 이탈 감지 ≤ 60s; "
        "services/control-plane/src/inv/observation.py offline 전이 (60 seconds)",
        "heartbeatSourceClockBoundSeconds": "docs/vault/30_Development/Codex ToolGateway 실행 "
        "허가와 Sandbox 계약.md (clock skew ±5초); observation.py admission bounds (5 s)",
        "failureRunSeconds": "owner decision 2026-12-30 (task_cea019801afb, review of c1bbafa9): "
        "a run of abnormal samples of one device (TCP failure, unverified, stale or future "
        "heartbeat, in any mix) lasting 60 s or more fails its interval; the registry holds no "
        "stricter per-node reachability criterion",
        "intervalAbnormalSampleLimit": "owner decision 2026-12-30 (review of c1bbafa9): more than "
        "3 abnormal samples of one device in one ten-minute interval fail the interval",
        "windowAbnormalSamplePpmLimit": "owner decision 2026-12-30 (review of c1bbafa9): more than "
        "1 % abnormal samples of one device over the window fail the final verdict; equal to the "
        "registry criterion externalObserverCoveragePpm >= 990000, no stricter availability "
        "criterion is registered",
    },
}
_PROGRESS_KEYS = frozenset(
    {
        "schemaVersion",
        "kind",
        "inventoryRevision",
        "observerHostAlias",
        "selfObserved",
        "selfObservedTargetAlias",
        "independentExternalObservation",
        "limitations",
        "intervalEndMonoOffsetNs",
        "monoOffsetNs",
        "writtenMonoOffsetNs",
        "writtenUtc",
        "sampleUtc",
        "timing",
        "bytes",
        "sha256",
        "sampleCount",
        "interval",
    }
)
SERVICE_HEALTHY = "HEALTHY"
SERVICE_UNHEALTHY = "UNHEALTHY"
SERVICE_UNVERIFIED = "UNVERIFIED"


class ObserverInputError(ValueError):
    """The observer refuses to start or to summarize."""


@dataclass(frozen=True)
class Target:
    alias: str
    host: str
    port: int
    eligible: bool
    colocated: bool


@dataclass(frozen=True)
class ServiceEndpoint:
    """The service name checked by DNS and TLS at every progress boundary (private file only)."""

    alias: str
    host: str
    port: int
    ca_file: str | None = None


@dataclass(frozen=True)
class Plan:
    inventory_revision: str
    observer_alias: str
    targets: tuple[Target, ...]
    cadence_seconds: int = DEFAULT_CADENCE_SECONDS
    max_gap_seconds: int = DEFAULT_MAX_GAP_SECONDS
    connect_timeout: float = DEFAULT_CONNECT_TIMEOUT_SECONDS
    duration_seconds: int = DEFAULT_DURATION_SECONDS
    self_observed_target: str | None = None
    service: ServiceEndpoint | None = None
    progress_interval_seconds: int = PROGRESS_INTERVAL_SECONDS


@dataclass(frozen=True)
class HeartbeatReading:
    """One read-only heartbeat observation for one target alias.

    ``authenticated`` may be True only when the source proves that ``heartbeat_at`` was written by
    an authenticated (mTLS, nonce-challenged) heartbeat, never by a registration default.
    ``source_now`` is the source's own clock at read time, so age does not depend on the skew
    between the observer and the source. Both timestamps are UTC ISO strings ending in ``Z``.
    """

    heartbeat_at: str | None
    source_now: str | None
    authenticated: bool
    error: str | None = None


class HeartbeatReader(Protocol):
    kind: str

    def read(self, aliases: tuple[str, ...]) -> Mapping[str, HeartbeatReading]: ...


class UnconfiguredHeartbeatReader:
    """The only reader the CLI has: no authenticated read path exists in this repository yet."""

    kind = "unconfigured"

    def read(self, aliases: tuple[str, ...]) -> Mapping[str, HeartbeatReading]:
        return {
            alias: HeartbeatReading(None, None, False, "reader_unconfigured") for alias in aliases
        }


# --- the read-only API reader (option B) ----------------------------------------------------
#
# One confidential IdP client with a service account mints a short client-credentials token; the
# control plane accepts it for exactly one read, GET /v1/projects/{project}/nodes, and answers
# with each node's ``heartbeatAuthenticated`` and the database clock of the same statement. The
# client secret lives only in an operator file outside the repository with owner-only access; it
# is read when a token is requested and not kept. The token lives only in this object's memory.
# Neither is ever written to samples, records, stdout or stderr: every failure is a fixed code.

READER_KIND = "api-service-account"
_REPO_ROOT = Path(__file__).resolve().parents[1]
_READER_KEYS = frozenset(
    {"tokenUrl", "apiBaseUrl", "projectId", "clientId", "clientSecretFile", "caFile", "nodes"}
)
_PROJECT_ID = re.compile(r"^prj_[0-9A-HJKMNP-TV-Z]{26}$")
_NODE_ID = re.compile(r"^nod_[0-9A-HJKMNP-TV-Z]{26}$")
_CLIENT_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")
_SECRET = re.compile(r"^[\x21-\x7e]{16,512}$")
_TOKEN_MARGIN_SECONDS = 30
Transport = Callable[[str, str, Mapping[str, str], "bytes | None", float], "tuple[int, bytes]"]


@dataclass(frozen=True)
class ReaderConfig:
    token_url: str
    api_base_url: str
    project_id: str
    client_id: str
    client_secret_file: Path
    ca_file: str | None
    nodes: tuple[tuple[str, str], ...]  # (alias, nodeId)

    def __repr__(self) -> str:  # never echo hosts or paths
        return f"ReaderConfig(nodes={len(self.nodes)})"


def _https_url(value: Any, what: str) -> str:
    if not isinstance(value, str) or len(value) > 2048:
        raise ObserverInputError(f"{what} must be an https URL")
    parts = urlparse.urlsplit(value)
    if (
        parts.scheme != "https"
        or not parts.hostname
        or parts.username is not None
        or parts.password is not None
        or parts.query
        or parts.fragment
    ):
        raise ObserverInputError(f"{what} must be an https URL without credentials or query")
    return value.rstrip("/")


def _inside(path: Path, root: Path) -> bool:
    try:
        path.relative_to(root)
    except ValueError:
        return False
    return True


def check_secret_file(path: Path, *, repo_root: Path = _REPO_ROOT) -> Path:
    """The client secret file: outside the repository, a regular file, owner-only.

    POSIX: no group/other permission bits and owned by this user. Windows has no POSIX mode, so
    the file must sit under this user's profile directory, whose default ACL admits only the
    user, SYSTEM and administrators. Errors never echo the path.
    """

    if not isinstance(path, Path) or not path.is_absolute():
        raise ObserverInputError("clientSecretFile must be an absolute path")
    try:
        info = path.lstat()
        resolved = path.resolve(strict=True)
    except OSError:
        raise ObserverInputError("clientSecretFile is not readable") from None
    if _inside(resolved, repo_root.resolve()) or _inside(path, repo_root):
        raise ObserverInputError("clientSecretFile must live outside the repository")
    if stat.S_ISLNK(info.st_mode) or not stat.S_ISREG(info.st_mode):
        raise ObserverInputError("clientSecretFile must be a regular file, not a link")
    if not 16 <= info.st_size <= 4096:
        raise ObserverInputError("clientSecretFile has an implausible size")
    if os.name == "nt":
        _windows_profile_only(resolved, Path.home().resolve())
    else:
        _posix_owner_only(info.st_mode, info.st_uid, os.getuid())
    return path


def _windows_profile_only(resolved: Path, home: Path) -> None:
    if not _inside(resolved, home):
        raise ObserverInputError("clientSecretFile must be under this user's profile")


def _posix_owner_only(mode: int, owner: int, me: int) -> None:
    if mode & 0o077:
        raise ObserverInputError("clientSecretFile must be readable by its owner only")
    if owner != me:
        raise ObserverInputError("clientSecretFile must be owned by this user")


def load_reader_config(
    payload: Any, aliases: Iterable[str], *, repo_root: Path = _REPO_ROOT
) -> ReaderConfig:
    """Validate the private reader file. Nothing in it is ever copied to an artefact."""

    if not isinstance(payload, dict) or set(payload) != _READER_KEYS:
        raise ObserverInputError(
            "reader file needs exactly tokenUrl, apiBaseUrl, projectId, clientId, "
            "clientSecretFile, caFile and nodes"
        )
    project_id, client_id = payload["projectId"], payload["clientId"]
    if not isinstance(project_id, str) or not _PROJECT_ID.fullmatch(project_id):
        raise ObserverInputError("reader projectId is malformed")
    if not isinstance(client_id, str) or not _CLIENT_ID.fullmatch(client_id):
        raise ObserverInputError("reader clientId is malformed")
    ca_file = payload["caFile"]
    if ca_file is not None and (not isinstance(ca_file, str) or not ca_file):
        raise ObserverInputError("reader caFile must be a path or null")
    nodes = payload["nodes"]
    expected = sorted(aliases)
    if not isinstance(nodes, dict) or sorted(nodes) != expected:
        raise ObserverInputError("reader nodes must map exactly the registered target aliases")
    if any(not isinstance(v, str) or not _NODE_ID.fullmatch(v) for v in nodes.values()) or len(
        set(nodes.values())
    ) != len(nodes):
        raise ObserverInputError("reader nodes must map each alias to a distinct nodeId")
    secret = payload["clientSecretFile"]
    if not isinstance(secret, str):
        raise ObserverInputError("clientSecretFile must be a path")
    return ReaderConfig(
        _https_url(payload["tokenUrl"], "tokenUrl"),
        _https_url(payload["apiBaseUrl"], "apiBaseUrl"),
        project_id,
        client_id,
        check_secret_file(Path(secret), repo_root=repo_root),
        ca_file,
        tuple(sorted(nodes.items())),
    )


class _NoRedirect(urlrequest.HTTPRedirectHandler):
    """A redirect would carry the bearer token or client secret to another URL; refuse it."""

    def redirect_request(self, *args: Any, **kwargs: Any) -> None:
        return None


def https_transport(ca_file: str | None) -> Transport:
    """urllib with certificate and host-name verification, no proxies and no redirects."""

    context = ssl.create_default_context(cafile=ca_file)
    opener = urlrequest.build_opener(
        urlrequest.ProxyHandler({}), urlrequest.HTTPSHandler(context=context), _NoRedirect()
    )

    def send(
        method: str, url: str, headers: Mapping[str, str], body: bytes | None, timeout: float
    ) -> tuple[int, bytes]:
        request = urlrequest.Request(url, data=body, headers=dict(headers), method=method)
        try:
            with opener.open(request, timeout=timeout) as response:
                return response.status, response.read(1_048_577)
        except urlerror.HTTPError as answered:
            code = answered.code
            answered.close()
            return code, b""  # an error body is never parsed or surfaced

    return send


def _utc_z(value: Any) -> str | None:
    """An ISO timestamp with an offset, as the observer's canonical UTC ``...Z`` string."""

    if not isinstance(value, str) or len(value) > 64:
        return None
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.tzinfo is None:
        return None
    return _utc_dt(parsed.astimezone(timezone.utc))


class ApiHeartbeatReader:
    """Read-only heartbeat reader over the control plane's project node list.

    ``authenticated`` is True only where the API says ``heartbeatAuthenticated`` -- a heartbeat
    accepted over the node's current mTLS channel, never a registration default -- and
    ``source_now`` is the database clock of the same statement.
    """

    kind = READER_KIND

    def __init__(
        self,
        config: ReaderConfig,
        *,
        transport: Transport | None = None,
        monotonic: Callable[[], float] = time.monotonic,
        budget: float = 2.5,
    ) -> None:
        self._config = config
        self._send = transport if transport is not None else https_transport(config.ca_file)
        self._monotonic = monotonic
        # One read (token fetch, list, one retry) must finish inside the observer's 3 s reader
        # timeout, so every HTTP call gets only what is left of this per-read budget.
        self._budget = budget
        self._deadline = 0.0
        self._token: str | None = None
        self._refresh_at = 0.0

    def __repr__(self) -> str:
        return f"ApiHeartbeatReader(kind={self.kind!r}, nodes={len(self._config.nodes)})"

    def _remaining(self) -> float:
        left = self._deadline - self._monotonic()
        if left <= 0.05:
            raise TimeoutError
        return left

    def _drop_token(self) -> None:
        self._token, self._refresh_at = None, 0.0

    def _fetch_token(self) -> str | None:
        """A fresh client-credentials token, or a fixed failure code in ``self._failure``."""

        self._drop_token()
        path = self._config.client_secret_file
        # Re-checked before every read, not only at start: a file loosened, replaced by a link or
        # moved into the repository during a 24 h window is refused, never read.
        try:
            check_secret_file(path)
        except ObserverInputError:
            self._failure = (
                "client_secret_insecure" if os.path.lexists(path) else "client_secret_unreadable"
            )
            return None
        try:
            raw = path.read_bytes()
        except OSError:
            self._failure = "client_secret_unreadable"
            return None
        secret = raw.decode("ascii", "replace").strip()
        if not _SECRET.fullmatch(secret):
            self._failure = "client_secret_malformed"
            return None
        basic = base64.b64encode(
            (
                urlparse.quote(self._config.client_id, safe="")
                + ":"
                + urlparse.quote(secret, safe="")
            ).encode("ascii")
        ).decode("ascii")
        del secret, raw
        try:
            status, body = self._send(
                "POST",
                self._config.token_url,
                {
                    "Authorization": "Basic " + basic,
                    "Content-Type": "application/x-www-form-urlencoded",
                    "Accept": "application/json",
                },
                b"grant_type=client_credentials",
                self._remaining(),
            )
        except Exception:
            self._failure = "token_endpoint_unreachable"
            return None
        finally:
            del basic
        if status in (400, 401, 403):
            self._failure = "token_rejected"  # disabled client, rotated or revoked secret
            return None
        if status != 200:
            self._failure = "token_endpoint_error"
            return None
        try:
            answer = json.loads(body)
            token, kind, lifetime = (
                answer["access_token"],
                answer["token_type"],
                answer["expires_in"],
            )
        except (ValueError, TypeError, KeyError):
            self._failure = "token_response_malformed"
            return None
        if (
            not isinstance(token, str)
            or not 16 <= len(token) <= 16384
            or not isinstance(kind, str)
            or kind.lower() != "bearer"
            or not _is_int(lifetime)
            or not 1 <= lifetime <= 3600
        ):
            self._failure = "token_response_malformed"
            return None
        margin = min(_TOKEN_MARGIN_SECONDS, lifetime / 2)
        self._token, self._refresh_at = token, self._monotonic() + lifetime - margin
        return token

    def _current_token(self) -> str | None:
        if self._token is not None and self._monotonic() < self._refresh_at:
            return self._token
        return self._fetch_token()

    def _get_nodes(self, token: str) -> tuple[int, bytes]:
        return self._send(
            "GET",
            f"{self._config.api_base_url}/v1/projects/{self._config.project_id}/nodes",
            {"Authorization": "Bearer " + token, "Accept": "application/json"},
            None,
            self._remaining(),
        )

    def _all(self, aliases: tuple[str, ...], error: str) -> dict[str, HeartbeatReading]:
        return {alias: HeartbeatReading(None, None, False, error) for alias in aliases}

    def read(self, aliases: tuple[str, ...]) -> Mapping[str, HeartbeatReading]:
        self._failure = "token_unavailable"
        self._deadline = self._monotonic() + self._budget
        token = self._current_token()
        if token is None:
            return self._all(aliases, self._failure)
        try:
            status, body = self._get_nodes(token)
            if status == 401:
                # Expired early, revoked keys or a rotated trust bundle: never reuse this token.
                token = self._fetch_token()
                if token is None:
                    return self._all(aliases, self._failure)
                status, body = self._get_nodes(token)
        except Exception:
            return self._all(aliases, "api_unreachable")
        if status == 401:
            self._drop_token()
            return self._all(aliases, "api_unauthorized")
        if status == 403:
            return self._all(aliases, "api_forbidden")
        if status != 200:
            return self._all(aliases, "api_http_error")
        try:
            answer = json.loads(body)
            items, observed_at = answer["items"], _utc_z(answer["observedAt"])
            if not isinstance(items, list) or observed_at is None:
                raise ValueError
            rows: dict[str, dict[str, Any]] = {}
            for item in items:
                if not isinstance(item, dict) or not isinstance(item.get("nodeId"), str):
                    raise ValueError
                rows[item["nodeId"]] = item
        except (ValueError, TypeError, KeyError):
            return self._all(aliases, "api_response_malformed")
        by_alias = dict(self._config.nodes)
        readings: dict[str, HeartbeatReading] = {}
        for alias in aliases:
            item = rows.get(by_alias.get(alias, ""))
            if item is None:
                readings[alias] = HeartbeatReading(None, observed_at, False, "node_absent")
                continue
            heartbeat_at = _utc_z(item.get("lastHeartbeatAt"))
            if item.get("heartbeatAuthenticated") is not True:
                readings[alias] = HeartbeatReading(
                    None, observed_at, False, "heartbeat_unauthenticated"
                )
            elif heartbeat_at is None:
                readings[alias] = HeartbeatReading(None, observed_at, False, "malformed")
            else:
                readings[alias] = HeartbeatReading(heartbeat_at, observed_at, True)
        return readings


def _is_int(value: Any) -> bool:
    return type(value) is int


def _alias(value: Any, what: str) -> str:
    if not isinstance(value, str) or not _ALIAS.fullmatch(value):
        raise ObserverInputError(f"{what} must be a short alias, not an address")
    try:
        ipaddress.ip_address(value)
    except ValueError:
        return value
    raise ObserverInputError(f"{what} must be a short alias, not an address")


def normalize_host(host: str) -> str:
    """Case-fold and drop one trailing DNS dot; used for every comparison."""
    host = host.lower()
    return host[:-1] if host.endswith(".") else host


def _local_or_unroutable(address: str) -> bool:
    try:
        ip = ipaddress.ip_address(address.split("%", 1)[0])
    except ValueError:
        return False
    mapped = getattr(ip, "ipv4_mapped", None)
    candidates = [ip] + ([mapped] if mapped is not None else [])
    return any(
        c.is_loopback or c.is_unspecified or c.is_multicast or c.is_link_local for c in candidates
    )


def _check_host(alias: str, host: Any) -> str:
    """Refuse ambiguous or local endpoints; return the normalized host. Never echoes the host."""
    if (
        not isinstance(host, str)
        or not host
        or host != host.strip()
        or any(ch.isspace() for ch in host)
    ):
        raise ObserverInputError(f"target {alias} has an empty or whitespace-padded host")
    normalized = normalize_host(host)
    if "%" in host:  # an IPv6 zone id ties the target to one local interface; refuse the ambiguity
        raise ObserverInputError(f"target {alias} host is not a plain hostname or address")
    try:
        ipaddress.ip_address(normalized)
        literal = True
    except ValueError:
        literal = False
        if not _HOSTNAME.fullmatch(host):  # zone ids, brackets, URLs, user@host are ambiguous
            raise ObserverInputError(f"target {alias} host is not a plain hostname or address")
    if _local_or_unroutable(normalized) or (
        not literal
        and (
            normalized == "localhost"
            or normalized.endswith(".localhost")
            or normalized == "localhost.localdomain"
        )
    ):
        raise ObserverInputError(
            f"target {alias} is a loopback or unspecified endpoint; the observer must be external"
        )
    return normalized


def load_plan(
    payload: dict[str, Any],
    *,
    local_addresses: Iterable[str] = (),
    resolver: Callable[[str], Iterable[str]] | None = None,
    self_observed_target: str | None = None,
    **knobs: Any,
) -> Plan:
    """Validate the private targets file before any socket is opened. Error text never echoes a host.

    ``local_addresses`` are this observer host's names and addresses. ``resolver`` (DNS only, it
    opens no connection to a target) maps a target host to its addresses so that two names for one
    host, or a name for this host, are refused too. ``self_observed_target`` permits exactly one
    explicitly named own-host target; all other own-host and duplicate-address checks remain closed.
    """

    if not isinstance(payload, dict) or set(payload) != {
        "inventoryRevision",
        "observerHostAlias",
        "targets",
        "service",
    }:
        raise ObserverInputError(
            "targets file needs exactly inventoryRevision, observerHostAlias, targets and service"
        )
    revision = payload["inventoryRevision"]
    if not isinstance(revision, str) or not _REVISION.fullmatch(revision):
        raise ObserverInputError("inventoryRevision is missing or malformed")
    observer = _alias(payload["observerHostAlias"], "observerHostAlias")
    if self_observed_target is not None:
        self_observed_target = _alias(self_observed_target, "self-observed target")
    rows = payload["targets"]
    if not isinstance(rows, list) or len(rows) != REGISTERED_NODE_COUNT:
        raise ObserverInputError(
            f"exactly {REGISTERED_NODE_COUNT} registered targets are required (ADR-100)"
        )
    local = {normalize_host(str(value)) for value in local_addresses}
    targets, seen_hosts, seen_addresses, self_aliases = [], set(), set(), []
    for row in rows:
        if not isinstance(row, dict) or set(row) != {
            "alias",
            "host",
            "port",
            "measurementEligible",
            "coLocatedWithControlPlane",
        }:
            raise ObserverInputError(
                "each target needs alias, host, port, measurementEligible, coLocatedWithControlPlane"
            )
        alias = _alias(row["alias"], "target alias")
        normalized = _check_host(alias, row["host"])
        port = row["port"]
        if not _is_int(port) or not 0 < port < 65536:
            raise ObserverInputError(f"target {alias} has an invalid endpoint")
        eligible, colocated = row["measurementEligible"], row["coLocatedWithControlPlane"]
        if type(eligible) is not bool or type(colocated) is not bool or (eligible and colocated):
            raise ObserverInputError(f"target {alias} eligibility contradicts ADR-100")
        is_self = normalized in local
        if is_self and alias != self_observed_target:
            if self_observed_target is None:
                raise ObserverInputError(
                    f"target {alias} is this observer host; the observer must be external"
                )
            raise ObserverInputError(
                f"target {alias} is this observer host; only {self_observed_target} may be self-observed"
            )
        if normalized in seen_hosts:
            raise ObserverInputError(
                f"target {alias} repeats another target's host; ADR-100 needs 5 distinct hosts"
            )
        seen_hosts.add(normalized)
        if resolver is not None:
            try:
                addresses = {normalize_host(str(a)) for a in resolver(row["host"])}
            except OSError as error:
                raise ObserverInputError(
                    f"target {alias} does not resolve ({type(error).__name__})"
                ) from None
            if not addresses:
                raise ObserverInputError(f"target {alias} does not resolve")
            if any(_local_or_unroutable(a) for a in addresses):
                raise ObserverInputError(
                    f"target {alias} resolves to a loopback or unspecified address"
                )
            resolved_self = bool(addresses & local)
            if resolved_self and alias != self_observed_target:
                if self_observed_target is None:
                    raise ObserverInputError(
                        f"target {alias} resolves to this observer host; the observer must be external"
                    )
                raise ObserverInputError(
                    f"target {alias} resolves to this observer host; only {self_observed_target} may be self-observed"
                )
            is_self = is_self or resolved_self
            if addresses & seen_addresses:
                raise ObserverInputError(
                    f"target {alias} resolves to another target's address; ADR-100 needs 5 distinct hosts"
                )
            seen_addresses |= addresses
        if is_self:
            self_aliases.append(alias)
        targets.append(Target(alias, row["host"], port, eligible, colocated))
    aliases = [t.alias for t in targets]
    if self_observed_target is not None and observer != self_observed_target:
        raise ObserverInputError("self-observation requires the observer and target aliases to match")
    if len(set(aliases)) != len(aliases) or (
        observer in aliases and observer != self_observed_target
    ):
        raise ObserverInputError("aliases must be unique and the observer cannot be a target")
    if self_observed_target is not None and self_aliases != [self_observed_target]:
        raise ObserverInputError(
            "self-observation exception requires exactly the selected target on this observer host"
        )
    if (
        sum(t.colocated for t in targets) != 1
        or sum(t.eligible for t in targets) != REGISTERED_NODE_COUNT - 1
    ):
        raise ObserverInputError(
            "ADR-100 requires 4 measurement-eligible targets and 1 CP-colocated excluded target"
        )
    service = _load_service(
        payload["service"],
        reserved={observer, *aliases},
        local=local,
        resolver=resolver,
        self_observed=self_observed_target is not None,
    )
    plan = Plan(
        revision,
        observer,
        tuple(targets),
        self_observed_target=self_observed_target,
        service=service,
        **knobs,
    )
    _check_timing(
        plan.cadence_seconds, plan.max_gap_seconds, plan.connect_timeout, plan.duration_seconds
    )
    _check_interval(plan.progress_interval_seconds, plan.cadence_seconds)
    return plan


def _load_service(
    row: Any,
    *,
    reserved: set[str],
    local: set[str],
    resolver: Callable[[str], Iterable[str]] | None,
    self_observed: bool,
) -> ServiceEndpoint:
    """The DNS/TLS endpoint must be a DNS name; the observer still may not be the service host."""

    if not isinstance(row, dict) or set(row) != {"alias", "host", "port", "caFile"}:
        raise ObserverInputError("service needs exactly alias, host, port and caFile")
    alias = _alias(row["alias"], "service alias")
    if alias in reserved:
        raise ObserverInputError("service alias must differ from the observer and target aliases")
    normalized = _check_host(alias, row["host"])
    try:
        ipaddress.ip_address(normalized)
    except ValueError:
        pass
    else:
        raise ObserverInputError(f"service {alias} host must be a DNS name so DNS can be observed")
    port = row["port"]
    if not _is_int(port) or not 0 < port < 65536:
        raise ObserverInputError(f"service {alias} has an invalid endpoint")
    ca_file = row["caFile"]
    if ca_file is not None and (not isinstance(ca_file, str) or not ca_file.strip()):
        raise ObserverInputError(f"service {alias} caFile must be null or a path")
    own_host = normalized in local
    if resolver is not None:
        try:
            addresses = {normalize_host(str(a)) for a in resolver(row["host"])}
        except OSError as error:
            raise ObserverInputError(
                f"service {alias} does not resolve ({type(error).__name__})"
            ) from None
        if not addresses:
            raise ObserverInputError(f"service {alias} does not resolve")
        if any(_local_or_unroutable(a) for a in addresses):
            raise ObserverInputError(f"service {alias} resolves to a loopback or unspecified address")
        own_host = own_host or bool(addresses & local)
    if own_host and not self_observed:
        raise ObserverInputError(
            f"service {alias} is this observer host; the observer must be external"
        )
    return ServiceEndpoint(alias, row["host"], port, ca_file)


def _check_interval(interval: Any, cadence: Any) -> None:
    if not _is_int(interval) or not cadence <= interval <= QUALIFYING_WINDOW_SECONDS:
        raise ObserverInputError("progress interval must be between the cadence and 24 hours")


def _check_timing(cadence: Any, max_gap: Any, timeout: Any, duration: Any) -> None:
    if not _is_int(cadence) or not 1 <= cadence <= MAX_CADENCE_SECONDS:
        raise ObserverInputError(f"cadence must be 1..{MAX_CADENCE_SECONDS} seconds")
    if not _is_int(max_gap) or not cadence <= max_gap <= MAX_CADENCE_SECONDS:
        raise ObserverInputError(
            f"maxGapSeconds must be between the cadence and {MAX_CADENCE_SECONDS}"
        )
    if type(timeout) not in (int, float) or not 0 < timeout < cadence:
        raise ObserverInputError("connect timeout must be positive and shorter than the cadence")
    if not _is_int(duration) or duration <= 0:
        raise ObserverInputError("duration must be a positive number of seconds")


def local_host_addresses() -> frozenset[str]:
    names = {socket.gethostname(), socket.getfqdn()}
    found: set[str] = set(names)
    for name in names:
        try:
            for info in socket.getaddrinfo(name, None):
                found.add(str(info[4][0]))
        except OSError:
            continue
    return frozenset(normalize_host(value) for value in found)


def dns_resolver(host: str) -> set[str]:
    """Name resolution only; no connection to the target is opened."""
    return {str(info[4][0]) for info in socket.getaddrinfo(host, None, type=socket.SOCK_STREAM)}


def _utc(value: float) -> str:
    return _utc_dt(datetime.fromtimestamp(value, timezone.utc))


def _utc_dt(value: datetime) -> str:
    return value.astimezone(timezone.utc).isoformat(timespec="microseconds").replace("+00:00", "Z")


def _parse_utc(value: Any, what: str) -> datetime:
    if not isinstance(value, str) or not value.endswith("Z"):
        raise ObserverInputError(f"{what} must be a UTC timestamp")
    try:
        return datetime.fromisoformat(value[:-1] + "+00:00")
    except ValueError:
        raise ObserverInputError(f"{what} must be a UTC timestamp") from None


def tcp_probe(host: str, port: int, timeout: float) -> tuple[bool, str | None]:
    try:
        with socket.create_connection((host, port), timeout=timeout):
            return True, None
    except socket.timeout:
        return False, "timeout"
    except ConnectionRefusedError:
        return False, "refused"
    except OSError as error:  # unreachable, reset, DNS: only the class leaves the observer
        return False, type(error).__name__


def _error_class(error: BaseException) -> str:
    name = type(error).__name__
    return name if _ERROR.fullmatch(name) else "error"


def dns_check(host: str, port: int, timeout: float) -> dict[str, Any]:
    """Resolve the service name. Only the address count leaves the observer, never an address."""

    executor = ThreadPoolExecutor(max_workers=1)
    try:
        future = executor.submit(socket.getaddrinfo, host, port, type=socket.SOCK_STREAM)
        infos = future.result(timeout=timeout)
    except FutureTimeout:
        return {"ok": False, "error": "timeout", "addressCount": 0}
    except OSError as error:
        return {"ok": False, "error": _error_class(error), "addressCount": 0}
    finally:
        executor.shutdown(wait=False)  # a hung resolver must not stall the sample
    count = len({str(info[4][0]) for info in infos})
    return {"ok": count > 0, "error": None if count else "no_address", "addressCount": count}


def tls_check(host: str, port: int, ca_file: str | None, timeout: float) -> dict[str, Any]:
    """One verified TLS handshake (chain and host name), then close. No application data is sent."""

    try:
        context = ssl.create_default_context(cafile=ca_file)
        context.minimum_version = ssl.TLSVersion.TLSv1_2
        with socket.create_connection((host, port), timeout=timeout) as raw:
            with context.wrap_socket(raw, server_hostname=host):
                pass
    except ssl.SSLCertVerificationError:
        return {"ok": False, "error": "certificate_unverified"}
    except socket.timeout:
        return {"ok": False, "error": "timeout"}
    except ConnectionRefusedError:
        return {"ok": False, "error": "refused"}
    except (OSError, ValueError) as error:  # ssl.SSLError is an OSError
        return {"ok": False, "error": _error_class(error)}
    return {"ok": True, "error": None}


def default_service_check(endpoint: ServiceEndpoint | None, timeout: float) -> dict[str, Any]:
    if endpoint is None:
        return {
            "dns": {"ok": False, "error": "not_configured", "addressCount": 0},
            "tls": {"ok": False, "error": "not_configured"},
        }
    return {
        "dns": dns_check(endpoint.host, endpoint.port, timeout),
        "tls": tls_check(endpoint.host, endpoint.port, endpoint.ca_file, timeout),
    }


def _validate_service_result(service: Any) -> dict[str, Any]:
    if not isinstance(service, dict) or set(service) != {"dns", "tls"}:
        raise ObserverInputError("service check must be {dns, tls}")
    dns, tls = service["dns"], service["tls"]
    if not isinstance(dns, dict) or set(dns) != {"ok", "error", "addressCount"}:
        raise ObserverInputError("dns result must be {ok, error, addressCount}")
    if not isinstance(tls, dict) or set(tls) != {"ok", "error"}:
        raise ObserverInputError("tls result must be {ok, error}")
    for row in (dns, tls):
        if type(row["ok"]) is not bool:
            raise ObserverInputError("service check ok must be boolean")
        if row["ok"] and row["error"] is not None:
            raise ObserverInputError("a passing service check cannot carry an error")
        if not row["ok"] and (not isinstance(row["error"], str) or not _ERROR.fullmatch(row["error"])):
            raise ObserverInputError("a failing service check needs an error class")
    if not _is_int(dns["addressCount"]) or dns["addressCount"] < 0 or (
        dns["ok"] and dns["addressCount"] == 0
    ):
        raise ObserverInputError("dns addressCount must be a nonnegative integer, positive when ok")
    return service


def _service_failure(error: str) -> dict[str, Any]:
    return {
        "dns": {"ok": False, "error": error, "addressCount": 0},
        "tls": {"ok": False, "error": error},
    }


def _unverified(error: str) -> dict[str, Any]:
    return {"heartbeatAt": None, "sourceNow": None, "authenticated": False, "error": error}


def _canonical_utc(value: Any) -> str | None:
    try:
        parsed = _parse_utc(value, "heartbeat timestamp")
    except ObserverInputError:
        return None
    if parsed.utcoffset() != timedelta(0):
        return None
    return _utc_dt(parsed)


def _normalize_readings(
    aliases: tuple[str, ...], result: Any, failure: str | None
) -> dict[str, dict[str, Any]]:
    """Turn reader output into persisted rows; anything not provably authenticated is unverified."""

    rows: dict[str, dict[str, Any]] = {}
    for alias in aliases:
        if failure is not None:
            rows[alias] = _unverified(failure)
            continue
        reading = result.get(alias) if isinstance(result, Mapping) else None
        if reading is None:
            rows[alias] = _unverified("missing")
            continue
        if not isinstance(reading, HeartbeatReading):
            rows[alias] = _unverified("malformed")
            continue
        if reading.authenticated is not True or reading.error is not None:
            error = reading.error
            valid = isinstance(error, str) and _ERROR.fullmatch(error)
            rows[alias] = _unverified(error if valid else "unauthenticated")
            continue
        heartbeat_at = _canonical_utc(reading.heartbeat_at)
        source_now = _canonical_utc(reading.source_now)
        if heartbeat_at is None or source_now is None:
            rows[alias] = _unverified("malformed")
            continue
        rows[alias] = {
            "heartbeatAt": heartbeat_at,
            "sourceNow": source_now,
            "authenticated": True,
            "error": None,
        }
    return rows


@dataclass
class Clock:
    monotonic_ns: Callable[[], int] = time.monotonic_ns
    wall: Callable[[], float] = time.time
    sleep: Callable[[float], None] = time.sleep


_MILLI = timedelta(milliseconds=1)


def _limitations(header: dict[str, Any]) -> list[str]:
    limitations = []
    if header["selfObserved"]:
        limitations.append("self-observed-not-independent")
    if header["heartbeatReader"] == UnconfiguredHeartbeatReader.kind:
        limitations.append("heartbeat-reader-unconfigured")
    if header["serviceAlias"] is None:
        limitations.append("service-endpoint-unconfigured")
    return limitations


def _record_identity(header: dict[str, Any]) -> dict[str, Any]:
    return {
        "schemaVersion": PROGRESS_SCHEMA_VERSION,
        "kind": KIND,
        "inventoryRevision": header["inventoryRevision"],
        "observerHostAlias": header["observerHostAlias"],
        "selfObserved": header["selfObserved"],
        "selfObservedTargetAlias": header["selfObservedTargetAlias"],
        "independentExternalObservation": header["independentExternalObservation"],
        "limitations": _limitations(header),
    }


def _reading_state(
    header: dict[str, Any], sample: dict[str, Any], row: dict[str, Any]
) -> tuple[str, str | None, int | None]:
    """(UNVERIFIED | FUTURE | OK, heartbeatAt, age in ms measured on the source's own clock)."""

    if not row["authenticated"]:
        return "UNVERIFIED", None, None
    policy = header["progressPolicy"]
    sample_utc = _parse_utc(sample["utc"], "sample utc")
    source_now = _parse_utc(row["sourceNow"], "heartbeat sourceNow")
    bound = timedelta(seconds=policy["heartbeatSourceClockBoundSeconds"])
    read_window = timedelta(seconds=header["connectTimeoutSeconds"])
    # A source clock far from the observer's (or a cached answer) cannot vouch for freshness.
    if not sample_utc - bound <= source_now <= sample_utc + read_window + bound:
        return "UNVERIFIED", None, None
    heartbeat = _parse_utc(row["heartbeatAt"], "heartbeatAt")
    age = (source_now - heartbeat) // _MILLI
    return ("FUTURE" if heartbeat > source_now else "OK"), row["heartbeatAt"], age


_ABNORMAL_KINDS = ("tcp", "unverified", "stale", "future")


def _new_carry(header: dict[str, Any]) -> dict[str, dict[str, Any]]:
    """Per-device state carried across interval windows: the open abnormal run, last heartbeat."""
    return {t["alias"]: {"run": None, "lastHeartbeat": None} for t in header["targets"]}


def _abnormal_kinds(
    header: dict[str, Any], sample: dict[str, Any], alias: str
) -> tuple[set[str], tuple[str, str | None, int | None]]:
    """Why one sample of one device is abnormal; an empty set is a normal sample.

    TCP failure, an unverified reading, a stale heartbeat (older than ``heartbeatFreshSeconds`` on
    the source clock) and a future heartbeat are one abnormal sample, whatever the mix.
    """

    state, latest, age = _reading_state(header, sample, sample["heartbeats"][alias])
    kinds = set()
    if not sample["probes"][alias]["ok"]:
        kinds.add("tcp")
    if state == "UNVERIFIED":
        kinds.add("unverified")
    elif state == "FUTURE":
        kinds.add("future")
    elif age > header["progressPolicy"]["heartbeatFreshSeconds"] * 1000:
        kinds.add("stale")
    return kinds, (state, latest, age)


def _proven(kinds: Iterable[str]) -> bool:
    """An abnormal state that was observed, not merely unverifiable."""
    return any(kind != "unverified" for kind in kinds)


def _extend_run(run: dict[str, Any] | None, sample: dict[str, Any], kinds: set[str]) -> dict[str, Any]:
    if run is None:
        run = {"startOffset": sample["monoOffsetNs"], "startUtc": sample["utc"], "kinds": []}
    run["kinds"] = sorted(set(run["kinds"]) | kinds)
    return run


def _closed_run(
    header: dict[str, Any], run: dict[str, Any], end_offset: int, end_utc: str | None
) -> dict[str, Any]:
    """A run lasts from its first abnormal sample to the next normal sample (or the cut-off)."""
    length = end_offset - run["startOffset"]
    return {
        "startUtc": run["startUtc"],
        "endUtc": end_utc,
        "millis": length // 1_000_000,
        "open": end_utc is None,
        "overLimit": length >= header["progressPolicy"]["failureRunSeconds"] * _NS,
        "kinds": list(run["kinds"]),
    }


def _advance_carry(
    header: dict[str, Any], carry: dict[str, dict[str, Any]], samples: Iterable[dict[str, Any]]
) -> None:
    """Advance the carried state through samples that precede the next window, in order."""
    for sample in samples:
        for alias, row in carry.items():
            kinds, (_, latest, _) = _abnormal_kinds(header, sample, alias)
            row["run"] = _extend_run(row["run"], sample, kinds) if kinds else None
            if latest is not None:
                row["lastHeartbeat"] = latest


def _interval_summary(
    header: dict[str, Any],
    window: list[dict[str, Any]],
    previous_offset: int,
    carry: dict[str, dict[str, Any]],
) -> dict[str, Any]:
    """Pure function of the original samples; the writer and the verifier both call it.

    ``window`` holds the samples after ``boundary - interval`` up to and including the record's
    sample (the first sample at or after the boundary); ``previous_offset`` is the last sample at
    or before ``boundary - interval`` (0 = header); ``carry`` is the per-device state after every
    sample before the window, so an abnormal run that started in an earlier interval keeps its
    start. ``carry`` is read, never changed.

    Every abnormal sample and every abnormal run is recorded. A device fails the interval when one
    run lasts ``failureRunSeconds`` or more, when it has more than ``intervalAbnormalSampleLimit``
    abnormal samples, or when the heartbeat at the record's sample is not authenticated and fresh.
    A failure made only of unverified samples is UNVERIFIED; any observed failure is UNHEALTHY.
    """

    policy = header["progressPolicy"]
    fresh_ms = policy["heartbeatFreshSeconds"] * 1000
    departure_ms = policy["heartbeatDepartureSeconds"] * 1000
    sample_limit = policy["intervalAbnormalSampleLimit"]
    edges = [previous_offset, *(s["monoOffsetNs"] for s in window)]
    steps = [right - left for left, right in zip(edges, edges[1:])]
    record_sample = window[-1]
    service = record_sample["service"]
    unhealthy: list[str] = []
    unverified: list[str] = []
    if service is None:
        unhealthy.append("service-check-missing")
    else:
        if not service["dns"]["ok"]:
            unhealthy.append("dns-failed")
        if not service["tls"]["ok"]:
            unhealthy.append("tls-failed")
    devices = {}
    for target in header["targets"]:
        alias = target["alias"]
        run = copy.deepcopy(carry[alias]["run"])
        last_heartbeat = carry[alias]["lastHeartbeat"]
        counts = dict.fromkeys(_ABNORMAL_KINDS, 0)
        abnormal = proven_abnormal = regressed = 0
        runs: list[dict[str, Any]] = []
        ages: list[int] = []
        state = latest = age = None
        for sample in window:
            kinds, (state, latest, age) = _abnormal_kinds(header, sample, alias)
            if kinds:
                abnormal += 1
                proven_abnormal += _proven(kinds)
                for kind in kinds:
                    counts[kind] += 1
                run = _extend_run(run, sample, kinds)
            elif run is not None:
                runs.append(_closed_run(header, run, sample["monoOffsetNs"], sample["utc"]))
                run = None
            if state == "OK":
                ages.append(age)
            if latest is not None:
                if last_heartbeat is not None and latest < last_heartbeat:
                    regressed += 1
                last_heartbeat = latest
        if run is not None:
            runs.append(_closed_run(header, run, record_sample["monoOffsetNs"], None))
        over = [r for r in runs if r["overLimit"]]
        if state == "OK":
            verdict = "STALE" if age > fresh_ms else "FRESH"
        else:
            verdict = state
        max_age = max(ages) if ages else None
        departed = max_age is not None and max_age > departure_ms
        reasons = {
            "heartbeat-unverified": verdict == "UNVERIFIED",
            "heartbeat-stale": verdict == "STALE",
            "heartbeat-future": verdict == "FUTURE",
            "heartbeat-departed": departed,
            "heartbeat-regressed": regressed > 0,
            "abnormal-run-over-limit": any(_proven(r["kinds"]) for r in over),
            "unverified-run-over-limit": bool(over) and not any(_proven(r["kinds"]) for r in over),
            "abnormal-samples-over-limit": abnormal > sample_limit and proven_abnormal > 0,
            "unverified-samples-over-limit": abnormal > sample_limit and proven_abnormal == 0,
        }
        for reason, present in reasons.items():
            if present:
                (unverified if "unverified" in reason else unhealthy).append(f"{alias}:{reason}")
        devices[alias] = {
            "latestHeartbeatAt": latest,
            "ageMillis": age if state in ("OK", "FUTURE") else None,
            "maxAgeMillis": max_age,
            "verdict": verdict,
            "departed": departed,
            "abnormalSamples": abnormal,
            "tcpUnreachableSamples": counts["tcp"],
            "unverifiedSamples": counts["unverified"],
            "staleSamples": counts["stale"],
            "futureSamples": counts["future"],
            "regressedSamples": regressed,
            "longestAbnormalRunMillis": max((r["millis"] for r in runs), default=0),
            "abnormalRuns": runs,
            "healthy": not any(reasons.values()),
        }
    if unhealthy:
        status = SERVICE_UNHEALTHY
    elif unverified:
        status = SERVICE_UNVERIFIED
    else:
        status = SERVICE_HEALTHY
    return {
        "sampleCount": len(window),
        "telemetryGapCount": sum(step > header["maxGapSeconds"] * _NS for step in steps),
        "longestSampleGapMillis": max(steps) // 1_000_000,
        "dns": None if service is None else service["dns"],
        "tls": None if service is None else service["tls"],
        "devices": devices,
        "status": status,
        "reasons": sorted(unhealthy + unverified),
    }


def _window_totals(
    header: dict[str, Any],
    samples: list[dict[str, Any]],
    end: dict[str, Any] | None,
    tail_after: int,
) -> tuple[dict[str, dict[str, Any]], list[str], list[str]]:
    """Per-device totals over every sample of the window, including the samples after the last
    ten-minute boundary that no record covers (``tail_after`` is that record's sample offset).

    Returns (totals, unhealthy reasons, unverified reasons). A device fails the window when its
    abnormal samples exceed ``windowAbnormalSamplePpmLimit`` or a run after the last record lasts
    ``failureRunSeconds`` or more.
    """

    ppm_limit = header["progressPolicy"]["windowAbnormalSamplePpmLimit"]
    totals: dict[str, dict[str, Any]] = {}
    unhealthy: list[str] = []
    unverified: list[str] = []
    for target in header["targets"]:
        alias = target["alias"]
        counts = dict.fromkeys(_ABNORMAL_KINDS, 0)
        abnormal = proven_abnormal = 0
        run: dict[str, Any] | None = None
        runs: list[dict[str, Any]] = []
        tail_runs: list[dict[str, Any]] = []
        tail_run: dict[str, Any] | None = None
        for sample in samples:
            kinds, _ = _abnormal_kinds(header, sample, alias)
            in_tail = sample["monoOffsetNs"] > tail_after
            if kinds:
                abnormal += 1
                proven_abnormal += _proven(kinds)
                for kind in kinds:
                    counts[kind] += 1
                run = _extend_run(run, sample, kinds)
                if in_tail:
                    # A run open at the last record keeps its start; it continues into the tail.
                    tail_run = copy.deepcopy(run) if tail_run is None else _extend_run(
                        tail_run, sample, kinds
                    )
            else:
                if run is not None:
                    runs.append(_closed_run(header, run, sample["monoOffsetNs"], sample["utc"]))
                    run = None
                if tail_run is not None:
                    tail_runs.append(
                        _closed_run(header, tail_run, sample["monoOffsetNs"], sample["utc"])
                    )
                    tail_run = None
        cut = end["monoOffsetNs"] if end is not None else (
            samples[-1]["monoOffsetNs"] if samples else 0
        )
        if run is not None:
            runs.append(_closed_run(header, run, cut, None))
        if tail_run is not None:
            tail_runs.append(_closed_run(header, tail_run, cut, None))
        count = len(samples)
        over_window = abnormal * 1_000_000 > ppm_limit * count
        tail_over = [r for r in tail_runs if r["overLimit"]]
        if over_window:
            (unhealthy if proven_abnormal else unverified).append(
                f"{alias}:{'abnormal' if proven_abnormal else 'unverified'}-window-over-limit"
            )
        if tail_over:
            proven = any(_proven(r["kinds"]) for r in tail_over)
            (unhealthy if proven else unverified).append(
                f"{alias}:{'abnormal' if proven else 'unverified'}-tail-run-over-limit"
            )
        totals[alias] = {
            "sampleCount": count,
            "abnormalSamples": abnormal,
            "abnormalPpm": abnormal * 1_000_000 // count if count else 0,
            "tcpUnreachableSamples": counts["tcp"],
            "unverifiedSamples": counts["unverified"],
            "staleSamples": counts["stale"],
            "futureSamples": counts["future"],
            "abnormalRuns": len(runs),
            "abnormalRunsOverLimit": sum(r["overLimit"] for r in runs),
            "longestAbnormalRunMillis": max((r["millis"] for r in runs), default=0),
            "tailAbnormalRunsOverLimit": len(tail_over),
            "withinWindowLimit": not over_window,
        }
    return totals, sorted(unhealthy), sorted(unverified)


def _scheduled_record(
    header: dict[str, Any],
    *,
    boundary: int,
    sample: dict[str, Any],
    sample_count: int,
    byte_count: int,
    sha256: str,
    written_ns: int,
    written_utc: str,
    window: list[dict[str, Any]],
    previous_offset: int,
    carry: dict[str, dict[str, Any]],
) -> dict[str, Any]:
    grace_ns = header["progressPolicy"]["onTimeGraceSeconds"] * _NS
    on_time = sample["monoOffsetNs"] - boundary <= grace_ns and written_ns - boundary <= grace_ns
    return {
        **_record_identity(header),
        "intervalEndMonoOffsetNs": boundary,
        "monoOffsetNs": sample["monoOffsetNs"],
        "writtenMonoOffsetNs": written_ns,
        "writtenUtc": written_utc,
        "sampleUtc": sample["utc"],
        "timing": "on-time" if on_time else "late",
        "bytes": byte_count,
        "sha256": sha256,
        "sampleCount": sample_count,
        "interval": _interval_summary(header, window, previous_offset, carry),
    }


@dataclass
class Observer:
    plan: Plan
    clock: Clock = field(default_factory=Clock)
    probe: Callable[[str, int, float], tuple[bool, str | None]] = tcp_probe
    heartbeat_reader: HeartbeatReader = field(default_factory=UnconfiguredHeartbeatReader)
    service_check: Callable[[ServiceEndpoint | None, float], dict[str, Any]] = default_service_check

    def _probe(self, target: Target) -> tuple[bool, str | None]:
        try:
            return self.probe(target.host, target.port, self.plan.connect_timeout)
        except Exception as error:  # a broken probe is an observation failure, not a crash
            return False, _error_class(error)

    def _service(self) -> dict[str, Any]:
        try:
            return _validate_service_result(
                self.service_check(self.plan.service, self.plan.connect_timeout)
            )
        except ObserverInputError:
            return _service_failure("malformed")
        except Exception as error:
            return _service_failure(_error_class(error))

    def run(
        self,
        samples_path: Path,
        progress: Callable[[dict[str, Any]], None] | None = None,
    ) -> None:
        plan, clock = self.plan, self.clock
        reader_kind = getattr(self.heartbeat_reader, "kind", None)
        if not isinstance(reader_kind, str) or not _READER_KIND.fullmatch(reader_kind):
            raise ObserverInputError("heartbeat reader kind must be a short lowercase name")
        _check_interval(plan.progress_interval_seconds, plan.cadence_seconds)
        aliases = tuple(t.alias for t in plan.targets)
        start_ns, start_wall = clock.monotonic_ns(), clock.wall()
        header = {
            "schemaVersion": SCHEMA_VERSION,
            "kind": KIND,
            "inventoryRevision": plan.inventory_revision,
            "observerHostAlias": plan.observer_alias,
            "cadenceSeconds": plan.cadence_seconds,
            "maxGapSeconds": plan.max_gap_seconds,
            "durationSeconds": plan.duration_seconds,
            "connectTimeoutSeconds": plan.connect_timeout,
            "targets": [
                {
                    "alias": t.alias,
                    "measurementEligible": t.eligible,
                    "coLocatedWithControlPlane": t.colocated,
                }
                for t in plan.targets
            ],
            "startedAt": _utc(start_wall),
            "nonDisruptive": True,
            "faultInjection": False,
            "selfObserved": plan.self_observed_target is not None,
            "selfObservedTargetAlias": plan.self_observed_target,
            "independentExternalObservation": plan.self_observed_target is None,
            "progressPolicy": {
                "intervalSeconds": plan.progress_interval_seconds,
                **json.loads(json.dumps(PROGRESS_POLICY)),
            },
            "heartbeatReader": reader_kind,
            "serviceAlias": plan.service.alias if plan.service is not None else None,
        }
        end_ns = start_ns + plan.duration_seconds * _NS
        cadence_ns = plan.cadence_seconds * _NS
        interval_ns = plan.progress_interval_seconds * _NS
        qualifying = plan.duration_seconds >= QUALIFYING_WINDOW_SECONDS
        extension_ns = UTC_EXTENSION_LIMIT_SECONDS * _NS if qualifying else 0

        def utc_reached() -> bool:
            return not qualifying or clock.wall() - start_wall >= plan.duration_seconds

        pool = ThreadPoolExecutor(max_workers=len(plan.targets) + 1)
        reader_pool = ThreadPoolExecutor(max_workers=1)
        reader_future: Future | None = None

        def read_heartbeats() -> Callable[[], dict[str, dict[str, Any]]]:
            """Start one read; a still-running earlier read is recorded, not stacked."""
            nonlocal reader_future
            if reader_future is not None and not reader_future.done():
                return lambda: _normalize_readings(aliases, None, "reader_busy")
            future = reader_pool.submit(self.heartbeat_reader.read, aliases)
            reader_future = future

            def collect() -> dict[str, dict[str, Any]]:
                try:
                    result = future.result(timeout=plan.connect_timeout)
                except FutureTimeout:
                    return _normalize_readings(aliases, None, "reader_timeout")
                except Exception as error:
                    return _normalize_readings(aliases, None, _error_class(error))
                return _normalize_readings(aliases, result, None)

            return collect

        try:
            with samples_path.open("xb") as handle:
                bytes_written = 0
                prefix_hash = hashlib.sha256()

                def write(record: dict[str, Any]) -> None:
                    nonlocal bytes_written
                    encoded = (
                        json.dumps(record, sort_keys=True, separators=(",", ":")) + "\n"
                    ).encode("utf-8")
                    handle.write(encoded)
                    handle.flush()
                    os.fsync(handle.fileno())
                    bytes_written += len(encoded)
                    prefix_hash.update(encoded)

                write({"header": header})
                seq, tick = 0, 1
                next_boundary = interval_ns
                window: list[dict[str, Any]] = []
                previous_offset = 0
                carry = _new_carry(header)
                while True:
                    due = start_ns + tick * cadence_ns
                    if due > end_ns and (utc_reached() or due > end_ns + extension_ns):
                        break
                    now = clock.monotonic_ns()
                    if now < due:
                        clock.sleep((due - now) / _NS)
                        now = clock.monotonic_ns()
                    # A tick due within the window is taken even if the sleep overshot; the end
                    # record then carries the actual length, so an overshoot can lengthen the
                    # window but never hide a gap.
                    wall = clock.wall()
                    elapsed_ns = now - start_ns
                    crossing = elapsed_ns >= next_boundary
                    # Probes, the heartbeat read and the boundary DNS/TLS check run in parallel so
                    # one slow target cannot stretch the tick beyond its timeout.
                    collect = read_heartbeats()
                    probe_futures = [pool.submit(self._probe, t) for t in plan.targets]
                    service_future = pool.submit(self._service) if crossing else None
                    results = [f.result() for f in probe_futures]
                    heartbeats = collect()
                    service = service_future.result() if service_future is not None else None
                    probes = {
                        t.alias: {
                            "ok": bool(ok),
                            "error": None if ok else (
                                error if isinstance(error, str) and _ERROR.fullmatch(error)
                                else "unreachable"
                            ),
                        }
                        for t, (ok, error) in zip(plan.targets, results)
                    }
                    seq += 1
                    sample = {
                        "seq": seq,
                        "monoOffsetNs": elapsed_ns,
                        "utc": _utc(wall),
                        "wallMinusMonoNs": round((wall - start_wall) * _NS) - elapsed_ns,
                        "probes": probes,
                        "heartbeats": heartbeats,
                        "service": service,
                    }
                    write({"sample": sample})
                    window.append(sample)
                    if crossing:
                        written_ns = clock.monotonic_ns() - start_ns
                        written_utc = _utc(clock.wall())
                        record = _scheduled_record(
                            header,
                            boundary=next_boundary,
                            sample=sample,
                            sample_count=seq,
                            byte_count=bytes_written,
                            sha256=prefix_hash.hexdigest(),
                            written_ns=written_ns,
                            written_utc=written_utc,
                            window=window,
                            previous_offset=previous_offset,
                            carry=carry,
                        )
                        if progress is not None:
                            try:
                                progress(record)
                            except OSError as error:
                                # The record is missing, so verification will show the interval
                                # as missing; the observation itself continues.
                                print(
                                    "observer: ten-minute record write failed "
                                    f"({_error_class(error)}); observation continues",
                                    file=sys.stderr,
                                )
                        next_boundary = (elapsed_ns // interval_ns + 1) * interval_ns
                        keep_from = next_boundary - interval_ns
                        kept = [s for s in window if s["monoOffsetNs"] > keep_from]
                        pruned = window[: len(window) - len(kept)]
                        if pruned:
                            previous_offset = pruned[-1]["monoOffsetNs"]
                            _advance_carry(header, carry, pruned)
                        window = kept
                    # Overslept ticks are not replayed: the next due tick is after "now", so a
                    # stall shows as a gap.
                    tick = max(tick + 1, (now - start_ns) // cadence_ns + 1)
                now = clock.monotonic_ns()
                # Close the window at its planned length, not the last sample. A sleep may return
                # early on a coarse clock, so wait until the planned end has really passed.
                while now < end_ns:
                    clock.sleep((end_ns - now) / _NS)
                    now = clock.monotonic_ns()
                write({"end": {"monoOffsetNs": now - start_ns, "utc": _utc(clock.wall())}})
        finally:
            pool.shutdown(wait=True)
            reader_pool.shutdown(wait=False)


def _validate_header(header: Any) -> dict[str, Any]:
    if not isinstance(header, dict) or set(header) != _HEADER_KEYS:
        raise ObserverInputError("header does not have the exact observer key set")
    if header["schemaVersion"] != SCHEMA_VERSION or header["kind"] != KIND:
        raise ObserverInputError("header schema or kind is not external-monotonic-v1")
    if not isinstance(header["inventoryRevision"], str) or not _REVISION.fullmatch(
        header["inventoryRevision"]
    ):
        raise ObserverInputError("header inventoryRevision is malformed")
    observer = _alias(header["observerHostAlias"], "header observerHostAlias")
    self_observed = header["selfObserved"]
    independent = header["independentExternalObservation"]
    self_target = header["selfObservedTargetAlias"]
    if type(self_observed) is not bool or type(independent) is not bool:
        raise ObserverInputError("self-observation markers must be boolean")
    if self_observed:
        if independent is not False:
            raise ObserverInputError("self-observation cannot claim independent external observation")
        self_target = _alias(self_target, "header selfObservedTargetAlias")
    elif independent is not True or self_target is not None:
        raise ObserverInputError("independent external observation markers are inconsistent")
    _check_timing(
        header["cadenceSeconds"],
        header["maxGapSeconds"],
        header["connectTimeoutSeconds"],
        header["durationSeconds"],
    )
    if header["nonDisruptive"] is not True or header["faultInjection"] is not False:
        raise ObserverInputError("header must declare a non-disruptive run without fault injection")
    _parse_utc(header["startedAt"], "header startedAt")
    targets = header["targets"]
    if not isinstance(targets, list) or len(targets) != REGISTERED_NODE_COUNT:
        raise ObserverInputError(
            f"header must list exactly {REGISTERED_NODE_COUNT} registered targets (ADR-100)"
        )
    aliases = []
    for target in targets:
        if not isinstance(target, dict) or set(target) != _HEADER_TARGET_KEYS:
            raise ObserverInputError("header target does not have the exact key set")
        aliases.append(_alias(target["alias"], "header target alias"))
        eligible, colocated = target["measurementEligible"], target["coLocatedWithControlPlane"]
        if type(eligible) is not bool or type(colocated) is not bool or (eligible and colocated):
            raise ObserverInputError("header target eligibility contradicts ADR-100")
    if self_observed and self_target not in aliases:
        raise ObserverInputError("self-observed target must be one registered target alias")
    if len(set(aliases)) != len(aliases) or (
        observer in aliases and (not self_observed or observer != self_target)
    ):
        raise ObserverInputError("header aliases must be unique and exclude the observer")
    if (
        sum(t["coLocatedWithControlPlane"] for t in targets) != 1
        or sum(t["measurementEligible"] for t in targets) != REGISTERED_NODE_COUNT - 1
    ):
        raise ObserverInputError(
            "header must hold 4 measurement-eligible targets and 1 CP-colocated target"
        )
    policy = header["progressPolicy"]
    if not isinstance(policy, dict) or set(policy) != {"intervalSeconds", *PROGRESS_POLICY}:
        raise ObserverInputError("header progressPolicy does not have the exact key set")
    if {key: policy[key] for key in PROGRESS_POLICY} != PROGRESS_POLICY:
        raise ObserverInputError(
            "header progressPolicy differs from the fixed on-time and heartbeat thresholds"
        )
    _check_interval(policy["intervalSeconds"], header["cadenceSeconds"])
    reader = header["heartbeatReader"]
    if not isinstance(reader, str) or not _READER_KIND.fullmatch(reader):
        raise ObserverInputError("header heartbeatReader is malformed")
    service_alias = header["serviceAlias"]
    if service_alias is not None and (
        _alias(service_alias, "header serviceAlias") in {observer, *aliases}
    ):
        raise ObserverInputError("header serviceAlias must differ from the observer and targets")
    return header


def _validate_sample(sample: Any, aliases: set[str]) -> dict[str, Any]:
    if not isinstance(sample, dict) or set(sample) != _SAMPLE_KEYS:
        raise ObserverInputError("sample does not have the exact key set")
    if not all(_is_int(sample[key]) for key in ("seq", "monoOffsetNs", "wallMinusMonoNs")):
        raise ObserverInputError("sample seq, monoOffsetNs and wallMinusMonoNs must be integers")
    _parse_utc(sample["utc"], "sample utc")
    probes = sample["probes"]
    if not isinstance(probes, dict) or set(probes) != aliases:
        raise ObserverInputError("sample probes must name exactly the header targets")
    for row in probes.values():
        if not isinstance(row, dict) or set(row) != {"ok", "error"} or type(row["ok"]) is not bool:
            raise ObserverInputError("probe result must be {ok: bool, error}")
        if row["ok"] and row["error"] is not None:
            raise ObserverInputError("a reachable probe cannot carry an error")
        if not row["ok"] and (
            not isinstance(row["error"], str) or not _ERROR.fullmatch(row["error"])
        ):
            raise ObserverInputError("an unreachable probe needs an error class")
    heartbeats = sample["heartbeats"]
    if not isinstance(heartbeats, dict) or set(heartbeats) != aliases:
        raise ObserverInputError("sample heartbeats must name exactly the header targets")
    for row in heartbeats.values():
        if (
            not isinstance(row, dict)
            or set(row) != _HEARTBEAT_KEYS
            or type(row["authenticated"]) is not bool
        ):
            raise ObserverInputError("heartbeat reading must be {heartbeatAt, sourceNow, authenticated, error}")
        if row["authenticated"]:
            if row["error"] is not None:
                raise ObserverInputError("an authenticated heartbeat cannot carry an error")
            for key in ("heartbeatAt", "sourceNow"):
                if _canonical_utc(row[key]) != row[key]:
                    raise ObserverInputError("authenticated heartbeat timestamps must be canonical UTC")
        elif (
            row["heartbeatAt"] is not None
            or row["sourceNow"] is not None
            or not isinstance(row["error"], str)
            or not _ERROR.fullmatch(row["error"])
        ):
            raise ObserverInputError("an unverified heartbeat carries only an error class")
    if sample["service"] is not None:
        _validate_service_result(sample["service"])
    return sample


@dataclass(frozen=True)
class _Parsed:
    header: dict[str, Any]
    samples: list[dict[str, Any]]
    end: dict[str, Any] | None
    digest: str
    truncated: bool
    size: int
    line_ends: tuple[int, ...]  # byte offset after each complete record; [0] is the header


def _parse(raw: bytes) -> _Parsed:
    lines = raw.split(b"\n")
    truncated = False
    if lines and lines[-1] == b"":
        lines.pop()
    elif lines:
        # A crash mid-write leaves an unterminated last line; drop it and treat the window as incomplete.
        lines.pop()
        truncated = True
    if not lines:
        raise ObserverInputError("samples file is empty")
    try:
        records = [json.loads(line.decode("utf-8")) for line in lines]
    except (json.JSONDecodeError, UnicodeDecodeError):
        raise ObserverInputError("samples file has a malformed record") from None
    if not isinstance(records[0], dict) or set(records[0]) != {"header"}:
        raise ObserverInputError("samples file does not start with an observer header")
    header = _validate_header(records[0]["header"])
    aliases = {t["alias"] for t in header["targets"]}
    samples, end = [], None
    for record in records[1:]:
        if end is not None:
            raise ObserverInputError("records follow the end record")
        if isinstance(record, dict) and set(record) == {"sample"}:
            samples.append(_validate_sample(record["sample"], aliases))
        elif isinstance(record, dict) and set(record) == {"end"}:
            end = record["end"]
            if (
                not isinstance(end, dict)
                or set(end) != _END_KEYS
                or not _is_int(end["monoOffsetNs"])
            ):
                raise ObserverInputError("end record must be {monoOffsetNs: int, utc}")
            _parse_utc(end["utc"], "end utc")
        else:
            raise ObserverInputError("unknown record in samples file")
    if truncated and end is not None:
        raise ObserverInputError("bytes follow the end record")
    line_ends, position = [], 0
    for line in lines:
        position += len(line) + 1
        line_ends.append(position)
    return _Parsed(
        header,
        samples,
        end,
        hashlib.sha256(raw).hexdigest(),
        truncated,
        len(raw),
        tuple(line_ends),
    )


def _parse_samples(
    raw: bytes,
) -> tuple[dict[str, Any], list[dict[str, Any]], dict[str, Any] | None, str, bool, int]:
    parsed = _parse(raw)
    return (
        parsed.header,
        parsed.samples,
        parsed.end,
        parsed.digest,
        parsed.truncated,
        parsed.size,
    )


def _read_samples(
    path: Path,
) -> tuple[dict[str, Any], list[dict[str, Any]], dict[str, Any] | None, str, bool, int]:
    return _parse_samples(path.read_bytes())


def summarize(path: Path) -> dict[str, Any]:
    """Revalidate a samples file and recompute the public summary; a receipt only when publishable."""

    return _summarize(_parse(path.read_bytes()))


def _summarize(parsed: _Parsed) -> dict[str, Any]:
    header, samples, end = parsed.header, parsed.samples, parsed.end
    digest, truncated = parsed.digest, parsed.truncated
    aliases = [t["alias"] for t in header["targets"]]
    max_gap_ns = header["maxGapSeconds"] * _NS
    planned_ns = header["durationSeconds"] * _NS
    offsets = [s["monoOffsetNs"] for s in samples]
    if any(b <= a for a, b in zip(offsets, offsets[1:])) or (offsets and offsets[0] <= 0):
        raise ObserverInputError("monotonic offsets must strictly increase from the header")
    if [s["seq"] for s in samples] != list(range(1, len(samples) + 1)):
        raise ObserverInputError("sample sequence is not contiguous")
    if end is not None and (
        end["monoOffsetNs"] <= 0 or (offsets and end["monoOffsetNs"] < offsets[-1])
    ):
        raise ObserverInputError("end record must lie after the header and the last sample")
    window_end = end["monoOffsetNs"] if end is not None else (offsets[-1] if offsets else 0)
    ended = end is not None
    ended_early = ended and window_end < planned_ns
    complete = ended and not ended_early
    started_at = _parse_utc(header["startedAt"], "header startedAt")
    utc_window = (_parse_utc(end["utc"], "end utc") - started_at).total_seconds() if ended else None

    edges = [0, *offsets, window_end]
    covered, gaps = 0, []
    for left, right in zip(edges, edges[1:]):
        if right - left <= max_gap_ns:
            covered += right - left
        else:
            gaps.append(
                {
                    "class": "TELEMETRY_GAP",
                    "startOffsetSeconds": round(left / _NS, 3),
                    "seconds": round((right - left) / _NS, 3),
                }
            )
    coverage_ppm = min(1_000_000, covered * 1_000_000 // window_end) if window_end > 0 else 0

    per_target = {}
    for alias in aliases:
        failures, longest, run_start = 0, 0, None
        for sample in samples:
            if not sample["probes"][alias]["ok"]:
                failures += 1
                if run_start is None:
                    run_start = sample["monoOffsetNs"]
            elif run_start is not None:
                # Observed unreachable span: first failed sample to the next reachable sample.
                longest = max(longest, sample["monoOffsetNs"] - run_start)
                run_start = None
        if run_start is not None:  # still unreachable at the end: span to the window end
            longest = max(longest, window_end - run_start)
        meta = next(t for t in header["targets"] if t["alias"] == alias)
        per_target[alias] = {
            "probes": len(samples),
            "reachable": len(samples) - failures,
            "unreachable": failures,
            "longestUnreachableSeconds": round(longest / _NS, 3),
            "measurementEligible": meta["measurementEligible"],
            "coLocatedWithControlPlane": meta["coLocatedWithControlPlane"],
        }

    preregistered = (
        all(header[key] == value for key, value in PREREGISTERED.items())
        and header["progressPolicy"]["intervalSeconds"] == PROGRESS_INTERVAL_SECONDS
    )
    publishable = (
        complete
        and preregistered
        and window_end >= QUALIFYING_WINDOW_SECONDS * _NS
        and utc_window is not None
        and utc_window >= QUALIFYING_WINDOW_SECONDS
    )
    reasons = []
    if not ended:
        reasons.append("truncated-tail" if truncated else "no-end-record")
    elif ended_early:
        reasons.append("ended-before-planned-duration")
    if not preregistered:
        reasons.append("header-differs-from-preregistration")
    if ended and window_end < QUALIFYING_WINDOW_SECONDS * _NS:
        reasons.append("monotonic-window-under-24h")
    if utc_window is not None and utc_window < QUALIFYING_WINDOW_SECONDS:
        reasons.append("utc-window-under-24h")
    divergence = max((abs(s["wallMinusMonoNs"]) for s in samples), default=0)
    summary = {
        "schemaVersion": SCHEMA_VERSION,
        "kind": KIND,
        "inventoryRevision": header["inventoryRevision"],
        "observerHostAlias": header["observerHostAlias"],
        "selfObserved": header["selfObserved"],
        "selfObservedTargetAlias": header["selfObservedTargetAlias"],
        "independentExternalObservation": header["independentExternalObservation"],
        "limitations": _limitations(header),
        "heartbeatReader": header["heartbeatReader"],
        "serviceAlias": header["serviceAlias"],
        "progressPolicy": header["progressPolicy"],
        "startedAt": header["startedAt"],
        "finishedAt": end["utc"] if ended else None,
        "complete": complete,
        "endedEarly": ended_early,
        "truncatedTail": truncated,
        "plannedDurationSeconds": header["durationSeconds"],
        "windowSeconds": round(window_end / _NS, 3),
        "utcWindowSeconds": round(utc_window, 6) if utc_window is not None else None,
        "cadenceSeconds": header["cadenceSeconds"],
        "maxGapSeconds": header["maxGapSeconds"],
        "connectTimeoutSeconds": header["connectTimeoutSeconds"],
        "preregistered": preregistered,
        "publishable": publishable,
        "notPublishableReasons": [] if publishable else reasons,
        "sampleCount": len(samples),
        "coveredSeconds": round(covered / _NS, 3),
        "coveragePpm": coverage_ppm,
        "gaps": gaps,
        "maxWallMinusMonotonicMillis": round(divergence / 1_000_000, 3),
        "targets": per_target,
        "registeredNodeCount": len(aliases),
        "cpIndependentWorkerHostCount": sum(t["measurementEligible"] for t in header["targets"]),
        "cpColocatedNodeCount": sum(t["coLocatedWithControlPlane"] for t in header["targets"]),
        "samplesSha256": digest,
        "nonDisruptive": True,
        "faultInjection": False,
        "acceptanceClaim": False,
        "redacted": True,
    }
    if publishable:
        summary["receipt"] = {
            "kind": KIND,
            "inventoryRevision": header["inventoryRevision"],
            "coveragePpm": coverage_ppm,
            "redacted": True,
            "selfObserved": header["selfObserved"],
            "selfObservedTargetAlias": header["selfObservedTargetAlias"],
            "independentExternalObservation": header["independentExternalObservation"],
            "samplesSha256": digest,
            "observerHostAlias": header["observerHostAlias"],
        }
    return summary


def _observed_offset(parsed: _Parsed) -> int:
    if parsed.end is not None:
        return parsed.end["monoOffsetNs"]
    if parsed.samples:
        return parsed.samples[-1]["monoOffsetNs"]
    return 0


def progress(path: Path) -> dict[str, Any]:
    """Return an ad-hoc exact byte-prefix receipt that cannot close a scheduled interval."""

    parsed = _parse(path.read_bytes())
    offset = _observed_offset(parsed)
    interval_ns = parsed.header["progressPolicy"]["intervalSeconds"] * _NS
    interval_end = (offset // interval_ns) * interval_ns
    return {
        **_record_identity(parsed.header),
        "intervalEndMonoOffsetNs": interval_end or None,
        "monoOffsetNs": offset,
        "writtenMonoOffsetNs": None,
        "writtenUtc": None,
        "sampleUtc": parsed.samples[-1]["utc"] if parsed.samples else None,
        "timing": "ad-hoc",
        "bytes": parsed.size,
        "sha256": parsed.digest,
        "sampleCount": len(parsed.samples),
        "interval": None,
    }


_WRITTEN_UTC_TOLERANCE = timedelta(seconds=1)


def _check_written(
    header: dict[str, Any],
    record: dict[str, Any],
    sample: dict[str, Any],
    following: dict[str, Any] | None,
    previous_written: int,
    started_at: datetime,
) -> None:
    """Refuse a write time that its own sample, the next sample and its UTC do not support."""

    written = record["writtenMonoOffsetNs"]
    if written <= previous_written:
        raise ObserverInputError("progress write offsets must strictly increase")
    # The next sample (or the end record) is taken after the write; a coarse clock may give it
    # the same reading, never an earlier one.
    if following is not None and written > following["monoOffsetNs"]:
        raise ObserverInputError("progress write offset is not before the next sample")
    written_utc = _canonical_utc(record["writtenUtc"])
    if written_utc is None or written_utc != record["writtenUtc"]:
        raise ObserverInputError("progress write time is malformed")
    stamped = _parse_utc(written_utc, "progress writtenUtc")
    # The wall clock may step between two samples, so either sample's wall-minus-monotonic offset
    # may apply to the write; nothing else may.
    offsets = {sample["wallMinusMonoNs"]}
    if following is not None and "wallMinusMonoNs" in following:
        offsets.add(following["wallMinusMonoNs"])
    if not any(
        abs(stamped - (started_at + timedelta(microseconds=(written + offset) / 1_000)))
        <= _WRITTEN_UTC_TOLERANCE
        for offset in offsets
    ):
        raise ObserverInputError("progress write time does not match its write offset")


def verify_progress(
    samples_path: Path, progress_log: Path, *, now: datetime | None = None
) -> dict[str, Any]:
    """Recompute every ten-minute record from the original samples.

    Record integrity (``status``) and service health (``serviceHealth``) are reported separately.
    ``verified`` is True only for a finished window whose every elapsed interval has an on-time
    record; a window without an end record is ``IN_PROGRESS`` or, once its last sample is older
    than ``maxGapSeconds`` by ``now``, ``STALLED``.

    A record's write time is bound to the samples around it: ``writtenMonoOffsetNs`` must lie
    between its own sample and the next sample (or the end record), and ``writtenUtc`` must agree
    with it on the samples' own wall-minus-monotonic offset; otherwise the log is refused. The
    observer takes the next sample right after writing a record, so an on-time label whose next
    sample came more than ``maxGapSeconds`` after the record's sample cannot be proven and is not
    counted as on time. Editing every value together on the observer host is not detectable here;
    ``recordSha256`` lists each record's line hash for comparison with the hashes posted during
    the run.
    """

    raw = samples_path.read_bytes()  # one read: the summary, prefixes and records share it
    parsed = _parse(raw)
    summary = _summarize(parsed)
    header, samples, end, raw_size = parsed.header, parsed.samples, parsed.end, parsed.size
    policy = header["progressPolicy"]
    interval_ns = policy["intervalSeconds"] * _NS
    observed_offset = _observed_offset(parsed)
    expected_count = observed_offset // interval_ns
    started_at = _parse_utc(header["startedAt"], "header startedAt")
    offsets = [s["monoOffsetNs"] for s in samples]
    record_index = {position: index for index, position in enumerate(parsed.line_ends)}
    identity = _record_identity(header)

    def interval_description(boundary: int) -> dict[str, Any]:
        start = boundary - interval_ns
        return {
            "interval": boundary // interval_ns,
            "startOffsetSeconds": start // _NS,
            "endOffsetSeconds": boundary // _NS,
            # Estimated from startedAt plus monotonic elapsed time; a wall-clock step is not
            # reflected here (see the samples' wallMinusMonoNs).
            "startUtc": _utc(started_at.timestamp() + start / _NS),
            "endUtc": _utc(started_at.timestamp() + boundary / _NS),
        }

    try:
        lines = progress_log.read_text(encoding="utf-8").splitlines()
        records = [json.loads(line) for line in lines]
    except json.JSONDecodeError:
        raise ObserverInputError("progress log has a malformed record") from None
    previous_bytes = previous_offset = previous_count = previous_interval = previous_written = 0
    carry, carried = _new_carry(header), 0  # failure runs that start before a record's window
    hasher, hashed = hashlib.sha256(), 0
    seen_intervals: set[int] = set()
    on_time_intervals: set[int] = set()
    late_intervals: set[int] = set()
    ad_hoc_intervals: set[int] = set()
    unproven_intervals: set[int] = set()
    interval_abnormal: dict[int, dict[str, int]] = {}
    interval_status: dict[int, tuple[str, list[str]]] = {}
    record_hashes: list[dict[str, Any]] = []
    for line, record in zip(lines, records):
        if not isinstance(record, dict) or set(record) != _PROGRESS_KEYS:
            raise ObserverInputError("progress record does not have the exact key set")
        if any(record[key] != value for key, value in identity.items()):
            raise ObserverInputError("progress record is not bound to the final samples")
        if not all(
            _is_int(record[key]) and record[key] >= 0
            for key in ("monoOffsetNs", "bytes", "sampleCount")
        ):
            raise ObserverInputError("progress offsets, bytes and sample count must be nonnegative integers")
        interval_end = record["intervalEndMonoOffsetNs"]
        timing = record["timing"]
        if timing not in {"on-time", "late", "ad-hoc"}:
            raise ObserverInputError("progress timing must be on-time, late or ad-hoc")
        if interval_end is not None and (
            not _is_int(interval_end) or interval_end <= 0 or interval_end % interval_ns
        ):
            raise ObserverInputError("progress interval end must be a positive interval boundary")
        scheduled = timing != "ad-hoc"
        written = record["writtenMonoOffsetNs"]
        if scheduled and (
            interval_end is None
            or not _is_int(written)
            or written < record["monoOffsetNs"]
            or record["interval"] is None
        ):
            raise ObserverInputError(
                "scheduled progress record requires an interval end, write offset and summary"
            )
        if not scheduled and (
            written is not None
            or record["writtenUtc"] is not None
            or record["interval"] is not None
            or interval_end != ((record["monoOffsetNs"] // interval_ns) * interval_ns or None)
        ):
            raise ObserverInputError("ad-hoc progress record has an inconsistent interval end")
        if interval_end is not None:
            if interval_end in seen_intervals:
                raise ObserverInputError("progress interval is duplicated")
            if interval_end <= previous_interval:
                raise ObserverInputError("progress intervals must strictly increase")
            if interval_end > observed_offset:
                raise ObserverInputError("progress interval exceeds the observed window")
            seen_intervals.add(interval_end)
            previous_interval = interval_end
        if not isinstance(record["sha256"], str) or not re.fullmatch(
            r"[0-9a-f]{64}", record["sha256"]
        ):
            raise ObserverInputError("progress prefix hash is malformed")
        byte_count = record["bytes"]
        if byte_count <= previous_bytes or byte_count > raw_size:
            raise ObserverInputError("progress byte offsets must strictly increase within final samples")
        if record["monoOffsetNs"] <= previous_offset:
            raise ObserverInputError("progress monotonic offsets must strictly increase")
        if record["sampleCount"] < previous_count:
            raise ObserverInputError("progress sample counts must not decrease")
        hasher.update(raw[hashed:byte_count])  # one pass over the samples for all records
        hashed = byte_count
        if hasher.copy().hexdigest() != record["sha256"]:
            raise ObserverInputError("progress hash does not match the original sample prefix")
        index = record_index.get(byte_count)
        if index is None:
            raise ObserverInputError("progress byte offset does not end on an original record")
        includes_end = end is not None and index == len(parsed.line_ends) - 1
        count = index - 1 if includes_end else index
        if count != record["sampleCount"]:
            raise ObserverInputError("progress sample count does not match the original sample prefix")
        if includes_end:
            prefix_offset = end["monoOffsetNs"]
        else:
            prefix_offset = offsets[count - 1] if count else 0
        if prefix_offset != record["monoOffsetNs"]:
            raise ObserverInputError("progress offset does not match the original sample prefix")
        if record["sampleUtc"] != (samples[count - 1]["utc"] if count else None):
            raise ObserverInputError("progress sample time does not match the original sample prefix")
        if scheduled:
            if includes_end or count == 0:
                raise ObserverInputError("scheduled progress record must end on a sample")
            sample = samples[count - 1]
            following = samples[count] if count < len(samples) else end
            _check_written(header, record, sample, following, previous_written, started_at)
            previous_written = written
            if sample["monoOffsetNs"] < interval_end or (
                count > 1 and offsets[count - 2] >= interval_end
            ):
                raise ObserverInputError(
                    "scheduled progress record must follow the first sample after its boundary"
                )
            first = bisect.bisect_right(offsets, interval_end - interval_ns)
            if first < carried:
                raise ObserverInputError("scheduled progress records must not overlap backwards")
            _advance_carry(header, carry, samples[carried:first])
            carried = first
            expected = _scheduled_record(
                header,
                boundary=interval_end,
                sample=sample,
                sample_count=count,
                byte_count=byte_count,
                sha256=record["sha256"],
                written_ns=written,
                written_utc=record["writtenUtc"],
                window=samples[first:count],
                previous_offset=offsets[first - 1] if first else 0,
                carry=copy.deepcopy(carry),
            )
            if expected["timing"] != timing:
                raise ObserverInputError("progress timing label contradicts the 60-second on-time rule")
            if expected["interval"] != record["interval"]:
                raise ObserverInputError(
                    "progress interval summary does not match the original samples"
                )
            interval_status[interval_end] = (
                record["interval"]["status"],
                record["interval"]["reasons"],
            )
            interval_abnormal[interval_end] = {
                alias: row["abnormalSamples"] for alias, row in record["interval"]["devices"].items()
            }
            if (
                timing == "on-time"
                and following is not None
                and following["monoOffsetNs"] - sample["monoOffsetNs"]
                > header["maxGapSeconds"] * _NS
            ):
                # The writer samples again right after a record; a long silence after an
                # "on-time" record means its write time cannot be shown from the samples.
                unproven_intervals.add(interval_end)
            elif timing == "on-time":
                on_time_intervals.add(interval_end)
            else:
                late_intervals.add(interval_end)
            record_hashes.append(
                {
                    "interval": interval_end // interval_ns,
                    "recordSha256": hashlib.sha256(line.encode("utf-8")).hexdigest(),
                }
            )
        elif interval_end is not None:
            ad_hoc_intervals.add(interval_end)
        previous_bytes = byte_count
        previous_offset = record["monoOffsetNs"]
        previous_count = record["sampleCount"]

    boundaries = [index * interval_ns for index in range(1, expected_count + 1)]
    missing = [boundary for boundary in boundaries if boundary not in on_time_intervals]
    last_contiguous = 0
    for boundary in boundaries:
        if boundary not in on_time_intervals:
            break
        last_contiguous = boundary
    if missing:
        status = "INCOMPLETE"
    elif end is None:
        last_utc = samples[-1]["utc"] if samples else header["startedAt"]
        current = now if now is not None else datetime.now(timezone.utc)
        idle = (current - _parse_utc(last_utc, "last sample utc")).total_seconds()
        status = "STALLED" if idle > header["maxGapSeconds"] else "IN_PROGRESS"
    elif summary["endedEarly"]:
        status = "ENDED_EARLY"
    else:
        status = "OK"

    def described(boundaries: Iterable[int]) -> list[dict[str, Any]]:
        return [
            {**interval_description(b), "reasons": interval_status[b][1]} for b in boundaries
        ]

    unhealthy = sorted(b for b, (s, _) in interval_status.items() if s == SERVICE_UNHEALTHY)
    unverified = sorted(b for b, (s, _) in interval_status.items() if s == SERVICE_UNVERIFIED)
    healthy = sorted(
        b for b in on_time_intervals if interval_status[b][0] == SERVICE_HEALTHY
    )
    last_record_sample = 0
    if expected_count:
        last_boundary = expected_count * interval_ns
        position = bisect.bisect_left(offsets, last_boundary)
        last_record_sample = offsets[position] if position < len(offsets) else observed_offset
    totals, window_unhealthy, window_unverified = _window_totals(
        header, samples, end, last_record_sample
    )
    if unhealthy or window_unhealthy:
        health = SERVICE_UNHEALTHY
    elif unverified or window_unverified:
        health = SERVICE_UNVERIFIED
    elif expected_count == 0:
        health = "NOT_ASSESSED"
    elif len(healthy) < expected_count:
        health = "PARTIAL"
    else:
        health = SERVICE_HEALTHY
    return {
        "verified": status == "OK",
        "verifiedSoFar": not missing,
        "status": status,
        "progressRecords": len(records),
        "expectedIntervals": expected_count,
        "verifiedIntervals": len(on_time_intervals),
        "missingIntervals": [interval_description(boundary) for boundary in missing],
        "lateIntervals": [interval_description(boundary) for boundary in sorted(late_intervals)],
        "unprovenOnTimeIntervals": [
            interval_description(boundary) for boundary in sorted(unproven_intervals)
        ],
        "adHocIntervals": [
            interval_description(boundary) for boundary in sorted(ad_hoc_intervals)
        ],
        "lastVerifiedContiguousInterval": (
            interval_description(last_contiguous) if last_contiguous else None
        ),
        "lastVerifiedContiguousIntervalEndOffsetSeconds": last_contiguous // _NS,
        "lastVerifiedContiguousIntervalEndUtc": (
            _utc(started_at.timestamp() + last_contiguous / _NS) if last_contiguous else None
        ),
        "serviceHealth": {
            "status": health,
            "healthyIntervals": len(healthy),
            "unhealthyIntervals": described(unhealthy),
            "unverifiedIntervals": described(unverified),
            "windowReasons": sorted(window_unhealthy + window_unverified),
            "devices": totals,
            "intervalAbnormalSamples": [
                {**interval_description(b), "status": interval_status[b][0], "devices": counts}
                for b, counts in sorted(interval_abnormal.items())
            ],
        },
        "recordSha256": record_hashes,
        "progressPolicy": policy,
        "heartbeatReader": header["heartbeatReader"],
        "selfObserved": header["selfObserved"],
        "selfObservedTargetAlias": header["selfObservedTargetAlias"],
        "independentExternalObservation": header["independentExternalObservation"],
        "limitations": identity["limitations"],
        "sampleCount": summary["sampleCount"],
        "samplesSha256": summary["samplesSha256"],
    }


def verify_exit_code(result: dict[str, Any]) -> int:
    if result["status"] == "IN_PROGRESS":
        return 5
    if result["status"] != "OK":
        return 3
    return 0 if result["serviceHealth"]["status"] == SERVICE_HEALTHY else 1


def exit_code(summary: dict[str, Any]) -> int:
    """Continuity only. The final verdict is final_exit_code, which also needs verify_progress."""
    if not summary["complete"]:
        return 3
    if not summary["publishable"]:
        return 4
    return 0 if summary["coveragePpm"] >= COVERAGE_THRESHOLD_PPM else 1


def final_exit_code(summary: dict[str, Any], verification: dict[str, Any]) -> int:
    if not summary["complete"] or verification["status"] != "OK":
        return 3
    if not summary["publishable"]:
        return 4
    if (
        summary["coveragePpm"] < COVERAGE_THRESHOLD_PPM
        or verification["serviceHealth"]["status"] != SERVICE_HEALTHY
    ):
        return 1
    return 0


def _write_new(path: Path, payload: dict[str, Any]) -> None:
    with path.open("x", encoding="utf-8", newline="\n") as handle:
        handle.write(json.dumps(payload, indent=1, sort_keys=True) + "\n")


def _publish(summary: dict[str, Any], summary_path: Path, diagnostic_path: Path) -> Path:
    """Only a publishable window gets a summary file with a receipt; anything else is a diagnostic."""
    target = summary_path if summary["publishable"] else diagnostic_path
    _write_new(target, summary)
    return target


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    sub = parser.add_subparsers(dest="command", required=True)
    run = sub.add_parser("run", help="observe for the window and write samples plus summary")
    run.add_argument(
        "--targets", type=Path, required=True, help="private targets JSON (never copied)"
    )
    run.add_argument("--out-dir", type=Path, required=True)
    run.add_argument("--label", required=True)
    run.add_argument("--duration-seconds", type=int, default=DEFAULT_DURATION_SECONDS)
    run.add_argument("--cadence-seconds", type=int, default=DEFAULT_CADENCE_SECONDS)
    run.add_argument("--max-gap-seconds", type=int, default=DEFAULT_MAX_GAP_SECONDS)
    run.add_argument("--connect-timeout", type=float, default=DEFAULT_CONNECT_TIMEOUT_SECONDS)
    run.add_argument(
        "--progress-log",
        type=Path,
        required=True,
        help="separate JSONL file for the ten-minute records; the final verdict needs it",
    )
    run.add_argument(
        "--allow-self-target",
        metavar="ALIAS",
        help="owner-approved exception: permit exactly this one own-host target",
    )
    run.add_argument(
        "--heartbeat-reader",
        type=Path,
        help="private API reader JSON (tokenUrl, apiBaseUrl, projectId, clientId, "
        "clientSecretFile, caFile, nodes); never copied. Without it every heartbeat is UNVERIFIED",
    )
    check = sub.add_parser(
        "summarize", help="revalidate samples and ten-minute records and recompute the verdict"
    )
    check.add_argument("--samples", type=Path, required=True)
    check.add_argument("--progress-log", type=Path, required=True)
    check.add_argument(
        "--out",
        type=Path,
        help="summary path; a non-publishable window is written as "
        "<out stem>.diagnostic.json instead",
    )
    current = sub.add_parser("progress", help="print the current samples byte-prefix receipt")
    current.add_argument("--samples", type=Path, required=True)
    verify = sub.add_parser(
        "verify-progress", help="recompute the ten-minute records from the original samples"
    )
    verify.add_argument("--samples", type=Path, required=True)
    verify.add_argument("--progress-log", type=Path, required=True)
    args = parser.parse_args(argv)
    try:
        if args.command == "progress":
            print(json.dumps(progress(args.samples), sort_keys=True, separators=(",", ":")))
            return 0
        if args.command == "verify-progress":
            result = verify_progress(args.samples, args.progress_log)
            print(json.dumps(result, sort_keys=True, separators=(",", ":")))
            return verify_exit_code(result)
        if args.command == "summarize":
            summary = summarize(args.samples)
            verification = verify_progress(args.samples, args.progress_log)
            if args.out:
                diagnostic = args.out.with_name(args.out.stem + ".diagnostic.json")
                if args.out.exists() or diagnostic.exists():
                    raise ObserverInputError("output paths must not already exist")
                _publish(summary, args.out, diagnostic)
        else:
            if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{0,63}", args.label):
                raise ObserverInputError("label must be a safe file name")
            plan = load_plan(
                json.loads(args.targets.read_text(encoding="utf-8")),
                local_addresses=local_host_addresses(),
                resolver=dns_resolver,
                self_observed_target=args.allow_self_target,
                cadence_seconds=args.cadence_seconds,
                max_gap_seconds=args.max_gap_seconds,
                connect_timeout=args.connect_timeout,
                duration_seconds=args.duration_seconds,
            )
            reader: HeartbeatReader = UnconfiguredHeartbeatReader()
            if args.heartbeat_reader is not None:
                reader = ApiHeartbeatReader(
                    load_reader_config(
                        json.loads(args.heartbeat_reader.read_text(encoding="utf-8")),
                        tuple(t.alias for t in plan.targets),
                    )
                )
            samples = args.out_dir / f"{args.label}.samples.jsonl"
            summary_path = args.out_dir / f"{args.label}.summary.json"
            diagnostic_path = args.out_dir / f"{args.label}.diagnostic.json"
            outputs = [samples, summary_path, diagnostic_path, args.progress_log]
            if len({path.resolve() for path in outputs}) != len(outputs):
                raise ObserverInputError("output paths must be distinct")
            if any(p.exists() for p in outputs):
                raise ObserverInputError("output paths must not already exist")
            args.out_dir.mkdir(parents=True, exist_ok=True)
            args.progress_log.parent.mkdir(parents=True, exist_ok=True)
            with args.progress_log.open("x", encoding="utf-8", newline="\n") as handle:

                def emit(record: dict[str, Any]) -> None:
                    handle.write(json.dumps(record, sort_keys=True, separators=(",", ":")) + "\n")
                    handle.flush()
                    os.fsync(handle.fileno())

                try:
                    Observer(plan, heartbeat_reader=reader).run(samples, progress=emit)
                except KeyboardInterrupt:
                    # An interrupted window has no end record; it can never exit 0.
                    print("observer interrupted: the window is incomplete", file=sys.stderr)
                    return 3
            summary = summarize(samples)
            verification = verify_progress(samples, args.progress_log)
            _publish(summary, summary_path, diagnostic_path)
    except (ObserverInputError, OSError, json.JSONDecodeError, KeyError, TypeError) as error:
        message = str(error) if isinstance(error, ObserverInputError) else type(error).__name__
        print(f"observer refused: {message}", file=sys.stderr)
        return 2
    print(
        json.dumps(
            {
                **{
                    key: summary[key]
                    for key in (
                        "complete",
                        "publishable",
                        "windowSeconds",
                        "coveragePpm",
                        "sampleCount",
                        "selfObserved",
                    )
                },
                "recordIntegrity": verification["status"],
                "serviceHealth": verification["serviceHealth"]["status"],
                "limitations": verification["limitations"],
            }
        )
    )
    return final_exit_code(summary, verification)


if __name__ == "__main__":
    raise SystemExit(main())
