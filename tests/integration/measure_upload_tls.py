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
