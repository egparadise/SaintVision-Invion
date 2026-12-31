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
        capture_attempts(state, tmp_path, tmp_path, tmp_path, execute, capture, 3)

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


@pytest.mark.parametrize("action", ["baseline", "seal", "insert"])
def test_new_capture_discards_every_stage(tmp_path, action):
    state = tmp_path / "state"
    (state / "attempts").mkdir(parents=True)
    seen = []
    reviews = []

    def execute(step, *args):
        seen.append(step)
        if step == action:
            raise FixtureGuardRefusal(step, "DURING_SCAN_CHANGE")

    with pytest.raises(FixtureGuardRefusal):
        capture_attempts(state, tmp_path, tmp_path, tmp_path, execute,
                         lambda: seen.append("dump"), 3, review=reviews.append)
    stages = ["baseline", "dump", "seal", "insert"]
    assert seen == stages[:stages.index(action)+1] * 3
    assert reviews == [state / "capture-1", state / "capture-2"]
