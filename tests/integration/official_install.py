"""One official installation and one set of server, login and Node helpers for the browser journeys.

Every journey that says it starts from a new installation uses lan_install(): `tools/lan_pilot.py init` and
`enroll` with the operator's own arguments. No application row is written by SQL. What is synthetic is the
login server alone.
"""
from __future__ import annotations

import base64
from contextlib import contextmanager
import hashlib
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import mimetypes
import os
from pathlib import Path
import secrets
import select
import socket
import subprocess
import sys
from threading import Thread
import time
from types import SimpleNamespace
from urllib.parse import parse_qs, urlencode, urlsplit
from uuid import uuid4

from cryptography import x509
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from cryptography.hazmat.primitives.serialization import Encoding
from cryptography.x509.oid import NameOID
from fastapi import HTTPException
from fastapi.responses import FileResponse
import httpx
import psycopg
from psycopg import sql
from psycopg.conninfo import conninfo_to_dict, make_conninfo
from sqlalchemy.engine import URL
import uvicorn

from lan_pki import private_pem
from test_approval_browser import ROOT

DIST_DIR = ROOT / "apps" / "web" / "dist"


def lan_database(suffix: str) -> SimpleNamespace:
    """A disposable database whose names lan_pilot.py accepts."""
    return disposable_database("saintvision_lan_" + suffix, "inv_lan_runtime_" + suffix)


def remove_database(database: SimpleNamespace):
    """Remove what lan_install() made on the test PostgreSQL, so that the next test can install again."""
    with psycopg.connect(database.admin_dsn, autocommit=True) as conn:
        conn.execute(sql.SQL("DROP DATABASE IF EXISTS {} WITH (FORCE)").format(sql.Identifier(database.name)))
        for role in (database.runtime_role, database.biz_role):
            conn.execute(sql.SQL("DROP ROLE IF EXISTS {}").format(sql.Identifier(role)))


def disposable_database(name: str, runtime_role: str) -> SimpleNamespace:
    """Names and connection strings on the PostgreSQL of INV_TEST_ADMIN_DSN. Nothing is created yet."""
    d = SimpleNamespace(admin_dsn=os.environ["INV_TEST_ADMIN_DSN"], name=name, runtime_role=runtime_role,
                        runtime_pass=secrets.token_hex(32), biz_role="inv_uj_bz_" + uuid4().hex[:10],
                        biz_pass=secrets.token_hex(12))
    d.admin = conninfo_to_dict(d.admin_dsn)

    def dsn(user, password, driver="postgresql"):
        return URL.create(driver, username=user, password=password, host=d.admin["host"],
                          port=int(d.admin.get("port", 5432)), database=d.name).render_as_string(hide_password=False)

    d.owner_dsn = dsn(d.admin["user"], d.admin.get("password"))
    d.owner_alembic_dsn = dsn(d.admin["user"], d.admin.get("password"), "postgresql+psycopg")
    d.runtime_dsn = dsn(d.runtime_role, d.runtime_pass)
    d.biz_dsn = dsn(d.biz_role, d.biz_pass, "postgresql+psycopg")
    d.alembic_env = {"INV_MIGRATION_DSN": d.owner_alembic_dsn, "INV_DATABASE_URL": d.owner_alembic_dsn}
    return d


def lan_install(tmp_path: Path, database: SimpleNamespace | None = None) -> SimpleNamespace:
    """Install and enroll one Node. Without a database, lan_pilot.py starts its own PostgreSQL container."""
    pilot = tmp_path / "pilot"
    lan = ["tools/lan_pilot.py", "--state", str(pilot)]
    ip = subprocess.check_output(
        ["docker", "network", "inspect", "bridge", "-f", "{{(index .IPAM.Config 0).Gateway}}"], text=True).strip()
    init = [*lan, "init", "--server-ip", ip, "--node-ip", ip, "--allow-server-node-colocation"]
    env: dict[str, str] = {}
    if database is not None:
        env = database.alembic_env

        def dsn_file(user, password):
            secret, path = tmp_path / (user + ".pass"), tmp_path / (user + ".dsn")
            for file in (secret, path):
                file.touch(mode=0o600)
            secret.write_text(f"127.0.0.1:5432:{database.name}:{user}:{password}\n")
            path.write_text(make_conninfo(host="127.0.0.1", port=5432, user=user, dbname=database.name,
                                          passfile=str(secret)))
            return str(path)

        with psycopg.connect(database.admin_dsn, autocommit=True) as conn:
            conn.execute(sql.SQL("CREATE DATABASE {} TEMPLATE template0").format(sql.Identifier(database.name)))
        init += ["--node-port", str(free_port()), "--admin-dsn-file", dsn_file("postgres", database.admin["password"]),
                 "--runtime-dsn-file", dsn_file(database.runtime_role, database.runtime_pass)]
    run_cli(init, env_extra=env, timeout=180 if database else 240)
    state = json.loads((pilot / "private-state.json").read_text())

    key = Ed25519PrivateKey.generate()
    csr = x509.CertificateSigningRequestBuilder().subject_name(
        x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, state["nodeId"])])).sign(key, None)
    (tmp_path / "node.csr").write_bytes(csr.public_bytes(Encoding.PEM))
    run_cli([*lan, "enroll", "--csr", str(tmp_path / "node.csr")], env_extra=env)
    node_key = tmp_path / "node.key"
    node_key.touch(mode=0o600)
    node_key.write_bytes(private_pem(key))

    # A login of the business server, not an application row.
    if database is not None:
        owner_dsn, runtime_dsn, biz_dsn = database.owner_dsn, database.runtime_dsn, database.biz_dsn
        with psycopg.connect(owner_dsn, autocommit=True) as conn:
            conn.execute(sql.SQL("CREATE ROLE {} LOGIN PASSWORD {} NOSUPERUSER NOBYPASSRLS IN ROLE inv_app").format(
                sql.Identifier(database.biz_role), sql.Literal(database.biz_pass)))
    else:
        owner_dsn, runtime_dsn, password = state["adminDSN"], state["runtimeDSN"], secrets.token_hex(20)
        subprocess.run(["docker", "exec", "-i", state["container"], "createuser", "-U", "postgres", "-P",
                        "--role=postgres", "-g", "inv_app", "screen_business"],
                       input=(password + "\n") * 2, text=True, check=True)
        biz_dsn = f"postgresql+psycopg://screen_business:{password}@127.0.0.1:55440/saintvision_lan"
    return SimpleNamespace(
        pilot=pilot, state=state, tenant=state["tenantId"], epoch=state["epoch"], node=state["nodeId"],
        listen=f"{ip}:{state['nodePort']}", peer_policy=pilot / "peer-policy.json",
        owner_dsn=owner_dsn, runtime_dsn=runtime_dsn, biz_dsn=biz_dsn,
        server_files=dict(ca_file=pilot / "ca.pem", certificate_file=pilot / "public/node-cert.pem", key_file=node_key),
        client_files=dict(ca_file=pilot / "ca.pem", certificate_file=pilot / "control-cert.pem",
                          key_file=pilot / "control-key.pem"))


def operations(origin: str, token):
    """The public operations API as a signed-in person. token(actor) gives that person's access token."""
    def control(actor, path, body=None):
        answer = httpx.request("GET" if body is None else "POST", origin + "/v1/operations/" + path, json=body,
                               headers={"Authorization": "Bearer " + token(actor), "Idempotency-Key": uuid4().hex})
        assert answer.is_success, (path, answer.status_code, answer.text[:350])
        return answer.json()
    return control


def clear_initial_stop(control, requester="requester", approvers=("approver1", "approver2")) -> None:
    """A new installation starts stopped. One person asks, two others approve, and the first one clears it."""
    gate = control(requester, "kill-switch")
    assert gate["killSwitchActive"]
    args = {"expectedVersion": gate["version"], "reasonCode": "maintenance"}
    path = "containment-approvals"
    asked = control(requester, path, dict(args, operation="clear", nodeId=None))
    path += "/" + asked["approvalId"]
    for person in approvers:
        vote = control(person, path + "/decision", dict(control(person, path + "/challenge", {}), decision="approve"))
    assert vote["status"] == "approved"
    cleared = control(requester, "kill-switch/clear", dict(args, approvalId=asked["approvalId"]))
    assert not cleared["control"]["killSwitchActive"]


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
def served_prod_app(app, port: int, tls: Path | None = None):
    """The product server on loopback. tls: a folder with server-chain.pem and server-key.pem."""
    files = {} if tls is None else dict(ssl_certfile=str(tls / "server-chain.pem"), ssl_keyfile=str(tls / "server-key.pem"))
    server = uvicorn.Server(
        uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning", access_log=tls is None,
                       lifespan="on", **files)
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
