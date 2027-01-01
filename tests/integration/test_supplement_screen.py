from __future__ import annotations

import base64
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
import pytest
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
        os.getenv("INV_SUPPLEMENT_SCREEN_PROOF") != "1"
        or sys.platform != "linux"
        or os.getenv("GITHUB_ACTIONS") != "true"
        or not os.getenv("INV_TEST_OBJECT_STORE")
        or os.getenv("INV_RUN_NODE_TESTS") != "1",
        reason="Linux disposable runner with real Go inv-node + MinIO required",
    ),
]

DIST_DIR = ROOT / "apps" / "web" / "dist"
OUT_DIR = ROOT / ".work" / "supplement-screen"
SHOT_DIR = OUT_DIR / "screenshots"


from test_fabric_screen_proof import (
    run_cli,
    multi_actor_synthetic_idp,
    mount_prod_spa,
    served_prod_app,
    free_port,
    start_inv_node,
    extract_run_id,
    DEMO_PROGRAM,
)

PART = 16 * 1024 * 1024
# Keep the independent byte check below the native directory-picker threshold.
# Chromium can emit a download event for this size without an OS dialog.
PART_COUNT = 7
LIMIT = PART * (PART_COUNT - 1) + 12445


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


def ask(page, operation, node=None):
    from playwright.sync_api import expect

    page.get_by_test_id("containment-operation").select_option(operation)
    if node:
        page.get_by_test_id("containment-node").select_option(node)
    if operation == "quarantine":
        page.get_by_test_id("quarantine-interval").select_option("stop-not-confirmed")
    with page.expect_response(
        lambda r: r.request.method == "POST" and r.url.endswith("/containment-approvals")
    ) as response:
        page.get_by_test_id("containment-propose").click()
    assert response.value.status == 201, response.value.text()
    # The previous request stays on screen until the page has drawn the new one.
    approval_id = response.value.json()["approvalId"]
    expect(page.get_by_test_id("containment-approval-id")).to_have_text(approval_id)
    return approval_id


def open_approval(page, approval_id):
    page.get_by_test_id("containment-lookup-id").fill(approval_id)
    page.get_by_test_id("containment-lookup").click()


def pick(page, approval_id):
    """An approver finds the request in the server's list; nobody passes a number along."""
    page.get_by_test_id(f"containment-open-{approval_id}").click(timeout=15_000)


def vote(page, approval_id, decision="approve"):
    pick(page, approval_id)
    page.get_by_test_id("containment-challenge").click()
    with page.expect_response(lambda r: r.url.endswith("/decision")) as response:
        page.get_by_test_id(f"containment-{decision}").click()
    assert response.value.status == 200, response.value.text()


def execute(page, suffix, status):
    button = page.get_by_test_id("containment-execute")
    button.wait_for()  # The requester's page notices the second vote by itself.
    with page.expect_response(lambda r: r.request.method == "POST" and r.url.endswith(suffix)) as response:
        button.click()
    assert response.value.status == status, response.value.text()


def progress(page, state):
    from playwright.sync_api import expect

    expect(page.get_by_test_id("containment-progress")).to_have_attribute("data-state", state, timeout=15_000)


def watch(page):
    seen = []
    page.on(
        "request",
        lambda r: (
            seen.append(f'{r.method} {r.url.split("/storage")[-1]}')
            if "/storage/" in r.url and r.method != "GET"
            else None
        ),
    )
    return seen


def sent_parts(seen):
    return [int(call.rsplit("/", 1)[1]) for call in seen if call.startswith("PUT ")]


def stop_after_first_part(page, path):
    """Press the screen's own stop button the moment part 0 is answered; loopback is that fast."""
    page.evaluate(
        """() => new PerformanceObserver((list, observer) => {
      if (!list.getEntries().some((entry) => entry.name.endsWith('/parts/0'))) return;
      observer.disconnect();
      document.querySelector('[data-testid="user-upload-stop"]').click();
    }).observe({ entryTypes: ['resource'] })"""
    )
    page.get_by_test_id("user-file-input").set_input_files(path)
    page.get_by_test_id("user-upload-resume").wait_for()


def test_supplement_screen(monkeypatch, tmp_path):
    """Isolated real browser, APIs, PG16 and Go worker. In-process PKCE issuer with signed test identities."""
    from playwright.sync_api import expect, sync_playwright

    SHOT_DIR.mkdir(parents=True, exist_ok=True)
    report: dict = {
        "schemaVersion": "real-fabric-screen:1",
        "sourceSha": os.getenv("GITHUB_SHA", "local"),
        "operationalAcceptance": False,
        "fixture": "lan_pilot init/enroll + createuser, signed disposable PKCE identities, no SQL fixtures",
        "cliSteps": [],
        "checks": {},
        "findings": [],
        "pageErrors": [],
        "workerErrors": [],
        "observationsAskedAgain": {"409": 0, "503": 0, "exhausted": 0},
        "workerErrorKinds": [],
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

    daemon_holder = {"proc": None}
    node_down = Event()
    try:
        from cryptography import x509
        from cryptography.x509.oid import NameOID

        state = tmp_path / "pilot"
        addr = subprocess.check_output(
            ["docker", "network", "inspect", "bridge", "-f", "{{(index .IPAM.Config 0).Gateway}}"], text=True
        ).strip()
        pilot = ["tools/lan_pilot.py", "--state", str(state)]
        run_cli(
            [*pilot, "init", "--server-ip", addr, "--node-ip", addr, "--allow-server-node-colocation"],
            env_extra={},
            timeout=240,
        )
        data = json.loads((state / "private-state.json").read_text())
        tenant_id, epoch_id, node_id = data["tenantId"], data["epoch"], data["nodeId"]
        owner_dsn, runtime_dsn = data["adminDSN"], data["runtimeDSN"]
        pwd = secrets.token_hex(20)
        subprocess.run(
            [
                "docker",
                "exec",
                "-i",
                data["container"],
                "createuser",
                "-U",
                "postgres",
                "-P",
                "--role=postgres",
                "-g",
                "inv_app",
                "screen_business",
            ],
            input=(pwd + "\n") * 2,
            text=True,
            check=True,
        )
        biz_dsn = "postgresql+psycopg://screen_business:" + pwd + "@127.0.0.1:55440/saintvision_lan"
        record_cli("pilot", "lan_pilot init + createuser", {"head": True})
        node_listen = f"{addr}:{data['nodePort']}"
        cpu_res_id = new_id("res")
        mem_res_id = new_id("res")
        issuer = f"https://synthetic-idp.invalid/{tenant_id}"
        node_dir = tmp_path / "node"
        node_dir.mkdir(mode=0o700)
        state_dir = node_dir / "state"
        state_dir.mkdir(mode=0o700)
        signing_key = Ed25519PrivateKey.generate()
        renewal_key = Ed25519PrivateKey.generate()
        pub_key_file = node_dir / "public.key"
        pub_key_file.write_bytes(signing_key.public_key().public_bytes_raw())

        node_principal = NodePrincipal(tenant_id, node_id)
        key = Ed25519PrivateKey.generate()
        csr = (
            x509.CertificateSigningRequestBuilder()
            .subject_name(x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, node_id)]))
            .sign(key, None)
        )
        (state / "csr.pem").write_bytes(csr.public_bytes(Encoding.PEM))
        (state / "node.key").write_bytes(key.private_bytes(Encoding.PEM, PrivateFormat.PKCS8, NoEncryption()))
        (state / "node.key").chmod(0o600)
        run_cli([*pilot, "enroll", "--csr", str(state / "csr.pem")], env_extra={})
        server_files = dict(
            ca_file=state / "ca.pem", certificate_file=state / "public/node-cert.pem", key_file=state / "node.key"
        )
        client_files = dict(
            ca_file=state / "ca.pem", certificate_file=state / "control-cert.pem", key_file=state / "control-key.pem"
        )
        control_fp = hashlib.sha256(
            x509.load_pem_x509_certificate(client_files["certificate_file"].read_bytes()).public_bytes(Encoding.DER)
        ).hexdigest()
        peer_policy = node_dir / "peer-policy.json"
        peer_policy.write_text(
            json.dumps(
                {
                    "version": 1,
                    "tenantId": tenant_id,
                    "nodeId": node_id,
                    "recoveryEpoch": epoch_id,
                    "expiresAt": (datetime.now(timezone.utc) + timedelta(hours=1)).isoformat(),
                    "clientFingerprints": [control_fp],
                }
            ),
            encoding="utf-8",
        )
        peer_policy.chmod(0o600)

        limits_doc = {
            "protocols": [1, 2],
            "maxConcurrent": 1,
            "totalCpuMillis": 1000,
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

        # CLI 2: Accounts (requester, approver1, approver2, request_only, other_approver)
        actors = ("requester", "approver1", "approver2", "request_only", "other_approver")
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

        # CLI 3: Operator & business admin grants (including can_git for requester & can_approve for approver1/2)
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
                    [*base, "--apply", "--confirm", chk["confirm"], "--reason", f"Official CLI grant {perm}"],
                    env_extra=op_env,
                ).stdout
            )
            assert app["applied"] is True and perm in app["after"], app

        grant_op("requester", "users.manage")
        grant_op("requester", "resources.manage")

        grant_op("requester", "can_resume", str(uuid4()))
        grant_op("requester", "can_contain")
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
                    str(LIMIT),
                    "--max-active",
                    "1",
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
                str(LIMIT),
                "--max-active",
                "1",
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
        record_cli("04_upload_limits", "tools/provision_upload_limits.py + maintain_user_uploads.py", {"errors": 0})

        # Fresh registration uses the built-in observed-node link.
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
        res_args = ["--cpu-id", cpu_res_id, "--cpu", "1000", "--memory-id", mem_res_id, "--memory", str(1024**3)]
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
        lim_chk = json.loads(run_cli([*ne_base, "--limits", str(limits_copy), "--check"], env_extra=op_env).stdout)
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
        record_cli("06_node_resources_and_limits", "tools/provision_node_execution.py", {"maxLeaseWindowSeconds": 50})
        monkeypatch.setenv("INV_API_CONFIG", str(api_config_path))
        monkeypatch.setenv("INV_RUNTIME_DSN", runtime_dsn)
        monkeypatch.setenv("INV_RECOVERY_EPOCH", epoch_id)
        monkeypatch.setenv("INV_BUSINESS_DSN", biz_dsn)

        try:
            app = create_app()
        except RuntimeError as exc:
            why = exc.__context__
            if why:
                print(
                    "configuration stage",
                    type(why).__name__,
                    [(Path(f.filename).name, f.lineno) for f in traceback.extract_tb(why.__traceback__)][-6:],
                )
            raise
        mount_prod_spa(app)

        db_kernel = Database(runtime_dsn, recovery_epoch=epoch_id)
        tls_client = NodeTLSClient(**{k: str(v) for k, v in client_files.items()})
        renewal_auth = RenewalAuthority((renewal_key,), frozenset({"journey-policy:1"}), frozenset({profile.version}))
        delivery = NodeDelivery(db_kernel, tls_client, authority=renewal_auth)
        delivery_worker = DeliveryWorker(db_kernel, delivery, output_provider=LocalObjects(snapshot_root))
        renewal_worker = RenewalWorker(db_kernel, tls_client, delivery.channels, renewal_auth)
        observer = NodeObservation(db_kernel, tls_client)

        stop_workers = Event()

        def worker_error(stage, exc):
            report["workerErrors"].append(f"{stage}:{type(exc).__name__}:{exc}")
            # The published report keeps what kind of error it was, but not its text.
            report["workerErrorKinds"].append(
                {
                    "stage": stage,
                    "type": type(exc).__name__,
                    "code": getattr(exc, "code", None),
                    "status": getattr(exc, "status", None),
                }
            )

        # The product has one observing worker. A second poll of the same Node that overlaps it makes the kernel
        # refuse the one that began first and ended last, so the two callers here take turns.
        observing = Lock()

        def observe():
            with observing:
                poll_resources(observer, node_principal, report)

        def run_workers():
            last_obs = 0.0
            while not stop_workers.is_set():
                try:
                    delivery_worker.once(tenant_id)
                except Exception as exc:
                    if not node_down.is_set():
                        worker_error("delivery", exc)
                try:
                    futs = renewal_worker.sweep(tenant_id)
                    for fut in futs:
                        try:
                            fut.result(timeout=3)
                        except Exception as exc:
                            if not node_down.is_set():
                                worker_error("renewal", exc)
                except Exception as exc:
                    if not node_down.is_set():
                        worker_error("renewal_sweep", exc)
                if time.monotonic() - last_obs >= 4.0:
                    try:
                        if not node_down.is_set():
                            observe()
                    except Exception as exc:
                        if not node_down.is_set():
                            worker_error("obs_poll", exc)
                    try:
                        observer.mark_offline(tenant_id)
                    except Exception as exc:
                        worker_error("obs_offline", exc)
                    last_obs = time.monotonic()
                stop_workers.wait(0.25)

        worker_thread = Thread(target=run_workers, daemon=True)
        worker_thread.start()

        try:
            with served_prod_app(app, port), multi_actor_synthetic_idp(jwt_fix, origin) as idp_for:

                def api(method, path, body=None, actor="requester"):
                    r = httpx.request(
                        method,
                        origin + "/v1/" + path,
                        json=body,
                        headers={"Authorization": "Bearer " + jwt_fix.token(actor), "Idempotency-Key": uuid4().hex},
                    )
                    assert r.is_success, (path, r.status_code, r.text[:400])
                    return r.json()

                gate = api("GET", "operations/kill-switch")
                intent = dict(expectedVersion=gate["version"], reasonCode="maintenance")
                root = "operations/containment-approvals"
                aid = api("POST", root, dict(**intent, operation="clear", nodeId=None))["approvalId"]
                for voter in ("approver1", "approver2"):
                    challenge = api("POST", root + "/" + aid + "/challenge", {}, voter)
                    api("POST", root + "/" + aid + "/decision", dict(**challenge, decision="approve"), voter)
                api("POST", "operations/kill-switch/clear", dict(**intent, approvalId=aid))
                with sync_playwright() as p:
                    browser = p.chromium.launch(headless=True)
                    contexts = {}
                    pages = {}
                    for actor in ("requester", "approver1", "approver2"):
                        ctx = browser.new_context(viewport={"width": 1520, "height": 980}, accept_downloads=True)
                        page = ctx.new_page()
                        page.set_default_timeout(25_000)
                        page.on(
                            "pageerror",
                            lambda err, a=actor: report["pageErrors"].append({"actor": a, "error": str(err)}),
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
                        expect(req_page.get_by_role("button", name="Workspaces (S03)", exact=True)).to_be_visible(
                            timeout=15_000
                        )

                        for actor, role_code in (
                            ("approver1", "approver"),
                            ("approver2", "approver"),
                            ("request_only", "operator"),
                            ("other_approver", "approver"),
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
                            assert resp.status_code == 200, f"Member add {actor} failed: {resp.status_code} {resp.text}"

                        for actor, grant in (
                            ("requester", "request"),
                            ("approver1", "approve"),
                            ("approver2", "approve"),
                            ("request_only", "request"),
                            ("other_approver", "approve"),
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
                        record_cli("07_project_grants", "tools/provision_account.py --project --grant", {"granted": 5})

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
                            "1000",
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
                            "08_project_node_assignment", "tools/provision_project_execution.py", {"assignedNode": True}
                        )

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
                            for ex_path, ex_content in extra_files or []:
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
                                    record_check(
                                        "check4_studio_resume_unsupported",
                                        "PASS",
                                        {"disabled": True, "noticeText": msg_text},
                                        shot_res,
                                    )
                                else:
                                    add_finding(
                                        "check4_studio_resume_unsupported",
                                        "UI_BUG",
                                        "Developer Studio 3단계 재개 버튼 비활성화 또는 미지원 안내 누락",
                                        f"disabled={btn_disabled}, visible={msg_visible}, text={msg_text}",
                                    )
                                    record_check(
                                        "check4_studio_resume_unsupported",
                                        "FAIL",
                                        {"disabled": btn_disabled, "visible": msg_visible, "noticeText": msg_text},
                                        shot_res,
                                    )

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
                            return (
                                extract_run_id(prep.value, pj),
                                pj["approval"]["approvalId"],
                                pj["approval"],
                                captured_reqs,
                            )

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
                                any_approve_btn = app1_page.get_by_role(
                                    "button", name=re.compile(r"(승인 확정|2차 최종 승인 확정)")
                                )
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
                                bug4_pass = bool(has_second_label and "1/2" in progress_text and self_blocked_ok)
                                if not bug4_pass:
                                    add_finding(
                                        "check1_bug4_first_approver",
                                        "UI_BUG",
                                        "1차 승인 후 2차 승인자 화면 또는 1차 승인자 자가 재승인 차단이 기준과 다름",
                                        f"has_second_label={has_second_label}, progress={progress_text!r}, self_blocked_ok={self_blocked_ok}",
                                    )
                                record_check(
                                    "check1_bug4_first_approver",
                                    "PASS" if bug4_pass else "FAIL",
                                    {
                                        "hasSecondButtonLabel": has_second_label,
                                        "progressText": progress_text,
                                        "firstApproverSelfBlocked": self_blocked_ok,
                                        "approver1SelfBlockedShot": shot1_after,
                                    },
                                    shot2_before,
                                )

                            expect(btn2).to_be_enabled(timeout=15_000)
                            with app2_page.expect_response(lambda r: r.url.endswith("/decision")) as d2:
                                btn2.click()
                            assert d2.value.status == 200, d2.value.text()
                            take_shot(app2_page, f"{tag}_approver2_done.png")

                        # =====================================================================
                        # One authorized execution for evidence and placement checks.
                        # =====================================================================
                        scenario = os.environ["SUPPLEMENT_SCENARIO"]
                        report["scenario"] = scenario
                        page = req_page
                        tid = page.get_by_test_id
                        details = {}
                        if scenario == "timeout":
                            run1_id, run1_approval_id, run1_approval_obj, run1_reqs = studio_prepare_run(
                                "scripts/run_demo.py",
                                {
                                    "success": DEMO_PROGRAM,
                                    "nonzero": "import time\ntime.sleep(6)\nraise SystemExit(7)\n",
                                    "timeout": "import time\ntime.sleep(300)\n",
                                }[scenario],
                                "최종 화면 여정 첫 실행",
                                enable_terminal=False,
                                check_studio_resume_unsupported=True,
                            )
                            # =====================================================================
                            pending_seal = httpx.post(
                                f"{origin}/v1/projects/{project_id}/runs/{run1_id}/record",
                                json={"roles": {}},
                                headers={"Authorization": "Bearer " + jwt_fix.token(), "Idempotency-Key": uuid4().hex},
                            )
                            assert (
                                pending_seal.status_code == 409 and pending_seal.json()["code"] == "GRAPH-0002"
                            ), pending_seal.text
                            report["beforeApproval"] = 409
                            approve_two_people_strict(run1_approval_id, "04_run1", strict_bug4_audit=True)

                            req_page.get_by_role("button", name="승인 상태 다시 확인", exact=True).click()
                            expect(req_page.get_by_test_id("studio-start-approval-status")).to_contain_text(
                                "approved", timeout=15_000
                            )
                            with req_page.expect_response(lambda r: r.url.endswith("/start/enqueue")) as enq1:
                                req_page.get_by_role("button", name="승인된 작업 시작 접수", exact=True).click()
                            assert enq1.value.status == 202, enq1.value.text()

                            if scenario != "success":
                                path = f"projects/{project_id}/runs/{run1_id}"
                                deadline = time.monotonic() + 200
                                checked_running = False
                                while time.monotonic() < deadline:
                                    result = api("GET", path + "/result")
                                    if result["state"] == "failed" and result["stopReceipt"]:
                                        break
                                    if result["state"] == "running" and not checked_running:
                                        refusal = httpx.post(
                                            f"{origin}/v1/{path}/record",
                                            json={"roles": {}},
                                            headers={
                                                "Authorization": "Bearer " + jwt_fix.token(),
                                                "Idempotency-Key": uuid4().hex,
                                            },
                                        )
                                        assert refusal.status_code == 409 and refusal.json()["code"] == "GRAPH-0002"
                                        checked_running = True
                                    time.sleep(0.5)
                                assert (
                                    checked_running and result["state"] == "failed" and result["executionConfirmed"]
                                ), result["state"]
                                receipt = result["stopReceipt"]
                                assert receipt["processStarted"] is True
                                assert receipt["reason"] == ("exited" if scenario == "nonzero" else "timeout"), receipt
                                if scenario == "nonzero":
                                    assert receipt["exitCode"] == 7
                                else:
                                    assert (
                                        receipt["exitCode"] == 124 and result["longRun"]["stopCause"] == "total_limit"
                                    )
                                reason = (result.get("longRun") or {}).get("stopCause") or receipt["reason"]
                                assert result["evidence"]["result"] == "failed"
                                assert not result["sealed"] and not result["output"]

                            page.get_by_role("button", name="Runs 실행", exact=True).click()
                            expect(page.get_by_text(run1_id).first).to_be_visible(timeout=15_000)
                            page.get_by_text(run1_id).first.click()
                            expect(tid("run-detail-status-badge")).to_have_text("FAILED", timeout=15000)
                            expect(tid("run-stop-receipt")).to_contain_text("124", timeout=15000)
                            expect(tid("long-run-stop-notice")).to_contain_text(
                                "실패 이유: 시간 제한. 승인된 전체 실행 시간이 끝나 작업이 종료되었습니다.",
                                timeout=15000,
                            )
                            details.update(
                                state=result["state"],
                                reason=receipt["reason"],
                                code=receipt["exitCode"],
                                cause=reason,
                                notice=tid("long-run-stop-notice").inner_text(),
                            )
                        elif scenario == "repair":
                            c = api(
                                "POST",
                                "storage/contributions",
                                dict(
                                    nodeId=node_id,
                                    declaredPath="/srv/screen-proof",
                                    mode="read_write",
                                    capacityBytes=1073741824,
                                    availableBytes=None,
                                ),
                            )["contribution"]
                            cid = c["contributionId"]
                            if c["status"] != "active":
                                api("POST", f"storage/contributions/{cid}/activation", {})
                            loc = api(
                                "POST",
                                f"projects/{project_id}/storage/locations",
                                dict(
                                    contributionId=cid,
                                    kind="dataset",
                                    relativePath="train.bin",
                                    byteSize=64,
                                    name="sample",
                                    version="1",
                                ),
                            )
                            lid = loc["locationId"]
                            page.get_by_role("button", name="Web Desktop").click()
                            tid("desktop-dock-tile-model-studio").click()
                            tid("workbench-tab-repair-plan").click()
                            path = f"projects/{project_id}/storage/replica-repair-plan"
                            with page.expect_response(
                                lambda r: r.request.method == "GET" and r.url.split("?")[0].endswith(path)
                            ) as pending:
                                tid("fetch-repair-plan-btn").click()
                            assert pending.value.status == 200
                            d = pending.value.json()
                            assert d["projectId"] == project_id and d["repairPerformed"] is False and not d["truncated"]
                            assert d["locations"] == d["unreplicated"] == len(d["items"]) == 1
                            item = d["items"][0]
                            assert item["locationId"] == lid and item["classification"] == "unreplicated"
                            assert (
                                item["ready"] == 0
                                and item["desired"] == d["replicaFactor"] == item["deficit"] > 0
                                and not item["sourceNodes"]
                            )
                            for label, key in [
                                ("전체 위치", "locations"),
                                ("정상", "healthy"),
                                ("복제 부족", "underReplicated"),
                                ("위험", "atRisk"),
                                ("사본 기록 없음", "unreplicated"),
                                ("목표 계수", "replicaFactor"),
                            ]:
                                expect(tid("repair-plan-summary")).to_contain_text(f"{label}: {d[key]}")
                            expect(tid("repair-plan-empty")).to_have_count(0)
                            row = tid("repair-plan-row-" + lid)
                            for text in (
                                lid,
                                "등록된 사본 기록 없음 (No replica records)",
                                f"0 / {item['desired']} (부족 {item['deficit']})",
                            ):
                                expect(row).to_contain_text(text)
                            expect(tid("repair-plan-readonly-notice")).to_contain_text("repairPerformed: false")
                            assert api("GET", path + f"?replicaFactor={item['desired']}")["items"] == [item]
                            details.update(
                                ready=0, deficit=item["deficit"], summary=tid("repair-plan-summary").inner_text()
                            )
                        elif scenario in ("control", "quarantine"):
                            def check(actual, expected):
                                assert actual == expected


                            def compare(actual, expected, wrong):
                                check(actual, expected)
                                with pytest.raises(AssertionError):
                                    check(actual, wrong)


                            runs = f"projects/{project_id}/runs"
                            control_path = f"nodes/{node_id}/control"


                            def prepare_first(delay):
                                report["phase"] = "studio"
                                rid, aid, _, requests = studio_prepare_run(
                                    "scripts/run_demo.py", f"import time\ntime.sleep({delay})\n" + DEMO_PROGRAM,
                                    "배정 및 실행 확인",
                                )
                                assert requests["start_prepare"]["targetNodeId"] == node_id
                                approve_two_people_strict(aid, "first")
                                return rid, requests["start_prepare"]


                            def enqueue(rid, *, blocked=False):
                                path = f"{runs}/{rid}/start"
                                view = api("GET", path)
                                assert view["approval"]["status"] == "approved"
                                body = dict(startId=view["startId"], approvalId=view["approval"]["approvalId"],
                                            expectedVersion=view["run"]["version"])
                                if not blocked:
                                    return api("POST", path + "/enqueue", body)
                                response = httpx.post(
                                    origin + "/v1/" + path + "/enqueue", json=body,
                                    headers={"Authorization": "Bearer " + jwt_fix.token(), "Idempotency-Key": uuid4().hex},
                                )
                                report["blockedStatus"] = response.status_code
                                assert response.status_code == 409
                                report["blockedCode"] = response.json()["code"]
                                compare(report["blockedCode"], "RES-0006", "VAL-0003")
                                unchanged = api("GET", path)
                                assert unchanged["run"]["version"] == view["run"]["version"]
                                assert unchanged["run"]["state"] == "awaiting_approval"
                                assert unchanged["approval"]["status"] == "approved"


                            def result(rid, state):
                                end = time.monotonic() + 180
                                while time.monotonic() < end:
                                    value = api("GET", f"{runs}/{rid}/result")
                                    report["lastState"] = value["state"]
                                    if value["state"] == state:
                                        if state == "running" and (value.get("longRun") or {}).get("connectionState") != "connected":
                                            time.sleep(0.4)
                                            continue
                                        compare(value["nodeId"], node_id, "wrong-node")
                                        compare(value["state"], state, "failed")
                                        if state == "succeeded":
                                            assert value["executionConfirmed"] and value["stopReceipt"]["exitCode"] == 0
                                            assert value["longRun"]["connectionState"] == "ended"
                                        return value["longRun"]["instanceId"]
                                    assert value["state"] not in ("failed", "succeeded", "cancelled")
                                    time.sleep(0.5)
                                pytest.fail("execution did not reach the required state")


                            def show_run(rid, badge):
                                page.get_by_role("button", name="Runs 실행", exact=True).click()
                                page.get_by_text(rid).first.click()
                                expect(tid("run-detail-status-badge")).to_have_text(badge, timeout=15000)
                                if badge == "RUNNING":
                                    expect(tid("long-run-connection")).to_have_text("제어 서버와 장비 연결됨")
                                    expect(tid("long-run-stop-notice")).to_have_count(0)
                                take_shot(page, badge + ".png")


                            def controls():
                                for viewer in (page, app1_page, app2_page):
                                    viewer.get_by_role("button", name="보안·감사 (S08)", exact=True).click()
                                    viewer.get_by_role("button", name="승인 요청·결정", exact=True).click()
                                    expect(viewer.get_by_test_id("containment-approval-panel")).to_be_visible()


                            def resume():
                                report["phase"] = "resume"
                                observe()
                                assert api("GET", control_path)["settled"]
                                apply_action("resume", "/resume", 200, node_id)
                                compare(details["resume"], "online", "quarantined")
                                app2_page.get_by_role("button", name="노드 Drain 통제 (ADR-054)", exact=True).click()
                                expect(app2_page.get_by_test_id(f"node-control-state-{node_id}")).to_contain_text("사용 가능", timeout=15000)
                                take_shot(app2_page, "available.png")

                            def apply_action(op, suffix, status, node=None):
                                report["operation"] = op
                                aid = ask(page, op, node)
                                vote(app1_page, aid)
                                vote(app2_page, aid)
                                execute(page, suffix, status)
                                progress(page, "accepted" if op == "drain" else "done")
                                state = api("GET", f"nodes/{node_id}/control" if node else "operations/kill-switch")
                                details[op] = state["nodeStatus"] if node else state["killSwitchActive"]
                                take_shot(page, op + ".png")

                            if scenario == "control":
                                first, template = prepare_first(65)
                                report["phase"] = "second preparation"
                                draft = api("POST", runs, {})
                                second = draft["runId"]
                                assert second != first
                                body = dict(template, startId=str(uuid4()), expectedVersion=draft["version"],
                                            workload=dict(template["workload"], workloadId="wld_" + uuid4().hex[:26].upper()))
                                prepared = api("POST", f"{runs}/{second}/start/prepare", body)
                                approve_two_people_strict(prepared["approval"]["approvalId"], "second")
                                report["phase"] = "first start"
                                enqueue(first)
                                instance = result(first, "running")
                                controls()
                                report["phase"] = "drain"
                                apply_action("drain", "/drain", 202, node_id)
                                compare(details["drain"], "draining", "online")
                                assert not api("GET", control_path)["settled"]
                                report["phase"] = "refusal"
                                enqueue(second, blocked=True)
                                report["phase"] = "gate"
                                with page.expect_response(lambda r: r.url.endswith("/long-run-gate")) as gate:
                                    page.get_by_role("button", name="재배포 전 긴 작업 상태 조회").click()
                                assert gate.value.status == 200
                                g = gate.value.json()
                                compare(g["nodes"], [{"nodeId": node_id, "active": 1}], [])
                                assert g["active"] == 1 and not g["closed"] and g["lostContact"] == 0
                                expect(tid("long-run-gate-active")).to_contain_text("실행 중인 긴 작업: 1건")
                                expect(tid("long-run-gate-closed")).to_contain_text("열려 있음")
                                take_shot(page, "active.png")
                                report["phase"] = "continuity"
                                show_run(first, "RUNNING")
                                assert result(first, "running") == instance
                                assert result(first, "succeeded") == instance
                                assert api("GET", control_path)["nodeStatus"] == "draining"
                                assert api("GET", f"{runs}/{second}/start")["run"]["state"] == "awaiting_approval"
                                controls()
                                resume()
                                report["phase"] = "after resume"
                                enqueue(second)
                                assert result(second, "succeeded") != instance
                                show_run(second, "SUCCEEDED")
                                details.update(sameExecution=True, secondRefusedThenCompleted=True, wrongValuesRejected=True)
                                controls()
                                apply_action("kill", "/kill-switch", 202)
                                assert details["kill"] is True
                                expect(tid("kill-switch-active-banner")).to_be_visible()
                                apply_action("clear", "/kill-switch/clear", 200)
                                assert details["clear"] is False
                                expect(tid("kill-switch-active-banner")).to_have_count(0)
                            else:
                                controls()
                                page.get_by_role("button", name="노드 Drain 통제 (ADR-054)", exact=True).click()
                                tid(f"request-quarantine-btn-{node_id}").click()
                                expect(tid("quarantine-certificate")).to_have_text(re.compile(".+"))
                                apply_action("quarantine", "/quarantine", 202, node_id)
                                assert details["quarantine"] == "quarantined"
                                expect(tid("quarantine-receipt")).to_be_visible()
                                app1_page.get_by_role("button", name="노드 Drain 통제 (ADR-054)", exact=True).click()
                                expect(app1_page.get_by_test_id(f"node-control-state-{node_id}")).to_contain_text(
                                    "격리됨", timeout=15000
                                )
                                take_shot(app1_page, "quarantined.png")
                                app1_page.get_by_role("button", name="승인 요청·결정", exact=True).click()
                                expect(app1_page.get_by_test_id("containment-approval-panel")).to_be_visible()
                                compare(details["quarantine"], "quarantined", "online")
                                resume()
                                fresh, _ = prepare_first(4)
                                report["phase"] = "new work"
                                enqueue(fresh)
                                assert result(fresh, "succeeded")
                                show_run(fresh, "SUCCEEDED")
                                details.update(completedAfterRelease=True, wrongValuesRejected=True)
                        elif scenario == "upload":
                            path = tmp_path / "resume.bin"
                            path.write_bytes(os.urandom(LIMIT - 100))
                            digest = hashlib.sha256(path.read_bytes()).hexdigest()
                            tid("header-tab-files").click()
                            expect(tid("user-files-empty")).to_be_visible()
                            seen = watch(page)
                            large = tmp_path / "over.bin"
                            with large.open("wb") as f:
                                f.truncate(LIMIT + 1)
                            tid("user-file-input").set_input_files(large)
                            expect(tid("user-upload-problem")).to_contain_text("남은 저장 공간이 96 MiB")
                            assert seen == []
                            take_shot(page, "limit.png")
                            stop_after_first_part(page, path)
                            take_shot(page, "stopped.png")
                            contexts["requester"].close()
                            contexts["requester"] = browser.new_context(accept_downloads=True)
                            page = contexts["requester"].new_page()
                            page.on("pageerror", lambda err: report["pageErrors"].append("relogin"))
                            login_actor("requester", page)
                            tid = page.get_by_test_id
                            tid("header-tab-files").click()
                            expect(tid("inv-user-files-panel")).to_be_visible()
                            seen = watch(page)
                            tid("user-file-input").set_input_files(path)
                            expect(tid("user-upload-problem")).to_contain_text("동시에 올릴 수 있는 건수")
                            assert seen == []
                            take_shot(page, "active-limit.png")
                            tid("user-upload-resume").click()
                            expect(tid("user-upload")).to_have_attribute("data-phase", "ready", timeout=120000)
                            parts = sent_parts(seen)
                            assert parts and parts[0] > 0 and parts == list(range(parts[0], PART_COUNT))
                            listed = tid("user-files-list")
                            expect(listed).to_contain_text(path.name)
                            expect(listed).to_contain_text(digest)
                            with page.expect_download(timeout=120000) as download:
                                listed.get_by_role("button", name="내려받기").click()
                            assert hashlib.sha256(download.value.path().read_bytes()).hexdigest() == digest
                            details.update(
                                resumedParts=parts,
                                bytes=path.stat().st_size,
                                matched=True,
                                activeLimit=1,
                                byteLimit=LIMIT,
                            )
                        else:
                            pytest.fail("unknown scenario")
                        record_check(scenario, "PASS", details, take_shot(page, scenario + ".png"))
                    except Exception:
                        if "page" in locals() and not page.is_closed():
                            take_shot(page, "last.png")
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
            if not failed_checks and not report["findings"] and not report["pageErrors"] and not report["workerErrors"]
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
        report["lines"] = [f.lineno for f in traceback.extract_tb(exc.__traceback__) if f.filename == __file__]
        raise AssertionError(report["error"], report["lines"]) from None
    finally:
        OUT_DIR.mkdir(parents=True, exist_ok=True)
        report["pageErrors"] = len(report["pageErrors"])
        report["workerErrors"] = len(report["workerErrors"])
        report["findings"] = len(report["findings"])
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
