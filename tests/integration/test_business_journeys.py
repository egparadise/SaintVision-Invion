"""Configured production routing and tenant-scoped storage lifecycle on PostgreSQL."""
from concurrent.futures import ThreadPoolExecutor
import datetime as dt
import json
from pathlib import Path
import time
from uuid import uuid4

import psycopg
import pytest

from test_storage_catalog_api import catalogue, business_login
from test_approvals import approval
from test_node_runtime import node_runtime
from test_node_delivery import remote
from inv.observation import NodeObservation
from saintvision.storage.pathsafe import UnsafePath, resolve_within

pytestmark = pytest.mark.postgres
BASE = "/v1/storage/contributions"


def manager(c):
    item = c.records[0]
    with psycopg.connect(c.owner) as db:
        db.execute("INSERT INTO inv.business_admin_grants(tenant_id,user_id,permission) VALUES(%s,%s,'resources.manage')",
                   (item["tenant"], item["user"]))


def register(c, node, path="/srv/new"):
    return c.client.post(BASE, headers={**c.headers, "Idempotency-Key": uuid4().hex},
                         json={"nodeId": node, "declaredPath": path})


def test_selected_operations(catalogue):
    from tools.route_coverage import EXCLUDED, registered_operations, normalise
    from saintvision.api.v1 import nodes, pools, storage, storage_project, release_manifests, release_acceptance
    operations = registered_operations(catalogue.api)
    assert operations.isdisjoint(EXCLUDED)
    import os
    if os.environ.get("INV_CHECK_BROWSER_ROUTES") == "1":
        from tools.route_coverage import browser_operations
        calls, unresolved = browser_operations(Path(__file__).resolve().parents[2]/"apps/web/src")
        assert calls and not unresolved, unresolved
        assert not calls - operations, sorted(calls - operations)
    for module in (nodes, pools, storage, storage_project, release_manifests, release_acceptance):
        for route in module.router.routes:
            for method in route.methods:
                pair = (method, normalise(route.path))
                assert pair in EXCLUDED or pair in operations, pair


@pytest.fixture
def live_catalogue(catalogue, remote):
    c = catalogue
    item = c.records[0]
    observer = NodeObservation(remote.e.db, remote.client)
    observer.poll_resources(remote.node)
    c.refresh = lambda: observer.poll_resources(remote.node)
    item["node"] = remote.node.node_id
    observation = c.client.get("/v1/nodes/"+item["node"], headers=c.headers)
    assert observation.status_code == 200, observation.text
    assert observation.json()["node"]["status"] == "active"
    assert {cap["kind"] for cap in observation.json()["capabilities"]} == {"cpu","ram"}
    return c


def test_managed_storage(live_catalogue):
    c = live_catalogue
    item, other, foreign = c.records
    assert register(c, item["node"]).status_code == 403
    manager(c)
    assert register(c, foreign["node"]).status_code == 404
    assert register(c, item["node"], "/srv/../etc").status_code == 422
    created = register(c, item["node"])
    assert created.status_code == 201, created.text
    entry = created.json()["contribution"]
    assert entry["status"] == "pending"
    key = entry["contributionId"]
    url = f"{BASE}/{key}/activation"
    with psycopg.connect(c.owner) as db:
        with pytest.raises(psycopg.errors.CheckViolation), db.transaction():
            db.execute("UPDATE public.storage_contributions SET declared_path='/other' WHERE contribution_id=%s", (key,))
        db.execute("UPDATE inv.nodes SET status='draining' WHERE node_id=%s", (item["node"],))
    assert register(c, item["node"], "/srv/next").status_code == 404
    assert c.client.post(url, headers=c.headers, json={}).status_code == 404
    with psycopg.connect(c.owner) as db:
        db.execute("UPDATE inv.nodes SET status='online' WHERE node_id=%s", (item["node"],))
    assert c.client.post(url, headers=c.headers, json={}).json()["contribution"]["status"] == "active"
    assert c.client.delete(BASE+"/"+foreign["contribution"], headers=c.headers).status_code == 404
    assert c.client.delete(BASE+"/"+other["contribution"], headers=c.headers).status_code == 200
    with psycopg.connect(c.owner) as db:
        actor = db.execute("SELECT actor_id FROM public.audit_events WHERE action='storage.contribution.revoke' "
                           "AND target_id=%s", (other["contribution"],)).fetchone()
        assert actor == (item["user"],)


def test_revocation_serializes_with_registration(catalogue):
    c = catalogue
    manager(c)
    item = c.records[0]
    with ThreadPoolExecutor(1) as executor, psycopg.connect(c.owner) as db:
        db.execute("UPDATE inv.business_admin_grants SET enabled=false WHERE user_id=%s", (item["user"],))
        request = executor.submit(register, c, item["node"])
        until = time.monotonic()+4
        while not db.execute("SELECT EXISTS(SELECT FROM pg_stat_activity WHERE pg_backend_pid()=ANY(pg_blocking_pids(pid)))").fetchone()[0]:
            assert not request.done() and time.monotonic() < until
            time.sleep(.01)
        db.commit()
        assert request.result(timeout=5).status_code == 403
        assert not db.execute("SELECT FROM public.storage_contributions WHERE node_id=%s AND declared_path='/srv/new'",
                              (item["node"],)).fetchall()


def test_host_path_cannot_escape_via_directory_link(tmp_path):
    root, outside = tmp_path/"root", tmp_path/"outside"
    root.mkdir()
    outside.mkdir()
    link = root/"link"
    try:
        link.symlink_to(outside, target_is_directory=True)
    except OSError as exc:
        if getattr(exc, "winerror", None) != 1314:
            raise
        import subprocess
        subprocess.run(["cmd.exe", "/c", "mklink", "/J", str(link), str(outside)], check=True)
    with pytest.raises(UnsafePath):
        resolve_within(root, "link/blob", os_type="linux")


def test_project_owner_has_only_row_lock_privilege(catalogue):
    c = catalogue
    with psycopg.connect(c.owner) as db:
        digest = db.execute("SELECT encode(sha256(convert_to(pg_get_functiondef("
             "'public.create_linked_project(uuid,text,text,text,text)'::regprocedure),'UTF8')),'hex')").fetchone()[0]
        policy = json.loads((Path(__file__).resolve().parents[2]/"tools/definer-policy.json").read_text())
        assert digest == policy["functions"]["public.create_linked_project(uuid, text, text, text, text)"]["definitionSHA256"]
        item = c.records[0]
        db.execute("INSERT INTO inv.business_subjects(tenant_id,user_id,subject_id) VALUES(%s,%s,%s)",
                   (item["tenant"], item["user"], c.identity.subject("requester")))
        db.execute("SELECT set_config('inv.tenant_id',%s,true)", (str(item["tenant"]),))
        db.execute("SET LOCAL ROLE inv_project_link_owner")
        assert db.execute("SELECT user_id FROM inv.business_subjects FOR SHARE").fetchone()[0] == item["user"]
        with pytest.raises(psycopg.errors.CheckViolation), db.transaction():
            db.execute("UPDATE inv.business_subjects SET lock_sentinel=false")
        with pytest.raises(psycopg.errors.InsufficientPrivilege), db.transaction():
            db.execute("UPDATE inv.business_subjects SET enabled=false")


def test_integrated_release_gate_and_distinct_operators(catalogue, monkeypatch, record_property):
    from sqlalchemy import create_engine
    from fastapi.testclient import TestClient
    from inv.business_surface import BusinessDispatch
    from saintvision.server import create_app
    from saintvision.db.session import make_session_factory
    from test_release_acceptance_resolver_real_pg import seed_resolved_release
    from test_release_acceptance_write_real_pg import _decision_body
    from uuid import UUID

    c = catalogue
    tenant = UUID(str(c.records[0]["tenant"]))
    engine = create_engine("postgresql+psycopg://", creator=lambda: psycopg.connect(c.owner))
    business = next(m.kwargs["business"] for m in c.api.user_middleware if m.cls is BusinessDispatch)
    try:
        seeded = seed_resolved_release(engine, make_session_factory(business.state.engine), tenant, dt.datetime.now(dt.UTC))
    finally:
        engine.dispose()
    with psycopg.connect(c.owner) as db:
        db.execute("UPDATE public.users SET external_subject=%s WHERE user_id=%s",
                   (c.identity.subject("reviewer"), seeded["user"]))
        db.execute("INSERT INTO inv.business_admin_grants(tenant_id,user_id,permission) VALUES(%s,%s,'releases.accept')",
                   (tenant, c.records[0]["user"]))
    root = "/v1/release-manifests/" + seeded["release"]
    url = root + "/acceptance-decisions"

    def headers(who):
        token = c.identity.token(who, claims={"auth_time":int(time.time())-5, "amr":["mfa"]})
        return {"Authorization":"Bearer "+token, "Idempotency-Key":uuid4().hex}

    disabled = c.client.get(url, headers=headers("requester"))
    assert disabled.status_code == 503 and "prerequisites" in disabled.text.lower()
    monkeypatch.setenv("INV_RELEASE_ACCEPTANCE_WRITE_ENABLED", "true")
    with TestClient(create_app()) as client:
        from integrated_writes import observe_writes
        observe_writes(client, record_property)
        evidence = client.get(root+"/acceptance-evidence", params={"acceptanceIdRef":"AC-12"},
                              headers=headers("requester"))
        assert evidence.status_code == 200, evidence.text
        doc = evidence.json()
        proposal = _decision_body("3"*64)
        proposal["targetRefs"] = [{k:t[k] for k in ("targetId","targetSha256")} for t in doc["targets"]]
        proposal["measurementRefs"] = doc["items"]
        opened = client.post(url, headers=headers("requester"), json=proposal)
        assert opened.status_code == 202, opened.text
        base = url+"/"+opened.json()["proposalId"]
        confirmation = {"proposalDigest":opened.json()["proposalDigest"],"targetManifestSha256":"3"*64}
        assert client.get(url, headers=headers("reviewer")).status_code == 200
        assert client.get(base, headers=headers("reviewer")).status_code == 200
        refused = client.post(base+"/confirm", headers=headers("requester"), json=confirmation)
        assert refused.status_code == 403, refused.text
        approved = client.post(base+"/confirm", headers=headers("reviewer"), json=confirmation)
        assert approved.status_code == 201 and approved.json()["decisionSignOff"], approved.text
        final = client.get(root, headers=headers("requester"))
        assert final.status_code == 200, final.text
        assert [row["acceptanceId"] for row in final.json()["acceptances"]] == [approved.json()["acceptanceId"]]
        withdrawn = client.post(root+"/acceptances/"+approved.json()["acceptanceId"]+"/withdrawals",
                                headers=headers("reviewer"),
                                json={"acceptedManifestSha256":"3"*64,"reasonCode":"operator-request"})
        assert withdrawn.status_code == 201, withdrawn.text


def test_interactive_discovery_requires_manager(catalogue):
    c = catalogue
    headers = dict(c.headers, **{"X-Inv-Tenant":str(c.records[0]["tenant"])})
    announcement = dict(instanceId="synthetic",hostname="synthetic",osType="linux",
                        osVersion="1",agentVersion="1")
    assert c.client.get("/v1/discovery/candidates", headers=headers).status_code == 403
    assert c.client.post("/v1/discovery/announcements", headers=headers, json=announcement).status_code == 403
    manager(c)
    assert c.client.get("/v1/discovery/candidates", headers=headers).status_code == 200


def test_integrated_administration_and_storage(live_catalogue):
    c = live_catalogue
    item, colleague, _ = c.records
    manager(c)
    with psycopg.connect(c.owner) as db:
        db.execute("INSERT INTO inv.business_admin_grants(tenant_id,user_id,permission) VALUES(%s,%s,'users.manage')",
                   (item["tenant"], item["user"]))
        db.execute("INSERT INTO inv.business_subjects(tenant_id,user_id,subject_id) VALUES(%s,%s,%s)",
                   (item["tenant"],item["user"],c.identity.subject("requester")))

    def write(method, path, **data):
        headers = dict(c.headers, **{"Idempotency-Key":uuid4().hex, "X-Inv-Tenant":str(item["tenant"])})
        response = c.client.request(method, "/v1/"+path, headers=headers, json=data)
        assert 200 <= response.status_code < 300, (method,path,response.status_code,response.text[:200])
        return response.json() if response.content else None

    project = write("POST","projects",code="team-api",displayName="Team")["projectId"]
    base = "projects/"+project
    member = base+"/members/"+colleague["user"]
    write("PUT",member,roleCode="viewer")
    write("DELETE",member)
    write("PUT","users/"+colleague["user"]+"/status",status="suspended")
    workspace = write("POST",base+"/workspaces",name="sandbox")["workspaceId"]
    write("PUT","workspaces/"+workspace+"/tool",toolName=None)
    write("PUT","workspaces/"+workspace+"/status",status="deleting")
    write("POST",base+"/runs")
    c.refresh()
    contribution = register(c, item["node"]).json()["contribution"]["contributionId"]
    assert c.client.post(f"{BASE}/{contribution}/activation",headers=c.headers,json={}).is_success
    write("POST",base+"/storage/locations",contributionId=contribution,
          kind="dataset",relativePath="api/blob",byteSize=2,name="team-data",version="1")
    pool = write("POST","pools",projectId=project,name="local")["poolId"]
    membership = "pools/"+pool+"/members/"+item["node"]
    write("PUT",membership)
    write("DELETE",membership)
    write("PUT",base+"/status",status="archived")


def test_integrated_discovery_lifecycle(catalogue):
    c = catalogue
    manager(c)
    headers = dict(c.headers, **{"X-Inv-Tenant":str(c.records[0]["tenant"])})
    body = dict(instanceId="synthetic-agent", hostname="example",osType="linux",
                osVersion="1",agentVersion="1")
    opened = c.client.post("/v1/discovery/announcements", headers=headers, json=body)
    assert opened.is_success, opened.text
    url = "/v1/discovery/candidates"
    candidates = c.client.get(url, headers=headers).json()["items"]
    assert len(candidates)==1 and not candidates[0]["verified"]
    declined = c.client.delete(url+"/"+candidates[0]["announcementId"], headers=headers)
    assert declined.is_success, declined.text


def test_integrated_plan_and_seal(live_catalogue):
    from sqlalchemy import create_engine, text
    from inv.business_surface import BusinessDispatch
    from saintvision.db.session import make_session_factory, tenant_scope
    from saintvision.services import runs
    from saintvision.ids import new_id
    from test_run_record_real_pg import _seed_project
    from uuid import UUID

    c = live_catalogue
    item = c.records[0]
    tenant = UUID(str(item["tenant"]))
    engine = create_engine("postgresql+psycopg://", creator=lambda: psycopg.connect(c.owner))
    business = next(m.kwargs["business"] for m in c.api.user_middleware if m.cls is BusinessDispatch)
    try:
        with engine.begin() as db:
            seed = _seed_project(db, tenant_id=tenant, code="planning")
            db.execute(text("UPDATE users SET external_subject=:subject WHERE user_id=:u"),
                       dict(subject=c.identity.subject("planner"),u=seed["user_id"]))
            db.execute(text("UPDATE project_members SET role_code='owner' WHERE user_id=:u"),
                       dict(u=seed["user_id"]))
            params = dict(t=tenant,n=item["node"],p=seed["project_id"])
            db.execute(text("INSERT INTO inv.projects(tenant_id,project_id) VALUES(:t,:p)"),params)
            db.execute(text("INSERT INTO inv.project_nodes(tenant_id,project_id,node_id) VALUES(:t,:p,:n)"),params)
    finally:
        engine.dispose()
    factory = make_session_factory(business.state.engine)
    now = dt.datetime.now(dt.UTC)
    with factory.begin() as session, tenant_scope(session, tenant):
        run_id = runs.create_run(session,tenant_id=tenant,workload_id=seed["workload_id"],
                                 workspace_id=seed["workspace_id"], requested_by_user_id=seed["user_id"], now=now).run_id
    headers = {"Authorization":"Bearer "+c.identity.token("planner"), "Idempotency-Key":uuid4().hex}
    pool = c.client.post("/v1/pools", headers=headers, json={"name":"planner","projectId":seed["project_id"]})
    assert pool.status_code == 201, pool.text
    base = "/v1/pools/"+pool.json()["poolId"]
    assert c.client.put(base+"/members/"+item["node"],headers=headers,json={}).is_success
    c.refresh()
    preview = c.client.get(base+"/capacity",headers=headers)
    assert preview.is_success and preview.json()["activeMemberCount"] == 1, preview.text
    shown = c.client.get(base+"/placement-preview",headers=headers,params={"cpuMillicores":1})
    assert shown.status_code == 200, shown.text
    assert [one["nodeId"] for one in shown.json()["candidates"]] == [item["node"]]
    assert shown.json()["candidateCount"] == 1 and shown.json()["poolId"] == pool.json()["poolId"]
    # Asking for more than the node offers names no node, and a person without a login sees nothing.
    offered = shown.json()["candidates"][0]["spare"]["cpuMillicores"]
    more = c.client.get(base+"/placement-preview",headers=headers,params={"cpuMillicores":offered+1})
    assert more.status_code == 200 and more.json()["candidates"] == [], more.text
    assert c.client.get(base+"/placement-preview").status_code == 401
    planned = c.client.post(base+"/plans",headers=headers,json={
        "strategy":"single_node","runId":run_id,"shardCpuMillicores":1})
    assert planned.status_code == 201, planned.text
    assert planned.json()["placements"][0]["nodeId"] == item["node"]
    with factory.begin() as session, tenant_scope(session, tenant):
        args = dict(tenant_id=tenant,run_id=run_id,now=now)
        for target in ("validated","planned","scheduled"):
            runs.advance(session, target=target, **args)
        runs.start_attempt(session, **args)
        runs.advance(session,target="verifying",**args)
        runs.complete_run(session,actor_type="system",actor_id="control-plane",action="run.complete",
                          input_schema="RunInput@1",input_payload={"objective":"train"},
                          output_ref=f"inv://artifacts/{run_id}/art_x", **args)
    sealed = c.client.post("/v1/projects/"+seed["project_id"]+"/runs/"+run_id+"/record",
                           headers=headers,json={"roles":{}})
    assert sealed.status_code == 200, sealed.text
    assert sealed.json()["finalState"] == "succeeded"
