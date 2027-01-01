"""A new official LAN installation, ready for its first run on screen.

The order is that of test_screen_actions.py: lan_pilot.py init and enroll, the migrations, the operator's
commands, two people clearing the initial stop, then the project and Workspace on screen. No application row
is written by SQL here; query() opens read-only connections. Only the login server is synthetic.
"""

import base64
from contextlib import contextmanager
from dataclasses import asdict
import json
import os
import secrets
import subprocess
from threading import Event, Thread
import time
from types import SimpleNamespace
from uuid import uuid4

from cryptography import x509
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from cryptography.hazmat.primitives.serialization import Encoding, NoEncryption, PrivateFormat
from cryptography.x509.oid import NameOID
import httpx
import psycopg
from psycopg import sql
from psycopg.conninfo import conninfo_to_dict, make_conninfo
from sqlalchemy.engine import URL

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
from test_screen_actions import (
    extract_run_id, free_port, mount_prod_spa, multi_actor_synthetic_idp, run_cli, served_prod_app,
    start_inv_node,
)

ACTORS = ("requester", "approver1", "approver2")
MIB = 1024**2


def confirmed(base, step, env, reason):
    """The operator's two steps: read what would change, then apply exactly that."""
    plan = json.loads(run_cli([*base, *step, "--check"], env_extra=env, allowed_codes=(0, 1)).stdout)
    assert not plan.get("blockers") and plan.get("confirm"), plan
    return json.loads(run_cli([*base, *step, "--apply", "--confirm", plan["confirm"], "--reason", reason],
                              env_extra=env).stdout)


@contextmanager
def fresh_install(monkeypatch, tmp_path, out):
    from playwright.sync_api import expect, sync_playwright

    shots = out / "screenshots"
    shots.mkdir(parents=True, exist_ok=True)
    a = SimpleNamespace(
        out=out, tmp=tmp_path, pages={}, faults=[], seen={}, logins={}, server=None, daemon=None,
        report={"schemaVersion": "card25-records:1", "sourceSha": os.getenv("GITHUB_SHA", "local"),
                "operationalAcceptance": False, "syntheticLogin": True, "businessRowsWrittenBySql": 0,
                "pageErrors": [], "workerErrors": [],
                "observationsAskedAgain": {"409": 0, "503": 0, "exhausted": 0}})
    a.report.update(faultInjections=a.faults, observations=a.seen)
    expect.set_options(timeout=15_000)

    admin = conninfo_to_dict(os.environ["INV_TEST_ADMIN_DSN"])
    db_name, runtime_role, runtime_pass = "saintvision_lan_screen", "inv_lan_runtime_screen", secrets.token_hex(32)
    biz_role, biz_pass = "inv_uj_bz_" + uuid4().hex[:10], secrets.token_hex(12)

    def dsn(user, password, driver="postgresql"):
        return URL.create(driver, username=user, password=password, host=admin["host"],
                          port=int(admin.get("port", 5432)), database=db_name).render_as_string(hide_password=False)

    owner, runtime = dsn(admin["user"], admin.get("password")), dsn(runtime_role, runtime_pass)
    owner_alembic = owner.replace("postgresql://", "postgresql+psycopg://", 1)
    alembic_env = {"INV_MIGRATION_DSN": owner_alembic, "INV_DATABASE_URL": owner_alembic}
    a.owner = owner

    def dsn_file(user, password):
        passfile = tmp_path / (user + ".pass")
        passfile.write_text(f"127.0.0.1:5432:{db_name}:{user}:{password}\n")
        passfile.chmod(0o600)
        path = tmp_path / (user + ".dsn")
        path.write_text(make_conninfo(host="127.0.0.1", port=5432, user=user, dbname=db_name, passfile=str(passfile)))
        path.chmod(0o600)
        return str(path)

    # ---- an empty database and the official installation ---------------------------------------------
    with psycopg.connect(os.environ["INV_TEST_ADMIN_DSN"], autocommit=True) as conn:
        conn.execute(sql.SQL("CREATE DATABASE {} TEMPLATE template0").format(sql.Identifier(db_name)))
    pilot, node_port = tmp_path / "pilot", free_port()
    ip = subprocess.check_output(
        ["docker", "network", "inspect", "bridge", "-f", "{{(index .IPAM.Config 0).Gateway}}"], text=True).strip()
    lan = ["tools/lan_pilot.py", "--state", str(pilot)]
    run_cli([*lan, "init", "--server-ip", ip, "--node-ip", ip, "--allow-server-node-colocation",
             "--node-port", str(node_port), "--admin-dsn-file", dsn_file("postgres", admin["password"]),
             "--runtime-dsn-file", dsn_file(runtime_role, runtime_pass)], env_extra=alembic_env, timeout=180)
    state = json.loads((pilot / "private-state.json").read_text())
    a.tenant, a.epoch, a.node = state["tenantId"], state["epoch"], state["nodeId"]
    key = Ed25519PrivateKey.generate()
    csr = x509.CertificateSigningRequestBuilder().subject_name(
        x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, a.node)])).sign(key, None)
    (tmp_path / "node.csr").write_bytes(csr.public_bytes(Encoding.PEM))
    run_cli([*lan, "enroll", "--csr", str(tmp_path / "node.csr")], env_extra=alembic_env)
    node_key = tmp_path / "node.key"
    node_key.write_bytes(key.private_bytes(Encoding.PEM, PrivateFormat.PKCS8, NoEncryption()))
    node_key.chmod(0o600)
    principal = NodePrincipal(a.tenant, a.node)
    a.tls = dict(ca_file=pilot / "ca.pem", certificate_file=pilot / "control-cert.pem",
                 key_file=pilot / "control-key.pem")
    with psycopg.connect(owner, autocommit=True) as conn:  # a database login, not an application row
        conn.execute(sql.SQL("CREATE ROLE {} LOGIN PASSWORD {} NOSUPERUSER NOBYPASSRLS IN ROLE inv_app").format(
            sql.Identifier(biz_role), sql.Literal(biz_pass)))

    # ---- the Node -------------------------------------------------------------------------------------
    node_dir = tmp_path / "node"
    (node_dir / "state").mkdir(parents=True, mode=0o700)
    node_dir.chmod(0o700)
    signing, renewal = Ed25519PrivateKey.generate(), Ed25519PrivateKey.generate()
    (node_dir / "public.key").write_bytes(signing.public_key().public_bytes_raw())
    limits = json.dumps({
        "protocols": [1, 2], "maxConcurrent": 2, "totalCpuMillis": 1500, "maxCpuMillisPerExecution": 500,
        "totalMemoryBytes": 1024**3, "maxMemoryBytesPerExecution": 128 * MIB, "maxWallSeconds": 600,
        "maxLeaseWindowSeconds": 50, "renewalPublicKeys": [{
            "state": "active", "publicKey": base64.b64encode(renewal.public_key().public_bytes_raw()).decode()}]})
    limits_file, limits_copy = node_dir / "limits.json", tmp_path / "limits-copy.json"
    limits_file.write_text(limits)
    limits_copy.write_text(limits)
    limits_file.chmod(0o644)
    subprocess.run(["sudo", "chown", "root:root", str(limits_file)], check=True)
    image = os.environ["INV_PYTHON_NODE_IMAGE"]
    profile = SandboxProfile("training:renewable:2", frozenset({image}), frozenset({"/usr/local/bin/python3"}),
                             max_timeout_seconds=120, allow_terminal=True, renewable=True)
    a.daemon, _ = start_inv_node(
        listen_addr=f"{ip}:{node_port}", tenant_id=a.tenant, node_id=a.node, epoch_id=a.epoch,
        profile_version=profile.version, python_image=image, state_dir=node_dir / "state",
        pub_key_file=node_dir / "public.key", limits_file=limits_file,
        server_files=dict(ca_file=pilot / "ca.pem", certificate_file=pilot / "public/node-cert.pem",
                          key_file=node_key),
        peer_policy=pilot / "peer-policy.json", stderr_log=node_dir / "stderr.log")
    roles = json.loads(run_cli(["tools/check_migration_roles.py"], env_extra=alembic_env).stdout)
    assert roles["ready"] is True, roles
    run_cli(["-m", "alembic", "upgrade", "head"], env_extra=alembic_env, timeout=180)

    # ---- the server's configuration --------------------------------------------------------------------
    port = free_port()
    a.origin = f"http://127.0.0.1:{port}"
    for name in ("realm", "working", "restores", "snapshots"):
        (tmp_path / name).mkdir(mode=0o700)
    a.snapshots = tmp_path / "snapshots"
    jwt = jwt_fixture(tmp_path / "realm", a.tenant, issuer=f"https://synthetic-idp.invalid/{a.tenant}")

    def private(name, value):
        path = tmp_path / name
        path.write_bytes(value if isinstance(value, bytes) else json.dumps(value).encode())
        path.chmod(0o600)
        return path

    signer = private("workspace-signer.pem", signing.private_bytes(
        Encoding.PEM, PrivateFormat.PKCS8, NoEncryption()))
    described = asdict(profile)
    for field in ("images", "executables"):
        described[field] = sorted(described[field])
    store, tls = json.loads(os.environ["INV_TEST_OBJECT_STORE"]), {k: str(v) for k, v in a.tls.items()}
    cpu, memory = new_id("res"), new_id("res")
    a.config = {
        "identity": {"tenant_id": a.tenant, "issuer": jwt.issuer, "audience": jwt.audience,
                     "client_ids": ["synthetic-web"], "jwks_file": str(jwt.path)},
        "allowedOrigins": [a.origin], "business": True, "userUploads": True,
        "configurationReadiness": {"objectStore": store},
        "workspace": {"workingRoot": str(tmp_path / "working"), "nodeId": a.node,
                      "resources": {"cpu": cpu, "memory": memory}, "profile": described,
                      "policyVersion": "journey-policy:1", "signingKeyFile": str(signer), "tls": tls,
                      "snapshotObjectRoot": str(a.snapshots), "restoreRoot": str(tmp_path / "restores"),
                      "gitRepositories": []}}
    api_config = private("api.json", a.config)
    env = a.env = {
        "INV_PROVISION_DSN": owner, "INV_NODE_OPERATOR_DSN": owner, "INV_READINESS_DSN": owner,
        "INV_API_CONFIG": str(api_config), "INV_OBSERVER_CONFIG": str(private(
            "observer.json", {"tenantId": a.tenant, "tls": tls})),
        "INV_RUNTIME_DSN": runtime, "INV_DATABASE_URL": runtime, "INV_RECOVERY_EPOCH": a.epoch,
        "INV_BUSINESS_DSN": dsn(biz_role, biz_pass, "postgresql+psycopg")}

    # ---- the operator's commands ------------------------------------------------------------------------
    a.users = {actor: business_id("user") for actor in ACTORS}

    def account(actor, *more):
        done = json.loads(run_cli([
            "tools/provision_account.py", "--tenant", a.tenant, "--user", a.users[actor], "--issuer", jwt.issuer,
            "--sub", actor, *more, "--apply", "--reason", "Official CLI account"], env_extra=env).stdout)
        assert done["linked"] is True, done

    for actor in ACTORS:
        account(actor, "--account-only")
    for actor, grant, person in (
        ("requester", "users.manage", False), ("requester", "resources.manage", False),
        ("requester", "can_contain", True), ("requester", "can_resume", False),
        ("approver1", "can_approve", True), ("approver2", "can_approve", True),
    ):
        done = confirmed(["tools/provision_operator_grants.py", "--tenant", a.tenant, "--user-id", a.users[actor],
                          "--grant", grant, *(["--person-id", str(uuid4())] if person else [])], [], env,
                         "Official CLI grant")
        assert done["applied"] is True and grant in done["after"], done
    confirmed(["tools/provision_upload_limits.py", "--tenant", a.tenant, "--max-bytes", "1073741824",
               "--max-active", "2"], [], env, "Official CLI upload limits")
    kept = json.loads(run_cli(["tools/maintain_user_uploads.py", "--tenant", a.tenant, "--epoch", a.epoch,
                               "--object-store", str(private("store.json", store))], env_extra=env).stdout)
    assert kept["errors"] == 0, kept
    run_cli(["-m", "inv.observer_worker", "--once"], env_extra=env)
    node_command = ["tools/provision_node_execution.py", "--tenant", a.tenant, "--node", a.node,
                    "--ca", tls["ca_file"], "--cert", tls["certificate_file"], "--key", tls["key_file"]]
    confirmed(node_command, ["--cpu-id", cpu, "--cpu", "1500", "--memory-id", memory, "--memory", str(1024**3)],
              env, "Official CLI node resources")
    confirmed(node_command, ["--limits", str(limits_copy)], env, "Official CLI node limits")
    for name in ("INV_API_CONFIG", "INV_RUNTIME_DSN", "INV_RECOVERY_EPOCH", "INV_BUSINESS_DSN"):
        monkeypatch.setenv(name, env[name])

    # ---- the workers of the server -----------------------------------------------------------------------
    a.db = Database(runtime, recovery_epoch=a.epoch)
    client = NodeTLSClient(**tls)
    authority = RenewalAuthority((renewal,), frozenset({"journey-policy:1"}), frozenset({profile.version}))
    delivery = NodeDelivery(a.db, client, authority=authority)
    deliveries = DeliveryWorker(a.db, delivery, output_provider=LocalObjects(a.snapshots))
    renewals = RenewalWorker(a.db, client, delivery.channels, authority)
    observer = NodeObservation(a.db, client)
    a.principal, a.channels, a.node_down = principal, delivery.channels, Event()
    stop = Event()

    def attempt(name, work):
        try:
            work()
        except Exception as exc:
            if not a.node_down.is_set():
                a.report["workerErrors"].append(f"{name}:{type(exc).__name__}:{exc}")

    def workers():
        observed = 0.0
        while not stop.is_set():
            attempt("delivery", lambda: deliveries.once(a.tenant))
            attempt("renewal", lambda: [f.result(timeout=3) for f in renewals.sweep(a.tenant)])
            if time.monotonic() - observed >= 4 and not a.node_down.is_set():
                attempt("observe", lambda: poll_resources(observer, principal, a.report))
                attempt("offline", lambda: observer.mark_offline(a.tenant))
                observed = time.monotonic()
            stop.wait(0.25)

    def serve(**settings):
        """Start the configured server, or start it again with more settings, as its operator would."""
        if a.server is not None:
            a.server.__exit__(None, None, None)
            a.server = None
        private("api.json", {**a.config, **settings})
        app = create_app()
        mount_prod_spa(app)
        a.server = served_prod_app(app, port)
        a.server.__enter__()
    a.serve = serve

    def api(actor, method, path, body=None, status=None, key=None):
        answer = httpx.request(method, a.origin + path, json=body, timeout=20, headers={
            "Authorization": "Bearer " + jwt.token(actor), "Idempotency-Key": key or uuid4().hex})
        if status is not None:
            assert answer.status_code == status, (path, answer.status_code, answer.text[:400])
        return answer
    a.api = api

    def query(statement, *args):
        with psycopg.connect(owner, options="-c default_transaction_read_only=on") as conn:
            return conn.execute(statement, args).fetchall()
    a.query = query

    def until(check, seconds=40):
        end = time.monotonic() + seconds
        while not check():
            assert time.monotonic() < end, "what was waited for did not happen in time"
            a.page.wait_for_timeout(250)
    a.until = until

    def shot(name, page=None):
        (page or a.page).screenshot(path=str(shots / (name + ".png")), full_page=True)
    a.shot = shot

    def restart_node(*more):
        """Stop the Node and start it with the same arguments and some more, on the same address."""
        a.node_down.set()
        args = list(a.daemon.args)
        a.daemon.terminate()
        a.daemon.communicate(timeout=15)
        with (node_dir / "stderr.log").open("a") as log:
            a.daemon = subprocess.Popen([*args, *more], stdout=subprocess.PIPE, stderr=log, text=True)
        line = a.daemon.stdout.readline()
        assert line, (node_dir / "stderr.log").read_text(errors="replace")[-1500:]
        before = query("SELECT clock_timestamp()")[0][0]
        a.node_down.clear()
        until(lambda: query("SELECT status='online' AND heartbeat_at>%s FROM inv.nodes WHERE node_id=%s",
                            before, a.node) == [(True,)])
    a.restart_node = restart_node

    thread = Thread(target=workers, daemon=True)
    thread.start()
    try:
        serve()
        with multi_actor_synthetic_idp(jwt, a.origin) as idp, sync_playwright() as p:
            browser = p.chromium.launch(headless=True)
            try:
                for actor in ACTORS:
                    page = browser.new_context(viewport={"width": 1520, "height": 980},
                                               accept_downloads=True).new_page()
                    page.set_default_timeout(25_000)
                    page.on("pageerror", lambda err, who=actor: a.report["pageErrors"].append([who, str(err)]))
                    a.pages[actor] = page
                a.page = a.pages["requester"]

                def login(actor):
                    """The synthetic access token lasts five minutes, so a person signs in again between parts."""
                    page = a.pages[actor]
                    page.add_init_script(f"window.__SAINTVISION_CONFIG__ = {json.dumps(idp(actor))};")
                    page.goto(a.origin + "/", wait_until="domcontentloaded")
                    page.get_by_role("button", name="조직 계정으로 로그인").click()
                    expect(page.get_by_role("button", name="로그아웃")).to_be_visible(timeout=20_000)
                    a.logins[actor] = time.monotonic()
                    return page
                a.login = login

                prepare_project(a, account, api, expect)
                try:
                    yield a
                    a.report["status"] = "PASS"
                except BaseException as exc:
                    a.report.update(status="FAIL", error=f"{type(exc).__name__}: {exc}"[:1500])
                    for actor, page in a.pages.items():
                        try:
                            shot("failure-" + actor, page)
                        except Exception:
                            pass
                    raise
                assert not a.report["pageErrors"] and not a.report["workerErrors"], a.report
            finally:
                browser.close()
    finally:
        if a.report.get("status") == "PASS" and (a.report["pageErrors"] or a.report["workerErrors"]):
            a.report["status"] = "FAIL"
        a.report.setdefault("status", "ERROR")
        (out / "report.json").write_text(json.dumps(a.report, indent=1, ensure_ascii=False, default=str) + "\n",
                                         encoding="utf-8")
        stop.set()
        thread.join(timeout=15)
        renewals.close()
        if a.server is not None:
            a.server.__exit__(None, None, None)
        if a.daemon.poll() is None:
            a.daemon.terminate()
            try:
                a.daemon.communicate(timeout=10)
            except subprocess.TimeoutExpired:
                a.daemon.kill()
                a.daemon.communicate(timeout=5)


def prepare_project(a, account, api, expect):
    """Two people end the initial stop; the project and its Workspace are made on screen."""
    def control(actor, path, body=None):
        return api(actor, "GET" if body is None else "POST", "/v1/operations/" + path, body).raise_for_status().json()

    gate = control("requester", "kill-switch")
    assert gate["killSwitchActive"]
    args = {"expectedVersion": gate["version"], "reasonCode": "maintenance"}
    asked = control("requester", "containment-approvals", dict(args, operation="clear", nodeId=None))
    for person in ("approver1", "approver2"):
        path = "containment-approvals/" + asked["approvalId"]
        voted = control(person, path + "/decision", dict(control(person, path + "/challenge", {}), decision="approve"))
    assert voted["status"] == "approved"
    cleared = control("requester", "kill-switch/clear", dict(args, approvalId=asked["approvalId"]))
    assert not cleared["control"]["killSwitchActive"]

    page = a.login("requester")
    page.get_by_role("button", name="+ 새 프로젝트").click()
    inputs = page.locator("[role='dialog'], form").last.locator("input[type='text'], input:not([type])")
    inputs.nth(0).fill("records-01")
    inputs.nth(1).fill("기록 화면 확인")
    with page.expect_response(lambda r: r.url.endswith("/v1/projects") and r.request.method == "POST") as made:
        page.get_by_role("button", name="프로젝트 생성", exact=True).click()
    assert made.value.status == 201, made.value.text()
    a.project = made.value.json()["projectId"]
    a.base = "/v1/projects/" + a.project
    expect(page.get_by_role("button", name="Workspaces (S03)", exact=True)).to_be_visible(timeout=15_000)
    for actor in ("approver1", "approver2"):
        api("requester", "PUT", f"{a.base}/members/{a.users[actor]}", {"roleCode": "approver"}, 200)
    for actor in ACTORS:
        account(actor, "--project", a.project, "--grant", "request" if actor == "requester" else "approve")
    confirmed(["tools/provision_project_execution.py", "--tenant", a.tenant, "--project", a.project],
              ["--assign-node", a.node, "--quota-bytes", str(128 * MIB), "--cpu-millis", "1500",
               "--memory-bytes", str(512 * MIB)], a.env, "Official CLI project node assignment")
    page.get_by_role("button", name="Workspaces (S03)", exact=True).click()
    page.wait_for_timeout(800)
    page.get_by_role("button", name="+ 새 Workspace 생성").first.click()
    page.locator("[role='dialog'], form").last.locator("input").first.fill("work-journey-01")
    with page.expect_response(lambda r: r.url.endswith("/workspaces") and r.request.method == "POST") as made:
        page.get_by_role("button", name="Workspace 생성", exact=True).click()
    assert made.value.status == 201, made.value.text()
    if made.value.json().get("status") != "ready":
        retry = page.get_by_role("button", name="준비 완료 재시도 (ready 전환)")
        if retry.count():
            retry.first.click()
    expect(page.get_by_text("상태: 준비 완료(ready)")).to_be_visible(timeout=15_000)
    a.report["installation"] = {"commands": ["lan_pilot.py init", "lan_pilot.py enroll", "alembic upgrade head"],
                                "initialStopClearedByTwoPeople": True, "projectAndWorkspaceOnScreen": True}


def run_program(a, name, code, state):
    """One program, asked for in the Studio, approved by two people on screen and run on the real Node."""
    from playwright.sync_api import expect
    for actor in ACTORS:
        a.login(actor)
    page = a.page
    page.get_by_role("button", name="Workspaces (S03)", exact=True).click()
    page.wait_for_timeout(300)
    page.get_by_role("button", name="🚀 개발 Studio (통합)", exact=True).click()
    page.wait_for_timeout(300)
    pick = page.get_by_role("button", name="워크스페이스 work-journey-01 선택")
    if not pick.count() and page.get_by_test_id("studio-stepper-step-1").count():
        page.get_by_test_id("studio-stepper-step-1").first.click()
    with page.expect_response(lambda r: "/start-readiness" in r.url) as ready:
        pick.click()
    assert ready.value.status == 200 and ready.value.json()["canPrepare"] is True, ready.value.text()
    page.get_by_role("button", name="다음: 자원 배치 & 노드 검토 →").click()
    page.get_by_test_id("studio-cpu-size").select_option("0.5")
    page.get_by_test_id("studio-memory-size").select_option("0.125")
    page.get_by_role("button", name="다음: 코드 편집 & 실행 설정 →").click()
    while page.get_by_test_id("studio-remove-file").count():
        page.get_by_test_id("studio-remove-file").first.click()
    page.get_by_test_id("studio-new-file-path").fill("scripts/run_demo.py")
    page.get_by_role("button", name="파일 만들기", exact=True).click()
    page.locator("textarea").first.fill(code)
    page.get_by_test_id("studio-run-objective-input").fill("UI " + name)
    page.get_by_test_id("studio-start-terminal").set_checked(False)
    with page.expect_response(lambda r: r.url.endswith("/start/prepare")) as prepared:
        page.get_by_role("button", name="⚡ 실행 준비 요청 (Create + Prepare)").click()
    assert prepared.value.status == 201, prepared.value.text()
    answer = prepared.value.json()
    run, wanted = extract_run_id(prepared.value, answer), answer["approval"]["approvalId"]
    for actor, label in (("approver1", "승인 확정"), ("approver2", "2차 최종 승인 확정")):
        voter = a.pages[actor]
        voter.get_by_role("button", name="승인 센터", exact=True).click()
        voter.get_by_test_id(f"approval-item-{wanted}").first.click()
        button = voter.get_by_role("button", name=label, exact=True)
        expect(button).to_be_enabled(timeout=15_000)
        with voter.expect_response(lambda r: r.url.endswith("/decision")) as voted:
            button.click()
        assert voted.value.status == 200, voted.value.text()
    page.get_by_role("button", name="승인 상태 다시 확인", exact=True).click()
    expect(page.get_by_test_id("studio-start-approval-status")).to_contain_text("approved", timeout=15_000)
    with page.expect_response(lambda r: r.url.endswith("/start/enqueue")) as started:
        page.get_by_role("button", name="승인된 작업 시작 접수", exact=True).click()
    assert started.value.status == 202, started.value.text()
    a.until(lambda: a.api("requester", "GET", f"{a.base}/runs/{run}", status=200).json()["state"]
            in ("succeeded", "failed", "cancelled"), 90)
    assert a.api("requester", "GET", f"{a.base}/runs/{run}").json()["state"] == state
    (receipt,), = a.query("""SELECT n.envelope FROM inv.execution_attempts x
        JOIN inv.node_stop_receipts n USING(tenant_id,command_id) WHERE x.run_id=%s""", run)
    assert receipt["processStarted"] is True, receipt
    a.seen.setdefault("runs", {})[name] = {"runId": run, "state": state, "exitCode": receipt["exitCode"],
                                          "reason": receipt["reason"]}
    return run


def open_run(page, run):
    page.get_by_role("button", name="Runs 실행", exact=True).click()
    page.get_by_test_id(f"run-select-btn-{run}").click()
    page.get_by_test_id("run-detail-status-badge").wait_for()
