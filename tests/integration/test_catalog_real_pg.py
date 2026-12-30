"""Project catalogue through the actual HTTP routes and application role."""
import pytest
from sqlalchemy import text

from test_model_version_register_real_pg import _insert, _body, _client, _bearer_headers
from saintvision.ids import new_id

pytestmark = pytest.mark.postgres

SUITE = {"name": "quality", "version": "1.0.0", "cases": [
    {"key": "format", "category": "structured_output", "definition": {"expected": "ok"}}
]}


def member(conn, tenant, now, role="approver"):
    uid, pid = new_id("user"), new_id("project")
    _insert(conn, "users", user_id=uid, tenant_id=tenant, external_subject=uid,
            display_name=uid, status="active", created_at=now, updated_at=now, version=1)
    _insert(conn, "projects", project_id=pid, tenant_id=tenant, code=pid,
            display_name=pid, status="active", created_at=now, version=1)
    _insert(conn, "project_members", tenant_id=tenant, project_id=pid, user_id=uid, role_code=role)
    return uid, pid


@pytest.mark.parametrize("path,body,key", [
    ("models", {"name": "first"}, "modelId"), ("eval/suites", SUITE, "suiteId")
])
def test_create_and_list(owner_engine, app_engine, two_tenants, frozen_now, path, body, key):
    tenant, other = two_tenants
    with owner_engine.begin() as c:
        uid, pid = member(c, tenant, frozen_now)
        viewer, sibling = member(c, tenant, frozen_now, "requester")
        foreign, elsewhere = member(c, other, frozen_now)
    client = _client(app_engine, tenant_id=tenant, user_id=uid, now=frozen_now, verified=True)
    url = f"/v1/projects/{pid}/{path}"
    headers = _bearer_headers("first")
    response = client.post(url, json=body, headers=headers)
    assert response.status_code == 201, response.text
    item = response.json()
    assert item[key] and item["projectId"] == pid
    assert client.post(url, json=body, headers=headers).json() == item
    assert client.post(url, json={**body, "name": "other"}, headers=headers).status_code == 409
    assert client.post(url, json=body, headers=_bearer_headers("repeat")).status_code == 409
    assert client.get(url, headers=headers).json() == {"items": [item], "nextCursor": None}
    assert client.get(url, params={"after": item[key]}, headers=headers).json()["items"] == []
    assert client.post(url, json={**body, "tenantId": str(other)}, headers=headers).status_code == 422
    for who, tid, project in ((viewer, tenant, sibling), (foreign, other, elsewhere)):
        outsider = _client(app_engine, tenant_id=tid, user_id=who, now=frozen_now, verified=True)
        assert outsider.get(url, headers=headers).status_code == 403
        assert outsider.post(url, json=body, headers=headers).status_code == 403
        own = f"/v1/projects/{project}/{path}"
        assert outsider.get(own, headers=headers).json()["items"] == []
        assert outsider.post(own, json=body, headers=headers).status_code == (403 if tid == tenant else 201)
    with owner_engine.begin() as c:
        assert c.execute(text("SELECT count(*) FROM audit_events WHERE target_id=:id AND outcome='allow'"),
                         {"id": item[key]}).scalar_one() == 1
        if key == "suiteId":
            assert c.execute(text("SELECT count(*) FROM eval_cases WHERE suite_id=:id"),
                             {"id": item[key]}).scalar_one() == 1
    if key == "modelId":
        version = client.post(url + "/" + item[key] + "/versions", json=_body(), headers=headers)
        assert version.status_code == 201, version.text
        assert version.json()["uri"] == "inv://models/first@1.0.0"
    else:
        bad = {**body, "name": "duplicate", "cases": body["cases"] * 2}
        assert client.post(url, json=bad, headers=_bearer_headers("bad")).status_code == 422


def test_version_uses_only_resolved_git_commit(owner_engine, app_engine, two_tenants, frozen_now):
    from contextlib import contextmanager
    from uuid import uuid4

    tenant, _ = two_tenants
    with owner_engine.begin() as c:
        uid, pid = member(c, tenant, frozen_now)
    client = _client(app_engine, tenant_id=tenant, user_id=uid, now=frozen_now, verified=True)
    base = f"/v1/projects/{pid}/models"
    model = client.post(base, json={"name": "git"}, headers=_bearer_headers("git-model"))
    url = base + "/" + model.json()["modelId"] + "/versions"
    operation = uuid4()
    request = {**_body(), "gitOperationId": str(operation)}
    headers = _bearer_headers("git-version")
    assert client.post(url, json=request, headers=headers).status_code == 404
    calls = []

    @contextmanager
    def resolver(t, subject, project, op):
        calls.append((t, subject, project, op))
        yield "owner/repo", "review", "c" * 40

    client.app.state.model_git_source = resolver
    response = client.post(url, json=request, headers=headers)
    assert response.status_code == 201, response.text
    assert client.post(url, json=request, headers=headers).json() == response.json()
    assert calls == [(tenant, "synthetic-register", pid, operation)]
    assert client.post(url, json={**request, "gitOperationId": str(uuid4())},
                       headers=headers).status_code == 409
    with owner_engine.begin() as c:
        assert c.execute(text("""
            SELECT repository,commit_sha,dirty FROM model_lineage l JOIN code_commits c
            ON c.tenant_id=l.tenant_id AND c.commit_id=l.subject_id
            WHERE l.tenant_id=:tenant AND l.kind='code_commit'
        """), {"tenant": tenant}).all() == [("owner/repo", "c" * 40, False)]
