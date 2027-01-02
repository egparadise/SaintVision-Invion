"""External monotonic observer: injected clocks and probes only; outbound networking is blocked.

Regression names carry the independent review control they reproduce (OBS-Cnn, review of 573ff47c).
"""

from __future__ import annotations

import copy
import hashlib
import ipaddress
import json
import os
import socket
import threading
import time
from datetime import timedelta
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
SERVICE_HOST = "portal.example"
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
        "service": {"alias": "SVC", "host": SERVICE_HOST, "port": 443, "caFile": None},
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


def HEALTHY_SERVICE(endpoint, timeout):
    return {
        "dns": {"ok": True, "error": None, "addressCount": 1},
        "tls": {"ok": True, "error": None},
    }


class SyntheticReader:
    """Synthetic authenticated heartbeats read on the source's own clock (the injected wall).

    ``overrides[alias](now, call)`` may return a HeartbeatReading, None (alias absent) or raise.
    """

    kind = "synthetic"

    def __init__(self, wall, *, age=2.0, overrides=None, fail_on=None):
        self.wall, self.age = wall, age
        self.overrides = dict(overrides or {})
        self.fail_on = fail_on or (lambda call: False)
        self.calls = 0

    def read(self, aliases):
        self.calls += 1
        if self.fail_on(self.calls):
            raise ConnectionResetError("synthetic reader failure")
        now = self.wall()
        readings = {}
        for alias in aliases:
            rule = self.overrides.get(alias)
            reading = (
                rule(now, self.calls)
                if rule is not None
                else observer.HeartbeatReading(observer._utc(now - self.age), observer._utc(now), True)
            )
            if reading is not None:
                readings[alias] = reading
        return readings


def _hb(now, age, *, source_offset=0.0, authenticated=True):
    return observer.HeartbeatReading(
        observer._utc(now - age), observer._utc(now + source_offset), authenticated
    )


def _log_for(samples):
    return samples.with_name(samples.name.replace(".samples.jsonl", ".progress.jsonl"))


def _observe(
    tmp_path,
    *,
    duration=86_400,
    cadence=10,
    stalls=None,
    probe=None,
    wall_step=None,
    name="run",
    reader=None,
    service=HEALTHY_SERVICE,
    payload=None,
    interval=None,
    progress=None,
    **plan_options,
):
    knobs = {"duration_seconds": duration, "cadence_seconds": cadence}
    if interval is not None:
        knobs["progress_interval_seconds"] = interval
    plan = observer.load_plan(payload or _payload(), **plan_options, **knobs)
    fake = FakeClock(stalls, wall_step)
    clock = observer.Clock(fake.monotonic_ns, fake.wall, fake.sleep)
    path = tmp_path / f"{name}.samples.jsonl"
    log = _log_for(path)
    reader = reader(fake.wall) if callable(reader) else (reader or SyntheticReader(fake.wall))
    with log.open("x", encoding="utf-8", newline="\n") as handle:

        def emit(record):
            handle.write(json.dumps(record, sort_keys=True, separators=(",", ":")) + "\n")

        observer.Observer(
            plan,
            clock,
            probe or (lambda host, port, timeout: (True, None)),
            reader,
            service,
        ).run(path, progress=progress or emit)
    return path, log


def _run(tmp_path, **options):
    path, _ = _observe(tmp_path, **options)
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
        report,
        storage,
        hosted,
        FakeGit(),
        observer_samples=samples,
        observer_progress_log=_log_for(samples),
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
    # The receipt and records are accepted as evidence; the import still refuses a pass because the
    # report's planned fault cases share this window (prereg §1).
    with pytest.raises(EvidenceImportError, match="share the 24-hour external observer window"):
        _import(summary, samples)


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


class EarlyClock(FakeClock):
    """Every sleep returns up to 1 ms early, as a coarse operating-system clock can."""

    def sleep(self, seconds):
        self.calls += 1
        asked = round(seconds * NS)
        self.now += max(1, asked - min(1_000_000, asked // 2))


def _end_wait(tmp_path, fake):
    plan = observer.load_plan(_payload(), duration_seconds=60, cadence_seconds=10)
    path = tmp_path / "end.samples.jsonl"
    run = observer.Observer(
        plan,
        observer.Clock(fake.monotonic_ns, fake.wall, fake.sleep),
        lambda host, port, timeout: (True, None),
        SyntheticReader(fake.wall),
        HEALTHY_SERVICE,
    )
    return path, run


def test_a_sleep_that_returns_early_still_ends_at_the_planned_time(tmp_path):
    fake = EarlyClock()
    path, run = _end_wait(tmp_path, fake)
    run.run(path)
    samples = [r["sample"] for r in _records(path) if "sample" in r]
    assert samples[-1]["monoOffsetNs"] < 60 * NS  # the last tick itself woke early
    assert _records(path)[-1]["end"]["monoOffsetNs"] == 60 * NS
    summary = observer.summarize(path)
    assert summary["complete"] and not summary["endedEarly"]
    assert observer.exit_code(summary) == 4  # short windows are still never publishable


def test_an_exact_clock_ends_at_the_planned_time_without_an_extra_wait(tmp_path):
    fake = FakeClock()
    path, run = _end_wait(tmp_path, fake)
    run.run(path)
    assert fake.calls == 6  # one sleep per tick; the last tick is the planned end
    assert _records(path)[-1]["end"]["monoOffsetNs"] == 60 * NS
    assert observer.summarize(path)["complete"]


@pytest.mark.parametrize("after_end", [False, True])
def test_an_interrupt_around_the_planned_end_leaves_no_end_record(tmp_path, after_end):
    class Interrupted(EarlyClock):
        def sleep(self, seconds):
            super().sleep(seconds)
            if self.calls > 6:  # the last wait, after the sixth and final tick
                if after_end:
                    self.now = 65 * NS  # the planned end (5 s start + 60 s) has just passed
                raise KeyboardInterrupt

    path, run = _end_wait(tmp_path, Interrupted())
    with pytest.raises(KeyboardInterrupt):
        run.run(path)
    records = _records(path)
    assert len(records) == 7 and not any("end" in record for record in records)
    summary = observer.summarize(path)
    assert not summary["complete"] and "receipt" not in summary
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
        plan,
        observer.Clock(fake.monotonic_ns, fake.wall, fake.sleep),
        lambda h, p, t: (True, None),
        service_check=HEALTHY_SERVICE,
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
        service_check=HEALTHY_SERVICE,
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
        service_check=HEALTHY_SERVICE,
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
    text = (
        path.read_text(encoding="utf-8")
        + _log_for(path).read_text(encoding="utf-8")
        + json.dumps(summary)
    )
    assert not any(host in text for host in HOSTS.values()) and "18447" not in text
    assert SERVICE_HOST not in text and '"SVC"' in text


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
        "--progress-log",
        str(tmp_path / "refused.progress.jsonl"),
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

    def summarize_cli(samples, target):
        return observer.main(
            [
                "summarize",
                "--samples", str(samples),
                "--progress-log", str(_log_for(samples)),
                "--out", str(target),
            ]
        )

    assert summarize_cli(path, out) == 4
    assert (
        not out.exists()
        and json.loads((tmp_path / "summary.diagnostic.json").read_text(encoding="utf-8"))
        == summary
    )
    assert summarize_cli(path, out) == 2
    # a publishable window writes the summary with its receipt
    path24, summary24 = _run(tmp_path, name="day")
    out24 = tmp_path / "day.summary.json"
    assert summarize_cli(path24, out24) == 0
    assert json.loads(out24.read_text(encoding="utf-8"))["receipt"] == summary24["receipt"]
    # an invalid file writes nothing
    bad = _write(tmp_path / "bad.samples.jsonl", [{"header": {}}])
    assert summarize_cli(bad, tmp_path / "bad.json") == 2
    assert not list(tmp_path.glob("bad.json")) and not list(tmp_path.glob("bad.diagnostic.json"))


def test_cli_self_target_option_runs_only_with_explicit_alias_and_marks_output(
    tmp_path, monkeypatch
):
    targets = tmp_path / "self-targets.json"
    targets.write_text(json.dumps(_self_payload()), encoding="utf-8")
    monkeypatch.setattr(observer, "local_host_addresses", lambda: frozenset({HOSTS["PC5"]}))
    monkeypatch.setattr(observer, "dns_resolver", lambda host: {host})

    def fake_run(self, path, progress=None):
        fake = FakeClock()
        self.clock = observer.Clock(fake.monotonic_ns, fake.wall, fake.sleep)
        self.probe = lambda host, port, timeout: (True, None)
        self.heartbeat_reader = SyntheticReader(fake.wall)
        self.service_check = HEALTHY_SERVICE
        ORIGINAL_RUN(self, path, progress=progress)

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
                "--progress-log",
                str(tmp_path / "self-out" / "self.progress.jsonl"),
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


def _run_with_progress(tmp_path, *, duration=1_200, stalls=None, **options):
    return _observe(tmp_path, duration=duration, stalls=stalls, name="progress", **options)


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
    samples, log = _run_with_progress(tmp_path, stalls={60: 61})  # beyond the 60 s grace
    records = _records(log)
    assert records[0]["timing"] == "late"
    assert records[0]["intervalEndMonoOffsetNs"] == 600 * NS
    assert records[0]["monoOffsetNs"] == 661 * NS
    assert records[1]["timing"] == "on-time"

    result = observer.verify_progress(samples, log)
    assert result["verified"] is False
    assert result["verifiedIntervals"] == 1
    assert [row["endOffsetSeconds"] for row in result["lateIntervals"]] == [600]
    assert [row["endOffsetSeconds"] for row in result["missingIntervals"]] == [600]
    assert result["lastVerifiedContiguousInterval"] is None


def _running_copy(tmp_path, samples, log, lines_kept=66):
    running = tmp_path / "running.samples.jsonl"
    lines = samples.read_bytes().splitlines()
    running.write_bytes(b"\n".join(lines[:lines_kept]) + b"\n")
    running_log = tmp_path / "running-progress.jsonl"
    _write(running_log, [_records(log)[0]])
    last_utc = _records(running)[-1]["sample"]["utc"]
    return running, running_log, observer._parse_utc(last_utc, "utc")


def test_unclosed_current_interval_is_not_missing_while_running(tmp_path):
    """Review finding 4: a running window is verified only so far, never a final 0."""
    samples, log = _run_with_progress(tmp_path)
    running, running_log, last = _running_copy(tmp_path, samples, log)

    result = observer.verify_progress(running, running_log, now=last + timedelta(seconds=5))
    assert result["verified"] is False and result["verifiedSoFar"] is True
    assert result["status"] == "IN_PROGRESS"
    assert result["expectedIntervals"] == 1
    assert result["missingIntervals"] == []
    assert result["lastVerifiedContiguousIntervalEndOffsetSeconds"] == 600
    assert observer.verify_exit_code(result) == 5


def test_a_stopped_observer_is_stalled_and_never_exits_0(tmp_path, capsys):
    samples, log = _run_with_progress(tmp_path)
    running, running_log, last = _running_copy(tmp_path, samples, log)

    result = observer.verify_progress(running, running_log, now=last + timedelta(seconds=61))
    assert result["status"] == "STALLED" and result["verified"] is False
    assert observer.verify_exit_code(result) == 3
    # the CLI compares against the real clock; the synthetic window lies in the past
    assert observer.main(
        ["verify-progress", "--samples", str(running), "--progress-log", str(running_log)]
    ) == 3
    assert json.loads(capsys.readouterr().out)["status"] == "STALLED"
    header_only = _write(tmp_path / "header.samples.jsonl", _records(samples)[:1])
    empty_log = _write(tmp_path / "empty.progress.jsonl", [])
    empty_log.write_text("", encoding="utf-8")
    assert observer.main(
        ["verify-progress", "--samples", str(header_only), "--progress-log", str(empty_log)]
    ) == 3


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
        self.heartbeat_reader = SyntheticReader(fake.wall)
        self.service_check = HEALTHY_SERVICE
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


# --- task_f38c085decda: on-time grace, final verdict, device health, failures, limits -------------


def _first_interval(log):
    return _records(log)[0]["interval"]


@pytest.mark.parametrize(
    "stall, timing",
    [(0, "on-time"), (5, "on-time"), (60, "on-time"), (60.000000001, "late")],
)
def test_a_record_within_60_seconds_after_the_boundary_is_on_time(tmp_path, stall, timing):
    """Review finding 1: only nanosecond-exact records counted; the grace is now 60 s, fixed."""
    samples, log = _run_with_progress(tmp_path, stalls={60: stall})
    record = _records(log)[0]
    assert record["timing"] == timing
    assert record["monoOffsetNs"] == 600 * NS + round(stall * NS)
    result = observer.verify_progress(samples, log)
    if timing == "on-time":
        assert result["status"] == "OK" and result["verified"] is True
        assert observer.verify_exit_code(result) == 0
    else:
        assert result["status"] == "INCOMPLETE"
        assert [row["endOffsetSeconds"] for row in result["missingIntervals"]] == [600]
        assert observer.verify_exit_code(result) == 3


@pytest.mark.parametrize(
    "mutate",
    [
        lambda policy: policy.update(onTimeGraceSeconds=120),
        lambda policy: policy.update(heartbeatFreshSeconds=60),
        lambda policy: policy.update(heartbeatDepartureSeconds=600),
        lambda policy: policy.update(heartbeatSourceClockBoundSeconds=30),
        lambda policy: policy.update(failureRunSeconds=600),
        lambda policy: policy.update(intervalAbnormalSampleLimit=30),
        lambda policy: policy.update(windowAbnormalSamplePpmLimit=160_000),
        lambda policy: policy["basis"].update(heartbeatFreshSeconds="chosen later"),
        lambda policy: policy.update(extra=1),
    ],
)
def test_thresholds_fixed_in_the_header_cannot_be_changed_afterwards(tmp_path, mutate):
    samples, log = _run_with_progress(tmp_path)
    records = _records(samples)
    mutate(records[0]["header"]["progressPolicy"])
    edited = _write(tmp_path / "policy.samples.jsonl", records)
    with pytest.raises(observer.ObserverInputError, match="progressPolicy"):
        observer.summarize(edited)
    with pytest.raises(observer.ObserverInputError, match="progressPolicy"):
        observer.verify_progress(edited, log)


def test_the_header_records_the_thresholds_and_their_basis(tmp_path):
    samples, _ = _run_with_progress(tmp_path)
    policy = _records(samples)[0]["header"]["progressPolicy"]
    assert policy["intervalSeconds"] == 600
    assert (
        policy["onTimeGraceSeconds"],
        policy["heartbeatFreshSeconds"],
        policy["heartbeatDepartureSeconds"],
    ) == (60, 15, 60)
    assert "FIVE_NODE_FRESHNESS_SECONDS" in policy["basis"]["heartbeatFreshSeconds"]
    assert "AC-07" in policy["basis"]["heartbeatDepartureSeconds"]


@pytest.mark.parametrize(
    "stall, edit, message",
    [
        (61, lambda r: r.update(timing="on-time"), "on-time rule"),
        (0, lambda r: r.update(writtenMonoOffsetNs=661 * NS), "before the next sample"),
        (0, lambda r: r.update(writtenMonoOffsetNs=605 * NS), "write time does not match"),
        (0, lambda r: r.update(writtenUtc="2020-01-01T00:00:00.000000Z"), "write time does not match"),
        (0, lambda r: r.update(writtenUtc="2026-12-30T00:00:00Z"), "write time is malformed"),
        (0, lambda r: r.update(writtenUtc=None), "write time is malformed"),
        (0, lambda r: r.update(timing="late"), "on-time rule"),
        (0, lambda r: r.update(writtenMonoOffsetNs=r["monoOffsetNs"] - 1), "write offset"),
        (0, lambda r: r["interval"]["devices"]["PC2"].update(verdict="STALE"), "interval summary"),
        (0, lambda r: r["interval"].update(status="UNHEALTHY"), "interval summary"),
        (0, lambda r: r.update(limitations=["heartbeat-reader-unconfigured"]), "not bound"),
        (0, lambda r: r.update(selfObserved=True), "not bound"),
        (0, lambda r: r.update(sampleUtc="2020-01-01T00:00:00.000000Z"), "sample time"),
    ],
)
def test_rewritten_ten_minute_records_are_refused(tmp_path, stall, edit, message):
    samples, log = _run_with_progress(tmp_path, stalls={60: stall})
    records = _records(log)
    edit(records[0])
    _write(log, records)
    with pytest.raises(observer.ObserverInputError, match=message):
        observer.verify_progress(samples, log)


def test_real_clock_records_are_on_time_and_verify_exits_0(tmp_path, capsys):
    """A short real-clock run: real sleeps, real loopback connects, synthetic heartbeats."""
    server = socket.socket()
    server.bind(("127.0.0.1", 0))
    server.listen(32)
    port = server.getsockname()[1]
    plan = observer.load_plan(
        _payload(),
        duration_seconds=4,
        cadence_seconds=1,
        max_gap_seconds=2,
        connect_timeout=0.5,
        progress_interval_seconds=2,
    )
    path = tmp_path / "realclock.samples.jsonl"
    log = _log_for(path)
    try:
        with log.open("x", encoding="utf-8", newline="\n") as handle:
            observer.Observer(
                plan,
                probe=lambda host, port_, timeout: observer.tcp_probe("127.0.0.1", port, timeout),
                heartbeat_reader=SyntheticReader(time.time),
                service_check=HEALTHY_SERVICE,
            ).run(
                path,
                progress=lambda record: handle.write(
                    json.dumps(record, sort_keys=True, separators=(",", ":")) + "\n"
                ),
            )
    finally:
        server.close()
    records = _records(log)
    assert [r["intervalEndMonoOffsetNs"] for r in records] == [2 * NS, 4 * NS]
    assert all(r["timing"] == "on-time" for r in records)
    assert all(0 < r["monoOffsetNs"] - r["intervalEndMonoOffsetNs"] < 60 * NS for r in records)
    assert all(r["interval"]["status"] == "HEALTHY" for r in records)
    assert observer.main(["verify-progress", "--samples", str(path), "--progress-log", str(log)]) == 0
    result = json.loads(capsys.readouterr().out)
    assert result["verified"] is True and result["serviceHealth"]["status"] == "HEALTHY"
    # The window itself is a short dry run: complete but never publishable.
    assert observer.final_exit_code(observer.summarize(path), result) == 4


@pytest.mark.parametrize("keep", [0, 3, 143])
def test_a_24h_window_missing_any_ten_minute_record_cannot_pass(tmp_path, keep):
    """Review finding 2: 3 of 144 records used to summarize 0 and import MEASURED_PASS."""
    samples, log = _observe(tmp_path)
    records = _records(log)
    assert len(records) == 144
    _write(log, records[:keep]) if keep else log.write_text("", encoding="utf-8")
    summary = observer.summarize(samples)
    assert summary["publishable"] and observer.exit_code(summary) == 0  # continuity alone
    assert observer.main(
        ["summarize", "--samples", str(samples), "--progress-log", str(log)]
    ) == 3
    with pytest.raises(EvidenceImportError, match="recordIntegrity=INCOMPLETE"):
        _import(summary, samples)


def _reader_with(alias, rule):
    return lambda wall: SyntheticReader(wall, overrides={alias: rule})


def _stuck(first_call, last_call, initial_age):
    """A heartbeat that stops advancing for calls first..last (its age grows by the cadence)."""
    frozen = {}

    def rule(now, call):
        if first_call <= call <= last_call:
            frozen.setdefault("at", now - initial_age)
            return observer.HeartbeatReading(
                observer._utc(frozen["at"]), observer._utc(now), True
            )
        return _hb(now, 2)

    return rule


@pytest.mark.parametrize(
    "rule, verdict, departed, status, reason",
    [
        (lambda now, call: _hb(now, 15.0), "FRESH", False, "HEALTHY", None),
        (_stuck(59, 60, 5.001), "STALE", False, "UNHEALTHY", "PC3:heartbeat-stale"),
        (lambda now, call: _hb(now, -0.5 if call == 60 else 2), "FUTURE", False,
         "UNHEALTHY", "PC3:heartbeat-future"),
        (_stuck(25, 31, 1), "FRESH", True, "UNHEALTHY", "PC3:heartbeat-departed"),
        # Stuck for 59 s: below the departure limit, but five stale samples exceed three.
        (_stuck(25, 30, 9), "FRESH", False, "UNHEALTHY", "PC3:abnormal-samples-over-limit"),
        (_stuck(25, 27, 9), "FRESH", False, "HEALTHY", None),  # two stale samples: recorded
        (lambda now, call: _hb(now, 30 if call == 30 else 2), "FRESH", False,
         "UNHEALTHY", "PC3:heartbeat-regressed"),
        (lambda now, call: _hb(now, 2, authenticated=False), "UNVERIFIED", False,
         "UNVERIFIED", "PC3:heartbeat-unverified"),
        (lambda now, call: None, "UNVERIFIED", False, "UNVERIFIED", "PC3:heartbeat-unverified"),
        (lambda now, call: _hb(now, 2, source_offset=-10), "UNVERIFIED", False,
         "UNVERIFIED", "PC3:heartbeat-unverified"),
        (lambda now, call: "not a reading", "UNVERIFIED", False,
         "UNVERIFIED", "PC3:heartbeat-unverified"),
    ],
    ids=[
        "fresh-at-15s", "stale-over-15s", "future", "departed-over-60s", "stuck-59s",
        "stuck-29s-control",
        "regressed",
        "unauthenticated-registration-default", "missing-device", "source-clock-off",
        "malformed",
    ],
)
def test_each_device_heartbeat_is_judged_in_every_ten_minute_record(
    tmp_path, rule, verdict, departed, status, reason
):
    # One hour: two stale samples stay within the 1 % window share, so only the interval decides.
    samples, log = _run_with_progress(tmp_path, duration=3_600, reader=_reader_with("PC3", rule))
    interval = _first_interval(log)
    pc3 = interval["devices"]["PC3"]
    assert set(interval["devices"]) == set(HOSTS)
    assert pc3["verdict"] == verdict and pc3["departed"] is departed
    assert interval["status"] == status
    assert interval["dns"]["ok"] is True and interval["tls"]["ok"] is True
    if reason is None:
        assert pc3["healthy"] is True and interval["reasons"] == []
    else:
        assert pc3["healthy"] is False and reason in interval["reasons"]
    if verdict in {"FRESH", "STALE"}:
        assert pc3["latestHeartbeatAt"].endswith("Z") and pc3["ageMillis"] >= 0
    if verdict == "UNVERIFIED":  # a registration default is never shown as a heartbeat
        assert pc3["latestHeartbeatAt"] is None and pc3["ageMillis"] is None
    if departed:
        assert pc3["maxAgeMillis"] == 61_000
    if reason is None:  # 15 s at the record, or the 29 s control with two stale samples
        assert pc3["maxAgeMillis"] in (15_000, 29_000)
    result = observer.verify_progress(samples, log)
    assert result["status"] == "OK"  # the record chain is intact either way
    assert result["serviceHealth"]["status"] == ("HEALTHY" if status == "HEALTHY" else status)
    assert observer.verify_exit_code(result) == (0 if status == "HEALTHY" else 1)


def test_every_device_row_carries_time_age_and_verdict(tmp_path):
    _, log = _run_with_progress(tmp_path)
    for record in _records(log):
        for row in record["interval"]["devices"].values():
            assert row["verdict"] == "FRESH" and row["ageMillis"] == 2_000
            assert row["maxAgeMillis"] == 2_000 and row["healthy"] is True
            assert observer._parse_utc(row["latestHeartbeatAt"], "t")


def test_tcp_unreachable_targets_are_not_healthy(tmp_path):
    """Review finding 3: five unreachable targets used to give coverage 1e6 and exit 0."""
    samples, log = _run_with_progress(
        tmp_path, probe=lambda host, port, timeout: (False, "refused")
    )
    interval = _first_interval(log)
    assert interval["status"] == "UNHEALTHY"
    for alias in HOSTS:
        assert f"{alias}:abnormal-run-over-limit" in interval["reasons"]
        assert f"{alias}:abnormal-samples-over-limit" in interval["reasons"]
    result = observer.verify_progress(samples, log)
    assert result["serviceHealth"]["status"] == "UNHEALTHY"
    assert observer.verify_exit_code(result) == 1


@pytest.mark.parametrize(
    "service, reasons, dns_error",
    [
        (
            lambda e, t: {
                "dns": {"ok": False, "error": "gaierror", "addressCount": 0},
                "tls": {"ok": True, "error": None},
            },
            ["dns-failed"],
            "gaierror",
        ),
        (
            lambda e, t: {
                "dns": {"ok": True, "error": None, "addressCount": 2},
                "tls": {"ok": False, "error": "certificate_unverified"},
            },
            ["tls-failed"],
            None,
        ),
        (
            lambda e, t: (_ for _ in ()).throw(TimeoutError("synthetic")),
            ["dns-failed", "tls-failed"],
            "TimeoutError",
        ),
        (lambda e, t: {"dns": "ok"}, ["dns-failed", "tls-failed"], "malformed"),
    ],
)
def test_dns_and_tls_results_are_recorded_and_failures_are_unhealthy(
    tmp_path, service, reasons, dns_error
):
    samples, log = _run_with_progress(tmp_path, service=service)
    interval = _first_interval(log)
    assert interval["status"] == "UNHEALTHY" and interval["reasons"] == reasons
    assert interval["dns"]["error"] == dns_error
    assert observer.verify_exit_code(observer.verify_progress(samples, log)) == 1
    # only the boundary samples carry a DNS/TLS check
    checked = [r["sample"]["seq"] for r in _records(samples)[1:-1] if r["sample"]["service"]]
    assert checked == [60, 120]


def test_reader_errors_are_recorded_and_the_observation_continues(tmp_path):
    samples, log = _run_with_progress(
        tmp_path,
        duration=3_600,  # three abnormal samples of 360 stay within the 1 % window share
        reader=lambda wall: SyntheticReader(wall, fail_on=lambda call: 10 <= call <= 12),
    )
    rows = [r["sample"]["heartbeats"]["PC1"] for r in _records(samples)[1:-1]]
    assert [row["error"] for row in rows[9:12]] == ["ConnectionResetError"] * 3
    assert rows[12]["authenticated"] is True and rows[-1]["authenticated"] is True
    pc1 = _first_interval(log)["devices"]["PC1"]
    # A 30 s reader outage is recorded with its times but does not fail the interval.
    assert pc1["unverifiedSamples"] == pc1["abnormalSamples"] == 3 and pc1["healthy"] is True
    assert pc1["abnormalRuns"] == [
        {
            "startUtc": _sample(samples, 10)["utc"],
            "endUtc": _sample(samples, 13)["utc"],
            "millis": 30_000,
            "open": False,
            "overLimit": False,
            "kinds": ["unverified"],
        }
    ]
    assert _first_interval(log)["status"] == "HEALTHY"
    result = observer.verify_progress(samples, log)
    assert result["status"] == "OK" and result["serviceHealth"]["status"] == "HEALTHY"
    assert observer.verify_exit_code(result) == 0


def test_a_reader_outage_over_60_seconds_is_unverified(tmp_path):
    samples, log = _run_with_progress(
        tmp_path, reader=lambda wall: SyntheticReader(wall, fail_on=lambda call: 10 <= call <= 16)
    )
    interval = _first_interval(log)
    assert interval["status"] == "UNVERIFIED"
    assert interval["reasons"] == sorted(
        f"{alias}:unverified-{rule}-over-limit" for alias in HOSTS for rule in ("run", "samples")
    )
    assert interval["devices"]["PC1"]["longestAbnormalRunMillis"] == 70_000
    result = observer.verify_progress(samples, log)
    assert result["serviceHealth"]["status"] == "UNVERIFIED"
    assert observer.verify_exit_code(result) == 1


def test_a_hung_reader_times_out_is_not_stacked_and_the_window_still_ends(tmp_path):
    release = threading.Event()

    class HungReader:
        kind = "synthetic-hung"
        calls = 0

        def read(self, aliases):
            self.calls += 1
            release.wait(5.0)
            return {}

    reader = HungReader()
    try:
        samples, log = _run_with_progress(tmp_path, reader=reader, connect_timeout=0.2)
    finally:
        release.set()
    rows = [r["sample"]["heartbeats"]["PC4"]["error"] for r in _records(samples)[1:-1]]
    assert rows[0] == "reader_timeout" and set(rows[1:]) <= {"reader_busy", "reader_timeout"}
    assert reader.calls < len(rows)  # a busy reader is reported, not called again
    assert "end" in _records(samples)[-1]
    assert all(r["interval"]["status"] == "UNVERIFIED" for r in _records(log))


def test_the_cli_reader_is_unconfigured_and_never_passes(tmp_path):
    samples, log = _run_with_progress(tmp_path, reader=observer.UnconfiguredHeartbeatReader())
    record = _records(log)[0]
    assert "heartbeat-reader-unconfigured" in record["limitations"]
    assert all(row["verdict"] == "UNVERIFIED" for row in record["interval"]["devices"].values())
    result = observer.verify_progress(samples, log)
    assert result["serviceHealth"]["status"] == "UNVERIFIED"
    assert observer.verify_exit_code(result) == 1


@pytest.mark.parametrize(
    "reader, message",
    [
        (lambda wall: observer.UnconfiguredHeartbeatReader(), "serviceHealth=UNVERIFIED"),
        (_reader_with("PC2", lambda now, call: _hb(now, 20 if call == 4_320 else 2)),
         "serviceHealth=UNHEALTHY"),
    ],
    ids=["unconfigured-reader", "one-stale-record"],
)
def test_a_24h_window_with_unverified_or_unhealthy_devices_cannot_pass(tmp_path, reader, message):
    samples, log = _observe(tmp_path, reader=reader)
    summary = observer.summarize(samples)
    assert summary["publishable"] and summary["coveragePpm"] == 1_000_000
    result = observer.verify_progress(samples, log)
    assert result["status"] == "OK"  # records intact; health is reported separately
    assert observer.final_exit_code(summary, result) == 1
    with pytest.raises(EvidenceImportError, match=message):
        _import(summary, samples)


def test_a_failed_record_write_is_reported_and_the_observation_continues(tmp_path, capsys):
    written = []

    def flaky(record):
        if not written:
            written.append(None)
            raise OSError("disk full")
        written.append(record)

    samples, log = _observe(tmp_path, duration=1_200, progress=flaky)
    assert "ten-minute record write failed (OSError); observation continues" in capsys.readouterr().err
    assert [r["intervalEndMonoOffsetNs"] for r in written[1:]] == [1_200 * NS]
    _write(log, written[1:])
    result = observer.verify_progress(samples, log)
    assert result["status"] == "INCOMPLETE"
    assert [row["endOffsetSeconds"] for row in result["missingIntervals"]] == [600]


def test_gaps_inside_an_interval_are_counted_in_its_record(tmp_path):
    _, log = _run_with_progress(tmp_path, stalls={30: 100})
    interval = _first_interval(log)
    assert interval["telemetryGapCount"] == 1
    assert interval["longestSampleGapMillis"] >= 100_000
    assert _records(log)[1]["interval"]["telemetryGapCount"] == 0


def test_self_observed_ten_minute_records_state_the_limitation(tmp_path):
    samples, log = _observe(
        tmp_path,
        duration=1_200,
        payload=_self_payload(),
        local_addresses={HOSTS["PC5"]},
        resolver=lambda host: {host},
        self_observed_target="PC5",
    )
    for record in _records(log):
        assert record["selfObserved"] is True
        assert record["selfObservedTargetAlias"] == "PC5"
        assert record["independentExternalObservation"] is False
        assert "self-observed-not-independent" in record["limitations"]
    result = observer.verify_progress(samples, log)
    assert result["selfObserved"] is True and "self-observed-not-independent" in result["limitations"]
    hidden = _records(log)
    hidden[0]["limitations"] = []
    _write(log, hidden)
    with pytest.raises(observer.ObserverInputError, match="not bound"):
        observer.verify_progress(samples, log)


def test_an_interrupted_cli_run_exits_3(tmp_path, monkeypatch, capsys):
    targets = tmp_path / "targets.json"
    targets.write_text(json.dumps(_payload()), encoding="utf-8")
    monkeypatch.setattr(observer, "local_host_addresses", lambda: frozenset())
    monkeypatch.setattr(observer, "dns_resolver", lambda host: {host})

    def interrupted(self, path, progress=None):
        path.write_bytes(b"")
        raise KeyboardInterrupt

    monkeypatch.setattr(observer.Observer, "run", interrupted)
    assert observer.main(
        [
            "run",
            "--targets", str(targets),
            "--out-dir", str(tmp_path / "out"),
            "--label", "cut",
            "--progress-log", str(tmp_path / "cut.progress.jsonl"),
        ]
    ) == 3
    assert "interrupted" in capsys.readouterr().err


def test_run_requires_a_progress_log(tmp_path):
    targets = tmp_path / "targets.json"
    targets.write_text(json.dumps(_payload()), encoding="utf-8")
    with pytest.raises(SystemExit) as caught:
        observer.main(
            ["run", "--targets", str(targets), "--out-dir", str(tmp_path), "--label", "x"]
        )
    assert caught.value.code == 2


@pytest.mark.parametrize(
    "change, message",
    [
        (lambda p: p.pop("service"), "and service"),
        (lambda p: p["service"].update(host="192.0.2.80"), "must be a DNS name"),
        (lambda p: p["service"].update(host="localhost"), "loopback"),
        (lambda p: p["service"].update(alias="PC1"), "service alias must differ"),
        (lambda p: p["service"].update(port=0), "invalid endpoint"),
        (lambda p: p["service"].update(caFile=""), "caFile"),
        (lambda p: p["service"].update(extra=1), "exactly alias, host, port and caFile"),
    ],
)
def test_the_service_endpoint_is_validated_without_echoing_it(change, message):
    payload = _payload()
    change(payload)
    with pytest.raises(observer.ObserverInputError, match=message) as caught:
        observer.load_plan(payload)
    assert "192.0.2.80" not in str(caught.value) and SERVICE_HOST not in str(caught.value)


def test_a_service_on_the_observer_host_needs_the_self_observation_exception():
    with pytest.raises(observer.ObserverInputError, match="service SVC is this observer host"):
        observer.load_plan(
            _payload(), local_addresses={"192.0.2.90"}, resolver=lambda h: {"192.0.2.90"}
            if h == SERVICE_HOST else {h}
        )


def test_tls_check_against_a_plain_tcp_listener_fails_closed():
    server = socket.socket()
    server.bind(("127.0.0.1", 0))
    server.listen(1)
    port = server.getsockname()[1]
    stop = threading.Event()

    def close_on_accept():
        server.settimeout(2.0)
        try:
            conn, _ = server.accept()
            conn.close()
        except OSError:
            pass

    thread = threading.Thread(target=close_on_accept)
    thread.start()
    try:
        result = observer.tls_check("127.0.0.1", port, None, 1.0)
    finally:
        stop.set()
        thread.join()
        server.close()
    assert result["ok"] is False and observer._ERROR.fullmatch(result["error"])
    assert observer.dns_check("localhost", 443, 2.0)["ok"] is True
    unconfigured = observer.default_service_check(None, 1.0)
    assert unconfigured["dns"]["error"] == unconfigured["tls"]["error"] == "not_configured"


def test_the_example_targets_file_loads_with_synthetic_values_only():
    path = Path(__file__).resolve().parents[1] / "tools/external_monotonic_observer.targets.example.json"
    payload = json.loads(path.read_text(encoding="utf-8"))
    plan = observer.load_plan(payload)
    assert plan.service is not None and plan.service.host.endswith(".example")
    assert all(
        ipaddress.ip_address(t.host) in ipaddress.ip_network("192.0.2.0/24") for t in plan.targets
    )


# --- task_cea019801afb + review of c1bbafa9: one abnormal-sample rule per device ---------------


def _sample(samples, seq):
    return _records(samples)[seq]["sample"]


def _failing_probe(alias, seqs):
    """Fail one target's TCP probe on the given sample numbers (its own call count)."""
    calls = {"n": 0}
    failing = seqs if callable(seqs) else seqs.__contains__

    def probe(host, port, timeout):
        if host == HOSTS[alias]:
            calls["n"] += 1
            return (False, "timeout") if failing(calls["n"]) else (True, None)
        return True, None

    return probe




@pytest.mark.parametrize(
    "seqs, stalls, millis, status, reasons",
    [
        (range(20, 21), None, 10_000, "HEALTHY", []),  # one lost probe: recorded, not failed
        (range(20, 23), None, 30_000, "HEALTHY", []),  # three samples: at the limit
        (range(20, 24), None, 40_000, "UNHEALTHY", ["PC2:abnormal-samples-over-limit"]),
        # three samples whose run lasts 60 s - 1 ns, then exactly 60 s (the next sample is late)
        (range(20, 23), {23: 29.999999999}, 59_999, "HEALTHY", []),
        (range(20, 23), {23: 30}, 60_000, "UNHEALTHY", ["PC2:abnormal-run-over-limit"]),
    ],
    ids=["single", "three-samples", "four-samples", "run-60s-minus-1ns", "run-exactly-60s"],
)
def test_a_device_fails_on_a_60_second_run_or_more_than_three_abnormal_samples(
    tmp_path, seqs, stalls, millis, status, reasons
):
    samples, log = _run_with_progress(
        tmp_path, duration=3_600, probe=_failing_probe("PC2", set(seqs)), stalls=stalls
    )
    interval = _first_interval(log)
    pc2 = interval["devices"]["PC2"]
    assert pc2["tcpUnreachableSamples"] == pc2["abnormalSamples"] == len(seqs)
    assert [(r["kinds"], r["millis"], r["open"]) for r in pc2["abnormalRuns"]] == [
        (["tcp"], millis, False)
    ]
    assert pc2["abnormalRuns"][0]["overLimit"] is ("PC2:abnormal-run-over-limit" in reasons)
    assert pc2["abnormalRuns"][0]["startUtc"] == _sample(samples, seqs[0])["utc"]
    assert pc2["abnormalRuns"][0]["endUtc"] == _sample(samples, seqs[-1] + 1)["utc"]
    assert interval["status"] == status and interval["reasons"] == reasons
    assert pc2["healthy"] is (status == "HEALTHY")
    result = observer.verify_progress(samples, log)
    assert result["serviceHealth"]["status"] == status
    # Short failures are never hidden: the window totals show them even when healthy.
    totals = result["serviceHealth"]["devices"]["PC2"]
    assert totals["abnormalSamples"] == len(seqs) and totals["tcpUnreachableSamples"] == len(seqs)
    assert totals["sampleCount"] == len(_records(samples)) - 2
    assert totals["withinWindowLimit"] is (len(seqs) <= 3)


@pytest.mark.parametrize("first, status", [(59, "HEALTHY"), (58, "UNHEALTHY")])
def test_a_run_across_the_boundary_keeps_its_start(tmp_path, first, status):
    """Failures from sample `first` to 63 straddle the 600 s boundary (record sample 60).

    Each interval holds at most three of them, so only the carried run start can fail the second.
    """
    samples, log = _run_with_progress(  # 100 minutes: five abnormal samples stay within 1 %
        tmp_path, duration=6_000, probe=_failing_probe("PC4", set(range(first, 64)))
    )
    one, two = (r["interval"]["devices"]["PC4"] for r in _records(log)[:2])
    assert [(r["open"], r["overLimit"]) for r in one["abnormalRuns"]] == [(True, False)]
    assert one["abnormalRuns"][0]["millis"] == (60 - first) * 10_000
    assert one["healthy"] is True and one["abnormalRuns"][0]["endUtc"] is None
    assert two["abnormalSamples"] == 3
    assert [(r["startUtc"], r["endUtc"], r["millis"]) for r in two["abnormalRuns"]] == [
        (_sample(samples, first)["utc"], _sample(samples, 64)["utc"], (64 - first) * 10_000)
    ]
    assert two["healthy"] is (status == "HEALTHY")
    result = observer.verify_progress(samples, log)
    assert result["status"] == "OK" and result["serviceHealth"]["status"] == status
    if status == "UNHEALTHY":
        assert [row["endOffsetSeconds"] for row in result["serviceHealth"]["unhealthyIntervals"]] == [
            1_200
        ]
        assert result["serviceHealth"]["unhealthyIntervals"][0]["reasons"] == [
            "PC4:abnormal-run-over-limit"
        ]


def _unauthenticated_on(alias, calls):
    return _reader_with(
        alias, lambda now, call: _hb(now, 2, authenticated=call not in calls)
    )


@pytest.mark.parametrize(
    "calls, stalls, status, reasons",
    [
        (range(20, 23), None, "HEALTHY", []),
        (range(20, 24), None, "UNVERIFIED", ["PC5:unverified-samples-over-limit"]),
        (range(20, 23), {23: 30}, "UNVERIFIED", ["PC5:unverified-run-over-limit"]),
        (range(60, 61), None, "UNVERIFIED", ["PC5:heartbeat-unverified"]),  # at the record
    ],
    ids=["three", "four", "60s-run", "at-record"],
)
def test_unverified_readings_alone_make_an_interval_unverified_not_unhealthy(
    tmp_path, calls, stalls, status, reasons
):
    samples, log = _run_with_progress(
        tmp_path, duration=3_600, reader=_unauthenticated_on("PC5", set(calls)), stalls=stalls
    )
    interval = _first_interval(log)
    assert interval["status"] == status and interval["reasons"] == reasons
    assert interval["devices"]["PC5"]["unverifiedSamples"] == len(calls)
    assert observer.verify_exit_code(observer.verify_progress(samples, log)) == (
        0 if status == "HEALTHY" else 1
    )


def test_an_unverified_run_across_the_boundary_fails_both_records_for_their_own_reasons(tmp_path):
    samples, log = _run_with_progress(tmp_path, reader=_unauthenticated_on("PC1", set(range(58, 65))))
    one, two = (r["interval"] for r in _records(log))
    assert one["reasons"] == ["PC1:heartbeat-unverified"]  # unverified at its own record
    assert two["reasons"] == ["PC1:unverified-run-over-limit", "PC1:unverified-samples-over-limit"]
    run = two["devices"]["PC1"]["abnormalRuns"][0]
    assert run["startUtc"] == _sample(samples, 58)["utc"] and run["millis"] == 70_000


def test_a_heartbeat_regression_across_the_boundary_is_caught(tmp_path):
    reader = _reader_with("PC3", lambda now, call: _hb(now, 30 if call == 61 else 2))
    samples, log = _run_with_progress(tmp_path, reader=reader)
    one, two = (r["interval"] for r in _records(log))
    assert one["status"] == "HEALTHY"
    assert "PC3:heartbeat-regressed" in two["reasons"] and two["status"] == "UNHEALTHY"


def test_a_single_future_reading_inside_the_interval_is_recorded_not_failed(tmp_path):
    reader = _reader_with("PC2", lambda now, call: _hb(now, -0.5 if call == 30 else 2))
    samples, log = _run_with_progress(tmp_path, reader=reader)
    pc2 = _first_interval(log)["devices"]["PC2"]
    assert pc2["futureSamples"] == 1 and pc2["healthy"] is True
    assert [(r["kinds"], r["millis"]) for r in pc2["abnormalRuns"]] == [(["future"], 10_000)]


def test_review_2b_alternating_tcp_and_unverified_minutes_are_one_run(tmp_path):
    """Gemini's reproduction 2b: 60 s of TCP failure, then 60 s unverified, alternating for 30 min.

    Counted per kind this passed as HEALTHY with 59 of 60 samples abnormal; it is one run.
    """
    tcp = lambda call: call <= 180 and ((call - 1) // 6) % 2 == 0  # noqa: E731
    reader = _reader_with(
        "PC1", lambda now, call: _hb(now, 2, authenticated=not (call <= 180 and not tcp(call)))
    )
    samples, log = _observe(
        tmp_path, duration=1_800, probe=_failing_probe("PC1", tcp), reader=reader
    )
    records = _records(log)
    for record in records:
        pc1 = record["interval"]["devices"]["PC1"]
        assert pc1["abnormalSamples"] == 60 and pc1["healthy"] is False
        assert [r["kinds"] for r in pc1["abnormalRuns"]] == [["tcp", "unverified"]]
        assert record["interval"]["status"] == "UNHEALTHY"
        assert "PC1:abnormal-run-over-limit" in record["interval"]["reasons"]
    result = observer.verify_progress(samples, log)
    assert result["serviceHealth"]["status"] == "UNHEALTHY"
    totals = result["serviceHealth"]["devices"]["PC1"]
    assert totals["tcpUnreachableSamples"] == 90 and totals["unverifiedSamples"] == 90
    assert totals["abnormalSamples"] == 180 and totals["abnormalRuns"] == 1
    assert observer.verify_exit_code(result) == 1


def test_review_2a_repeated_60_second_outages_over_24h_cannot_pass(tmp_path):
    """Gemini's reproduction 2a: six failed probes and one success, repeated for 24 hours.

    This imported as MEASURED_PASS with 84 % of the device's samples failed.
    """
    samples, log = _observe(tmp_path, probe=_failing_probe("PC1", lambda call: call % 7 != 0))
    summary = observer.summarize(samples)
    assert summary["publishable"] and summary["coveragePpm"] == 1_000_000
    result = observer.verify_progress(samples, log)
    assert result["status"] == "OK"
    health = result["serviceHealth"]
    assert health["status"] == "UNHEALTHY" and health["healthyIntervals"] == 0
    assert len(health["unhealthyIntervals"]) == 144
    assert "PC1:abnormal-window-over-limit" in health["windowReasons"]
    totals = health["devices"]["PC1"]
    assert totals["abnormalSamples"] == 8_640 - 8_640 // 7
    assert totals["abnormalPpm"] > 800_000 and totals["withinWindowLimit"] is False
    assert observer.final_exit_code(summary, result) == 1
    with pytest.raises(EvidenceImportError, match="serviceHealth=UNHEALTHY"):
        _import(summary, samples)


@pytest.mark.parametrize(
    "every, status, abnormal",
    [(30, "UNHEALTHY", 288), (120, "HEALTHY", 72)],
    ids=["two-per-interval-3.3pct", "one-per-20min-0.83pct"],
)
def test_the_24h_abnormal_sample_share_is_limited_to_1_percent(tmp_path, every, status, abnormal):
    """Every interval stays within three abnormal samples; only the window share decides."""
    samples, log = _observe(tmp_path, probe=_failing_probe("PC3", lambda call: call % every == 0))
    result = observer.verify_progress(samples, log)
    health = result["serviceHealth"]
    assert health["healthyIntervals"] == 144 and health["unhealthyIntervals"] == []
    assert health["status"] == status
    totals = health["devices"]["PC3"]
    assert totals["abnormalSamples"] == totals["tcpUnreachableSamples"] == abnormal
    assert totals["abnormalPpm"] == abnormal * 1_000_000 // 8_640
    assert totals["withinWindowLimit"] is (status == "HEALTHY")
    assert health["windowReasons"] == ([] if status == "HEALTHY" else ["PC3:abnormal-window-over-limit"])
    # The short failures are visible in every ten-minute record either way.
    assert all(r["interval"]["devices"]["PC3"]["abnormalSamples"] <= 3 for r in _records(log))
    assert sum(r["interval"]["devices"]["PC3"]["abnormalSamples"] for r in _records(log)) == abnormal


def test_a_run_after_the_last_ten_minute_boundary_is_judged(tmp_path):
    """Samples after the last boundary have no record; a 60 s run there still fails the window."""
    samples, log = _observe(
        tmp_path, duration=1_290, probe=_failing_probe("PC1", lambda call: call > 120)
    )
    assert len(_records(log)) == 2
    assert all(r["interval"]["status"] == "HEALTHY" for r in _records(log))
    health = observer.verify_progress(samples, log)["serviceHealth"]
    assert "PC1:abnormal-tail-run-over-limit" in health["windowReasons"]
    assert health["devices"]["PC1"]["tailAbnormalRunsOverLimit"] == 1
    assert health["status"] == "UNHEALTHY"


def _late_write_run(tmp_path, monkeypatch, delay):
    """A real write that took `delay` seconds after the 600 s sample (fsync of sample 60)."""
    plan = observer.load_plan(_payload(), duration_seconds=1_200, cadence_seconds=10)
    fake = FakeClock()
    calls = {"n": 0}
    real_fsync = observer.os.fsync

    def slow_fsync(fd):
        calls["n"] += 1
        if calls["n"] == 61:  # the header is the first write, sample 60 the 61st
            fake.now += round(delay * NS)
        real_fsync(fd)

    monkeypatch.setattr(observer.os, "fsync", slow_fsync)
    path = tmp_path / "late.samples.jsonl"
    log = _log_for(path)
    with log.open("x", encoding="utf-8", newline="\n") as handle:
        observer.Observer(
            plan,
            observer.Clock(fake.monotonic_ns, fake.wall, fake.sleep),
            lambda host, port, timeout: (True, None),
            SyntheticReader(fake.wall),
            HEALTHY_SERVICE,
        ).run(
            path,
            progress=lambda record: handle.write(
                json.dumps(record, sort_keys=True, separators=(",", ":")) + "\n"
            ),
        )
    return path, log


def test_review_condition_2_a_late_record_cannot_be_relabelled_on_time(tmp_path, monkeypatch):
    """Gemini's condition 2: editing writtenMonoOffsetNs alone turned a late record on time."""
    samples, log = _late_write_run(tmp_path, monkeypatch, 61)
    records = _records(log)
    assert records[0]["timing"] == "late"
    assert records[0]["writtenMonoOffsetNs"] == 661 * NS
    assert observer.verify_progress(samples, log)["status"] == "INCOMPLETE"
    # 1. the write offset alone: its own UTC contradicts it
    forged = copy.deepcopy(records)
    forged[0].update(writtenMonoOffsetNs=600 * NS, timing="on-time")
    _write(log, forged)
    with pytest.raises(observer.ObserverInputError, match="write time does not match"):
        observer.verify_progress(samples, log)
    # 2. offset and UTC together: the next sample, taken right after the write, is 61 s later
    forged[0]["writtenUtc"] = forged[0]["sampleUtc"]
    _write(log, forged)
    result = observer.verify_progress(samples, log)
    assert result["status"] == "INCOMPLETE" and result["verified"] is False
    assert [row["endOffsetSeconds"] for row in result["unprovenOnTimeIntervals"]] == [600]
    assert [row["endOffsetSeconds"] for row in result["missingIntervals"]] == [600]
    assert observer.verify_exit_code(result) == 3


def test_a_prompt_write_is_on_time_and_its_record_hash_is_listed(tmp_path, monkeypatch):
    samples, log = _late_write_run(tmp_path, monkeypatch, 5)
    record = _records(log)[0]
    assert record["timing"] == "on-time" and record["writtenMonoOffsetNs"] == 605 * NS
    result = observer.verify_progress(samples, log)
    assert result["status"] == "OK" and result["unprovenOnTimeIntervals"] == []
    lines = log.read_text(encoding="utf-8").splitlines()
    assert result["recordSha256"] == [
        {"interval": index + 1, "recordSha256": hashlib.sha256(line.encode()).hexdigest()}
        for index, line in enumerate(lines)
    ]
