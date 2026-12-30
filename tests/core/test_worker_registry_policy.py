"""The delivery worker takes its model policy from the API's one configuration document."""

from contextlib import contextmanager
import json
from uuid import uuid4

import pytest

import inv.worker as worker
from inv.model_registry_config import configured_registry_policy

TENANT = "00000000-0000-4000-8000-000000000001"
VALID = {
    "version": "operator:1",
    "allowed": [{"licensePolicy": "synthetic", "classification": "internal"}],
}


@pytest.fixture
def start(monkeypatch, tmp_path):
    """Run the worker's entry point up to its first turn; return the Database it built."""
    built = []

    class Database(worker.Database):
        def __init__(self, *args, **kwargs):
            super().__init__(*args, **kwargs)
            built.append(self)

        @contextmanager
        def transaction(self, _tenant):
            class Connection:
                def execute(self, _sql):
                    return None

            yield Connection()

    class Delivery:
        def __init__(self, database, *_args, **_kwargs):
            assert database is built[0]

        def once(self, _tenant):
            return "idle"

    def write(name, value):
        path = tmp_path / name
        path.write_text(value if isinstance(value, str) else json.dumps(value), "utf-8")
        path.chmod(0o600)
        return str(path)

    tls = {"ca_file": "ca", "certificate_file": "certificate", "key_file": "key"}
    monkeypatch.setattr(worker, "Database", Database)
    monkeypatch.setattr(worker, "NodeTLSClient", lambda **_kwargs: object())
    monkeypatch.setattr(worker, "NodeDelivery", lambda *_args, **_kwargs: object())
    monkeypatch.setattr(worker, "DeliveryWorker", Delivery)
    monkeypatch.setattr("sys.argv", ["inv.worker", "--once"])
    monkeypatch.setenv("INV_WORKER_CONFIG", write("worker.json", {"tenantId": TENANT, "tls": tls}))
    monkeypatch.setenv("INV_RUNTIME_DSN", "synthetic-not-used")
    monkeypatch.setenv("INV_RECOVERY_EPOCH", str(uuid4()))
    monkeypatch.delenv("INV_BUILDKIT_PRODUCT_ENABLED", raising=False)

    def run(api):
        if api is None:
            monkeypatch.delenv("INV_API_CONFIG", raising=False)
        else:
            monkeypatch.setenv("INV_API_CONFIG", write("api.json", api))
        worker.main()
        return built[0]

    run.built = built
    return run


def test_worker_gives_its_database_the_policy_the_api_uses(start):
    assert start({"modelRegistryPolicy": VALID}).registry_binding_policy == (
        configured_registry_policy(VALID)
    )


@pytest.mark.parametrize("api", [None, {}])
def test_worker_without_a_configured_policy_keeps_none(start, api):
    assert start(api).registry_binding_policy is None


@pytest.mark.parametrize(
    "api",
    [
        {"modelRegistryPolicy": None},
        {"modelRegistryPolicy": {}},
        {"modelRegistryPolicy": {**VALID, "allowed": []}},
        {"modelRegistryPolicy": {**VALID, "unexpected": "sensitive-sentinel"}},
        '{"modelRegistryPolicy": {}, "modelRegistryPolicy": %s}' % json.dumps(VALID),
    ],
)
def test_worker_never_starts_with_an_invalid_policy(start, api):
    with pytest.raises(SystemExit) as refused:
        start(api)
    assert str(refused.value) == "Explicit delivery worker configuration unavailable"
    assert not start.built
