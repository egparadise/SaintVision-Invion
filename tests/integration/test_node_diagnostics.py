"""The synthetic Node failure diagnostics: masked, bounded and attached only on failure.

No PostgreSQL, Docker or Node binary: the Docker calls are replaced and the daemon is
a stand-in object. Every secret below is synthetic and assembled at run time.
"""

import base64
import importlib.util
import json
from pathlib import Path
from types import SimpleNamespace

import node_diagnostics

HERE = Path(__file__).resolve().parent

KEY_BODY = "MIIEv" + "Q" * 60 + "abc123XYZ" * 6
# Synthetic armour, assembled so secret scanners do not mistake the fixture for a key.
LABEL = " ".join(("PRIVATE", "KEY"))
PEM = f"-----BEGIN {LABEL}-----\n{KEY_BODY}\n-----END {LABEL}-----"
JWT = "eyJhbGciOiJ" + "IUzI1NiJ9" + ".eyJzdWIiOiJzeW50aGV0aWMifQ.c2lnbmF0dXJl"
FINGERPRINT = "ab" * 32
ENCODED = "Zm9vYmFy" * 4 + "Q1w2E3r4T5y6"


def test_mask_removes_secrets_and_real_addresses():
    text = "\n".join(
        [
            PEM,
            "Authorization: Bearer " + JWT,
            "password=" + "s3cret-value",
            "token " + "plain-token-value",
            "postgresql://inv:" + "pw-value" + "@db.example:5432/x",
            "peer fingerprint " + FINGERPRINT,
            "blob " + ENCODED,
            "dial tcp 192.0.2.44:9443 and 198.51.100.7 and [2001:db8::7]:443",
        ]
    )
    masked = node_diagnostics.mask(text)
    for secret in (KEY_BODY, JWT, "s3cret-value", "plain-token-value", "pw-value",
                   FINGERPRINT, ENCODED, "192.0.2.44", "198.51.100.7", "2001:db8::7"):
        assert secret not in masked, secret
    assert "<pem removed>" in masked and "<address>" in masked


def test_mask_keeps_the_words_that_explain_a_failure():
    text = (
        "NODE-0030 execute failed at 12:30:45 on 127.0.0.1:41234 and [::1]:80, listen 0.0.0.0\n"
        "container 0123456789ab exited 137 after context deadline exceeded\n"
        "/tmp/pytest-of-runner/pytest-3/test_public_run_lock_timeout0/state/journal.jsonl"
    )
    assert node_diagnostics.mask(text) == text
    home = "/".join(("", "home", "example-user", "work", "x"))
    assert node_diagnostics.mask(home) == "/".join(("", "home", "<user>", "work", "x"))


def test_report_is_masked_bounded_and_never_raises(tmp_path, monkeypatch):
    (tmp_path / "state").mkdir()
    (tmp_path / "state" / "cmd-1.journal").write_text("x" * 7, "utf-8")
    stderr = tmp_path / "node-stderr-1.log"
    stderr.write_text("\n".join(["line"] * 500 + ["dial 192.0.2.9 token=" + "abcdef"]), "utf-8")
    calls = []

    def docker(*args):
        calls.append(args)
        if args[0] == "ps":
            return "f" * 64
        if args[0] == "inspect":
            return "status=exited exit=137 oom=false started=x finished=y error="
        return json.dumps({"stdout": base64.b64encode(b"pw=hunter2").decode(), "stderr": "", "truncated": False})

    monkeypatch.setattr(node_diagnostics, "_docker", docker)
    owner = SimpleNamespace(
        daemon=SimpleNamespace(poll=lambda: 1), e=SimpleNamespace(node="node-x"), path=tmp_path
    )
    monkeypatch.setattr(node_diagnostics, "ACTIVE", [(owner, stderr)])
    text = node_diagnostics.report()
    assert "daemon exit code: 1" in text and "exit=137" in text
    assert "cmd-1.journal 7" in text and "earlier lines omitted" in text
    assert "output artifact: bytes {'stdout': 10, 'stderr': 0}" in text
    assert base64.b64encode(b"pw=hunter2").decode() not in text and "hunter2" not in text
    assert "192.0.2.9" not in text and "abcdef" not in text
    assert text.count("\nline") <= node_diagnostics.MAX_LINES
    assert len(text.splitlines()) < node_diagnostics.MAX_LINES + 20
    assert ("ps", "-aq", "--no-trunc", "--filter", "label=ai.saintvision.node=node-x") in calls

    class Broken:
        @property
        def daemon(self):
            raise RuntimeError("boom")

    monkeypatch.setattr(node_diagnostics, "ACTIVE", [(Broken(), stderr)])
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
    monkeypatch.setattr(node_diagnostics, "ACTIVE", [(owner, stderr)])
    assert _run_hook(hook, "call", failed=False).sections == []
    sections = _run_hook(hook, "setup", failed=True).sections
    assert [name for name, _ in sections] == ["synthetic Node diagnostics (masked)"]
    assert "daemon exit code: running" in sections[0][1] and "(empty)" in sections[0][1]
    assert node_diagnostics.ACTIVE
    _run_hook(hook, "teardown", failed=False)
    assert node_diagnostics.ACTIVE == []
    assert _run_hook(hook, "call", failed=True).sections == []


def test_container_log_content_is_never_reported():
    summary = node_diagnostics._log_summary
    assert summary("") == "log empty: no output artifact yet"
    assert summary("docker exit 1: Error response from daemon: x") == "log docker exit 1"
    assert summary("plain text with a secret") == "log 24 characters, not an output artifact; content withheld"
    short = base64.b64encode(b"k=1").decode()
    text = summary(json.dumps({"stdout": short, "stderr": short, "truncated": True}))
    assert short not in text and "'stdout': 3" in text and "'truncated': True" in text
