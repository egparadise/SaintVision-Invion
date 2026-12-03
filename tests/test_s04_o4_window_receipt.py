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
                                     idempotencyConflicts=1, postTtlRetries=1)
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
    counts, status = evaluate(changed)
    assert status == "FAIL" and counts["sameDigestRetries"] == counts["differentDigestRetries"] == 1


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
