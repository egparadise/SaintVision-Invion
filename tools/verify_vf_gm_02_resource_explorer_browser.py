#!/usr/bin/env python3
"""
VF-GM-02 My Computer / Resource Explorer Real-Chromium Verification Harness.

Launches the actual Vite frontend product entry point (index.html -> main.tsx -> App.tsx)
against Draft 2020-12 schema-validated canonical resource contracts and verifies:
  1. Canonical Resource Contract Scenario (primary):
     - Validates every canonical response fixture against contracts/*.schema.json and
       contracts/v1alpha1/core.schema.json using jsonschema Draft202012Validator.
     - Exercises fallback from missing project nodes route (404) to paginated GET /v1/nodes
       and follows nextCursor (?cursor=cursor_page_2) where page 2 carries a lost node.
     - Proves missing telemetry on canonical NodePageResponse renders explicit unknown labels
       ('용량 미확인', '미확인', '장치 미확인', '가용 미확인') rather than measured 0/0 B.
     - Exercises WAI-ARIA roving keyboard tablist across all 5 tabs, binding PoolCapacityResponse
       (per-node breakdown + unmeasuredNodes), NodeDetailResponse (capabilities), and
       NodeResourceUsageResponse (execution-kernel measured vs unmeasured resources).
  2. Pagination Failure & Product-Entry Recovery Scenario (Desktop My Computer + Classic Portal):
     - Proves page-2 HTTP 500 during pagination suppresses partial page-1 inventory and renders
       role="alert" error + Retry in BOTH Classic Portal and Web Desktop My Computer.
     - Proves clicking Retry inside Web Desktop My Computer recovers both pages + renewal-window trust.
     - Proves failure following a previous success inside My Computer clears stale cards and
       recovers on Retry inside My Computer; retains Classic Portal HTTP 500 -> Retry check.
  3. Enriched Legacy Compatibility Scenario (explicitly separated & labelled non-canonical):
     - Exercises paginated 5-node enriched rows (lost node on page 2) proving exact logical vs
       physical arithmetic (76C / 38C schedulable / 320 GB / 160 GB / 3 independent GPUs 120 GB VRAM /
       10 TB), ADR-041 & lost-node allocatable clamping to 0, and aria-pressed filter transitions.
  4. Scoped Responsive Matrix (1440x900, 1280x800, 768x1024, 390x844):
     - Measures Classic Portal ResourceExplorer container fit + 9-point hit-tests (explicitly scoping
       shared Header.tsx document width separately) AND Web Desktop My Computer window geometry +
       container fit at all 4 viewports (with --require-mobile-desktop-window-fit for combined PR 419 check).

NOTE: Uses synthetic fixtures only (mockContractOnly=true, realUserOrHardwareAcceptance=false).
Does not claim live physical-node telemetry or operator acceptance (U1-U6).
"""

from __future__ import annotations

import argparse
import base64
import datetime
import hashlib
import json
import os
import re
import socket
import subprocess
import sys
import time
import urllib.parse
import urllib.request
from pathlib import Path
from typing import TYPE_CHECKING, Any

from jsonschema import Draft202012Validator
from referencing import Registry, Resource

if TYPE_CHECKING:
    from playwright.sync_api import Browser, BrowserContext, Page, Route

ROOT = Path(__file__).resolve().parent.parent
WEB_DIR = ROOT / "apps" / "web"
CONTRACTS_DIR = ROOT / "contracts"
CORE_SCHEMA_PATH = CONTRACTS_DIR / "v1alpha1" / "core.schema.json"
GIB = 1024 ** 3

PROJECT_ID = "prj_01JVF02F000000000000000001"
RUN_ID = "run_01JVF02R000000000000000001"
NODE_ID_01 = "nod_01JVF02N000000000000000001"
NODE_ID_02 = "nod_01JVF02N000000000000000002"
NODE_ID_03 = "nod_01JVF02N000000000000000003"
NODE_ID_04 = "nod_01JVF02N000000000000000004"
NODE_ID_05 = "nod_01JVF02N000000000000000005"


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def _wait_http(url: str, timeout_s: float = 45.0) -> None:
    deadline = time.time() + timeout_s
    last_err: Exception | None = None
    while time.time() < deadline:
        try:
            with urllib.request.urlopen(url, timeout=2.0) as resp:
                if resp.status < 500:
                    return
        except Exception as exc:  # noqa: BLE001
            last_err = exc
        time.sleep(0.25)
    raise RuntimeError(f"Timed out waiting for {url}: {last_err}")


def _launch_browser(p: Any) -> Browser:
    try:
        return p.chromium.launch(headless=True)
    except Exception:  # noqa: BLE001
        candidates = [
            Path(r"C:\Program Files\Google\Chrome\Application\chrome.exe"),
            Path(r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe"),
            Path(r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe"),
            Path("/usr/bin/chromium"),
            Path("/usr/bin/chromium-browser"),
            Path("/usr/bin/google-chrome"),
        ]
        for exe in candidates:
            if exe.exists():
                return p.chromium.launch(headless=True, executable_path=str(exe))
        raise


def _git_provenance(extra_label: str = "") -> dict[str, Any]:
    rev = subprocess.check_output(
        ["git", "rev-parse", "HEAD"], cwd=str(ROOT), text=True
    ).strip()
    porcelain = subprocess.check_output(
        ["git", "status", "--porcelain"], cwd=str(ROOT), text=True
    ).strip()
    tool_path = Path(__file__).resolve()
    tool_sha256 = hashlib.sha256(tool_path.read_bytes()).hexdigest()
    prov: dict[str, Any] = {
        "sourceRevision": rev,
        "cleanCheckout": porcelain == "",
        "dirtyPaths": [line.strip() for line in porcelain.splitlines() if line.strip()],
        "toolPath": str(tool_path.relative_to(ROOT)).replace("\\", "/"),
        "toolSha256": tool_sha256,
        "productEntryPath": "apps/web/index.html -> apps/web/src/main.tsx -> apps/web/src/app/App.tsx -> ResourceExplorer",
    }
    if extra_label:
        prov["runContext"] = extra_label
    return prov


def _build_schema_registry() -> Registry:
    reg = Registry()
    for p in list(CONTRACTS_DIR.glob("*.schema.json")) + [CORE_SCHEMA_PATH]:
        data = json.loads(p.read_text(encoding="utf-8"))
        res = Resource.from_contents(data)
        if "$id" in data:
            reg = reg.with_resource(data["$id"], res)
        reg = reg.with_resource(p.name, res)
        reg = reg.with_resource(p.as_uri(), res)
    return reg


def _validate_contract(registry: Registry, schema_file: Path, payload: Any, def_name: str | None = None) -> str:
    schema_data = json.loads(schema_file.read_text(encoding="utf-8"))
    if def_name:
        target = {"$ref": f"{schema_data['$id']}#/$defs/{def_name}"}
        label = f"{schema_file.relative_to(ROOT).as_posix()}#/$defs/{def_name}"
    else:
        target = schema_data
        label = schema_file.relative_to(ROOT).as_posix()
    validator = Draft202012Validator(target, registry=registry)
    errors = sorted(validator.iter_errors(payload), key=lambda e: list(e.path))
    if errors:
        formatted = "; ".join(f"{list(e.path)}: {e.message}" for e in errors[:5])
        raise AssertionError(f"Schema validation failed for {label}: {formatted}")
    return label


def _make_jwt() -> str:
    header = base64.urlsafe_b64encode(json.dumps({"alg": "HS256", "typ": "JWT"}).encode()).rstrip(b"=").decode()
    now = int(time.time())
    payload_obj = {
        "sub": "usr_vf02_operator",
        "email": "operator@invion.local",
        "name": "VF02 Operator",
        "role": "operator",
        "tenantId": "ten_vf02_lab",
        "iat": now,
        "exp": now + 3600,
    }
    payload = base64.urlsafe_b64encode(json.dumps(payload_obj).encode()).rstrip(b"=").decode()
    return f"{header}.{payload}.vf02-synthetic-sig"


def _iso_utc(dt: datetime.datetime) -> str:
    return dt.astimezone(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%fZ")


def _build_canonical_fixtures(now_utc: datetime.datetime) -> dict[str, Any]:
    hb = _iso_utc(now_utc - datetime.timedelta(seconds=4))
    enrolled = _iso_utc(now_utc - datetime.timedelta(days=5))
    stale_hb = _iso_utc(now_utc - datetime.timedelta(minutes=25))

    node_page_1 = {
        "items": [
            {
                "nodeId": NODE_ID_01,
                "hostname": "worker-contract-01",
                "osType": "linux",
                "osVersion": "Ubuntu 24.04",
                "agentVersion": "0.1.0",
                "status": "active",
                "enrolledAt": enrolled,
                "lastHeartbeatAt": hb,
                "heartbeatSequence": 42,
                "labels": {"pool": "training"},
            }
        ],
        "nextCursor": "cursor_page_2",
    }
    node_page_2 = {
        "items": [
            {
                "nodeId": NODE_ID_02,
                "hostname": "worker-lost-page2",
                "osType": "windows",
                "osVersion": "Windows 11 24H2",
                "agentVersion": "0.1.0",
                "status": "lost",
                "enrolledAt": enrolled,
                "lastHeartbeatAt": stale_hb,
                "heartbeatSequence": 7,
                "labels": {"pool": "training"},
            }
        ],
        "nextCursor": None,
    }
    node_detail_01 = {
        "node": node_page_1["items"][0],
        "capabilities": [
            {
                "capabilityId": "cap_contract_cpu_01",
                "kind": "cpu",
                "deviceIndex": None,
                "vendor": "AMD",
                "model": "EPYC 9124",
                "totalQuantity": 16,
                "unit": "cores",
                "divisible": True,
            },
            {
                "capabilityId": "cap_contract_gpu_01",
                "kind": "gpu",
                "deviceIndex": 0,
                "vendor": "NVIDIA",
                "model": "L40S",
                "totalQuantity": 2,
                "unit": "devices",
                "divisible": False,
            },
        ],
    }
    node_resource_usage_01 = {
        "source": "execution-kernel",
        "nodeId": NODE_ID_01,
        "stateAsOf": hb,
        "resources": [
            {
                "resourceId": "res_00000000000000000000000001",
                "kind": "cpu",
                "unit": "millicores",
                "capacity": 16000,
                "offered": 12000,
                "reserved": 4000,
                "spare": 8000,
                "measured": True,
                "observedAt": hb,
            },
            {
                "resourceId": "res_00000000000000000000000002",
                "kind": "gpu",
                "unit": "devices",
                "capacity": 2,
                "offered": 1,
                "reserved": None,
                "spare": None,
                "measured": False,
                "observedAt": None,
            },
        ],
    }
    pool_capacity = {
        "poolId": "pool-default",
        "name": "Training",
        "memberCount": 2,
        "activeMemberCount": 1,
        "totalOffered": {"cpuMillicores": 12000, "ramBytes": 64 * GIB, "gpuDevices": 2},
        "largestSingleNode": {"cpuMillicores": 12000, "ramBytes": 64 * GIB, "gpuDevices": 2},
        "spareNow": {"cpuMillicores": 8000, "ramBytes": 40 * GIB, "gpuDevices": 1},
        "unmeasuredNodes": [NODE_ID_02],
        "nodes": [
            {
                "nodeId": NODE_ID_01,
                "hostname": "worker-contract-01",
                "offered": {"cpuMillicores": 12000, "ramBytes": 64 * GIB, "gpuDevices": 2},
                "used": {"cpuMillicores": 4000, "ramBytes": 24 * GIB, "gpuDevices": 1},
                "spare": {"cpuMillicores": 8000, "ramBytes": 40 * GIB, "gpuDevices": 1},
                "measured": True,
            },
            {
                "nodeId": NODE_ID_02,
                "hostname": "worker-lost-page2",
                "offered": {"cpuMillicores": 0, "ramBytes": 0, "gpuDevices": 0},
                "used": {"cpuMillicores": 0, "ramBytes": 0, "gpuDevices": 0},
                "spare": {"cpuMillicores": 0, "ramBytes": 0, "gpuDevices": 0},
                "measured": False,
            },
        ],
        "units": {"cpu": "millicores", "ram": "bytes", "disk": "bytes", "gpu": "devices"},
        "note": "Total is the pool sum; a single task is limited by largestSingleNode.",
    }
    storage_contributions = {
        "items": [
            {
                "contributionId": "sc_vf02_001",
                "nodeId": NODE_ID_01,
                "declaredPath": "D:\\SaintVision\\Datasets",
                "normalizedPath": "D:/SaintVision/Datasets",
                "mode": "read_write",
                "status": "active",
                "capacityBytes": 2048 * GIB,
                "availableBytes": 1536 * GIB,
                "registeredAt": enrolled,
            }
        ],
        "nextCursor": None,
    }
    storage_locations = {
        "items": [
            {
                "locationId": "loc_vf02_001",
                "contributionId": "sc_vf02_001",
                "uri": "inv://vf02/datasets/pacs-cohort-v1",
                "kind": "dataset",
                "relativePath": "pacs-cohort-v1",
                "byteSize": 512 * GIB,
                "checksumSha256": "a" * 64,
                "ready": True,
                "verifiedAt": hb,
                "retentionPinnedUntil": None,
            }
        ],
        "nextCursor": None,
    }
    discovery_candidates = {
        "items": [
            {
                "announcementId": "ann_vf02_cand_01",
                "instanceId": "inst_vf02_cand_01",
                "sourceIp": "192.0.2.99",
                "claimedHostname": "Node-06-PendingEdge",
                "claimedOsType": "linux",
                "claimedCpuCores": 16,
                "claimedRamBytes": 64 * GIB,
                "claimedGpuCount": 1,
                "firstSeenAt": stale_hb,
                "lastSeenAt": hb,
                "announceCount": 2,
                "stale": False,
                "state": "candidate",
                "verified": False,
            }
        ],
        "note": "All claimed* values are self-reported by the machine and unverified.",
    }
    projects_list = {
        "projects": [
            {
                "projectId": PROJECT_ID,
                "code": "vf02-fleet",
                "displayName": "VF-GM-02 Canonical Fleet",
                "status": "active",
                "memberCount": 2,
                "createdAt": enrolled,
                "kernelLinked": True,
                "kernelEnabled": True,
                "kernelNote": "Synthetic test project linked for browser contract harness.",
                "roleCode": "owner",
                "canRequest": True,
                "canApprove": True,
            }
        ],
        "count": 1,
    }
    workspaces_list = {"projectId": PROJECT_ID, "workspaces": [], "count": 0}
    runs_page = {
        "items": [
            {
                "runId": RUN_ID,
                "tenantId": "00000000-0000-4000-8000-000000000041",
                "projectId": PROJECT_ID,
                "state": "awaiting_approval",
                "version": 1,
                "attempt": 1,
            }
        ],
        "nextCursor": None,
    }
    return {
        "node_page_1": node_page_1,
        "node_page_2": node_page_2,
        "node_detail_01": node_detail_01,
        "node_resource_usage_01": node_resource_usage_01,
        "pool_capacity": pool_capacity,
        "storage_contributions": storage_contributions,
        "storage_locations": storage_locations,
        "discovery_candidates": discovery_candidates,
        "projects_list": projects_list,
        "workspaces_list": workspaces_list,
        "runs_page": runs_page,
    }


def _build_cert_observation(
    project_id: str,
    node_ids: list[str],
    mode: str = "ok",
) -> dict[str, Any]:
    now_utc = datetime.datetime.now(datetime.timezone.utc).replace(microsecond=0)
    if mode == "renewal-window":
        earliest = now_utc + datetime.timedelta(hours=12)
        state = "renewal-window"
    else:
        earliest = now_utc + datetime.timedelta(days=30)
        state = "ok"
    renewal_starts = earliest - datetime.timedelta(days=2)
    seconds = int((earliest - now_utc).total_seconds())
    return {
        "source": "execution-kernel",
        "scope": "project-node-certificates",
        "projectId": project_id,
        "observedAt": _iso_utc(now_utc),
        "complete": True,
        "items": [
            {
                "nodeId": nid,
                "channelEnabled": True,
                "certificateNotAfter": _iso_utc(earliest),
            }
            for nid in node_ids
        ],
        "trust": {
            "state": state,
            "earliestCertificateNotAfter": _iso_utc(earliest),
            "renewalWindowStartsAt": _iso_utc(renewal_starts),
            "secondsUntilEarliestExpiry": seconds,
        },
    }


def _validate_all_canonical_fixtures(fixtures: dict[str, Any]) -> list[str]:
    reg = _build_schema_registry()
    validated: list[str] = []
    validated.append(_validate_contract(reg, CONTRACTS_DIR / "node-page-response.schema.json", fixtures["node_page_1"]))
    validated.append(_validate_contract(reg, CONTRACTS_DIR / "node-page-response.schema.json", fixtures["node_page_2"]))
    validated.append(_validate_contract(reg, CONTRACTS_DIR / "node-detail-response.schema.json", fixtures["node_detail_01"]))
    validated.append(_validate_contract(reg, CORE_SCHEMA_PATH, fixtures["node_resource_usage_01"], "NodeResourceUsageResponse"))
    validated.append(_validate_contract(reg, CONTRACTS_DIR / "pool-capacity-response.schema.json", fixtures["pool_capacity"]))
    validated.append(_validate_contract(reg, CONTRACTS_DIR / "contribution-page-response.schema.json", fixtures["storage_contributions"]))
    validated.append(_validate_contract(reg, CONTRACTS_DIR / "data-location-page-response.schema.json", fixtures["storage_locations"]))
    validated.append(_validate_contract(reg, CONTRACTS_DIR / "discovery-candidates-response.schema.json", fixtures["discovery_candidates"]))
    validated.append(_validate_contract(reg, CONTRACTS_DIR / "project-list-response.schema.json", fixtures["projects_list"]))
    validated.append(_validate_contract(reg, CONTRACTS_DIR / "project-workspaces-response.schema.json", fixtures["workspaces_list"]))
    validated.append(_validate_contract(reg, CORE_SCHEMA_PATH, fixtures["runs_page"], "ControlRunPage"))
    cert_ok = _build_cert_observation(PROJECT_ID, [NODE_ID_01, NODE_ID_02], "ok")
    cert_rw = _build_cert_observation(PROJECT_ID, [NODE_ID_01, NODE_ID_02], "renewal-window")
    validated.append(_validate_contract(reg, CORE_SCHEMA_PATH, cert_ok, "ProjectNodeCertificateObservationResponse"))
    validated.append(_validate_contract(reg, CORE_SCHEMA_PATH, cert_rw, "ProjectNodeCertificateObservationResponse"))
    return sorted(set(validated))


def _build_legacy_enriched_pages(now_utc: datetime.datetime) -> tuple[dict[str, Any], dict[str, Any]]:
    """Explicitly non-canonical legacy enriched rows (tested separately for compatibility)."""
    hb = _iso_utc(now_utc - datetime.timedelta(seconds=3))
    stale_hb = _iso_utc(now_utc - datetime.timedelta(minutes=20))
    cert_far = _iso_utc(now_utc + datetime.timedelta(days=30))
    page_1 = {
        "items": [
            {
                "nodeId": NODE_ID_01,
                "hostname": "Node-01-WinGPU",
                "ipAddress": "10.42.0.11",
                "status": "online",
                "osType": "windows",
                "cpuCores": 16,
                "cpuUsagePercent": 25,
                "memoryTotalBytes": 64 * GIB,
                "memoryUsedBytes": 24 * GIB,
                "allocatableCores": 12,
                "allocatableMemoryBytes": 40 * GIB,
                "schedulable": True,
                "observationOnly": False,
                "killSwitchEngaged": False,
                "isDraining": False,
                "gpuName": "NVIDIA RTX 4090",
                "gpuCount": 1,
                "gpuVramTotalBytes": 24 * GIB,
                "gpuVramUsedBytes": 8 * GIB,
                "storageTotalBytes": 2048 * GIB,
                "storageUsedBytes": 512 * GIB,
                "lastHeartbeatAt": hb,
                "certificateNotAfter": cert_far,
            },
            {
                "nodeId": NODE_ID_02,
                "hostname": "Node-02-LinuxGPU",
                "ipAddress": "10.42.0.12",
                "status": "online",
                "osType": "linux",
                "cpuCores": 24,
                "cpuUsagePercent": 50,
                "memoryTotalBytes": 128 * GIB,
                "memoryUsedBytes": 64 * GIB,
                "allocatableCores": 20,
                "allocatableMemoryBytes": 96 * GIB,
                "schedulable": True,
                "observationOnly": False,
                "killSwitchEngaged": False,
                "isDraining": False,
                "gpuName": "NVIDIA L40S",
                "gpuCount": 2,
                "gpuVramTotalBytes": 96 * GIB,
                "gpuVramUsedBytes": 32 * GIB,
                "storageTotalBytes": 4096 * GIB,
                "storageUsedBytes": 1024 * GIB,
                "lastHeartbeatAt": hb,
                "certificateNotAfter": cert_far,
            },
            {
                "nodeId": NODE_ID_03,
                "hostname": "Node-03-LinuxCPU",
                "ipAddress": "10.42.0.13",
                "status": "online",
                "osType": "linux",
                "cpuCores": 8,
                "cpuUsagePercent": 25,
                "memoryTotalBytes": 32 * GIB,
                "memoryUsedBytes": 8 * GIB,
                "allocatableCores": 6,
                "allocatableMemoryBytes": 24 * GIB,
                "schedulable": True,
                "observationOnly": False,
                "killSwitchEngaged": False,
                "isDraining": False,
                "gpuCount": 0,
                "storageTotalBytes": 1024 * GIB,
                "storageUsedBytes": 256 * GIB,
                "lastHeartbeatAt": hb,
                "certificateNotAfter": cert_far,
            },
            {
                "nodeId": NODE_ID_04,
                "hostname": "Node-04-ObserveBuild",
                "ipAddress": "192.168.45.225",
                "status": "online",
                "osType": "linux",
                "cpuCores": 16,
                "cpuUsagePercent": 50,
                "memoryTotalBytes": 64 * GIB,
                "memoryUsedBytes": 32 * GIB,
                "allocatableCores": 14,
                "allocatableMemoryBytes": 48 * GIB,
                "schedulable": False,
                "observationOnly": True,
                "killSwitchEngaged": False,
                "isDraining": False,
                "gpuCount": 0,
                "storageTotalBytes": 2048 * GIB,
                "storageUsedBytes": 1024 * GIB,
                "lastHeartbeatAt": hb,
                "certificateNotAfter": cert_far,
            },
        ],
        "nextCursor": "enriched_page_2",
    }
    # Put the lost node on page 2 to verify paginated lost-node visibility & schedulable clamping
    page_2 = {
        "items": [
            {
                "nodeId": NODE_ID_05,
                "hostname": "Node-05-WinLost",
                "ipAddress": "10.42.0.15",
                "status": "lost",
                "osType": "windows",
                "cpuCores": 12,
                "cpuUsagePercent": 100,
                "memoryTotalBytes": 32 * GIB,
                "memoryUsedBytes": 32 * GIB,
                "allocatableCores": 10,
                "allocatableMemoryBytes": 24 * GIB,
                "schedulable": False,
                "observationOnly": False,
                "killSwitchEngaged": False,
                "isDraining": False,
                "gpuCount": 0,
                "storageTotalBytes": 1024 * GIB,
                "storageUsedBytes": 512 * GIB,
                "lastHeartbeatAt": stale_hb,
                "certificateNotAfter": cert_far,
            }
        ],
        "nextCursor": None,
    }
    return page_1, page_2


def _is_gateway_healthz_url(url: str) -> bool:
    parsed = urllib.parse.urlsplit(url)
    return parsed.path == "/gateway-healthz" or parsed.path.startswith("/gateway-healthz/")


def _assert_no_unexpected_gateway_healthz_requests(violations: list[dict[str, Any]]) -> None:
    assert len(violations) == 0, f"Unexpected gateway-healthz requests: {violations}"


def _install_local_gateway_healthz_route(
    page: Page, base_url: str, violations: list[dict[str, Any]]
) -> None:
    """Fulfill only exact local-origin GET /gateway-healthz; record and reject mismatches."""
    expected_url = f"{base_url.rstrip('/')}/gateway-healthz"
    expected = urllib.parse.urlsplit(expected_url)

    def handle_gateway_healthz(route: Route) -> None:
        raw_url = route.request.url
        parsed = urllib.parse.urlsplit(raw_url)
        has_query = bool(parsed.query) or ("?" in raw_url.split("#", 1)[0])
        reasons: list[str] = []
        if route.request.method != "GET":
            reasons.append("method")
        if (
            parsed.scheme.lower() != expected.scheme.lower()
            or (parsed.hostname or "").lower() != (expected.hostname or "").lower()
            or parsed.port != expected.port
            or parsed.username is not None
            or parsed.password is not None
        ):
            reasons.append("origin")
        if parsed.path != expected.path:
            reasons.append("path")
        if has_query:
            reasons.append("query")
        if not reasons:
            route.fulfill(
                status=200,
                content_type="application/json",
                headers={"Cache-Control": "no-store"},
                body=json.dumps({"status": "ok"}),
            )
            return
        host = (parsed.hostname or "").lower()
        if ":" in host:
            host = f"[{host}]"
        port_suffix = f":{parsed.port}" if parsed.port is not None else ""
        redacted_origin = f"{parsed.scheme.lower()}://{host}{port_suffix}" if parsed.scheme else host
        violations.append(
            {
                "method": route.request.method,
                "origin": redacted_origin,
                "pathCategory": "exact" if parsed.path == expected.path else "subpath",
                "hasQuery": has_query,
                "hasCredentials": parsed.username is not None or parsed.password is not None,
                "reasons": reasons,
            }
        )
        route.abort("blockedbyclient")

    page.route(_is_gateway_healthz_url, handle_gateway_healthz)


def _install_contract_routes(
    page: Page,
    state: dict[str, Any],
    base_url: str,
    healthz_violations: list[dict[str, Any]],
) -> None:
    fixtures = state["fixtures"]

    def _json_response(route: Route, body: Any, status: int = 200) -> None:
        route.fulfill(
            status=status,
            content_type="application/json",
            body=json.dumps(body),
        )

    def handle_oauth(route: Route) -> None:
        if "/oauth/token" in route.request.url:
            _json_response(
                route,
                {
                    "access_token": _make_jwt(),
                    "token_type": "Bearer",
                    "expires_in": 3600,
                },
            )
            return
        route.continue_()

    def handle_v1(route: Route) -> None:
        req_url = route.request.url
        if "/v1/" not in req_url:
            route.continue_()
            return
        parsed = urllib.parse.urlparse(req_url)
        path = parsed.path
        qs = urllib.parse.parse_qs(parsed.query)
        cursor = qs.get("cursor", [None])[0]
        hit = f"{path}?cursor={cursor}" if cursor else path
        state["api_hits"].append(hit)

        if path == "/v1/health":
            _json_response(route, {"status": "ok"})
            return
        if path == "/v1/session":
            _json_response(
                route,
                {
                    "subjectId": "oidc:" + ("a" * 64),
                    "tenantId": "ten_vf02_lab",
                    "expiresAt": int(time.time()) + 3000,
                },
            )
            return
        if path == "/v1/projects":
            _json_response(route, fixtures["projects_list"])
            return
        if path == f"/v1/projects/{PROJECT_ID}/nodes":
            if state.get("project_nodes_404"):
                _json_response(
                    route,
                    {"type": "about:blank", "title": "Not Found", "status": 404, "detail": "Not Found"},
                    status=404,
                )
                return
            if state.get("nodes_page1_500") and cursor is None:
                _json_response(route, {"detail": "Synthetic 500 project nodes outage"}, status=500)
                return
            if state.get("nodes_page2_500") and cursor is not None:
                _json_response(route, {"detail": "Synthetic 500 pagination page-2 outage"}, status=500)
                return
            if cursor is None:
                _json_response(route, state["node_page_1"])
            else:
                _json_response(route, state["node_page_2"])
            return
        if path == "/v1/nodes":
            if state.get("nodes_page1_500") and cursor is None:
                _json_response(route, {"detail": "Synthetic 500 inventory outage"}, status=500)
                return
            if state.get("nodes_page2_500") and cursor is not None:
                _json_response(route, {"detail": "Synthetic 500 inventory page-2 outage"}, status=500)
                return
            if cursor is None:
                _json_response(route, state["node_page_1"])
            else:
                _json_response(route, state["node_page_2"])
            return
        if path == f"/v1/projects/{PROJECT_ID}/node-certificates":
            obs = _build_cert_observation(PROJECT_ID, state["cert_node_ids"], mode=state.get("trust_mode", "ok"))
            _json_response(route, obs)
            return
        if path == f"/v1/projects/{PROJECT_ID}/runs":
            _json_response(route, fixtures["runs_page"])
            return
        if path == f"/v1/projects/{PROJECT_ID}/approvals":
            _json_response(route, {"items": [], "nextCursor": None})
            return
        if path == f"/v1/projects/{PROJECT_ID}/workspaces":
            _json_response(route, fixtures["workspaces_list"])
            return
        if path.startswith(f"/v1/projects/{PROJECT_ID}/nodes/") and path.endswith("/resource-usage"):
            _json_response(route, fixtures["node_resource_usage_01"])
            return
        if path == "/v1/storage/contributions":
            _json_response(route, fixtures["storage_contributions"])
            return
        if path == "/v1/storage/locations":
            _json_response(route, fixtures["storage_locations"])
            return
        if path.startswith("/v1/pools/") and path.endswith("/capacity"):
            _json_response(route, fixtures["pool_capacity"])
            return
        if path.startswith("/v1/nodes/") and path.count("/") == 3:
            _json_response(route, fixtures["node_detail_01"])
            return
        if path == "/v1/discovery/candidates":
            _json_response(route, fixtures["discovery_candidates"])
            return
        _json_response(route, {"items": [], "nextCursor": None})

    page.route("**/oauth/**", handle_oauth)
    page.route("**/v1/**", handle_v1)
    _install_local_gateway_healthz_route(page, base_url, healthz_violations)
    page.route("**/favicon.ico", lambda r: r.fulfill(status=204, body=""))


def _authenticate_product_entry(page: Page, base_url: str) -> None:
    cfg = {
        "clientId": "saintvision-vf02",
        "scope": "inv.api",
        "idpAuthorizeUrl": f"{base_url}/oauth/authorize",
        "idpTokenUrl": f"{base_url}/oauth/token",
        "redirectUri": f"{base_url}/callback",
    }
    tx = {
        "state": "vf-gm-02-state",
        "verifier": "v" * 48,
        "createdAt": int(time.time() * 1000) - 1000,
        "redirectUri": f"{base_url}/callback",
        "config": cfg,
        "returnUrl": "/studio",
    }
    page.add_init_script(
        f"""
        window.__SAINTVISION_CONFIG__ = {json.dumps(cfg)};
        if (!sessionStorage.getItem('vf02_tx_seeded')) {{
          sessionStorage.setItem('saintvision.oauth.transaction', {json.dumps(json.dumps(tx))});
          sessionStorage.setItem('vf02_tx_seeded', '1');
        }}
        """
    )
    page.goto(f"{base_url}/callback?code=vf-gm-02-code&state=vf-gm-02-state", wait_until="domcontentloaded")
    page.locator('[data-testid="header-tab-fabric"]').wait_for(state="visible", timeout=20000)


def _open_fabric_tab(page: Page) -> None:
    fabric_tab = page.locator('[data-testid="header-tab-fabric"]')
    fabric_tab.focus()
    page.keyboard.press("Enter")
    page.locator('[data-testid="resource-explorer-root"]').wait_for(state="visible", timeout=15000)


def _open_web_desktop(page: Page) -> None:
    btn = page.locator('button[aria-label="Web Desktop으로 전환"]')
    btn.focus()
    page.keyboard.press("Enter")
    page.locator('[data-testid="resource-explorer-root"]').wait_for(state="visible", timeout=15000)


def _check_9pt_hits(page: Page, selectors: list[str]) -> dict[str, Any]:
    return page.evaluate(
        """(selectors) => {
          const out = {};
          let totalPts = 0;
          let hitPts = 0;
          for (const sel of selectors) {
            const el = document.querySelector(sel);
            if (!el) {
              out[sel] = { found: false, hits: 0, total: 9 };
              continue;
            }
            el.scrollIntoView({ block: 'center', inline: 'nearest' });
            const rect = el.getBoundingClientRect();
            const xs = [rect.left + rect.width * 0.2, rect.left + rect.width * 0.5, rect.left + rect.width * 0.8];
            const ys = [rect.top + rect.height * 0.25, rect.top + rect.height * 0.5, rect.top + rect.height * 0.75];
            let hits = 0;
            for (const x of xs) {
              for (const y of ys) {
                totalPts++;
                const top = document.elementFromPoint(x, y);
                if (top && (top === el || el.contains(top))) {
                  hits++;
                  hitPts++;
                }
              }
            }
            out[sel] = { found: true, hits, total: 9, width: Math.round(rect.width), height: Math.round(rect.height) };
          }
          return { details: out, hitPoints: hitPts, totalPoints: totalPts };
        }""",
        selectors,
    )


def _measure_contrast(page: Page, selectors: list[str]) -> list[dict[str, Any]]:
    return page.evaluate(
        """(selectors) => {
          function parseRgb(str) {
            const m = str && str.match(/rgba?\\((\\d+),\\s*(\\d+),\\s*(\\d+)(?:,\\s*([\\d.]+))?\\)/);
            if (!m) return null;
            return { r: +m[1], g: +m[2], b: +m[3], a: m[4] === undefined ? 1 : +m[4] };
          }
          function effectiveBg(el) {
            let cur = el;
            while (cur) {
              const c = parseRgb(getComputedStyle(cur).backgroundColor);
              if (c && c.a > 0.05) return c;
              cur = cur.parentElement;
            }
            return { r: 255, g: 255, b: 255, a: 1 };
          }
          function lum(c) {
            const ch = [c.r, c.g, c.b].map(v => {
              const n = v / 255;
              return n <= 0.04045 ? n / 12.92 : Math.pow((n + 0.055) / 1.055, 2.4);
            });
            return 0.2126 * ch[0] + 0.7152 * ch[1] + 0.0722 * ch[2];
          }
          function ratio(c1, c2) {
            const l1 = lum(c1), l2 = lum(c2);
            return Math.round(((Math.max(l1, l2) + 0.05) / (Math.min(l1, l2) + 0.05)) * 100) / 100;
          }
          const rows = [];
          for (const sel of selectors) {
            const el = document.querySelector(sel);
            if (!el) continue;
            const cs = getComputedStyle(el);
            const fg = parseRgb(cs.color);
            const bg = effectiveBg(el);
            if (!fg || !bg) continue;
            rows.push({
              selector: sel,
              fg: cs.color,
              bg: `rgb(${bg.r}, ${bg.g}, ${bg.b})`,
              contrastRatio: ratio(fg, bg),
            });
          }
          return rows;
        }""",
        selectors,
    )


def _measure_desktop_window_geometry(page: Page) -> dict[str, Any]:
    return page.evaluate(
        """() => {
          const root = document.querySelector('[data-testid="resource-explorer-root"]');
          const win = document.querySelector('[role="dialog"][aria-label*="내 컴퓨터"]')
            || (root ? root.closest('[role="dialog"]') : null);
          const rect = win ? win.getBoundingClientRect() : null;
          return {
            windowFound: !!win,
            windowX: rect ? Math.round(rect.left) : null,
            windowY: rect ? Math.round(rect.top) : null,
            windowWidth: rect ? Math.round(rect.width) : null,
            windowRight: rect ? Math.round(rect.right) : null,
            innerWidth: window.innerWidth,
            innerHeight: window.innerHeight,
            windowFitsViewport: rect ? (rect.left >= -1 && rect.right <= window.innerWidth + 1) : false,
            rootScrollWidth: root ? root.scrollWidth : -1,
            rootClientWidth: root ? root.clientWidth : -1,
            desktopDocScrollWidth: document.documentElement.scrollWidth,
            desktopScrollLeft: document.documentElement.scrollLeft || window.scrollX || 0,
          };
        }"""
    )


def run_verification(require_mobile_desktop_window_fit: bool = False, run_context: str = "") -> dict[str, Any]:
    from playwright.sync_api import sync_playwright

    provenance = _git_provenance(run_context)
    now_utc = datetime.datetime.now(datetime.timezone.utc)
    fixtures = _build_canonical_fixtures(now_utc)
    validated_schemas = _validate_all_canonical_fixtures(fixtures)
    enriched_page_1, enriched_page_2 = _build_legacy_enriched_pages(now_utc)

    port = _free_port()
    base_url = f"http://127.0.0.1:{port}"
    npm_cmd = "npm.cmd" if os.name == "nt" else "npm"
    vite_proc = subprocess.Popen(
        [npm_cmd, "run", "dev", "--", "--host", "127.0.0.1", "--port", str(port), "--strictPort"],
        cwd=str(WEB_DIR),
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )

    primary_console_errors: list[str] = []
    primary_page_errors: list[str] = []
    unexpected_healthz_requests: list[dict[str, Any]] = []
    results: dict[str, Any] = {
        "schemaValidation": {
            "passed": True,
            "validator": "jsonschema.Draft202012Validator",
            "validatedSchemas": validated_schemas,
        }
    }

    try:
        _wait_http(f"{base_url}/index.html", timeout_s=45.0)
        with sync_playwright() as p:
            browser = _launch_browser(p)

            # ==================================================================
            # SCENARIO 1: Canonical Schema-Valid Paginated Resource Contracts
            # ==================================================================
            ctx1: BrowserContext = browser.new_context(viewport={"width": 1440, "height": 900})
            page1 = ctx1.new_page()
            # Filter out expected 404 console error only from the documented project-nodes fallback route
            page1.on(
                "console",
                lambda msg: primary_console_errors.append(msg.text)
                if msg.type == "error" and "404" not in msg.text
                else None,
            )
            page1.on("pageerror", lambda err: primary_page_errors.append(str(err)))

            state1: dict[str, Any] = {
                "fixtures": fixtures,
                "project_nodes_404": True,
                "node_page_1": fixtures["node_page_1"],
                "node_page_2": fixtures["node_page_2"],
                "cert_node_ids": [NODE_ID_01, NODE_ID_02],
                "trust_mode": "ok",
                "api_hits": [],
            }
            _install_contract_routes(page1, state1, base_url, unexpected_healthz_requests)
            _authenticate_product_entry(page1, base_url)
            _open_fabric_tab(page1)

            # Both paginated nodes (page 1 active + page 2 lost) must render
            page1.locator(f'[data-testid="node-card-{NODE_ID_01}"]').wait_for(state="visible", timeout=15000)
            page1.locator(f'[data-testid="node-card-{NODE_ID_02}"]').wait_for(state="visible", timeout=15000)
            assert "/v1/nodes" in state1["api_hits"], f"Missing page 1 /v1/nodes hit: {state1['api_hits']}"
            assert "/v1/nodes?cursor=cursor_page_2" in state1["api_hits"], f"Missing page 2 cursor hit: {state1['api_hits']}"

            # Missing telemetry on canonical NodePageResponse MUST render unknown labels, NOT measured 0 / 0 B
            vcpu_card = page1.locator('[data-testid="logical-vcpu-card"]').inner_text()
            vcpu_alloc = page1.locator('[data-testid="logical-vcpu-allocatable"]').inner_text().strip()
            ram_card = page1.locator('[data-testid="logical-ram-card"]').inner_text()
            ram_alloc = page1.locator('[data-testid="logical-ram-allocatable"]').inner_text().strip()
            gpu_card = page1.locator('[data-testid="logical-gpu-card"]').inner_text()
            gpu_vram = page1.locator('[data-testid="logical-gpu-vram"]').inner_text().strip()
            worker1_cpu = page1.locator(f'[data-testid="node-cpu-{NODE_ID_01}"]').inner_text().strip()
            lost2_card = page1.locator(f'[data-testid="node-card-{NODE_ID_02}"]').inner_text()
            trust_badge = page1.locator('[data-testid="trust-status-badge"]').inner_text().strip()

            assert "용량 미확인" in vcpu_card and vcpu_alloc == "미확인", f"Unexpected canonical vCPU: {vcpu_card}"
            assert "용량 미확인" in ram_card and ram_alloc == "미확인", f"Unexpected canonical RAM: {ram_card}"
            assert "장치 미확인" in gpu_card and "없음 (0장)" not in gpu_card, f"Unexpected canonical GPU: {gpu_card}"
            assert gpu_vram == "미확인", f"Expected GPU VRAM '미확인', got: {gpu_vram}"
            assert worker1_cpu == "CPU: 용량 미확인 (가용 미확인)", f"Unexpected worker1 CPU: {worker1_cpu}"
            assert "LOST (단절)" in lost2_card and "worker-lost-page2" in lost2_card
            assert "인증서 정상" in trust_badge

            # WAI-ARIA roving tablist across all 5 canonical API tabs
            page1.locator("#tab-overview").focus()
            tab_checks = [
                ("ArrowRight", "storage", "sc_vf02_001"),
                ("ArrowRight", "pools", "worker-contract-01"),
                ("ArrowRight", "nodes", "execution-kernel"),
                ("ArrowRight", "discovery", "Node-06-PendingEdge"),
                ("Home", "overview", "worker-contract-01"),
            ]
            tab_log: list[dict[str, Any]] = []
            for key, tab_id, expected_text in tab_checks:
                page1.keyboard.press(key)
                page1.locator(f"#tabpanel-{tab_id}").wait_for(state="visible", timeout=10000)
                page1.wait_for_function(
                    """([sel, txt]) => {
                      const el = document.querySelector(sel);
                      return !!el && el.innerText.includes(txt);
                    }""",
                    arg=[f"#tabpanel-{tab_id}", expected_text],
                    timeout=10000,
                )
                if tab_id == "pools":
                    assert "미측정 (measured: false)" in page1.locator('[data-testid="pool-node-breakdown-table"]').inner_text()
                    assert NODE_ID_02 in page1.locator('[data-testid="pool-unmeasured-nodes-notice"]').inner_text()
                if tab_id == "nodes":
                    assert "EPYC 9124" in page1.locator("#tabpanel-nodes").inner_text()
                    assert "실측 (measured)" in page1.locator('[data-testid="node-resource-row-cpu"]').inner_text()
                    assert "미측정 (unmeasured)" in page1.locator('[data-testid="node-resource-row-gpu"]').inner_text()
                tab_log.append({"key": key, "tab": tab_id, "verifiedPayloadText": expected_text})

            # Dark & Light WCAG 2.2 AA Contrast
            contrast_selectors = [
                '[data-testid="resource-explorer-root"] h1',
                '[data-testid="logical-vcpu-card"]',
                '[data-testid="fabric-disclaimer-banner"]',
                '[data-testid="trust-status-badge"]',
                '[data-testid="filter-all-btn"]',
            ]
            dark_contrast = _measure_contrast(page1, contrast_selectors)
            assert min(r["contrastRatio"] for r in dark_contrast) >= 4.5
            theme_btn = page1.locator('button[aria-label="테마 전환"]')
            theme_btn.focus()
            page1.keyboard.press("Enter")
            page1.wait_for_function("() => document.documentElement.getAttribute('data-theme') === 'light'", timeout=5000)
            light_contrast = _measure_contrast(page1, contrast_selectors)
            assert min(r["contrastRatio"] for r in light_contrast) >= 4.5
            theme_btn.focus()
            page1.keyboard.press("Enter")
            page1.wait_for_function("() => document.documentElement.getAttribute('data-theme') === 'dark'", timeout=5000)

            # Scoped Responsive Matrix: Portal Explorer Container (4 viewports x 5 tabs + 9-pt hits)
            viewports = [(1440, 900), (1280, 800), (768, 1024), (390, 844)]
            portal_matrix: dict[str, Any] = {}
            hit_selectors = [
                "#tab-overview", "#tab-storage", "#tab-pools", "#tab-nodes", "#tab-discovery",
                '[data-testid="filter-all-btn"]', '[data-testid="filter-schedulable-btn"]',
                '[data-testid="filter-gpu-btn"]', '[data-testid="filter-observe-btn"]',
                '[data-testid="liveness-sweep-btn"]',
            ]
            for vw, vh in viewports:
                page1.set_viewport_size({"width": vw, "height": vh})
                tabs_metrics: dict[str, Any] = {}
                for tid in ("overview", "storage", "pools", "nodes", "discovery"):
                    page1.locator(f"#tab-{tid}").click()
                    page1.locator(f"#tabpanel-{tid}").wait_for(state="visible", timeout=5000)
                    m = page1.evaluate(
                        """() => {
                          const root = document.querySelector('[data-testid="resource-explorer-root"]');
                          return {
                            rootScrollWidth: root ? root.scrollWidth : -1,
                            rootClientWidth: root ? root.clientWidth : -1,
                            portalDocScrollWidth: document.documentElement.scrollWidth,
                            innerWidth: window.innerWidth,
                          };
                        }"""
                    )
                    assert m["rootScrollWidth"] <= m["rootClientWidth"] + 1, f"Portal explorer overflow at {vw}x{vh} {tid}: {m}"
                    tabs_metrics[tid] = m
                page1.locator("#tab-overview").click()
                hits = _check_9pt_hits(page1, hit_selectors)
                assert hits["hitPoints"] == hits["totalPoints"], f"Occluded control at {vw}x{vh}: {hits}"
                portal_matrix[f"{vw}x{vh}"] = {
                    "containerPassed": True,
                    "scopeNote": "Measures ResourceExplorer container fit; shared Header.tsx portalDocScrollWidth reported separately.",
                    "tabOverflowMetrics": tabs_metrics,
                    "hitTestSummary": {"hitPoints": hits["hitPoints"], "totalPoints": hits["totalPoints"]},
                }

            # Switch to Web Desktop My Computer and verify BOTH paginated nodes + window geometry across viewports
            page1.set_viewport_size({"width": 1440, "height": 900})
            _open_web_desktop(page1)
            page1.locator(f'[data-testid="node-card-{NODE_ID_01}"]').wait_for(state="visible", timeout=15000)
            page1.locator(f'[data-testid="node-card-{NODE_ID_02}"]').wait_for(state="visible", timeout=15000)

            desktop_matrix: dict[str, Any] = {}
            for vw, vh in viewports:
                page1.set_viewport_size({"width": vw, "height": vh})
                page1.wait_for_timeout(150)
                geom = _measure_desktop_window_geometry(page1)
                assert geom["windowFound"], f"My Computer dialog not found at {vw}x{vh}"
                assert geom["rootScrollWidth"] <= geom["rootClientWidth"] + 1, (
                    f"My Computer ResourceExplorer overflow at {vw}x{vh}: {geom}"
                )
                if require_mobile_desktop_window_fit:
                    assert geom["windowFitsViewport"], f"My Computer window exceeds viewport at {vw}x{vh}: {geom}"
                    assert geom["desktopDocScrollWidth"] <= vw + 1, f"Desktop doc overflow at {vw}x{vh}: {geom}"
                    assert geom["desktopScrollLeft"] == 0, f"Desktop horizontal scroll at {vw}x{vh}: {geom}"
                    if vw == 390:
                        for tid in ("overview", "storage", "pools", "nodes", "discovery"):
                            page1.locator(f"#tab-{tid}").click()
                            page1.locator(f"#tabpanel-{tid}").wait_for(state="visible", timeout=5000)
                            tm = _measure_desktop_window_geometry(page1)
                            assert tm["rootScrollWidth"] <= tm["rootClientWidth"] + 1, (
                                f"Combined 390px My Computer tab={tid} overflow: {tm}"
                            )
                        page1.locator("#tab-overview").click()
                        dhits = _check_9pt_hits(
                            page1,
                            ["#tab-overview", "#tab-pools", "#tab-nodes", '[data-testid="filter-all-btn"]'],
                        )
                        assert dhits["hitPoints"] == dhits["totalPoints"], f"Occluded desktop control at 390px: {dhits}"
                        geom["mobile390AllTabsFit"] = True
                        geom["mobile390HitTestSummary"] = {"hitPoints": dhits["hitPoints"], "totalPoints": dhits["totalPoints"]}
                desktop_matrix[f"{vw}x{vh}"] = geom

            results["canonicalResourceContractScenario"] = {
                "passed": True,
                "paginatedRequestsObserved": [h for h in state1["api_hits"] if h.startswith("/v1/nodes")],
                "canonicalUnknownLabelsVerified": {
                    "vcpuAllocatable": vcpu_alloc,
                    "ramAllocatable": ram_alloc,
                    "gpuCardHasDeviceUnknown": "장치 미확인" in gpu_card,
                    "gpuVram": gpu_vram,
                    "worker1Cpu": worker1_cpu,
                },
                "page2LostNodeVisibleInPortalAndDesktop": True,
                "rovingTablistAndCanonicalApis": tab_log,
                "trustBadgeOk": trust_badge,
                "themeContrast": {
                    "darkMinRatio": min(r["contrastRatio"] for r in dark_contrast),
                    "lightMinRatio": min(r["contrastRatio"] for r in light_contrast),
                },
            }
            results["scopedResponsiveMatrix"] = {
                "portalExplorerContainer": portal_matrix,
                "webDesktopMyComputerWindow": desktop_matrix,
                "mobileDesktopWindowFitRequired": require_mobile_desktop_window_fit,
            }
            ctx1.close()

            # ==================================================================
            # SCENARIO 2: Pagination Failure + My Computer Retry (Initial & Post-Success) + Classic Portal Recovery
            # ==================================================================
            ctx2 = browser.new_context(viewport={"width": 1280, "height": 800})
            page2 = ctx2.new_page()
            sc2_page_errors: list[str] = []
            page2.on("pageerror", lambda err: sc2_page_errors.append(str(err)))

            state2: dict[str, Any] = {
                "fixtures": fixtures,
                "project_nodes_404": True,
                "nodes_page1_500": False,
                "nodes_page2_500": True,  # Page 2 fails during pagination!
                "node_page_1": fixtures["node_page_1"],
                "node_page_2": fixtures["node_page_2"],
                "cert_node_ids": [NODE_ID_01, NODE_ID_02],
                "trust_mode": "renewal-window",
                "api_hits": [],
            }
            _install_contract_routes(page2, state2, base_url, unexpected_healthz_requests)
            _authenticate_product_entry(page2, base_url)
            _open_fabric_tab(page2)

            # 2A: Classic Portal shows pagination failure (NOT partial page 1!)
            page2.locator('[data-testid="nodes-fetch-error-banner"]').wait_for(state="visible", timeout=15000)
            assert page2.locator('[data-testid^="node-card-nod_"]').count() == 0
            assert page2.locator('[data-testid="nodes-empty-state"]').count() == 0
            portal_err_vcpu = page2.locator('[data-testid="logical-vcpu-card"]').inner_text()
            assert "조회 실패" in portal_err_vcpu

            # Switch to Web Desktop while STILL in error state -> My Computer MUST show error + Retry (NOT empty-registry!)
            _open_web_desktop(page2)
            page2.locator('[data-testid="nodes-fetch-error-banner"]').wait_for(state="visible", timeout=15000)
            assert page2.locator('[data-testid="nodes-empty-state"]').count() == 0
            assert page2.locator('[data-testid="nodes-retry-btn"]').is_visible()

            # 2B: Recover via Retry button INSIDE Web Desktop My Computer
            state2["nodes_page2_500"] = False
            page2.locator('[data-testid="nodes-retry-btn"]').click()
            page2.locator(f'[data-testid="node-card-{NODE_ID_01}"]').wait_for(state="visible", timeout=15000)
            page2.locator(f'[data-testid="node-card-{NODE_ID_02}"]').wait_for(state="visible", timeout=15000)
            page2.locator('[data-testid="trust-expiry-banner"]').wait_for(state="visible", timeout=10000)
            renewal_banner = page2.locator('[data-testid="trust-expiry-banner"]').inner_text().strip()

            # 2C: Failure FOLLOWING previous success inside My Computer (5s App poll hits HTTP 500) -> Retry inside My Computer
            state2["nodes_page2_500"] = True
            page2.locator('[data-testid="nodes-fetch-error-banner"]').wait_for(state="visible", timeout=15000)
            assert page2.locator('[data-testid^="node-card-nod_"]').count() == 0
            assert page2.locator('[data-testid="nodes-empty-state"]').count() == 0
            state2["nodes_page2_500"] = False
            page2.locator('[data-testid="nodes-retry-btn"]').click()
            page2.locator(f'[data-testid="node-card-{NODE_ID_01}"]').wait_for(state="visible", timeout=15000)
            page2.locator(f'[data-testid="node-card-{NODE_ID_02}"]').wait_for(state="visible", timeout=15000)

            # 2D: Retain Classic Portal HTTP 500 -> Retry recovery
            page2.locator('[data-testid="desktop-mode-switcher"]').click()
            page2.locator('[data-testid="header-tab-fabric"]').wait_for(state="visible", timeout=10000)
            _open_fabric_tab(page2)
            state2["nodes_page1_500"] = True
            page2.locator('[data-testid="nodes-fetch-error-banner"]').wait_for(state="visible", timeout=15000)
            state2["nodes_page1_500"] = False
            page2.locator('[data-testid="nodes-retry-btn"]').click()
            page2.locator(f'[data-testid="node-card-{NODE_ID_01}"]').wait_for(state="visible", timeout=15000)
            page2.locator(f'[data-testid="node-card-{NODE_ID_02}"]').wait_for(state="visible", timeout=15000)
            assert len(sc2_page_errors) == 0, f"Page errors in recovery scenario: {sc2_page_errors}"

            results["paginationFailureAndProductRecoveryScenario"] = {
                "passed": True,
                "page2FailureSuppressedPartialInventory": True,
                "myComputerInitialErrorForwardedAndRetried": True,
                "myComputerPostSuccessFailureClearedAndRetried": True,
                "classicPortalRecoveryRetained": True,
                "renewalTrustBanner": renewal_banner,
                "pageErrors": sc2_page_errors,
            }
            ctx2.close()

            # ==================================================================
            # SCENARIO 3: Legacy Enriched Compatibility Scenario (Explicitly Separate from Canonical Schema)
            # ==================================================================
            ctx3 = browser.new_context(viewport={"width": 1280, "height": 800})
            page3 = ctx3.new_page()
            sc3_page_errors: list[str] = []
            page3.on("pageerror", lambda err: sc3_page_errors.append(str(err)))

            state3: dict[str, Any] = {
                "fixtures": fixtures,
                "project_nodes_404": False,
                "node_page_1": enriched_page_1,
                "node_page_2": enriched_page_2,
                "cert_node_ids": [NODE_ID_01, NODE_ID_02, NODE_ID_03, NODE_ID_04, NODE_ID_05],
                "trust_mode": "ok",
                "api_hits": [],
            }
            _install_contract_routes(page3, state3, base_url, unexpected_healthz_requests)
            _authenticate_product_entry(page3, base_url)
            _open_fabric_tab(page3)
            page3.locator(f'[data-testid="node-card-{NODE_ID_05}"]').wait_for(state="visible", timeout=15000)

            assert f"/v1/projects/{PROJECT_ID}/nodes?cursor=enriched_page_2" in state3["api_hits"]
            assert "76" in page3.locator('[data-testid="logical-vcpu-card"]').inner_text()
            assert page3.locator('[data-testid="logical-vcpu-allocatable"]').inner_text().strip() == "38 Cores"
            assert page3.locator('[data-testid="logical-vcpu-used"]').inner_text().strip() == "26 Cores"
            assert "320 GB" in page3.locator('[data-testid="logical-ram-card"]').inner_text()
            assert page3.locator('[data-testid="logical-ram-allocatable"]').inner_text().strip() == "160 GB"
            assert page3.locator('[data-testid="logical-ram-used"]').inner_text().strip() == "128 GB"
            assert "3" in page3.locator('[data-testid="logical-gpu-card"]').inner_text()
            assert page3.locator('[data-testid="logical-gpu-vram"]').inner_text().strip() == "120 GB"
            assert "10 TB" in page3.locator('[data-testid="logical-storage-card"]').inner_text()
            assert page3.locator(f'[data-testid="node-cpu-{NODE_ID_04}"]').inner_text().strip() == "CPU: 16C (0 가용)"
            assert page3.locator(f'[data-testid="node-cpu-{NODE_ID_05}"]').inner_text().strip() == "CPU: 12C (0 가용)"

            filter_log = []
            for mode, expected_count in [("all", 5), ("schedulable", 3), ("gpu", 2), ("observe", 1), ("all", 5)]:
                btn = page3.locator(f'[data-testid="filter-{mode}-btn"]')
                btn.focus()
                page3.keyboard.press("Enter")
                assert btn.get_attribute("aria-pressed") == "true"
                cnt = page3.locator('[data-testid^="node-card-nod_"]').count()
                assert cnt == expected_count, f"Legacy enriched filter {mode}: expected {expected_count}, got {cnt}"
                filter_log.append({"filter": mode, "ariaPressed": "true", "visibleCards": cnt})

            assert len(sc3_page_errors) == 0
            results["legacyEnrichedCompatibilityScenario"] = {
                "passed": True,
                "canonicalSchemaFixture": False,
                "label": "Non-canonical enriched compatibility projection (separate from canonical NodePageResponse)",
                "paginatedPage2LostNodeVisibleAndClampedToZero": True,
                "totalCores": 76,
                "schedulableCores": 38,
                "usedCores": "26 Cores",
                "totalRamGb": 320,
                "schedulableRamGb": 160,
                "independentGpus": 3,
                "totalVramGb": 120,
                "totalStorageTb": 10,
                "filterTransitions": filter_log,
            }
            ctx3.close()
            browser.close()
    finally:
        vite_proc.terminate()
        try:
            vite_proc.wait(timeout=5)
        except Exception:  # noqa: BLE001
            vite_proc.kill()

    _assert_no_unexpected_gateway_healthz_requests(unexpected_healthz_requests)
    assert len(primary_console_errors) == 0, f"Primary scenario console errors: {primary_console_errors}"
    assert len(primary_page_errors) == 0, f"Primary scenario page errors: {primary_page_errors}"

    return {
        "schemaVersion": "2.0.0",
        "cardId": "VF-GM-02",
        "title": "My Computer / Resource Explorer (Schema-Validated Resource Contract & Pagination Browser Evidence)",
        "generatedAtUtc": datetime.datetime.now(datetime.timezone.utc).isoformat(),
        "status": "PASS_MOCK_CONTRACT_BROWSER_VERIFICATION",
        "mockContractOnly": True,
        "realUserOrHardwareAcceptance": False,
        "provenance": provenance,
        "consoleErrors": primary_console_errors,
        "pageErrors": primary_page_errors,
        "unexpectedGatewayHealthzRequests": unexpected_healthz_requests,
        "results": results,
        "outstandingManualChecks": [
            "Live 5-node physical cluster resource telemetry, node-certificate mTLS expiry, and operator portal acceptance (U1-U6).",
            "Independent Codex re-review on the updated PR 420 revision before integration merge.",
        ],
    }


def main() -> int:
    parser = argparse.ArgumentParser(description="Verify VF-GM-02 ResourceExplorer in real headless Chromium.")
    parser.add_argument("--output", type=str, default="", help="Optional JSON path to write evidence report.")
    parser.add_argument(
        "--require-mobile-desktop-window-fit",
        action="store_true",
        help="Assert Web Desktop My Computer window fits inside 390x844 viewport (use on combined PR 419 + PR 420 checkout).",
    )
    parser.add_argument("--run-context", type=str, default="", help="Optional run context label recorded in provenance.")
    args = parser.parse_args()

    report = run_verification(
        require_mobile_desktop_window_fit=args.require_mobile_desktop_window_fit,
        run_context=args.run_context,
    )
    serialized = json.dumps(report, ensure_ascii=False, indent=2)
    if args.output:
        out_path = Path(args.output)
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_text(serialized + "\n", encoding="utf-8")
        print(f"Wrote VF-GM-02 browser evidence to {out_path}")
    else:
        print(serialized)
    return 0


if __name__ == "__main__":
    sys.exit(main())
