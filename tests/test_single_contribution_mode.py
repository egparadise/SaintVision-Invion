"""Enrollment and activation can only start under the PC3 tenant mode lock."""
from contextlib import contextmanager, nullcontext
from pathlib import Path
from types import SimpleNamespace

import pytest


@pytest.fixture
def host(monkeypatch):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1] / "tools"))
    import node_contribution_enrollment as host
    import provision_node_execution as provision
    monkeypatch.setattr(provision, "installer", lambda *_: None)
    return host


class Mode:
    def __init__(self, row):
        self.row = row
        self.held = False
        self.checked = False

    @contextmanager
    def transaction(self):
        self.held = True
        try:
            yield
        finally:
            self.held = False

    def cursor(self, **kwargs):
        return nullcontext(self)

    def execute(self, sql, params):
        assert self.held
        if "set_config" in sql:
            assert params == ("tenant",)
        elif "lock_approval_mode" in sql:
            assert params == ("tenant",)
            self.checked = True
            if isinstance(self.row, Exception):
                raise self.row
            return SimpleNamespace(fetchone=lambda: self.row)
        else:
            raise AssertionError("unexpected business change or lock")


@pytest.mark.parametrize("row", [
    dict(mode="single-operator", version=1), dict(mode="unknown", version=1),
    dict(mode="independent-two", version=True), None, PermissionError("private"),
])
def test_refusal_before_enrollment_or_owner_call(host, row, monkeypatch):
    conn = Mode(row)
    target = dict(tenant="tenant", node="node")
    monkeypatch.setattr(host, "activate_owner", lambda *_: pytest.fail("activation reached"))
    reason = "single-operator" if row and isinstance(row, dict) and row["mode"] == "single-operator" else "unavailable"
    with conn.transaction(), pytest.raises(host.ContributionModeRefused, match=reason):
        host.registration(conn, target, "folder")
    with pytest.raises(host.ContributionModeRefused, match=reason):
        host.activate_pending(conn, dict(host=target), None)
    assert conn.checked and not conn.held


@pytest.mark.parametrize("version", [0, 2])
def test_owner_activation_while_independent_mode_locked(host, version, monkeypatch):
    conn = Mode(dict(mode="independent-two", version=version))
    calls = []
    monkeypatch.setattr(host, "activate_owner", lambda *_: calls.append((conn.held, conn.checked)))
    host.activate_pending(conn, dict(host=dict(tenant="tenant")), None)
    assert calls == [(True, True)] and not conn.held


@pytest.mark.parametrize("action", ["check", "rollback"])
def test_history_and_protection_do_not_require_new_authority(host, action, monkeypatch):
    import provision_node_execution as provision

    class ReachedVerification(Exception):
        pass

    def verify(*args):
        raise ReachedVerification

    monkeypatch.setattr(provision, "channel", verify)
    monkeypatch.setattr(host, "require_independent", lambda *_: pytest.fail("new authority required"))
    monkeypatch.setattr("node_work_preflight.check_pending_work", lambda *_: None)
    cur = SimpleNamespace(execute=lambda *_: SimpleNamespace(fetchone=lambda: {"ok": True, "tab": None}
                          if "pg_try" in _[0] or "to_regclass" in _[0] else None))
    with pytest.raises(ReachedVerification):
        host.registration(cur, dict(tenant="tenant", node="node", epoch="epoch"), None,
                          checking=action == "check", restoring=action == "rollback")


def test_owner_timeout_ends_mode_lock_and_does_not_retry(host, monkeypatch):
    conn = Mode(dict(mode="independent-two", version=0))
    calls = []

    def timeout(*_):
        assert conn.checked and conn.held
        calls.append("activation")
        raise TimeoutError

    monkeypatch.setattr(host, "activate_owner", timeout)
    plan = dict(host=dict(tenant="tenant"))
    with pytest.raises(TimeoutError):
        host.activate_pending(conn, plan, None)
    assert not conn.held and calls == ["activation"]
    conn.row = dict(mode="single-operator", version=1)
    with pytest.raises(host.ContributionModeRefused, match="single-operator"):
        host.activate_pending(conn, plan, None)
    assert not conn.held and calls == ["activation"]
