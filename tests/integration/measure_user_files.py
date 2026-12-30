"""Disposable real HTTP / PostgreSQL / MinIO round trip, one part in memory."""

from hashlib import sha256
import os
import socket
import threading
import time

import httpx
import pytest
import uvicorn
from inv import user_uploads as files
from inv.s3_client import S3Client, S3Config
from inv.s3_object_store import S3Objects
from test_user_uploads import configure, begin, put


@pytest.mark.postgres
def test_measure(env, tmp_path, monkeypatch):
    size = int(os.environ["MEASURE_MIB"]) * 1024**2
    assert size in (256 * 1024**2, 1024**3)
    monkeypatch.setattr(files, "RELEASE_BYTES", size)
    s3 = S3Client(
        S3Config(
            *(
                os.environ["INV_OBJECT_STORE_" + key]
                for key in ("ENDPOINT", "BUCKET", "ACCESS_KEY_ID", "SECRET_ACCESS_KEY", "REGION")
            )
        )
    )
    a = configure(env, tmp_path, S3Objects("real", "fixture", s3), size)
    server = uvicorn.Server(uvicorn.Config(a.client.app, log_level="warning", access_log=False))
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        worker = threading.Thread(target=server.run, kwargs={"sockets": [sock]}, daemon=True)
        worker.start()
        try:
            deadline = time.monotonic() + 15
            while not server.started:
                assert time.monotonic() < deadline
                time.sleep(0.05)
            with httpx.Client(
                base_url=f"http://127.0.0.1:{sock.getsockname()[1]}",
                headers={"Authorization": a.client.headers["Authorization"]},
                timeout=60,
                trust_env=False,
            ) as client:
                a.client = client
                assert begin(a, size + 1).status_code == 413
                response = begin(a, size)
                assert response.status_code == 201, response.text
                url = a.root + "/uploads/" + response.json()["uploadId"]
                expected = sha256()
                for index in range(size // files.PART):
                    data = os.urandom(files.PART)
                    expected.update(data)
                    response = put(a, url, data, index)
                    assert response.status_code == 200, response.text
                    assert response.json()["sha256"] == sha256(data).hexdigest()
                assert client.post(url + "/complete", json={}).status_code == 202
                deadline = time.monotonic() + 180
                while True:
                    status = client.get(url).json()
                    if status["state"] == "ready":
                        break
                    assert status["state"] == "verifying" and time.monotonic() < deadline
                    time.sleep(0.5)
                f = status["file"]
                assert f["sha256"] == expected.hexdigest() and f["sizeBytes"] == size
                actual, count = sha256(), 0
                with client.stream(
                    "GET",
                    a.root + "/files/" + f["objectId"] + "/versions/" + f["versionId"] + "/content",
                ) as r:
                    assert r.status_code == 200
                    for block in r.iter_bytes():
                        count += len(block)
                        actual.update(block)
                assert count == size and actual.digest() == expected.digest()
                print(
                    "Verified HTTP upload and redownload",
                    size,
                    "bytes",
                    size // files.PART,
                    "parts",
                )
        finally:
            server.should_exit = True
            worker.join(15)
            assert not worker.is_alive()
