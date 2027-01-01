"""Failure boundaries for the companion target. PG16 tests also exercise both full documents."""

from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from uuid import uuid4

import pytest

import node_approval_server as server
import node_founding_status as status
import node_founding_legacy as legacy
from node_authority import SINGLE, canonical
from node_transition_approval import digest


def fixture_target(tmp_path, monkeypatch):
    now = datetime.now(timezone.utc)
    old_plan = canonical(dict(expires=(now + timedelta(hours=1)).isoformat()))
    common = dict(tenant=str(uuid4()), epoch=str(uuid4()), caDigest="a" * 64, signerSpki="b" * 64)
    old = dict(
        **common,
        operation=str(uuid4()),
        planDigest=digest(old_plan),
        predecessor=None,
        expires=(now - timedelta(seconds=1)).isoformat(),
    )
    home = tmp_path / "founding" / old["operation"]
    home.mkdir(parents=True)
    (home / "plan.json").write_bytes(old_plan)
    plan = dict(
        **common,
        purpose="saintvision/node-fleet-founding/issuance/v1",
        operation=str(uuid4()),
        approvalMode=SINGLE,
        approvalModeVersion=1,
        expires=(now + timedelta(hours=1)).isoformat(),
    )
    monkeypatch.setattr(server, "secure", lambda path: path)
    monkeypatch.setattr(server, "db_time", lambda c: now)
    monkeypatch.setattr(legacy, "snapshot", lambda *args: [])
    monkeypatch.setattr(legacy, "pins", lambda rows: [])
    return old, plan, now


@pytest.mark.parametrize(
    "case",
    [
        "missing",
        "multiple",
        "prepared",
        "other",
        "invalid",
        "live",
        "changed_plan",
        "expired_new",
        "two",
        "used",
    ],
)
def test_refuse_before_publication(tmp_path, monkeypatch, case):
    old, plan, now = fixture_target(tmp_path, monkeypatch)
    if case == "live":
        old["expires"] = (now + timedelta(minutes=1)).isoformat()
        (tmp_path / "founding" / old["operation"] / "plan.json").write_bytes(
            canonical(dict(expires=old["expires"], approvalMode="independent-two"))
        )
        old["planDigest"] = digest((tmp_path / "founding" / old["operation"] / "plan.json").read_bytes())
    if case == "changed_plan":
        old["planDigest"] = "f" * 64
    if case == "expired_new":
        plan["expires"] = now.isoformat()
    if case == "two":
        plan["approvalMode"] = "independent-two"
    previous = canonical(old)
    rows = [(previous, "switched")]
    rows = {
        "missing": [],
        "multiple": rows * 2,
        "prepared": [(previous, "prepared")],
        "other": [(b"{}", "switched")],
    }.get(case, rows)

    class Snapshot:
        checked = False

        def execute(self, sql, *args):
            assert self.checked
            if "JOIN sv_transition.operations" in sql:
                return SimpleNamespace(fetchall=lambda: rows)
            assert case == "used" and "SELECT 1 FROM sv_transition.operations" in sql
            return SimpleNamespace(fetchone=lambda: (1,))

    def inspect(conn, raw, expected, trust):
        assert (raw, expected, trust) == (previous, "switched", tmp_path)
        conn.checked = True
        return {"ok": case != "invalid"}

    monkeypatch.setattr(status, "inspect", inspect)
    db = Snapshot()
    with pytest.raises(ValueError):
        server.verified_target(db, previous, canonical(plan), tmp_path)
    assert db.checked


def test_target_failure_is_generic(monkeypatch, capsys):
    if server.os.name == "nt":
        monkeypatch.setitem(server.sys.modules, "fcntl", SimpleNamespace())
    monkeypatch.setattr(server.os, "geteuid", lambda: 0, raising=False)
    monkeypatch.setattr(
        server.sys,
        "argv",
        ["tool", "target", "--approval", "a", "--document", "b", "--dsn-file", "c", "--out", "d"],
    )

    def fail(*args):
        raise RuntimeError("private database details")

    monkeypatch.setattr(server, "make_target", fail)
    with pytest.raises(SystemExit) as exc:
        server.main()
    assert str(exc.value).startswith("APPROVAL_TARGET_BLOCKED")
    assert "private" not in str(exc.value)
    assert capsys.readouterr() == ("", "")
