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
from threading import Event, Thread
import time
import traceback
from urllib.parse import parse_qs, urlencode, urlsplit
from uuid import uuid4

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from cryptography.hazmat.primitives.serialization import Encoding, NoEncryption, PrivateFormat
from fastapi import HTTPException
from fastapi.responses import FileResponse

from inv.ids import new_id
from inv.sandbox import SandboxProfile
from jwt_support import jwt_fixture
from saintvision.ids import new_id as business_id
from test_fabric_screen_proof import run_cli, start_inv_node, multi_actor_synthetic_idp, DEMO_PROGRAM, extract_run_id
import httpx, shutil
from playwright.sync_api import sync_playwright, expect
from cryptography import x509
from cryptography.x509.oid import NameOID
def mark(message):
    print(message, flush=True)
def record_cli(step,*args): mark(step)
def record_check(step,status,*args):
    mark(step)
    assert status=="PASS"
def add_finding(*args): raise AssertionError(args[0])
def take_shot(*args): return None
def command(*args): subprocess.run(args,check=True)
def pc3(action): command("bash","deploy/release/pc3-services.sh",action)
assert os.environ['RUNNER_ENVIRONMENT']=='github-hosted'
tmp_path=Path(os.environ['PRIVATE'])
state=tmp_path/'pilot'
pilot=['tools/lan_pilot.py','--state',str(state)]
data=json.loads((state/'private-state.json').read_text())
addr=data['nodeIP']
tenant_id,epoch_id,node_id=data['tenantId'],data['epoch'],data['nodeId']
owner_dsn,runtime_dsn=data['adminDSN'],data['runtimeDSN']
biz_dsn=os.environ['INV_BUSINESS_DSN'].replace('@postgres/', '@127.0.0.1:5432/')
origin='https://portal.sv.lan'
report=dict(pageErrors=[],checks={},findings=[])
daemon_holder={}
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

key = Ed25519PrivateKey.generate()
csr = (
    x509.CertificateSigningRequestBuilder()
    .subject_name(x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, node_id)]))
    .sign(key, None)
)
(state / "csr.pem").write_bytes(csr.public_bytes(Encoding.PEM))
(state / "node.key").write_bytes(key.private_bytes(Encoding.PEM, PrivateFormat.PKCS8, NoEncryption()))
(state / "node.key").chmod(0o600)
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
realm = tmp_path / "realm"
realm.mkdir(mode=0o700)
jwt_fix = jwt_fixture(realm, tenant_id, issuer=issuer)

mark('Configure private service volumes')
bundle=tmp_path/'bundle'
bundle.mkdir(mode=0o700)
for src,dest in [(jwt_fix.path,'jwks.json'),(state/'ca.pem','ca.pem'),(state/'control-cert.pem','client.pem'),(state/'control-key.pem','client.key')]:
    shutil.copyfile(src,bundle/dest)
for k,name in [(signing_key,'sign.key'),(renewal_key,'renew.key')]:
    (bundle/name).write_bytes(k.private_bytes(Encoding.PEM, PrivateFormat.PKCS8, NoEncryption()))
profile_dict=asdict(profile)
for field in ('images','executables'): profile_dict[field]=sorted(profile_dict[field])
a='/run/saintvision/'
w='/run/saintvision-worker/'
for name in ['ca.pem','client.pem','client.key']: shutil.copyfile(bundle/name,bundle/('worker-'+name))
def tls(prefix): return dict(ca_file=prefix+'ca.pem',certificate_file=prefix+'client.pem',key_file=prefix+'client.key')
api_config_path=bundle/'api.json'
api_config_path.write_text(json.dumps(dict(identity=dict(tenant_id=tenant_id,issuer=jwt_fix.issuer,audience=jwt_fix.audience,client_ids=['synthetic-web'],jwks_file=a+'jwks.json'),allowedOrigins=[origin],business=True,workspace=dict(workingRoot='/var/lib/saintvision/working',snapshotObjectRoot='/var/lib/saintvision/objects',restoreRoot='/var/lib/saintvision/restore',nodeId=node_id,resources=dict(cpu=cpu_res_id,memory=mem_res_id),profile=profile_dict,policyVersion='journey-policy:1',signingKeyFile=a+'sign.key',tls=tls(a)))))
(bundle/'worker.json').write_text(json.dumps(dict(tenantId=tenant_id,outputRoot='/var/lib/saintvision/objects',tls=tls(w+'worker-'),lanes=dict(execution=2,control=5),renewal=dict(keyFiles=[w+'renew.key'],policyVersions=['journey-policy:1'],profileVersions=[profile.version]))))
dsn=tmp_path/'runtime.dsn'
dsn.write_text(os.environ['INV_RUNTIME_DSN'])
command('python','tools/prepare_server_config.py','--image',os.environ['BACKEND'],'--directory',str(bundle),'--worker-volume',os.environ['INV_WORKER_CONFIG_VOLUME'],'--volume',os.environ['INV_CONFIG_VOLUME'],'--observer-dsn-file',str(dsn))
if sys.argv[1:] == ['failed-upgrade']:
    from failed_upgrade import rehearse
    rehearse(tmp_path, bundle, jwt_fix, owner_dsn)
    sys.exit(0)
pc3('preflight')
mark('Candidate preflight before migration OK')
command(sys.executable, '-m', 'alembic', 'upgrade', 'head')
command('docker','exec','saintvision-postgres','psql','-X','-U','postgres','-d','saintvision','-Atqc',
        'select version_num from public.alembic_version')
def launch(first=False):
    command("bash","tests/pc3_frozen_copy.sh")
    pc3('preflight')
    if first:
        subprocess.run(["bash","deploy/release/pc3-services.sh","up"],check=True,
                       env=dict(os.environ,INV_RECREATE_DATA="postgres"))
    else:
        pc3("up")
    command('curl','-fsS','--retry','30','--retry-all-errors','--retry-delay','1','http://127.0.0.1:8080/readyz')

launch(first=True)
mark('Release services started, enrolling')
run_cli([*pilot, "enroll", "--csr", str(state / "csr.pem")], env_extra={})
stderr_log = node_dir / "inv-node-stderr.log"
start_order = sys.argv[1:] == ["start-order"]
if start_order:
    import order_probe

    order_probe.setup(tmp_path, tenant_id, node_id, epoch_id, profile.version,
                      python_image, addr, data["nodePort"], runtime_dsn)
else:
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

mark('Node enrolled and started')
op_env = {
    "INV_PROVISION_DSN": owner_dsn,
    "INV_NODE_OPERATOR_DSN": owner_dsn,
    "INV_READINESS_DSN": owner_dsn,
    "INV_API_CONFIG": str(api_config_path),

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

time.sleep(12)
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
(tmp_path/"arm").touch()
for _ in range(150):
    if (tmp_path/"held").exists():
        break
    time.sleep(0.1)
assert (tmp_path/"held").exists()
try:
    result = run_cli([*ne_base, *res_args, "--check"], env_extra=op_env, allowed_codes=(0,2))
finally:
    (tmp_path/"arm").unlink()
count = stderr_log.read_bytes().count(b"snapshot-busy-429")
assert count == 3, count
assert result.returncode == 2
assert json.loads(result.stdout) == {"refused":"NODE_OBSERVATION_BUSY"}
print("persistent observation: three snapshot 429, rc=2 NODE_OBSERVATION_BUSY")
time.sleep(0.5)
(tmp_path/"held").unlink()
(tmp_path/"release-on-busy").touch()
(tmp_path/"arm").touch()
for _ in range(150):
    if (tmp_path/"held").exists():
        break
    time.sleep(0.1)
assert (tmp_path/"held").exists()
result = run_cli([*ne_base, *res_args, "--check"], env_extra=op_env, allowed_codes=(0,2))
assert result.returncode == 0 and json.loads(result.stdout)["confirm"]
delta = stderr_log.read_bytes().count(b"snapshot-busy-429") - count
assert 1 <= delta <= 2
print("temporary observation: busy count", delta, "then rc=0")
if len(sys.argv) == 1:
    try:
        import first_job_events as events
        before = events.snapshot(owner_dsn, tenant_id, node_id)
        events.append({"beforeCheck": before})
        mark("before-check " + json.dumps(before))
    except Exception:
        pass  # Diagnostics must never decide the rehearsal.
try:
    res_chk = json.loads(run_cli([*ne_base, *res_args, "--check"], env_extra=op_env).stdout)
except (AssertionError, subprocess.TimeoutExpired) as exc:
    # The CLI helper's original assertion contains the command line and paths.
    category = "CHECK_CONNECTION_AND_INPUT" if "CHECK_CONNECTION_AND_INPUT" in str(exc) else "failed"
    raise AssertionError("node resource check " + category) from None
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

with multi_actor_synthetic_idp(jwt_fix, origin) as idp_for:
    base=idp_for("requester")["idpTokenUrl"].removesuffix("/token")
    from test_role_gateway_live import certificates
    root = Path.cwd() / ".work" / "managed-443"
    root.mkdir(parents=True)
    certs = root / "certs"
    certificates(certs)
    live = root / "live"
    live.mkdir()
    live.chmod(0o755)  # nginx workers traverse the read-only web root under umask 077.
    (live/"idp.conf").write_text("server { listen 443 ssl; server_name idp.sv.lan; ssl_certificate /etc/nginx/certs/portal.crt; ssl_certificate_key /etc/nginx/certs/portal.key; location / { proxy_pass "+base+"; } }")
    (live/"cp-gateway.conf").write_text("server { listen 443 ssl; server_name cp.sv.lan; ssl_certificate /etc/nginx/certs/cp.crt; ssl_certificate_key /etc/nginx/certs/cp.key; location / { proxy_pass http://127.0.0.1:8080; } }")
    candidate = root/"candidate"
    candidate.mkdir()
    template = Path("deploy/release/nginx/default-gateway.conf.template").read_text()
    (candidate/"default-gateway.conf").write_text(template.replace("@HTTPS_PORT@", "443").replace(
        "@DEFAULT_CERTIFICATE@", "/etc/nginx/certs/cp.crt").replace("@DEFAULT_CERTIFICATE_KEY@", "/etc/nginx/certs/cp.key"))
    (candidate/"portal-gateway.conf").write_text((tmp_path/"nginx/portal.conf").read_text().replace(
        "/cert.pem", "/etc/nginx/certs/portal.crt").replace("/key.pem", "/etc/nginx/certs/portal.key"))
    shutil.copytree("apps/web/dist", candidate/"portal-assets")
    compose = root / "compose.json"
    compose.write_text(json.dumps({"services":{"gateway":{
        "image":"nginx:1.27-alpine","container_name":"saintvision-web","network_mode":"host",
        "restart":"unless-stopped","volumes":[
            f"{Path.cwd()}/deploy/release/nginx/nginx.conf:/etc/nginx/nginx.conf:ro",
            f"{live}:/usr/share/nginx:ro", f"{live}:/etc/nginx/conf.d:ro", f"{certs}:/etc/nginx/certs:ro"]}}}))
    from pc3_gateway_start import require_unoccupied_gateway_port, wait_for_initial_api

    require_unoccupied_gateway_port()
    command("docker","compose","-f",str(compose),"up","-d")
    os.environ["INV_GATEWAY_MANAGER"]="container:saintvision-web"
    def web_state():
        return subprocess.check_output(["docker","inspect","-f","{{.Id}} {{.State.StartedAt}}","saintvision-web"], text=True).split()
    def gateway(action, *args):
        command(sys.executable, "tools/role_gateway_apply.py", action, "--live", str(live), *args)
    def wait_portal():
        command("curl","-fsS","--cacert",str(certs/"ca.crt"),"--retry","20","--retry-all-errors",
                "--retry-delay","1","--resolve","portal.sv.lan:443:127.0.0.1",origin+"/healthz")
    def verify_gateway():
        wait_portal()
        gateway("verify","--ca",str(certs/"ca.crt"),"--portal-cert",str(certs/"portal.crt"),
                "--api-cert",str(certs/"cp.crt"))
    wait_for_initial_api(live, certs)
    gateway("inspect")
    api_args = ["--ca",str(certs/"ca.crt"),"--api-cert",str(certs/"cp.crt")]
    gateway("verify-api",*api_args)
    original = {path.name:path.read_bytes() for path in live.iterdir()}
    check = "docker exec saintvision-web nginx -t"
    reload_cmd = "docker exec saintvision-web nginx -s reload"
    sha = os.environ["GITHUB_SHA"]
    def install(directory):
        approval = ["--backup",str(directory),"--rollback",reload_cmd,"--heartbeat",check,
                    "--source-sha",sha,"--approved-sha",sha,"--execute"]
        gateway("apply","--candidate",str(candidate),"--validate",check,"--postcheck",reload_cmd,*approval)
        assert (directory/".portal-absent.json").is_file()
        verify_gateway()
        return approval
    first = install(root/"first")
    gateway("rollback",*first)
    assert original == {path.name:path.read_bytes() for path in live.iterdir()}
    gateway("verify-api",*api_args)
    mark("First manual rollback restored API without portal files")
    install(root/"backup")
    # A valid CA alone does not identify the expected leaf certificate.
    bad_pin = subprocess.run([sys.executable,"tools/role_gateway_apply.py","verify","--live",str(live),
                              "--ca",str(certs/"ca.crt"),"--portal-cert",str(certs/"cp.crt"),
                              "--api-cert",str(certs/"cp.crt")], capture_output=True, text=True)
    assert bad_pin.returncode == 1 and "certificate mismatch" in json.loads(bad_pin.stdout)["reason"]
    def api(method, path, body=None, actor="requester"):
        r = httpx.request(
            method,
            "http://127.0.0.1:8080/v1/" + path,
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
    if start_order:
        order_probe.probe(certs, runtime_dsn, node_id, api)
        verify_gateway()
    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True)
        contexts = {}
        pages = {}
        for actor in ("requester", "approver1", "approver2"):
            ctx = browser.new_context(ignore_https_errors=True, viewport={"width": 1520, "height": 980}, accept_downloads=True)
            page = ctx.new_page()
            page.set_default_timeout(25_000)
            page.on(
                "pageerror",
                lambda err, a=actor: report["pageErrors"].append({"actor": a, "error": str(err)}),
            )
            contexts[actor] = ctx
            pages[actor] = page

        def login_actor(actor: str, page):
            cfg = {k:v.replace(base,'https://idp.sv.lan') for k,v in idp_for(actor).items()}
            page.add_init_script(f"window.__SAINTVISION_CONFIG__ = {json.dumps(cfg)};")
            page.goto(origin + "/", wait_until="domcontentloaded")
            btn = page.get_by_role("button", name="조직 계정으로 로그인")
            expect(btn).to_be_visible(timeout=15_000)
            btn.click()
            expect(page.get_by_role("button", name="로그아웃")).to_be_visible(timeout=20_000)

        for actor in ("requester", "approver1", "approver2"):
            login_actor(actor, pages[actor])
        req_page, app1_page, app2_page = pages["requester"], pages["approver1"], pages["approver2"]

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
                f"http://127.0.0.1:8080/v1/projects/{project_id}/members/{user_ids[actor]}",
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
                item1_again = app1_page.get_by_test_id(f"approval-item-{approval_id}")
                if item1_again.count() > 0:
                    item1_again.first.click()
                    time.sleep(0.4)
                any_approve_btn = app1_page.get_by_role(
                    "button", name=re.compile(r"(승인 확정|2차 최종 승인 확정)")
                )
                self_blocked_ok = any_approve_btn.count() == 0 or all(
                    b.is_disabled() for b in any_approve_btn.all()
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
            time.sleep(0.4)

            progress_el = app2_page.get_by_test_id("approval-progress")
            progress_text = progress_el.first.inner_text() if progress_el.count() > 0 else ""
            btn2 = app2_page.get_by_role("button", name="2차 최종 승인 확정", exact=True)
            has_second_label = btn2.count() > 0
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

            target_btn = (
                btn2
                if has_second_label
                else app2_page.get_by_role("button", name="승인 확정", exact=True)
            )
            expect(target_btn).to_be_enabled(timeout=15_000)
            with app2_page.expect_response(lambda r: r.url.endswith("/decision")) as d2:
                target_btn.click()
            assert d2.value.status == 200, d2.value.text()
            take_shot(app2_page, f"{tag}_approver2_done.png")

        # =====================================================================

        for attempt in range(2):
            mark(f'Browser request {attempt+1}')
            run1_id,run1_approval_id,_,_=studio_prepare_run('scripts/run_demo.py',DEMO_PROGRAM,'Release journey '+str(attempt))
            approve_two_people_strict(run1_approval_id, 'approval')
            req_page.get_by_role("button", name="승인 상태 다시 확인", exact=True).click()
            expect(req_page.get_by_test_id("studio-start-approval-status")).to_contain_text(
                "approved", timeout=15_000
            )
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

            assert studio_exit0_ok and not stale_receipt_bug
            mark('Verified SUCCEEDED and exit 0 '+run1_id)
            if attempt: break
            req_page.get_by_role('button',name='Nodes 인벤토리',exact=True).click()
            card=req_page.get_by_test_id('node-card-'+node_id)
            expect(card).to_be_visible()
            expect(card).to_contain_text('새 작업을 받을 수 있음',timeout=30000)
            observed = {}
            def note_response(response):
                if urlsplit(response.url).path != "/v1/nodes" or response.status != 200:
                    return
                for row in response.json()["items"]:
                    if (row["nodeId"] == node_id and row["status"] == "lost"
                            and row.get("labels", {}).get("availabilityReason") == "offline"):
                        # The browser driver and PG container use the same Linux host UTC clock.
                        # Use the heartbeat on this exact offline response, including in-flight polls.
                        observed.setdefault("server", datetime.now(timezone.utc))
                        observed.setdefault("heartbeat", row["lastHeartbeatAt"])
            started = time.monotonic()
            utc_start = datetime.now(timezone.utc)
            req_page.on("response", note_response)
            if start_order:
                command("docker", "pause", "order-node")
            else:
                daemon_holder["proc"].send_signal(__import__("signal").SIGSTOP)
            expect(card).to_contain_text("OFFLINE", timeout=60000)
            badge_at = datetime.now(timezone.utc)
            expect(card).to_contain_text("서버가 오프라인으로 판정함", timeout=max(1, (60 - (time.monotonic() - started)) * 1000))
            reason_at = datetime.now(timezone.utc)
            req_page.remove_listener("response", note_response)
            assert observed.get("heartbeat"), "missing lastHeartbeatAt on offline response"
            last = datetime.fromisoformat(observed["heartbeat"].replace("Z", "+00:00"))
            assert last.utcoffset() is not None
            assert abs((reason_at - utc_start).total_seconds() - (time.monotonic() - started)) < 0.1
            badge, server, reason = [(at - last).total_seconds() for at in
                                     (badge_at, observed["server"], reason_at)]
            mark(f'Loss: lastHeartbeatAt={last.isoformat()} automatic badge={badge:.6f}s, '
                 f'server={server:.6f}s, reason={reason:.6f}s')
            assert all(0 <= elapsed <= 60 for elapsed in (badge, server, reason))
            if start_order:
                command("docker", "unpause", "order-node")
            else:
                daemon_holder["proc"].send_signal(__import__("signal").SIGCONT)
            expect(card).to_contain_text('새 작업을 받을 수 있음',timeout=30000)
            mark('Recovery shown')
            if start_order:
                break  # The full stack already restarted three times before this job.
            before = web_state()
            pc3('stop')
            gateway_start = time.monotonic()
            command("sudo","systemctl","restart","docker")
            wait_portal()
            mark(f"Docker restart to successful portal response={time.monotonic()-gateway_start:.6f}s")
            pc3('recover-data')
            command('curl','-fsS','--retry','30','--retry-all-errors','--retry-delay','1','http://127.0.0.1:9000/minio/health/live')
            launch()
            verify_gateway()
            after = web_state()
            assert before[0] == after[0] and before[1] != after[1]
            mark("Existing gateway automatically restarted and verified after Docker restart")
            # Access tokens live only in the page. Sign in again after the full restart.
            for actor, page in pages.items():
                login_actor(actor, page)
            mark("All actors signed in again after restart")
        assert not report["pageErrors"]
        browser.close()
