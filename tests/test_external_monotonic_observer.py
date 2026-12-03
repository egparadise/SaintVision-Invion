from __future__ import annotations

import copy
import json
import socket
from pathlib import Path

import pytest

from tests.test_import_ac11_composite_long_soak import FakeGit, _fixture
from tools import external_monotonic_observer as observer
from tools.import_ac11_composite_long_soak import EvidenceImportError, import_report

NS = 1_000_000_000
HOSTS = {
    "PC1": "192.0.2.11",
    "PC2": "192.0.2.12",
    "PC3": "192.0.2.13",
    "PC4": "192.0.2.14",
    "PC5": "192.0.2.15",
}


def _payload(**changes):
    payload = {
        "inventoryRevision": "inventory-five-node-r1",
        "observerHostAlias": "OBS1",
        "targets": [
            {
                "alias": alias,
                "host": host,
                "port": 18447,
                "measurementEligible": alias != "PC5",
                "coLocatedWithControlPlane": alias == "PC5",
            }
            for alias, host in HOSTS.items()
        ],
    }
    payload.update(changes)
    return payload


class FakeClock:
    """Monotonic time that advances only by sleeping; stalls simulate a suspended observer."""

    def __init__(self, stalls=None, wall_step_at=None):
        self.now = 5 * NS
        self.base_wall = 1_798_000_000.0
        self.stalls = dict(stalls or {})  # sleep-call index -> extra seconds lost
        self.calls = 0
        self.wall_step_at = wall_step_at

    def monotonic_ns(self):
        return self.now

    def wall(self):
        step = 2.5 if self.wall_step_at is not None and self.now >= self.wall_step_at * NS else 0.0
        return self.base_wall + self.now / NS + step

    def sleep(self, seconds):
        self.calls += 1
        self.now += round(seconds * NS) + round(self.stalls.get(self.calls, 0) * NS)


def _run(
    tmp_path, *, duration=86_400, cadence=10, stalls=None, probe=None, wall_step_at=None, name="run"
):
    plan = observer.load_plan(_payload(), duration_seconds=duration, cadence_seconds=cadence)
    fake = FakeClock(stalls, wall_step_at)
    clock = observer.Clock(fake.monotonic_ns, fake.wall, fake.sleep)
    path = tmp_path / f"{name}.samples.jsonl"
    observer.Observer(plan, clock, probe or (lambda host, port, timeout: (True, None))).run(path)
    return path, observer.summarize(path)


def _import(summary):
    report, storage, hosted = _fixture()
    report["inventoryRevision"] = summary["inventoryRevision"]
    report["metrics"]["externalObserverCoveragePpm"] = summary["coveragePpm"]
    report["externalObserverReceipt"] = summary["receipt"]
    storage["inventoryRevision"] = summary["inventoryRevision"]
    from tools.import_ac11_composite_long_soak import _canonical_sha

    report["storageReferenceSha256"] = _canonical_sha(storage)
    return import_report(report, storage, hosted, FakeGit())


def test_a_continuous_24h_window_yields_a_receipt_the_importer_accepts(tmp_path):
    path, summary = _run(tmp_path)
    assert summary["complete"] and summary["windowSeconds"] == 86_400
    assert summary["sampleCount"] == 8_640 and summary["gaps"] == []
    assert summary["coveragePpm"] == 1_000_000 and observer.exit_code(summary) == 0
    assert summary["receipt"] == {
        "kind": "external-monotonic-v1",
        "inventoryRevision": "inventory-five-node-r1",
        "coveragePpm": 1_000_000,
        "redacted": True,
    }
    assert (
        summary["registeredNodeCount"],
        summary["cpIndependentWorkerHostCount"],
        summary["cpColocatedNodeCount"],
    ) == (5, 4, 1)
    assert summary["nonDisruptive"] is True and summary["faultInjection"] is False
    assert summary["acceptanceClaim"] is False
    assert _import(summary)["verdict"] == "MEASURED_PASS"


def test_a_suspended_observer_is_a_telemetry_gap_and_fails_the_criterion(tmp_path):
    _, summary = _run(tmp_path, stalls={100: 1_200})  # 20 minutes lost once
    assert [g["class"] for g in summary["gaps"]] == ["TELEMETRY_GAP"]
    assert summary["gaps"][0]["seconds"] >= 1_200
    assert summary["coveragePpm"] < observer.COVERAGE_THRESHOLD_PPM
    assert observer.exit_code(summary) == 1
    envelope = _import(summary)
    assert envelope["verdict"] == "MEASURED_FAIL"


def test_a_gap_within_max_gap_stays_covered(tmp_path):
    _, summary = _run(tmp_path, duration=3_600, stalls={10: 35})
    assert summary["gaps"] == [] and summary["coveragePpm"] == 1_000_000


def test_unreachable_targets_are_reported_per_alias_not_as_coverage_loss(tmp_path):
    def probe(host, port, timeout):
        return (False, "refused") if host == HOSTS["PC3"] else (True, None)

    _, summary = _run(tmp_path, duration=600, probe=probe)
    assert summary["coveragePpm"] == 1_000_000
    assert summary["targets"]["PC3"]["unreachable"] == summary["sampleCount"]
    assert summary["targets"]["PC3"]["longestUnreachableSeconds"] > 0
    assert summary["targets"]["PC2"]["unreachable"] == 0


def test_a_wall_clock_step_is_recorded_against_monotonic_time(tmp_path):
    _, summary = _run(tmp_path, duration=600, wall_step_at=300)
    assert summary["maxWallMinusMonotonicMillis"] >= 2_499


def test_an_incomplete_window_has_no_receipt(tmp_path):
    path, _ = _run(tmp_path, duration=600)
    lines = path.read_text(encoding="utf-8").splitlines()[:-1]
    cut = tmp_path / "cut.samples.jsonl"
    cut.write_text("\n".join(lines) + "\n", encoding="utf-8")
    summary = observer.summarize(cut)
    assert (
        summary["complete"] is False
        and "receipt" not in summary
        and observer.exit_code(summary) == 3
    )


def test_summarize_reproduces_the_run_and_refuses_tampering(tmp_path):
    path, summary = _run(tmp_path, duration=600)
    assert observer.summarize(path) == summary
    records = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]
    swapped = copy.deepcopy(records)
    swapped[3]["sample"]["monoOffsetNs"] = swapped[2]["sample"]["monoOffsetNs"]
    bad = tmp_path / "bad.samples.jsonl"
    bad.write_text("\n".join(json.dumps(r) for r in swapped) + "\n", encoding="utf-8")
    with pytest.raises(observer.ObserverInputError, match="strictly increase"):
        observer.summarize(bad)
    dropped = records[:5] + records[6:]
    bad2 = tmp_path / "bad2.samples.jsonl"
    bad2.write_text("\n".join(json.dumps(r) for r in dropped) + "\n", encoding="utf-8")
    with pytest.raises(observer.ObserverInputError, match="contiguous"):
        observer.summarize(bad2)
    edited = copy.deepcopy(records)
    edited[4]["sample"]["probes"]["PC2"] = {"ok": False, "error": "refused"}
    bad3 = tmp_path / "bad3.samples.jsonl"
    bad3.write_text(
        "\n".join(json.dumps(r, sort_keys=True, separators=(",", ":")) for r in edited) + "\n",
        encoding="utf-8",
    )
    assert observer.summarize(bad3)["samplesSha256"] != summary["samplesSha256"]


def test_written_artefacts_name_targets_by_alias_only(tmp_path):
    path, summary = _run(tmp_path, duration=600)
    text = path.read_text(encoding="utf-8") + json.dumps(summary)
    assert not any(host in text for host in HOSTS.values()) and "18447" not in text


@pytest.mark.parametrize(
    "change, message",
    [
        (lambda p: p["targets"].pop(), "exactly 5"),
        (lambda p: p.update(observerHostAlias="PC2"), "observer cannot be a target"),
        (lambda p: p["targets"][0].update(host="127.0.0.1"), "loopback"),
        (lambda p: p["targets"][0].update(host="localhost"), "loopback"),
        (
            lambda p: p["targets"][0].update(
                coLocatedWithControlPlane=True, measurementEligible=False
            ),
            "4 measurement-eligible",
        ),
        (lambda p: p["targets"][4].update(measurementEligible=True), "contradicts ADR-100"),
        (lambda p: p["targets"][0].update(alias="192.0.2.11"), "alias"),
        (lambda p: p.update(inventoryRevision=""), "inventoryRevision"),
        (lambda p: p["targets"][1].update(port=0), "invalid endpoint"),
        (lambda p: p.update(extra=1), "exactly inventoryRevision"),
    ],
)
def test_plans_that_break_adr100_or_externality_are_refused_without_echoing_endpoints(
    change, message
):
    payload = _payload()
    change(payload)
    with pytest.raises(observer.ObserverInputError, match=message) as caught:
        observer.load_plan(payload)
    assert not any(host in str(caught.value) for host in HOSTS.values())


def test_a_target_on_the_observer_host_is_refused():
    with pytest.raises(observer.ObserverInputError, match="this observer host"):
        observer.load_plan(_payload(), local_addresses=frozenset({HOSTS["PC4"]}))


@pytest.mark.parametrize(
    "knobs",
    [
        {"cadence_seconds": 61},
        {"cadence_seconds": 0},
        {"max_gap_seconds": 5},
        {"max_gap_seconds": 61},
        {"connect_timeout": 10.0},
        {"duration_seconds": 0},
    ],
)
def test_cadence_gap_and_timeout_bounds(knobs):
    with pytest.raises(observer.ObserverInputError):
        observer.load_plan(_payload(), **knobs)


def test_the_tcp_probe_only_connects_and_closes():
    server = socket.socket()
    server.bind(("127.0.0.1", 0))
    server.listen(1)
    port = server.getsockname()[1]
    try:
        assert observer.tcp_probe("127.0.0.1", port, 1.0) == (True, None)
        conn, _ = server.accept()
        conn.settimeout(1.0)
        assert conn.recv(16) == b""  # the observer sent nothing and closed
        conn.close()
    finally:
        server.close()
    ok, error = observer.tcp_probe("127.0.0.1", port, 1.0)
    assert ok is False and error in {"refused", "timeout", "ConnectionRefusedError"}


def test_cli_refuses_loopback_targets_and_existing_outputs(tmp_path, capsys, monkeypatch):
    def must_not_run(self, path):
        raise AssertionError("a refused plan must never start observing")

    monkeypatch.setattr(observer.Observer, "run", must_not_run)
    targets = tmp_path / "targets.json"
    payload = _payload()
    payload["targets"][0]["host"] = "127.0.0.1"
    targets.write_text(json.dumps(payload), encoding="utf-8")
    short = [
        "--duration-seconds",
        "2",
        "--cadence-seconds",
        "1",
        "--max-gap-seconds",
        "2",
        "--connect-timeout",
        "0.5",
    ]
    assert (
        observer.main(
            [
                "run",
                "--targets",
                str(targets),
                "--out-dir",
                str(tmp_path / "out"),
                "--label",
                "x",
                *short,
            ]
        )
        == 2
    )
    assert "loopback" in capsys.readouterr().err and not (tmp_path / "out").exists()
    monkeypatch.undo()
    path, summary = _run(tmp_path, duration=60)
    out = tmp_path / "summary.json"
    assert observer.main(["summarize", "--samples", str(path), "--out", str(out)]) == 0
    assert json.loads(out.read_text(encoding="utf-8")) == summary
    assert observer.main(["summarize", "--samples", str(path), "--out", str(out)]) == 2


def test_real_clock_short_window_against_a_live_listener(tmp_path):
    server = socket.socket()
    server.bind(("127.0.0.1", 0))
    server.listen(16)
    port = server.getsockname()[1]
    targets = tuple(
        observer.Target(alias, "127.0.0.1", port, alias != "PC5", alias == "PC5") for alias in HOSTS
    )
    plan = observer.Plan(
        "inventory-five-node-r1",
        "OBS1",
        targets,
        cadence_seconds=1,
        max_gap_seconds=3,
        connect_timeout=0.5,
        duration_seconds=3,
    )
    path = tmp_path / "real.samples.jsonl"
    try:
        observer.Observer(plan).run(path)
    finally:
        server.close()
    summary = observer.summarize(path)
    # Real sleeps can overshoot on a loaded host; every tick due within the window is still taken.
    assert (
        summary["complete"] and summary["sampleCount"] == 3 and summary["coveragePpm"] == 1_000_000
    )
    assert summary["windowSeconds"] >= 3
    assert all(row["reachable"] == 3 for row in summary["targets"].values())
