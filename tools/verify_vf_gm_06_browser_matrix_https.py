#!/usr/bin/env python3
"""Reusable VF-GM-06 pre-landing multi-browser & local-HTTPS verifier.

Exercises the built frontend production bundle (`apps/web/dist`) over a disposable
single-origin TLS 1.2/1.3 HTTPS + WSS server and synthetic OIDC PKCE IdP with NO
Playwright route mocking of API or WebSocket traffic:

1. Direct TLS / HTTP transport checks:
   - HTTP -> HTTPS 301 redirect + plaintext /healthz 200 OK
   - TLS 1.2/1.3 handshake negotiation & unknown-CA fail-closed rejection
   - Cache-Control isolation (/index.html, /auth-config.js, /callback, /assets/*, 404 static miss)
   - RFC 9457 error preservation (/v1/fixture/error-404, /v1/fixture/error-503)
2. Strict Production CSP Probe (`deploy/intranet/portal/security-headers.conf` parity):
   - Measures real runtime behavior under `script-src 'self'; style-src 'self'` across all
     installed browser engines (Chrome, Edge, Playwright Chromium, Firefox Gecko).
   - Captures exact `securitypolicyviolation` events and uncaught `pageerror` exceptions
     (e.g. top-level `Ajv2020.compile()` EvalError) honestly without relaxing CSP.
3. Full Authenticated Product-Entry Matrix (`apps/web/security-headers.conf` parity):
   - Real OIDC PKCE S256 login (/auth-config.js -> /idp/authorize -> /callback -> /idp/token)
   - Zero credential storage leakage (localStorage, sessionStorage, CacheStorage)
   - S11 ReleaseCandidateView tab & rollback rehearsal (previously 0 real-browser coverage)
   - S12 IntranetDeploymentView tab & live GET /v1/release-manifests(+detail) observation
   - Web Desktop (VF-GM-01..VF-GM-05 combined): DesktopShell (1440x900 + 390x844 mobile fit +
     Dark/Light WCAG contrast), My Computer (node certificates), File Explorer (inv://),
     Model Studio, and Terminal/IDE over real TLS `wss://` (`inv-terminal-v1`).

Honesty boundary:
- Uses disposable loopback TLS certificates and disposable contract fixture services.
- NEVER marks VF-GM-06 operationally accepted (`vfGm06Accepted: false`).
"""

from __future__ import annotations

import argparse
import asyncio
import base64
import datetime
import hashlib
import json
import mimetypes
import os
import pathlib
import secrets
import shutil
import socket
import ssl
import struct
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from typing import Any

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import ExtendedKeyUsageOID, NameOID
from playwright.sync_api import sync_playwright
import websockets


ROOT = pathlib.Path(__file__).resolve().parent.parent
DEFAULT_DIST_DIR = ROOT / "apps" / "web" / "dist"

TENANT_ID = "ten_vfgm06_matrix"
PROJECT_ID = "prj_vfgm06_matrix"
NODE_WIN_ID = "nod_vfgm06_win01"
NODE_LIN_ID = "nod_vfgm06_lin02"
NODE_DRAIN_ID = "nod_vfgm06_drn03"
WORKSPACE_WIN_ID = "wsp_vfgm06_win01"
WORKSPACE_LIN_ID = "wsp_vfgm06_lin02"
CONTRIB_ID_01 = "ctr_vfgm06_01"
LOC_ID_DS = "loc_vfgm06_ds01"
LOC_ID_MODEL = "loc_vfgm06_mdl01"
RELEASE_ID = "REL-2026-PRELANDING-01"
COMMAND_ID = "11111111-2222-4333-8444-555555555555"
SESSION_UUID = "aaaaaaaa-bbbb-4ccc-8ddd-eeeeeeeeeeee"
TERMINAL_TICKET = "b" * 64
TRACE_ID = "0123456789abcdef0123456789abcdef"

STRICT_PORTAL_CSP = (
    "default-src 'self'; script-src 'self'; style-src 'self'; "
    "img-src 'self' data:; font-src 'self' data:; "
    "connect-src 'self' https://idp.sv.lan; "
    "frame-ancestors 'none'; object-src 'none'; base-uri 'self'; form-action 'self';"
)

STATIC_404_EXTS = {
    ".ico", ".css", ".js", ".gif", ".jpg", ".jpeg", ".png",
    ".svg", ".woff", ".woff2", ".eot", ".ttf", ".json", ".map", ".wasm",
}


def _iso_utc(dt_obj: datetime.datetime) -> str:
    return dt_obj.astimezone(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%fZ")


def _make_jwt() -> str:
    header = base64.urlsafe_b64encode(json.dumps({"alg": "HS256", "typ": "JWT"}).encode()).decode().rstrip("=")
    now = int(time.time())
    payload = base64.urlsafe_b64encode(
        json.dumps(
            {
                "sub": "usr_vfgm06_operator",
                "role": "operator",
                "tenantId": TENANT_ID,
                "iat": now,
                "exp": now + 3600,
            }
        ).encode()
    ).decode().rstrip("=")
    return f"{header}.{payload}.vfgm06-synthetic-sig"


def _problem(status: int, code: str, title: str, detail: str, retryable: bool = False) -> dict[str, Any]:
    return {
        "type": "about:blank",
        "title": title,
        "status": status,
        "code": code,
        "category": code.split("-")[0] if "-" in code else "SYS",
        "detail": detail,
        "retryable": retryable,
        "traceId": TRACE_ID,
        "causeRef": None,
        "evidenceId": None,
    }


def _generate_ephemeral_cert(cert_dir: pathlib.Path) -> tuple[pathlib.Path, pathlib.Path, str]:
    """Generate a throwaway ECDSA P-256 certificate for 127.0.0.1/localhost and return SPKI pin."""
    key = ec.generate_private_key(ec.SECP256R1())
    now = datetime.datetime.now(datetime.timezone.utc)
    subject = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "localhost")])
    cert = (
        x509.CertificateBuilder()
        .subject_name(subject)
        .issuer_name(subject)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - datetime.timedelta(minutes=5))
        .not_valid_after(now + datetime.timedelta(days=1))
        .add_extension(
            x509.SubjectAlternativeName(
                [
                    x509.DNSName("localhost"),
                    x509.IPAddress(__import__("ipaddress").IPv4Address("127.0.0.1")),
                ]
            ),
            critical=False,
        )
        .add_extension(x509.BasicConstraints(ca=False, path_length=None), critical=True)
        .add_extension(x509.ExtendedKeyUsage([ExtendedKeyUsageOID.SERVER_AUTH]), critical=False)
        .sign(key, hashes.SHA256())
    )
    cert_path = cert_dir / "ephemeral-portal.crt"
    key_path = cert_dir / "ephemeral-portal.key"
    cert_path.write_bytes(cert.public_bytes(serialization.Encoding.PEM))
    key_path.write_bytes(
        key.private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.PKCS8,
            serialization.NoEncryption(),
        )
    )
    spki_der = key.public_key().public_bytes(
        serialization.Encoding.DER,
        serialization.PublicFormat.SubjectPublicKeyInfo,
    )
    spki_b64 = base64.b64encode(hashlib.sha256(spki_der).digest()).decode("ascii")
    return cert_path, key_path, spki_b64


class FixtureData:
    """Produces schema-valid disposable payloads for the single-origin HTTPS/WSS server."""

    def __init__(self) -> None:
        self.reset_telemetry()

    def reset_telemetry(self) -> None:
        self.pkce_exchanges: list[str] = []
        self.release_manifest_hits: int = 0
        self.release_manifest_detail_hits: int = 0
        self.node_cert_hits: int = 0
        self.storage_location_hits: int = 0
        self.terminal_ticket_posts: int = 0
        self.wss_handshakes: list[dict[str, Any]] = []
        self.issued_tickets: dict[str, str] = {}
        self.auth_codes: dict[str, dict[str, str]] = {}

    def node_certificates(self) -> dict[str, Any]:
        now_utc = datetime.datetime.now(datetime.timezone.utc).replace(microsecond=0)
        earliest = now_utc + datetime.timedelta(days=30)
        renewal_starts = earliest - datetime.timedelta(days=2)
        return {
            "source": "execution-kernel",
            "scope": "project-node-certificates",
            "projectId": PROJECT_ID,
            "observedAt": _iso_utc(now_utc),
            "complete": True,
            "items": [
                {"nodeId": NODE_WIN_ID, "channelEnabled": True, "certificateNotAfter": _iso_utc(earliest)},
                {"nodeId": NODE_LIN_ID, "channelEnabled": True, "certificateNotAfter": _iso_utc(earliest)},
                {"nodeId": NODE_DRAIN_ID, "channelEnabled": True, "certificateNotAfter": _iso_utc(earliest)},
            ],
            "trust": {
                "state": "ok",
                "earliestCertificateNotAfter": _iso_utc(earliest),
                "renewalWindowStartsAt": _iso_utc(renewal_starts),
                "secondsUntilEarliestExpiry": int((earliest - now_utc).total_seconds()),
            },
        }

    def projects(self) -> dict[str, Any]:
        enrolled = _iso_utc(datetime.datetime.now(datetime.timezone.utc) - datetime.timedelta(days=2))
        return {
            "projects": [
                {
                    "projectId": PROJECT_ID,
                    "code": "vfgm06-matrix",
                    "displayName": "VF-GM-06 HTTPS Browser Matrix",
                    "status": "active",
                    "memberCount": 2,
                    "createdAt": enrolled,
                    "kernelLinked": True,
                    "kernelEnabled": True,
                    "kernelNote": "Disposable fixture project for VF-GM-06 pre-landing verification.",
                    "roleCode": "owner",
                    "canRequest": True,
                    "canApprove": True,
                }
            ],
            "count": 1,
        }

    def nodes(self) -> dict[str, Any]:
        now_utc = datetime.datetime.now(datetime.timezone.utc)
        hb = _iso_utc(now_utc - datetime.timedelta(seconds=3))
        enrolled = _iso_utc(now_utc - datetime.timedelta(days=2))
        return {
            "items": [
                {
                    "nodeId": NODE_WIN_ID,
                    "hostname": "Node-01-WinMain",
                    "osType": "windows",
                    "osVersion": "Windows 11 Pro",
                    "agentVersion": "0.1.0",
                    "status": "active",
                    "enrolledAt": enrolled,
                    "lastHeartbeatAt": hb,
                    "heartbeatSequence": 42,
                    "labels": {"pool": "win-main"},
                },
                {
                    "nodeId": NODE_LIN_ID,
                    "hostname": "Node-02-LinuxGPU",
                    "osType": "linux",
                    "osVersion": "Ubuntu 24.04",
                    "agentVersion": "0.1.0",
                    "status": "active",
                    "enrolledAt": enrolled,
                    "lastHeartbeatAt": hb,
                    "heartbeatSequence": 41,
                    "labels": {"pool": "linux-gpu"},
                },
                {
                    "nodeId": NODE_DRAIN_ID,
                    "hostname": "Node-03-Draining",
                    "osType": "linux",
                    "osVersion": "Ubuntu 24.04",
                    "agentVersion": "0.1.0",
                    "status": "draining",
                    "enrolledAt": enrolled,
                    "lastHeartbeatAt": hb,
                    "heartbeatSequence": 40,
                    "labels": {"pool": "drain"},
                },
            ],
            "nextCursor": None,
        }

    def workspaces(self) -> dict[str, Any]:
        enrolled = _iso_utc(datetime.datetime.now(datetime.timezone.utc) - datetime.timedelta(days=2))
        return {
            "projectId": PROJECT_ID,
            "workspaces": [
                {
                    "workspaceId": WORKSPACE_WIN_ID,
                    "projectId": PROJECT_ID,
                    "name": "cxr-win-workspace",
                    "status": "ready",
                    "nodeId": NODE_WIN_ID,
                    "toolName": "powershell",
                    "createdAt": enrolled,
                    "allowedNext": ["suspended", "deleting"],
                },
                {
                    "workspaceId": WORKSPACE_LIN_ID,
                    "projectId": PROJECT_ID,
                    "name": "gpu-bash-workspace",
                    "status": "ready",
                    "nodeId": NODE_LIN_ID,
                    "toolName": "bash",
                    "createdAt": enrolled,
                    "allowedNext": ["suspended", "deleting"],
                },
            ],
            "count": 2,
        }

    def storage_locations(self) -> dict[str, Any]:
        obs = _iso_utc(datetime.datetime.now(datetime.timezone.utc).replace(microsecond=0))
        return {
            "items": [
                {
                    "locationId": LOC_ID_DS,
                    "projectId": PROJECT_ID,
                    "contributionId": CONTRIB_ID_01,
                    "uri": "inv://datasets/chest-xray-qa@1.0.0/splits/train.parquet",
                    "kind": "dataset",
                    "relativePath": "splits/train.parquet",
                    "byteSize": 4096,
                    "checksumSha256": "a" * 64,
                    "ready": True,
                    "verifiedAt": obs,
                    "retentionPinnedUntil": None,
                },
                {
                    "locationId": LOC_ID_MODEL,
                    "projectId": PROJECT_ID,
                    "contributionId": CONTRIB_ID_01,
                    "uri": "inv://models/pacs-cxr@1.0.0/pacs-cxr/shards/weights.safetensors",
                    "kind": "model",
                    "relativePath": "pacs-cxr/shards/weights.safetensors",
                    "byteSize": 1048576,
                    "checksumSha256": "b" * 64,
                    "ready": True,
                    "verifiedAt": obs,
                    "retentionPinnedUntil": None,
                },
            ],
            "nextCursor": None,
        }

    def release_manifest(self) -> dict[str, Any]:
        created = _iso_utc(datetime.datetime.now(datetime.timezone.utc) - datetime.timedelta(hours=1))
        return {
            "releaseId": RELEASE_ID,
            "version": "1.0.0-rc.2-prelanding",
            "componentCount": 2,
            "manifestSha256": "c" * 64,
            "components": [
                {"name": "saintvision-portal-web", "kind": "container-image", "digest": "sha256:" + ("d" * 64)},
                {"name": "saintvision-control-plane", "kind": "container-image", "digest": "sha256:" + ("e" * 64)},
            ],
            "createdAt": created,
            "operatorSignOff": False,
            "operatorSignOffBlockedBy": "release-acceptance-prerequisites-unavailable",
            "requiredDistinctOperatorCount": 2,
            "confirmedOperatorCount": 0,
            "matchingAcceptedUserCount": 0,
            "acceptanceCount": 0,
        }

    def release_manifest_detail(self) -> dict[str, Any]:
        return {
            "release": self.release_manifest(),
            "acceptances": [],
        }


def _ws_encode_frame(opcode: int, payload: bytes) -> bytes:
    header = bytearray([0x80 | (opcode & 0x0F)])
    n = len(payload)
    if n < 126:
        header.append(n)
    elif n < 65536:
        header.append(126)
        header.extend(struct.pack("!H", n))
    else:
        header.append(127)
        header.extend(struct.pack("!Q", n))
    return bytes(header) + payload


async def _ws_read_frame(reader: asyncio.StreamReader) -> tuple[int, bytes] | None:
    try:
        hdr = await reader.readexactly(2)
    except (asyncio.IncompleteReadError, ConnectionError):
        return None
    opcode = hdr[0] & 0x0F
    masked = (hdr[1] & 0x80) != 0
    length = hdr[1] & 0x7F
    if length == 126:
        length = struct.unpack("!H", await reader.readexactly(2))[0]
    elif length == 127:
        length = struct.unpack("!Q", await reader.readexactly(8))[0]
    mask_key = await reader.readexactly(4) if masked else b""
    data = await reader.readexactly(length)
    if masked:
        data = bytes(b ^ mask_key[i % 4] for i, b in enumerate(data))
    return opcode, data


class SingleOriginHttpsWssServer:
    """Asyncio single-origin TLS 1.2/1.3 HTTPS + WSS server + HTTP 301 redirector."""

    def __init__(self, dist_dir: pathlib.Path, cert_path: pathlib.Path, key_path: pathlib.Path) -> None:
        self.dist_dir = dist_dir
        self.cert_path = cert_path
        self.key_path = key_path
        self.fixtures = FixtureData()
        self.header_profile = "web_container_baseline"  # or "strict_portal_csp"
        self.https_port = 0
        self.http_port = 0
        self._loop: asyncio.AbstractEventLoop | None = None
        self._thread: threading.Thread | None = None
        self._ready = threading.Event()
        self._stop_event: asyncio.Event | None = None

    @property
    def origin(self) -> str:
        return f"https://127.0.0.1:{self.https_port}"

    @property
    def http_origin(self) -> str:
        return f"http://127.0.0.1:{self.http_port}"

    def _security_headers(self) -> list[tuple[str, str]]:
        headers = [
            ("Strict-Transport-Security", "max-age=31536000; includeSubDomains"),
            ("X-Content-Type-Options", "nosniff"),
            ("X-Frame-Options", "DENY"),
        ]
        if self.header_profile == "strict_portal_csp":
            headers.extend(
                [
                    ("Content-Security-Policy", STRICT_PORTAL_CSP),
                    ("X-XSS-Protection", "0"),
                    ("Referrer-Policy", "strict-origin-when-cross-origin"),
                    ("Permissions-Policy", "geolocation=(), camera=(), microphone=()"),
                ]
            )
        else:
            headers.append(("Referrer-Policy", "no-referrer"))
        return headers

    def _build_response(
        self,
        status: int,
        reason: str,
        body: bytes,
        content_type: str = "application/octet-stream",
        extra_headers: list[tuple[str, str]] | None = None,
        include_security: bool = True,
    ) -> bytes:
        hdrs: list[tuple[str, str]] = [
            ("Content-Type", content_type),
            ("Content-Length", str(len(body))),
            ("Connection", "close"),
        ]
        if include_security:
            hdrs.extend(self._security_headers())
        if extra_headers:
            hdrs.extend(extra_headers)
        lines = [f"HTTP/1.1 {status} {reason}"] + [f"{k}: {v}" for k, v in hdrs]
        return ("\r\n".join(lines) + "\r\n\r\n").encode("latin-1") + body

    async def _handle_http_redirect(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        try:
            raw = await asyncio.wait_for(reader.readuntil(b"\r\n\r\n"), timeout=5.0)
            req_line = raw.split(b"\r\n", 1)[0].decode("latin-1")
            parts = req_line.split(" ")
            target = parts[1] if len(parts) >= 2 else "/"
            if target == "/healthz":
                resp = self._build_response(200, "OK", b"OK", "text/plain", include_security=False)
            else:
                resp = self._build_response(
                    301,
                    "Moved Permanently",
                    b"",
                    "text/plain",
                    extra_headers=[("Location", f"{self.origin}{target}")],
                    include_security=False,
                )
            writer.write(resp)
            await writer.drain()
        except Exception:
            pass
        finally:
            writer.close()
            try:
                await writer.wait_closed()
            except Exception:
                pass

    async def _handle_wss(
        self,
        path: str,
        headers: dict[str, str],
        reader: asyncio.StreamReader,
        writer: asyncio.StreamWriter,
    ) -> None:
        ws_key = headers.get("sec-websocket-key", "")
        protocols = [p.strip() for p in headers.get("sec-websocket-protocol", "").split(",") if p.strip()]
        accept = base64.b64encode(
            hashlib.sha1((ws_key + "258EAFA5-E914-47DA-95CA-C5AB0DC85B11").encode("ascii")).digest()
        ).decode("ascii")
        negotiated = "inv-terminal-v1" if "inv-terminal-v1" in protocols else (protocols[0] if protocols else "")
        resp_lines = [
            "HTTP/1.1 101 Switching Protocols",
            "Upgrade: websocket",
            "Connection: Upgrade",
            f"Sec-WebSocket-Accept: {accept}",
        ]
        if negotiated:
            resp_lines.append(f"Sec-WebSocket-Protocol: {negotiated}")
        writer.write(("\r\n".join(resp_lines) + "\r\n\r\n").encode("latin-1"))
        await writer.drain()

        sess_id = path.rstrip("/").split("/")[-1]
        seq = 0
        record: dict[str, Any] = {
            "path": path,
            "subprotocol": negotiated,
            "sessionId": sess_id,
            "ticketVerified": False,
            "echoedInput": False,
        }
        self.fixtures.wss_handshakes.append(record)

        while True:
            frame = await _ws_read_frame(reader)
            if frame is None:
                break
            opcode, data = frame
            if opcode == 0x8:  # Close
                writer.write(_ws_encode_frame(0x8, b""))
                await writer.drain()
                break
            if opcode == 0x9:  # Ping
                writer.write(_ws_encode_frame(0xA, data))
                await writer.drain()
                continue
            if opcode == 0x1:  # Text
                try:
                    msg = json.loads(data.decode("utf-8"))
                except Exception:
                    continue
                if isinstance(msg, dict) and "ticket" in msg:
                    expected = self.fixtures.issued_tickets.get(sess_id)
                    if expected and msg.get("ticket") == expected:
                        record["ticketVerified"] = True
                        out = {
                            "sessionId": sess_id,
                            "sequence": seq,
                            "cursor": 0,
                            "text": "TLS wss:// inv-terminal-v1 connected\r\n",
                            "outputMode": "redacted-complete-lines",
                        }
                        seq += 1
                        writer.write(_ws_encode_frame(0x1, json.dumps(out).encode("utf-8")))
                        await writer.drain()
                elif isinstance(msg, dict) and ("input" in msg or "data" in msg):
                    text_in = str(msg.get("input") or msg.get("data") or "")
                    record["echoedInput"] = True
                    out = {
                        "sessionId": sess_id,
                        "sequence": seq,
                        "cursor": len(text_in),
                        "text": f"echo: {text_in}\r\n",
                        "outputMode": "redacted-complete-lines",
                    }
                    seq += 1
                    writer.write(_ws_encode_frame(0x1, json.dumps(out).encode("utf-8")))
                    await writer.drain()

    async def _handle_https(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        try:
            raw_head = await asyncio.wait_for(reader.readuntil(b"\r\n\r\n"), timeout=10.0)
            lines = raw_head.decode("latin-1").split("\r\n")
            req_parts = lines[0].split(" ")
            if len(req_parts) < 2:
                return
            method, target = req_parts[0].upper(), req_parts[1]
            headers: dict[str, str] = {}
            for line in lines[1:]:
                if ":" in line:
                    k, v = line.split(":", 1)
                    headers[k.strip().lower()] = v.strip()

            parsed = urllib.parse.urlsplit(target)
            path = parsed.path

            # WebSocket Upgrade on same TLS origin
            if headers.get("upgrade", "").lower() == "websocket":
                await self._handle_wss(path, headers, reader, writer)
                return

            content_len = int(headers.get("content-length", "0") or "0")
            body = await reader.readexactly(content_len) if content_len > 0 else b""
            resp = self._dispatch_http(method, path, parsed.query, headers, body)
            writer.write(resp)
            await writer.drain()
        except Exception:
            pass
        finally:
            writer.close()
            try:
                await writer.wait_closed()
            except Exception:
                pass

    def _dispatch_http(
        self,
        method: str,
        path: str,
        query: str,
        headers: dict[str, str],
        body: bytes,
    ) -> bytes:
        # 1. Health & runtime auth config
        if path == "/healthz":
            return self._build_response(200, "OK", b"OK", "text/plain")

        if path == "/auth-config.js":
            cfg = {
                "idpAuthorizeUrl": f"{self.origin}/idp/authorize",
                "idpTokenUrl": f"{self.origin}/idp/token",
                "clientId": "synthetic-web",
                "scope": "inv.api",
                "redirectUri": f"{self.origin}/callback",
            }
            js = f"window.__SAINTVISION_CONFIG__ = {json.dumps(cfg)};\n".encode("utf-8")
            return self._build_response(
                200,
                "OK",
                js,
                "application/javascript; charset=utf-8",
                extra_headers=[
                    ("Cache-Control", "no-cache, no-store, must-revalidate"),
                    ("Pragma", "no-cache"),
                    ("Expires", "0"),
                ],
            )

        # 2. Synthetic OIDC PKCE IdP on same HTTPS origin
        if path == "/idp/authorize" and method == "GET":
            params = urllib.parse.parse_qs(query)
            if (
                params.get("response_type") != ["code"]
                or params.get("code_challenge_method") != ["S256"]
                or not params.get("state")
                or not params.get("redirect_uri")
            ):
                return self._build_response(400, "Bad Request", b"invalid_request", "text/plain")
            code = secrets.token_urlsafe(24)
            self.fixtures.auth_codes[code] = {
                "code_challenge": params["code_challenge"][0],
                "redirect_uri": params["redirect_uri"][0],
                "client_id": params.get("client_id", [""])[0],
            }
            loc = f"{params['redirect_uri'][0]}?" + urllib.parse.urlencode(
                {"code": code, "state": params["state"][0]}
            )
            return self._build_response(
                302,
                "Found",
                b"",
                "text/plain",
                extra_headers=[("Location", loc), ("Cache-Control", "no-store")],
            )

        if path == "/idp/token" and method == "POST":
            params = urllib.parse.parse_qs(body.decode("utf-8"))
            code = params.get("code", [""])[0]
            verifier = params.get("code_verifier", [""])[0]
            orig = self.fixtures.auth_codes.pop(code, None)
            if not orig:
                return self._build_response(
                    400, "Bad Request", json.dumps({"error": "invalid_grant"}).encode(), "application/json",
                    extra_headers=[("Cache-Control", "no-store")],
                )
            digest = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode("ascii")).digest()).decode().rstrip("=")
            if digest != orig["code_challenge"]:
                return self._build_response(
                    400, "Bad Request", json.dumps({"error": "invalid_grant"}).encode(), "application/json",
                    extra_headers=[("Cache-Control", "no-store")],
                )
            self.fixtures.pkce_exchanges.append("valid_pkce_s256")
            payload = {"access_token": _make_jwt(), "token_type": "Bearer", "expires_in": 3600}
            return self._build_response(
                200,
                "OK",
                json.dumps(payload).encode("utf-8"),
                "application/json",
                extra_headers=[("Cache-Control", "no-store")],
            )

        # 3. Disposable Control-Plane /v1/* REST fixtures
        if path.startswith("/v1/"):
            no_store = [("Cache-Control", "no-store")]
            if path == "/v1/health":
                return self._build_response(200, "OK", json.dumps({"status": "ok"}).encode(), "application/json", no_store)
            if path == "/v1/session":
                sess = {
                    "subjectId": "oidc:" + ("a" * 64),
                    "tenantId": TENANT_ID,
                    "expiresAt": int(time.time()) + 3000,
                }
                return self._build_response(200, "OK", json.dumps(sess).encode(), "application/json", no_store)
            if path == "/v1/projects":
                return self._build_response(200, "OK", json.dumps(self.fixtures.projects()).encode(), "application/json", no_store)
            if path in (f"/v1/projects/{PROJECT_ID}/nodes", "/v1/nodes"):
                return self._build_response(200, "OK", json.dumps(self.fixtures.nodes()).encode(), "application/json", no_store)
            if path == f"/v1/projects/{PROJECT_ID}/node-certificates":
                self.fixtures.node_cert_hits += 1
                return self._build_response(200, "OK", json.dumps(self.fixtures.node_certificates()).encode(), "application/json", no_store)
            if path == f"/v1/projects/{PROJECT_ID}/workspaces":
                return self._build_response(200, "OK", json.dumps(self.fixtures.workspaces()).encode(), "application/json", no_store)
            if path == f"/v1/projects/{PROJECT_ID}/runs":
                return self._build_response(200, "OK", json.dumps({"items": [], "nextCursor": None}).encode(), "application/json", no_store)
            if path == f"/v1/projects/{PROJECT_ID}/storage/locations":
                self.fixtures.storage_location_hits += 1
                return self._build_response(200, "OK", json.dumps(self.fixtures.storage_locations()).encode(), "application/json", no_store)
            if path == "/v1/release-manifests":
                self.fixtures.release_manifest_hits += 1
                page = {"items": [self.fixtures.release_manifest()], "nextCursor": None}
                return self._build_response(200, "OK", json.dumps(page).encode(), "application/json", no_store)
            if path == f"/v1/release-manifests/{RELEASE_ID}":
                self.fixtures.release_manifest_detail_hits += 1
                return self._build_response(200, "OK", json.dumps(self.fixtures.release_manifest_detail()).encode(), "application/json", no_store)
            if path.startswith("/v1/workspaces/") and path.endswith("/terminal-tickets") and method == "POST":
                wsp_id = path.split("/")[3]
                self.fixtures.terminal_ticket_posts += 1
                self.fixtures.issued_tickets[SESSION_UUID] = TERMINAL_TICKET
                resp_obj = {
                    "ticket": TERMINAL_TICKET,
                    "expiresAt": _iso_utc(datetime.datetime.now(datetime.timezone.utc) + datetime.timedelta(seconds=30)),
                    "sessionId": SESSION_UUID,
                    "websocketPath": f"/v1/workspaces/{wsp_id}/terminals/{SESSION_UUID}",
                }
                return self._build_response(201, "Created", json.dumps(resp_obj).encode(), "application/json", no_store)
            if path == "/v1/fixture/error-404":
                return self._build_response(
                    404, "Not Found", json.dumps(_problem(404, "FIXTURE-404", "Not Found", "Fixture 404 preserved")).encode(),
                    "application/problem+json", no_store,
                )
            if path == "/v1/fixture/error-503":
                return self._build_response(
                    503, "Service Unavailable", json.dumps(_problem(503, "not_ready", "Service Unavailable", "Fixture 503 preserved", True)).encode(),
                    "application/problem+json", no_store,
                )
            return self._build_response(200, "OK", json.dumps({"items": [], "nextCursor": None}).encode(), "application/json", no_store)

        # 4. Static SPA assets & routes with Nginx parity
        if path == "/favicon.ico":
            return self._build_response(204, "No Content", b"", "image/x-icon")

        if path.startswith("/assets/"):
            rel = path.lstrip("/")
            fp = (self.dist_dir / rel).resolve()
            if fp.is_file() and str(fp).startswith(str(self.dist_dir.resolve())):
                ctype = mimetypes.guess_type(str(fp))[0] or "application/octet-stream"
                return self._build_response(
                    200, "OK", fp.read_bytes(), ctype,
                    extra_headers=[("Cache-Control", "public, immutable")],
                )
            return self._build_response(404, "Not Found", b"Asset not found", "text/plain")

        ext = pathlib.Path(path).suffix.lower()
        if ext in STATIC_404_EXTS:
            fp = (self.dist_dir / path.lstrip("/")).resolve()
            if fp.is_file() and str(fp).startswith(str(self.dist_dir.resolve())):
                ctype = mimetypes.guess_type(str(fp))[0] or "application/octet-stream"
                return self._build_response(200, "OK", fp.read_bytes(), ctype)
            return self._build_response(404, "Not Found", b"Static file not found", "text/plain")

        # SPA HTML entrypoint (/callback, /index.html, /studio, /)
        index_html = (self.dist_dir / "index.html").read_bytes()
        cache_val = "no-store" if path == "/callback" else "no-cache, no-store, must-revalidate"
        return self._build_response(
            200,
            "OK",
            index_html,
            "text/html; charset=utf-8",
            extra_headers=[("Cache-Control", cache_val)],
        )

    def start(self) -> None:
        def _runner() -> None:
            loop = asyncio.SelectorEventLoop() if sys.platform == "win32" else asyncio.new_event_loop()
            asyncio.set_event_loop(loop)
            self._loop = loop
            self._stop_event = asyncio.Event()
            try:
                loop.run_until_complete(self._serve_forever())
            finally:
                pending = asyncio.all_tasks(loop)
                for t in pending:
                    t.cancel()
                if pending:
                    loop.run_until_complete(asyncio.gather(*pending, return_exceptions=True))
                loop.close()

        self._thread = threading.Thread(target=_runner, daemon=True)
        self._thread.start()
        if not self._ready.wait(timeout=10.0):
            raise RuntimeError("SingleOriginHttpsWssServer failed to start")

    async def _serve_forever(self) -> None:
        ssl_ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        ssl_ctx.minimum_version = ssl.TLSVersion.TLSv1_2
        ssl_ctx.load_cert_chain(certfile=str(self.cert_path), keyfile=str(self.key_path))

        https_srv = await asyncio.start_server(self._handle_https, "127.0.0.1", 0, ssl=ssl_ctx)
        http_srv = await asyncio.start_server(self._handle_http_redirect, "127.0.0.1", 0)
        self.https_port = https_srv.sockets[0].getsockname()[1]
        self.http_port = http_srv.sockets[0].getsockname()[1]
        self._ready.set()
        assert self._stop_event is not None
        await self._stop_event.wait()
        https_srv.close()
        http_srv.close()
        await https_srv.wait_closed()
        await http_srv.wait_closed()

    def stop(self) -> None:
        if self._loop and self._stop_event:
            self._loop.call_soon_threadsafe(self._stop_event.set)
        if self._thread:
            self._thread.join(timeout=5.0)


def _check_transport_layer(srv: SingleOriginHttpsWssServer, cert_path: pathlib.Path) -> dict[str, Any]:
    """Direct TLS/HTTP transport verification (no browser needed)."""
    results: dict[str, Any] = {}

    # 1. HTTP /healthz 200 OK & HTTP -> HTTPS 301 redirect
    class _NoRedirect(urllib.request.HTTPRedirectHandler):
        def redirect_request(self, req, fp, code, msg, headers, newurl):
            return None

    opener = urllib.request.build_opener(_NoRedirect)
    with opener.open(f"{srv.http_origin}/healthz", timeout=5) as r:
        results["httpHealthz"] = {"status": r.status, "body": r.read().decode("utf-8").strip()}
    try:
        opener.open(f"{srv.http_origin}/studio", timeout=5)
        results["httpToHttpsRedirect"] = {"status": 200, "pass": False}
    except urllib.error.HTTPError as e:
        loc = e.headers.get("Location", "")
        results["httpToHttpsRedirect"] = {
            "status": e.code,
            "location": loc,
            "pass": e.code == 301 and loc == f"{srv.origin}/studio",
        }

    # 2. TLS 1.2/1.3 negotiation with pinned cert & fail-closed rejection with default CA
    trusted_ctx = ssl.create_default_context(cafile=str(cert_path))
    with socket.create_connection(("127.0.0.1", srv.https_port), timeout=5) as raw_sock:
        with trusted_ctx.wrap_socket(raw_sock, server_hostname="localhost") as tls_sock:
            results["tlsNegotiation"] = {
                "version": tls_sock.version(),
                "cipher": tls_sock.cipher()[0] if tls_sock.cipher() else None,
                "pass": tls_sock.version() in ("TLSv1.2", "TLSv1.3"),
            }

    default_ctx = ssl.create_default_context()
    unknown_ca_rejected = False
    unknown_ca_error = None
    try:
        with socket.create_connection(("127.0.0.1", srv.https_port), timeout=5) as raw_sock:
            with default_ctx.wrap_socket(raw_sock, server_hostname="localhost"):
                pass
    except ssl.SSLCertVerificationError as exc:
        unknown_ca_rejected = True
        unknown_ca_error = str(exc)
    results["unknownCaFailClosed"] = {"rejected": unknown_ca_rejected, "error": unknown_ca_error}

    # 3. Header & cache-control parity checks
    srv.header_profile = "strict_portal_csp"
    https_opener = urllib.request.build_opener(urllib.request.HTTPSHandler(context=trusted_ctx))
    asset_files = list((srv.dist_dir / "assets").glob("index-*.js"))
    asset_name = asset_files[0].name if asset_files else "missing.js"

    def _probe(path: str) -> dict[str, Any]:
        try:
            with https_opener.open(f"{srv.origin}{path}", timeout=5) as r:
                return {
                    "status": r.status,
                    "cacheControl": r.headers.get("Cache-Control"),
                    "hsts": r.headers.get("Strict-Transport-Security"),
                    "csp": r.headers.get("Content-Security-Policy"),
                    "xContentTypeOptions": r.headers.get("X-Content-Type-Options"),
                    "xFrameOptions": r.headers.get("X-Frame-Options"),
                }
        except urllib.error.HTTPError as e:
            body_txt = e.read().decode("utf-8", errors="ignore")
            return {
                "status": e.code,
                "cacheControl": e.headers.get("Cache-Control"),
                "hsts": e.headers.get("Strict-Transport-Security"),
                "csp": e.headers.get("Content-Security-Policy"),
                "bodySnippet": body_txt[:160],
            }

    results["headersParity"] = {
        "indexHtml": _probe("/index.html"),
        "authConfig": _probe("/auth-config.js"),
        "callback": _probe("/callback"),
        "hashedAsset": _probe(f"/assets/{asset_name}"),
        "missingStaticJs": _probe("/nonexistent-bundle.js"),
        "fixtureError404": _probe("/v1/fixture/error-404"),
        "fixtureError503": _probe("/v1/fixture/error-503"),
    }
    return results


def _contrast_js() -> str:
    return """() => {
      function parseRgb(s) {
        const m = (s || '').match(/rgba?\\((\\d+),\\s*(\\d+),\\s*(\\d+)/);
        return m ? [+m[1], +m[2], +m[3]] : null;
      }
      function lum([r, g, b]) {
        const f = v => { v /= 255; return v <= 0.03928 ? v / 12.92 : Math.pow((v + 0.055) / 1.055, 2.4); };
        return 0.2126 * f(r) + 0.7152 * f(g) + 0.0722 * f(b);
      }
      function ratio(c1, c2) {
        const l1 = lum(c1), l2 = lum(c2);
        return (Math.max(l1, l2) + 0.05) / (Math.min(l1, l2) + 0.05);
      }
      const root = document.documentElement;
      const bg = parseRgb(getComputedStyle(document.body).backgroundColor) || [15, 23, 42];
      const fg = parseRgb(getComputedStyle(document.body).color) || [248, 250, 252];
      return {
        theme: root.getAttribute('data-theme') || 'dark',
        bodyContrast: Number(ratio(fg, bg).toFixed(2)),
        docScrollWidth: document.documentElement.scrollWidth,
        innerWidth: window.innerWidth,
      };
    }"""


def _discover_browsers() -> dict[str, dict[str, Any]]:
    """Probe installed local browser binaries without downloading anything."""
    pw_root = pathlib.Path(os.environ.get("LOCALAPPDATA", "")) / "ms-playwright"
    pw_chromium = next(pw_root.glob("chromium-*/chrome-win64/chrome.exe"), None) if pw_root.is_dir() else None
    pw_firefox = next(pw_root.glob("firefox-*/firefox/firefox.exe"), None) if pw_root.is_dir() else None
    pw_webkit = next(pw_root.glob("webkit-*/Playwright.exe"), None) if pw_root.is_dir() else None

    candidates = {
        "chrome": {
            "label": "Google Chrome (Blink)",
            "engine": "blink",
            "driver": "playwright-chromium",
            "path": pathlib.Path(r"C:\Program Files\Google\Chrome\Application\chrome.exe"),
        },
        "edge": {
            "label": "Microsoft Edge (Blink)",
            "engine": "blink",
            "driver": "playwright-chromium",
            "path": pathlib.Path(r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe"),
        },
        "chromium": {
            "label": "Playwright Chromium (Blink)",
            "engine": "blink",
            "driver": "playwright-chromium",
            "path": pw_chromium,
        },
        "firefox": {
            "label": "Mozilla Firefox (Gecko)",
            "engine": "gecko",
            "driver": "webdriver-bidi",
            "path": pathlib.Path(r"C:\Program Files\Mozilla Firefox\firefox.exe"),
            "playwrightPatchedBinaryInstalled": bool(pw_firefox and pw_firefox.is_file()),
        },
        "webkit": {
            "label": "WebKit / Safari",
            "engine": "webkit",
            "driver": "unavailable",
            "path": pw_webkit,
        },
    }
    discovered: dict[str, dict[str, Any]] = {}
    for key, info in candidates.items():
        p = info["path"]
        exists = bool(p and p.is_file())
        discovered[key] = {
            **{k: v for k, v in info.items() if k != "path"},
            "executablePath": str(p) if exists else None,
            "installed": exists,
        }
    return discovered


def _run_chromium_browser(
    browser_key: str,
    exe_path: str,
    srv: SingleOriginHttpsWssServer,
    spki_b64: str,
    run_strict_csp_probe: bool,
) -> dict[str, Any]:
    """Run strict CSP probe + full authenticated HTTPS/WSS journey in a Chromium-family browser."""
    report: dict[str, Any] = {
        "browser": browser_key,
        "executablePath": exe_path,
        "tlsPinMode": "spki-pin-only (--ignore-certificate-errors-spki-list)",
    }

    with sync_playwright() as p:
        browser = p.chromium.launch(
            headless=True,
            executable_path=exe_path,
            args=[
                f"--ignore-certificate-errors-spki-list={spki_b64}",
                "--disable-gpu",
            ],
        )
        try:
            report["version"] = browser.version

            # --- Phase 1: Strict Production CSP Probe (deploy/intranet/portal/security-headers.conf) ---
            if run_strict_csp_probe:
                srv.header_profile = "strict_portal_csp"
                ctx_csp = browser.new_context(viewport={"width": 1280, "height": 800})
                page_csp = ctx_csp.new_page()
                csp_page_errors: list[str] = []
                csp_console_errors: list[str] = []
                page_csp.on("pageerror", lambda err: csp_page_errors.append(str(err)[:300]))
                page_csp.on("console", lambda m: csp_console_errors.append(m.text[:260]) if m.type == "error" else None)
                page_csp.add_init_script(
                    """
                    window.__cspViolations = [];
                    document.addEventListener('securitypolicyviolation', (e) => {
                      window.__cspViolations.push({
                        violatedDirective: e.violatedDirective,
                        effectiveDirective: e.effectiveDirective,
                        blockedURI: e.blockedURI,
                        sourceFile: e.sourceFile,
                        lineNumber: e.lineNumber,
                        columnNumber: e.columnNumber,
                      });
                    });
                    """
                )
                page_csp.goto(f"{srv.origin}/studio", wait_until="networkidle", timeout=15000)
                page_csp.wait_for_timeout(500)
                csp_violations = page_csp.evaluate("() => window.__cspViolations || []")
                root_html_len = page_csp.evaluate("() => (document.getElementById('root')?.innerHTML || '').length")
                login_heading_visible = page_csp.get_by_role("heading", name="SaintVision 로그인").is_visible()
                report["strictPortalCspProbe"] = {
                    "profile": "deploy/intranet/portal/security-headers.conf",
                    "loginRendered": login_heading_visible,
                    "rootHtmlLength": root_html_len,
                    "whiteScreened": root_html_len == 0 and not login_heading_visible,
                    "pageErrors": csp_page_errors,
                    "consoleErrors": csp_console_errors[:10],
                    "cspViolationCount": len(csp_violations),
                    "cspViolationsSample": csp_violations[:10],
                }
                ctx_csp.close()

            # --- Phase 2: Full Authenticated Product-Entry Journey (apps/web/security-headers.conf parity) ---
            srv.header_profile = "web_container_baseline"
            srv.fixtures.reset_telemetry()
            ctx = browser.new_context(viewport={"width": 1440, "height": 900})
            page = ctx.new_page()
            page_errors: list[str] = []
            console_errors: list[str] = []
            page.on("pageerror", lambda err: page_errors.append(str(err)))
            page.on("console", lambda m: console_errors.append(m.text) if m.type == "error" else None)

            # 2.1 Login over real HTTPS with synthetic OIDC PKCE S256
            page.goto(f"{srv.origin}/studio", wait_until="networkidle", timeout=20000)
            page.get_by_role("heading", name="SaintVision 로그인").wait_for(state="visible", timeout=10000)
            page.get_by_role("button", name="조직 계정으로 로그인").click()
            page.locator('[data-testid="project-selector"]').wait_for(state="visible", timeout=15000)

            storage_after_login = page.evaluate(
                """async () => {
                  const cacheEntries = {};
                  if (typeof caches !== 'undefined') {
                    for (const k of await caches.keys()) {
                      const c = await caches.open(k);
                      cacheEntries[k] = (await c.keys()).map(r => new URL(r.url).pathname);
                    }
                  }
                  return {
                    localStorageLength: localStorage.length,
                    sessionStorageLength: sessionStorage.length,
                    cacheKeys: Object.keys(cacheEntries),
                    cacheEntries,
                  };
                }"""
            )

            # Select project if not auto-selected
            sel = page.locator('[data-testid="project-selector"]')
            if not sel.input_value():
                sel.select_option(PROJECT_ID)
            page.wait_for_timeout(400)

            # 2.2 S11 ReleaseCandidateView & Rollback UI
            page.locator('[data-testid="header-tab-release"]').click()
            page.locator('[data-testid="release-unexposed-notice"]').wait_for(state="visible", timeout=10000)
            active_before = page.locator('[data-testid="active-candidate-card"]').inner_text()
            rollback_btn = page.locator('button:has-text("이 버전으로 롤백 실행 (AC-11)")').first
            rollback_btn.wait_for(state="visible", timeout=10000)
            rollback_btn.click()
            page.locator('[data-testid="release-action-notice"]').wait_for(state="visible", timeout=10000)
            active_after = page.locator('[data-testid="active-candidate-card"]').inner_text()
            s11_result = {
                "unexposedNoticeVisible": True,
                "rollbackExecuted": active_before != active_after,
                "actionNotice": page.locator('[data-testid="release-action-notice"]').inner_text()[:140],
            }

            # 2.3 S12 IntranetDeploymentView & Server Release Manifest Observation
            page.locator('[data-testid="header-tab-deployment"]').click()
            page.locator('[data-testid="deployment-unexposed-notice"]').wait_for(state="visible", timeout=10000)
            page.wait_for_timeout(500)
            dep_text = page.locator("main").inner_text()
            s12_result = {
                "unexposedNoticeVisible": True,
                "releaseManifestApiHits": srv.fixtures.release_manifest_hits,
                "releaseManifestDetailApiHits": srv.fixtures.release_manifest_detail_hits,
                "serverReleaseIdRendered": RELEASE_ID in dep_text,
            }

            # 2.4 Switch to Web Desktop (PR #419-#424 combined)
            page.get_by_role("button", name="Web Desktop으로 전환").click()
            page.locator('[data-testid="desktop-shell-container"]').wait_for(state="visible", timeout=10000)
            page.locator('[data-testid="desktop-dock-tile-terminal"]').wait_for(state="visible", timeout=10000)

            # Desktop contrast (Dark + Light)
            dark_metrics = page.evaluate(_contrast_js())
            theme_btn = page.locator('button[aria-label*="테마"], button[aria-label*="라이트"], button[aria-label*="다크"]').first
            light_metrics = None
            if theme_btn.count() > 0:
                theme_btn.click()
                page.evaluate("() => Promise.all(document.getAnimations().map(a => a.finished.catch(() => {})))")
                page.wait_for_timeout(200)
                light_metrics = page.evaluate(_contrast_js())
                theme_btn.click()
                page.evaluate("() => Promise.all(document.getAnimations().map(a => a.finished.catch(() => {})))")
                page.wait_for_timeout(150)

            # VF-GM-02 My Computer / Resource Explorer (open by default on desktop shell)
            page.wait_for_timeout(400)
            my_computer_ok = srv.fixtures.node_cert_hits > 0

            # VF-GM-03 File Explorer (inv://)
            page.locator('[data-testid="desktop-taskbar"] button:has([data-testid="desktop-dock-tile-file-explorer"])').click()
            page.wait_for_timeout(600)
            file_explorer_ok = srv.fixtures.storage_location_hits > 0

            # VF-GM-04 Model Studio
            page.locator('[data-testid="desktop-taskbar"] button:has([data-testid="desktop-dock-tile-model-studio"])').click()
            page.wait_for_timeout(500)
            model_studio_visible = page.locator('[role="dialog"]:has-text("AI Model Studio")').first.is_visible()

            # VF-GM-05 Terminal / IDE over REAL TLS wss://
            page.locator('[data-testid="desktop-taskbar"] button:has([data-testid="desktop-dock-tile-terminal"])').click()
            page.locator('[data-testid="terminal-session-view-container"]').wait_for(state="visible", timeout=10000)
            cmd_input = page.locator('[data-testid="terminal-command-id-input"]')
            cmd_input.wait_for(state="visible", timeout=10000)
            cmd_input.fill(COMMAND_ID)
            page.wait_for_function(
                "() => (document.body.innerText || '').includes('TLS wss:// inv-terminal-v1 connected')",
                timeout=12000,
            )

            # Mobile 390x844 viewport fit check
            page.set_viewport_size({"width": 390, "height": 844})
            page.wait_for_function("() => window.innerWidth === 390", timeout=5000)
            page.evaluate("() => new Promise(r => requestAnimationFrame(() => requestAnimationFrame(r)))")
            page.wait_for_timeout(300)
            mobile_metrics = page.evaluate(_contrast_js())

            report["baselineHttpsMatrix"] = {
                "profile": "apps/web/security-headers.conf",
                "pkceExchanges": srv.fixtures.pkce_exchanges,
                "storageAfterLogin": storage_after_login,
                "s11ReleaseCandidate": s11_result,
                "s12IntranetDeployment": s12_result,
                "webDesktop": {
                    "darkMetrics": dark_metrics,
                    "lightMetrics": light_metrics,
                    "mobile390Metrics": mobile_metrics,
                    "mobileZeroOverflow": mobile_metrics["docScrollWidth"] <= 391,
                    "vfGm02NodeCertApiHits": srv.fixtures.node_cert_hits,
                    "vfGm02Observed": my_computer_ok,
                    "vfGm03StorageApiHits": srv.fixtures.storage_location_hits,
                    "vfGm03Observed": file_explorer_ok,
                    "vfGm04ModelStudioVisible": model_studio_visible,
                    "vfGm05TerminalTicketPosts": srv.fixtures.terminal_ticket_posts,
                    "vfGm05RealWssHandshakes": srv.fixtures.wss_handshakes,
                },
                "pageErrors": page_errors,
                "consoleErrors": console_errors,
                "passed": (
                    len(srv.fixtures.pkce_exchanges) >= 1
                    and storage_after_login["localStorageLength"] == 0
                    and storage_after_login["sessionStorageLength"] == 0
                    and s11_result["rollbackExecuted"]
                    and s12_result["serverReleaseIdRendered"]
                    and my_computer_ok
                    and file_explorer_ok
                    and any(h.get("ticketVerified") for h in srv.fixtures.wss_handshakes)
                    and mobile_metrics["docScrollWidth"] <= 391
                    and len(page_errors) == 0
                    and len(console_errors) == 0
                ),
            }
            ctx.close()
        finally:
            browser.close()
    return report


async def _run_firefox_bidi_async(
    exe_path: str,
    srv: SingleOriginHttpsWssServer,
    run_strict_csp_probe: bool,
) -> dict[str, Any]:
    """Drive real Mozilla Firefox (Gecko) via native W3C WebDriver BiDi (no geckodriver needed)."""
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()

    report: dict[str, Any] = {
        "browser": "firefox",
        "executablePath": exe_path,
        "driver": "native-w3c-webdriver-bidi",
        "tlsPinMode": "bidi-acceptInsecureCerts-ephemeral-loopback (Windows NSS certutil absent; unknown-CA rejection verified separately in transport check)",
    }

    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as profile_dir:
        proc = subprocess.Popen(
            [exe_path, "-headless", "-no-remote", "-profile", profile_dir, f"--remote-debugging-port={port}"],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )
        try:
            # Wait for Firefox BiDi / CDP HTTP endpoint
            ver_info: dict[str, Any] = {}
            for _ in range(40):
                await asyncio.sleep(0.25)
                try:
                    with urllib.request.urlopen(f"http://127.0.0.1:{port}/json/version", timeout=1) as r:
                        ver_info = json.loads(r.read().decode("utf-8"))
                        break
                except Exception:
                    continue
            if not ver_info:
                raise RuntimeError("Firefox WebDriver BiDi endpoint did not become ready")
            report["version"] = ver_info.get("Browser", "Firefox")
            report["userAgent"] = ver_info.get("User-Agent")

            async with websockets.connect(f"ws://127.0.0.1:{port}/session", max_size=4 * 1024 * 1024) as ws:
                msg_id = 0
                events: list[dict[str, Any]] = []

                async def cmd(method: str, params: dict[str, Any] | None = None) -> dict[str, Any]:
                    nonlocal msg_id
                    msg_id += 1
                    cid = msg_id
                    await ws.send(json.dumps({"id": cid, "method": method, "params": params or {}}))
                    while True:
                        raw = await asyncio.wait_for(ws.recv(), timeout=20.0)
                        obj = json.loads(raw)
                        if obj.get("id") == cid:
                            if obj.get("type") == "error":
                                raise RuntimeError(f"BiDi error on {method}: {obj}")
                            return obj.get("result", {})
                        events.append(obj)

                async def eval_js(ctx_id: str, expr: str) -> Any:
                    res = await cmd(
                        "script.evaluate",
                        {
                            "expression": expr,
                            "target": {"context": ctx_id},
                            "awaitPromise": True,
                            "resultOwnership": "none",
                        },
                    )
                    if res.get("type") == "exception":
                        raise RuntimeError(f"JS exception: {res.get('exceptionDetails')}")
                    return _bidi_unwrap(res.get("result"))

                async def wait_js(ctx_id: str, expr: str, timeout_s: float = 12.0) -> Any:
                    deadline = time.monotonic() + timeout_s
                    while time.monotonic() < deadline:
                        val = await eval_js(ctx_id, expr)
                        if val:
                            return val
                        await asyncio.sleep(0.25)
                    raise TimeoutError(f"Timed out waiting for JS predicate: {expr[:80]}")

                await cmd(
                    "session.new",
                    {"capabilities": {"alwaysMatch": {"acceptInsecureCerts": True}}},
                )
                await cmd("session.subscribe", {"events": ["log.entryAdded"]})
                tree = await cmd("browsingContext.getTree")
                ctx_id = tree["contexts"][0]["context"]
                await cmd("browsingContext.setViewport", {"context": ctx_id, "viewport": {"width": 1440, "height": 900}})

                # --- Phase 1: Strict Production CSP Probe in Firefox Gecko ---
                if run_strict_csp_probe:
                    srv.header_profile = "strict_portal_csp"
                    events.clear()
                    await cmd(
                        "script.addPreloadScript",
                        {
                            "functionDeclaration": """() => {
                              window.__cspViolations = [];
                              document.addEventListener('securitypolicyviolation', (e) => {
                                window.__cspViolations.push({
                                  violatedDirective: e.violatedDirective,
                                  effectiveDirective: e.effectiveDirective,
                                  blockedURI: e.blockedURI,
                                  sourceFile: e.sourceFile,
                                  lineNumber: e.lineNumber,
                                });
                              });
                            }"""
                        },
                    )
                    await cmd("browsingContext.navigate", {"context": ctx_id, "url": f"{srv.origin}/studio", "wait": "complete"})
                    await asyncio.sleep(0.6)
                    csp_res = await eval_js(
                        ctx_id,
                        """JSON.stringify({
                          rootHtmlLength: (document.getElementById('root')?.innerHTML || '').length,
                          loginRendered: (document.body?.innerText || '').includes('SaintVision 로그인'),
                          cspViolations: window.__cspViolations || [],
                        })""",
                    )
                    csp_parsed = json.loads(csp_res)
                    js_errors = [
                        e["params"].get("text", "")[:260]
                        for e in events
                        if e.get("method") == "log.entryAdded" and e.get("params", {}).get("level") == "error"
                    ]
                    report["strictPortalCspProbe"] = {
                        "profile": "deploy/intranet/portal/security-headers.conf",
                        "loginRendered": csp_parsed["loginRendered"],
                        "rootHtmlLength": csp_parsed["rootHtmlLength"],
                        "whiteScreened": csp_parsed["rootHtmlLength"] == 0 and not csp_parsed["loginRendered"],
                        "logErrors": js_errors[:10],
                        "cspViolationCount": len(csp_parsed["cspViolations"]),
                        "cspViolationsSample": csp_parsed["cspViolations"][:10],
                    }

                # --- Phase 2: Full Authenticated Journey in Firefox Gecko ---
                srv.header_profile = "web_container_baseline"
                srv.fixtures.reset_telemetry()
                events.clear()
                await cmd("browsingContext.navigate", {"context": ctx_id, "url": f"{srv.origin}/studio", "wait": "complete"})
                await wait_js(ctx_id, "(document.body?.innerText || '').includes('SaintVision 로그인')")
                await eval_js(
                    ctx_id,
                    """(() => {
                      const btn = Array.from(document.querySelectorAll('button')).find(b => b.textContent.includes('조직 계정으로 로그인'));
                      if (!btn) throw new Error('Login button not found');
                      btn.click();
                      return true;
                    })()""",
                )
                await wait_js(ctx_id, "Boolean(document.querySelector('[data-testid=\"project-selector\"]'))", timeout_s=15.0)
                storage_after_login = json.loads(
                    await eval_js(
                        ctx_id,
                        "JSON.stringify({localStorageLength: localStorage.length, sessionStorageLength: sessionStorage.length})",
                    )
                )

                # S11 ReleaseCandidateView & Rollback
                await eval_js(ctx_id, "document.querySelector('[data-testid=\"header-tab-release\"]')?.click(); true")
                await wait_js(ctx_id, "Boolean(document.querySelector('[data-testid=\"release-unexposed-notice\"]'))")
                active_before = await eval_js(ctx_id, "document.querySelector('[data-testid=\"active-candidate-card\"]')?.innerText || ''")
                await eval_js(
                    ctx_id,
                    """(() => {
                      const btn = Array.from(document.querySelectorAll('button')).find(b => b.textContent.includes('이 버전으로 롤백 실행 (AC-11)'));
                      if (btn) btn.click();
                      return Boolean(btn);
                    })()""",
                )
                await wait_js(ctx_id, "Boolean(document.querySelector('[data-testid=\"release-action-notice\"]'))")
                active_after = await eval_js(ctx_id, "document.querySelector('[data-testid=\"active-candidate-card\"]')?.innerText || ''")

                # S12 IntranetDeploymentView
                await eval_js(ctx_id, "document.querySelector('[data-testid=\"header-tab-deployment\"]')?.click(); true")
                await wait_js(ctx_id, "Boolean(document.querySelector('[data-testid=\"deployment-unexposed-notice\"]'))")
                await wait_js(ctx_id, f"(document.body?.innerText || '').includes({json.dumps(RELEASE_ID)})", timeout_s=10.0)

                # Switch to Web Desktop
                await eval_js(ctx_id, "document.querySelector('button[aria-label=\"Web Desktop으로 전환\"]')?.click(); true")
                await wait_js(ctx_id, "Boolean(document.querySelector('[data-testid=\"desktop-shell-container\"]'))")
                await wait_js(ctx_id, "Boolean(document.querySelector('[data-testid=\"desktop-dock-tile-terminal\"]'))")

                # Open File Explorer, Model Studio, Terminal/IDE (My Computer is open by default)
                await asyncio.sleep(0.4)
                await eval_js(ctx_id, "document.querySelector('[data-testid=\"desktop-dock-tile-file-explorer\"]')?.closest('button')?.click(); true")
                await asyncio.sleep(0.6)
                await eval_js(ctx_id, "document.querySelector('[data-testid=\"desktop-dock-tile-model-studio\"]')?.closest('button')?.click(); true")
                await asyncio.sleep(0.5)
                await eval_js(ctx_id, "document.querySelector('[data-testid=\"desktop-dock-tile-terminal\"]')?.closest('button')?.click(); true")
                await wait_js(ctx_id, "Boolean(document.querySelector('[data-testid=\"terminal-command-id-input\"]'))")
                await eval_js(
                    ctx_id,
                    f"""(() => {{
                      const el = document.querySelector('[data-testid="terminal-command-id-input"]');
                      const setter = Object.getOwnPropertyDescriptor(window.HTMLInputElement.prototype, 'value').set;
                      setter.call(el, {json.dumps(COMMAND_ID)});
                      el.dispatchEvent(new Event('input', {{ bubbles: true }}));
                      el.dispatchEvent(new Event('change', {{ bubbles: true }}));
                      return true;
                    }})()""",
                )
                await wait_js(ctx_id, "(document.body?.innerText || '').includes('TLS wss:// inv-terminal-v1 connected')", timeout_s=12.0)

                # Mobile 390x844 viewport fit
                await cmd("browsingContext.setViewport", {"context": ctx_id, "viewport": {"width": 390, "height": 844}})
                await asyncio.sleep(0.4)
                mobile_metrics = json.loads(
                    await eval_js(
                        ctx_id,
                        "JSON.stringify({docScrollWidth: document.documentElement.scrollWidth, innerWidth: window.innerWidth})",
                    )
                )

                runtime_errors = [
                    e["params"].get("text", "")
                    for e in events
                    if e.get("method") == "log.entryAdded" and e.get("params", {}).get("level") == "error"
                ]

                report["baselineHttpsMatrix"] = {
                    "profile": "apps/web/security-headers.conf",
                    "pkceExchanges": srv.fixtures.pkce_exchanges,
                    "storageAfterLogin": storage_after_login,
                    "s11ReleaseCandidate": {
                        "unexposedNoticeVisible": True,
                        "rollbackExecuted": active_before != active_after,
                    },
                    "s12IntranetDeployment": {
                        "unexposedNoticeVisible": True,
                        "releaseManifestApiHits": srv.fixtures.release_manifest_hits,
                        "releaseManifestDetailApiHits": srv.fixtures.release_manifest_detail_hits,
                        "serverReleaseIdRendered": True,
                    },
                    "webDesktop": {
                        "mobile390Metrics": mobile_metrics,
                        "mobileZeroOverflow": mobile_metrics["docScrollWidth"] <= 391,
                        "vfGm02NodeCertApiHits": srv.fixtures.node_cert_hits,
                        "vfGm03StorageApiHits": srv.fixtures.storage_location_hits,
                        "vfGm05TerminalTicketPosts": srv.fixtures.terminal_ticket_posts,
                        "vfGm05RealWssHandshakes": srv.fixtures.wss_handshakes,
                    },
                    "logErrors": runtime_errors,
                    "passed": (
                        len(srv.fixtures.pkce_exchanges) >= 1
                        and storage_after_login["localStorageLength"] == 0
                        and storage_after_login["sessionStorageLength"] == 0
                        and active_before != active_after
                        and srv.fixtures.release_manifest_hits >= 1
                        and srv.fixtures.node_cert_hits >= 1
                        and srv.fixtures.storage_location_hits >= 1
                        and any(h.get("ticketVerified") for h in srv.fixtures.wss_handshakes)
                        and mobile_metrics["docScrollWidth"] <= 391
                        and len(runtime_errors) == 0
                    ),
                }
        finally:
            proc.terminate()
            try:
                proc.wait(timeout=5)
            except Exception:
                proc.kill()
                proc.wait(timeout=3)
            await asyncio.sleep(0.3)
    return report


def _bidi_unwrap(val: Any) -> Any:
    if not isinstance(val, dict):
        return val
    t = val.get("type")
    if t in ("string", "number", "boolean"):
        return val.get("value")
    if t in ("null", "undefined"):
        return None
    return val


def main() -> int:
    parser = argparse.ArgumentParser(description="VF-GM-06 pre-landing multi-browser & local-HTTPS verifier")
    parser.add_argument("--dist-dir", type=pathlib.Path, default=DEFAULT_DIST_DIR, help="Built apps/web/dist directory")
    parser.add_argument("--output", type=pathlib.Path, default=None, help="Optional JSON receipt output path")
    parser.add_argument("--browsers", type=str, default="chrome,edge,chromium,firefox", help="Comma-separated browser keys")
    parser.add_argument("--skip-strict-csp-probe", action="store_true", help="Skip deploy/intranet/portal strict CSP probe")
    args = parser.parse_args()

    dist_dir = args.dist_dir.resolve()
    if not (dist_dir / "index.html").is_file():
        print(f"ERROR: built dist/index.html not found at {dist_dir}", file=sys.stderr)
        return 2

    discovered = _discover_browsers()
    requested = [b.strip().lower() for b in args.browsers.split(",") if b.strip()]

    with tempfile.TemporaryDirectory() as cert_tmp:
        cert_path, key_path, spki_b64 = _generate_ephemeral_cert(pathlib.Path(cert_tmp))
        srv = SingleOriginHttpsWssServer(dist_dir, cert_path, key_path)
        srv.start()
        try:
            transport = _check_transport_layer(srv, cert_path)
            browser_results: dict[str, Any] = {}

            for key in requested:
                info = discovered.get(key)
                if not info or not info.get("installed"):
                    browser_results[key] = {
                        "browser": key,
                        "status": "not_installed",
                        "reason": f"{key} binary not installed on host",
                    }
                    continue
                exe = info["executablePath"]
                if info["driver"] == "playwright-chromium":
                    browser_results[key] = _run_chromium_browser(
                        key, exe, srv, spki_b64, not args.skip_strict_csp_probe
                    )
                elif info["driver"] == "webdriver-bidi":
                    browser_results[key] = asyncio.run(
                        _run_firefox_bidi_async(exe, srv, not args.skip_strict_csp_probe)
                    )

            # Always record WebKit / Safari availability explicitly
            if "webkit" not in browser_results:
                browser_results["webkit"] = {
                    "browser": "webkit",
                    "status": "not_installed",
                    "reason": "WebKit/Safari unavailable on Windows host without Playwright WebKit binary or macOS",
                }

            all_baseline_passed = all(
                res.get("baselineHttpsMatrix", {}).get("passed", False)
                for k, res in browser_results.items()
                if k in requested and res.get("status") != "not_installed"
            )
            strict_csp_failures = [
                k
                for k, res in browser_results.items()
                if res.get("strictPortalCspProbe", {}).get("whiteScreened")
                or len(res.get("strictPortalCspProbe", {}).get("pageErrors", [])) > 0
                or len(res.get("strictPortalCspProbe", {}).get("logErrors", [])) > 0
                or res.get("strictPortalCspProbe", {}).get("cspViolationCount", 0) > 0
            ]

            receipt = {
                "schemaVersion": "vf-gm-06-prelanding-browser-matrix-v1",
                "generatedAtUtc": _iso_utc(datetime.datetime.now(datetime.timezone.utc)),
                "honestyBoundary": {
                    "mockContractOnly": True,
                    "disposableLoopbackTls": True,
                    "realUserOrHardwareAcceptance": False,
                    "vfGm06Accepted": False,
                },
                "distDir": str(dist_dir),
                "discoveredBrowsers": discovered,
                "transportLayer": transport,
                "browserMatrix": browser_results,
                "summary": {
                    "executedBrowsers": [
                        f"{k}:{res.get('version')}"
                        for k, res in browser_results.items()
                        if "version" in res
                    ],
                    "unexecutedEngines": [
                        k for k, res in browser_results.items() if res.get("status") == "not_installed"
                    ],
                    "baselineHttpsAllExecutedBrowsersPassed": all_baseline_passed,
                    "strictPortalCspBlockingBrowsers": strict_csp_failures,
                },
            }

            if args.output:
                args.output.parent.mkdir(parents=True, exist_ok=True)
                args.output.write_text(json.dumps(receipt, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")

            print(json.dumps(receipt["summary"], indent=2, ensure_ascii=False))
            return 0 if all_baseline_passed else 1
        finally:
            srv.stop()


if __name__ == "__main__":
    raise SystemExit(main())
