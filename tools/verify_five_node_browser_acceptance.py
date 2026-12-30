"""Repeatable operator-invoked browser acceptance check for the five physical nodes.

Features:
- Accepts configured expected five distinct physical node IDs and project scope
  (never invents IDs in live mode).
- Exercises the deployed portal UI components (`Header` /gateway-healthz,
  `ClusterOverview` / `CanonicalClusterResources`, `Login` OIDC screen) and
  canonical adapters (`observedNode`, `joinDashboardResources`).
- Checks fresh per-node resource observations (CPU, memory, heartbeat) via
  strict ISO timestamp validation from intercepted wire JSON and DOM
  `서버 관측:` timestamps, and requires repeated advancing observations for
  live polling acceptance by default (`--min-polls 2`).
- Captures card loss on continuous polling and transient gateway/resource
  failures using an ancestor-aware MutationObserver + DOM connectivity check.
- Distinguishes PREREQUISITES_MISSING, AUTHENTICATION_REQUIRED,
  INCOMPLETE_FLEET, FAIL, and PASS cleanly (no false pass; `--expect-status`
  is strictly limited to `--fixture-mode`).
- Strict evidence hygiene: strips credentials, tokens, JWTs, cookies,
  basic-auth userinfo, and sensitive query parameters while preserving a
  narrow allowlist of safe integer/boolean telemetry counters.
- Records source revision and tool SHA-256 provenance in every report.
- Supports both live operator targets and hermetic real-Vite/React hosted
  fixture replay (`--fixture-mode`). Note: `--fixture-mode` mounts real portal
  UI components and adapters via the isolated `FiveNodeReplay` harness (which
  owns its own polling loop and 401->Login routing); full `App.tsx` OIDC
  session/project routing is verified separately by unit tests and live runs.
"""

from __future__ import annotations

import argparse
from datetime import datetime, timedelta, timezone
import hashlib
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import re
import shutil
import signal
import socket
import subprocess
import sys
import threading
import time
from typing import Any, Callable, Dict, List, Optional, Set, Tuple
from urllib.parse import parse_qsl, urlencode, urlsplit
from urllib.request import urlopen

ROOT = Path(__file__).resolve().parents[1]
WEB_DIR = ROOT / "apps" / "web"

VALID_STATUSES: Tuple[str, ...] = (
    "PASS",
    "FAIL",
    "PREREQUISITES_MISSING",
    "AUTHENTICATION_REQUIRED",
    "INCOMPLETE_FLEET",
)

# Narrow allowlist of strictly non-secret integer/boolean telemetry counters
# whose key names would otherwise match `_SENSITIVE_KEY_RE`.
_SAFE_TELEMETRY_KEYS = frozenset(
    {
        "unauthorizedResponseCount",
        "fixtureHealthHeaderLeakCount",
    }
)

_NODE_ID_RE = re.compile(r"^nod_[A-Za-z0-9_-]+$")
_SENSITIVE_KEY_RE = re.compile(
    r"(?i)(token|auth|cookie|secret|password|credential|bearer|session_id|api_key|apikey|private_key)"
)
_SENSITIVE_QUERY_KEY_RE = re.compile(
    r"(?i)^(code|state|nonce|token|access_token|id_token|refresh_token|session|session_id|auth|key|api_key|password|secret)$"
)
_JWT_RE = re.compile(r"\beyJ[A-Za-z0-9_-]{8,}\.eyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\b")
_BEARER_RE = re.compile(r"(?i)\bbearer\s+[A-Za-z0-9._~+/=-]+")
_URL_USERINFO_RE = re.compile(r"(https?://)([^/@\s]+)@")
_ISO_TS_RE = re.compile(
    r"\d{4}-\d{2}-\d{2}[Tt]\d{2}:\d{2}:\d{2}(?:\.\d+)?(?:[Zz]|[+-]\d{2}:\d{2})"
)
_NODES_PATH_RE = re.compile(r"/v1/projects/([^/?#]+)/nodes/?$")
_RESOURCE_USAGE_PATH_RE = re.compile(r"/v1/projects/([^/?#]+)/nodes/([^/?#]+)/resource-usage/?$")

# Explicit isolated fixture IDs (valid 26-char Crockford Base32 ULIDs, never real PC IDs)
FIXTURE_FIVE_NODE_IDS = [
    "nod_01M6PC1F1XTVRE000000000001",
    "nod_01M6PC2F1XTVRE000000000002",
    "nod_01M6PC3F1XTVRE000000000003",
    "nod_01M6PC4F1XTVRE000000000004",
    "nod_01M6PC5F1XTVRE000000000005",
]
FIXTURE_PROJECT_ID = "prj_01M6NDBHVD2DZQ1Q38DCKN1XE3"

_CROCKFORD_ALPHABET = "0123456789ABCDEFGHJKMNPQRSTVWXYZ"


def _fixture_resource_id(index: int, kind_tag: str) -> str:
    """Return a deterministic valid res_<26 Crockford Base32 chars> fixture ID."""
    tag = "".join(ch for ch in kind_tag.upper() if ch in _CROCKFORD_ALPHABET)[:4].ljust(4, "0")
    suffix = f"{index + 1:02d}".rjust(2, "0")
    core = f"01M6F1XTVRE{tag}000000000{suffix}"
    return f"res_{core[:26]}"


def validate_five_node_acceptance_config(
    expected_nodes: List[str], project_id: str
) -> Dict[str, Any]:
    """Strictly validate the expected five physical node IDs and project configuration."""
    errors: List[str] = []
    cleaned_project = project_id.strip() if isinstance(project_id, str) else ""
    if not cleaned_project:
        errors.append("project_id must be a non-empty string")

    cleaned_nodes = [n.strip() for n in expected_nodes if isinstance(n, str) and n.strip()]
    if len(cleaned_nodes) != 5:
        errors.append(f"Expected exactly 5 distinct physical node IDs, got {len(cleaned_nodes)}")

    duplicates = {nid for nid in cleaned_nodes if cleaned_nodes.count(nid) > 1}
    if duplicates:
        errors.append(f"Duplicate node IDs specified: {sorted(duplicates)}")

    invalid_ids = [nid for nid in cleaned_nodes if not _NODE_ID_RE.fullmatch(nid)]
    if invalid_ids:
        errors.append(f"Invalid node ID format (must match nod_...): {invalid_ids}")

    if errors:
        return {
            "valid": False,
            "status": "PREREQUISITES_MISSING",
            "errors": errors,
            "expectedNodes": cleaned_nodes,
            "projectId": cleaned_project,
        }

    return {
        "valid": True,
        "status": "CONFIG_VALID",
        "errors": [],
        "expectedNodes": cleaned_nodes,
        "projectId": cleaned_project,
    }


def load_nodes_from_inventory(inventory_path: Path) -> Tuple[List[str], str]:
    """Extract expected node IDs and explicit projectId from an inventory JSON.

    Never invents a default project ID when missing.
    """
    if not inventory_path.is_file():
        raise FileNotFoundError(f"Inventory file not found: {inventory_path}")
    data = json.loads(inventory_path.read_text(encoding="utf-8"))
    nodes = [
        str(n["nodeId"]).strip()
        for n in data.get("nodes", [])
        if isinstance(n, dict) and n.get("nodeId")
    ]
    raw_project = data.get("projectId")
    project = str(raw_project).strip() if isinstance(raw_project, str) and raw_project.strip() else ""
    return nodes, project


_URL_RE = re.compile(r"https?://[^\s)\"'<>]+")


def _sanitize_single_url(url: str) -> str:
    """Strip userinfo and sensitive query parameters from a single URL."""
    try:
        parts = urlsplit(url)
        netloc = parts.netloc
        if "@" in netloc:
            _, host_part = netloc.rsplit("@", 1)
            netloc = f"[REDACTED_USERINFO]@{host_part}"
        query = parts.query
        if query:
            pairs = parse_qsl(query, keep_blank_values=True)
            cleaned_pairs = [
                (k, "[REDACTED]" if _SENSITIVE_QUERY_KEY_RE.fullmatch(k) else v)
                for k, v in pairs
            ]
            query = urlencode(cleaned_pairs)
        rebuilt = f"{parts.scheme}://{netloc}{parts.path}"
        if query:
            rebuilt += f"?{query}"
        if parts.fragment:
            rebuilt += f"#{parts.fragment}"
        return rebuilt
    except Exception:
        return _URL_USERINFO_RE.sub(r"\1[REDACTED_USERINFO]@", url)


_PROVIDER_TOKEN_RE = re.compile(
    r"(?i)(?:(?:gh[pousr]_|github_pat_)[A-Za-z0-9._~+/=-]{16,}|authorization\s*:\s*token\s+[A-Za-z0-9._~+/=-]+)"
)


def _sanitize_url_string(value: str) -> str:
    value = _PROVIDER_TOKEN_RE.sub("[REDACTED_TOKEN]", value)
    """Strip userinfo and sensitive query parameters from any URLs embedded in a string."""
    return _URL_RE.sub(lambda m: _sanitize_single_url(m.group(0)), value)


def sanitize_evidence_data(payload: Any) -> Any:
    """Recursively redact credentials, tokens, JWTs, cookies, and sensitive URL params
    while preserving a narrow allowlist of safe integer/boolean telemetry counters."""
    if isinstance(payload, dict):
        sanitized: Dict[str, Any] = {}
        for k, v in payload.items():
            key_str = str(k)
            if key_str in _SAFE_TELEMETRY_KEYS and type(v) in (int, bool):
                sanitized[k] = v
            elif _SENSITIVE_KEY_RE.search(key_str):
                sanitized[k] = "[REDACTED_CREDENTIAL]"
            else:
                sanitized[k] = sanitize_evidence_data(v)
        return sanitized
    if isinstance(payload, list):
        return [sanitize_evidence_data(item) for item in payload]
    if isinstance(payload, str):
        text = _sanitize_url_string(payload)
        text = _JWT_RE.sub("[REDACTED_JWT]", text)
        text = _BEARER_RE.sub("Bearer [REDACTED_TOKEN]", text)
        if any(
            kw in text.lower()
            for kw in ("set-cookie", "auth_token=", "access_token=", "id_token=", "refresh_token=")
        ):
            return "[REDACTED_CREDENTIAL_STRING]"
        return text
    return payload


def extract_iso_timestamps(text: Optional[str]) -> List[str]:
    """Extract all ISO-8601 timestamps with explicit timezone offsets from text."""
    if not text or not isinstance(text, str):
        return []
    return _ISO_TS_RE.findall(text)


def evaluate_heartbeat_freshness(
    heartbeat_str: Optional[str],
    now_ts: float,
    max_age_seconds: float = 60.0,
) -> Dict[str, Any]:
    """Strictly check whether a timestamp string is a fresh ISO-8601 observation.

    Never treats unparseable locale strings as fresh; callers must supply wire
    or DOM ISO timestamps (e.g. `lastHeartbeatAt`, `stateAsOf`, or `서버 관측: <ISO>`).
    """
    if not heartbeat_str or not isinstance(heartbeat_str, str):
        return {
            "fresh": False,
            "verifiable": False,
            "reason": "Heartbeat Absent or unobserved (미관측)",
            "ageSeconds": None,
        }
    lowered = heartbeat_str.lower()
    if "heartbeat absent" in lowered or "미관측" in heartbeat_str:
        return {
            "fresh": False,
            "verifiable": True,
            "reason": "Heartbeat Absent or unobserved (미관측)",
            "ageSeconds": None,
        }
    if "stale" in lowered or "이전 관측" in heartbeat_str:
        return {
            "fresh": False,
            "verifiable": True,
            "reason": "Timestamp explicitly marked stale",
            "ageSeconds": None,
        }

    candidates = extract_iso_timestamps(heartbeat_str)
    if not candidates:
        return {
            "fresh": False,
            "verifiable": False,
            "reason": "Unverifiable non-ISO timestamp (requires wire or DOM ISO observation)",
            "ageSeconds": None,
        }

    # Evaluate the most recent ISO timestamp found in the string.
    latest_age: Optional[float] = None
    for iso_candidate in candidates:
        try:
            dt = datetime.fromisoformat(iso_candidate.replace("Z", "+00:00"))
            age = now_ts - dt.timestamp()
            if latest_age is None or age < latest_age:
                latest_age = age
        except Exception:
            continue

    if latest_age is None:
        return {
            "fresh": False,
            "verifiable": False,
            "reason": "Invalid ISO timestamp format",
            "ageSeconds": None,
        }
    if latest_age < -5.0:
        return {
            "fresh": False,
            "verifiable": True,
            "reason": f"Future timestamp skew ({latest_age:.1f}s)",
            "ageSeconds": round(latest_age, 2),
        }
    if latest_age > max_age_seconds:
        return {
            "fresh": False,
            "verifiable": True,
            "reason": f"Heartbeat stale ({latest_age:.1f}s > {max_age_seconds}s)",
            "ageSeconds": round(latest_age, 2),
        }
    return {
        "fresh": True,
        "verifiable": True,
        "reason": "Fresh",
        "ageSeconds": round(latest_age, 2),
    }


def _evaluate_gateway_text(gateway_text: str) -> Dict[str, Any]:
    """Classify Header gateway indicator DOM text."""
    normalized = " ".join(gateway_text.split())
    if not normalized or normalized == "미확인":
        return {"healthy": False, "state": "unknown", "text": normalized or "미확인"}
    if "비정상 응답" in normalized:
        return {"healthy": False, "state": "degraded", "text": normalized}
    if "offline" in normalized.lower():
        return {"healthy": False, "state": "offline", "text": normalized}
    if "확인 중" in normalized:
        return {"healthy": False, "state": "loading", "text": normalized}
    if re.search(r"\b\d+\s*ms\b", normalized):
        return {"healthy": True, "state": "healthy", "text": normalized}
    return {"healthy": False, "state": "unrecognized", "text": normalized}


def start_fixture_portal_server(
    node_ids: List[str],
    project_id: str,
    scenario: str = "normal",
    mode_overrides: Optional[Dict[str, Any]] = None,
) -> Tuple[ThreadingHTTPServer, int, Dict[str, Any]]:
    """Spin up a canonical five-node Control Plane fixture API server for hosted replay.

    Conforms strictly to `NodePageResponse`, `NodeResourceUsageResponse`
    (`checkedDashboardResources`), and `/healthz` credential-stripping contracts.
    """
    state: Dict[str, Any] = {
        "health": "ok",
        "nodes": "ok",
        "resource_error_node": None,
        "stale_node": None,
        "tick": 0,
        "requests": [],
        "health_credential_leaks": 0,
    }
    if scenario == "incomplete":
        state["nodes"] = "incomplete"
    elif scenario == "unauthenticated":
        state["nodes"] = "unauthenticated"
    elif scenario == "stale-telemetry":
        state["stale_node"] = node_ids[4] if len(node_ids) >= 5 else node_ids[-1]
    elif scenario == "transient-error":
        # Starts healthy so initial 5-node mount succeeds; phase hook injects
        # live polling & gateway failures mid-window and then recovers.
        state["health"] = "ok"
        state["nodes"] = "ok"

    if mode_overrides:
        state.update(mode_overrides)

    lock = threading.Lock()
    node_index = {nid: idx for idx, nid in enumerate(node_ids)}

    class CanonicalFixtureHandler(BaseHTTPRequestHandler):
        def do_GET(self):
            path = self.path.split("?")[0]
            with lock:
                state["requests"].append(
                    {
                        "path": path,
                        "health": state["health"],
                        "nodes": state["nodes"],
                        "resourceErrorNode": state["resource_error_node"],
                        "staleNode": state["stale_node"],
                    }
                )
                health_mode = state["health"]
                nodes_mode = state["nodes"]
                err_node = state["resource_error_node"]
                stale_node = state["stale_node"]
                state["tick"] += 1
                tick = state["tick"]

            status = 200
            content_type = "application/json"
            body: str

            if path == "/healthz":
                if self.headers.get("Authorization") or self.headers.get("Cookie"):
                    with lock:
                        state["health_credential_leaks"] += 1
                    status = 500
                    body = json.dumps({"status": "error", "detail": "Health credentials leaked"})
                elif health_mode == "ok":
                    body = json.dumps({"status": "ok", "version": "five-node-canonical-fixture"})
                elif health_mode == "html":
                    content_type = "text/html; charset=utf-8"
                    body = "<!doctype html><html><body>fallback</body></html>"
                elif health_mode == "text":
                    content_type = "text/plain; charset=utf-8"
                    body = "OK"
                else:
                    status = 503
                    body = json.dumps({"status": "unavailable", "detail": "simulated gateway failure"})
            elif _NODES_PATH_RE.fullmatch(path):
                if nodes_mode == "unauthenticated":
                    status = 401
                    body = json.dumps({"detail": "Unauthorized"})
                elif nodes_mode == "error":
                    status = 503
                    body = json.dumps({"detail": "simulated cluster nodes poll failure"})
                else:
                    # In incomplete mode, omit PC1 (index 0) and PC5 (index 4)
                    active_nodes = node_ids[1:4] if nodes_mode == "incomplete" else list(node_ids)
                    now_dt = datetime.now(timezone.utc)
                    stale_dt = now_dt - timedelta(minutes=10)
                    items = []
                    for nid in active_nodes:
                        ts = stale_dt.isoformat() if nid == stale_node else now_dt.isoformat()
                        items.append(
                            {
                                "nodeId": nid,
                                "status": "online",
                                "lastHeartbeatAt": ts,
                            }
                        )
                    body = json.dumps({"items": items})
            else:
                res_match = _RESOURCE_USAGE_PATH_RE.fullmatch(path)
                if res_match:
                    nid = res_match.group(2)
                    if nodes_mode == "unauthenticated":
                        status = 401
                        body = json.dumps({"detail": "Unauthorized"})
                    elif err_node and nid == err_node:
                        status = 503
                        body = json.dumps({"detail": f"simulated resource failure for {nid}"})
                    elif nid in node_index:
                        idx = node_index[nid]
                        now_dt = datetime.now(timezone.utc)
                        obs_dt = (now_dt - timedelta(minutes=10)) if nid == stale_node else now_dt
                        obs_iso = obs_dt.isoformat()
                        # Vary reserved/spare cleanly across polls to prove live changing telemetry
                        cpu_offered = 500 + idx * 100
                        cpu_reserved = ((tick + idx) % 4) * 50
                        cpu_spare = cpu_offered - cpu_reserved
                        mem_offered = 67108864 * (idx + 1)
                        mem_reserved = ((tick + idx) % 4) * 4194304
                        mem_spare = mem_offered - mem_reserved
                        body = json.dumps(
                            {
                                "source": "execution-kernel",
                                "nodeId": nid,
                                "stateAsOf": obs_iso,
                                "resources": [
                                    {
                                        "resourceId": _fixture_resource_id(idx, "CPU"),
                                        "kind": "cpu",
                                        "unit": "millicores",
                                        "capacity": cpu_offered,
                                        "offered": cpu_offered,
                                        "reserved": cpu_reserved,
                                        "spare": cpu_spare,
                                        "measured": True,
                                        "observedAt": obs_iso,
                                    },
                                    {
                                        "resourceId": _fixture_resource_id(idx, "MEM"),
                                        "kind": "memory",
                                        "unit": "bytes",
                                        "capacity": mem_offered,
                                        "offered": mem_offered,
                                        "reserved": mem_reserved,
                                        "spare": mem_spare,
                                        "measured": True,
                                        "observedAt": obs_iso,
                                    },
                                ],
                            }
                        )
                    else:
                        status = 404
                        body = json.dumps({"detail": "Unknown fixture node"})
                else:
                    status = 404
                    body = json.dumps({"detail": "Unserved isolated fixture path"})

            body_bytes = body.encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(body_bytes)))
            self.end_headers()
            self.wfile.write(body_bytes)

        def log_message(self, *_args):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), CanonicalFixtureHandler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server, server.server_port, state


def _terminate_process_tree(child: subprocess.Popen) -> None:
    """Reliably terminate the spawned Vite server across Windows and POSIX."""
    if child.poll() is not None:
        return
    try:
        if os.name == "posix":
            os.killpg(child.pid, signal.SIGTERM)
        else:
            child.terminate()
        child.wait(timeout=10)
    except Exception:
        try:
            if os.name == "posix":
                os.killpg(child.pid, signal.SIGKILL)
            else:
                child.kill()
            child.wait(timeout=5)
        except Exception:
            pass


def launch_vite_fixture_server(
    api_port: int,
    web_dir: Path = WEB_DIR,
    startup_timeout_seconds: float = 30.0,
) -> Tuple[subprocess.Popen, str, Path]:
    """Start the real apps/web Vite server proxying /v1 and /gateway-healthz to fixture API."""
    node_bin = shutil.which("node")
    if not node_bin:
        raise RuntimeError("node executable not found on PATH for Vite fixture server")
    vite_entry = web_dir / "node_modules" / "vite" / "bin" / "vite.js"
    if not vite_entry.is_file():
        raise RuntimeError(
            f"Vite entry not found at {vite_entry}; run `npm ci` in apps/web first"
        )

    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        vite_port = probe.getsockname()[1]

    origin = f"http://127.0.0.1:{vite_port}"
    log_dir = ROOT / "artifacts" / "five-node-browser-acceptance"
    log_dir.mkdir(parents=True, exist_ok=True)
    vite_log_path = log_dir / f"vite-fixture-{vite_port}.log"

    argv = [
        node_bin,
        str(vite_entry),
        "--config",
        "vite.config.ts",
        "--host",
        "127.0.0.1",
        "--port",
        str(vite_port),
        "--strictPort",
    ]
    env = {**os.environ, "VITE_API_PROXY_TARGET": f"http://127.0.0.1:{api_port}"}
    popen_kwargs: Dict[str, Any] = {
        "cwd": str(web_dir),
        "env": env,
        "stderr": subprocess.STDOUT,
    }
    if os.name == "posix":
        popen_kwargs["start_new_session"] = True

    log_file = vite_log_path.open("wb")
    try:
        child = subprocess.Popen(argv, stdout=log_file, **popen_kwargs)
    finally:
        log_file.close()

    deadline = time.monotonic() + startup_timeout_seconds
    while True:
        if child.poll() is not None:
            tail = vite_log_path.read_text(encoding="utf-8", errors="replace")[-1500:]
            raise RuntimeError(
                f"Vite fixture server exited prematurely with code {child.returncode}: {tail}"
            )
        try:
            with urlopen(origin + "/tests/browser/five-node-acceptance.html", timeout=1.5) as resp:
                if resp.status == 200:
                    return child, origin, vite_log_path
        except OSError:
            pass
        if time.monotonic() >= deadline:
            _terminate_process_tree(child)
            tail = vite_log_path.read_text(encoding="utf-8", errors="replace")[-1500:]
            raise RuntimeError(f"Timed out waiting for Vite fixture server at {origin}: {tail}")
        time.sleep(0.15)


def compute_tool_provenance() -> Dict[str, str]:
    """Compute immutable tool digest and current Git revision for report provenance."""
    tool_path = Path(__file__).resolve()
    tool_sha256 = hashlib.sha256(tool_path.read_bytes()).hexdigest()
    try:
        rel_path = tool_path.relative_to(ROOT).as_posix()
    except ValueError:
        rel_path = tool_path.name
    source_rev = "unknown"
    try:
        proc = subprocess.run(
            ["git", "rev-parse", "HEAD"],
            cwd=str(ROOT),
            capture_output=True,
            text=True,
            timeout=5,
            check=True,
        )
        candidate = proc.stdout.strip()
        if candidate:
            source_rev = candidate
    except Exception:
        pass
    return {
        "sourceRevision": source_rev,
        "toolPath": rel_path,
        "toolSha256": tool_sha256,
    }


class FiveNodeAcceptanceRunner:
    """Orchestrates Playwright browser verification for the five physical nodes."""

    def __init__(
        self,
        expected_nodes: List[str],
        project_id: str,
        portal_url: str = "http://127.0.0.1:3100/studio",
        poll_duration_seconds: float = 15.0,
        max_age_seconds: float = 60.0,
        min_polls: int = 1,
        require_advancing_observations: Optional[bool] = None,
        is_fixture: bool = False,
        headless: bool = True,
        skip_socket_probe: bool = False,
        screenshot_path: Optional[Path] = None,
        phase_hook: Optional[Callable[[Any], Dict[str, Any]]] = None,
    ):
        self.expected_nodes = expected_nodes
        self.project_id = project_id
        self.portal_url = portal_url.rstrip("/")
        self.poll_duration_seconds = poll_duration_seconds
        self.max_age_seconds = max_age_seconds
        self.min_polls = max(1, int(min_polls))
        self.require_advancing_observations = (
            (self.min_polls >= 2)
            if require_advancing_observations is None
            else bool(require_advancing_observations)
        )
        self.is_fixture = is_fixture
        self.headless = headless
        self.skip_socket_probe = skip_socket_probe
        self.screenshot_path = screenshot_path
        self.phase_hook = phase_hook

    def run(self) -> Dict[str, Any]:
        """Execute browser acceptance check and return structured sanitized evidence receipt."""
        config_validation = validate_five_node_acceptance_config(
            self.expected_nodes, self.project_id
        )
        if not config_validation["valid"]:
            return self._build_report(
                status=config_validation["status"],
                diagnostic="; ".join(config_validation["errors"]),
                details={"validationErrors": config_validation["errors"]},
            )

        if not self.skip_socket_probe:
            try:
                parsed = urlsplit(self.portal_url)
                host = parsed.hostname or "127.0.0.1"
                port = parsed.port or (443 if parsed.scheme == "https" else 80)
                with socket.create_connection((host, port), timeout=2.0):
                    pass
            except Exception as e:
                return self._build_report(
                    status="PREREQUISITES_MISSING",
                    diagnostic=f"Portal target {self.portal_url} is unreachable: {e}",
                )

        try:
            from playwright.sync_api import sync_playwright
        except ImportError:
            return self._build_report(
                status="PREREQUISITES_MISSING",
                diagnostic="Playwright is not installed in the python environment.",
            )

        page_errors: List[str] = []
        http_errors: List[Dict[str, Any]] = []
        auth_401_urls: List[str] = []
        observed_project_ids: Set[str] = set()
        gateway_responses: List[Dict[str, Any]] = []
        wire_node_heartbeats: Dict[str, List[str]] = {}
        wire_node_usage_samples: Dict[str, List[Dict[str, Any]]] = {}

        def _handle_response(res: Any) -> None:
            try:
                raw_url = str(res.url)
                status_code = int(res.status)
                path = urlsplit(raw_url).path
            except Exception:
                return

            if status_code == 401 and (
                "/v1/session" in path or _NODES_PATH_RE.search(path) or _RESOURCE_USAGE_PATH_RE.search(path)
            ):
                auth_401_urls.append(_sanitize_url_string(raw_url))

            if status_code >= 400:
                http_errors.append({"url": _sanitize_url_string(raw_url), "status": status_code})

            if path == "/gateway-healthz":
                ct = ""
                try:
                    ct = str(res.headers.get("content-type", ""))
                except Exception:
                    pass
                ok_json = False
                if status_code == 200 and ct.split(";")[0].strip().lower() == "application/json":
                    try:
                        payload = res.json()
                        ok_json = isinstance(payload, dict) and payload.get("status") == "ok"
                    except Exception:
                        ok_json = False
                gateway_responses.append(
                    {
                        "status": status_code,
                        "contentType": ct.split(";")[0].strip().lower(),
                        "okJson": ok_json,
                    }
                )
                return

            nodes_match = _NODES_PATH_RE.search(path)
            if nodes_match:
                observed_project_ids.add(nodes_match.group(1))
                if status_code == 200:
                    try:
                        payload = res.json()
                        for item in payload.get("items", []):
                            nid = item.get("nodeId") or item.get("id")
                            hb = item.get("lastHeartbeatAt") or item.get("heartbeatAt")
                            if isinstance(nid, str) and isinstance(hb, str):
                                wire_node_heartbeats.setdefault(nid, []).append(hb)
                    except Exception:
                        pass
                return

            usage_match = _RESOURCE_USAGE_PATH_RE.search(path)
            if usage_match:
                observed_project_ids.add(usage_match.group(1))
                nid = usage_match.group(2)
                if status_code == 200:
                    try:
                        payload = res.json()
                        resources_summary = []
                        for row in payload.get("resources", []):
                            if isinstance(row, dict):
                                resources_summary.append(
                                    {
                                        "kind": row.get("kind"),
                                        "unit": row.get("unit"),
                                        "measured": row.get("measured"),
                                        "offered": row.get("offered"),
                                        "reserved": row.get("reserved"),
                                        "spare": row.get("spare"),
                                        "observedAt": row.get("observedAt"),
                                    }
                                )
                        wire_node_usage_samples.setdefault(nid, []).append(
                            {
                                "stateAsOf": payload.get("stateAsOf"),
                                "resources": resources_summary,
                            }
                        )
                    except Exception:
                        pass

        try:
            with sync_playwright() as pw:
                browser = None
                for channel in ["chrome", "msedge", None]:
                    try:
                        launch_kwargs: Dict[str, Any] = {"headless": self.headless}
                        if channel:
                            launch_kwargs["channel"] = channel
                        browser = pw.chromium.launch(**launch_kwargs)
                        break
                    except Exception:
                        continue

                if browser is None:
                    return self._build_report(
                        status="PREREQUISITES_MISSING",
                        diagnostic="No Chromium-compatible browser binary found for Playwright.",
                    )

                try:
                    page = browser.new_page(viewport={"width": 1440, "height": 1200})
                    page.on("pageerror", lambda err: page_errors.append(str(err)))
                    page.on("response", _handle_response)

                    try:
                        response = page.goto(self.portal_url, timeout=15000)
                    except Exception as e:
                        return self._build_report(
                            status="PREREQUISITES_MISSING",
                            diagnostic=f"Portal target {self.portal_url} is unreachable: {e}",
                        )

                    # Wait for either dashboard or real SaintVision OIDC login render
                    try:
                        page.wait_for_selector(
                            ",".join(
                                [
                                    '[data-testid="canonical-cluster-resources"]',
                                    '[data-testid="cluster-overview-empty-state"]',
                                    '[data-testid="cluster-overview-fetch-error"]',
                                    '[data-testid="login-error-alert"]',
                                    '[data-testid="login-form"]',
                                    'button:has-text("조직 계정으로 로그인")',
                                    'h1:has-text("SaintVision 로그인")',
                                ]
                            ),
                            timeout=10000,
                        )
                    except Exception:
                        pass

                    # 1. Distinguish authentication required (real OIDC Login.tsx + generic fallbacks)
                    current_url = str(page.url)
                    is_login_page = (
                        "/login" in current_url
                        or len(auth_401_urls) > 0
                        or (response is not None and response.status == 401)
                        or page.locator('[data-testid="login-form"]').count() > 0
                        or page.locator('[data-testid="login-error-alert"]').count() > 0
                        or page.locator('input[type="password"]').count() > 0
                        or page.locator('h1:has-text("SaintVision 로그인")').count() > 0
                        or page.locator('button:has-text("조직 계정으로 로그인")').count() > 0
                    )
                    if is_login_page:
                        return self._build_report(
                            status="AUTHENTICATION_REQUIRED",
                            diagnostic=(
                                "Portal authentication required: target presented login screen or HTTP 401. "
                                "Operator must log in with a valid OIDC session before five-node acceptance."
                            ),
                            details={
                                "loginUrl": _sanitize_url_string(current_url),
                                "unauthorizedResponseCount": len(auth_401_urls),
                            },
                        )

                    # Give initial per-node resource fan-out a moment to settle before inspecting cards
                    if self.expected_nodes:
                        try:
                            page.wait_for_selector(
                                f'[data-testid="node-item-{self.expected_nodes[0]}"]',
                                timeout=15000,
                            )
                        except Exception:
                            pass

                    # 2. Verify observed project scope if API requests were observed
                    if observed_project_ids and self.project_id not in observed_project_ids:
                        return self._build_report(
                            status="FAIL",
                            diagnostic=(
                                f"Project scope mismatch: expected project '{self.project_id}', "
                                f"but portal requested {sorted(observed_project_ids)}."
                            ),
                            details={
                                "expectedProjectId": self.project_id,
                                "observedProjectIds": sorted(observed_project_ids),
                            },
                        )

                    # 3. Inspect observed node cards (count and identity)
                    observed_nodes: Set[str] = set()
                    for nid in self.expected_nodes:
                        if page.locator(f'[data-testid="node-item-{nid}"]').count() > 0:
                            observed_nodes.add(nid)

                    missing_nodes = sorted(set(self.expected_nodes) - observed_nodes)
                    if len(observed_nodes) < 5:
                        return self._build_report(
                            status="INCOMPLETE_FLEET",
                            diagnostic=(
                                f"Incomplete physical fleet: Observed {len(observed_nodes)} of 5 expected nodes. "
                                f"Missing: {missing_nodes}"
                            ),
                            details={
                                "observedCount": len(observed_nodes),
                                "expectedCount": 5,
                                "observedNodes": sorted(observed_nodes),
                                "missingNodes": missing_nodes,
                                "observedProjectIds": sorted(observed_project_ids),
                            },
                        )

                    # 4. Install ancestor-aware MutationObserver on exact card & badge element refs
                    page.evaluate(
                        """(expectedIds) => {
                            const cards = expectedIds
                                .map(id => document.querySelector(`[data-testid="node-item-${id}"]`))
                                .filter(Boolean);
                            const badges = expectedIds
                                .map(id => document.querySelector(`[data-testid="node-status-badge-${id}"]`))
                                .filter(Boolean);
                            window.__fiveNodeTracked = { cards, badges };
                            window.__cardRecords = {
                                initialCards: cards.length,
                                initialBadges: badges.length,
                                removedNodes: 0,
                                removedDetails: []
                            };
                            const tracked = [...cards, ...badges];
                            const obs = new MutationObserver(records => {
                                for (const r of records) {
                                    for (const n of r.removedNodes) {
                                        if (n.nodeType !== 1) continue;
                                        for (const target of tracked) {
                                            if (n === target || n.contains(target)) {
                                                const tid = target.getAttribute('data-testid') || 'unknown';
                                                window.__cardRecords.removedNodes++;
                                                window.__cardRecords.removedDetails.push(tid);
                                            }
                                        }
                                    }
                                }
                            });
                            obs.observe(document.querySelector('#root') || document.body, {
                                childList: true,
                                subtree: true
                            });
                            window.__fiveNodeObserver = obs;
                        }""",
                        self.expected_nodes,
                    )

                    # 5. Observe polling window (or execute fixture fault-injection/recovery phase hook)
                    phase_evidence: Optional[Dict[str, Any]] = None
                    if self.phase_hook is not None:
                        phase_evidence = self.phase_hook(page)
                    else:
                        observe_ms = max(100, int(self.poll_duration_seconds * 1000))
                        page.wait_for_timeout(observe_ms)

                    card_loss_details = page.evaluate(
                        """() => {
                            const rec = window.__cardRecords || { initialCards: 0, initialBadges: 0, removedNodes: 0, removedDetails: [] };
                            const tracked = window.__fiveNodeTracked || { cards: [], badges: [] };
                            const cardsConnected = tracked.cards.length > 0 && tracked.cards.every(el => el.isConnected);
                            const badgesConnected = tracked.badges.length > 0 && tracked.badges.every(el => el.isConnected);
                            return { ...rec, cardsConnected, badgesConnected };
                        }"""
                    )
                    if self.screenshot_path is not None:
                        try:
                            self.screenshot_path.parent.mkdir(parents=True, exist_ok=True)
                            page.screenshot(path=str(self.screenshot_path), full_page=True)
                        except Exception:
                            pass

                    current_card_count = sum(
                        1
                        for nid in self.expected_nodes
                        if page.locator(f'[data-testid="node-item-{nid}"]').count() > 0
                    )
                    cards_connected = card_loss_details.get("cardsConnected", True)
                    badges_connected = card_loss_details.get("badgesConnected", True)
                    stable_dom = (
                        card_loss_details.get("removedNodes", 0) == 0
                        and cards_connected is True
                        and badges_connected is True
                        and current_card_count == 5
                    )

                    if not stable_dom:
                        return self._build_report(
                            status="FAIL",
                            diagnostic="Card loss detected during polling cycle!",
                            details={
                                "cardLoss": card_loss_details,
                                "currentCardCount": current_card_count,
                                "stableDOM": False,
                                "phaseEvidence": phase_evidence,
                                "pageErrors": page_errors,
                            },
                        )

                    # 6. Collect post-poll per-node telemetry, freshness, and update counts
                    now_ts = time.time()
                    node_resources_map: Dict[str, Dict[str, Any]] = {}
                    stale_nodes: List[str] = []
                    resource_error_nodes: List[str] = []
                    insufficient_poll_nodes: List[str] = []
                    non_advancing_nodes: List[str] = []

                    for nid in self.expected_nodes:
                        card_loc = page.locator(f'[data-testid="node-item-{nid}"]')
                        badge_loc = page.locator(f'[data-testid="node-status-badge-{nid}"]')
                        cpu_loc = page.locator(f'[data-testid="node-cpu-{nid}"]')
                        mem_loc = page.locator(f'[data-testid="node-memory-{nid}"]')
                        hb_loc = page.locator(f'[data-testid="node-heartbeat-{nid}"]')

                        card_text = card_loc.inner_text() if card_loc.count() > 0 else ""
                        status_text = badge_loc.inner_text() if badge_loc.count() > 0 else "UNKNOWN"
                        cpu_text = cpu_loc.inner_text() if cpu_loc.count() > 0 else "미관측"
                        mem_text = mem_loc.inner_text() if mem_loc.count() > 0 else "미관측"
                        hb_text = hb_loc.inner_text() if hb_loc.count() > 0 else "미관측 (Heartbeat Absent)"

                        # Prefer verified wire ISO timestamps, then DOM ISO timestamps (`서버 관측: <ISO>`).
                        wire_hbs = wire_node_heartbeats.get(nid, [])
                        usage_samples = wire_node_usage_samples.get(nid, [])
                        dom_resource_isos = extract_iso_timestamps(cpu_text) + extract_iso_timestamps(mem_text)

                        hb_source = wire_hbs[-1] if wire_hbs else hb_text
                        hb_freshness = evaluate_heartbeat_freshness(
                            hb_source, now_ts=now_ts, max_age_seconds=self.max_age_seconds
                        )

                        # Check resource observation freshness (from wire stateAsOf/observedAt or DOM ISO)
                        latest_usage_iso: Optional[str] = None
                        if usage_samples:
                            latest_usage_iso = usage_samples[-1].get("stateAsOf")
                        elif dom_resource_isos:
                            latest_usage_iso = dom_resource_isos[-1]

                        if latest_usage_iso is not None:
                            res_freshness = evaluate_heartbeat_freshness(
                                latest_usage_iso, now_ts=now_ts, max_age_seconds=self.max_age_seconds
                            )
                        else:
                            # If no separate resource ISO was observed, fall back to heartbeat freshness
                            res_freshness = hb_freshness

                        # Check DOM indicators for resource errors or stale/unmeasured CPU/memory
                        has_resource_error = (
                            "자원 조회 실패" in card_text
                            or "이전 관측 / stale" in cpu_text
                            or "이전 관측 / stale" in mem_text
                            or "자원 미관측" in cpu_text
                            or "자원 미관측" in mem_text
                            or ("제공" not in cpu_text)
                            or ("제공" not in mem_text)
                            or ("이전 제공" in cpu_text and "관측됨" not in cpu_text)
                            or ("이전 제공" in mem_text and "관측됨" not in mem_text)
                        )

                        observed_at_series = [
                            s.get("stateAsOf") for s in usage_samples if s.get("stateAsOf")
                        ]
                        distinct_usage_snapshots = len(
                            {json.dumps(s, sort_keys=True) for s in usage_samples}
                        )
                        distinct_heartbeats = len(set(wire_hbs))
                        poll_count = max(len(usage_samples), len(wire_hbs))
                        advancing = (
                            distinct_usage_snapshots >= 2
                            or len(set(observed_at_series)) >= 2
                            or distinct_heartbeats >= 2
                        )

                        is_fresh = bool(hb_freshness["fresh"] and res_freshness["fresh"])
                        if not is_fresh:
                            stale_nodes.append(nid)
                        if has_resource_error:
                            resource_error_nodes.append(nid)
                        if self.min_polls > 1 and poll_count < self.min_polls:
                            insufficient_poll_nodes.append(nid)
                        if self.require_advancing_observations and not advancing:
                            non_advancing_nodes.append(nid)

                        node_resources_map[nid] = {
                            "status": status_text,
                            "cpu": cpu_text,
                            "memory": mem_text,
                            "heartbeatDom": hb_text,
                            "heartbeatWireLatest": wire_hbs[-1] if wire_hbs else None,
                            "heartbeatFresh": hb_freshness["fresh"],
                            "heartbeatReason": hb_freshness["reason"],
                            "heartbeatAgeSeconds": hb_freshness["ageSeconds"],
                            "resourceFresh": res_freshness["fresh"],
                            "resourceReason": res_freshness["reason"],
                            "resourceObservedAtLatest": latest_usage_iso,
                            "resourceErrorOrUnmeasured": has_resource_error,
                            "wirePollCount": poll_count,
                            "distinctResourceSnapshots": distinct_usage_snapshots,
                            "distinctHeartbeatTimestamps": distinct_heartbeats,
                            "resourceUpdatedAcrossPolls": advancing,
                        }

                    # 7. Check Gateway health indicator (accessible title selector + fallback)
                    gateway_text = "미확인"
                    try:
                        gw_title_loc = page.locator(
                            '[title="Control Plane Gateway 실시간 RTT 지연시간"]'
                        )
                        if int(gw_title_loc.count()) > 0:
                            gateway_text = str(gw_title_loc.first.inner_text())
                        else:
                            gw_text_loc = page.locator("text=Gateway:")
                            if int(gw_text_loc.count()) > 0:
                                gateway_text = str(gw_text_loc.first.inner_text())
                    except Exception:
                        pass

                    gateway_eval = _evaluate_gateway_text(gateway_text)
                    if gateway_responses and not gateway_responses[-1]["okJson"]:
                        gateway_eval["healthy"] = False
                        gateway_eval["latestWireResponse"] = gateway_responses[-1]

                    # 8. Check cluster stale warning banner
                    stale_warning_text: Optional[str] = None
                    try:
                        stale_warning_loc = page.locator('[data-testid="cluster-stale-warning"]')
                        if int(stale_warning_loc.count()) > 0:
                            stale_warning_text = str(stale_warning_loc.first.inner_text())
                    except Exception:
                        pass

                    # 9. Fail-closed evaluation of all acceptance conditions
                    if stale_nodes:
                        return self._build_report(
                            status="FAIL",
                            diagnostic=(
                                f"Stale or unobserved telemetry detected for node(s): {stale_nodes}. "
                                "Five-node acceptance requires all five physical nodes to report verifiable fresh telemetry."
                            ),
                            details={
                                "staleNodes": stale_nodes,
                                "nodeResources": node_resources_map,
                                "stableDOM": stable_dom,
                                "cardLoss": card_loss_details,
                                "gatewayStatus": gateway_eval,
                                "staleWarning": stale_warning_text,
                                "pageErrors": page_errors,
                            },
                        )

                    if resource_error_nodes:
                        return self._build_report(
                            status="FAIL",
                            diagnostic=(
                                f"Per-node resource measurement failure or unmeasured state for node(s): {resource_error_nodes}."
                            ),
                            details={
                                "resourceErrorNodes": resource_error_nodes,
                                "nodeResources": node_resources_map,
                                "stableDOM": stable_dom,
                                "cardLoss": card_loss_details,
                                "gatewayStatus": gateway_eval,
                                "pageErrors": page_errors,
                            },
                        )

                    if stale_warning_text is not None:
                        return self._build_report(
                            status="FAIL",
                            diagnostic=f"Cluster stale warning banner is active: {stale_warning_text}",
                            details={
                                "staleWarning": stale_warning_text,
                                "nodeResources": node_resources_map,
                                "stableDOM": stable_dom,
                                "cardLoss": card_loss_details,
                                "gatewayStatus": gateway_eval,
                                "pageErrors": page_errors,
                            },
                        )

                    if not gateway_eval["healthy"]:
                        return self._build_report(
                            status="FAIL",
                            diagnostic=(
                                f"Control Plane Gateway health is not healthy: {gateway_eval['text']} "
                                f"(state={gateway_eval['state']})."
                            ),
                            details={
                                "gatewayStatus": gateway_eval,
                                "gatewayResponses": gateway_responses,
                                "nodeResources": node_resources_map,
                                "stableDOM": stable_dom,
                                "cardLoss": card_loss_details,
                                "pageErrors": page_errors,
                            },
                        )

                    if insufficient_poll_nodes:
                        return self._build_report(
                            status="FAIL",
                            diagnostic=(
                                f"Insufficient repeated poll observations (< {self.min_polls}) "
                                f"for node(s): {insufficient_poll_nodes}."
                            ),
                            details={
                                "minPollsRequired": self.min_polls,
                                "insufficientPollNodes": insufficient_poll_nodes,
                                "nodeResources": node_resources_map,
                                "stableDOM": stable_dom,
                                "cardLoss": card_loss_details,
                                "gatewayStatus": gateway_eval,
                            },
                        )

                    if non_advancing_nodes:
                        return self._build_report(
                            status="FAIL",
                            diagnostic=(
                                "Telemetry did not advance across repeated polls for node(s): "
                                f"{non_advancing_nodes}. Repeated live polling acceptance requires "
                                "advancing heartbeat or resource observations."
                            ),
                            details={
                                "minPollsRequired": self.min_polls,
                                "requireAdvancingObservations": self.require_advancing_observations,
                                "nonAdvancingNodes": non_advancing_nodes,
                                "nodeResources": node_resources_map,
                                "stableDOM": stable_dom,
                                "cardLoss": card_loss_details,
                                "gatewayStatus": gateway_eval,
                            },
                        )

                    if page_errors:
                        return self._build_report(
                            status="FAIL",
                            diagnostic=f"Uncaught browser page error(s) detected: {page_errors[0]}",
                            details={
                                "pageErrors": page_errors,
                                "httpErrors": http_errors,
                                "nodeResources": node_resources_map,
                                "stableDOM": stable_dom,
                                "cardLoss": card_loss_details,
                                "gatewayStatus": gateway_eval,
                            },
                        )

                    if self.is_fixture:
                        pass_diagnostic = (
                            "Isolated fixture replay passed: all five fixture nodes verified with "
                            "fresh synthetic telemetry, healthy fixture CP Gateway, and zero card "
                            "loss across isolated harness polling (fixtureOnly=true; not live "
                            "physical-node acceptance)."
                        )
                    elif self.min_polls >= 2 and self.require_advancing_observations:
                        pass_diagnostic = (
                            "All five physical nodes verified with fresh advancing telemetry "
                            "across repeated polls, healthy CP Gateway, and zero card loss."
                        )
                    else:
                        pass_diagnostic = (
                            "Single-poll snapshot verified for all five physical nodes with fresh "
                            "telemetry, healthy CP Gateway, and zero card loss (repeated advancing "
                            "polls not required via --min-polls 1)."
                        )

                    return self._build_report(
                        status="PASS",
                        diagnostic=pass_diagnostic,
                        details={
                            "observedCount": 5,
                            "expectedCount": 5,
                            "observedProjectIds": sorted(observed_project_ids),
                            "minPollsRequired": self.min_polls,
                            "requireAdvancingObservations": self.require_advancing_observations,
                            "nodeResources": node_resources_map,
                            "stableDOM": True,
                            "cardLossDetails": card_loss_details,
                            "gatewayStatus": gateway_eval,
                            "gatewayResponseCount": len(gateway_responses),
                            "staleWarning": stale_warning_text,
                            "phaseEvidence": phase_evidence,
                            "httpErrorCount": len(http_errors),
                            "pageErrors": page_errors,
                        },
                    )
                finally:
                    browser.close()
        except Exception as ex:
            return self._build_report(
                status="FAIL",
                diagnostic=f"Unexpected acceptance execution failure: {ex}",
                details={"exception": str(ex)},
            )

    def _build_report(
        self,
        status: str,
        diagnostic: str,
        details: Optional[Dict[str, Any]] = None,
    ) -> Dict[str, Any]:
        """Construct a sanitized, structured JSON report."""
        report = {
            "schemaVersion": "five-node-browser-acceptance:2",
            "timestamp": datetime.now(timezone.utc).isoformat(),
            "provenance": compute_tool_provenance(),
            "targetPortalUrl": _sanitize_url_string(self.portal_url),
            "targetProjectId": self.project_id,
            "status": status,
            "diagnostic": diagnostic,
            "fixtureOnly": self.is_fixture,
            "realUserOrHardwareAcceptance": (not self.is_fixture and status == "PASS"),
            "expectedNodes": self.expected_nodes,
            "pollObservationSeconds": self.poll_duration_seconds,
            "maxAgeSeconds": self.max_age_seconds,
            "details": details or {},
            "remainingLiveInputs": {
                "physicalNodes": "Five physical machines (PC1-PC5) powered on, enrolled (incl. PC1 public-key enrollment & PC5 RAM/Node), and reachable on LAN",
                "controlPlaneState": "All 5 nodes registered as online in operational PostgreSQL with fresh active heartbeats and execution-kernel resource-usage",
                "mTLSCertificates": "Valid non-expired leaf certificates enrolled with Control Plane for all 5 nodes",
                "operatorSession": "Authenticated operator OIDC session with project permission on live portal",
                "portalIngress": f"Live portal URL reachable with /gateway-healthz proxy (configured target: {_sanitize_url_string(self.portal_url)})",
                "manualAccessibility": "Same-SHA operator keyboard and screen-reader acceptance (AC-11 manualAcceptanceMissingCount=1)",
            },
        }
        return sanitize_evidence_data(report)


def _build_transient_fault_phase_hook(
    fixture_state: Dict[str, Any],
    expected_nodes: List[str],
) -> Callable[[Any], Dict[str, Any]]:
    """Inject real per-node resource 503, cluster /nodes 503, and gateway failures mid-poll,
    verify truthful degraded UI + zero card loss, then restore healthy telemetry."""

    def _hook(page: Any) -> Dict[str, Any]:
        from playwright.sync_api import expect

        target_node = expected_nodes[0]
        gateway = page.locator('[title="Control Plane Gateway 실시간 RTT 지연시간"]')
        evidence: Dict[str, Any] = {
            "faultTargetNode": target_node,
            "resourceFailureObserved": False,
            "nodesStaleBannerObserved": False,
            "gatewayDegradedObserved": [],
            "recoveredHealthy": False,
        }

        # Confirm healthy baseline before fault injection
        expect(gateway).to_contain_text("ms", timeout=8000)

        # Phase A: Per-node resource 503 (PC1) -> must keep card & show last-good warning
        fixture_state["resource_error_node"] = target_node
        expect(page.get_by_test_id(f"node-item-{target_node}")).to_contain_text(
            "자원 조회 실패", timeout=8000
        )
        expect(page.get_by_test_id(f"node-cpu-{target_node}")).to_contain_text(
            "이전 제공", timeout=8000
        )
        evidence["resourceFailureObserved"] = True

        # Phase B: Cluster /nodes 503 -> must preserve all 5 cards & render stale warning banner
        fixture_state["nodes"] = "error"
        expect(page.get_by_test_id("cluster-stale-warning")).to_be_visible(timeout=8000)
        evidence["nodesStaleBannerObserved"] = True

        # Phase C: Gateway health failure modes (503, HTML fallback, plain text)
        for bad_mode in ("error", "html"):
            fixture_state["health"] = bad_mode
            expect(gateway).to_contain_text("비정상 응답", timeout=8000)
            evidence["gatewayDegradedObserved"].append(bad_mode)

        # Phase D: Recover everything and prove clean recovery without remount
        fixture_state["resource_error_node"] = None
        fixture_state["nodes"] = "ok"
        fixture_state["health"] = "ok"
        expect(gateway).to_contain_text("ms", timeout=8000)
        expect(page.get_by_test_id("cluster-stale-warning")).to_have_count(0, timeout=8000)
        expect(page.get_by_test_id(f"node-cpu-{target_node}")).to_contain_text(
            "관측됨", timeout=8000
        )
        evidence["recoveredHealthy"] = True
        return evidence

    return _hook


def run_fixture_scenario(
    nodes: List[str],
    project: str,
    scenario: str = "normal",
    poll_duration: float = 6.0,
    max_age_seconds: float = 60.0,
    headless: bool = True,
    screenshot_path: Optional[Path] = None,
) -> Dict[str, Any]:
    """Run a hermetic real-Vite + real-React + real-Chromium five-node acceptance scenario."""
    server, api_port, fixture_state = start_fixture_portal_server(
        nodes, project, scenario=scenario
    )
    vite_child: Optional[subprocess.Popen] = None
    try:
        vite_child, vite_origin, _log_path = launch_vite_fixture_server(api_port)
        poll_ms = 2000
        portal_url = (
            f"{vite_origin}/tests/browser/five-node-acceptance.html"
            f"?project={project}&pollMs={poll_ms}"
        )
        phase_hook = (
            _build_transient_fault_phase_hook(fixture_state, nodes)
            if scenario == "transient-error"
            else None
        )
        min_polls = (
            2
            if scenario in ("normal", "transient-error") and poll_duration >= 4.0
            else 1
        )
        runner = FiveNodeAcceptanceRunner(
            expected_nodes=nodes,
            project_id=project,
            portal_url=portal_url,
            poll_duration_seconds=min(poll_duration, 15.0),
            max_age_seconds=max_age_seconds,
            min_polls=min_polls,
            require_advancing_observations=(min_polls >= 2),
            is_fixture=True,
            headless=headless,
            screenshot_path=screenshot_path,
            phase_hook=phase_hook,
        )
        report = runner.run()
        if fixture_state.get("health_credential_leaks", 0) > 0:
            report["status"] = "FAIL"
            report["diagnostic"] = "Health endpoint received leaked Authorization or Cookie header!"
        report.setdefault("details", {})["fixtureScenario"] = scenario
        report["details"]["fixtureHealthHeaderLeakCount"] = fixture_state["health_credential_leaks"]
        report["details"]["fixtureRequestCount"] = len(fixture_state["requests"])
        return sanitize_evidence_data(report)
    finally:
        if vite_child is not None:
            _terminate_process_tree(vite_child)
        server.shutdown()


def exit_code_for_status(
    status: str,
    expected_status: Optional[str] = None,
    *,
    is_fixture: bool = False,
) -> int:
    """Return explicit fail-closed process exit codes.

    `expected_status` overrides are strictly restricted to fixture mode and
    valid known status values so a live failure can never exit 0.
    """
    if expected_status is not None:
        if not is_fixture:
            raise ValueError("--expect-status is only permitted in --fixture-mode")
        if expected_status not in VALID_STATUSES:
            raise ValueError(
                f"Invalid expected_status '{expected_status}'; must be one of {VALID_STATUSES}"
            )
        return 0 if status == expected_status else 1
    if status == "PASS":
        return 0
    if status in ("PREREQUISITES_MISSING", "AUTHENTICATION_REQUIRED", "INCOMPLETE_FLEET"):
        return 2
    return 1


def build_arg_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Repeatable operator-invoked browser acceptance check for five physical nodes."
    )
    parser.add_argument("--project", default="", help="Expected project ID")
    parser.add_argument(
        "--expected-nodes",
        default="",
        help="Comma-separated list of five distinct physical node IDs",
    )
    parser.add_argument("--inventory", default="", help="Path to five-node inventory JSON")
    parser.add_argument(
        "--portal-url",
        default="http://127.0.0.1:3100/studio",
        help="Portal base URL",
    )
    parser.add_argument(
        "--poll-duration",
        type=float,
        default=15.0,
        help="Seconds to observe polling stability",
    )
    parser.add_argument(
        "--max-age-seconds",
        type=float,
        default=60.0,
        help="Maximum allowed age in seconds for fresh telemetry timestamps",
    )
    parser.add_argument(
        "--min-polls",
        type=int,
        default=None,
        help="Minimum wire poll observations required per node (defaults to 2 in live mode, requiring advancing telemetry; set 1 for single-poll snapshot)",
    )
    parser.add_argument(
        "--report-path",
        default="",
        help="Path for output JSON report (optional)",
    )
    parser.add_argument(
        "--screenshot-path",
        default="",
        help="Path for optional PNG screenshot capture",
    )
    parser.add_argument(
        "--fixture-mode",
        action="store_true",
        help="Run against hermetic real-Vite/React fixture server for hosted testing",
    )
    parser.add_argument(
        "--scenario",
        default="normal",
        choices=["normal", "incomplete", "unauthenticated", "transient-error", "stale-telemetry"],
        help="Fixture mode test scenario",
    )
    parser.add_argument(
        "--expect-status",
        default=None,
        choices=list(VALID_STATUSES),
        help="Fixture-mode-only expected status for automated negative-scenario verification",
    )
    parser.add_argument("--no-headless", action="store_true", help="Launch browser with GUI")
    return parser


def main(argv: Optional[List[str]] = None) -> None:
    parser = build_arg_parser()
    args = parser.parse_args(argv)

    if args.expect_status is not None and not args.fixture_mode:
        parser.error("--expect-status is only permitted with --fixture-mode")
    if args.min_polls is not None and args.min_polls < 1:
        parser.error("--min-polls must be >= 1")

    project = args.project.strip()
    nodes = [n.strip() for n in args.expected_nodes.split(",") if n.strip()]
    screenshot = Path(args.screenshot_path) if args.screenshot_path else None

    if args.inventory:
        inv_nodes, inv_proj = load_nodes_from_inventory(Path(args.inventory))
        if not nodes:
            nodes = inv_nodes
        if not project:
            project = inv_proj

    if args.fixture_mode:
        if not nodes:
            nodes = list(FIXTURE_FIVE_NODE_IDS)
        if not project:
            project = FIXTURE_PROJECT_ID
        report = run_fixture_scenario(
            nodes=nodes,
            project=project,
            scenario=args.scenario,
            poll_duration=args.poll_duration,
            max_age_seconds=args.max_age_seconds,
            headless=not args.no_headless,
            screenshot_path=screenshot,
        )
    else:
        live_min_polls = 2 if args.min_polls is None else args.min_polls
        runner = FiveNodeAcceptanceRunner(
            expected_nodes=nodes,
            project_id=project,
            portal_url=args.portal_url,
            poll_duration_seconds=args.poll_duration,
            max_age_seconds=args.max_age_seconds,
            min_polls=live_min_polls,
            require_advancing_observations=(live_min_polls >= 2),
            is_fixture=False,
            headless=not args.no_headless,
            screenshot_path=screenshot,
        )
        report = runner.run()

    if args.report_path:
        report_file = Path(args.report_path)
        report_file.parent.mkdir(parents=True, exist_ok=True)
        report_file.write_text(
            json.dumps(report, indent=2, ensure_ascii=False) + "\n", encoding="utf-8"
        )

    print(json.dumps(report, indent=2, ensure_ascii=False))
    sys.exit(
        exit_code_for_status(
            report["status"],
            expected_status=args.expect_status,
            is_fixture=args.fixture_mode,
        )
    )


if __name__ == "__main__":
    main()
