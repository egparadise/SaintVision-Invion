"""No product code may end a Run as failed without its Evidence."""

import ast
from pathlib import Path
import re

import pytest

from inv.contracts import validate_contract
from inv.errors import DomainError
from inv.outcomes import Failure, approval_refusal, failure_id, record_failure

SOURCES = sorted((Path(__file__).resolve().parents[2] / "services/control-plane/src/inv").rglob("*.py"))
RUN = "run_" + "0" * 26
TENANT = "00000000-0000-4000-8000-000000000001"


class Connection:
    def __init__(self):
        self.calls = []

    def execute(self, query, params=()):
        self.calls.append((query, params))
        return self

    def fetchone(self):
        from datetime import datetime, timezone
        return {"now": datetime(2026, 12, 30, tzinfo=timezone.utc)}


def test_one_place_changes_run_state_and_every_failed_transition_names_its_failure():
    writers, failed = [], []
    for path in SOURCES:
        text = path.read_text(encoding="utf-8-sig")
        writers += [path.name] * len(re.findall(r"UPDATE\s+inv\.runs\s+SET\s+state", text))
        for node in ast.walk(ast.parse(text)):
            if (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
                    and node.func.attr in {"_transition", "transition"}
                    and any(isinstance(v, ast.Constant) and v.value == "failed" for v in node.args)):
                failed.append((path.name, any(k.arg == "failure" for k in node.keywords)))
    assert writers == ["runs.py"]
    assert len(failed) == 7 and all(named for _file, named in failed)


def test_envelope_is_contract_valid_and_carries_only_digests():
    conn = Connection()
    row = {"status": "rejected", "policy_decision_id": "synthetic:v1", "action_digest": "a" * 64,
           "approval_id": "apr_" + "0" * 26, "workload": "synthetic-private-command"}
    assert record_failure(conn, TENANT, RUN, approval_refusal(row, "alice")) == failure_id(RUN)
    envelope = conn.calls[-1][1][3].obj
    validate_contract("EvidenceEnvelope", envelope)
    assert envelope["result"] == "denied" and "private" not in str(envelope)
    assert failure_id(RUN) != failure_id("run_" + "1" * 26)


def test_success_is_never_recorded_as_a_failure():
    conn = Connection()
    with pytest.raises(DomainError, match="VERIFY-0002"):
        record_failure(conn, TENANT, RUN, Failure("succeeded", "x", "x", "x", "a" * 64, "b" * 64))
    assert not any("INSERT" in query for query, _params in conn.calls)
