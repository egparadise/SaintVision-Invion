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
