"""Disposable GitHub Actions rehearsal of SEQUENCE-r12 PC3 upgrade sequence (0074 -> 0088 -> restore).

Exercises every PC3 command verbatim on disposable Docker containers (PostgreSQL 16, MinIO,
upload-tls nginx, built control-plane/worker backend image) with synthetic 0074 data and
records per-step wall-clock durations against the 30-minute maintenance window budget.
"""
from __future__ import annotations

import base64
from datetime import datetime, timedelta, timezone
import hashlib
import json
import os
from pathlib import Path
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
COMPOSE_MINIO_TAG = "minio/minio:RELEASE.2024-05-10T01-41-38Z"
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
    project_id = new_id("prj")
    node_id = new_id("nod")
    issuer = "https://idp.rehearsal.sv.lan/realms/saintvision"
    audience = "saintvision-api"
    raw_sub = "rehearsal-operator-1"
    ext_subject = oidc_subject_id(issuer, raw_sub)

    primary_admin_dsn = f"postgresql://postgres:{pg_password}@127.0.0.1:5432/saintvision"
    primary_alembic_dsn = f"postgresql+psycopg://postgres:{pg_password}@127.0.0.1:5432/saintvision"
    restore_root_dsn = f"postgresql://postgres:{pg_password}@127.0.0.1:5433/postgres"

    report: dict = {
        "schemaVersion": "r12-pc3-upgrade-rehearsal:1",
        "sourceSha": source_sha,
        "startedAt": datetime.now(timezone.utc).isoformat(),
        "dataClass": "synthetic-disposable",
        "operationalAcceptance": False,
        "steps": [],
        "findings": [],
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
        # PRE-WINDOW SETUP: disposable containers, images, and 0074 seed DB
        # ------------------------------------------------------------------
        print("==> [setup] Preparing disposable PC3 + isolated restore cluster at 0074...", flush=True)
        for img in (POSTGRES_IMAGE, MINIO_IMAGE, NGINX_IMAGE):
            run_cmd(["docker", "pull", "-q", img], timeout=300)
        # Note discrepancy between docker-compose.prod.yml MinIO tag and attest_part_writer pinned digest
        run_cmd(["docker", "tag", MINIO_IMAGE, COMPOSE_MINIO_TAG])
        report["findings"].append(
            "docker-compose.prod.yml pins minio/minio:RELEASE.2024-05-10T01-41-38Z while "
            "tools/attest_part_writer.py pins docker.io/coollabsio/minio@sha256:72b4794d...; "
            "rehearsal tagged the pinned digest to satisfy pc3-services.sh --pull=never."
        )

        # Build backend production image once (used by both control-plane and worker)
        run_cmd(["docker", "build", "-q", "-f", "deploy/Dockerfile.backend", "-t", f"{PROJECT}-control-plane:latest", "."], timeout=600)
        run_cmd(["docker", "tag", f"{PROJECT}-control-plane:latest", f"{PROJECT}-worker:latest"])

        for vol in (PG_VOLUME, MINIO_VOLUME, API_CFG_VOLUME, WORKER_CFG_VOLUME):
            run_cmd(["docker", "volume", "create", vol])

        # Prepare upload TLS material, dummy web cert/config for compose interpolation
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

        compose_setup_env = dict(
            os.environ,
            INV_RELEASE_COMPOSE_PROJECT=PROJECT,
            INV_POSTGRES_VOLUME=PG_VOLUME,
            INV_MINIO_VOLUME=MINIO_VOLUME,
            INV_CONFIG_VOLUME=API_CFG_VOLUME,
            INV_WORKER_CONFIG_VOLUME=WORKER_CFG_VOLUME,
            INV_BUSINESS_DSN=f"postgresql+psycopg://inv_business_login:{business_password}@postgres:5432/saintvision",
            INV_RUNTIME_DSN=f"postgresql://inv_runtime_login:{runtime_password}@postgres:5432/saintvision",
            INV_RECOVERY_EPOCH=epoch_id,
            POSTGRES_PASSWORD=pg_password,
            MINIO_ROOT_USER=minio_root_user,
            MINIO_ROOT_PASSWORD=minio_root_pass,
            SAINTVISION_DEV_CERT_DIR=str(web_cert_dir),
            INV_WEB_AUTH_CONFIG=str(web_auth_js),
        )

        # Start existing PC3 PostgreSQL and MinIO via Compose (matching real PC3 compose project & network labels)
        run_cmd(
            [
                "docker", "compose", "--project-name", PROJECT,
                "-f", "docker-compose.prod.yml",
                "up", "-d", "--no-build", "--pull=never", "postgres", "minio",
            ],
            env=compose_setup_env,
        )
        run_cmd([
            "docker", "run", "-d", "--name", "rehearsal-pg-restore",
            "-p", "127.0.0.1:5433:5432",
            "-e", "POSTGRES_DB=postgres",
            "-e", "POSTGRES_USER=postgres",
            "-e", f"POSTGRES_PASSWORD={pg_password}",
            POSTGRES_IMAGE,
        ])

        wait_pg(primary_admin_dsn)
        wait_pg(restore_root_dsn)
        wait_http("http://127.0.0.1:9000/minio/health/live")

        # Provision private, never-versioned bucket saintvision-objects + exclusive product user
        policy_bytes = (ROOT / "deploy/intranet/storage/product-policy.json").read_bytes()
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

        # Migrate primary DB to 0074_device_withdrawal and seed synthetic pre-upgrade data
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
            conn.execute(
                "INSERT INTO public.tenants(tenant_id,slug,display_name) VALUES(%s,'rehearsal','Rehearsal Tenant')",
                (tenant_id,),
            )
            conn.execute(
                "INSERT INTO inv.tenants(tenant_id,name) VALUES(%s,'rehearsal')",
                (tenant_id,),
            )
            conn.execute(
                "INSERT INTO public.users(tenant_id,user_id,external_subject,display_name) VALUES(%s,%s,%s,%s)",
                (tenant_id, user_id, ext_subject, "Rehearsal Operator"),
            )
            conn.execute(
                "INSERT INTO public.projects(tenant_id,project_id,code,display_name) VALUES(%s,%s,%s,%s)",
                (tenant_id, project_id, "r12-pilot", "R12 Rehearsal Project"),
            )
            conn.execute(
                "INSERT INTO public.project_members(tenant_id,project_id,user_id,role_code) VALUES(%s,%s,%s,'approver')",
                (tenant_id, project_id, user_id),
            )
            conn.execute(
                "INSERT INTO inv.nodes(tenant_id,node_id,status,recovery_epoch,clock_skew_seconds) "
                "VALUES(%s,%s,'offline',%s,0)",
                (tenant_id, node_id, epoch_id),
            )

        # Populate OIDC JWKS and protected API / worker configuration volumes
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

        report["setupSeconds"] = round(time.monotonic() - setup_t0, 3)
        print(f"    [setup] done in {report['setupSeconds']:.3f}s", flush=True)

        # ==================================================================
        # START PC3 MAINTENANCE WINDOW STOPWATCH (BUDGET: 30 MINUTES = 1800s)
        # ==================================================================
        window_t0 = time.monotonic()

        # Step 1: Read-only DB version precheck (must be single row <= 0074)
        initial_version_box = {}
        def step1_precheck():
            with psycopg.connect(primary_admin_dsn) as conn:
                rows = [r[0] for r in conn.execute("SELECT version_num FROM public.alembic_version").fetchall()]
            assert rows == ["0074_device_withdrawal"], f"Unexpected precheck version: {rows}"
            initial_version_box["version"] = rows[0]
            return {"version": rows[0], "rowCount": len(rows)}
        timed("01_db_version_precheck", step1_precheck)

        # Step 2: Pre-upgrade backup (pg_dump -Fc) + isolated restore verification on independent PG16
        backup_0074_path = work_dir / "backup-0074.dump"
        backup_0074_sha_box = {}
        def step2_backup_and_isolated_restore():
            dump = run_cmd(["docker", "exec", "saintvision-postgres", "pg_dump", "-U", "postgres", "-Fc", "-d", "saintvision"])
            backup_0074_path.write_bytes(dump.stdout)
            digest = hashlib.sha256(dump.stdout).hexdigest()
            backup_0074_sha_box["sha256"] = digest
            # Initialize cluster roles on independent restore cluster via clean 0074 role-seed DB
            with psycopg.connect(restore_root_dsn, autocommit=True) as conn:
                conn.execute("CREATE DATABASE role_seed_0074 TEMPLATE template0")
                conn.execute("CREATE DATABASE restore_verify_0074 TEMPLATE template0")
            seed_dsn = f"postgresql+psycopg://postgres:{pg_password}@127.0.0.1:5433/role_seed_0074"
            run_cmd([sys.executable, "-m", "alembic", "upgrade", "0074_device_withdrawal"],
                    env=dict(os.environ, INV_MIGRATION_DSN=seed_dsn, INV_DATABASE_URL=seed_dsn))
            with psycopg.connect(restore_root_dsn, autocommit=True) as conn:
                conn.execute("CREATE ROLE inv_runtime_login LOGIN IN ROLE inv_kernel")
                conn.execute("CREATE ROLE inv_business_login LOGIN IN ROLE inv_app")
                conn.execute("CREATE ROLE sv_transition_op LOGIN NOINHERIT")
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
            return {"archiveBytes": len(dump.stdout), "archiveSha256": digest, "verifiedVersion": ver[0]}
        timed("02_pre_upgrade_backup_and_isolated_restore", step2_backup_and_isolated_restore)

        # Step 3: Read-only pre-upgrade migration role check (tools/check_migration_roles.py)
        def step3_role_check():
            res = run_cmd([sys.executable, "tools/check_migration_roles.py"], env=alembic_env)
            return {"exitCode": res.returncode, "output": res.stdout.decode("utf-8", errors="replace").strip()[:300]}
        timed("03_check_migration_roles", step3_role_check)

        # Step 4: Re-read DB migration version immediately before schema upgrade (r12 polish gate)
        def step4_version_recheck():
            with psycopg.connect(primary_admin_dsn) as conn:
                rows = [r[0] for r in conn.execute("SELECT version_num FROM public.alembic_version").fetchall()]
            assert rows == [initial_version_box["version"]], f"Version drifted before upgrade: {rows}"
            return {"version": rows[0], "matchesInitial": True}
        timed("04_db_version_recheck_before_upgrade", step4_version_recheck)

        # Step 5: Upgrade 0074 -> 0088 via alembic upgrade head
        def step5_alembic_upgrade():
            res = run_cmd([sys.executable, "-m", "alembic", "upgrade", "head"], env=alembic_env)
            with psycopg.connect(primary_admin_dsn) as conn:
                rows = [r[0] for r in conn.execute("SELECT version_num FROM public.alembic_version").fetchall()]
                p_cnt = conn.execute("SELECT count(*) FROM public.projects WHERE project_id=%s", (project_id,)).fetchone()[0]
                u_cnt = conn.execute("SELECT count(*) FROM public.users WHERE user_id=%s", (user_id,)).fetchone()[0]
                n_cnt = conn.execute("SELECT count(*) FROM inv.nodes WHERE node_id=%s", (node_id,)).fetchone()[0]
            assert rows == ["0088_account_only"], f"Unexpected head after upgrade: {rows}"
            assert p_cnt == 1 and u_cnt == 1 and n_cnt == 1
            return {"finalHead": rows[0], "seededRowsPreserved": True}
        timed("05_alembic_upgrade_0074_to_0088", step5_alembic_upgrade)

        # Step 6: Read-only definer & TEMPORARY profile audit (base)
        def step6_definer_base():
            env = dict(os.environ, INV_AUDIT_DSN=primary_admin_dsn)
            res = run_cmd([sys.executable, "tools/check_transition_definer_profile.py", "--expect", "base", "--json"], env=env)
            parsed = json.loads(res.stdout.decode())
            assert parsed["status"] == "matches_reviewed_policy" and parsed["unsafe"] == 0, parsed
            return {"status": parsed["status"], "unsafe": parsed["unsafe"], "functionCount": len(parsed["functions"])}
        timed("06_definer_audit_base", step6_definer_base)

        # Step 7: Transition guards install + sync-reader + definer audit (transition)
        pg_env = dict(
            os.environ,
            PGHOST="127.0.0.1",
            PGPORT="5432",
            PGUSER="postgres",
            PGPASSWORD=pg_password,
            PGDATABASE="saintvision",
        )
        source_oid_box = {}
        def step7_transition_install():
            run_cmd([sys.executable, "tools/install_transition_guards.py", "install", "--ledger-owner", "sv_transition_op"], env=pg_env)
            sync_res = run_cmd([sys.executable, "tools/install_transition_guards.py", "sync-reader", "--ledger-owner", "sv_transition_op"], env=pg_env)
            env = dict(os.environ, INV_AUDIT_DSN=primary_admin_dsn, INV_TRANSITION_OPERATOR="sv_transition_op")
            audit_res = run_cmd([sys.executable, "tools/check_transition_definer_profile.py", "--expect", "transition", "--json"], env=env)
            parsed = json.loads(audit_res.stdout.decode())
            assert parsed["status"] == "matches_reviewed_policy" and parsed["unsafe"] == 0, parsed
            with psycopg.connect(primary_admin_dsn) as conn:
                source_oid_box["oid"] = conn.execute("SELECT oid FROM pg_database WHERE datname='saintvision'").fetchone()[0]
            return {
                "sourceOid": source_oid_box["oid"],
                "syncReader": json.loads(sync_res.stdout.decode()),
                "transitionAuditStatus": parsed["status"],
                "transitionUnsafe": parsed["unsafe"],
            }
        timed("07_transition_guards_install_and_audit", step7_transition_install)

        # Step 8: Upload 0084 internal TLS gateway + cert checkhost + attest_part_writer.py
        tls_env_file = upload_etc / "tls.env"
        audit_env_file = upload_etc / "audit.env"
        current_env_file = upload_etc / "current.env"
        maintain_sh_path = upload_etc / "maintain.sh"
        backup_receipt_path = work_dir / "role-release-backup.json"

        def step8_upload_tls_and_proof():
            chk = run_cmd(["openssl", "x509", "-in", str(tls_dir / "fullchain.pem"), "-noout", "-checkhost", "storage.sv.internal"])
            assert "does match" in chk.stdout.decode(), chk.stdout.decode()
            tls_env_file.write_text(
                f"INV_UPLOAD_PROXY_IMAGE={NGINX_IMAGE}\n"
                f"INV_UPLOAD_TLS_DIR={tls_dir}\n"
                f"INV_UPLOAD_NETWORK={NETWORK}\n"
                f"INV_UPLOAD_CA={ca_path}\n",
                encoding="utf-8",
            )
            os.chmod(tls_env_file, 0o600)
            gw_base = [
                "docker", "compose", "--env-file", str(tls_env_file),
                "-p", "sv-upload-tls", "-f", "deploy/intranet/storage/upload-tls.compose.yml",
            ]
            run_cmd([*gw_base, "config", "--quiet"])
            run_cmd([*gw_base, "up", "-d"])
            # Probe https://storage.sv.internal:9444 via loopback + CA
            deadline = time.monotonic() + 20
            while True:
                p = run_cmd(
                    [
                        "curl", "--noproxy", "*", "--resolve", "storage.sv.internal:9444:127.0.0.1",
                        "--cacert", str(ca_path), "--fail", "--silent", "--show-error",
                        "https://storage.sv.internal:9444/minio/health/live",
                    ],
                    check=False,
                )
                if p.returncode == 0:
                    break
                if time.monotonic() >= deadline:
                    raise RuntimeError(f"upload-tls health probe failed: {p.stderr.decode()}")
                time.sleep(0.5)
            # Run tools/attest_part_writer.py as root (GitHub runner sudo -E)
            audit_env_file.write_text(
                f"MINIO_ROOT_USER={minio_root_user}\n"
                f"MINIO_ROOT_PASSWORD={minio_root_pass}\n"
                f"INV_OBJECT_STORE_ENDPOINT=https://storage.sv.internal:9444\n"
                f"INV_OBJECT_STORE_BUCKET=saintvision-objects\n"
                f"INV_OBJECT_STORE_PREFIX=saintvision/product\n"
                f"INV_OBJECT_STORE_ACCESS_KEY_ID={minio_prod_user}\n"
                f"INV_UPLOAD_CA={ca_path}\n",
                encoding="utf-8",
            )
            os.chmod(audit_env_file, 0o600)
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
            assert proof_doc["exclusive"] is True and proof_doc["versioning"] == "never", proof_doc
            # Provision tenant upload limits (required by maintain_user_uploads.py before opening uploads;
            # 6993295a adds tools/provision_upload_limits.py, not yet merged in 188cf3e3).
            prov_script = ROOT / "tools" / "provision_upload_limits.py"
            if prov_script.is_file():
                prov_env = dict(os.environ, INV_PROVISION_DSN=primary_admin_dsn)
                chk_out = run_cmd([
                    sys.executable, str(prov_script),
                    "--tenant", tenant_id, "--max-bytes", "1073741824", "--max-active", "2", "--check",
                ], env=prov_env).stdout.decode("utf-8", errors="replace")
                chk_doc = json.loads(chk_out)
                run_cmd([
                    sys.executable, str(prov_script),
                    "--tenant", tenant_id, "--max-bytes", "1073741824", "--max-active", "2",
                    "--apply", "--confirm", chk_doc["confirm"], "--reason", "r12-rehearsal",
                ], env=prov_env)
                limits_mode = "provision_upload_limits.py"
            else:
                with psycopg.connect(primary_admin_dsn, autocommit=True) as conn:
                    conn.execute(
                        "INSERT INTO inv.user_upload_limits(tenant_id,max_bytes,max_active) "
                        "VALUES(%s,1073741824,2) ON CONFLICT(tenant_id) DO NOTHING",
                        (tenant_id,),
                    )
                limits_mode = "direct-sql-until-6993295a-merged"
                report["findings"].append(
                    "tools/provision_upload_limits.py (6993295a) is not yet merged in 188cf3e3; "
                    "maintain.sh requires an inv.user_upload_limits row for the tenant, so rehearsal "
                    "inserted the row directly as DB owner."
                )
            return {
                "checkhost": "does match",
                "proofExclusive": proof_doc["exclusive"],
                "proofVersioning": proof_doc["versioning"],
                "uploadLimitsProvisionedVia": limits_mode,
            }
        timed("08_upload_0084_tls_and_writer_proof", step8_upload_tls_and_proof)

        # Step 9: Start PC3 services via pc3-services.sh + run upload-0084/maintain.sh
        def step9_pc3_services_up_and_maintain():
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
            # Note: docker-compose.prod.yml requires web/postgres/minio vars for Compose interpolation!
            current_env_file.write_text(
                f"INV_RELEASE_COMPOSE_PROJECT={PROJECT}\n"
                f"INV_POSTGRES_VOLUME={PG_VOLUME}\n"
                f"INV_MINIO_VOLUME={MINIO_VOLUME}\n"
                f"INV_CONFIG_VOLUME={API_CFG_VOLUME}\n"
                f"INV_WORKER_CONFIG_VOLUME={WORKER_CFG_VOLUME}\n"
                f"INV_RELEASE_EXECUTE=1\n"
                f"INV_RELEASE_SOURCE_SHA={source_sha}\n"
                f"INV_RELEASE_APPROVED_SHA={source_sha}\n"
                f"INV_RELEASE_BACKUP_RECEIPT={backup_receipt_path}\n"
                f"INV_BUSINESS_DSN=postgresql+psycopg://inv_business_login:{business_password}@postgres:5432/saintvision\n"
                f"INV_RUNTIME_DSN=postgresql://inv_runtime_login:{runtime_password}@postgres:5432/saintvision\n"
                f"INV_RECOVERY_EPOCH={epoch_id}\n"
                f"POSTGRES_PASSWORD={pg_password}\n"
                f"MINIO_ROOT_USER={minio_root_user}\n"
                f"MINIO_ROOT_PASSWORD={minio_root_pass}\n"
                f"SAINTVISION_DEV_CERT_DIR={web_cert_dir}\n"
                f"INV_WEB_AUTH_CONFIG={web_auth_js}\n"
                f"INV_UPLOAD_TLS=1\n"
                f"INV_UPLOAD_CA_BUNDLE={bundle_path}\n"
                f"INV_UPLOAD_PROOF_DIR={proof_dir}\n",
                encoding="utf-8",
            )
            os.chmod(current_env_file, 0o600)
            maintain_sh_path.write_text(MAINTAIN_SH_BODY, encoding="utf-8")
            os.chmod(maintain_sh_path, 0o700)

            run_cmd(["bash", "-ec", f"set -a; . {current_env_file}; set +a; bash deploy/release/pc3-services.sh config"])
            run_cmd(["bash", "-ec", f"set -a; . {current_env_file}; set +a; bash deploy/release/pc3-services.sh up"])
            ps_out = run_cmd(["bash", "-ec", f"set -a; . {current_env_file}; set +a; bash deploy/release/pc3-services.sh ps"]).stdout.decode()
            wait_http("http://127.0.0.1:8080/healthz")
            readyz_body = wait_http("http://127.0.0.1:8080/readyz")
            maint_res = run_cmd(["bash", str(maintain_sh_path)])
            maint_counts = json.loads(maint_res.stdout.decode().strip().splitlines()[-1])
            assert maint_counts == {"due": 0, "errors": 0, "pending": 0, "verifying": 0}, maint_counts
            return {"readyz": json.loads(readyz_body), "maintainCounts": maint_counts, "psLines": len(ps_out.splitlines())}
        timed("09_pc3_services_up_and_upload_maintain", step9_pc3_services_up_and_maintain)

        # Step 10: Real signed RS256 token login (/v1/session 200, anonymous 401, /v1/projects 200)
        def step10_real_token_login():
            anon_status, _ = http_get("http://127.0.0.1:8080/v1/session")
            assert anon_status == 401, f"Expected 401 for anonymous /v1/session, got {anon_status}"
            now = int(time.time())
            token = jwt.encode(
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
                oidc_priv_pem,
                algorithm="RS256",
                headers={"kid": kid, "typ": "at+jwt"},
            )
            sess_status, sess_body = http_get("http://127.0.0.1:8080/v1/session", {"Authorization": f"Bearer {token}"})
            assert sess_status == 200, f"Expected 200 /v1/session, got {sess_status}: {sess_body}"
            sess_json = json.loads(sess_body)
            proj_status, proj_body = http_get("http://127.0.0.1:8080/v1/projects", {"Authorization": f"Bearer {token}"})
            assert proj_status == 200, f"Expected 200 /v1/projects, got {proj_status}: {proj_body}"
            proj_json = json.loads(proj_body)
            ids = [p.get("projectId") or p.get("id") for p in proj_json.get("projects", proj_json.get("items", []))]
            assert project_id in ids, f"Seeded project {project_id} missing from {proj_json}"
            return {"anonymousStatus": anon_status, "sessionStatus": sess_status, "subjectId": sess_json.get("subjectId"), "projectCount": len(ids)}
        timed("10_real_token_login_and_api_check", step10_real_token_login)

        # Step 11: Post-upgrade backup + isolated restore + install_transition_guards.py rebind + transition definer audit
        def step11_post_upgrade_backup_and_rebind_restore():
            dump = run_cmd(["docker", "exec", "saintvision-postgres", "pg_dump", "-U", "postgres", "-Fc", "-d", "saintvision"])
            (work_dir / "backup-0088-transition.dump").write_bytes(dump.stdout)
            # Upgrade role_seed_0074 -> 0088 on independent restore cluster so global 0075..0088 roles exist
            seed_dsn = f"postgresql+psycopg://postgres:{pg_password}@127.0.0.1:5433/role_seed_0074"
            run_cmd([sys.executable, "-m", "alembic", "upgrade", "head"],
                    env=dict(os.environ, INV_MIGRATION_DSN=seed_dsn, INV_DATABASE_URL=seed_dsn))
            with psycopg.connect(restore_root_dsn, autocommit=True) as conn:
                for role_name in ("sv_transition_registration_reader", "sv_withdrawal_guard_owner"):
                    if not conn.execute("SELECT 1 FROM pg_roles WHERE rolname=%s", (role_name,)).fetchone():
                        conn.execute(sql.SQL("CREATE ROLE {} NOLOGIN NOINHERIT").format(sql.Identifier(role_name)))
                conn.execute("CREATE DATABASE restore_rebind_0088 TEMPLATE template0 CONNECTION LIMIT 0")
            restore_pg_env = dict(
                os.environ,
                PGHOST="127.0.0.1",
                PGPORT="5433",
                PGUSER="postgres",
                PGPASSWORD=pg_password,
                PGDATABASE="restore_rebind_0088",
            )
            run_cmd([
                sys.executable, "tools/install_transition_guards.py", "rebind",
                "--prepare-source-oid", str(source_oid_box["oid"]),
                "--ledger-owner", "sv_transition_op",
            ], env=restore_pg_env)
            run_cmd(
                ["docker", "exec", "-i", "rehearsal-pg-restore", "pg_restore", "-U", "postgres", "-d", "restore_rebind_0088", "--exit-on-error"],
                input_bytes=dump.stdout,
            )
            run_cmd([
                sys.executable, "tools/install_transition_guards.py", "rebind",
                "--ledger-owner", "sv_transition_op",
            ], env=restore_pg_env)
            rebound_dsn = f"postgresql://postgres:{pg_password}@127.0.0.1:5433/restore_rebind_0088"
            audit_res = run_cmd(
                [sys.executable, "tools/check_transition_definer_profile.py", "--expect", "transition", "--json"],
                env=dict(os.environ, INV_AUDIT_DSN=rebound_dsn, INV_TRANSITION_OPERATOR="sv_transition_op"),
            )
            parsed = json.loads(audit_res.stdout.decode())
            assert parsed["status"] == "matches_reviewed_policy" and parsed["unsafe"] == 0, parsed
            return {"archiveBytes": len(dump.stdout), "reboundAuditStatus": parsed["status"], "reboundUnsafe": parsed["unsafe"]}
        timed("11_post_upgrade_backup_and_rebind_restore", step11_post_upgrade_backup_and_rebind_restore)

        # Step 12: Restore pre-upgrade 0074 backup on independent cluster (rollback verification)
        def step12_rollback_restore_0074():
            with psycopg.connect(restore_root_dsn, autocommit=True) as conn:
                conn.execute("CREATE DATABASE rollback_0074 TEMPLATE template0")
            raw = backup_0074_path.read_bytes()
            assert hashlib.sha256(raw).hexdigest() == backup_0074_sha_box["sha256"]
            run_cmd(
                ["docker", "exec", "-i", "rehearsal-pg-restore", "pg_restore", "-U", "postgres", "-d", "rollback_0074", "--exit-on-error"],
                input_bytes=raw,
            )
            rb_dsn = f"postgresql://postgres:{pg_password}@127.0.0.1:5433/rollback_0074"
            with psycopg.connect(rb_dsn) as conn:
                ver = [r[0] for r in conn.execute("SELECT version_num FROM public.alembic_version").fetchall()]
                p_cnt = conn.execute("SELECT count(*) FROM public.projects WHERE project_id=%s", (project_id,)).fetchone()[0]
                u_cnt = conn.execute("SELECT count(*) FROM public.users WHERE user_id=%s", (user_id,)).fetchone()[0]
                n_cnt = conn.execute("SELECT count(*) FROM inv.nodes WHERE node_id=%s", (node_id,)).fetchone()[0]
            assert ver == ["0074_device_withdrawal"] and p_cnt == 1 and u_cnt == 1 and n_cnt == 1
            return {"restoredVersion": ver[0], "seededRowsPreserved": True}
        timed("12_rollback_restore_from_0074_backup", step12_rollback_restore_0074)

        window_elapsed = round(time.monotonic() - window_t0, 3)
        report["maintenanceWindowSeconds"] = window_elapsed
        report["within30MinBudget"] = window_elapsed < 1800.0
        report["status"] = "PASS"
        report["completedAt"] = datetime.now(timezone.utc).isoformat()
        print(f"=== REHEARSAL PASS: maintenanceWindowSeconds={window_elapsed:.3f}s (budget=1800s, within={report['within30MinBudget']}) ===")
        return 0
    except Exception as exc:
        report["status"] = "FAIL"
        report["error"] = str(exc)
        report["completedAt"] = datetime.now(timezone.utc).isoformat()
        print(f"=== REHEARSAL FAIL: {exc} ===", file=sys.stderr)
        for cname in ("saintvision-control-plane", "saintvision-worker"):
            lg = subprocess.run(["docker", "logs", "--tail", "40", cname], capture_output=True, text=True)
            if lg.stdout or lg.stderr:
                print(f"--- docker logs {cname} ---\n{lg.stdout}\n{lg.stderr}", file=sys.stderr)
        return 1
    finally:
        REPORT_PATH.parent.mkdir(parents=True, exist_ok=True)
        REPORT_PATH.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
        # Best-effort cleanup of disposable containers & volumes
        for cmd in (
            ["docker", "compose", "-p", "sv-upload-tls", "-f", "deploy/intranet/storage/upload-tls.compose.yml", "down", "-v"],
            ["docker", "rm", "-f", "saintvision-control-plane", "saintvision-worker", "saintvision-postgres", "saintvision-minio", "rehearsal-pg-restore"],
            ["docker", "volume", "rm", "-f", PG_VOLUME, MINIO_VOLUME, API_CFG_VOLUME, WORKER_CFG_VOLUME],
            ["docker", "network", "rm", NETWORK],
        ):
            subprocess.run(cmd, cwd=ROOT, capture_output=True)


if __name__ == "__main__":
    raise SystemExit(main())
