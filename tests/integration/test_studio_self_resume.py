"""Studio self-resume on PostgreSQL, Chromium and a disposable Linux worker."""
from datetime import datetime, timezone
import time
from unittest.mock import patch
from uuid import uuid4

import psycopg
import pytest

from business_start_support import call, own
from single_operator_db import enable_single, change_mode, measure_login
from test_approval_login_postgres import approval_token
from test_business_resume_browser import (
    approval, bindings, correct, first, held_locks, node_runtime, open_run, person,
    portal, pytestmark, remote, storage,
)
from test_business_start_node import renewable_node
from test_live_checkpoint_node import dispatch, result, until, worker_env


def decide(a, row):
    assert row["approvalMode"] == "single-operator" and row["requiredApprovals"] == 1
    assert row["risk"] == "normal"
    url = a.base + "/approvals/" + row["approvalId"]
    assert call(a, "POST", url+"/challenge", {}, status=409).json()["code"] == "AUTH-0081"
    wait = (datetime.fromisoformat(row["notBefore"]) - datetime.now(timezone.utc)).total_seconds()
    assert 0 < wait <= 61
    time.sleep(wait + 0.2)
    challenge = call(a, "POST", url+"/challenge", {}, status=200).json()
    time.sleep(1.1)
    headers = approval_token(a, "requester", challenge["nonce"])
    headers["Idempotency-Key"] = uuid4().hex
    review = a.http.get(url+"/review", headers=headers)
    assert review.status_code == 200 and review.json()["approval"]["actionDigest"] == row["actionDigest"]
    if row.get("resume"):
        assert a.http.get(url+"/changes", headers=headers).status_code == 200
    body = dict(actionDigest=row["actionDigest"], decision="approve", nonce=challenge["nonce"])
    answer = a.http.post(url+"/decision", headers=headers, json=body)
    assert answer.status_code == 200, answer.text
    assert answer.json()["operatorDecision"]["selfRequested"]
    assert a.http.get(url+"/review", headers=headers).status_code == 403


@pytest.mark.parametrize("switch", [False, True])
def test_studio_self_resume(portal, tmp_path, switch):
    from playwright.sync_api import expect

    a, page = portal, portal.page
    env = worker_env(a, renewable_node(a), tmp_path)
    subject, operator = a.jwt.subject("requester"), uuid4()
    a.e.db.approval_origin = "https://web.invalid"
    grant = " WHERE project_id=%s AND subject_id=%s"
    params = (a.project, subject)
    assert own(a, "SELECT created_as_owner FROM inv.project_grants"+grant, params) == [(True,)]
    with psycopg.connect(a.e.owner) as conn:
        version = enable_single(conn, a.e.tenant, subject, operator)
        conn.execute("UPDATE inv.project_grants SET can_approve=true"+grant, params)
    with patch("test_live_checkpoint_node.approve", decide):
        run, path, _ = dispatch(a)
    assert until(a, env, path, "recovering", 95)["attempt"] == 1
    with person(a, "requester"):
        open_run(a, run)
        checkout = correct(a, run, "Path('corrected').write_text('yes')\n")
        with page.expect_response(lambda r: r.url.endswith(f"/v1/runs/{run}/bindings")) as bound:
            page.get_by_test_id("resume-prepare").click()
        assert bound.value.status == 201, bound.value.text()
    data = bound.value.json()
    binding, row = data["bindingId"], data["approval"]
    decide(a, dict(row, resume=True))
    url = f"/v1/bindings/{binding}/enqueue"
    query = """SELECT (SELECT count(*) FROM inv.single_uses WHERE request_id=%s),
               (SELECT count(*) FROM inv.approval_dispatches WHERE approval_id=%s)"""
    proof = (row["requestId"], row["approvalId"])
    call(a, "POST", url, {}, actor="alice", status=403)

    def set_fixture(sql, values):
        with psycopg.connect(a.e.owner) as conn:
            conn.execute("SET LOCAL session_replication_role=replica")
            assert conn.execute(sql, values).rowcount == 1

    def refused(sql, values, old, new, code, status):
        try:
            set_fixture(sql, (new, *values))
            assert call(a, "POST", url, {}, status=status).json()["code"] == code
        finally:
            set_fixture(sql, (old, *values))

    refused("UPDATE inv.project_grants SET created_as_owner=%s"+grant, params, True, False, "AUTH-0045", 403)
    refused("UPDATE inv.workspace_starts SET requester_id=%s WHERE run_id=%s", (run,),
            subject, a.jwt.subject("alice"), "AUTH-0045", 403)
    refused("UPDATE inv.tenant_controls SET kill_switch=%s WHERE tenant_id=%s", (a.e.tenant,),
            False, True, "AUTH-0061", 409)
    expire = " WHERE approval_id=%s"
    expiry, = own(a, "SELECT expires_at FROM inv.approval_requests"+expire, (row["approvalId"],))[0]
    refused("UPDATE inv.approval_requests SET expires_at=%s"+expire, (row["approvalId"],),
            expiry, datetime.now(timezone.utc), "AUTH-0031", 403)

    observe = a.node.runtime.observe
    def during_observation():
        observation = observe()
        if switch:
            with psycopg.connect(a.e.owner) as conn:
                change_mode(conn, a.e.tenant, "independent-two", version)
            def reenable():
                with psycopg.connect(a.e.owner) as conn:
                    measurement, digest = measure_login(conn, a.e.tenant, subject)
                    return change_mode(conn, a.e.tenant, "single-operator", version+1, subject=subject,
                                       person=operator, measurement=measurement, result=digest)

            # A live, unused approval blocks switching back. Simulate expiry only after
            # verifying the real installer refusal, then test the new mode generation.
            with pytest.raises(psycopg.Error, match="unused approvals are still open") as error:
                reenable()
            assert error.value.sqlstate == "SA084"
            set_fixture("UPDATE inv.approval_requests SET expires_at=%s"+expire,
                        (datetime.now(timezone.utc), row["approvalId"]))
            assert reenable() == version+2
        else:
            own(a, "UPDATE inv.project_grants SET can_approve=false"+grant, params)
        return observation

    with patch.object(a.node.runtime, "observe", side_effect=during_observation) as observed:
        denial = call(a, "POST", url, {}, status=409 if switch else 403)
        assert denial.json()["code"] == ("AUTH-0083" if switch else "AUTH-0045")
        observed.assert_called_once()
    assert own(a, query, proof) == [(0, 0)]
    if switch:
        return
    own(a, "UPDATE inv.project_grants SET can_approve=true"+grant, params)
    with person(a, "requester"):
        open_run(a, run)
        with page.expect_response(lambda r: r.url.endswith(url)) as accepted:
            page.get_by_test_id("resume-enqueue").click()
        assert accepted.value.status == 202, accepted.value.text()
        assert call(a, "POST", url, {}, key="business-enqueue:"+binding, status=202).json() == accepted.value.json()
        assert call(a, "POST", url, {}).status_code in (403, 409)
    assert own(a, query, proof) == [(1, 1)]
    assert until(a, env, path, "succeeded", 45)["attempt"] == 2
    files = result(a, run, 2, bound.value.request.post_data_json["prepare"]["stepId"])
    assert files["started-at"] == b"40" and files["result"] == b"338350" and files["corrected"] == b"yes"
    assert own(a, "SELECT checkout_id::text FROM inv.workspace_checkouts WHERE run_id=%s", (run,)) == [(checkout,)]
    assert held_locks(a, run) == (1, 0) and len(bindings(a, run)) == 1
    with person(a, "requester"):
        open_run(a, run)
        expect(page.get_by_test_id("run-detail-status-badge")).to_contain_text("SUCCEEDED")
        expect(page.get_by_test_id("resume-progress")).to_contain_text("실행 2차 · succeeded")
    assert not a.errors
