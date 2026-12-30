"""Repeated Live Node SIGKILL -> 65s Offline -> Reconnect -> Immediate New UI Run Stress Harness.

Built on a8018810 (includes local supervisor125:<stage> classification).
Follows the exact UI journey 65-second offline wait and original 3-browser Chromium
approval/enqueue sequence, repeating N consecutive cycles with ZERO retries on failure.

STRICT PUBLIC SANITIZATION:
Uploaded JSON reports and test output contain ONLY fixed allow-listed classifications,
counts, booleans, integer exit codes, and elapsed durations. ZERO identifiers (UUIDs, ULIDs),
ZERO raw stderr, ZERO raw outbox bodies, ZERO raw `docker ps` output, ZERO URLs/addresses/env.
A regex sanitizer assertion enforces this before writing or printing the report.
"""

from __future__ import annotations

import base64
from collections import Counter
from contextlib import contextmanager
from dataclasses import asdict
from datetime import datetime, timedelta, timezone
import hashlib
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import mimetypes
import os
from pathlib import Path
import re
import secrets
import select
import socket
import subprocess
import sys
from threading import Event, Thread
import time
from urllib.parse import parse_qs, urlencode, urlsplit
from uuid import uuid4

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from cryptography.hazmat.primitives.serialization import Encoding, NoEncryption, PrivateFormat
from fastapi import HTTPException
from fastapi.responses import FileResponse
import httpx
import psycopg
from psycopg import sql
from psycopg.conninfo import conninfo_to_dict
import pytest
from sqlalchemy.engine import URL
import uvicorn

from inv.db import Database
from inv.dispatch import DeliveryWorker
from inv.errors import DomainError
from inv.ids import new_id
from inv.long_runs import RenewalWorker
from inv.node_channels import node_uri, provision_channel
from inv.node_transport import NodeDelivery, NodeTLSClient
from inv.object_store import LocalObjects
from inv.observation import NodeObservation
from inv.sandbox import SandboxProfile
from inv.sessions import RenewalAuthority
from inv.tooling import NodePrincipal
from jwt_support import jwt_fixture
from pki_support import authority, credentials, issue
from saintvision.ids import new_id as business_id
from saintvision.server import create_app
from test_approval_browser import ROOT, pytestmark as browser_marks

pytestmark = [
    *browser_marks,
    pytest.mark.skipif(
        sys.platform != "linux" or os.getenv("INV_RUN_NODE_TESTS") != "1",
        reason="Linux disposable runner with real Go inv-node required",
    ),
]

DIST_DIR = ROOT / "apps" / "web" / "dist"
OUT_DIR = ROOT / ".work" / "node-reconnect-repeat"

# Exact allow-list of supervisor125 stages from services/node-agent/runtime/control.go (a8018810)
ALLOWED_SUPERVISOR_STAGES = frozenset({
    "pid", "uid", "prctl", "bootstrap", "keys", "permit", "argv", "timeout", "session", "listen",
    "start_clock", "claim_time", "issued_time", "claim_order", "claim_window", "future", "claim_expired",
    "first_stale", "first_terminal", "first_rejected", "watch_clock", "control_clock", "finish_clock",
    "exit_pid", "exit_kill", "input", "manifest", "seed", "terminal_spec", "terminal_open", "child_start",
    "terminal_failed", "child_kill", "child_reap", "terminal_finish", "capture", "workspace_output",
    "output", "child_wait", "workload",
})

ALLOWED_ENUMS = frozenset({
    "none", "unknown", "online", "offline", "degraded", "draining", "quarantined", "active",
    "draft", "validated", "planned", "awaiting_approval", "scheduled", "running", "verifying",
    "recovering", "succeeded", "failed", "cancelled", "accepted", "stopping", "unconfirmed", "stopped",
    "settled", "authority_lost", "start_unconfirmed", "renewal_expired", "exited", "total_limit",
    "peer_revoked", "recovered", "not_started", "timed_out", "killed", "oom_killed", "rejected",
    "supervisor_error", "SUCCEEDED", "FAILED", "RUNNING", "SCHEDULED", "TIMEOUT", "OTHER",
    "PASS", "FAIL", "created", "restarting", "paused", "removing", "dead",
})

FORBIDDEN_LEAK_PATTERNS = (
    re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}", re.IGNORECASE),
    re.compile(r"\b(?:run|prj|wsp|nod|apr|apv|mdl|mdv|dst|res|evd|usr)_[0-9A-Za-z]{8,}\b"),
    re.compile(r"https?://", re.IGNORECASE),
    re.compile(r"127\.0\.0\.1"),
    re.compile(r"oidc:", re.IGNORECASE),
)

DISCONNECT_PROGRAM = (
    "import time\n"
    "from pathlib import Path\n"
    "print('repeat-disconnect-started', flush=True)\n"
    "time.sleep(90)\n"
    "Path('outputs').mkdir(exist_ok=True)\n"
    "Path('outputs/unexpected.txt').write_text('unexpected\\n', encoding='utf-8')\n"
)

POST_RECONNECT_PROGRAM = (
    "from pathlib import Path\n"
    "Path('outputs').mkdir(exist_ok=True)\n"
    "Path('outputs/post_reconnect.txt').write_text('repeat-post-reconnect-ok\\n', encoding='utf-8')\n"
    "print('repeat-post-reconnect-complete', flush=True)\n"
)


def safe_enum(value: object) -> str:
    if value is None:
        return "none"
    text = str(value).strip()
    return text if text in ALLOWED_ENUMS else "other_unlisted"


def safe_event_type(value: object) -> str:
    text = str(value or "").strip()
    return text if re.fullmatch(r"[a-z][a-z0-9._]{1,63}", text) else "other_event"


KNOWN_503_DETAILS = {
    "Node is unavailable or heartbeat is stale": "node_unavailable_or_stale",
    "Node may not run this execution now": "node_may_not_run_now",
    "Service temporarily unavailable": "service_temporarily_unavailable",
    "Node delivery deadline exceeded": "node_delivery_deadline",
    "Node delivery unconfirmed; observe the same command": "node_delivery_unconfirmed",
    "Node observation capacity reached": "node_observation_capacity",
    "Node observation capacity reached. Retry the same request shortly.": "node_observation_capacity_retry",
    "Node execution capacity reached": "node_execution_capacity",
    "New renewable executions are closed for a redeploy": "redeploy_closed",
}


def safe_detail_class(value: object) -> str:
    if value is None:
        return "none"
    return KNOWN_503_DETAILS.get(str(value).strip(), "other_detail")


def safe_problem_code(value: object) -> str:
    if value is None:
        return "none"
    text = str(value).strip()
    return text if re.fullmatch(r"[A-Z]{2,12}-[0-9]{4}", text) else "other_code"


def read_node_heartbeat_snapshot(owner_dsn: str, node_id: str, expected_epoch: str) -> dict:
    """Return ONLY fixed status enum, heartbeat age sec, clock skew sec, and epoch match bool."""
    with psycopg.connect(owner_dsn) as conn:
        row = conn.execute(
            "SELECT status, EXTRACT(EPOCH FROM (clock_timestamp() - heartbeat_at)), "
            "clock_skew_seconds, recovery_epoch "
            "FROM inv.nodes WHERE node_id=%s",
            (node_id,),
        ).fetchone()
    if not row:
        return {"nodeStatus": "none", "heartbeatAgeSec": None, "clockSkewSec": None, "recoveryEpochMatched": False}
    return {
        "nodeStatus": safe_enum(row[0]),
        "heartbeatAgeSec": round(float(row[1]), 3) if row[1] is not None else None,
        "clockSkewSec": round(float(row[2]), 3) if row[2] is not None else None,
        "recoveryEpochMatched": bool(row[3] is not None and str(row[3]) == expected_epoch),
    }


def safe_error_class(exc: Exception) -> str:
    if isinstance(exc, DomainError):
        code = str(exc.code)
        return code if re.fullmatch(r"[A-Z]{2,12}-[0-9]{4}", code) else "DOMAIN_ERROR"
    name = type(exc).__name__
    return name if re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]{0,47}", name) else "Exception"


def parse_supervisor125_stages(stderr_path: Path, start_offset: int) -> tuple[dict[str, int], int]:
    """Read only new bytes from stderr_path and count allow-listed supervisor125:<stage> lines."""
    if not stderr_path.exists():
        return {}, start_offset
    raw = stderr_path.read_bytes()
    chunk = raw[start_offset:].decode("utf-8", errors="replace")
    counts: Counter[str] = Counter()
    for line in chunk.splitlines():
        if line.startswith("supervisor125:"):
            stage = line.split(":", 1)[1].strip()
            counts[stage if stage in ALLOWED_SUPERVISOR_STAGES else "unlisted_stage"] += 1
    return dict(counts), len(raw)


def docker_status_counts() -> dict[str, int]:
    """Count local Docker container states ONLY (zero IDs, names, images, or commands)."""
    res = subprocess.run(
        ["docker", "ps", "-a", "--format", "{{.State}}"],
        capture_output=True,
        text=True,
        timeout=10,
    )
    if res.returncode != 0:
        return {"inspect_error": 1}
    counts: Counter[str] = Counter()
    for line in res.stdout.splitlines():
        st = line.strip().lower()
        if st:
            counts[safe_enum(st)] += 1
    return dict(counts)


def assert_sanitized_json(payload: dict) -> str:
    rendered = json.dumps(payload, indent=2, ensure_ascii=False)
    for pat in FORBIDDEN_LEAK_PATTERNS:
        assert not pat.search(rendered), f"Sanitizer blocked forbidden pattern {pat.pattern}"
    return rendered


def run_cli(
    args: list[str],
    *,
    env_extra: dict[str, str],
    allowed_codes: tuple[int, ...] = (0,),
    timeout: int = 90,
) -> subprocess.CompletedProcess[str]:
    env = {
        **os.environ,
        "PYTHONPATH": os.pathsep.join(str(ROOT / p) for p in ("src", "services/control-plane/src", "tools")),
        **env_extra,
    }
    res = subprocess.run(
        [sys.executable, *args],
        cwd=ROOT,
        capture_output=True,
        text=True,
        timeout=timeout,
        env=env,
    )
    assert res.returncode in allowed_codes, f"CLI exited {res.returncode} for {args[0]}"
    return res


@contextmanager
def multi_actor_synthetic_idp(jwt_fix, origin: str):
    codes: dict[str, tuple[str, dict[str, list[str]]]] = {}

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_GET(self):
            parsed = urlsplit(self.path)
            params = parse_qs(parsed.query)
            if parsed.path.startswith("/authorize/"):
                actor = parsed.path.split("/authorize/", 1)[1]
                code = secrets.token_urlsafe(32)
                codes[code] = (actor, params)
                self.send_response(302)
                self.send_header("Location", origin + "/callback?" + urlencode({"code": code, "state": params["state"][0]}))
                self.end_headers()
                return
            if parsed.path == "/logout":
                self.send_response(302)
                self.send_header("Location", params.get("post_logout_redirect_uri", [origin + "/"])[0])
                self.end_headers()
                return
            self.send_response(404)
            self.end_headers()

        def do_POST(self):
            assert self.path == "/token"
            params = parse_qs(self.rfile.read(int(self.headers["Content-Length"])).decode())
            actor, original = codes.pop(params["code"][0])
            digest = base64.urlsafe_b64encode(
                hashlib.sha256(params["code_verifier"][0].encode()).digest()
            ).decode().rstrip("=")
            assert original["code_challenge"] == [digest]
            raw = json.dumps({"access_token": jwt_fix.token(actor), "token_type": "Bearer"}).encode()
            self.send_response(200)
            self.send_header("Access-Control-Allow-Origin", origin)
            self.send_header("Content-Type", "application/json")
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(raw)

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = Thread(target=server.serve_forever, daemon=True)
    thread.start()
    base = f"http://127.0.0.1:{server.server_port}"
    try:
        def config_for(actor: str) -> dict[str, str]:
            return {
                "idpAuthorizeUrl": f"{base}/authorize/{actor}",
                "idpTokenUrl": f"{base}/token",
                "idpLogoutUrl": f"{base}/logout",
                "clientId": "synthetic-web",
                "scope": "inv.api",
            }
        yield config_for
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)


def mount_prod_spa(app):
    assert (DIST_DIR / "index.html").is_file(), "Missing built production bundle"
    healthz_endpoint = None
    for route in app.routes:
        if getattr(route, "path", None) == "/healthz":
            healthz_endpoint = route.endpoint
            break

    @app.get("/gateway-healthz", include_in_schema=False)
    def gateway_healthz():
        return healthz_endpoint() if healthz_endpoint is not None else {"status": "ok"}

    @app.get("/{full_path:path}", include_in_schema=False)
    def serve_prod_spa(full_path: str):
        if full_path.startswith("v1/") or full_path in ("v1", "healthz", "readyz", "gateway-healthz"):
            raise HTTPException(status_code=404, detail="Not found")
        candidate = (DIST_DIR / full_path).resolve()
        if full_path and candidate.is_file() and DIST_DIR.resolve() in candidate.parents:
            media_type, _ = mimetypes.guess_type(str(candidate))
            return FileResponse(str(candidate), media_type=media_type)
        return FileResponse(str(DIST_DIR / "index.html"), media_type="text/html")


@contextmanager
def served_prod_app(app, port: int):
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="error", lifespan="on"))
    thread = Thread(target=server.run, daemon=True)
    thread.start()
    try:
        for _ in range(150):
            if server.started:
                break
            time.sleep(0.1)
        assert server.started, "Production ASGI server failed to start"
        yield f"http://127.0.0.1:{port}"
    finally:
        server.should_exit = True
        thread.join(timeout=15)


def free_port() -> int:
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return probe.getsockname()[1]


def start_inv_node(
    *,
    listen_addr: str,
    tenant_id: str,
    node_id: str,
    epoch_id: str,
    profile_version: str,
    python_image: str,
    state_dir: Path,
    pub_key_file: Path,
    limits_file: Path,
    server_files: dict,
    peer_policy: Path,
    stderr_log: Path,
) -> tuple[subprocess.Popen[str], str]:
    err_f = stderr_log.open("ab")
    proc = subprocess.Popen(
        [
            os.environ["INV_NODE_BINARY"],
            "--tenant", tenant_id,
            "--node", node_id,
            "--epoch", epoch_id,
            "--profile", profile_version,
            "--image", python_image,
            "--executable", "/usr/local/bin/python3",
            "--state", str(state_dir),
            "--public-key", str(pub_key_file),
            "--limits", str(limits_file),
            "--serve",
            "--listen", listen_addr,
            "--tls-cert", str(server_files["certificate_file"]),
            "--tls-key", str(server_files["key_file"]),
            "--client-ca", str(server_files["ca_file"]),
            "--peer-policy", str(peer_policy),
        ],
        stdout=subprocess.PIPE,
        stderr=err_f,
        text=True,
    )
    err_f.close()
    ready, _, _ = select.select([proc.stdout], [], [], 15)
    assert ready, "inv-node startup timed out"
    first_line = proc.stdout.readline()
    assert first_line, "inv-node exited early"
    endpoint = "https://" + json.loads(first_line)["listening"]
    return proc, endpoint


def extract_run_id(resp, data: dict) -> str:
    if data.get("runId"):
        return data["runId"]
    if isinstance(data.get("run"), dict) and data["run"].get("runId"):
        return data["run"]["runId"]
    if isinstance(data.get("approval"), dict) and data["approval"].get("runId"):
        return data["approval"]["runId"]
    return resp.url.split("/runs/", 1)[1].split("/", 1)[0]


def test_node_disconnect_reconnect_immediate_new_run_repeat(monkeypatch, tmp_path):
    """Repeat SIGKILL -> 65s offline -> reconnect -> immediate UI new run without retries."""
    from playwright.sync_api import expect, sync_playwright

    total_cycles = int(os.getenv("INV_RECONNECT_CYCLES", "6"))
    shard_index = int(os.getenv("INV_RECONNECT_SHARD", "1"))
    min_offline_wait_sec = 65.0

    report: dict = {
        "schemaVersion": "node-reconnect-repeat:1",
        "baseSha": "16227664f8becf8ac21ebc7474a0071a2b1b96f3",
        "shard": shard_index,
        "plannedCycles": total_cycles,
        "minOfflineWaitSec": min_offline_wait_sec,
        "operationalAcceptance": False,
        "cycles": [],
        "summary": {
            "completedCycles": 0,
            "passedCycles": 0,
            "failedCycles": 0,
            "pageErrorCount": 0,
            "unexpectedWorkerErrorCounts": {},
            "supervisor125StageTotals": {},
            "initialEnqueueNon202CodeCounts": {},
            "enqueueNon202CodeCounts": {},
            "failedNewRunExitCodeCounts": {},
            "failedNewRunStopCauseCounts": {},
            "failedNewRunReceiptReasonCounts": {},
        },
        "status": "RUNNING",
    }

    admin_base_dsn = os.environ["INV_TEST_ADMIN_DSN"]
    admin_info = conninfo_to_dict(admin_base_dsn)
    db_name = f"nr_rep_{uuid4().hex[:12]}"
    runtime_role = f"inv_nr_rt_{uuid4().hex[:10]}"
    runtime_pass = secrets.token_hex(12)
    biz_role = f"inv_nr_bz_{uuid4().hex[:10]}"
    biz_pass = secrets.token_hex(12)

    owner_dsn = URL.create(
        "postgresql",
        username=admin_info["user"],
        password=admin_info.get("password"),
        host=admin_info["host"],
        port=int(admin_info.get("port", 5432)),
        database=db_name,
    ).render_as_string(hide_password=False)
    owner_alembic_dsn = owner_dsn.replace("postgresql://", "postgresql+psycopg://", 1)
    runtime_dsn = URL.create(
        "postgresql",
        username=runtime_role,
        password=runtime_pass,
        host=admin_info["host"],
        port=int(admin_info.get("port", 5432)),
        database=db_name,
    ).render_as_string(hide_password=False)
    biz_dsn = URL.create(
        "postgresql+psycopg",
        username=biz_role,
        password=biz_pass,
        host=admin_info["host"],
        port=int(admin_info.get("port", 5432)),
        database=db_name,
    ).render_as_string(hide_password=False)

    daemon_holder: dict[str, subprocess.Popen[str] | None] = {"proc": None}
    node_down = Event()
    cycle_worker_errors: Counter[str] = Counter()
    total_worker_errors: Counter[str] = Counter()
    page_error_count = 0

    try:
        with psycopg.connect(admin_base_dsn, autocommit=True) as conn:
            conn.execute(sql.SQL("CREATE DATABASE {} TEMPLATE template0").format(sql.Identifier(db_name)))

        alembic_env = {"INV_MIGRATION_DSN": owner_alembic_dsn, "INV_DATABASE_URL": owner_alembic_dsn}
        run_cli(["-m", "alembic", "upgrade", "0074_device_withdrawal"], env_extra=alembic_env, timeout=180)

        tenant_id = str(uuid4())
        epoch_id = str(uuid4())
        node_id = new_id("nod")
        cpu_res_id = new_id("res")
        mem_res_id = new_id("res")
        issuer = f"https://synthetic-idp.invalid/{tenant_id}"

        node_port = free_port()
        node_listen = f"127.0.0.1:{node_port}"
        node_dir = tmp_path / "node"
        node_dir.mkdir(mode=0o700)
        state_dir = node_dir / "state"
        state_dir.mkdir(mode=0o700)
        signing_key = Ed25519PrivateKey.generate()
        renewal_key = Ed25519PrivateKey.generate()
        pub_key_file = node_dir / "public.key"
        pub_key_file.write_bytes(signing_key.public_key().public_bytes_raw())

        ca = authority()
        node_principal = NodePrincipal(tenant_id, node_id)
        server_cert = issue(ca, node_uri(node_principal, epoch_id), server=True)
        control_uri = f"spiffe://saintvision.ai/tenant/{tenant_id}/control-plane/epoch/{epoch_id}"
        control_cert = issue(ca, control_uri)
        server_files = credentials(node_dir, ca, server_cert, prefix="server")
        client_files = credentials(node_dir, ca, control_cert, prefix="control")
        peer_policy = node_dir / "peer-policy.json"
        peer_policy.write_text(
            json.dumps({
                "version": 1,
                "tenantId": tenant_id,
                "nodeId": node_id,
                "recoveryEpoch": epoch_id,
                "expiresAt": (datetime.now(timezone.utc) + timedelta(hours=2)).isoformat(),
                "clientFingerprints": [control_cert.fingerprint],
            }),
            encoding="utf-8",
        )
        peer_policy.chmod(0o600)

        limits_doc = {
            "protocols": [1, 2],
            "maxConcurrent": 1,
            "totalCpuMillis": 1000,
            "maxCpuMillisPerExecution": 500,
            "totalMemoryBytes": 1024 ** 3,
            "maxMemoryBytesPerExecution": 128 * 1024 ** 2,
            "maxWallSeconds": 600,
            "maxLeaseWindowSeconds": 50,
            "renewalPublicKeys": [
                {
                    "state": "active",
                    "publicKey": base64.b64encode(renewal_key.public_key().public_bytes_raw()).decode(),
                }
            ],
        }
        limits_file = node_dir / "limits.json"
        limits_file.write_text(json.dumps(limits_doc), encoding="utf-8")
        limits_file.chmod(0o644)
        subprocess.run(["sudo", "chown", "root:root", str(limits_file)], check=True)
        limits_copy = tmp_path / "limits-copy.json"
        limits_copy.write_text(json.dumps(limits_doc), encoding="utf-8")

        python_image = os.environ["INV_PYTHON_NODE_IMAGE"]
        profile = SandboxProfile(
            "training:renewable:2",
            frozenset({python_image}),
            frozenset({"/usr/local/bin/python3"}),
            max_timeout_seconds=120,
            allow_terminal=True,
            renewable=True,
        )
        stderr_log = node_dir / "inv-node-stderr.log"
        daemon_holder["proc"], node_endpoint = start_inv_node(
            listen_addr=node_listen,
            tenant_id=tenant_id,
            node_id=node_id,
            epoch_id=epoch_id,
            profile_version=profile.version,
            python_image=python_image,
            state_dir=state_dir,
            pub_key_file=pub_key_file,
            limits_file=limits_file,
            server_files=server_files,
            peer_policy=peer_policy,
            stderr_log=stderr_log,
        )

        with psycopg.connect(owner_dsn, autocommit=True) as conn:
            conn.execute(sql.SQL("CREATE ROLE {} LOGIN PASSWORD {} NOSUPERUSER NOBYPASSRLS IN ROLE inv_kernel").format(
                sql.Identifier(runtime_role), sql.Literal(runtime_pass)))
            conn.execute(sql.SQL("CREATE ROLE {} LOGIN PASSWORD {} NOSUPERUSER NOBYPASSRLS IN ROLE inv_app").format(
                sql.Identifier(biz_role), sql.Literal(biz_pass)))
            conn.execute(
                "INSERT INTO inv.control_epoch(singleton,epoch) VALUES(true,%s) "
                "ON CONFLICT(singleton) DO UPDATE SET epoch=excluded.epoch",
                (epoch_id,),
            )
            conn.execute("INSERT INTO public.tenants(tenant_id,slug,display_name) VALUES(%s,'repeat-pilot','Repeat Pilot')", (tenant_id,))
            conn.execute("INSERT INTO inv.tenants(tenant_id,name) VALUES(%s,'repeat-pilot')", (tenant_id,))
            conn.execute(
                "INSERT INTO public.nodes(tenant_id,node_id,hostname,os_type,os_version,agent_version,status,heartbeat_sequence,version) "
                "VALUES(%s,%s,'pc3-repeat-node','linux','24.04','0.1.0','active',0,1)",
                (tenant_id, node_id),
            )
            conn.execute(
                "INSERT INTO inv.nodes(tenant_id,node_id,status,recovery_epoch,clock_skew_seconds) VALUES(%s,%s,'offline',%s,0)",
                (tenant_id, node_id, epoch_id),
            )
            provision_channel(
                conn,
                node_principal,
                epoch=epoch_id,
                endpoint=node_endpoint,
                certificate_der=server_cert.der,
                expected_version=0,
            )

        run_cli(["-m", "alembic", "upgrade", "head"], env_extra=alembic_env, timeout=180)

        port = free_port()
        origin = f"http://127.0.0.1:{port}"
        realm = tmp_path / "realm"
        realm.mkdir(mode=0o700)
        jwt_fix = jwt_fixture(realm, tenant_id, issuer=issuer)

        key_file = tmp_path / "workspace-signer.pem"
        key_file.write_bytes(signing_key.private_bytes(Encoding.PEM, PrivateFormat.PKCS8, NoEncryption()))
        key_file.chmod(0o600)
        working_root = tmp_path / "working"
        working_root.mkdir(mode=0o700)
        restore_root = tmp_path / "restores"
        restore_root.mkdir(mode=0o700)
        snapshot_root = tmp_path / "snapshots"
        snapshot_root.mkdir(mode=0o700)

        profile_dict = asdict(profile)
        for field in ("images", "executables"):
            profile_dict[field] = sorted(profile_dict[field])

        api_config_path = tmp_path / "api.json"
        api_config_path.write_text(
            json.dumps({
                "identity": {
                    "tenant_id": tenant_id,
                    "issuer": jwt_fix.issuer,
                    "audience": jwt_fix.audience,
                    "client_ids": ["synthetic-web"],
                    "jwks_file": str(jwt_fix.path),
                },
                "allowedOrigins": [origin],
                "business": True,
                "workspace": {
                    "workingRoot": str(working_root),
                    "nodeId": node_id,
                    "resources": {"cpu": cpu_res_id, "memory": mem_res_id},
                    "profile": profile_dict,
                    "policyVersion": "repeat-policy:1",
                    "signingKeyFile": str(key_file),
                    "tls": {k: str(v) for k, v in client_files.items()},
                    "snapshotObjectRoot": str(snapshot_root),
                    "restoreRoot": str(restore_root),
                    "gitRepositories": [],
                },
            }),
            encoding="utf-8",
        )
        api_config_path.chmod(0o600)

        observer_cfg_path = tmp_path / "observer.json"
        observer_cfg_path.write_text(
            json.dumps({"tenantId": tenant_id, "tls": {k: str(v) for k, v in client_files.items()}}),
            encoding="utf-8",
        )
        observer_cfg_path.chmod(0o600)

        op_env = {
            "INV_PROVISION_DSN": owner_dsn,
            "INV_NODE_OPERATOR_DSN": owner_dsn,
            "INV_API_CONFIG": str(api_config_path),
            "INV_OBSERVER_CONFIG": str(observer_cfg_path),
            "INV_RUNTIME_DSN": runtime_dsn,
            "INV_DATABASE_URL": runtime_dsn,
            "INV_RECOVERY_EPOCH": epoch_id,
            "INV_BUSINESS_DSN": biz_dsn,
        }

        # Official CLI provisioning ONLY
        actors = ("requester", "approver1", "approver2")
        user_ids = {actor: business_id("user") for actor in actors}
        for actor in actors:
            run_cli(
                ["tools/provision_account.py", "--tenant", tenant_id, "--user", user_ids[actor],
                 "--issuer", jwt_fix.issuer, "--sub", actor, "--account-only", "--apply",
                 "--reason", "Repeat stress account bootstrap"],
                env_extra=op_env,
            )

        def grant_op(actor: str, perm: str, person_id: str | None = None):
            base = ["tools/provision_operator_grants.py", "--tenant", tenant_id, "--user-id", user_ids[actor], "--grant", perm]
            if person_id:
                base.extend(["--person-id", person_id])
            chk = json.loads(run_cli([*base, "--check"], env_extra=op_env).stdout)
            run_cli([*base, "--apply", "--confirm", chk["confirm"], "--reason", f"Repeat grant {perm}"], env_extra=op_env)

        grant_op("requester", "users.manage")
        grant_op("requester", "resources.manage")
        grant_op("approver1", "can_approve", str(uuid4()))
        grant_op("approver2", "can_approve", str(uuid4()))

        run_cli(["-m", "inv.observer_worker", "--once"], env_extra=op_env)
        link_review = json.loads(run_cli(["tools/link_business_node.py", "--tenant", tenant_id, "--node", node_id], env_extra=op_env).stdout)
        run_cli(["tools/link_business_node.py", "--tenant", tenant_id, "--node", node_id, "--confirm", link_review["confirmation"]], env_extra=op_env)

        ne_base = [
            "tools/provision_node_execution.py",
            "--tenant", tenant_id, "--node", node_id,
            "--ca", str(client_files["ca_file"]),
            "--cert", str(client_files["certificate_file"]),
            "--key", str(client_files["key_file"]),
        ]
        res_args = ["--cpu-id", cpu_res_id, "--cpu", "1000", "--memory-id", mem_res_id, "--memory", str(1024 ** 3)]
        res_chk = json.loads(run_cli([*ne_base, *res_args, "--check"], env_extra=op_env).stdout)
        run_cli([*ne_base, *res_args, "--apply", "--confirm", res_chk["confirm"], "--reason", "Repeat resources"], env_extra=op_env)
        lim_chk = json.loads(run_cli([*ne_base, "--limits", str(limits_copy), "--check"], env_extra=op_env).stdout)
        run_cli([*ne_base, "--limits", str(limits_copy), "--apply", "--confirm", lim_chk["confirm"], "--reason", "Repeat limits"], env_extra=op_env)

        monkeypatch.setenv("INV_API_CONFIG", str(api_config_path))
        monkeypatch.setenv("INV_RUNTIME_DSN", runtime_dsn)
        monkeypatch.setenv("INV_RECOVERY_EPOCH", epoch_id)
        monkeypatch.setenv("INV_BUSINESS_DSN", biz_dsn)

        app = create_app()
        mount_prod_spa(app)

        db_kernel = Database(runtime_dsn, recovery_epoch=epoch_id)
        tls_client = NodeTLSClient(**{k: str(v) for k, v in client_files.items()})
        renewal_auth = RenewalAuthority((renewal_key,), frozenset({"repeat-policy:1"}), frozenset({profile.version}))
        delivery = NodeDelivery(db_kernel, tls_client, authority=renewal_auth)
        delivery_worker = DeliveryWorker(db_kernel, delivery, output_provider=LocalObjects(snapshot_root))
        renewal_worker = RenewalWorker(db_kernel, tls_client, delivery.channels, renewal_auth)
        observer = NodeObservation(db_kernel, tls_client)

        stop_workers = Event()

        def run_workers():
            last_obs = 0.0
            while not stop_workers.is_set():
                try:
                    delivery_worker.once(tenant_id)
                except Exception as exc:
                    if not node_down.is_set():
                        key = "delivery:" + safe_error_class(exc)
                        cycle_worker_errors[key] += 1
                        total_worker_errors[key] += 1
                try:
                    futs = renewal_worker.sweep(tenant_id)
                    for fut in futs:
                        try:
                            fut.result(timeout=3)
                        except Exception as exc:
                            if not node_down.is_set():
                                key = "renewal:" + safe_error_class(exc)
                                cycle_worker_errors[key] += 1
                                total_worker_errors[key] += 1
                except Exception as exc:
                    if not node_down.is_set():
                        key = "renewal_sweep:" + safe_error_class(exc)
                        cycle_worker_errors[key] += 1
                        total_worker_errors[key] += 1
                if time.monotonic() - last_obs >= 4.0:
                    try:
                        if not node_down.is_set():
                            observer.poll_resources(node_principal)
                    except Exception as exc:
                        if not node_down.is_set():
                            key = "obs_poll:" + safe_error_class(exc)
                            cycle_worker_errors[key] += 1
                            total_worker_errors[key] += 1
                    try:
                        observer.mark_offline(tenant_id)
                    except Exception as exc:
                        key = "obs_offline:" + safe_error_class(exc)
                        cycle_worker_errors[key] += 1
                        total_worker_errors[key] += 1
                    last_obs = time.monotonic()
                stop_workers.wait(0.25)

        worker_thread = Thread(target=run_workers, daemon=True)
        worker_thread.start()

        try:
            with served_prod_app(app, port), multi_actor_synthetic_idp(jwt_fix, origin) as idp_for:
                with sync_playwright() as p:
                    browser = p.chromium.launch(headless=True)
                    contexts = {}
                    pages = {}

                    def on_page_err(_err):
                        nonlocal page_error_count
                        page_error_count += 1

                    for actor in actors:
                        ctx = browser.new_context(viewport={"width": 1440, "height": 940})
                        page = ctx.new_page()
                        page.set_default_timeout(25_000)
                        page.on("pageerror", on_page_err)
                        contexts[actor] = ctx
                        pages[actor] = page

                    def login_actor(actor: str, page):
                        cfg = idp_for(actor)
                        page.add_init_script(f"window.__SAINTVISION_CONFIG__ = {json.dumps(cfg)};")
                        page.goto(origin + "/", wait_until="domcontentloaded")
                        btn = page.get_by_role("button", name="조직 계정으로 로그인")
                        expect(btn).to_be_visible(timeout=15_000)
                        btn.click()
                        expect(page.get_by_role("button", name="로그아웃")).to_be_visible(timeout=20_000)

                    def reopen_fresh_sessions():
                        nonlocal req_page, app1_page, app2_page
                        for old_ctx in list(contexts.values()):
                            old_ctx.close()
                        contexts.clear()
                        pages.clear()
                        for actor in actors:
                            ctx = browser.new_context(viewport={"width": 1440, "height": 940})
                            page = ctx.new_page()
                            page.set_default_timeout(25_000)
                            page.on("pageerror", on_page_err)
                            contexts[actor] = ctx
                            pages[actor] = page
                            login_actor(actor, page)
                        req_page, app1_page, app2_page = pages["requester"], pages["approver1"], pages["approver2"]

                    try:
                        for actor in actors:
                            login_actor(actor, pages[actor])
                        req_page, app1_page, app2_page = pages["requester"], pages["approver1"], pages["approver2"]

                        # Create project & workspace in UI
                        req_page.get_by_role("button", name="+ 새 프로젝트").click()
                        modal = req_page.locator("[role='dialog'], form").last
                        inputs = modal.locator("input[type='text'], input:not([type])")
                        inputs.nth(0).fill("repeat-proj-01")
                        inputs.nth(1).fill("재연결 반복 검증 프로젝트")
                        with req_page.expect_response(lambda r: r.url.endswith("/v1/projects") and r.request.method == "POST") as cp:
                            req_page.get_by_role("button", name="프로젝트 생성", exact=True).click()
                        assert cp.value.status == 201
                        project_id = cp.value.json()["projectId"]

                        for actor in ("approver1", "approver2"):
                            r = httpx.put(
                                f"{origin}/v1/projects/{project_id}/members/{user_ids[actor]}",
                                json={"roleCode": "approver"},
                                headers={"Authorization": "Bearer " + jwt_fix.token("requester"), "Idempotency-Key": uuid4().hex},
                                timeout=15,
                            )
                            assert r.status_code == 200

                        for actor, grant in (("requester", "request"), ("approver1", "approve"), ("approver2", "approve")):
                            run_cli(
                                ["tools/provision_account.py", "--tenant", tenant_id, "--project", project_id,
                                 "--user", user_ids[actor], "--issuer", jwt_fix.issuer, "--sub", actor,
                                 "--grant", grant, "--apply", "--reason", "Repeat project grant"],
                                env_extra=op_env,
                            )
                        pe_base = [
                            "tools/provision_project_execution.py",
                            "--tenant", tenant_id, "--project", project_id,
                            "--assign-node", node_id,
                            "--quota-bytes", str(128 * 1024 * 1024),
                            "--cpu-millis", "1000",
                            "--memory-bytes", str(512 * 1024 * 1024),
                        ]
                        pe_chk = json.loads(run_cli([*pe_base, "--check"], env_extra=op_env, allowed_codes=(0, 1)).stdout)
                        run_cli([*pe_base, "--apply", "--confirm", pe_chk["confirm"], "--reason", "Repeat assign"], env_extra=op_env)

                        for actor in ("approver1", "approver2"):
                            login_actor(actor, pages[actor])

                        req_page.get_by_role("button", name="Workspaces (S03)", exact=True).click()
                        time.sleep(0.5)
                        ws_btn = req_page.get_by_role("button", name="+ 새 Workspace 생성하기")
                        if ws_btn.count() == 0:
                            ws_btn = req_page.get_by_role("button", name="+ 새 Workspace 생성")
                        ws_btn.first.click()
                        req_page.locator("[role='dialog'], form").last.locator("input").first.fill("work-repeat-01")
                        with req_page.expect_response(lambda r: r.url.endswith("/workspaces") and r.request.method == "POST") as wr:
                            req_page.get_by_role("button", name="Workspace 생성", exact=True).click()
                        assert wr.value.status == 201
                        if wr.value.json().get("status") != "ready":
                            retry_ws = req_page.get_by_role("button", name="준비 완료 재시도 (ready 전환)")
                            if retry_ws.count() > 0:
                                retry_ws.first.click()
                        expect(req_page.get_by_text("상태: 준비 완료(ready)")).to_be_visible(timeout=15_000)

                        def studio_prepare(file_path: str, code_text: str, objective: str) -> tuple[str, str]:
                            req_page.get_by_role("button", name="Workspaces (S03)", exact=True).click()
                            time.sleep(0.2)
                            req_page.get_by_role("button", name="🚀 개발 Studio (통합)", exact=True).click()
                            with req_page.expect_response(lambda r: "/start-readiness" in r.url) as sr:
                                req_page.get_by_role("button", name="워크스페이스 work-repeat-01 선택").click()
                            assert sr.value.status == 200 and sr.value.json()["canPrepare"] is True
                            req_page.get_by_role("button", name="다음: 자원 배치 & 노드 검토 →").click()
                            req_page.get_by_test_id("studio-cpu-size").select_option("0.5")
                            req_page.get_by_test_id("studio-memory-size").select_option("0.125")
                            req_page.get_by_role("button", name="다음: 코드 편집 & 실행 설정 →").click()
                            while req_page.get_by_test_id("studio-remove-file").count() > 0:
                                req_page.get_by_test_id("studio-remove-file").first.click()
                            req_page.get_by_test_id("studio-new-file-path").fill(file_path)
                            req_page.get_by_role("button", name="파일 만들기", exact=True).click()
                            req_page.locator("textarea").first.fill(code_text)
                            req_page.get_by_test_id("studio-run-objective-input").fill(objective)
                            term_cb = req_page.get_by_test_id("studio-start-terminal")
                            if term_cb.is_checked():
                                term_cb.uncheck()
                            with req_page.expect_response(lambda r: r.url.endswith("/start/prepare")) as prep:
                                req_page.get_by_role("button", name="⚡ 실행 준비 요청 (Create + Prepare)").click()
                            assert prep.value.status == 201
                            pj = prep.value.json()
                            return extract_run_id(prep.value, pj), pj["approval"]["approvalId"]

                        def approve_in_ui(approval_id: str):
                            for pg, expected_btn in ((app1_page, "승인 확정"), (app2_page, "2차 최종 승인 확정")):
                                pg.get_by_role("button", name="승인 센터", exact=True).click()
                                time.sleep(0.5)
                                ref = pg.get_by_role("button", name="🔄 새로고침")
                                if ref.count() > 0:
                                    ref.first.click()
                                    time.sleep(0.5)
                                pg.get_by_test_id(f"approval-item-{approval_id}").first.click()
                                btn = pg.get_by_role("button", name=expected_btn, exact=True)
                                if btn.count() == 0:
                                    btn = pg.get_by_role("button", name="승인 확정", exact=True)
                                expect(btn).to_be_enabled(timeout=15_000)
                                with pg.expect_response(lambda r: r.url.endswith("/decision")) as dec:
                                    btn.click()
                                assert dec.value.status == 200

                        stderr_offset = stderr_log.stat().st_size if stderr_log.exists() else 0

                        # =====================================================================
                        # REPEAT N CONSECUTIVE CYCLES (ZERO RETRIES ON FAILURE!)
                        # =====================================================================
                        for cycle in range(1, total_cycles + 1):
                            if cycle >= 2:
                                # Create brand-new browser contexts & fresh 5-min OIDC sessions each cycle
                                # so synthetic token TTL (300s) never expires across repeated cycles.
                                reopen_fresh_sessions()
                            cycle_worker_errors.clear()
                            c_start = time.monotonic()

                            # 1) Start 90s sleeping run via exact UI approval flow (with full enqueue diagnostics)
                            disc_run_id, disc_appr_id = studio_prepare(
                                f"scripts/disc_{cycle}.py",
                                DISCONNECT_PROGRAM,
                                f"반복 재연결 중단 {cycle}회차",
                            )
                            approve_in_ui(disc_appr_id)
                            req_page.get_by_role("button", name="승인 상태 다시 확인", exact=True).click()
                            expect(req_page.get_by_test_id("studio-start-approval-status")).to_contain_text("approved", timeout=15_000)

                            init_before_node = read_node_heartbeat_snapshot(owner_dsn, node_id, epoch_id)
                            with req_page.expect_response(lambda r: r.url.endswith("/start/enqueue")) as enq_d:
                                req_page.get_by_role("button", name="승인된 작업 시작 접수", exact=True).click()
                            init_after_node = read_node_heartbeat_snapshot(owner_dsn, node_id, epoch_id)
                            init_http = int(enq_d.value.status)
                            init_code = "none"
                            init_detail = "none"
                            init_retryable = None
                            if init_http != 202:
                                try:
                                    iej = enq_d.value.json()
                                    if isinstance(iej, dict):
                                        init_code = safe_problem_code(iej.get("code"))
                                        init_detail = safe_detail_class(iej.get("detail"))
                                        if isinstance(iej.get("retryable"), bool):
                                            init_retryable = iej["retryable"]
                                except Exception:
                                    init_code = "non_json_error"
                                    init_detail = "other_detail"

                            initial_enqueue_rec = {
                                "beforeEnqueueNode": init_before_node,
                                "enqueueHttpStatus": init_http,
                                "enqueueErrorCode": init_code,
                                "enqueueDetailClass": init_detail,
                                "enqueueRetryable": init_retryable,
                                "afterEnqueueNode": init_after_node,
                                "uiNoticeOnNon202": None,
                                "userReclickSameScreen": None,
                            }

                            if init_http != 202:
                                # Count this cycle strictly as FAIL (NEVER merged into PASS), capture UI notice
                                # and separate same-screen reclick, then cleanly settle before continuing shard!
                                time.sleep(0.5)
                                i_alerts = [t for t in req_page.locator("[role='alert']").all_inner_texts() if t.strip()]
                                i_joined = " ".join(i_alerts)
                                i_btn = req_page.get_by_role("button", name="승인된 작업 시작 접수", exact=True)
                                initial_enqueue_rec["uiNoticeOnNon202"] = {
                                    "alertVisible": len(i_alerts) > 0,
                                    "alertContainsErrorCode": bool(init_code != "none" and init_code in i_joined),
                                    "alertContainsHttpStatus": str(init_http) in i_joined,
                                    "enqueueButtonStillVisible": i_btn.count() > 0 and i_btn.first.is_visible(),
                                    "enqueueButtonEnabled": i_btn.count() > 0 and i_btn.first.is_enabled(),
                                }
                                time.sleep(5.0)
                                i_re_before = read_node_heartbeat_snapshot(owner_dsn, node_id, epoch_id)
                                i_re_attempted = False
                                i_re_http = None
                                i_re_code = "none"
                                i_re_detail = "none"
                                i_re_retryable = None
                                if i_btn.count() > 0 and i_btn.first.is_enabled():
                                    i_re_attempted = True
                                    with req_page.expect_response(lambda r: r.url.endswith("/start/enqueue")) as i_re:
                                        i_btn.first.click()
                                    i_re_http = int(i_re.value.status)
                                    if i_re_http != 202:
                                        try:
                                            irej = i_re.value.json()
                                            if isinstance(irej, dict):
                                                i_re_code = safe_problem_code(irej.get("code"))
                                                i_re_detail = safe_detail_class(irej.get("detail"))
                                                if isinstance(irej.get("retryable"), bool):
                                                    i_re_retryable = irej["retryable"]
                                        except Exception:
                                            i_re_code = "non_json_error"
                                            i_re_detail = "other_detail"
                                    else:
                                        # Cancel the 90s sleep run cleanly so next cycle starts with free node slot
                                        time.sleep(2.0)
                                        httpx.post(
                                            f"{origin}/v1/projects/{project_id}/runs/{disc_run_id}/cancel",
                                            json={"reason": "cleanup after separate initial enqueue reclick"},
                                            headers={"Authorization": "Bearer " + jwt_fix.token("requester"), "Idempotency-Key": uuid4().hex},
                                            timeout=15,
                                        )
                                        clean_dl = time.monotonic() + 30.0
                                        while time.monotonic() < clean_dl:
                                            with psycopg.connect(owner_dsn) as conn:
                                                rem_l = conn.execute(
                                                    "SELECT count(*) FROM inv.resource_leases WHERE run_id=%s AND released_at IS NULL",
                                                    (disc_run_id,),
                                                ).fetchone()[0]
                                            if rem_l == 0:
                                                break
                                            time.sleep(1.0)
                                with psycopg.connect(owner_dsn) as conn:
                                    i_claims = conn.execute("SELECT count(*) FROM inv.tool_claims WHERE run_id=%s", (disc_run_id,)).fetchone()[0]
                                    i_auth = conn.execute(
                                        "SELECT count(*) FROM inv.outbox WHERE run_id=%s AND event_type='inv.command.authorized'",
                                        (disc_run_id,),
                                    ).fetchone()[0]
                                    i_leases = conn.execute(
                                        "SELECT count(*) FROM inv.resource_leases WHERE run_id=%s AND released_at IS NULL",
                                        (disc_run_id,),
                                    ).fetchone()[0]
                                initial_enqueue_rec["userReclickSameScreen"] = {
                                    "nodeBeforeReclick": i_re_before,
                                    "reclickAttempted": i_re_attempted,
                                    "reclickHttpStatus": i_re_http,
                                    "reclickErrorCode": i_re_code,
                                    "reclickDetailClass": i_re_detail,
                                    "reclickRetryable": i_re_retryable,
                                    "toolClaimsCountForRun": int(i_claims),
                                    "commandAuthorizedCountForRun": int(i_auth),
                                    "unreleasedLeasesAfterCleanup": int(i_leases),
                                }
                                init_stages, stderr_offset = parse_supervisor125_stages(stderr_log, stderr_offset)
                                report["cycles"].append({
                                    "cycleIndex": cycle,
                                    "verdict": "FAIL",
                                    "failedStage": "initial_enqueue",
                                    "totalElapsedSec": round(time.monotonic() - c_start, 2),
                                    "initialEnqueue": initial_enqueue_rec,
                                    "supervisor125Stages": init_stages,
                                    "workerErrorCodeCounts": dict(cycle_worker_errors),
                                })
                                summary = report["summary"]
                                summary["completedCycles"] += 1
                                summary["failedCycles"] += 1
                                ik = f"{init_http}:{init_code}"
                                summary["initialEnqueueNon202CodeCounts"][ik] = summary["initialEnqueueNon202CodeCounts"].get(ik, 0) + 1
                                for st_name, st_cnt in init_stages.items():
                                    summary["supervisor125StageTotals"][st_name] = summary["supervisor125StageTotals"].get(st_name, 0) + st_cnt
                                continue

                            # Wait for running + acked_sequence >= 1
                            run_dl = time.monotonic() + 30.0
                            started_row = None
                            while time.monotonic() < run_dl:
                                with psycopg.connect(owner_dsn) as conn:
                                    started_row = conn.execute(
                                        "SELECT r.state, COALESCE(s.acked_sequence, 0) FROM inv.runs r "
                                        "LEFT JOIN inv.execution_sessions s ON s.run_id=r.run_id WHERE r.run_id=%s",
                                        (disc_run_id,),
                                    ).fetchone()
                                if started_row and started_row[0] == "running" and started_row[1] >= 1:
                                    break
                                time.sleep(0.5)
                            assert started_row and started_row[0] == "running" and started_row[1] >= 1

                            # 2) SIGKILL real Go inv-node & wait >= 65s until inv.nodes.status == 'offline'
                            kill_t = time.monotonic()
                            node_down.set()
                            daemon_holder["proc"].kill()
                            daemon_holder["proc"].communicate(timeout=5)
                            daemon_holder["proc"] = None

                            node_status_down = "online"
                            off_dl = kill_t + 85.0
                            while time.monotonic() < off_dl:
                                with psycopg.connect(owner_dsn) as conn:
                                    node_status_down = conn.execute(
                                        "SELECT status FROM inv.nodes WHERE node_id=%s", (node_id,)
                                    ).fetchone()[0]
                                if node_status_down == "offline" and (time.monotonic() - kill_t) >= min_offline_wait_sec:
                                    break
                                time.sleep(1.5)
                            elapsed_disc = round(time.monotonic() - kill_t, 2)

                            with psycopg.connect(owner_dsn) as conn:
                                run_state_down = conn.execute("SELECT state FROM inv.runs WHERE run_id=%s", (disc_run_id,)).fetchone()[0]
                                leases_down = conn.execute(
                                    "SELECT count(*) FROM inv.resource_leases WHERE run_id=%s AND released_at IS NULL",
                                    (disc_run_id,),
                                ).fetchone()[0]

                            # 3) Restart inv-node on exact same port + state
                            restart_t = time.monotonic()
                            daemon_holder["proc"], restarted_ep = start_inv_node(
                                listen_addr=node_listen,
                                tenant_id=tenant_id,
                                node_id=node_id,
                                epoch_id=epoch_id,
                                profile_version=profile.version,
                                python_image=python_image,
                                state_dir=state_dir,
                                pub_key_file=pub_key_file,
                                limits_file=limits_file,
                                server_files=server_files,
                                peer_policy=peer_policy,
                                stderr_log=stderr_log,
                            )
                            assert restarted_ep == node_endpoint
                            node_down.clear()

                            settle_dl = time.monotonic() + 60.0
                            run_state_after = "running"
                            leases_after = -1
                            node_status_after = "offline"
                            stop_cause_after = None
                            ended_reason_after = None
                            while time.monotonic() < settle_dl:
                                with psycopg.connect(owner_dsn) as conn:
                                    run_state_after = conn.execute("SELECT state FROM inv.runs WHERE run_id=%s", (disc_run_id,)).fetchone()[0]
                                    leases_after = conn.execute(
                                        "SELECT count(*) FROM inv.resource_leases WHERE run_id=%s AND released_at IS NULL",
                                        (disc_run_id,),
                                    ).fetchone()[0]
                                    node_status_after = conn.execute("SELECT status FROM inv.nodes WHERE node_id=%s", (node_id,)).fetchone()[0]
                                    sc = conn.execute(
                                        "SELECT stop_cause, ended_reason FROM inv.execution_sessions WHERE run_id=%s ORDER BY created_at DESC LIMIT 1",
                                        (disc_run_id,),
                                    ).fetchone()
                                    if sc:
                                        stop_cause_after, ended_reason_after = sc[0], sc[1]
                                if run_state_after == "failed" and leases_after == 0 and node_status_after == "online":
                                    break
                                time.sleep(1.0)
                            settle_done_t = time.monotonic()
                            elapsed_settle = round(settle_done_t - restart_t, 2)

                            # Advance stderr offset before launching the immediate new run so we isolate stages per run
                            disc_stages, stderr_offset = parse_supervisor125_stages(stderr_log, stderr_offset)

                            # 4) IMMEDIATELY prepare, 2-person approve, and enqueue a brand-new run via Chromium UI
                            new_run_id, new_appr_id = studio_prepare(
                                f"scripts/post_{cycle}.py",
                                POST_RECONNECT_PROGRAM,
                                f"반복 재연결 직후 새 실행 {cycle}회차",
                            )
                            approve_in_ui(new_appr_id)
                            req_page.get_by_role("button", name="승인 상태 다시 확인", exact=True).click()
                            expect(req_page.get_by_test_id("studio-start-approval-status")).to_contain_text("approved", timeout=15_000)

                            before_enq_node = read_node_heartbeat_snapshot(owner_dsn, node_id, epoch_id)
                            with req_page.expect_response(lambda r: r.url.endswith("/start/enqueue")) as enq_new:
                                req_page.get_by_role("button", name="승인된 작업 시작 접수", exact=True).click()
                            enq_t = time.monotonic()
                            elapsed_reconn_to_enq = round(enq_t - settle_done_t, 2)
                            after_enq_node = read_node_heartbeat_snapshot(owner_dsn, node_id, epoch_id)

                            enq_http_status = int(enq_new.value.status)
                            enq_error_code = "none"
                            enq_detail_class = "none"
                            enq_retryable = None
                            if enq_http_status != 202:
                                try:
                                    ej = enq_new.value.json()
                                    if isinstance(ej, dict):
                                        enq_error_code = safe_problem_code(ej.get("code"))
                                        enq_detail_class = safe_detail_class(ej.get("detail"))
                                        if isinstance(ej.get("retryable"), bool):
                                            enq_retryable = ej["retryable"]
                                except Exception:
                                    enq_error_code = "non_json_error"
                                    enq_detail_class = "other_detail"

                            ui_notice_on_non202 = None
                            user_reclick_same_screen = None

                            if enq_http_status == 202:
                                # Wait for terminal state in Studio (ZERO retries!)
                                badge_enum = "TIMEOUT"
                                new_dl = time.monotonic() + 60.0
                                while time.monotonic() < new_dl:
                                    req_page.get_by_role("button", name="🔄 상태 새로고침").click()
                                    txt = req_page.get_by_test_id("studio-execution-status-badge").inner_text().strip()
                                    if "SUCCEEDED" in txt:
                                        badge_enum = "SUCCEEDED"
                                        break
                                    if "FAILED" in txt:
                                        badge_enum = "FAILED"
                                        break
                                    time.sleep(1.5)
                                elapsed_enq_to_term = round(time.monotonic() - enq_t, 2)
                            else:
                                # Non-202 (e.g. 503): count this cycle strictly as FAIL (NEVER merged into PASS),
                                # inspect sanitized UI guidance, and observe a separate user reclick on the same screen.
                                badge_enum = "OTHER"
                                elapsed_enq_to_term = 0.0
                                time.sleep(0.5)
                                alerts = req_page.locator("[role='alert']")
                                alert_texts = [t for t in alerts.all_inner_texts() if t.strip()]
                                alert_joined = " ".join(alert_texts)
                                enq_btn = req_page.get_by_role("button", name="승인된 작업 시작 접수", exact=True)
                                ui_notice_on_non202 = {
                                    "alertVisible": len(alert_texts) > 0,
                                    "alertContainsErrorCode": bool(enq_error_code != "none" and enq_error_code in alert_joined),
                                    "alertContainsHttpStatus": str(enq_http_status) in alert_joined,
                                    "enqueueButtonStillVisible": enq_btn.count() > 0 and enq_btn.first.is_visible(),
                                    "enqueueButtonEnabled": enq_btn.count() > 0 and enq_btn.first.is_enabled(),
                                }
                                # Separate user reclick observation (kept strictly separate from cycle verdict=FAIL)
                                time.sleep(5.0)
                                reclick_node_before = read_node_heartbeat_snapshot(owner_dsn, node_id, epoch_id)
                                reclick_attempted = False
                                reclick_http = None
                                reclick_code = "none"
                                reclick_detail = "none"
                                reclick_retryable = None
                                reclick_badge = "none"
                                if enq_btn.count() > 0 and enq_btn.first.is_enabled():
                                    reclick_attempted = True
                                    with req_page.expect_response(lambda r: r.url.endswith("/start/enqueue")) as re_enq:
                                        enq_btn.first.click()
                                    reclick_http = int(re_enq.value.status)
                                    if reclick_http != 202:
                                        try:
                                            rej = re_enq.value.json()
                                            if isinstance(rej, dict):
                                                reclick_code = safe_problem_code(rej.get("code"))
                                                reclick_detail = safe_detail_class(rej.get("detail"))
                                                if isinstance(rej.get("retryable"), bool):
                                                    reclick_retryable = rej["retryable"]
                                        except Exception:
                                            reclick_code = "non_json_error"
                                            reclick_detail = "other_detail"
                                    else:
                                        reclick_badge = "TIMEOUT"
                                        re_dl = time.monotonic() + 60.0
                                        while time.monotonic() < re_dl:
                                            req_page.get_by_role("button", name="🔄 상태 새로고침").click()
                                            rtxt = req_page.get_by_test_id("studio-execution-status-badge").inner_text().strip()
                                            if "SUCCEEDED" in rtxt:
                                                reclick_badge = "SUCCEEDED"
                                                break
                                            if "FAILED" in rtxt:
                                                reclick_badge = "FAILED"
                                                break
                                            time.sleep(1.5)
                                with psycopg.connect(owner_dsn) as conn:
                                    claims_cnt = conn.execute(
                                        "SELECT count(*) FROM inv.tool_claims WHERE run_id=%s",
                                        (new_run_id,),
                                    ).fetchone()[0]
                                    auth_cnt = conn.execute(
                                        "SELECT count(*) FROM inv.outbox WHERE run_id=%s AND event_type='inv.command.authorized'",
                                        (new_run_id,),
                                    ).fetchone()[0]
                                    re_leases = conn.execute(
                                        "SELECT count(*) FROM inv.resource_leases WHERE run_id=%s AND released_at IS NULL",
                                        (new_run_id,),
                                    ).fetchone()[0]
                                user_reclick_same_screen = {
                                    "nodeBeforeReclick": reclick_node_before,
                                    "reclickAttempted": reclick_attempted,
                                    "reclickHttpStatus": reclick_http,
                                    "reclickErrorCode": reclick_code,
                                    "reclickDetailClass": reclick_detail,
                                    "reclickRetryable": reclick_retryable,
                                    "reclickTerminalBadge": reclick_badge,
                                    "toolClaimsCountForRun": int(claims_cnt),
                                    "commandAuthorizedCountForRun": int(auth_cnt),
                                    "unreleasedLeasesAfterReclick": int(re_leases),
                                }

                            # Allow brief flush of bounded stderr queue from a8018810
                            time.sleep(0.5)
                            new_run_stages, stderr_offset = parse_supervisor125_stages(stderr_log, stderr_offset)

                            # Query /result API safe fields ONLY (stopReceipt exitCode, reason, processStarted + stopCause)
                            res_http = httpx.get(
                                f"{origin}/v1/projects/{project_id}/runs/{new_run_id}/result",
                                headers={"Authorization": "Bearer " + jwt_fix.token("requester")},
                                timeout=15,
                            )
                            res_status_code = res_http.status_code
                            receipt_exit_code = None
                            receipt_reason = "none"
                            receipt_process_started = None
                            api_stop_cause = "none"
                            api_result_state = "none"
                            if res_status_code == 200:
                                rj = res_http.json()
                                api_result_state = safe_enum(rj.get("state") or rj.get("status"))
                                api_stop_cause = safe_enum(rj.get("stopCause"))
                                sr_obj = rj.get("stopReceipt") or rj.get("receipt") or {}
                                if isinstance(sr_obj, dict) and sr_obj:
                                    ec = sr_obj.get("exitCode")
                                    receipt_exit_code = int(ec) if isinstance(ec, int) and not isinstance(ec, bool) else None
                                    receipt_reason = safe_enum(sr_obj.get("reason"))
                                    ps = sr_obj.get("processStarted")
                                    receipt_process_started = bool(ps) if isinstance(ps, bool) else None

                            # Query DB fixed enums & counts ONLY (ZERO raw payloads/IDs)
                            with psycopg.connect(owner_dsn) as conn:
                                db_row = conn.execute(
                                    "SELECT r.state, r.version, s.node_state, s.stop_cause, s.ended_reason "
                                    "FROM inv.runs r LEFT JOIN inv.execution_sessions s ON s.run_id=r.run_id "
                                    "WHERE r.run_id=%s",
                                    (new_run_id,),
                                ).fetchone()
                                ev_rows = conn.execute(
                                    "SELECT event_type, count(*) FROM inv.outbox WHERE run_id=%s GROUP BY event_type",
                                    (new_run_id,),
                                ).fetchall()
                                new_leases = conn.execute(
                                    "SELECT count(*) FROM inv.resource_leases WHERE run_id=%s AND released_at IS NULL",
                                    (new_run_id,),
                                ).fetchone()[0]

                            db_run_state = safe_enum(db_row[0]) if db_row else "none"
                            db_run_version = int(db_row[1]) if db_row and db_row[1] is not None else 0
                            db_node_state = safe_enum(db_row[2]) if db_row else "none"
                            db_stop_cause = safe_enum(db_row[3]) if db_row else "none"
                            db_ended_reason = safe_enum(db_row[4]) if db_row else "none"
                            ev_counts = {safe_event_type(r[0]): int(r[1]) for r in ev_rows}
                            stop_cause_matched = (api_stop_cause == db_stop_cause) if res_status_code == 200 else None

                            cycle_ok = (
                                node_status_down == "offline"
                                and leases_down >= 1
                                and node_status_after == "online"
                                and run_state_after == "failed"
                                and leases_after == 0
                                and safe_enum(stop_cause_after) == "renewal_expired"
                                and enq_http_status == 202
                                and badge_enum == "SUCCEEDED"
                                and db_run_state == "succeeded"
                                and new_leases == 0
                                and not disc_stages
                                and not new_run_stages
                            )

                            cycle_rec = {
                                "cycleIndex": cycle,
                                "verdict": "PASS" if cycle_ok else "FAIL",
                                "totalElapsedSec": round(time.monotonic() - c_start, 2),
                                "initialEnqueue": initial_enqueue_rec,
                                "disconnect": {
                                    "nodeStatus": safe_enum(node_status_down),
                                    "runState": safe_enum(run_state_down),
                                    "unreleasedLeasesCount": int(leases_down),
                                    "elapsedSec": elapsed_disc,
                                    "supervisor125Stages": disc_stages,
                                },
                                "reconnect": {
                                    "nodeStatus": safe_enum(node_status_after),
                                    "runState": safe_enum(run_state_after),
                                    "stopCause": safe_enum(stop_cause_after),
                                    "endedReason": safe_enum(ended_reason_after),
                                    "unreleasedLeasesCount": int(leases_after),
                                    "elapsedSec": elapsed_settle,
                                },
                                "postReconnectNewRun": {
                                    "beforeEnqueueNode": before_enq_node,
                                    "enqueueHttpStatus": enq_http_status,
                                    "enqueueErrorCode": enq_error_code,
                                    "enqueueDetailClass": enq_detail_class,
                                    "enqueueRetryable": enq_retryable,
                                    "afterEnqueueNode": after_enq_node,
                                    "uiNoticeOnNon202": ui_notice_on_non202,
                                    "userReclickSameScreen": user_reclick_same_screen,
                                    "studioBadge": badge_enum,
                                    "dbRunState": db_run_state,
                                    "dbRunVersion": db_run_version,
                                    "dbNodeState": db_node_state,
                                    "dbStopCause": db_stop_cause,
                                    "dbEndedReason": db_ended_reason,
                                    "resultApiHttpStatus": int(res_status_code),
                                    "resultApiState": api_result_state,
                                    "resultApiStopCause": api_stop_cause,
                                    "stopCauseMatchedDb": stop_cause_matched,
                                    "stopReceiptExitCode": receipt_exit_code,
                                    "stopReceiptReason": receipt_reason,
                                    "stopReceiptProcessStarted": receipt_process_started,
                                    "unreleasedLeasesCount": int(new_leases),
                                    "outboxEventTypeCounts": ev_counts,
                                    "supervisor125Stages": new_run_stages,
                                    "dockerContainerStatusCounts": docker_status_counts(),
                                    "workerErrorCodeCounts": dict(cycle_worker_errors),
                                    "elapsedReconnectToEnqueueSec": elapsed_reconn_to_enq,
                                    "elapsedEnqueueToTerminalSec": elapsed_enq_to_term,
                                },
                            }
                            report["cycles"].append(cycle_rec)

                            # Aggregate sanitized counters
                            summary = report["summary"]
                            summary["completedCycles"] += 1
                            if enq_http_status != 202:
                                enq_key = f"{enq_http_status}:{enq_error_code}"
                                summary["enqueueNon202CodeCounts"][enq_key] = summary["enqueueNon202CodeCounts"].get(enq_key, 0) + 1
                            if cycle_ok:
                                summary["passedCycles"] += 1
                            else:
                                summary["failedCycles"] += 1
                                ec_key = "null" if receipt_exit_code is None else str(receipt_exit_code)
                                summary["failedNewRunExitCodeCounts"][ec_key] = summary["failedNewRunExitCodeCounts"].get(ec_key, 0) + 1
                                summary["failedNewRunStopCauseCounts"][db_stop_cause] = summary["failedNewRunStopCauseCounts"].get(db_stop_cause, 0) + 1
                                summary["failedNewRunReceiptReasonCounts"][receipt_reason] = summary["failedNewRunReceiptReasonCounts"].get(receipt_reason, 0) + 1
                            for st_dict in (disc_stages, new_run_stages):
                                for st_name, st_cnt in st_dict.items():
                                    summary["supervisor125StageTotals"][st_name] = summary["supervisor125StageTotals"].get(st_name, 0) + st_cnt
                    finally:
                        for ctx in contexts.values():
                            ctx.close()
                        browser.close()
        finally:
            stop_workers.set()
            worker_thread.join(timeout=15)
            renewal_worker.close()

        report["summary"]["pageErrorCount"] = page_error_count
        report["summary"]["unexpectedWorkerErrorCounts"] = dict(total_worker_errors)
        all_passed = (
            report["summary"]["completedCycles"] == total_cycles
            and report["summary"]["failedCycles"] == 0
            and not report["summary"]["supervisor125StageTotals"]
            and page_error_count == 0
        )
        report["status"] = "PASS" if all_passed else "FAIL"
        assert all_passed, (
            f"Reconnect repeat failed: passed={report['summary']['passedCycles']}/{total_cycles}, "
            f"failed={report['summary']['failedCycles']}, "
            f"supervisor125={report['summary']['supervisor125StageTotals']}, "
            f"exitCodes={report['summary']['failedNewRunExitCodeCounts']}, "
            f"stopCauses={report['summary']['failedNewRunStopCauseCounts']}"
        )
    except Exception as exc:
        if report["status"] == "RUNNING":
            report["status"] = "ERROR"
            report["errorClass"] = safe_error_class(exc)
        raise
    finally:
        report["summary"]["pageErrorCount"] = page_error_count
        report["summary"]["unexpectedWorkerErrorCounts"] = dict(total_worker_errors)
        OUT_DIR.mkdir(parents=True, exist_ok=True)
        sanitized_json = assert_sanitized_json(report)
        (OUT_DIR / f"reconnect-repeat-shard-{shard_index}.json").write_text(sanitized_json + "\n", encoding="utf-8")
        proc = daemon_holder["proc"]
        if proc is not None and proc.poll() is None:
            proc.terminate()
            try:
                proc.communicate(timeout=10)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.communicate(timeout=5)
        with psycopg.connect(admin_base_dsn, autocommit=True) as conn:
            conn.execute(
                "SELECT pg_terminate_backend(pid) FROM pg_stat_activity WHERE datname=%s AND pid<>pg_backend_pid()",
                (db_name,),
            )
            conn.execute(sql.SQL("DROP DATABASE IF EXISTS {}").format(sql.Identifier(db_name)))
            conn.execute(sql.SQL("DROP ROLE IF EXISTS {}").format(sql.Identifier(runtime_role)))
            conn.execute(sql.SQL("DROP ROLE IF EXISTS {}").format(sql.Identifier(biz_role)))
