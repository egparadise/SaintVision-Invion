"""Real-browser + real-Node 30s / 70s / 300s (5-minute) disconnect & resume matrix test.

Verifies that a live-checkpoint-participating Workspace Run survives real SIGKILL node
disconnection without accidental timing passes:
  - 30s disconnect (< 50s lease window, < 45s offline threshold): either continues & succeeds
    or cleanly enters RECOVERING and resumes to SUCCEEDED (never FAILED / authority_lost).
  - 70s disconnect (> 50s lease window, > 45s offline threshold): node MUST be observed
    'offline' during disconnect while Run stays 'running', then upon reconnect MUST enter
    RECOVERING (checkpoint #2), allow Editor fix + 2-approver diff approval, and reach
    Attempt #2 SUCCEEDED.
  - 300s (5-minute) disconnect (>> 45s offline, across 20+ renewal ticks, < 600s
    LOST_CONTACT_SECONDS): node MUST remain 'offline' while Run stays 'running', then upon
    reconnect MUST enter RECOVERING (checkpoint #2), allow Editor fix + 2-approver diff
    approval, and reach Attempt #2 SUCCEEDED.

Records exact disconnect duration and periodic DB state transitions (timeline) in
`.work/next-core-resume-journey/disconnect-matrix-report.json`.

Card 25: starts from an empty database with the official LAN installation (`tools/lan_pilot.py init`
and `enroll`) and the two-person clearing of the initial stop. The harness writes no business row; its
later SQL is audited and must only read. INV_CARD25_SCENARIO adds `locks`, `leaver` or `git`.
"""

from __future__ import annotations

import base64
from contextlib import ExitStack
from dataclasses import asdict
from datetime import datetime
import json
import os
from pathlib import Path
import secrets
import subprocess
import sys
from threading import Event, Lock, Thread
import time
import traceback
from types import SimpleNamespace
from uuid import uuid4

from cryptography import x509
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from cryptography.hazmat.primitives.serialization import Encoding, NoEncryption, PrivateFormat
from cryptography.x509.oid import NameOID
import httpx
import psycopg
from psycopg import sql
from psycopg.conninfo import conninfo_to_dict, make_conninfo
import pytest
from sqlalchemy.engine import URL

from inv.db import Database
from inv.dispatch import DeliveryWorker
from inv.ids import new_id
from inv.long_runs import RenewalWorker
from inv.node_transport import NodeDelivery, NodeTLSClient
from inv.object_store import LocalObjects
from inv.sandbox import SandboxProfile
from inv.sessions import RenewalAuthority
from inv.snapshots import SnapshotStore
from inv.workspace_files import decode_snapshot
from jwt_support import jwt_fixture
from lan_pki import private_pem
from saintvision.ids import new_id as business_id
from saintvision.server import create_app

import card25_git_host
import card25_resume_lock_git as card25
from test_next_core_resume_journey import (
    CHECKPOINT_PROGRAM,
    OUT_DIR,
    SHOT_DIR,
    _AuditedConnection,
    _open_run_detail_and_wait_shards,
    _record_worker_exception,
    _scan_page_alerts,
    extract_run_id,
    free_port,
    mount_prod_spa,
    multi_actor_synthetic_idp,
    run_cli,
    served_prod_app,
    start_inv_node,
)


def _make_checkpoint_program(workspace_id: str, sleep_at_200_seconds: int) -> str:
    return (
        CHECKPOINT_PROGRAM
        .replace("여기에-작업공간-번호", workspace_id)
        .replace("time.sleep(80)", f"time.sleep({sleep_at_200_seconds})")
    )


def _watch_departure(*, client, url, badge, node_id, owner_dsn, run_id, kill_at, duration,
                     sample_interval, case, timeline):
    """Bound first observation from SIGKILL and from the last accepted heartbeat.

    Do not refresh the UI manually. Its freshness badge can change before the
    authoritative API state, so both must be seen independently.
    """
    first = {}
    case["ac07"] = {"limitSeconds": 60, "firstOfflineSeconds": first}
    query_start = time.monotonic()
    with psycopg.connect(owner_dsn) as conn:
        status, age, heartbeat = conn.execute(
            "SELECT status, extract(epoch from (clock_timestamp()-heartbeat_at)), heartbeat_at "
            "FROM inv.nodes WHERE node_id=%s", (node_id,),
        ).fetchone()
    assert status == "online" and age >= 0
    # Subtract only time already elapsed at query start to conservatively
    # include the final heartbeat's age without relying on host clock sync.
    case["ac07"]["heartbeatAgeAtKillSeconds"] = age_at_kill = max(0.0, float(age) - (query_start - kill_at))
    while True:
        elapsed = time.monotonic() - kill_at
        sample = _sample_db_state(owner_dsn, node_id, run_id, elapsed)
        timeline.append(sample)
        if sample["nodeStatus"] == "offline":
            first.setdefault("db", time.monotonic() - kill_at)
        if elapsed <= 61:
            response = client.get(url)
            assert response.status_code == 200, response.status_code
            row, = (item for item in response.json()["items"] if item["nodeId"] == node_id)
            sample["apiStatus"] = row["status"]
            if row["status"] == "offline":
                first.setdefault("api", time.monotonic() - kill_at)
            assert badge.is_visible()
            sample["badge"] = badge.inner_text(timeout=1500).strip()
            if sample["badge"] == "OFFLINE":
                first.setdefault("ui", time.monotonic() - kill_at)
        remaining = duration - (time.monotonic() - kill_at)
        if remaining <= 0:
            break
        time.sleep(min(0.5 if elapsed <= 61 else sample_interval, remaining))
    delays = {key: value + age_at_kill for key, value in first.items()}
    case["ac07"]["fromHeartbeatSeconds"] = delays
    if duration == 30:
        assert "db" not in first and "api" not in first, first
        return heartbeat
    assert {"db", "api"} <= first.keys(), first
    assert max(delays["db"], delays["api"]) <= 60.0, delays
    return heartbeat


def _verify_short_reconnect(url, headers, node_id, previous, owner_dsn, case):
    # A new heartbeat within 45s also excludes an unobserved offline pulse
    # while the browser captures the down state and inv-node starts again.
    deadline = time.monotonic() + 15
    with httpx.Client(headers=headers, timeout=3) as reader, psycopg.connect(owner_dsn, autocommit=True) as conn:
        while time.monotonic() < deadline:
            state, current = conn.execute(
                "SELECT status, heartbeat_at FROM inv.nodes WHERE node_id=%s", (node_id,),
            ).fetchone()
            response = reader.get(url)
            assert response.status_code == 200, response.status_code
            row, = (item for item in response.json()["items"] if item["nodeId"] == node_id)
            assert state == row["status"] == "online", (state, row["status"])
            if current > previous and datetime.fromisoformat(row["lastHeartbeatAt"]) > previous:
                gap = (current - previous).total_seconds()
                case["ac07"]["reconnectedHeartbeatGapSeconds"] = gap
                assert gap <= 45, gap
                return
            time.sleep(0.25)
    raise AssertionError("No fresh heartbeat after 30s disconnect")


def _sample_db_state(owner_dsn: str, node_id: str, run_id: str, elapsed_s: float) -> dict:
    with psycopg.connect(owner_dsn) as conn:
        node_status = conn.execute(
            "SELECT status FROM inv.nodes WHERE node_id=%s", (node_id,)
        ).fetchone()[0]
        run_row = conn.execute(
            "SELECT state, attempt, version FROM inv.runs WHERE run_id=%s", (run_id,)
        ).fetchone()
        leases = conn.execute(
            "SELECT count(*) FROM inv.resource_leases WHERE run_id=%s AND released_at IS NULL",
            (run_id,),
        ).fetchone()[0]
        sess = conn.execute(
            "SELECT node_state, acked_sequence, stop_cause, ended_reason, "
            "EXTRACT(EPOCH FROM (last_not_after - clock_timestamp())), "
            "EXTRACT(EPOCH FROM (total_not_after - clock_timestamp())) "
            "FROM inv.execution_sessions WHERE run_id=%s ORDER BY created_at DESC LIMIT 1",
            (run_id,),
        ).fetchone()
        deliv = conn.execute(
            "SELECT phase, operation, last_error_code FROM inv.execution_deliveries "
            "WHERE run_id=%s ORDER BY created_at DESC LIMIT 1",
            (run_id,),
        ).fetchone()
    return {
        "elapsedSec": round(elapsed_s, 2),
        "nodeStatus": node_status,
        "runState": run_row[0] if run_row else None,
        "attempt": run_row[1] if run_row else None,
        "leasesHeld": leases,
        "sessionNodeState": sess[0] if sess else None,
        "ackedSequence": sess[1] if sess else None,
        "stopCause": sess[2] if sess else None,
        "endedReason": sess[3] if sess else None,
        "lastNotAfterRemainingSec": round(float(sess[4]), 1) if sess and sess[4] is not None else None,
        "totalNotAfterRemainingSec": round(float(sess[5]), 1) if sess and sess[5] is not None else None,
        "deliveryPhase": deliv[0] if deliv else None,
        "deliveryOp": deliv[1] if deliv else None,
        "lastErrorCode": deliv[2] if deliv else None,
    }


@pytest.mark.skipif(
    os.environ.get("INV_RUN_RESUME_DISCONNECT_MATRIX") != "1",
    reason="Set INV_RUN_RESUME_DISCONNECT_MATRIX=1 to run 30s / 70s / 300s disconnect resume matrix",
)
def test_resume_disconnect_durations_matrix(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """Run real-node SIGKILL disconnect & resume checks for 30s, 70s, and/or 300s (5 minutes)."""
    from playwright.sync_api import expect, sync_playwright

    assert os.environ.get("INV_TEST_ADMIN_DSN"), "INV_TEST_ADMIN_DSN required"
    assert os.environ.get("INV_NODE_BINARY"), "INV_NODE_BINARY required"
    assert os.environ.get("INV_PYTHON_NODE_IMAGE"), "INV_PYTHON_NODE_IMAGE required"

    durations = [
        {"label": "30s", "disconnectSeconds": 30, "sampleInterval": 5, "sleepAt200": 45, "timeoutSeconds": 300, "mustObserveOffline": False},
        {"label": "70s", "disconnectSeconds": 70, "sampleInterval": 5, "sleepAt200": 180, "timeoutSeconds": 600, "mustObserveOffline": True},
        {"label": "300s", "disconnectSeconds": 300, "sampleInterval": 15, "sleepAt200": 420, "timeoutSeconds": 900, "mustObserveOffline": True},
    ]
    only_dur = os.environ.get("INV_DISCONNECT_ONLY_DURATION", "").strip()
    if only_dur:
        durations = [d for d in durations if str(d["disconnectSeconds"]) == only_dur]
        assert durations, f"Unknown INV_DISCONNECT_ONLY_DURATION={only_dur!r}"
    scenario = os.environ.get("INV_CARD25_SCENARIO", "")
    assert scenario in {"", "locks", "leaver", "git"}, scenario
    assert not scenario or [d["disconnectSeconds"] for d in durations] == [70], "the 70s case always recovers"

    SHOT_DIR.mkdir(parents=True, exist_ok=True)
    report_lock = Lock()
    report: dict = {
        "schemaVersion": "resume-disconnect-matrix:2",
        "sourceSha": os.environ.get("GITHUB_SHA", "local"),
        "baseFinalReleaseSha": os.environ.get("BASE_FINAL_RELEASE_SHA", "unknown"),
        "operationalAcceptance": False,
        "cases": {},
        "findings": [],
        "pageErrors": [],
        "workerErrors": [],
        "disconnectWorkerErrors": {"counts": {}, "samples": {}, "unexpected": []},
        "unexpectedAlerts": [],
        "expectedAlertsObserved": [],
        "informationalAlertsObserved": [],
        "scenario": scenario,
        "installation": "tools/lan_pilot.py init + enroll on an empty database",
        "sqlAudit": {"readOnlyObservationCount": 0, "readOnlySamples": [], "unexpectedWriteSql": [],
                     "teardownStatementCount": 0},
    }
    sql_teardown = {"active": False}

    def add_finding(step: str, kind: str, summary: str, detail: str = ""):
        with report_lock:
            report["findings"].append({"step": step, "kind": kind, "summary": summary, "detail": detail})

    def take_shot(
        page,
        filename: str,
        *,
        allow_alert_testids: tuple[str, ...] = (),
        allow_alert_substrings: tuple[str, ...] = (),
    ) -> str:
        _scan_page_alerts(
            page,
            filename,
            report,
            allow_testids=allow_alert_testids,
            allow_substrings=allow_alert_substrings,
            add_finding_fn=add_finding,
        )
        try:
            page.evaluate("window.scrollTo(0, 0)")
            page.screenshot(path=str(SHOT_DIR / filename), full_page=True)
            return f"screenshots/{filename}"
        except Exception as exc:
            return f"screenshot_error:{exc}"

    admin_base_dsn = os.environ["INV_TEST_ADMIN_DSN"]
    admin_info = conninfo_to_dict(admin_base_dsn)
    db_name = "saintvision_lan_matrix"
    runtime_role = "inv_lan_runtime_matrix"
    runtime_pass = secrets.token_hex(32)
    biz_role = f"inv_dc_bz_{uuid4().hex[:10]}"
    biz_pass = secrets.token_hex(12)

    owner_dsn = URL.create(
        "postgresql",
        username=admin_info["user"],
        password=admin_info.get("password"),
        host=admin_info["host"],
        port=int(admin_info.get("port", 5432)),
        database=db_name,
    ).render_as_string(hide_password=False)
    owner_alembic_dsn = owner_dsn.replace("postgresql://", "postgresql+psycopg://", 1)
    runtime_dsn = URL.create(
        "postgresql",
        username=runtime_role,
        password=runtime_pass,
        host=admin_info["host"],
        port=int(admin_info.get("port", 5432)),
        database=db_name,
    ).render_as_string(hide_password=False)
    biz_dsn = URL.create(
        "postgresql+psycopg",
        username=biz_role,
        password=biz_pass,
        host=admin_info["host"],
        port=int(admin_info.get("port", 5432)),
        database=db_name,
    ).render_as_string(hide_password=False)

    daemon_holder: dict[str, subprocess.Popen[str] | None] = {"proc": None}

    try:
        with psycopg.connect(admin_base_dsn, autocommit=True) as conn:
            conn.execute(sql.SQL("CREATE DATABASE {} TEMPLATE template0").format(sql.Identifier(db_name)))

        alembic_env = {"INV_MIGRATION_DSN": owner_alembic_dsn, "INV_DATABASE_URL": owner_alembic_dsn}
        pilot = tmp_path / "pilot"

        def dsnfile(user, password):
            secret = tmp_path / (user + ".pass")
            secret.touch(mode=0o600)
            secret.write_text(f"127.0.0.1:5432:{db_name}:{user}:{password}\n")
            path = tmp_path / (user + ".dsn")
            path.touch(mode=0o600)
            path.write_text(make_conninfo(host="127.0.0.1", port=5432, user=user, dbname=db_name, passfile=str(secret)))
            return str(path)

        node_port = free_port()
        ip = subprocess.check_output(
            ["docker", "network", "inspect", "bridge", "-f", "{{(index .IPAM.Config 0).Gateway}}"], text=True,
        ).strip()
        lan = ["tools/lan_pilot.py", "--state", str(pilot)]
        run_cli([*lan, "init", "--server-ip", ip, "--node-ip", ip, "--allow-server-node-colocation",
                 "--node-port", str(node_port), "--admin-dsn-file", dsnfile("postgres", admin_info["password"]),
                 "--runtime-dsn-file", dsnfile(runtime_role, runtime_pass)], env_extra=alembic_env, timeout=180)
        state = json.loads((pilot / "private-state.json").read_text())
        tenant_id, epoch_id, node_id = state["tenantId"], state["epoch"], state["nodeId"]
        tls_key = Ed25519PrivateKey.generate()
        csr = (x509.CertificateSigningRequestBuilder()
               .subject_name(x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, node_id)])).sign(tls_key, None))
        (tmp_path / "node.csr").write_bytes(csr.public_bytes(Encoding.PEM))
        run_cli([*lan, "enroll", "--csr", str(tmp_path / "node.csr")], env_extra=alembic_env)
        node_key = tmp_path / "node.key"
        node_key.touch(mode=0o600)
        node_key.write_bytes(private_pem(tls_key))
        server_files = dict(ca_file=pilot / "ca.pem", certificate_file=pilot / "public/node-cert.pem", key_file=node_key)
        client_files = dict(ca_file=pilot / "ca.pem", certificate_file=pilot / "control-cert.pem",
                            key_file=pilot / "control-key.pem")
        peer_policy = pilot / "peer-policy.json"
        node_listen = f"{ip}:{node_port}"
        cpu_res_id, mem_res_id = new_id("res"), new_id("res")
        issuer = f"https://synthetic-idp.invalid/{tenant_id}"

        node_dir = tmp_path / "node_disc"
        node_dir.mkdir(mode=0o700)
        state_dir = node_dir / "state"
        state_dir.mkdir(mode=0o700)
        signing_key = Ed25519PrivateKey.generate()
        renewal_key = Ed25519PrivateKey.generate()
        pub_key_file = node_dir / "public.key"
        pub_key_file.write_bytes(signing_key.public_key().public_bytes_raw())

        limits_doc = {
            "protocols": [1, 2],
            "maxConcurrent": 1,
            "totalCpuMillis": 1000,
            "maxCpuMillisPerExecution": 500,
            "totalMemoryBytes": 1024 ** 3,
            "maxMemoryBytesPerExecution": 128 * 1024 ** 2,
            "maxWallSeconds": 1200,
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
        limits_copy = tmp_path / "limits-disc-copy.json"
        limits_copy.write_text(json.dumps(limits_doc), encoding="utf-8")

        python_image = os.environ["INV_PYTHON_NODE_IMAGE"]
        profile = SandboxProfile(
            "training:renewable:2",
            frozenset({python_image}),
            frozenset({"/usr/local/bin/python3"}),
            max_timeout_seconds=900,
            allow_terminal=True,
            max_cpu_millis=500,
            max_memory_bytes=128 * 1024**2,
            renewable=True,
        )
        stderr_log = node_dir / "inv-node-disc-stderr.log"
        daemon_holder["proc"], node_endpoint = start_inv_node(
            listen_addr=node_listen,
            tenant_id=tenant_id,
            node_id=node_id,
            epoch_id=epoch_id,
            profile_version=profile.version,
            python_image=python_image,
            state_dir=state_dir,
            pub_key_file=pub_key_file,
            limits_file=limits_file,
            server_files=server_files,
            peer_policy=peer_policy,
            stderr_log=stderr_log,
        )

        with psycopg.connect(owner_dsn, autocommit=True) as conn:
            conn.execute(sql.SQL("CREATE ROLE {} LOGIN PASSWORD {} NOSUPERUSER NOBYPASSRLS IN ROLE inv_app").format(
                sql.Identifier(biz_role), sql.Literal(biz_pass)))
        roles = json.loads(run_cli(["tools/check_migration_roles.py"], env_extra=alembic_env).stdout)
        assert roles["ready"] is True, roles
        run_cli(["-m", "alembic", "upgrade", "head"], env_extra=alembic_env, timeout=180)

        # From here the harness may only read: every statement it sends itself is counted and judged.
        plain_connect = psycopg.connect

        def audited_connect(conninfo="", *args, **kwargs):
            conn = plain_connect(conninfo, *args, **kwargs)
            if conninfo in (owner_dsn, admin_base_dsn):
                return _AuditedConnection(conn, report["sqlAudit"], report_lock, sql_teardown)
            return conn

        monkeypatch.setattr(psycopg, "connect", audited_connect)

        port = free_port()
        origin = f"http://127.0.0.1:{port}"
        realm = tmp_path / "realm_dc"
        realm.mkdir(mode=0o700)
        jwt_fix = jwt_fixture(realm, tenant_id, issuer=issuer)

        key_file = tmp_path / "ws-dc-signer.pem"
        key_file.write_bytes(signing_key.private_bytes(Encoding.PEM, PrivateFormat.PKCS8, NoEncryption()))
        key_file.chmod(0o600)
        working_root = tmp_path / "working_dc"
        working_root.mkdir(mode=0o700)
        restore_root = tmp_path / "restores_dc"
        restore_root.mkdir(mode=0o700)
        snapshot_root = tmp_path / "snapshots_dc"
        snapshot_root.mkdir(mode=0o700)

        profile_dict = asdict(profile)
        for field in ("images", "executables"):
            profile_dict[field] = sorted(profile_dict[field])
        api_config_path = tmp_path / "api_dc.json"
        api_config = {
                "identity": {
                    "tenant_id": tenant_id,
                    "issuer": jwt_fix.issuer,
                    "audience": jwt_fix.audience,
                    "client_ids": ["synthetic-web"],
                    "jwks_file": str(jwt_fix.path),
                },
                "allowedOrigins": [origin],
                "business": True,
                "userUploads": False,
                "workspace": {
                    "workingRoot": str(working_root),
                    "nodeId": node_id,
                    "resources": {"cpu": cpu_res_id, "memory": mem_res_id},
                    "profile": profile_dict,
                    "policyVersion": "journey-policy:1",
                    "signingKeyFile": str(key_file),
                    "tls": {k: str(v) for k, v in client_files.items()},
                    "snapshotObjectRoot": str(snapshot_root),
                    "restoreRoot": str(restore_root),
                    "gitRepositories": [],
                },
        }
        api_config_path.touch(mode=0o600)
        api_config_path.write_text(json.dumps(api_config), encoding="utf-8")
        observer_cfg_path = tmp_path / "observer_dc.json"
        observer_cfg_path.write_text(
            json.dumps({"tenantId": tenant_id, "tls": {k: str(v) for k, v in client_files.items()}}),
            encoding="utf-8",
        )
        observer_cfg_path.chmod(0o600)

        op_env = {
            "INV_PROVISION_DSN": owner_dsn,
            "INV_NODE_OPERATOR_DSN": owner_dsn,
            "INV_READINESS_DSN": owner_dsn,
            "INV_API_CONFIG": str(api_config_path),
            "INV_OBSERVER_CONFIG": str(observer_cfg_path),
            "INV_RUNTIME_DSN": runtime_dsn,
            "INV_DATABASE_URL": runtime_dsn,
            "INV_RECOVERY_EPOCH": epoch_id,
            "INV_BUSINESS_DSN": biz_dsn,
        }

        actors = ("requester", "approver1", "approver2", "member")
        user_ids = {actor: business_id("user") for actor in actors}
        for actor in actors:
            run_cli(
                ["tools/provision_account.py", "--tenant", tenant_id, "--user", user_ids[actor],
                 "--issuer", jwt_fix.issuer, "--sub", actor, "--account-only", "--apply",
                 "--reason", "Official CLI disconnect matrix bootstrap"],
                env_extra=op_env,
            )
        for actor, perm, pid in (
            ("requester", "users.manage", None),
            ("requester", "resources.manage", None),
            ("requester", "can_contain", str(uuid4())),
            ("requester", "can_resume", None),
            ("requester", "can_git", None),
            ("approver1", "can_approve", str(uuid4())),
            ("approver2", "can_approve", str(uuid4())),
        ):
            base = ["tools/provision_operator_grants.py", "--tenant", tenant_id, "--user-id", user_ids[actor], "--grant", perm]
            if pid:
                base.extend(["--person-id", pid])
            chk = json.loads(run_cli([*base, "--check"], env_extra=op_env).stdout)
            run_cli([*base, "--apply", "--confirm", chk["confirm"], "--reason", f"Official CLI grant {perm}"], env_extra=op_env)

        run_cli(["-m", "inv.observer_worker", "--once"], env_extra=op_env)
        ne_base = [
            "tools/provision_node_execution.py",
            "--tenant", tenant_id, "--node", node_id,
            "--ca", str(client_files["ca_file"]), "--cert", str(client_files["certificate_file"]), "--key", str(client_files["key_file"]),
        ]
        res_args = ["--cpu-id", cpu_res_id, "--cpu", "1000", "--memory-id", mem_res_id, "--memory", str(1024 ** 3)]
        rc = json.loads(run_cli([*ne_base, *res_args, "--check"], env_extra=op_env).stdout)
        run_cli([*ne_base, *res_args, "--apply", "--confirm", rc["confirm"], "--reason", "Official CLI resources"], env_extra=op_env)
        lc = json.loads(run_cli([*ne_base, "--limits", str(limits_copy), "--check"], env_extra=op_env).stdout)
        run_cli([*ne_base, "--limits", str(limits_copy), "--apply", "--confirm", lc["confirm"], "--reason", "Official CLI limits"], env_extra=op_env)

        monkeypatch.setenv("INV_API_CONFIG", str(api_config_path))
        monkeypatch.setenv("INV_RUNTIME_DSN", runtime_dsn)
        monkeypatch.setenv("INV_RECOVERY_EPOCH", epoch_id)
        monkeypatch.setenv("INV_BUSINESS_DSN", biz_dsn)

        app = create_app()
        mount_prod_spa(app)

        db_kernel = Database(runtime_dsn, recovery_epoch=epoch_id)
        tls_client = NodeTLSClient(**{k: str(v) for k, v in client_files.items()})
        renewal_auth = RenewalAuthority((renewal_key,), frozenset({"journey-policy:1"}), frozenset({profile.version}))
        delivery = NodeDelivery(db_kernel, tls_client, authority=renewal_auth)
        delivery_worker = DeliveryWorker(db_kernel, delivery, output_provider=LocalObjects(snapshot_root))
        renewal_worker = RenewalWorker(db_kernel, tls_client, delivery.channels, renewal_auth)

        stop_workers = Event()
        node_down = Event()

        def run_workers():
            while not stop_workers.is_set():
                try:
                    delivery_worker.once(tenant_id)
                except Exception as exc:
                    _record_worker_exception(report, report_lock, "delivery", exc, node_down=node_down)
                try:
                    for fut in renewal_worker.sweep(tenant_id):
                        try:
                            fut.result(timeout=3)
                        except Exception as exc:
                            _record_worker_exception(report, report_lock, "renewal", exc, node_down=node_down)
                except Exception as exc:
                    _record_worker_exception(report, report_lock, "renewal_sweep", exc, node_down=node_down)
                stop_workers.wait(0.25)

        worker_thread = Thread(target=run_workers, daemon=True)
        # Use the production observer's own five-second probe deadline,
        # pre/post sweeps and wait even when the node is down.
        observer_process = subprocess.Popen(
            [sys.executable, "-m", "inv.observer_worker"],
            env={**os.environ, "INV_OBSERVER_CONFIG": str(observer_cfg_path)},
        )
        worker_thread.start()

        try:
            with ExitStack() as git_stack, ExitStack() as serving, \
                    multi_actor_synthetic_idp(jwt_fix, origin) as idp_for:
                serving.enter_context(served_prod_app(app, port))
                with sync_playwright() as p:
                    browser = p.chromium.launch(headless=True)
                    contexts, pages = {}, {}

                    def fresh_page(actor):
                        """A new browser session: nothing that an earlier page kept is left."""
                        if actor in contexts:
                            contexts[actor].close()
                        ctx = browser.new_context(viewport={"width": 1520, "height": 980})
                        page = ctx.new_page()
                        page.set_default_timeout(25_000)
                        page.on("pageerror", lambda err, a=actor: report["pageErrors"].append({"actor": a, "error": str(err)}))
                        contexts[actor], pages[actor] = ctx, page
                        cfg = idp_for(actor)
                        page.add_init_script(f"window.__SAINTVISION_CONFIG__ = {json.dumps(cfg)};")
                        page.goto(origin + "/", wait_until="domcontentloaded")
                        page.get_by_role("button", name="조직 계정으로 로그인").click()
                        expect(page.get_by_role("button", name="로그아웃")).to_be_visible(timeout=20_000)
                        return page

                    for actor in actors[:3]:
                        fresh_page(actor)
                    req_page, app1_page, app2_page = pages["requester"], pages["approver1"], pages["approver2"]
                    try:
                        # The new installation starts stopped; two people approve clearing it.
                        def control(actor, path, body=None):
                            answer = httpx.request(
                                "GET" if body is None else "POST", f"{origin}/v1/operations/{path}", json=body, timeout=15,
                                headers={"Authorization": "Bearer " + jwt_fix.token(actor), "Idempotency-Key": uuid4().hex})
                            assert answer.is_success, (path, answer.status_code, answer.text[:350])
                            return answer.json()

                        gate = control("requester", "kill-switch")
                        assert gate["killSwitchActive"]
                        args = {"expectedVersion": gate["version"], "reasonCode": "maintenance"}
                        asked = control("requester", "containment-approvals", dict(args, operation="clear", nodeId=None))
                        for who in ("approver1", "approver2"):
                            vote_path = f"containment-approvals/{asked['approvalId']}"
                            challenge = control(who, vote_path + "/challenge", {})
                            vote = control(who, vote_path + "/decision", dict(challenge, decision="approve"))
                        assert vote["status"] == "approved", vote
                        cleared = control("requester", "kill-switch/clear", dict(args, approvalId=asked["approvalId"]))
                        assert not cleared["control"]["killSwitchActive"]

                        req_page.get_by_role("button", name="+ 새 프로젝트").click()
                        modal = req_page.locator("[role='dialog'], form").last
                        inputs = modal.locator("input[type='text'], input:not([type])")
                        inputs.nth(0).fill("disc-matrix-proj")
                        inputs.nth(1).fill("재개 끊김 시간 검증 프로젝트")
                        with req_page.expect_response(lambda r: r.url.endswith("/v1/projects") and r.request.method == "POST") as cp:
                            req_page.get_by_role("button", name="프로젝트 생성", exact=True).click()
                        assert cp.value.status == 201, cp.value.text()
                        project_id = cp.value.json()["projectId"]
                        c = SimpleNamespace(
                            owner_dsn=owner_dsn, origin=origin, token=jwt_fix.token, subject=jwt_fix.subject, pages=pages,
                            shots=SHOT_DIR, project=project_id, users=user_ids, fresh_page=fresh_page)
                        if scenario == "git":
                            # The operator names the repository of this project in the settings file and restarts the server.
                            c.repository, c.branch, c.git_root = "owner/repo", "test/synthetic", tmp_path / "git"
                            c.git_root.mkdir()
                            _, c.git_base = card25_git_host.create_remote(
                                c.git_root, c.repository, c.branch, {"README.md": "before the first publication\n"})
                            address = git_stack.enter_context(
                                card25_git_host.daemon(c.git_root, OUT_DIR / "git-daemon.log"))
                            c.git_url = f"{address}/{c.repository}.git"
                            token = secrets.token_hex(32)
                            token_file = tmp_path / "git-token"
                            token_file.touch(mode=0o600)
                            token_file.write_text(token)
                            c.front = card25_git_host.Front(c.git_root, c.git_url, c.repository, token)
                            tls_dir = Path(os.environ["CARD25_GIT_TLS"])
                            git_stack.enter_context(card25_git_host.serve(c.front, tls_dir / "host.crt", tls_dir / "host.key"))
                            api_config["workspace"]["gitRepositories"] = [{
                                "alias": "sample", "projectId": project_id, "repository": c.repository,
                                "branch": c.branch, "tokenFile": str(token_file)}]
                            api_config_path.write_text(json.dumps(api_config), encoding="utf-8")
                            serving.close()
                            app = create_app()
                            mount_prod_spa(app)
                            serving.enter_context(served_prod_app(app, port))

                        def add_member(actor, role_code):
                            r = httpx.put(
                                f"{origin}/v1/projects/{project_id}/members/{user_ids[actor]}",
                                json={"roleCode": role_code},
                                headers={"Authorization": "Bearer " + jwt_fix.token("requester"), "Idempotency-Key": uuid4().hex},
                                timeout=15,
                            )
                            assert r.status_code == 200, r.text

                        def join(actor, role_code="operator", grant="request"):
                            add_member(actor, role_code)
                            provision(actor, grant)

                        def rejoin(actor):
                            """Leaving turned the grant off; the operator's role tool turns an existing one on again."""
                            add_member(actor, "operator")
                            role = ["tools/provision_project_role.py", "--tenant", tenant_id, "--project", project_id,
                                    "--user-id", user_ids[actor], "--role", "operator"]
                            found = json.loads(run_cli([*role, "--check"], env_extra=op_env).stdout)
                            assert found["confirm"], found
                            done = json.loads(run_cli([*role, "--apply", "--confirm", found["confirm"],
                                                       "--reason", "Joined again"], env_extra=op_env).stdout)
                            assert done["applied"] is True, done

                        def provision(actor, grant):
                            run_cli(
                                ["tools/provision_account.py", "--tenant", tenant_id, "--project", project_id,
                                 "--user", user_ids[actor], "--issuer", jwt_fix.issuer, "--sub", actor,
                                 "--grant", grant, "--apply", "--reason", f"Official CLI matrix {grant}"],
                                env_extra=op_env,
                            )

                        c.rejoin = rejoin
                        provision("requester", "request")
                        for actor in ("approver1", "approver2"):
                            join(actor, "approver", "approve")
                        if scenario in {"locks", "leaver", "git"}:
                            join("member")
                        pe_base = [
                            "tools/provision_project_execution.py", "--tenant", tenant_id, "--project", project_id,
                            "--assign-node", node_id, "--quota-bytes", str(128 * 1024 * 1024),
                            "--cpu-millis", "1000", "--memory-bytes", str(512 * 1024 * 1024),
                        ]
                        pe_chk = json.loads(run_cli([*pe_base, "--check"], env_extra=op_env, allowed_codes=(0, 1)).stdout)
                        run_cli([*pe_base, "--apply", "--confirm", pe_chk["confirm"], "--reason", "Official CLI matrix node"], env_extra=op_env)

                        for actor in ("approver1", "approver2"):
                            pages[actor].goto(origin + "/", wait_until="domcontentloaded")
                            time.sleep(0.5)
                            lb = pages[actor].get_by_role("button", name="조직 계정으로 로그인")
                            if lb.count() > 0 and lb.first.is_visible():
                                lb.first.click()
                            expect(pages[actor].get_by_role("button", name="로그아웃")).to_be_visible(timeout=20_000)

                        req_page.get_by_role("button", name="Workspaces (S03)", exact=True).click()
                        time.sleep(0.8)
                        ws_btn = req_page.get_by_role("button", name="+ 새 Workspace 생성하기")
                        if ws_btn.count() == 0:
                            ws_btn = req_page.get_by_role("button", name="+ 새 Workspace 생성")
                        ws_btn.first.click()
                        req_page.locator("[role='dialog'], form").last.locator("input").first.fill("work-disc-matrix")
                        with req_page.expect_response(lambda r: r.url.endswith("/workspaces") and r.request.method == "POST") as wr:
                            req_page.get_by_role("button", name="Workspace 생성", exact=True).click()
                        assert wr.value.status == 201, wr.value.text()
                        workspace_id = wr.value.json()["workspaceId"]
                        expect(req_page.get_by_text("상태: 준비 완료(ready)")).to_be_visible(timeout=15_000)

                        def ensure_logged_in(page):
                            if page.get_by_role("button", name="Runs 실행", exact=True).count() == 0:
                                page.goto(origin + "/", wait_until="domcontentloaded")
                                time.sleep(0.5)
                            login_btn = page.get_by_role("button", name="조직 계정으로 로그인")
                            if login_btn.count() > 0 and login_btn.first.is_visible():
                                login_btn.first.click()
                                expect(page.get_by_role("button", name="로그아웃")).to_be_visible(timeout=20_000)

                        c.login = ensure_logged_in

                        def approve_two(approval_id: str, *, expect_diff: bool = False):
                            for idx, ap_p in enumerate((app1_page, app2_page), 1):
                                ensure_logged_in(ap_p)
                                ap_p.get_by_role("button", name="승인 센터", exact=True).click()
                                time.sleep(0.6)
                                rf = ap_p.get_by_role("button", name="🔄 새로고침")
                                if rf.count() > 0:
                                    rf.first.click()
                                    time.sleep(0.6)
                                ap_p.get_by_test_id(f"approval-item-{approval_id}").first.click()
                                if expect_diff:
                                    expect(ap_p.get_by_test_id("resume-changes")).to_contain_text("저장점과 달라진 파일 1개", timeout=15_000)
                                b = (
                                    ap_p.get_by_role("button", name="2차 최종 승인 확정", exact=True)
                                    if idx == 2
                                    else ap_p.get_by_role("button", name="승인 확정", exact=True)
                                )
                                expect(b).to_be_enabled(timeout=15_000)
                                with ap_p.expect_response(lambda r: r.url.endswith("/decision")) as dr:
                                    b.click()
                                assert dr.value.status == 200, dr.value.text()

                        for spec in durations:
                            label = spec["label"]
                            disc_sec = spec["disconnectSeconds"]
                            sample_int = spec["sampleInterval"]
                            timeline: list[dict] = []
                            case_rec: dict = {"label": label, "targetDisconnectSeconds": disc_sec, "timeline": timeline}
                            try:
                                assert observer_process.poll() is None
                                req_page.get_by_role("button", name="Workspaces (S03)", exact=True).click()
                                time.sleep(0.3)
                                req_page.get_by_role("button", name="🚀 개발 Studio (통합)", exact=True).click()
                                time.sleep(0.3)
                                ws_pick = req_page.get_by_role("button", name="워크스페이스 work-disc-matrix 선택")
                                if ws_pick.count() == 0:
                                    req_page.get_by_test_id("studio-stepper-step-1").first.click()
                                    time.sleep(0.4)
                                with req_page.expect_response(lambda r: "/start-readiness" in r.url) as sr:
                                    ws_pick.click()
                                assert sr.value.status == 200 and sr.value.json()["canPrepare"] is True, sr.value.text()
                                req_page.get_by_role("button", name="다음: 자원 배치 & 노드 검토 →").click()
                                req_page.get_by_test_id("studio-cpu-size").select_option("0.5")
                                req_page.get_by_test_id("studio-memory-size").select_option("0.125")
                                req_page.get_by_role("button", name="다음: 코드 편집 & 실행 설정 →").click()
                                while req_page.get_by_test_id("studio-remove-file").count() > 0:
                                    req_page.get_by_test_id("studio-remove-file").first.click()
                                req_page.get_by_test_id("studio-new-file-path").fill("inv-checkpoint-v1.enabled")
                                req_page.get_by_role("button", name="파일 만들기", exact=True).click()
                                req_page.locator("textarea").first.fill("1")
                                req_page.get_by_test_id("studio-new-file-path").fill("main.py")
                                req_page.get_by_role("button", name="파일 만들기", exact=True).click()
                                req_page.locator("textarea").first.fill(_make_checkpoint_program(workspace_id, spec["sleepAt200"]))
                                req_page.get_by_test_id("studio-run-objective-input").fill(f"노드 {label} 끊김 재개 검증")
                                timeout_inp = req_page.get_by_test_id("long-run-timeout-input")
                                expect(timeout_inp).to_be_enabled(timeout=10_000)
                                timeout_inp.fill(str(spec["timeoutSeconds"]))
                                with req_page.expect_response(lambda r: r.url.endswith("/start/prepare")) as pr:
                                    req_page.get_by_role("button", name="⚡ 실행 준비 요청 (Create + Prepare)").click()
                                assert pr.value.status == 201, pr.value.text()
                                pj = pr.value.json()
                                run_id = extract_run_id(pr.value, pj)
                                appr_id = pj["approval"]["approvalId"]
                                case_rec["runId"] = run_id

                                approve_two(appr_id)
                                req_page.get_by_role("button", name="승인 상태 다시 확인", exact=True).click()
                                expect(req_page.get_by_test_id("studio-start-approval-status")).to_contain_text("approved", timeout=15_000)
                                with req_page.expect_response(lambda r: r.url.endswith("/start/enqueue")) as eq:
                                    req_page.get_by_role("button", name="승인된 작업 시작 접수", exact=True).click()
                                assert eq.value.status == 202, eq.value.text()

                                # Wait until 2 live checkpoints are pinned!
                                ckpt_dl = time.monotonic() + 45.0
                                ckpt_cnt = 0
                                while time.monotonic() < ckpt_dl:
                                    with psycopg.connect(owner_dsn) as conn:
                                        row = conn.execute(
                                            "SELECT r.state, COALESCE(s.acked_sequence, 0), "
                                            "(SELECT count(*) FROM inv.checkpoints c WHERE c.run_id=r.run_id AND c.attempt=1) "
                                            "FROM inv.runs r LEFT JOIN inv.execution_sessions s ON s.run_id=r.run_id WHERE r.run_id=%s",
                                            (run_id,),
                                        ).fetchone()
                                    if row and row[0] == "running" and row[1] >= 1 and row[2] >= 2:
                                        ckpt_cnt = row[2]
                                        break
                                    time.sleep(0.5)
                                assert ckpt_cnt >= 2, f"{label}: expected >=2 checkpoints before kill, got {row}"
                                case_rec["checkpointsPinnedBeforeKill"] = ckpt_cnt

                                req_page.get_by_role("button", name="Nodes 인벤토리", exact=True).click()
                                badge = req_page.get_by_test_id(f"node-status-badge-{node_id}")
                                expect(badge).to_be_visible(timeout=10_000)
                                expect(badge).to_have_text("ONLINE", timeout=10_000)
                                nodes_url = f"{origin}/v1/projects/{project_id}/nodes"
                                headers = {"Authorization": "Bearer " + jwt_fix.token("requester")}
                                with httpx.Client(headers=headers, timeout=3) as reader:
                                    response = reader.get(nodes_url)
                                    assert response.status_code == 200, response.status_code
                                    assert any(n["nodeId"] == node_id and n["status"] == "online"
                                               for n in response.json()["items"])
                                    node_down.set()
                                    time.sleep(0.4)
                                    kill_at = time.monotonic()
                                    daemon_holder["proc"].kill()
                                    daemon_holder["proc"].communicate(timeout=5)
                                    daemon_holder["proc"] = None
                                    previous = _watch_departure(
                                        client=reader, url=nodes_url, badge=badge, node_id=node_id,
                                        owner_dsn=owner_dsn, run_id=run_id, kill_at=kill_at,
                                        duration=disc_sec, sample_interval=sample_int,
                                        case=case_rec, timeline=timeline,
                                    )

                                actual_disc = round(time.monotonic() - kill_at, 2)
                                case_rec["actualDisconnectSeconds"] = actual_disc
                                saw_offline = any(t["nodeStatus"] == "offline" for t in timeline)
                                stayed_running = all(t["runState"] == "running" and t["endedReason"] is None for t in timeline)
                                case_rec["sawOfflineDuringDisconnect"] = saw_offline
                                case_rec["stayedRunningDuringDisconnect"] = stayed_running

                                ensure_logged_in(req_page)
                                req_page.get_by_role("button", name="Runs 실행", exact=True).click()
                                time.sleep(0.6)
                                _open_run_detail_and_wait_shards(req_page, run_id)
                                time.sleep(0.4)
                                case_rec["downShot"] = take_shot(req_page, f"disc_{label}_down.png")

                                # Restart inv-node on same port & state_dir!
                                daemon_holder["proc"], restarted_ep = start_inv_node(
                                    listen_addr=node_listen,
                                    tenant_id=tenant_id,
                                    node_id=node_id,
                                    epoch_id=epoch_id,
                                    profile_version=profile.version,
                                    python_image=python_image,
                                    state_dir=state_dir,
                                    pub_key_file=pub_key_file,
                                    limits_file=limits_file,
                                    server_files=server_files,
                                    peer_policy=peer_policy,
                                    stderr_log=stderr_log,
                                )
                                assert restarted_ep == node_endpoint
                                node_down.clear()
                                assert observer_process.poll() is None
                                if disc_sec == 30:
                                    _verify_short_reconnect(nodes_url, headers, node_id, previous, owner_dsn, case_rec)

                                settle_dl = time.monotonic() + 90.0
                                post_state = "running"
                                while time.monotonic() < settle_dl:
                                    snap = _sample_db_state(owner_dsn, node_id, run_id, time.monotonic() - kill_at)
                                    post_state = snap["runState"]
                                    if post_state in ("recovering", "succeeded", "failed", "cancelled") and snap["leasesHeld"] == 0 and snap["nodeStatus"] == "online":
                                        timeline.append(snap)
                                        break
                                    time.sleep(2.0)
                                case_rec["postReconnectState"] = post_state

                                ensure_logged_in(req_page)

                                if post_state == "succeeded" and not spec["mustObserveOffline"]:
                                    case_rec["outcome"] = "continued_and_succeeded_attempt1"
                                    req_page.get_by_role("button", name="Runs 실행", exact=True).click()
                                    time.sleep(0.8)
                                    _open_run_detail_and_wait_shards(req_page, run_id)
                                    expect(req_page.get_by_test_id("run-detail-status-badge")).to_contain_text("SUCCEEDED", timeout=15_000)
                                    case_rec["finalShot"] = take_shot(req_page, f"disc_{label}_succeeded.png")
                                    ok = stayed_running and actual_disc >= disc_sec
                                    case_rec["status"] = "PASS" if ok else "FAIL"
                                elif post_state == "recovering" and scenario == "leaver":
                                    card25.open_run(c, req_page, run_id)
                                    expect(req_page.get_by_test_id("run-detail-status-badge")).to_contain_text("RECOVERING")
                                    case_rec["leaver"] = card25.holder_leaves(c, run_id)
                                    case_rec["outcome"] = "holder_left_and_another_member_cancelled"
                                    case_rec["status"] = "PASS" if stayed_running and saw_offline else "FAIL"
                                elif post_state == "recovering":
                                    req_page.get_by_role("button", name="Runs 실행", exact=True).click()
                                    time.sleep(0.8)
                                    _open_run_detail_and_wait_shards(req_page, run_id)
                                    expect(req_page.get_by_test_id("run-detail-status-badge")).to_contain_text("RECOVERING", timeout=15_000)
                                    expect(req_page.get_by_test_id("resume-live-checkpoint")).to_contain_text("마지막으로 확정한 2번 저장점부터", timeout=15_000)
                                    rec_main_txt = req_page.locator("main").inner_text()
                                    case_rec["recoveringStaleCheckingTextAbsent"] = (
                                        "장비는 멈췄고 결과를 확인하는 중입니다." not in rec_main_txt
                                    )
                                    case_rec["recoveringShot"] = take_shot(req_page, f"disc_{label}_recovering.png")

                                    req_page.get_by_test_id("run-open-editor").click()
                                    open_btn = req_page.get_by_role("button", name="현재 차수의 파일 열기")
                                    expect(open_btn).to_be_enabled(timeout=15_000)
                                    with req_page.expect_response(lambda r: r.url.endswith("/files")) as of:
                                        open_btn.click()
                                    assert of.value.status == 200
                                    ck_id = of.value.json()["checkoutId"]
                                    req_page.get_by_text("main.py", exact=True).first.click()
                                    buf = req_page.get_by_test_id("workspace-buffer")
                                    buf.fill(buf.input_value() + '\nPath("corrected.txt").write_text("yes")\n')
                                    with req_page.expect_response(lambda r: r.url.endswith(f"/checkouts/{ck_id}/files") and r.request.method == "POST") as sv:
                                        req_page.get_by_test_id("editor-save-btn").click()
                                    assert sv.value.status == 200

                                    # Return from Editor to RunDetail where resume-prepare lives
                                    req_page.get_by_role("button", name="Runs 실행", exact=True).click()
                                    time.sleep(0.8)
                                    req_page.get_by_text(run_id).first.click()
                                    expect(req_page.get_by_test_id("resume-prepare")).to_be_enabled(timeout=15_000)
                                    if scenario == "locks":
                                        # The resumed attempt stays up long enough to look at the lock while it runs.
                                        case_rec["unboundLock"] = card25.unbound_lock(
                                            c, run_id, "\nimport time as held\nheld.sleep(25)\n")

                                    with req_page.expect_response(lambda r: r.url.endswith(f"/v1/runs/{run_id}/bindings") and r.request.method == "POST") as rp:
                                        req_page.get_by_test_id("resume-prepare").click()
                                    assert rp.value.status == 201, rp.value.text()
                                    bind_json = rp.value.json()
                                    res_binding_id = bind_json["bindingId"]
                                    res_appr_id = bind_json["approval"]["approvalId"]
                                    if scenario == "locks":
                                        case_rec["boundLock"] = [card25.bound_lock(c, run_id, res_binding_id, "pending")]
                                    approve_two(res_appr_id, expect_diff=True)
                                    if scenario == "locks":
                                        case_rec["boundLock"].append(card25.bound_lock(c, run_id, res_binding_id, "approved"))

                                    ensure_logged_in(req_page)
                                    req_page.get_by_role("button", name="Runs 실행", exact=True).click()
                                    time.sleep(0.6)
                                    req_page.get_by_text(run_id).first.click()
                                    enq_btn = req_page.get_by_test_id("resume-enqueue")
                                    enq_wait_t0 = time.monotonic()
                                    expect(enq_btn).to_be_enabled(timeout=15_000)
                                    case_rec["resumeEnqueueEnableSeconds"] = round(time.monotonic() - enq_wait_t0, 2)
                                    with req_page.expect_response(lambda r: r.url.endswith("/enqueue") and r.request.method == "POST") as re_q:
                                        enq_btn.click()
                                    assert re_q.value.url.endswith(f"/v1/bindings/{res_binding_id}/enqueue"), re_q.value.url
                                    assert re_q.value.status == 202, re_q.value.text()

                                    if scenario == "locks":
                                        case_rec["boundLock"].append(card25.bound_lock(c, run_id, res_binding_id, "running"))
                                    a2_dl = time.monotonic() + 60.0
                                    a2_state, a2_attempt = "scheduled", 1
                                    while time.monotonic() < a2_dl:
                                        with psycopg.connect(owner_dsn) as conn:
                                            a2_state, a2_attempt = conn.execute(
                                                "SELECT state, attempt FROM inv.runs WHERE run_id=%s", (run_id,)
                                            ).fetchone()
                                        if a2_state in ("succeeded", "failed", "cancelled"):
                                            break
                                        time.sleep(1.0)
                                    with psycopg.connect(owner_dsn) as conn:
                                        s2_row = conn.execute(
                                            "SELECT step_id FROM inv.checkpoint_objects WHERE run_id=%s AND attempt=2 ORDER BY step_id DESC LIMIT 1",
                                            (run_id,),
                                        ).fetchone()
                                        rem_leases = conn.execute(
                                            "SELECT count(*) FROM inv.resource_leases WHERE run_id=%s AND released_at IS NULL", (run_id,)
                                        ).fetchone()[0]
                                        rem_locks = conn.execute(
                                            "SELECT count(*) FROM public.workspace_edit_locks WHERE run_id=%s AND released_at IS NULL", (run_id,)
                                        ).fetchone()[0]
                                    files2 = {}
                                    if s2_row:
                                        raw2 = SnapshotStore(db_kernel, LocalObjects(snapshot_root)).restore(
                                            tenant_id, project_id, run_id, 2, s2_row[0]
                                        )
                                        files2 = {
                                            k: v.decode("utf-8", errors="replace")
                                            for k, v in decode_snapshot(raw2, workspace_id)[1].items()
                                            if k in ("started_from.txt", "result.txt", "corrected.txt", "progress.txt")
                                        }
                                    req_page.get_by_role("button", name="Runs 실행", exact=True).click()
                                    time.sleep(0.8)
                                    _open_run_detail_and_wait_shards(req_page, run_id)
                                    expect(req_page.get_by_test_id("run-detail-status-badge")).to_contain_text("SUCCEEDED", timeout=15_000)
                                    case_rec["finalShot"] = take_shot(req_page, f"disc_{label}_succeeded.png")
                                    case_rec["attempt2Files"] = files2
                                    case_rec["attempt2Leases"] = rem_leases
                                    case_rec["attempt2Locks"] = rem_locks
                                    case_rec["outcome"] = "recovered_and_resumed_succeeded"
                                    ok = (
                                        actual_disc >= disc_sec
                                        and (not spec["mustObserveOffline"] or saw_offline)
                                        and stayed_running
                                        and case_rec["recoveringStaleCheckingTextAbsent"]
                                        and a2_state == "succeeded"
                                        and a2_attempt == 2
                                        and files2.get("started_from.txt") == "200"
                                        and files2.get("result.txt") == "500500"
                                        and files2.get("corrected.txt") == "yes"
                                        and rem_leases == 0
                                        and rem_locks == 0
                                    )
                                    if ok and scenario == "locks":
                                        case_rec["settledLock"] = card25.settled_lock(c, run_id, res_binding_id)
                                    if ok and scenario == "git":
                                        case_rec["git"] = card25.publications(c, run_id)
                                    case_rec["status"] = "PASS" if ok else "FAIL"
                                    if not ok:
                                        report["findings"].append({
                                            "step": f"disconnect_{label}",
                                            "kind": "PRODUCT_BUG",
                                            "summary": f"{label} 끊김 뒤 재개 검증 실패",
                                            "detail": f"disc={actual_disc}s, saw_offline={saw_offline}, stayed_running={stayed_running}, stale_absent={case_rec['recoveringStaleCheckingTextAbsent']}, a2=({a2_state},{a2_attempt},{files2},leases={rem_leases},locks={rem_locks})",
                                        })
                                else:
                                    case_rec["outcome"] = f"unexpected_{post_state}"
                                    case_rec["status"] = "FAIL"
                                    report["findings"].append({
                                        "step": f"disconnect_{label}",
                                        "kind": "PRODUCT_BUG",
                                        "summary": f"{label} 끊김 뒤 기대 상태(RECOVERING) 대신 {post_state}로 종료됨",
                                        "detail": f"disc={actual_disc}s, saw_offline={saw_offline}, stayed_running={stayed_running}, last_timeline={timeline[-1] if timeline else None}",
                                    })
                            except Exception as exc:
                                node_down.clear()
                                case_rec["status"] = "FAIL"
                                case_rec["error"] = traceback.format_exc()[-3000:]
                                for actor, page in pages.items():
                                    try:
                                        page.screenshot(path=str(SHOT_DIR / f"failed_{label}_{actor}.png"), full_page=True)
                                    except Exception:
                                        pass
                                report["findings"].append({
                                    "step": f"disconnect_{label}",
                                    "kind": "TEST_OR_RUNTIME_EXCEPTION",
                                    "summary": f"{label} 끊김 검증 예외",
                                    "detail": str(exc),
                                })
                            report["cases"][label] = case_rec
                    finally:
                        for ctx in contexts.values():
                            ctx.close()
                        browser.close()
        finally:
            stop_workers.set()
            observer_process.terminate()
            try:
                observer_process.wait(timeout=12)
            except subprocess.TimeoutExpired:
                observer_process.kill()
                observer_process.wait()
                raise
            worker_thread.join(timeout=15)
            renewal_worker.close()

        failed = {k: v["status"] for k, v in report["cases"].items() if v.get("status") != "PASS"}
        report["status"] = (
            "PASS"
            if (
                not failed
                and not report["findings"]
                and not report["pageErrors"]
                and not report["workerErrors"]
                and not report["unexpectedAlerts"]
                and not report["sqlAudit"]["unexpectedWriteSql"]
            )
            else "FAIL"
        )
        assert not report["sqlAudit"]["unexpectedWriteSql"], report["sqlAudit"]
        assert not report["pageErrors"], report["pageErrors"]
        assert not report["workerErrors"], report["workerErrors"]
        assert not report["unexpectedAlerts"], report["unexpectedAlerts"]
        assert not failed and not report["findings"], f"failed={failed}, findings={report['findings']}"
    finally:
        OUT_DIR.mkdir(parents=True, exist_ok=True)
        (OUT_DIR / "disconnect-matrix-report.json").write_text(
            json.dumps(report, indent=2, ensure_ascii=False) + "\n", encoding="utf-8"
        )
        proc = daemon_holder["proc"]
        if proc is not None and proc.poll() is None:
            proc.terminate()
            try:
                proc.communicate(timeout=10)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.communicate(timeout=5)
        sql_teardown["active"] = True
        with psycopg.connect(admin_base_dsn, autocommit=True) as conn:
            conn.execute(
                "SELECT pg_terminate_backend(pid) FROM pg_stat_activity WHERE datname=%s AND pid<>pg_backend_pid()",
                (db_name,),
            )
            conn.execute(sql.SQL("DROP DATABASE IF EXISTS {}").format(sql.Identifier(db_name)))
            conn.execute(sql.SQL("DROP ROLE IF EXISTS {}").format(sql.Identifier(runtime_role)))
            conn.execute(sql.SQL("DROP ROLE IF EXISTS {}").format(sql.Identifier(biz_role)))
