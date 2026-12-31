"""No product code may end a Run as failed without its Evidence."""

import ast
import asyncio
import json
from pathlib import Path
import re

import pytest

from inv.app import Boundary
from inv.build_governance import BUILD_ACTION
from inv.contracts import validate_contract
from inv.errors import DomainError
from inv.outcomes import (
    AFTER_START, BEFORE_EXECUTION, CLOSING, DECISIONS, LOST_EXECUTION, NO_TRACE, RENEWAL_AUTHORITY_LOST, RESERVED,
    Failure, approval_refusal, failure_id,
    record_failure, refused, require_success_envelope,
)

SOURCES = sorted((Path(__file__).resolve().parents[2] / "services/control-plane/src/inv").rglob("*.py"))
RUN = "run_" + "0" * 26
TENANT = "00000000-0000-4000-8000-000000000001"


class Connection:
    def __init__(self, trace=None):
        self.calls, self.trace = [], trace

    def execute(self, query, params=()):
        self.calls.append((query, params))
        return self

    def fetchone(self):
        from datetime import datetime, timezone
        return {"now": datetime(2026, 12, 30, tzinfo=timezone.utc), "trace_id": self.trace}


def test_one_place_changes_run_state_and_every_failed_transition_names_its_failure():
    writers, failed = [], []
    for path in SOURCES:
        text = path.read_text(encoding="utf-8-sig")
        writers += [path.name] * len(re.findall(r"UPDATE\s+inv\.runs\s+SET\s+state", text))
        for node in ast.walk(ast.parse(text)):
            if (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
                    and node.func.attr in {"_transition", "transition"}
                    and any(isinstance(v, ast.Constant) and v.value == "failed"
                            for v in [*node.args, *(k.value for k in node.keywords if k.arg == "target")])):
                reason = next((k.value for k in node.keywords if k.arg == "failure"), None)
                assert reason is not None and not isinstance(reason, ast.Constant), (path.name, node.lineno)
                failed.append(path.name)
    assert writers == ["runs.py"]
    # Import reads have no executable command or approval refusal. They pass
    # their own request/receipt digests to RunStore.transition, the same writer.
    # Pin each caller so losing one cannot hide an unrelated new transition.
    assert sorted(failed) == [
        "approvals.py", "approvals.py", "build_preparations.py", "dispatch.py",
        "model_import.py", "output_ingestion.py", "sessions.py", "shard_completion.py", "shards.py",
    ]


def test_envelope_is_contract_valid_and_carries_only_digests():
    conn = Connection()
    row = {"status": "rejected", "policy_decision_id": "synthetic:v1", "action_digest": "a" * 64,
           "approval_id": "apr_" + "0" * 26, "workload": "synthetic-private-command"}
    assert record_failure(conn, TENANT, RUN, approval_refusal(row, "alice")) == failure_id(RUN)
    envelope = conn.calls[-1][1][3].obj
    validate_contract("EvidenceEnvelope", envelope)
    assert envelope["result"] == "denied" and "private" not in str(envelope)
    assert envelope["traceId"] == NO_TRACE and conn.calls[-1][1][5] is None
    assert failure_id(RUN) != failure_id("run_" + "1" * 26)


def test_success_is_never_recorded_as_a_failure():
    conn = Connection()
    with pytest.raises(DomainError, match="VERIFY-0002"):
        record_failure(conn, TENANT, RUN, Failure("succeeded", "x", "x", "x", "a" * 64, "b" * 64))
    assert not any("INSERT" in query for query, _params in conn.calls)


def test_every_decision_is_listed_and_the_prefix_alone_tells_it_from_an_execution():
    assert all(action.startswith("before-execution.") for action in BEFORE_EXECUTION)
    assert not any(action.startswith("before-execution.") for action in AFTER_START)
    assert set(DECISIONS.values()) == {"failed", "denied"} and CLOSING < set(DECISIONS)
    for action, result in DECISIONS.items():
        conn = Connection()
        record_failure(conn, TENANT, RUN, Failure(result, action, "x", "x", "a" * 64, "b" * 64))
        assert conn.calls[-1][1][5] == action
        with pytest.raises(DomainError, match="VERIFY-0002"):
            other = "failed" if result == "denied" else "denied"
            record_failure(Connection(), TENANT, RUN, Failure(other, action, "x", "x", "a" * 64, "b" * 64))
    for action in ("before-execution.invented", "before-execution.", "containment.invented"):
        with pytest.raises(DomainError, match="VERIFY-0002"):
            record_failure(Connection(), TENANT, RUN, Failure("denied", action, "x", "x", "a" * 64, "b" * 64))


def test_a_renewable_execution_that_was_lost_is_a_failure_and_only_lost_authority_is_a_decision():
    assert RENEWAL_AUTHORITY_LOST in DECISIONS and RENEWAL_AUTHORITY_LOST not in CLOSING
    assert not set(LOST_EXECUTION) & set(DECISIONS) and set(LOST_EXECUTION.values()) == {"failed"}
    for action in LOST_EXECUTION:
        conn = Connection()
        record_failure(conn, TENANT, RUN, Failure("failed", action, "x", "x", "a" * 64, "b" * 64))
        assert conn.calls[-1][1][5] is None
        with pytest.raises(DomainError, match="VERIFY-0002"):
            record_failure(Connection(), TENANT, RUN, Failure("denied", action, "x", "x", "a" * 64, "b" * 64))
        with pytest.raises(DomainError, match="VERIFY-0002"):
            require_success_envelope(Connection(), RUN, {"traceId": NO_TRACE, "action": action})
    with pytest.raises(DomainError, match="VERIFY-0002"):
        record_failure(
            Connection(), TENANT, RUN, Failure("failed", "during-execution.other", "x", "x", "a" * 64, "b" * 64))


@pytest.mark.parametrize("stored,given,new,sealed", [
    (None, NO_TRACE, True, True), (None, "2" * 32, False, True),
    ("1" * 32, "1" * 32, True, True), ("1" * 32, "2" * 32, False, True), ("1" * 32, NO_TRACE, False, False)])
def test_a_success_carries_its_own_trace_and_only_an_old_seal_may_differ(stored, given, new, sealed):
    for expected, kwargs in ((new, {}), (sealed, {"sealed": True})):
        check = lambda: require_success_envelope(  # noqa: E731
            Connection(stored), RUN, {"traceId": given, "action": "verify-process-output"}, **kwargs)
        if expected:
            check()
        else:
            with pytest.raises(DomainError, match="VERIFY-0002"):
                check()


def test_a_reserved_action_is_never_a_success():
    assert all(action.startswith(RESERVED) for action in DECISIONS) and not BUILD_ACTION.startswith(RESERVED)
    for action in [*DECISIONS, "before-execution.invented", "containment.invented"]:
        for sealed in (False, True):
            with pytest.raises(DomainError, match="VERIFY-0002"):
                require_success_envelope(
                    Connection(), RUN, {"traceId": NO_TRACE, "action": action}, sealed=sealed)


def stray(evidence_id):
    error = RuntimeError("synthetic-private-diagnostic")
    error.evidence_id = evidence_id
    return error


@pytest.mark.parametrize("error,evidence_id", [
    (DomainError("SYS-0001", "Service temporarily unavailable", 503, evidence_id=failure_id(RUN)), failure_id(RUN)),
    (stray(failure_id(RUN)), None), (stray("synthetic-private-malformed"), None)])
def test_only_a_domain_error_names_evidence_in_the_answer(error, evidence_id):
    async def broken(_scope, _receive, _send):
        raise error

    async def receive():
        return {"type": "http.request", "body": b"", "more_body": False}

    sent = []

    async def send(message):
        sent.append(message)

    scope = {"type": "http", "method": "GET", "path": "/v1/x", "query_string": b"", "headers": []}
    asyncio.run(Boundary(broken, [])(scope, receive, send))
    body = json.loads(b"".join(m.get("body", b"") for m in sent))
    validate_contract("ProblemDetails", body)
    assert (sent[0]["status"], body["code"], body["evidenceId"]) == (503, "SYS-0001", evidence_id)
    assert "private" not in str(sent)


def test_only_an_authority_code_is_called_a_refusal():
    assert refused("AUTH-0061") and refused("SEC-0001")
    assert not any(refused(code) for code in ("NODE-0033", "SYS-0001", "LEASE-0002", None, 500))


def test_the_absent_trace_and_the_decision_names_are_written_in_one_place():
    for path in SOURCES:
        if path.name == "outcomes.py" or "generated" in path.parts:
            continue
        text = path.read_text(encoding="utf-8-sig")
        assert '"0" * 32' not in text and "0" * 32 not in text, path.name
        # dispatch.py and shards.py add a listed suffix to a listed stem.
        assert set(re.findall(r'"(before-execution\.[a-z-]*)"', text)) <= {
            "before-execution.", "before-execution.transmission-", "before-execution.admission-"}, path.name
