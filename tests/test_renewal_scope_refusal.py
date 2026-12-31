"""A refused scope command leaves its fixed reason in the log and never other text."""
import os
from pathlib import Path
import sys

import pytest

import renewal_scope_refusal as refusal

ROOT = Path(__file__).resolve().parents[1]
COMMAND = '''import json, sys
from node_transition_approval import require
assert "--apply" not in sys.argv and "--receipt" not in sys.argv and "--reason" not in sys.argv
try:
    require(REASON is None, REASON)
except ValueError:
    print('{"refused":"DEPARTURE_OR_BATCH_DIFFERS"}')
    raise SystemExit(2)
'''


@pytest.mark.parametrize("reason,expected", [
    ("active withdrawal transaction required", "active withdrawal transaction required"),
    ("synthetic private value", "text not public"),
    (None, "check repeated without a guard refusal"),
])
def test_refusal_names_only_public_sentences(tmp_path, capfd, reason, expected):
    tools = tmp_path / "tools"
    tools.mkdir()
    (tmp_path / "deploy/lan").mkdir(parents=True)
    for name in ("node_transition_approval.py", "node_departure_receipt.py"):
        (tools / name).write_bytes((ROOT / "tools" / name).read_bytes())
    program = tools / refusal.NAME
    value = "None" if reason is None else "'%s' + '%s'" % (reason[:9], reason[9:])
    program.write_text(COMMAND.replace("REASON", "(" + value + ")"), encoding="utf-8")
    argv = ["--node", "n", "--apply", "--confirm", "c", "--reason", "renew", "--receipt", tmp_path / "receipt"]
    refusal.report(program, argv, b'{"refused":"DEPARTURE_OR_BATCH_DIFFERS"}', dict(os.environ))
    assert capfd.readouterr().err == "joined-refusal scope apply DEPARTURE_OR_BATCH_DIFFERS: " + expected + "\n"
    refusal.report(program, ["--check"], b"unexpected private text", dict(os.environ))
    assert capfd.readouterr().err == "joined-refusal scope check no answer: " + expected + "\n"


def test_repeated_command_can_only_check(tmp_path, monkeypatch):
    program = tmp_path / refusal.NAME
    program.write_text("raise AssertionError('must not run')", encoding="utf-8")
    monkeypatch.setattr(sys, "argv", ["wrapper", str(program), "--apply"])
    with pytest.raises(ValueError, match="read-only"):
        refusal.main()
