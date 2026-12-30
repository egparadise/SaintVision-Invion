"""External monotonic observer: injected clocks and probes only; outbound networking is blocked.

Regression names carry the independent review control they reproduce (OBS-Cnn, review of 573ff47c).
"""

from __future__ import annotations

import copy
import ipaddress
import json
import os
import socket
from pathlib import Path

import pytest

from tests.test_import_ac11_composite_long_soak import FakeGit, _fixture
from tools import external_monotonic_observer as observer
from tools.import_ac11_composite_long_soak import (
    EvidenceImportError,
    _canonical_sha,
    import_report,
)

NS = 1_000_000_000
HOSTS = {
    "PC1": "192.0.2.11",
    "PC2": "192.0.2.12",
    "PC3": "192.0.2.13",
    "PC4": "192.0.2.14",
    "PC5": "192.0.2.15",
}
OUTBOUND_ATTEMPTS: list[str] = []
ORIGINAL_RUN = observer.Observer.run


def _loopback(address) -> bool:
    host = address[0] if isinstance(address, tuple) else address
    try:
        return ipaddress.ip_address(str(host)).is_loopback
    except ValueError:
        return False


@pytest.fixture(autouse=True)
def _block_outbound(monkeypatch):
    """Any non-loopback connect or hostname lookup fails the test instead of leaving the host."""
    real_connect, real_connect_ex = socket.socket.connect, socket.socket.connect_ex
    real_create, real_getaddrinfo = socket.create_connection, socket.getaddrinfo

    def guard(address):
        if not _loopback(address):
            OUTBOUND_ATTEMPTS.append(str(address))
            raise AssertionError("outbound network blocked in tests")

    def connect(self, address):
        guard(address)
        return real_connect(self, address)

    def connect_ex(self, address):
        guard(address)
        return real_connect_ex(self, address)

    def create_connection(address, *args, **kwargs):
        guard(address)
        return real_create(address, *args, **kwargs)

    def getaddrinfo(host, *args, **kwargs):
        try:
            ipaddress.ip_address(str(host))
        except ValueError:
            if host != "localhost":
                raise socket.gaierror("name lookups are blocked in tests")
        return real_getaddrinfo(host, *args, **kwargs)

    monkeypatch.setattr(socket.socket, "connect", connect)
    monkeypatch.setattr(socket.socket, "connect_ex", connect_ex)
    monkeypatch.setattr(socket, "create_connection", create_connection)
    monkeypatch.setattr(socket, "getaddrinfo", getaddrinfo)
    monkeypatch.setattr(
        socket,
        "gethostbyaddr",
        lambda host: (_ for _ in ()).throw(socket.herror("reverse lookups are blocked in tests")),
    )
    monkeypatch.setattr(os, "fsync", lambda fd: None)  # simulated 24 h windows stay fast
    yield
    assert OUTBOUND_ATTEMPTS == []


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

    def __init__(self, stalls=None, wall_step=None):
        self.now = 5 * NS
        self.base_wall = 1_798_000_000.0
        self.stalls = dict(stalls or {})  # sleep-call index -> extra seconds lost
        self.calls = 0
        self.wall_step = wall_step  # (monotonic seconds, wall delta seconds)

    def monotonic_ns(self):
        return self.now

    def wall(self):
        step = 0.0
        if self.wall_step is not None and self.now >= self.wall_step[0] * NS:
            step = self.wall_step[1]
        return self.base_wall + self.now / NS + step

    def sleep(self, seconds):
        self.calls += 1
        self.now += round(seconds * NS) + round(self.stalls.get(self.calls, 0) * NS)


def _run(
    tmp_path, *, duration=86_400, cadence=10, stalls=None, probe=None, wall_step=None, name="run"
):
    plan = observer.load_plan(_payload(), duration_seconds=duration, cadence_seconds=cadence)
    fake = FakeClock(stalls, wall_step)
    clock = observer.Clock(fake.monotonic_ns, fake.wall, fake.sleep)
    path = tmp_path / f"{name}.samples.jsonl"
    observer.Observer(plan, clock, probe or (lambda host, port, timeout: (True, None))).run(path)
    return path, observer.summarize(path)


def _records(path):
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]


def _write(path, records):
    path.write_text("\n".join(json.dumps(r) for r in records) + "\n", encoding="utf-8")
    return path


def _import(summary, samples):
    report, storage, hosted = _fixture()
    report["inventoryRevision"] = summary["inventoryRevision"]
    report["startedAt"] = summary["startedAt"]
    report["finishedAt"] = summary["finishedAt"]
    report["metrics"]["externalObserverCoveragePpm"] = summary["coveragePpm"]
    report["externalObserverReceipt"] = summary["receipt"]
    report["artifactExpiresAt"] = "2100-01-01T00:00:00Z"
    hosted["artifactExpiresAt"] = "2100-01-01T00:00:00Z"
    storage["inventoryRevision"] = summary["inventoryRevision"]
    storage["startedAt"] = summary["startedAt"]
    storage["finishedAt"] = summary["finishedAt"]
    report["storageReferenceSha256"] = _canonical_sha(storage)
    report["hostedReferenceSha256"] = _canonical_sha(hosted)
    return import_report(
        report, storage, hosted, FakeGit(), observer_samples=samples
    )


# --- publishable 24 h windows --------------------------------------------------------------------


def test_a_continuous_24h_window_yields_a_receipt_the_importer_accepts(tmp_path):
    samples, summary = _run(tmp_path)
    assert summary["complete"] and summary["publishable"] and summary["preregistered"]
    assert summary["windowSeconds"] == 86_400 and summary["utcWindowSeconds"] == 86_400
    assert summary["sampleCount"] == 8_640 and summary["gaps"] == []
    assert summary["coveragePpm"] == 1_000_000 and observer.exit_code(summary) == 0
    assert summary["receipt"] == {
        "kind": "external-monotonic-v1",
        "inventoryRevision": "inventory-five-node-r1",
        "coveragePpm": 1_000_000,
        "redacted": True,
        "selfObserved": False,
        "selfObservedTargetAlias": None,
        "independentExternalObservation": True,
        "samplesSha256": summary["samplesSha256"],
        "observerHostAlias": "OBS1",
    }
    assert (
        summary["registeredNodeCount"],
        summary["cpIndependentWorkerHostCount"],
        summary["cpColocatedNodeCount"],
    ) == (5, 4, 1)
    assert summary["nonDisruptive"] is True and summary["faultInjection"] is False
    assert summary["acceptanceClaim"] is False
    assert _import(summary, samples)["verdict"] == "MEASURED_PASS"


def test_a_suspended_observer_is_a_telemetry_gap_and_fails_the_criterion(tmp_path):
    samples, summary = _run(tmp_path, stalls={100: 1_200})  # 20 minutes lost once
    assert [g["class"] for g in summary["gaps"]] == ["TELEMETRY_GAP"]
    assert summary["gaps"][0]["seconds"] >= 1_200
    assert summary["coveragePpm"] < observer.COVERAGE_THRESHOLD_PPM
    assert observer.exit_code(summary) == 1
    assert _import(summary, samples)["verdict"] == "MEASURED_FAIL"


@pytest.mark.parametrize(
    "stall, ppm, code", [(422, 995_000, 0), (854, 990_000, 0), (1_286, 985_000, 1)]
)
def test_continuity_boundary_is_retained(tmp_path, stall, ppm, code):
    """OBS-C04 boundary (retained): 0.5 % and 1.0 % gaps pass, 1.5 % fails."""
    _, summary = _run(tmp_path, stalls={100: stall})
    assert len(summary["gaps"]) == 1 and summary["coveragePpm"] == ppm
    assert observer.exit_code(summary) == code


def test_obs_c03_backward_wall_step_keeps_the_utc_window_at_24h(tmp_path):
    _, summary = _run(tmp_path, wall_step=(40_000, -5.0))
    assert summary["windowSeconds"] >= 86_400 and summary["utcWindowSeconds"] >= 86_400
    assert summary["publishable"] and observer.exit_code(summary) == 0
    assert summary["maxWallMinusMonotonicMillis"] >= 4_999


def test_a_backward_step_beyond_the_extension_limit_is_not_publishable(tmp_path):
    _, summary = _run(tmp_path, wall_step=(40_000, -(observer.UTC_EXTENSION_LIMIT_SECONDS + 600)))
    assert summary["complete"] and not summary["publishable"] and "receipt" not in summary
    assert "utc-window-under-24h" in summary["notPublishableReasons"]
    assert observer.exit_code(summary) == 4


# --- short, early-ended and incomplete windows publish nothing (OBS-C10, OBS-C05) -----------------


@pytest.mark.parametrize("duration", [60, 86_399])
def test_obs_c10_a_short_window_has_no_receipt_and_does_not_exit_0(tmp_path, duration):
    _, summary = _run(tmp_path, duration=duration)
    assert summary["complete"] and not summary["publishable"] and "receipt" not in summary
    assert observer.exit_code(summary) == 4
    assert "monotonic-window-under-24h" in summary["notPublishableReasons"]


def test_obs_c10_an_end_before_the_planned_duration_is_incomplete(tmp_path):
    path, _ = _run(tmp_path, duration=60)
    records = _records(path)
    records[0]["header"]["durationSeconds"] = 86_400
    summary = observer.summarize(_write(tmp_path / "early.samples.jsonl", records))
    assert summary["endedEarly"] and not summary["complete"] and "receipt" not in summary
    assert observer.exit_code(summary) == 3


def test_obs_c10_a_negative_end_with_no_samples_is_refused(tmp_path):
    path, _ = _run(tmp_path, duration=60)
    header = _records(path)[0]
    bad = _write(
        tmp_path / "neg.samples.jsonl",
        [header, {"end": {"monoOffsetNs": -5 * NS, "utc": "2026-12-01T00:00:00Z"}}],
    )
    with pytest.raises(observer.ObserverInputError, match="end record"):
        observer.summarize(bad)


def test_an_incomplete_window_has_no_receipt(tmp_path):
    path, _ = _run(tmp_path, duration=600)
    cut = _write(tmp_path / "cut.samples.jsonl", _records(path)[:-1])
    summary = observer.summarize(cut)
    assert (
        summary["complete"] is False
        and "receipt" not in summary
        and observer.exit_code(summary) == 3
    )


def test_a_truncated_tail_is_incomplete_not_a_parse_error(tmp_path):
    path, _ = _run(tmp_path, duration=600)
    lines = path.read_text(encoding="utf-8").splitlines()
    trunc = tmp_path / "trunc.samples.jsonl"
    trunc.write_text("\n".join(lines[:-2]) + '\n{"sample":{"seq":6,"monoOff', encoding="utf-8")
    summary = observer.summarize(trunc)
    assert summary["truncatedTail"] and not summary["complete"] and observer.exit_code(summary) == 3


def test_restarts_are_refused_not_stitched(tmp_path):
    """OBS-C05 (retained): a second header or a monotonic reset after a restart is refused."""
    path, _ = _run(tmp_path, duration=60)
    records = _records(path)
    with pytest.raises(observer.ObserverInputError):
        observer.summarize(_write(tmp_path / "concat.samples.jsonl", records[:-1] + records))
    with pytest.raises(observer.ObserverInputError):
        observer.summarize(_write(tmp_path / "append.samples.jsonl", records[:-1] + records[1:]))


# --- summarize revalidates the persisted header and typed samples (OBS-C04, OBS-C01, OBS-C09) -----


def test_obs_c04_a_header_max_gap_over_60s_is_refused(tmp_path):
    path, _ = _run(tmp_path, duration=60)
    records = _records(path)
    header = records[0]
    header["header"]["durationSeconds"] = 86_400
    header["header"]["maxGapSeconds"] = 86_400
    bad = _write(
        tmp_path / "gap.samples.jsonl",
        [header, records[1], {"end": {"monoOffsetNs": 86_400 * NS, "utc": "2026-12-02T00:00:00Z"}}],
    )
    with pytest.raises(observer.ObserverInputError, match="maxGapSeconds"):
        observer.summarize(bad)


def test_obs_c01_header_targets_outside_adr100_are_refused(tmp_path):
    path, _ = _run(tmp_path, duration=60)
    records = _records(path)
    records[0]["header"]["targets"] = records[0]["header"]["targets"][:2]
    with pytest.raises(observer.ObserverInputError, match="exactly 5"):
        observer.summarize(_write(tmp_path / "topo.samples.jsonl", records))


def test_obs_c09_a_non_bool_probe_result_is_refused(tmp_path):
    path, _ = _run(tmp_path, duration=60)
    records = _records(path)
    records[1]["sample"]["probes"]["PC1"]["ok"] = "false"
    with pytest.raises(observer.ObserverInputError, match="ok: bool"):
        observer.summarize(_write(tmp_path / "bool.samples.jsonl", records))


@pytest.mark.parametrize(
    "mutate, message",
    [
        (lambda r: r[0]["header"].update(cadenceSeconds=61), "cadence"),
        (lambda r: r[0]["header"].update(connectTimeoutSeconds=30), "timeout"),
        (lambda r: r[0]["header"].update(durationSeconds=0), "duration"),
        (lambda r: r[0]["header"].update(faultInjection=True), "non-disruptive"),
        (lambda r: r[0]["header"].update(extra=1), "exact observer key set"),
        (lambda r: r[0]["header"].update(observerHostAlias="PC1"), "exclude the observer"),
        (
            lambda r: r[0]["header"]["targets"][0].update(coLocatedWithControlPlane=True),
            "contradicts ADR-100",
        ),
        (
            lambda r: r[0]["header"]["targets"][4].update(
                coLocatedWithControlPlane=False, measurementEligible=True
            ),
            "4 measurement-eligible",
        ),
        (lambda r: r[0]["header"].update(schemaVersion="external-monotonic-observer:1"), "schema"),
        (
            lambda r: r[1]["sample"].update(monoOffsetNs=float(r[1]["sample"]["monoOffsetNs"])),
            "integers",
        ),
        (lambda r: r[1]["sample"].update(seq=True), "integers"),
        (lambda r: r[1]["sample"]["probes"].pop("PC3"), "exactly the header targets"),
        (
            lambda r: r[1]["sample"]["probes"].update(PC9={"ok": True, "error": None}),
            "exactly the header targets",
        ),
        (
            lambda r: r[1]["sample"]["probes"]["PC2"].update(error="refused"),
            "cannot carry an error",
        ),
        (lambda r: r[1]["sample"]["probes"]["PC2"].update(ok=False, error=None), "error class"),
        (lambda r: r[1]["sample"].update(utc="yesterday"), "UTC"),
        (
            lambda r: r[-1]["end"].update(monoOffsetNs=str(r[-1]["end"]["monoOffsetNs"])),
            "end record",
        ),
    ],
)
def test_summarize_refuses_persisted_records_that_break_the_contract(tmp_path, mutate, message):
    path, _ = _run(tmp_path, duration=60)
    records = _records(path)
    mutate(records)
    with pytest.raises(observer.ObserverInputError, match=message):
        observer.summarize(_write(tmp_path / "bad.samples.jsonl", records))


def test_a_non_preregistered_header_is_never_publishable(tmp_path):
    plan = observer.load_plan(_payload(), cadence_seconds=20)
    fake = FakeClock()
    path = tmp_path / "c20.samples.jsonl"
    observer.Observer(
        plan, observer.Clock(fake.monotonic_ns, fake.wall, fake.sleep), lambda h, p, t: (True, None)
    ).run(path)
    summary = observer.summarize(path)
    assert summary["complete"] and summary["windowSeconds"] == 86_400
    assert not summary["preregistered"] and not summary["publishable"] and "receipt" not in summary
    assert observer.exit_code(summary) == 4


def test_summarize_reproduces_the_run_and_refuses_tampering(tmp_path):
    path, summary = _run(tmp_path, duration=600)
    assert observer.summarize(path) == summary
    records = _records(path)
    swapped = copy.deepcopy(records)
    swapped[3]["sample"]["monoOffsetNs"] = swapped[2]["sample"]["monoOffsetNs"]
    with pytest.raises(observer.ObserverInputError, match="strictly increase"):
        observer.summarize(_write(tmp_path / "bad.samples.jsonl", swapped))
    with pytest.raises(observer.ObserverInputError, match="contiguous"):
        observer.summarize(_write(tmp_path / "bad2.samples.jsonl", records[:5] + records[6:]))
    edited = copy.deepcopy(records)
    edited[4]["sample"]["probes"]["PC2"] = {"ok": False, "error": "refused"}
    assert (
        observer.summarize(_write(tmp_path / "bad3.samples.jsonl", edited))["samplesSha256"]
        != summary["samplesSha256"]
    )


# --- owner-approved single-self-target exception ---------------------------------------------------


def _self_payload():
    return _payload(observerHostAlias="PC5")


def _self_plan(**knobs):
    return observer.load_plan(
        _self_payload(),
        local_addresses={HOSTS["PC5"]},
        resolver=lambda host: {host},
        self_observed_target="PC5",
        **knobs,
    )


def test_single_self_target_is_marked_and_never_accepted_as_independent(tmp_path):
    plan = _self_plan()
    fake = FakeClock()
    path = tmp_path / "self.samples.jsonl"
    observer.Observer(
        plan,
        observer.Clock(fake.monotonic_ns, fake.wall, fake.sleep),
        lambda host, port, timeout: (True, None),
    ).run(path)
    summary = observer.summarize(path)
    markers = {
        "selfObserved": True,
        "selfObservedTargetAlias": "PC5",
        "independentExternalObservation": False,
    }
    assert summary["publishable"] and summary["coveragePpm"] == 1_000_000
    assert all(summary[key] == value for key, value in markers.items())
    assert all(summary["receipt"][key] == value for key, value in markers.items())
    with pytest.raises(EvidenceImportError, match="independent, not self-observed"):
        _import(summary, path)


def test_forged_independent_receipt_cannot_override_self_samples(tmp_path):
    plan = _self_plan()
    fake = FakeClock()
    path = tmp_path / "self-forgery.samples.jsonl"
    observer.Observer(
        plan,
        observer.Clock(fake.monotonic_ns, fake.wall, fake.sleep),
        lambda host, port, timeout: (True, None),
    ).run(path)
    forged = observer.summarize(path)
    forged["receipt"].update(
        selfObserved=False,
        selfObservedTargetAlias=None,
        independentExternalObservation=True,
        observerHostAlias="OBS1",
    )
    with pytest.raises(EvidenceImportError, match="samples are self-observed"):
        _import(forged, path)


def test_self_target_is_still_refused_without_the_explicit_option():
    with pytest.raises(observer.ObserverInputError, match="observer must be external"):
        observer.load_plan(
            _self_payload(),
            local_addresses={HOSTS["PC5"]},
            resolver=lambda host: {host},
        )


def test_self_target_option_refuses_two_own_host_targets():
    with pytest.raises(observer.ObserverInputError, match="only PC5 may be self-observed"):
        observer.load_plan(
            _self_payload(),
            local_addresses={HOSTS["PC1"], HOSTS["PC5"]},
            resolver=lambda host: {host},
            self_observed_target="PC5",
        )


def test_self_target_option_requires_the_selected_target_to_be_local():
    with pytest.raises(observer.ObserverInputError, match="exactly the selected target"):
        observer.load_plan(
            _self_payload(),
            resolver=lambda host: {host},
            self_observed_target="PC5",
        )


def test_self_target_requires_matching_observer_alias():
    with pytest.raises(observer.ObserverInputError, match="observer and target aliases to match"):
        observer.load_plan(
            _payload(observerHostAlias="OBS1"),
            local_addresses={HOSTS["PC5"]},
            resolver=lambda host: {host},
            self_observed_target="PC5",
        )


def test_self_target_option_does_not_exempt_another_dns_own_host_match():
    def resolver(host):
        return {HOSTS["PC5"]} if host == HOSTS["PC1"] else {host}

    with pytest.raises(observer.ObserverInputError, match="only PC5 may be self-observed"):
        observer.load_plan(
            _self_payload(),
            local_addresses={HOSTS["PC5"]},
            resolver=resolver,
            self_observed_target="PC5",
        )


@pytest.mark.parametrize(
    "marker",
    ["selfObserved", "selfObservedTargetAlias", "independentExternalObservation"],
)
def test_summarize_refuses_a_missing_self_observation_marker(tmp_path, marker):
    path, _ = _run(tmp_path, duration=60)
    records = _records(path)
    del records[0]["header"][marker]
    with pytest.raises(observer.ObserverInputError, match="exact observer key set"):
        observer.summarize(_write(tmp_path / "missing-marker.samples.jsonl", records))


# --- dropouts --------------------------------------------------------------------------------------


def test_obs_c07_a_single_sample_dropout_spans_to_the_next_reachable_sample(tmp_path):
    state = {"n": 0}

    def probe(host, port, timeout):
        if host == HOSTS["PC5"]:
            state["n"] += 1
            return (False, "timeout") if state["n"] == 3 else (True, None)
        return True, None

    _, summary = _run(tmp_path, duration=60, probe=probe)
    pc5 = summary["targets"]["PC5"]
    assert pc5["unreachable"] == 1 and pc5["longestUnreachableSeconds"] == 10.0


def test_a_target_down_until_the_end_spans_to_the_window_end(tmp_path):
    def probe(host, port, timeout):
        return (False, "refused") if host == HOSTS["PC3"] else (True, None)

    _, summary = _run(tmp_path, duration=600, probe=probe)
    assert summary["coveragePpm"] == 1_000_000
    assert summary["targets"]["PC3"]["unreachable"] == summary["sampleCount"]
    assert (
        summary["targets"]["PC3"]["longestUnreachableSeconds"] == 590.0
    )  # first sample at 10 s, end at 600 s
    assert summary["targets"]["PC2"]["unreachable"] == 0


def test_a_wall_clock_step_is_recorded_against_monotonic_time(tmp_path):
    _, summary = _run(tmp_path, duration=600, wall_step=(300, 2.5))
    assert summary["maxWallMinusMonotonicMillis"] >= 2_499 and summary["windowSeconds"] == 600


@pytest.mark.parametrize("step", [86_400.0, -3_600.0])
def test_a_wall_jump_neither_inflates_nor_shrinks_a_short_window(tmp_path, step):
    """Retained: the monotonic window of a non-qualifying run stays exact under wall steps."""
    _, summary = _run(tmp_path, duration=60, wall_step=(30, step))
    assert summary["windowSeconds"] == 60.0 and summary["coveragePpm"] == 1_000_000
    assert not summary["publishable"] and "receipt" not in summary


def test_written_artefacts_name_targets_by_alias_only(tmp_path):
    path, summary = _run(tmp_path, duration=600)
    text = path.read_text(encoding="utf-8") + json.dumps(summary)
    assert not any(host in text for host in HOSTS.values()) and "18447" not in text


# --- plans refused before any socket opens (OBS-C01) ----------------------------------------------


@pytest.mark.parametrize(
    "change, message",
    [
        (lambda p: p["targets"].pop(), "exactly 5"),
        (lambda p: p.update(observerHostAlias="PC2"), "observer cannot be a target"),
        (lambda p: p["targets"][0].update(host="127.0.0.1"), "loopback"),
        (lambda p: p["targets"][0].update(host="::1"), "loopback"),
        (lambda p: p["targets"][0].update(host="::ffff:127.0.0.1"), "loopback"),
        (lambda p: p["targets"][0].update(host="localhost"), "loopback"),
        (lambda p: p["targets"][0].update(host="localhost.localdomain"), "loopback"),
        (lambda p: p["targets"][0].update(host="0.0.0.0"), "unspecified"),  # OBS-C01
        (lambda p: p["targets"][0].update(host="::"), "unspecified"),  # OBS-C01
        (lambda p: p["targets"][0].update(host="127.0.0.1 "), "whitespace"),  # OBS-C01
        (lambda p: p["targets"][0].update(host="localhost."), "loopback"),  # OBS-C01
        (
            lambda p: [t.update(host="192.0.2.99") for t in p["targets"]],
            "distinct hosts",
        ),  # OBS-C01
        (
            lambda p: p["targets"][1].update(host="PC-HOST.lab"),
            None,
        ),  # control: a plain name is fine
        (
            lambda p: [
                p["targets"][0].update(host="node.lab"),
                p["targets"][1].update(host="NODE.LAB."),
            ],
            "distinct hosts",
        ),
        (lambda p: p["targets"][0].update(host="fe80::1%eth0"), "plain hostname"),
        (lambda p: p["targets"][0].update(host="user@node.lab"), "plain hostname"),
        (lambda p: p["targets"][0].update(host=""), "whitespace"),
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
        (lambda p: p["targets"][1].update(port=True), "invalid endpoint"),
        (lambda p: p.update(extra=1), "exactly inventoryRevision"),
    ],
)
def test_plans_that_break_adr100_or_externality_are_refused_without_echoing_endpoints(
    change, message
):
    payload = _payload()
    change(payload)
    if message is None:
        observer.load_plan(payload)
        return
    with pytest.raises(observer.ObserverInputError, match=message) as caught:
        observer.load_plan(payload)
    assert not any(host in str(caught.value) for host in HOSTS.values())


def test_a_target_on_the_observer_host_is_refused():
    with pytest.raises(observer.ObserverInputError, match="this observer host"):
        observer.load_plan(_payload(), local_addresses=frozenset({HOSTS["PC4"]}))


def test_obs_c01_a_case_variant_of_the_own_hostname_is_refused():
    payload = _payload()
    payload["targets"][0]["host"] = "OBSERVER-HOST.LOCAL"
    with pytest.raises(observer.ObserverInputError, match="this observer host"):
        observer.load_plan(payload, local_addresses=frozenset({"observer-host.local"}))


def test_resolved_duplicates_self_and_loopback_names_are_refused():
    payload = _payload()
    payload["targets"][0]["host"] = "alpha.lab"
    payload["targets"][1]["host"] = "beta.lab"
    table = {"alpha.lab": {"192.0.2.50"}, "beta.lab": {"192.0.2.50"}}
    resolver = lambda host: table.get(host, {host})  # noqa: E731
    with pytest.raises(observer.ObserverInputError, match="another target's address"):
        observer.load_plan(payload, resolver=resolver)
    table["beta.lab"] = {"192.0.2.51"}
    with pytest.raises(observer.ObserverInputError, match="resolves to this observer host"):
        observer.load_plan(payload, resolver=resolver, local_addresses={"192.0.2.51"})
    table["beta.lab"] = {"127.0.1.1"}
    with pytest.raises(observer.ObserverInputError, match="loopback"):
        observer.load_plan(payload, resolver=resolver)

    def unresolvable(host):
        raise socket.gaierror("no such host")

    with pytest.raises(observer.ObserverInputError, match="does not resolve"):
        observer.load_plan(payload, resolver=unresolvable)
    table["beta.lab"] = {"192.0.2.51"}
    assert len(observer.load_plan(payload, resolver=resolver).targets) == 5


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


# --- probe and CLI ---------------------------------------------------------------------------------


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


def test_cli_refuses_bad_targets_before_observing_and_publishes_only_publishable_windows(
    tmp_path, capsys, monkeypatch
):
    def must_not_run(self, path):
        raise AssertionError("a refused plan must never start observing")

    def must_not_resolve(host):
        raise AssertionError("a refused plan must not resolve names")

    monkeypatch.setattr(observer.Observer, "run", must_not_run)
    monkeypatch.setattr(observer, "local_host_addresses", lambda: frozenset())
    monkeypatch.setattr(observer, "dns_resolver", must_not_resolve)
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
    for host in ("127.0.0.1", "0.0.0.0", "localhost.", " 192.0.2.11"):
        payload = _payload()
        payload["targets"][0]["host"] = host
        targets = tmp_path / "targets.json"
        targets.write_text(json.dumps(payload), encoding="utf-8")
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
        assert "observer refused" in capsys.readouterr().err and not (tmp_path / "out").exists()
    monkeypatch.setattr(observer.Observer, "run", ORIGINAL_RUN)
    # a short dry run: summarize refuses to write a summary and writes a diagnostic instead
    path, summary = _run(tmp_path, duration=60)
    out = tmp_path / "summary.json"
    assert observer.main(["summarize", "--samples", str(path), "--out", str(out)]) == 4
    assert (
        not out.exists()
        and json.loads((tmp_path / "summary.diagnostic.json").read_text(encoding="utf-8"))
        == summary
    )
    assert observer.main(["summarize", "--samples", str(path), "--out", str(out)]) == 2
    # a publishable window writes the summary with its receipt
    path24, summary24 = _run(tmp_path, name="day")
    out24 = tmp_path / "day.summary.json"
    assert observer.main(["summarize", "--samples", str(path24), "--out", str(out24)]) == 0
    assert json.loads(out24.read_text(encoding="utf-8"))["receipt"] == summary24["receipt"]
    # an invalid file writes nothing
    bad = _write(tmp_path / "bad.samples.jsonl", [{"header": {}}])
    assert (
        observer.main(["summarize", "--samples", str(bad), "--out", str(tmp_path / "bad.json")])
        == 2
    )
    assert not list(tmp_path.glob("bad.json")) and not list(tmp_path.glob("bad.diagnostic.json"))


def test_cli_self_target_option_runs_only_with_explicit_alias_and_marks_output(
    tmp_path, monkeypatch
):
    targets = tmp_path / "self-targets.json"
    targets.write_text(json.dumps(_self_payload()), encoding="utf-8")
    monkeypatch.setattr(observer, "local_host_addresses", lambda: frozenset({HOSTS["PC5"]}))
    monkeypatch.setattr(observer, "dns_resolver", lambda host: {host})

    def fake_run(self, path):
        fake = FakeClock()
        self.clock = observer.Clock(fake.monotonic_ns, fake.wall, fake.sleep)
        self.probe = lambda host, port, timeout: (True, None)
        ORIGINAL_RUN(self, path)

    monkeypatch.setattr(observer.Observer, "run", fake_run)
    assert (
        observer.main(
            [
                "run",
                "--targets",
                str(targets),
                "--out-dir",
                str(tmp_path / "self-out"),
                "--label",
                "self",
                "--duration-seconds",
                "2",
                "--cadence-seconds",
                "1",
                "--max-gap-seconds",
                "2",
                "--connect-timeout",
                "0.5",
                "--allow-self-target",
                "PC5",
            ]
        )
        == 4
    )
    diagnostic = json.loads(
        (tmp_path / "self-out" / "self.diagnostic.json").read_text(encoding="utf-8")
    )
    assert diagnostic["sampleCount"] == 2
    assert diagnostic["selfObserved"] is True
    assert diagnostic["selfObservedTargetAlias"] == "PC5"
    assert diagnostic["independentExternalObservation"] is False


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
    assert summary["windowSeconds"] >= 3 and not summary["publishable"]
    assert all(row["reachable"] == 3 for row in summary["targets"].values())


def _run_with_progress(tmp_path, *, duration=1_200, stalls=None):
    plan = observer.load_plan(_payload(), duration_seconds=duration)
    fake = FakeClock(stalls)
    samples = tmp_path / "progress.samples.jsonl"
    log = tmp_path / "progress.jsonl"
    with log.open("x", encoding="utf-8") as handle:
        observer.Observer(
            plan,
            observer.Clock(fake.monotonic_ns, fake.wall, fake.sleep),
            lambda host, port, timeout: (True, None),
        ).run(
            samples,
            progress=lambda record: handle.write(
                json.dumps(record, sort_keys=True, separators=(",", ":")) + "\n"
            ),
        )
    return samples, log


def test_progress_receipts_cover_600_and_1200_second_prefixes(tmp_path):
    samples, log = _run_with_progress(tmp_path)
    records = _records(log)

    assert [record["monoOffsetNs"] for record in records] == [600 * NS, 1_200 * NS]
    assert [record["intervalEndMonoOffsetNs"] for record in records] == [600 * NS, 1_200 * NS]
    assert [record["timing"] for record in records] == ["on-time", "on-time"]
    assert [record["sampleCount"] for record in records] == [60, 120]
    assert records[0]["bytes"] < records[1]["bytes"] < samples.stat().st_size
    result = observer.verify_progress(samples, log)
    assert result["verified"] is True
    assert result["status"] == "OK"
    assert result["progressRecords"] == 2
    assert result["expectedIntervals"] == 2
    assert result["verifiedIntervals"] == 2
    assert result["missingIntervals"] == []
    assert result["lastVerifiedContiguousIntervalEndOffsetSeconds"] == 1_200
    assert result["sampleCount"] == 120
    current = observer.progress(samples)
    assert current["timing"] == "ad-hoc"
    assert current["intervalEndMonoOffsetNs"] == 1_200 * NS
    assert current["bytes"] == samples.stat().st_size
    assert current["sampleCount"] == 120
    assert current["sha256"] == observer.summarize(samples)["samplesSha256"]


@pytest.mark.parametrize(
    "field, value",
    [("bytes", 1), ("sha256", "0" * 64), ("sampleCount", 0)],
)
def test_progress_prefix_byte_hash_and_count_tampering_is_refused(tmp_path, field, value):
    samples, log = _run_with_progress(tmp_path)
    records = _records(log)
    records[0][field] = value
    _write(log, records)

    with pytest.raises(observer.ObserverInputError, match="progress"):
        observer.verify_progress(samples, log)


@pytest.mark.parametrize(
    "drop_index, missing_seconds, contiguous_seconds",
    [(0, 600, 0), (1, 1_200, 600)],
)
def test_first_or_last_missing_interval_is_incomplete_with_utc_gap(
    tmp_path, drop_index, missing_seconds, contiguous_seconds
):
    samples, log = _run_with_progress(tmp_path)
    records = _records(log)
    records.pop(drop_index)
    _write(log, records)

    result = observer.verify_progress(samples, log)
    assert result["verified"] is False
    assert result["status"] == "INCOMPLETE"
    assert [row["endOffsetSeconds"] for row in result["missingIntervals"]] == [missing_seconds]
    assert result["missingIntervals"][0]["startUtc"].endswith("Z")
    assert result["missingIntervals"][0]["endUtc"].endswith("Z")
    assert result["lastVerifiedContiguousIntervalEndOffsetSeconds"] == contiguous_seconds


def test_middle_missing_interval_stops_the_contiguous_prefix(tmp_path):
    samples, log = _run_with_progress(tmp_path, duration=1_800)
    records = _records(log)
    records.pop(1)
    _write(log, records)

    result = observer.verify_progress(samples, log)
    assert result["verified"] is False
    assert [row["endOffsetSeconds"] for row in result["missingIntervals"]] == [1_200]
    assert result["verifiedIntervals"] == 2
    assert result["lastVerifiedContiguousInterval"]["endOffsetSeconds"] == 600


def test_duplicate_progress_interval_is_refused(tmp_path):
    samples, log = _run_with_progress(tmp_path)
    records = _records(log)
    records.insert(1, copy.deepcopy(records[0]))
    _write(log, records)

    with pytest.raises(observer.ObserverInputError, match="duplicated"):
        observer.verify_progress(samples, log)


def test_reordered_progress_intervals_are_refused(tmp_path):
    samples, log = _run_with_progress(tmp_path)
    _write(log, list(reversed(_records(log))))

    with pytest.raises(observer.ObserverInputError, match="strictly increase"):
        observer.verify_progress(samples, log)


def test_late_record_is_verified_but_cannot_close_its_interval(tmp_path):
    samples, log = _run_with_progress(tmp_path, stalls={60: 5})
    records = _records(log)
    assert records[0]["timing"] == "late"
    assert records[0]["intervalEndMonoOffsetNs"] == 600 * NS
    assert records[0]["monoOffsetNs"] == 605 * NS
    assert records[1]["timing"] == "on-time"

    result = observer.verify_progress(samples, log)
    assert result["verified"] is False
    assert result["verifiedIntervals"] == 1
    assert [row["endOffsetSeconds"] for row in result["lateIntervals"]] == [600]
    assert [row["endOffsetSeconds"] for row in result["missingIntervals"]] == [600]
    assert result["lastVerifiedContiguousInterval"] is None


def test_unclosed_current_interval_is_not_missing_while_running(tmp_path):
    samples, log = _run_with_progress(tmp_path)
    running = tmp_path / "running.samples.jsonl"
    lines = samples.read_bytes().splitlines()
    running.write_bytes(b"\n".join(lines[:66]) + b"\n")
    running_log = tmp_path / "running-progress.jsonl"
    _write(running_log, [_records(log)[0]])

    result = observer.verify_progress(running, running_log)
    assert result["verified"] is True
    assert result["status"] == "IN_PROGRESS"
    assert result["expectedIntervals"] == 1
    assert result["missingIntervals"] == []
    assert result["lastVerifiedContiguousIntervalEndOffsetSeconds"] == 600


def test_cli_missing_interval_prints_gap_and_returns_incomplete(tmp_path, capsys):
    samples, log = _run_with_progress(tmp_path)
    _write(log, [_records(log)[0]])

    assert observer.main(
        [
            "verify-progress",
            "--samples", str(samples),
            "--progress-log", str(log),
        ]
    ) == 3
    result = json.loads(capsys.readouterr().out)
    assert result["status"] == "INCOMPLETE"
    assert [row["endOffsetSeconds"] for row in result["missingIntervals"]] == [1_200]
    assert result["lastVerifiedContiguousIntervalEndOffsetSeconds"] == 600


def test_cli_progress_log_is_separate_from_summary_and_verifies(
    tmp_path, monkeypatch, capsys
):
    targets = tmp_path / "targets.json"
    targets.write_text(json.dumps(_payload()), encoding="utf-8")
    monkeypatch.setattr(observer, "local_host_addresses", lambda: frozenset())
    monkeypatch.setattr(observer, "dns_resolver", lambda host: {host})

    def fake_run(self, path, progress=None):
        fake = FakeClock()
        self.clock = observer.Clock(fake.monotonic_ns, fake.wall, fake.sleep)
        self.probe = lambda host, port, timeout: (True, None)
        ORIGINAL_RUN(self, path, progress=progress)

    monkeypatch.setattr(observer.Observer, "run", fake_run)
    log = tmp_path / "s01-progress.jsonl"
    assert observer.main(
        [
            "run",
            "--targets", str(targets),
            "--out-dir", str(tmp_path / "out"),
            "--label", "synthetic",
            "--duration-seconds", "1200",
            "--progress-log", str(log),
        ]
    ) == 4
    summary_output = json.loads(capsys.readouterr().out)
    assert summary_output["sampleCount"] == 120
    assert len(_records(log)) == 2
    samples = tmp_path / "out" / "synthetic.samples.jsonl"
    assert observer.main(["progress", "--samples", str(samples)]) == 0
    assert json.loads(capsys.readouterr().out)["sampleCount"] == 120
    assert observer.main(
        [
            "verify-progress",
            "--samples", str(samples),
            "--progress-log", str(log),
        ]
    ) == 0
    assert json.loads(capsys.readouterr().out)["verified"] is True
