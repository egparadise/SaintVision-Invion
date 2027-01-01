"""The ordinary verifier, signature-bound login, and database proof are distinct."""
import base64
from contextlib import contextmanager
from datetime import datetime, timezone, timedelta
import hashlib
import json
from types import SimpleNamespace
from uuid import uuid4

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from fastapi.testclient import TestClient
import pytest

from inv import single_approval as sa, single_receipt
from inv.app import create_app
from inv.contracts import validate_contract
from inv.errors import DomainError
from inv.identity import AccessTokens
from inv.policy import enforce_decision, action_digest
from jwt_support import jwt_fixture


@pytest.fixture
def user(tmp_path):
    return jwt_fixture(tmp_path, str(uuid4()))


def token(user, **changes):
    claims = dict(client_id=sa.CLIENT, azp=sa.CLIENT, nonce="a"*43,
                  auth_time=1700000000, amr=["pwd", "otp"])
    return user.token(claims={**claims, **changes})


def test_token_is_not_portal_identity(user):
    dedicated = token(user)
    with pytest.raises(DomainError):
        user.auth.verify(dedicated)
    with pytest.raises(DomainError):
        user.auth.verify_approval(user.token())
    with pytest.raises(ValueError):
        AccessTokens(tenant_id=user.tenant, issuer=user.issuer, audience=user.audience,
                     client_ids=[sa.CLIENT], jwks_file=user.path)
    client = TestClient(create_app(SimpleNamespace(approval_origin="https://portal.invalid"), user.auth))
    for path in ("/v1/session", "/v1/operations/approval-mode", "/v1/operations/kill-switch"):
        assert client.get(path, headers={"Authorization": "Bearer "+dedicated}).status_code == 401


@pytest.mark.parametrize("claims", [
    {"nonce": None}, {"nonce": "a"*42}, {"azp": "portal"}, {"client_id": "synthetic-web"},
    {"inv_service_roles": ["inv-node-observer"]},
])
def test_unbound_login_is_rejected(user, claims):
    with pytest.raises(DomainError):
        user.auth.verify_approval(token(user, **claims))


class DB:
    approval_origin = "https://portal.invalid"

    def __init__(self, tenant):
        self.tenant = tenant
        self.now = datetime.now(timezone.utc)
        self.measurement = str(uuid4())
        self.calls = []

    @contextmanager
    def transaction(self, tenant):
        assert tenant == self.tenant
        yield self

    def execute(self, sql, args):
        self.calls.append((sql, args))
        if "start_login_measurement" in sql:
            result = dict(measurement_id=self.measurement, expires_at=self.now+timedelta(minutes=5))
        elif "finish_login_measurement" in sql:
            assert args[4] == self.calls[0][1][-1]
            result = dict(passed=True, result_sha256="f"*64)
        elif "lock_approval_mode" in sql:
            result = dict(mode=sa.SINGLE, version=1)
        elif "FROM inv.single_requests" in sql:
            result = dict(approval_mode_version=1, digest="d"*64, risk="normal", request_id=uuid4())
        elif "decide_single_request" in sql:
            result = dict(decision=args[2])
        else:
            raise AssertionError(sql)
        return SimpleNamespace(fetchone=lambda: result)


def test_measurement_separate_from_business_login(user):
    db = DB(user.tenant)
    client = TestClient(create_app(db, user.auth))
    path = "/v1/operations/approval-login"
    ordinary = {"Authorization": "Bearer "+user.token()}
    start = client.post(path, json={}, headers=ordinary)
    assert start.status_code == 200
    body = start.json()
    validate_contract("ApprovalLoginStart", body)
    nonce = body["login"]["nonce"]
    assert db.calls[0][1][-1] == sa.hash_nonce(nonce)
    assert nonce not in str(db.calls)
    finish = path+"/"+body["measurementId"]+"/finish"
    assert client.post(finish, json={}, headers=ordinary).status_code == 403
    response = client.post(finish, json={}, headers={"Authorization": "Bearer "+token(user, nonce=nonce)})
    assert response.status_code == 200
    validate_contract("ApprovalLoginResult", response.json())
    assert nonce not in response.text and len(db.calls) == 2


@pytest.mark.parametrize("amr", [["pwd"], ["otp"], ["sms"], ["mfa"], ["pwd", "sms"], ["otp", "pwd", "sms"], []])
def test_login_without_two_exact_methods_cannot_write(user, amr):
    identity = user.auth.verify_approval(token(user, amr=amr))
    db = DB(user.tenant)
    row = dict(tenant_id=user.tenant, approval_mode=sa.SINGLE, approval_mode_version=1, action_digest="d"*64)
    with pytest.raises(DomainError, match="AUTH-0082"):
        sa.decide(db, identity.principal, row, "run", "run-ref",
                  dict(contentDigest="d"*64, decision="approve", nonce="a"*43), identity)
    assert not any("decide_single_request" in sql for sql, _ in db.calls)


def test_nonce_and_mode_are_bound_before_decision(user):
    identity = user.auth.verify_approval(token(user))
    db = DB(user.tenant)
    row = dict(tenant_id=user.tenant, approval_mode=sa.SINGLE, approval_mode_version=1, action_digest="d"*64)
    data = dict(contentDigest="d"*64, decision="approve", nonce="a"*43)
    for change in (dict(nonce="b"*43), dict(decision="protective"), dict(contentDigest="c"*64), dict(approvalMode=sa.SINGLE)):
        with pytest.raises(DomainError):
            sa.decide(db, identity.principal, row, "run", "ref", {**data, **change}, identity)
    with pytest.raises(DomainError, match="AUTH-0083"):
        sa.decide(db, identity.principal, dict(row, approval_mode_version=2), "run", "ref", data, identity)
    assert not any("decide_single_request" in sql for sql, _ in db.calls)
    sa.decide(db, identity.principal, row, "run", "ref", data, identity)
    assert db.calls[-1][1][6] == sa.hash_nonce("a"*43)
    assert "a"*43 not in str(db.calls)


def test_policy_field_alone_cannot_reduce_quorum():
    now = datetime.now(timezone.utc)
    d = dict(tenantId=str(uuid4()), subjectId="owner", projectId="prj_"+"A"*26,
             actionDigest=action_digest({}), decisionId="decision", riskLevel="L2",
             expiresAt=(now+timedelta(minutes=2)).isoformat(), approvalMode=sa.SINGLE,
             effect="require_approval", requiredApprovals=1, approvedBy=["owner"])
    with pytest.raises(DomainError, match="AUTH-0014"):
        enforce_decision(d, action={}, tenant_id=d["tenantId"], project_id=d["projectId"], subject_id="owner", now=now)


def test_receipt_requires_consumed_committed_plan_and_pinned_key():
    key = Ed25519PrivateKey.generate()
    db = SimpleNamespace(receipt_key=key, recovery_epoch=str(uuid4()))
    now = datetime.now(timezone.utc)
    plan = dict(tenant=str(uuid4()), operation=str(uuid4()), approvalMode=sa.SINGLE, approvalModeVersion=1,
                epoch=db.recovery_epoch, expires=(now+timedelta(hours=1)).isoformat(),
                control=dict(spki="a"*64), members={"node"+str(i): dict(spki=str(i)*64) for i in range(1,6)})
    raw = json.dumps(plan).encode()
    sha = hashlib.sha256(raw).hexdigest()
    row = dict(purpose="leaf-issuance", tenant_id=plan["tenant"], operation=plan["operation"],
               approval_mode_version=1, sha256=sha, expires_at=now+timedelta(hours=4))
    proof = dict(used_now=False, decision="approve", digest=sha, use_ref=sha, approval_mode_version=1,
                 request_id=uuid4(), operator_person_id=uuid4(), decided_at=now, used_at=now)
    locked = dict(mode=sa.SINGLE, receipt_spki=single_receipt.fingerprint(key))
    conn = SimpleNamespace(execute=lambda sql, args: SimpleNamespace(
        fetchone=lambda: locked if "lock_approval_mode" in sql else proof))
    def sign():
        return single_receipt.sign(conn, db, row, "leaf-issuance/"+plan["operation"], raw)
    value = sign()
    assert value == sign()
    key.public_key().verify(base64.b64decode(value["productSignature"]),
                            b"saintvision/single-use-receipt\0"+json.dumps(value["receipt"], sort_keys=True, separators=(",", ":")).encode())
    for field, bad in (("used_now", True), ("digest", "0"*64), ("use_ref", "0"*64), ("decision", "reject")):
        original = proof[field]
        proof[field] = bad
        with pytest.raises(DomainError):
            sign()
        proof[field] = original
    locked["receipt_spki"] = "b"*64
    with pytest.raises(DomainError):
        sign()


@pytest.mark.parametrize("state,status,code", [("SA084", 403, "AUTH-0033"), ("SA085", 503, "AUTH-0031")])
def test_contribution_denial_only_maps_known_database_states(state, status, code):
    from sqlalchemy.exc import DBAPIError
    from saintvision.api.v1.storage import _contribution_refusal
    from saintvision.errors import InvError

    original = Exception("private database detail")
    original.sqlstate = state
    error = DBAPIError("statement", {}, original)
    with pytest.raises(InvError) as outcome:
        _contribution_refusal(error)
    assert (outcome.value.status, outcome.value.code) == (status, code)
    assert "private database detail" not in str(outcome.value)
    original.sqlstate = "40001"
    assert _contribution_refusal(error) is None


@pytest.mark.parametrize("field,bad", [("use_ref", "other"), ("approval_mode_version", 2), ("digest", "other")])
def test_completed_git_requires_same_operation_and_mode(field, bad):
    from inv.workspace_git import WorkspaceGit
    row = dict(phase="completed", approval_mode=sa.SINGLE, approval_mode_version=1,
               operation_id=uuid4(), content_digest="a"*64)
    proof = dict(decision="approve", digest=row["content_digest"], approval_mode_version=1,
                 use_ref=str(row["operation_id"]), operator_subject="operator")
    proof[field] = bad
    conn = SimpleNamespace(execute=lambda *args: SimpleNamespace(fetchone=lambda: proof))
    with pytest.raises(DomainError, match="AUTH-0071"):
        WorkspaceGit._approved(None, conn, SimpleNamespace(tenant_id=str(uuid4())), "project", row)
