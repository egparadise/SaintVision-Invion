"""Observe only the disposable fixture's exit and startup classification."""
import json
from test_lan_storage_install import installation, start, storage


def test_immediate(installation):
    a = installation
    assert start(a).returncode == 0
    name = a["name"]
    storage.docker("stop", name)
    for i in range(10):
        storage.docker("start", name)
        storage.docker("stop", name)
        state = json.loads(storage.docker("inspect", name))[0]["State"]
        logs = storage.docker("logs", "--since", state["StartedAt"], name)
        print("immediate", i, state["Status"], state["ExitCode"],
              "oom", state["OOMKilled"], "receipt", b'"storagePolicy"' in logs)
