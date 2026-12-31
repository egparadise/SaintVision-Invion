"""Disposable GitHub Actions rehearsal of SEQUENCE-r12 PC3 upgrade (0074 -> 0089) & full rollback.

Exercises the exact SEQUENCE-r12 01b-1 / 01b-2 / 0089-cleanup / transition-rebind-clean-cluster /
01b-1-rollback / re-upgrade commands on disposable Docker containers with synthetic data.
Synthetic timings are NOT real PC3 maintenance window durations.
"""
from __future__ import annotations

import base64
from datetime import datetime, timedelta, timezone
import hashlib
import json
import os
from pathlib import Path
import re
import secrets
import shutil
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
from uuid import uuid4

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.x509.oid import ExtendedKeyUsageOID, NameOID
import jwt
import psycopg
from psycopg import sql

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "services" / "control-plane" / "src"))

from inv.identity import public_subject as oidc_subject_id
from inv.ids import new_id

MINIO_IMAGE = "docker.io/coollabsio/minio@sha256:72b4794d7faa001823364f8ee239717141327fc450a3264414f573a6abf3c629"
NGINX_IMAGE = "nginx@sha256:83cc137be6094da4a311e2882a048eb15d463ff06250f4c05dd611d27468bdce"
POSTGRES_IMAGE = "postgres:16-alpine"
PROJECT = "svpc3"
NETWORK = f"{PROJECT}_saintvision-net"
PG_VOLUME = "rehearsal_pc3_pg_data"
MINIO_VOLUME = "rehearsal_pc3_minio_data"
API_CFG_VOLUME = "rehearsal_pc3_api_cfg"
WORKER_CFG_VOLUME = "rehearsal_pc3_worker_cfg"
REPORT_PATH = ROOT / ".work" / "r12-pc3-rehearsal-report.json"

MAINTAIN_SH_BODY = r"""#!/bin/bash
set -euo pipefail
set -a
. /etc/saintvision/upload/current.env
set +a
test "$INV_UPLOAD_TLS" = 1
test "$INV_UPLOAD_PROOF_DIR" = /run/sv-upload-proof
docker compose --project-name "$INV_RELEASE_COMPOSE_PROJECT" -f docker-compose.prod.yml \
  -f deploy/release/pc3-upload-client.compose.yml run --no-deps --pull never --rm -T control-plane python -B - <<'PY'
import json, os, subprocess, sys, tempfile
from pathlib import Path
try:
    cfg = json.loads(Path(os.environ["INV_API_CONFIG"]).read_bytes())
    store = cfg["configurationReadiness"]["objectStore"]
    assert not any(k in os.environ for k in ("MINIO_ROOT_USER", "MINIO_ROOT_PASSWORD"))
    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp) / "store.json"
        path.write_text(json.dumps(store))
        result = subprocess.run([sys.executable, "-B", "tools/maintain_user_uploads.py",
                                 "--tenant", cfg["identity"]["tenant_id"],
                                 "--epoch", os.environ["INV_RECOVERY_EPOCH"], "--object-store", str(path)],
                                env=dict(os.environ, INV_DATABASE_URL=os.environ["INV_RUNTIME_DSN"]),
                                capture_output=True, timeout=130)
        counts = json.loads(result.stdout)
        if (set(counts) != {"pending", "verifying", "due", "errors"}
                or any(type(n) is not int or n < 0 for n in counts.values())
                or result.returncode != int(any(counts.values()))):
            raise ValueError
        print(json.dumps(counts, sort_keys=True))
        sys.exit(result.returncode)
except Exception:
    sys.exit("Upload maintenance unavailable")
PY
"""


def run_cmd(cmd, *, env=None, cwd=ROOT, input_bytes=None, check=True, timeout=300):
    res = subprocess.run(
        cmd,
        cwd=cwd,
        env=env,
        input=input_bytes,
        capture_output=True,
        timeout=timeout,
    )
    if check and res.returncode != 0:
        out = res.stdout.decode("utf-8", errors="replace")[-1500:]
        err = res.stderr.decode("utf-8", errors="replace")[-1500:]
        raise RuntimeError(f"Command failed (rc={res.returncode}): {cmd}\nSTDOUT:\n{out}\nSTDERR:\n{err}")
    return res


def b64url_uint(n: int) -> str:
    raw = n.to_bytes((n.bit_length() + 7) // 8, "big")
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii")


def make_ca_and_leaf(tls_dir: Path, ca_path: Path, bundle_path: Path, hostname: str):
    ca_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    ca_subject = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "SaintVision Rehearsal Internal CA")])
    now = datetime.now(timezone.utc)
    ca_cert = (
        x509.CertificateBuilder()
        .subject_name(ca_subject)
        .issuer_name(ca_subject)
        .public_key(ca_key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - timedelta(minutes=5))
        .not_valid_after(now + timedelta(days=30))
        .add_extension(x509.BasicConstraints(ca=True, path_length=None), critical=True)
        .add_extension(
            x509.KeyUsage(
                digital_signature=False,
                content_commitment=False,
                key_encipherment=False,
                data_encipherment=False,
                key_agreement=False,
                key_cert_sign=True,
                crl_sign=True,
                encipher_only=False,
                decipher_only=False,
            ),
            critical=True,
        )
        .add_extension(x509.SubjectKeyIdentifier.from_public_key(ca_key.public_key()), critical=False)
        .sign(ca_key, hashes.SHA256())
    )
    leaf_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    leaf_subject = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, hostname)])
    leaf_cert = (
        x509.CertificateBuilder()
        .subject_name(leaf_subject)
        .issuer_name(ca_cert.subject)
        .public_key(leaf_key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - timedelta(minutes=5))
        .not_valid_after(now + timedelta(days=30))
        .add_extension(x509.SubjectAlternativeName([x509.DNSName(hostname)]), critical=False)
        .add_extension(x509.BasicConstraints(ca=False, path_length=None), critical=True)
        .add_extension(x509.ExtendedKeyUsage([ExtendedKeyUsageOID.SERVER_AUTH]), critical=False)
        .add_extension(x509.SubjectKeyIdentifier.from_public_key(leaf_key.public_key()), critical=False)
        .add_extension(x509.AuthorityKeyIdentifier.from_issuer_public_key(ca_key.public_key()), critical=False)
        .sign(ca_key, hashes.SHA256())
    )
    ca_pem = ca_cert.public_bytes(serialization.Encoding.PEM)
    leaf_pem = leaf_cert.public_bytes(serialization.Encoding.PEM)
    leaf_key_pem = leaf_key.private_bytes(
        serialization.Encoding.PEM,
        serialization.PrivateFormat.PKCS8,
        serialization.NoEncryption(),
    )
    tls_dir.mkdir(parents=True, exist_ok=True)
    os.chmod(tls_dir, 0o700)
    (tls_dir / "fullchain.pem").write_bytes(leaf_pem + ca_pem)
    os.chmod(tls_dir / "fullchain.pem", 0o644)
    (tls_dir / "key.pem").write_bytes(leaf_key_pem)
    os.chmod(tls_dir / "key.pem", 0o600)
    ca_path.parent.mkdir(parents=True, exist_ok=True)
    ca_path.write_bytes(ca_pem)
    os.chmod(ca_path, 0o644)
    system_ca = Path("/etc/ssl/certs/ca-certificates.crt")
    bundle_bytes = (system_ca.read_bytes() if system_ca.is_file() else b"") + b"\n" + ca_pem
    bundle_path.write_bytes(bundle_bytes)
    os.chmod(bundle_path, 0o644)


def make_oidc_keypair(issuer: str):
    private_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    pub = private_key.public_key().public_numbers()
    kid = "rehearsal-key-1"
    jwks = {
        "issuer": issuer,
        "expiresAt": int(time.time()) + 86400,
        "keys": [
            {
                "kty": "RSA",
                "use": "sig",
                "alg": "RS256",
                "kid": kid,
                "n": b64url_uint(pub.n),
                "e": b64url_uint(pub.e),
            }
        ],
    }
    pem = private_key.private_bytes(
        serialization.Encoding.PEM,
        serialization.PrivateFormat.PKCS8,
        serialization.NoEncryption(),
    )
    return kid, pem, jwks


def mint_access_token(issuer: str, raw_sub: str, audience: str, kid: str, priv_pem: bytes) -> str:
    now = int(time.time())
    return jwt.encode(
        {
            "iss": issuer,
            "sub": raw_sub,
            "aud": audience,
            "jti": str(uuid4()),
            "client_id": "rehearsal-web",
            "scope": "openid inv.api",
            "iat": now - 5,
            "exp": now + 300,
        },
        priv_pem,
        algorithm="RS256",
        headers={"kid": kid, "typ": "at+jwt"},
    )


def populate_docker_volume(volume: str, files: dict[str, tuple[bytes, int, str]]):
    with tempfile.TemporaryDirectory() as staging:
        stage = Path(staging)
        cmds = []
        for rel, (content, mode, owner) in files.items():
            target = stage / rel
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(content)
            cmds.append(f"cp /src/{rel} /dst/{rel} && chmod {oct(mode)[2:]} /dst/{rel} && chown {owner} /dst/{rel}")
        run_cmd(
            [
                "docker", "run", "--rm",
                "-v", f"{volume}:/dst",
                "-v", f"{staging}:/src:ro",
                POSTGRES_IMAGE, "sh", "-ec", " && ".join(cmds),
            ]
        )


def build_labeled_image(base_tag: str, label_value: str, target_tag: str) -> str:
    with tempfile.TemporaryDirectory() as tmp:
        df = Path(tmp) / "Dockerfile"
        df.write_text(f"FROM {base_tag}\nLABEL sv.rehearsal.release={label_value}\n", encoding="utf-8")
        run_cmd(["docker", "build", "-q", "-t", target_tag, tmp])
    return run_cmd(["docker", "image", "inspect", "--format", "{{.Id}}", target_tag]).stdout.decode().strip()


def container_image_id(name: str) -> str:
    return run_cmd(["docker", "inspect", "--format", "{{.Image}}", name]).stdout.decode().strip()


def container_running(name: str) -> bool:
    out = run_cmd(["docker", "inspect", "--format", "{{.State.Running}}", name]).stdout.decode().strip()
    return out == "true"


def wait_pg(dsn: str, timeout: float = 30.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        try:
            with psycopg.connect(dsn, connect_timeout=2) as conn:
                conn.execute("SELECT 1")
                return
        except psycopg.Error:
            time.sleep(0.5)
    raise RuntimeError(f"PostgreSQL did not become ready: {dsn}")


def wait_http(url: str, timeout: float = 45.0):
    deadline = time.monotonic() + timeout
    last_err = None
    while time.monotonic() < deadline:
        try:
            with urllib.request.urlopen(url, timeout=3) as resp:
                if resp.status == 200:
                    return resp.read().decode("utf-8", errors="replace")
        except Exception as exc:
            last_err = exc
            time.sleep(0.5)
    raise RuntimeError(f"HTTP endpoint {url} did not return 200 (last_err={last_err})")


def http_get(url: str, headers: dict[str, str] | None = None):
    req = urllib.request.Request(url, headers=headers or {}, method="GET")
    try:
        with urllib.request.urlopen(req, timeout=5) as resp:
            return resp.status, resp.read().decode("utf-8", errors="replace")
    except urllib.error.HTTPError as exc:
        return exc.code, exc.read().decode("utf-8", errors="replace")


def filter_roles_sql(raw_sql: str, *, exclude_per_db_oid: int | None = None) -> bytes:
    """Filter pg_dumpall --roles-only for replay on a fresh PG cluster (skip bootstrap postgres & per-DB transition roles)."""
    oid_re = (
        re.compile(rf"\b(?:sv_cutover|sv_kill_proof|sv_overlap)_[a-z0-9_]*{exclude_per_db_oid}\b")
        if exclude_per_db_oid is not None
        else None
    )
    out = []
    for line in raw_sql.splitlines():
        stripped = line.strip()
        if stripped.startswith(("CREATE ROLE postgres", "ALTER ROLE postgres")):
            continue
        if oid_re is not None and oid_re.search(stripped):
            continue
        out.append(line)
    return ("\n".join(out) + "\n").encode("utf-8")


def main() -> int:
    source_sha = os.environ.get("REHEARSAL_SOURCE_SHA") or run_cmd(["git", "rev-parse", "HEAD"]).stdout.decode().strip()
    work_dir = Path("/tmp/pc3-r12-rehearsal")
    if work_dir.exists():
        shutil.rmtree(work_dir)
    work_dir.mkdir(parents=True, mode=0o700)

    pg_password = "pg_" + secrets.token_hex(12)
    runtime_password = "rt_" + secrets.token_hex(12)
    business_password = "bz_" + secrets.token_hex(12)
    op_password = "op_" + secrets.token_hex(12)
    minio_root_user = "minio_root_" + secrets.token_hex(4)
    minio_root_pass = "mr_" + secrets.token_hex(16)
    minio_prod_user = "sv_prod_" + secrets.token_hex(5)
    minio_prod_pass = "mp_" + secrets.token_hex(16)

    tenant_id = str(uuid4())
    epoch_id = str(uuid4())
    user_id = new_id("usr")
    stale_user_id = new_id("usr")
    project_id = new_id("prj")
    node_id = new_id("nod")
    issuer = "https://idp.rehearsal.sv.lan/realms/saintvision"
    audience = "saintvision-api"
    raw_sub = "rehearsal-operator-1"
    stale_sub = "rehearsal-stale-viewer"
    ext_subject = oidc_subject_id(issuer, raw_sub)
    stale_subject = oidc_subject_id(issuer, stale_sub)

    primary_admin_dsn = f"postgresql://postgres:{pg_password}@127.0.0.1:5432/saintvision"
    primary_alembic_dsn = f"postgresql+psycopg://postgres:{pg_password}@127.0.0.1:5432/saintvision"
    restore_root_dsn = f"postgresql://postgres:{pg_password}@127.0.0.1:5433/postgres"
    clean_restore_root_dsn = f"postgresql://postgres:{pg_password}@127.0.0.1:5434/postgres"

    report: dict = {
        "schemaVersion": "r12-pc3-upgrade-rehearsal:3",
        "sourceSha": source_sha,
        "startedAt": datetime.now(timezone.utc).isoformat(),
        "dataClass": "synthetic-disposable",
        "operationalAcceptance": False,
        "timingCaveat": "Synthetic small-DB timings are NOT real PC3 maintenance window durations.",
        "steps": [],
        "findings": [],
        "directSqlPostUpgrade": [],
    }

    def timed(name: str, fn):
        t0 = time.monotonic()
        print(f"==> [{name}] starting...", flush=True)
        detail = fn()
        elapsed = round(time.monotonic() - t0, 3)
        entry = {"step": name, "status": "PASS", "elapsedSeconds": elapsed, "detail": detail}
        report["steps"].append(entry)
        print(f"    [{name}] PASS in {elapsed:.3f}s", flush=True)
        return detail

    setup_t0 = time.monotonic()
    try:
        # ------------------------------------------------------------------
        # PRE-WINDOW SETUP: disposable PC3 at 0074 with prev-0074 running
        # ------------------------------------------------------------------
        print("==> [setup] Preparing disposable PC3 (prev-0074) + isolated restore clusters...", flush=True)
        for img in (POSTGRES_IMAGE, MINIO_IMAGE, NGINX_IMAGE):
            run_cmd(["docker", "pull", "-q", img], timeout=300)

        base_tag = f"{PROJECT}-backend-base:rehearsal"
        run_cmd(["docker", "build", "-q", "-f", "deploy/Dockerfile.backend", "-t", base_tag, "."], timeout=600)
        prev_image_id = build_labeled_image(base_tag, "prev-0074", f"{PROJECT}-prev-0074:latest")
        new_image_id = build_labeled_image(base_tag, "new-0089", f"{PROJECT}-new-0089:latest")
        assert prev_image_id != new_image_id, "Previous and new image IDs must be distinct"

        run_cmd(["docker", "tag", prev_image_id, f"{PROJECT}-control-plane:latest"])
        run_cmd(["docker", "tag", prev_image_id, f"{PROJECT}-worker:latest"])

        for vol in (PG_VOLUME, MINIO_VOLUME, API_CFG_VOLUME, WORKER_CFG_VOLUME):
            run_cmd(["docker", "volume", "create", vol])

        upload_etc = Path("/etc/saintvision/upload")
        tls_dir = upload_etc / "tls"
        ca_path = upload_etc / "upload-ca.pem"
        bundle_path = upload_etc / "ca-bundle.pem"
        proof_dir = Path("/run/sv-upload-proof")
        upload_etc.mkdir(parents=True, exist_ok=True)
        os.chmod(upload_etc, 0o700)
        proof_dir.mkdir(parents=True, exist_ok=True)
        os.chmod(proof_dir, 0o755)
        make_ca_and_leaf(tls_dir, ca_path, bundle_path, "storage.sv.internal")

        web_cert_dir = work_dir / "web-certs"
        web_cert_dir.mkdir(mode=0o700)
        shutil.copy(tls_dir / "fullchain.pem", web_cert_dir / "saintvision.crt")
        shutil.copy(tls_dir / "key.pem", web_cert_dir / "saintvision.key")
        web_auth_js = work_dir / "auth-config.js"
        web_auth_js.write_text("window.__SAINTVISION_CONFIG__ = {};\n", encoding="utf-8")

        previous_env_file = upload_etc / "previous.env"
        current_env_file = upload_etc / "current.env"
        tls_env_file = upload_etc / "tls.env"
        maintain_sh_path = upload_etc / "maintain.sh"
        backup_receipt_path = work_dir / "role-release-backup.json"
        rollback_manifest_path = work_dir / "prev-role-release-inspection.json"

        common_env_lines = (
            f"INV_RELEASE_COMPOSE_PROJECT={PROJECT}\n"
            f"INV_POSTGRES_VOLUME={PG_VOLUME}\n"
            f"INV_MINIO_VOLUME={MINIO_VOLUME}\n"
            f"INV_CONFIG_VOLUME={API_CFG_VOLUME}\n"
            f"INV_WORKER_CONFIG_VOLUME={WORKER_CFG_VOLUME}\n"
            f"INV_BUSINESS_DSN=postgresql+psycopg://inv_business_login:{business_password}@postgres:5432/saintvision\n"
            f"INV_RUNTIME_DSN=postgresql://inv_runtime_login:{runtime_password}@postgres:5432/saintvision\n"
            f"INV_RECOVERY_EPOCH={epoch_id}\n"
            f"INV_MINIO_IMAGE={MINIO_IMAGE}\n"
            f"POSTGRES_PASSWORD={pg_password}\n"
            f"MINIO_ROOT_USER={minio_root_user}\n"
            f"MINIO_ROOT_PASSWORD={minio_root_pass}\n"
            f"SAINTVISION_DEV_CERT_DIR={web_cert_dir}\n"
            f"INV_WEB_AUTH_CONFIG={web_auth_js}\n"
        )
        previous_env_file.write_text(common_env_lines + "INV_UPLOAD_TLS=0\n", encoding="utf-8")
        os.chmod(previous_env_file, 0o600)

        run_cmd(["bash", "-ec", f"set -a; . {previous_env_file}; set +a; docker compose --project-name $INV_RELEASE_COMPOSE_PROJECT -f docker-compose.prod.yml up -d --no-build --pull=never postgres minio"])
        for cname, port in (("rehearsal-pg-restore", 5433), ("rehearsal-pg-restore-clean", 5434)):
            run_cmd([
                "docker", "run", "-d", "--name", cname,
                "-p", f"127.0.0.1:{port}:5432",
                "-e", "POSTGRES_DB=postgres",
                "-e", "POSTGRES_USER=postgres",
                "-e", f"POSTGRES_PASSWORD={pg_password}",
                POSTGRES_IMAGE,
            ])

        wait_pg(primary_admin_dsn)
        wait_pg(restore_root_dsn)
        wait_pg(clean_restore_root_dsn)
        wait_http("http://127.0.0.1:9000/minio/health/live")

        run_cmd(["docker", "cp", str(ROOT / "deploy/intranet/storage/product-policy.json"), "saintvision-minio:/tmp/product.json"])
        run_cmd(
            [
                "docker", "exec", "-i", "saintvision-minio", "sh", "-ec",
                'read -r root_u; read -r root_p; read -r prod_u; read -r prod_p; '
                'export MC_HOST_local="http://$root_u:$root_p@127.0.0.1:9000"; '
                'mc mb -p local/saintvision-objects; '
                'mc anonymous set none local/saintvision-objects; '
                'mc admin policy create local saintvision-product /tmp/product.json; '
                'mc admin user add local "$prod_u" "$prod_p"; '
                'mc admin policy attach local saintvision-product --user "$prod_u"',
            ],
            input_bytes=f"{minio_root_user}\n{minio_root_pass}\n{minio_prod_user}\n{minio_prod_pass}\n".encode(),
        )

        # Migrate primary DB to 0074_device_withdrawal and seed pre-upgrade synthetic 0074 state,
        # including one pre-0089 stale project_grants row (viewer with can_request=true) so 0089 cleanup is tested live.
        alembic_env = dict(os.environ, INV_MIGRATION_DSN=primary_alembic_dsn, INV_DATABASE_URL=primary_alembic_dsn)
        run_cmd([sys.executable, "-m", "alembic", "upgrade", "0074_device_withdrawal"], env=alembic_env)

        with psycopg.connect(primary_admin_dsn, autocommit=True) as conn:
            conn.execute(sql.SQL("CREATE ROLE inv_runtime_login LOGIN PASSWORD {} IN ROLE inv_kernel").format(sql.Literal(runtime_password)))
            conn.execute(sql.SQL("CREATE ROLE inv_business_login LOGIN PASSWORD {} IN ROLE inv_app").format(sql.Literal(business_password)))
            conn.execute(sql.SQL("CREATE ROLE sv_transition_op LOGIN NOINHERIT PASSWORD {}").format(sql.Literal(op_password)))
            conn.execute("GRANT CREATE ON DATABASE saintvision TO sv_transition_op")
            conn.execute(
                "INSERT INTO inv.control_epoch(singleton,epoch) VALUES(true,%s) "
                "ON CONFLICT(singleton) DO UPDATE SET epoch=excluded.epoch",
                (epoch_id,),
            )
            conn.execute("INSERT INTO public.tenants(tenant_id,slug,display_name) VALUES(%s,'rehearsal','Rehearsal Tenant')", (tenant_id,))
            conn.execute("INSERT INTO inv.tenants(tenant_id,name) VALUES(%s,'rehearsal')", (tenant_id,))
            conn.execute("INSERT INTO public.users(tenant_id,user_id,external_subject,display_name) VALUES(%s,%s,%s,%s)",
                         (tenant_id, user_id, ext_subject, "Rehearsal Operator"))
            conn.execute("INSERT INTO public.users(tenant_id,user_id,external_subject,display_name) VALUES(%s,%s,%s,%s)",
                         (tenant_id, stale_user_id, stale_subject, "Legacy Stale Viewer"))
            conn.execute("INSERT INTO public.projects(tenant_id,project_id,code,display_name) VALUES(%s,%s,%s,%s)",
                         (tenant_id, project_id, "r12-pilot", "R12 Rehearsal Project"))
            conn.execute("INSERT INTO inv.projects(tenant_id,project_id) VALUES(%s,%s)",
                         (tenant_id, project_id))
            conn.execute("INSERT INTO inv.business_projects(tenant_id,project_id,enabled) VALUES(%s,%s,true)",
                         (tenant_id, project_id))
            conn.execute("INSERT INTO inv.business_subjects(tenant_id,user_id,subject_id,enabled) VALUES(%s,%s,%s,true)",
                         (tenant_id, user_id, ext_subject))
            conn.execute("INSERT INTO inv.business_subjects(tenant_id,user_id,subject_id,enabled) VALUES(%s,%s,%s,true)",
                         (tenant_id, stale_user_id, stale_subject))
            conn.execute("INSERT INTO public.project_members(tenant_id,project_id,user_id,role_code) VALUES(%s,%s,%s,'approver')",
                         (tenant_id, project_id, user_id))
            # Pre-0089 leftover grant: viewer still has can_request=true in inv.project_grants
            conn.execute("INSERT INTO public.project_members(tenant_id,project_id,user_id,role_code) VALUES(%s,%s,%s,'viewer')",
                         (tenant_id, project_id, stale_user_id))
            conn.execute("INSERT INTO inv.project_grants(tenant_id,project_id,subject_id,enabled,can_request,can_approve) VALUES(%s,%s,%s,true,true,false)",
                         (tenant_id, project_id, stale_subject))
            conn.execute("INSERT INTO inv.nodes(tenant_id,node_id,status,recovery_epoch,clock_skew_seconds) VALUES(%s,%s,'offline',%s,0)",
                         (tenant_id, node_id, epoch_id))

        kid, oidc_priv_pem, jwks = make_oidc_keypair(issuer)
        api_cfg = {
            "identity": {
                "tenant_id": tenant_id,
                "issuer": issuer,
                "audience": audience,
                "client_ids": ["rehearsal-web"],
                "jwks_file": "/run/saintvision/jwks.json",
            },
            "business": True,
            "configurationReadiness": {
                "objectStore": {
                    "providerId": "pc3-minio",
                    "endpoint": "https://storage.sv.internal:9444",
                    "bucket": "saintvision-objects",
                    "region": "us-east-1",
                    "credentialFile": "/run/saintvision/object-store-creds.json",
                    "prefix": "saintvision/product",
                }
            },
            "userUploads": False,
        }
        worker_cfg = {
            "tenantId": tenant_id,
            "tls": {
                "ca_file": "/run/saintvision-worker/ca.pem",
                "certificate_file": "/run/saintvision-worker/cert.pem",
                "key_file": "/run/saintvision-worker/key.pem",
            },
        }
        populate_docker_volume(
            API_CFG_VOLUME,
            {
                "api.json": (json.dumps(api_cfg, indent=2).encode(), 0o644, "0:0"),
                "jwks.json": (json.dumps(jwks, indent=2).encode(), 0o644, "0:0"),
                "object-store-creds.json": (
                    json.dumps({"accessKeyId": minio_prod_user, "secretAccessKey": minio_prod_pass}).encode(),
                    0o600,
                    "65532:65532",
                ),
            },
        )
        populate_docker_volume(
            WORKER_CFG_VOLUME,
            {
                "worker.json": (json.dumps(worker_cfg, indent=2).encode(), 0o644, "0:0"),
                "ca.pem": (ca_path.read_bytes(), 0o644, "0:0"),
                "cert.pem": ((tls_dir / "fullchain.pem").read_bytes(), 0o644, "0:0"),
                "key.pem": ((tls_dir / "key.pem").read_bytes(), 0o600, "65532:65532"),
            },
        )

        run_cmd(["bash", "-ec", f"set -a; . {previous_env_file}; set +a; docker compose --project-name $INV_RELEASE_COMPOSE_PROJECT -f docker-compose.prod.yml up -d --no-build --pull=never control-plane worker"])
        wait_http("http://127.0.0.1:8080/readyz")

        rollback_manifest_path.write_text(
            json.dumps({
                "schemaVersion": "role-release-inspection:1",
                "composeProject": PROJECT,
                "services": {
                    "postgres": {"imageId": container_image_id("saintvision-postgres")},
                    "minio": {"imageId": container_image_id("saintvision-minio")},
                    "control-plane": {"imageId": prev_image_id},
                    "worker": {"imageId": prev_image_id},
                },
            }, indent=2),
            encoding="utf-8",
        )
        report["setupSeconds"] = round(time.monotonic() - setup_t0, 3)
        print(f"    [setup] done in {report['setupSeconds']:.3f}s", flush=True)

        # ==================================================================
        # 1. PRE-WINDOW READ-ONLY CHECKS
        # ==================================================================
        initial_version_box = {}
        db_meta_box = {}
        def step01_prewindow():
            with psycopg.connect(primary_admin_dsn) as conn:
                rows = [r[0] for r in conn.execute("SELECT version_num FROM public.alembic_version").fetchall()]
                meta = conn.execute(
                    "SELECT pg_get_userbyid(datdba), datacl::text, datconnlimit FROM pg_database WHERE datname='saintvision'"
                ).fetchone()
                settings = conn.execute(
                    "SELECT setrole::regrole::text, setconfig FROM pg_db_role_setting WHERE setdatabase=(SELECT oid FROM pg_database WHERE datname='saintvision')"
                ).fetchall()
            assert rows == ["0074_device_withdrawal"], rows
            initial_version_box["version"] = rows[0]
            db_meta_box["meta"] = meta
            db_meta_box["settings"] = settings
            role_res = run_cmd([sys.executable, "tools/check_migration_roles.py"], env=alembic_env)
            role_json = json.loads(role_res.stdout.decode())
            assert role_json["ready"] is True, role_json
            assert "inv_project_authority_owner" in role_json["pendingRoles"], role_json
            preflight_res = run_cmd(["bash", "-ec", f"set -a; . {previous_env_file}; set +a; bash deploy/release/pc3-services.sh preflight"])
            return {
                "version": rows[0],
                "preWindowRoleCheckExit": role_res.returncode,
                "pendingRoles": role_json["pendingRoles"],
                "pc3ServicesPreflightExit": preflight_res.returncode,
            }
        timed("01_prewindow_version_and_role_check", step01_prewindow)

        window_t0 = time.monotonic()

        # ==================================================================
        # 2. FREEZE -> STOP APP ONLY -> BACKUP (DB + ROLES) -> ISOLATED RESTORE
        # ==================================================================
        backup_0074_path = work_dir / "backup-0074.dump"
        backup_0074_sha_file = work_dir / "backup-0074.dump.sha256"
        def step02_freeze_stop_backup_and_restore():
            with psycopg.connect(primary_admin_dsn) as conn:
                active_leases = conn.execute("SELECT count(*) FROM inv.resource_leases WHERE released_at IS NULL").fetchone()[0]
                active_deliveries = conn.execute("SELECT count(*) FROM inv.execution_deliveries WHERE phase IN ('queued','uncertain')").fetchone()[0]
            assert active_leases == 0 and active_deliveries == 0, (active_leases, active_deliveries)
            run_cmd(["bash", "-ec", f"set -a; . {previous_env_file}; set +a; docker compose --project-name $INV_RELEASE_COMPOSE_PROJECT -f docker-compose.prod.yml stop control-plane worker"])
            assert container_running("saintvision-postgres") and container_running("saintvision-minio")
            assert not container_running("saintvision-control-plane") and not container_running("saintvision-worker")

            roles_dump = run_cmd(["docker", "exec", "saintvision-postgres", "pg_dumpall", "-U", "postgres", "--roles-only", "--no-role-passwords"])
            dump = run_cmd(["docker", "exec", "saintvision-postgres", "pg_dump", "-U", "postgres", "-Fc", "-d", "saintvision"])
            backup_0074_path.write_bytes(dump.stdout)
            digest = hashlib.sha256(dump.stdout).hexdigest()
            backup_0074_sha_file.write_text(f"{digest}  {backup_0074_path}\n", encoding="utf-8")
            backup_receipt_path.write_text(
                json.dumps({
                    "schemaVersion": "role-release-backup:1",
                    "status": "completed",
                    "sourceSha": source_sha,
                    "database": "saintvision",
                    "postgresVolume": PG_VOLUME,
                    "minioVolume": MINIO_VOLUME,
                }),
                encoding="utf-8",
            )
            run_cmd(
                ["docker", "exec", "-i", "rehearsal-pg-restore", "psql", "-U", "postgres", "-d", "postgres", "-v", "ON_ERROR_STOP=1"],
                input_bytes=filter_roles_sql(roles_dump.stdout.decode("utf-8")),
            )
            with psycopg.connect(restore_root_dsn, autocommit=True) as conn:
                conn.execute("CREATE DATABASE restore_verify_0074 TEMPLATE template0")
            run_cmd(
                ["docker", "exec", "-i", "rehearsal-pg-restore", "pg_restore", "-U", "postgres", "-d", "restore_verify_0074", "--exit-on-error"],
                input_bytes=dump.stdout,
            )
            verify_dsn = f"postgresql://postgres:{pg_password}@127.0.0.1:5433/restore_verify_0074"
            with psycopg.connect(verify_dsn) as conn:
                ver = [r[0] for r in conn.execute("SELECT version_num FROM public.alembic_version").fetchall()]
                p_cnt = conn.execute("SELECT count(*) FROM public.projects WHERE project_id=%s", (project_id,)).fetchone()[0]
                n_cnt = conn.execute("SELECT count(*) FROM inv.nodes WHERE node_id=%s", (node_id,)).fetchone()[0]
            assert ver == ["0074_device_withdrawal"] and p_cnt == 1 and n_cnt == 1
            return {
                "postgresAndMinioKeptRunning": True,
                "rolesDumpRestored": True,
                "archiveBytes": len(dump.stdout),
                "archiveSha256": digest,
            }
        timed("02_freeze_stop_app_backup_and_isolated_restore", step02_freeze_stop_backup_and_restore)

        # ==================================================================
        # 3. RE-CHECK ROLES + VERSION IMMEDIATELY BEFORE UPGRADE
        # ==================================================================
        def step03_recheck():
            role_res = run_cmd([sys.executable, "tools/check_migration_roles.py"], env=alembic_env)
            with psycopg.connect(primary_admin_dsn) as conn:
                rows = [r[0] for r in conn.execute("SELECT version_num FROM public.alembic_version").fetchall()]
            assert rows == [initial_version_box["version"]], rows
            return {"roleRecheckExit": role_res.returncode, "versionMatchesInitial": True}
        timed("03_recheck_roles_and_version_before_upgrade", step03_recheck)

        # ==================================================================
        # 4. UPGRADE 0074 -> 0089_project_authority + BASE AUDIT + 0089 CLEANUP CLI
        # ==================================================================
        provision_env = dict(os.environ, INV_PROVISION_DSN=primary_admin_dsn)
        def step04_upgrade_audit_and_cleanup():
            run_cmd([sys.executable, "-m", "alembic", "upgrade", "head"], env=alembic_env)
            with psycopg.connect(primary_admin_dsn) as conn:
                rows = [r[0] for r in conn.execute("SELECT version_num FROM public.alembic_version").fetchall()]
                role_row = conn.execute(
                    "SELECT rolcanlogin, rolinherit, rolsuper, rolbypassrls FROM pg_roles WHERE rolname='inv_project_authority_owner'"
                ).fetchone()
                fn_owner = conn.execute(
                    "SELECT pg_get_userbyid(proowner) FROM pg_proc WHERE oid='public.reduce_project_authority()'::regprocedure"
                ).fetchone()
            assert rows == ["0089_project_authority"], rows
            assert role_row == (False, False, False, False), role_row
            assert fn_owner == ("inv_project_authority_owner",), fn_owner

            audit_res = run_cmd(
                [sys.executable, "tools/check_transition_definer_profile.py", "--expect", "base", "--json"],
                env=dict(os.environ, INV_AUDIT_DSN=primary_admin_dsn),
            )
            parsed = json.loads(audit_res.stdout.decode())
            assert parsed["status"] == "matches_reviewed_policy" and parsed["unsafe"] == 0, parsed

            # Official 0089 post-upgrade cleanup CLI (detect & clear pre-0089 stale viewer grant)
            chk1 = json.loads(run_cmd(
                [sys.executable, "tools/provision_project_role.py", "--tenant", tenant_id, "--cleanup", "--check"],
                env=provision_env,
            ).stdout.decode())
            assert len(chk1["changes"]) == 1 and chk1["confirm"], chk1
            assert chk1["changes"][0]["userId"] == stale_user_id and chk1["changes"][0]["flags"] == [False, False, False], chk1

            app1 = json.loads(run_cmd(
                [sys.executable, "tools/provision_project_role.py", "--tenant", tenant_id, "--cleanup",
                 "--apply", "--confirm", chk1["confirm"], "--reason", "Post-0089 leftover project grant cleanup"],
                env=provision_env,
            ).stdout.decode())
            assert app1["applied"] is True and len(app1["changes"]) == 1, app1

            chk2 = json.loads(run_cmd(
                [sys.executable, "tools/provision_project_role.py", "--tenant", tenant_id, "--cleanup", "--check"],
                env=provision_env,
            ).stdout.decode())
            assert chk2["changes"] == [] and chk2["confirm"] is None, chk2

            return {
                "finalHead": rows[0],
                "authorityOwnerRoleVerified": True,
                "baseAuditUnsafe": parsed["unsafe"],
                "functionCount": len(parsed["functions"]),
                "cleanupDetectedCount": len(chk1["changes"]),
                "cleanupApplied": True,
                "cleanupRecheckEmpty": True,
            }
        timed("04_alembic_upgrade_0074_to_0089_base_audit_and_cleanup", step04_upgrade_audit_and_cleanup)

        # ==================================================================
        # 5. 01b-1 BASIC UP (INV_UPLOAD_TLS=0, userUploads=false) + LOGIN
        # ==================================================================
        def step05_01b1_basic_up_and_login():
            run_cmd(["docker", "tag", new_image_id, f"{PROJECT}-control-plane:latest"])
            run_cmd(["docker", "tag", new_image_id, f"{PROJECT}-worker:latest"])
            basic_env = work_dir / "01b1-basic.env"
            basic_env.write_text(
                common_env_lines
                + "INV_UPLOAD_TLS=0\n"
                + "INV_RELEASE_EXECUTE=1\n"
                + f"INV_RELEASE_SOURCE_SHA={source_sha}\n"
                + f"INV_RELEASE_APPROVED_SHA={source_sha}\n"
                + f"INV_RELEASE_BACKUP_RECEIPT={backup_receipt_path}\n",
                encoding="utf-8",
            )
            os.chmod(basic_env, 0o600)
            run_cmd(["bash", "-ec", f"set -a; . {basic_env}; set +a; bash deploy/release/pc3-services.sh preflight"])
            run_cmd(["bash", "-ec", f"set -a; . {basic_env}; set +a; bash deploy/release/pc3-services.sh config"])
            run_cmd(["bash", "-ec", f"set -a; . {basic_env}; set +a; bash deploy/release/pc3-services.sh up"])
            assert container_image_id("saintvision-control-plane") == new_image_id
            wait_http("http://127.0.0.1:8080/healthz")
            readyz_body = json.loads(wait_http("http://127.0.0.1:8080/readyz"))
            anon_status, _ = http_get("http://127.0.0.1:8080/v1/session")
            assert anon_status == 401
            token = mint_access_token(issuer, raw_sub, audience, kid, oidc_priv_pem)
            sess_status, _ = http_get("http://127.0.0.1:8080/v1/session", {"Authorization": f"Bearer {token}"})
            assert sess_status == 200
            proj_status, proj_body = http_get("http://127.0.0.1:8080/v1/projects", {"Authorization": f"Bearer {token}"})
            assert proj_status == 200
            proj_json = json.loads(proj_body)
            ids = [p.get("projectId") or p.get("id") for p in proj_json.get("projects", proj_json.get("items", []))]
            assert project_id in ids, proj_json
            return {"runningNewImageId": True, "readyzStatus": readyz_body["status"], "anon": 401, "session": 200, "projects": len(ids)}
        timed("05_01b1_basic_up_tls0_and_real_token_login", step05_01b1_basic_up_and_login)

        # ==================================================================
        # 6. 01b-2 UPLOAD TLS + OFFICIAL provision_upload_limits.py (ZERO SQL!) + maintain.sh
        # ==================================================================
        def step06_01b2_upload_tls_and_maintain():
            chk = run_cmd(["openssl", "x509", "-in", str(tls_dir / "fullchain.pem"), "-noout", "-checkhost", "storage.sv.internal"])
            assert "does match" in chk.stdout.decode()
            tls_env_file.write_text(
                f"INV_UPLOAD_PROXY_IMAGE={NGINX_IMAGE}\n"
                f"INV_UPLOAD_TLS_DIR={tls_dir}\n"
                f"INV_UPLOAD_NETWORK={NETWORK}\n"
                f"INV_UPLOAD_CA={ca_path}\n",
                encoding="utf-8",
            )
            os.chmod(tls_env_file, 0o600)
            gw_base = ["docker", "compose", "--env-file", str(tls_env_file), "-p", "sv-upload-tls", "-f", "deploy/intranet/storage/upload-tls.compose.yml"]
            run_cmd([*gw_base, "config", "--quiet"])
            run_cmd([*gw_base, "up", "-d"])
            deadline = time.monotonic() + 20
            while True:
                p = run_cmd(
                    ["curl", "--noproxy", "*", "--resolve", "storage.sv.internal:9444:127.0.0.1",
                     "--cacert", str(ca_path), "--fail", "--silent", "--show-error",
                     "https://storage.sv.internal:9444/minio/health/live"],
                    check=False,
                )
                if p.returncode == 0:
                    break
                if time.monotonic() >= deadline:
                    raise RuntimeError(f"upload-tls health probe failed: {p.stderr.decode()}")
                time.sleep(0.5)
            attest_env = dict(
                os.environ,
                MINIO_ROOT_USER=minio_root_user,
                MINIO_ROOT_PASSWORD=minio_root_pass,
                INV_OBJECT_STORE_ENDPOINT="https://storage.sv.internal:9444",
                INV_OBJECT_STORE_BUCKET="saintvision-objects",
                INV_OBJECT_STORE_PREFIX="saintvision/product",
                INV_OBJECT_STORE_ACCESS_KEY_ID=minio_prod_user,
                INV_UPLOAD_CA=str(ca_path),
                INV_PART_WRITER_PROOF=str(proof_dir / "authority.json"),
            )
            run_cmd([sys.executable, "-B", "tools/attest_part_writer.py"], env=attest_env)
            proof_doc = json.loads((proof_dir / "authority.json").read_text(encoding="utf-8"))
            assert proof_doc["exclusive"] is True and proof_doc["versioning"] == "never"

            # Official CLI for upload limits (ZERO direct SQL!)
            ul_chk = json.loads(run_cmd(
                [sys.executable, "tools/provision_upload_limits.py", "--tenant", tenant_id,
                 "--max-bytes", "1073741824", "--max-active", "2", "--check"],
                env=provision_env,
            ).stdout.decode())
            assert ul_chk["blocked"] is False and ul_chk["confirm"], ul_chk
            ul_app = json.loads(run_cmd(
                [sys.executable, "tools/provision_upload_limits.py", "--tenant", tenant_id,
                 "--max-bytes", "1073741824", "--max-active", "2", "--apply",
                 "--confirm", ul_chk["confirm"], "--reason", "01b-2 official CLI upload limit setup"],
                env=provision_env,
            ).stdout.decode())
            assert ul_app["applied"] is True, ul_app

            current_env_file.write_text(
                common_env_lines
                + "INV_RELEASE_EXECUTE=1\n"
                + f"INV_RELEASE_SOURCE_SHA={source_sha}\n"
                + f"INV_RELEASE_APPROVED_SHA={source_sha}\n"
                + f"INV_RELEASE_BACKUP_RECEIPT={backup_receipt_path}\n"
                + "INV_UPLOAD_TLS=1\n"
                + f"INV_UPLOAD_CA_BUNDLE={bundle_path}\n"
                + f"INV_UPLOAD_PROOF_DIR={proof_dir}\n",
                encoding="utf-8",
            )
            os.chmod(current_env_file, 0o600)
            maintain_sh_path.write_text(MAINTAIN_SH_BODY, encoding="utf-8")
            os.chmod(maintain_sh_path, 0o700)
            run_cmd(["bash", "-ec", f"set -a; . {current_env_file}; set +a; bash deploy/release/pc3-services.sh up"])
            wait_http("http://127.0.0.1:8080/readyz")
            maint_res = run_cmd(["bash", str(maintain_sh_path)])
            maint_counts = json.loads(maint_res.stdout.decode().strip().splitlines()[-1])
            assert maint_counts == {"due": 0, "errors": 0, "pending": 0, "verifying": 0}, maint_counts
            return {"gatewayUpFirst": True, "proofExclusive": True, "uploadLimitsViaOfficialCli": True, "maintainCounts": maint_counts}
        timed("06_01b2_upload_tls_gateway_proof_and_maintain", step06_01b2_upload_tls_and_maintain)

        # ==================================================================
        # 7. TRANSITION GUARDS + CLEAN-CLUSTER BACKUP/RESTORE WITH ALL NEW 0089 ROLES + REBIND
        # ==================================================================
        pg_env = dict(os.environ, PGHOST="127.0.0.1", PGPORT="5432", PGUSER="postgres", PGPASSWORD=pg_password, PGDATABASE="saintvision")
        def step07_transition_install_and_clean_cluster_role_restore():
            run_cmd([sys.executable, "tools/install_transition_guards.py", "install", "--ledger-owner", "sv_transition_op"], env=pg_env)
            run_cmd([sys.executable, "tools/install_transition_guards.py", "sync-reader", "--ledger-owner", "sv_transition_op"], env=pg_env)
            with psycopg.connect(primary_admin_dsn) as conn:
                source_oid = conn.execute("SELECT oid FROM pg_database WHERE datname='saintvision'").fetchone()[0]
                src_roles = sorted(r[0] for r in conn.execute(
                    "SELECT rolname FROM pg_roles WHERE rolname LIKE 'inv_%' OR rolname LIKE 'sv_%'"
                ).fetchall())
            roles_0089 = run_cmd(["docker", "exec", "saintvision-postgres", "pg_dumpall", "-U", "postgres", "--roles-only", "--no-role-passwords"])
            dump_0089 = run_cmd(["docker", "exec", "saintvision-postgres", "pg_dump", "-U", "postgres", "-Fc", "-d", "saintvision"])

            # Verify first on COMPLETELY CLEAN cluster (port 5434): without pg_dumpall --roles-only,
            # pg_restore fails on missing migration roles (including inv_project_authority_owner from 0089).
            with psycopg.connect(clean_restore_root_dsn, autocommit=True) as conn:
                conn.execute("CREATE DATABASE restore_without_roles TEMPLATE template0")
            no_roles_res = run_cmd(
                ["docker", "exec", "-i", "rehearsal-pg-restore-clean", "pg_restore", "-U", "postgres", "-d", "restore_without_roles", "--exit-on-error"],
                input_bytes=dump_0089.stdout,
                check=False,
            )
            without_roles_failed = no_roles_res.returncode != 0
            if without_roles_failed:
                report["findings"].append(
                    "Verified on fresh PG16 cluster: pg_restore --exit-on-error WITHOUT pg_dumpall --roles-only fails "
                    "because post-0074 migration roles (including 0089 inv_project_authority_owner) are cluster globals. "
                    "Independent-cluster backups MUST include pg_dumpall --roles-only alongside pg_dump -Fc."
                )
            with psycopg.connect(clean_restore_root_dsn, autocommit=True) as conn:
                conn.execute("DROP DATABASE restore_without_roles")

            # Now replay pg_dumpall --roles-only (excluding per-DB OID roles which rebind creates!) onto the CLEAN cluster,
            # then run exact r12 rebind procedure (CONNECTION LIMIT 0 -> prepare-source-oid -> pg_restore -> rebind -> audit).
            run_cmd(
                ["docker", "exec", "-i", "rehearsal-pg-restore-clean", "psql", "-U", "postgres", "-d", "postgres", "-v", "ON_ERROR_STOP=1"],
                input_bytes=filter_roles_sql(roles_0089.stdout.decode("utf-8"), exclude_per_db_oid=source_oid),
            )
            with psycopg.connect(clean_restore_root_dsn, autocommit=True) as conn:
                restored_roles = sorted(r[0] for r in conn.execute(
                    "SELECT rolname FROM pg_roles WHERE rolname LIKE 'inv_%' OR rolname LIKE 'sv_%'"
                ).fetchall())
                assert "inv_project_authority_owner" in restored_roles, restored_roles
                for expected_role in (
                    "inv_app", "inv_kernel", "inv_renewal_worker", "inv_business_start_owner",
                    "inv_project_link_owner", "inv_deployment_guard_owner", "inv_stored_measurement_owner",
                    "inv_model_lineage_owner", "inv_business_fleet_owner", "inv_project_authority_owner",
                    "sv_transition_op", "sv_transition_registration_reader", "sv_withdrawal_guard_owner",
                ):
                    assert expected_role in restored_roles, f"Missing restored role {expected_role}"
                conn.execute("CREATE DATABASE restore_rebind_0089 TEMPLATE template0 CONNECTION LIMIT 0")

            restore_pg_env = dict(os.environ, PGHOST="127.0.0.1", PGPORT="5434", PGUSER="postgres", PGPASSWORD=pg_password, PGDATABASE="restore_rebind_0089")
            run_cmd([sys.executable, "tools/install_transition_guards.py", "rebind", "--prepare-source-oid", str(source_oid), "--ledger-owner", "sv_transition_op"], env=restore_pg_env)
            run_cmd(["docker", "exec", "-i", "rehearsal-pg-restore-clean", "pg_restore", "-U", "postgres", "-d", "restore_rebind_0089", "--exit-on-error"], input_bytes=dump_0089.stdout)
            run_cmd([sys.executable, "tools/install_transition_guards.py", "rebind", "--ledger-owner", "sv_transition_op"], env=restore_pg_env)
            rebound_dsn = f"postgresql://postgres:{pg_password}@127.0.0.1:5434/restore_rebind_0089"
            audit_res = run_cmd(
                [sys.executable, "tools/check_transition_definer_profile.py", "--expect", "transition", "--json"],
                env=dict(os.environ, INV_AUDIT_DSN=rebound_dsn, INV_TRANSITION_OPERATOR="sv_transition_op"),
            )
            parsed = json.loads(audit_res.stdout.decode())
            assert parsed["status"] == "matches_reviewed_policy" and parsed["unsafe"] == 0, parsed
            with psycopg.connect(rebound_dsn) as conn:
                fn_owner = conn.execute(
                    "SELECT pg_get_userbyid(proowner) FROM pg_proc WHERE oid='public.reduce_project_authority()'::regprocedure"
                ).fetchone()
                assert fn_owner == ("inv_project_authority_owner",), fn_owner
            return {
                "sourceOid": source_oid,
                "withoutRolesDumpFailedAsExpected": without_roles_failed,
                "allMigrationRolesRestoredOnCleanCluster": True,
                "restoredRoleCount": len(restored_roles),
                "sourceRoleCount": len(src_roles),
                "reboundUnsafe": parsed["unsafe"],
            }
        timed("07_transition_install_and_clean_cluster_role_restore_rebind", step07_transition_install_and_clean_cluster_role_restore)

        # ==================================================================
        # 8. FULL 01b-1 ROLLBACK -> RE-CHECK check_migration_roles.py -> RE-UPGRADE 0074 -> 0089
        # ==================================================================
        def step08_full_rollback_and_reupgrade():
            run_cmd(["bash", "-ec", f"set -a; . {previous_env_file}; set +a; docker compose --project-name $INV_RELEASE_COMPOSE_PROJECT -f docker-compose.prod.yml stop control-plane worker"])
            assert container_running("saintvision-postgres") and container_running("saintvision-minio")
            run_cmd(["sha256sum", "-c", str(backup_0074_sha_file)])
            run_cmd([
                "docker", "exec", "saintvision-postgres", "psql", "-U", "postgres", "-d", "postgres", "-v", "ON_ERROR_STOP=1",
                "-c", "SELECT pg_terminate_backend(pid) FROM pg_stat_activity WHERE datname='saintvision' AND pid<>pg_backend_pid();",
                "-c", "DROP DATABASE saintvision;",
                "-c", "CREATE DATABASE saintvision TEMPLATE template0;",
            ])
            run_cmd(
                ["docker", "exec", "-i", "saintvision-postgres", "pg_restore", "-U", "postgres", "-d", "saintvision", "--exit-on-error"],
                input_bytes=backup_0074_path.read_bytes(),
            )
            identity_out = run_cmd([
                "docker", "exec", "saintvision-postgres", "psql", "-U", "postgres", "-d", "saintvision", "-Atqc",
                "SELECT current_database() || '|' || (SELECT count(*)::text FROM public.alembic_version) || '|' || "
                "(SELECT version_num FROM public.alembic_version) || '|' || "
                "(SELECT count(*)::text FROM inv.control_epoch WHERE singleton) || '|' || "
                "(SELECT epoch::text FROM inv.control_epoch WHERE singleton)",
            ]).stdout.decode().strip()
            expected_identity = f"saintvision|1|0074_device_withdrawal|1|{epoch_id}"
            assert identity_out == expected_identity, f"Expected {expected_identity}, got {identity_out}"

            with psycopg.connect(primary_admin_dsn, autocommit=True) as conn:
                after_meta_raw = conn.execute(
                    "SELECT pg_get_userbyid(datdba), datacl::text, datconnlimit FROM pg_database WHERE datname='saintvision'"
                ).fetchone()
                # As documented in SEQUENCE-r12 01b-1 rollback Step 3: DROP/CREATE/pg_restore without -C
                # drops database-level ACLs (e.g. GRANT CREATE ON DATABASE saintvision TO sv_transition_op).
                datacl_lost_before_reapply = (after_meta_raw != db_meta_box["meta"])
                if datacl_lost_before_reapply:
                    conn.execute("GRANT CREATE ON DATABASE saintvision TO sv_transition_op")
                after_meta = conn.execute(
                    "SELECT pg_get_userbyid(datdba), datacl::text, datconnlimit FROM pg_database WHERE datname='saintvision'"
                ).fetchone()
                after_settings = conn.execute(
                    "SELECT setrole::regrole::text, setconfig FROM pg_db_role_setting WHERE setdatabase=(SELECT oid FROM pg_database WHERE datname='saintvision')"
                ).fetchall()
            assert after_meta == db_meta_box["meta"], f"DB meta mismatch: {after_meta} != {db_meta_box['meta']}"
            assert after_settings == db_meta_box["settings"], f"DB settings mismatch: {after_settings} != {db_meta_box['settings']}"

            run_cmd([
                "bash", "-ec",
                f"set -a; . {previous_env_file}; set +a; "
                f"export INV_RELEASE_EXECUTE=1 INV_RELEASE_SOURCE_SHA={source_sha} INV_RELEASE_APPROVED_SHA={source_sha} "
                f"INV_RELEASE_BACKUP_RECEIPT={backup_receipt_path} INV_RELEASE_ROLLBACK_MANIFEST={rollback_manifest_path}; "
                "bash deploy/release/pc3-services.sh rollback && bash deploy/release/pc3-services.sh ps",
            ])
            assert container_image_id("saintvision-control-plane") == prev_image_id
            assert container_image_id("saintvision-worker") == prev_image_id
            wait_http("http://127.0.0.1:8080/healthz")
            readyz_body = json.loads(wait_http("http://127.0.0.1:8080/readyz"))
            anon_status, _ = http_get("http://127.0.0.1:8080/v1/session")
            assert anon_status == 401
            token = mint_access_token(issuer, raw_sub, audience, kid, oidc_priv_pem)
            sess_status, _ = http_get("http://127.0.0.1:8080/v1/session", {"Authorization": f"Bearer {token}"})
            assert sess_status == 200

            # Verify Claude B rule #6: after rollback, 0075..0089 cluster roles still exist in pg_roles;
            # check_migration_roles.py MUST pass (exit 0) and re-upgrade 0074 -> 0089 MUST succeed cleanly.
            recheck_res = run_cmd([sys.executable, "tools/check_migration_roles.py"], env=alembic_env)
            recheck_json = json.loads(recheck_res.stdout.decode())
            assert recheck_json["ready"] is True, recheck_json
            assert any(r["name"] == "inv_project_authority_owner" for r in recheck_json["existing"]), recheck_json
            run_cmd([sys.executable, "-m", "alembic", "upgrade", "head"], env=alembic_env)
            with psycopg.connect(primary_admin_dsn) as conn:
                ver_after = [r[0] for r in conn.execute("SELECT version_num FROM public.alembic_version").fetchall()]
            assert ver_after == ["0089_project_authority"], ver_after

            return {
                "restoredIdentity": identity_out,
                "dataclLostAndReappliedAsDocumentedInR12": datacl_lost_before_reapply,
                "dbMetadataMatchedPreWindow": True,
                "rolledBackToPreviousImageId": True,
                "readyzStatus": readyz_body["status"],
                "sessionAfterRollback": 200,
                "recheckMigrationRolesAfterRollbackExit": recheck_res.returncode,
                "recheckExistingRoleCount": len(recheck_json["existing"]),
                "reupgradeHeadAfterRollback": ver_after[0],
            }
        timed("08_full_01b1_rollback_and_recheck_roles_reupgrade", step08_full_rollback_and_reupgrade)

        window_elapsed = round(time.monotonic() - window_t0, 3)
        report["syntheticWindowSeconds"] = window_elapsed
        report["status"] = "PASS"
        report["completedAt"] = datetime.now(timezone.utc).isoformat()
        print(f"=== PART 1 PC3 UPGRADE/ROLLBACK REHEARSAL PASS: {window_elapsed:.3f}s ===")
        return 0
    except Exception as exc:
        import traceback
        report["status"] = "FAIL"
        report["error"] = f"{type(exc).__name__}: {exc}\n{traceback.format_exc()}"
        report["completedAt"] = datetime.now(timezone.utc).isoformat()
        print(f"=== PART 1 REHEARSAL FAIL: {report['error']} ===", file=sys.stderr)
        for cname in ("saintvision-control-plane", "saintvision-worker"):
            lg = subprocess.run(["docker", "logs", "--tail", "40", cname], capture_output=True, text=True)
            if lg.stdout or lg.stderr:
                print(f"--- docker logs {cname} ---\n{lg.stdout}\n{lg.stderr}", file=sys.stderr)
        return 1
    finally:
        REPORT_PATH.parent.mkdir(parents=True, exist_ok=True)
        REPORT_PATH.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
        for cmd in (
            ["docker", "compose", "-p", "sv-upload-tls", "-f", "deploy/intranet/storage/upload-tls.compose.yml", "down", "-v"],
            ["docker", "rm", "-f", "saintvision-control-plane", "saintvision-worker", "saintvision-postgres", "saintvision-minio", "rehearsal-pg-restore", "rehearsal-pg-restore-clean"],
            ["docker", "volume", "rm", "-f", PG_VOLUME, MINIO_VOLUME, API_CFG_VOLUME, WORKER_CFG_VOLUME],
            ["docker", "network", "rm", NETWORK],
        ):
            subprocess.run(cmd, cwd=ROOT, capture_output=True)


if __name__ == "__main__":
    raise SystemExit(main())
