"""Short hosted diagnostics only. These cases never represent PC5 field evidence."""
import json
import subprocess
from pathlib import Path

import pytest


def test_pc5_scheduled_task_lifecycle():
    result = subprocess.run(
        ["pwsh", "-NoProfile", "-NonInteractive", "-File", "tests/pc5_observer_task.ps1"],
        stdout=subprocess.PIPE, text=True, encoding="utf-8", errors="replace", check=True,
    )
    assert "Diagnostic only. Task lifecycle and simulated reboot passed." in result.stdout


@pytest.mark.parametrize("count", [143, 144, 145])
def test_pc5_synthetic_interval_count(tmp_path, monkeypatch, count):
    from tools import pc5_observer_task as task

    def simulate(args):
        progress = Path(args[args.index("--progress-log") + 1])
        progress.write_text("synthetic\n" * count)
        return 0

    def check(samples, progress):
        n = len(progress.read_text().splitlines())
        return dict(verified=True, progressRecords=n, expectedIntervals=n, verifiedIntervals=n)

    monkeypatch.setattr(task.observer, "main", simulate)
    monkeypatch.setattr(task.observer, "verify_progress", check)
    code = task.observe(tmp_path, {"candidate": "0" * 40})
    result = json.loads((tmp_path / "status.json").read_text())
    assert code == (0 if count == 144 else 3)
    assert result["state"] == ("Passed" if count == 144 else "Incomplete")
