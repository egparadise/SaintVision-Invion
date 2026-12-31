import os
from pathlib import Path
import subprocess
import sys

import pytest

from tools.placement_benchmark import (
    BENCHMARK_OPT_IN_REASON,
    RoundEvidence,
    percentile_nearest_rank,
    run_round,
    summarize,
    write_junit,
)


ROOT = Path(__file__).resolve().parents[1]


def test_real_pg_benchmark_is_only_collected_by_its_explicit_cli():
    env = os.environ.copy()
    env.pop("INV_PLACEMENT_BENCHMARK", None)
    env.pop("INV_TEST_ADMIN_DSN", None)
    completed = subprocess.run(
        [
            sys.executable,
            "-m",
            "pytest",
            "-q",
            "-rs",
            "tests/integration/test_placement_benchmark.py::test_fifty_concurrent_placement_decisions_are_repeatable_and_bounded",
        ],
        cwd=ROOT,
        env=env,
        text=True,
        capture_output=True,
        check=False,
    )
    output = completed.stdout + completed.stderr
    assert completed.returncode == 0, output
    assert "1 skipped" in output
    assert BENCHMARK_OPT_IN_REASON in output


def test_nearest_rank_p95_is_reproducible():
    assert percentile_nearest_rank(list(range(1, 51)), 0.95) == 48
    with pytest.raises(ValueError):
        percentile_nearest_rank([], 0.95)


def test_junit_writer_exposes_scope_and_invariants(tmp_path: Path):
    report = {
        "scope": "preliminary",
        "requestCount": 50,
        "concurrency": 50,
        "p95SuccessfulMsWorstRound": 123.4,
        "rounds": [{"p95AllMs": 123.4}, {"p95AllMs": 2000}],
        "benchmarkComplete": True,
        "deterministicExplainAndSnapshot": True,
        "snapshotIdStableOnIdempotentReplay": True,
        "uniqueFencingTokens": True,
        "noOverbooking": True,
        "fiveNodeAC05": "not_evaluated",
    }
    output = tmp_path / "benchmark.xml"
    write_junit(output, report)
    text = output.read_text(encoding="utf-8")
    assert 'failures="0"' in text
    assert 'name="fiveNodeAC05" value="not_evaluated"' in text

    report["deterministicExplainAndSnapshot"] = None
    write_junit(output, report)
    assert 'failures="1"' in output.read_text(encoding="utf-8")
    report["deterministicExplainAndSnapshot"] = True
    report["rounds"][1]["p95AllMs"] = 2000.0001
    write_junit(output, report)
    assert 'failures="1"' in output.read_text(encoding="utf-8")


def test_one_round_marks_repeatability_unmeasured_without_junit_failure(tmp_path: Path):
    first = RoundEvidence(
        "round-1",
        1,
        1,
        1,
        0,
        10.0,
        10.0,
        None,
        10.0,
        ("snapshot",),
        ("node",),
        (("snapshot", "node"),),
        ("fence",),
        (),
        None,
        {},
        {},
        (),
    )
    report = summarize(
        first,
        None,
        topology="preliminary",
        code_sha="abc",
        active_after_first={"cpu": 1},
        active_after_rounds=[{"cpu": 1}],
        expected_active_rounds=[{"cpu": 1}],
        snapshot_replay_stable=None,
        rounds_requested=1,
    )
    assert report["secondRoundStatus"] == "not_requested"
    assert report["deterministicExplainAndSnapshot"] is None
    output = tmp_path / "one-round.xml"
    write_junit(output, report)
    assert 'failures="0"' in output.read_text(encoding="utf-8")


def test_round_keeps_success_and_failure_latency_evidence():
    wave_starts = []

    def reserve(index):
        if index == 2:
            error = RuntimeError("synthetic")
            error.code = "RES-0003"
            error.status = 503
            error.retryable = True
            cause = RuntimeError("lock timeout")
            cause.sqlstate = "55P03"
            error.__cause__ = cause
            raise error
        return {
            "placement": {"snapshotId": f"snap-{index}", "nodeId": "nod_test"},
            "leases": [{"fencingToken": f"epoch:{index}"}],
        }

    evidence, samples = run_round(
        name="test",
        request_count=4,
        concurrency=4,
        reserve=reserve,
        on_wave_start=lambda: wave_starts.append("started"),
    )
    assert wave_starts == ["started"]
    assert evidence.success_count == 3
    assert evidence.failure_count == 1
    assert evidence.failure_request_indexes == (2,)
    assert evidence.errors_by_code == {"RES-0003": 1}
    assert evidence.errors_by_sqlstate == {"55P03": 1}
    assert evidence.first_failure_completion_order is not None
    assert len(samples) == 4
    assert min(sample.arrival_offset_ms for sample in samples) >= 0
    assert max(sample.completion_offset_ms for sample in samples) >= max(
        sample.arrival_offset_ms for sample in samples
    )
    failed = next(sample for sample in samples if sample.error_code)
    assert failed.error_status == 503 and failed.error_retryable is True
    assert failed.cause_type == "RuntimeError" and failed.sqlstate == "55P03"
    assert failed.timeout_kind == "lock_timeout"
