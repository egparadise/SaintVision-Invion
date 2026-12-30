"""Only the newest finished desktop-browser run counts, and only when it succeeded on this commit."""
import io
import json
from pathlib import Path
import sys

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from tools import select_web_smoke_run as tool  # noqa: E402

SHA = "a" * 40


def run(number, conclusion="success", status="completed", sha=SHA):
    return {"databaseId": number, "headSha": sha, "status": status, "conclusion": conclusion, "createdAt": f"2027-01-01T00:00:{number:02d}Z"}


@pytest.mark.parametrize(("runs", "expected"), [
    ([], None), ([run(1)], 1), ([run(1), run(2)], 2), ([run(2), run(1)], 2),
    # The lane uploads its report before a later check can fail, so a failed run has a report too.
    ([run(1, "failure")], None), ([run(1), run(2, "failure")], None), ([run(1), run(2, "cancelled")], None), ([run(1), run(2, "timed_out")], None),
    ([run(1, "failure"), run(2)], 2),
    ([run(1), run(2, "", "in_progress")], 1), ([run(1, "", "queued")], None),
    ([run(1, sha="b" * 40)], None), ([run(1, sha=SHA[:12])], None), ([run(1), run(2, sha="b" * 40)], 1), ([run(1), run(2, "failure", sha="b" * 40)], 1),
])
def test_selection(runs, expected, monkeypatch, capsys):
    assert tool.select(runs, SHA) == expected
    monkeypatch.setattr(sys, "stdin", io.StringIO(json.dumps(runs)))
    assert tool.main([SHA]) == 0
    assert capsys.readouterr().out.strip() == ("" if expected is None else str(expected))


@pytest.mark.parametrize("argv", [[], [SHA[:12]], [SHA, SHA]])
def test_a_partial_commit_is_refused(argv):
    assert tool.main(argv) == 2


def test_the_workflow_downloads_only_what_the_selection_named():
    text = (ROOT / ".github/workflows/s12-acceptance-evidence.yml").read_text(encoding="utf-8")
    chosen = text.index('run=$(python3 tools/select_web_smoke_run.py "$SOURCE_HEAD_SHA" < runs.json)')
    assert chosen < text.index('if [ -n "$run" ] && gh run download "$run" -n desktop-browser-safe-evidence')
    assert text.count("gh run download") == 1 and "status,conclusion,createdAt" in text
