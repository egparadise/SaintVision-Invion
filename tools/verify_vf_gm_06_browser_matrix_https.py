#!/usr/bin/env python3
"""Reusable VF-GM-06 multi-browser & local-HTTPS verifier (strict deployment CSP + baseline).

Exercises a built frontend production bundle (`apps/web/dist`) over a disposable
single-origin TLS 1.2/1.3 HTTPS + WSS server and synthetic OIDC PKCE IdP with NO
Playwright route mocking of API or WebSocket traffic:

1. Direct TLS / HTTP transport checks:
   - HTTP -> HTTPS 301 redirect + plaintext /healthz 200 OK
   - TLS 1.2/1.3 handshake negotiation & unknown-CA fail-closed rejection
   - Cache-Control isolation (/index.html, /auth-config.js, /callback, /assets/*, 404 static miss)
   - Service worker & static icon/manifest 200 OK (/sw.js, /manifest.json, /favicon.svg)
   - RFC 9457 error preservation (/v1/fixture/error-404, /v1/fixture/error-503)
2. Full Authenticated Functional UI & Style Matrix under `deploy/intranet/portal/security-headers.conf`
   STRICT CSP (`script-src 'self'; style-src 'self'; ...`) across installed browser engines:
   - Google Chrome (Blink, SPKI-pinned)
   - Microsoft Edge (Blink, SPKI-pinned)
   - Playwright Chromium (Blink, SPKI-pinned)
   - Mozilla Firefox (Gecko, native W3C WebDriver BiDi)
   - Playwright WebKit (WebKit engine only — NOT macOS/iOS Safari app)
   Verifies:
   - Zero boot white-screen, zero `script-src` violations, measured `style-src` behavior and
     actual computed CSS layout/colors on Login, Portal, S11, S12, and Web Desktop floating windows
   - Real OIDC PKCE S256 login (/auth-config.js -> /idp/authorize -> /callback -> /idp/token)
   - Zero credential storage leakage (localStorage, sessionStorage) & clean Service Worker caching
     (zero 404s on /favicon.svg, /manifest.json, /sw.js; zero no-store/API/index.html caching)
   - S11 ReleaseCandidateView rollback & S12 IntranetDeploymentView live GET /v1/release-manifests(+detail)
   - Web Desktop (My Computer node certificates via precompiled standalone Ajv validator,
     File Explorer inv://, Model Studio, Terminal/IDE over real TLS `wss://` `inv-terminal-v1`,
     Dark/Light WCAG contrast, and Mobile 390x844 zero horizontal overflow).

Test certificate handling:
- Every run creates a throwaway ECDSA P-256 self-signed leaf certificate for `localhost`/`127.0.0.1`
  inside a temporary directory and deletes it on exit; it is NEVER installed into OS or browser trust stores.
- Unknown-CA fail-closed rejection is verified independently at the Python TLS transport layer
  (`transportLayer.unknownCaFailClosed.rejected == true`) using system default trust roots.
- Chromium/Chrome/Edge pin only the ephemeral leaf SPKI (`--ignore-certificate-errors-spki-list=<b64>`).
- Firefox sets WebDriver BiDi `acceptInsecureCerts=true` session-wide on a throwaway headless profile
  (not port-scoped; weaker than Chromium leaf SPKI pinning; Windows NSS `certutil` absent).
- Playwright WebKit has no SPKI-pin switch: every WebKit run first executes a default-TLS negative control
  context (without `ignore_https_errors`) proving WebKit rejects the ephemeral self-signed certificate, then
  uses context-scoped `ignore_https_errors=True` for the functional matrix (weaker than Chromium SPKI pinning;
  does NOT test OS/Safari trust stores or Safari-specific network/ITP/SW policy).

Honesty boundary:
- Uses disposable loopback TLS certificates and disposable contract fixture services.
- NEVER marks VF-GM-06 operationally accepted (`vfGm06Accepted: false`).
"""

from __future__ import annotations

import argparse
import asyncio
import base64
import collections
import datetime
import hashlib
import importlib.metadata
import json
import mimetypes
import os
import pathlib
import platform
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
PROJECT_ID = "prj_01J8Z9Y0X1W2V3U4T5S6R7Q8P9"
NODE_WIN_ID = "nod_01J8Z9Y0X1W2V3U4T5S6R7Q8P1"
NODE_LIN_ID = "nod_01J8Z9Y0X1W2V3U4T5S6R7Q8P2"
NODE_DRAIN_ID = "nod_01J8Z9Y0X1W2V3U4T5S6R7Q8P3"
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
        self.not_found_paths: list[str] = []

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
                    "kernelNote": "Disposable fixture project for VF-GM-06 verification.",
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
        self.header_profile = "strict_portal_csp"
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
        }
        self.fixtures.wss_handshakes.append(record)

        while True:
            frame = await _ws_read_frame(reader)
            if frame is None:
                break
            opcode, data = frame
            if opcode == 0x8:
                writer.write(_ws_encode_frame(0x8, b""))
                await writer.drain()
                break
            if opcode == 0x9:
                writer.write(_ws_encode_frame(0xA, data))
                await writer.drain()
                continue
            if opcode == 0x1:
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

            if headers.get("upgrade", "").lower() == "websocket":
                await self._handle_wss(path, headers, reader, writer)
                return

            content_len = int(headers.get("content-length", "0") or "0")
            body = await reader.readexactly(content_len) if content_len > 0 else b""
            resp = self._dispatch_http(method, path, parsed.query, body)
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

    def _dispatch_http(self, method: str, path: str, query: str, body: bytes) -> bytes:
        if path == "/healthz":
            return self._build_response(200, "OK", b"OK", "text/plain")

        if path == "/gateway-healthz" and method == "GET":
            return self._build_response(200, "OK", b'{"status":"ok"}', "application/json", [("Cache-Control", "no-store")])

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
                200, "OK", js, "application/javascript; charset=utf-8",
                extra_headers=[("Cache-Control", "no-cache, no-store, must-revalidate"), ("Pragma", "no-cache"), ("Expires", "0")],
            )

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
            loc = f"{params['redirect_uri'][0]}?" + urllib.parse.urlencode({"code": code, "state": params["state"][0]})
            return self._build_response(302, "Found", b"", "text/plain", extra_headers=[("Location", loc), ("Cache-Control", "no-store")])

        if path == "/idp/token" and method == "POST":
            params = urllib.parse.parse_qs(body.decode("utf-8"))
            code = params.get("code", [""])[0]
            verifier = params.get("code_verifier", [""])[0]
            orig = self.fixtures.auth_codes.pop(code, None)
            if not orig:
                return self._build_response(400, "Bad Request", json.dumps({"error": "invalid_grant"}).encode(), "application/json", [("Cache-Control", "no-store")])
            digest = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode("ascii")).digest()).decode().rstrip("=")
            if digest != orig["code_challenge"]:
                return self._build_response(400, "Bad Request", json.dumps({"error": "invalid_grant"}).encode(), "application/json", [("Cache-Control", "no-store")])
            self.fixtures.pkce_exchanges.append("valid_pkce_s256")
            payload = {"access_token": _make_jwt(), "token_type": "Bearer", "expires_in": 3600}
            return self._build_response(200, "OK", json.dumps(payload).encode("utf-8"), "application/json", [("Cache-Control", "no-store")])

        if path.startswith("/v1/"):
            no_store = [("Cache-Control", "no-store")]
            if path == "/v1/health":
                return self._build_response(200, "OK", json.dumps({"status": "ok"}).encode(), "application/json", no_store)
            if path == "/v1/session":
                sess = {"subjectId": "oidc:" + ("a" * 64), "tenantId": TENANT_ID, "expiresAt": int(time.time()) + 3000}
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
                return self._build_response(200, "OK", json.dumps({"items": [self.fixtures.release_manifest()], "nextCursor": None}).encode(), "application/json", no_store)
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
                return self._build_response(404, "Not Found", json.dumps(_problem(404, "FIXTURE-404", "Not Found", "Fixture 404 preserved")).encode(), "application/problem+json", no_store)
            if path == "/v1/fixture/error-503":
                return self._build_response(503, "Service Unavailable", json.dumps(_problem(503, "not_ready", "Service Unavailable", "Fixture 503 preserved", True)).encode(), "application/problem+json", no_store)
            return self._build_response(200, "OK", json.dumps({"items": [], "nextCursor": None}).encode(), "application/json", no_store)

        if path == "/favicon.ico":
            return self._build_response(204, "No Content", b"", "image/x-icon")

        if path.startswith("/assets/"):
            fp = (self.dist_dir / path.lstrip("/")).resolve()
            if fp.is_file() and str(fp).startswith(str(self.dist_dir.resolve())):
                ctype = mimetypes.guess_type(str(fp))[0] or "application/octet-stream"
                return self._build_response(200, "OK", fp.read_bytes(), ctype, [("Cache-Control", "public, immutable")])
            self.fixtures.not_found_paths.append(path)
            return self._build_response(404, "Not Found", b"Asset not found", "text/plain")

        ext = pathlib.Path(path).suffix.lower()
        if ext in STATIC_404_EXTS:
            fp = (self.dist_dir / path.lstrip("/")).resolve()
            if fp.is_file() and str(fp).startswith(str(self.dist_dir.resolve())):
                ctype = "image/svg+xml" if ext == ".svg" else (mimetypes.guess_type(str(fp))[0] or "application/octet-stream")
                return self._build_response(200, "OK", fp.read_bytes(), ctype)
            self.fixtures.not_found_paths.append(path)
            return self._build_response(404, "Not Found", b"Static file not found", "text/plain")

        index_html = (self.dist_dir / "index.html").read_bytes()
        cache_val = "no-store" if path == "/callback" else "no-cache, no-store, must-revalidate"
        return self._build_response(200, "OK", index_html, "text/html; charset=utf-8", [("Cache-Control", cache_val)])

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
    results: dict[str, Any] = {}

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
        results["httpToHttpsRedirect"] = {"status": e.code, "location": loc, "pass": e.code == 301 and loc == f"{srv.origin}/studio"}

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

    srv.header_profile = "strict_portal_csp"
    https_opener = urllib.request.build_opener(urllib.request.HTTPSHandler(context=trusted_ctx))
    asset_files = list((srv.dist_dir / "assets").glob("index-*.js"))
    asset_name = asset_files[0].name if asset_files else "missing.js"

    def _probe(path: str) -> dict[str, Any]:
        try:
            with https_opener.open(f"{srv.origin}{path}", timeout=5) as r:
                return {
                    "status": r.status,
                    "contentType": r.headers.get("Content-Type"),
                    "cacheControl": r.headers.get("Cache-Control"),
                    "hsts": r.headers.get("Strict-Transport-Security"),
                    "csp": r.headers.get("Content-Security-Policy"),
                    "xContentTypeOptions": r.headers.get("X-Content-Type-Options"),
                    "xFrameOptions": r.headers.get("X-Frame-Options"),
                }
        except urllib.error.HTTPError as e:
            return {
                "status": e.code,
                "cacheControl": e.headers.get("Cache-Control"),
                "hsts": e.headers.get("Strict-Transport-Security"),
                "csp": e.headers.get("Content-Security-Policy"),
                "bodySnippet": e.read().decode("utf-8", errors="ignore")[:160],
            }

    results["headersParity"] = {
        "indexHtml": _probe("/index.html"),
        "authConfig": _probe("/auth-config.js"),
        "callback": _probe("/callback"),
        "swJs": _probe("/sw.js"),
        "manifestJson": _probe("/manifest.json"),
        "faviconSvg": _probe("/favicon.svg"),
        "hashedAsset": _probe(f"/assets/{asset_name}"),
        "missingStaticJs": _probe("/nonexistent-bundle.js"),
        "fixtureError404": _probe("/v1/fixture/error-404"),
        "fixtureError503": _probe("/v1/fixture/error-503"),
    }
    return results


def _contrast_and_style_js() -> str:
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
      const dlg = document.querySelector('[role="dialog"]');
      const dlgStyle = dlg ? getComputedStyle(dlg) : null;
      const dlgRect = dlg ? dlg.getBoundingClientRect() : null;
      return {
        theme: root.getAttribute('data-theme') || 'dark',
        bodyContrast: Number(ratio(fg, bg).toFixed(2)),
        docScrollWidth: document.documentElement.scrollWidth,
        innerWidth: window.innerWidth,
        dialogStyle: dlgStyle ? {
          position: dlgStyle.position,
          backgroundColor: dlgStyle.backgroundColor,
          widthPx: Math.round(dlgRect.width),
          heightPx: Math.round(dlgRect.height),
        } : null,
      };
    }"""


def _default_playwright_cache_dir() -> pathlib.Path | None:
    env_path = os.environ.get("PLAYWRIGHT_BROWSERS_PATH", "").strip()
    if env_path and env_path != "0":
        return pathlib.Path(env_path)
    if sys.platform == "win32":
        local_app_data = os.environ.get("LOCALAPPDATA", "").strip()
        return pathlib.Path(local_app_data) / "ms-playwright" if local_app_data else None
    if sys.platform == "darwin":
        return pathlib.Path.home() / "Library" / "Caches" / "ms-playwright"
    xdg_cache = os.environ.get("XDG_CACHE_HOME", "").strip()
    return (pathlib.Path(xdg_cache) if xdg_cache else pathlib.Path.home() / ".cache") / "ms-playwright"


def _playwright_managed_paths() -> dict[str, pathlib.Path | None]:
    paths: dict[str, pathlib.Path | None] = {"chromium": None, "firefox": None, "webkit": None}
    try:
        with sync_playwright() as p:
            for name in ("chromium", "firefox", "webkit"):
                ep = getattr(p, name).executable_path
                if ep:
                    candidate = pathlib.Path(ep)
                    if candidate.is_file():
                        paths[name] = candidate
    except Exception:
        pass
    return paths


def _first_existing_path(candidates: list[pathlib.Path | str | None]) -> pathlib.Path | None:
    for item in candidates:
        if not item:
            continue
        p = pathlib.Path(item)
        if p.is_file():
            return p
    return None


def _first_glob_file(root: pathlib.Path | None, patterns: list[str]) -> pathlib.Path | None:
    if not root or not root.is_dir():
        return None
    for pat in patterns:
        match = next((p for p in root.glob(pat) if p.is_file()), None)
        if match is not None:
            return match
    return None


def _discover_browsers() -> dict[str, dict[str, Any]]:
    pw_root = _default_playwright_cache_dir()
    pw_managed = _playwright_managed_paths()

    pw_chromium = pw_managed.get("chromium") or _first_glob_file(
        pw_root,
        [
            "chromium-*/chrome-win64/chrome.exe",
            "chromium-*/chrome-linux/chrome",
            "chromium-*/chrome-linux64/chrome",
            "chromium-*/chrome-mac*/Chromium.app/Contents/MacOS/Chromium",
        ],
    )
    pw_firefox = pw_managed.get("firefox") or _first_glob_file(
        pw_root,
        [
            "firefox-*/firefox/firefox.exe",
            "firefox-*/firefox/firefox",
            "firefox-*/firefox/Nightly.app/Contents/MacOS/firefox",
        ],
    )
    # Require the exact Playwright-managed WebKit binary matching the active playwright package
    # (respects PLAYWRIGHT_BROWSERS_PATH and OS default cache cleanly on Windows, Linux, and macOS).
    pw_webkit = pw_managed.get("webkit")

    chrome_path = _first_existing_path(
        [
            pathlib.Path(r"C:\Program Files\Google\Chrome\Application\chrome.exe") if sys.platform == "win32" else None,
            pathlib.Path(r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe") if sys.platform == "win32" else None,
            pathlib.Path("/Applications/Google Chrome.app/Contents/MacOS/Google Chrome") if sys.platform == "darwin" else None,
            shutil.which("google-chrome"),
            shutil.which("google-chrome-stable"),
        ]
    )
    edge_path = _first_existing_path(
        [
            pathlib.Path(r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe") if sys.platform == "win32" else None,
            pathlib.Path(r"C:\Program Files\Microsoft\Edge\Application\msedge.exe") if sys.platform == "win32" else None,
            pathlib.Path("/Applications/Microsoft Edge.app/Contents/MacOS/Microsoft Edge") if sys.platform == "darwin" else None,
            shutil.which("microsoft-edge"),
            shutil.which("microsoft-edge-stable"),
        ]
    )
    firefox_path = _first_existing_path(
        [
            pathlib.Path(r"C:\Program Files\Mozilla Firefox\firefox.exe") if sys.platform == "win32" else None,
            pathlib.Path("/Applications/Firefox.app/Contents/MacOS/firefox") if sys.platform == "darwin" else None,
            shutil.which("firefox"),
        ]
    )

    candidates = {
        "chrome": {
            "label": "Google Chrome (Blink)",
            "engine": "blink",
            "driver": "playwright-chromium",
            "path": chrome_path,
        },
        "edge": {
            "label": "Microsoft Edge (Blink)",
            "engine": "blink",
            "driver": "playwright-chromium",
            "path": edge_path,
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
            "path": firefox_path,
            "playwrightPatchedBinaryInstalled": bool(pw_firefox and pw_firefox.is_file()),
        },
        "webkit": {
            "label": "Playwright WebKit (engine only, not Safari)",
            "engine": "webkit",
            "driver": "playwright-webkit",
            "coverageScope": "webkit-engine-only-not-safari",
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


def _summarize_csp(violations: list[dict[str, Any]]) -> dict[str, Any]:
    by_dir = dict(collections.Counter(v.get("effectiveDirective") or v.get("violatedDirective") or "unknown" for v in violations))
    return {
        "cspViolationCount": len(violations),
        "cspViolationsByDirective": by_dir,
        "cspViolationsSample": violations[:10],
    }


def _probe_webkit_default_tls_rejection(browser: Any, origin: str) -> dict[str, Any]:
    """Verify Playwright WebKit rejects the ephemeral self-signed cert without ignore_https_errors."""
    neg_ctx = browser.new_context(viewport={"width": 1440, "height": 900})
    try:
        neg_page = neg_ctx.new_page()
        try:
            neg_page.goto(f"{origin}/healthz", wait_until="domcontentloaded", timeout=10000)
            return {
                "rejected": False,
                "error": None,
                "note": "WebKit unexpectedly accepted untrusted ephemeral self-signed certificate without ignore_https_errors",
            }
        except Exception as exc:
            err_text = str(exc)[:260]
            lowered = err_text.lower()
            tls_signal = any(
                tok in lowered
                for tok in ("cert", "ssl", "tls", "sec_", "untrusted", "self-signed", "self signed", "issuer", "authority")
            )
            return {
                "rejected": tls_signal,
                "error": err_text,
                "tlsErrorRecognized": tls_signal,
            }
    finally:
        neg_ctx.close()


def _run_playwright_browser(
    browser_key: str,
    exe_path: str,
    srv: SingleOriginHttpsWssServer,
    spki_b64: str,
    require_vf_gm_03_api: bool = False,
    *,
    engine: str = "chromium",
) -> dict[str, Any]:
    """Run FULL authenticated functional UI & style verification under strict deployment CSP."""
    is_webkit = engine == "webkit"
    report: dict[str, Any] = {
        "browser": browser_key,
        "engine": "webkit" if is_webkit else "blink",
        "driver": "playwright-webkit" if is_webkit else "playwright-chromium",
        "executablePath": exe_path,
        "tlsPinMode": (
            "ignore_https_errors-ephemeral-loopback (Playwright WebKit has no SPKI-pin switch; "
            "default-TLS rejection verified first via tlsNegativeControlWithoutIgnoreHttpsErrors; "
            "weaker than Chromium SPKI pin; unknown-CA fail-closed also verified in transportLayer.unknownCaFailClosed)"
            if is_webkit
            else "spki-pin-only (--ignore-certificate-errors-spki-list)"
        ),
    }
    if is_webkit:
        report["coverageBoundary"] = (
            "Playwright WebKit engine only (not macOS/iOS Safari app, OS CA trust store, ITP, or Safari Service Worker lifecycle)"
        )

    with sync_playwright() as p:
        if is_webkit:
            browser = p.webkit.launch(headless=True)
        else:
            browser = p.chromium.launch(
                headless=True,
                executable_path=exe_path,
                args=[f"--ignore-certificate-errors-spki-list={spki_b64}", "--disable-gpu"],
            )
        try:
            report["version"] = browser.version
            srv.header_profile = "strict_portal_csp"
            srv.fixtures.reset_telemetry()

            webkit_tls_neg: dict[str, Any] | None = None
            if is_webkit:
                webkit_tls_neg = _probe_webkit_default_tls_rejection(browser, srv.origin)
                report["tlsNegativeControlWithoutIgnoreHttpsErrors"] = webkit_tls_neg

            ctx_kwargs: dict[str, Any] = {"viewport": {"width": 1440, "height": 900}}
            if is_webkit:
                ctx_kwargs["ignore_https_errors"] = True
            ctx = browser.new_context(**ctx_kwargs)
            page = ctx.new_page()
            page_errors: list[str] = []
            console_errors: list[str] = []
            http_errors: list[dict[str, Any]] = []
            page.on("pageerror", lambda err: page_errors.append(str(err)[:300]))
            page.on("console", lambda m: console_errors.append(m.text[:260]) if m.type == "error" else None)
            page.on("response", lambda r: http_errors.append({"status": r.status, "path": urllib.parse.urlsplit(r.url).path}) if r.status >= 400 else None)
            page.add_init_script(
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

            # 1. Login over strict deployment CSP HTTPS
            page.goto(f"{srv.origin}/studio", wait_until="networkidle", timeout=20000)
            page.get_by_role("heading", name="SaintVision 로그인").wait_for(state="visible", timeout=10000)
            login_ui = page.evaluate(
                """() => {
                  const h1 = document.querySelector('h1');
                  const btn = Array.from(document.querySelectorAll('button')).find(b => b.textContent.includes('조직 계정으로 로그인'));
                  const h1Rect = h1 ? h1.getBoundingClientRect() : null;
                  const btnRect = btn ? btn.getBoundingClientRect() : null;
                  const btnCs = btn ? getComputedStyle(btn) : null;
                  return {
                    rootHtmlLength: (document.getElementById('root')?.innerHTML || '').length,
                    h1VisibleSize: h1Rect ? [Math.round(h1Rect.width), Math.round(h1Rect.height)] : null,
                    loginBtnVisibleSize: btnRect ? [Math.round(btnRect.width), Math.round(btnRect.height)] : null,
                    loginBtnBg: btnCs ? btnCs.backgroundColor : null,
                  };
                }"""
            )

            pre_login_csp_violations = page.evaluate("() => window.__cspViolations || []")

            # 2. OIDC PKCE S256 login
            page.get_by_role("button", name="조직 계정으로 로그인").click()
            page.locator('[data-testid="project-selector"]').wait_for(state="visible", timeout=15000)
            page.wait_for_timeout(600)

            storage_and_sw = page.evaluate(
                """async () => {
                  const cacheEntries = {};
                  if (typeof caches !== 'undefined') {
                    for (const k of await caches.keys()) {
                      const c = await caches.open(k);
                      cacheEntries[k] = (await c.keys()).map(r => new URL(r.url).pathname).sort();
                    }
                  }
                  const swRegs = navigator.serviceWorker
                    ? (await navigator.serviceWorker.getRegistrations()).map(r => ({
                        scope: new URL(r.scope).pathname,
                        hasActive: Boolean(r.active),
                        hasWaiting: Boolean(r.waiting),
                        hasInstalling: Boolean(r.installing),
                      }))
                    : [];
                  return {
                    localStorageLength: localStorage.length,
                    sessionStorageLength: sessionStorage.length,
                    cacheKeys: Object.keys(cacheEntries),
                    cacheEntries,
                    serviceWorkers: swRegs,
                  };
                }"""
            )

            sel = page.locator('[data-testid="project-selector"]')
            if not sel.input_value():
                sel.select_option(PROJECT_ID)
            page.wait_for_timeout(400)

            # 3. S11 ReleaseCandidateView & Rollback (record if pre-PR#421 header overlap intercepts pointer)
            rel_tab = page.locator('[data-testid="header-tab-release"]')
            s11_pointer_intercepted = False
            try:
                rel_tab.click(timeout=3000)
            except Exception:
                s11_pointer_intercepted = True
                rel_tab.evaluate("el => el.click()")
            page.locator('[data-testid="release-unexposed-notice"]').wait_for(state="visible", timeout=10000)
            active_before = page.locator('[data-testid="active-candidate-card"]').inner_text()
            rollback_btn = page.locator('button:has-text("이 버전으로 롤백 실행 (AC-11)")').first
            rollback_btn.wait_for(state="visible", timeout=10000)
            rollback_btn.click()
            page.locator('[data-testid="release-action-notice"]').wait_for(state="visible", timeout=10000)
            active_after = page.locator('[data-testid="active-candidate-card"]').inner_text()
            s11_result = {
                "unexposedNoticeVisible": True,
                "headerPointerIntercepted": s11_pointer_intercepted,
                "rollbackExecuted": active_before != active_after,
            }

            # 4. S12 IntranetDeploymentView & Server Release Manifest Observation
            dep_tab = page.locator('[data-testid="header-tab-deployment"]')
            s12_pointer_intercepted = False
            try:
                dep_tab.click(timeout=3000)
            except Exception:
                s12_pointer_intercepted = True
                dep_tab.evaluate("el => el.click()")
            page.locator('[data-testid="deployment-unexposed-notice"]').wait_for(state="visible", timeout=10000)
            page.wait_for_timeout(500)
            dep_text = page.locator("main").inner_text()
            s12_result = {
                "unexposedNoticeVisible": True,
                "headerPointerIntercepted": s12_pointer_intercepted,
                "releaseManifestApiHits": srv.fixtures.release_manifest_hits,
                "releaseManifestDetailApiHits": srv.fixtures.release_manifest_detail_hits,
                "serverReleaseIdRendered": RELEASE_ID in dep_text,
            }

            # 5. Switch to Web Desktop & verify visible styles + VF-GM-01..05 + real TLS wss://
            page.get_by_role("button", name="Web Desktop으로 전환").click()
            page.locator('[data-testid="desktop-shell-container"]').wait_for(state="visible", timeout=10000)
            page.locator('[data-testid="desktop-dock-tile-terminal"]').wait_for(state="visible", timeout=10000)
            page.wait_for_timeout(400)

            dark_metrics = page.evaluate(_contrast_and_style_js())
            theme_btn = page.locator('button[aria-label*="테마"], button[aria-label*="라이트"], button[aria-label*="다크"]').first
            light_metrics = None
            if theme_btn.count() > 0:
                theme_btn.click()
                page.evaluate("() => Promise.all(document.getAnimations().map(a => a.finished.catch(() => {})))")
                page.wait_for_timeout(200)
                light_metrics = page.evaluate(_contrast_and_style_js())
                theme_btn.click()
                page.evaluate("() => Promise.all(document.getAnimations().map(a => a.finished.catch(() => {})))")
                page.wait_for_timeout(150)

            my_computer_ok = srv.fixtures.node_cert_hits > 0
            page.locator('[data-testid="desktop-taskbar"] button:has([data-testid="desktop-dock-tile-file-explorer"])').click()
            page.wait_for_timeout(600)
            file_explorer_visible = page.locator('[role="dialog"]:has-text("파일 탐색기")').first.is_visible()
            file_explorer_ok = srv.fixtures.storage_location_hits > 0 if require_vf_gm_03_api else file_explorer_visible

            page.locator('[data-testid="desktop-taskbar"] button:has([data-testid="desktop-dock-tile-model-studio"])').click()
            page.wait_for_timeout(500)
            model_studio_visible = page.locator('[role="dialog"]:has-text("AI Model Studio")').first.is_visible()

            page.locator('[data-testid="desktop-taskbar"] button:has([data-testid="desktop-dock-tile-terminal"])').click()
            page.locator('[data-testid="terminal-session-view-container"]').wait_for(state="visible", timeout=10000)
            cmd_input = page.locator('[data-testid="terminal-command-id-input"]')
            cmd_input.wait_for(state="visible", timeout=10000)
            cmd_input.fill(COMMAND_ID)
            page.wait_for_function(
                "() => { const t = document.body.innerText || ''; return t.includes('TLS wss:// inv-terminal-v1 connected') || t.includes('Connected via secure WebSocket'); }",
                timeout=12000,
            )

            # Mobile 390x844 viewport fit
            page.set_viewport_size({"width": 390, "height": 844})
            page.wait_for_function("() => window.innerWidth === 390", timeout=5000)
            page.evaluate("() => new Promise(r => requestAnimationFrame(() => requestAnimationFrame(r)))")
            page.wait_for_timeout(300)
            mobile_metrics = page.evaluate(_contrast_and_style_js())

            post_login_csp_violations = page.evaluate("() => window.__cspViolations || []")
            csp_violations = pre_login_csp_violations + post_login_csp_violations
            csp_summary = _summarize_csp(csp_violations)
            script_violations = csp_summary["cspViolationsByDirective"].get("script-src", 0) + csp_summary["cspViolationsByDirective"].get("script-src-elem", 0)
            style_violations = (
                csp_summary["cspViolationsByDirective"].get("style-src", 0)
                + csp_summary["cspViolationsByDirective"].get("style-src-attr", 0)
                + csp_summary["cspViolationsByDirective"].get("style-src-elem", 0)
            )

            # Verify no no-store paths leaked into CacheStorage
            cached_urls = [u for urls in storage_and_sw["cacheEntries"].values() for u in urls]
            forbidden_cached = [u for u in cached_urls if u.startswith("/v1") or u in ("/index.html", "/", "/auth-config.js", "/callback")]

            report["strictPortalCspFullMatrix"] = {
                "profile": "deploy/intranet/portal/security-headers.conf",
                "whiteScreened": False,
                "loginUi": login_ui,
                "pkceExchanges": srv.fixtures.pkce_exchanges,
                "storageAndServiceWorker": storage_and_sw,
                "forbiddenCachedPaths": forbidden_cached,
                "httpErrors4xx5xx": http_errors,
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
                **csp_summary,
                "scriptCspViolations": script_violations,
                "styleCspViolations": style_violations,
                "pageErrors": page_errors,
                "consoleErrors": console_errors,
                "passed": (
                    login_ui["rootHtmlLength"] > 0
                    and len(srv.fixtures.pkce_exchanges) >= 1
                    and storage_and_sw["localStorageLength"] == 0
                    and storage_and_sw["sessionStorageLength"] == 0
                    and len(forbidden_cached) == 0
                    and len(http_errors) == 0
                    and s11_result["rollbackExecuted"]
                    and s12_result["serverReleaseIdRendered"]
                    and my_computer_ok
                    and file_explorer_ok
                    and model_studio_visible
                    and any(h.get("ticketVerified") for h in srv.fixtures.wss_handshakes)
                    and dark_metrics["bodyContrast"] >= 4.5
                    and (light_metrics is None or light_metrics["bodyContrast"] >= 4.5)
                    and (dark_metrics["dialogStyle"] is not None and dark_metrics["dialogStyle"]["widthPx"] > 300)
                    and mobile_metrics["docScrollWidth"] <= 391
                    and script_violations == 0
                    and style_violations == 0
                    and len(page_errors) == 0
                    and len(console_errors) == 0
                    and (not is_webkit or bool(webkit_tls_neg and webkit_tls_neg.get("rejected")))
                ),
            }
            ctx.close()
        finally:
            browser.close()
    return report


def _run_chromium_browser(
    browser_key: str,
    exe_path: str,
    srv: SingleOriginHttpsWssServer,
    spki_b64: str,
    require_vf_gm_03_api: bool = False,
) -> dict[str, Any]:
    """Backwards-compatible entry point for Playwright Chromium-family browsers."""
    return _run_playwright_browser(
        browser_key,
        exe_path,
        srv,
        spki_b64,
        require_vf_gm_03_api,
        engine="chromium",
    )


async def _run_firefox_bidi_async(
    exe_path: str,
    srv: SingleOriginHttpsWssServer,
    require_vf_gm_03_api: bool = False,
) -> dict[str, Any]:
    """Drive real Mozilla Firefox (Gecko) via native W3C WebDriver BiDi under strict deployment CSP."""
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()

    report: dict[str, Any] = {
        "browser": "firefox",
        "engine": "gecko",
        "executablePath": exe_path,
        "driver": "native-w3c-webdriver-bidi",
        "tlsPinMode": (
            "bidi-acceptInsecureCerts-session-wide (throwaway headless profile; session-wide across the BiDi session, "
            "not port-scoped; weaker than Chromium leaf SPKI pin; Windows NSS certutil absent; unknown-CA rejection "
            "verified separately in transportLayer.unknownCaFailClosed)"
        ),
    }

    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as profile_dir:
        proc = subprocess.Popen(
            [exe_path, "-headless", "-no-remote", "-profile", profile_dir, f"--remote-debugging-port={port}"],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )
        try:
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

                async def eval_js(ctx_id: str, expr: str, sandbox: str | None = None) -> Any:
                    target: dict[str, Any] = {"context": ctx_id}
                    if sandbox:
                        target["sandbox"] = sandbox
                    res = await cmd(
                        "script.evaluate",
                        {"expression": expr, "target": target, "awaitPromise": True, "resultOwnership": "none"},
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

                await cmd("session.new", {"capabilities": {"alwaysMatch": {"acceptInsecureCerts": True}}})
                await cmd("session.subscribe", {"events": ["log.entryAdded"]})
                tree = await cmd("browsingContext.getTree")
                ctx_id = tree["contexts"][0]["context"]
                await cmd("browsingContext.setViewport", {"context": ctx_id, "viewport": {"width": 1440, "height": 900}})

                srv.header_profile = "strict_portal_csp"
                srv.fixtures.reset_telemetry()
                # Use an isolated BiDi sandbox so Firefox 127 does not trigger its
                # default-realm window-global-created Xray 'Permission denied to access property "length"' race.
                csp_sandbox = "vf_csp_probe"
                await cmd(
                    "script.addPreloadScript",
                    {
                        "sandbox": csp_sandbox,
                        "functionDeclaration": """() => {
                          globalThis.__cspViolations = [];
                          document.addEventListener('securitypolicyviolation', (e) => {
                            globalThis.__cspViolations.push({
                              violatedDirective: e.violatedDirective,
                              effectiveDirective: e.effectiveDirective,
                              blockedURI: e.blockedURI,
                              sourceFile: e.sourceFile,
                              lineNumber: e.lineNumber,
                            });
                          });
                        }""",
                    },
                )
                events.clear()

                await cmd("browsingContext.navigate", {"context": ctx_id, "url": f"{srv.origin}/studio", "wait": "complete"})
                await wait_js(ctx_id, "(document.body?.innerText || '').includes('SaintVision 로그인')")
                login_ui = json.loads(
                    await eval_js(
                        ctx_id,
                        """JSON.stringify({
                          rootHtmlLength: (document.getElementById('root')?.innerHTML || '').length,
                          h1VisibleSize: (() => { const r = document.querySelector('h1')?.getBoundingClientRect(); return r ? [Math.round(r.width), Math.round(r.height)] : null; })(),
                        })""",
                    )
                )
                pre_login_csp_violations = json.loads(
                    await eval_js(ctx_id, "JSON.stringify(globalThis.__cspViolations || [])", sandbox=csp_sandbox)
                )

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
                await asyncio.sleep(0.5)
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

                # Web Desktop
                await eval_js(ctx_id, "document.querySelector('button[aria-label=\"Web Desktop으로 전환\"]')?.click(); true")
                await wait_js(ctx_id, "Boolean(document.querySelector('[data-testid=\"desktop-shell-container\"]'))")
                await wait_js(ctx_id, "Boolean(document.querySelector('[data-testid=\"desktop-dock-tile-terminal\"]'))")
                await asyncio.sleep(0.4)
                desktop_metrics = json.loads(
                    await eval_js(ctx_id, f"JSON.stringify(({_contrast_and_style_js()})())")
                )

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
                await wait_js(
                    ctx_id,
                    "(() => { const t = document.body?.innerText || ''; return t.includes('TLS wss:// inv-terminal-v1 connected') || t.includes('Connected via secure WebSocket'); })()",
                    timeout_s=12.0,
                )

                await cmd("browsingContext.setViewport", {"context": ctx_id, "viewport": {"width": 390, "height": 844}})
                await asyncio.sleep(0.4)
                mobile_metrics = json.loads(
                    await eval_js(
                        ctx_id,
                        "JSON.stringify({docScrollWidth: document.documentElement.scrollWidth, innerWidth: window.innerWidth})",
                    )
                )

                post_login_csp_violations = json.loads(
                    await eval_js(ctx_id, "JSON.stringify(globalThis.__cspViolations || [])", sandbox=csp_sandbox)
                )
                csp_violations = pre_login_csp_violations + post_login_csp_violations
                csp_summary = _summarize_csp(csp_violations)
                script_violations = csp_summary["cspViolationsByDirective"].get("script-src", 0) + csp_summary["cspViolationsByDirective"].get("script-src-elem", 0)
                style_violations = (
                    csp_summary["cspViolationsByDirective"].get("style-src", 0)
                    + csp_summary["cspViolationsByDirective"].get("style-src-attr", 0)
                    + csp_summary["cspViolationsByDirective"].get("style-src-elem", 0)
                )
                runtime_errors = [
                    e["params"].get("text", "")[:260]
                    for e in events
                    if e.get("method") == "log.entryAdded" and e.get("params", {}).get("level") == "error"
                ]

                report["strictPortalCspFullMatrix"] = {
                    "profile": "deploy/intranet/portal/security-headers.conf",
                    "whiteScreened": False,
                    "loginUi": login_ui,
                    "pkceExchanges": srv.fixtures.pkce_exchanges,
                    "storageAfterLogin": storage_after_login,
                    "serverNotFoundPaths": list(srv.fixtures.not_found_paths),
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
                        "desktopMetrics": desktop_metrics,
                        "mobile390Metrics": mobile_metrics,
                        "mobileZeroOverflow": mobile_metrics["docScrollWidth"] <= 391,
                        "vfGm02NodeCertApiHits": srv.fixtures.node_cert_hits,
                        "vfGm03StorageApiHits": srv.fixtures.storage_location_hits,
                        "vfGm05TerminalTicketPosts": srv.fixtures.terminal_ticket_posts,
                        "vfGm05RealWssHandshakes": srv.fixtures.wss_handshakes,
                    },
                    **csp_summary,
                    "scriptCspViolations": script_violations,
                    "styleCspViolations": style_violations,
                    "logErrors": runtime_errors,
                    "passed": (
                        login_ui["rootHtmlLength"] > 0
                        and len(srv.fixtures.pkce_exchanges) >= 1
                        and storage_after_login["localStorageLength"] == 0
                        and storage_after_login["sessionStorageLength"] == 0
                        and len(srv.fixtures.not_found_paths) == 0
                        and active_before != active_after
                        and srv.fixtures.release_manifest_hits >= 1
                        and srv.fixtures.node_cert_hits >= 1
                        and (srv.fixtures.storage_location_hits >= 1 if require_vf_gm_03_api else True)
                        and any(h.get("ticketVerified") for h in srv.fixtures.wss_handshakes)
                        and desktop_metrics["bodyContrast"] >= 4.5
                        and (desktop_metrics["dialogStyle"] is not None and desktop_metrics["dialogStyle"]["widthPx"] > 300)
                        and mobile_metrics["docScrollWidth"] <= 391
                        and script_violations == 0
                        and style_violations == 0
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


def _playwright_package_version() -> str | None:
    try:
        return importlib.metadata.version("playwright")
    except Exception:
        return None


def _inspect_git_state(repo_root: pathlib.Path) -> dict[str, Any]:
    try:
        source_rev = subprocess.check_output(
            ["git", "rev-parse", "HEAD"], cwd=str(repo_root), text=True, stderr=subprocess.PIPE
        ).strip()
        porcelain = subprocess.check_output(
            ["git", "status", "--porcelain"], cwd=str(repo_root), text=True, stderr=subprocess.PIPE
        )
        dirty_paths = [line for line in porcelain.splitlines() if line.strip()]
        if not source_rev:
            return {
                "available": False,
                "sourceRevision": None,
                "clean": False,
                "dirtyPaths": [],
                "error": "git rev-parse HEAD returned empty output",
            }
        return {
            "available": True,
            "sourceRevision": source_rev,
            "clean": len(dirty_paths) == 0,
            "dirtyPaths": dirty_paths,
            "error": None,
        }
    except Exception as exc:
        return {
            "available": False,
            "sourceRevision": None,
            "clean": False,
            "dirtyPaths": [],
            "error": str(exc)[:260],
        }


def _collect_provenance(
    dist_dir: pathlib.Path,
    pre_git: dict[str, Any],
    post_git: dict[str, Any],
) -> dict[str, Any]:
    verifier_path = pathlib.Path(__file__).resolve()
    verifier_sha256 = hashlib.sha256(verifier_path.read_bytes()).hexdigest()
    dist_sha256: dict[str, str] = {}
    if dist_dir.is_dir():
        for fp in sorted(p for p in dist_dir.rglob("*") if p.is_file()):
            rel = fp.relative_to(dist_dir).as_posix()
            dist_sha256[rel] = hashlib.sha256(fp.read_bytes()).hexdigest()
    rel_verifier = verifier_path.relative_to(ROOT).as_posix() if verifier_path.is_relative_to(ROOT) else str(verifier_path)

    rev_before = pre_git.get("sourceRevision")
    rev_after = post_git.get("sourceRevision")
    rev_stable = bool(rev_before and rev_after and rev_before == rev_after)
    git_available = bool(pre_git.get("available") and post_git.get("available") and rev_stable)
    git_error = pre_git.get("error") or post_git.get("error")
    if pre_git.get("available") and post_git.get("available") and not rev_stable:
        git_error = f"HEAD changed during run ({rev_before} -> {rev_after})"

    clean_before = bool(pre_git.get("clean")) if pre_git.get("available") else False
    clean_after = bool(post_git.get("clean")) if post_git.get("available") else False
    provenance_complete = bool(git_available and len(verifier_sha256) == 64 and len(dist_sha256) > 0)

    return {
        "sourceRevision": rev_before,
        "sourceRevisionAfter": rev_after,
        "gitProvenanceAvailable": git_available,
        "gitProvenanceError": git_error,
        "cleanCheckoutBefore": clean_before,
        "cleanCheckoutAfter": clean_after,
        "cleanCheckout": bool(clean_before and clean_after),
        "dirtyPathsBefore": list(pre_git.get("dirtyPaths", [])),
        "dirtyPathsAfter": list(post_git.get("dirtyPaths", [])),
        "dirtyPaths": list(post_git.get("dirtyPaths", [])),
        "verifierPath": rel_verifier,
        "verifierSha256": verifier_sha256,
        "cspSha256": hashlib.sha256(STRICT_PORTAL_CSP.encode("utf-8")).hexdigest(),
        "distFileCount": len(dist_sha256),
        "distSha256": dist_sha256,
        "playwrightVersion": _playwright_package_version(),
        "pythonVersion": platform.python_version(),
        "platform": sys.platform,
        "provenanceComplete": provenance_complete,
    }


def _test_certificate_handling_policy() -> dict[str, str]:
    return {
        "ephemeralCertificate": (
            "Throwaway ECDSA P-256 self-signed leaf certificate for localhost / 127.0.0.1 "
            "generated inside a per-run TemporaryDirectory and removed on exit; never installed in OS or browser trust stores."
        ),
        "unknownCaFailClosed": (
            "Verified independently at the Python TLS transport layer "
            "(transportLayer.unknownCaFailClosed.rejected == true) using system default trust roots."
        ),
        "chromiumBlink": "Leaf SPKI pin only via --ignore-certificate-errors-spki-list=<base64-sha256-spki> (no blanket ignore_https_errors).",
        "firefoxGecko": (
            "WebDriver BiDi session capability acceptInsecureCerts=true applied session-wide on a throwaway headless "
            "profile (not port-scoped; weaker than Chromium leaf SPKI pin; Windows NSS certutil absent)."
        ),
        "playwrightWebkit": (
            "Each WebKit run first verifies default-TLS rejection without ignore_https_errors "
            "(tlsNegativeControlWithoutIgnoreHttpsErrors.rejected == true), then uses context-scoped "
            "ignore_https_errors=true for the functional matrix because Playwright WebKit exposes no SPKI-pin CLI switch; "
            "weaker than Chromium SPKI pin and does not verify macOS/iOS Safari trust store, network stack, ITP, or Safari Service Worker policy."
        ),
    }


def main() -> int:
    parser = argparse.ArgumentParser(description="VF-GM-06 multi-browser & local-HTTPS verifier under strict deployment CSP")
    parser.add_argument("--dist-dir", type=pathlib.Path, default=DEFAULT_DIST_DIR, help="Built apps/web/dist directory")
    parser.add_argument("--output", type=pathlib.Path, default=None, help="Optional JSON receipt output path")
    parser.add_argument(
        "--browsers",
        type=str,
        default="chrome,edge,chromium,firefox",
        help="Comma-separated browser keys (supported: chrome,edge,chromium,firefox,webkit)",
    )
    parser.add_argument("--require-vf-gm-03-api", action="store_true", help="Require VF-GM-03 /storage/locations API hit (combined PRs)")
    args = parser.parse_args()

    dist_dir = args.dist_dir.resolve()
    if not (dist_dir / "index.html").is_file():
        print(f"ERROR: built dist/index.html not found at {dist_dir}", file=sys.stderr)
        return 2

    discovered = _discover_browsers()
    requested = [b.strip().lower() for b in args.browsers.split(",") if b.strip()]
    pre_git = _inspect_git_state(ROOT)

    browser_results: dict[str, Any] = {}
    with tempfile.TemporaryDirectory() as cert_tmp:
        cert_path, key_path, spki_b64 = _generate_ephemeral_cert(pathlib.Path(cert_tmp))
        srv = SingleOriginHttpsWssServer(dist_dir, cert_path, key_path)
        srv.start()
        try:
            transport = _check_transport_layer(srv, cert_path)

            for key in requested:
                info = discovered.get(key)
                if not info or not info.get("installed"):
                    reason = (
                        "Playwright WebKit binary not installed for active playwright package (run: python -m playwright install webkit)"
                        if key == "webkit"
                        else f"{key} binary not installed on host"
                    )
                    browser_results[key] = {
                        "browser": key,
                        "engine": info.get("engine") if info else None,
                        "driver": info.get("driver") if info else None,
                        "status": "not_installed",
                        "installed": False,
                        "requested": True,
                        "reason": reason,
                    }
                    continue
                exe = info["executablePath"]
                driver = info.get("driver")
                if driver == "playwright-chromium":
                    browser_results[key] = _run_playwright_browser(
                        key, exe, srv, spki_b64, args.require_vf_gm_03_api, engine="chromium"
                    )
                elif driver == "playwright-webkit":
                    browser_results[key] = _run_playwright_browser(
                        key, exe, srv, spki_b64, args.require_vf_gm_03_api, engine="webkit"
                    )
                elif driver == "webdriver-bidi":
                    browser_results[key] = asyncio.run(_run_firefox_bidi_async(exe, srv, args.require_vf_gm_03_api))
                else:
                    browser_results[key] = {
                        "browser": key,
                        "engine": info.get("engine"),
                        "driver": driver,
                        "status": "unsupported_driver",
                        "installed": True,
                        "requested": True,
                        "reason": f"Unsupported driver {driver!r} for browser {key}",
                    }
        finally:
            srv.stop()

    post_git = _inspect_git_state(ROOT)
    provenance = _collect_provenance(dist_dir, pre_git, post_git)

    for key, info in discovered.items():
        if key in browser_results:
            continue
        if info.get("installed"):
            browser_results[key] = {
                "browser": key,
                "engine": info.get("engine"),
                "driver": info.get("driver"),
                "status": "not_requested",
                "installed": True,
                "requested": False,
                "reason": f"{key} binary installed on host but not included in --browsers",
            }
        else:
            browser_results[key] = {
                "browser": key,
                "engine": info.get("engine"),
                "driver": info.get("driver"),
                "status": "not_installed",
                "installed": False,
                "requested": False,
                "reason": (
                    "Playwright WebKit binary not installed (run: python -m playwright install webkit)"
                    if key == "webkit"
                    else f"{key} binary not installed on host"
                ),
            }

    non_executed_statuses = {"not_installed", "not_requested", "unsupported_driver"}
    executed_requested = [
        k
        for k in requested
        if k in browser_results
        and browser_results[k].get("status") not in non_executed_statuses
        and "strictPortalCspFullMatrix" in browser_results[k]
    ]
    unavailable_requested = [k for k in requested if k not in executed_requested]
    installed_browsers = [k for k, info in discovered.items() if info.get("installed")]
    installed_unrequested = [k for k in installed_browsers if k not in requested]
    unexecuted_browsers = [k for k in discovered if k not in executed_requested]

    known_engine_families = sorted({info["engine"] for info in discovered.values() if info.get("engine")})
    executed_engine_families = sorted(
        {
            discovered[k]["engine"]
            for k in executed_requested
            if k in discovered and discovered[k].get("engine")
        }
    )
    unexecuted_engine_families = [eng for eng in known_engine_families if eng not in executed_engine_families]
    engine_family_coverage = {
        eng: {
            "installedBrowsers": [k for k, info in discovered.items() if info.get("engine") == eng and info.get("installed")],
            "requestedBrowsers": [k for k in requested if discovered.get(k, {}).get("engine") == eng],
            "executedBrowsers": [k for k in executed_requested if discovered.get(k, {}).get("engine") == eng],
            "executed": eng in executed_engine_families,
        }
        for eng in known_engine_families
    }

    all_strict_passed = len(executed_requested) > 0 and all(
        browser_results[k].get("strictPortalCspFullMatrix", {}).get("passed", False)
        for k in executed_requested
    )
    strict_csp_blocking = [
        k
        for k in executed_requested
        if not browser_results[k].get("strictPortalCspFullMatrix", {}).get("passed", False)
    ]
    transport_ok = bool(
        transport.get("httpToHttpsRedirect", {}).get("pass")
        and transport.get("tlsNegotiation", {}).get("pass")
        and transport.get("unknownCaFailClosed", {}).get("rejected")
    )
    provenance_ok = bool(provenance.get("provenanceComplete"))
    matrix_exit_ok = provenance_ok and transport_ok and all_strict_passed and len(unavailable_requested) == 0

    receipt = {
        "schemaVersion": "vf-gm-06-strict-csp-browser-matrix-v2",
        "generatedAtUtc": _iso_utc(datetime.datetime.now(datetime.timezone.utc)),
        "honestyBoundary": {
            "mockContractOnly": True,
            "disposableLoopbackTls": True,
            "realUserOrHardwareAcceptance": False,
            "vfGm06Accepted": False,
        },
        "provenance": provenance,
        "testCertificateHandling": _test_certificate_handling_policy(),
        "distDir": str(dist_dir),
        "discoveredBrowsers": discovered,
        "transportLayer": transport,
        "browserMatrix": browser_results,
        "summary": {
            "requestedBrowsers": requested,
            "installedBrowsers": installed_browsers,
            "installedUnrequestedBrowsers": installed_unrequested,
            "executedBrowserCount": len(executed_requested),
            "executedBrowsers": [f"{k}:{browser_results[k].get('version')}" for k in executed_requested],
            "requestedUnavailableBrowsers": unavailable_requested,
            "unexecutedBrowsers": unexecuted_browsers,
            "executedEngineFamilies": executed_engine_families,
            "unexecutedEngineFamilies": unexecuted_engine_families,
            "unexecutedEngines": unexecuted_engine_families,
            "engineFamilyCoverage": engine_family_coverage,
            "provenanceComplete": provenance_ok,
            "transportLayerPassed": transport_ok,
            "strictPortalCspAllExecutedBrowsersPassed": all_strict_passed,
            "requestedCoverageComplete": len(executed_requested) > 0 and len(unavailable_requested) == 0,
            "strictPortalCspBlockingBrowsers": strict_csp_blocking,
        },
    }

    if args.output:
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(json.dumps(receipt, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")

    print(json.dumps(receipt["summary"], indent=2, ensure_ascii=False))
    return 0 if matrix_exit_ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
