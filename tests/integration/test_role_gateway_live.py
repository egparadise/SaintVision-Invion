from __future__ import annotations

from datetime import datetime, timedelta, timezone
import hashlib
import http.client
import ipaddress
import json
import os
from pathlib import Path
import shutil
import socket
import ssl
import subprocess
import threading
import time
from uuid import uuid4

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.x509.oid import ExtendedKeyUsageOID, NameOID
import psycopg
import pytest
import uvicorn

from inv.app import create_app
from test_approvals import approval  # noqa: F401
from test_control_api import api  # noqa: F401
from tools import role_gateway_apply as gateway
from tools import role_release_manifest as release


pytestmark = pytest.mark.postgres
ROOT = Path(__file__).resolve().parents[2]
SOURCE_SHA = "a" * 40


def free_port():
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


class LiveServer:
    def __init__(self, app, port, certs: Path):
        self.server = uvicorn.Server(uvicorn.Config(
            app, host="0.0.0.0", port=port, log_level="critical", lifespan="off",
            ssl_certfile=str(certs / "cp.crt"), ssl_keyfile=str(certs / "cp.key"),
        ))
        self.thread = threading.Thread(target=self.server.run, daemon=True)

    def start(self):
        self.thread.start()
        deadline = time.monotonic() + 15
        while not self.server.started:
            if time.monotonic() >= deadline:
                raise RuntimeError("uvicorn did not start")
            time.sleep(0.02)

    def stop(self):
        self.server.should_exit = True
        self.thread.join(15)
        if self.thread.is_alive():
            raise RuntimeError("uvicorn did not stop")


# Python 3.13+ clients verify strictly (VERIFY_X509_STRICT) and refuse a chain without these key identifiers.
def write_certificate(directory: Path, name: str, hostname: str, ca_cert, ca_key):
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    subject = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, hostname)])
    now = datetime.now(timezone.utc)
    cert = (x509.CertificateBuilder().subject_name(subject).issuer_name(ca_cert.subject)
            .public_key(key.public_key()).serial_number(x509.random_serial_number())
            .not_valid_before(now - timedelta(minutes=1)).not_valid_after(now + timedelta(days=2))
            .add_extension(x509.SubjectAlternativeName([x509.DNSName(hostname)]), critical=False)
            .add_extension(x509.BasicConstraints(ca=False, path_length=None), critical=True)
            .add_extension(x509.ExtendedKeyUsage([ExtendedKeyUsageOID.SERVER_AUTH]), critical=False)
            .add_extension(x509.SubjectKeyIdentifier.from_public_key(key.public_key()), critical=False)
            .add_extension(x509.AuthorityKeyIdentifier.from_issuer_public_key(ca_key.public_key()), critical=False)
            .sign(ca_key, hashes.SHA256()))
    (directory / f"{name}.crt").write_bytes(cert.public_bytes(serialization.Encoding.PEM))
    (directory / f"{name}.key").write_bytes(key.private_bytes(
        serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption(),
    ))


def certificates(directory: Path):
    directory.mkdir()
    ca_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    subject = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "synthetic-role-gateway-ca")])
    now = datetime.now(timezone.utc)
    ca = (x509.CertificateBuilder().subject_name(subject).issuer_name(subject)
          .public_key(ca_key.public_key()).serial_number(x509.random_serial_number())
          .not_valid_before(now - timedelta(minutes=1)).not_valid_after(now + timedelta(days=2))
          .add_extension(x509.BasicConstraints(ca=True, path_length=None), critical=True)
          .add_extension(x509.KeyUsage(
              digital_signature=False, content_commitment=False, key_encipherment=False,
              data_encipherment=False, key_agreement=False, key_cert_sign=True, crl_sign=True,
              encipher_only=False, decipher_only=False), critical=True)
          .add_extension(x509.SubjectKeyIdentifier.from_public_key(ca_key.public_key()), critical=False)
          .sign(ca_key, hashes.SHA256()))
    (directory / "ca.crt").write_bytes(ca.public_bytes(serialization.Encoding.PEM))
    write_certificate(directory, "cp", "cp.sv.lan", ca, ca_key)
    write_certificate(directory, "portal", "portal.sv.lan", ca, ca_key)


def request(port: int, host: str, path: str, *, token: str | None = None,
            origin: str | None = None):
    context = ssl.create_default_context(cafile=str(CERTS / "ca.crt"))
    raw = socket.create_connection(("127.0.0.1", port), timeout=5)
    stream = context.wrap_socket(raw, server_hostname="cp.sv.lan" if host == "unknown.invalid" else host)
    headers = [f"Host: {host}", "Connection: close", "Accept: application/json"]
    if token:
        headers.append("Authorization: Bearer " + token)
    if origin:
        headers.append("Origin: " + origin)
    headers.append("Cookie: synthetic-cookie=must-not-cross")
    stream.sendall((f"GET {path} HTTP/1.1\r\n" + "\r\n".join(headers) + "\r\n\r\n").encode())
    response = http.client.HTTPResponse(stream)
    try:
        response.begin()
    except (http.client.BadStatusLine, http.client.RemoteDisconnected):
        stream.close()
        return 444, {}, b""
    body = response.read()
    result = (response.status, {key.lower(): value for key, value in response.getheaders()}, body)
    stream.close()
    return result


def render(template: Path, destination: Path, upstream_port: int, gateway_port: int):
    value = template.read_text(encoding="utf-8")
    replacements = {
        "@HTTPS_PORT@": str(gateway_port), "@UPSTREAM_HOST@": "host.docker.internal",
        "@UPSTREAM_PORT@": str(upstream_port), "@UPSTREAM_SCHEME@": "https",
        "@UPSTREAM_CA@": "/etc/nginx/certs/ca.crt", "@UPSTREAM_TLS_NAME@": "cp.sv.lan",
        "@PORTAL_CERTIFICATE@": "/etc/nginx/certs/portal.crt",
        "@PORTAL_CERTIFICATE_KEY@": "/etc/nginx/certs/portal.key",
        "@DEFAULT_CERTIFICATE@": "/etc/nginx/certs/cp.crt",
        "@DEFAULT_CERTIFICATE_KEY@": "/etc/nginx/certs/cp.key",
    }
    for placeholder, replacement in replacements.items():
        value = value.replace(placeholder, replacement)
    destination.write_text(value, encoding="utf-8")


def portal_candidate(destination: Path, live: Path) -> Path:
    destination.mkdir()
    for name in gateway.MANAGED_FILES:
        shutil.copyfile(live / name, destination / name)
    shutil.copytree(live / gateway.ASSETS, destination / gateway.ASSETS)
    return destination


CERTS = None


# Only these phrases, the names this test chose, states, numbers and addresses are ever reported.
# What Compose and Docker wrote is not: it can carry a header, a signed address or a path.
COMPOSE_ERRORS = (
    "toomanyrequests", "Too Many Requests", "500 Internal Server Error", "502 Bad Gateway",
    "503 Service Unavailable", "504 Gateway Timeout", "TLS handshake timeout", "i/o timeout",
    "connection refused", "connection reset", "no such host", "unexpected EOF", "x509", "unauthorized", "denied",
    "context deadline exceeded", "context canceled", "manifest unknown", "No such image",
    "failed to resolve reference", "failed to copy", "failed to extract", "digest mismatch",
    "address already in use", "port is already allocated", "failed programming external connectivity",
    "is already in use by container", "network with name", "address pools", "mounts denied", "OCI runtime",
    "no space left on device", "Cannot connect to the Docker daemon",
)
STATES = {"created", "running", "paused", "restarting", "removing", "exited", "dead"}


def start_containers(compose, names):
    """Start once. A failure names the kind of error, the containers' states and who listens on 443."""
    def ask(read, *command):
        try:
            answer = subprocess.run(command, capture_output=True, text=True, errors="replace", timeout=10)
        except subprocess.TimeoutExpired:
            return "unknown (timeout)"
        except OSError:
            return "unknown (not started)"
        if answer.returncode:
            return f"unknown (exit {answer.returncode})"
        return ", ".join(read(line) for line in answer.stdout.splitlines()) or "none"

    def container(line):
        name, _, state = line.partition(" ")
        return f"{name if name in names else 'another container'} {state if state in STATES else 'unknown'}"

    def listener(line):
        try:
            return str(ipaddress.ip_address(line.split()[3].rpartition(":")[0].split("%")[0].strip("[]")))
        except (IndexError, ValueError):
            return "any address" if line.split()[3:4] == ["*:443"] else "unknown address"

    try:
        done = subprocess.run([*compose, "up", "-d"], capture_output=True, text=True, errors="replace", timeout=90)
        if not done.returncode:
            return
        outcome, said = f"exit {done.returncode}", done.stdout + done.stderr
    except subprocess.TimeoutExpired as error:
        outcome = "no answer in 90 seconds"
        said = "".join(part.decode(errors="replace") if isinstance(part, bytes) else part or ""
                       for part in (error.stdout, error.stderr))
    except OSError:
        outcome, said = "not started", ""
    kinds = [phrase for phrase in COMPOSE_ERRORS if phrase.lower() in said.lower()]
    # "from None": the original exception would carry the text that is withheld here.
    raise RuntimeError("; ".join((
        f"docker compose up: {outcome}",
        "errors: " + (", ".join(kinds) or "not in the list"),
        "containers: " + ask(container, "docker", "ps", "-a", "--format", "{{.Names}} {{.State}}"),
        "port 443 listeners: " + ask(listener, "ss", "-H", "-lnt", "sport = :443"),
        "port 443 containers: " + ask(container, "docker", "ps", "--filter", "publish=443",
                                      "--format", "{{.Names}} {{.State}}"),
    ))) from None


def test_role_gateway_real_uvicorn_nginx_signed_tokens_and_release_tools(api, tmp_path: Path, monkeypatch) -> None:
    global CERTS
    a = api
    upstream_port = free_port()
    gateway_port = 443
    tmp_path = ROOT / ".work" / uuid4().hex
    tmp_path.mkdir(parents=True)
    internal_port = 8443
    CERTS = tmp_path / "certs"
    certificates(CERTS)
    live = LiveServer(create_app(
        a.e.db, a.jwt.auth, allowed_origins=["https://portal.sv.lan"],
    ), upstream_port, CERTS)
    live_root = tmp_path / "live"
    live_root.mkdir()
    assets = live_root / "portal-assets"
    assets.mkdir()
    shutil.copyfile(ROOT / "apps/web/index.html", assets / "index.html")
    auth_source = (ROOT / "apps/web/public/auth-config.js").read_text(encoding="utf-8")
    (assets / "auth-config.js").write_text(
        auth_source + "\nwindow.__SAINTVISION_CONFIG__={issuer:'https://idp.sv.lan',"
        "redirectUri:'https://portal.sv.lan/callback'};\n", encoding="utf-8",
    )
    (assets / "assets").mkdir()
    (assets / "assets/app.js").write_text("synthetic-static-asset", encoding="utf-8")
    cp_conf = f"""server {{
 listen {internal_port} ssl; server_name cp.sv.lan;
 ssl_certificate /etc/nginx/certs/cp.crt; ssl_certificate_key /etc/nginx/certs/cp.key;
 location / {{ proxy_pass https://host.docker.internal:{upstream_port};
 proxy_ssl_verify on; proxy_ssl_trusted_certificate /etc/nginx/certs/ca.crt;
 proxy_ssl_name cp.sv.lan; proxy_ssl_server_name on;
 proxy_set_header Host $host; proxy_set_header Cookie \"\"; proxy_set_header Authorization $http_authorization; }}
}}
"""
    (live_root / "cp-gateway.conf").write_text(cp_conf, encoding="utf-8")
    render(ROOT / "deploy/release/nginx/default-gateway.conf.template", live_root / "default-gateway.conf",
           upstream_port, internal_port)
    render(ROOT / "deploy/release/nginx/portal-gateway.conf.template", live_root / "portal-gateway.conf",
           upstream_port, internal_port)
    container = "role-gateway-" + uuid4().hex[:12]
    monkeypatch.setenv("INV_GATEWAY_MANAGER", "container:" + container)
    manifest_path = tmp_path / "compose.json"
    # The gateway alone is not a PC3 release. Use distinct disposable
    # containers for the five inventory entries; the release journey checks
    # the real backend, worker, observer and data services.
    inventory = {name: "saintvision-" + name for name in sorted(release.CANDIDATE)}
    fixtures = {name: {
        "container_name": instance, "image": "nginx:1.30.9-alpine",
        "network_mode": "none", "entrypoint": ["sleep", "600"],
        "labels": {"org.opencontainers.image.revision": SOURCE_SHA},
    } for name, instance in inventory.items()}
    manifest_path.write_text(json.dumps({"services": {**fixtures, "gateway": {
        "container_name": container, "image": "nginx:1.30.9-alpine", "restart": "unless-stopped",
        "extra_hosts": ["host.docker.internal:host-gateway"],
        "labels": {"org.opencontainers.image.revision": SOURCE_SHA},
        "ports": [f"127.0.0.1:{gateway_port}:{internal_port}"],
        "volumes": [
            f"{ROOT / 'deploy/release/nginx/nginx.conf'}:/etc/nginx/nginx.conf:ro",
            f"{live_root}:/etc/nginx/conf.d:ro", f"{CERTS}:/etc/nginx/certs:ro",
            f"{live_root}:/usr/share/nginx:ro",
        ],
    }}}))
    compose = ["docker", "compose", "-p", "synthetic-role-release", "-f", str(manifest_path)]
    live.start()
    try:
        start_containers(compose, {container, *inventory.values()})
        deadline = time.monotonic() + 20
        while True:
            try:
                last = request(gateway_port, "portal.sv.lan", "/healthz")[0]
                if last == 200:
                    break
            except OSError as error:
                last = repr(error)
            if time.monotonic() >= deadline:
                logs = subprocess.run(["docker", "logs", container], capture_output=True, text=True)
                raise RuntimeError(f"nginx did not start; last answer {last}: " + logs.stdout + logs.stderr)
            time.sleep(0.1)

        token = a.jwt.token("requester")
        nodes_path = f"/v1/projects/{a.e.project}/nodes"
        status, headers, _ = request(gateway_port, "portal.sv.lan", nodes_path, token=token,
                                     origin="https://portal.sv.lan")
        assert status == 200 and "set-cookie" not in headers
        assert request(gateway_port, "portal.sv.lan", nodes_path)[0] == 401
        assert request(gateway_port, "portal.sv.lan", nodes_path, token=token,
                       origin="https://cp.sv.lan")[0] == 403
        assert request(gateway_port, "cp.sv.lan", nodes_path, token=token,
                       origin="https://cp.sv.lan")[0] == 403
        assert request(gateway_port, "cp.sv.lan", nodes_path, token=token,
                       origin="https://portal.sv.lan")[0] == 200
        assert request(gateway_port, "unknown.invalid", "/healthz")[0] == 444
        assert request(gateway_port, "cp.sv.lan", "/readyz")[0] == 200

        status, headers, body = request(gateway_port, "portal.sv.lan", "/callback")
        assert status == 200 and b"SaintVision-Invion Portal" in body
        assert "idp.sv.lan" in headers["content-security-policy"]
        assert "cp.sv.lan" not in headers["content-security-policy"]
        marker, paths = "synthetic-never-log-login", ("/callback", "/approval-callback")
        _, plain, _ = request(gateway_port, "portal.sv.lan", "/studio")
        answers = [request(gateway_port, "portal.sv.lan", path + "?code=" + marker) for path in paths]
        assert all(status == 200 and page == body for status, _, page in answers)
        readable = (assets / "index.html").stat().st_mode
        (assets / "index.html").chmod(0)
        try:
            failed = [request(gateway_port, "portal.sv.lan", path + "?code=" + marker) for path in paths]
            assert request(gateway_port, "portal.sv.lan", "/index.html")[0] == 403
        finally:
            (assets / "index.html").chmod(readable)
        assert all(status == 403 for status, _, _ in failed)
        for _, login_headers, _ in [*answers, *failed]:
            assert login_headers["cache-control"] == "no-store" and login_headers["referrer-policy"] == "no-referrer"
            for name in ("content-security-policy", "strict-transport-security", "referrer-policy",
                         "x-content-type-options", "x-frame-options"):
                assert login_headers[name] == plain[name]
        logged = subprocess.run(["docker", "logs", container], capture_output=True, text=True, check=True)
        assert "Permission denied" in logged.stdout + logged.stderr  # The same fault elsewhere is written down.
        assert marker not in logged.stdout + logged.stderr
        assert not any(path in logged.stdout + logged.stderr for path in paths)
        _, auth_headers, auth_config = request(gateway_port, "portal.sv.lan", "/auth-config.js")
        assert b"https://portal.sv.lan/callback" in auth_config
        assert b"https://cp.sv.lan/callback" not in auth_config
        assert auth_headers["referrer-policy"] == "no-referrer"
        _, asset_headers, _ = request(gateway_port, "portal.sv.lan", "/assets/app.js")
        assert asset_headers["strict-transport-security"].startswith("max-age=")
        assert asset_headers["referrer-policy"] == "no-referrer"

        candidate = portal_candidate(tmp_path / "candidate", live_root)
        with (candidate / "portal-assets/index.html").open("a", encoding="utf-8") as stream:
            stream.write("<!-- synthetic-applied -->")
        backup = tmp_path / "backup"
        applied = gateway.apply(
            candidate, live_root, backup, validate=f"docker exec {container} nginx -t",
            postcheck=f"docker exec {container} nginx -s reload",
            rollback=f"docker exec {container} nginx -s reload",
            heartbeat=f"docker exec {container} nginx -t",
        )
        assert applied["status"] == "APPLIED"
        assert b"synthetic-applied" in request(gateway_port, "portal.sv.lan", "/callback")[2]
        rolled_back = gateway.rollback_portal(
            live_root, backup, rollback=f"docker exec {container} nginx -s reload",
            heartbeat=f"docker exec {container} nginx -t",
        )
        assert rolled_back["status"] == "ROLLED_BACK"
        assert b"synthetic-applied" not in request(gateway_port, "portal.sv.lan", "/callback")[2]

        image_id = subprocess.check_output(
            ["docker", "inspect", "--format", "{{.Image}}", container], text=True,
        ).strip()
        with psycopg.connect(a.e.owner) as conn:
            alembic_version = conn.execute("SELECT version_num FROM public.alembic_version").fetchone()[0]
            control_epoch = str(conn.execute("SELECT epoch FROM inv.control_epoch WHERE singleton").fetchone()[0])
        manifest = {
            "schemaVersion": release.SCHEMA, "sourceSha": SOURCE_SHA, "composeProject": "synthetic-role-release",
            "alembicVersion": alembic_version, "controlEpoch": control_epoch,
            "services": {"nginx": {"container": container, "imageId": image_id}},
            "configFiles": {"portal": {
                "path": str(live_root / "portal-gateway.conf"),
                "sha256": hashlib.sha256((live_root / "portal-gateway.conf").read_bytes()).hexdigest(),
            }},
        }
        monkeypatch.setenv("INV_RELEASE_INSPECTION_DSN", a.e.owner)
        with pytest.raises(release.InspectionError):
            release.inspect(manifest)
        manifest["services"] = {
            name: {"container": instance, "imageId": image_id} for name, instance in inventory.items()
        }
        observation = release._container(container)
        assert observation["running"] and observation["imageId"] == image_id
        assert observation["composeProject"] == manifest["composeProject"] and observation["revision"] == SOURCE_SHA
        inspection = release.inspect(manifest)
        assert inspection["configuration"] == "candidate-five"
        assert inspection["status"] == "VERIFIED"

        (assets / "index.html").unlink()
        assert request(gateway_port, "portal.sv.lan", "/callback")[0] == 404
        assert request(gateway_port, "cp.sv.lan", "/readyz")[0] == 200
        with a.e.db.transaction(a.e.tenant) as conn:
            conn.execute("UPDATE inv.nodes SET heartbeat_at=clock_timestamp() WHERE node_id=%s", (a.e.node,))
            heartbeat = conn.execute("SELECT heartbeat_at FROM inv.nodes WHERE node_id=%s",
                                     (a.e.node,)).fetchone()["heartbeat_at"]
        assert heartbeat is not None

        report = {
            "schemaVersion": "role-release-synthetic-smoke:2", "dataClass": "synthetic",
            "status": "UNMEASURED", "sourceSha": os.environ.get("ROLE_RELEASE_SOURCE_SHA", "LOCAL"),
            "pc3Services": ["postgres", "minio", "control-plane", "worker", "observer"],
            "pc5Services": ["identity", "observer"], "portalLocation": "PC3_EXISTING_443_VIRTUAL_HOST",
            "signedTokenVerified": True, "anonymousRejected": True, "unknownHostRejected": True,
            "upstreamTlsVerified": True, "gatewayApplyLive": True, "gatewayRollbackLive": True,
            "releaseManifestLiveVerified": True, "portalFailureIsolatedFromCpReadiness": True,
            "databaseHeartbeatFixturePersisted": True, "operationalAcceptance": False,
        }
        output = os.environ.get("ROLE_RELEASE_SMOKE_REPORT")
        if output:
            Path(output).write_text(json.dumps(report, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    finally:
        subprocess.run([*compose, "down"], capture_output=True, timeout=30)
        shutil.rmtree(tmp_path)
        live.stop()
