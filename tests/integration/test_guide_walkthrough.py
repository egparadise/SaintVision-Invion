"""The user guides followed on the real screen: one disposable database, server, node and object store.

The setup and teardown are those of test_next_core_resume_journey.py, without its evaluation stand-in: the
guide says a product server has no evaluation tool, and the walk has to see that. The steps are in
guide_walkthrough_steps.py. Trial only; not part of any release check.
"""

from __future__ import annotations

import test_next_core_resume_journey as journey
from guide_walkthrough_steps import COLLECT, walk

# The journey's setup reads its own imports and helpers by bare name.
globals().update({k: v for k, v in vars(journey).items() if not k.startswith(("__", "test_"))})
OUT_DIR = ROOT / ".work" / "guide-walkthrough"


def test_the_guides_can_be_followed_as_written(monkeypatch, tmp_path):
    from types import SimpleNamespace

    from playwright.sync_api import expect, sync_playwright

    OUT_DIR.mkdir(parents=True, exist_ok=True)
    report_lock = Lock()
    sql_teardown_flag = {"active": False}
    report: dict = {
        "postUpgradeSqlAudit": {"instrumented": True, "readOnlyObservationCount": 0, "readOnlySamples": [],
                                "unexpectedWriteSql": [], "teardownStatementCount": 0},
        "cliSteps": [], "pageErrors": [], "workerErrors": [],
        "observationsAskedAgain": {"409": 0, "503": 0, "exhausted": 0},
        "disconnectWorkerErrors": {"counts": {}, "samples": {}, "unexpected": []},
    }

    def record_cli(step: str, command: str, detail: dict):
        report["cliSteps"].append({"step": step, "command": command, "detail": detail})

    admin_base_dsn = os.environ["INV_TEST_ADMIN_DSN"]
    admin_info = conninfo_to_dict(admin_base_dsn)
    db_name = f"ui_journey_{uuid4().hex[:12]}"
    runtime_role = f"inv_uj_rt_{uuid4().hex[:10]}"
    runtime_pass = secrets.token_hex(12)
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
        # PRE-UPGRADE 0074 STATE (existing DB before 0074 -> 0090 upgrade)
        # =====================================================================
        with psycopg.connect(admin_base_dsn, autocommit=True) as conn:
            conn.execute(sql.SQL("CREATE DATABASE {} TEMPLATE template0").format(sql.Identifier(db_name)))

        alembic_env = {"INV_MIGRATION_DSN": owner_alembic_dsn, "INV_DATABASE_URL": owner_alembic_dsn}
        run_cli(["-m", "alembic", "upgrade", "0074_device_withdrawal"], env_extra=alembic_env, timeout=180)

        tenant_id = str(uuid4())
        epoch_id = str(uuid4())
        node_id = new_id("nod")
        legacy_proj_id = new_id("prj")
        legacy_user_id = business_id("user")
        cpu_res_id = new_id("res")
        mem_res_id = new_id("res")
        issuer = f"https://synthetic-idp.invalid/{tenant_id}"
        legacy_subject = oidc_subject_id(issuer, "legacy-pre-0089-viewer")

        # Start real Go inv-node on FIXED localhost port so we can SIGKILL and restart on the exact same port!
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
                "expiresAt": (datetime.now(timezone.utc) + timedelta(hours=1)).isoformat(),
                "clientFingerprints": [control_cert.fingerprint],
            }),
            encoding="utf-8",
        )
        peer_policy.chmod(0o600)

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
            # What the Node takes for one execution; an operator gives the server the same values.
            max_cpu_millis=500,
            max_memory_bytes=128 * 1024 ** 2,
            max_timeout_seconds=300,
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

        # Seed ONLY pre-upgrade 0074 state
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
            conn.execute("INSERT INTO public.tenants(tenant_id,slug,display_name) VALUES(%s,'journey-pilot','Journey Pilot Tenant')", (tenant_id,))
            conn.execute("INSERT INTO inv.tenants(tenant_id,name) VALUES(%s,'journey-pilot')", (tenant_id,))
            conn.execute(
                "INSERT INTO public.nodes(tenant_id,node_id,hostname,os_type,os_version,agent_version,status,heartbeat_sequence,version) "
                "VALUES(%s,%s,'pc3-journey-node','linux','24.04','0.1.0','active',0,1)",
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
            conn.execute("INSERT INTO public.users(tenant_id,user_id,external_subject,display_name) VALUES(%s,%s,%s,'Legacy Viewer')",
                         (tenant_id, legacy_user_id, legacy_subject))
            conn.execute("INSERT INTO inv.business_subjects(tenant_id,user_id,subject_id,enabled) VALUES(%s,%s,%s,true)",
                         (tenant_id, legacy_user_id, legacy_subject))
            conn.execute("INSERT INTO public.projects(tenant_id,project_id,code,display_name) VALUES(%s,%s,'legacy-0074','Legacy 0074 Project')",
                         (tenant_id, legacy_proj_id))
            conn.execute("INSERT INTO inv.projects(tenant_id,project_id) VALUES(%s,%s)", (tenant_id, legacy_proj_id))
            conn.execute("INSERT INTO inv.business_projects(tenant_id,project_id,enabled) VALUES(%s,%s,true)", (tenant_id, legacy_proj_id))
            conn.execute("INSERT INTO public.project_members(tenant_id,project_id,user_id,role_code) VALUES(%s,%s,%s,'viewer')",
                         (tenant_id, legacy_proj_id, legacy_user_id))
            conn.execute("INSERT INTO inv.project_grants(tenant_id,project_id,subject_id,enabled,can_request,can_approve) VALUES(%s,%s,%s,true,true,false)",
                         (tenant_id, legacy_proj_id, legacy_subject))

        # =====================================================================
        # UPGRADE 0074 -> 0090_renewal_survivors
        # =====================================================================
        role_chk = json.loads(run_cli(["tools/check_migration_roles.py"], env_extra=alembic_env).stdout)
        assert role_chk["ready"] is True, role_chk
        run_cli(["-m", "alembic", "upgrade", "head"], env_extra=alembic_env, timeout=180)
        record_cli("00_upgrade_0074_to_0090", "alembic upgrade head", {"pendingRoles": role_chk["pendingRoles"]})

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

        # CLI 1: Post-0089 cleanup
        cln_chk = json.loads(run_cli(
            ["tools/provision_project_role.py", "--tenant", tenant_id, "--cleanup", "--check"],
            env_extra=op_env,
        ).stdout)
        assert len(cln_chk["changes"]) == 1 and cln_chk["confirm"], cln_chk
        run_cli(
            ["tools/provision_project_role.py", "--tenant", tenant_id, "--cleanup",
             "--apply", "--confirm", cln_chk["confirm"], "--reason", "Post-0089 leftover grant cleanup"],
            env_extra=op_env,
        )
        record_cli("01_post_0089_cleanup", "tools/provision_project_role.py --cleanup", {"cleaned": 1})

        # CLI 2: Accounts (requester, approver1, approver2, removed_req, removed_app)
        actors = ("requester", "approver1", "approver2", "viewer", "tester")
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
        grant_op("requester", "can_git")
        grant_op("approver1", "can_approve", str(uuid4()))
        grant_op("approver2", "can_approve", str(uuid4()))
        record_cli("03_operator_grants", "tools/provision_operator_grants.py", {"granted": 6})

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

        # CLI 5: Live mTLS node observation + legacy node link
        run_cli(["-m", "inv.observer_worker", "--once"], env_extra=op_env)
        link_review = json.loads(run_cli(
            ["tools/link_business_node.py", "--tenant", tenant_id, "--node", node_id],
            env_extra=op_env,
        ).stdout)
        assert link_review["reason"] == "ready", link_review
        link_done = json.loads(run_cli(
            ["tools/link_business_node.py", "--tenant", tenant_id, "--node", node_id, "--confirm", link_review["confirmation"]],
            env_extra=op_env,
        ).stdout)
        assert link_done["linked"] is True, link_done
        record_cli("05_node_link", "inv.observer_worker + tools/link_business_node.py", {"linked": True})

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
        mount_prod_spa(app)

        db_kernel = Database(runtime_dsn, recovery_epoch=epoch_id)
        tls_client = NodeTLSClient(**{k: str(v) for k, v in client_files.items()})
        renewal_auth = RenewalAuthority((renewal_key,), frozenset({"journey-policy:1"}), frozenset({profile.version}))
        delivery = NodeDelivery(db_kernel, tls_client, authority=renewal_auth)
        delivery_worker = DeliveryWorker(db_kernel, delivery, output_provider=LocalObjects(snapshot_root))
        renewal_worker = RenewalWorker(db_kernel, tls_client, delivery.channels, renewal_auth)
        observer = NodeObservation(db_kernel, tls_client)

        stop_workers = Event()

        def keep_uploads_open():
            """deploy/intranet/user-file-uploads.md runs this every minute; without it uploads close after 3 minutes."""
            while not stop_workers.wait(60):
                try:
                    run_cli(["tools/maintain_user_uploads.py", "--tenant", tenant_id, "--epoch", epoch_id,
                             "--object-store", str(store_json_path)], env_extra=op_env, allowed_codes=(0, 1))
                except Exception as exc:
                    report["workerErrors"].append({"worker": "uploads", "error": str(exc)[:300]})

        Thread(target=keep_uploads_open, daemon=True).start()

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
                    for actor in actors:
                        ctx = browser.new_context(viewport={"width": 1520, "height": 980}, accept_downloads=True)
                        page = ctx.new_page()
                        page.add_init_script(COLLECT)
                        page.add_init_script(f"window.__SAINTVISION_CONFIG__ = {json.dumps(idp_for(actor))};")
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

                    def kill_node():
                        node_down.set()
                        daemon_holder["proc"].kill()
                        daemon_holder["proc"].communicate(timeout=5)
                        daemon_holder["proc"] = None
                        env.killed_at = time.monotonic()

                    def restart_node():
                        daemon_holder["proc"], again = start_inv_node(
                            listen_addr=node_listen, tenant_id=tenant_id, node_id=node_id, epoch_id=epoch_id,
                            profile_version=profile.version, python_image=python_image, state_dir=state_dir,
                            pub_key_file=pub_key_file, limits_file=limits_file, server_files=server_files,
                            peer_policy=peer_policy, stderr_log=stderr_log,
                        )
                        assert again == node_endpoint
                        node_down.clear()

                    env = SimpleNamespace(
                        OUT_DIR=OUT_DIR, source_sha=os.getenv("GITHUB_SHA", "local"), pages=pages, origin=origin,
                        login_actor=login_actor, jwt_fix=jwt_fix, user_ids=user_ids, tenant_id=tenant_id, node_id=node_id,
                        op_env=op_env, ws_holder=ws_holder, git_token_file=git_token_file, tmp_path=tmp_path,
                        kill_node=kill_node, start_node=restart_node, killed_at=0.0,
                    )
                    try:
                        done = walk(env)
                    finally:
                        for ctx in contexts.values():
                            ctx.close()
                        browser.close()
        finally:
            stop_workers.set()
            worker_thread.join(timeout=15)
            renewal_worker.close()
        report["differences"] = [r["ref"] for r in done.rows if r["result"] == "다름"]
        assert done.rows, "no step ran"
        assert not report["differences"], report["differences"]
    finally:
        sql_teardown_flag["active"] = True
        OUT_DIR.mkdir(parents=True, exist_ok=True)
        (OUT_DIR / "environment.json").write_text(
            json.dumps(report, indent=2, ensure_ascii=False) + "\n", encoding="utf-8"
        )
        log = tmp_path / "node" / "inv-node-stderr.log"
        if log.exists():
            (OUT_DIR / "node-stderr.txt").write_bytes(log.read_bytes()[-200_000:])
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
        (OUT_DIR / "environment.json").write_text(
            json.dumps(report, indent=2, ensure_ascii=False) + "\n", encoding="utf-8"
        )
