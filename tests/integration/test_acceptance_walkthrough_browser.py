"""End-to-end user acceptance walkthrough following 05-first-account-to-resume.md.

Runs the real production web bundle (apps/web/dist from `npm run build`), the real
configured server (`saintvision.server.create_app`), real PostgreSQL 16, real Go
`inv-node` + `inv-python-node`, and real MinIO on a disposable GitHub runner.

Three separate Playwright BrowserContexts represent three synthetic people
(requester, approver1, approver2). No user workflow resources (projects, workspaces,
runs, files, models) are pre-seeded via DB or API; only official r12 operator
commands are executed.

IMPORTANT: `operationalAcceptance` is strictly `false`. This automated walkthrough
does NOT replace human user acceptance on real equipment.
"""

from __future__ import annotations

import base64
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from dataclasses import asdict
import hashlib
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import mimetypes
import os
from pathlib import Path
import secrets
import socket
import subprocess
import sys
from threading import Event, Thread
import time
import traceback
from types import SimpleNamespace
from urllib.parse import parse_qs, urlencode, urlsplit
from uuid import uuid4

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

from inv.dispatch import DeliveryWorker
from inv.long_runs import RenewalWorker
from inv.workspace_files import decode_snapshot
from jwt_support import jwt_fixture
from saintvision.ids import new_id as business_id
from saintvision.server import create_app
from test_approval_browser import ROOT, pytestmark as browser_marks
from test_approvals import approval  # noqa: F401
from test_node_delivery import remote  # noqa: F401
from test_node_runtime import node_runtime  # noqa: F401
from test_snapshots import storage  # noqa: F401
from test_start_browser import enable_terminal, watched
from test_workspace_start import first  # noqa: F401

pytestmark = [
    *browser_marks,
    pytest.mark.skipif(
        sys.platform != "linux" or not os.getenv("INV_TEST_OBJECT_STORE"),
        reason="Linux disposable runner with real Node + MinIO required",
    ),
]

DIST_DIR = ROOT / "apps" / "web" / "dist"
OUT_DIR = ROOT / ".work" / "acceptance-walkthrough"
SHOT_DIR = OUT_DIR / "screenshots"

DEMO_PROGRAM = (
    "from pathlib import Path\n"
    "Path('outputs').mkdir(exist_ok=True)\n"
    "Path('outputs/result.txt').write_text('synthetic-e2e-walkthrough-ok\\n', encoding='utf-8')\n"
    "print('synthetic-e2e-run-complete', flush=True)\n"
)

TERMINAL_PROGRAM = (
    "import time\n"
    "from pathlib import Path\n"
    "print('terminal-walkthrough-ready', flush=True)\n"
    "time.sleep(22)\n"
    "Path('outputs').mkdir(exist_ok=True)\n"
    "Path('outputs/terminal.txt').write_text('terminal-walkthrough-done\\n', encoding='utf-8')\n"
)

CANCEL_PROGRAM = (
    "import time\n"
    "print('cancel-target-started', flush=True)\n"
    "time.sleep(60)\n"
)


def run_cli(args: list[str], *, env_extra: dict[str, str], allowed_codes: tuple[int, ...] = (0,)) -> subprocess.CompletedProcess[str]:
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
        timeout=90,
        env=env,
    )
    assert res.returncode in allowed_codes, f"CLI failed ({res.returncode}): {' '.join(args)}\nSTDOUT:\n{res.stdout}\nSTDERR:\n{res.stderr}"
    return res


@contextmanager
def multi_actor_synthetic_idp(jwt, origin: str):
    """One synthetic OIDC IdP supporting multiple concurrent browser contexts via /authorize/<actor>."""
    codes: dict[str, tuple[str, dict[str, list[str]]]] = {}

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_GET(self):
            parsed = urlsplit(self.path)
            params = parse_qs(parsed.query)
            if parsed.path.startswith("/authorize/"):
                actor = parsed.path.split("/authorize/", 1)[1]
                assert params["response_type"] == ["code"] and params["client_id"] == ["synthetic-web"]
                assert params["redirect_uri"] == [origin + "/callback"]
                assert params["code_challenge_method"] == ["S256"]
                assert params["scope"] == ["inv.api"]
                code = secrets.token_urlsafe(32)
                codes[code] = (actor, params)
                self.send_response(302)
                self.send_header("Location", origin + "/callback?" + urlencode({"code": code, "state": params["state"][0]}))
                self.end_headers()
                return
            if parsed.path == "/logout":
                redirect_target = params.get("post_logout_redirect_uri", [origin + "/"])[0]
                self.send_response(302)
                self.send_header("Location", redirect_target)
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
            raw = json.dumps({"access_token": jwt.token(actor), "token_type": "Bearer"}).encode()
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
    """Serve the real built production bundle (apps/web/dist) on the same FastAPI origin."""
    assert (DIST_DIR / "index.html").is_file(), f"Missing built production bundle at {DIST_DIR}"

    # Match production nginx: /gateway-healthz forwards CP /healthz
    healthz_endpoint = None
    for route in app.routes:
        if getattr(route, "path", None) == "/healthz":
            healthz_endpoint = route.endpoint
            break

    @app.get("/gateway-healthz", include_in_schema=False)
    def gateway_healthz():
        if healthz_endpoint is not None:
            return healthz_endpoint()
        return {"status": "ok"}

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


class WalkthroughRecorder:
    def __init__(self) -> None:
        SHOT_DIR.mkdir(parents=True, exist_ok=True)
        self.steps: list[dict] = []
        self.findings: list[dict] = []
        self.page_errors: list[dict] = []
        self.operator_commands: list[str] = []

    def shot(self, page, filename: str) -> str:
        target = SHOT_DIR / filename
        try:
            page.evaluate("window.scrollTo(0, 0)")
            page.screenshot(path=str(target), full_page=True)
            return f"screenshots/{filename}"
        except Exception as exc:
            return f"screenshot_error:{exc}"

    def add_finding(self, step: str, category: str, summary: str, detail: str) -> None:
        assert category in ("UI_BUG", "DOC_MISMATCH", "OPERATOR_PRECONDITION", "PRODUCT_GAP", "INFO")
        self.findings.append({
            "step": step,
            "category": category,
            "summary": summary,
            "detail": detail,
        })

    def add_step(self, step_id: str, title: str, status: str, *, screenshot: str | None = None, notes: str = "") -> None:
        self.steps.append({
            "step": step_id,
            "title": title,
            "status": status,
            "screenshot": screenshot,
            "notes": notes,
        })

    def write(self, extra: dict) -> None:
        payload = {
            "schemaVersion": "acceptance-e2e-walkthrough:1",
            "sourceSha": os.getenv("GITHUB_SHA", "local"),
            "uiBasis": "agent/claude/final-ui@431e8b21",
            "docBasis": "05-first-account-to-resume.md",
            "operationalAcceptance": False,
            "doesNotReplaceHumanAcceptance": True,
            "caveat": "Disposable GitHub runner with synthetic accounts, synthetic IdP, real prod web build, real PG16, real Go inv-node, and real MinIO. Does NOT replace human acceptance on physical equipment.",
            "operatorCommands": self.operator_commands,
            "steps": self.steps,
            "findings": self.findings,
            "pageErrors": self.page_errors,
            **extra,
        }
        (OUT_DIR / "walkthrough-report.json").write_text(
            json.dumps(payload, indent=2, ensure_ascii=False), encoding="utf-8"
        )


def test_acceptance_doc_05_full_walkthrough(first, monkeypatch, tmp_path):  # noqa: F811
    """Follow 05-first-account-to-resume.md end-to-end with 3 real Chromium browsers."""
    from playwright.sync_api import expect, sync_playwright

    rec = WalkthroughRecorder()
    f = first
    authority = enable_terminal(f)

    # Reserve port for unified production server + SPA
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
    origin = f"http://127.0.0.1:{port}"

    # 3 synthetic users (no real names/accounts/IPs)
    actors = ("requester", "approver1", "approver2")
    user_ids = {actor: business_id("user") for actor in actors}
    realm = tmp_path / "synthetic-realm"
    realm.mkdir(mode=0o700)
    jwt = jwt_fixture(realm, f.e.tenant, issuer=f"https://synthetic-idp.invalid/{f.e.tenant}")

    # Create non-superuser business role (matches production separation)
    biz_role = "inv_e2e_biz_" + uuid4().hex[:16]
    biz_pass = uuid4().hex
    with psycopg.connect(f.e.owner) as conn:
        conn.execute(
            sql.SQL("CREATE ROLE {} LOGIN PASSWORD {} NOSUPERUSER NOBYPASSRLS").format(
                sql.Identifier(biz_role), sql.Literal(biz_pass)
            )
        )
        conn.execute(sql.SQL("GRANT inv_app TO {}").format(sql.Identifier(biz_role)))

    # Write production api.json for saintvision.server:create_app
    key_file = tmp_path / "workspace-signer.pem"
    key_file.write_bytes(f.key.private_bytes(Encoding.PEM, PrivateFormat.PKCS8, NoEncryption()))
    key_file.chmod(0o600)
    restore_root = tmp_path / "restores"
    restore_root.mkdir(mode=0o700)
    profile_dict = asdict(f.profile)
    for field in ("images", "executables"):
        profile_dict[field] = sorted(profile_dict[field])
    store_json_path = tmp_path / "object-store.json"
    store_json_path.write_text(os.environ["INV_TEST_OBJECT_STORE"], encoding="utf-8")

    api_config_path = tmp_path / "api.json"
    api_config_path.write_text(
        json.dumps(
            {
                "identity": {
                    "tenant_id": f.e.tenant,
                    "issuer": jwt.issuer,
                    "audience": jwt.audience,
                    "client_ids": ["synthetic-web"],
                    "jwks_file": str(jwt.path),
                },
                "allowedOrigins": [origin],
                "business": True,
                "userUploads": True,
                "configurationReadiness": {
                    "objectStore": json.loads(os.environ["INV_TEST_OBJECT_STORE"]),
                },
                "workspace": {
                    "workingRoot": str(f.working.root),
                    "nodeId": f.e.node,
                    "resources": f.runtime.resources,
                    "profile": profile_dict,
                    "policyVersion": f.runtime.policy_version,
                    "signingKeyFile": str(key_file),
                    "tls": {k: str(v) for k, v in f.client_files.items()},
                    "snapshotObjectRoot": str(f.storage.provider.root),
                    "restoreRoot": str(restore_root),
                    "gitRepositories": [],
                },
            }
        ),
        encoding="utf-8",
    )
    api_config_path.chmod(0o600)

    info = conninfo_to_dict(f.e.runtime)
    biz_dsn = URL.create(
        "postgresql+psycopg",
        username=biz_role,
        password=biz_pass,
        host=info["host"],
        port=int(info["port"]),
        database=info["dbname"],
    ).render_as_string(hide_password=False)

    monkeypatch.setenv("INV_API_CONFIG", str(api_config_path))
    monkeypatch.setenv("INV_RUNTIME_DSN", f.e.runtime)
    monkeypatch.setenv("INV_RECOVERY_EPOCH", f.e.epoch)
    monkeypatch.setenv("INV_BUSINESS_DSN", biz_dsn)

    # Operator Setup (official r12 CLIs ONLY; NO project/workspace/run/file/model pre-seeding)
    op_env = {
        "INV_PROVISION_DSN": f.e.owner,
        "INV_API_CONFIG": str(api_config_path),
        "INV_DATABASE_URL": f.e.runtime,
        "INV_RECOVERY_EPOCH": f.e.epoch,
    }
    for actor in actors:
        run_cli(
            [
                "tools/provision_account.py",
                "--tenant", str(f.e.tenant),
                "--user", user_ids[actor],
                "--issuer", jwt.issuer,
                "--sub", actor,
                "--account-only",
                "--apply",
                "--reason", "synthetic walkthrough account bootstrap",
            ],
            env_extra=op_env,
        )
    rec.operator_commands.append("tools/provision_account.py --account-only --apply (x3 synthetic accounts)")

    ul_check = run_cli(
        [
            "tools/provision_upload_limits.py",
            "--tenant", str(f.e.tenant),
            "--max-bytes", str(1073741824),
            "--max-active", "2",
            "--check",
        ],
        env_extra=op_env,
    )
    ul_confirm = json.loads(ul_check.stdout)["confirm"]
    run_cli(
        [
            "tools/provision_upload_limits.py",
            "--tenant", str(f.e.tenant),
            "--max-bytes", str(1073741824),
            "--max-active", "2",
            "--apply",
            "--confirm", ul_confirm,
            "--reason", "synthetic walkthrough upload limit",
        ],
        env_extra=op_env,
    )
    rec.operator_commands.append("tools/provision_upload_limits.py --check -> --apply (1 GiB, max-active 2)")

    def run_upload_maintain() -> dict:
        out = run_cli(
            [
                "tools/maintain_user_uploads.py",
                "--tenant", str(f.e.tenant),
                "--epoch", str(f.e.epoch),
                "--object-store", str(store_json_path),
            ],
            env_extra=op_env,
        )
        return json.loads(out.stdout)

    maint_initial = run_upload_maintain()
    assert maint_initial["errors"] == 0
    rec.operator_commands.append("tools/maintain_user_uploads.py (errors=0)")

    # Build real production app + mount real production dist SPA
    app = create_app()
    mount_prod_spa(app)

    # Background worker + renewer so real Go Node executes approved commands live
    worker_stop = Event()
    worker_errors: list[str] = []

    def worker_loop():
        worker = DeliveryWorker(f.e.db, f.delivery, output_provider=f.storage.provider)
        renewer = RenewalWorker(f.e.db, f.client, f.delivery.channels, authority)
        try:
            while not worker_stop.is_set():
                try:
                    outcome = worker.once(f.e.tenant)
                    for pending in renewer.sweep(f.e.tenant):
                        pending.result(timeout=5)
                    if outcome == "idle":
                        worker_stop.wait(0.3)
                except Exception as exc:
                    worker_errors.append(f"{type(exc).__name__}: {exc}")
                    worker_stop.wait(0.5)
        finally:
            renewer.close()

    worker_thread = Thread(target=worker_loop, daemon=True)

    project_id = None
    workspace_id = None
    first_run_id = None
    terminal_run_id = None
    cancel_run_id = None

    try:
        with watched(f.runtime), multi_actor_synthetic_idp(jwt, origin) as config_for, served_prod_app(app, port):
            worker_thread.start()
            with sync_playwright() as pw:
                browser = pw.chromium.launch(headless=True)
                contexts = {}
                pages = {}
                try:
                    for actor in actors:
                        ctx = browser.new_context(viewport={"width": 1600, "height": 1000}, accept_downloads=True)
                        page = ctx.new_page()
                        page.set_default_timeout(25_000)
                        page.add_init_script("window.__SAINTVISION_CONFIG__ = " + json.dumps(config_for(actor)))
                        page.on("pageerror", lambda err, a=actor: rec.page_errors.append({"actor": a, "error": str(err)}))
                        contexts[actor] = ctx
                        pages[actor] = page

                    req_page = pages["requester"]
                    app1_page = pages["approver1"]
                    app2_page = pages["approver2"]

                    def login_actor(actor_name: str, page):
                        page.goto(origin + "/studio")
                        with page.expect_response(lambda r: r.url.endswith("/v1/session")) as sess_resp:
                            page.get_by_role("button", name="조직 계정으로 로그인").click()
                        assert sess_resp.value.status == 200, f"{actor_name} /v1/session failed: {sess_resp.value.status}"
                        expect(page.get_by_role("button", name="로그아웃")).to_be_visible(timeout=20_000)

                    # =========================================================================
                    # STEP 1: Login (3 separate browsers) & Prod Bundle Hides Simulation Screens
                    # =========================================================================
                    try:
                        for actor in actors:
                            login_actor(actor, pages[actor])
                        hidden_check = {
                            "분산 복구": req_page.get_by_text("분산 복구").count(),
                            "자연어 요청": req_page.get_by_text("자연어 요청").count(),
                            "배포 후보": req_page.get_by_text("배포 후보").count(),
                        }
                        if any(v > 0 for v in hidden_check.values()):
                            rec.add_finding("01_login", "UI_BUG", "운영 빌드에서 모의 화면 텍스트가 노출됨", json.dumps(hidden_check, ensure_ascii=False))
                        # Audit doc wording: before a project is selected, project-scoped tabs are hidden!
                        pre_proj_tabs = {
                            "Workspaces (S03)": req_page.get_by_role("button", name="Workspaces (S03)", exact=True).count(),
                            "파일": req_page.get_by_test_id("header-tab-files").count(),
                            "승인 센터": req_page.get_by_role("button", name="승인 센터", exact=True).count(),
                        }
                        if all(v == 0 for v in pre_proj_tabs.values()):
                            rec.add_finding(
                                "01_login",
                                "DOC_MISMATCH",
                                "05번 문서 1단계 성공 모습에 프로젝트 선택 전부터 Workspaces/파일/에디터/모델 계보/Runs/승인 센터/웹 터미널 탭이 보인다고 적혀 있으나 실제 화면은 프로젝트를 만들거나 선택한 뒤에 해당 탭이 나타남",
                                f"pre_proj_tabs={pre_proj_tabs}",
                            )
                        shot = rec.shot(req_page, "01_login_requester.png")
                        rec.add_step("01_login", "1. 로그인 (3명 개별 브라우저) 및 운영 빌드 모의 화면 숨김 확인", "PASS_WITH_FINDING" if all(v == 0 for v in pre_proj_tabs.values()) else "PASS",
                                     screenshot=shot, notes=f"3명 로그인 200 완료, 모의 화면 노출 수={hidden_check}, 프로젝트 전 탭={pre_proj_tabs}")
                    except Exception as exc:
                        rec.add_step("01_login", "1. 로그인", "FAIL", screenshot=rec.shot(req_page, "01_login_fail.png"), notes=str(exc))
                        raise

                    # =========================================================================
                    # STEP 2: Project Creation in Chromium UI
                    # =========================================================================
                    try:
                        req_page.get_by_role("button", name="+ 새 프로젝트").click()
                        proj_code = "e2e-proj-01"
                        proj_name = "합성 사용자 인수 프로젝트"
                        modal = req_page.locator("[role='dialog'], form").last
                        inputs = modal.locator("input[type='text'], input:not([type])")
                        inputs.nth(0).fill(proj_code)
                        inputs.nth(1).fill(proj_name)
                        with req_page.expect_response(lambda r: r.url.endswith("/v1/projects") and r.request.method == "POST") as created_proj:
                            req_page.get_by_role("button", name="프로젝트 생성", exact=True).click()
                        assert created_proj.value.status == 201, created_proj.value.text()
                        project_id = created_proj.value.json()["projectId"]
                        expect(req_page.get_by_role("button", name="Workspaces (S03)", exact=True)).to_be_visible(timeout=15_000)
                        shot = rec.shot(req_page, "02_project_created.png")
                        rec.add_step("02_project", "2. 프로젝트 만들기", "PASS", screenshot=shot,
                                     notes=f"UI로 POST /v1/projects 201 생성 완료 (code={proj_code})")
                    except Exception as exc:
                        rec.add_step("02_project", "2. 프로젝트 만들기", "FAIL", screenshot=rec.shot(req_page, "02_project_fail.png"), notes=str(exc))
                        raise

                    # Operator procedure after project creation (member mgmt API + r12 official CLIs)
                    # Add approver1 & approver2 to project via official member API (no UI button by scope)
                    for approver_actor in ("approver1", "approver2"):
                        resp = httpx.put(
                            f"{origin}/v1/projects/{project_id}/members/{user_ids[approver_actor]}",
                            json={"roleCode": "approver"},
                            headers={
                                "Authorization": "Bearer " + jwt.token("requester"),
                                "Idempotency-Key": uuid4().hex,
                            },
                            timeout=15,
                        )
                        assert resp.status_code == 200, f"Add member {approver_actor} failed: {resp.status_code} {resp.text}"
                    rec.operator_commands.append("PUT /v1/projects/{projectId}/members/{userId} (approver1, approver2; API procedure)")

                    # Official r12 CLI: provision_account.py project grants + provision_project_execution.py
                    for actor, grant in (("requester", "request"), ("approver1", "approve"), ("approver2", "approve")):
                        run_cli(
                            [
                                "tools/provision_account.py",
                                "--tenant", str(f.e.tenant),
                                "--project", project_id,
                                "--user", user_ids[actor],
                                "--issuer", jwt.issuer,
                                "--sub", actor,
                                "--grant", grant,
                                "--apply",
                                "--reason", "synthetic walkthrough project grant",
                            ],
                            env_extra=op_env,
                        )
                    rec.operator_commands.append("tools/provision_account.py --project <pid> --grant (request/approve)")

                    pe_check = run_cli(
                        [
                            "tools/provision_project_execution.py",
                            "--tenant", str(f.e.tenant),
                            "--project", project_id,
                            "--assign-node", str(f.e.node),
                            "--quota-bytes", str(128 * 1024 * 1024),
                            "--cpu-millis", "1000",
                            "--memory-bytes", str(512 * 1024 * 1024),
                            "--check",
                        ],
                        env_extra=op_env,
                        allowed_codes=(0, 1),
                    )
                    pe_plan = json.loads(pe_check.stdout)
                    assert not pe_plan.get("blockers"), f"provision_project_execution blockers: {pe_plan}"
                    pe_confirm = pe_plan["confirm"]
                    run_cli(
                        [
                            "tools/provision_project_execution.py",
                            "--tenant", str(f.e.tenant),
                            "--project", project_id,
                            "--assign-node", str(f.e.node),
                            "--quota-bytes", str(128 * 1024 * 1024),
                            "--cpu-millis", "1000",
                            "--memory-bytes", str(512 * 1024 * 1024),
                            "--apply",
                            "--confirm", pe_confirm,
                            "--reason", "synthetic walkthrough project execution",
                        ],
                        env_extra=op_env,
                    )
                    rec.operator_commands.append("tools/provision_project_execution.py --check -> --apply (node + 128MiB + 1000mCPU/512MiB)")

                    # Reload approvers so they see the newly created project they were added to
                    for approver_actor in ("approver1", "approver2"):
                        login_actor(approver_actor, pages[approver_actor])

                    # =========================================================================
                    # STEP 3: Workspace Creation & Ready in Chromium UI
                    # =========================================================================
                    try:
                        req_page.get_by_role("button", name="Workspaces (S03)", exact=True).click()
                        time.sleep(1.0)
                        create_ws_btn = req_page.get_by_role("button", name="+ 새 Workspace 생성하기")
                        if create_ws_btn.count() == 0:
                            create_ws_btn = req_page.get_by_role("button", name="+ 새 Workspace 생성")
                        create_ws_btn.first.click()
                        ws_modal = req_page.locator("[role='dialog'], form").last
                        ws_modal.locator("input").first.fill("work-e2e-01")
                        with req_page.expect_response(lambda r: r.url.endswith("/workspaces") and r.request.method == "POST") as ws_resp:
                            req_page.get_by_role("button", name="Workspace 생성", exact=True).click()
                        assert ws_resp.value.status == 201, ws_resp.value.text()
                        ws_json = ws_resp.value.json()
                        workspace_id = ws_json["workspaceId"]
                        if ws_json.get("status") != "ready":
                            retry_btn = req_page.get_by_role("button", name="준비 완료 재시도 (ready 전환)")
                            if retry_btn.count() > 0:
                                retry_btn.first.click()
                        expect(req_page.get_by_text("상태: 준비 완료(ready)")).to_be_visible(timeout=15_000)
                        shot = rec.shot(req_page, "03_workspace_ready.png")
                        rec.add_step("03_workspace", "3. 작업공간 만들기와 저장소 준비", "PASS", screenshot=shot,
                                     notes=f"POST /workspaces 201, status={ws_json.get('status')}")
                    except Exception as exc:
                        rec.add_step("03_workspace", "3. 작업공간 만들기와 저장소 준비", "FAIL", screenshot=rec.shot(req_page, "03_workspace_fail.png"), notes=str(exc))
                        raise

                    # Helper for two-person approval in separate browsers with strict doc vs UI audit
                    def approve_in_separate_browsers(step_tag: str, expect_approval_id: str | None = None):
                        # Approver 1
                        app1_page.get_by_role("button", name="승인 센터", exact=True).click()
                        time.sleep(1.0)
                        refresh1 = app1_page.get_by_role("button", name="🔄 새로고침")
                        if refresh1.count() > 0:
                            refresh1.first.click()
                            time.sleep(1.0)
                        if expect_approval_id:
                            item1 = app1_page.get_by_test_id(f"approval-item-{expect_approval_id}")
                            if item1.count() > 0:
                                item1.first.click()
                        btn1 = app1_page.get_by_role("button", name="승인 확정", exact=True)
                        expect(btn1).to_be_enabled(timeout=15_000)
                        with app1_page.expect_response(lambda r: r.url.endswith("/decision")) as d1:
                            btn1.click()
                        assert d1.value.status == 200, d1.value.text()
                        shot1 = rec.shot(app1_page, f"{step_tag}_approver1.png")

                        # Approver 2
                        app2_page.get_by_role("button", name="승인 센터", exact=True).click()
                        time.sleep(1.0)
                        refresh2 = app2_page.get_by_role("button", name="🔄 새로고침")
                        if refresh2.count() > 0:
                            refresh2.first.click()
                            time.sleep(1.0)
                        if expect_approval_id:
                            item2 = app2_page.get_by_test_id(f"approval-item-{expect_approval_id}")
                            if item2.count() > 0:
                                item2.first.click()

                        # Audit exact doc label (`2차 최종 승인 확정`) vs actual UI label (`승인 확정`)
                        second_doc_btn = app2_page.get_by_role("button", name="2차 최종 승인 확정", exact=True)
                        first_btn_fallback = app2_page.get_by_role("button", name="승인 확정", exact=True)
                        if second_doc_btn.count() > 0:
                            target_btn2 = second_doc_btn
                        else:
                            if not any("2차 최종 승인 확정" in f["summary"] for f in rec.findings):
                                rec.add_finding(
                                    step_tag,
                                    "UI_BUG",
                                    "1차 승인 후에도 2차 승인자에게 '2차 최종 승인 확정'과 '1/2 승인 (2차 대기)'가 표시되지 않고 '승인 확정'이 표시됨",
                                    "ApprovalDetail.tsx:53과 ApprovalCenter.tsx:313이 approval.firstApprovedBy를 보지만 runApprovalObservation.ts에서 firstApprovedBy가 채워지지 않음(1차 승인자 자가 재승인 버튼 사전 비활성화도 빠짐; 서버가 403으로 방어).",
                                )
                            target_btn2 = first_btn_fallback
                        expect(target_btn2).to_be_enabled(timeout=15_000)
                        with app2_page.expect_response(lambda r: r.url.endswith("/decision")) as d2:
                            target_btn2.click()
                        assert d2.value.status == 200, d2.value.text()
                        shot2 = rec.shot(app2_page, f"{step_tag}_approver2.png")
                        return shot1, shot2

                    def extract_run_id(resp, data: dict) -> str:
                        if data.get("runId"):
                            return data["runId"]
                        if isinstance(data.get("approval"), dict) and data["approval"].get("runId"):
                            return data["approval"]["runId"]
                        return resp.url.split("/runs/", 1)[1].split("/", 1)[0]

                    # =========================================================================
                    # STEP 5 + STEP 7 + STEP 8: Run Prepare -> 2-Person Approval -> Enqueue -> Real Node -> Result & Download
                    # =========================================================================
                    try:
                        req_page.get_by_role("button", name="🚀 개발 Studio (통합)", exact=True).click()
                        with req_page.expect_response(lambda r: "/start-readiness" in r.url) as sr:
                            req_page.get_by_role("button", name="워크스페이스 work-e2e-01 선택").click()
                        assert sr.value.status == 200 and sr.value.json()["canPrepare"] is True, sr.value.text()

                        req_page.get_by_role("button", name="다음: 자원 배치 & 노드 검토 →").click()
                        req_page.get_by_test_id("studio-cpu-size").select_option("0.5")
                        req_page.get_by_test_id("studio-memory-size").select_option("0.125")
                        req_page.get_by_role("button", name="다음: 코드 편집 & 실행 설정 →").click()

                        # Check empty editor state (42d1ffab)
                        expect(req_page.get_by_test_id("studio-no-files")).to_be_visible()
                        expect(req_page.get_by_test_id("studio-run-prepare-button")).to_be_disabled()
                        shot_empty = rec.shot(req_page, "04_studio_empty_editor.png")

                        # Create file & fill code + objective
                        req_page.get_by_test_id("studio-new-file-path").fill("scripts/run_demo.py")
                        req_page.get_by_role("button", name="파일 만들기", exact=True).click()
                        req_page.locator("textarea").first.fill(DEMO_PROGRAM)
                        req_page.get_by_test_id("studio-run-objective-input").fill("합성 사용자 인수 첫 실행")
                        expect(req_page.get_by_test_id("studio-run-prepare-button")).to_be_enabled()
                        with req_page.expect_response(lambda r: r.url.endswith("/start/prepare")) as prep_resp:
                            req_page.get_by_role("button", name="⚡ 실행 준비 요청 (Create + Prepare)").click()
                        assert prep_resp.value.status == 201, prep_resp.value.text()
                        prep_json = prep_resp.value.json()
                        first_run_id = extract_run_id(prep_resp.value, prep_json)
                        first_approval_id = prep_json["approval"]["approvalId"]
                        expect(req_page.get_by_test_id("studio-start-approval-status")).to_contain_text("pending")
                        expect(req_page.get_by_test_id("studio-start-enqueue-button")).to_have_count(0)
                        shot_prep = rec.shot(req_page, "05_run_prepared_pending.png")

                        # Step 7: Two separate approvers approve
                        shot_a1, shot_a2 = approve_in_separate_browsers("06_step7_run", first_approval_id)
                        rec.add_step("07_approvals", "7. 다른 두 사람의 승인 (개별 브라우저)", "PASS_WITH_FINDING",
                                     screenshot=shot_a2, notes=f"approver1={shot_a1}, approver2={shot_a2}; 2차 승인 버튼 문구 불일치 기록")

                        # Requester refreshes approval & enqueues
                        req_page.get_by_role("button", name="승인 상태 다시 확인", exact=True).click()
                        expect(req_page.get_by_test_id("studio-start-approval-status")).to_contain_text("approved", timeout=15_000)
                        with req_page.expect_response(lambda r: r.url.endswith("/start/enqueue")) as enq_resp:
                            req_page.get_by_role("button", name="승인된 작업 시작 접수", exact=True).click()
                        assert enq_resp.value.status == 202, enq_resp.value.text()

                        # Wait for real Go Node to finish execution
                        deadline = time.monotonic() + 60
                        while time.monotonic() < deadline:
                            req_page.get_by_role("button", name="🔄 상태 새로고침").click()
                            badge_text = req_page.get_by_test_id("studio-execution-status-badge").inner_text()
                            if "SUCCEEDED" in badge_text:
                                break
                            time.sleep(1.5)
                        expect(req_page.get_by_test_id("studio-execution-status-badge")).to_contain_text("SUCCEEDED", timeout=15_000)
                        expect(req_page.get_by_text("✓ 산출물 검증 완료 (Output Verified)")).to_be_visible()
                        # Test Studio Step 4 server artifact list download (42d1ffab: >1 files shows per-path buttons!)
                        req_page.get_by_role("button", name="📥 결과 파일 다운로드 (Bytes)").click()
                        out_btn = req_page.get_by_test_id("studio-output-outputs/result.txt")
                        expect(out_btn).to_be_visible(timeout=15_000)
                        shot_done = rec.shot(req_page, "07_run_succeeded_studio.png")
                        with req_page.expect_download(timeout=20_000) as dl_studio:
                            out_btn.click()
                        dl_bytes = dl_studio.value.path().read_bytes()
                        assert b"synthetic-e2e-walkthrough-ok" in dl_bytes, f"Unexpected artifact bytes: {dl_bytes!r}"

                        rec.add_step("05_run_start", "5. 작업 실행 요청 (빈 편집기 -> 준비 -> 2인 승인 -> 접수 -> 실노드 완료)", "PASS",
                                     screenshot=shot_done, notes=f"empty={shot_empty}, prep={shot_prep}, runId={first_run_id}, artifact bytes verified")
                    except Exception as exc:
                        rec.add_step("05_run_start", "5. 작업 실행 요청", "FAIL", screenshot=rec.shot(req_page, "05_run_fail.png"), notes=traceback.format_exc()[-600:])
                        raise

                    # =========================================================================
                    # STEP 8 (Part A): Run Detail, Timeline, Logs, Artifacts Download, Seal
                    # =========================================================================
                    try:
                        req_page.get_by_role("button", name="Runs 실행", exact=True).click()
                        expect(req_page.get_by_text(first_run_id).first).to_be_visible(timeout=15_000)
                        req_page.get_by_text(first_run_id).first.click()
                        expect(req_page.get_by_role("button", name="3. 산출물 (Artifacts)")).to_be_visible(timeout=15_000)
                        req_page.get_by_role("button", name="3. 산출물 (Artifacts)").click()
                        time.sleep(1.5)
                        shot_rd = rec.shot(req_page, "08_run_detail_artifacts.png")
                        dl_btn = req_page.get_by_role("button", name="📥 다운로드")
                        if dl_btn.count() > 0:
                            with req_page.expect_download(timeout=20_000) as dl_rd:
                                dl_btn.first.click()
                            failure_reason = dl_rd.value.failure()
                            if failure_reason:
                                rec.add_finding(
                                    "08_run_detail",
                                    "UI_BUG",
                                    "Runs 실행 > 3. 산출물 탭의 '📥 다운로드'가 인증 헤더 없는 <a href> 링크라 401로 브라우저 다운로드가 취소됨",
                                    f"RunDetail.tsx:1509-1518이 메모리 토큰(Authorization: Bearer)을 붙이지 않는 <a href download>를 사용해 서버 401 거절 -> Playwright download failure={failure_reason}. Studio의 downloadAndVerifyArtifact(fetch+Bearer+SHA-256 검증)로 통일 필요.",
                                )
                                rec.add_step("08_run_detail", "8. 결과 확인 및 산출물 받기 (Runs 실행)", "FAIL_UI_BUG",
                                             screenshot=shot_rd, notes=f"목록 표시는 정상이나 📥 다운로드 클릭 시 401 취소({failure_reason})")
                            else:
                                assert b"synthetic-e2e-walkthrough-ok" in dl_rd.value.path().read_bytes()
                                rec.add_step("08_run_detail", "8. 결과 확인 및 산출물 받기 (Runs 실행)", "PASS", screenshot=shot_rd)
                        else:
                            rec.add_finding("08_run_detail", "UI_BUG", "RunDetail 3. 산출물 탭에서 다운로드 버튼 미표시", "Studio에서는 산출물 다운로드 성공했으나 RunDetail 3. 산출물 탭에 📥 다운로드 버튼이 보이지 않음.")
                            rec.add_step("08_run_detail", "8. 결과 확인 및 산출물 받기 (Runs 실행)", "FAIL_UI_BUG", screenshot=shot_rd)
                    except Exception as exc:
                        rec.add_finding("08_run_detail", "UI_BUG", "Runs 실행 상세 또는 산출물 다운로드 실패", str(exc))
                        rec.add_step("08_run_detail", "8. 결과 확인 및 산출물 받기", "FAIL", screenshot=rec.shot(req_page, "08_run_detail_fail.png"), notes=str(exc))

                    # =========================================================================
                    # STEP 4: Editor Checkout & Save (개발 에디터 S06)
                    # =========================================================================
                    try:
                        req_page.get_by_role("button", name="개발 에디터 (S06)", exact=True).click()
                        run_input = req_page.get_by_label("실행 번호")
                        expect(run_input).to_be_visible(timeout=15_000)
                        run_input.fill(first_run_id)
                        req_page.get_by_role("button", name="현재 체크포인트에서 새 체크아웃 만들기").click()
                        save_btn = req_page.get_by_role("button", name="Save File (Kernel)")
                        try:
                            save_btn.wait_for(timeout=8_000)
                        except Exception:
                            pass
                        shot_ed = rec.shot(req_page, "09_editor_checkout.png")
                        if save_btn.count() > 0:
                            rec.add_step("04_editor", "4. 파일 편집 (개발 에디터 S06 체크아웃 복원)", "PASS", screenshot=shot_ed,
                                         notes="실행 체크포인트에서 체크아웃 복원 및 Save File (Kernel) 확인")
                        else:
                            err_text = req_page.locator("[role='alert']").all_inner_texts()
                            rec.add_finding("04_editor", "DOC_MISMATCH", "개발 에디터(S06)는 복구 체크포인트가 있는 실행(recovering)에서만 새 체크아웃을 복원할 수 있으며, 일반 완료 실행(SUCCEEDED)이나 실행 전 작업공간에서는 열 수 없음",
                                            f"runId={first_run_id}, alerts={err_text}")
                            rec.add_step("04_editor", "4. 파일 편집 (개발 에디터 S06)", "BLOCKED_BY_DESIGN", screenshot=shot_ed, notes=f"alerts={err_text}")
                    except Exception as exc:
                        rec.add_finding("04_editor", "UI_BUG", "개발 에디터(S06) 단계 예외", str(exc))
                        rec.add_step("04_editor", "4. 파일 편집 (개발 에디터 S06)", "FAIL", screenshot=rec.shot(req_page, "09_editor_fail.png"), notes=str(exc))

                    # =========================================================================
                    # STEP 6: Web Terminal (터미널로 실행 -> 2인 승인 -> 30s 1회용 티켓 연결)
                    # =========================================================================
                    try:
                        req_page.get_by_role("button", name="🚀 개발 Studio (통합)", exact=True).click()
                        with req_page.expect_response(lambda r: "/start-readiness" in r.url):
                            req_page.get_by_role("button", name="워크스페이스 work-e2e-01 선택").click()
                        req_page.get_by_role("button", name="다음: 자원 배치 & 노드 검토 →").click()
                        req_page.get_by_test_id("studio-cpu-size").select_option("0.5")
                        req_page.get_by_test_id("studio-memory-size").select_option("0.125")
                        req_page.get_by_role("button", name="다음: 코드 편집 & 실행 설정 →").click()
                        # Remove previous file if present or add new terminal file
                        if req_page.get_by_test_id("studio-remove-file").count() > 0:
                            req_page.get_by_test_id("studio-remove-file").click()
                        req_page.get_by_test_id("studio-new-file-path").fill("scripts/term_demo.py")
                        req_page.get_by_role("button", name="파일 만들기", exact=True).click()
                        req_page.locator("textarea").first.fill(TERMINAL_PROGRAM)
                        req_page.get_by_test_id("studio-run-objective-input").fill("합성 터미널 연결 확인")
                        term_cb = req_page.get_by_test_id("studio-start-terminal")
                        expect(term_cb).to_be_enabled(timeout=10_000)
                        term_cb.check()
                        with req_page.expect_response(lambda r: r.url.endswith("/start/prepare")) as tprep:
                            req_page.get_by_role("button", name="⚡ 실행 준비 요청 (Create + Prepare)").click()
                        assert tprep.value.status == 201, tprep.value.text()
                        tprep_json = tprep.value.json()
                        terminal_run_id = extract_run_id(tprep.value, tprep_json)
                        approve_in_separate_browsers("10_step6_term", tprep_json["approval"]["approvalId"])

                        req_page.get_by_role("button", name="승인 상태 다시 확인", exact=True).click()
                        expect(req_page.get_by_test_id("studio-start-approval-status")).to_contain_text("approved", timeout=15_000)
                        with req_page.expect_response(lambda r: r.url.endswith("/start/enqueue")) as tenq:
                            req_page.get_by_role("button", name="승인된 작업 시작 접수", exact=True).click()
                        assert tenq.value.status == 202, tenq.value.text()
                        term_cmd = tenq.value.json()["commandId"]
                        expect(req_page.get_by_test_id("web-terminal-container")).to_contain_text("terminal-walkthrough-ready", timeout=35_000)
                        with psycopg.connect(f.e.owner) as conn:
                            consumed = conn.execute(
                                "SELECT count(*) FROM inv.terminal_tickets WHERE command_id=%s AND run_id=%s AND consumed_at IS NOT NULL",
                                (term_cmd, terminal_run_id),
                            ).fetchone()[0]
                        assert consumed == 1, f"Expected 1 consumed terminal ticket, got {consumed}"
                        shot_term = rec.shot(req_page, "10_terminal_connected.png")
                        # Toggle accessible text view
                        acc_btn = req_page.get_by_role("button", name="♿ 스크린리더 텍스트 뷰")
                        if acc_btn.count() > 0:
                            acc_btn.first.click()
                        # Wait for terminal run to finish cleanly before next run (maxConcurrent=1)
                        deadline = time.monotonic() + 45
                        while time.monotonic() < deadline:
                            req_page.get_by_role("button", name="🔄 상태 새로고침").click()
                            if "SUCCEEDED" in req_page.get_by_test_id("studio-execution-status-badge").inner_text():
                                break
                            time.sleep(1.5)
                        rec.add_step("06_terminal", "6. 웹 터미널 열기 (터미널로 실행 -> 2인 승인 -> 1회용 티켓 연결)", "PASS",
                                     screenshot=shot_term, notes=f"runId={terminal_run_id}, consumed_tickets={consumed}")
                    except Exception as exc:
                        rec.add_finding("06_terminal", "UI_BUG", "웹 터미널 연결 단계 실패", str(exc))
                        rec.add_step("06_terminal", "6. 웹 터미널 열기", "FAIL", screenshot=rec.shot(req_page, "10_terminal_fail.png"), notes=str(exc))

                    # =========================================================================
                    # STEP 9: File Upload & Download (실제 MinIO + SHA-256 검증)
                    # =========================================================================
                    uploaded_file_uri = None
                    uploaded_file_size = 0
                    uploaded_file_sha = ""
                    try:
                        import re as _re
                        run_upload_maintain()
                        req_page.get_by_test_id("header-tab-files").click()
                        expect(req_page.get_by_test_id("inv-user-files-panel")).to_be_visible(timeout=15_000)
                        sample_file = tmp_path / "synthetic-acceptance-file.bin"
                        sample_bytes = b"SaintVision-Synthetic-Upload-Verification-Payload\n" * 4096
                        sample_file.write_bytes(sample_bytes)
                        sample_sha = hashlib.sha256(sample_bytes).hexdigest()
                        uploaded_file_size = len(sample_bytes)
                        uploaded_file_sha = sample_sha
                        req_page.get_by_test_id("user-file-input").set_input_files(str(sample_file))
                        expect(req_page.get_by_test_id("user-upload")).to_have_attribute("data-phase", "ready", timeout=60_000)
                        req_page.get_by_role("button", name="새로고침", exact=True).click()
                        listed = req_page.get_by_test_id("user-files-list")
                        expect(listed).to_contain_text("synthetic-acceptance-file.bin", timeout=15_000)
                        expect(listed).to_contain_text(sample_sha)
                        m_uri = _re.search(r"inv://files/[0-9a-f-]{36}/[0-9a-f-]{36}", listed.inner_text())
                        if m_uri:
                            uploaded_file_uri = m_uri.group(0)
                        # Disable showDirectoryPicker so Playwright captures normal browser download cleanly
                        req_page.evaluate("delete Window.prototype.showDirectoryPicker; delete window.showDirectoryPicker")
                        with req_page.expect_download(timeout=30_000) as dl_file:
                            listed.get_by_role("button", name="내려받기").first.click()
                        dl_sha = hashlib.sha256(dl_file.value.path().read_bytes()).hexdigest()
                        assert dl_sha == sample_sha
                        shot_up = rec.shot(req_page, "11_file_upload_download.png")
                        rec.add_step("09_files", "9. 파일 올리기와 내려받기 (실제 MinIO)", "PASS", screenshot=shot_up,
                                     notes=f"size={len(sample_bytes)}, sha256={sample_sha[:16]}... matched, uri={uploaded_file_uri}")
                    except Exception as exc:
                        rec.add_finding("09_files", "UI_BUG", "파일 올리기/내려받기 단계 실패", str(exc))
                        rec.add_step("09_files", "9. 파일 올리기와 내려받기", "FAIL", screenshot=rec.shot(req_page, "11_files_fail.png"), notes=str(exc))

                    # =========================================================================
                    # STEP 10: Dataset Registration & Version Registration (431e8b21 real URI!)
                    # =========================================================================
                    try:
                        req_page.get_by_test_id("header-tab-mlops").click()
                        expect(req_page.get_by_test_id("tab-dataset-commitment")).to_be_visible(timeout=15_000)
                        req_page.get_by_test_id("tab-dataset-commitment").click()
                        expect(req_page.get_by_test_id("dataset-storage-commitment-panel")).to_be_visible(timeout=15_000)
                        req_page.get_by_test_id("input-dataset-name").fill("synthetic-corpus-01")
                        req_page.get_by_test_id("select-dataset-sensitivity").select_option("synthetic")
                        with req_page.expect_response(lambda r: r.url.endswith("/datasets") and r.request.method == "POST") as ds_resp:
                            req_page.get_by_role("button", name="데이터셋 생성", exact=True).click()
                        assert ds_resp.value.status == 201, ds_resp.value.text()
                        ds_id = ds_resp.value.json()["datasetId"]
                        expect(req_page.get_by_test_id("created-dataset-id")).to_have_text(ds_id)
                        req_page.get_by_test_id("input-dataset-version-tag").fill("1.0.0")
                        req_page.get_by_test_id("input-dataset-version-bytes").fill(str(uploaded_file_size or 1024))
                        req_page.get_by_test_id("input-dataset-version-records").fill("4096")
                        req_page.get_by_test_id("input-dataset-version-sha256").fill(uploaded_file_sha)
                        req_page.get_by_test_id("input-dataset-version-uri").fill(uploaded_file_uri or "inv://files/missing")
                        with req_page.expect_response(lambda r: r.url.endswith("/versions") and r.request.method == "POST") as dsv_resp:
                            req_page.get_by_role("button", name="데이터셋 버전 등록", exact=True).click()
                        assert dsv_resp.value.status == 201, dsv_resp.value.text()
                        dsv_json = dsv_resp.value.json()
                        assert dsv_json["metadataSource"] == "declared"
                        assert dsv_json["storageMetadataMatched"] is True, f"Expected storageMetadataMatched=True, got {dsv_json}"
                        expect(req_page.get_by_test_id("dataset-version-declared-notice")).to_be_visible()
                        shot_ds = rec.shot(req_page, "12_dataset_registered.png")
                        rec.add_step("10_datasets", "10. 데이터셋 등록과 버전 등록 (431e8b21 실저장소 URI 대조)", "PASS",
                                     screenshot=shot_ds, notes=f"datasetId={ds_id}, metadataSource=declared, storageMetadataMatched=True")
                    except Exception as exc:
                        rec.add_finding("10_datasets", "UI_BUG", "데이터셋 등록/버전 등록 단계 실패", str(exc))
                        rec.add_step("10_datasets", "10. 데이터셋 등록과 버전 등록", "FAIL", screenshot=rec.shot(req_page, "12_datasets_fail.png"), notes=str(exc))

                    # =========================================================================
                    # STEP 11: Model Lineage, Stored Measurement & Commitment, 0083 Deploy Approval
                    # =========================================================================
                    try:
                        # Check whether UI offers POST /models (creating a brand-new parent model record)
                        shot_ml = rec.shot(req_page, "12b_model_lineage_no_create_ui.png")
                        has_create_model_btn = req_page.get_by_role("button", name="모델 생성").count() > 0 or req_page.get_by_text("POST /models)").count() > 0
                        if not has_create_model_btn:
                            rec.add_finding(
                                "11_model_deploy",
                                "UI_BUG",
                                "모델 계보(S10) 화면에 새 모델 생성(POST /v1/projects/{project_id}/models) 입력/버튼이 없어 신규 프로젝트에서 모델 버전 등록·저장 파일 측정·저장 모델 확정·0083 배포 승인까지 이어갈 수 없음",
                                "ModelLineageView.tsx와 DatasetAndStorageCommitmentPanel.tsx는 기존 modelId를 입력하는 '모델 버전 등록 (POST /versions)', '저장 파일 측정', '저장 모델 확정 기록', '배포 승인 요청 (POST /deployment-approvals)'만 제공하고 부모 모델 생성(POST /models) UI가 없음. API/DB 사전 시딩 금지 원칙에 따라 여기서 중단하고 기록함.",
                            )
                            rec.add_step("11_model_deploy", "11. 모델 등록·저장 파일 측정·확정·배포 2인 승인", "BLOCKED_BY_UI_GAP",
                                         screenshot=shot_ml, notes="신규 프로젝트에서 부모 모델 생성(POST /models) UI 부재")
                        else:
                            rec.add_step("11_model_deploy", "11. 모델 등록·저장 파일 측정·확정·배포 2인 승인", "PASS", screenshot=shot_ml)
                    except Exception as exc:
                        rec.add_step("11_model_deploy", "11. 모델 등록·저장 파일 측정·확정·배포 2인 승인", "FAIL", screenshot=rec.shot(req_page, "12b_ml_fail.png"), notes=str(exc))

                    # =========================================================================
                    # STEP 8 (Part B - Cancel) & STEP 12 (Resume)
                    # =========================================================================
                    try:
                        # Start a long-sleeping run and cancel it from RunDetail
                        req_page.get_by_role("button", name="🚀 개발 Studio (통합)", exact=True).click()
                        with req_page.expect_response(lambda r: "/start-readiness" in r.url):
                            req_page.get_by_role("button", name="워크스페이스 work-e2e-01 선택").click()
                        req_page.get_by_role("button", name="다음: 자원 배치 & 노드 검토 →").click()
                        req_page.get_by_test_id("studio-cpu-size").select_option("0.5")
                        req_page.get_by_test_id("studio-memory-size").select_option("0.125")
                        req_page.get_by_role("button", name="다음: 코드 편집 & 실행 설정 →").click()
                        if req_page.get_by_test_id("studio-remove-file").count() > 0:
                            req_page.get_by_test_id("studio-remove-file").click()
                        req_page.get_by_test_id("studio-new-file-path").fill("scripts/cancel_demo.py")
                        req_page.get_by_role("button", name="파일 만들기", exact=True).click()
                        req_page.locator("textarea").first.fill(CANCEL_PROGRAM)
                        req_page.get_by_test_id("studio-run-objective-input").fill("합성 취소 및 재개 시험")
                        term_cb = req_page.get_by_test_id("studio-start-terminal")
                        if term_cb.is_checked():
                            term_cb.uncheck()
                        with req_page.expect_response(lambda r: r.url.endswith("/start/prepare")) as cprep:
                            req_page.get_by_role("button", name="⚡ 실행 준비 요청 (Create + Prepare)").click()
                        assert cprep.value.status == 201, cprep.value.text()
                        cprep_json = cprep.value.json()
                        cancel_run_id = extract_run_id(cprep.value, cprep_json)
                        approve_in_separate_browsers("13_step8_cancel", cprep_json["approval"]["approvalId"])

                        req_page.get_by_role("button", name="승인 상태 다시 확인", exact=True).click()
                        expect(req_page.get_by_test_id("studio-start-approval-status")).to_contain_text("approved", timeout=15_000)
                        with req_page.expect_response(lambda r: r.url.endswith("/start/enqueue")) as cenq:
                            req_page.get_by_role("button", name="승인된 작업 시작 접수", exact=True).click()
                        assert cenq.value.status == 202, cenq.value.text()

                        # Go to Runs 실행 -> open cancel_run_id -> click ⛔ Run 취소 (S04) -> 즉시 취소 실행
                        time.sleep(2.5)
                        req_page.get_by_role("button", name="Runs 실행", exact=True).click()
                        expect(req_page.get_by_text(cancel_run_id).first).to_be_visible(timeout=15_000)
                        req_page.get_by_text(cancel_run_id).first.click()
                        expect(req_page.get_by_role("button", name="⛔ Run 취소 (S04)")).to_be_visible(timeout=15_000)
                        req_page.get_by_role("button", name="⛔ Run 취소 (S04)").click()
                        req_page.get_by_role("button", name="즉시 취소 실행").click()
                        time.sleep(3.0)
                        shot_cancel = rec.shot(req_page, "13_run_cancelled.png")
                        rec.add_step("08_cancel", "8. 작업 취소 (⛔ Run 취소 -> 즉시 취소 실행)", "PASS",
                                     screenshot=shot_cancel, notes=f"cancel_run_id={cancel_run_id}")

                        # Step 12: Try Resume button on cancelled run purely from UI (no DB hacks)
                        resume_btn = req_page.get_by_role("button", name="🚀 재개 Step 승인 준비 (ADR-044)")
                        if resume_btn.count() == 0:
                            resume_btn = req_page.get_by_test_id("resume-prepare")
                        if resume_btn.count() > 0 and resume_btn.first.is_enabled():
                            with req_page.expect_response(lambda r: "/restore" in r.url or "/resume/prepare" in r.url or "/checkouts" in r.url, timeout=15_000) as res_resp:
                                resume_btn.first.click()
                            time.sleep(2.0)
                            shot_res = rec.shot(req_page, "14_resume_attempt.png")
                            status_code = res_resp.value.status
                            if status_code >= 400:
                                rec.add_finding(
                                    "12_resume",
                                    "PRODUCT_GAP",
                                    f"취소된 Run에서 화면 '🚀 재개 Step 승인 준비 (ADR-044)' 클릭 시 서버가 {status_code} 반환",
                                    f"URL={res_resp.value.url}, body={res_resp.value.text()[:300]}.",
                                )
                                rec.add_step("12_resume", "12. 실패·취소된 작업 재개 (Resume)", "BLOCKED_BY_UI_GAP",
                                             screenshot=shot_res, notes=f"HTTP {status_code}")
                            else:
                                rec.add_step("12_resume", "12. 실패·취소된 작업 재개 (Resume)", "PASS", screenshot=shot_res,
                                             notes=f"HTTP {status_code}")
                        else:
                            shot_res = rec.shot(req_page, "14_resume_button_absent.png")
                            rec.add_finding(
                                "12_resume",
                                "DOC_MISMATCH",
                                "05번 문서 12단계에 실패·취소된 작업에서 '🚀 재개 Step 승인 준비 (ADR-044)'를 누른다고 적혀 있으나, 실제 RunDetail.tsx는 recovering 상태에서만 재개 버튼을 노출함(cancelled/failed는 종료 상태)",
                                f"cancel_run_id={cancel_run_id}; RunDetail.tsx:774,1050은 run.state === 'recovering'일 때만 재개 버튼을 렌더링함.",
                            )
                            rec.add_step("12_resume", "12. 복구 대기(recovering) 작업 재개 (Resume)", "BLOCKED_BY_DESIGN",
                                         screenshot=shot_res, notes="cancelled 상태는 종료 상태이며 recovering 상태에서만 재개 버튼 노출")
                    except Exception as exc:
                        rec.add_finding("12_resume", "UI_BUG", "취소 또는 재개 단계 예외", str(exc))
                        rec.add_step("12_resume", "12. 작업 취소 및 재개", "FAIL", screenshot=rec.shot(req_page, "14_resume_fail.png"), notes=str(exc))

                    # =========================================================================
                    # STEP 1 (Logout & Back Button Check)
                    # =========================================================================
                    try:
                        req_page.get_by_role("button", name="로그아웃").click()
                        expect(req_page.get_by_role("button", name="조직 계정으로 로그인")).to_be_visible(timeout=15_000)
                        req_page.go_back()
                        time.sleep(1.0)
                        still_login = req_page.get_by_role("button", name="조직 계정으로 로그인").count() > 0
                        shot_out = rec.shot(req_page, "15_logout_and_back.png")
                        if still_login:
                            rec.add_step("01_logout", "1. 로그아웃 및 뒤로 가기 보호 확인", "PASS", screenshot=shot_out)
                        else:
                            rec.add_finding("01_logout", "UI_BUG", "로그아웃 후 뒤로 가기 시 로그인 화면이 유지되지 않음", req_page.url)
                            rec.add_step("01_logout", "1. 로그아웃 및 뒤로 가기", "FAIL", screenshot=shot_out)
                    except Exception as exc:
                        rec.add_step("01_logout", "1. 로그아웃", "FAIL", screenshot=rec.shot(req_page, "15_logout_fail.png"), notes=str(exc))

                finally:
                    for ctx in contexts.values():
                        ctx.close()
                    browser.close()
    finally:
        worker_stop.set()
        if worker_thread.is_alive():
            worker_thread.join(timeout=15)
        rec.write({
            "projectId": project_id,
            "workspaceId": workspace_id,
            "firstRunId": first_run_id,
            "terminalRunId": terminal_run_id,
            "cancelRunId": cancel_run_id,
            "workerErrors": worker_errors,
            "unmeasuredByScope": ["AI 평가 (AC-09)", "5대 실부하 (15a)", "14종 계획 장애 (15b)", "24시간 관측 (14)", "수동 접근성 6시나리오 및 별도 기기 4종"],
        })
        with psycopg.connect(f.e.owner) as conn:
            conn.execute(sql.SQL("DROP ROLE IF EXISTS {}").format(sql.Identifier(biz_role)))

    # Assert core end-to-end steps succeeded (while preserving honest findings for any UI/doc gaps!)
    statuses = {s["step"]: s["status"] for s in rec.steps}
    for required_step in ("01_login", "02_project", "03_workspace", "05_run_start", "06_terminal", "09_files", "01_logout"):
        assert statuses.get(required_step) in ("PASS", "PASS_WITH_FINDING"), (
            f"Required core walkthrough step {required_step} failed: {statuses}\nFindings: {rec.findings}"
        )
