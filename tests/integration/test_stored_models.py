"""Real PG roles, production upload reader, in-memory S3 provider fixture."""
from hashlib import sha256
import os
import time
from uuid import uuid4

import pytest
from sqlalchemy import text

from inv.approvals import Principal
from inv.control import Control
from inv.db import Database
from inv.deployment_approval import DeploymentDecisions
from inv.object_store import ObjectStoreRegistry
from inv.s3_object_store import S3Objects
from inv.stored_models import StoredModels
from inv.user_uploads import Uploads
from test_model_deployment_real_pg import _client, _quorum, _subject, kernel_dsn
from test_model_release_real_pg import _seed, _observation, DECLARATION
from test_storage_part_intents import Bucket

pytestmark = pytest.mark.postgres


def test_stored_model_lifecycle(owner_engine, app_engine, kernel_dsn, two_tenants, frozen_now):
    live = os.environ.get("INV_TEST_MODEL_MINIO") == "1"
    count, part = (64, b"x" * (16 * 1024**2)) if live else (1, b"abc")
    size = count * len(part)
    content = sha256()
    for _ in range(count):
        content.update(part)
    tenant, _ = two_tenants
    epoch = str(uuid4())
    with owner_engine.begin() as c:
        seed = _seed(c, tenant_id=tenant, now=frozen_now, project_code="stored")
        project, model = seed["project_id"], seed["model_id"]
        actors = _quorum(c, tenant, seed, epoch)
        c.execute(text("INSERT INTO inv.storage_budgets VALUES(:t,:p,2147483648)"), dict(t=tenant, p=project))
        c.execute(text("INSERT INTO inv.user_upload_limits VALUES(:t,2,2147483648)"), dict(t=tenant))
        assert not c.scalar(text("SELECT has_table_privilege('inv_app','public.stored_model_measurements','INSERT')"))
        assert not c.scalar(text("SELECT has_function_privilege('inv_app',"
                                 "'public.bind_stored_model(uuid,text,text,uuid,uuid,text,bigint)','EXECUTE')"))
    db = Database(kernel_dsn, recovery_epoch=epoch)
    if live:
        import resource
        from inv.s3_client import S3Client, S3Config
        bucket = S3Client(S3Config("http://127.0.0.1:9000", "model-" + uuid4().hex,
                                   os.environ["MINIO_ROOT_USER"], os.environ["MINIO_ROOT_PASSWORD"], "us-east-1"))
        assert bucket.create_bucket().status == 200
    else:
        bucket = Bucket()
    provider = S3Objects("test", "fixture", bucket)
    stores = ObjectStoreRegistry([provider])
    uploads = Uploads(Control(db), provider, stores)
    user = Principal(str(tenant), _subject(actors[0]))
    file = uploads.begin(user, project, "weights", {"name": "weights.bin", "sizeBytes": size})
    uid = file["upload_id"]
    for index in range(count):
        uploads.put(user, project, uid, index, part)
    uploads.transition(user, project, uid)
    uploads.verify(user, project, uid)
    uri = f"inv://files/{file['object_id']}/{file['version_id']}"
    clients = [_client(app_engine, tenant_id=tenant, user_id=u) for u in actors]
    for client in clients:
        client.app.state.measure_stored_model = StoredModels(db, stores).measure
        client.app.state.deployment_decision = DeploymentDecisions(db).decide
        client.app.state.model_commitment_fetcher = lambda **_: _observation(project, model, "2.0.0")
    root = f"/v1/projects/{project}/models/{model}/versions"
    digest = content.hexdigest()

    def post(path, data, key, who=1):
        return clients[who].post(path, json=data, headers={"Idempotency-Key": key})

    created = post(root, {"version": "2.0.0", "contentSha256": digest, "byteSize": size}, "register")
    assert created.status_code == 201, created.text
    vid = created.json()["modelVersionId"]
    root += "/2.0.0"
    measure = root + "/storage-measurement"
    assert post(measure, {"fileUri": f"inv://files/{uuid4()}/{uuid4()}"}, "absent").status_code == 409
    assert post(measure, {"fileUri": uri, "byteSize": size}, "client").status_code == 422
    if live:
        from pathlib import Path
        baseline = int(Path("/proc/self/statm").read_text().split()[1]) * os.sysconf("SC_PAGE_SIZE")
        started = time.monotonic()
    result = post(measure, {"fileUri": uri}, "measure")
    assert result.status_code == 201, result.text
    if live:
        print("model_bytes", size, "elapsed_s", round(time.monotonic()-started, 3),
              "before_rss_bytes", baseline, "process_peak_rss_bytes", resource.getrusage(resource.RUSAGE_SELF).ru_maxrss*1024)
    assert result.json()["measuredAt"] and result.json()["evidenceScope"] == "stored-bytes-at-measurement"
    assert result.json()["evidenceKind"] == "stored-object-v1" and not result.json()["provesNodeReadiness"]
    assert post(measure, {"fileUri": uri}, "measure").json() == result.json()
    with owner_engine.begin() as c:
        params = dict(v=vid, old=seed["version_id"])
        assert c.execute(text("SELECT verified_at,verified_measurement_id,stored_measurement_id FROM model_versions "
                              "WHERE model_version_id=:v"), params).one() == (None, None, result.json()["measurementId"])
        # This fixture supplies the prior lineage and retention, not an evaluation claim.
        c.execute(text("INSERT INTO model_lineage(tenant_id,model_version_id,kind,subject_id) "
                       "SELECT tenant_id,:v,kind,subject_id FROM model_lineage WHERE model_version_id=:old"), params)
        c.execute(text("UPDATE model_versions SET retention_pinned_until=clock_timestamp()+interval '1 year' "
                       "WHERE model_version_id=:v"), params)
    path = root + "/deployment-approvals"
    proposal = post(path, {"environment": "lab", "contentSha256": digest}, "request", 0)
    assert proposal.status_code == 201, proposal.text
    a = proposal.json()
    for i in (1, 2):
        assert post(path + "/" + a["approvalId"] + "/votes", {"approvalDigest": a["approvalDigest"]},
                    f"vote-{i}", i).status_code == 201
    if live:
        with owner_engine.connect() as c:
            key = c.scalar(text("SELECT locator FROM inv.user_upload_parts WHERE upload_id=:uid AND part_index=0"),
                           dict(uid=uid))
        item = bucket.get(key)
        assert item.status == 200
    else:
        key, item = next(iter(bucket.data.items()))

    def change(data):
        if live:
            assert bucket.delete(key).status in (200, 204)
            if data is not None:
                assert bucket.put(key, data, sha256(data).hexdigest()).status == 200
        elif data is None:
            bucket.data.pop(key, None)
        else:
            bucket.data[key] = type(item)(200, item.headers, data)

    def refused(action, body):
        for data in (None, b"y" * len(part)):
            change(data)
            assert post(measure, {"fileUri": uri}, "measure").status_code == 409
            assert post(root + "/" + action, body, action).status_code == 409
            change(part)

    refused("release", DECLARATION)
    release = post(root + "/release", DECLARATION, "release")
    assert release.status_code == 200, release.text
    deploy = {"environment": "lab", "approvalId": a["approvalId"]}
    refused("deployments", deploy)
    outcome = post(root + "/deployments", deploy, "deploy")
    assert outcome.status_code == 201, outcome.text
    with owner_engine.connect() as c:
        assert c.scalar(text("SELECT notes->>'evidenceKind' FROM deployments")) == "stored-object-v1"
        assert c.scalar(text("SELECT detail->>'evidenceKind' FROM audit_events "
                             "WHERE action='model_version.release'")) == "stored-object-v1"


def test_model_scope_is_fixed(owner_engine, app_engine, two_tenants, frozen_now):
    from sqlalchemy.exc import ProgrammingError
    from saintvision.ids import new_id

    tenant, other = two_tenants
    with owner_engine.begin() as c:
        first = _seed(c, tenant_id=tenant, now=frozen_now, project_code="fixed-model")
        project, model = new_id("project"), new_id("model")
        c.execute(text("INSERT INTO public.projects(tenant_id,project_id,code,display_name,status,created_at,version) "
                       "VALUES(:t,:p,'other','Other','active',now(),1)"), dict(t=tenant, p=project))
        c.execute(text("INSERT INTO public.models(tenant_id,project_id,model_id,name) "
                       "VALUES(:t,:p,:m,'other')"), dict(t=tenant, p=project, m=model))
    args = dict(t=str(tenant), other=other, p=project, m=model, original=first["model_id"], v=first["version_id"])
    with app_engine.begin() as editor, app_engine.begin() as concurrent:
        for conn in (editor, concurrent):
            conn.execute(text("SELECT set_config('inv.tenant_id',:t,true)"), args)
            conn.execute(text("SET LOCAL lock_timeout='2s'"))
        assert editor.execute(text("UPDATE public.models SET name='edited',task='ranking',description='updated' "
                                   "WHERE model_id=:original"), args).rowcount == 1
        assert editor.execute(text("SELECT model_id FROM model_versions WHERE model_version_id=:v FOR UPDATE"),
                              args).scalar_one() == first["model_id"]
        for statement in (
            "UPDATE public.models SET project_id=:p WHERE model_id=:original",
            "UPDATE public.models SET tenant_id=:other WHERE model_id=:original",
            "UPDATE public.model_versions SET model_id=:m WHERE model_version_id=:v",
            "UPDATE public.model_versions SET tenant_id=:other WHERE model_version_id=:v",
        ):
            with pytest.raises(ProgrammingError) as failure, concurrent.begin_nested():
                concurrent.execute(text(statement), args)
            assert failure.value.orig.sqlstate == "42501"
    with owner_engine.connect() as c:
        assert c.execute(text("SELECT m.tenant_id,m.project_id,m.name,m.task,m.description,v.model_id "
                              "FROM public.models m JOIN public.model_versions v USING(tenant_id,model_id) "
                              "WHERE v.model_version_id=:v"), args).one() == (
            tenant, first["project_id"], "edited", "ranking", "updated", first["model_id"]
        )
