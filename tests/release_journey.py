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
import order_probe
order_probe.setup(tmp_path,tenant_id,node_id,epoch_id,profile.version,python_image,addr,data["nodePort"],runtime_dsn)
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
    command("curl","-fsS","--cacert",str(certs/"ca.crt"),"--retry","20","--retry-all-errors",
            "--retry-delay","1","--resolve","cp.sv.lan:443:127.0.0.1","https://cp.sv.lan/readyz")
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
    order_probe.probe(certs,runtime_dsn,node_id,api)
    verify_gateway()
    mark("ORDER COMPLETE")
