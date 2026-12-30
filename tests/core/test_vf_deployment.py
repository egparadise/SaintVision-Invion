"""Compose boundary validation uses synthetic values and never starts services."""
import json
import os
from pathlib import Path
import subprocess
import shutil
import pytest

ROOT = Path(__file__).resolve().parents[2]


@pytest.fixture(autouse=True)
def require_docker_cli():
    if not shutil.which("docker"):
        pytest.skip("Docker CLI is required for Compose configuration validation")


def compose_env():
    # Explicitly replace every deployment input; never expose ambient operator settings.
    return {**{k: v for k, v in os.environ.items() if not k.startswith(('INV_', 'POSTGRES_', 'MINIO_'))},
        'INV_WEB_AUTH_CONFIG': str(ROOT / 'README.md'), 'INV_CONFIG_VOLUME': 'vf-synthetic-only',
        'INV_WORKER_CONFIG_VOLUME': 'vf-worker-synthetic-only',
        'INV_POSTGRES_VOLUME': 'vf-postgres-synthetic-only', 'INV_MINIO_VOLUME': 'vf-minio-synthetic-only',
        'INV_MINIO_IMAGE': 'docker.io/coollabsio/minio@sha256:72b4794d7faa001823364f8ee239717141327fc450a3264414f573a6abf3c629',
        'SAINTVISION_DEV_CERT_DIR': 'C:/SaintVision/secrets/synthetic-only',
        'INV_BUSINESS_DSN': 'postgresql+psycopg://synthetic:synthetic@postgres/test',
        'INV_RUNTIME_DSN': 'postgresql://synthetic:synthetic@postgres/test',
        'INV_RECOVERY_EPOCH': '11111111-1111-1111-1111-111111111111',
        'POSTGRES_PASSWORD': 'synthetic-only', 'MINIO_ROOT_USER': 'synthetic',
        'MINIO_ROOT_PASSWORD': 'synthetic-only'}


def test_internal_services_are_not_published_on_all_interfaces():
    result = subprocess.run(['docker', 'compose', '-f', 'docker-compose.prod.yml', 'config', '--format', 'json'],
                            cwd=ROOT, env=compose_env(), capture_output=True, text=True, timeout=20)
    assert result.returncode == 0, 'Synthetic Compose validation failed'
    services = json.loads(result.stdout)['services']
    for service in ('control-plane', 'postgres', 'minio'):
        assert all(p['host_ip'] == '127.0.0.1' for p in services[service]['ports'])


def test_missing_database_password_cannot_fall_back_to_a_default():
    env = compose_env()
    env['POSTGRES_PASSWORD'] = ''
    result = subprocess.run(['docker', 'compose', '-f', 'docker-compose.prod.yml', 'config', '--quiet'],
                            cwd=ROOT, env=env, capture_output=True, text=True, timeout=20)
    assert result.returncode != 0
    assert 'POSTGRES_PASSWORD' in result.stderr


def test_missing_external_cert_dir_cannot_fall_back_to_a_default():
    # The external TLS directory became a required Compose input (no more ./deploy/certs
    # default). This negative test is only meaningful if the SAME full env validates while
    # the variable is present -- otherwise an unrelated missing input, not this one, could
    # be the real cause of the failure below. So gate on that precondition first, and assert
    # the eventual failure names THIS variable rather than whichever required input broke first.
    present = subprocess.run(['docker', 'compose', '-f', 'docker-compose.prod.yml', 'config', '--quiet'],
                             cwd=ROOT, env=compose_env(), capture_output=True, text=True, timeout=20)
    assert present.returncode == 0, f'precondition unmet: full synthetic env must validate, got {present.stderr!r}'
    assert 'SAINTVISION_DEV_CERT_DIR' not in present.stderr, 'variable must not be indicted while it is set'

    env = compose_env()
    env['SAINTVISION_DEV_CERT_DIR'] = ''
    result = subprocess.run(['docker', 'compose', '-f', 'docker-compose.prod.yml', 'config', '--quiet'],
                            cwd=ROOT, env=env, capture_output=True, text=True, timeout=20)
    assert result.returncode != 0
    assert 'SAINTVISION_DEV_CERT_DIR' in result.stderr
