"""Real browser cancellation, concurrent workloads and capacity limits on a disposable Node."""

from __future__ import annotations

import base64
from contextlib import contextmanager
from dataclasses import asdict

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
from threading import Event, Thread, Lock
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

from inv.ids import new_id
from inv.long_runs import RenewalWorker

from inv.node_transport import NodeDelivery, NodeTLSClient
from inv.object_store import LocalObjects
from inv.observation import NodeObservation

from inv.sandbox import SandboxProfile
from inv.sessions import RenewalAuthority

from inv.tooling import NodePrincipal

from jwt_support import jwt_fixture
from node_polling import poll_resources

from saintvision.ids import new_id as business_id
from saintvision.server import create_app
from test_approval_browser import ROOT, pytestmark as browser_marks

pytestmark = [
    *browser_marks,
    pytest.mark.skipif(
        os.getenv("INV_SCREEN_ACTIONS") != "1"
        or sys.platform != "linux"
        or not os.getenv("INV_TEST_OBJECT_STORE")
        or os.getenv("INV_RUN_NODE_TESTS") != "1",
        reason="Linux disposable runner with real Go inv-node + MinIO required",
    ),
]

DIST_DIR = ROOT / "apps" / "web" / "dist"
OUT_DIR = ROOT / ".work" / "screen-actions"
SHOT_DIR = OUT_DIR / "screenshots"


def run_cli(
    args: list[str],
    *,
    env_extra: dict[str, str],
    allowed_codes: tuple[int, ...] = (0,),
    timeout: int = 90,
) -> subprocess.CompletedProcess[str]:
    env = {
        **os.environ,
        "PYTHONPATH": os.pathsep.join(
            str(ROOT / p) for p in ("src", "services/control-plane/src", "tools")
        ),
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
    assert (
        res.returncode in allowed_codes
    ), f"CLI failed (rc={res.returncode}): {' '.join(args)}\nSTDOUT:\n{res.stdout}\nSTDERR:\n{res.stderr}"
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
                self.send_header(
                    "Location",
                    origin + "/callback?" + urlencode({"code": code, "state": params["state"][0]}),
                )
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
            digest = (
                base64.urlsafe_b64encode(hashlib.sha256(params["code_verifier"][0].encode()).digest())
                .decode()
                .rstrip("=")
            )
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
        return healthz_endpoint()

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
    server = uvicorn.Server(
        uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning", lifespan="on")
    )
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
            "--tenant",
            tenant_id,
            "--node",
            node_id,
            "--epoch",
            epoch_id,
            "--profile",
            profile_version,
            "--image",
            python_image,
            "--executable",
            "/usr/local/bin/python3",
            "--state",
            str(state_dir),
            "--public-key",
            str(pub_key_file),
            "--limits",
            str(limits_file),
            "--serve",
            "--listen",
            listen_addr,
            "--tls-cert",
            str(server_files["certificate_file"]),
            "--tls-key",
            str(server_files["key_file"]),
            "--client-ca",
            str(server_files["ca_file"]),
            "--peer-policy",
            str(peer_policy),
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


def test_cancel_overlap_and_capacity(monkeypatch, tmp_path):
    """Install through official commands. Observe application rows read-only."""
    from playwright.sync_api import expect, sync_playwright

    SHOT_DIR.mkdir(parents=True, exist_ok=True)
    report: dict = {
        "schemaVersion": "screen-actions:1",
        "sourceSha": os.getenv("GITHUB_SHA", "local"),
        "operationalAcceptance": False,
        "cliSteps": [],
        "checks": {},
        "findings": [],
        "pageErrors": [],
        "workerErrors": [],
        "observationsAskedAgain": {"409": 0, "503": 0, "exhausted": 0},
    }

    def record_cli(step: str, command: str, detail: dict):
        report["cliSteps"].append({"step": step, "command": command, "status": "PASS", "detail": detail})

    def record_check(key: str, status: str, detail: dict, screenshot: str | None = None):
        report["checks"][key] = {"status": status, "screenshot": screenshot, **detail}

    def add_finding(step: str, kind: str, summary: str, detail: str = ""):
        report["findings"].append({"step": step, "kind": kind, "summary": summary, "detail": detail})

    def take_shot(page, filename: str) -> str:
        try:
            page.evaluate("window.scrollTo(0, 0)")
            page.screenshot(path=str(SHOT_DIR / filename), full_page=True)
            return f"screenshots/{filename}"
        except Exception as exc:
            return f"screenshot_error:{exc}"

    admin_base_dsn = os.environ["INV_TEST_ADMIN_DSN"]
    admin_info = conninfo_to_dict(admin_base_dsn)
    db_name = "saintvision_lan_screen"
    runtime_role = "inv_lan_runtime_screen"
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
        limits_doc = {
            "protocols": [1, 2],
            "maxConcurrent": 2,
            "totalCpuMillis": 1500,
            "maxCpuMillisPerExecution": 500,
            "totalMemoryBytes": 1024**3,
            "maxMemoryBytesPerExecution": 128 * 1024**2,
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

        # =====================================================================
        # Provision the application through operator commands and product APIs.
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

        profile_dict = asdict(profile)
        for field in ("images", "executables"):
            profile_dict[field] = sorted(profile_dict[field])
        obj_store_cfg = json.loads(os.environ["INV_TEST_OBJECT_STORE"])
        store_json_path = tmp_path / "object-store-config.json"
        store_json_path.write_text(json.dumps(obj_store_cfg), encoding="utf-8")
        store_json_path.chmod(0o600)

        api_config_path = tmp_path / "api.json"
        api_config_path.write_text(
            json.dumps(
                {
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
                }
            ),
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

        # Register a requester and two independent approvers.
        actors = ("requester", "approver1", "approver2")
        user_ids = {actor: business_id("user") for actor in actors}
        for actor in actors:
            acc_res = json.loads(
                run_cli(
                    [
                        "tools/provision_account.py",
                        "--tenant",
                        tenant_id,
                        "--user",
                        user_ids[actor],
                        "--issuer",
                        jwt_fix.issuer,
                        "--sub",
                        actor,
                        "--account-only",
                        "--apply",
                        "--reason",
                        "Official CLI account bootstrap",
                    ],
                    env_extra=op_env,
                ).stdout
            )
            assert acc_res["linked"] is True, acc_res
        record_cli("02_accounts", "tools/provision_account.py --account-only", {"count": len(actors)})

        # Separate containment and approval grants.
        def grant_op(actor: str, perm: str, person_id: str | None = None):
            base = [
                "tools/provision_operator_grants.py",
                "--tenant",
                tenant_id,
                "--user-id",
                user_ids[actor],
                "--grant",
                perm,
            ]
            if person_id:
                base.extend(["--person-id", person_id])
            chk = json.loads(run_cli([*base, "--check"], env_extra=op_env).stdout)
            assert chk["confirm"], chk
            app = json.loads(
                run_cli(
                    [
                        *base,
                        "--apply",
                        "--confirm",
                        chk["confirm"],
                        "--reason",
                        f"Official CLI grant {perm}",
                    ],
                    env_extra=op_env,
                ).stdout
            )
            assert app["applied"] is True and perm in app["after"], app

        grant_op("requester", "users.manage")
        grant_op("requester", "resources.manage")
        grant_op("requester", "can_contain", str(uuid4()))
        grant_op("requester", "can_resume")
        grant_op("approver1", "can_approve", str(uuid4()))
        grant_op("approver2", "can_approve", str(uuid4()))
        record_cli("03_operator_grants", "tools/provision_operator_grants.py", {"granted": 6})

        # CLI 4: Upload limits + initial upload maintenance
        ul_chk = json.loads(
            run_cli(
                [
                    "tools/provision_upload_limits.py",
                    "--tenant",
                    tenant_id,
                    "--max-bytes",
                    "1073741824",
                    "--max-active",
                    "2",
                    "--check",
                ],
                env_extra=op_env,
            ).stdout
        )
        run_cli(
            [
                "tools/provision_upload_limits.py",
                "--tenant",
                tenant_id,
                "--max-bytes",
                "1073741824",
                "--max-active",
                "2",
                "--apply",
                "--confirm",
                ul_chk["confirm"],
                "--reason",
                "Official CLI upload limits",
            ],
            env_extra=op_env,
        )
        maint = json.loads(
            run_cli(
                [
                    "tools/maintain_user_uploads.py",
                    "--tenant",
                    tenant_id,
                    "--epoch",
                    epoch_id,
                    "--object-store",
                    str(store_json_path),
                ],
                env_extra=op_env,
            ).stdout
        )
        assert maint["errors"] == 0, maint
        record_cli(
            "04_upload_limits", "tools/provision_upload_limits.py + maintain_user_uploads.py", {"errors": 0}
        )

        # CLI 5: Live mTLS node observation + legacy node link
        run_cli(["-m", "inv.observer_worker", "--once"], env_extra=op_env)

        # CLI 6: Node resources & execution limits
        ne_base = [
            "tools/provision_node_execution.py",
            "--tenant",
            tenant_id,
            "--node",
            node_id,
            "--ca",
            str(client_files["ca_file"]),
            "--cert",
            str(client_files["certificate_file"]),
            "--key",
            str(client_files["key_file"]),
        ]
        res_args = [
            "--cpu-id",
            cpu_res_id,
            "--cpu",
            "1500",
            "--memory-id",
            mem_res_id,
            "--memory",
            str(1024**3),
        ]
        res_chk = json.loads(run_cli([*ne_base, *res_args, "--check"], env_extra=op_env).stdout)
        run_cli(
            [
                *ne_base,
                *res_args,
                "--apply",
                "--confirm",
                res_chk["confirm"],
                "--reason",
                "Official CLI node resources",
            ],
            env_extra=op_env,
        )
        lim_chk = json.loads(
            run_cli([*ne_base, "--limits", str(limits_copy), "--check"], env_extra=op_env).stdout
        )
        run_cli(
            [
                *ne_base,
                "--limits",
                str(limits_copy),
                "--apply",
                "--confirm",
                lim_chk["confirm"],
                "--reason",
                "Official CLI node limits",
            ],
            env_extra=op_env,
        )
        record_cli(
            "06_node_resources_and_limits",
            "tools/provision_node_execution.py",
            {"maxLeaseWindowSeconds": 50},
        )
        monkeypatch.setenv("INV_API_CONFIG", str(api_config_path))
        monkeypatch.setenv("INV_RUNTIME_DSN", runtime_dsn)
        monkeypatch.setenv("INV_RECOVERY_EPOCH", epoch_id)
        monkeypatch.setenv("INV_BUSINESS_DSN", biz_dsn)

        app = create_app()
        mount_prod_spa(app)

        db_kernel = Database(runtime_dsn, recovery_epoch=epoch_id)
        tls_client = NodeTLSClient(**{k: str(v) for k, v in client_files.items()})
        renewal_auth = RenewalAuthority(
            (renewal_key,), frozenset({"journey-policy:1"}), frozenset({profile.version})
        )
        delivery = NodeDelivery(db_kernel, tls_client, authority=renewal_auth)
        delivery_worker = DeliveryWorker(db_kernel, delivery, output_provider=LocalObjects(snapshot_root))
        renewal_worker = RenewalWorker(db_kernel, tls_client, delivery.channels, renewal_auth)
        observer = NodeObservation(db_kernel, tls_client)

        stop_workers = Event()
        sweep_lock = Lock()

        def run_workers():
            last_obs = 0.0
            while not stop_workers.is_set():
                try:
                    with sweep_lock:
                        delivery_worker.once(tenant_id)
                except Exception as exc:
                    if not node_down.is_set():
                        report["workerErrors"].append(f"delivery:{type(exc).__name__}:{exc}")
                try:
                    futs = renewal_worker.sweep(tenant_id)
                    for fut in futs:
                        try:
                            fut.result(timeout=3)
                        except Exception as exc:
                            if not node_down.is_set():
                                report["workerErrors"].append(f"renewal:{type(exc).__name__}:{exc}")
                except Exception as exc:
                    if not node_down.is_set():
                        report["workerErrors"].append(f"renewal_sweep:{type(exc).__name__}:{exc}")
                if time.monotonic() - last_obs >= 4.0:
                    try:
                        if not node_down.is_set():
                            poll_resources(observer, node_principal, report)
                    except Exception as exc:
                        if not node_down.is_set():
                            report["workerErrors"].append(f"obs_poll:{type(exc).__name__}:{exc}")
                    try:
                        observer.mark_offline(tenant_id)
                    except Exception as exc:
                        report["workerErrors"].append(f"obs_offline:{type(exc).__name__}:{exc}")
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
                        ctx = browser.new_context(
                            viewport={"width": 1520, "height": 980}, accept_downloads=True
                        )
                        page = ctx.new_page()
                        page.set_default_timeout(25_000)
                        page.on(
                            "pageerror",
                            lambda err, a=actor: report["pageErrors"].append(
                                {"actor": a, "error": str(err)}
                            ),
                        )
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
                        # Sign in to the production build.
                        # =====================================================================
                        for actor in ("requester", "approver1", "approver2"):
                            login_actor(actor, pages[actor])
                        req_page, app1_page, app2_page = (
                            pages["requester"],
                            pages["approver1"],
                            pages["approver2"],
                        )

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

                        hidden_sim = {
                            "분산 복구": req_page.get_by_text("분산 복구").count(),
                            "자연어 요청": req_page.get_by_text("자연어 요청").count(),
                            "배포 후보": req_page.get_by_text("배포 후보").count(),
                        }
                        if any(v > 0 for v in hidden_sim.values()):
                            add_finding(
                                "check4_sim_hidden",
                                "UI_BUG",
                                "운영 빌드에서 모의 화면 텍스트가 노출됨",
                                json.dumps(hidden_sim, ensure_ascii=False),
                            )
                        record_check(
                            "check4_prod_sim_hidden",
                            "PASS" if all(v == 0 for v in hidden_sim.values()) else "FAIL",
                            {"hiddenCounts": hidden_sim},
                            take_shot(req_page, "01_login_prod_hidden.png"),
                        )

                        def api(actor, method, path, body=None):
                            return httpx.request(
                                method,
                                origin + path,
                                json=body,
                                headers={
                                    "Authorization": "Bearer " + jwt_fix.token(actor),
                                    "Idempotency-Key": uuid4().hex,
                                },
                                timeout=15,
                            )

                        def add_neighbour():
                            actor, user = "neighbour", business_id("user")
                            made = api(
                                "requester",
                                "POST",
                                "/v1/projects",
                                {"code": "neighbour-proj-01", "displayName": "이웃 프로젝트"},
                            )
                            assert made.status_code == 201, made.text
                            other = made.json()["projectId"]
                            account = [
                                "tools/provision_account.py",
                                "--tenant",
                                tenant_id,
                                "--user",
                                user,
                                "--issuer",
                                jwt_fix.issuer,
                                "--sub",
                                actor,
                                "--apply",
                                "--reason",
                                "Official CLI neighbour",
                            ]
                            run_cli([*account, "--account-only"], env_extra=op_env)
                            member = api(
                                "requester",
                                "PUT",
                                f"/v1/projects/{other}/members/{user}",
                                {"roleCode": "approver"},
                            )
                            assert member.status_code == 200, member.text
                            run_cli([*account, "--project", other, "--grant", "approve"], env_extra=op_env)
                            assign = [
                                "tools/provision_project_execution.py",
                                "--tenant",
                                tenant_id,
                                "--project",
                                other,
                                "--assign-node",
                                node_id,
                                "--quota-bytes",
                                str(128 * 1024 * 1024),
                                "--cpu-millis",
                                "500",
                                "--memory-bytes",
                                str(128 * 1024 * 1024),
                            ]
                            checked = json.loads(
                                run_cli(
                                    [*assign, "--check"], env_extra=op_env, allowed_codes=(0, 1)
                                ).stdout
                            )
                            assert not checked.get("blockers") and checked.get("confirm"), checked
                            run_cli(
                                [
                                    *assign,
                                    "--apply",
                                    "--confirm",
                                    checked["confirm"],
                                    "--reason",
                                    "Official CLI neighbour node assignment",
                                ],
                                env_extra=op_env,
                            )
                            return actor, other

                        # Create project in UI
                        req_page.get_by_role("button", name="+ 새 프로젝트").click()
                        modal = req_page.locator("[role='dialog'], form").last
                        inputs = modal.locator("input[type='text'], input:not([type])")
                        inputs.nth(0).fill("journey-proj-01")
                        inputs.nth(1).fill("최종 화면 여정 프로젝트")
                        with req_page.expect_response(
                            lambda r: r.url.endswith("/v1/projects") and r.request.method == "POST"
                        ) as created_proj:
                            req_page.get_by_role("button", name="프로젝트 생성", exact=True).click()
                        assert created_proj.value.status == 201, created_proj.value.text()
                        project_id = created_proj.value.json()["projectId"]
                        expect(
                            req_page.get_by_role("button", name="Workspaces (S03)", exact=True)
                        ).to_be_visible(timeout=15_000)

                        for actor, role_code in (
                            ("approver1", "approver"),
                            ("approver2", "approver"),
                        ):
                            resp = httpx.put(
                                f"{origin}/v1/projects/{project_id}/members/{user_ids[actor]}",
                                json={"roleCode": role_code},
                                headers={
                                    "Authorization": "Bearer " + jwt_fix.token("requester"),
                                    "Idempotency-Key": uuid4().hex,
                                },
                                timeout=15,
                            )
                            assert (
                                resp.status_code == 200
                            ), f"Member add {actor} failed: {resp.status_code} {resp.text}"

                        for actor, grant in (
                            ("requester", "request"),
                            ("approver1", "approve"),
                            ("approver2", "approve"),
                        ):
                            pg_res = json.loads(
                                run_cli(
                                    [
                                        "tools/provision_account.py",
                                        "--tenant",
                                        tenant_id,
                                        "--project",
                                        project_id,
                                        "--user",
                                        user_ids[actor],
                                        "--issuer",
                                        jwt_fix.issuer,
                                        "--sub",
                                        actor,
                                        "--grant",
                                        grant,
                                        "--apply",
                                        "--reason",
                                        f"Official CLI project grant {grant}",
                                    ],
                                    env_extra=op_env,
                                ).stdout
                            )
                            assert pg_res["linked"] is True, pg_res
                        record_cli(
                            "07_project_grants",
                            "tools/provision_account.py --project --grant",
                            {"granted": len(actors)},
                        )

                        pe_base = [
                            "tools/provision_project_execution.py",
                            "--tenant",
                            tenant_id,
                            "--project",
                            project_id,
                            "--assign-node",
                            node_id,
                            "--quota-bytes",
                            str(128 * 1024 * 1024),
                            "--cpu-millis",
                            "1500",
                            "--memory-bytes",
                            str(512 * 1024 * 1024),
                        ]
                        pe_chk = json.loads(
                            run_cli([*pe_base, "--check"], env_extra=op_env, allowed_codes=(0, 1)).stdout
                        )
                        assert not pe_chk.get("blockers") and pe_chk.get("confirm"), pe_chk
                        run_cli(
                            [
                                *pe_base,
                                "--apply",
                                "--confirm",
                                pe_chk["confirm"],
                                "--reason",
                                "Official CLI project node assignment",
                            ],
                            env_extra=op_env,
                        )
                        record_cli(
                            "08_project_node_assignment",
                            "tools/provision_project_execution.py",
                            {"assignedNode": True},
                        )

                        # A person of another project that shares this Node, and nothing else.
                        neighbour, neighbour_project = add_neighbour()

                        for actor in ("approver1", "approver2"):
                            login_actor(actor, pages[actor])

                        # Create Workspace -> ready
                        req_page.get_by_role("button", name="Workspaces (S03)", exact=True).click()
                        time.sleep(0.8)
                        ws_btn = req_page.get_by_role("button", name="+ 새 Workspace 생성하기")
                        if ws_btn.count() == 0:
                            ws_btn = req_page.get_by_role("button", name="+ 새 Workspace 생성")
                        ws_btn.first.click()
                        req_page.locator("[role='dialog'], form").last.locator("input").first.fill(
                            "work-journey-01"
                        )
                        with req_page.expect_response(
                            lambda r: r.url.endswith("/workspaces") and r.request.method == "POST"
                        ) as ws_resp:
                            req_page.get_by_role("button", name="Workspace 생성", exact=True).click()
                        assert ws_resp.value.status == 201, ws_resp.value.text()
                        workspace_id = ws_resp.value.json()["workspaceId"]
                        if ws_resp.value.json().get("status") != "ready":
                            retry_ws = req_page.get_by_role("button", name="준비 완료 재시도 (ready 전환)")
                            if retry_ws.count() > 0:
                                retry_ws.first.click()
                        expect(req_page.get_by_text("상태: 준비 완료(ready)")).to_be_visible(timeout=15_000)
                        record_check(
                            "setup_workspace_ready",
                            "PASS",
                            {"projectId": project_id, "workspaceId": workspace_id},
                            take_shot(req_page, "02_workspace_ready.png"),
                        )

                        # Helper to prepare a Studio run
                        def enter_program(file_path, code_text, objective, terminal=False):
                            while req_page.get_by_test_id("studio-remove-file").count() > 0:
                                req_page.get_by_test_id("studio-remove-file").first.click()

                            req_page.get_by_test_id("studio-new-file-path").fill(file_path)
                            req_page.get_by_role("button", name="파일 만들기", exact=True).click()
                            req_page.locator("textarea").first.fill(code_text)
                            req_page.get_by_test_id("studio-run-objective-input").fill(objective)
                            term_cb = req_page.get_by_test_id("studio-start-terminal")

                            term_cb.set_checked(terminal)

                        def studio_prepare_run(
                            file_path: str,
                            code_text: str,
                            objective: str,
                            terminal: bool = False,
                        ) -> tuple[str, str]:
                            req_page.get_by_role("button", name="Workspaces (S03)", exact=True).click()
                            time.sleep(0.3)
                            req_page.get_by_role("button", name="🚀 개발 Studio (통합)", exact=True).click()
                            time.sleep(0.3)
                            ws_pick_btn = req_page.get_by_role(
                                "button", name="워크스페이스 work-journey-01 선택"
                            )
                            if ws_pick_btn.count() == 0:
                                step1_tab = req_page.get_by_test_id("studio-stepper-step-1")
                                if step1_tab.count() > 0:
                                    step1_tab.first.click()
                                    time.sleep(0.4)
                            with req_page.expect_response(lambda r: "/start-readiness" in r.url) as sr:
                                ws_pick_btn.click()
                            assert (
                                sr.value.status == 200 and sr.value.json()["canPrepare"] is True
                            ), sr.value.text()
                            req_page.get_by_role("button", name="다음: 자원 배치 & 노드 검토 →").click()
                            req_page.get_by_test_id("studio-cpu-size").select_option("0.5")
                            req_page.get_by_test_id("studio-memory-size").select_option("0.125")
                            req_page.get_by_role("button", name="다음: 코드 편집 & 실행 설정 →").click()
                            enter_program(file_path, code_text, objective, terminal)

                            with req_page.expect_response(
                                lambda r: r.url.endswith("/start/prepare")
                            ) as prep:
                                req_page.get_by_role(
                                    "button", name="⚡ 실행 준비 요청 (Create + Prepare)"
                                ).click()

                            assert prep.value.status == 201, prep.value.text()
                            pj = prep.value.json()
                            return extract_run_id(prep.value, pj), pj["approval"]["approvalId"]

                        def approve_two_people_strict(approval_id: str, tag: str):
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
                            take_shot(app1_page, f"{tag}_approver1.png")

                            # Approver 2
                            app2_page.get_by_role("button", name="승인 센터", exact=True).click()
                            time.sleep(0.8)
                            ref2 = app2_page.get_by_role("button", name="🔄 새로고침")
                            if ref2.count() > 0:
                                ref2.first.click()
                                time.sleep(0.8)
                            app2_page.get_by_test_id(f"approval-item-{approval_id}").first.click()

                            btn2 = app2_page.get_by_role("button", name="2차 최종 승인 확정", exact=True)
                            expect(btn2).to_be_visible(timeout=15_000)
                            take_shot(app2_page, f"{tag}_approver2_before.png")

                            expect(btn2).to_be_enabled(timeout=15_000)
                            with app2_page.expect_response(lambda r: r.url.endswith("/decision")) as d2:
                                btn2.click()
                            assert d2.value.status == 200, d2.value.text()
                            take_shot(app2_page, f"{tag}_approver2_done.png")

                        def query(stmt, *args):
                            with psycopg.connect(
                                owner_dsn, options="-c default_transaction_read_only=on"
                            ) as c:
                                return c.execute(stmt, args).fetchall()

                        def evidence(run):
                            row = query(
                                """SELECT r.state,d.command_id,d.phase,n.receipt_id,n.envelope
                                         FROM inv.runs r LEFT JOIN inv.execution_deliveries d USING(tenant_id,project_id,run_id)
                                         LEFT JOIN inv.node_stop_receipts n USING(tenant_id,command_id)
                                         WHERE r.run_id=%s""",
                                run,
                            )
                            assert len(row) == 1
                            state, cmd, phase, rid, env = row[0]
                            leases = query(
                                "SELECT resource_id,amount,released_at,stop_receipt FROM inv.resource_leases WHERE run_id=%s",
                                run,
                            )
                            return state, cmd, phase, rid, env, leases

                        def containers(all_=False):
                            return subprocess.check_output(
                                ["docker", "ps", *(["-a"] if all_ else []), "--format", "{{.Names}}"],
                                text=True,
                            ).splitlines()

                        def name(cmd):
                            return (
                                "inv-"
                                + hashlib.sha256(f"{tenant_id}:{node_id}:{cmd}".encode()).hexdigest()[:48]
                            )

                        def until(fn, seconds=25):
                            end = time.monotonic() + seconds
                            while time.monotonic() < end:
                                if fn():
                                    return
                                req_page.wait_for_timeout(250)
                            raise AssertionError("bounded observation expired")

                        def waiting_is_explained(run):
                            """The waiting screen, a reader's Node screen and a neighbour's answer."""
                            why = req_page.get_by_test_id("studio-wait-reason")
                            expect(why).to_have_attribute("data-reason", "node_slots_full", timeout=10_000)
                            expect(why).to_contain_text("이 프로젝트의 실행이 이 노드의 동시 실행 자리를 모두 쓰고 있습니다.")
                            expect(why).to_contain_text("이 프로젝트가 쓰는 자리 2 / 노드 한도 2")
                            take_shot(req_page, "overflow-reason.png")

                            app2_page.get_by_role("button", name="Nodes 인벤토리", exact=True).click()
                            expect(app2_page.get_by_test_id(f"node-slots-{node_id}")).to_contain_text(
                                "동시 실행 한도 2 · 이 프로젝트가 쓰는 자리 2", timeout=10_000
                            )
                            take_shot(app2_page, "node-slots.png")

                            seen = api(neighbour, "GET", f"/v1/projects/{neighbour_project}/node-slots")
                            assert seen.status_code == 200, seen.text
                            assert seen.json()["nodes"] == [{"nodeId": node_id, "limit": 2, "usedByProject": 0}]
                            private = [project_id, workspace_id, "UI "]
                            for known in query("SELECT run_id,command_id FROM inv.execution_deliveries"):
                                private += [str(value) for value in known]
                            assert run in private and not [v for v in private if v in seen.text]
                            for path in ("node-slots", f"runs/{run}/result"):
                                refused = api(neighbour, "GET", f"/v1/projects/{project_id}/{path}")
                                assert refused.status_code == 403, (path, refused.status_code)
                                assert run not in refused.text
                            refused = api(neighbour, "GET", f"/v1/projects/{neighbour_project}/runs/{run}/result")
                            assert refused.status_code in (403, 404) and "waiting" not in refused.text
                            record_check(
                                "waiting_reason_and_slots",
                                "PASS",
                                dict(reason="node_slots_full", usedByProject=2, limit=2, neighbourSeesNoOtherUse=True),
                            )

                        def cancelled_terminal():
                            """A cancelled program is never called ended while the server is still asked."""
                            code = "import time\nprint('terminal-ready', flush=True)\ntime.sleep(80)\n"
                            run, approval = studio_prepare_run("scripts/run_demo.py", code, "UI terminal", True)
                            approve_two_people_strict(approval, "terminal")
                            req_page.get_by_role("button", name="승인 상태 다시 확인", exact=True).click()
                            expect(req_page.get_by_test_id("studio-start-approval-status")).to_contain_text(
                                "approved", timeout=15000
                            )
                            with req_page.expect_response(lambda r: r.url.endswith("/start/enqueue")) as en:
                                req_page.get_by_role(
                                    "button", name="승인된 작업 시작 접수", exact=True
                                ).click()
                            assert en.value.status == 202, en.value.text()
                            expect(req_page.get_by_test_id("web-terminal-container")).to_contain_text(
                                "terminal-ready", timeout=30_000
                            )
                            req_page.evaluate(
                                """() => {
                                  window.closeTexts = [];
                                  new MutationObserver(() => {
                                    const text = document.querySelector(
                                      '[data-testid="terminal-close-diagnostic"]')?.textContent;
                                    if (text && window.closeTexts.at(-1) !== text) window.closeTexts.push(text);
                                  }).observe(document.body, { subtree: true, childList: true, characterData: true });
                                }"""
                            )
                            version = api(
                                "requester", "GET", f"/v1/projects/{project_id}/runs/{run}/result"
                            ).json()["version"]
                            cancel = api(
                                "requester",
                                "POST",
                                f"/v1/projects/{project_id}/runs/{run}/cancel",
                                {"expectedVersion": version},
                            )
                            assert cancel.status_code == 200, cancel.text
                            closed = req_page.get_by_test_id("terminal-close-diagnostic")
                            expect(closed).to_contain_text("실행이 취소되었습니다", timeout=30_000)
                            texts = req_page.evaluate("window.closeTexts")
                            print("TERMINAL", json.dumps(texts, ensure_ascii=False), flush=True)
                            assert texts and not [t for t in texts if "프로그램이 끝났습니다" in t], texts
                            until(lambda: evidence(run)[2] == "stopped", 40)
                            take_shot(req_page, "terminal-cancelled.png")
                            record_check("terminal_cancel_wording", "PASS", dict(texts=texts))

                        def launch(tag, seconds, overflow=False):
                            print("PREPARE", tag, flush=True)
                            code = f"import time\nfrom pathlib import Path\nprint('start-{tag}',flush=True)\ntime.sleep({seconds})\nPath('outputs').mkdir(exist_ok=True)\nPath('outputs/result.txt').write_text('result-{tag}')\n"
                            run, ap = studio_prepare_run("scripts/run_demo.py", code, "UI " + tag)
                            approve_two_people_strict(ap, tag)
                            req_page.get_by_role("button", name="승인 상태 다시 확인", exact=True).click()
                            expect(req_page.get_by_test_id("studio-start-approval-status")).to_contain_text(
                                "approved", timeout=15000
                            )
                            with req_page.expect_response(lambda r: r.url.endswith("/start/enqueue")) as en:
                                req_page.get_by_role(
                                    "button", name="승인된 작업 시작 접수", exact=True
                                ).click()
                            print("ENQUEUE", tag, en.value.status, flush=True)
                            if overflow:
                                req_page.wait_for_timeout(900)
                                req_page.get_by_role("button", name="🔄 상태 새로고침").click()
                                expect(
                                    req_page.get_by_test_id("studio-execution-status-badge")
                                ).to_have_text("SCHEDULED")

                                take_shot(req_page, tag + ".png")
                                assert en.value.status == 202
                                state, cmd, phase, rid, env, leases = evidence(run)
                                print(
                                    "WAITING",
                                    state,
                                    phase,
                                    len(leases),
                                    req_page.get_by_test_id("studio-execution-status-badge").inner_text(),
                                    flush=True,
                                )
                                assert (
                                    state == "scheduled"
                                    and phase == "queued"
                                    and not rid
                                    and len(leases) == 2
                                    and name(cmd) not in containers(True)
                                )
                                record_check(
                                    tag + "_wait",
                                    "PASS",
                                    dict(
                                        state=state,
                                        phase=phase,
                                        ui=req_page.get_by_test_id(
                                            "studio-execution-status-badge"
                                        ).inner_text(),
                                        notStarted=True,
                                    ),
                                )
                            else:
                                assert en.value.status == 202
                                until(
                                    lambda: evidence(run)[0] == "running"
                                    and name(evidence(run)[1]) in containers()
                                )
                                assert len([l for l in evidence(run)[5] if l[2] is None]) == 2
                                print("LIVE", tag, run, flush=True)
                            return run

                        def detail(run):
                            req_page.get_by_role("button", name="Runs 실행", exact=True).click()
                            expect(req_page.get_by_text(run).first).to_be_visible(timeout=15000)
                            req_page.get_by_text(run).first.click()

                        def finished(run, tag, target):
                            until(lambda: evidence(run)[0] == target and evidence(run)[4] is not None, 100)
                            state, cmd, phase, rid, env, leases = evidence(run)
                            print(
                                "FINAL",
                                tag,
                                state,
                                phase,
                                env["reason"],
                                env["exitCode"],
                                env["processStarted"],
                                len(leases),
                                flush=True,
                            )
                            until(lambda: evidence(run)[2] == "stopped")
                            assert env["processStarted"] and env["reason"] == (
                                "cancelled" if target == "cancelled" else "exited"
                            )
                            assert len(leases) == 2 and all(l[2] and l[3] == rid for l in leases)
                            until(lambda: name(cmd) not in containers(True))
                            if target == "succeeded":
                                assert env["exitCode"] == 0
                                detail(run)
                            expect(req_page.get_by_test_id("run-detail-status-badge")).to_have_text(
                                target.upper(), timeout=20000
                            )
                            msg = req_page.get_by_test_id("run-stop-receipt")
                            expect(msg).to_be_visible(timeout=15000)
                            if target == "cancelled":
                                assert env["exitCode"] in (143, 137)

                                expect(msg).to_contain_text(
                                    "종료 코드 " + str(env["exitCode"]), timeout=10000
                                )
                            print("UI", tag, msg.inner_text(), flush=True)
                            take_shot(req_page, tag + "-done.png")
                            if target == "succeeded":
                                req_page.get_by_test_id("tab-artifacts").click()
                                with req_page.expect_download(timeout=20000) as dl:
                                    req_page.get_by_test_id("download-artifact-outputs/result.txt").click()
                                assert Path(dl.value.path()).read_text() == "result-" + tag
                                print("RESULT", tag, "verified", flush=True)
                            record_check(
                                tag,
                                "PASS",
                                dict(
                                    state=state,
                                    receipt=env["reason"],
                                    released=len(leases),
                                    containerGone=True,
                                ),
                            )

                        def busy_with_a_neighbour():
                            """One place taken by each project: the third start learns only that none is left."""
                            for actor, role, grant in (
                                ("requester", None, "request"),
                                ("approver1", "approver", "approve"),
                                ("approver2", "approver", "approve"),
                            ):
                                if role:
                                    joined = api(
                                        "requester",
                                        "PUT",
                                        f"/v1/projects/{neighbour_project}/members/{user_ids[actor]}",
                                        {"roleCode": role},
                                    )
                                    assert joined.status_code == 200, joined.text
                                run_cli(
                                    [
                                        "tools/provision_account.py",
                                        "--tenant",
                                        tenant_id,
                                        "--project",
                                        neighbour_project,
                                        "--user",
                                        user_ids[actor],
                                        "--issuer",
                                        jwt_fix.issuer,
                                        "--sub",
                                        actor,
                                        "--grant",
                                        grant,
                                        "--apply",
                                        "--reason",
                                        "Official CLI neighbour grant",
                                    ],
                                    env_extra=op_env,
                                )
                            def look_at(project):
                                for page in (req_page, app1_page, app2_page):
                                    page.get_by_test_id("project-selector").first.select_option(project)

                            for actor in actors:
                                login_actor(actor, pages[actor])
                            look_at(neighbour_project)
                            req_page.get_by_role("button", name="Workspaces (S03)", exact=True).click()
                            req_page.get_by_role("button", name=re.compile("새 Workspace 생성")).first.click()
                            req_page.locator("[role='dialog'], form").last.locator("input").first.fill(
                                "work-journey-01"
                            )
                            with req_page.expect_response(
                                lambda r: r.url.endswith("/workspaces") and r.request.method == "POST"
                            ) as made:
                                req_page.get_by_role("button", name="Workspace 생성", exact=True).click()
                            assert made.value.status == 201, made.value.text()
                            expect(req_page.get_by_text("상태: 준비 완료(ready)")).to_be_visible(timeout=15_000)
                            theirs = launch("neighbour", 80)
                            look_at(project_id)
                            ours = launch("own", 80)
                            waiting = launch("busy", 3, True)
                            why = req_page.get_by_test_id("studio-wait-reason")
                            expect(why).to_have_attribute("data-reason", "node_busy", timeout=10_000)
                            expect(why).to_contain_text("지금 이 노드에 시작할 자리가 없습니다.")
                            shown = why.inner_text()
                            assert not [w for w in ("한도", "나머지", "다른", "프로젝트") if w in shown], shown
                            take_shot(req_page, "busy-reason.png")
                            assert evidence(theirs)[0] == evidence(ours)[0] == "running"
                            answer = api("requester", "GET", f"/v1/projects/{project_id}/runs/{waiting}/result")
                            found = answer.json()["waiting"]
                            assert (found["reason"], found["slots"]) == ("node_busy", None), found
                            assert not [
                                v
                                for v in (theirs, str(evidence(theirs)[1]), neighbour_project)
                                if v in answer.text
                            ]
                            slots = api("requester", "GET", f"/v1/projects/{project_id}/node-slots").json()
                            assert slots["nodes"] == [{"nodeId": node_id, "limit": 2, "usedByProject": 1}]
                            print("BUSY", shown, flush=True)
                            for project, run in (
                                (project_id, waiting),
                                (project_id, ours),
                                (neighbour_project, theirs),
                            ):
                                version = api("requester", "GET", f"/v1/projects/{project}/runs/{run}/result")
                                stopped = api(
                                    "requester",
                                    "POST",
                                    f"/v1/projects/{project}/runs/{run}/cancel",
                                    {"expectedVersion": version.json()["version"]},
                                )
                                assert stopped.status_code == 200, stopped.text
                            until(lambda: all(evidence(r)[2] == "stopped" for r in (waiting, ours, theirs)), 40)
                            record_check(
                                "busy_with_a_neighbour", "PASS", dict(reason="node_busy", slots=None)
                            )

                        try:
                            prepare_posts = []

                            def observe_prepare(request):
                                if request.method == "POST" and urlsplit(request.url).path.endswith(
                                    "/start/prepare"
                                ):
                                    prepare_posts.append(request)

                            req_page.on("request", observe_prepare)
                            from card25_stop_attempts import open_detail, slots, stop_views
                            contexts["cancel"] = browser.new_context(viewport={"width": 1520, "height": 980})
                            cancel_page = contexts["cancel"].new_page()
                            cancel_page.on("pageerror", lambda err: report["pageErrors"].append(str(err)))
                            login_actor("requester", cancel_page)
                            run = launch("cancel", 80)
                            result_url = origin + f"/v1/projects/{project_id}/runs/{run}/result"
                            req_page.get_by_role("button", name="🔄 상태 새로고침").click()
                            expect(req_page.get_by_test_id("studio-execution-status-badge")).to_have_text("RUNNING")
                            open_detail(cancel_page, run)
                            open_detail(app1_page, run)
                            before = slots(app2_page, origin, project_id, node_id, 1)
                            take_shot(app2_page, "slots-before.png")
                            cancel_page.get_by_role("button", name="⛔ Run 취소 (S04)").click()
                            command = str(evidence(run)[1])
                            assert name(evidence(run)[1]) in containers()
                            # Hold the test worker between sweeps. The real API still owns cancellation and receipt handling.
                            with sweep_lock:
                                with cancel_page.expect_response(lambda r: r.url == result_url[:-6] + "cancel" and r.request.method == "POST") as cancel:
                                    cancel_page.get_by_role("button", name="즉시 취소 실행").click()
                                print("CANCEL", cancel.value.status, flush=True)
                                assert cancel.value.status == 200
                                pending = stop_views(req_page, cancel_page, app1_page, result_url, run, command, False, take_shot)
                                assert evidence(run)[3] is None
                            until(lambda: evidence(run)[2] == "stopped", 40)
                            confirmed = stop_views(req_page, cancel_page, app1_page, result_url, run, command, True, take_shot)
                            after = slots(app2_page, origin, project_id, node_id, 0)
                            take_shot(app2_page, "slots-after.png")
                            record_check("card25_slot_drop", "PASS", dict(run=run, before=before, after=after))
                            record_check("card25_stop_observations", "PASS", dict(run=run, pending=pending, confirmed=confirmed,
                                         evidenceConfirmationMet=confirmed["explicitConfirmation"]))
                            print("EVIDENCE_STOP", json.dumps(dict(pending=pending, confirmed=confirmed), ensure_ascii=False), flush=True)
                            assert pending["badge"] == confirmed["offlineBadge"] == "정지 확인 중"
                            assert "마지막으로 읽은 값" in confirmed["offlineAlert"]
                            assert confirmed["openBadge"] == confirmed["badge"] == "정지 확인됨"
                            cancel_page.close()
                            detail(run)
                            finished(run, "cancel", "cancelled")

                            a = launch("alpha", 60)
                            b = launch("beta", 55)

                            def overlap(n):
                                active = containers()
                                assert all(
                                    name(evidence(r)[1]) in active and evidence(r)[0] == "running"
                                    for r in (a, b)
                                )
                                resources = query(
                                    "SELECT resource_id,sum(amount) FROM inv.resource_leases WHERE released_at IS NULL GROUP BY resource_id"
                                )
                                assert dict(resources) == {
                                    cpu_res_id: n * 500,
                                    mem_res_id: n * 134217728,
                                }, resources
                                print("OVERLAP 2 containers, reserved", n * 500, n * 128, flush=True)

                            overlap(2)
                            third = launch("overflow", 3, True)
                            waiting_is_explained(third)
                            overlap(3)

                            # Count the known successful requests first so a broken observer cannot pass.
                            assert len(prepare_posts) == 4  # cancel, alpha, beta, overflow

                            def active_leases():
                                return query(
                                    "SELECT lease_id,run_id,resource_id,amount FROM inv.resource_leases "
                                    "WHERE released_at IS NULL ORDER BY lease_id"
                                )

                            reserved = active_leases()
                            assert len(reserved) == 6 and {row[1] for row in reserved} == {a, b, third}
                            req_page.get_by_role("button", name="Workspaces (S03)", exact=True).click()
                            req_page.get_by_role("button", name="🚀 개발 Studio (통합)", exact=True).click()
                            btn = req_page.get_by_role("button", name="워크스페이스 work-journey-01 선택")
                            if not btn.count():
                                req_page.get_by_test_id("studio-stepper-step-1").click()
                            with req_page.expect_response(lambda r: "/start-readiness" in r.url) as sr:
                                btn.click()
                            print(
                                "FOURTH readiness",
                                sr.value.status,
                                sr.value.json()["canPrepare"],
                                "resource_ceiling_reached" in sr.value.json()["blockedBy"],
                                flush=True,
                            )
                            assert (
                                sr.value.status == 200
                                and sr.value.json()["canPrepare"] is False
                                and "resource_ceiling_reached" in sr.value.json()["blockedBy"]
                            )
                            req_page.get_by_role("button", name="다음: 자원 배치 & 노드 검토 →").click()
                            step = req_page.get_by_role("button", name="다음: 코드 편집 & 실행 설정 →")
                            expect(step).to_be_enabled()
                            take_shot(req_page, "fourth-resource.png")

                            step.click()
                            # A missing file or an unsupported program also disables preparation.
                            source = "print('fourth')\n"
                            enter_program("scripts/run_demo.py", source, "UI fourth")
                            expect(req_page.locator("textarea").first).to_have_value(source)
                            expect(req_page.get_by_test_id("studio-start-program-missing")).to_have_count(0)
                            reason = req_page.get_by_test_id("studio-start-readiness-blocked")
                            expect(reason).to_be_visible()
                            expect(reason).to_contain_text(
                                "프로젝트에 허용된 자원을 모두 쓰고 있습니다. (resource_ceiling_reached)"
                            )
                            prepare = req_page.get_by_test_id("studio-run-prepare-button")
                            expect(prepare).to_be_visible()
                            expect(prepare).to_be_disabled()
                            # Exercise the disabled control without Playwright waiting for it to become enabled.
                            prepare.hover()
                            req_page.mouse.down()
                            req_page.mouse.up()
                            take_shot(req_page, "fourth-block.png")
                            expect(prepare).to_be_disabled()
                            overlap(3)
                            assert active_leases() == reserved
                            assert len(prepare_posts) == 4
                            print("FOURTH blocked, no additional prepare POST, same six leases", flush=True)
                            until(lambda: evidence(third)[2] == "stopped", 45)
                            state, cmd, phase, rid, env, leases = evidence(third)
                            assert (
                                state == "failed"
                                and not env["processStarted"]
                                and env["reason"] == "not_started"
                            )
                            assert len(leases) == 2 and all(l[2] and l[3] == rid for l in leases)
                            assert name(cmd) not in containers(True)
                            assert query(
                                "SELECT count(*) FROM inv.evidence WHERE run_id=%s AND envelope->>'action'='before-execution.start-authority-lost'",
                                third,
                            ) == [(1,)]
                            record_check(
                                "fourth_blocked",
                                "PASS",
                                dict(
                                    reason="resource_ceiling_reached",
                                    preparePosts=0,
                                    activeLeases=len(reserved),
                                ),
                            )
                            finished(a, "alpha", "succeeded")
                            req_page.get_by_role("button", name="Workspaces (S03)", exact=True).click()
                            finished(b, "beta", "succeeded")
                            req_page.get_by_role("button", name="Workspaces (S03)", exact=True).click()

                            assert query(
                                "SELECT count(*) FROM inv.resource_leases WHERE released_at IS NULL"
                            ) == [(0,)]
                            assert len(prepare_posts) == 4
                            req_page.remove_listener("request", observe_prepare)
                            print("ZERO ACTIVE LEASES", flush=True)
                            cancelled_terminal()
                            busy_with_a_neighbour()

                        except Exception:
                            take_shot(req_page, "failure.png")
                            print("SCREEN", req_page.locator("body").inner_text()[-850:], flush=True)
                            raise
                    finally:
                        for ctx in contexts.values():
                            ctx.close()
                        browser.close()
        finally:
            stop_workers.set()
            worker_thread.join(timeout=15)
            renewal_worker.close()

        failed_checks = {k: v["status"] for k, v in report["checks"].items() if v["status"] != "PASS"}
        report["status"] = (
            "PASS"
            if not failed_checks
            and not report["findings"]
            and not report["pageErrors"]
            and not report["workerErrors"]
            else "FAIL_WITH_FINDINGS"
        )

        assert not report["pageErrors"], f"Browser page errors: {report['pageErrors']}"
        assert not report["workerErrors"], f"Worker errors: {report['workerErrors']}"
        assert (
            not failed_checks and not report["findings"]
        ), f"Journey finished with failed checks={failed_checks} and findings={json.dumps(report['findings'], ensure_ascii=False)}"
    except Exception as exc:
        if "status" not in report:
            report["status"] = "ERROR"
        report["error"] = type(exc).__name__
        raise
    finally:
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
