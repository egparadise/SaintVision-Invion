"""Observe the first ASGI frame using a second PostgreSQL connection."""
from uuid import uuid4

import psycopg
import pytest
from fastapi.testclient import TestClient

from test_storage_catalog_api import business_login, catalogue  # noqa: F401

pytestmark = pytest.mark.postgres


def test_workspace_commit_precedes_response(catalogue):
    c = catalogue
    item = c.records[0]
    with psycopg.connect(c.owner) as db:
        db.execute("INSERT INTO inv.business_subjects(tenant_id,user_id,subject_id) VALUES(%s,%s,%s)",
                   (item["tenant"], item["user"], c.identity.subject("requester")))

    headers = {**c.headers, "Idempotency-Key": uuid4().hex, "X-Inv-Tenant": str(item["tenant"])}
    project = c.client.post("/v1/projects", headers=headers,
                            json={"code": "commit-test", "displayName": "Commit"})
    assert project.status_code == 201
    project_id = project.json()["projectId"]
    path = f"/v1/projects/{project_id}/workspaces"
    starts = []

    async def traced(scope, receive, send):
        async def observe(message):
            if message["type"] == "http.response.start":
                with psycopg.connect(c.owner) as db:
                    rows = db.execute("SELECT status FROM public.workspaces WHERE project_id=%s",
                                      (project_id,)).fetchall()
                starts.append((message["status"], rows))
            await send(message)
        await c.api(scope, receive, observe)

    headers["Idempotency-Key"] = uuid4().hex
    with psycopg.connect(c.owner) as db:
        db.execute("""
            CREATE SEQUENCE public.commit_probe;
            GRANT USAGE ON SEQUENCE public.commit_probe TO inv_app;
            CREATE FUNCTION public.fail_deferred_write() RETURNS trigger LANGUAGE plpgsql AS $$
            BEGIN
                PERFORM nextval('public.commit_probe');
                RAISE EXCEPTION 'deferred fixture' USING ERRCODE='23514';
            END $$;
            CREATE CONSTRAINT TRIGGER commit_probe AFTER INSERT ON public.workspaces
            DEFERRABLE INITIALLY DEFERRED FOR EACH ROW
            WHEN (NEW.name = 'sandbox') EXECUTE FUNCTION public.fail_deferred_write();
        """)
    client = TestClient(traced, raise_server_exceptions=False, client=("127.0.0.1", 51811))
    try:
        failed = client.post(path, headers=headers, json={"name": "sandbox"})
        with psycopg.connect(c.owner) as db:
            assert db.execute("SELECT is_called FROM public.commit_probe").fetchone() == (True,)
        assert 500 <= failed.status_code < 600
        assert starts == [(failed.status_code, [])]
        assert "deferred fixture" not in failed.text
    finally:
        with psycopg.connect(c.owner) as db:
            db.execute("""DROP TRIGGER commit_probe ON public.workspaces;
                          DROP FUNCTION public.fail_deferred_write();
                          DROP SEQUENCE public.commit_probe""")

    created = client.post(path, headers=headers, json={"name": "sandbox"})
    assert created.status_code == 201
    assert starts[-1] == (201, [("provisioning",)])
    replay = client.post(path, headers=headers, json={"name": "sandbox"})
    assert replay.json() == created.json()
    assert starts[-1] == (201, [("provisioning",)])
    headers["Idempotency-Key"] = uuid4().hex
    updated = client.put("/v1/workspaces/" + created.json()["workspaceId"] + "/status",
                         headers=headers, json={"status": "deleting"})
    assert updated.is_success
    assert starts[-1] == (updated.status_code, [("deleting",)])
