from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys

import pytest

from tools import role_gateway_apply as gateway
from tools import role_release_manifest as release


ROOT = Path(__file__).absolute().parents[1]
WINDOWS_BASH = Path("C:/Program Files/Git/bin/bash.exe")
BASH = str(WINDOWS_BASH) if os.name == "nt" and WINDOWS_BASH.is_file() else "bash"
SOURCE_SHA = "a" * 40
EPOCH = "00000000-0000-0000-0000-000000000001"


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


def test_gateway_unknown_manager_refused_before_backup(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.delenv("INV_GATEWAY_MANAGER", raising=False)
    current = live(tmp_path / "live")
    before = gateway._tree_digest(current)
    with pytest.raises(gateway.ApplyError, match="INV_GATEWAY_MANAGER"):
        gateway.apply(candidate(tmp_path / "candidate"), current, tmp_path / "backup",
                      validate=command(), postcheck=command(), rollback=command(), heartbeat=command())
    assert gateway._tree_digest(current) == before
    assert not (tmp_path / "backup").exists()


@pytest.mark.parametrize("action,rc,out,err,reason", [
    ("is-enabled", 1, "disabled", "", "not enabled at boot"),
    ("is-enabled", 0, "enabled-runtime", "", "not enabled at boot"),
    ("is-active", 3, "inactive", "", "not running"),
    ("is-active", 3, "failed", "", "not running"),
    ("is-enabled", 1, "not-found", "", "name not found"),
    ("is-enabled", 1, "", "Failed to get unit file state: No such file or directory", "name not found"),
    ("is-active", 1, "", "Access denied", "insufficient permission"),
])
def test_gateway_service_must_survive_boot(monkeypatch, action, rc, out, err, reason):
    def run(args, **kwargs):
        if args[1] == action:
            return subprocess.CompletedProcess(args, rc, out, err)
        return subprocess.CompletedProcess(args, 0, "enabled", "")
    monkeypatch.setattr(subprocess, "run", run)
    with pytest.raises(gateway.ApplyError, match=reason):
        gateway._service("nginx.service")


@pytest.mark.parametrize("message,expected", [
    ('exec: "cat": executable file not found in $PATH', "cannot inspect gateway container"),
    ("No such container: portal", "container name not found"),
], ids=["missing-tool", "missing-container"])
def test_gateway_exec_diagnostics(monkeypatch, message, expected):
    def run(args, **kwargs):
        return subprocess.CompletedProcess(args, 1, "", message)
    monkeypatch.setattr(subprocess, "run", run)
    with pytest.raises(gateway.ApplyError, match=expected):
        gateway._read("docker", "exec", "portal", "cat", "/proc/1/comm")


def test_gateway_type_before_files(monkeypatch, tmp_path):
    monkeypatch.setenv("INV_GATEWAY_MANAGER", "systemd:other.service")
    with pytest.raises(gateway.ApplyError, match="only Nginx"):
        gateway.inspect_manager(tmp_path / "missing")


def test_empty_backup_cannot_remove_portal(tmp_path):
    current = live(tmp_path / "live")
    empty = tmp_path / "empty"
    empty.mkdir()
    with pytest.raises(gateway.ApplyError):
        gateway.rollback_portal(current, empty, rollback=command(), heartbeat=command())
    assert (current / "portal-assets/index.html").read_text() == "old"


@pytest.mark.parametrize("fault", ["restart", "stopped", "wrong-root", "shadow", "missing-config"])
def test_gateway_container_refuses_unconfirmed_lifecycle(tmp_path: Path, monkeypatch, fault):
    current = live(tmp_path / "live")
    monkeypatch.setenv("INV_GATEWAY_MANAGER", "container:portal")
    monkeypatch.setattr(gateway, "_persistent", lambda path: None)
    monkeypatch.setattr(gateway, "_service", lambda unit: None)
    mounts = [{"Destination": name, "Type": "bind", "Source": str(current)}
              for name in ("/etc/nginx/conf.d", "/usr/share/nginx", "/etc/nginx/nginx.conf", "/etc/nginx/certs")]
    if fault == "wrong-root":
        mounts[1]["Source"] = str(tmp_path)
    if fault == "shadow":
        mounts.append({"Destination": "/usr/share/nginx/portal-assets"})
    if fault == "missing-config":
        del mounts[2]
    info = {"Id": "test", "Name": "/portal", "State": {"Running": fault != "stopped"}, "Mounts": mounts,
            "HostConfig": {"RestartPolicy": {"Name": "no" if fault == "restart" else "always"}}}
    monkeypatch.setattr(gateway, "_read", lambda *args: "nginx" if args[-1] == "/proc/1/comm" else json.dumps([info]))
    with pytest.raises(gateway.ApplyError):
        gateway.inspect_manager(current)


def test_gateway_apply_preserves_cp_and_mtls(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setattr(gateway, "inspect_manager", lambda live: {})
    current = live(tmp_path / "live")
    result = gateway.apply(candidate(tmp_path / "candidate"), current, tmp_path / "backup",
                           validate=command(), postcheck=command(), rollback=command(), heartbeat=command())
    assert result["status"] == "APPLIED"
    assert (current / "portal-gateway.conf").read_text() == "portal new"
    assert (current / "cp-gateway.conf").read_text() == "cp unchanged"
    assert (current / "node-mtls.conf").read_text() == "mtls unchanged"
    assert (tmp_path / "backup" / "portal-gateway.conf").read_text() == "portal old"


def test_gateway_postcheck_failure_restores_only_portal(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setattr(gateway, "inspect_manager", lambda live: {})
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


def test_manual_portal_rollback_restores_backup_without_touching_cp(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setattr(gateway, "inspect_manager", lambda live: {})
    current = live(tmp_path / "live")
    backup = tmp_path / "backup"
    assert gateway.apply(candidate(tmp_path / "candidate"), current, backup,
                         validate=command(), postcheck=command(), rollback=command(),
                         heartbeat=command())["status"] == "APPLIED"
    result = gateway.rollback_portal(current, backup, rollback=command(), heartbeat=command())
    assert result["status"] == "ROLLED_BACK"
    assert (current / "portal-assets" / "index.html").read_text() == "old"
    assert (current / "cp-gateway.conf").read_text() == "cp unchanged"
    assert backup.joinpath("portal-assets", "index.html").read_text() == "old"


def inspection_manifest(tmp_path: Path, image_id: str) -> dict:
    config = tmp_path / "api.json"
    config.write_text("public-test-config", encoding="utf-8")
    return {
        "schemaVersion": release.SCHEMA, "sourceSha": SOURCE_SHA, "composeProject": "synthetic",
        "alembicVersion": "0057_release_acceptance_quorum", "controlEpoch": EPOCH,
        "services": {name: {"container": "saintvision-"+name, "imageId": image_id}
                     for name in sorted(release.CANDIDATE)},
        "configFiles": {"api": {"path": str(config), "sha256": hashlib.sha256(config.read_bytes()).hexdigest()}},
    }


def observed_database() -> dict:
    return {"observed": True, "alembicVersion": "0057_release_acceptance_quorum", "controlEpoch": EPOCH}


@pytest.mark.parametrize("case", [
    "external", "wrong-id", "missing-digest", "wrong-digest", "product-revision", "unmarked-minio",
])
def test_release_manifest_image_binding(tmp_path, monkeypatch, case):
    image = "sha256:" + "b" * 64
    digest = "example/store@sha256:" + "c" * 64
    manifest = inspection_manifest(tmp_path, image)
    service = manifest["services"]["minio"]
    if case not in ("product-revision", "unmarked-minio"):
        service.update(external=True, repoDigest="docker.io/" + digest)
    if case == "missing-digest":
        del service["repoDigest"]
    path = tmp_path / "manifest.json"
    path.write_text(json.dumps(manifest))
    if case == "missing-digest":
        with pytest.raises(release.InspectionError, match="repoDigest"):
            release._manifest(path)
        return
    monkeypatch.setattr(release, "_database", observed_database)
    monkeypatch.setattr(release, "_container", lambda container: {
        "container": container, "observed": True, "running": True, "composeProject": "synthetic",
        "imageId": "sha256:" + "d" * 64 if case == "wrong-id" and container == "saintvision-minio" else image,
        "revision": "f" * 40 if container == ("saintvision-worker" if case == "product-revision"
                                             else "saintvision-minio") else SOURCE_SHA,
    })

    def inspect_image(args, **kwargs):
        assert args == ["docker", "image", "inspect", "--format", "{{json .RepoDigests}}", image]
        assert case in ("external", "wrong-digest")
        return subprocess.CompletedProcess(args, 0, json.dumps(["other/store@sha256:" + "d"*64, digest[:-1]+"0" if case == "wrong-digest" else digest]))

    monkeypatch.setattr(subprocess, "run", inspect_image)
    result = release.inspect(release._manifest(path))
    assert result["status"] == ("VERIFIED" if case == "external" else "DIFFERS")


@pytest.mark.parametrize("service", ["control-plane", "worker", "observer", "minio", "external-store"])
def test_external_only_on_expected_store(tmp_path, service):
    manifest = inspection_manifest(tmp_path, "sha256:"+"b"*64)
    if service == "external-store":
        manifest["services"][service] = manifest["services"].pop("minio")
    item = manifest["services"][service]
    item.update(external=True, repoDigest="example/store@sha256:"+"c"*64)
    if service == "minio":
        item["container"] = "saintvision-control-plane"
    path = tmp_path / "release.json"
    path.write_text(json.dumps(manifest))
    with pytest.raises(release.InspectionError):
        release._manifest(path)


@pytest.mark.parametrize("name", ["control-plane", "worker", "observer"])
def test_candidate_requires_product_revision(tmp_path, monkeypatch, name):
    image = "sha256:"+"d"*64
    manifest = inspection_manifest(tmp_path, image)
    monkeypatch.setattr(release, "_database", observed_database)
    monkeypatch.setattr(release, "_container", lambda container: {
        "container": container, "observed": True, "running": True, "imageId": image,
        "composeProject": "synthetic", "revision": None if container == "saintvision-"+name else SOURCE_SHA,
    })
    result = release.inspect(manifest)
    assert result["configuration"] == "candidate-five" and result["status"] == "DIFFERS"
    assert not result["services"][name]["matches"]


def test_legacy_is_explicit_and_partial_sets_refused(tmp_path, monkeypatch):
    image = "sha256:"+"d"*64
    manifest = inspection_manifest(tmp_path, image)
    monkeypatch.setattr(release, "_database", observed_database)
    monkeypatch.setattr(release, "_container", lambda container: {
        "container": container, "observed": True, "running": True, "imageId": image,
        "composeProject": "synthetic", "revision": None,
    })
    path = tmp_path / "inventory.json"
    path.write_text(json.dumps(manifest))
    assert release.main(["inspect", "--manifest", str(path), "--expect", "legacy-four"]) == 2
    del manifest["services"]["observer"]
    path.write_text(json.dumps(manifest))
    assert release.main(["inspect", "--manifest", str(path)]) == 2
    assert release.main(["inspect", "--manifest", str(path), "--expect", "legacy-four"]) == 0
    result = release.inspect(manifest, expect="legacy-four")
    assert result["configuration"] == "legacy-four" and result["status"] == "VERIFIED"
    assert result["services"]["worker"]["sourceShaBinding"] == "REVISION_UNVERIFIED_IMAGE_ID_ONLY"
    del manifest["services"]["worker"]
    with pytest.raises(release.InspectionError):
        release.inspect(manifest)


def test_release_inspection_binds_image_project_revision_database_and_config(monkeypatch, tmp_path: Path) -> None:
    image_id = "sha256:" + "b" * 64
    monkeypatch.setattr(release, "_container", lambda container: {
        "container": container, "observed": True, "imageId": image_id, "running": True,
        "composeProject": "synthetic", "revision": SOURCE_SHA,
    })
    monkeypatch.setattr(release, "_database", observed_database)
    result = release.inspect(inspection_manifest(tmp_path, image_id))
    assert result["status"] == "VERIFIED"
    assert result["services"]["control-plane"]["sourceShaBinding"] == "REVISION_LABEL"
    assert result["database"]["matches"] is True
    assert "environment" not in json.dumps(result).lower()


def test_release_inspection_fails_closed_on_drift(monkeypatch, tmp_path: Path) -> None:
    monkeypatch.setattr(release, "_container", lambda container: {
        "container": container, "observed": True, "imageId": "sha256:" + "c" * 64,
        "running": True, "composeProject": "other", "revision": None,
    })
    monkeypatch.setattr(release, "_database", observed_database)
    result = release.inspect(inspection_manifest(tmp_path, "sha256:" + "b" * 64))
    assert result["status"] == "DIFFERS"
    assert result["services"]["control-plane"]["matches"] is False


def test_release_inspection_fails_closed_on_database_drift(monkeypatch, tmp_path: Path) -> None:
    image_id = "sha256:" + "b" * 64
    monkeypatch.setattr(release, "_container", lambda container: {
        "container": container, "observed": True, "imageId": image_id, "running": True,
        "composeProject": "synthetic", "revision": SOURCE_SHA,
    })
    monkeypatch.setattr(release, "_database", lambda: {**observed_database(), "controlEpoch": "different"})
    result = release.inspect(inspection_manifest(tmp_path, image_id))
    assert result["status"] == "DIFFERS"
    assert result["database"]["matches"] is False


def bash_path(path: Path) -> str:
    value = path.as_posix()
    if os.name == "nt" and len(value) >= 3 and value[1:3] == ":/":
        return "/" + value[0].lower() + value[2:]
    return value


def fake_docker(tmp_path: Path) -> tuple[Path, Path]:
    directory = tmp_path / "bin"
    directory.mkdir()
    executable = directory / "docker"
    log = tmp_path / "docker.log"
    executable.write_text(r'''#!/usr/bin/env bash
set -eu
printf '%s\n' "$*" >> "$FAKE_DOCKER_LOG"
case "${1:-}" in
  volume)
    [[ "${FAKE_DOCKER_MODE:-}" != "missing-volume" ]] || exit 1
    ;;
  inspect)
    if [[ "$*" == *"config-hash"* ]]; then printf '%064d\n' 0; exit 0; fi
    if [[ "$*" == *"State.StartedAt"* ]]; then echo 2020-01-01T00:00:00+00:00; exit 0; fi
    container="${!#}"
    if [[ "$*" == *'{{.Image}}'* ]]; then
      case "$container" in
        postgres) n=1 ;;
        control-plane) n=3 ;;
        worker) n=4 ;;
        *) n=2 ;;
      esac
      if [[ "$FAKE_DOCKER_MODE" == wrong-image ]]; then n=5; fi
      printf 'sha256:%064d\n' 0 | tr 0 "$n"
      exit 0
    fi
    if [[ "$container" == "saintvision-postgres" ]]; then
      [[ "${FAKE_DOCKER_MODE:-}" != "wrong-volume" ]] || { echo other-volume; exit 0; }
      echo pg-existing
    else
      echo minio-existing
    fi
    ;;
  exec)
    case "${FAKE_DOCKER_MODE:-}" in
      empty-db) echo 'saintvision|0|0' ;;
      wrong-db) echo 'other|1|1' ;;
      *) echo 'saintvision|1|1' ;;
    esac
    ;;
  image)
    if [[ "$*" == *'{{.Id}}'* ]]; then
      [[ "$FAKE_DOCKER_MODE" != missing-server ]] || exit 1
      printf 'sha256:%064d\n' 0 | tr 0 2
    elif [[ "$FAKE_DOCKER_MODE" == missing-mc ]]; then exit 1
    fi
    ;;
  compose)
    if [[ "$*" == *"config --hash"* ]]; then printf 'postgres %064d\nminio %064d\n' 0 0; fi
    if [[ "$*" == *"config --images"* ]]; then echo fixture; fi
    if [[ "$*" == *"config --services"* && "$FAKE_DOCKER_MODE" != missing-observer ]]; then echo observer; fi
    if [[ "$*" == *"inv.observer_worker --release --check"* && "$FAKE_DOCKER_MODE" == missing-cert ]]; then exit 1; fi
    if [[ "$*" == *"ps -q "* ]]; then echo "${!#}"; fi
    if [[ "$*" == *" up "* && "$*" == *" -f "*" -f "* ]]; then
      for arg in "$@"; do
        if [[ -f "$arg" && "$arg" != *.yml ]]; then cat "$arg" >> "$FAKE_DOCKER_LOG"; fi
      done
    fi
    ;;
esac
''', encoding="utf-8")
    executable.chmod(0o755)
    return directory, log


def pc3_environment(tmp_path: Path, docker_dir: Path, log: Path, mode: str = "") -> dict:
    receipt = tmp_path / "backup.json"
    receipt.write_text(json.dumps({
        "schemaVersion": "role-release-backup:1", "status": "completed", "sourceSha": SOURCE_SHA,
        "database": "saintvision", "postgresVolume": "pg-existing", "minioVolume": "minio-existing",
        "backupCompletedAt": "2021-01-01T00:00:00+00:00",
        "workspaceData": {n: {"state": "backed-up", "archiveSha256": "e"*64}
                          for n in ("objects", "working", "restore")},
    }), encoding="utf-8")
    return {
        **os.environ,
        "PATH": bash_path(docker_dir) + os.pathsep + os.environ["PATH"],
        "FAKE_DOCKER_LOG": bash_path(log), "FAKE_DOCKER_MODE": mode,
        "INV_RELEASE_COMPOSE_PROJECT": "synthetic", "INV_POSTGRES_VOLUME": "pg-existing",
        "INV_MINIO_IMAGE": "fixture/server@sha256:" + "d" * 64,
        "INV_MINIO_VOLUME": "minio-existing", "INV_CONFIG_VOLUME": "config-existing",
        "INV_WORKER_CONFIG_VOLUME": "worker-config-existing", "INV_RELEASE_EXECUTE": "1",
        "INV_RELEASE_SOURCE_SHA": SOURCE_SHA, "INV_RELEASE_APPROVED_SHA": SOURCE_SHA,
        "INV_RELEASE_BACKUP_RECEIPT": str(receipt),
    }


def pc3_script() -> str:
    if os.name == "nt":
        root = subprocess.check_output([BASH, "-c", "pwd"], text=True, encoding="utf-8").strip()
        return root + "/deploy/release/pc3-services.sh"
    return bash_path(ROOT / "deploy/release/pc3-services.sh")


def run_pc3(tmp_path: Path, action: str = "up", mode: str = "") -> tuple[subprocess.CompletedProcess, str]:
    docker_dir, log = fake_docker(tmp_path)
    elsewhere = tmp_path / "different-directory"
    elsewhere.mkdir()
    result = subprocess.run(
        [BASH, pc3_script(), action],
        cwd=elsewhere, env=pc3_environment(tmp_path, docker_dir, log, mode),
        capture_output=True, text=True, encoding="utf-8", timeout=30, check=False,
    )
    return result, log.read_text(encoding="utf-8") if log.exists() else ""


def test_pc3_up_from_different_directory_uses_fixed_project_existing_volumes_and_no_build(tmp_path: Path) -> None:
    result, log = run_pc3(tmp_path)
    assert result.returncode == 0, result.stderr
    assert "--project-name synthetic" in log
    assert "volume inspect pg-existing" in log and "volume inspect minio-existing" in log
    assert "up -d --no-build --pull=never --no-deps control-plane worker observer" in log


@pytest.mark.parametrize("mode", ["missing-volume", "wrong-volume", "empty-db", "wrong-db",
                                   "missing-server", "wrong-image", "missing-mc", "missing-observer", "missing-cert"])
def test_pc3_up_rejects_missing_or_unexpected_storage_before_starting(tmp_path: Path, mode: str) -> None:
    result, log = run_pc3(tmp_path, mode=mode)
    assert result.returncode != 0
    assert " up " not in log


def test_pc3_full_rollback_pins_all_previous_images_without_build_or_pull(tmp_path: Path) -> None:
    services = {
        name: {"container": name, "imageId": "sha256:" + str(index + 1) * 64}
        for index, name in enumerate(("postgres", "minio", "control-plane", "worker"))
    }
    manifest = tmp_path / "previous.json"
    manifest.write_text(json.dumps({
        "schemaVersion": release.SCHEMA, "sourceSha": "b" * 40, "composeProject": "synthetic",
        "alembicVersion": "old", "controlEpoch": EPOCH, "services": services, "configFiles": {},
    }), encoding="utf-8")
    docker_dir, log_path = fake_docker(tmp_path)
    env = pc3_environment(tmp_path, docker_dir, log_path)
    env["INV_RELEASE_ROLLBACK_MANIFEST"] = str(manifest)
    for action in ("preflight", "rollback"):
        rejected = subprocess.run([BASH, pc3_script(), action], cwd=tmp_path, env=env, capture_output=True)
        assert rejected.returncode != 0 and b"must pin" in rejected.stderr
    env["INV_RELEASE_LEGACY_FOUR"] = "1"
    result = subprocess.run(
        [BASH, pc3_script(), "rollback"],
        cwd=tmp_path, env=env, capture_output=True, text=True, encoding="utf-8", timeout=30, check=False,
    )
    assert result.returncode == 0, result.stderr
    log = log_path.read_text(encoding="utf-8")
    assert "stop observer" in log
    assert "tag sha256:" not in log
    for name, service in services.items():
        assert f'{name}:\n    image: "{service["imageId"]}"' in log
    assert "up -d --no-build --pull=never" in log


@pytest.mark.parametrize("image", ["", "fixture/server:latest", "fixture/server@sha256:abcd",
                                   "fixture/server:tag@sha256:" + "a" * 64])
def test_pc3_server_requires_digest(tmp_path, image):
    directory, log = fake_docker(tmp_path)
    env = pc3_environment(tmp_path, directory, log)
    env["INV_MINIO_IMAGE"] = image
    result = subprocess.run([BASH, pc3_script(), "up"], env=env, capture_output=True, timeout=30)
    assert result.returncode == 2 and b"INV_MINIO_IMAGE" in result.stderr
    assert not log.exists()


def test_mc_preflight_uses_audit_pin():
    from tools.attest_part_writer import IMAGE
    source = (ROOT / "deploy/release/pc3-services.sh").read_text(encoding="utf-8")
    assert f"readonly MC_IMAGE='{IMAGE}'" in source


def test_pc3_and_compose_lock_storage_and_never_migrate_or_destroy() -> None:
    source = (ROOT / "deploy/release/pc3-services.sh").read_text(encoding="utf-8")
    compose = (ROOT / "docker-compose.prod.yml").read_text(encoding="utf-8")
    assert "SERVICES=(postgres minio control-plane worker observer)" in source
    assert "alembic upgrade" not in source and " down " not in source and "volume rm" not in source
    assert "INV_RELEASE_BACKUP_RECEIPT" in source and "INV_RELEASE_APPROVED_SHA" in source
    assert compose.count("external: true") >= 4
    assert "INV_POSTGRES_VOLUME" in compose and "INV_MINIO_VOLUME" in compose


def test_gateway_templates_support_tls_logging_timeouts_and_independent_certificates() -> None:
    root = ROOT / "deploy/release/nginx"
    default = (root / "default-gateway.conf.template").read_text(encoding="utf-8")
    portal = (root / "portal-gateway.conf.template").read_text(encoding="utf-8")
    main = (root / "nginx.conf").read_text(encoding="utf-8")
    assert "default_server" in default and "return 444" in default
    assert "@DEFAULT_CERTIFICATE@" in default and "cp.crt" not in default
    assert "server_name portal.sv.lan;" in portal and "server_name cp.sv.lan" not in portal
    assert "@PORTAL_CERTIFICATE@" in portal and "@UPSTREAM_SCHEME@" in portal
    assert "proxy_ssl_verify on" in portal and "proxy_ssl_trusted_certificate @UPSTREAM_CA@" in portal
    assert "proxy_read_timeout 24h" in portal and "proxy_read_timeout 3600s" in portal
    assert "proxy_set_header traceparent $gateway_traceparent" in portal
    assert "access_log /dev/stdout privacy" in portal and "gateway_access" in main
    assert "Strict-Transport-Security" in portal and "Referrer-Policy" in portal
    assert 'proxy_set_header Cookie "";' in portal
    assert "location = /callback" in portal and "access_log off" in portal
    assert "https://cp.sv.lan/callback" not in portal


def test_pc5_preflight_covers_login_14_crl_observer_and_missing_services() -> None:
    source = (ROOT / "deploy/release/pc5-preflight.ps1").read_text(encoding="utf-8")
    assert "SaintVisionObserver" in source and "80, 443, 9443" in source
    assert "sv-https-root-g2.crl" in source and "sv-https-issuing-g2.crl" in source
    assert "sv-https-crls-g2.pem" in source and "ErrorAction SilentlyContinue" in source
    assert "'Missing'" in source and "operationalAcceptance = $false" in source


@pytest.mark.parametrize("missing", ["INV_RELEASE_EXECUTE", "INV_RELEASE_APPROVED_SHA", "INV_RELEASE_BACKUP_RECEIPT"])
def test_recovery_helper_cannot_start_without_approval(tmp_path, missing):
    directory, log = fake_docker(tmp_path)
    env = pc3_environment(tmp_path, directory, log)
    env.pop(missing)
    outcome = subprocess.run([sys.executable, ROOT / "tools/recover_pc3_data.py"], env=env, capture_output=True)
    assert outcome.returncode != 0 and b"PC3 refused" in outcome.stderr
    assert not log.exists()


@pytest.mark.parametrize("case", ["absent", "stale", "different", "unavailable"])
def test_backup_evidence_before_up(tmp_path, case):
    directory, log = fake_docker(tmp_path)
    env = pc3_environment(tmp_path, directory, log)
    env["INV_WORKSPACE_BACKUP_DIR"] = str(tmp_path)
    receipt = Path(env["INV_RELEASE_BACKUP_RECEIPT"])
    data = json.loads(receipt.read_text())
    if case == "absent":
        data["workspaceData"]["working"] = {"state": "absent-before-first-upgrade"}
    elif case == "stale":
        data["backupCompletedAt"] = "2019-01-01T00:00:00Z"
    elif case == "different":
        (tmp_path / "objects.tar").write_bytes(b"wrong")
    receipt.write_text(json.dumps(data))
    outcome = subprocess.run([BASH, pc3_script(), "up"], env=env, capture_output=True)
    if case == "unavailable":
        assert outcome.returncode == 0 and b"SHA-256 NOT verified" in outcome.stderr
    else:
        assert outcome.returncode != 0
        assert not log.exists() or " up " not in log.read_text()


@pytest.mark.parametrize("service", sorted(release.CANDIDATE))
def test_release_inspection_rejects_arbitrary_container(tmp_path, service):
    manifest = inspection_manifest(tmp_path, "sha256:" + "a"*64)
    manifest["services"][service]["container"] = "other-" + service
    with pytest.raises(release.InspectionError, match="unexpected container"):
        release.inspect(manifest)
