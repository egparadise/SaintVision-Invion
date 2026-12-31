"""Scope checks for disposable interruption captures; no operating DB or keys."""
import json
from pathlib import Path
import sys
from uuid import uuid4

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
from five_fleet_first_record import FixtureGuardRefusal, capture_attempts
from node_transition_approval import digest


@pytest.mark.parametrize("failures,marker,expected", [
    (["INTERVENING_WAL"] * 2, False, True),
    (["DURING_SCAN_CHANGE"], False, False),
    (["HANDOFF_CHANGED"], False, False),
    (["HANDOFF_CHANGED"], True, False),
    (["HANDOFF_CHANGED"], False, True),
    (["INTERVENING_WAL"] * 3, False, False),
    (["INTERVENING_WAL"], True, False),
    (["DATA_CHANGED"], False, False),
])
def test_capture_boundaries(tmp_path, monkeypatch, failures, marker, expected):
    state = tmp_path / "first-record"
    (state / "attempts").mkdir(parents=True)
    inventory = tmp_path / "first-release-inventories"
    inventory.mkdir()
    operation = str(uuid4())
    pin = inventory / (operation + ".sha256")
    (tmp_path / "approval.json").write_text(json.dumps({"operation": operation}))
    messages = tmp_path / "summary"
    monkeypatch.setenv("TRANSITION_ADMISSION_LOG", str(messages))
    captures = []

    def capture():
        contents = str(uuid4()).encode()
        captures.append(contents)
        folder = tmp_path / "recovery"
        folder.mkdir()
        (folder / "backup.json").write_bytes(contents)
        with pin.open("x") as out:
            out.write(digest(contents))

    def execute(action, *args):
        if action != "insert" or len(captures) > len(failures):
            return
        if marker:
            (state / "attempts" / operation).touch()
        raise FixtureGuardRefusal(action, failures[len(captures) - 1])

    def run():
        review = (lambda _: None) if expected or marker else None
        capture_attempts(state, tmp_path, tmp_path, tmp_path, execute, capture, 3, review=review)

    if expected:
        run()
    else:
        with pytest.raises(FixtureGuardRefusal):
            run()
    assert len(captures) == len(failures) + int(expected)
    for number, contents in enumerate(captures[:-1], 1):
        attempt = state / f"capture-{number}"
        assert (attempt / "recovery" / "backup.json").read_bytes() == contents
        assert (attempt / "inventory.sha256").read_text() == digest(contents)
    lines = messages.read_text().splitlines()
    assert len(lines) == len(captures)
    assert sum("outcome=REFUSED" in line for line in lines) == len(failures)
    assert sum("outcome=RECORDED" in line for line in lines) == int(expected)


@pytest.mark.parametrize(("action", "code"), [
    ("baseline", "DURING_SCAN_CHANGE"), ("seal", "DURING_SCAN_CHANGE"),
    ("insert", "DURING_SCAN_CHANGE"), ("insert", "HANDOFF_CHANGED"),
])
def test_new_capture_discards_every_stage(tmp_path, action, code):
    state = tmp_path / "state"
    (state / "attempts").mkdir(parents=True)
    seen = []
    reviews = []

    def execute(step, *args):
        seen.append(step)
        if step == action:
            raise FixtureGuardRefusal(step, code)

    with pytest.raises(FixtureGuardRefusal):
        capture_attempts(state, tmp_path, tmp_path, tmp_path, execute,
                         lambda: seen.append("dump"), 3, review=reviews.append)
    stages = ["baseline", "dump", "seal", "insert"]
    assert seen == stages[:stages.index(action)+1] * 3
    assert reviews == [state / "capture-1", state / "capture-2"]


def test_flush_wait_is_bounded_and_keeps_original_end(monkeypatch):
    from types import SimpleNamespace
    import node_first_record_command as command

    clock = [0.0]
    def advance(delay):
        clock[0] += delay
    monkeypatch.setattr(command, "time", SimpleNamespace(monotonic=lambda: clock[0], sleep=advance))

    def execute(query, params):
        assert query.startswith("SELECT pg_current_wal_flush_lsn()") and params == ("0/AC",)
        return SimpleNamespace(fetchone=lambda: (clock[0] >= threshold,))
    inspector = SimpleNamespace(execute=execute)
    threshold = 0.125
    assert command.wait_for_flush(inspector, "0/AC")
    assert threshold <= clock[0] < 0.2
    clock[0] = 0
    threshold = 2.01
    assert not command.wait_for_flush(inspector, "0/AC")
    assert clock[0] == 2


def test_refusal_diagnostics_preserve_scan_interval(monkeypatch, capsys):
    import first_record_wal_diagnostics as diagnostic
    import node_first_record_command as command
    import node_restore_guard as guard

    def fence(pos):
        return [], pos, True

    def run():
        fence("0/10")
        fence("0/20")
        state = dict(db=[], generation=1, tables={}, wal="0/10")
        guard.compare(state, state)
        return 1

    monkeypatch.setattr(guard, "_fence_for", fence)
    monkeypatch.setattr(command, "main", run)
    assert diagnostic.run_cli() == 1
    assert capsys.readouterr().err.strip() == "wal-window 0/10 0/20"
