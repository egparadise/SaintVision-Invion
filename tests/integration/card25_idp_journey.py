from __future__ import annotations

import base64
import concurrent.futures
from contextlib import contextmanager
from dataclasses import asdict
from datetime import datetime, timedelta, timezone
import hashlib
import http.client
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import mimetypes
import os
from pathlib import Path
import re
import secrets
import select
import socket
import ssl
import subprocess
import sys
from threading import Event, Lock, Thread
import time
import traceback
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
from inv.identity import public_subject as oidc_subject_id
from inv.ids import new_id
from inv.long_runs import RenewalWorker
from inv.node_channels import node_uri, provision_channel
from inv.node_transport import NodeDelivery, NodeTLSClient
from inv.object_store import LocalObjects
from inv.observation import NodeObservation
from inv.remote_git import GitHubRepository
from inv.sandbox import SandboxProfile
from inv.sessions import RenewalAuthority
from inv.snapshots import SnapshotStore
from inv.tooling import NodePrincipal
from inv.workspace_files import decode_snapshot
from inv import workspace_config as ws_config_mod
import card25_idp_support as real
from node_polling import poll_resources
from pki_support import authority, credentials, issue
from saintvision.ids import new_id as business_id
from saintvision.server import create_app
from test_approval_browser import ROOT, pytestmark as browser_marks
from test_live_workspace_browser import CONTRAST, OnlyTheHostIsReplaced

pytestmark = [
    *browser_marks,
    pytest.mark.skipif(
        sys.platform != "linux" or not os.getenv("INV_TEST_OBJECT_STORE") or os.getenv("INV_RUN_NODE_TESTS") != "1",
        reason="Linux disposable runner with real Go inv-node + MinIO required",
    ),
]

DIST_DIR = ROOT / "apps" / "web" / "dist"
OUT_DIR = ROOT / ".work" / "next-core-resume-journey"
SHOT_DIR = OUT_DIR / "screenshots"

_WRITE_SQL_RE = re.compile(
    r"\b(INSERT|UPDATE|DELETE|DROP|ALTER|CREATE|TRUNCATE|GRANT|REVOKE|COPY|MERGE|CALL)\b",
    re.IGNORECASE,
)


def shown(locator, text=None, timeout=15_000) -> bool:
    """Wait for what a check is about to read, and say whether it came. The check must use the answer or read again."""
    from playwright.sync_api import expect

    try:
        if text is None:
            expect(locator.first).to_be_visible(timeout=timeout)
        else:
            expect(locator.first).to_contain_text(text, timeout=timeout)
    except AssertionError:
        return False
    return True


def _problem_code(resp) -> str:
    try:
        body = resp.json()
        if isinstance(body, dict):
            code = body.get("code")
            if isinstance(code, str):
                return code
    except Exception:
        pass
    return ""


def _classify_disconnect_error(exc: Exception) -> tuple[bool, str]:
    """Return (is_expected_disconnect_transport_error, category_key)."""
    if isinstance(exc, DomainError):
        if exc.code == "NODE-0030":
            return True, f"DomainError:{exc.code}"
        return False, f"DomainError:{exc.code}"
    if isinstance(
        exc,
        (
            OSError,
            ConnectionError,
            TimeoutError,
            concurrent.futures.TimeoutError,
            ssl.SSLError,
            http.client.HTTPException,
        ),
    ):
        return True, type(exc).__name__
    return False, type(exc).__name__


def _record_worker_exception(
    report: dict,
    lock: Lock,
    phase: str,
    exc: Exception,
    *,
    node_down: Event | None,
) -> None:
    expected, kind = _classify_disconnect_error(exc)
    detail = f"{phase}:{kind}:{exc}"
    with lock:
        if node_down is not None and node_down.is_set():
            bucket = report.setdefault(
                "disconnectWorkerErrors",
                {"counts": {}, "samples": {}, "unexpected": []},
            )
            key = f"{phase}:{kind}"
            bucket["counts"][key] = bucket["counts"].get(key, 0) + 1
            bucket["samples"].setdefault(key, str(exc)[:300])
            if not expected:
                bucket["unexpected"].append(detail)
                report["workerErrors"].append(f"unexpected_during_disconnect:{detail}")
        else:
            report["workerErrors"].append(detail)


_NON_ERROR_STATUS_ALERT_TESTIDS: frozenset[str] = frozenset({
    "long-run-stop-notice",
    "long-run-waiting-node",
    "evidence-long-run-notice",
    "fabric-disclaimer-banner",
})


def _scan_page_alerts(
    page,
    screen_label: str,
    report: dict,
    *,
    allow_testids: tuple[str, ...] = (),
    allow_substrings: tuple[str, ...] = (),
    add_finding_fn=None,
) -> list[dict]:
    """Inspect every visible role='alert' on screen; record and fail on any unexpected error alert."""
    unexpected_here: list[dict] = []
    try:
        alerts = page.locator('[role="alert"]')
        count = alerts.count()
        for idx in range(count):
            el = alerts.nth(idx)
            try:
                if not el.is_visible():
                    continue
                testid = el.get_attribute("data-testid") or ""
                text = " ".join(el.inner_text().split())
            except Exception:
                continue
            if not text:
                continue
            entry = {"screen": screen_label, "testid": testid, "text": text[:300]}
            if testid in _NON_ERROR_STATUS_ALERT_TESTIDS:
                report.setdefault("informationalAlertsObserved", []).append(entry)
                continue
            is_allowed = (
                (bool(testid) and testid in allow_testids)
                or any(sub in text for sub in allow_substrings)
            )
            if is_allowed:
                report.setdefault("expectedAlertsObserved", []).append(entry)
            else:
                unexpected_here.append(entry)
                report.setdefault("unexpectedAlerts", []).append(entry)
                if add_finding_fn is not None:
                    add_finding_fn(
                        "unexpected_ui_alert",
                        "PRODUCT_BUG",
                        f"예상하지 못한 오류 알림 표시 ({screen_label})",
                        f"testid={testid!r}, text={text[:300]!r}",
                    )
    except Exception as exc:
        entry = {"screen": screen_label, "testid": "alert_scan_error", "text": str(exc)[:300]}
        unexpected_here.append(entry)
        report.setdefault("unexpectedAlerts", []).append(entry)
    return unexpected_here


def _open_run_detail_and_wait_shards(page, run_id: str) -> None:
    """Open RunDetail for run_id and wait for GET /runs/{run_id}/shards to settle so shard alerts cannot race."""
    try:
        with page.expect_response(
            lambda r: f"/runs/{run_id}/shards" in r.url and r.request.method == "GET",
            timeout=10_000,
        ):
            page.get_by_text(run_id).first.click()
        # Allow React state update from shards response catch/then to render into DOM
        time.sleep(0.35)
    except Exception:
        # If RunDetail was already open or shards response already settled, let DOM settle briefly
        time.sleep(0.6)


class _AuditedConnection:
    """Wraps a psycopg connection to genuinely audit post-upgrade test-harness SQL statements."""

    def __init__(self, conn, audit: dict, lock: Lock, teardown_flag: dict):
        self._conn = conn
        self._audit = audit
        self._lock = lock
        self._teardown_flag = teardown_flag

    def execute(self, query, params=None, *args, **kwargs):
        if isinstance(query, sql.Composable):
            q_str = query.as_string(self._conn)
        else:
            q_str = str(query)
        compact = " ".join(q_str.split())
        with self._lock:
            if self._teardown_flag["active"]:
                self._audit["teardownStatementCount"] += 1
            elif re.match(r"^\s*SELECT\b", compact, re.IGNORECASE) and not _WRITE_SQL_RE.search(compact):
                self._audit["readOnlyObservationCount"] += 1
                sample = compact[:120]
                if sample not in self._audit["readOnlySamples"] and len(self._audit["readOnlySamples"]) < 30:
                    self._audit["readOnlySamples"].append(sample)
            else:
                self._audit["unexpectedWriteSql"].append(compact[:240])
        return self._conn.execute(query, params, *args, **kwargs)

    def __enter__(self):
        self._conn.__enter__()
        return self

    def __exit__(self, exc_type, exc_val, exc_tb):
        return self._conn.__exit__(exc_type, exc_val, exc_tb)

    def __getattr__(self, name):
        return getattr(self._conn, name)


DEMO_PROGRAM = (
    "from pathlib import Path\n"
    "Path('outputs').mkdir(exist_ok=True)\n"
    "Path('outputs/result.txt').write_text('final-journey-run1-ok\\n', encoding='utf-8')\n"
    "print('final-journey-run1-complete', flush=True)\n"
)

# Verbatim 3-line Python web terminal example from 05-first-account-to-resume.md (lines 158-160)
TERMINAL_PROGRAM = (
    'print("이름을 넣으세요", flush=True)\n'
    'name = input()\n'
    'print("받은 글자:", name)\n'
)

DISCONNECT_PROGRAM = (
    "import time\n"
    "from pathlib import Path\n"
    "print('final-journey-disconnect-started', flush=True)\n"
    "time.sleep(90)\n"
    "Path('outputs').mkdir(exist_ok=True)\n"
    "Path('outputs/should_not_finish.txt').write_text('unexpected\\n', encoding='utf-8')\n"
)

POST_RECONNECT_PROGRAM = (
    "from pathlib import Path\n"
    "Path('outputs').mkdir(exist_ok=True)\n"
    "Path('outputs/post_reconnect.txt').write_text('final-journey-post-reconnect-ok\\n', encoding='utf-8')\n"
    "print('final-journey-post-reconnect-complete', flush=True)\n"
)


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
    assert res.returncode in allowed_codes, (
        f"CLI failed (rc={res.returncode}): {' '.join(args)}\nSTDOUT:\n{res.stdout}\nSTDERR:\n{res.stderr}"
    )
    return res


def mount_prod_spa(app):
    assert (DIST_DIR / "index.html").is_file(), f"Missing built production bundle at {DIST_DIR}"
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
def served_prod_app(app, port: int, realm):
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="critical", access_log=False, lifespan="on", ssl_certfile=str(realm/"server-chain.pem"), ssl_keyfile=str(realm/"server-key.pem")))
    thread = Thread(target=server.run, daemon=True)
    thread.start()
    try:
        for _ in range(150):
            if server.started:
                break
            time.sleep(0.1)
        assert server.started, "Production ASGI server failed to start"
        yield f"https://portal.test:{port}"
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
    err_f = stderr_log.open("a", encoding="utf-8")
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
    assert ready, f"inv-node startup timed out: {stderr_log.read_text(errors='replace')[-1500:]}"
    first_line = proc.stdout.readline()
    assert first_line, f"inv-node exited early: {stderr_log.read_text(errors='replace')[-1500:]}"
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


def test_final_ui_full_journey_official_cli(monkeypatch, tmp_path):
    try:
        journey(monkeypatch,tmp_path)
    except Exception as exc:
        lines=[t.lineno for t in traceback.extract_tb(exc.__traceback__) if "card25_idp" in t.filename]
        OUT_DIR.mkdir(parents=True,exist_ok=True)
        if not (OUT_DIR/"journey-report.json").exists():
            (OUT_DIR/"journey-report.json").write_text(json.dumps(dict(real.facts,lines=lines,error=type(exc).__name__)))
        pytest.fail("check failed",pytrace=False)


def journey(monkeypatch, tmp_path):
    """Run the complete release UI journey with zero workarounds and zero direct SQL post-upgrade."""
    from playwright.sync_api import expect, sync_playwright

    SHOT_DIR.mkdir(parents=True, exist_ok=True)
    report_lock = Lock()
    sql_teardown_flag = {"active": False}
    report: dict = {
        "schemaVersion": "final-ui-full-journey:2",
        "sourceSha": os.getenv("GITHUB_SHA", "local"),
        "baseFinalReleaseSha": os.getenv("BASE_FINAL_RELEASE_SHA", "72af3e4257462a98f6af2e7c55ddae05adbcefed"),
        "operationalAcceptance": False,
        "postUpgradeSqlAudit": {
            "instrumented": True,
            "readOnlyObservationCount": 0,
            "readOnlySamples": [],
            "unexpectedWriteSql": [],
            "teardownStatementCount": 0,
        },
        "directSqlDefects": [],
        "cliSteps": [],
        "checks": {},
        "findings": [],
        "pageErrors": [],
        "workerErrors": [],
        "observationsAskedAgain": {"409": 0, "503": 0, "exhausted": 0},
        "disconnectWorkerErrors": {"counts": {}, "samples": {}, "unexpected": []},
        "unexpectedAlerts": [],
        "expectedAlertsObserved": [],
        "informationalAlertsObserved": [],
    }

    def record_cli(step: str, command: str, detail: dict):
        report["cliSteps"].append({"step": step, "command": command, "status": "PASS", "detail": detail})

    def record_check(key: str, status: str, detail: dict, screenshot: str | None = None):
        report["checks"][key] = {"status": status, "screenshot": screenshot, **detail}

    def add_finding(step: str, kind: str, summary: str, detail: str = ""):
        with report_lock:
            report["findings"].append({"step": step, "kind": kind, "summary": summary, "detail": detail})

    def take_shot(*args, **kwargs):
        return None

    port = free_port()
    origin = f"https://portal.test:{port}"
    realm = tmp_path / "realm"
    subjects = real.start(realm, origin)
    real.phase("installation")
    admin_base_dsn = os.environ["INV_TEST_ADMIN_DSN"]
    admin_info = conninfo_to_dict(admin_base_dsn)
    db_name = "saintvision_lan_resume"
    runtime_role = "inv_lan_runtime_resume"
    runtime_pass = secrets.token_hex(32)
    biz_role = f"inv_uj_bz_{uuid4().hex[:10]}"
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

    try:
        # =====================================================================
        # Empty cluster and new official LAN installation
        # =====================================================================
        with psycopg.connect(admin_base_dsn, autocommit=True) as conn:
            conn.execute(sql.SQL("CREATE DATABASE {} TEMPLATE template0").format(sql.Identifier(db_name)))

        alembic_env = {"INV_MIGRATION_DSN": owner_alembic_dsn, "INV_DATABASE_URL": owner_alembic_dsn}
        from cryptography import x509
        from cryptography.x509.oid import NameOID
        from lan_pki import private_pem
        from psycopg.conninfo import make_conninfo

        pilot = tmp_path / "pilot"

        def dsnfile(user, password):
            pw = tmp_path / (user + ".pass")
            pw.write_text(f"127.0.0.1:5432:{db_name}:{user}:{password}\n")
            pw.chmod(0o600)
            path = tmp_path / (user + ".dsn")
            path.write_text(
                make_conninfo(host="127.0.0.1", port=5432, user=user, dbname=db_name, passfile=str(pw))
            )
            path.chmod(0o600)
            return str(path)

        port0 = free_port()
        ip = subprocess.check_output(
            ["docker", "network", "inspect", "bridge", "-f", "{{(index .IPAM.Config 0).Gateway}}"],
            text=True,
        ).strip()
        cli = ["tools/lan_pilot.py", "--state", str(pilot)]
        run_cli(
            [
                *cli,
                "init",
                "--server-ip",
                ip,
                "--node-ip",
                ip,
                "--allow-server-node-colocation",
                "--node-port",
                str(port0),
                "--admin-dsn-file",
                dsnfile("postgres", admin_info["password"]),
                "--runtime-dsn-file",
                dsnfile(runtime_role, runtime_pass),
            ],
            env_extra=alembic_env,
            timeout=180,
        )
        state = json.loads((pilot / "private-state.json").read_text())
        tenant_id, epoch_id, node_id = state["tenantId"], state["epoch"], state["nodeId"]
        key = Ed25519PrivateKey.generate()
        csr = (
            x509.CertificateSigningRequestBuilder()
            .subject_name(x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, node_id)]))
            .sign(key, None)
        )
        (tmp_path / "node.csr").write_bytes(csr.public_bytes(Encoding.PEM))
        run_cli([*cli, "enroll", "--csr", str(tmp_path / "node.csr")], env_extra=alembic_env)
        print("PILOT initialized and enrolled", flush=True)
        node_key = tmp_path / "node.key"
        node_key.write_bytes(private_pem(key))
        node_key.chmod(0o600)
        node_principal = NodePrincipal(tenant_id, node_id)
        server_files = dict(
            ca_file=pilot / "ca.pem", certificate_file=pilot / "public/node-cert.pem", key_file=node_key
        )
        client_files = dict(
            ca_file=pilot / "ca.pem",
            certificate_file=pilot / "control-cert.pem",
            key_file=pilot / "control-key.pem",
        )
        peer_policy = pilot / "peer-policy.json"
        node_listen = f"{ip}:{port0}"
        cpu_res_id, mem_res_id = new_id("res"), new_id("res")
        issuer = real.ISSUER
        with psycopg.connect(owner_dsn, autocommit=True) as conn:
            conn.execute(
                sql.SQL("CREATE ROLE {} LOGIN PASSWORD {} NOSUPERUSER NOBYPASSRLS IN ROLE inv_app").format(
                    sql.Identifier(biz_role), sql.Literal(biz_pass)
                )
            )
        node_dir = tmp_path / "node"
        node_dir.mkdir(mode=0o700)
        state_dir = node_dir / "state"
        state_dir.mkdir(mode=0o700)
        signing_key = Ed25519PrivateKey.generate()
        renewal_key = Ed25519PrivateKey.generate()
        pub_key_file = node_dir / "public.key"
        pub_key_file.write_bytes(signing_key.public_key().public_bytes_raw())
        # maxLeaseWindowSeconds=50 (matches CP MAX_LEASE_WINDOW_SECONDS=50); during Check 3
        # we keep inv-node down >60s so both PID 1 renewal_expired (50s) and mark_offline (45s) fire.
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

        role_chk = json.loads(run_cli(["tools/check_migration_roles.py"], env_extra=alembic_env).stdout)
        assert role_chk["ready"] is True, role_chk
        run_cli(["-m", "alembic", "upgrade", "head"], env_extra=alembic_env, timeout=180)
        record_cli(
            "00_fresh_install_0090", "alembic upgrade head", {"pendingRoles": role_chk["pendingRoles"]}
        )

        # Instrument psycopg.connect for owner/admin DSNs from this exact point onward so every
        # post-upgrade test-harness SQL statement is genuinely counted and any unexpected write fails.
        _orig_psycopg_connect = psycopg.connect

        def _audited_psycopg_connect(conninfo="", *args, **kwargs):
            conn = _orig_psycopg_connect(conninfo, *args, **kwargs)
            if conninfo in (owner_dsn, admin_base_dsn):
                return _AuditedConnection(conn, report["postUpgradeSqlAudit"], report_lock, sql_teardown_flag)
            return conn

        monkeypatch.setattr(psycopg, "connect", _audited_psycopg_connect)

        # =====================================================================
        # STRICTLY OFFICIAL OPERATOR CLIs ONLY FROM HERE ONWARD (ZERO DIRECT SQL!)
        # =====================================================================
        key_file = tmp_path / "workspace-signer.pem"
        key_file.write_bytes(signing_key.private_bytes(Encoding.PEM, PrivateFormat.PKCS8, NoEncryption()))
        key_file.chmod(0o600)
        working_root = tmp_path / "working"
        working_root.mkdir(mode=0o700)
        restore_root = tmp_path / "restores"
        restore_root.mkdir(mode=0o700)
        snapshot_root = tmp_path / "snapshots"
        snapshot_root.mkdir(mode=0o700)
        git_token_file = tmp_path / "git-token"
        git_token_file.write_text("synthetic-credential-never-sent", encoding="utf-8")
        git_token_file.chmod(0o600)

        profile_dict = asdict(profile)
        for field in ("images", "executables"):
            profile_dict[field] = sorted(profile_dict[field])
        obj_store_cfg = json.loads(os.environ["INV_TEST_OBJECT_STORE"])
        store_json_path = tmp_path / "object-store-config.json"
        store_json_path.write_text(json.dumps(obj_store_cfg), encoding="utf-8")
        store_json_path.chmod(0o600)

        api_config_path = tmp_path / "api.json"
        api_config_path.write_text(
            json.dumps({
                "identity": {
                    "tenant_id": tenant_id,
                    "issuer": issuer,
                    "audience": "sv-api",
                    "client_ids": ["sv-portal"],
                    "jwks_file": str(realm/"trust.json"),
                },
                "allowedOrigins": [origin],
                "business": True,
                "userUploads": True,
                "configurationReadiness": {"objectStore": obj_store_cfg},
                "workspace": {
                    "workingRoot": str(working_root),
                    "nodeId": node_id,
                    "resources": {"cpu": cpu_res_id, "memory": mem_res_id},
                    "profile": profile_dict,
                    "policyVersion": "journey-policy:1",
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
            "INV_READINESS_DSN": owner_dsn,
            "INV_API_CONFIG": str(api_config_path),
            "INV_OBSERVER_CONFIG": str(observer_cfg_path),
            "INV_RUNTIME_DSN": runtime_dsn,
            "INV_DATABASE_URL": runtime_dsn,
            "INV_RECOVERY_EPOCH": epoch_id,
            "INV_BUSINESS_DSN": biz_dsn,
        }


        # CLI 2: Accounts (requester, approver1, approver2, viewer, unassigned)
        actors = real.actors
        user_ids = {actor: business_id("user") for actor in actors}
        for actor in actors:
            acc_res = json.loads(run_cli(
                ["tools/provision_account.py", "--tenant", tenant_id, "--user", user_ids[actor],
                 "--issuer", issuer, "--sub", subjects[actor], "--account-only", "--apply",
                 "--reason", "Official CLI account bootstrap"],
                env_extra=op_env,
            ).stdout)
            assert acc_res["linked"] is True, acc_res
        record_cli("02_accounts", "tools/provision_account.py --account-only", {"count": len(actors)})

        # CLI 3: Operator & business admin grants (including can_git for requester & can_approve for approver1/2)
        def grant_op(actor: str, perm: str, person_id: str | None = None):
            base = ["tools/provision_operator_grants.py", "--tenant", tenant_id, "--user-id", user_ids[actor], "--grant", perm]
            if person_id:
                base.extend(["--person-id", person_id])
            chk = json.loads(run_cli([*base, "--check"], env_extra=op_env).stdout)
            assert chk["confirm"], chk
            app = json.loads(run_cli(
                [*base, "--apply", "--confirm", chk["confirm"], "--reason", f"Official CLI grant {perm}"],
                env_extra=op_env,
            ).stdout)
            assert app["applied"] is True and perm in app["after"], app

        grant_op("requester", "users.manage")
        grant_op("requester", "resources.manage")
        grant_op("requester", "can_contain", str(uuid4()))
        grant_op("requester", "can_resume")
        grant_op("requester", "can_git")
        grant_op("approver1", "can_approve", str(uuid4()))
        grant_op("approver2", "can_approve", str(uuid4()))
        record_cli("03_operator_grants", "tools/provision_operator_grants.py", {"granted": 7})

        # CLI 4: Upload limits + initial upload maintenance
        ul_chk = json.loads(run_cli(
            ["tools/provision_upload_limits.py", "--tenant", tenant_id,
             "--max-bytes", "1073741824", "--max-active", "2", "--check"],
            env_extra=op_env,
        ).stdout)
        run_cli(
            ["tools/provision_upload_limits.py", "--tenant", tenant_id,
             "--max-bytes", "1073741824", "--max-active", "2", "--apply",
             "--confirm", ul_chk["confirm"], "--reason", "Official CLI upload limits"],
            env_extra=op_env,
        )
        maint = json.loads(run_cli(
            ["tools/maintain_user_uploads.py", "--tenant", tenant_id, "--epoch", epoch_id, "--object-store", str(store_json_path)],
            env_extra=op_env,
        ).stdout)
        assert maint["errors"] == 0, maint
        record_cli("04_upload_limits", "tools/provision_upload_limits.py + maintain_user_uploads.py", {"errors": 0})

        # The LAN installer already enrolled the node.
        run_cli(["-m", "inv.observer_worker", "--once"], env_extra=op_env)

        # CLI 6: Node resources & execution limits
        ne_base = [
            "tools/provision_node_execution.py",
            "--tenant", tenant_id, "--node", node_id,
            "--ca", str(client_files["ca_file"]),
            "--cert", str(client_files["certificate_file"]),
            "--key", str(client_files["key_file"]),
        ]
        res_args = ["--cpu-id", cpu_res_id, "--cpu", "1000", "--memory-id", mem_res_id, "--memory", str(1024 ** 3)]
        res_chk = json.loads(run_cli([*ne_base, *res_args, "--check"], env_extra=op_env).stdout)
        run_cli([*ne_base, *res_args, "--apply", "--confirm", res_chk["confirm"], "--reason", "Official CLI node resources"], env_extra=op_env)
        lim_chk = json.loads(run_cli([*ne_base, "--limits", str(limits_copy), "--check"], env_extra=op_env).stdout)
        run_cli([*ne_base, "--limits", str(limits_copy), "--apply", "--confirm", lim_chk["confirm"], "--reason", "Official CLI node limits"], env_extra=op_env)
        record_cli("06_node_resources_and_limits", "tools/provision_node_execution.py", {"maxLeaseWindowSeconds": 50})

        # Capture the WorkspaceAPI instance unchanged so we can bind the synthetic Git repository
        # to the UI-created project_id (matching operator api.json gitRepositories config) while
        # OnlyTheHostIsReplaced stands in ONLY for the external GitHub HTTPS host.
        ws_holder: dict = {}
        orig_configured_workspace = ws_config_mod.configured_workspace

        def capture_workspace(*args, **kwargs):
            res = orig_configured_workspace(*args, **kwargs)
            ws_holder["api"] = res
            return res

        monkeypatch.setattr(ws_config_mod, "configured_workspace", capture_workspace)
        OnlyTheHostIsReplaced.install(monkeypatch)

        monkeypatch.setenv("INV_API_CONFIG", str(api_config_path))
        monkeypatch.setenv("INV_RUNTIME_DSN", runtime_dsn)
        monkeypatch.setenv("INV_RECOVERY_EPOCH", epoch_id)
        monkeypatch.setenv("INV_BUSINESS_DSN", biz_dsn)

        app = create_app()
        real.callback(app)
        mount_prod_spa(app)

        db_kernel = Database(runtime_dsn, recovery_epoch=epoch_id)
        tls_client = NodeTLSClient(**{k: str(v) for k, v in client_files.items()})
        renewal_auth = RenewalAuthority((renewal_key,), frozenset({"journey-policy:1"}), frozenset({profile.version}))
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
                    _record_worker_exception(report, report_lock, "delivery", exc, node_down=node_down)
                try:
                    futs = renewal_worker.sweep(tenant_id)
                    for fut in futs:
                        try:
                            fut.result(timeout=3)
                        except Exception as exc:
                            _record_worker_exception(report, report_lock, "renewal", exc, node_down=node_down)
                except Exception as exc:
                    _record_worker_exception(report, report_lock, "renewal_sweep", exc, node_down=node_down)
                if time.monotonic() - last_obs >= 4.0:
                    try:
                        if not node_down.is_set():
                            poll_resources(observer, node_principal, report)
                    except Exception as exc:
                        _record_worker_exception(report, report_lock, "obs_poll", exc, node_down=node_down)
                    try:
                        observer.mark_offline(tenant_id)
                    except Exception as exc:
                        _record_worker_exception(report, report_lock, "obs_offline", exc, node_down=None)
                    last_obs = time.monotonic()
                stop_workers.wait(0.25)

        worker_thread = Thread(target=run_workers, daemon=True)
        worker_thread.start()

        try:
            with served_prod_app(app, port, realm):
                with sync_playwright() as p:
                    browser = p.chromium.launch(headless=True)
                    for a in actors:
                        real.setup_session(browser,a,origin)
                    setup = {a: real.setup_session(browser,a,origin) for a in actors}
                    contexts = {}
                    pages = {}
                    for actor in actors:
                        ctx = browser.new_context(viewport={"width": 1520, "height": 980}, accept_downloads=True)
                        page = ctx.new_page()
                        page.set_default_timeout(25_000)
                        page.on("pageerror", lambda err, a=actor: report["pageErrors"].append({"actor": a, "error": str(err)}))
                        contexts[actor] = ctx
                        pages[actor] = page

                    def login_actor(actor: str, page):
                        page.add_init_script(real.config)
                        page.goto(origin + "/", wait_until="domcontentloaded")
                        btn = page.get_by_role("button", name="조직 계정으로 로그인")
                        expect(btn).to_be_visible(timeout=15_000)
                        btn.click()
                        real.authenticate(page,actor)
                        real.phase("portal-"+actor)
                        expect(page.get_by_role("button", name="로그아웃")).to_be_visible(timeout=20_000)

                    try:
                        # =====================================================================
                        # STEP A: Login + Check 4 (prod hides simulation tabs) + Project & Members
                        # =====================================================================
                        for actor in ("requester",):
                            login_actor(actor, pages[actor])
                        req_page, app1_page, app2_page = pages["requester"], pages["approver1"], pages["approver2"]

                        hidden_sim = {
                            "분산 복구": req_page.get_by_text("분산 복구").count(),
                            "자연어 요청": req_page.get_by_text("자연어 요청").count(),
                            "배포 후보": req_page.get_by_text("배포 후보").count(),
                        }
                        if any(v > 0 for v in hidden_sim.values()):
                            add_finding("check4_sim_hidden", "UI_BUG", "운영 빌드에서 모의 화면 텍스트가 노출됨", json.dumps(hidden_sim, ensure_ascii=False))
                        record_check("check4_prod_sim_hidden", "PASS" if all(v == 0 for v in hidden_sim.values()) else "FAIL",
                                     {"hiddenCounts": hidden_sim}, take_shot(req_page, "01_login_prod_hidden.png"))

                        def control(actor, path, body=None):
                            h = {
                                "Authorization": "Bearer " + setup[actor],
                                "Idempotency-Key": uuid4().hex,
                            }
                            url = origin + "/v1/operations/" + path
                            resp = (
                                httpx.get(url, headers=h)
                                if body is None
                                else httpx.post(url, json=body, headers=h)
                            )
                            real.facts["gateResponse"]=resp.status_code
                            assert resp.is_success, (path, resp.status_code, resp.text[:350])
                            return resp.json()

                        real.phase("gate")
                        gate = control("requester", "kill-switch")
                        assert gate["killSwitchActive"]
                        args = {"expectedVersion": gate["version"], "reasonCode": "maintenance"}
                        path = "containment-approvals"
                        v = control("requester", path, dict(args, operation="clear", nodeId=None))
                        path += "/" + v["approvalId"]
                        for who in ["approver1", "approver2"]:
                            challenge = control(who, path + "/challenge", {})
                            vote = control(who, path + "/decision", dict(challenge, decision="approve"))
                        assert vote["status"] == "approved"
                        assert not control(
                            "requester", "kill-switch/clear", dict(args, approvalId=v["approvalId"])
                        )["control"]["killSwitchActive"]
                        print("CONTROL two approvals and clear", flush=True)

                        # Create project in UI
                        req_page.get_by_role("button", name="+ 새 프로젝트").click()
                        modal = req_page.locator("[role='dialog'], form").last
                        inputs = modal.locator("input[type='text'], input:not([type])")
                        inputs.nth(0).fill("journey-proj-01")
                        inputs.nth(1).fill("최종 화면 여정 프로젝트")
                        with req_page.expect_response(lambda r: r.url.endswith("/v1/projects") and r.request.method == "POST") as created_proj:
                            req_page.get_by_role("button", name="프로젝트 생성", exact=True).click()
                        assert created_proj.value.status == 201, created_proj.value.text()
                        project_id = created_proj.value.json()["projectId"]
                        expect(req_page.get_by_role("button", name="Workspaces (S03)", exact=True)).to_be_visible(timeout=15_000)

                        # Bind synthetic Git repo alias 'sample' to this project (matching api.json workspace.gitRepositories)
                        ws_holder["api"].git_repositories["sample"] = GitHubRepository(
                            alias="sample",
                            projectId=project_id,
                            repository="owner/repo",
                            branch="test/synthetic",
                            tokenFile=str(git_token_file),
                        )

                        real.phase("members")
                        # Add project members via official API + official CLIs
                        for actor, role_code in (
                            ("approver1", "approver"),
                            ("approver2", "approver"),
                            ("viewer", "viewer"),
                        ):
                            resp = httpx.put(
                                f"{origin}/v1/projects/{project_id}/members/{user_ids[actor]}",
                                json={"roleCode": role_code},
                                headers={"Authorization": "Bearer " + setup["requester"], "Idempotency-Key": uuid4().hex},
                                timeout=15,
                            )
                            assert resp.status_code == 200, f"Member add {actor} failed: {resp.status_code} {resp.text}"

                        for actor, grant in (
                            ("requester", "request"),
                            ("approver1", "approve"),
                            ("approver2", "approve"),
                        ):
                            pg_res = json.loads(run_cli(
                                ["tools/provision_account.py", "--tenant", tenant_id, "--project", project_id,
                                 "--user", user_ids[actor], "--issuer", issuer, "--sub", subjects[actor],
                                 "--grant", grant, "--apply", "--reason", f"Official CLI project grant {grant}"],
                                env_extra=op_env,
                            ).stdout)
                            assert pg_res["linked"] is True, pg_res
                        record_cli("07_project_grants", "tools/provision_account.py --project --grant", {"granted": 3})

                        pe_base = [
                            "tools/provision_project_execution.py",
                            "--tenant", tenant_id, "--project", project_id,
                            "--assign-node", node_id,
                            "--quota-bytes", str(128 * 1024 * 1024),
                            "--cpu-millis", "1000",
                            "--memory-bytes", str(512 * 1024 * 1024),
                        ]
                        pe_chk = json.loads(run_cli([*pe_base, "--check"], env_extra=op_env, allowed_codes=(0, 1)).stdout)
                        assert not pe_chk.get("blockers") and pe_chk.get("confirm"), pe_chk
                        run_cli([*pe_base, "--apply", "--confirm", pe_chk["confirm"], "--reason", "Official CLI project node assignment"], env_extra=op_env)
                        record_cli("08_project_node_assignment", "tools/provision_project_execution.py", {"assignedNode": True})

                        for actor in ("approver1", "approver2"):
                            login_actor(actor, pages[actor])

                        real.phase("workspace")
                        # Create Workspace -> ready
                        req_page.get_by_role("button", name="Workspaces (S03)", exact=True).click()
                        time.sleep(0.8)
                        ws_btn = req_page.get_by_role("button", name="+ 새 Workspace 생성하기")
                        if ws_btn.count() == 0:
                            ws_btn = req_page.get_by_role("button", name="+ 새 Workspace 생성")
                        ws_btn.first.click()
                        req_page.locator("[role='dialog'], form").last.locator("input").first.fill("work-journey-01")
                        with req_page.expect_response(lambda r: r.url.endswith("/workspaces") and r.request.method == "POST") as ws_resp:
                            req_page.get_by_role("button", name="Workspace 생성", exact=True).click()
                        assert ws_resp.value.status == 201, ws_resp.value.text()
                        workspace_id = ws_resp.value.json()["workspaceId"]
                        if ws_resp.value.json().get("status") != "ready":
                            retry_ws = req_page.get_by_role("button", name="준비 완료 재시도 (ready 전환)")
                            if retry_ws.count() > 0:
                                retry_ws.first.click()
                        expect(req_page.get_by_text("상태: 준비 완료(ready)")).to_be_visible(timeout=15_000)
                        record_check("setup_workspace_ready", "PASS", {"projectId": project_id, "workspaceId": workspace_id},
                                     take_shot(req_page, "02_workspace_ready.png"))

                        # Helper to prepare a Studio run
                        def studio_prepare_run(
                            file_path: str,
                            code_text: str,
                            objective: str,
                            *,
                            extra_files: list[tuple[str, str]] | None = None,
                            enable_terminal: bool = False,
                            check_studio_resume_unsupported: bool = False,
                        ) -> tuple[str, str]:
                            req_page.get_by_role("button", name="Workspaces (S03)", exact=True).click()
                            time.sleep(0.3)
                            req_page.get_by_role("button", name="🚀 개발 Studio (통합)", exact=True).click()
                            time.sleep(0.3)
                            ws_pick_btn = req_page.get_by_role("button", name="워크스페이스 work-journey-01 선택")
                            if ws_pick_btn.count() == 0:
                                step1_tab = req_page.get_by_test_id("studio-stepper-step-1")
                                if step1_tab.count() > 0:
                                    step1_tab.first.click()
                                    time.sleep(0.4)
                            with req_page.expect_response(lambda r: "/start-readiness" in r.url) as sr:
                                ws_pick_btn.click()
                            assert sr.value.status == 200 and sr.value.json()["canPrepare"] is True, sr.value.text()
                            req_page.get_by_role("button", name="다음: 자원 배치 & 노드 검토 →").click()
                            req_page.get_by_test_id("studio-cpu-size").select_option("0.5")
                            req_page.get_by_test_id("studio-memory-size").select_option("0.125")
                            req_page.get_by_role("button", name="다음: 코드 편집 & 실행 설정 →").click()
                            while req_page.get_by_test_id("studio-remove-file").count() > 0:
                                req_page.get_by_test_id("studio-remove-file").first.click()
                            for ex_path, ex_content in (extra_files or []):
                                req_page.get_by_test_id("studio-new-file-path").fill(ex_path)
                                req_page.get_by_role("button", name="파일 만들기", exact=True).click()
                                req_page.locator("textarea").first.fill(ex_content)
                            req_page.get_by_test_id("studio-new-file-path").fill(file_path)
                            req_page.get_by_role("button", name="파일 만들기", exact=True).click()
                            req_page.locator("textarea").first.fill(code_text)
                            req_page.get_by_test_id("studio-run-objective-input").fill(objective)
                            term_cb = req_page.get_by_test_id("studio-start-terminal")
                            if enable_terminal:
                                expect(term_cb).to_be_enabled(timeout=10_000)
                                term_cb.check()
                            elif term_cb.is_checked():
                                term_cb.uncheck()

                            if check_studio_resume_unsupported:
                                res_btn = req_page.get_by_test_id("studio-resume-prepare")
                                res_msg = req_page.get_by_test_id("studio-resume-unsupported")
                                btn_disabled = res_btn.count() > 0 and res_btn.first.is_disabled()
                                msg_visible = res_msg.count() > 0 and res_msg.first.is_visible()
                                msg_text = res_msg.first.inner_text() if msg_visible else ""
                                shot_res = take_shot(req_page, "03_studio_resume_unsupported.png")
                                if btn_disabled and msg_visible:
                                    record_check("check4_studio_resume_unsupported", "PASS",
                                                 {"disabled": True, "noticeText": msg_text}, shot_res)
                                else:
                                    add_finding("check4_studio_resume_unsupported", "UI_BUG",
                                                "Developer Studio 3단계 재개 버튼 비활성화 또는 미지원 안내 누락",
                                                f"disabled={btn_disabled}, visible={msg_visible}, text={msg_text}")
                                    record_check("check4_studio_resume_unsupported", "FAIL",
                                                 {"disabled": btn_disabled, "visible": msg_visible, "noticeText": msg_text}, shot_res)

                            captured_reqs: dict[str, dict] = {}

                            def _capture_run_req(req):
                                if req.method == "POST" and req.url.endswith(f"/v1/projects/{project_id}/runs"):
                                    try:
                                        captured_reqs["create_run"] = req.post_data_json
                                    except Exception:
                                        pass
                                elif req.method == "POST" and req.url.endswith("/start/prepare"):
                                    try:
                                        captured_reqs["start_prepare"] = req.post_data_json
                                    except Exception:
                                        pass

                            req_page.on("request", _capture_run_req)
                            try:
                                with req_page.expect_response(lambda r: r.url.endswith("/start/prepare")) as prep:
                                    req_page.get_by_role("button", name="⚡ 실행 준비 요청 (Create + Prepare)").click()
                            finally:
                                req_page.remove_listener("request", _capture_run_req)
                            assert prep.value.status == 201, prep.value.text()
                            pj = prep.value.json()
                            return extract_run_id(prep.value, pj), pj["approval"]["approvalId"], pj["approval"], captured_reqs

                        # Strict 2-person approval helper (checks Bug #4 rigorously on Run 1!)
                        def approve_two_people_strict(approval_id: str, tag: str, *, strict_bug4_audit: bool = False):
                            # Approver 1
                            app1_page.get_by_role("button", name="승인 센터", exact=True).click()
                            time.sleep(0.8)
                            ref1 = app1_page.get_by_role("button", name="🔄 새로고침")
                            if ref1.count() > 0:
                                ref1.first.click()
                                time.sleep(0.8)
                            app1_page.get_by_test_id(f"approval-item-{approval_id}").first.click()
                            btn1 = app1_page.get_by_role("button", name="승인 확정", exact=True)
                            expect(btn1).to_be_enabled(timeout=15_000)
                            with app1_page.expect_response(lambda r: r.url.endswith("/decision")) as d1:
                                btn1.click()
                            assert d1.value.status == 200, d1.value.text()
                            shot1 = take_shot(app1_page, f"{tag}_approver1.png")

                            self_blocked_ok = None
                            if strict_bug4_audit:
                                # Reload approver1's view of the same approval: 1st approver must see self-approval blocked
                                if ref1.count() > 0:
                                    ref1.first.click()
                                    time.sleep(0.8)
                                app1_page.get_by_test_id(f"approval-item-{approval_id}").first.click()
                                # The first vote is on screen before the button is judged; until then it is only busy.
                                first_vote_shown = shown(app1_page.get_by_test_id("approval-progress"), "1/2")
                                any_approve_btn = app1_page.get_by_role("button", name=re.compile(r"(승인 확정|2차 최종 승인 확정)"))
                                self_blocked_ok = first_vote_shown and (
                                    any_approve_btn.count() == 0
                                    or all(b.is_disabled() for b in any_approve_btn.all())
                                )
                                shot1_after = take_shot(app1_page, f"{tag}_approver1_self_blocked.png")
                            else:
                                shot1_after = shot1

                            # Approver 2
                            app2_page.get_by_role("button", name="승인 센터", exact=True).click()
                            time.sleep(0.8)
                            ref2 = app2_page.get_by_role("button", name="🔄 새로고침")
                            if ref2.count() > 0:
                                ref2.first.click()
                                time.sleep(0.8)
                            app2_page.get_by_test_id(f"approval-item-{approval_id}").first.click()

                            progress_el = app2_page.get_by_test_id("approval-progress")
                            shown(progress_el, "1/2")
                            progress_text = progress_el.first.inner_text() if progress_el.count() > 0 else ""
                            btn2 = app2_page.get_by_role("button", name="2차 최종 승인 확정", exact=True)
                            has_second_label = shown(btn2)
                            shot2_before = take_shot(app2_page, f"{tag}_approver2_before.png")

                            if strict_bug4_audit:
                                bug4_pass = bool(
                                    has_second_label
                                    and "1/2" in progress_text
                                    and self_blocked_ok
                                )
                                if not bug4_pass:
                                    add_finding("check1_bug4_first_approver", "UI_BUG",
                                                "1차 승인 후 2차 승인자 화면 또는 1차 승인자 자가 재승인 차단이 기준과 다름",
                                                f"has_second_label={has_second_label}, progress={progress_text!r}, self_blocked_ok={self_blocked_ok}")
                                record_check("check1_bug4_first_approver", "PASS" if bug4_pass else "FAIL", {
                                    "hasSecondButtonLabel": has_second_label,
                                    "progressText": progress_text,
                                    "firstApproverSelfBlocked": self_blocked_ok,
                                    "approver1SelfBlockedShot": shot1_after,
                                }, shot2_before)

                            expect(btn2).to_be_enabled(timeout=15_000)
                            with app2_page.expect_response(lambda r: r.url.endswith("/decision")) as d2:
                                btn2.click()
                            assert d2.value.status == 200, d2.value.text()
                            take_shot(app2_page, f"{tag}_approver2_done.png")

                        # =====================================================================
                        def compare(actual, expected, wrong):
                            def match(value):
                                assert actual == value
                            match(expected)
                            with pytest.raises(AssertionError):
                                match(wrong)
                        scenario = os.environ["CARD25_CASE"]
                        real.phase("submit")
                        run1_id,run1_approval_id,_,_=studio_prepare_run("scripts/run_demo.py",DEMO_PROGRAM,"Login journey")
                        real.phase("votes")
                        approve_two_people_strict(run1_approval_id, "04_run1", strict_bug4_audit=True)

                        req_page.get_by_role("button", name="승인 상태 다시 확인", exact=True).click()
                        expect(req_page.get_by_test_id("studio-start-approval-status")).to_contain_text("approved", timeout=15_000)
                        with req_page.expect_response(lambda r: r.url.endswith("/start/enqueue")) as enq1:
                            req_page.get_by_role("button", name="승인된 작업 시작 접수", exact=True).click()
                        assert enq1.value.status == 202, enq1.value.text()

                        deadline = time.monotonic() + 60.0
                        while time.monotonic() < deadline:
                            req_page.get_by_role("button", name="🔄 상태 새로고침").click()
                            badge = req_page.get_by_test_id("studio-execution-status-badge").inner_text()
                            if "SUCCEEDED" in badge:
                                break
                            time.sleep(1.5)
                        expect(req_page.get_by_test_id("studio-execution-status-badge")).to_contain_text("SUCCEEDED", timeout=15_000)
                        expect(req_page.get_by_test_id("studio-stop-receipt")).to_be_visible(timeout=15_000)
                        studio_stop_receipt_text = req_page.get_by_test_id("studio-stop-receipt").inner_text()
                        studio_body_text = req_page.locator("body").inner_text()
                        stale_receipt_bug = "미수신 (정지 영수증 대기 중)" in studio_body_text
                        studio_exit0_ok = "exitCode: 0" in studio_body_text
                        shot_studio_done = take_shot(req_page, "05a_studio_run1_succeeded.png")

                        # Navigate to Runs 실행 -> open run1_id -> verify status badge SUCCEEDED, exit code 0, & authenticated artifact download!
                        req_page.get_by_role("button", name="Runs 실행", exact=True).click()
                        expect(req_page.get_by_text(run1_id).first).to_be_visible(timeout=15_000)
                        _open_run_detail_and_wait_shards(req_page, run1_id)
                        expect(req_page.get_by_test_id("run-detail-status-badge")).to_have_text("SUCCEEDED", timeout=15_000)
                        expect(req_page.get_by_test_id("run-stop-receipt")).to_be_visible(timeout=15_000)
                        run1_stop_receipt_text = req_page.get_by_test_id("run-stop-receipt").inner_text()
                        run1_exit0_ok = ("종료 코드 0" in run1_stop_receipt_text and "프로세스 시작됨" in run1_stop_receipt_text)
                        req_page.get_by_test_id("tab-artifacts").click()
                        dl_btn = req_page.get_by_test_id("download-artifact-outputs/result.txt")
                        expect(dl_btn).to_be_visible(timeout=15_000)
                        with req_page.expect_response(lambda r: "/artifacts/content" in r.url) as art_resp:
                            with req_page.expect_download(timeout=20_000) as dl_rd:
                                dl_btn.click()
                        dl_fail = dl_rd.value.failure()
                        dl_bytes = Path(dl_rd.value.path()).read_bytes() if not dl_fail else b""
                        err_cnt = req_page.get_by_test_id("artifact-download-error").count()
                        compare(art_resp.value.status,200,403)
                        compare(dl_bytes,b"final-journey-run1-ok\n",b"wrong")
                        assert run1_exit0_ok and not err_cnt
                        real.facts.update(run=run1_id,approval=run1_approval_id,twoVotes=True,downloadCompared=True,exitZero=True)
                        for a in ("viewer","unassigned"):
                            page=pages[a]
                            login_actor(a,page)
                            headers={"Authorization":"Bearer "+setup[a]}
                            root=origin+"/v1/projects"
                            listed=httpx.get(root,headers=headers)
                            real.facts[a+"List"]=listed.status_code
                            assert listed.status_code==200
                            compare(project_id in listed.text,a=="viewer",a!="viewer")
                            res=httpx.get(root+"/"+project_id+"/runs",headers=headers)
                            real.facts[a+"Runs"]=res.status_code
                            assert res.status_code in (403,404)
                            for route,tail in (("result","/result"),("detail",""),("artifacts","/artifacts")):
                                denied_api=httpx.get(root+"/"+project_id+"/runs/"+run1_id+tail,headers=headers)
                                real.facts[a+route]=denied_api.status_code
                                compare(denied_api.status_code,403,200)
                                assert "AUTH-0030" in denied_api.text
                            if a=="viewer":
                                assert "AUTH-0030" in res.text
                                with page.expect_response(lambda r: "/runs" in r.url and r.status==403) as denied:
                                    page.get_by_role("button", name="Runs 실행", exact=True).click()
                                compare(denied.value.status,403,200)
                                assert "AUTH-0030" in denied.value.text()
                                expect(page.get_by_text("Run 작업 목록을 볼 권한 없음",exact=True)).to_be_visible()
                                expect(page.get_by_text("Run 작업 목록 동기화 실패",exact=True)).to_have_count(0)
                                real.facts["viewerExplicitDenial"]=True
                        setup.clear()
                        def open_editor():
                            req_page.get_by_role("button", name="Workspaces (S03)", exact=True).click()
                            time.sleep(0.3)
                            req_page.get_by_role("button", name="🚀 개발 Studio (통합)", exact=True).click()
                            time.sleep(0.3)
                            ws_pick_btn = req_page.get_by_role("button", name="워크스페이스 work-journey-01 선택")
                            if ws_pick_btn.count() == 0:
                                step1_tab = req_page.get_by_test_id("studio-stepper-step-1")
                                if step1_tab.count() > 0:
                                    step1_tab.first.click()
                                    time.sleep(0.4)
                            with req_page.expect_response(lambda r: "/start-readiness" in r.url) as sr:
                                ws_pick_btn.click()
                            assert sr.value.status == 200 and sr.value.json()["canPrepare"] is True, sr.value.text()
                            req_page.get_by_role("button", name="다음: 자원 배치 & 노드 검토 →").click()
                            req_page.get_by_test_id("studio-cpu-size").select_option("0.5")
                            req_page.get_by_test_id("studio-memory-size").select_option("0.125")
                            req_page.get_by_role("button", name="다음: 코드 편집 & 실행 설정 →").click()
                        real.phase("draft")
                        open_editor()
                        marker = "unsaved"+uuid4().hex
                        req_page.get_by_test_id("studio-new-file-path").fill("draft.py")
                        req_page.get_by_role("button",name="파일 만들기",exact=True).click()
                        req_page.get_by_test_id("studio-run-objective-input").fill(marker)
                        req_page.locator("textarea").first.fill(marker)
                        expect(req_page.locator("textarea").first).to_have_value(marker)
                        expect(req_page.get_by_test_id("studio-run-objective-input")).to_have_value(marker)
                        real.phase("expire")
                        button=req_page.get_by_role("button",name="조직 계정으로 로그인")
                        expect(req_page.get_by_test_id("session-expiring")).to_be_visible(timeout=310000)
                        real.facts["warning"]=True
                        expect(button).to_be_visible(timeout=75000)
                        expect(req_page.get_by_text(re.compile("인증 세션이 만료되었습니다")).first).to_be_visible()
                        real.facts["expired"]=True
                        assert marker not in req_page.locator("body").inner_text()
                        traffic=[]
                        req_page.on("request",lambda r:traffic.append(r.method) if "/v1/" in r.url else None)
                        req_page.wait_for_timeout(6000)
                        assert not traffic
                        real.facts["expiredQuiet"]=True
                        real.phase("popup")
                        with req_page.expect_response(lambda r:r.url==real.OIDC+"token" and r.request.method=="POST") as renewal:
                            with req_page.expect_popup() as opened:
                                button.click()
                            popup=opened.value
                            assert popup!=req_page
                        compare(renewal.value.status,200,400)
                        logout=req_page.get_by_role("button",name="로그아웃")
                        expect(logout).to_be_visible()
                        real.facts["newLoginAfterExpiry"]=True
                        real.phase("draft-again")
                        open_editor()
                        expect(req_page.get_by_test_id("studio-restored")).to_be_visible(timeout=15000)
                        real.facts["codeRestored"]=any(marker in t.input_value() for t in req_page.locator("textarea").all())
                        real.facts["draftNameRestored"]="draft.py" in req_page.locator("body").inner_text()
                        real.facts["objectiveRestored"]=marker in req_page.get_by_test_id("studio-run-objective-input").input_value()
                        assert all(real.facts[k] for k in ("draftNameRestored","codeRestored","objectiveRestored"))
                        expect(req_page.get_by_test_id("studio-restored")).to_be_visible()
                        assert set(traffic)<={"GET"}
                        assert not req_page.evaluate("(value) => [localStorage,sessionStorage].some(s=>Object.values(s).some(x=>x.includes(value)))",marker)
                        req_page.get_by_role("button",name="복원한 편집 버리기",exact=True).click()
                        expect(req_page.get_by_test_id("studio-no-files")).to_be_visible()
                        expect(req_page.get_by_test_id("studio-run-objective-input")).to_have_value("")
                        real.facts.update(discarded=True,noMutation=True)
                        real.phase("logout")
                        with req_page.expect_request(lambda r:r.url.startswith(real.OIDC+"logout")):
                            logout.click()
                        confirm=req_page.locator("#kc-logout")
                        confirm.or_(button).first.wait_for(state="visible")
                        if confirm.is_visible():
                            confirm.click()
                        expect(button).to_be_visible()
                        button.click()
                        expect(req_page.locator("#username")).to_be_visible()
                        real.facts["logoutRequiresLogin"]=True
                        record_check(scenario,"PASS",{})

                    finally:
                        for ctx in contexts.values():
                            ctx.close()
                        browser.close()
        finally:
            stop_workers.set()
            worker_thread.join(timeout=15)
            renewal_worker.close()

        failed_checks = {k: v["status"] for k, v in report["checks"].items() if v["status"] != "PASS"}
        assert scenario in report["checks"], report["findings"]
        unexpected_sql_writes = report["postUpgradeSqlAudit"]["unexpectedWriteSql"]
        report["status"] = (
            "PASS"
            if (
                not failed_checks
                and not report["findings"]
                and not report["pageErrors"]
                and not report["workerErrors"]
                and not report["unexpectedAlerts"]
                and not unexpected_sql_writes
            )
            else "FAIL_WITH_FINDINGS"
        )
        assert not report["directSqlDefects"], f"Direct SQL defects: {report['directSqlDefects']}"
        assert not unexpected_sql_writes, f"Unexpected post-upgrade write SQL: {unexpected_sql_writes}"
        assert not report["pageErrors"], f"Browser page errors: {report['pageErrors']}"
        assert not report["workerErrors"], f"Worker errors: {report['workerErrors']}"
        assert not report["unexpectedAlerts"], (
            f"Unexpected on-screen error alerts: {json.dumps(report['unexpectedAlerts'], ensure_ascii=False)}"
        )
        assert not failed_checks and not report["findings"], (
            f"Journey finished with failed checks={failed_checks} and findings={json.dumps(report['findings'], ensure_ascii=False)}"
        )
    except Exception as exc:
        if "status" not in report:
            report["status"] = "ERROR"
        report["error"] = type(exc).__name__
        if "pages" in locals():
            real.facts["screens"]={a:[selector for selector in ("#username","#kc-login","#otp","#mode-manual","#totp","#kc-logout") if not pg.is_closed() and pg.locator(selector).count()] for a,pg in pages.items()}
        report["lines"] = [t.lineno for t in traceback.extract_tb(exc.__traceback__) if "card25_idp" in t.filename]
        raise AssertionError("journey failed") from None
    finally:
        sql_teardown_flag["active"] = True
        OUT_DIR.mkdir(parents=True, exist_ok=True)
        (OUT_DIR / "journey-report.json").write_text(
            json.dumps(dict(real.facts,status=report.get("status"),lines=report.get("lines"),error=report.get("error"),checks={k:item["status"] for k,item in report["checks"].items()})) + "\n", encoding="utf-8"
        )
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
        (OUT_DIR / "journey-report.json").write_text(
            json.dumps(dict(real.facts,status=report.get("status"),lines=report.get("lines"),error=report.get("error"),checks={k:item["status"] for k,item in report["checks"].items()})) + "\n", encoding="utf-8"
        )
