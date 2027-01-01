"""Press every first choice a screen offers, against the real integrated server.

Nothing is changed that the screen already filled in or left as "not chosen". Only what the
screen requires a person to write is written. A refused default is a finding, not a pass.
"""
from __future__ import annotations

import test_fabric_screen_proof as proof
from test_fabric_screen_proof import *  # noqa: F401,F403
from test_fabric_screen_proof import (  # noqa: F401
    base64, hashlib, httpx, json, os, re, secrets, subprocess, sys, time, traceback,
)

pytestmark = proof.pytestmark
OUT_DIR = ROOT / ".work" / "default-path-audit"  # noqa: F405
SHOT_DIR = OUT_DIR / "screenshots"


def test_default_values_reach_the_server(monkeypatch, tmp_path):
    """Isolated real browser, APIs, PG16 and Go worker. In-process PKCE issuer with signed test identities."""
    from playwright.sync_api import expect, sync_playwright

    SHOT_DIR.mkdir(parents=True, exist_ok=True)
    report: dict = {
        "schemaVersion": "default-path-audit:1",
        "sourceSha": os.getenv("GITHUB_SHA", "local"),
        "operationalAcceptance": False,
        "fixture": "lan_pilot init/enroll + createuser, signed disposable PKCE identities, no SQL fixtures",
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
            # "matching" is how deploy/release/training-profile.example.json is filled in: the server
            # offers no size the node refuses. "larger" leaves the code's own maximum.
            **(
                {"max_cpu_millis": 500, "max_memory_bytes": 128 * 1024**2}
                if os.getenv("AUDIT_PROFILE", "matching") == "matching"
                else {}
            ),
        )
        report["profile"] = os.getenv("AUDIT_PROFILE", "matching")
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

        def run_workers():
            last_obs = 0.0
            while not stop_workers.is_set():
                try:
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
                            # The sizes stay as the screen chose them.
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
                        scenario = os.getenv("FABRIC_SCENARIO", "success")
                        report["scenario"] = scenario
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
                                assert receipt["exitCode"] == 124 and result["longRun"]["stopCause"] == "total_limit"
                            reason = (result.get("longRun") or {}).get("stopCause") or receipt["reason"]
                            assert result["evidence"]["result"] == "failed"
                            assert not result["sealed"] and not result["output"]
                            record = api("POST", path + "/record", {"roles": {}})
                            assert record["finalState"] == "failed" and record["terminationReason"] == reason
                            assert record["attemptCount"] == result["attemptCount"] == 1
                            assert record["evidenceId"] == result["evidence"]["evidenceId"]
                            assert (
                                record == api("GET", path + "/record") == api("POST", path + "/record", {"roles": {}})
                            )
                            record_check(
                                "failure_seal",
                                "PASS",
                                {
                                    "reason": reason,
                                    "exitCode": receipt["exitCode"],
                                    "recordId": record["recordId"],
                                    "evidenceId": record["evidenceId"],
                                },
                            )
                        else:
                            deadline = time.monotonic() + 60.0
                            while time.monotonic() < deadline:
                                req_page.get_by_role("button", name="🔄 상태 새로고침").click()
                                badge = req_page.get_by_test_id("studio-execution-status-badge").inner_text()
                                if "SUCCEEDED" in badge or "FAILED" in badge:
                                    break
                                time.sleep(1.5)
                            report["studioSentAsOpened"] = run1_reqs
                            report["studioResult"] = api("GET", f"projects/{project_id}/runs/{run1_id}/result")
                            report["nodeSaid"] = stderr_log.read_text(errors="replace")[-3000:]
                            print("DEFAULT studio_start_as_opened", json.dumps(report["studioSentAsOpened"], ensure_ascii=False)[:600])
                            print("RESULT", json.dumps(report["studioResult"], ensure_ascii=False)[:2500])
                            print("NODE", report["nodeSaid"])
                            expect(req_page.get_by_test_id("studio-execution-status-badge")).to_contain_text(
                                "SUCCEEDED", timeout=15_000
                            )
                            expect(req_page.get_by_test_id("studio-stop-receipt")).to_be_visible(timeout=15_000)
                            studio_stop_receipt_text = req_page.get_by_test_id("studio-stop-receipt").inner_text()
                            studio_body_text = req_page.locator("body").inner_text()
                            stale_receipt_bug = "미수신 (정지 영수증 대기 중)" in studio_body_text
                            studio_exit0_ok = "exitCode: 0" in studio_body_text
                            shot_studio_done = take_shot(req_page, "05a_studio_run1_succeeded.png")

                            # Navigate to Runs 실행 -> open run1_id -> verify status badge SUCCEEDED, exit code 0, & authenticated artifact download!
                            req_page.get_by_role("button", name="Runs 실행", exact=True).click()
                            expect(req_page.get_by_text(run1_id).first).to_be_visible(timeout=15_000)
                            req_page.get_by_text(run1_id).first.click()
                            expect(req_page.get_by_test_id("run-detail-status-badge")).to_have_text(
                                "SUCCEEDED", timeout=15_000
                            )
                            expect(req_page.get_by_test_id("run-stop-receipt")).to_be_visible(timeout=15_000)
                            run1_stop_receipt_text = req_page.get_by_test_id("run-stop-receipt").inner_text()

                            record_check(
                                "run",
                                "PASS",
                                {"run": run1_id, "receipt": run1_stop_receipt_text},
                                take_shot(req_page, "success.png"),
                            )
                            page = req_page
                            page.set_default_timeout(8000)
                            tid = page.get_by_test_id
                            button = lambda title: page.get_by_role("button", name=title)

                            def click(label, locator, method, suffix):
                                with page.expect_response(
                                    lambda r: r.request.method == method and urlsplit(r.url).path.endswith(suffix)
                                ) as pending:
                                    locator.click()
                                r = pending.value
                                data = r.json() if r.body() else {}
                                report["responses"][label] = dict(
                                    method=method,
                                    path=urlsplit(r.url).path,
                                    status=r.status,
                                    code=data.get("code"),
                                    detail=data.get("detail"),
                                    keys=list(data),
                                )
                                print("SCREEN", label, report["responses"][label], flush=True)
                                return r.status, data

                            report["responses"] = {}

                            def section(fn):
                                try:
                                    details = fn()
                                    record_check(
                                        fn.__name__, "PASS", details or {}, take_shot(page, fn.__name__ + ".png")
                                    )
                                except Exception as exc:
                                    print("CHECK FAILED", fn.__name__, str(exc)[:600], flush=True)
                                    record_check(
                                        fn.__name__,
                                        "FAIL",
                                        {"error": str(exc)[:600]},
                                        take_shot(page, fn.__name__ + ".png"),
                                    )

                            report["requests"] = {"studio": run1_reqs}
                            known = {}

                            def press(label, target, locator, method, suffix):
                                with target.expect_response(
                                    lambda r: r.request.method == method and urlsplit(r.url).path.endswith(suffix)
                                ) as pending:
                                    locator.click()
                                r = pending.value
                                try:
                                    data = r.json()
                                except Exception:
                                    data = {}
                                report["requests"][label] = r.request.post_data_json if r.request.post_data else None
                                report["responses"][label] = dict(status=r.status, code=data.get("code"), detail=data.get("detail"))
                                print("DEFAULT", label, json.dumps(report["requests"][label]), report["responses"][label], flush=True)
                                return r.status, data

                            page.set_default_timeout(15_000)
                            button("가상 패브릭").click()

                            @section
                            def storage_form_as_opened():
                                page.locator("#tab-storage").click()
                                form = {name: tid(name).input_value() for name in (
                                    "storage-node-select", "storage-path-input", "storage-capacity-input")}
                                report["storageForm"] = form
                                expect(tid("register-contribution-btn")).to_be_enabled()
                                st, d = press("storage", page, tid("register-contribution-btn"), "POST", "/storage/contributions")
                                assert st == 201, (form, d)
                                return form

                            @section
                            def storage_with_a_linux_path():
                                tid("storage-path-input").fill("/srv/default-path")
                                st, d = press("storageControl", page, tid("register-contribution-btn"), "POST", "/storage/contributions")
                                assert st == 201, d
                                known["contribution"] = d["contribution"]["contributionId"]
                                st, d = press("activate", page, button("활성화 (Activate)").first, "POST", "/activation")
                                assert st == 200 and d["contribution"]["status"] == "active", d

                            @section
                            def pool_member_as_opened():
                                known["pool"] = api("POST", "pools", {"name": "defaults", "projectId": project_id})["poolId"]
                                page.locator("#tab-pools").click()
                                with page.expect_response(lambda r: urlsplit(r.url).path.endswith("/capacity")):
                                    tid("pool-id-input").fill(known["pool"])
                                expect(tid("add-pool-member-btn")).to_be_enabled()
                                st, d = press("member", page, tid("add-pool-member-btn"), "PUT", "/members/" + node_id)
                                assert st == 200, d

                            @section
                            def placement_preview_as_opened():
                                st, d = press("preview", page, button("적격 노드 순위 조회"), "GET", "/placement-preview")
                                report["previewCandidates"] = d.get("candidateCount")
                                assert st == 200 and d["candidateCount"] >= 1, d

                            @section
                            def plan_as_opened():
                                tid("plan-run-id-input").fill(run1_id)
                                st, d = press("plan", page, tid("create-plan-btn"), "POST", "/plans")
                                assert st == 201, d

                            @section
                            def plan_after_choosing_only_single_node():
                                # Sizes that fit this node, so that only the untouched shard count is judged.
                                for index, value in enumerate(("100", "0.0625", "0")):
                                    page.locator('input[type="number"]:visible').nth(index).fill(value)
                                page.locator("select:has(option[value=single_node])").select_option("single_node")
                                st, d = press("planSingle", page, tid("create-plan-btn"), "POST", "/plans")
                                assert st == 201, d

                            @section
                            def plan_with_one_shard():
                                page.locator('input[type="number"]:visible').nth(3).fill("1")
                                st, d = press("planControl", page, tid("create-plan-btn"), "POST", "/plans")
                                assert st == 201, d

                            weights = b"default path weights\n" * 512
                            weights_file = tmp_path / "default-weights.bin"
                            weights_file.write_bytes(weights)
                            digest = hashlib.sha256(weights).hexdigest()

                            @section
                            def user_file_as_opened():
                                run_cli(
                                    ["tools/maintain_user_uploads.py", "--tenant", tenant_id, "--epoch", epoch_id,
                                     "--object-store", str(store_json_path)],
                                    env_extra=op_env,
                                )
                                tid("header-tab-files").click()
                                tid("user-file-input").set_input_files(str(weights_file))
                                expect(tid("user-upload")).to_have_attribute("data-phase", "ready", timeout=60_000)
                                page.get_by_role("button", name="새로고침", exact=True).click()
                                expect(tid("user-files-list")).to_contain_text(weights_file.name)
                                known["uri"] = re.search(
                                    r"inv://files/[0-9a-f-]{36}/[0-9a-f-]{36}", tid("user-files-list").inner_text()).group(0)

                            @section
                            def catalogue_form_as_opened():
                                expect(tid("inv-upload-contribution-select")).to_have_value(known["contribution"])
                                tid("inv-upload-file-input").set_input_files(str(weights_file))
                                expect(tid("inv-upload-size-input")).to_have_value(str(len(weights)))
                                tid("inv-upload-name-input").fill("default-data")
                                st, d = press("catalogue", page, tid("inv-upload-submit-btn"), "POST", "/storage/locations")
                                assert st == 201, d

                            @section
                            def dataset_form_as_opened():
                                tid("header-tab-mlops").click()
                                tid("tab-dataset-commitment").click()
                                tid("input-dataset-name").fill("default-dataset")
                                st, d = press("dataset", page, page.get_by_role("button", name="데이터셋 생성", exact=True), "POST", "/datasets")
                                assert st == 201, d

                            def register(name, size=None):
                                """Model and version forms with only the required fields written, unless a size is given."""
                                a1 = app1_page
                                a1.get_by_test_id("header-tab-mlops").click()
                                a1.get_by_test_id("tab-register").click()
                                a1.get_by_test_id("model-create-name").fill(name)
                                st, d = press(name + "Model", a1, a1.get_by_test_id("model-create-submit"), "POST", "/models")
                                assert st == 201, d
                                model = d["modelId"]
                                expect(a1.get_by_test_id("input-model-id")).to_have_value(model)
                                a1.get_by_test_id("input-register-version").fill("1.0.0")
                                a1.get_by_test_id("input-register-sha256").fill(digest)
                                report[name + "SizeShown"] = a1.get_by_test_id("input-register-bytesize").input_value()
                                if size is not None:
                                    a1.get_by_test_id("input-register-bytesize").fill(str(size))
                                a1.get_by_test_id("register-without-run").check()
                                st, d = press(name + "Version", a1, a1.get_by_test_id("btn-register-version"), "POST", "/versions")
                                assert st == 201, d
                                return model

                            def measure(label, model):
                                a1 = app1_page
                                a1.get_by_test_id("tab-dataset-commitment").click()
                                a1.get_by_test_id("input-commitment-model-id").fill(model)
                                a1.get_by_test_id("input-commitment-version").fill("1.0.0")
                                a1.get_by_test_id("input-measurement-uri").fill(known["uri"])
                                st, d = press(label, a1, a1.get_by_test_id("btn-measure-stored-model"), "POST", "/storage-measurement")
                                take_shot(a1, label + ".png")
                                return st, d

                            @section
                            def model_version_form_as_opened():
                                known["model"] = register("defaultSize")

                            @section
                            def measuring_a_version_registered_as_opened():
                                st, d = measure("measureDefaultSize", known["model"])
                                assert st == 201, d

                            @section
                            def correcting_the_size_of_that_version():
                                a1 = app1_page
                                a1.get_by_test_id("tab-register").click()
                                a1.get_by_test_id("input-model-id").fill(known["model"])
                                a1.get_by_test_id("input-register-version").fill("1.0.1")
                                a1.get_by_test_id("input-register-sha256").fill(digest)
                                a1.get_by_test_id("input-register-bytesize").fill(str(len(weights)))
                                a1.get_by_test_id("register-without-run").check()
                                st, d = press("registerAgain", a1, a1.get_by_test_id("btn-register-version"), "POST", "/versions")
                                assert st == 201, d

                            @section
                            def measuring_a_version_with_its_size():
                                st, d = measure("measureRealSize", register("writtenSize", len(weights)))
                                assert st == 201, d

                            @section
                            def workbench_register_as_opened():
                                a1 = app1_page
                                model = api("POST", f"projects/{project_id}/models", {"name": "workbench-default"}, "approver1")["modelId"]
                                a1.get_by_role("button", name="Web Desktop").click()
                                a1.get_by_test_id("desktop-dock-tile-model-studio").click()
                                a1.get_by_test_id("workbench-tab-registry").click()
                                a1.get_by_test_id("vf-cl-03-model-id-input").fill(model)
                                a1.get_by_test_id("vf-cl-03-version-input").fill("1.0.0")
                                a1.get_by_test_id("register-weight-file-input").set_input_files(str(weights_file))
                                expect(a1.get_by_test_id("register-bytesize-input")).to_have_value(str(len(weights)))
                                report["workbenchRelease"] = [a1.get_by_test_id("release-license-input").input_value(),
                                                              a1.get_by_test_id("release-classification-select").input_value()]
                                st, d = press("workbench", a1, a1.get_by_test_id("register-model-version-btn"), "POST", "/versions")
                                assert st == 201 and d["byteSize"] == len(weights), d

                            @section
                            def stop_request_as_opened():
                                if tid("header-tab-admin").count() == 0:
                                    tid("desktop-mode-switcher").click()
                                tid("header-tab-admin").click()
                                report["stopForm"] = [tid("containment-operation").input_value(), tid("containment-reason").input_value()]
                                st, d = press("stopRequest", page, tid("containment-propose"), "POST", "/containment-approvals")
                                assert st == 201, d
                                known["stop"] = d["approvalId"]
                                for voter in ("approver1", "approver2"):
                                    asked = api("POST", root + "/" + known["stop"] + "/challenge", {}, voter)
                                    api("POST", root + "/" + known["stop"] + "/decision", dict(**asked, decision="approve"), voter)

                            @section
                            def stop_button_as_opened():
                                report["stopButtonReason"] = tid("kill-switch-reason-select").input_value()
                                sent = []
                                page.on("request", lambda r: sent.append(r.post_data_json)
                                        if r.method == "POST" and r.url.endswith("/operations/kill-switch") else None)
                                tid("input-kill-switch-approval-id").fill(known["stop"])
                                tid("emergency-kill-switch-toggle-btn").click()
                                tid("kill-switch-confirm-btn").click()
                                banner = tid("kill-switch-error-banner")
                                shown(banner, timeout=6_000)
                                report["stopButtonAnswer"] = banner.inner_text() if banner.count() else None
                                report["stopButtonSent"] = len(sent)
                                take_shot(page, "stop-button.png")
                                tid("kill-switch-cancel-btn").click() if tid("kill-switch-cancel-btn").count() else None
                                assert sent and report["stopButtonAnswer"] is None, report["stopButtonAnswer"]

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
        report["error"] = str(exc)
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
