#!/usr/bin/env python3
"""
VF-GM-04 Model Studio & Shard/Replica State Product-Entry Browser Verifier.

Exercises the actual Vite product entry point (apps/web/index.html -> main.tsx -> App.tsx
-> Web Desktop -> Model Studio / ModelStudioView + ModelStudioFabricWorkbench) authenticated
via the canonical OAuth PKCE callback with Draft 2020-12 JSON-Schema-validated kernel and
VF-CL-03 business model registry fixtures.

Verifies:
  1. ModelCommitObservation query (200), 403 AUTH-0030 permission revocation with strict single
     role="alert" and stale-manifest clearing, and clean recovery on re-query.
  2. ModelExecutionManifestObservation shard/replica observation (503 MODEL-0007 -> retry ->
     degraded materialisable=false -> recovered materialisable=true) with explicit non-authority
     notice (executionAuthorized=false, requiresExecutionRevalidation=true).
  3. ReplicaRepairPlanResponse read-only plan (503 STOR-0005 -> retry -> degraded at_risk /
     unreplicated items with repairPerformed=false honesty, plus healthy empty-items state).
  4. VF-CL-03 Import / Register / Verify / Retention-Pin / Release journey:
     - Real binary file picker (non-UTF-8 bytes FF 00 80 41, byteSize=4) computing exact raw-byte
       SHA-256 (b600fe4ff8c3ad2b50a235b441ddac056313063262356f1a008f4757b1d5f638).
     - Pre-commit 503 retry preserving exact Idempotency-Key -> 201 ModelVersionResponse draft.
     - Post-commit unchanged re-submit blocked client-side (0 extra POST / 0 spurious 409).
     - POST /verify (mvm_...), POST /retention-pin, and POST /release (409 GRAPH-0002 -> fix -> 200).
  5. Run Journey: a repeat of a failed model run through POST /v1/projects/{project}/model-runs/prepare
     (409 MODEL-0003 -> the same request once more with its Idempotency-Key -> 201 waiting for two approvals,
     start disabled, no further POST). The earlier form on /runs/{parent}/model-retries was removed in 2f8cf7ac:
     it reserved a child run that led to no approval and no start, and must not be called any more.
  6. Responsive fit (1280x800, 1440x900, and 390x844 with optional --require-mobile-desktop-window-fit)
     and Dark/Light WCAG 2.2 AA contrast (>= 4.5:1) with zero pageerrors.

NOTE: Uses synthetic fixtures only (mockContractOnly=true, realUserOrHardwareAcceptance=false).
"""

from __future__ import annotations

import argparse
import base64
import datetime
import hashlib
import json
import os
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
    from playwright.sync_api import Browser, Page, Route

if __package__:
    from .vf_browser_vite import start_vite, stop_vite
    from .vf_gm_gateway_healthz import (
        _assert_no_unexpected_gateway_healthz_requests,
        _install_local_gateway_healthz_route,
    )
else:
    from vf_browser_vite import start_vite, stop_vite
    from vf_gm_gateway_healthz import (
        _assert_no_unexpected_gateway_healthz_requests,
        _install_local_gateway_healthz_route,
    )

ROOT = Path(__file__).resolve().parent.parent
SRC_DIR = ROOT / "src"
if str(SRC_DIR) not in sys.path:
    sys.path.insert(0, str(SRC_DIR))

from saintvision.adapters.model_import import compare_declaration  # noqa: E402
from saintvision.services.replica_repair import _classify as classify_replica_health  # noqa: E402

WEB_DIR = ROOT / "apps" / "web"
CONTRACTS_DIR = ROOT / "contracts"
CORE_SCHEMA_PATH = CONTRACTS_DIR / "v1alpha1" / "core.schema.json"

PROJECT_ID = "prj_01JVFGM0400000000000000001"
TENANT_ID = "ten_01JVFGM0400000000000000001"
MODEL_ID = "mdl_01JVFGM0400000000000000001"
MODEL_VERSION = "2.1.0"
MODEL_VERSION_NEXT = "2.2.0"
MODEL_VERSION_ID = "mdv_01JVFGM0400000000000000001"
NODE_1_ID = "nod_01JVFGM0400000000000000001"
NODE_2_ID = "nod_01JVFGM0400000000000000002"
LOC_0_ID = "dtl_01JVFGM0400000000000000000"
LOC_1_ID = "dtl_01JVFGM0400000000000000001"
LOC_2_ID = "dtl_01JVFGM0400000000000000002"
LOC_HEALTHY_ID = "dtl_01JVFGM0400000000000000003"
NO_RUN_ID = "run_" + "0" * 26
RUN_PARENT_ID = "run_01JVFGM0400000000000000001"
RUN_CHILD_ID = "run_01JVFGM0400000000000000002"
LEASE_ID = "lse_01JVFGM0400000000000000001"
WORKSPACE_ID = "wsp_01JVFGM0400000000000000001"
APPROVAL_ID = "apr_01JVFGM0400000000000000001"
SUBJECT_ID = "oidc:" + "a" * 64
MEASUREMENT_ID = "mvm_01JVFGM0400000000000000001"
RECOVERY_EPOCH = "33333333-3333-4333-8333-333333333333"
TRACE_ID = "0123456789abcdef0123456789abcdef"
MANIFEST_HASH = "c" * 64
SHARD_0_SHA = "a" * 64
SHARD_1_SHA = "b" * 64

BINARY_SAMPLE_BYTES = bytes([0xFF, 0x00, 0x80, 0x41])
EXPECTED_BINARY_SHA256 = hashlib.sha256(BINARY_SAMPLE_BYTES).hexdigest()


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


def _git_provenance(run_context: str = "") -> dict[str, Any]:
    rev = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=str(ROOT), text=True).strip()
    porcelain = subprocess.check_output(["git", "status", "--porcelain"], cwd=str(ROOT), text=True).strip()
    tool_path = Path(__file__).resolve()
    prov: dict[str, Any] = {
        "sourceRevision": rev,
        "cleanCheckout": porcelain == "",
        "dirtyPaths": [line.strip() for line in porcelain.splitlines() if line.strip()],
        "toolPath": str(tool_path.relative_to(ROOT)).replace("\\", "/"),
        "toolSha256": hashlib.sha256(tool_path.read_bytes()).hexdigest(),
        "productEntryPath": (
            "apps/web/index.html -> apps/web/src/main.tsx -> apps/web/src/app/App.tsx "
            "-> DesktopShell -> ModelStudioView + ModelStudioFabricWorkbench"
        ),
    }
    if run_context:
        prov["runContext"] = run_context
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
        target = {
            "$schema": "https://json-schema.org/draft/2020-12/schema",
            "$ref": f"{schema_file.as_uri()}#/$defs/{def_name}",
        }
        label = f"{schema_file.relative_to(ROOT).as_posix()}#/$defs/{def_name}"
    else:
        target = schema_data
        label = schema_file.relative_to(ROOT).as_posix()
    validator = Draft202012Validator(target, registry=registry)
    errors = sorted(validator.iter_errors(payload), key=lambda e: list(e.path))
    if errors:
        msgs = "; ".join(f"{'.'.join(str(x) for x in e.path) or '<root>'}: {e.message}" for e in errors[:5])
        raise AssertionError(f"Schema validation failed for {label}: {msgs}")
    return label


def _problem(status: int, code: str, category: str, detail: str, retryable: bool = False) -> dict[str, Any]:
    return {
        "type": "about:blank",
        "title": "Service Unavailable" if status >= 500 else ("Conflict" if status == 409 else "Forbidden"),
        "status": status,
        "code": code,
        "category": category,
        "detail": detail,
        "retryable": retryable,
        "traceId": TRACE_ID,
        "causeRef": None,
        "evidenceId": None,
    }


def _make_fake_jwt() -> str:
    header = base64.urlsafe_b64encode(json.dumps({"alg": "HS256", "typ": "JWT"}).encode()).decode().rstrip("=")
    now = int(time.time())
    payload = (
        base64.urlsafe_b64encode(
            json.dumps(
                {
                    "sub": "usr_vfgm04_reviewer",
                    "role": "operator",
                    "tenantId": TENANT_ID,
                    "iat": now,
                    "exp": now + 3600,
                }
            ).encode()
        )
        .decode()
        .rstrip("=")
    )
    return f"{header}.{payload}.vfgm04-synthetic-sig"


def _iso_utc(dt_obj: datetime.datetime) -> str:
    return dt_obj.astimezone(datetime.timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def _build_fixtures(registry: Registry) -> dict[str, Any]:
    validated: list[str] = []
    now_utc = datetime.datetime.now(datetime.timezone.utc)
    hb = _iso_utc(now_utc - datetime.timedelta(seconds=3))
    enrolled = _iso_utc(now_utc - datetime.timedelta(days=2))
    earliest = now_utc.replace(microsecond=0) + datetime.timedelta(days=30)
    renewal_starts = earliest - datetime.timedelta(days=2)

    projects_payload = {
        "projects": [
            {
                "projectId": PROJECT_ID,
                "code": "vfgm04-model-studio",
                "displayName": "VF-GM-04 Model Studio Fleet",
                "status": "active",
                "memberCount": 2,
                "createdAt": enrolled,
                "kernelLinked": True,
                "kernelEnabled": True,
                "kernelNote": "Synthetic project for VF-GM-04 Model Studio verification.",
                "roleCode": "owner",
                "canRequest": True,
                "canApprove": True,
            }
        ],
        "count": 1,
    }
    validated.append(
        _validate_contract(registry, CONTRACTS_DIR / "project-list-response.schema.json", projects_payload)
    )

    nodes_payload = {
        "items": [
            {
                "nodeId": NODE_1_ID,
                "hostname": "Node-01-WinMain",
                "osType": "linux",
                "osVersion": "Ubuntu 24.04",
                "agentVersion": "0.1.0",
                "status": "active",
                "enrolledAt": enrolled,
                "lastHeartbeatAt": hb,
                "heartbeatSequence": 22,
                "labels": {"pool": "gpu-main"},
            },
            {
                "nodeId": NODE_2_ID,
                "hostname": "Node-02-WinWork",
                "osType": "linux",
                "osVersion": "Ubuntu 24.04",
                "agentVersion": "0.1.0",
                "status": "active",
                "enrolledAt": enrolled,
                "lastHeartbeatAt": hb,
                "heartbeatSequence": 21,
                "labels": {"pool": "gpu-work"},
            },
        ],
        "nextCursor": None,
    }
    validated.append(_validate_contract(registry, CONTRACTS_DIR / "node-page-response.schema.json", nodes_payload))

    workspaces_payload = {
        "projectId": PROJECT_ID,
        "workspaces": [
            {
                "workspaceId": WORKSPACE_ID,
                "projectId": PROJECT_ID,
                "name": "vfgm04-space",
                "status": "ready",
                "nodeId": NODE_1_ID,
                "toolName": None,
                "createdAt": _iso_utc(now_utc),
                "allowedNext": ["suspended", "deleting"],
            }
        ],
        "count": 1,
    }
    validated.append(
        _validate_contract(
            registry, CONTRACTS_DIR / "project-workspaces-response.schema.json", workspaces_payload
        )
    )

    runs_payload = {"items": [], "nextCursor": None}
    validated.append(_validate_contract(registry, CORE_SCHEMA_PATH, runs_payload, "ControlRunPage"))

    certs_payload = {
        "source": "execution-kernel",
        "scope": "project-node-certificates",
        "projectId": PROJECT_ID,
        "observedAt": _iso_utc(now_utc),
        "complete": True,
        "items": [
            {
                "nodeId": NODE_1_ID,
                "channelEnabled": True,
                "certificateNotAfter": _iso_utc(earliest),
            },
            {
                "nodeId": NODE_2_ID,
                "channelEnabled": True,
                "certificateNotAfter": _iso_utc(earliest),
            },
        ],
        "trust": {
            "state": "ok",
            "earliestCertificateNotAfter": _iso_utc(earliest),
            "renewalWindowStartsAt": _iso_utc(renewal_starts),
            "secondsUntilEarliestExpiry": int((earliest - now_utc.replace(microsecond=0)).total_seconds()),
        },
    }
    validated.append(
        _validate_contract(
            registry, CORE_SCHEMA_PATH, certs_payload, "ProjectNodeCertificateObservationResponse"
        )
    )

    commit_obs = {
        "projectId": PROJECT_ID,
        "modelId": MODEL_ID,
        "version": MODEL_VERSION,
        "manifestHash": MANIFEST_HASH,
        "sourceRunId": RUN_PARENT_ID,
        "committedAt": "2026-12-01T14:00:00Z",
        "commitRecoveryEpoch": RECOVERY_EPOCH,
        "format": "safetensors",
        "totalBytes": 8192,
        "shardCount": 2,
        "licensePolicy": "internal-medical-v1",
        "classification": "restricted",
        "committed": True,
        "currentAvailability": "unknown",
        "requiresExecutionRevalidation": True,
    }
    validated.append(_validate_contract(registry, CORE_SCHEMA_PATH, commit_obs, "ModelCommitObservation"))

    manifest_degraded = {
        "projectId": PROJECT_ID,
        "modelId": MODEL_ID,
        "version": MODEL_VERSION,
        "manifestHash": MANIFEST_HASH,
        "observedAt": "2026-12-01T14:01:00Z",
        "shards": [
            {"index": 0, "offset": 0, "byteLength": 4096, "sha256": SHARD_0_SHA},
            {"index": 1, "offset": 4096, "byteLength": 4096, "sha256": SHARD_1_SHA},
        ],
        "shardLocations": [
            {
                "shardIndex": 0,
                "locationId": LOC_0_ID,
                "locationVersion": 1,
                "readyNodes": [NODE_1_ID],
                "materialisable": True,
            },
            {
                "shardIndex": 1,
                "locationId": LOC_1_ID,
                "locationVersion": 1,
                "readyNodes": [],
                "materialisable": False,
            },
        ],
        "licensePolicy": "internal-medical-v1",
        "classification": "restricted",
        "materialisable": False,
        "executionAuthorized": False,
        "requiresExecutionRevalidation": True,
    }
    validated.append(
        _validate_contract(registry, CORE_SCHEMA_PATH, manifest_degraded, "ModelExecutionManifestObservation")
    )

    manifest_healthy = {
        **manifest_degraded,
        "observedAt": "2026-12-01T14:05:00Z",
        "shardLocations": [
            {
                "shardIndex": 0,
                "locationId": LOC_0_ID,
                "locationVersion": 1,
                "readyNodes": [NODE_1_ID, NODE_2_ID],
                "materialisable": True,
            },
            {
                "shardIndex": 1,
                "locationId": LOC_1_ID,
                "locationVersion": 1,
                "readyNodes": [NODE_2_ID],
                "materialisable": True,
            },
        ],
        "materialisable": True,
    }
    validated.append(
        _validate_contract(registry, CORE_SCHEMA_PATH, manifest_healthy, "ModelExecutionManifestObservation")
    )

    # Build repair_plan_degraded directly via canonical saintvision.services.replica_repair._classify
    # Covers all 4 states: healthy (2 ready), under_replicated (1 ready + 1 stale),
    # at_risk (0 ready + 1 corrupt), and unreplicated (0 copies total).
    desired_rf = 2
    fleet_specs = [
        {"locationId": LOC_HEALTHY_ID, "ready": 2, "unusable": {}, "sourceNodes": [NODE_1_ID, NODE_2_ID]},
        {"locationId": LOC_0_ID, "ready": 1, "unusable": {"stale": 1}, "sourceNodes": [NODE_1_ID]},
        {"locationId": LOC_1_ID, "ready": 0, "unusable": {"corrupt": 1}, "sourceNodes": []},
        {"locationId": LOC_2_ID, "ready": 0, "unusable": {}, "sourceNodes": []},
    ]
    tally = {"healthy": 0, "under_replicated": 0, "at_risk": 0, "unreplicated": 0}
    repair_items: list[dict[str, Any]] = []
    for spec in fleet_specs:
        ready = int(spec["ready"])
        unusable = dict(spec["unusable"])
        total = ready + sum(unusable.values())
        cls = classify_replica_health(ready, total, desired_rf)
        tally[cls] += 1
        if cls != "healthy":
            repair_items.append(
                {
                    "locationId": spec["locationId"],
                    "ready": ready,
                    "desired": desired_rf,
                    "deficit": max(0, desired_rf - ready),
                    "classification": cls,
                    "sourceNodes": list(spec["sourceNodes"]),
                    "unusable": unusable,
                }
            )
    assert sum(tally.values()) == len(fleet_specs)
    repair_plan_degraded = {
        "projectId": PROJECT_ID,
        "observedAt": "2026-12-01T14:02:00Z",
        "replicaFactor": desired_rf,
        "locations": len(fleet_specs),
        "healthy": tally["healthy"],
        "underReplicated": tally["under_replicated"],
        "atRisk": tally["at_risk"],
        "unreplicated": tally["unreplicated"],
        "items": repair_items,
        "truncated": False,
        "repairPerformed": False,
    }
    validated.append(
        _validate_contract(
            registry, CONTRACTS_DIR / "replica-repair-plan-response.schema.json", repair_plan_degraded
        )
    )

    repair_plan_healthy = {
        "projectId": PROJECT_ID,
        "observedAt": "2026-12-01T14:03:00Z",
        "replicaFactor": 1,
        "locations": 2,
        "healthy": 2,
        "underReplicated": 0,
        "atRisk": 0,
        "unreplicated": 0,
        "items": [],
        "truncated": False,
        "repairPerformed": False,
    }
    validated.append(
        _validate_contract(
            registry, CONTRACTS_DIR / "replica-repair-plan-response.schema.json", repair_plan_healthy
        )
    )

    readiness = {
        "projectId": PROJECT_ID,
        "workspaceId": WORKSPACE_ID,
        "canPrepare": True,
        "scope": "prepare-request-only-not-execution-approval",
        "blockedBy": [],
        "requiredApprovals": 2,
        "objectiveRequired": False,
        "profile": {
            "name": "vfgm04-profile:1",
            "nodeId": NODE_1_ID,
            "imageDigests": ["sha256:" + "d" * 64],
            "commands": ["/usr/local/bin/python3"],
            "maxCpuMillis": 1000,
            "maxMemoryBytes": 256 * 1024**2,
            "maxTimeoutSeconds": 15,
            "terminalAvailable": False,
            "terminalBlockedBy": ["terminal_disabled"],
            "renewable": False,
            "maxSnapshotBytes": 1048576,
            "maxContentBytes": 1048576,
        },
        "observedAt": _iso_utc(now_utc),
    }
    validated.append(_validate_contract(registry, CORE_SCHEMA_PATH, readiness, "WorkspaceStartReadiness"))

    # The prepare answer has no schema of its own; its run and approval have one.
    child_run = {
        "runId": RUN_CHILD_ID,
        "tenantId": TENANT_ID,
        "projectId": PROJECT_ID,
        "state": "awaiting_approval",
        "version": 2,
        "attempt": 0,
    }
    validated.append(_validate_contract(registry, CORE_SCHEMA_PATH, child_run, "ControlRunView"))
    child_run_detail = {**child_run, "resourceReleasePending": False}
    validated.append(_validate_contract(registry, CORE_SCHEMA_PATH, child_run_detail, "ControlRunDetail"))
    child_approval = {
        "approvalId": APPROVAL_ID,
        "runId": RUN_CHILD_ID,
        "projectId": PROJECT_ID,
        "requesterId": SUBJECT_ID,
        "actionDigest": "e" * 64,
        "policyVersion": "vfgm04-policy:1",
        "requiredApprovals": 2,
        "status": "pending",
        "expiresAt": _iso_utc(now_utc + datetime.timedelta(minutes=10)),
        "runVersion": 2,
        "approvedBy": [],
    }
    validated.append(_validate_contract(registry, CORE_SCHEMA_PATH, child_approval, "ApprovalView"))
    child_approvals = {"items": [child_approval], "nextCursor": None}
    validated.append(_validate_contract(registry, CORE_SCHEMA_PATH, child_approvals, "ApprovalPage"))
    retry_prepared = {
        "run": child_run,
        "approval": child_approval,
        "generation": 2,
        "nodeId": NODE_1_ID,
        "snapshotId": SHARD_0_SHA,
        "leases": [{"leaseId": LEASE_ID, "expiresAt": _iso_utc(now_utc + datetime.timedelta(minutes=5))}],
    }

    for prob in [
        _problem(403, "AUTH-0030", "AUTH", "project grant revoked", False),
        _problem(503, "MODEL-0007", "MODEL", "catalogue temporarily unavailable", True),
        _problem(503, "STOR-0005", "STOR", "storage catalogue degraded", True),
        _problem(503, "GRAPH-0003", "GRAPH", "registry writer busy", True),
        _problem(409, "GRAPH-0002", "GRAPH", "release classification mismatch", False),
        _problem(409, "MODEL-0003", "MODEL", "active retry exists", False),
    ]:
        validated.append(_validate_contract(registry, CORE_SCHEMA_PATH, prob, "ProblemDetails"))

    return {
        "projects": projects_payload,
        "nodes": nodes_payload,
        "workspaces": workspaces_payload,
        "runs": runs_payload,
        "certs": certs_payload,
        "commit_obs": commit_obs,
        "manifest_degraded": manifest_degraded,
        "manifest_healthy": manifest_healthy,
        "repair_plan_degraded": repair_plan_degraded,
        "repair_plan_healthy": repair_plan_healthy,
        "readiness": readiness,
        "child_run_detail": child_run_detail,
        "child_approvals": child_approvals,
        "retry_prepared": retry_prepared,
        "validatedSchemas": sorted(set(validated)),
    }


def _authenticate_and_open_model_studio(page: Page, base_url: str) -> None:
    cfg = {
        "clientId": "saintvision-vfgm04-check",
        "scope": "inv.api",
        "idpAuthorizeUrl": f"{base_url}/oauth/authorize",
        "idpTokenUrl": f"{base_url}/oauth/token",
        "redirectUri": f"{base_url}/callback",
    }
    tx = {
        "state": "vfgm04-state-01",
        "verifier": "f" * 48,
        "createdAt": int(time.time() * 1000) - 1000,
        "redirectUri": f"{base_url}/callback",
        "config": cfg,
        "returnUrl": "/studio",
    }
    page.add_init_script(
        f"""
        window.__SAINTVISION_CONFIG__ = {json.dumps(cfg)};
        if (!sessionStorage.getItem('vfgm04_tx_seeded')) {{
          sessionStorage.setItem('saintvision.oauth.transaction', {json.dumps(json.dumps(tx))});
          sessionStorage.setItem('vfgm04_tx_seeded', '1');
        }}
        """
    )
    page.goto(f"{base_url}/callback?code=vfgm04-code-01&state=vfgm04-state-01", wait_until="domcontentloaded")
    page.locator('button[aria-label="Web Desktop으로 전환"]').wait_for(state="visible", timeout=20000)
    page.locator('button[aria-label="Web Desktop으로 전환"]').click()
    page.locator('[data-testid="desktop-dock-tile-model-studio"]').wait_for(state="visible", timeout=15000)
    page.locator('[data-testid="desktop-taskbar"] button:has([data-testid="desktop-dock-tile-model-studio"])').click()
    page.locator('[data-testid="model-studio-fabric-workbench"]').wait_for(state="visible", timeout=15000)


def _measure_root_fit(page: Page, width: int, height: int) -> dict[str, Any]:
    page.set_viewport_size({"width": width, "height": height})
    page.wait_for_timeout(200)
    return page.evaluate(
        """() => {
          const root = document.querySelector('section[aria-label="모델 기록 조회"]');
          const wb = document.querySelector('[data-testid="model-studio-fabric-workbench"]');
          const win = root ? root.closest('[role="dialog"]') : null;
          const rRect = root ? root.getBoundingClientRect() : null;
          const wbRect = wb ? wb.getBoundingClientRect() : null;
          const wRect = win ? win.getBoundingClientRect() : null;
          return {
            viewportWidth: window.innerWidth,
            viewportHeight: window.innerHeight,
            docScrollWidth: document.documentElement.scrollWidth,
            rootClientWidth: root ? root.clientWidth : 0,
            rootScrollWidth: root ? root.scrollWidth : 0,
            rootOverflowPx: root ? Math.max(0, root.scrollWidth - root.clientWidth) : 9999,
            workbenchOverflowPx: wb ? Math.max(0, wb.scrollWidth - wb.clientWidth) : 9999,
            rootRect: rRect ? { left: rRect.left, right: rRect.right, width: rRect.width } : null,
            workbenchRect: wbRect ? { left: wbRect.left, right: wbRect.right, width: wbRect.width } : null,
            windowRect: wRect ? { left: wRect.left, right: wRect.right, width: wRect.width } : null,
          };
        }"""
    )


def _measure_contrast(page: Page) -> dict[str, Any]:
    return page.evaluate(
        """() => {
          function parseRgb(str) {
            const m = str && str.match(/rgba?\\((\\d+),\\s*(\\d+),\\s*(\\d+)(?:,\\s*([\\d.]+))?\\)/);
            if (!m) return null;
            return { r: +m[1], g: +m[2], b: +m[3], a: m[4] === undefined ? 1 : +m[4] };
          }
          function lum({ r, g, b }) {
            const c = [r, g, b].map((v) => {
              const s = v / 255;
              return s <= 0.03928 ? s / 12.92 : Math.pow((s + 0.055) / 1.055, 2.4);
            });
            return 0.2126 * c[0] + 0.7152 * c[1] + 0.0722 * c[2];
          }
          function ratio(fg, bg) {
            const l1 = lum(fg);
            const l2 = lum(bg);
            return (Math.max(l1, l2) + 0.05) / (Math.min(l1, l2) + 0.05);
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
          const root = document.querySelector('section[aria-label="모델 기록 조회"]');
          if (!root) return { checked: 0, minRatio: 0, failures: ['root-missing'] };
          const nodes = root.querySelectorAll('h2, h3, p, span, button, label, th, td, strong');
          let checked = 0;
          let minRatio = 99;
          const failures = [];
          for (const el of nodes) {
            const rect = el.getBoundingClientRect();
            if (rect.width === 0 || rect.height === 0) continue;
            const text = (el.textContent || '').trim();
            if (!text) continue;
            const style = getComputedStyle(el);
            const fg = parseRgb(style.color);
            if (!fg) continue;
            const bg = effectiveBg(el);
            const r = ratio(fg, bg);
            checked += 1;
            if (r < minRatio) minRatio = r;
            const fontSize = parseFloat(style.fontSize || '14');
            const weight = parseInt(style.fontWeight || '400', 10);
            const minReq = (fontSize >= 18.66 && weight >= 700) || fontSize >= 24 ? 3.0 : 4.5;
            if (r < minReq) {
              failures.push({
                tag: el.tagName,
                testId: el.getAttribute('data-testid'),
                text: text.slice(0, 40),
                ratio: Number(r.toFixed(2)),
                required: minReq,
              });
            }
          }
          return {
            theme: document.documentElement.getAttribute('data-theme') || 'dark',
            checked,
            minRatio: Number(minRatio.toFixed(2)),
            failures,
          };
        }"""
    )


def run_verification(
    require_mobile_desktop_window_fit: bool = False,
    run_context: str = "",
) -> dict[str, Any]:
    from playwright.sync_api import sync_playwright

    provenance = _git_provenance(run_context)
    registry = _build_schema_registry()
    fixtures = _build_fixtures(registry)
    runtime_validated_schemas: set[str] = set(fixtures["validatedSchemas"])

    port = _free_port()
    base_url = f"http://127.0.0.1:{port}"
    proc = start_vite(WEB_DIR, port)

    page_errors: list[str] = []
    unexpected_console_errors: list[str] = []
    injected_http_error_console_count = 0
    unexpected_healthz_requests: list[dict[str, Any]] = []
    state: dict[str, Any] = {
        "commitmentCalls": 0,
        "denyCommitment": False,
        "manifestCalls": 0,
        "manifestRequestedPaths": [],
        "repairPlanCalls": 0,
        "registerCalls": 0,
        "registerKeys": [],
        "verifyCalls": 0,
        "pinCalls": 0,
        "releaseCalls": 0,
        "releaseKeys": [],
        "releaseMismatchReasons": [],
        "retryCalls": 0,
        "retryKeys": [],
        "retryBodies": [],
        "removedRetryRouteCalls": 0,
    }

    try:
        _wait_http(base_url, timeout_s=45.0)
        with sync_playwright() as p:
            browser = _launch_browser(p)
            context = browser.new_context(viewport={"width": 1280, "height": 800})
            page = context.new_page()
            no_run_url = f"{base_url}/v1/projects/{PROJECT_ID}/runs/{NO_RUN_ID}/model-retry-eligibility"

            def on_console(msg: Any) -> None:
                nonlocal injected_http_error_console_count
                if msg.type != "error":
                    return
                txt = msg.text
                if "Failed to load resource: the server responded with a status of" in txt and any(
                    s in txt for s in ("403", "409", "503")
                ):
                    injected_http_error_console_count += 1
                elif (
                    txt == "Failed to load resource: the server responded with a status of 404 (Not Found)"
                    and (msg.location or {}).get("url") == no_run_url
                ):
                    # The screen asks with a run that cannot exist whether this server runs models: 404 is the yes.
                    injected_http_error_console_count += 1
                else:
                    unexpected_console_errors.append(txt)

            page.on("pageerror", lambda err: page_errors.append(str(err)))
            page.on("console", on_console)

            def handle_route(route: Route) -> None:
                req = route.request
                parsed = urllib.parse.urlparse(req.url)
                path = parsed.path
                query = urllib.parse.parse_qs(parsed.query)
                method = req.method

                if path == "/favicon.ico":
                    route.fulfill(status=204, body="")
                    return

                # OAuth PKCE flow
                if path == "/oauth/authorize":
                    redirect_uri = query.get("redirect_uri", [f"{base_url}/auth/callback"])[0]
                    st = query.get("state", ["st"])[0]
                    target = f"{redirect_uri}?code=synthetic_vfgm04_code&state={urllib.parse.quote(st)}"
                    route.fulfill(status=302, headers={"Location": target}, body="")
                    return

                if path == "/oauth/token":
                    route.fulfill(
                        status=200,
                        content_type="application/json",
                        body=json.dumps(
                            {
                                "access_token": _make_fake_jwt(),
                                "token_type": "Bearer",
                                "expires_in": 3600,
                            }
                        ),
                    )
                    return

                if path == "/v1/health" and method == "GET":
                    route.fulfill(
                        status=200,
                        content_type="application/json",
                        body=json.dumps({"status": "ok"}),
                    )
                    return

                if path == "/v1/session" and method == "GET":
                    route.fulfill(
                        status=200,
                        content_type="application/json",
                        body=json.dumps(
                            {
                                "subjectId": SUBJECT_ID,
                                "tenantId": TENANT_ID,
                                "expiresAt": int(time.time()) + 3000,
                            }
                        ),
                    )
                    return

                if path == "/v1/projects" and method == "GET":
                    route.fulfill(
                        status=200,
                        content_type="application/json",
                        body=json.dumps(fixtures["projects"]),
                    )
                    return

                if path in (f"/v1/projects/{PROJECT_ID}/nodes", "/v1/nodes") and method == "GET":
                    route.fulfill(
                        status=200,
                        content_type="application/json",
                        body=json.dumps(fixtures["nodes"]),
                    )
                    return

                if path == f"/v1/projects/{PROJECT_ID}/workspaces" and method == "GET":
                    route.fulfill(
                        status=200,
                        content_type="application/json",
                        body=json.dumps(fixtures["workspaces"]),
                    )
                    return

                if path == f"/v1/projects/{PROJECT_ID}/runs" and method == "GET":
                    route.fulfill(
                        status=200,
                        content_type="application/json",
                        body=json.dumps(fixtures["runs"]),
                    )
                    return

                if path == f"/v1/projects/{PROJECT_ID}/node-certificates" and method == "GET":
                    route.fulfill(
                        status=200,
                        content_type="application/json",
                        body=json.dumps(fixtures["certs"]),
                    )
                    return

                # 1. Commitment route
                if path == f"/v1/projects/{PROJECT_ID}/models/{MODEL_ID}/versions/{MODEL_VERSION}/commitment":
                    state["commitmentCalls"] += 1
                    if state["denyCommitment"]:
                        route.fulfill(
                            status=403,
                            content_type="application/problem+json",
                            body=json.dumps(_problem(403, "AUTH-0030", "AUTH", "project grant revoked", False)),
                        )
                        return
                    route.fulfill(
                        status=200,
                        content_type="application/json",
                        body=json.dumps(fixtures["commit_obs"]),
                    )
                    return

                # 2. Execution Manifest route
                if path == f"/v1/projects/{PROJECT_ID}/models/{MODEL_ID}/versions/{MODEL_VERSION}/execution-manifest":
                    state["manifestCalls"] += 1
                    state["manifestRequestedPaths"].append(path)
                    if state["manifestCalls"] == 1:
                        route.fulfill(
                            status=503,
                            content_type="application/problem+json",
                            body=json.dumps(
                                _problem(503, "MODEL-0007", "MODEL", "catalogue temporarily unavailable", True)
                            ),
                        )
                        return
                    payload = (
                        fixtures["manifest_degraded"]
                        if state["manifestCalls"] == 2
                        else fixtures["manifest_healthy"]
                    )
                    route.fulfill(status=200, content_type="application/json", body=json.dumps(payload))
                    return

                # 3. Replica Repair Plan route
                if path == f"/v1/projects/{PROJECT_ID}/storage/replica-repair-plan":
                    state["repairPlanCalls"] += 1
                    rf = int(query.get("replicaFactor", ["2"])[0])
                    if state["repairPlanCalls"] == 1:
                        route.fulfill(
                            status=503,
                            content_type="application/problem+json",
                            body=json.dumps(_problem(503, "STOR-0005", "STOR", "storage catalogue degraded", True)),
                        )
                        return
                    payload = fixtures["repair_plan_healthy"] if rf == 1 else fixtures["repair_plan_degraded"]
                    route.fulfill(status=200, content_type="application/json", body=json.dumps(payload))
                    return

                # 4a. VF-CL-03 Register Version
                if path == f"/v1/projects/{PROJECT_ID}/models/{MODEL_ID}/versions" and method == "POST":
                    state["registerCalls"] += 1
                    idem = req.headers.get("idempotency-key", "")
                    assert idem, "Missing Idempotency-Key on POST /versions"
                    state["registerKeys"].append(idem)
                    body = json.loads(req.post_data or "{}")
                    runtime_validated_schemas.add(
                        _validate_contract(
                            registry, CONTRACTS_DIR / "model-version-register-request.schema.json", body
                        )
                    )
                    assert body["contentSha256"] == EXPECTED_BINARY_SHA256, (
                        f"Expected raw binary SHA-256 {EXPECTED_BINARY_SHA256}, got {body['contentSha256']}"
                    )
                    assert body["byteSize"] == len(BINARY_SAMPLE_BYTES), f"Unexpected byteSize: {body['byteSize']}"
                    if state["registerCalls"] == 1:
                        route.fulfill(
                            status=503,
                            content_type="application/problem+json",
                            body=json.dumps(_problem(503, "GRAPH-0003", "GRAPH", "registry writer busy", True)),
                        )
                        return
                    resp = {
                        "modelVersionId": MODEL_VERSION_ID,
                        "modelId": MODEL_ID,
                        "version": body["version"],
                        "stage": "draft",
                        "contentSha256": body["contentSha256"],
                        "byteSize": body["byteSize"],
                        "uri": f"inv://models/cxr-seg@{body['version']}",
                        "createdAt": "2026-12-01T14:10:00Z",
                    }
                    runtime_validated_schemas.add(
                        _validate_contract(registry, CONTRACTS_DIR / "model-version-response.schema.json", resp)
                    )
                    route.fulfill(status=201, content_type="application/json", body=json.dumps(resp))
                    return

                # 4b. VF-CL-03 Verify Measurement
                if path == f"/v1/projects/{PROJECT_ID}/models/{MODEL_ID}/versions/{MODEL_VERSION}/verify" and method == "POST":
                    state["verifyCalls"] += 1
                    assert req.headers.get("idempotency-key"), "Missing Idempotency-Key on POST /verify"
                    body = json.loads(req.post_data or "{}")
                    runtime_validated_schemas.add(
                        _validate_contract(registry, CONTRACTS_DIR / "model-verify-request.schema.json", body)
                    )
                    resp = {
                        "modelVersionId": MODEL_VERSION_ID,
                        "modelId": MODEL_ID,
                        "version": MODEL_VERSION,
                        "stage": "draft",
                        "verifiedAt": "2026-12-01T14:11:00Z",
                        "verifiedMeasurementId": body["measurementId"],
                        "contentSha256": EXPECTED_BINARY_SHA256,
                        "newlyVerified": True,
                    }
                    runtime_validated_schemas.add(
                        _validate_contract(registry, CONTRACTS_DIR / "model-verify-response.schema.json", resp)
                    )
                    route.fulfill(status=200, content_type="application/json", body=json.dumps(resp))
                    return

                # 4c. VF-CL-03 Retention Pin
                if path == f"/v1/projects/{PROJECT_ID}/models/{MODEL_ID}/versions/{MODEL_VERSION}/retention-pin" and method == "POST":
                    state["pinCalls"] += 1
                    assert req.headers.get("idempotency-key"), "Missing Idempotency-Key on POST /retention-pin"
                    body = json.loads(req.post_data or "{}")
                    runtime_validated_schemas.add(
                        _validate_contract(registry, CONTRACTS_DIR / "retention-pin-request.schema.json", body)
                    )
                    resp = {
                        "modelVersionId": MODEL_VERSION_ID,
                        "modelId": MODEL_ID,
                        "version": MODEL_VERSION,
                        "stage": "draft",
                        "retentionPinnedUntil": body["until"],
                        "extended": True,
                    }
                    runtime_validated_schemas.add(
                        _validate_contract(registry, CONTRACTS_DIR / "retention-pin-response.schema.json", resp)
                    )
                    route.fulfill(status=200, content_type="application/json", body=json.dumps(resp))
                    return

                # 4d. VF-CL-03 Release (uses canonical saintvision.adapters.model_import.compare_declaration)
                if path == f"/v1/projects/{PROJECT_ID}/models/{MODEL_ID}/versions/{MODEL_VERSION}/release" and method == "POST":
                    state["releaseCalls"] += 1
                    idem = req.headers.get("idempotency-key", "")
                    assert idem, "Missing Idempotency-Key on POST /release"
                    state["releaseKeys"].append(idem)
                    body = json.loads(req.post_data or "{}")
                    runtime_validated_schemas.add(
                        _validate_contract(registry, CONTRACTS_DIR / "model-release-request.schema.json", body)
                    )
                    manifest_decl = {
                        "licensePolicy": fixtures["commit_obs"]["licensePolicy"],
                        "classification": fixtures["commit_obs"]["classification"],
                    }
                    mismatch_reasons = compare_declaration(manifest_decl, body)
                    if mismatch_reasons:
                        state["releaseMismatchReasons"].append(mismatch_reasons)
                        route.fulfill(
                            status=409,
                            content_type="application/problem+json",
                            body=json.dumps(
                                _problem(
                                    409,
                                    "GRAPH-0002",
                                    "GRAPH",
                                    f"declaration mismatch: {', '.join(mismatch_reasons)}",
                                    False,
                                )
                            ),
                        )
                        return
                    resp = {
                        "modelVersionId": MODEL_VERSION_ID,
                        "modelId": MODEL_ID,
                        "version": MODEL_VERSION,
                        "stage": "released",
                        "contentSha256": EXPECTED_BINARY_SHA256,
                    }
                    runtime_validated_schemas.add(
                        _validate_contract(registry, CONTRACTS_DIR / "model-release-response.schema.json", resp)
                    )
                    route.fulfill(status=200, content_type="application/json", body=json.dumps(resp))
                    return

                # 5. Model Retry Run Journey
                if path.endswith("/model-retries"):
                    state["removedRetryRouteCalls"] += 1

                if path == f"/v1/projects/{PROJECT_ID}/start-readiness" and method == "GET":
                    assert query.get("workspaceId") == [WORKSPACE_ID], query
                    route.fulfill(status=200, content_type="application/json", body=json.dumps(fixtures["readiness"]))
                    return

                if req.url == no_run_url and method == "GET":
                    # Asked with a run that cannot exist: this server runs models.
                    route.fulfill(
                        status=404,
                        content_type="application/problem+json",
                        body=json.dumps(_problem(404, "RES-0004", "RES", "run not found", False)),
                    )
                    return

                if path.endswith("/model-retry-eligibility"):
                    parent_url = f"{base_url}/v1/projects/{PROJECT_ID}/runs/{RUN_PARENT_ID}/model-retry-eligibility"
                    assert req.url == parent_url and method == "GET", (method, req.url)
                    answer = (
                        {"eligible": False, "reason": "MODEL-0003"}
                        if state["retryCalls"]
                        else {"eligible": True, "reason": None}
                    )
                    route.fulfill(status=200, content_type="application/json", body=json.dumps(answer))
                    return

                if path == f"/v1/projects/{PROJECT_ID}/model-runs/prepare" and method == "POST":
                    state["retryCalls"] += 1
                    idem = req.headers.get("idempotency-key", "")
                    assert idem, "Missing Idempotency-Key on POST /model-runs/prepare"
                    state["retryKeys"].append(idem)
                    body = json.loads(req.post_data or "{}")
                    state["retryBodies"].append(body)
                    assert set(body) == {"parentRunId", "workload"} and body["parentRunId"] == RUN_PARENT_ID, body
                    runtime_validated_schemas.add(
                        _validate_contract(registry, CORE_SCHEMA_PATH, body["workload"], "WorkloadSpec")
                    )
                    if state["retryCalls"] == 1:
                        route.fulfill(
                            status=409,
                            content_type="application/problem+json",
                            body=json.dumps(_problem(409, "MODEL-0003", "MODEL", "active retry exists", False)),
                        )
                        return
                    route.fulfill(
                        status=201,
                        content_type="application/json",
                        body=json.dumps(fixtures["retry_prepared"]),
                    )
                    return

                if path == f"/v1/projects/{PROJECT_ID}/runs/{RUN_CHILD_ID}" and method == "GET":
                    route.fulfill(
                        status=200, content_type="application/json", body=json.dumps(fixtures["child_run_detail"])
                    )
                    return

                if path == f"/v1/projects/{PROJECT_ID}/approvals" and query.get("runId") == [RUN_CHILD_ID]:
                    route.fulfill(
                        status=200, content_type="application/json", body=json.dumps(fixtures["child_approvals"])
                    )
                    return

                # Safe defaults for background shell queries
                if path.startswith("/v1/"):
                    route.fulfill(status=200, content_type="application/json", body=json.dumps({"items": []}))
                    return
                route.continue_()

            page.route("**/oauth/**", handle_route)
            page.route("**/v1/**", handle_route)
            _install_local_gateway_healthz_route(page, base_url, unexpected_healthz_requests)
            page.route("**/favicon.ico", handle_route)

            # Authenticate via product entry and open Model Studio
            _authenticate_and_open_model_studio(page, base_url)

            # --- Journey 1: Ordinary Character-by-Character Typing + Commitment Query + 403 + Recovery (7278c60e F1) ---
            page.locator('[data-testid="model-id-input"]').click()
            page.locator('[data-testid="model-id-input"]').press_sequentially(MODEL_ID)
            page.locator('[data-testid="model-version-input"]').click()
            page.locator('[data-testid="model-version-input"]').press_sequentially(MODEL_VERSION)
            # Workbench inputs must NOT be truncated to first character ('m' / '2') during typing
            assert page.locator('[data-testid="manifest-model-id-input"]').input_value() == ""
            assert page.locator('[data-testid="manifest-version-input"]').input_value() == ""

            page.locator('[data-testid="query-model-btn"]').click()
            page.locator('[data-testid="model-manifest-article"]').wait_for(state="visible", timeout=10000)
            avail_text = page.locator('[data-testid="model-availability-status"]').inner_text()
            assert "알 수 없음 (unknown)" in avail_text and "requiresExecutionRevalidation: true" in avail_text
            # Full confirmed modelId and version must propagate into manifest workbench inputs
            assert page.locator('[data-testid="manifest-model-id-input"]').input_value() == MODEL_ID
            assert page.locator('[data-testid="manifest-version-input"]').input_value() == MODEL_VERSION

            state["denyCommitment"] = True
            # Revoke -> 403 strict single alert & stale manifest cleared
            page.locator('[data-testid="query-model-btn"]').click()
            page.locator('section[aria-label="모델 기록 조회"] [role="alert"]').first.wait_for(
                state="visible", timeout=10000
            )
            assert page.locator('section[aria-label="모델 기록 조회"] [role="alert"]').count() == 1
            assert page.locator('[data-testid="model-manifest-article"]').count() == 0

            state["denyCommitment"] = False
            # Re-query -> 200 restored
            page.locator('[data-testid="query-model-btn"]').click()
            page.locator('[data-testid="model-manifest-article"]').wait_for(state="visible", timeout=10000)
            assert page.locator('[data-testid="manifest-model-id-input"]').input_value() == MODEL_ID
            assert page.locator('[data-testid="manifest-version-input"]').input_value() == MODEL_VERSION

            # --- Journey 2: Execution Manifest Shard/Replica Observation ---
            # 1st attempt -> 503 MODEL-0007
            page.locator('[data-testid="fetch-execution-manifest-btn"]').click()
            page.locator('[data-testid="execution-manifest-error"]').wait_for(state="visible", timeout=10000)
            assert "MODEL-0007" in page.locator('[data-testid="execution-manifest-error"]').inner_text()

            # Retry -> degraded manifest (materialisable=false, Shard 1 missing)
            page.locator('[data-testid="retry-execution-manifest-btn"]').click()
            page.locator('[data-testid="execution-manifest-result"]').wait_for(state="visible", timeout=10000)
            assert "materialisable: false" in page.locator('[data-testid="manifest-materialisable-badge"]').inner_text()
            assert "executionAuthorized: false" in page.locator('[data-testid="manifest-non-authority-notice"]').inner_text()
            assert "복제본 부재" in page.locator('[data-testid="manifest-shard-state-1"]').inner_text()
            assert "Node-01-WinMain" in page.locator(f'[data-testid="manifest-location-{LOC_0_ID}"]').inner_text()

            # Re-fetch -> healthy manifest (materialisable=true)
            page.locator('[data-testid="fetch-execution-manifest-btn"]').click()
            page.wait_for_function(
                """() => {
                  const el = document.querySelector('[data-testid="manifest-materialisable-badge"]');
                  return el && el.textContent && el.textContent.includes('materialisable: true');
                }""",
                timeout=10000,
            )
            expected_manifest_path = (
                f"/v1/projects/{PROJECT_ID}/models/{MODEL_ID}/versions/{MODEL_VERSION}/execution-manifest"
            )
            assert state["manifestRequestedPaths"] == [expected_manifest_path] * 3

            # --- Journey 3: Replica Repair Plan (VF-CL-04 Service-Aligned Classifications, 7278c60e F3) ---
            page.locator('[data-testid="workbench-tab-repair-plan"]').click()
            page.locator('[data-testid="fetch-repair-plan-btn"]').click()
            page.locator('[data-testid="repair-plan-error"]').wait_for(state="visible", timeout=10000)
            assert "STOR-0005" in page.locator('[data-testid="repair-plan-error"]').inner_text()

            page.locator('[data-testid="retry-repair-plan-btn"]').click()
            page.locator('[data-testid="replica-repair-plan-result"]').wait_for(state="visible", timeout=10000)
            assert "repairPerformed: false" in page.locator('[data-testid="repair-plan-readonly-notice"]').inner_text()
            summary_txt = page.locator('[data-testid="repair-plan-summary"]').inner_text()
            assert "전체 위치: 4" in summary_txt and "정상: 1" in summary_txt
            row0_txt = page.locator(f'[data-testid="repair-plan-row-{LOC_0_ID}"]').inner_text()
            row1_txt = page.locator(f'[data-testid="repair-plan-row-{LOC_1_ID}"]').inner_text()
            row2_txt = page.locator(f'[data-testid="repair-plan-row-{LOC_2_ID}"]').inner_text()
            assert "복제 부족 (under_replicated)" in row0_txt and "Node-01-WinMain" in row0_txt and "stale:1" in row0_txt
            assert "위험 (at_risk)" in row1_txt and "corrupt:1" in row1_txt and "생존 소스 노드 없음" in row1_txt
            # No replica record is not proof that no copy or source exists (40458e2d): the row must say exactly that.
            row2_cells = [
                cell.strip()
                for cell in page.locator(f'[data-testid="repair-plan-row-{LOC_2_ID}"] td').all_inner_texts()
            ]
            assert row2_cells[1] == "등록된 사본 기록 없음 (No replica records)", row2_cells
            assert row2_cells[3] == "기록 없음", row2_cells
            assert "무복제" not in row2_txt and "생존 소스 노드 없음" not in row2_txt, row2_txt
            assert "사본 기록 없음: 1" in summary_txt, summary_txt
            no_records_txt = page.locator('[data-testid="repair-plan-no-records-notice"]').inner_text()
            assert "실제 사본이 없다는 뜻은 아닙니다" in no_records_txt, no_records_txt

            # Healthy empty state with replicaFactor=1
            page.locator('[data-testid="repair-factor-input"]').fill("1")
            page.locator('[data-testid="fetch-repair-plan-btn"]').click()
            page.locator('[data-testid="repair-plan-empty"]').wait_for(state="visible", timeout=10000)

            # --- Journey 4: VF-CL-03 Import / Register / Verify / Pin / Release + Version-Switch Clear (7278c60e F1, F2, F4) ---
            state["denyCommitment"] = True
            page.locator('[data-testid="workbench-tab-registry"]').click()
            # Full confirmed identity propagated to registry workbench inputs
            assert page.locator('[data-testid="vf-cl-03-model-id-input"]').input_value() == MODEL_ID
            assert page.locator('[data-testid="vf-cl-03-version-input"]').input_value() == MODEL_VERSION

            page.locator('[data-testid="register-weight-file-input"]').set_input_files(
                {
                    "name": "cxr-seg-v2.1.0.bin",
                    "mimeType": "application/octet-stream",
                    "buffer": BINARY_SAMPLE_BYTES,
                }
            )
            page.wait_for_function(
                f"""() => {{
                  const el = document.querySelector('[data-testid="register-sha256-input"]');
                  return el && el.value === '{EXPECTED_BINARY_SHA256}';
                }}""",
                timeout=10000,
            )
            assert page.locator('[data-testid="register-bytesize-input"]').input_value() == str(
                len(BINARY_SAMPLE_BYTES)
            )

            # 1st POST /versions -> 503 GRAPH-0003
            page.locator('[data-testid="register-model-version-btn"]').click()
            page.locator('[data-testid="registry-workflow-error"]').wait_for(state="visible", timeout=10000)
            assert "GRAPH-0003" in page.locator('[data-testid="registry-workflow-error"]').inner_text()

            # 2nd POST /versions (retry) -> SAME Idempotency-Key -> 201
            page.locator('[data-testid="register-model-version-btn"]').click()
            page.locator('[data-testid="registered-version-receipt"]').wait_for(state="visible", timeout=10000)
            assert state["registerCalls"] == 2
            assert state["registerKeys"][0] == state["registerKeys"][1]
            assert f"inv://models/cxr-seg@{MODEL_VERSION}" in page.locator(
                '[data-testid="registered-version-receipt"]'
            ).inner_text()

            # 3rd unchanged submit -> client-side post-commit guard (0 extra POST)
            page.locator('[data-testid="register-model-version-btn"]').click()
            page.wait_for_timeout(150)
            assert state["registerCalls"] == 2

            # Verify (mvm_...)
            page.locator('[data-testid="verify-measurement-id-input"]').fill(MEASUREMENT_ID)
            page.locator('[data-testid="verify-model-btn"]').click()
            page.locator('[data-testid="verified-version-receipt"]').wait_for(state="visible", timeout=10000)
            assert state["verifyCalls"] == 1

            # Retention Pin: the screen suggests no date, so an empty one sends nothing
            assert page.locator('[data-testid="pin-until-input"]').input_value() == ""
            page.locator('[data-testid="pin-model-btn"]').click()
            page.locator('[data-testid="registry-workflow-error"]').wait_for(state="visible", timeout=10000)
            assert state["pinCalls"] == 0
            page.locator('[data-testid="pin-until-input"]').fill("2027-06-30T23:59:59Z")
            page.locator('[data-testid="pin-model-btn"]').click()
            page.locator('[data-testid="pinned-version-receipt"]').wait_for(state="visible", timeout=10000)
            assert state["pinCalls"] == 1
            assert "2027-06-30T23:59:59Z" in page.locator('[data-testid="pinned-version-receipt"]').inner_text()

            # Unknown declaration: empty until both manual values are supplied.
            license_field = page.get_by_test_id("release-license-input")
            page.wait_for_function("""() => !document.querySelector('[data-testid="release-license-input"]').readOnly""")
            assert license_field.input_value() == ""
            assert page.get_by_test_id("release-classification-select").input_value() == ""
            assert page.get_by_test_id("release-model-btn").is_disabled()
            license_field.fill("internal-medical-v1")
            # Release 1: classification mismatch (internal + internal-medical-v1 -> 409 GRAPH-0002)
            page.locator('[data-testid="release-classification-select"]').select_option("internal")
            page.locator('[data-testid="release-model-btn"]').click()
            page.locator('[data-testid="registry-workflow-error"]').wait_for(state="visible", timeout=10000)
            assert "GRAPH-0002" in page.locator('[data-testid="registry-workflow-error"]').inner_text()
            assert page.locator('[data-testid="released-version-receipt"]').count() == 0

            # Release 2 (7278c60e F4): license-only mismatch (restricted + different-license -> 409 GRAPH-0002)
            page.locator('[data-testid="release-classification-select"]').select_option("restricted")
            page.locator('[data-testid="release-license-input"]').fill("different-license")
            page.locator('[data-testid="release-model-btn"]').click()
            page.locator('[data-testid="registry-workflow-error"]').wait_for(state="visible", timeout=10000)
            assert "GRAPH-0002" in page.locator('[data-testid="registry-workflow-error"]').inner_text()
            assert "licensePolicy" in page.locator('[data-testid="registry-workflow-error"]').inner_text()
            assert page.locator('[data-testid="released-version-receipt"]').count() == 0

            state["denyCommitment"] = False
            # Release 3: exact agreement (restricted + internal-medical-v1 -> 200 released)
            page.locator('[data-testid="release-license-input"]').fill("internal-medical-v1")
            page.locator('[data-testid="release-model-btn"]').click()
            page.locator('[data-testid="released-version-receipt"]').wait_for(state="visible", timeout=10000)
            assert state["releaseCalls"] == 3
            assert len(set(state["releaseKeys"])) == 3
            assert "stage=released" in page.locator('[data-testid="released-version-receipt"]').inner_text()

            # 7278c60e F2: Changing target version to 2.2.0 MUST clear all four 2.1.0 receipts & notices
            page.locator('[data-testid="vf-cl-03-version-input"]').fill(MODEL_VERSION_NEXT)
            page.wait_for_timeout(150)
            assert page.locator('[data-testid="registered-version-receipt"]').count() == 0
            assert page.locator('[data-testid="verified-version-receipt"]').count() == 0
            assert page.locator('[data-testid="pinned-version-receipt"]').count() == 0
            assert page.locator('[data-testid="released-version-receipt"]').count() == 0
            assert page.locator('[data-testid="registry-workflow-notice"]').count() == 0

            # --- Journey 5: Run Journey (repeat of a failed model run, two approvals before any start) ---
            page.locator('[data-testid="workbench-tab-run-retry"]').click()
            # The confirmed model is what a first run starts from
            assert page.locator('[data-testid="model-run-model-id"]').input_value() == MODEL_ID
            assert page.locator('[data-testid="model-run-model-version"]').input_value() == MODEL_VERSION
            page.locator('[data-testid="model-run-mode-retry"]').check()
            page.locator('[data-testid="model-run-parent"]').fill(RUN_PARENT_ID)
            page.locator('[data-testid="model-run-sample"]').click()

            # 1st POST -> 409 MODEL-0003: a repeat exists, possibly this very request
            prepare_btn = page.locator('[data-testid="model-run-prepare"]')
            prepare_btn.click()
            page.locator('[data-testid="model-run-refusal"]').wait_for(state="visible", timeout=10000)
            assert "MODEL-0003" in page.locator('[data-testid="model-run-refusal"]').inner_text()
            page.locator('[data-testid="model-run-recheck-note"]').wait_for(state="visible", timeout=10000)
            assert state["retryCalls"] == 1

            # 2nd POST -> SAME Idempotency-Key and body -> 201
            prepare_btn.click()
            progress = page.locator('[data-testid="model-run-progress"][data-state="awaiting_approval"]')
            progress.wait_for(state="visible", timeout=10000)
            assert state["retryCalls"] == 2
            assert state["retryKeys"][0] == state["retryKeys"][1]
            assert state["retryBodies"][0] == state["retryBodies"][1]
            assert RUN_CHILD_ID in progress.inner_text()
            assert f"{RUN_PARENT_ID}의 재시도" in progress.inner_text()

            # Nothing starts without two approvals
            assert "두 사람의 승인을 기다립니다. 지금 0명이 승인했습니다." in page.locator(
                '[data-testid="model-run-cannot-start"]'
            ).inner_text()
            assert page.locator('[data-testid="model-run-start"]').is_disabled()

            # 3rd unchanged submit -> blocked client-side (0 extra POST)
            assert prepare_btn.is_disabled()
            prepare_btn.evaluate("(button) => button.click()")
            page.wait_for_timeout(150)
            assert state["retryCalls"] == 2
            assert state["removedRetryRouteCalls"] == 0

            # Switch back to manifest tab for responsive & contrast checks
            page.locator('[data-testid="workbench-tab-manifest"]').click()
            page.locator('[data-testid="execution-manifest-result"]').wait_for(state="visible", timeout=10000)

            # --- Journey 6: Dark/Light WCAG 2.2 AA Contrast ---
            contrast_results: dict[str, Any] = {}
            dark_c = _measure_contrast(page)
            contrast_results["dark"] = dark_c
            assert not dark_c["failures"], f"Dark theme contrast failures: {dark_c['failures']}"

            page.evaluate("() => { document.documentElement.setAttribute('data-theme', 'light'); }")
            page.wait_for_timeout(300)
            light_c = _measure_contrast(page)
            contrast_results["light"] = light_c
            assert not light_c["failures"], f"Light theme contrast failures: {light_c['failures']}"

            page.evaluate("() => { document.documentElement.setAttribute('data-theme', 'dark'); }")
            page.wait_for_timeout(150)

            # --- Journey 7: Responsive Fit (1280x800, 1440x900, 390x844) ---
            viewport_metrics: dict[str, Any] = {}
            for vw, vh in [(1280, 800), (1440, 900)]:
                m = _measure_root_fit(page, vw, vh)
                viewport_metrics[f"{vw}x{vh}"] = m
                assert m["rootOverflowPx"] <= 1, f"Model Studio overflow at {vw}x{vh}: {m}"
                assert m["workbenchOverflowPx"] <= 1, f"Workbench overflow at {vw}x{vh}: {m}"

            mobile_390 = _measure_root_fit(page, 390, 844)
            viewport_metrics["390x844"] = mobile_390
            assert mobile_390["rootOverflowPx"] <= 1, f"Model Studio inner overflow at 390x844: {mobile_390}"
            assert mobile_390["workbenchOverflowPx"] <= 1, f"Workbench inner overflow at 390x844: {mobile_390}"
            if require_mobile_desktop_window_fit:
                assert mobile_390["docScrollWidth"] <= 391, (
                    f"Combined mobile doc overflow at 390x844: {mobile_390}"
                )
                assert mobile_390["windowRect"] and mobile_390["windowRect"]["right"] <= 391, (
                    f"Combined mobile Model Studio window exceeds 390px: {mobile_390}"
                )

            # Every workbench tab with the content the journeys left in it, at every width
            for vw, vh in [(1440, 900), (1280, 800), (768, 1024), (390, 844)]:
                for tab in ("manifest", "repair-plan", "registry", "run-retry"):
                    page.locator(f'[data-testid="workbench-tab-{tab}"]').click()
                    page.locator(f'[data-testid="workbench-panel-{tab}"]').wait_for(state="visible", timeout=5000)
                    m = _measure_root_fit(page, vw, vh)
                    viewport_metrics[f"{vw}x{vh}:{tab}"] = m
                    assert m["rootOverflowPx"] <= 1, f"Model Studio overflow at {vw}x{vh} {tab}: {m}"
                    assert m["workbenchOverflowPx"] <= 1, f"Workbench overflow at {vw}x{vh} {tab}: {m}"
                    if require_mobile_desktop_window_fit:
                        assert m["docScrollWidth"] <= vw + 1, f"Doc overflow at {vw}x{vh} {tab}: {m}"

            _assert_no_unexpected_gateway_healthz_requests(unexpected_healthz_requests)
            assert not page_errors, f"Uncaught page errors: {page_errors}"
            assert not unexpected_console_errors, f"Unexpected console errors: {unexpected_console_errors}"
            context.close()
            browser.close()

        return {
            "schemaVersion": "1.0.0",
            "scope": "vf-gm-04-model-studio-shard-replica",
            "cardId": "VF-GM-04",
            "generatedAtUtc": datetime.datetime.now(datetime.timezone.utc).isoformat(),
            "status": "PASS_MOCK_CONTRACT_BROWSER_VERIFICATION",
            "honestyBoundary": {
                "mockContractOnly": True,
                "realUserOrHardwareAcceptance": False,
                "notes": (
                    "Verified through real Vite product entry and Chromium with Draft 2020-12 "
                    "JSON-Schema-validated synthetic fixtures. Live backend/cluster hardware "
                    "acceptance remains unverified."
                ),
            },
            "provenance": provenance,
            "validatedSchemas": sorted(runtime_validated_schemas),
            "journeyCounters": state,
            "binaryHashCheck": {
                "inputHex": BINARY_SAMPLE_BYTES.hex(),
                "expectedSha256": EXPECTED_BINARY_SHA256,
                "byteSize": len(BINARY_SAMPLE_BYTES),
            },
            "contrast": contrast_results,
            "viewportMetrics": viewport_metrics,
            "mobileDesktopWindowFitRequired": require_mobile_desktop_window_fit,
            "pageErrors": page_errors,
            "unexpectedConsoleErrors": unexpected_console_errors,
            "injectedHttpErrorConsoleCount": injected_http_error_console_count,
            "unexpectedGatewayHealthzRequests": unexpected_healthz_requests,
        }
    finally:
        stop_vite(proc)


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Verify VF-GM-04 Model Studio & Shard/Replica State via product entry."
    )
    parser.add_argument("--output", type=str, default="", help="Optional JSON path to write evidence report.")
    parser.add_argument(
        "--require-mobile-desktop-window-fit",
        action="store_true",
        help="Require full 390x844 mobile desktop window fit (combined with PR #419/#420/#421/#422).",
    )
    parser.add_argument("--run-context", type=str, default="", help="Optional run context label.")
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
    print(serialized)
    return 0


if __name__ == "__main__":
    sys.exit(main())
