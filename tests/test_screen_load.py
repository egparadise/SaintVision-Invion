"""Offline boundaries for the separately approved ten-running screen observer."""
import json
from types import SimpleNamespace

import pytest

from tools import screen_load as screen
from test_run_five_node_release_load import reduced_manifest


@pytest.mark.parametrize("delta", [0, .01])
def test_reference_nearest_rank_is_not_acceptance(delta):
    expected = {kind: 20 for kind in screen.TARGETS}
    rows = [dict(kind=kind, referenceMs=limit + delta + i - 18)
            for kind, limit in screen.TARGETS.items() for i in range(20)]
    result = screen.summarize(rows, expected, True)
    assert [r["targetMs"] for r in result.values()] == [300, 200, 5000]
    for kind, metric in result.items():
        assert metric["referenceP95Ms"] == metric["targetMs"] + delta
        assert metric["referenceAboveTarget"] is bool(delta)
        assert metric["status"] == ("COLLECTED" if kind == "read" else "UNMEASURED")
    assert all(r["status"] == "UNMEASURED" for r in screen.summarize(rows, expected, False).values())
    del rows[0]["referenceMs"]
    assert screen.summarize(rows, expected, True)["read"]["status"] == "UNMEASURED"


@pytest.mark.parametrize("value", [-1, float("inf"), float("nan")])
def test_bad_clock_samples(value):
    with pytest.raises(screen.plan.ManifestError):
        screen.summarize([dict(kind="read", referenceMs=value)], dict.fromkeys(screen.TARGETS, 1), True)


def test_replayed_state_never_triggers_ready():
    seq = iter([7, 8])
    probe = SimpleNamespace(server_ms=lambda: 90,
                            event=lambda rid: dict(state="draft", sequence=next(seq)))
    http = SimpleNamespace(tokens=SimpleNamespace(current=lambda: "synthetic"))
    page = SimpleNamespace(evaluate=lambda *_: 100)
    with pytest.raises(screen.plan.ManifestError, match="premature"):
        screen.observe_event(page, probe, http, "/", "draft", lambda: None, pytest.fail, 0)


def test_no_screen_approval_never_enters_general_load(tmp_path, monkeypatch):
    manifest = tmp_path/"manifest.json"
    output = tmp_path/"result.json"
    journal = tmp_path/"journal"
    source = reduced_manifest()
    source["screen"] = {}
    manifest.write_text(json.dumps(source))
    monkeypatch.setattr(screen.plan, "execute", lambda *_a, **_kw: pytest.fail("unexpected execution"))
    args = ["--manifest", str(manifest), "--output", str(output)]
    assert screen.plan.main(args) == 3
    assert json.loads(output.read_text())["reason"] == "PLAN_ONLY"
    args.extend(["--execute", "--approval-file", str(tmp_path/"missing"),
                 "--approval-public-key", str(tmp_path/"pub"), "--journal", str(journal),
                 "--confirm-run", source["runId"]])
    for mode in ([], ["--screen-field", str(tmp_path)],
                 ["--screen-field", str(tmp_path), "--placement-field", str(tmp_path)]):
        assert screen.plan.main(args + mode) == 3
        assert json.loads(output.read_text())["status"] == "UNMEASURED"
        assert not journal.exists()
