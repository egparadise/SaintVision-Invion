"""Run with the isolated deployment proxy and a root-issued writer proof."""

import os
from types import SimpleNamespace
from fastapi.testclient import TestClient
import pytest

from inv.app import create_app
from inv.s3_object_store import S3Objects
from inv.user_upload_maintenance import run_scheduled
from measure_user_files import s3client
from test_user_uploads import begin, configure, put


@pytest.mark.postgres
def test_enabled_upload_tls(env, tmp_path):
    provider = S3Objects("real", os.environ["INV_OBJECT_STORE_PREFIX"], s3client())
    a = configure(env, tmp_path, provider, 1024)
    assert not any(run_scheduled(a.service, env.tenant).values())
    app = create_app(env.db, a.jwt.auth, upload_provider=provider, object_stores=a.stores,
                     monitor_uploads=True)
    with TestClient(app) as client:
        client.headers.update(a.client.headers)
        api = SimpleNamespace(client=client, root=a.root)
        assert client.get(a.root + "/uploads/limits").status_code == 200
        start = begin(api)
        assert start.status_code == 201
        url = a.root + "/uploads/" + start.json()["uploadId"]
        assert put(api, url).status_code == 200
        assert client.post(url + "/complete", json={}).status_code == 202
        f = client.get(url).json()["file"]
        path = a.root + "/files/" + f["objectId"] + "/versions/" + f["versionId"] + "/content"
        assert client.get(path).content == b"abc"


@pytest.mark.postgres
@pytest.mark.parametrize("size", [16 * 1024**2 + 1, 64 * 1024**2])
def test_snapshot_through_internal_tls(env, size):
    import hashlib
    import psycopg
    from inv.snapshots import SnapshotStore
    from test_snapshots import published

    provider = S3Objects("real", os.environ["INV_OBJECT_STORE_PREFIX"], s3client())
    with psycopg.connect(env.owner) as conn:
        conn.execute("INSERT INTO inv.storage_budgets VALUES(%s,%s,%s)", (env.tenant, env.project, size))
    data = os.urandom(size)
    oid = published(env, SnapshotStore(env.db, provider), data)
    with env.db.transaction(env.tenant) as conn:
        entry = conn.execute("SELECT locator, state FROM inv.storage_objects WHERE project_id=%s AND object_id=%s",
                             (env.project, oid)).fetchone()
    assert entry["state"] == "ready"
    if provider.get(entry["locator"], hashlib.sha256(data).hexdigest(), size) != data:
        raise AssertionError("redownload mismatch")
