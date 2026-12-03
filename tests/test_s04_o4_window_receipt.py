import datetime as dt
from copy import deepcopy
import json
import secrets
import subprocess
import os
import sys

from fastapi.testclient import TestClient
import pytest

from test_api import NOW, client, register_node, seeded  # noqa: F401
from tools.s04_o4_window_receipt import ContributionWindow, PATH, evaluate, main, publish, validate

pytestmark = pytest.mark.postgres


def test_authenticated_request_denominator_and_ledger(client, seeded, app_engine, tmp_path):
    node = register_node(client, app_engine, seeded)
    end = NOW + dt.timedelta(days=1, seconds=2)
    window = ContributionWindow(client.app, database=app_engine.url.database,
                                tenant=seeded["tenant_a"], start=NOW, end=end)
    key = secrets.token_hex(32)
    second = secrets.token_hex(32)

    def send(offset, path, token="token-a", route=PATH, request_key=key):
        client.app.state.clock = lambda: NOW + dt.timedelta(seconds=offset)
        return observed.post(route, headers={"Authorization": "Bearer " + token,
                                             "Idempotency-Key": request_key},
                             json={"nodeId": node, "declaredPath": path})

    with TestClient(window) as observed:
        assert send(0, "/private/o4-original").status_code == 201
        send(0, "/private/another-tenant", token="token-b")
        send(0, "/private/bad-token", token="unrecognized-private")
        send(0, "/private/other-route", route="/absent")
        assert send(1, "/private/independent-key", request_key=second).status_code == 201
        assert send(86399, "/private/o4-original").status_code == 201
        assert send(86400, "/private/different").status_code == 409
        post = send(86401, "/private/o4-original")
        assert post.status_code == 409 and post.json()["code"] != "GRAPH-IDEMPOTENCY-CONFLICT"
        # Exclusive end. Closing the window cannot silently count this request.
        send(86402, "/private/different")
    receipt = window.receipt()
    assert receipt["status"] == "RECORDED_ONLY"
    assert receipt["counts"] == dict(requests=5, keys=2, ledgerRows=2, matchedOriginals=2, sameDigestRetries=1,
                                     storedResponseReplays=1, differentDigestRetries=1,
                                     idempotencyConflicts=1, postTtlRetries=1, preLedgerRejections=0,
                                     unbackedClientRejections=0, unbackedBusinessConflicts=0, unbackedFailures=0, unmatchedOriginals=0,
                                     unclassifiableRetries=0)
    assert receipt["tenant"] == str(seeded["tenant_a"])
    path, md = publish(receipt, tmp_path, "o4-disposable")
    rendered = path.read_text() + md.read_text()
    for secret in [key, second, window.salt.hex(), "token-a", "private/", str(seeded["tenant_b"])]:
        assert secret not in rendered
    assert main([str(path)]) == 3
    cli = subprocess.run([sys.executable, "-m", "tools.s04_o4_window_receipt", str(path)],
                         env={k: v for k, v in os.environ.items() if k != "PYTHONPATH"},
                         capture_output=True, text=True)
    assert (cli.returncode, cli.stdout.strip()) == (3, "RECORDED_ONLY")
    assert json.loads(path.read_text()) == receipt

    # A missing/replaced access observation or a change of scope cannot be published
    # under the original binding, even if summary counts happen to be unaffected.
    for field, value in [("tenant", str(seeded["tenant_b"])), ("requests", receipt["requests"][:-1]),
                         ("route", "POST /elsewhere"), ("counts", {**receipt["counts"], "requests": True})]:
        changed = dict(receipt, **{field: value})
        with pytest.raises(ValueError):
            publish(changed, tmp_path / "rejected", "bad")
    assert not (tmp_path / "rejected").exists()

    # The denominator survives bad ledger evidence and unrelated kinds of HTTP 409.
    for field, value, metric in [("response", "0" * 64, "storedResponseReplays"),
                                 ("conflict", False, "idempotencyConflicts")]:
        changed = deepcopy(receipt)
        changed["requests"][2 if field == "response" else 3][field] = value
        counts, status = evaluate(changed)
        assert status == "FAIL" and counts[metric] == 0 and counts["requests"] == 5
    changed = deepcopy(receipt)
    changed["ledger"][receipt["requests"][0]["key"]] = []
    with pytest.raises(ValueError):
        evaluate(changed)


def test_empty_window_and_wrong_scope(client, seeded, app_engine):
    end = NOW + dt.timedelta(seconds=1)
    scope = dict(tenant=seeded["tenant_a"], start=NOW, end=end)
    with pytest.raises(ValueError):
        ContributionWindow(client.app, database="unregistered", **scope)
    window = ContributionWindow(client.app, database=app_engine.url.database, **scope)
    with pytest.raises(ValueError, match="incomplete"):
        window.receipt()
    client.app.state.clock = lambda: end
    result = window.receipt()
    validate(result)
    assert result["status"] == "NOT_OBSERVED" and result["counts"]["requests"] == 0


def test_ledger_error_withholds_partial_capture(client, seeded, app_engine, monkeypatch):
    node = register_node(client, app_engine, seeded)
    end = NOW + dt.timedelta(seconds=1)
    window = ContributionWindow(client.app, database=app_engine.url.database,
                                tenant=seeded["tenant_a"], start=NOW, end=end)
    key = secrets.token_hex(32)

    def fail_snapshot(raw_key):
        raise RuntimeError(f"query parameters include {raw_key}")

    monkeypatch.setattr(window, "_snapshot", fail_snapshot)
    with TestClient(window) as observed, pytest.raises(ValueError, match="ledger observation unavailable") as failure:
        observed.post(PATH, headers={"Authorization": "Bearer token-a", "Idempotency-Key": key},
                      json={"nodeId": node, "declaredPath": "/private/error"})
    assert key not in str(failure.value) and failure.value.__suppress_context__
    client.app.state.clock = lambda: end
    with pytest.raises(ValueError, match="incomplete"):
        window.receipt()

@pytest.mark.parametrize("invalid", [b'{"secret_marker":', b'{"declaredPath":"secret_marker"}'])
def test_denial_and_rejected_first_then_replay(client, seeded, app_engine, tmp_path, invalid):
    node = register_node(client, app_engine, seeded)
    end = NOW + dt.timedelta(days=1, seconds=5)
    window = ContributionWindow(client.app, database=app_engine.url.database,
                                tenant=seeded["tenant_a"], start=NOW, end=end)
    key = secrets.token_hex(32)
    headers = {"Authorization": "Bearer token-a", "Idempotency-Key": key,
               "X-Tenant-Id": str(seeded["tenant_b"]), "Content-Type": "application/json"}
    body = {"nodeId": node, "declaredPath": "/private/rejected-first"}
    with TestClient(window) as observed:
        for token in ("token-b", "unknown"):
            spoofed = {**headers, "Authorization": "Bearer " + token, "X-Tenant-Id": str(seeded["tenant_a"])}
            observed.post(PATH, headers=spoofed, content=invalid)
        assert observed.post(PATH, headers=headers, content=invalid).status_code == 422
        client.app.state.clock = lambda: NOW + dt.timedelta(seconds=2)
        original = observed.post(PATH, headers=headers, json=body)
        assert original.status_code == 201
        assert observed.post(PATH, headers=headers, content=invalid).status_code == 422
        assert observed.post(PATH, headers=headers, json={**body, "declaredPath": "/changed"}).status_code == 409
        client.app.state.clock = lambda: NOW + dt.timedelta(days=1, seconds=2)
        replay = observed.post(PATH, headers=headers, json=body)
        assert replay.status_code == 201 and replay.json() == original.json()
        client.app.state.clock = lambda: NOW + dt.timedelta(days=1, seconds=2, microseconds=1)
        assert observed.post(PATH, headers=headers, json=body).status_code == 409
        assert observed.post(PATH, headers={**headers, "Content-Type": "text/plain"},
                             content=json.dumps(body)).status_code == 422
    client.app.state.clock = lambda: end
    result = window.receipt()
    assert result["status"] == "NOT_OBSERVED"
    assert result["counts"] == dict(requests=7, keys=1, ledgerRows=1, matchedOriginals=1, sameDigestRetries=1,
                                    storedResponseReplays=1, differentDigestRetries=1, idempotencyConflicts=1,
                                    postTtlRetries=2, preLedgerRejections=3, unbackedClientRejections=0, unbackedBusinessConflicts=0,
                                    unbackedFailures=0, unmatchedOriginals=0, unclassifiableRetries=0)
    assert [row["firstLedger"] for row in result["requests"]] == [False, True, False, False, False, False, False]
    path, md = publish(result, tmp_path, "withheld")
    rendered = md.read_text(encoding="utf8")
    assert "NOT_OBSERVED \u00b7 POST" in rendered
    for value in (key, "secret_marker", str(seeded["tenant_b"]), "token-a", "/private/"):
        assert value not in path.read_text() + rendered
    assert main([str(path)]) == 3


def test_unbacked_write_failures_survive_later_success(client, seeded, app_engine, tmp_path, monkeypatch):
    from saintvision.api.v1 import storage
    from saintvision.errors import InvError, VAL_SCHEMA

    def refuse(*args, **kwargs):
        raise InvError(VAL_SCHEMA, "fixture write refused", status=503)

    node = register_node(client, app_engine, seeded)
    end = NOW + dt.timedelta(seconds=1)
    window = ContributionWindow(client.app, database=app_engine.url.database,
                                tenant=seeded["tenant_a"], start=NOW, end=end)
    headers = {"Authorization": "Bearer token-a", "Idempotency-Key": secrets.token_hex(32)}
    body = {"nodeId": node, "declaredPath": "/private/write"}
    with TestClient(window) as observed:
        with monkeypatch.context() as patch:
            patch.setattr(storage, "store_idempotent_response", refuse)
            for _ in range(2):
                assert observed.post(PATH, headers=headers, json=body).status_code == 503
        assert observed.post(PATH, headers=headers, json=body).status_code == 201
        assert observed.post(PATH, headers=headers, json=body).status_code == 201
        other_key = {**headers, "Idempotency-Key": secrets.token_hex(32)}
        problem = observed.post(PATH, headers=other_key, json=body)
        assert problem.status_code == 409 and problem.json()["code"] == "GRAPH-INVALID-TRANSITION"
    client.app.state.clock = lambda: end
    result = window.receipt()
    counts = result["counts"]
    assert counts["requests"] == 5 and counts["unbackedFailures"] == 2
    assert counts["unbackedBusinessConflicts"] == 1 and counts["differentDigestRetries"] == 0
    assert counts["matchedOriginals"] == counts["storedResponseReplays"] == 1
    path, _ = publish(result, tmp_path, "failure")
    assert result["status"] == "FAIL" and main([str(path)]) == 1

@pytest.mark.parametrize("status,code", [(404, "RES-0004"), (422, "VAL-PATH-UNSAFE")])
def test_documented_client_rejection_before_original(client, seeded, app_engine, tmp_path, status, code):
    node = register_node(client, app_engine, seeded)
    end = NOW + dt.timedelta(seconds=5)
    window = ContributionWindow(client.app, database=app_engine.url.database,
                                tenant=seeded["tenant_a"], start=NOW, end=end)
    headers = {"Authorization": "Bearer token-a", "Idempotency-Key": secrets.token_hex(32)}
    body = {"nodeId": node, "declaredPath": "/private/original"}
    invalid = (dict(body, nodeId="node_" + "0" * 25) if status == 404
               else dict(body, declaredPath="/srv/../etc"))
    with TestClient(window) as observed:
        problem = observed.post(PATH, headers=headers, json=invalid)
        assert (problem.status_code, problem.json()["code"]) == (status, code)
        original = observed.post(PATH, headers=headers, json=body)
        replay = observed.post(PATH, headers=headers, json=body)
        assert original.status_code == replay.status_code == 201 and original.json() == replay.json()
        conflict = observed.post(PATH, headers=headers, json=dict(body, declaredPath="/private/different"))
        assert (conflict.status_code, conflict.json()["code"]) == (409, "GRAPH-IDEMPOTENCY-CONFLICT")
    client.app.state.clock = lambda: end
    receipt = window.receipt()
    assert receipt["requests"][0]["clientRejection"] == code
    assert receipt["counts"] == dict(requests=4, keys=1, ledgerRows=1, matchedOriginals=1, sameDigestRetries=1,
                                     storedResponseReplays=1, differentDigestRetries=1, idempotencyConflicts=1,
                                     postTtlRetries=0, preLedgerRejections=0, unbackedBusinessConflicts=0,
                                     unbackedClientRejections=1, unbackedFailures=0, unmatchedOriginals=0,
                                     unclassifiableRetries=0)
    path, _ = publish(receipt, tmp_path, "client-rejection")
    assert receipt["status"] == "NOT_OBSERVED" and main([str(path)]) == 3
    changed = deepcopy(receipt)
    changed["requests"][0]["status"] = 503
    with pytest.raises(ValueError):
        evaluate(changed)

def test_unbacked_unexpected_problem_pairs_fail(client, seeded, app_engine, tmp_path):
    from starlette.responses import JSONResponse

    pairs = [(404, "VAL-PATH-UNSAFE"), (422, "RES-0004"), (503, "RES-0004"),
             (404, "RES-OTHER"), (422, None)]
    responses = iter(pairs)

    async def responder(scope, receive, send):
        if scope["type"] != "http":
            return await client.app(scope, receive, send)
        await receive()
        status, code = next(responses)
        await JSONResponse({"code": code} if code else {}, status)(scope, receive, send)

    responder.state = client.app.state
    end = NOW + dt.timedelta(seconds=1)
    window = ContributionWindow(responder, database=app_engine.url.database,
                                tenant=seeded["tenant_a"], start=NOW, end=end)
    with TestClient(window) as observed:
        for status, _ in pairs:
            reply = observed.post(PATH, headers={"Authorization": "Bearer token-a",
                                                 "Idempotency-Key": secrets.token_hex(32)},
                                  json={"nodeId": "node_" + "0" * 25, "declaredPath": "/test"})
            assert reply.status_code == status
    client.app.state.clock = lambda: end
    receipt = window.receipt()
    assert receipt["counts"]["requests"] == receipt["counts"]["unbackedFailures"] == len(pairs)
    assert receipt["counts"]["unbackedClientRejections"] == 0
    assert all(row["clientRejection"] is None for row in receipt["requests"])
    path, _ = publish(receipt, tmp_path, "unexpected")
    assert receipt["status"] == "FAIL" and main([str(path)]) == 1
