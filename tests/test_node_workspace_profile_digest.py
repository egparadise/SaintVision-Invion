from pathlib import Path
import sys
import pytest
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
from node_workspace_profile_digest import fingerprint

def test_public_projection_is_order_stable_and_destination_bound():
    first = dict(version="fx", images=["sha256:" + "b"*64, "sha256:" + "a"*64], executables=["/task"])
    second = {**first, "max_cpu_millis": 500}
    baseline = fingerprint(dict(default=first, destinations=[first, second]))
    assert baseline == fingerprint(dict(default={**first,"images":["sha256:" + "a"*64, "sha256:" + "b"*64]}, destinations=[first, second]))
    assert baseline != fingerprint(dict(default=first, destinations=[second, first]))
    assert baseline != fingerprint(dict(default=second, destinations=[first, second]))

def test_whole_config_rejected():
    with pytest.raises(ValueError, match="only the workspace"):
        fingerprint({"workspace": {"profile": {}}, "identity": {}})


def test_changed_cp_profile_stops_transition():
    from node_workspace_profile_digest import check
    baseline = dict(default=dict(version="fx", images=["sha256:" + "a"*64], executables=["/task"]), destinations=[])
    expected = fingerprint(baseline)
    assert check(baseline, expected) == expected
    baseline["default"]["allow_terminal"] = True
    with pytest.raises(ValueError, match="stop transition"):
        check(baseline, expected)

@pytest.mark.parametrize("overrides", [
    {"images": ["unversioned"]},
    {"executables": ["relative"]},
    {"max_cpu_millis": True},
    {"max_memory_bytes": -1},
    {"allow_terminal": "false"},
    {"renewable": "true"},
    {"version": {"unexpected": True}},
])
def test_invalid_runtime_profile_rejected(overrides):
    valid = dict(version="fx", images=["sha256:" + "a"*64], executables=["/job"])
    with pytest.raises(ValueError):
        fingerprint(dict(default=valid, destinations=[dict(valid, **overrides)]))


def test_pc3_training_profile_binds_terminal_and_renewal():
    import json
    from node_workspace_profile_digest import check

    path = Path(__file__).resolve().parents[1] / "deploy/release/training-profile.example.json"
    training = json.loads(path.read_text(encoding="utf-8"))
    assert training["allow_terminal"] is True and training["renewable"] is True
    training["images"] = ["sha256:" + "c" * 64]
    short = dict(version="short", images=training["images"], executables=["/task"], max_timeout_seconds=15)
    baseline = fingerprint(dict(default=short, destinations=[training]))
    for flag in ("allow_terminal", "renewable"):
        changed = dict(training, **{flag: False})
        with pytest.raises(ValueError, match="stop transition"):
            check(dict(default=short, destinations=[changed]), baseline)
