"""Full End-to-End Production UI Journey Rehearsal on Official-CLI-Only Setup (a539f33d+).

Card 25 uses fresh LAN installation and enrollment instead of the legacy upgrade fixture.
It uses official operator CLIs and authenticated UI/API calls
(ZERO direct SQL post-upgrade), launches a real Go `inv-node` + `inv-python-node`, real MinIO,
real `saintvision.server:create_app()`, and the real built production web bundle (`apps/web/dist`),
and verifies all four Coordinator release-journey checks through separate Chromium browsers with
ZERO workarounds for product bugs:

  Check 1 (All 6 prior UI defects + succeeded-run edit & Git proposal):
    1) RunDetail authenticated download (no 401 cancel) + status badge SUCCEEDED + Studio stop receipt text
    2) Model creation (ModelCreatePanel) -> version -> stored file measurement -> commitment -> 0083 deploy
    3) Web Terminal auto-connect past NODE-0030 startup race in the SAME screen (NO manual retry click!)
    4) 2-person approval progress (`현재 1/2 승인.`), 1st-approver self-block, 2nd button `2차 최종 승인 확정`
    5) Dark-mode WCAG contrast >= 4.5 on ConnectedWorkspaceEditor & GitReview buttons
    6) Succeeded run checkout (`현재 차수의 파일 열기`), edit & save, 3-person Git proposal/vote/apply
  Check 2 (0089 removed member immediate block):
    Remove active requester and approver via DELETE /v1/projects/{pid}/members/{uid}; verify
    immediately (no cleanup CLI) that both execution start and approval decision return 403.
  Check 3 (Live Node disconnect mid-run -> offline / held leases / UI -> reconnect -> failed / release -> new run):
    SIGKILL real Go `inv-node` mid-run; observe DB `inv.nodes.status=='offline'`, held leases, and UI;
    restart `inv-node` on exact same port + state dir; verify stop receipt (`renewal_expired`),
    `inv.runs.state=='failed'`, 0 unreleased leases, UI failure reason, node back online, and a
    brand-new execution succeeding cleanly afterwards.
  Check 4 (Unsupported features do NOT look supported):
    Prod bundle hides simulation tabs; Developer Studio Step 3 resume button disabled + unsupported notice
    (`studio-resume-prepare` / `studio-resume-unsupported`); ModelLineageView `node-verification-unsupported`;
    IntranetDeploymentView `deployment-acceptance-unsupported`; logout & back-button protection.

`operationalAcceptance` is strictly `false` (synthetic disposable environment).
"""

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
from jwt_support import jwt_fixture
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


def _install_synthetic_eval_stub(tmp_path: Path, monkeypatch) -> dict:
    """Install a strictly local POSIX-sh 'claude' stub on PATH for CI evaluation testing ONLY.

    Makes ZERO outbound network requests (no curl/wget/python/sockets/URLs). Must NEVER be cited
    as real external AI evaluation evidence.
    """
    stub_dir = tmp_path / "synthetic-eval-stub-bin"
    stub_dir.mkdir(mode=0o700, exist_ok=True)
    stub_log = tmp_path / "synthetic-eval-stub-calls.log"
    stub_path = stub_dir / "claude"
    script = (
        "#!/bin/sh\n"
        "# Synthetic evaluation stub for CI journey testing only (ZERO outbound network requests).\n"
        f"printf '%s\\n' \"$*\" >> '{stub_log}'\n"
        "if [ \"$1\" = \"--version\" ]; then\n"
        "  printf 'synthetic-eval-stub 0.0.1-ci-only\\n'\n"
        "  exit 0\n"
        "fi\n"
        "if [ \"$1\" = \"auth\" ] && [ \"$2\" = \"status\" ]; then\n"
        "  printf '{\"loggedIn\":true,\"authMethod\":\"synthetic-ci-stub\"}\\n'\n"
        "  exit 0\n"
        "fi\n"
        "if [ \"$1\" = \"-p\" ]; then\n"
        "  case \"$2\" in\n"
        "    *FAIL_CASE_TRIGGER*)\n"
        "      printf 'SYNTHETIC_STUB_FAIL_OUTPUT\\n'\n"
        "      ;;\n"
        "    *)\n"
        "      printf 'SYNTHETIC_STUB_PASS_OUTPUT 안녕\\n'\n"
        "      ;;\n"
        "  esac\n"
        "  exit 0\n"
        "fi\n"
        "exit 1\n"
    )
    # Static self-check: prove the stub contains ZERO network commands or URLs.
    forbidden_net_tokens = ("http://", "https://", "curl", "wget", "socket", "urllib", "httpx", "nc ")
    assert not any(tok in script.lower() for tok in forbidden_net_tokens), "Stub must not touch network"
    stub_path.write_text(script, encoding="utf-8")
    stub_path.chmod(0o755)
    stub_sha256 = hashlib.sha256(stub_path.read_bytes()).hexdigest()
    monkeypatch.setenv("PATH", f"{stub_dir}{os.pathsep}{os.environ.get('PATH', '')}")
    return {
        "evaluationAdapterIsSyntheticStub": True,
        "realAiEvaluationEvidence": False,
        "outboundNetworkRequestsPossible": False,
        "stubAdapter": "claude-code",
        "stubExecutablePath": str(stub_path),
        "stubExecutableSha256": stub_sha256,
        "stubCallLogPath": str(stub_log),
    }

CHECKPOINT_PROGRAM = """import base64, hashlib, json, os, time
from pathlib import Path

WORKSPACE = "여기에-작업공간-번호"
BOX = Path("/tmp/inv-checkpoint-v1")
number = 0

def save(*names):
    \"\"\"적은 파일들을 저장점 하나로 남깁니다.\"\"\"
    global number
    number += 1
    files = []
    for name in sorted({*names, Path(__file__).name, "inv-checkpoint-v1.enabled"}):
        data = Path(name).read_bytes()
        files.append(dict(path=name, executable=False, sizeBytes=len(data),
                          sha256=hashlib.sha256(data).hexdigest(),
                          dataBase64=base64.b64encode(data).decode()))
    raw = json.dumps(dict(format="workspace-snapshot:1", workspaceId=WORKSPACE,
                          directories=[], files=files),
                     sort_keys=True, separators=(",", ":")).encode()
    BOX.mkdir(mode=0o700, exist_ok=True)
    (BOX / f"{number}.json").write_bytes(raw)
    (BOX / "writing").write_text(hashlib.sha256(raw).hexdigest())
    os.rename(BOX / "writing", BOX / f"{number}.ready")

# 내 작업 1: 저장해 둔 진행 상황이 있으면 거기서 시작합니다.
done, total = 0, 0
if Path("progress.txt").exists():
    done, total = map(int, Path("progress.txt").read_text().split())
Path("started_from.txt").write_text(str(done))

# 내 작업 2: 할 일을 하고, 가끔 진행 상황을 적은 뒤 저장점을 남깁니다.
for i in range(done + 1, 1001):
    total += i
    if i % 100 == 0:
        Path("progress.txt").write_text(f"{i} {total}")
        save("progress.txt")
        if i == 200:
            time.sleep(80)

Path("result.txt").write_text(str(total))
"""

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
def served_prod_app(app, port: int):
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning", lifespan="on"))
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

    def take_shot(
        page,
        filename: str,
        *,
        allow_alert_testids: tuple[str, ...] = (),
        allow_alert_substrings: tuple[str, ...] = (),
    ) -> str:
        _scan_page_alerts(
            page,
            filename,
            report,
            allow_testids=allow_alert_testids,
            allow_substrings=allow_alert_substrings,
            add_finding_fn=add_finding,
        )
        try:
            page.evaluate("window.scrollTo(0, 0)")
            page.screenshot(path=str(SHOT_DIR / filename), full_page=True)
            return f"screenshots/{filename}"
        except Exception as exc:
            return f"screenshot_error:{exc}"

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
        issuer = f"https://synthetic-idp.invalid/{tenant_id}"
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
                    "issuer": jwt_fix.issuer,
                    "audience": jwt_fix.audience,
                    "client_ids": ["synthetic-web"],
                    "jwks_file": str(jwt_fix.path),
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


        # CLI 2: Accounts (requester, approver1, approver2, removed_req, removed_app)
        actors = ("requester", "approver1", "approver2", "removed_req", "removed_app")
        user_ids = {actor: business_id("user") for actor in actors}
        for actor in actors:
            acc_res = json.loads(run_cli(
                ["tools/provision_account.py", "--tenant", tenant_id, "--user", user_ids[actor],
                 "--issuer", jwt_fix.issuer, "--sub", actor, "--account-only", "--apply",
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
        eval_stub_info = _install_synthetic_eval_stub(tmp_path, monkeypatch)
        report["syntheticEvaluationStub"] = {**eval_stub_info, "stubInvocationCount": 0}

        monkeypatch.setenv("INV_API_CONFIG", str(api_config_path))
        monkeypatch.setenv("INV_RUNTIME_DSN", runtime_dsn)
        monkeypatch.setenv("INV_RECOVERY_EPOCH", epoch_id)
        monkeypatch.setenv("INV_BUSINESS_DSN", biz_dsn)

        app = create_app()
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
            with served_prod_app(app, port), multi_actor_synthetic_idp(jwt_fix, origin) as idp_for:
                with sync_playwright() as p:
                    browser = p.chromium.launch(headless=True)
                    contexts = {}
                    pages = {}
                    for actor in ("requester", "approver1", "approver2"):
                        ctx = browser.new_context(viewport={"width": 1520, "height": 980}, accept_downloads=True)
                        page = ctx.new_page()
                        page.set_default_timeout(25_000)
                        page.on("pageerror", lambda err, a=actor: report["pageErrors"].append({"actor": a, "error": str(err)}))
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

                    try:
                        # =====================================================================
                        # STEP A: Login + Check 4 (prod hides simulation tabs) + Project & Members
                        # =====================================================================
                        for actor in ("requester", "approver1", "approver2"):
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
                                "Authorization": "Bearer " + jwt_fix.token(actor),
                                "Idempotency-Key": uuid4().hex,
                            }
                            url = origin + "/v1/operations/" + path
                            resp = (
                                httpx.get(url, headers=h)
                                if body is None
                                else httpx.post(url, json=body, headers=h)
                            )
                            assert resp.is_success, (path, resp.status_code, resp.text[:350])
                            return resp.json()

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

                        # Add project members via official API + official CLIs
                        for actor, role_code in (
                            ("approver1", "approver"),
                            ("approver2", "approver"),
                            ("removed_req", "operator"),
                            ("removed_app", "approver"),
                        ):
                            resp = httpx.put(
                                f"{origin}/v1/projects/{project_id}/members/{user_ids[actor]}",
                                json={"roleCode": role_code},
                                headers={"Authorization": "Bearer " + jwt_fix.token("requester"), "Idempotency-Key": uuid4().hex},
                                timeout=15,
                            )
                            assert resp.status_code == 200, f"Member add {actor} failed: {resp.status_code} {resp.text}"

                        for actor, grant in (
                            ("requester", "request"),
                            ("approver1", "approve"),
                            ("approver2", "approve"),
                            ("removed_req", "request"),
                            ("removed_app", "approve"),
                        ):
                            pg_res = json.loads(run_cli(
                                ["tools/provision_account.py", "--tenant", tenant_id, "--project", project_id,
                                 "--user", user_ids[actor], "--issuer", jwt_fix.issuer, "--sub", actor,
                                 "--grant", grant, "--apply", "--reason", f"Official CLI project grant {grant}"],
                                env_extra=op_env,
                            ).stdout)
                            assert pg_res["linked"] is True, pg_res
                        record_cli("07_project_grants", "tools/provision_account.py --project --grant", {"granted": 5})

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
                        # STEP B: Run 1 Prepare + Check 2 (Removed Member Immediate 403 Block)
                        # =====================================================================
                        run1_id, run1_approval_id, run1_approval_obj, run1_reqs = studio_prepare_run(
                            "scripts/run_demo.py",
                            DEMO_PROGRAM,
                            "최종 화면 여정 첫 실행",
                            enable_terminal=False,
                            check_studio_resume_unsupported=True,
                        )

                        # Check 2: Remove removed_req & removed_app while run1_approval_id is PENDING (0089 immediate block!)
                        try:
                            rem_req_subj = oidc_subject_id(issuer, "removed_req")
                            rem_app_subj = oidc_subject_id(issuer, "removed_app")
                            with psycopg.connect(owner_dsn) as conn:
                                before_grants = conn.execute(
                                    "SELECT subject_id, enabled, can_request, can_approve FROM inv.project_grants "
                                    "WHERE tenant_id=%s AND project_id=%s AND subject_id IN (%s, %s)",
                                    (tenant_id, project_id, rem_req_subj, rem_app_subj),
                                ).fetchall()
                            assert len(before_grants) == 2 and all(r[1] for r in before_grants), before_grants

                            # BEFORE removal: removed_app MUST obtain a live approval challenge nonce (NO fallback dummy nonce!)
                            pre_chal = httpx.post(
                                f"{origin}/v1/projects/{project_id}/approvals/{run1_approval_id}/challenge",
                                json={},
                                headers={"Authorization": "Bearer " + jwt_fix.token("removed_app")},
                                timeout=15,
                            )
                            assert pre_chal.status_code == 200, (
                                f"Pre-removal approval challenge failed: HTTP {pre_chal.status_code} {pre_chal.text[:300]}"
                            )
                            live_nonce = pre_chal.json().get("nonce")
                            assert isinstance(live_nonce, str) and len(live_nonce) > 0, (
                                f"Pre-removal approval challenge returned no nonce: {pre_chal.text[:300]}"
                            )

                            # Remove both via official API (NO manual cleanup CLI!)
                            for rem_actor in ("removed_req", "removed_app"):
                                del_resp = httpx.delete(
                                    f"{origin}/v1/projects/{project_id}/members/{user_ids[rem_actor]}",
                                    headers={"Authorization": "Bearer " + jwt_fix.token("requester"), "Idempotency-Key": uuid4().hex},
                                    timeout=15,
                                )
                                assert del_resp.status_code == 200, f"DELETE member {rem_actor} failed: {del_resp.status_code} {del_resp.text}"

                            with psycopg.connect(owner_dsn) as conn:
                                after_grants = conn.execute(
                                    "SELECT subject_id, enabled, can_request, can_approve FROM inv.project_grants "
                                    "WHERE tenant_id=%s AND project_id=%s AND subject_id IN (%s, %s)",
                                    (tenant_id, project_id, rem_req_subj, rem_app_subj),
                                ).fetchall()

                            # Replay the EXACT schema-valid payloads Studio just sent, using removed_req and removed_app tokens!
                            valid_create_body = run1_reqs.get("create_run") if isinstance(run1_reqs.get("create_run"), dict) else {}
                            valid_prep_body = dict(run1_reqs.get("start_prepare") or {})
                            if "stepId" in valid_prep_body:
                                valid_prep_body["stepId"] = str(uuid4())
                            req_create_try = httpx.post(
                                f"{origin}/v1/projects/{project_id}/runs",
                                json=valid_create_body,
                                headers={"Authorization": "Bearer " + jwt_fix.token("removed_req"), "Idempotency-Key": uuid4().hex},
                                timeout=15,
                            )
                            req_prep_try = httpx.post(
                                f"{origin}/v1/projects/{project_id}/runs/{run1_id}/start/prepare",
                                json=valid_prep_body,
                                headers={"Authorization": "Bearer " + jwt_fix.token("removed_req"), "Idempotency-Key": uuid4().hex},
                                timeout=15,
                            )
                            # Immediately test removed_app trying to vote on the live pending run1_approval_id with the LIVE nonce!
                            app_vote_try = httpx.post(
                                f"{origin}/v1/projects/{project_id}/approvals/{run1_approval_id}/decision",
                                json={
                                    "decision": "approve",
                                    "nonce": live_nonce,
                                    "actionDigest": run1_approval_obj["actionDigest"],
                                },
                                headers={"Authorization": "Bearer " + jwt_fix.token("removed_app"), "Idempotency-Key": uuid4().hex},
                                timeout=15,
                            )
                            req_create_code = _problem_code(req_create_try)
                            req_prep_code = _problem_code(req_prep_try)
                            app_vote_code = _problem_code(app_vote_try)
                            # Check grants disabled/cleared and ALL three attempts return 403 + exact AUTH-0030!
                            grants_cleared = all((not r[1]) or (not r[2] and not r[3]) for r in after_grants)
                            all_403_auth0030 = (
                                req_create_try.status_code == 403 and req_create_code == "AUTH-0030"
                                and req_prep_try.status_code == 403 and req_prep_code == "AUTH-0030"
                                and app_vote_try.status_code == 403 and app_vote_code == "AUTH-0030"
                            )
                            check2_ok = grants_cleared and all_403_auth0030
                            if not check2_ok:
                                add_finding("check2_removed_member", "PRODUCT_BUG",
                                            "프로젝트에서 제외한 구성원이 즉시 AUTH-0030(403)으로 차단되지 않음",
                                            f"grants_cleared={grants_cleared}, statuses=({req_create_try.status_code}/{req_create_code},"
                                            f"{req_prep_try.status_code}/{req_prep_code},{app_vote_try.status_code}/{app_vote_code}), "
                                            f"bodies=({req_create_try.text[:160]}, {req_prep_try.text[:160]}, {app_vote_try.text[:160]})")
                            record_check("check2_removed_member_immediate_block", "PASS" if check2_ok else "FAIL", {
                                "preRemovalChallengeStatus": pre_chal.status_code,
                                "preRemovalNonceObtained": True,
                                "grantsClearedImmediately": grants_cleared,
                                "removedRequesterCreateRunStatus": req_create_try.status_code,
                                "removedRequesterCreateRunCode": req_create_code,
                                "removedRequesterStartPrepareStatus": req_prep_try.status_code,
                                "removedRequesterStartPrepareCode": req_prep_code,
                                "removedApproverDecisionStatus": app_vote_try.status_code,
                                "removedApproverDecisionCode": app_vote_code,
                            })
                        except Exception as exc:
                            add_finding("check2_removed_member", "PRODUCT_BUG", "제외된 구성원 즉시 차단 검증 예외", str(exc))
                            record_check("check2_removed_member_immediate_block", "FAIL", {"error": str(exc)})

                        # =====================================================================
                        # STEP C: Check 1 #4 (Approvals), #1 (RunDetail Download + Status + Studio Receipt),
                        #         #5 (Dark Contrast), #6 (Succeeded Run Edit + 3-Person Git Publish)
                        # =====================================================================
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
                        shot_rd = take_shot(req_page, "05b_rundetail_succeeded_download.png")
                        bug1_ok = (
                            art_resp.value.status == 200
                            and dl_fail is None
                            and b"final-journey-run1-ok" in dl_bytes
                            and err_cnt == 0
                            and not stale_receipt_bug
                            and studio_exit0_ok
                            and run1_exit0_ok
                        )
                        if not bug1_ok:
                            add_finding("check1_bug1_rundetail_download", "UI_BUG",
                                        "RunDetail 산출물 다운로드·상태 배지·종료 코드 또는 Studio 영수증 문구 오류",
                                        f"http={art_resp.value.status}, dl_fail={dl_fail}, err_cnt={err_cnt}, stale_receipt_bug={stale_receipt_bug}, studio_exit0_ok={studio_exit0_ok}, run1_exit0_ok={run1_exit0_ok}, rd_receipt={run1_stop_receipt_text!r}")
                        record_check("check1_bug1_rundetail_download_and_status", "PASS" if bug1_ok else "FAIL", {
                            "runDetailBadge": "SUCCEEDED",
                            "runDetailStopReceipt": run1_stop_receipt_text,
                            "studioStopReceipt": studio_stop_receipt_text,
                            "studioExitCodeZero": studio_exit0_ok,
                            "artifactHttpStatus": art_resp.value.status,
                            "downloadFailure": dl_fail,
                            "artifactBytesMatched": b"final-journey-run1-ok" in dl_bytes,
                            "artifactErrorCount": err_cnt,
                            "studioStaleReceiptBug": stale_receipt_bug,
                            "studioShot": shot_studio_done,
                        }, shot_rd)

                        # Check 1 #5 (Dark mode contrast >= 4.5) + #6 (Succeeded Run Edit & 3-Person Git Publish)
                        try:
                            req_page.get_by_test_id("run-open-editor").click()
                            req_page.evaluate("document.documentElement.setAttribute('data-theme','dark')")
                            open_files_btn = req_page.get_by_role("button", name="현재 차수의 파일 열기")
                            expect(open_files_btn).to_be_enabled(timeout=15_000)
                            with req_page.expect_response(lambda r: r.url.endswith("/files")) as opened_ed:
                                open_files_btn.click()
                            assert opened_ed.value.status == 200, opened_ed.value.text()
                            checkout_id = opened_ed.value.json()["checkoutId"]
                            expect(req_page.get_by_test_id("workspace-origin")).to_contain_text("실행 1차")

                            # Measure dark-mode WCAG contrast ratio on ALL visible enabled buttons in ConnectedWorkspaceEditor
                            buttons = req_page.locator("button:visible:enabled")
                            ratios = {}
                            for b in buttons.all():
                                label = (b.inner_text() or "").strip()
                                if label:
                                    ratios[label] = round(float(b.evaluate(CONTRAST)), 2)
                            min_ratio = min(ratios.values()) if ratios else 0.0
                            shot_dark = take_shot(req_page, "06a_editor_dark_contrast.png")
                            dark_ok = len(ratios) >= 4 and min_ratio >= 4.5
                            if not dark_ok:
                                add_finding("check1_bug5_dark_contrast", "UI_BUG",
                                            f"어두운 화면(dark) 버튼 명암비가 WCAG 4.5 미만임 (최저 {min_ratio})",
                                            json.dumps(ratios, ensure_ascii=False))
                            record_check("check1_bug5_dark_contrast", "PASS" if dark_ok else "FAIL", {
                                "minContrastRatio": min_ratio,
                                "buttonCount": len(ratios),
                                "lowestFive": sorted(ratios.items(), key=lambda kv: kv[1])[:5],
                            }, shot_dark)

                            # Edit file, save, propose Git, 2 approvers vote & verify same checkout, requester applies!
                            req_page.get_by_text("run_demo.py", exact=True).first.click()
                            buf = req_page.get_by_test_id("workspace-buffer")
                            expect(buf).to_have_value(DEMO_PROGRAM)
                            edited_code = DEMO_PROGRAM + "# edited after succeeded run 1\n"
                            buf.fill(edited_code)
                            with req_page.expect_response(
                                lambda r: r.url.endswith(f"/checkouts/{checkout_id}/files") and r.request.method == "POST"
                            ) as save_resp:
                                req_page.get_by_test_id("editor-save-btn").click()
                            assert save_resp.value.status == 200 and save_resp.value.json()["revision"] == 1

                            req_page.get_by_test_id("git-propose").click()
                            req_page.get_by_test_id("git-remote-alias-input").fill("sample")
                            req_page.get_by_test_id("commit-base-input").fill(OnlyTheHostIsReplaced.base)
                            with req_page.expect_response(
                                lambda r: r.url.endswith("/git") and r.request.method == "POST", timeout=30_000
                            ) as prop_resp:
                                req_page.get_by_test_id("commit-submit-btn").click()
                            assert prop_resp.value.status == 201, prop_resp.value.text()
                            git_op_id = prop_resp.value.json()["operationId"]
                            expect(req_page.get_by_test_id("git-id")).to_have_text(git_op_id)
                            expect(req_page.get_by_role("button", name="Git 제안 적용")).to_be_disabled()

                            # Approver 1 & Approver 2 open Editor -> load Git proposal -> vote approve + verify shared checkout
                            for ap_name, ap_page in (("approver1", app1_page), ("approver2", app2_page)):
                                ap_page.get_by_role("button", name="개발 에디터 (S06)", exact=True).click()
                                ap_page.get_by_label("Git 제안 번호").fill(git_op_id)
                                ap_page.get_by_role("button", name="Git 제안 열기").click()
                                with ap_page.expect_response(lambda r: r.url.endswith("/votes")) as gv:
                                    ap_page.get_by_role("button", name="Git 제안 승인").click()
                                assert gv.value.status == 200, f"{ap_name} git vote failed: {gv.value.text()}"
                                if ap_name == "approver1":
                                    ap_page.get_by_label("실행 번호").fill(run1_id)
                                    ap_page.get_by_role("button", name="현재 차수의 파일 열기").click()
                                    ap_page.get_by_text("run_demo.py", exact=True).first.click()
                                    expect(ap_page.get_by_test_id("workspace-buffer")).to_have_value(edited_code)

                            # Requester reloads Git proposal and applies!
                            req_page.get_by_role("button", name="Git 제안 열기").click()
                            apply_btn = req_page.get_by_role("button", name="Git 제안 적용")
                            expect(apply_btn).to_be_enabled(timeout=15_000)
                            with req_page.expect_response(lambda r: r.url.endswith("/apply"), timeout=30_000) as app_resp:
                                apply_btn.click()
                            assert app_resp.value.status == 200, app_resp.value.text()
                            expect(req_page.get_by_test_id("workspace-git-phase")).to_have_text("completed", timeout=15_000)
                            git_commit = req_page.get_by_test_id("git-result").inner_text()
                            shot_git = take_shot(req_page, "06b_editor_git_published.png")

                            # Reset theme back to light for remaining screenshots
                            req_page.evaluate("document.documentElement.removeAttribute('data-theme')")

                            # Verify original run1 result artifact is completely untouched!
                            art_recheck = httpx.get(
                                f"{origin}/v1/projects/{project_id}/runs/{run1_id}/artifacts/content",
                                params={"path": "outputs/result.txt"},
                                headers={"Authorization": "Bearer " + jwt_fix.token("requester")},
                                timeout=15,
                            )
                            assert art_recheck.status_code == 200 and b"final-journey-run1-ok" in art_recheck.content
                            record_check("check1_bug6_succeeded_run_edit_and_git", "PASS", {
                                "checkoutId": checkout_id,
                                "gitOperationId": git_op_id,
                                "publishedCommit": git_commit,
                                "originalRunResultIntact": True,
                            }, shot_git)
                        except Exception as exc:
                            req_page.evaluate("document.documentElement.removeAttribute('data-theme')")
                            add_finding("check1_bug6_succeeded_run_edit_and_git", "UI_BUG", "성공 실행 편집 또는 Git 게시 제안 실패", str(exc))
                            record_check("check1_bug6_succeeded_run_edit_and_git", "FAIL", {"error": traceback.format_exc()[-800:]},
                                         take_shot(req_page, "06_editor_git_fail.png"))

                        # =====================================================================
                        # STEP D: Check 1 #3 — Web Terminal AUTO-CONNECT (NO manual retry click!)
                        # =====================================================================
                        try:
                            term_run_id, term_appr_id, _, _ = studio_prepare_run(
                                "scripts/run_term.py",
                                TERMINAL_PROGRAM,
                                "최종 화면 여정 웹 터미널 자동 연결 확인",
                                enable_terminal=True,
                            )
                            # Check 5a (c3ee3661): ApprovalCenter keeps selected item across 5s auto-refresh & manual refresh
                            try:
                                app1_page.get_by_role("button", name="승인 센터", exact=True).click()
                                time.sleep(0.8)
                                ref_ap = app1_page.get_by_role("button", name="🔄 새로고침")
                                if ref_ap.count() > 0:
                                    ref_ap.first.click()
                                    time.sleep(0.8)
                                old_ap_item = app1_page.get_by_test_id(f"approval-item-{run1_approval_id}").first
                                expect(old_ap_item).to_be_visible(timeout=10_000)
                                old_ap_item.click()
                                expect(old_ap_item).to_have_attribute("aria-pressed", "true", timeout=5_000)
                                # Wait across App.tsx's 5s periodic fetchApprovals(true) poll!
                                time.sleep(6.5)
                                kept_after_poll = (
                                    app1_page.get_by_test_id(f"approval-item-{run1_approval_id}").first.get_attribute("aria-pressed") == "true"
                                )
                                if ref_ap.count() > 0:
                                    ref_ap.first.click()
                                    time.sleep(0.8)
                                kept_after_manual = (
                                    app1_page.get_by_test_id(f"approval-item-{run1_approval_id}").first.get_attribute("aria-pressed") == "true"
                                )
                                shot_ap_keep = take_shot(app1_page, "07a_approval_selection_kept.png")
                                ap_keep_ok = kept_after_poll and kept_after_manual
                                if not ap_keep_ok:
                                    add_finding("check5a_approval_selection_kept", "UI_BUG",
                                                "승인 센터에서 보던 안건이 5초 갱신 또는 새로고침 뒤 다른 안건으로 바뀜",
                                                f"kept_after_poll={kept_after_poll}, kept_after_manual={kept_after_manual}")
                                record_check("check5a_approval_selection_kept_on_refresh", "PASS" if ap_keep_ok else "FAIL", {
                                    "selectedApprovalId": run1_approval_id,
                                    "newerApprovalIdPresent": term_appr_id,
                                    "keptAfter5sAutoRefresh": kept_after_poll,
                                    "keptAfterManualRefresh": kept_after_manual,
                                }, shot_ap_keep)
                            except Exception as exc:
                                add_finding("check5a_approval_selection_kept", "UI_BUG", "승인 센터 선택 유지 검증 예외", str(exc))
                                record_check("check5a_approval_selection_kept_on_refresh", "FAIL", {"error": str(exc)},
                                             take_shot(app1_page, "07a_approval_selection_fail.png"))

                            approve_two_people_strict(term_appr_id, "07_term")
                            req_page.get_by_role("button", name="승인 상태 다시 확인", exact=True).click()
                            expect(req_page.get_by_test_id("studio-start-approval-status")).to_contain_text("approved", timeout=15_000)
                            with req_page.expect_response(lambda r: r.url.endswith("/start/enqueue")) as enq_t:
                                req_page.get_by_role("button", name="승인된 작업 시작 접수", exact=True).click()
                            assert enq_t.value.status == 202, enq_t.value.text()
                            term_cmd_id = enq_t.value.json()["commandId"]

                            # STRICTLY NO MANUAL CLICK ON '새 티켓으로 재시도'! Wait purely for auto-connect!
                            # Verify verbatim 05-first-account-to-resume.md 3-line Python example + 0a2ded04 prompt fix!
                            auto_connected = False
                            prompt_seen = False
                            echo_seen = False
                            attached_notice_seen = False
                            fake_shell_prompt_seen = False
                            saw_retry_button = False
                            t_end = time.monotonic() + 45.0
                            while time.monotonic() < t_end:
                                box = req_page.get_by_test_id("web-terminal-container")
                                if box.count() > 0:
                                    btxt = box.first.inner_text()
                                    if "승인된 프로그램에 연결됐습니다" in btxt:
                                        attached_notice_seen = True
                                    if "saintvision@" in btxt:
                                        fake_shell_prompt_seen = True
                                    if "이름을 넣으세요" in btxt:
                                        auto_connected = True
                                        prompt_seen = True
                                        break
                                if req_page.get_by_role("button", name="새 티켓으로 재시도").count() > 0:
                                    saw_retry_button = True
                                time.sleep(0.5)

                            if prompt_seen:
                                cmd_input = req_page.get_by_test_id("terminal-command-input")
                                expect(cmd_input).to_be_enabled(timeout=10_000)
                                cmd_input.fill("SaintVisionOK")
                                cmd_input.press("Enter")
                                t_echo = time.monotonic() + 20.0
                                while time.monotonic() < t_echo:
                                    box = req_page.get_by_test_id("web-terminal-container")
                                    if box.count() > 0:
                                        btxt = box.first.inner_text()
                                        if "saintvision@" in btxt:
                                            fake_shell_prompt_seen = True
                                        if "받은 글자: SaintVisionOK" in btxt:
                                            echo_seen = True
                                            break
                                    time.sleep(0.3)
                            shot_term = take_shot(req_page, "07_web_terminal_autoconnect.png")

                            # Wait for terminal run to complete cleanly so node maxConcurrent=1 is freed
                            term_final_badge = ""
                            wait_term_done = time.monotonic() + 60.0
                            while time.monotonic() < wait_term_done:
                                req_page.get_by_role("button", name="🔄 상태 새로고침").click()
                                term_final_badge = req_page.get_by_test_id("studio-execution-status-badge").inner_text()
                                if "SUCCEEDED" in term_final_badge or "FAILED" in term_final_badge:
                                    break
                                time.sleep(1.5)
                            # The end is written by a later answer than the badge; read it within the same limit.
                            while True:
                                time.sleep(0.5)
                                term_box_final = req_page.get_by_test_id("web-terminal-container")
                                term_box_final_txt = term_box_final.first.inner_text() if term_box_final.count() > 0 else ""
                                term_studio_final_txt = req_page.locator("main").inner_text()
                                normal_close_notice_seen = (
                                    "위 출력은 그대로 남습니다" in term_box_final_txt
                                    or "프로그램이 끝났습니다" in term_box_final_txt
                                    or "프로그램이 끝났습니다" in term_studio_final_txt
                                )
                                term_exit_zero_seen = "exitCode: 0" in term_studio_final_txt or "종료 코드 0" in term_studio_final_txt
                                if (normal_close_notice_seen and term_exit_zero_seen) or time.monotonic() >= wait_term_done:
                                    break
                            term_err_alert_cnt = req_page.get_by_test_id("terminal-error-alert").count()
                            shot_term = take_shot(req_page, "07_web_terminal_autoconnect.png")

                            with psycopg.connect(owner_dsn) as conn:
                                consumed = conn.execute(
                                    "SELECT count(*) FROM inv.terminal_tickets WHERE command_id=%s AND run_id=%s AND consumed_at IS NOT NULL",
                                    (term_cmd_id, term_run_id),
                                ).fetchone()[0]
                            term_ok = (
                                auto_connected
                                and prompt_seen
                                and echo_seen
                                and attached_notice_seen
                                and (not fake_shell_prompt_seen)
                                and (term_err_alert_cnt == 0)
                                and normal_close_notice_seen
                                and term_exit_zero_seen
                                and ("SUCCEEDED" in term_final_badge)
                                and consumed >= 1
                            )
                            if not term_ok:
                                add_finding("check1_bug3_terminal_autoconnect", "UI_BUG",
                                            "셸 없는 제품용 이미지에서 05 문서 3줄 Python 웹 터미널 자동 연결·입력·출력 또는 정상 종료 안내 검증 실패",
                                            f"auto_connected={auto_connected}, prompt_seen={prompt_seen}, echo_seen={echo_seen}, attached_notice={attached_notice_seen}, fake_shell={fake_shell_prompt_seen}, err_alert={term_err_alert_cnt}, close_notice={normal_close_notice_seen}, exit0={term_exit_zero_seen}, badge={term_final_badge!r}, consumed={consumed}, saw_retry_button={saw_retry_button}")
                            record_check("check1_bug3_terminal_autoconnect", "PASS" if term_ok else "FAIL", {
                                "runId": term_run_id,
                                "autoConnectedWithoutManualClick": auto_connected,
                                "attachedProgramNoticeSeen": attached_notice_seen,
                                "fakeShellPromptSeen": fake_shell_prompt_seen,
                                "docThreeLinePromptSeen": prompt_seen,
                                "docThreeLineEchoSeen": echo_seen,
                                "terminalErrorAlertCount": term_err_alert_cnt,
                                "normalCloseNoticeSeen": normal_close_notice_seen,
                                "exitCodeZeroSeen": term_exit_zero_seen,
                                "finalStudioBadge": term_final_badge,
                                "consumedTickets": consumed,
                                "sawManualRetryButton": saw_retry_button,
                            }, shot_term)
                        except Exception as exc:
                            add_finding("check1_bug3_terminal_autoconnect", "UI_BUG", "웹 터미널 자동 연결 단계 예외", str(exc))
                            record_check("check1_bug3_terminal_autoconnect", "FAIL", {"error": str(exc)},
                                         take_shot(req_page, "07_web_terminal_fail.png"))

                        # =====================================================================
                        # STEP E: Check 1 #2 — File Upload -> Dataset -> Model Create -> Version ->
                        #         Measure -> Storage Commitment -> 0083 2-Person Deploy Approval
                        # =====================================================================
                        uploaded_uri = ""
                        uploaded_size = 0
                        uploaded_sha = ""
                        try:
                            run_cli(
                                ["tools/maintain_user_uploads.py", "--tenant", tenant_id, "--epoch", epoch_id, "--object-store", str(store_json_path)],
                                env_extra=op_env,
                            )
                            req_page.get_by_test_id("header-tab-files").click()
                            expect(req_page.get_by_test_id("inv-user-files-panel")).to_be_visible(timeout=15_000)
                            sample_file = tmp_path / "journey-model-and-dataset.bin"
                            sample_bytes = b"SaintVision-Final-UI-Journey-Model-Weights-V1\n" * 2048
                            sample_file.write_bytes(sample_bytes)
                            uploaded_size = len(sample_bytes)
                            uploaded_sha = hashlib.sha256(sample_bytes).hexdigest()
                            req_page.get_by_test_id("user-file-input").set_input_files(str(sample_file))
                            expect(req_page.get_by_test_id("user-upload")).to_have_attribute("data-phase", "ready", timeout=60_000)
                            req_page.get_by_role("button", name="새로고침", exact=True).click()
                            listed = req_page.get_by_test_id("user-files-list")
                            expect(listed).to_contain_text("journey-model-and-dataset.bin", timeout=15_000)
                            m_uri = re.search(r"inv://files/[0-9a-f-]{36}/[0-9a-f-]{36}", listed.inner_text())
                            assert m_uri, f"Could not find inv://files URI in {listed.inner_text()!r}"
                            uploaded_uri = m_uri.group(0)
                            shot_up = take_shot(req_page, "08a_file_uploaded_minio.png")

                            # Requester registers Dataset & Dataset Version (real URI -> storageMetadataMatched=True)
                            req_page.get_by_test_id("header-tab-mlops").click()
                            req_page.get_by_test_id("tab-dataset-commitment").click()
                            req_page.get_by_test_id("input-dataset-name").fill("journey-dataset-01")
                            req_page.get_by_test_id("select-dataset-sensitivity").select_option("synthetic")
                            with req_page.expect_response(lambda r: r.url.endswith("/datasets") and r.request.method == "POST") as ds_r:
                                req_page.get_by_role("button", name="데이터셋 생성", exact=True).click()
                            assert ds_r.value.status == 201, ds_r.value.text()
                            ds_id = ds_r.value.json()["datasetId"]
                            import card25_lineage_release as proof
                            expect(req_page.get_by_test_id("created-dataset-id")).to_have_text(ds_id)

                            req_page.get_by_test_id("input-dataset-version-tag").fill("1.0.0")
                            req_page.get_by_test_id("input-dataset-version-bytes").fill(str(uploaded_size))
                            req_page.get_by_test_id("input-dataset-version-records").fill("2048")
                            req_page.get_by_test_id("input-dataset-version-sha256").fill(uploaded_sha)
                            req_page.get_by_test_id("input-dataset-version-uri").fill(uploaded_uri)
                            with req_page.expect_response(lambda r: r.url.endswith("/versions") and r.request.method == "POST") as dsv_r:
                                req_page.get_by_role("button", name="데이터셋 버전 등록", exact=True).click()
                            assert dsv_r.value.status == 201, dsv_r.value.text()
                            dsv_json = dsv_r.value.json()
                            assert dsv_json["metadataSource"] == "declared"
                            assert dsv_json["storageMetadataMatched"] is True
                            dataset_version_id = dsv_json["datasetVersionId"]
                            proof.dataset(req_page, dsv_json, ds_id, uploaded_sha, uploaded_size, uploaded_uri)
                            take_shot(req_page, "card25-dataset.png")

                            # Check requester (can_request only) sees ModelCreatePanel disabled!
                            req_page.get_by_test_id("tab-register").click()
                            expect(req_page.get_by_test_id("model-create-panel")).to_be_visible(timeout=10_000)
                            req_model_btn_disabled = req_page.get_by_test_id("model-create-submit").is_disabled()

                            # Approver 1 opens MLOps -> FIRST creates PASSING & FAILING eval suites and runs BOTH via
                            # the strictly-local synthetic claude stub (ZERO outbound network requests; NOT real AI eval!).
                            app1_page.get_by_test_id("header-tab-mlops").click()
                            app1_page.get_by_test_id("tab-eval-run").click()
                            expect(app1_page.get_by_test_id("btn-create-suite")).to_be_visible(timeout=15_000)

                            # 1) Create PASSING eval suite in UI + run synthetic stub evaluation -> passedGate=true
                            app1_page.get_by_test_id("input-suite-name").fill("journey-stub-pass-suite")
                            app1_page.get_by_test_id("input-suite-version").fill("1.0")
                            app1_page.get_by_test_id("input-suite-case-key-0").fill("greeting-pass")
                            app1_page.get_by_test_id("input-suite-case-input-0").fill("인사해 주세요")
                            app1_page.get_by_test_id("input-suite-case-must-contain-0").fill("안녕")
                            with app1_page.expect_response(
                                lambda r: r.url.endswith("/eval/suites") and r.request.method == "POST"
                            ) as ps_r:
                                app1_page.get_by_test_id("btn-create-suite").click()
                            assert ps_r.value.status == 201, ps_r.value.text()
                            pass_suite_id = ps_r.value.json()["suiteId"]
                            expect(app1_page.get_by_test_id("created-suite-id")).to_have_text(pass_suite_id, timeout=10_000)
                            expect(app1_page.get_by_test_id("select-eval-suite")).to_have_value(pass_suite_id, timeout=10_000)
                            app1_page.get_by_test_id("input-eval-adapter").select_option("claude-code")
                            expect(app1_page.get_by_test_id("btn-start-eval-run")).to_be_enabled(timeout=15_000)
                            with app1_page.expect_response(
                                lambda r: f"/eval/suites/{pass_suite_id}/runs" in r.url and r.request.method == "POST",
                                timeout=30_000,
                            ) as pe_r:
                                app1_page.get_by_test_id("btn-start-eval-run").click()
                            assert pe_r.value.status == 201, pe_r.value.text()
                            pass_eval_json = pe_r.value.json()
                            pass_eval_run_id = pass_eval_json["evalRunId"]
                            assert pass_eval_json["passedGate"] is True, pass_eval_json
                            assert pass_eval_json["passedCases"] == 1 and pass_eval_json["totalCases"] == 1, pass_eval_json
                            expect(app1_page.get_by_test_id("eval-run-id")).to_have_text(pass_eval_run_id, timeout=10_000)

                            # 2) Create FAILING eval suite in UI + run synthetic stub evaluation -> passedGate=false
                            app1_page.get_by_test_id("input-suite-name").fill("journey-stub-fail-suite")
                            app1_page.get_by_test_id("input-suite-version").fill("1.0")
                            app1_page.get_by_test_id("input-suite-case-key-0").fill("greeting-fail")
                            app1_page.get_by_test_id("input-suite-case-input-0").fill("FAIL_CASE_TRIGGER")
                            app1_page.get_by_test_id("input-suite-case-must-contain-0").fill("EXPECTED_UNMATCHED_ANSWER")
                            with app1_page.expect_response(
                                lambda r: r.url.endswith("/eval/suites") and r.request.method == "POST"
                            ) as fs_r:
                                app1_page.get_by_test_id("btn-create-suite").click()
                            assert fs_r.value.status == 201, fs_r.value.text()
                            fail_suite_id = fs_r.value.json()["suiteId"]
                            expect(app1_page.get_by_test_id("created-suite-id")).to_have_text(fail_suite_id, timeout=10_000)
                            expect(app1_page.get_by_test_id("select-eval-suite")).to_have_value(fail_suite_id, timeout=10_000)
                            app1_page.get_by_test_id("input-eval-adapter").select_option("claude-code")
                            expect(app1_page.get_by_test_id("btn-start-eval-run")).to_be_enabled(timeout=15_000)
                            with app1_page.expect_response(
                                lambda r: f"/eval/suites/{fail_suite_id}/runs" in r.url and r.request.method == "POST",
                                timeout=30_000,
                            ) as fe_r:
                                app1_page.get_by_test_id("btn-start-eval-run").click()
                            assert fe_r.value.status == 201, fe_r.value.text()
                            fail_eval_json = fe_r.value.json()
                            fail_eval_run_id = fail_eval_json["evalRunId"]
                            assert fail_eval_json["passedGate"] is False, fail_eval_json
                            assert fail_eval_json["passedCases"] == 0 and fail_eval_json["totalCases"] == 1, fail_eval_json
                            expect(app1_page.get_by_test_id("eval-run-id")).to_have_text(fail_eval_run_id, timeout=10_000)
                            shot_eval = take_shot(app1_page, "08e_model_eval_stub_pass_and_fail.png")

                            # Verify nonexistent eval suite is refused by server with exact 404 RES-0004 (schema-valid body!)
                            eval_nf_r = httpx.post(
                                f"{origin}/v1/projects/{project_id}/eval/suites/evs_01JABCDEF1234567890ABCDEFG/runs",
                                json={"adapter": "claude-code"},
                                headers={"Authorization": "Bearer " + jwt_fix.token("approver1"), "Idempotency-Key": uuid4().hex},
                                timeout=15,
                            )
                            eval_nf_http = eval_nf_r.status_code
                            eval_nf_code = _problem_code(eval_nf_r)
                            eval_nf_body = eval_nf_r.text[:400]
                            eval_refusal_ok = (
                                eval_nf_http == 404
                                and eval_nf_code == "RES-0004"
                                and "No such eval suite." in eval_nf_body
                            )
                            if not eval_refusal_ok:
                                add_finding(
                                    "check1_bug2_eval_refusal",
                                    "PRODUCT_BUG",
                                    f"존재하지 않는 평가 묶음 실행 시 기대한 404/RES-0004 거절 불일치 (HTTP {eval_nf_http}, code={eval_nf_code})",
                                    eval_nf_body,
                                )

                            # 3) Switch to tab-register: verify register-eval-refused shows fail_eval_run_id!
                            app1_page.get_by_test_id("tab-register").click()
                            expect(app1_page.get_by_test_id("model-create-panel")).to_be_visible(timeout=15_000)
                            expect(app1_page.get_by_test_id("register-eval-refused")).to_contain_text(fail_eval_run_id, timeout=15_000)
                            ui_eval_refused_text = app1_page.get_by_test_id("register-eval-refused").inner_text()

                            # Create primary model in UI (ModelCreatePanel)
                            app1_page.get_by_test_id("model-create-name").fill("journey-model-v1")
                            app1_page.get_by_test_id("model-create-task").fill("classification")
                            with app1_page.expect_response(lambda r: r.url.endswith("/models") and r.request.method == "POST") as mod_r:
                                app1_page.get_by_test_id("model-create-submit").click()
                            assert mod_r.value.status == 201, mod_r.value.text()
                            model_id = mod_r.value.json()["modelId"]
                            expect(app1_page.get_by_test_id("model-create-notice")).to_be_visible(timeout=10_000)
                            created_model = mod_r.value.json()
                            with app1_page.expect_response(
                                lambda r: r.request.method == "GET" and r.url.split("?")[0] == mod_r.value.url
                            ) as model_list:
                                app1_page.get_by_test_id("model-list-load").click()
                            assert model_list.value.status == 200
                            listed_model, = (m for m in model_list.value.json()["items"] if m["modelId"] == model_id)
                            assert listed_model["name"] == created_model["name"]
                            expect(app1_page.get_by_test_id("model-list")).to_have_value(model_id)
                            expect(app1_page.get_by_test_id("model-list").locator("option:checked")).to_have_text(
                                f"{created_model['name']} ({model_id})")

                            # Wait up to 8s for App.tsx's 5s runs poll to populate select-register-run with run1_id
                            sel_run = app1_page.get_by_test_id("select-register-run")
                            expect(sel_run).to_be_visible(timeout=10_000)
                            select_run_auto_populated = False
                            needed_runs_tab_refresh = False
                            poll_run_deadline = time.monotonic() + 8.0
                            while time.monotonic() < poll_run_deadline:
                                if sel_run.locator(f"option[value='{run1_id}']").count() > 0:
                                    select_run_auto_populated = True
                                    break
                                time.sleep(0.5)
                            if not select_run_auto_populated:
                                needed_runs_tab_refresh = True
                                app1_page.get_by_role("button", name="Runs 실행", exact=True).click()
                                time.sleep(1.5)
                                app1_page.get_by_test_id("header-tab-mlops").click()
                                app1_page.get_by_test_id("tab-register").click()
                                expect(app1_page.get_by_test_id("select-register-run")).to_be_visible(timeout=10_000)

                            # Register version 1.0.0 of primary model in UI WITH run1_id + dataset + Git + passing stub eval!
                            app1_page.get_by_test_id("input-model-id").fill(model_id)
                            app1_page.get_by_test_id("input-register-version").fill("1.0.0")
                            app1_page.get_by_test_id("input-register-sha256").fill(uploaded_sha)
                            app1_page.get_by_test_id("input-register-bytesize").fill(str(uploaded_size))
                            without_run_cb_visible = app1_page.get_by_test_id("register-without-run").is_visible()
                            without_run_btn_disabled = app1_page.get_by_test_id("btn-register-version").is_disabled()
                            assert without_run_cb_visible and without_run_btn_disabled, (
                                f"Expected register-without-run guard: cb={without_run_cb_visible}, disabled={without_run_btn_disabled}"
                            )
                            app1_page.get_by_test_id("select-register-run").select_option(run1_id)
                            if app1_page.get_by_test_id("select-register-dataset-version").count() > 0:
                                expect(
                                    app1_page.get_by_test_id("select-register-dataset-version").locator(f"option[value='{dataset_version_id}']")
                                ).to_have_count(1, timeout=15_000)
                                app1_page.get_by_test_id("select-register-dataset-version").select_option(dataset_version_id)
                            else:
                                app1_page.get_by_test_id("input-register-dataset-version").fill(dataset_version_id)
                            # Before choosing Git & Eval, verify register-evidence-missing warns clearly!
                            expect(app1_page.get_by_test_id("register-evidence-missing")).to_be_visible(timeout=10_000)
                            # Now select the REAL published Git operation (from Step C) and PASSING stub evaluation!
                            expect(
                                app1_page.get_by_test_id("select-register-git-operation").locator(f"option[value='{git_op_id}']")
                            ).to_have_count(1, timeout=15_000)
                            app1_page.get_by_test_id("select-register-git-operation").select_option(git_op_id)
                            expect(
                                app1_page.get_by_test_id("select-register-eval-run").locator(f"option[value='{pass_eval_run_id}']")
                            ).to_have_count(1, timeout=15_000)
                            app1_page.get_by_test_id("select-register-eval-run").select_option(pass_eval_run_id)
                            expect(app1_page.get_by_test_id("register-evidence-missing")).to_have_count(0, timeout=5_000)
                            expect(app1_page.get_by_test_id("btn-register-version")).to_be_enabled(timeout=5_000)
                            register_run_note_text = app1_page.get_by_test_id("register-run-note").inner_text()
                            shot_mod_create = take_shot(app1_page, "08b_model_created_panel.png")
                            with app1_page.expect_response(lambda r: r.url.endswith("/versions") and r.request.method == "POST") as mv_r:
                                app1_page.get_by_test_id("btn-register-version").click()
                            assert mv_r.value.status == 201, mv_r.value.text()
                            version_data = mv_r.value.json()
                            assert version_data["contentSha256"] == uploaded_sha and version_data["byteSize"] == uploaded_size
                            proof.cells(app1_page.get_by_test_id("registry-register-success"),
                                        [version_data["modelVersionId"], uploaded_sha[:16] + "...", version_data["uri"]])
                            trace_evidence = proof.lineage(app1_page, origin, project_id, model_id, version_data,
                                                           run1_id, dataset_version_id, uploaded_sha, uploaded_uri)
                            record_check("card25_lineage", "PASS", trace_evidence, take_shot(app1_page, "card25-lineage.png"))

                            # 4) Measure stored file & complete Storage Commitment in UI (tab-dataset-commitment)
                            app1_page.get_by_test_id("tab-dataset-commitment").click()
                            app1_page.get_by_test_id("input-commitment-model-id").fill(model_id)
                            app1_page.get_by_test_id("input-commitment-version").fill("1.0.0")
                            app1_page.get_by_test_id("input-measurement-uri").fill(uploaded_uri)
                            with app1_page.expect_response(lambda r: r.url.endswith("/storage-measurement")) as meas_r:
                                app1_page.get_by_test_id("btn-measure-stored-model").click()
                            assert meas_r.value.status == 201, meas_r.value.text()
                            meas_id = app1_page.get_by_test_id("stored-measurement-id").inner_text()

                            app1_page.get_by_test_id("input-commitment-license").fill("Apache-2.0")
                            with app1_page.expect_response(lambda r: r.url.endswith("/storage-commitment")) as comm_r:
                                app1_page.get_by_test_id("btn-commit-stored-model").click()
                            commit_http = comm_r.value.status
                            commit_body = comm_r.value.text()[:500]
                            commit_json = comm_r.value.json() if commit_http == 201 else {}
                            commit_result_visible = False
                            commit_truth_warning_text = ""
                            if commit_http == 201:
                                expect(app1_page.get_by_test_id("storage-commitment-result")).to_be_visible(timeout=10_000)
                                commit_result_visible = True
                                if app1_page.get_by_test_id("storage-commitment-truth-warning").count() > 0:
                                    commit_truth_warning_text = app1_page.get_by_test_id("storage-commitment-truth-warning").inner_text()
                            shot_commit = take_shot(app1_page, "08c_storage_commitment.png")
                            storage = proof.commitment(app1_page, meas_r.value.json(), commit_json, version_data, run1_id)
                            record_check("card25_storage", "PASS", dict(storage, dataset=ds_id, model=model_id), shot_commit)
                            commit_semantics_ok = (
                                commit_http == 201
                                and commit_result_visible
                                and commit_json.get("committed") is True
                                and commit_json.get("evidenceKind") == "stored-object-v1"
                                and commit_json.get("provesNodeReadiness") is False
                                and commit_json.get("executionVerified") is False
                                and commit_json.get("sourceRunId") == run1_id
                            )
                            if not commit_semantics_ok:
                                add_finding(
                                    "check1_bug2_model_commitment",
                                    "UI_BUG",
                                    f"실행({run1_id})을 연결한 모델 버전의 저장 모델 확정(POST /storage-commitment)이 기대와 다름 (HTTP {commit_http})",
                                    f"commit_result_visible={commit_result_visible}, body={commit_body}",
                                )

                            # 5) BEFORE Retention Pin: UI shows release-missing-conditions & disabled btn-release-model,
                            #    AND server refuses schema-valid POST /release with exact 409 GRAPH-0002 (retention pinned)!
                            app1_page.get_by_test_id("input-model-id").fill(model_id)
                            app1_page.get_by_test_id("input-version").fill("1.0.0")
                            app1_page.get_by_test_id("tab-release").click()
                            app1_page.get_by_test_id("input-release-license").fill("Apache-2.0")
                            expect(app1_page.get_by_test_id("release-missing-conditions")).to_be_visible(timeout=15_000)
                            expect(app1_page.get_by_test_id("btn-release-model")).to_be_disabled(timeout=10_000)
                            rel_pre_ui_reason = app1_page.get_by_test_id("release-missing-conditions").inner_text()
                            rel_pre_api = httpx.post(
                                f"{origin}/v1/projects/{project_id}/models/{model_id}/versions/1.0.0/release",
                                json={"licensePolicy": "Apache-2.0", "classification": "internal"},
                                headers={"Authorization": "Bearer " + jwt_fix.token("approver1"), "Idempotency-Key": uuid4().hex},
                                timeout=15,
                            )
                            rel_pre_http = rel_pre_api.status_code
                            rel_pre_code = _problem_code(rel_pre_api)
                            rel_pre_body = rel_pre_api.text[:400]
                            rel_pre_ok = (
                                rel_pre_http == 409
                                and rel_pre_code == "GRAPH-0002"
                                and "retention pinned" in rel_pre_body
                                and bool(rel_pre_ui_reason)
                            )
                            if not rel_pre_ok:
                                add_finding(
                                    "check1_bug2_release_pre_pin_refusal",
                                    "PRODUCT_BUG",
                                    f"보존 고정 전 릴리스 시 기대한 409/GRAPH-0002 거절 불일치 (HTTP {rel_pre_http}, code={rel_pre_code})",
                                    f"ui_reason={rel_pre_ui_reason!r}, body={rel_pre_body}",
                                )

                            # 6) Apply W4 Retention Pin (tab-pin) -> 200 -> RELEASE in UI (btn-release-model) -> 200 SUCCEEDED!
                            app1_page.get_by_test_id("tab-pin").click()
                            app1_page.get_by_test_id("input-pin-until").fill("2027-12-31T23:59:59Z")
                            with app1_page.expect_response(lambda r: r.url.endswith("/retention-pin") and r.request.method == "POST") as pin_r:
                                app1_page.get_by_test_id("btn-pin-retention").click()
                            pin_http = pin_r.value.status
                            assert pin_http == 200, pin_r.value.text()
                            pin = pin_r.value.json()
                            assert pin["modelVersionId"] == version_data["modelVersionId"] and pin["modelId"] == model_id
                            pin_panel = app1_page.get_by_test_id("registry-pin-success")
                            proof.cells(pin_panel, [pin["modelVersionId"]])
                            expect(pin_panel).to_contain_text(pin["retentionPinnedUntil"])
                            expect(app1_page.get_by_test_id("pin-extended-flag")).to_have_text(str(pin["extended"]).lower())
                            take_shot(app1_page, "card25-pin.png")

                            app1_page.get_by_test_id("tab-release").click()
                            app1_page.get_by_test_id("input-release-license").fill("Apache-2.0")
                            expect(app1_page.get_by_test_id("btn-release-model")).to_be_enabled(timeout=15_000)
                            with app1_page.expect_response(lambda r: r.url.endswith("/release") and r.request.method == "POST") as rel_ok_r:
                                app1_page.get_by_test_id("btn-release-model").click()
                            rel_success_http = rel_ok_r.value.status
                            rel_success_body = rel_ok_r.value.text()[:400]
                            expect(app1_page.get_by_test_id("registry-release-success")).to_be_visible(timeout=15_000)
                            expect(app1_page.get_by_test_id("release-stored-evidence")).to_be_visible(timeout=10_000)
                            rel_stored_ev_text = app1_page.get_by_test_id("release-stored-evidence").inner_text()
                            rel_general_alert_cnt = app1_page.get_by_test_id("registry-general-alert").count()
                            rel_success_ok = (
                                rel_success_http == 200
                                and rel_general_alert_cnt == 0
                                and bool(rel_stored_ev_text)
                            )
                            if not rel_success_ok:
                                add_finding(
                                    "check1_bug2_model_release_success",
                                    "PRODUCT_BUG",
                                    f"Git+대역 통과 평가를 연결한 모델 릴리스(POST /release) 실패 또는 화면 오류 알림 표시 (HTTP {rel_success_http}, alert_cnt={rel_general_alert_cnt})",
                                    f"stored_ev={rel_stored_ev_text!r}, body={rel_success_body}",
                                )
                            shot_rel = take_shot(app1_page, "08f_model_v1_released_via_stub_eval.png")
                            released = rel_ok_r.value.json()
                            assert released["modelVersionId"] == version_data["modelVersionId"] and released["stage"] == "released"
                            assert released["contentSha256"] == uploaded_sha
                            release_panel = app1_page.get_by_test_id("registry-release-success")
                            proof.cells(release_panel, [released["modelVersionId"], uploaded_sha[:16] + "..."])
                            expect(release_panel).to_contain_text("Stage: " + released["stage"])

                            # 7) 0083 2-Person Deployment Approval & Deployment Record (POST /deployments) -> 201 SUCCEEDED in UI!
                            req_page.get_by_test_id("input-model-id").fill(model_id)
                            req_page.get_by_test_id("input-version").fill("1.0.0")
                            req_page.get_by_test_id("tab-deploy").click()
                            req_page.get_by_test_id("input-deploy-content-sha256").fill(uploaded_sha)
                            with req_page.expect_response(lambda r: r.url.endswith("/deployment-approvals") and r.request.method == "POST") as dep_req:
                                req_page.get_by_test_id("btn-request-deployment-approval").click()
                            dep_req_status = dep_req.value.status
                            assert dep_req_status == 201, dep_req.value.text()
                            dep_approval_id = dep_req.value.json()["approvalId"]
                            expect(req_page.get_by_test_id("deploy-approval-requester-self-notice")).to_be_visible()
                            assert req_page.get_by_test_id("btn-vote-deployment-approval").count() == 0
                            proof.approval(req_page, dep_req.value.json(), version_data, dep_approval_id, 0)
                            dep_record_status = None
                            dep_record_body = ""
                            dep_record_id = None
                            for idx, ap_page in enumerate((app1_page, app2_page), 1):
                                ap_page.get_by_test_id("header-tab-mlops").click()
                                ap_page.get_by_test_id("input-model-id").fill(model_id)
                                ap_page.get_by_test_id("input-version").fill("1.0.0")
                                ap_page.get_by_test_id("tab-deploy").click()
                                ap_page.get_by_test_id("input-deploy-approval-id").fill(dep_approval_id)
                                with ap_page.expect_response(lambda r: f"/deployment-approvals/{dep_approval_id}" in r.url and r.request.method == "GET"):
                                    ap_page.get_by_test_id("btn-load-deployment-approval").click()
                                with ap_page.expect_response(lambda r: r.url.endswith("/votes") and r.request.method == "POST") as dv:
                                    ap_page.get_by_test_id("btn-vote-deployment-approval").click()
                                assert dv.value.status in (200, 201), dv.value.text()
                                proof.approval(ap_page, dv.value.json(), version_data, dep_approval_id, idx)
                                take_shot(ap_page, f"card25-vote-{idx}.png")
                                if idx == 2:
                                    expect(ap_page.get_by_test_id("btn-record-deployment")).to_be_enabled(timeout=15_000)
                                    with ap_page.expect_response(lambda r: r.url.endswith("/deployments") and r.request.method == "POST") as dr:
                                        ap_page.get_by_test_id("btn-record-deployment").click()
                                    dep_record_status = dr.value.status
                                    dep_record_body = dr.value.text()[:400]
                                    if dep_record_status == 201:
                                        dep_record_id = dr.value.json().get("deploymentId")
                                        deployment = proof.deployed(ap_page, dr.value.json(), version_data, dep_req.value.json())
                                        record_check("card25_release_deployment", "PASS",
                                                     dict(deployment, beforePin=rel_pre_http, pinnedUntil=pin["retentionPinnedUntil"],
                                                          stage=released["stage"]), take_shot(ap_page, "card25-deployed.png"))
                            dep_success_ok = (dep_record_status == 201 and bool(dep_record_id))
                            if not dep_success_ok:
                                add_finding(
                                    "check1_bug2_model_deploy_success",
                                    "PRODUCT_BUG",
                                    f"릴리스된 모델의 2인 승인 뒤 배포 기록(POST /deployments) 실패 (HTTP {dep_record_status})",
                                    dep_record_body,
                                )
                            shot_dep = take_shot(app2_page, "08d_model_0083_deploy_succeeded.png")

                            # 8) Negative Refusal Cases (NO SQL!):
                            #    (a) Missing code_commit & eval_run -> UI shows release-missing-conditions & deploy-missing-conditions
                            #        and disables buttons, AND server refuses POST /release & POST /deployments with 409 GRAPH-0002!
                            #    (b) Failed evaluation (passedGate=false) -> server refuses POST /release with 409 GRAPH-0002!
                            app1_headers = {"Authorization": "Bearer " + jwt_fix.token("approver1")}
                            inc_mod_r = httpx.post(
                                f"{origin}/v1/projects/{project_id}/models",
                                json={"name": "journey-model-incomplete", "task": "classification"},
                                headers={**app1_headers, "Idempotency-Key": uuid4().hex},
                                timeout=15,
                            )
                            assert inc_mod_r.status_code == 201, inc_mod_r.text
                            inc_model_id = inc_mod_r.json()["modelId"]
                            inc_mv_r = httpx.post(
                                f"{origin}/v1/projects/{project_id}/models/{inc_model_id}/versions",
                                json={
                                    "version": "1.0.0",
                                    "contentSha256": uploaded_sha,
                                    "byteSize": uploaded_size,
                                    "producedByRunId": run1_id,
                                    "lineage": [{"kind": "dataset_version", "subjectId": dataset_version_id}],
                                },
                                headers={**app1_headers, "Idempotency-Key": uuid4().hex},
                                timeout=15,
                            )
                            assert inc_mv_r.status_code == 201, inc_mv_r.text
                            inc_meas_r = httpx.post(
                                f"{origin}/v1/projects/{project_id}/models/{inc_model_id}/versions/1.0.0/storage-measurement",
                                json={"fileUri": uploaded_uri},
                                headers={**app1_headers, "Idempotency-Key": uuid4().hex},
                                timeout=15,
                            )
                            assert inc_meas_r.status_code == 201, inc_meas_r.text
                            inc_comm_r = httpx.post(
                                f"{origin}/v1/projects/{project_id}/models/{inc_model_id}/versions/1.0.0/storage-commitment",
                                json={
                                    "licensePolicy": "Apache-2.0",
                                    "classification": "internal",
                                },
                                headers={**app1_headers, "Idempotency-Key": uuid4().hex},
                                timeout=15,
                            )
                            assert inc_comm_r.status_code == 201, inc_comm_r.text
                            inc_pin_r = httpx.post(
                                f"{origin}/v1/projects/{project_id}/models/{inc_model_id}/versions/1.0.0/retention-pin",
                                json={"until": "2027-12-31T23:59:59Z"},
                                headers={**app1_headers, "Idempotency-Key": uuid4().hex},
                                timeout=15,
                            )
                            assert inc_pin_r.status_code == 200, inc_pin_r.text

                            # Verify UI disables release & shows missing reason for incomplete model!
                            app1_page.get_by_test_id("input-model-id").fill(inc_model_id)
                            app1_page.get_by_test_id("input-version").fill("1.0.0")
                            app1_page.get_by_test_id("tab-release").click()
                            expect(app1_page.get_by_test_id("release-missing-conditions")).to_be_visible(timeout=15_000)
                            expect(app1_page.get_by_test_id("btn-release-model")).to_be_disabled(timeout=10_000)
                            inc_rel_ui_reason = app1_page.get_by_test_id("release-missing-conditions").inner_text()
                            shot_inc_rel = take_shot(app1_page, "08g_model_incomplete_refused.png")

                            inc_rel_api = httpx.post(
                                f"{origin}/v1/projects/{project_id}/models/{inc_model_id}/versions/1.0.0/release",
                                json={"licensePolicy": "Apache-2.0", "classification": "internal"},
                                headers={**app1_headers, "Idempotency-Key": uuid4().hex},
                                timeout=15,
                            )
                            inc_rel_http = inc_rel_api.status_code
                            inc_rel_code = _problem_code(inc_rel_api)
                            inc_rel_body = inc_rel_api.text[:400]
                            inc_rel_ok = (
                                inc_rel_http == 409
                                and inc_rel_code == "GRAPH-0002"
                                and "code_commit" in inc_rel_body
                                and "eval_run" in inc_rel_body
                                and bool(inc_rel_ui_reason)
                            )
                            if not inc_rel_ok:
                                add_finding(
                                    "check1_bug2_incomplete_release_refusal",
                                    "PRODUCT_BUG",
                                    f"code_commit/eval_run 누락 모델 릴리스 거절 불일치 (HTTP {inc_rel_http}, code={inc_rel_code})",
                                    f"ui={inc_rel_ui_reason!r}, body={inc_rel_body}",
                                )

                            # Verify UI disables deployment record & server refuses POST /deployments with 409 GRAPH-0002 for unreleased draft!
                            app1_page.get_by_test_id("tab-deploy").click()
                            expect(app1_page.get_by_test_id("deploy-missing-conditions")).to_be_visible(timeout=15_000)
                            inc_dep_ui_reason = app1_page.get_by_test_id("deploy-missing-conditions").inner_text()
                            inc_dep_req = httpx.post(
                                f"{origin}/v1/projects/{project_id}/models/{inc_model_id}/versions/1.0.0/deployment-approvals",
                                json={"environment": "staging", "contentSha256": uploaded_sha},
                                headers={"Authorization": "Bearer " + jwt_fix.token("requester"), "Idempotency-Key": uuid4().hex},
                                timeout=15,
                            )
                            assert inc_dep_req.status_code == 201, inc_dep_req.text
                            inc_dep_json = inc_dep_req.json()
                            inc_dep_appr_id = inc_dep_json["approvalId"]
                            inc_dep_digest = inc_dep_json["approvalDigest"]
                            for voter in ("approver1", "approver2"):
                                vr = httpx.post(
                                    f"{origin}/v1/projects/{project_id}/models/{inc_model_id}/versions/1.0.0/deployment-approvals/{inc_dep_appr_id}/votes",
                                    json={"approvalDigest": inc_dep_digest},
                                    headers={"Authorization": "Bearer " + jwt_fix.token(voter), "Idempotency-Key": uuid4().hex},
                                    timeout=15,
                                )
                                assert vr.status_code in (200, 201), vr.text
                            inc_dep_api = httpx.post(
                                f"{origin}/v1/projects/{project_id}/models/{inc_model_id}/versions/1.0.0/deployments",
                                json={"environment": "staging", "approvalId": inc_dep_appr_id},
                                headers={"Authorization": "Bearer " + jwt_fix.token("approver2"), "Idempotency-Key": uuid4().hex},
                                timeout=15,
                            )
                            inc_dep_http = inc_dep_api.status_code
                            inc_dep_code = _problem_code(inc_dep_api)
                            inc_dep_body = inc_dep_api.text[:400]
                            inc_dep_ok = (
                                inc_dep_http == 409
                                and inc_dep_code == "GRAPH-0002"
                                and bool(inc_dep_ui_reason)
                            )
                            if not inc_dep_ok:
                                add_finding(
                                    "check1_bug2_unreleased_deploy_refusal",
                                    "PRODUCT_BUG",
                                    f"미릴리스 모델 배포 기록 거절 불일치 (HTTP {inc_dep_http}, code={inc_dep_code})",
                                    f"ui={inc_dep_ui_reason!r}, body={inc_dep_body}",
                                )

                            # (b) Failed evaluation (passedGate=false) linked to a model version -> server MUST refuse POST /release with 409 GRAPH-0002!
                            fe_mod_r = httpx.post(
                                f"{origin}/v1/projects/{project_id}/models",
                                json={"name": "journey-model-failed-eval", "task": "classification"},
                                headers={**app1_headers, "Idempotency-Key": uuid4().hex},
                                timeout=15,
                            )
                            assert fe_mod_r.status_code == 201, fe_mod_r.text
                            fe_model_id = fe_mod_r.json()["modelId"]
                            fe_mv_r = httpx.post(
                                f"{origin}/v1/projects/{project_id}/models/{fe_model_id}/versions",
                                json={
                                    "version": "1.0.0",
                                    "contentSha256": uploaded_sha,
                                    "byteSize": uploaded_size,
                                    "producedByRunId": run1_id,
                                    "gitOperationId": git_op_id,
                                    "lineage": [
                                        {"kind": "dataset_version", "subjectId": dataset_version_id},
                                        {"kind": "eval_run", "subjectId": fail_eval_run_id},
                                    ],
                                },
                                headers={**app1_headers, "Idempotency-Key": uuid4().hex},
                                timeout=15,
                            )
                            assert fe_mv_r.status_code == 201, fe_mv_r.text
                            fe_meas_r = httpx.post(
                                f"{origin}/v1/projects/{project_id}/models/{fe_model_id}/versions/1.0.0/storage-measurement",
                                json={"fileUri": uploaded_uri},
                                headers={**app1_headers, "Idempotency-Key": uuid4().hex},
                                timeout=15,
                            )
                            assert fe_meas_r.status_code == 201, fe_meas_r.text
                            fe_comm_r = httpx.post(
                                f"{origin}/v1/projects/{project_id}/models/{fe_model_id}/versions/1.0.0/storage-commitment",
                                json={
                                    "licensePolicy": "Apache-2.0",
                                    "classification": "internal",
                                },
                                headers={**app1_headers, "Idempotency-Key": uuid4().hex},
                                timeout=15,
                            )
                            assert fe_comm_r.status_code == 201, fe_comm_r.text
                            fe_pin_r = httpx.post(
                                f"{origin}/v1/projects/{project_id}/models/{fe_model_id}/versions/1.0.0/retention-pin",
                                json={"until": "2027-12-31T23:59:59Z"},
                                headers={**app1_headers, "Idempotency-Key": uuid4().hex},
                                timeout=15,
                            )
                            assert fe_pin_r.status_code == 200, fe_pin_r.text
                            fe_rel_api = httpx.post(
                                f"{origin}/v1/projects/{project_id}/models/{fe_model_id}/versions/1.0.0/release",
                                json={"licensePolicy": "Apache-2.0", "classification": "internal"},
                                headers={**app1_headers, "Idempotency-Key": uuid4().hex},
                                timeout=15,
                            )
                            fe_rel_http = fe_rel_api.status_code
                            fe_rel_code = _problem_code(fe_rel_api)
                            fe_rel_body = fe_rel_api.text[:400]
                            fe_rel_ok = (
                                fe_rel_http == 409
                                and fe_rel_code == "GRAPH-0002"
                                and "eval_run" in fe_rel_body
                                and fail_eval_run_id in fe_rel_body
                            )
                            if not fe_rel_ok:
                                add_finding(
                                    "check1_bug2_failed_eval_release_refusal",
                                    "PRODUCT_BUG",
                                    f"통과하지 못한 평가(passedGate=false)를 연결한 모델의 릴리스를 서버가 409/GRAPH-0002로 거절하지 않음 (HTTP {fe_rel_http}, code={fe_rel_code})",
                                    fe_rel_body,
                                )

                            stub_log_file = Path(eval_stub_info["stubCallLogPath"])
                            stub_calls = stub_log_file.read_text(encoding="utf-8").splitlines() if stub_log_file.exists() else []
                            report["syntheticEvaluationStub"]["stubInvocationCount"] = len(stub_calls)

                            bug2_ok = (
                                req_model_btn_disabled
                                and bool(model_id)
                                and bool(meas_id)
                                and commit_semantics_ok
                                and eval_refusal_ok
                                and rel_pre_ok
                                and rel_success_ok
                                and dep_success_ok
                                and inc_rel_ok
                                and inc_dep_ok
                                and fe_rel_ok
                                and len(stub_calls) >= 2
                            )
                            record_check("check1_bug2_model_stub_eval_release_deploy_and_refusals", "PASS" if bug2_ok else "FAIL", {
                                "evaluationAdapterIsSyntheticStub": True,
                                "realAiEvaluationEvidence": False,
                                "stubOutboundNetworkPossible": False,
                                "stubInvocationCount": len(stub_calls),
                                "scopeNote": "평가는 외부 요청이 없는 시험용 대역(claude stub)이며 실제 외부 AI 평가 근거로 사용하지 않음. 평가 묶음 생성·대역 평가 통과/미통과·Git+평가 버전 등록·저장 확정·보존 고정·릴리스 성공(200)·2인 승인·배포 기록 성공(201)과 조건 누락/미통과 평가 서버 거절(404/409)을 SQL 입력 없이 검증.",
                                "datasetId": ds_id,
                                "datasetVersionId": dataset_version_id,
                                "gitOperationId": git_op_id,
                                "passSuiteId": pass_suite_id,
                                "passEvalRunId": pass_eval_run_id,
                                "failSuiteId": fail_suite_id,
                                "failEvalRunId": fail_eval_run_id,
                                "uiEvalRefusedText": ui_eval_refused_text,
                                "requesterModelCreateDisabled": req_model_btn_disabled,
                                "withoutRunCheckboxRequired": without_run_cb_visible and without_run_btn_disabled,
                                "selectRunAutoPopulated": select_run_auto_populated,
                                "neededRunsTabRefresh": needed_runs_tab_refresh,
                                "registerRunNote": register_run_note_text,
                                "modelId": model_id,
                                "producedByRunId": run1_id,
                                "measurementId": meas_id,
                                "storageCommitmentHttp": commit_http,
                                "storageCommitmentSemanticsOk": commit_semantics_ok,
                                "storageCommitmentEvidenceKind": commit_json.get("evidenceKind"),
                                "storageCommitmentSourceRunId": commit_json.get("sourceRunId"),
                                "storageCommitmentTruthWarning": commit_truth_warning_text,
                                "nonexistentEvalHttp": eval_nf_http,
                                "nonexistentEvalCode": eval_nf_code,
                                "releasePrePinHttp": rel_pre_http,
                                "releasePrePinCode": rel_pre_code,
                                "releasePrePinUiReason": rel_pre_ui_reason,
                                "retentionPinHttp": pin_http,
                                "releaseSuccessHttp": rel_success_http,
                                "releaseStoredEvidenceText": rel_stored_ev_text,
                                "releaseGeneralAlertCount": rel_general_alert_cnt,
                                "deployApprovalRequestHttp": dep_req_status,
                                "deployApprovalId": dep_approval_id,
                                "deployRecordSuccessHttp": dep_record_status,
                                "deploymentId": dep_record_id,
                                "incompleteModelReleaseHttp": inc_rel_http,
                                "incompleteModelReleaseCode": inc_rel_code,
                                "incompleteModelReleaseUiReason": inc_rel_ui_reason,
                                "incompleteModelDeployHttp": inc_dep_http,
                                "incompleteModelDeployCode": inc_dep_code,
                                "incompleteModelDeployUiReason": inc_dep_ui_reason,
                                "failedEvalReleaseHttp": fe_rel_http,
                                "failedEvalReleaseCode": fe_rel_code,
                                "failedEvalReleaseBody": fe_rel_body,
                                "uploadShot": shot_up,
                                "modelCreateShot": shot_mod_create,
                                "commitmentShot": shot_commit,
                                "evalStubShot": shot_eval,
                                "releaseSuccessShot": shot_rel,
                                "incompleteRefusalShot": shot_inc_rel,
                            }, shot_dep)
                        except Exception as exc:
                            add_finding("check1_bug2_model_stub_eval_release_deploy_and_refusals", "UI_BUG", "모델 대역 평가·등록·릴리스·배포 및 거절 검증 단계 예외", str(exc))
                            record_check("check1_bug2_model_stub_eval_release_deploy_and_refusals", "FAIL", {"error": traceback.format_exc()[-800:]},
                                         take_shot(app1_page, "08_model_fail.png"))

                        # =====================================================================
                        # STEP F: Check 3 — Live Checkpoint (labeled image) -> Node SIGKILL Disconnect
                        #         -> Offline/Leases/UI -> Reconnect -> RECOVERING -> Editor Fix
                        #         -> 2-Approver Diff Review -> Resume Enqueue -> Attempt #2 SUCCEEDED
                        #         (Unconditional — skip branch removed per review)
                        # =====================================================================
                        try:
                            ckpt_code = CHECKPOINT_PROGRAM.replace("여기에-작업공간-번호", workspace_id)
                            disc_run_id, disc_appr_id, _, _ = studio_prepare_run(
                                "main.py",
                                ckpt_code,
                                "저장점 참여 실행 끊김 및 재개 검증",
                                extra_files=[("inv-checkpoint-v1.enabled", "1")],
                                enable_terminal=False,
                            )
                            approve_two_people_strict(disc_appr_id, "09_disc")
                            req_page.get_by_role("button", name="승인 상태 다시 확인", exact=True).click()
                            expect(req_page.get_by_test_id("studio-start-approval-status")).to_contain_text("approved", timeout=15_000)
                            with req_page.expect_response(lambda r: r.url.endswith("/start/enqueue")) as enq_d:
                                req_page.get_by_role("button", name="승인된 작업 시작 접수", exact=True).click()
                            assert enq_d.value.status == 202, enq_d.value.text()

                            # Wait until real Go inv-node is running AND DeliveryWorker has pinned 2 live checkpoints!
                            ckpt_deadline = time.monotonic() + 45.0
                            ckpt_count = 0
                            while time.monotonic() < ckpt_deadline:
                                with psycopg.connect(owner_dsn) as conn:
                                    row = conn.execute(
                                        "SELECT r.state, COALESCE(s.acked_sequence, 0), "
                                        "(SELECT count(*) FROM inv.checkpoints c WHERE c.run_id=r.run_id AND c.attempt=1), "
                                        "s.container_id "
                                        "FROM inv.runs r LEFT JOIN inv.execution_sessions s ON s.run_id=r.run_id "
                                        "WHERE r.run_id=%s",
                                        (disc_run_id,),
                                    ).fetchone()
                                if row and row[0] == "running" and row[1] >= 1 and row[2] >= 2 and row[3]:
                                    ckpt_count = row[2]
                                    disc_container_id = row[3]
                                    break
                                time.sleep(0.5)
                            assert ckpt_count >= 2, f"Expected >=2 live checkpoints before disconnect, got row={row}"

                            # SIGKILL the real Go inv-node!
                            node_down.set()
                            killed_at = time.monotonic()
                            daemon_holder["proc"].kill()
                            daemon_holder["proc"].communicate(timeout=5)
                            daemon_holder["proc"] = None

                            # A stale heartbeat can precede the supervisor's lease deadline.
                            # Wait for this attempt's PID 1 and keep the entire check within 75s.
                            offline_deadline = killed_at + 75.0
                            exit_code = subprocess.check_output(
                                ["docker", "wait", disc_container_id], text=True,
                                timeout=offline_deadline - time.monotonic(),
                            ).strip()
                            assert exit_code == "123", f"Expected lease expiry, got exit {exit_code}"
                            while True:
                                remaining = offline_deadline - time.monotonic()
                                assert remaining > 0, "Disconnect, offline and held leases not confirmed within 75s"
                                with psycopg.connect(owner_dsn) as conn:
                                    node_status_down, run_state_down, leases_held_down = conn.execute(
                                        "SELECT n.status, r.state, (SELECT count(*) FROM inv.resource_leases l "
                                        "WHERE l.run_id=r.run_id AND l.released_at IS NULL) "
                                        "FROM inv.runs r JOIN inv.nodes n ON n.tenant_id=r.tenant_id "
                                        "WHERE r.run_id=%s AND n.node_id=%s", (disc_run_id, node_id),
                                    ).fetchone()
                                disconnected_for = time.monotonic() - killed_at
                                if 60 < disconnected_for <= 75 and node_status_down == "offline" and leases_held_down >= 1:
                                    break
                                time.sleep(max(0.0, min(2.0, offline_deadline - time.monotonic())))

                            # Capture Chromium UI while node is disconnected: Nodes 인벤토리 OFFLINE badge
                            with req_page.expect_response(
                                lambda r: urlsplit(r.url).path == f"/v1/projects/{project_id}/nodes"
                                and r.request.method == "GET", timeout=8_000,
                            ) as inventory:
                                req_page.get_by_role("button", name="Nodes 인벤토리", exact=True).click()
                            assert inventory.value.status == 200
                            assert any(item["nodeId"] == node_id and item["status"] == "offline"
                                       for item in inventory.value.json()["items"])
                            node_badge_el = req_page.get_by_test_id(f"node-status-badge-{node_id}")
                            expect(node_badge_el).to_be_visible(timeout=8_000)
                            expect(node_badge_el).to_have_text("OFFLINE", timeout=8_000)
                            header_text_down = req_page.locator("header").inner_text()
                            node_badge_down = node_badge_el.first.inner_text() if node_badge_el.count() > 0 else ""
                            node_badge_down_ok = bool(node_badge_down) and ("ONLINE" not in node_badge_down.upper())
                            shot_nodes_down = take_shot(
                                req_page,
                                "09a_node_disconnected_nodes_ui.png",
                                allow_alert_substrings=("오프라인", "offline", "자원 조회 실패", "동기화 실패"),
                            )
                            if not node_badge_down_ok:
                                add_finding("check3_disconnected_node_badge", "UI_BUG",
                                            f"끊긴 노드가 Nodes 인벤토리 카드에서 여전히 {node_badge_down!r}로 표시됨",
                                            f"header={header_text_down[:200]!r}")

                            req_page.get_by_role("button", name="Runs 실행", exact=True).click()
                            expect(req_page.get_by_text(disc_run_id).first).to_be_visible(timeout=15_000)
                            _open_run_detail_and_wait_shards(req_page, disc_run_id)
                            time.sleep(1.0)
                            rundetail_badge_down = req_page.get_by_test_id("run-detail-status-badge").inner_text()
                            shot_run_down = take_shot(req_page, "09b_node_disconnected_rundetail_ui.png")

                            # Restart real Go inv-node on the EXACT same port + --state directory!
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

                            # Wait for DeliveryWorker + ObservationWorker to collect stop receipt, release leases,
                            # mark node online, and transition checkpoint-participating run to 'recovering'!
                            settle_deadline = time.monotonic() + 60.0
                            run_state_after = "running"
                            leases_after = -1
                            node_status_after = "offline"
                            stop_cause_after = None
                            while time.monotonic() < settle_deadline:
                                with psycopg.connect(owner_dsn) as conn:
                                    run_state_after = conn.execute(
                                        "SELECT state FROM inv.runs WHERE run_id=%s", (disc_run_id,)
                                    ).fetchone()[0]
                                    leases_after = conn.execute(
                                        "SELECT count(*) FROM inv.resource_leases WHERE run_id=%s AND released_at IS NULL",
                                        (disc_run_id,),
                                    ).fetchone()[0]
                                    node_status_after = conn.execute(
                                        "SELECT status FROM inv.nodes WHERE node_id=%s", (node_id,)
                                    ).fetchone()[0]
                                    sc_row = conn.execute(
                                        "SELECT stop_cause FROM inv.execution_sessions WHERE run_id=%s ORDER BY created_at DESC LIMIT 1",
                                        (disc_run_id,),
                                    ).fetchone()
                                    stop_cause_after = sc_row[0] if sc_row else None
                                if run_state_after == "recovering" and leases_after == 0 and node_status_after == "online":
                                    break
                                time.sleep(1.5)

                            # Refresh RunDetail in Chromium: verify RECOVERING + resume-live-checkpoint (checkpoint 2) + exitCode 123!
                            req_page.get_by_role("button", name="Runs 실행", exact=True).click()
                            time.sleep(1.0)
                            _open_run_detail_and_wait_shards(req_page, disc_run_id)
                            expect(req_page.get_by_test_id("run-detail-status-badge")).to_contain_text("RECOVERING", timeout=15_000)
                            expect(req_page.get_by_test_id("resume-live-checkpoint")).to_contain_text("마지막으로 확정한 2번 저장점부터", timeout=15_000)
                            expect(req_page.get_by_test_id("resume-live-checkpoint")).to_contain_text("가져오지 못한 저장은 포함되지 않습니다")
                            expect(req_page.get_by_test_id("resume-unavailable")).to_have_count(0)
                            rundetail_badge_after = req_page.get_by_test_id("run-detail-status-badge").inner_text()
                            resume_ckpt_notice = req_page.get_by_test_id("resume-live-checkpoint").inner_text()
                            shot_run_recovering = take_shot(req_page, "09c_resume_recovering_rundetail.png")

                            # Edit file in ConnectedWorkspaceEditor purely in Chromium (Section 12 doc wording audit)!
                            added_line = 'Path("corrected.txt").write_text("yes")\n'
                            open_ed_label = req_page.get_by_test_id("run-open-editor").inner_text()
                            req_page.get_by_test_id("run-open-editor").click()
                            with req_page.expect_response(lambda r: r.url.endswith("/files")) as opened_res:
                                req_page.get_by_role("button", name="현재 차수의 파일 열기").click()
                            assert opened_res.value.status == 200, opened_res.value.text()
                            res_checkout_id = opened_res.value.json()["checkoutId"]
                            req_page.get_by_text("main.py", exact=True).first.click()
                            res_buf = req_page.get_by_test_id("workspace-buffer")
                            expect(res_buf).to_have_value(re.compile("inv-checkpoint-v1"))
                            res_buf.fill(res_buf.input_value() + added_line)
                            with req_page.expect_response(
                                lambda r: r.url.endswith(f"/checkouts/{res_checkout_id}/files") and r.request.method == "POST"
                            ) as saved_res:
                                req_page.get_by_test_id("editor-save-btn").click()
                            assert saved_res.value.status == 200, saved_res.value.text()
                            shot_res_edit = take_shot(req_page, "09d_resume_editor_corrected.png")

                            # Return to RunDetail and prepare Resume purely in Chromium!
                            req_page.get_by_role("button", name="Runs 실행", exact=True).click()
                            time.sleep(0.8)
                            req_page.get_by_text(disc_run_id).first.click()
                            expect(req_page.get_by_test_id("resume-prepare")).to_be_visible(timeout=15_000)
                            res_prep_btn_label = req_page.get_by_test_id("resume-prepare").inner_text()
                            with req_page.expect_response(
                                lambda r: r.url.endswith(f"/v1/runs/{disc_run_id}/bindings") and r.request.method == "POST"
                            ) as bind_resp:
                                req_page.get_by_test_id("resume-prepare").click()
                            assert bind_resp.value.status == 201, bind_resp.value.text()
                            bind_json = bind_resp.value.json()
                            resume_binding_id = bind_json["bindingId"]
                            resume_approval_id = bind_json["approval"]["approvalId"]
                            expect(req_page.get_by_test_id("resume-progress")).to_contain_text("pending", timeout=15_000)
                            expect(req_page.get_by_test_id("resume-edit-lock")).to_be_visible(timeout=10_000)
                            res_prep_notice_text = req_page.locator("main").inner_text()[:1200]
                            shot_res_prep = take_shot(req_page, "09e_resume_prepared_pending.png")

                            # Two distinct approvers inspect the exact file diff (resume-changes) & approve in Chromium!
                            approver_diff_texts = {}
                            for idx_ap, (ap_name, ap_page) in enumerate((("approver1", app1_page), ("approver2", app2_page)), 1):
                                ap_page.get_by_role("button", name="승인 센터", exact=True).click()
                                time.sleep(0.8)
                                ref_b = ap_page.get_by_role("button", name="🔄 새로고침")
                                if ref_b.count() > 0:
                                    ref_b.first.click()
                                    time.sleep(0.8)
                                ap_page.get_by_test_id(f"approval-item-{resume_approval_id}").first.click()
                                changes_el = ap_page.get_by_test_id("resume-changes")
                                expect(changes_el).to_be_visible(timeout=15_000)
                                expect(changes_el).to_contain_text("저장점과 달라진 파일 1개")
                                expect(changes_el).to_contain_text("main.py · 수정")
                                expect(changes_el).to_contain_text("+" + added_line.strip())
                                expect(ap_page.get_by_test_id("resume-changes-unavailable")).to_have_count(0)
                                approver_diff_texts[ap_name] = changes_el.inner_text()[:400]
                                take_shot(ap_page, f"09f_resume_{ap_name}_diff.png")
                                btn_ap = (
                                    ap_page.get_by_role("button", name="2차 최종 승인 확정", exact=True)
                                    if idx_ap == 2 and ap_page.get_by_role("button", name="2차 최종 승인 확정", exact=True).count() > 0
                                    else ap_page.get_by_role("button", name="승인 확정", exact=True)
                                )
                                expect(btn_ap).to_be_enabled(timeout=15_000)
                                with ap_page.expect_response(lambda r: r.url.endswith("/decision")) as dec_r:
                                    btn_ap.click()
                                assert dec_r.value.status == 200, dec_r.value.text()

                            # Requester enqueues the approved Resume purely in Chromium!
                            req_page.get_by_role("button", name="Runs 실행", exact=True).click()
                            time.sleep(0.8)
                            req_page.get_by_text(disc_run_id).first.click()
                            enq_res_btn = req_page.get_by_test_id("resume-enqueue")
                            expect(enq_res_btn).to_be_visible(timeout=15_000)
                            res_enq_btn_label = enq_res_btn.inner_text()
                            with req_page.expect_response(lambda r: r.url.endswith("/enqueue")) as res_enq:
                                enq_res_btn.click()
                            assert res_enq.value.url.endswith(f"/v1/bindings/{resume_binding_id}/enqueue")
                            assert res_enq.value.status == 202, res_enq.value.text()

                            # Wait for Attempt #2 to continue from checkpoint 2 (done=200 -> 1000) and reach SUCCEEDED!
                            res_done_deadline = time.monotonic() + 60.0
                            res_final_state = "recovering"
                            res_final_attempt = 1
                            while time.monotonic() < res_done_deadline:
                                with psycopg.connect(owner_dsn) as conn:
                                    rr = conn.execute(
                                        "SELECT state, attempt FROM inv.runs WHERE run_id=%s", (disc_run_id,)
                                    ).fetchone()
                                if rr:
                                    res_final_state, res_final_attempt = rr[0], rr[1]
                                if res_final_state == "succeeded" and res_final_attempt == 2:
                                    break
                                time.sleep(1.0)

                            # Decode Attempt #2 snapshot from SnapshotStore to verify checkpoint continuation + edited line!
                            with psycopg.connect(owner_dsn) as conn:
                                step2_row = conn.execute(
                                    "SELECT step_id FROM inv.checkpoint_objects WHERE run_id=%s AND attempt=2 ORDER BY step_id DESC LIMIT 1",
                                    (disc_run_id,),
                                ).fetchone()
                                res_unreleased_leases = conn.execute(
                                    "SELECT count(*) FROM inv.resource_leases WHERE run_id=%s AND released_at IS NULL",
                                    (disc_run_id,),
                                ).fetchone()[0]
                                res_unreleased_locks = conn.execute(
                                    "SELECT count(*) FROM public.workspace_edit_locks WHERE run_id=%s AND released_at IS NULL",
                                    (disc_run_id,),
                                ).fetchone()[0]
                                res_attempt_cmds = conn.execute(
                                    "SELECT count(DISTINCT command_id), count(*) FROM inv.execution_attempts WHERE run_id=%s",
                                    (disc_run_id,),
                                ).fetchone()
                            resumed_files = {}
                            if step2_row:
                                raw_snap = SnapshotStore(db_kernel, LocalObjects(snapshot_root)).restore(
                                    tenant_id, project_id, disc_run_id, 2, step2_row[0]
                                )
                                resumed_files = {
                                    k: v.decode("utf-8", errors="replace")
                                    for k, v in decode_snapshot(raw_snap, workspace_id)[1].items()
                                    if k in ("started_from.txt", "result.txt", "corrected.txt", "progress.txt")
                                }

                            # Verify RunDetail UI shows SUCCEEDED + Attempt #2 + exitCode 0 + no active lock!
                            req_page.get_by_role("button", name="Runs 실행", exact=True).click()
                            time.sleep(1.0)
                            _open_run_detail_and_wait_shards(req_page, disc_run_id)
                            expect(req_page.get_by_test_id("run-detail-status-badge")).to_contain_text("SUCCEEDED", timeout=15_000)
                            expect(req_page.get_by_test_id("resume-progress")).to_contain_text("실행 2차 · succeeded", timeout=15_000)
                            expect(req_page.get_by_test_id("run-stop-receipt")).to_contain_text("종료 코드 0", timeout=15_000)
                            expect(req_page.get_by_test_id("resume-live-checkpoint")).to_have_count(0)
                            expect(req_page.get_by_test_id("resume-edit-lock")).to_have_count(0)
                            res_final_stop_receipt = req_page.get_by_test_id("run-stop-receipt").inner_text()
                            shot_res_ok = take_shot(req_page, "09h_resume_attempt2_succeeded.png")

                            check3_ok = (
                                ckpt_count >= 2
                                and node_status_down == "offline"
                                and node_badge_down_ok
                                and leases_held_down >= 1
                                and run_state_after == "recovering"
                                and leases_after == 0
                                and node_status_after == "online"
                                and stop_cause_after == "renewal_expired"
                                and res_final_state == "succeeded"
                                and res_final_attempt == 2
                                and resumed_files.get("started_from.txt") == "200"
                                and resumed_files.get("result.txt") == "500500"
                                and resumed_files.get("corrected.txt") == "yes"
                                and res_unreleased_leases == 0
                                and res_unreleased_locks == 0
                                and res_attempt_cmds == (2, 2)
                            )
                            if not check3_ok:
                                add_finding("check3_checkpoint_disconnect_and_resume", "PRODUCT_BUG",
                                            "저장점 수집·노드 끊김·편집·2인 차이 승인·재개 완료 중 기대와 다른 결과 발생",
                                            f"ckpt={ckpt_count}, down=({node_status_down},{node_badge_down!r},{leases_held_down}), after=({node_status_after},{run_state_after},{leases_after},{stop_cause_after}), final=({res_final_state},{res_final_attempt},{resumed_files},{res_unreleased_leases},{res_unreleased_locks},{res_attempt_cmds})")
                            record_check("check3_checkpoint_disconnect_and_resume", "PASS" if check3_ok else "FAIL", {
                                "runId": disc_run_id,
                                "checkpointsPinnedBeforeDisconnect": ckpt_count,
                                "uiLabelsObserved": {
                                    "openEditorButton": open_ed_label,
                                    "resumePrepareButton": res_prep_btn_label,
                                    "resumeEnqueueButton": res_enq_btn_label,
                                },
                                "disconnected": {
                                    "confirmedAfterSeconds": disconnected_for,
                                    "containerExitCode": int(exit_code),
                                    "nodeStatus": node_status_down,
                                    "nodeInventoryBadge": node_badge_down,
                                    "nodeInventoryBadgeNotOnline": node_badge_down_ok,
                                    "runState": run_state_down,
                                    "unreleasedLeasesHeld": leases_held_down,
                                    "runDetailBadge": rundetail_badge_down,
                                    "nodesUiShot": shot_nodes_down,
                                    "runDetailUiShot": shot_run_down,
                                },
                                "recovering": {
                                    "nodeStatus": node_status_after,
                                    "runState": run_state_after,
                                    "unreleasedLeasesAfter": leases_after,
                                    "stopCause": stop_cause_after,
                                    "runDetailBadge": rundetail_badge_after,
                                    "liveCheckpointNotice": resume_ckpt_notice,
                                    "recoveringShot": shot_run_recovering,
                                },
                                "resumeApprovalAndAttempt2": {
                                    "checkoutId": res_checkout_id,
                                    "bindingId": resume_binding_id,
                                    "approvalId": resume_approval_id,
                                    "approverDiffSeen": approver_diff_texts,
                                    "preparedNoticeSnippet": res_prep_notice_text[:500],
                                    "finalState": res_final_state,
                                    "finalAttempt": res_final_attempt,
                                    "resumedSnapshotFiles": resumed_files,
                                    "finalStopReceipt": res_final_stop_receipt,
                                    "unreleasedLeases": res_unreleased_leases,
                                    "unreleasedEditLocks": res_unreleased_locks,
                                    "distinctCommandsAndAttempts": list(res_attempt_cmds) if res_attempt_cmds else None,
                                    "editorShot": shot_res_edit,
                                    "preparedShot": shot_res_prep,
                                },
                            }, shot_res_ok)
                        except Exception as exc:
                            node_down.clear()
                            add_finding("check3_checkpoint_disconnect_and_resume", "PRODUCT_BUG", "저장점 재개 검증 예외", str(exc))
                            record_check("check3_checkpoint_disconnect_and_resume", "FAIL", {"error": traceback.format_exc()[-800:]},
                                         take_shot(req_page, "09_resume_fail.png"))

                        # Check 5b (c3ee3661): Closed terminal tab in Web Desktop TerminalSessionView does NOT reopen across 5s refresh
                        try:
                            req_page.get_by_role("button", name=re.compile(r"Web Desktop")).click()
                            dock_term = req_page.get_by_test_id("desktop-dock-tile-terminal")
                            expect(dock_term).to_be_visible(timeout=15_000)
                            dock_term.click()
                            term_view = req_page.get_by_test_id("terminal-session-view-container")
                            expect(term_view).to_be_visible(timeout=15_000)
                            tabs_loc = req_page.locator("[data-testid^='session-tab-']")
                            close_loc = req_page.locator("[data-testid^='close-session-']")
                            tabs_initial = tabs_loc.count()
                            # Add tabs until at least 2 tabs are open (close buttons appear when sessions.length > 1)
                            while tabs_loc.count() < max(2, tabs_initial + 1):
                                req_page.get_by_test_id("new-session-select").select_option(f"ide:{node_id}")
                                time.sleep(0.5)
                            tabs_after_add = tabs_loc.count()
                            assert tabs_after_add >= 2, f"Expected >=2 tabs: initial={tabs_initial}, after_add={tabs_after_add}"
                            expect(close_loc.last).to_be_visible(timeout=5_000)
                            close_loc.last.click()
                            time.sleep(0.5)
                            tabs_after_close = tabs_loc.count()
                            # Wait across App.tsx's 5s periodic fetchNodes/fetchWorkspaces poll!
                            time.sleep(6.5)
                            tabs_after_poll = tabs_loc.count()
                            shot_tab_closed = take_shot(req_page, "09e_terminal_tab_stays_closed.png")
                            tab_ok = (tabs_after_close == tabs_after_add - 1 and tabs_after_poll == tabs_after_close)
                            if not tab_ok:
                                add_finding("check5b_closed_terminal_tab", "UI_BUG",
                                            "닫은 터미널 탭이 5초 갱신 뒤 다시 열림",
                                            f"initial={tabs_initial}, after_add={tabs_after_add}, after_close={tabs_after_close}, after_poll={tabs_after_poll}")
                            record_check("check5b_closed_terminal_tab_stays_closed", "PASS" if tab_ok else "FAIL", {
                                "tabsInitial": tabs_initial,
                                "tabsAfterAdd": tabs_after_add,
                                "tabsAfterClose": tabs_after_close,
                                "tabsAfter5sRefresh": tabs_after_poll,
                            }, shot_tab_closed)
                            req_page.get_by_test_id("desktop-mode-switcher").click()
                            expect(req_page.get_by_test_id("header-tab-mlops")).to_be_visible(timeout=15_000)
                        except Exception as exc:
                            try:
                                if req_page.get_by_test_id("desktop-mode-switcher").count() > 0:
                                    req_page.get_by_test_id("desktop-mode-switcher").click()
                            except Exception:
                                pass
                            add_finding("check5b_closed_terminal_tab", "UI_BUG", "닫은 터미널 탭 유지 검증 예외", str(exc))
                            record_check("check5b_closed_terminal_tab_stays_closed", "FAIL", {"error": str(exc)},
                                         take_shot(req_page, "09e_terminal_tab_fail.png"))

                        # =====================================================================
                        # STEP G: Check 4 — Unsupported Notices (Verify & Deployment) + Logout
                        # =====================================================================
                        try:
                            req_page.get_by_test_id("header-tab-mlops").click()
                            req_page.get_by_test_id("tab-verify").click()
                            node_ver_notice = req_page.get_by_test_id("node-verification-unsupported")
                            expect(node_ver_notice).to_be_visible(timeout=15_000)
                            node_ver_text = node_ver_notice.inner_text()
                            shot_ver = take_shot(req_page, "10a_unsupported_node_verify.png")

                            release_evidence = proof.releases(req_page, origin, biz_dsn, tenant_id, user_ids["approver1"])
                            record_check("card25_releases", "PASS", release_evidence, take_shot(req_page, "card25-releases.png"))
                            dep_acc_notice = req_page.get_by_test_id("deployment-acceptance-unsupported")
                            expect(dep_acc_notice).to_be_visible(timeout=15_000)
                            dep_acc_text = dep_acc_notice.inner_text()
                            shot_dep_un = take_shot(req_page, "10b_unsupported_deployment_acceptance.png")

                            record_check("check4_unsupported_notices", "PASS", {
                                "nodeVerificationNotice": node_ver_text,
                                "deploymentAcceptanceNotice": dep_acc_text,
                                "nodeVerifyShot": shot_ver,
                            }, shot_dep_un)
                        except Exception as exc:
                            add_finding("check4_unsupported_notices", "UI_BUG", "미지원 안내 표시 검증 실패", str(exc))
                            record_check("check4_unsupported_notices", "FAIL", {"error": str(exc)},
                                         take_shot(req_page, "10_unsupported_fail.png"))

                        # Logout & back-button protection
                        req_page.get_by_role("button", name="로그아웃").click()
                        expect(req_page.get_by_role("button", name="조직 계정으로 로그인")).to_be_visible(timeout=15_000)
                        req_page.go_back()
                        time.sleep(0.8)
                        still_login = req_page.get_by_role("button", name="조직 계정으로 로그인").count() > 0
                        record_check("logout_and_back_protection", "PASS" if still_login else "FAIL",
                                     {"stillOnLoginScreen": still_login}, take_shot(req_page, "11_logout_back.png"))
                    finally:
                        for ctx in contexts.values():
                            ctx.close()
                        browser.close()
        finally:
            stop_workers.set()
            worker_thread.join(timeout=15)
            renewal_worker.close()

        failed_checks = {k: v["status"] for k, v in report["checks"].items() if v["status"] != "PASS"}
        assert {"card25_storage", "card25_lineage", "card25_release_deployment", "card25_releases"} <= report["checks"].keys(), report["findings"]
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
        report["error"] = str(exc)
        raise
    finally:
        sql_teardown_flag["active"] = True
        OUT_DIR.mkdir(parents=True, exist_ok=True)
        (OUT_DIR / "journey-report.json").write_text(
            json.dumps(report, indent=2, ensure_ascii=False) + "\n", encoding="utf-8"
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
            json.dumps(report, indent=2, ensure_ascii=False) + "\n", encoding="utf-8"
        )


def test_unlabeled_image_refuses_checkpoint_run_on_screen(monkeypatch, tmp_path):
    """Verify an image WITHOUT ai.saintvision.checkpoint label refuses checkpoint jobs before start and shows the reason on screen."""
    from playwright.sync_api import expect, sync_playwright

    nolabel_image = os.environ.get("INV_PYTHON_NODE_NOLABEL_IMAGE")
    if not nolabel_image:
        if os.environ.get("INV_JOURNEY_REQUIRE_NO_SKIPS") == "1":
            pytest.fail("INV_PYTHON_NODE_NOLABEL_IMAGE is required when INV_JOURNEY_REQUIRE_NO_SKIPS=1")
        pytest.skip("INV_PYTHON_NODE_NOLABEL_IMAGE not provided")

    SHOT_DIR.mkdir(parents=True, exist_ok=True)
    report: dict = {
        "schemaVersion": "next-core-nolabel-check:2",
        "sourceSha": os.getenv("GITHUB_SHA", "local"),
        "baseFinalReleaseSha": os.getenv("BASE_FINAL_RELEASE_SHA", "72af3e4257462a98f6af2e7c55ddae05adbcefed"),
        "operationalAcceptance": False,
        "checks": {},
        "findings": [],
        "pageErrors": [],
        "workerErrors": [],
        "observationsAskedAgain": {"409": 0, "503": 0, "exhausted": 0},
        "unexpectedAlerts": [],
        "expectedAlertsObserved": [],
        "informationalAlertsObserved": [],
    }

    def take_shot(
        page,
        filename: str,
        *,
        allow_alert_testids: tuple[str, ...] = (),
        allow_alert_substrings: tuple[str, ...] = (),
    ) -> str:
        _scan_page_alerts(
            page,
            filename,
            report,
            allow_testids=allow_alert_testids,
            allow_substrings=allow_alert_substrings,
            add_finding_fn=lambda step, kind, summary, detail="": report["findings"].append(
                {"step": step, "kind": kind, "summary": summary, "detail": detail}
            ),
        )
        try:
            page.evaluate("window.scrollTo(0, 0)")
            page.screenshot(path=str(SHOT_DIR / filename), full_page=True)
            return f"screenshots/{filename}"
        except Exception as exc:
            return f"screenshot_error:{exc}"

    admin_base_dsn = os.environ["INV_TEST_ADMIN_DSN"]
    admin_info = conninfo_to_dict(admin_base_dsn)
    db_name = f"ui_nolabel_{uuid4().hex[:12]}"
    runtime_role = f"inv_nl_rt_{uuid4().hex[:10]}"
    runtime_pass = secrets.token_hex(12)
    biz_role = f"inv_nl_bz_{uuid4().hex[:10]}"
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
        node_dir = tmp_path / "node_nolabel"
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
                "expiresAt": (datetime.now(timezone.utc) + timedelta(hours=1)).isoformat(),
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
        limits_copy = tmp_path / "limits-nolabel-copy.json"
        limits_copy.write_text(json.dumps(limits_doc), encoding="utf-8")

        profile = SandboxProfile(
            "training:renewable:2",
            frozenset({nolabel_image}),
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
            python_image=nolabel_image,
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
            conn.execute("INSERT INTO public.tenants(tenant_id,slug,display_name) VALUES(%s,'nolabel-pilot','NoLabel Pilot Tenant')", (tenant_id,))
            conn.execute("INSERT INTO inv.tenants(tenant_id,name) VALUES(%s,'nolabel-pilot')", (tenant_id,))
            conn.execute(
                "INSERT INTO public.nodes(tenant_id,node_id,hostname,os_type,os_version,agent_version,status,heartbeat_sequence,version) "
                "VALUES(%s,%s,'pc3-nolabel-node','linux','24.04','0.1.0','active',0,1)",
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
        realm = tmp_path / "realm_nl"
        realm.mkdir(mode=0o700)
        jwt_fix = jwt_fixture(realm, tenant_id, issuer=issuer)

        key_file = tmp_path / "ws-nl-signer.pem"
        key_file.write_bytes(signing_key.private_bytes(Encoding.PEM, PrivateFormat.PKCS8, NoEncryption()))
        key_file.chmod(0o600)
        working_root = tmp_path / "working_nl"
        working_root.mkdir(mode=0o700)
        restore_root = tmp_path / "restores_nl"
        restore_root.mkdir(mode=0o700)
        snapshot_root = tmp_path / "snapshots_nl"
        snapshot_root.mkdir(mode=0o700)
        obj_store_cfg = json.loads(os.environ["INV_TEST_OBJECT_STORE"])

        profile_dict = asdict(profile)
        for field in ("images", "executables"):
            profile_dict[field] = sorted(profile_dict[field])
        api_config_path = tmp_path / "api_nl.json"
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
                "userUploads": False,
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
        observer_cfg_path = tmp_path / "observer_nl.json"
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

        actors = ("requester", "approver1", "approver2")
        user_ids = {actor: business_id("user") for actor in actors}
        for actor in actors:
            run_cli(
                ["tools/provision_account.py", "--tenant", tenant_id, "--user", user_ids[actor],
                 "--issuer", jwt_fix.issuer, "--sub", actor, "--account-only", "--apply",
                 "--reason", "Official CLI nolabel account bootstrap"],
                env_extra=op_env,
            )
        for actor, perm, pid in (
            ("requester", "users.manage", None),
            ("requester", "resources.manage", None),
            ("approver1", "can_approve", str(uuid4())),
            ("approver2", "can_approve", str(uuid4())),
        ):
            base = ["tools/provision_operator_grants.py", "--tenant", tenant_id, "--user-id", user_ids[actor], "--grant", perm]
            if pid:
                base.extend(["--person-id", pid])
            chk = json.loads(run_cli([*base, "--check"], env_extra=op_env).stdout)
            run_cli([*base, "--apply", "--confirm", chk["confirm"], "--reason", f"Official CLI grant {perm}"], env_extra=op_env)

        run_cli(["-m", "inv.observer_worker", "--once"], env_extra=op_env)
        lk = json.loads(run_cli(["tools/link_business_node.py", "--tenant", tenant_id, "--node", node_id], env_extra=op_env).stdout)
        run_cli(["tools/link_business_node.py", "--tenant", tenant_id, "--node", node_id, "--confirm", lk["confirmation"]], env_extra=op_env)
        ne_base = [
            "tools/provision_node_execution.py",
            "--tenant", tenant_id, "--node", node_id,
            "--ca", str(client_files["ca_file"]), "--cert", str(client_files["certificate_file"]), "--key", str(client_files["key_file"]),
        ]
        res_args = ["--cpu-id", cpu_res_id, "--cpu", "1000", "--memory-id", mem_res_id, "--memory", str(1024 ** 3)]
        rc = json.loads(run_cli([*ne_base, *res_args, "--check"], env_extra=op_env).stdout)
        run_cli([*ne_base, *res_args, "--apply", "--confirm", rc["confirm"], "--reason", "Official CLI resources"], env_extra=op_env)
        lc = json.loads(run_cli([*ne_base, "--limits", str(limits_copy), "--check"], env_extra=op_env).stdout)
        run_cli([*ne_base, "--limits", str(limits_copy), "--apply", "--confirm", lc["confirm"], "--reason", "Official CLI limits"], env_extra=op_env)

        monkeypatch.setenv("INV_API_CONFIG", str(api_config_path))
        monkeypatch.setenv("INV_RUNTIME_DSN", runtime_dsn)
        monkeypatch.setenv("INV_RECOVERY_EPOCH", epoch_id)
        monkeypatch.setenv("INV_BUSINESS_DSN", biz_dsn)

        app = create_app()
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
                    report["workerErrors"].append(f"delivery:{type(exc).__name__}:{exc}")
                try:
                    for fut in renewal_worker.sweep(tenant_id):
                        try:
                            fut.result(timeout=3)
                        except Exception as exc:
                            report["workerErrors"].append(f"renewal:{type(exc).__name__}:{exc}")
                except Exception as exc:
                    report["workerErrors"].append(f"renewal_sweep:{type(exc).__name__}:{exc}")
                if time.monotonic() - last_obs >= 4.0:
                    try:
                        poll_resources(observer, node_principal, report)
                    except Exception as exc:
                        report["workerErrors"].append(f"obs:{type(exc).__name__}:{exc}")
                    last_obs = time.monotonic()
                stop_workers.wait(0.25)

        worker_thread = Thread(target=run_workers, daemon=True)
        worker_thread.start()

        try:
            with served_prod_app(app, port), multi_actor_synthetic_idp(jwt_fix, origin) as idp_for:
                with sync_playwright() as p:
                    browser = p.chromium.launch(headless=True)
                    contexts, pages = {}, {}
                    for actor in actors:
                        ctx = browser.new_context(viewport={"width": 1520, "height": 980})
                        page = ctx.new_page()
                        page.set_default_timeout(25_000)
                        page.on("pageerror", lambda err, a=actor: report["pageErrors"].append({"actor": a, "error": str(err)}))
                        contexts[actor], pages[actor] = ctx, page

                    def login_actor(actor: str, page):
                        cfg = idp_for(actor)
                        page.add_init_script(f"window.__SAINTVISION_CONFIG__ = {json.dumps(cfg)};")
                        page.goto(origin + "/", wait_until="domcontentloaded")
                        page.get_by_role("button", name="조직 계정으로 로그인").click()
                        expect(page.get_by_role("button", name="로그아웃")).to_be_visible(timeout=20_000)

                    try:
                        for actor in actors:
                            login_actor(actor, pages[actor])
                        req_page, app1_page, app2_page = pages["requester"], pages["approver1"], pages["approver2"]

                        # Create project, members, grants, node assignment, workspace via official CLIs
                        req_page.get_by_role("button", name="+ 새 프로젝트").click()
                        modal = req_page.locator("[role='dialog'], form").last
                        inputs = modal.locator("input[type='text'], input:not([type])")
                        inputs.nth(0).fill("nolabel-proj-01")
                        inputs.nth(1).fill("표시 없는 이미지 검증 프로젝트")
                        with req_page.expect_response(lambda r: r.url.endswith("/v1/projects") and r.request.method == "POST") as cp:
                            req_page.get_by_role("button", name="프로젝트 생성", exact=True).click()
                        assert cp.value.status == 201, cp.value.text()
                        project_id = cp.value.json()["projectId"]

                        for actor, role_code in (("approver1", "approver"), ("approver2", "approver")):
                            r = httpx.put(
                                f"{origin}/v1/projects/{project_id}/members/{user_ids[actor]}",
                                json={"roleCode": role_code},
                                headers={"Authorization": "Bearer " + jwt_fix.token("requester"), "Idempotency-Key": uuid4().hex},
                                timeout=15,
                            )
                            assert r.status_code == 200, r.text
                        for actor, grant in (("requester", "request"), ("approver1", "approve"), ("approver2", "approve")):
                            run_cli(
                                ["tools/provision_account.py", "--tenant", tenant_id, "--project", project_id,
                                 "--user", user_ids[actor], "--issuer", jwt_fix.issuer, "--sub", actor,
                                 "--grant", grant, "--apply", "--reason", f"Official CLI grant {grant}"],
                                env_extra=op_env,
                            )
                        pe_base = [
                            "tools/provision_project_execution.py",
                            "--tenant", tenant_id, "--project", project_id,
                            "--assign-node", node_id,
                            "--quota-bytes", str(128 * 1024 * 1024),
                            "--cpu-millis", "1000", "--memory-bytes", str(512 * 1024 * 1024),
                        ]
                        pe_chk = json.loads(run_cli([*pe_base, "--check"], env_extra=op_env, allowed_codes=(0, 1)).stdout)
                        run_cli([*pe_base, "--apply", "--confirm", pe_chk["confirm"], "--reason", "Official CLI assign"], env_extra=op_env)
                        for actor in ("approver1", "approver2"):
                            login_actor(actor, pages[actor])

                        req_page.get_by_role("button", name="Workspaces (S03)", exact=True).click()
                        time.sleep(0.8)
                        ws_btn = req_page.get_by_role("button", name="+ 새 Workspace 생성하기")
                        if ws_btn.count() == 0:
                            ws_btn = req_page.get_by_role("button", name="+ 새 Workspace 생성")
                        ws_btn.first.click()
                        req_page.locator("[role='dialog'], form").last.locator("input").first.fill("work-nolabel-01")
                        with req_page.expect_response(lambda r: r.url.endswith("/workspaces") and r.request.method == "POST") as ws_r:
                            req_page.get_by_role("button", name="Workspace 생성", exact=True).click()
                        assert ws_r.value.status == 201, ws_r.value.text()
                        workspace_id = ws_r.value.json()["workspaceId"]
                        expect(req_page.get_by_text("상태: 준비 완료(ready)")).to_be_visible(timeout=15_000)

                        def prepare_and_enqueue(extra_files, main_file, main_code, objective):
                            req_page.get_by_role("button", name="Workspaces (S03)", exact=True).click()
                            time.sleep(0.3)
                            req_page.get_by_role("button", name="🚀 개발 Studio (통합)", exact=True).click()
                            time.sleep(0.3)
                            ws_pick = req_page.get_by_role("button", name="워크스페이스 work-nolabel-01 선택")
                            if ws_pick.count() == 0:
                                req_page.get_by_test_id("studio-stepper-step-1").first.click()
                                time.sleep(0.3)
                            with req_page.expect_response(lambda r: "/start-readiness" in r.url) as sr:
                                ws_pick.click()
                            assert sr.value.status == 200 and sr.value.json()["canPrepare"] is True, sr.value.text()
                            req_page.get_by_role("button", name="다음: 자원 배치 & 노드 검토 →").click()
                            req_page.get_by_test_id("studio-cpu-size").select_option("0.5")
                            req_page.get_by_test_id("studio-memory-size").select_option("0.125")
                            req_page.get_by_role("button", name="다음: 코드 편집 & 실행 설정 →").click()
                            while req_page.get_by_test_id("studio-remove-file").count() > 0:
                                req_page.get_by_test_id("studio-remove-file").first.click()
                            for ex_p, ex_c in extra_files:
                                req_page.get_by_test_id("studio-new-file-path").fill(ex_p)
                                req_page.get_by_role("button", name="파일 만들기", exact=True).click()
                                req_page.locator("textarea").first.fill(ex_c)
                            req_page.get_by_test_id("studio-new-file-path").fill(main_file)
                            req_page.get_by_role("button", name="파일 만들기", exact=True).click()
                            req_page.locator("textarea").first.fill(main_code)
                            req_page.get_by_test_id("studio-run-objective-input").fill(objective)
                            with req_page.expect_response(lambda r: r.url.endswith("/start/prepare")) as pr:
                                req_page.get_by_role("button", name="⚡ 실행 준비 요청 (Create + Prepare)").click()
                            assert pr.value.status == 201, pr.value.text()
                            pj = pr.value.json()
                            rid = extract_run_id(pr.value, pj)
                            aid = pj["approval"]["approvalId"]
                            for idx, ap_p in enumerate((app1_page, app2_page), 1):
                                ap_p.get_by_role("button", name="승인 센터", exact=True).click()
                                time.sleep(0.6)
                                rf = ap_p.get_by_role("button", name="🔄 새로고침")
                                if rf.count() > 0:
                                    rf.first.click()
                                    time.sleep(0.6)
                                ap_p.get_by_test_id(f"approval-item-{aid}").first.click()
                                b = (
                                    ap_p.get_by_role("button", name="2차 최종 승인 확정", exact=True)
                                    if idx == 2 and ap_p.get_by_role("button", name="2차 최종 승인 확정", exact=True).count() > 0
                                    else ap_p.get_by_role("button", name="승인 확정", exact=True)
                                )
                                with ap_p.expect_response(lambda r: r.url.endswith("/decision")) as dr:
                                    b.click()
                                assert dr.value.status == 200, dr.value.text()
                            req_page.get_by_role("button", name="승인 상태 다시 확인", exact=True).click()
                            expect(req_page.get_by_test_id("studio-start-approval-status")).to_contain_text("approved", timeout=15_000)
                            with req_page.expect_response(lambda r: r.url.endswith("/start/enqueue")) as eq:
                                req_page.get_by_role("button", name="승인된 작업 시작 접수", exact=True).click()
                            assert eq.value.status == 202, eq.value.text()
                            return rid

                        # Scenario A: Unlabeled image + checkpoint-participating job MUST NOT start and MUST show refusal reason!
                        nl_run_id = prepare_and_enqueue(
                            [("inv-checkpoint-v1.enabled", "1")],
                            "main.py",
                            CHECKPOINT_PROGRAM.replace("여기에-작업공간-번호", workspace_id),
                            "저장점 표시 없는 이미지 거부 검증",
                        )
                        dl = time.monotonic() + 30.0
                        nl_state = "scheduled"
                        while time.monotonic() < dl:
                            with psycopg.connect(owner_dsn) as conn:
                                nl_state = conn.execute("SELECT state FROM inv.runs WHERE run_id=%s", (nl_run_id,)).fetchone()[0]
                            if nl_state in ("cancelled", "failed", "succeeded"):
                                break
                            time.sleep(0.5)

                        with psycopg.connect(owner_dsn) as conn:
                            nl_receipts_immediate = conn.execute(
                                "SELECT count(*) FROM inv.node_stop_receipts r JOIN inv.execution_attempts a USING(tenant_id,command_id) WHERE a.run_id=%s",
                                (nl_run_id,),
                            ).fetchone()[0]
                            nl_leases_immediate = conn.execute(
                                "SELECT count(*) FROM inv.resource_leases WHERE run_id=%s AND released_at IS NULL",
                                (nl_run_id,),
                            ).fetchone()[0]

                        # Wait up to 15s for DeliveryWorker follow-up cancel tick (dispatch.py:437) to see if tombstone/leases settle!
                        cancel_wait_start = time.monotonic()
                        cancel_dl = cancel_wait_start + 15.0
                        nl_leases = nl_leases_immediate
                        nl_receipts = nl_receipts_immediate
                        nl_delivery_phase = None
                        nl_delivery_op = None
                        while time.monotonic() < cancel_dl:
                            with psycopg.connect(owner_dsn) as conn:
                                nl_leases = conn.execute(
                                    "SELECT count(*) FROM inv.resource_leases WHERE run_id=%s AND released_at IS NULL",
                                    (nl_run_id,),
                                ).fetchone()[0]
                                nl_receipts = conn.execute(
                                    "SELECT count(*) FROM inv.node_stop_receipts r JOIN inv.execution_attempts a USING(tenant_id,command_id) WHERE a.run_id=%s",
                                    (nl_run_id,),
                                ).fetchone()[0]
                                drow = conn.execute(
                                    "SELECT phase, operation FROM inv.execution_deliveries WHERE run_id=%s ORDER BY created_at DESC LIMIT 1",
                                    (nl_run_id,),
                                ).fetchone()
                                if drow:
                                    nl_delivery_phase, nl_delivery_op = drow[0], drow[1]
                            if nl_leases == 0 and nl_delivery_phase == "stopped":
                                break
                            time.sleep(0.5)
                        cancel_wait_sec = round(time.monotonic() - cancel_wait_start, 2)

                        with psycopg.connect(owner_dsn) as conn:
                            nl_ckpts = conn.execute(
                                "SELECT count(*) FROM inv.checkpoints WHERE run_id=%s", (nl_run_id,)
                            ).fetchone()[0]
                            nl_ev_rows = conn.execute(
                                "SELECT envelope->>'action', decision FROM inv.evidence WHERE run_id=%s ORDER BY created_at DESC",
                                (nl_run_id,),
                            ).fetchall()
                            nl_sess = conn.execute(
                                "SELECT node_state, acked_sequence, stop_cause, ended_reason FROM inv.execution_sessions WHERE run_id=%s",
                                (nl_run_id,),
                            ).fetchall()
                            nl_receipt_details = conn.execute(
                                "SELECT r.envelope->>'processStarted', r.envelope->>'stopped', r.envelope->>'reason', r.envelope->>'exitCode' "
                                "FROM inv.node_stop_receipts r JOIN inv.execution_attempts a USING(tenant_id,command_id) WHERE a.run_id=%s",
                                (nl_run_id,),
                            ).fetchall()

                        req_page.get_by_role("button", name="🔄 상태 새로고침").click()
                        time.sleep(1.0)
                        nl_studio_badge = req_page.get_by_test_id("studio-execution-status-badge").inner_text()
                        nl_studio_text = req_page.locator("main").inner_text()[:1200]
                        shot_nl_studio = take_shot(req_page, "12a_nolabel_studio.png")

                        req_page.get_by_role("button", name="Runs 실행", exact=True).click()
                        time.sleep(0.8)
                        _open_run_detail_and_wait_shards(req_page, nl_run_id)
                        expect(req_page.get_by_test_id("run-detail-status-badge")).to_contain_text("CANCELLED", timeout=15_000)
                        try:
                            expect(req_page.get_by_test_id("run-not-started-reason")).to_be_visible(timeout=15_000)
                        except Exception:
                            pass
                        nl_rd_text = req_page.locator("main").inner_text()[:1200]
                        shot_nl_rd = take_shot(
                            req_page,
                            "12b_nolabel_rundetail.png",
                            allow_alert_testids=("run-not-started-reason", "resume-unavailable"),
                        )

                        req_page.get_by_role("button", name="🔍 불변 증거 열람").click()
                        shown(req_page.locator("main"), "before-execution.checkpoint-unsupported")
                        nl_ev_text = req_page.locator("main").inner_text()[:1500]
                        shot_nl_ev = take_shot(req_page, "12c_nolabel_evidence.png")

                        has_refusal_reason_in_rd = (
                            "작업 이미지가 저장점을 지원하지 않아 작업을 시작하지 않았습니다" in nl_rd_text
                        )
                        has_refusal_reason_in_ev = (
                            "작업 이미지가 저장점을 지원하지 않아 작업을 시작하지 않았습니다" in nl_ev_text
                            and "before-execution.checkpoint-unsupported" in nl_ev_text
                        )
                        has_refusal_reason_in_ui = has_refusal_reason_in_rd and has_refusal_reason_in_ev
                        process_never_started = all(r[0] in ("false", False) for r in nl_receipt_details)
                        nl_ok = (
                            nl_state == "cancelled"
                            and process_never_started
                            and nl_leases == 0
                            and nl_ckpts == 0
                            and any(r[0] == "before-execution.checkpoint-unsupported" for r in nl_ev_rows)
                            and all((s[1] or 0) == 0 for s in nl_sess)
                            and has_refusal_reason_in_ui
                        )
                        if not nl_ok:
                            report["findings"].append({
                                "step": "unlabeled_image_checkpoint_refusal",
                                "kind": "PRODUCT_BUG",
                                "summary": "저장점 표시가 없는 이미지에서 거부·미시작 또는 화면 사유 표시가 기대와 다름",
                                "detail": f"state={nl_state}, receipts_imm={nl_receipts_immediate}, receipts_after={nl_receipts}, receipt_details={nl_receipt_details}, leases_imm={nl_leases_immediate}, leases_after={nl_leases}, delivery=({nl_delivery_phase},{nl_delivery_op}), wait={cancel_wait_sec}s, ckpts={nl_ckpts}, ev={nl_ev_rows}, sess={nl_sess}, ui_reason={has_refusal_reason_in_ui}",
                            })
                        report["checks"]["unlabeled_image_checkpoint_refusal"] = {
                            "status": "PASS" if nl_ok else "FAIL",
                            "runId": nl_run_id,
                            "dbState": nl_state,
                            "nodeStopReceiptsImmediate": nl_receipts_immediate,
                            "nodeStopReceiptsAfterCancelTick": nl_receipts,
                            "nodeStopReceiptDetails": [list(r) for r in nl_receipt_details],
                            "unreleasedLeasesImmediate": nl_leases_immediate,
                            "unreleasedLeasesAfterCancelTick": nl_leases,
                            "deliveryPhaseAfterCancelTick": nl_delivery_phase,
                            "deliveryOpAfterCancelTick": nl_delivery_op,
                            "cancelTickWaitSeconds": cancel_wait_sec,
                            "checkpoints": nl_ckpts,
                            "evidenceRows": [list(r) for r in nl_ev_rows],
                            "sessions": [list(r) for r in nl_sess],
                            "studioBadge": nl_studio_badge,
                            "studioSnippet": nl_studio_text[:500],
                            "hasRefusalReasonInUi": has_refusal_reason_in_ui,
                            "runDetailSnippet": nl_rd_text[:500],
                            "evidenceSnippet": nl_ev_text[:600],
                            "studioShot": shot_nl_studio,
                            "runDetailShot": shot_nl_rd,
                            "evidenceShot": shot_nl_ev,
                        }

                        # Scenario B: Non-checkpoint failing run -> FAILED, exitCode 3, resume-unavailable notice!
                        fail_run_id = prepare_and_enqueue(
                            [],
                            "fail_demo.py",
                            "raise SystemExit(3)\n",
                            "저장점 없는 실패 실행 재개 불가 표시 검증",
                        )
                        dl2 = time.monotonic() + 30.0
                        f_state = "scheduled"
                        while time.monotonic() < dl2:
                            with psycopg.connect(owner_dsn) as conn:
                                f_state = conn.execute("SELECT state FROM inv.runs WHERE run_id=%s", (fail_run_id,)).fetchone()[0]
                            if f_state in ("failed", "cancelled", "succeeded"):
                                break
                            time.sleep(0.5)
                        req_page.get_by_role("button", name="Runs 실행", exact=True).click()
                        time.sleep(0.8)
                        _open_run_detail_and_wait_shards(req_page, fail_run_id)
                        expect(req_page.get_by_test_id("run-detail-status-badge")).to_contain_text("FAILED", timeout=15_000)
                        expect(req_page.get_by_test_id("run-stop-receipt")).to_contain_text("종료 코드 3", timeout=15_000)
                        expect(req_page.get_by_test_id("resume-unavailable")).to_contain_text("실패로 끝난 실행이라 이어서 실행할 수 없습니다", timeout=15_000)
                        f_unavail_text = req_page.get_by_test_id("resume-unavailable").inner_text()
                        f_prep_cnt = req_page.get_by_test_id("resume-prepare").count()
                        shot_fail_unavail = take_shot(
                            req_page,
                            "12d_failed_no_resume_reason.png",
                            allow_alert_testids=("resume-unavailable",),
                        )
                        fail_ok = (f_state == "failed" and f_prep_cnt == 0 and bool(f_unavail_text))
                        report["checks"]["failed_run_resume_unavailable_notice"] = {
                            "status": "PASS" if fail_ok else "FAIL",
                            "runId": fail_run_id,
                            "dbState": f_state,
                            "resumeUnavailableNotice": f_unavail_text,
                            "resumePrepareCount": f_prep_cnt,
                            "screenshot": shot_fail_unavail,
                        }
                    finally:
                        for ctx in contexts.values():
                            ctx.close()
                        browser.close()
        finally:
            stop_workers.set()
            worker_thread.join(timeout=15)
            renewal_worker.close()

        failed = {k: v["status"] for k, v in report["checks"].items() if v["status"] != "PASS"}
        report["status"] = (
            "PASS"
            if (
                not failed
                and not report["findings"]
                and not report["pageErrors"]
                and not report["workerErrors"]
                and not report["unexpectedAlerts"]
            )
            else "FAIL"
        )
        assert not report["pageErrors"], report["pageErrors"]
        assert not report["workerErrors"], report["workerErrors"]
        assert not report["unexpectedAlerts"], report["unexpectedAlerts"]
        assert not failed and not report["findings"], f"failed={failed}, findings={report['findings']}"
    finally:
        OUT_DIR.mkdir(parents=True, exist_ok=True)
        (OUT_DIR / "nolabel-report.json").write_text(
            json.dumps(report, indent=2, ensure_ascii=False) + "\n", encoding="utf-8"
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
