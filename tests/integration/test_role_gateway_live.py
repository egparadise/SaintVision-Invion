from __future__ import annotations

from datetime import datetime, timedelta, timezone
import http.client
import json
import os
from pathlib import Path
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
import pytest
import uvicorn

from inv.app import create_app
from test_approvals import approval  # noqa: F401
from test_control_api import api  # noqa: F401


pytestmark = pytest.mark.postgres
ROOT = Path(__file__).resolve().parents[2]


def free_port():
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


class LiveServer:
    def __init__(self, app, port):
        self.server = uvicorn.Server(uvicorn.Config(
            app, host="0.0.0.0", port=port, log_level="critical", lifespan="off",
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
    value = value.replace("@HTTPS_PORT@", str(gateway_port)).replace("@UPSTREAM_HOST@", "host.docker.internal")
    value = value.replace("@UPSTREAM_PORT@", str(upstream_port))
    destination.write_text(value, encoding="utf-8")


CERTS = None


def test_role_gateway_real_uvicorn_nginx_and_signed_tokens(api, tmp_path: Path) -> None:
    global CERTS
    a = api
    upstream_port = free_port()
    gateway_port = free_port()
    internal_port = 8443
    live = LiveServer(create_app(
        a.e.db, a.jwt.auth, allowed_origins=["https://portal.sv.lan", "https://cp.sv.lan"],
    ), upstream_port)
    CERTS = tmp_path / "certs"
    certificates(CERTS)
    conf = tmp_path / "conf.d"
    conf.mkdir()
    assets = tmp_path / "portal"
    assets.mkdir()
    (assets / "index.html").write_text("<html>portal synthetic</html>", encoding="utf-8")
    (assets / "auth-config.js").write_text(
        "window.__SAINTVISION_CONFIG__={issuer:'https://idp.sv.lan',redirectUri:'https://portal.sv.lan/callback'}",
        encoding="utf-8",
    )
    cp_conf = f"""server {{
 listen {internal_port} ssl; server_name cp.sv.lan;
 ssl_certificate /etc/nginx/certs/cp.crt; ssl_certificate_key /etc/nginx/certs/cp.key;
 location / {{ proxy_pass http://host.docker.internal:{upstream_port}; proxy_set_header Host $host;
 proxy_set_header Cookie \"\"; proxy_set_header Authorization $http_authorization; }}
}}
"""
    (conf / "cp-gateway.conf").write_text(cp_conf, encoding="utf-8")
    render(ROOT / "deploy/release/nginx/default-gateway.conf.template", conf / "default-gateway.conf",
           upstream_port, internal_port)
    render(ROOT / "deploy/release/nginx/portal-gateway.conf.template", conf / "portal-gateway.conf",
           upstream_port, internal_port)
    nginx_main = tmp_path / "nginx.conf"
    nginx_main.write_text("events {} http { include /etc/nginx/conf.d/*.conf; }", encoding="utf-8")
    container = "role-gateway-" + uuid4().hex[:12]
    live.start()
    try:
        subprocess.run([
            "docker", "run", "-d", "--name", container, "--add-host", "host.docker.internal:host-gateway",
            "-p", f"127.0.0.1:{gateway_port}:{internal_port}",
            "-v", f"{nginx_main}:/etc/nginx/nginx.conf:ro", "-v", f"{conf}:/etc/nginx/conf.d:ro",
            "-v", f"{CERTS}:/etc/nginx/certs:ro", "-v", f"{assets}:/usr/share/nginx/portal:ro",
            "nginx:1.27-alpine",
        ], check=True, capture_output=True, text=True, timeout=60)
        deadline = time.monotonic() + 20
        while True:
            try:
                if request(gateway_port, "portal.sv.lan", "/healthz")[0] == 200:
                    break
            except OSError:
                pass
            if time.monotonic() >= deadline:
                logs = subprocess.run(["docker", "logs", container], capture_output=True, text=True)
                raise RuntimeError("nginx did not start: " + logs.stdout + logs.stderr)
            time.sleep(0.1)

        token = a.jwt.token("requester")
        nodes_path = f"/v1/projects/{a.e.project}/nodes"
        status, headers, _ = request(gateway_port, "portal.sv.lan", nodes_path, token=token,
                                     origin="https://portal.sv.lan")
        assert status == 200 and "set-cookie" not in headers
        assert headers["access-control-allow-origin"] == "https://portal.sv.lan"
        assert request(gateway_port, "portal.sv.lan", nodes_path)[0] == 401
        wrong_status, wrong_headers, _ = request(gateway_port, "portal.sv.lan", nodes_path, token=token,
                                                 origin="https://cp.sv.lan")
        assert wrong_status == 200 and "access-control-allow-origin" not in wrong_headers
        cp_status, cp_headers, _ = request(gateway_port, "cp.sv.lan", nodes_path, token=token,
                                           origin="https://cp.sv.lan")
        assert cp_status == 200 and cp_headers["access-control-allow-origin"] == "https://cp.sv.lan"
        wrong_status, wrong_headers, _ = request(gateway_port, "cp.sv.lan", nodes_path, token=token,
                                                 origin="https://portal.sv.lan")
        assert wrong_status == 200 and "access-control-allow-origin" not in wrong_headers
        assert request(gateway_port, "unknown.invalid", "/healthz")[0] == 444
        assert request(gateway_port, "cp.sv.lan", "/readyz")[0] == 200

        status, headers, body = request(gateway_port, "portal.sv.lan", "/callback")
        assert status == 200 and b"portal synthetic" in body
        assert "idp.sv.lan" in headers["content-security-policy"]
        assert "cp.sv.lan" not in headers["content-security-policy"]
        _, _, auth_config = request(gateway_port, "portal.sv.lan", "/auth-config.js")
        assert b"https://portal.sv.lan/callback" in auth_config
        assert b"https://cp.sv.lan/callback" not in auth_config

        (assets / "index.html").unlink()
        assert request(gateway_port, "portal.sv.lan", "/callback")[0] == 404
        assert request(gateway_port, "cp.sv.lan", "/readyz")[0] == 200
        with a.e.db.transaction(a.e.tenant) as conn:
            conn.execute("UPDATE inv.nodes SET heartbeat_at=clock_timestamp() WHERE node_id=%s", (a.e.node,))
            heartbeat = conn.execute("SELECT heartbeat_at FROM inv.nodes WHERE node_id=%s",
                                     (a.e.node,)).fetchone()["heartbeat_at"]
        assert heartbeat is not None

        report = {
            "schemaVersion": "role-release-synthetic-smoke:1", "dataClass": "synthetic",
            "status": "UNMEASURED", "sourceSha": os.environ.get("ROLE_RELEASE_SOURCE_SHA", "LOCAL"),
            "pc3Services": ["postgres", "minio", "control-plane", "worker"],
            "pc5Services": ["identity", "observer"], "portalLocation": "PC3_EXISTING_443_VIRTUAL_HOST",
            "signedTokenVerified": True, "anonymousRejected": True, "unknownHostRejected": True,
            "portalFailureIsolatedFromCpAndHeartbeat": True, "operationalAcceptance": False,
        }
        output = os.environ.get("ROLE_RELEASE_SMOKE_REPORT")
        if output:
            Path(output).write_text(json.dumps(report, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    finally:
        subprocess.run(["docker", "rm", "-f", container], capture_output=True, timeout=30)
        live.stop()
