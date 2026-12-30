"""Disposable real HTTP / PostgreSQL / MinIO round trip, one part in memory."""

from hashlib import sha256
import os
import multiprocessing
from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace
from pathlib import Path

import psycopg
from inv.app import create_app
from inv.db import Database
from inv.identity import AccessTokens
from inv.object_store import ObjectStoreRegistry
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


def serve(sock, dsn, epoch, tenant, issuer, audience, path, size):
    files.RELEASE_BYTES = size
    auth = AccessTokens(
        tenant_id=tenant,
        issuer=issuer,
        audience=audience,
        client_ids=["synthetic-web"],
        jwks_file=path,
    )
    provider = S3Objects("real", "fixture", s3client())
    app = create_app(
        Database(dsn, recovery_epoch=epoch),
        auth,
        upload_provider=provider,
        object_stores=ObjectStoreRegistry([provider]),
    )
    uvicorn.Server(uvicorn.Config(app, log_level="warning", access_log=False)).run(sockets=[sock])


def transfer(base, root, token, size, barrier):
    with httpx.Client(
        base_url=base, headers={"Authorization": "Bearer " + token}, timeout=60, trust_env=False
    ) as client:
        a = SimpleNamespace(client=client, root=root)
        assert begin(a, size + 1).status_code == 413
        response = begin(a, size)
        barrier.wait(timeout=15)
        assert response.status_code == 201, response.text
        url = a.root + "/uploads/" + response.json()["uploadId"]
        expected = sha256()
        for index in range(size // files.PART):
            data = os.urandom(files.PART)
            expected.update(data)
            response = put(a, url, data, index)
            assert response.status_code == 200, response.text
            assert response.json()["sha256"] == sha256(data).hexdigest()
        barrier.wait(timeout=60)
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


def s3client():
    return S3Client(
        S3Config(
            *(
                os.environ["INV_OBJECT_STORE_" + key]
                for key in ("ENDPOINT", "BUCKET", "ACCESS_KEY_ID", "SECRET_ACCESS_KEY", "REGION")
            )
        )
    )


@pytest.mark.postgres
@pytest.mark.parametrize("mib,users", [(256, 1), (1024, 1), (1024, 2)])
def test_measure(env, tmp_path, mib, users):
    size = mib * 1024**2
    a = configure(env, tmp_path, S3Objects("real", "fixture", s3client()), size * users)
    jwt = a.jwt
    if users == 2:
        with psycopg.connect(env.owner) as conn:
            conn.execute(
                "UPDATE inv.user_upload_limits SET max_active=2 WHERE tenant_id=%s", (env.tenant,)
            )
            conn.execute(
                """INSERT INTO inv.project_grants(tenant_id,project_id,subject_id,can_request,can_approve)
                VALUES(%s,%s,%s,true,false)""",
                (env.tenant, env.project, jwt.subject("second")),
            )
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        base = f"http://127.0.0.1:{sock.getsockname()[1]}"
        worker = multiprocessing.get_context("spawn").Process(
            target=serve,
            args=(
                sock,
                env.runtime,
                env.epoch,
                env.tenant,
                jwt.issuer,
                jwt.audience,
                jwt.path,
                size,
            ),
        )
        worker.start()
        try:
            deadline = time.monotonic() + 30
            with httpx.Client(base_url=base, trust_env=False) as probe:
                while True:
                    try:
                        if probe.get("/healthz").status_code == 200:
                            break
                    except httpx.ConnectError:
                        pass
                    assert worker.is_alive() and time.monotonic() < deadline
                    time.sleep(0.1)

            def memory(key):
                return next(
                    int(line.split()[1])
                    for line in Path(f"/proc/{worker.pid}/status").read_text().splitlines()
                    if line.startswith(key + ":")
                )

            baseline = memory("VmRSS")
            barrier = threading.Barrier(users)
            with ThreadPoolExecutor(users) as pool:
                jobs = [
                    pool.submit(transfer, base, a.root, jwt.token(actor), size, barrier)
                    for actor in ("requester", "second")[:users]
                ]
                for job in jobs:
                    job.result()
            print(
                "SERVER MiB",
                mib,
                "users",
                users,
                "baseline KiB",
                baseline,
                "peak KiB",
                memory("VmHWM"),
                "CLIENT peak KiB",
                next(
                    int(line.split()[1])
                    for line in Path("/proc/self/status").read_text().splitlines()
                    if line.startswith("VmHWM:")
                ),
            )
        finally:
            worker.terminate()
            worker.join(15)
            if worker.is_alive():
                worker.kill()
                worker.join()
            assert worker.exitcode == 0 or worker.exitcode == -15
