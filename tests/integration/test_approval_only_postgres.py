"""Real kernel, signed HTTP tokens and transition checker over a minimal synthetic ledger."""
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier
from base64 import b64decode
from datetime import datetime, timedelta, timezone
import hashlib
import json
from pathlib import Path
import time
from uuid import uuid4

import psycopg
import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from fastapi.testclient import TestClient

from inv.approval_only import create
from inv.errors import DomainError
from inv.single_receipt import fingerprint
from test_approval_login_postgres import approval_token
from test_approvals import approval
from test_control_api import api

pytestmark = pytest.mark.postgres


@pytest.fixture(scope="module")
def transition(postgres):
    # The CLI suite covers complete installation. Only C's two input tables are
    # synthetic here. Exercise its actual definer and kernel grants unchanged.
    sql = Path(__file__).resolve().parents[2] / "deploy/lan/transition/approval_target.sql"
    with psycopg.connect(postgres.owner) as conn:
        conn.execute("CREATE SCHEMA sv_transition")
        conn.execute("""CREATE TABLE sv_transition.operations(
            scope text,operation uuid,predecessor uuid,digest text,batch text,phase text)""")
        conn.execute("""CREATE TABLE sv_transition.fleet_foundings(
            scope text,operation uuid,kind text,approval bytea)""")
        conn.execute(sql.read_text("utf-8"))
    yield
    with psycopg.connect(postgres.owner) as conn:
        conn.execute("DROP SCHEMA sv_transition CASCADE")


def kill(a, single):
    if not single:
        from test_containment import operators, approved_input, change
        operators(a)
        data = approved_input(a, "kill")
        change(a, "kill")
        return data["approvalId"]
    from single_operator_db import measure_login, tenant_scope
    a.e.db.receipt_key = Ed25519PrivateKey.generate()
    tenant, subject, person = a.e.tenant, a.jwt.subject("requester"), uuid4()
    with psycopg.connect(a.e.owner) as conn:
        tenant_scope(conn, tenant)
        conn.execute("""INSERT INTO inv.operator_grants
            (tenant_id,subject_id,person_id,can_contain,can_resume,can_approve,can_git)
            VALUES (%s,%s,%s,true,true,true,true)""", (tenant, subject, person))
        conn.execute("SELECT inv.record_bootstrap_closure(%s,%s,%s,'test installer')",
                     (tenant, "b"*64, "c"*64))
        measurement, result = measure_login(conn, tenant, subject)
        conn.execute("""SELECT inv.change_approval_mode(%s,'single-operator',0,%s,%s,'sv-approval',
                     %s,%s,%s,%s,'synthetic','synthetic','test installer')""",
                     (tenant, person, subject, measurement, result, fingerprint(a.e.db.receipt_key), b"{}"))
    base = "/v1/operations/containment-approvals"
    data = dict(expectedVersion=0, reasonCode="maintenance")
    proposal = a.client.post(base, headers=a.headers(key="kill"), json=dict(data, operation="kill", nodeId=None))
    assert proposal.status_code == 201
    row = proposal.json()
    result = a.client.post(base+"/"+row["approvalId"]+"/decision", headers=a.headers(key="vote"),
                           json=dict(contentDigest=row["contentDigest"], decision="protective"))
    assert result.status_code == 200
    result = a.client.post("/v1/operations/kill-switch", headers=a.headers(key="apply"),
                           json=dict(data, approvalId=row["approvalId"]))
    assert result.status_code == 202 and result.json()["applied"]
    return row["approvalId"]


@pytest.mark.parametrize("single,issuance", [(False, False), (True, False), (True, True)])
def test_only_pinned_successor_can_be_reviewed_and_decided(api, transition, single, issuance, monkeypatch):
    from single_operator_db import tenant_scope, pass_wait
    a = api
    a.e.db.approval_origin = "https://web.invalid"
    gate = [1, kill(a, single)]
    tenant, epoch = a.e.tenant, a.e.epoch
    plan = "a"*64
    old = json.dumps(dict(planDigest=plan)).encode()
    prev = dict(operation=str(uuid4()), digest=hashlib.sha256(old).hexdigest(),
                phase="prepared", checkpoint="e"*64)
    scope = tenant+"/"+epoch
    with psycopg.connect(a.e.owner) as conn:
        conn.execute("INSERT INTO sv_transition.operations VALUES(%s,%s,NULL,%s,%s,'prepared')",
                     (scope, prev["operation"], prev["digest"], plan))
        conn.execute("INSERT INTO sv_transition.fleet_foundings VALUES(%s,%s,'begin',%s)",
                     (scope, prev["operation"], old))
    common = dict(epoch=epoch, predecessor=prev, operation=str(uuid4()), planDigest=plan, kill=gate,
                  approvalMode="single-operator" if single else "independent-two", approvalModeVersion=int(single))
    doc = dict(common, purpose="saintvision/node-fleet-founding/v1/succeed", tenant=tenant,
               requester=str(uuid4()), expires=(datetime.now(timezone.utc)+timedelta(hours=1)).isoformat())
    if issuance:
        for key in ("predecessor", "kill", "planDigest"):
            del doc[key]
        doc.update(purpose="saintvision/node-fleet-founding/issuance/v1", renewal={},
                   control={"spki": "0"*64}, members={f"node{i}": {"spki": str(i)*64} for i in range(1, 6)})
    raw = json.dumps(doc, sort_keys=True, separators=(",", ":")).encode()
    options = dict(common, purpose="founding-succeed", newLeaf=False, documentDigest=hashlib.sha256(raw).hexdigest())
    if issuance:
        options.update(purpose="leaf-issuance", newLeaf=True, planDigest=options["documentDigest"])
    def start(**changes):
        return create(a.e.db, a.jwt.auth, dict(options, **changes), ["https://web.invalid"])
    for bad in (dict(epoch=str(uuid4())), dict(kill=[2, gate[1]]),
                dict(predecessor=dict(prev, operation=str(uuid4()))), dict(planDigest="c"*64)):
        with pytest.raises(DomainError):
            start(**bad)
    with TestClient(start()) as client:
        assert client.get("/healthz").status_code == 200
        headers = a.headers()
        # Keep a real target reader open. Other readers must still progress,
        # while a transition writer must fail fast until the reader commits.
        key = "hashtextextended(%s,0)"
        with psycopg.connect(a.e.owner) as reader, psycopg.connect(a.e.owner) as writer:
            tenant_scope(reader, tenant)
            reader.execute("SET LOCAL ROLE inv_kernel")
            assert reader.execute(
                "SELECT sv_transition.approval_target_matches(%s,%s,%s,%s,%s,%s,%s)",
                (tenant, epoch, prev["operation"], prev["digest"], prev["phase"],
                 options["planDigest"], issuance)).fetchone() == (True,)
            mode = "/v1/operations/approval-mode"
            for paths in ((mode, mode), ("/v1/session", mode), (mode, "/v1/session") * 4):
                gate_read = Barrier(len(paths))
                def fetch(path):
                    gate_read.wait(timeout=10)
                    return client.get(path, headers=headers).status_code
                with ThreadPoolExecutor(max_workers=len(paths)) as pool:
                    assert list(pool.map(fetch, paths)) == [200] * len(paths)
                started = time.monotonic()
                assert writer.execute("SELECT pg_try_advisory_xact_lock(" + key + ")", (scope,)).fetchone() == (False,)
                assert time.monotonic() - started < 2
            reader.commit()
            assert writer.execute("SELECT pg_try_advisory_xact_lock(" + key + ")", (scope,)).fetchone() == (True,)
            blocked = client.get(mode, headers=headers)
            assert blocked.status_code == 503 and blocked.json()["code"] == "AUTH-0031"
        assert client.get(mode, headers=headers).status_code == 200
        path = "/v1/operations/single-documents/"
        assert client.post(a.url+"/runs", headers=headers, json={}).status_code == 404
        assert client.post("/v1/operations/kill-switch", headers=headers, json={}).status_code == 404
        if single:
            with psycopg.connect(a.e.owner) as conn:
                tenant_scope(conn, tenant)
                def register(data):
                    return conn.execute("""SELECT document_id,request_id FROM inv.register_single_document(
                        %s,%s,%s,%s)""", (tenant, options["purpose"], data["operation"], json.dumps(
                            data, sort_keys=True, separators=(",", ":")).encode())).fetchone()
                document_id, request_id = register(doc)
                other, _ = register(dict(doc, operation=str(uuid4())))
            assert client.get(path+str(other), headers=headers).status_code == 403
            url = path+str(document_id)
            assert client.get(url, headers=headers).status_code == 200
            assert client.post(url+"/challenge", headers=headers, json={}).status_code == 409
            with psycopg.connect(a.e.owner) as conn:
                pass_wait(conn, tenant, request_id)
            nonce = client.post(url+"/challenge", headers=headers, json={}).json()["nonce"]
            time.sleep(1.1)
            signed = approval_token(a, "requester", nonce)
            body = dict(decision="approve", contentDigest=options["documentDigest"], nonce=nonce)
            assert client.post(url+"/decision", headers=headers, json=body).status_code == 403
            ready = Barrier(2)
            def decide(_):
                ready.wait(timeout=10)
                return client.post(url+"/decision", headers=signed, json=body)
            with ThreadPoolExecutor(max_workers=2) as pool:
                responses = sorted(pool.map(decide, range(2)), key=lambda r: r.status_code)
            response, refused = responses
            assert refused.status_code == 403 and refused.json()["code"] == "AUTH-0033"
            with psycopg.connect(a.e.owner) as conn:
                tenant_scope(conn, tenant)
                assert conn.execute("SELECT count(*) FROM inv.single_decisions WHERE tenant_id=%s AND request_id=%s",
                                    (tenant, request_id)).fetchone() == (1,)
            assert response.status_code == 200 and response.json()["operatorDecision"]["decision"] == "approve"
            if issuance:
                receipt = url+"/use-receipt"
                assert client.get(receipt, headers=headers).status_code == 403
                with psycopg.connect(a.e.owner) as conn:
                    tenant_scope(conn, tenant)
                    digest = options["planDigest"]
                    conn.execute("SELECT * FROM inv.consume_single_document(%s,'leaf-issuance',%s,%s,%s)",
                                 (tenant, doc["operation"], digest, digest))
                    assert client.get(receipt, headers=headers).status_code == 403
                result = client.get(receipt, headers=headers)
                assert result.status_code == 200
                proof = result.json()
                assert proof["receipt"]["planSha256"] == digest
                signed_bytes = json.dumps(proof["receipt"], sort_keys=True, separators=(",", ":")).encode()
                a.e.db.receipt_key.public_key().verify(b64decode(proof["productSignature"]),
                                                      b"saintvision/single-use-receipt\0"+signed_bytes)
        else:
            assert client.get(path+str(uuid4()), headers=headers).status_code == 404
        with psycopg.connect(a.e.owner) as conn:
            conn.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s,0))", (scope,))
            assert client.get("/healthz").status_code == 503
        assert client.get("/healthz").status_code == 200
        # Hide the consumption receipt without touching the immutable vote or gate.
        # The old consumed/version-only check would still accept this state.
        with psycopg.connect(a.e.owner) as conn:
            conn.execute("""CREATE POLICY hide_kill_receipt ON inv.containment_requests
                            AS RESTRICTIVE FOR SELECT TO inv_kernel USING (false)""")
        try:
            with pytest.raises(DomainError):
                start()
            assert client.get("/healthz").status_code == 503
            if single:
                from inv import single_approval
                with monkeypatch.context() as patch:
                    patch.setattr(single_approval, "issue", lambda *args: pytest.fail("challenge reached"))
                    assert client.post(url+"/challenge", headers=headers, json={}).status_code == 503
        finally:
            with psycopg.connect(a.e.owner) as conn:
                conn.execute("DROP POLICY hide_kill_receipt ON inv.containment_requests")
        assert client.get("/healthz").status_code == 200
        with psycopg.connect(a.e.owner) as conn:
            conn.execute("UPDATE sv_transition.operations SET phase='complete' WHERE scope=%s", (scope,))
        assert client.get("/v1/session", headers=headers).status_code == 503
        if single:
            assert client.get(url, headers=headers).status_code == 503
        with pytest.raises(DomainError):
            start()
