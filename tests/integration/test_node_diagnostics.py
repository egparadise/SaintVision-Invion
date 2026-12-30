"""The synthetic Node failure diagnostics: no input text, bounded, attached only on failure.

No PostgreSQL, Docker or Node binary: ``docker`` is a stand-in process object and the
daemon a stand-in owner. Every value below is synthetic and assembled at run time.
Each input line carries a unique marker; the report must contain none of them.
"""

import base64
import importlib.util
import io
import json
import re
import subprocess
import sys
import time
from pathlib import Path
from types import SimpleNamespace
from typing import ClassVar

import node_diagnostics
import pytest

HERE = Path(__file__).resolve().parent
GO_SOURCES = HERE.parents[1] / "services" / "node-agent"
MARK = "zqmark"

# Shapes a masking rule could miss; the design does not mask, so all of them must vanish.
LABEL = "PRIVATE" + " KEY"
SAMPLES = [
    f"-----BEGIN {LABEL}-----",
    "MIIEvQ" + "abc123XYZ" * 6,
    '{"access_token":"eyJhbGciOi.' + "eyJzdWIi" + '.c2ln","note":"' + MARK + '01"}',
    "GET /cb?code=" + MARK + "02&session_state=" + MARK + "03",
    "Authorization: Bearer " + MARK + "04opaque",
    "peer " + ":".join(["AB", "CD", "EF", "01", "23", "45", "67", "89"] * 2) + " " + MARK + "05",
    "dial tcp 192.0.2.44:9443 " + MARK + "06",
    "/" + "/".join(("home", "example-user", MARK + "07")),
    "NODE-0042: TLS key pair rejected: open /secret/" + MARK + "08.pem",
    "NODE-0042: Node listen failed " + MARK + "09",
    "NODE-0005: incomplete trusted configuration tenant=" + MARK + "10",
    "NODE-9999: future code " + MARK + "11",
    "panic: runtime error " + MARK + "12",
    "goroutine 1 [running]:",
    "flag provided but not defined: -" + MARK + "13",
    "",
    "plain words nobody predicted " + MARK + "14",
]
STDERR = "\n".join(SAMPLES)


def _leaks(text: str) -> list[str]:
    secrets = [MARK, "eyJ", "Bearer", "192.0.2.44", "example-user", "AB:CD", "MIIEvQ", "BEGIN", "/secret"]
    return [s for s in secrets if s in text]


class FakePopen:
    """Serves the scripted bytes for one Docker subcommand through pipe-like streams."""

    script: ClassVar[dict] = {}
    calls: ClassVar[list] = []
    instances: ClassVar[list] = []

    def __init__(self, args, stdin=None, stdout=None, stderr=None):
        FakePopen.calls.append(tuple(args[1:]))
        FakePopen.instances.append(self)
        out, err, self.code, self.hang = FakePopen.script.get(args[1], (b"", b"", 0, False))
        self.stdout, self.stderr = io.BytesIO(out), io.BytesIO(err)
        self.killed = False
        self.returncode = None

    def poll(self):
        if self.hang and not self.killed:
            return None
        self.returncode = -9 if self.killed else self.code
        return self.returncode

    def wait(self, timeout=None):
        if self.poll() is None:
            raise subprocess.TimeoutExpired("docker", timeout)
        return self.returncode

    def kill(self):
        self.killed = True


@pytest.fixture
def docker(monkeypatch):
    artifact = json.dumps({
        "stdout": base64.b64encode(("pw=" + MARK + "20").encode()).decode(),
        "stderr": "",
        "truncated": False,
        MARK + "21": "x",
    })
    FakePopen.calls = []
    FakePopen.instances = []
    FakePopen.script = {
        "ps": (("f" * 64 + "\nnot-an-id-" + MARK + "22\n").encode(), b"", 0, False),
        "inspect": (json.dumps({
            "Status": "exited", "ExitCode": 137, "OOMKilled": False,
            "StartedAt": "2026-12-30T01:00:00.123456789Z", "FinishedAt": "2026-12-30T01:00:02.623456789Z",
            "Error": "engine said " + MARK + "23",
        }).encode(), b"", 0, False),
        "logs": ((("log line " + MARK + "24\n") * 3 + artifact + "\n").encode(),
                 ("stderr " + MARK + "25\n").encode(), 0, False),
    }
    monkeypatch.setattr(node_diagnostics.subprocess, "Popen", FakePopen)
    return FakePopen


def _owner(tmp_path, code=1):
    state = tmp_path / "state"
    state.mkdir(exist_ok=True)
    (state / (MARK + "30.intent")).write_text("x" * 7, "utf-8")
    (state / (MARK + "31.receipt")).write_text("y" * 3, "utf-8")
    (state / (".quarantine-" + MARK + "32")).write_text("", "utf-8")
    (state / (MARK + "33.unexpected")).write_text("z", "utf-8")
    stderr = tmp_path / "node-stderr-1.log"
    stderr.write_text(STDERR, "utf-8")
    owner = SimpleNamespace(daemon=SimpleNamespace(poll=lambda: code), e=SimpleNamespace(node="node-x"), path=tmp_path)
    return owner, stderr


def test_code_table_matches_the_daemon_sources():
    found = set()
    for path in GO_SOURCES.rglob("*.go"):
        if not path.name.endswith("_test.go"):
            found |= set(re.findall(r'"(NODE-\d{4})', path.read_text("utf-8")))
    assert found and found == set(node_diagnostics.CODES)


def test_report_has_codes_and_counts_but_no_input_text(tmp_path, monkeypatch, docker):
    owner, stderr = _owner(tmp_path)
    monkeypatch.setattr(node_diagnostics, "ACTIVE", [(owner, stderr, 0.0)])
    text = node_diagnostics.report()
    assert _leaks(text) == [], text
    assert "daemon: exited 1" in text
    assert "NODE-0042 (listener) x2" in text and "NODE-0005 (configuration) x1" in text
    assert "unlisted-code lines 1" in text and "go-panic x1" in text and "go-stack x1" in text
    assert "flag-usage x1" in text and "blank x1" in text
    # The PEM line, key body, JSON token, URL, bearer, fingerprint, address, home path and
    # the plain words: nine lines nobody predicted, counted and never shown.
    assert "unknown lines 9" in text
    assert "labelled containers 2, malformed IDs 1" in text
    assert "status=exited exit=137 oom=False ran=2.5s engine-error=present" in text
    assert "output artifact: decoded bytes {'stdout': 11, 'stderr': 0}, flags {'truncated': False}, other keys 1" in text
    assert ".intent 1 files 7 bytes" in text and ".receipt 1 files 3 bytes" in text
    assert "temporary 1 files 0 bytes" in text and "other 1 files 1 bytes" in text
    assert ("ps", "-aq", "--no-trunc", "--filter", "label=ai.saintvision.node=node-x") in docker.calls


def test_summary_for_the_startup_assertion_has_no_input_text(tmp_path):
    line = node_diagnostics.summarize(STDERR.encode())
    assert _leaks(line) == [] and "NODE-0042 (listener) x2" in line and "\n" not in line
    assert node_diagnostics.read_stderr(tmp_path / "missing.log") == b""


def test_every_input_is_capped(tmp_path, monkeypatch, docker):
    monkeypatch.setattr(node_diagnostics, "MAX_INPUT", 4096)
    monkeypatch.setattr(node_diagnostics, "MAX_ENTRIES", 2)
    # A container that keeps writing: the call ends at the cap and the producer is killed.
    docker.script["logs"] = ((MARK + "40 ") * 2000).encode(), b"", 0, True
    owner, stderr = _owner(tmp_path)
    stderr.write_text("x" * 5000 + "\nNODE-0042: TLS key pair rejected", "utf-8")
    monkeypatch.setattr(node_diagnostics, "ACTIVE", [(owner, stderr, 0.0)])
    text = node_diagnostics.report()
    total = stderr.stat().st_size  # The newline is one byte on Linux and two on Windows.
    assert total > 4096 and f"daemon stderr total {total} bytes, last 4096 bytes read" in text and "NODE-0042 (listener) x1" in text
    assert "container 1: log unavailable (over input cap)" in text
    assert [p.killed for c, p in zip(docker.calls, docker.instances) if c[0] == "logs"] == [True]
    assert "(walk stopped at a cap)" in text
    assert _leaks(text) == []


def test_one_deadline_bounds_the_whole_collection(tmp_path, monkeypatch, docker):
    owner, stderr = _owner(tmp_path)
    monkeypatch.setattr(node_diagnostics, "TOTAL_SECONDS", 0.0)
    monkeypatch.setattr(node_diagnostics, "ACTIVE", [(owner, stderr, 0.0), (owner, stderr, 0.0)])
    text = node_diagnostics.report()
    assert docker.calls == []
    assert "[daemon 1] skipped at the deadline" in text and "[daemon 2] skipped at the deadline" in text
    assert "collection stopped at the 0s limit" in text


def test_no_daemon_is_read_after_the_deadline(tmp_path, monkeypatch):
    reads = []

    def slow_tail(path):
        reads.append(path)
        time.sleep(0.025)
        return b"", 0

    monkeypatch.setattr(node_diagnostics, "_tail", slow_tail)
    monkeypatch.setattr(node_diagnostics, "TOTAL_SECONDS", 0.01)
    owner = SimpleNamespace(daemon=None)
    monkeypatch.setattr(node_diagnostics, "ACTIVE", [(owner, tmp_path / f"{i}.log", 0.0) for i in range(3)])
    began = time.monotonic()
    text = node_diagnostics.report()
    assert time.monotonic() - began < 0.5
    assert len(reads) == 1
    assert "[daemon 2] skipped at the deadline" in text and "[daemon 3] skipped at the deadline" in text


def test_a_journal_walk_stops_at_the_deadline(tmp_path):
    state = tmp_path / "state"
    state.mkdir()
    for i in range(5):
        (state / f"{i}.intent").write_text("x", "utf-8")
    assert node_diagnostics._journal(state, time.monotonic() - 1) == "journal directory empty (walk stopped at a cap)"


def test_a_hung_docker_call_is_killed_and_reported(tmp_path, monkeypatch, docker):
    docker.script["ps"] = (b"", b"", 0, True)
    monkeypatch.setattr(node_diagnostics, "CALL_SECONDS", 0.05)
    owner, stderr = _owner(tmp_path)
    monkeypatch.setattr(node_diagnostics, "ACTIVE", [(owner, stderr, 0.0)])
    assert "container list unavailable (timeout)" in node_diagnostics.report()
    assert [p.killed for p in docker.instances] == [True]


def test_missing_docker_and_broken_owner_never_raise(tmp_path, monkeypatch):
    def absent(*args, **kwargs):
        raise FileNotFoundError("docker")

    monkeypatch.setattr(node_diagnostics.subprocess, "Popen", absent)
    owner, stderr = _owner(tmp_path)
    monkeypatch.setattr(node_diagnostics, "ACTIVE", [(owner, stderr, 0.0)])
    assert "container list unavailable (unavailable)" in node_diagnostics.report()

    class Broken:
        @property
        def daemon(self):
            raise RuntimeError(MARK)

    monkeypatch.setattr(node_diagnostics, "ACTIVE", [(Broken(), stderr, 0.0)])
    assert node_diagnostics.report() == "[daemon 1] diagnostics unavailable: RuntimeError"


def _integration_conftest():
    spec = importlib.util.spec_from_file_location("integration_conftest_under_test", HERE / "conftest.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module.pytest_runtest_makereport


def _run_hook(hook, when, failed):
    report = SimpleNamespace(failed=failed, sections=[])
    outcome = SimpleNamespace(get_result=lambda: report)
    generator = hook(item=None, call=SimpleNamespace(when=when))
    next(generator)
    try:
        generator.send(outcome)
    except StopIteration:
        pass
    return report


def test_conftest_attaches_diagnostics_only_to_a_failed_phase(tmp_path, monkeypatch):
    hook = _integration_conftest()
    stderr = tmp_path / "node-stderr-1.log"
    stderr.write_text("", "utf-8")
    owner = SimpleNamespace(daemon=SimpleNamespace(poll=lambda: None), path=tmp_path)
    monkeypatch.setattr(node_diagnostics, "ACTIVE", [(owner, stderr, 0.0)])
    assert _run_hook(hook, "call", failed=False).sections == []
    sections = _run_hook(hook, "setup", failed=True).sections
    assert [name for name, _ in sections] == ["synthetic Node diagnostics (codes and counts only)"]
    assert "daemon: running" in sections[0][1] and "codes: none" in sections[0][1]
    assert node_diagnostics.ACTIVE
    _run_hook(hook, "teardown", failed=False)
    assert node_diagnostics.ACTIVE == []
    assert _run_hook(hook, "call", failed=True).sections == []


def test_a_failing_collector_leaves_the_original_failure_alone(tmp_path, monkeypatch):
    hook = _integration_conftest()
    monkeypatch.setattr(node_diagnostics, "ACTIVE", [(object(), tmp_path / "x.log", 0.0)])

    def explode():
        raise RuntimeError(MARK)

    monkeypatch.setattr(node_diagnostics, "report", explode)
    report = _run_hook(hook, "teardown", failed=True)
    assert report.failed and report.sections == [("synthetic Node diagnostics unavailable", "RuntimeError")]
    assert node_diagnostics.ACTIVE == []


def test_a_grandchild_holding_the_pipe_cannot_outlast_the_deadline(monkeypatch):
    # The direct child exits at once; the process it started keeps stdout open for 5 s.
    grandchild = "import time; time.sleep(5)"
    parent = (
        "import subprocess, sys; "
        f"subprocess.Popen([sys.executable, '-c', {grandchild!r}]); print('started', flush=True)"
    )
    real = subprocess.Popen

    def as_parent(args, **kwargs):
        return real([sys.executable, "-c", parent], **kwargs)

    monkeypatch.setattr(node_diagnostics.subprocess, "Popen", as_parent)
    began = time.monotonic()
    result = node_diagnostics._docker(time.monotonic() + 0.3, "logs", "x")
    assert result.status == "timeout"
    assert time.monotonic() - began < 1.5
