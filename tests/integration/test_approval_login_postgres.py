"""Real PostgreSQL and HTTP. No direct approval, clock, or measurement writes."""
import hashlib
import time
from uuid import uuid4

import psycopg
import pytest
from inv.contracts import validate_contract
from test_approvals import approval, request
from test_control_api import api

pytestmark = pytest.mark.postgres


def grant_operator(a, actor):
    with psycopg.connect(a.e.owner) as conn:
        conn.execute("""INSERT INTO inv.operator_grants
            (tenant_id, subject_id, person_id, can_contain, can_resume, can_approve)
            VALUES (%s,%s,%s,true,true,true)""", (a.e.tenant, a.jwt.subject(actor), uuid4()))


def approval_token(a, actor, nonce, methods=("pwd", "otp")):
    return {"Authorization": "Bearer " + a.jwt.token(actor, claims=dict(
        client_id="sv-approval", azp="sv-approval", auth_time=int(time.time()),
        nonce=nonce, amr=list(methods))), "Idempotency-Key": "operator-vote"}


def test_login_measurement_isolated_in_default_mode(api):
    a = api
    a.e.db.approval_origin = "https://web.invalid"
    grant_operator(a, "alice")
    mode = "/v1/operations/approval-mode"
    start = "/v1/operations/approval-login"
    regular = a.headers("alice")
    initial = a.client.get(mode, headers=regular)
    assert initial.status_code == 200
    validate_contract("ApprovalModeView", initial.json())
    assert initial.json()["approvalMode"] == "independent-two"
    assert a.client.post(start, headers=regular, json={"approvalMode": "single-operator"}).status_code == 422
    challenge = a.client.post(start, headers=regular, json={})
    assert challenge.status_code == 200
    body = challenge.json()
    validate_contract("ApprovalLoginStart", body)
    finish = start+"/"+body["measurementId"]+"/finish"
    nonce = body["login"]["nonce"]
    with a.e.db.transaction(a.e.tenant) as conn:
        measured = conn.execute("SELECT * FROM inv.login_measurements WHERE measurement_id=%s",
                                (body["measurementId"],)).fetchone()
        assert measured["nonce_hash"] == hashlib.sha256(nonce.encode()).hexdigest()
        assert nonce not in repr(measured)
    time.sleep(1.1)  # The signed login time must be strictly after issuance (whole seconds).
    signed = approval_token(a, "alice", nonce)
    assert a.client.get("/v1/session", headers=signed).status_code == 401
    assert a.client.post(finish, headers=regular, json={}).status_code == 403
    for bad in (approval_token(a, "bob", nonce), approval_token(a, "alice", "x"*43)):
        assert a.client.post(finish, headers=bad, json={}).status_code == 403
    success = a.client.post(finish, headers=signed, json={})
    assert success.status_code == 200
    validate_contract("ApprovalLoginResult", success.json())
    assert success.json()["passed"] is True and nonce not in success.text
    assert a.client.post(finish, headers=signed, json={}).status_code == 403
    assert a.client.get(mode, headers=regular).json() == initial.json()
    row = request(a)
    assert row["approvalMode"] == "independent-two" and row["requiredApprovals"] == 2
    url = a.url+"/approvals/"+row["approvalId"]
    assert a.client.get(url+"/review", headers=signed).status_code == 403
    assert a.client.post(url+"/decision", headers=signed, json=dict(
        nonce=nonce, decision="approve", actionDigest=row["actionDigest"])).status_code == 403
    assert a.client.get(url, headers=regular).json()["status"] == "pending"


@pytest.fixture
def enabled(api):
    from single_operator_db import enable_single
    api.e.db.approval_origin = "https://web.invalid"
    with psycopg.connect(api.e.owner) as conn:
        enable_single(conn, api.e.tenant, api.jwt.subject("requester"), uuid4())
    return api


def test_operator_approval_is_bound_to_one_review_and_dispatch(enabled):
    from datetime import datetime, timezone
    from test_approvals import dispatch

    from inv.ids import new_id
    from inv.leases import Allocation
    from inv.policy import action_digest
    from inv.sandbox import SandboxProfile
    from inv.tooling import ToolGateway, NodePrincipal
    from test_tool_admission import claim

    a = enabled
    a.workload["command"] = ["/usr/bin/printf", "operator-test"]
    a.policy["actionDigest"] = action_digest(a.workload)
    row = request(a)
    assert row["approvalMode"] == "single-operator" and row["requiredApprovals"] == 1
    assert row["operatorDecision"] is None and row["risk"] == "normal"
    url = a.url+"/approvals/"+row["approvalId"]
    regular = a.headers()
    def challenge():
        return a.client.post(url+"/challenge", json={}, headers=regular)
    early = challenge()
    assert early.status_code == 409 and early.json()["code"] == "AUTH-0081"
    wait = datetime.fromisoformat(row["notBefore"])-datetime.now(timezone.utc)
    assert 0 < wait.total_seconds() <= 61
    time.sleep(wait.total_seconds()+0.1)
    first = challenge().json()
    second = challenge().json()
    assert first["nonce"] != second["nonce"] == second["login"]["nonce"]
    time.sleep(1.1)
    signed = approval_token(a, "requester", second["nonce"])
    replaced = approval_token(a, "requester", first["nonce"])
    assert a.client.get(url+"/review", headers=replaced).status_code == 403
    review = a.client.get(url+"/review", headers=signed)
    assert review.status_code == 200 and review.json()["approval"]["actionDigest"] == row["actionDigest"]
    data = dict(actionDigest=row["actionDigest"], decision="approve", nonce=second["nonce"])
    for wrong in (regular, replaced, approval_token(a, "requester", second["nonce"], ["pwd"])):
        assert a.client.post(url+"/decision", headers=wrong, json=data).status_code == 403
    response = a.client.post(url+"/decision", headers=signed, json=data)
    assert response.status_code == 200
    assert response.json()["operatorDecision"]["selfRequested"] is True
    assert response.json()["status"] == "approved"
    assert a.client.post(url+"/decision", headers=signed, json=data).json() == response.json()
    assert a.client.get(url+"/review", headers=signed).status_code == 403
    result = dispatch(a, row)
    assert dispatch(a, row) == result
    with a.e.db.transaction(a.e.tenant) as conn:
        proof = conn.execute("SELECT * FROM inv.single_use_proof(%s,'run',%s)",
                             (a.e.tenant, row["approvalId"])).fetchone()
        assert proof["use_ref"] == result["commandId"] and proof["used_now"] is False
        assert not conn.execute("SELECT 1 FROM inv.approval_votes WHERE approval_id=%s",
                                (row["approvalId"],)).fetchone()

    # The fixture has no background heartbeat. Add a fresh synthetic worker
    # after the real minute of waiting rather than extending heartbeat TTL.
    node, cpu, memory = new_id("nod"), new_id("res"), new_id("res")
    with psycopg.connect(a.e.owner) as conn:
        conn.execute("""INSERT INTO inv.nodes(tenant_id,node_id,status,recovery_epoch,clock_skew_seconds)
                        VALUES (%s,%s,'online',%s,0)""", (a.e.tenant, node, a.e.epoch))
        conn.execute("INSERT INTO inv.resources VALUES(%s,%s,%s,'cpu',10,10),(%s,%s,%s,'memory',10,10)",
                     (a.e.tenant, cpu, node, a.e.tenant, memory, node))
    leases = a.e.leases.reserve(a.e.tenant, a.e.project, a.run["runId"],
                                [Allocation(cpu, 1), Allocation(memory, 1)],
                                key="approved-resources", ttl_seconds=60)
    a.proofs = {r["leaseId"]: r["fencingToken"] for r in leases}
    a.profile = SandboxProfile("restricted:test:1", frozenset({a.workload["imageDigest"]}),
                               frozenset({"/usr/bin/printf"}))
    a.gateway = ToolGateway(a.e.db, a.profile)
    a.e.node = node
    a.node = NodePrincipal(a.e.tenant, node)
    a.command = result
    assert claim(a).may_start


def test_protective_decision_is_not_a_suggestion_or_a_resume(enabled):
    a = enabled
    base = "/v1/operations/"
    h = a.headers()
    suggestion = a.client.post(base+"containment-suggestions", headers=h,
                               json=dict(operation="kill", reasonCode="maintenance"))
    assert suggestion.status_code == 202
    assert suggestion.json()["accepted"] is True and suggestion.json()["applied"] is False
    assert a.client.get(base+"kill-switch", headers=h).json()["killSwitchActive"] is False
    for op, version in (("kill", 0), ("clear", 1)):
        url = base+"containment-approvals"
        data = dict(expectedVersion=version, reasonCode="maintenance")
        proposal = a.client.post(url, headers=a.headers(key=op), json=dict(data, operation=op, nodeId=None))
        assert proposal.status_code == 201
        row = proposal.json()
        decision = a.client.post(url+"/"+row["approvalId"]+"/decision", headers=a.headers(key="vote-"+op),
                                 json=dict(contentDigest=row["contentDigest"], decision="protective"))
        if op == "clear":
            assert decision.status_code == 403
            assert a.client.post(url+"/"+row["approvalId"]+"/challenge", headers=h, json={}).status_code == 409
        else:
            assert decision.status_code == 200 and decision.json()["status"] == "approved"
            applied = a.client.post(base+"kill-switch", headers=h, json=dict(data, approvalId=row["approvalId"]))
            assert applied.status_code == 202 and applied.json()["applied"] is True
    assert a.client.get(base+"kill-switch", headers=h).json()["killSwitchActive"] is True


def test_single_operator_may_reject_without_login_and_old_mode_cannot_approve(enabled):
    from single_operator_db import change_mode
    a = enabled
    row = request(a)
    url = a.url+"/approvals/"+row["approvalId"]
    data = dict(actionDigest=row["actionDigest"], decision="reject")
    assert a.client.post(url+"/decision", headers=a.headers("alice", "other"), json=data).status_code == 403
    denied = a.client.post(url+"/decision", headers=a.headers(), json=data)
    assert denied.status_code == 200 and denied.json()["status"] == "rejected"
    assert denied.json()["operatorDecision"]["decision"] == "reject"
    with psycopg.connect(a.e.owner) as conn:
        change_mode(conn, a.e.tenant, "independent-two", row["approvalModeVersion"])
    observed = a.client.get(url, headers=a.headers()).json()
    assert observed["approvalMode"] == "single-operator" and observed["operatorDecision"]["decision"] == "reject"


def test_old_request_does_not_turn_into_a_two_person_request(enabled):
    from single_operator_db import change_mode
    a = enabled
    row = request(a)
    with psycopg.connect(a.e.owner) as conn:
        change_mode(conn, a.e.tenant, "independent-two", row["approvalModeVersion"])
    url = a.url+"/approvals/"+row["approvalId"]
    response = a.client.post(url+"/challenge", headers=a.headers("alice"), json={})
    assert response.status_code == 409 and response.json()["code"] == "AUTH-0083"
