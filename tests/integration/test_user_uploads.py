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

pytestmark=pytest.mark.postgres


def configure(env, tmp_path, provider, size):
    jwt=jwt_fixture(tmp_path,env.tenant)
    with psycopg.connect(env.owner) as conn:
        conn.execute("INSERT INTO inv.storage_budgets VALUES(%s,%s,%s)",(env.tenant,env.project,size))
        conn.execute("INSERT INTO inv.user_upload_limits VALUES(%s,1,%s)",(env.tenant,size))
        conn.execute("""INSERT INTO inv.project_grants(tenant_id,project_id,subject_id,can_request,can_approve)
            VALUES(%s,%s,%s,true,false)""",(env.tenant,env.project,jwt.subject("requester")))
    stores=ObjectStoreRegistry([provider])
    client=TestClient(create_app(env.db,jwt.auth,object_stores=stores,upload_provider=provider))
    token=jwt.token("requester")
    client.headers["Authorization"]="Bearer "+token
    return SimpleNamespace(client=client,root=f"/v1/projects/{env.project}/storage",stores=stores,
        user=jwt.auth.verify(token).principal,service=files.Uploads(Control(env.db),provider,stores),jwt=jwt)


@pytest.fixture
def api(env,tmp_path,monkeypatch):
    monkeypatch.setattr(files,"RELEASE_BYTES",256*1024**2)
    return configure(env,tmp_path,S3Objects("test","fixture",Bucket()),100)


def begin(a,size=3,key="file1",name="file.html"):
    return a.client.post(a.root+"/uploads",headers={"Idempotency-Key":key},json=dict(name=name,sizeBytes=size))


def put(a,url,body=b"abc",index=0):
    return a.client.put(url+f"/parts/{index}",content=body,headers={"Content-Type":"application/octet-stream"})


def test_roundtrip(env,api):
    a=api
    start=begin(a)
    assert start.status_code==201,start.text
    assert begin(a).json()==start.json()
    assert begin(a,4).status_code==409
    assert begin(a,key="more").status_code==409
    url=a.root+"/uploads/"+start.json()["uploadId"]
    assert a.client.post(url+"/complete",json={}).status_code==409
    part=put(a,url)
    assert part.status_code==200,part.text
    assert put(a,url).json()==part.json()
    assert put(a,url,b"bad").status_code==409
    assert a.client.get(url).json()["parts"]==[part.json()]
    assert a.client.get(a.root+"/files").json()["items"]==[]
    assert a.client.post(url+"/complete",json={}).status_code==202
    status=a.client.get(url).json()
    assert status["state"]=="ready",status
    assert a.client.post(url+"/complete",json={}).status_code==200
    assert a.client.delete(url).status_code==409
    f=status["file"]
    assert a.client.get(a.root+"/files").json()["items"]==[f]
    assert a.client.get(a.root+"/files/resolve",params={"uri":f["uri"]}).json()==f
    assert a.client.get(a.root+"/files/resolve",params={"uri":f["uri"]+"/a"}).status_code==422
    path=a.root+"/files/"+f["objectId"]+"/versions/"+f["versionId"]+"/content"
    r=a.client.get(path)
    assert r.content==b"abc" and r.headers["x-content-type-options"]=="nosniff"
    assert r.headers["content-disposition"].startswith("attachment")
    assert f["sha256"]==sha256(b"abc").hexdigest()
    kw=dict(tenant_id=env.tenant,project_id=env.project,object_id=f["objectId"],version_id=f["versionId"],
            content_hash=f["sha256"],size_bytes=3)
    with env.db.transaction(env.tenant) as conn:
        assert list(files.iter_verified_bytes(conn,a.stores,**kw))==[b"abc"]
        for k,v in (("version_id",uuid4()),("size_bytes",2),("content_hash","0"*64),("project_id","other")):
            with pytest.raises(DomainError):
                list(files.iter_verified_bytes(conn,a.stores,**{**kw,k:v}))
    with env.db.transaction(env.other) as conn:
        assert not conn.execute("SELECT * FROM inv.user_upload_parts").fetchall()
        with pytest.raises(DomainError):
            list(files.iter_verified_bytes(conn,a.stores,**kw))
    a.client.headers["Authorization"]="Bearer "+a.jwt.token("alice")
    assert a.client.get(path).status_code==403


def test_validation(api):
    assert begin(api,0).status_code==422
    assert begin(api,256*1024**2+1).status_code==413
    assert begin(api,101).status_code==409
    for name in ("../file","a\rb","", "a:b"):
        assert begin(api,name=name).status_code==422
    assert api.client.get(api.root+"/uploads/limits").json()["availableBytes"]==100
