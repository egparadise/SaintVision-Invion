"""Observe only the disposable fixture's exit and startup classification."""
import json
import time
from test_lan_storage_install import installation, start, storage


def test_immediate(installation):
    a = installation
    assert start(a).returncode == 0
    name = a["name"]
    storage.docker("stop", name)
    for i in range(10):
        storage.docker("start", name)
        t0 = time.monotonic()
        storage.docker("stop", name)
        elapsed = round(time.monotonic() - t0, 4)
        state = json.loads(storage.docker("inspect", name))[0]["State"]
        logs = storage.docker("logs", "--since", state["StartedAt"], name)
        print("immediate", i, "seconds", elapsed, state["Status"], state["ExitCode"],
              "oom", state["OOMKilled"], "receipt", b'"storagePolicy"' in logs, flush=True)
        assert (state["Status"], state["ExitCode"], state["OOMKilled"]) == ("exited", 0, False)
