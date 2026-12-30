from __future__ import annotations

import hashlib
import json
from pathlib import Path
import sys

import pytest

from tools import role_gateway_apply as gateway
from tools import role_release_manifest as release


ROOT = Path(__file__).resolve().parents[1]


def candidate(path: Path, version: str = "new") -> Path:
    (path / "portal-assets").mkdir(parents=True)
    (path / "default-gateway.conf").write_text("default " + version, encoding="utf-8")
    (path / "portal-gateway.conf").write_text("portal " + version, encoding="utf-8")
    (path / "portal-assets" / "index.html").write_text(version, encoding="utf-8")
    (path / "portal-assets" / "auth-config.js").write_text("config " + version, encoding="utf-8")
    return path


def live(path: Path) -> Path:
    candidate(path, "old")
    (path / "cp-gateway.conf").write_text("cp unchanged", encoding="utf-8")
    (path / "node-mtls.conf").write_text("mtls unchanged", encoding="utf-8")
    return path


def command(code: str = "pass") -> str:
    return f'"{sys.executable}" -c "{code}"'


def test_gateway_apply_preserves_cp_and_mtls(tmp_path: Path) -> None:
    current = live(tmp_path / "live")
    result = gateway.apply(candidate(tmp_path / "candidate"), current, tmp_path / "backup",
                           validate=command(), postcheck=command(), rollback=command(), heartbeat=command())
    assert result["status"] == "APPLIED"
    assert (current / "portal-gateway.conf").read_text() == "portal new"
    assert (current / "cp-gateway.conf").read_text() == "cp unchanged"
    assert (current / "node-mtls.conf").read_text() == "mtls unchanged"
    assert (tmp_path / "backup" / "portal-gateway.conf").read_text() == "portal old"


def test_gateway_postcheck_failure_restores_only_portal(tmp_path: Path) -> None:
    current = live(tmp_path / "live")
    before_cp = (current / "cp-gateway.conf").read_bytes()
    before_mtls = (current / "node-mtls.conf").read_bytes()
    result = gateway.apply(candidate(tmp_path / "candidate"), current, tmp_path / "backup",
                           validate=command(), postcheck=command("raise SystemExit(3)"),
                           rollback=command(), heartbeat=command())
    assert result["status"] == "ROLLED_BACK"
    assert (current / "portal-gateway.conf").read_text() == "portal old"
    assert (current / "portal-assets" / "index.html").read_text() == "old"
    assert (current / "cp-gateway.conf").read_bytes() == before_cp
    assert (current / "node-mtls.conf").read_bytes() == before_mtls


def test_candidate_cannot_replace_cp_or_node_paths(tmp_path: Path) -> None:
    value = candidate(tmp_path / "candidate")
    (value / "node-mtls.conf").write_text("attack", encoding="utf-8")
    with pytest.raises(gateway.ApplyError, match="unmanaged candidate"):
        gateway.apply(value, live(tmp_path / "live"), tmp_path / "backup",
                      validate=command(), postcheck=command(), rollback=command(), heartbeat=command())


def inspection_manifest(tmp_path: Path, image_id: str) -> dict:
    config = tmp_path / "api.json"
    config.write_text("public-test-config", encoding="utf-8")
    return {
        "schemaVersion": release.SCHEMA, "sourceSha": "a" * 40, "composeProject": "synthetic",
        "services": {"control-plane": {"container": "cp", "imageId": image_id}},
        "configFiles": {"api": {"path": str(config), "sha256": hashlib.sha256(config.read_bytes()).hexdigest()}},
    }


def test_release_inspection_binds_image_project_revision_and_config(monkeypatch, tmp_path: Path) -> None:
    image_id = "sha256:" + "b" * 64
    monkeypatch.setattr(release, "_container", lambda container: {
        "container": container, "observed": True, "imageId": image_id, "running": True,
        "composeProject": "synthetic", "revision": "a" * 40,
    })
    result = release.inspect(inspection_manifest(tmp_path, image_id))
    assert result["status"] == "VERIFIED"
    assert result["services"]["control-plane"]["sourceShaBinding"] == "REVISION_LABEL"
    assert "environment" not in json.dumps(result).lower()


def test_release_inspection_fails_closed_on_drift(monkeypatch, tmp_path: Path) -> None:
    monkeypatch.setattr(release, "_container", lambda container: {
        "container": container, "observed": True, "imageId": "sha256:" + "c" * 64,
        "running": True, "composeProject": "other", "revision": None,
    })
    result = release.inspect(inspection_manifest(tmp_path, "sha256:" + "b" * 64))
    assert result["status"] == "DIFFERS"
    assert result["services"]["control-plane"]["matches"] is False


def test_pc3_command_excludes_web_and_never_migrates_or_destroys() -> None:
    source = (ROOT / "deploy/release/pc3-services.sh").read_text(encoding="utf-8")
    assert "SERVICES=(postgres minio control-plane worker)" in source
    assert "alembic" not in source and " down" not in source and "rm" not in source
    assert "INV_RELEASE_BACKUP_RECEIPT" in source and "INV_RELEASE_APPROVED_SHA" in source


def test_gateway_templates_separate_hosts_cookie_cors_and_callback() -> None:
    root = ROOT / "deploy/release/nginx"
    default = (root / "default-gateway.conf.template").read_text(encoding="utf-8")
    portal = (root / "portal-gateway.conf.template").read_text(encoding="utf-8")
    assert "default_server" in default and "return 444" in default
    assert "server_name portal.sv.lan;" in portal
    assert "server_name cp.sv.lan" not in portal
    assert 'proxy_set_header Cookie "";' in portal
    assert "connect-src 'self' https://idp.sv.lan" in portal
    assert "location = /callback" in portal and "access_log off" in portal
    assert "https://cp.sv.lan/callback" not in portal
