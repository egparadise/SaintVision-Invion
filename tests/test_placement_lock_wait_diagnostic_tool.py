from tools.placement_lock_wait_diagnostic import classify, lock_events


def _report(*, modes, transaction=0, tuples=0, depth=1, timeout=0, wait_ms=100):
    return {
        "queueObservation": {
            "pgrowlocksModes": modes,
            "maxBlockingChainDepth": depth,
        },
        "serverLockWaits": {
            "transactionSegmentCount": transaction,
            "tupleSegmentCount": tuples,
            "events": [{"event": "acquired", "reportedWaitMs": wait_ms}],
        },
        "errorsBySqlstate": {"55P03": timeout} if timeout else {},
    }


def test_classify_supported_requires_baseline_and_fk_dropped_counterfactual():
    legacy = _report(
        modes=["For Key Share", "For No Key Update"], transaction=4, depth=1
    )
    control = _report(modes=[], tuples=2, depth=3, timeout=2, wait_ms=504)
    verdict, reasons = classify(legacy, control)
    assert verdict == "HYPOTHESIS_SUPPORTED"
    assert "fkDroppedControlSignature=True" in reasons


def test_classify_contradicted_when_fk_drop_keeps_depth_one_without_tuple_timeout():
    legacy = _report(
        modes=["For Key Share", "For No Key Update"], transaction=4, depth=1
    )
    control = _report(modes=[], transaction=4, depth=1)
    assert classify(legacy, control)[0] == "HYPOTHESIS_CONTRADICTED"


def test_classify_not_observed_for_incomplete_baseline():
    legacy = _report(modes=["For Key Share"], transaction=0)
    control = _report(modes=[], tuples=2, depth=3, timeout=1, wait_ms=504)
    assert classify(legacy, control)[0] == "NOT_OBSERVED"


def test_timeout_uses_only_the_uninterrupted_server_wait():
    lines = [
        "2026-12-31 00:00:00.100 UTC [71] LOG:  statement: BEGIN",
        "2026-12-31 00:00:02.910 UTC [71] LOG:  process 71 still waiting for "
        "ExclusiveLock on tuple (0,5) of relation 200 of database 300 after 10.235 ms",
        "2026-12-31 00:00:02.930 UTC [72] LOG:  process 72 still waiting for "
        "ShareLock on transaction 777 after 10.055 ms",
        "2026-12-31 00:00:03.211 UTC [72] LOG:  process 72 acquired "
        "ShareLock on transaction 777 after 291.302 ms",
        "2026-12-31 00:00:03.400 UTC [71] ERROR:  canceling statement due to lock timeout",
        "2026-12-31 00:00:03.420 UTC [72] ERROR:  canceling statement due to lock timeout",
        "2026-12-31 00:00:04.400 UTC [71] ERROR:  canceling statement due to lock timeout",
    ]
    events = lock_events(lines, {71: "first", 72: "second"}, {"777": "third"})
    assert [(e["backendId"], e["event"], e["reportedWaitMs"]) for e in events] == [
        ("first", "still-waiting", 10.235),
        ("second", "still-waiting", 10.055),
        ("second", "acquired", 291.302),
        ("first", "timed-out", 500.235),
    ]
    assert events[-1]["lockKind"] == "tuple" and events[-1]["serverIntervalMs"] == 490
    assert events[2]["holderAlias"] == "third"
    assert "777" not in repr(events) and "2026-" not in repr(events)


def test_unpaired_timeout_unobserved_pid_and_other_errors_never_supply_duration():
    waiting = ("2026-12-31 00:00:01.100 UTC [71] LOG:  process 71 still waiting for "
               "ShareLock on transaction 123 after 10.123 ms")
    timeout = "2026-12-31 00:00:01.590 UTC [71] ERROR:  canceling statement due to lock timeout"
    for lines in (
        [timeout], [waiting, timeout.replace("[71]", "[72]")],
        [waiting, timeout.replace("lock timeout", "statement timeout"), timeout],
        [waiting, timeout.replace("01.590", "00.590")],
        [waiting.replace("process 71", "process 72"), timeout],
        [waiting.replace("UTC", "local"), timeout],
    ):
        assert not any(e["event"] == "timed-out" for e in lock_events(lines, {71: "first"}, {}))


def test_no_contention_is_not_observed_and_only_completed_waits_count():
    baseline = _report(modes=["For Key Share", "For No Key Update"], transaction=4)
    idle = _report(modes=[], depth=0)
    assert classify(baseline, idle)[0] == "NOT_OBSERVED"
    control = _report(modes=[], tuples=1, depth=2, timeout=1)
    event = control["serverLockWaits"]["events"][0]
    event.update(event="still-waiting", reportedWaitMs=500)
    assert classify(baseline, control)[0] == "NOT_OBSERVED"
    for duration in (449.999, 450, 650, 650.001):
        event.update(event="timed-out", reportedWaitMs=duration)
        expected = "HYPOTHESIS_SUPPORTED" if 450 <= duration <= 650 else "NOT_OBSERVED"
        assert classify(baseline, control)[0] == expected
