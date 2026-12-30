"""TEMP reproduction: an edit lock whose number was lost before a binding existed."""
import psycopg

from test_business_handoff import (  # noqa: F401
    approval, business, gateway, node_runtime, pytestmark, remote, storage, workspace_http)
from test_business_handoff import release, stop

RELEASED = "SELECT released_at IS NOT NULL FROM public.workspace_edit_locks WHERE lock_id=%s"


def change(a, sql, *params):
    with psycopg.connect(a.e.owner) as conn:
        cursor = conn.execute(sql, params)
        return cursor.fetchone() if cursor.description else None


def test_gap_a_lost_lock_blocks_the_next_request_and_survives_cancellation(business):
    a = business
    stop(a)
    again = a.http.post(f"/v1/workspaces/{a.workspace_id}/edit-lock", json=a.stop_input,
                        headers=a.headers(key="after-a-new-login"))
    current = a.http.get(a.url + "/resumptions/current", headers=a.headers())
    print("GAP second lock", again.status_code, again.json()["code"], "current", current.status_code, current.text)
    assert again.status_code == 409 and a.lock["lockId"] not in current.text
    cancelled = a.http.post(a.url + "/cancel", json={"expectedVersion": a.run["version"]}, headers=a.headers(key="cancel"))
    assert cancelled.status_code == 200, cancelled.text
    print("GAP after cancel", cancelled.json()["state"], "released", change(a, RELEASED, a.lock["lockId"]))
    assert change(a, RELEASED, a.lock["lockId"]) == (False,)


def test_gap_nobody_releases_the_lock_of_a_removed_or_suspended_person(business):
    a = business
    stop(a)
    change(a, "INSERT INTO public.project_members(tenant_id,project_id,user_id,role_code) VALUES(%s,%s,%s,'operator')",
           a.e.tenant, a.e.project, a.users["stranger"])
    change(a, "UPDATE public.users SET status='suspended' WHERE user_id=%s", a.users["requester"])
    held = release(a)
    print("GAP suspended holder", held.status_code, held.text)
    assert held.status_code in (401, 403)
    change(a, "UPDATE public.users SET status='active' WHERE user_id=%s", a.users["requester"])
    change(a, "DELETE FROM public.project_members WHERE user_id=%s", a.users["requester"])
    held = release(a)
    other = release(a, "stranger")
    print("GAP removed holder", held.status_code, held.text, "other", other.status_code, other.text)
    assert held.status_code == 403 and other.status_code == 403
    assert change(a, RELEASED, a.lock["lockId"]) == (False,)
