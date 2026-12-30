"""Project file round trips across the HTTP and PostgreSQL boundaries."""

from hashlib import sha256
from types import SimpleNamespace
from uuid import uuid4
import psycopg
import pytest
from fastapi.testclient import TestClient
from inv import user_uploads as files
from inv.app import create_app
from inv.control import Control
from inv.errors import DomainError
from inv.object_store import ObjectStoreRegistry
from inv.s3_object_store import S3Objects
from jwt_support import jwt_fixture
from test_storage_part_intents import Bucket

pytestmark = pytest.mark.postgres


def configure(env, tmp_path, provider, size):
    jwt = jwt_fixture(tmp_path, env.tenant)
    with psycopg.connect(env.owner) as conn:
        conn.execute(
            "INSERT INTO inv.storage_budgets VALUES(%s,%s,%s)", (env.tenant, env.project, size)
        )
        conn.execute("INSERT INTO inv.user_upload_limits VALUES(%s,1,%s)", (env.tenant, size))
        conn.execute(
            """INSERT INTO inv.project_grants(tenant_id,project_id,subject_id,can_request,can_approve)
            VALUES(%s,%s,%s,true,false)""",
            (env.tenant, env.project, jwt.subject("requester")),
        )
    stores = ObjectStoreRegistry([provider])
    client = TestClient(
        create_app(env.db, jwt.auth, object_stores=stores, upload_provider=provider)
    )
    token = jwt.token("requester")
    client.headers["Authorization"] = "Bearer " + token
    return SimpleNamespace(
        client=client,
        root=f"/v1/projects/{env.project}/storage",
        stores=stores,
        user=jwt.auth.verify(token).principal,
        service=files.Uploads(Control(env.db), provider, stores),
        jwt=jwt,
    )


@pytest.fixture
def api(env, tmp_path):
    return configure(env, tmp_path, S3Objects("test", "fixture", Bucket()), 100)


def begin(a, size=3, key="file1", name="file.html"):
    return a.client.post(
        a.root + "/uploads", headers={"Idempotency-Key": key}, json=dict(name=name, sizeBytes=size)
    )


def put(a, url, body=b"abc", index=0):
    return a.client.put(
        url + f"/parts/{index}", content=body, headers={"Content-Type": "application/octet-stream"}
    )


def test_roundtrip(env, api):
    a = api
    start = begin(a)
    assert start.status_code == 201, start.text
    assert begin(a).json() == start.json()
    assert begin(a, 4).status_code == 409
    assert begin(a, key="more").status_code == 409
    url = a.root + "/uploads/" + start.json()["uploadId"]
    assert a.client.post(url + "/complete", json={}).status_code == 409
    part = put(a, url)
    assert part.status_code == 200, part.text
    assert put(a, url).json() == part.json()
    assert put(a, url, b"bad").status_code == 409
    assert a.client.get(url).json()["parts"] == [part.json()]
    assert a.client.get(a.root + "/files").json()["items"] == []
    assert a.client.post(url + "/complete", json={}).status_code == 202
    status = a.client.get(url).json()
    assert status["state"] == "ready", status
    assert a.client.post(url + "/complete", json={}).status_code == 200
    assert a.client.delete(url).status_code == 409
    f = status["file"]
    assert a.client.get(a.root + "/files").json()["items"] == [f]
    assert a.client.get(a.root + "/files/resolve", params={"uri": f["uri"]}).json() == f
    assert (
        a.client.get(a.root + "/files/resolve", params={"uri": f["uri"] + "/a"}).status_code == 422
    )
    path = a.root + "/files/" + f["objectId"] + "/versions/" + f["versionId"] + "/content"
    r = a.client.get(path)
    assert r.content == b"abc" and r.headers["x-content-type-options"] == "nosniff"
    assert r.headers["content-disposition"].startswith("attachment")
    from base64 import b64decode
    from inv.ids import new_id
    from inv.workspace_files import decode_snapshot

    workspace = new_id("wsp")
    payload = a.client.get(
        path.removesuffix("content") + "workspace-input", params={"workspaceId": workspace}
    ).json()
    snap, content = decode_snapshot(b64decode(payload["snapshotBase64"]), workspace)
    assert content == {"input.bin": b"abc"}
    assert snap["files"][0]["executable"] is False
    assert f["sha256"] == sha256(b"abc").hexdigest()
    kw = dict(
        tenant_id=env.tenant,
        project_id=env.project,
        object_id=f["objectId"],
        version_id=f["versionId"],
        content_hash=f["sha256"],
        size_bytes=3,
    )
    with env.db.transaction(env.tenant) as conn:
        assert list(files.iter_verified_bytes(conn, a.stores, **kw)) == [b"abc"]
        for k, v in (
            ("version_id", uuid4()),
            ("size_bytes", 2),
            ("content_hash", "0" * 64),
            ("project_id", "other"),
        ):
            with pytest.raises(DomainError):
                list(files.iter_verified_bytes(conn, a.stores, **{**kw, k: v}))
    with env.db.transaction(env.other) as conn:
        assert not conn.execute("SELECT * FROM inv.user_upload_parts").fetchall()
        with pytest.raises(DomainError):
            list(files.iter_verified_bytes(conn, a.stores, **kw))
    a.client.headers["Authorization"] = "Bearer " + a.jwt.token("alice")
    assert a.client.get(path).status_code == 403


def test_validation(api):
    assert begin(api, 0).status_code == 422
    assert begin(api, 1024**3 + 1).status_code == 413
    assert begin(api, 101).status_code == 409
    for name in ("../file", "a\rb", "", "a:b"):
        assert begin(api, name=name).status_code == 422
    assert api.client.get(api.root + "/uploads/limits").json()["availableBytes"] == 100


def test_cancel_while_verifying(env, api, monkeypatch):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Event
    from inv import part_authority
    from inv.user_upload_maintenance import maintain
    from db_integrity import suspended_triggers

    uid = begin(api).json()["uploadId"]
    url = api.root + "/uploads/" + uid
    assert put(api, url).status_code == 200
    service = api.service
    args = api.user, env.project, uid
    assert service.transition(*args) == "verifying"
    assert service.transition(*args) == "verifying"
    entered, release = Event(), Event()
    get = service.provider.get

    def pause(*params):
        entered.set()
        assert release.wait(10)
        return get(*params)

    monkeypatch.setattr(service.provider, "get", pause)
    with ThreadPoolExecutor(1) as pool:
        task = pool.submit(service.verify, *args)
        try:
            assert entered.wait(5)
            assert api.client.delete(url).status_code == 200
        finally:
            release.set()
        task.result()
    assert api.client.get(url).json()["state"] == "cancelled"
    assert api.client.get(api.root + "/files").json()["items"] == []
    bucket = service.provider.client
    saved = bucket.data.copy()

    def due():
        with psycopg.connect(env.owner) as conn:
            with suspended_triggers(conn, "inv.user_upload_parts"):
                conn.execute(
                    "UPDATE inv.user_upload_parts SET due_at=clock_timestamp() WHERE upload_id=%s",
                    (uid,),
                )

    due()
    monkeypatch.setattr(
        part_authority, "require_exclusive_writer", lambda _: (_ for _ in ()).throw(ValueError())
    )
    assert maintain(service, env.tenant)["errors"] == 1 and bucket.data == saved
    assert api.client.get(api.root + "/uploads/limits").json()["availableBytes"] == 97
    monkeypatch.setattr(part_authority, "require_exclusive_writer", lambda _: None)
    due()
    assert maintain(service, env.tenant)["pending"] == 1 and not bucket.data
    due()
    assert maintain(service, env.tenant)["pending"] == 0
    bucket.data.update(saved)
    due()
    assert not any(maintain(service, env.tenant).values()) and not bucket.data


def test_restart_and_expiry(env, api):
    from db_integrity import suspended_triggers
    from inv.user_upload_maintenance import maintain

    uid = begin(api).json()["uploadId"]
    url = api.root + "/uploads/" + uid
    assert put(api, url).status_code == 200
    api.service.transition(api.user, env.project, uid)
    assert not any(maintain(api.service, env.tenant).values())
    assert api.client.get(url).json()["state"] == "ready"
    uid = begin(api, key="next").json()["uploadId"]
    with (
        psycopg.connect(env.owner) as conn,
        suspended_triggers(conn, "inv.user_uploads", "file_state"),
    ):
        conn.execute(
            "UPDATE inv.user_uploads SET expires_at=clock_timestamp() WHERE upload_id=%s",
            (uid,),
        )
    assert not any(maintain(api.service, env.tenant).values())
    assert api.client.get(api.root + "/uploads/" + uid).json()["state"] == "expired"
    assert len(api.service.provider.client.data) == 1


def test_corruption_and_competing_completion(env, api):
    from concurrent.futures import ThreadPoolExecutor
    from inv.s3_client import HttpResponse

    uid = begin(api).json()["uploadId"]
    url = api.root + "/uploads/" + uid
    assert put(api, url).status_code == 200
    with ThreadPoolExecutor(2) as pool:
        results = list(pool.map(lambda _: api.service.transition(api.user, env.project, uid), range(2)))
    assert results == ["verifying", "verifying"]
    bucket = api.service.provider.client
    key, = bucket.data
    bucket.data[key] = HttpResponse(200, bucket.data[key].headers, b"xyz")
    api.service.verify(api.user, env.project, uid)
    assert api.client.get(url).json()["state"] == "failed"
    assert api.client.get(api.root + "/files").json()["items"] == []
    assert api.client.get(api.root + "/uploads/limits").json()["availableBytes"] == 97


def test_project_quota_includes_user_reservations(env, api):
    from inv.snapshots import SnapshotStore

    assert begin(api, 99).status_code == 201
    store = SnapshotStore(env.db, api.service.provider)
    with pytest.raises(DomainError, match="RES-0001"):
        store.begin(env.tenant, env.project, str(uuid4()), sha256(b"ab").hexdigest(), 2)
    with env.db.transaction(env.other) as conn:
        for table in ("user_uploads", "user_upload_limits", "user_upload_parts"):
            assert not conn.execute(f"SELECT * FROM inv.{table}").fetchall()


def test_uncertain_part_is_retryable_but_different_bytes_conflict(api):
    url = api.root + "/uploads/" + begin(api).json()["uploadId"]
    api.service.provider.client.mode = "timeout"
    assert put(api, url).status_code == 503
    retry = put(api, url)
    assert retry.status_code == 503 and retry.json()["retryable"]
    assert 30 <= int(retry.headers["retry-after"]) <= 120
    assert put(api, url, b"xyz").status_code == 409


def test_verification_survives_transient_outage(env, api, monkeypatch):
    from inv.user_upload_maintenance import maintain
    uid = begin(api).json()["uploadId"]
    url = api.root + "/uploads/" + uid
    assert put(api,url).status_code == 200
    def outage(*args):
        raise files.unavailable()
    with monkeypatch.context() as m:
        m.setattr(api.service.provider,"get",outage)
        assert api.client.post(url+"/complete",json={}).status_code == 202
    assert api.client.get(url).json()["state"] == "verifying"
    with psycopg.connect(env.owner) as conn:
        conn.execute("UPDATE inv.user_uploads SET lease_until=clock_timestamp() WHERE upload_id=%s",(uid,))
    assert not any(maintain(api.service,env.tenant).values())
    assert api.client.get(url).json()["state"] == "ready"


def test_revocation_during_upload_and_verification(env, api):
    uid = begin(api).json()["uploadId"]
    url = api.root + "/uploads/" + uid
    def grant(enabled):
        with psycopg.connect(env.owner) as conn:
            conn.execute("UPDATE inv.project_grants SET enabled=%s WHERE tenant_id=%s",(enabled,env.tenant))
    grant(False)
    assert put(api,url).status_code == 403
    assert api.client.post(url+"/complete",json={}).status_code == 403
    grant(True)
    assert put(api,url).status_code == 200
    api.service.transition(api.user,env.project,uid)
    grant(False)
    api.service.verify(api.user,env.project,uid)
    assert api.client.get(url).status_code == 403
    grant(True)
    assert api.client.get(url).json()["state"] == "failed"
    assert not api.client.get(api.root+"/files").json()["items"]


@pytest.mark.parametrize("other_tenant", [False, True])
def test_foreign_http_identity(env, api, tmp_path, other_tenant):
    url = api.root + "/uploads/" + begin(api).json()["uploadId"]
    tenant = env.other if other_tenant else env.tenant
    home=tmp_path/"other"
    home.mkdir()
    jwt=jwt_fixture(home,tenant)
    with psycopg.connect(env.owner) as conn:
        if other_tenant:
            conn.execute("INSERT INTO inv.projects VALUES(%s,%s)",(tenant,env.project))
        conn.execute("""INSERT INTO inv.project_grants(tenant_id,project_id,subject_id,can_request,can_approve)
            VALUES(%s,%s,%s,true,false)""",(tenant,env.project,jwt.subject("second")))
    client=TestClient(create_app(env.db,jwt.auth,object_stores=api.stores,upload_provider=api.service.provider))
    client.headers["Authorization"]="Bearer "+jwt.token("second")
    assert client.get(url).status_code==404
    assert client.delete(url).status_code==404
    assert api.client.get(url).json()["state"]=="uploading"


def test_deployment_requires_recent_worker_and_writer(env,api,monkeypatch):
    from inv import part_authority
    from inv.user_upload_maintenance import check_deployment, run_scheduled
    provider=api.service.provider
    with monkeypatch.context() as m:
        m.setattr(part_authority,"require_exclusive_writer",lambda _:None)
        with pytest.raises(DomainError):
            check_deployment(env.db,env.tenant,provider)
        assert not any(run_scheduled(api.service,env.tenant).values())
        check_deployment(env.db,env.tenant,provider)
    monkeypatch.delenv("INV_PART_WRITER_PROOF",raising=False)
    with pytest.raises(DomainError):
        check_deployment(env.db,env.tenant,provider)


def test_stale_upload_maintenance_does_not_disable_control_api(env, api, monkeypatch):
    from inv import part_authority
    from inv.user_upload_maintenance import run_scheduled

    monkeypatch.delenv("INV_PART_WRITER_PROOF", raising=False)
    app = create_app(env.db, api.jwt.auth, object_stores=api.stores,
                     upload_provider=api.service.provider, monitor_uploads=True)
    with TestClient(app) as client:
        client.headers.update(api.client.headers)
        a = SimpleNamespace(client=client, root=api.root)
        for missing in ("proof", "heartbeat"):
            if missing == "heartbeat":
                monkeypatch.setattr(part_authority, "require_exclusive_writer", lambda _: None)
            assert client.get("/readyz").status_code == 200
            assert client.get("/v1/session").status_code == 200
            assert client.get(a.root + "/uploads/limits").status_code == 503
            assert begin(a).status_code == 503
        run_scheduled(api.service, env.tenant)
        assert client.get(a.root + "/uploads/limits").status_code == 200
        assert begin(a).status_code == 201


def test_result_readiness_accounts_for_upload_and_cleanup(env, api):
    from inv.ids import new_id
    from inv.sandbox import SandboxProfile
    from inv.workspace_api import RestrictedWorkspaceRuntime, WorkspaceAPI
    from inv.workspace_start import WorkspaceStart

    runtime = RestrictedWorkspaceRuntime(
        env.db, profile=SandboxProfile("restricted:start:1", frozenset({"sha256:" + "a" * 64}),
                                        frozenset({"/usr/local/bin/python3"}), max_timeout_seconds=15),
        node=SimpleNamespace(node_id=env.node, tenant_id=env.tenant),
        resources={"cpu": env.resource, "memory": new_id("res")}, signing_key=None,
        policy_version="start:1", client=None)
    with psycopg.connect(env.owner) as conn:
        conn.execute("UPDATE inv.nodes SET heartbeat_at=clock_timestamp() WHERE node_id=%s", (env.node,))
        conn.execute("INSERT INTO inv.project_nodes(tenant_id,project_id,node_id) VALUES(%s,%s,%s)",
                     (env.tenant, env.project, env.node))
    service = WorkspaceStart(WorkspaceAPI(env.db, None, runtime))
    workspace = new_id("wsp")
    def view():
        return service.readiness(api.user, env.project, workspace)

    assert view()["canPrepare"]
    response = begin(api, 100)
    assert response.status_code == 201
    assert view()["blockedBy"] == ["result_storage_unavailable"]
    assert not view()["canPrepare"]
    uid = response.json()["uploadId"]
    api.service.transition(api.user, env.project, uid, cancel=True)
    assert view()["canPrepare"]
