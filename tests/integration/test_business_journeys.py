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


def test_managed_storage(catalogue):
    c = catalogue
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
        db.execute("UPDATE public.nodes SET status='lost' WHERE node_id=%s", (item["node"],))
    assert register(c, item["node"], "/srv/next").status_code == 404
    assert c.client.post(url, headers=c.headers, json={}).status_code == 404
    with psycopg.connect(c.owner) as db:
        db.execute("UPDATE public.nodes SET status='active' WHERE node_id=%s", (item["node"],))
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


def test_integrated_release_gate_and_distinct_operators(catalogue, monkeypatch):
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
