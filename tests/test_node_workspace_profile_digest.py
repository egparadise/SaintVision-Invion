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


def test_existing_short_projection_keeps_pre_terminal_digest():
    # Golden output from e0c0b188, with both optional flags omitted.
    short = dict(version="short", images=["sha256:" + "c"*64], executables=["/task"], max_timeout_seconds=15)
    assert fingerprint(dict(default=short, destinations=[short])) == (
        "3047769e4b9bcf84a48bca111e9b6b100b5fb18d04a803c00f4b387e1cafcf72"
    )


def test_training_projection_preserves_worker_profile_version():
    import json
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
    from inv.sandbox import SandboxProfile
    from inv.sessions import RenewalAuthority
    from node_workspace_profile_digest import profile

    path = Path(__file__).resolve().parents[1] / "deploy/release/training-profile.example.json"
    spec = json.loads(path.read_text(encoding="utf-8"))
    spec["images"] = ["sha256:" + "a" * 64]
    projected = profile(spec)
    runtime = SandboxProfile(**dict(spec, images=frozenset(spec["images"]), executables=frozenset(spec["executables"])))
    assert runtime.allow_terminal and runtime.renewable
    assert projected["version"] == runtime.version == "training:renewable:2"
    worker = RenewalAuthority((Ed25519PrivateKey.generate(),), frozenset({"policy"}), frozenset({runtime.version}))
    assert worker.covers(dict(policy_version="policy", profile_version=projected["version"]))
    assert not worker.covers(dict(policy_version="policy", profile_version="training:renewable:1"))
