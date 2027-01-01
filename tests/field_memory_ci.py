"""Read two receipts on a disposable Windows runner without exposing memory amounts."""
import json
import os
import subprocess
import sys
import tempfile
import time
from datetime import datetime
from pathlib import Path

assert os.environ["RUNNER_ENVIRONMENT"] == "github-hosted" and sys.platform == "win32"
with tempfile.TemporaryDirectory() as folder:
    out = Path(folder)/"pc5.json"
    child = subprocess.Popen([sys.executable,"-I","tools/pc5_load_memory.py",
                             "--run-id","fixture","--output",str(out),"--valid-seconds","12"])
    stamps = set()
    try:
        for step in range(100):
            time.sleep(0.1)
            assert child.poll() is None
            if not out.is_file():
                continue
            row = json.loads(out.read_bytes())
            stamp = datetime.fromisoformat(row["observedAt"])
            assert row["runId"] == "fixture" and row["pc5MemoryFreeMiB"] >= 0
            assert row["pc5MemoryBelow512Seconds"] >= 0
            assert (datetime.fromisoformat(row["validUntil"]) - stamp).total_seconds() == 12
            stamps.add(stamp)
            if len(stamps) == 2:
                break
        assert len(stamps) == 2
        print("Two distinct Windows memory receipts checked")
    finally:
        child.terminate()
        child.wait(timeout=10)
