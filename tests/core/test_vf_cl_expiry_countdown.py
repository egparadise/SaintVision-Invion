"""Clock-boundary, fail-closed, and enforcement-preservation tests for VF-CL expiry countdown."""

from __future__ import annotations

import copy
import datetime as dt
import hashlib
import json
from pathlib import Path

import pytest

from tools import check_vf_cl_registry as checker
from tools import create_vf_cl_ci_attestation_receipt as receipt_contract
from tools import vf_cl_expiry_countdown as countdown


SHIPPED_FILES = (
    "docs/vf-cl-task-registry.json",
    "docs/vf-cl-registry-manifest.json",
    "docs/vf-cl-ci-receipts/VF-CL-04.json",
    "docs/vf-cl-ci-attestations/VF-CL-04.bundle.json",
)


def _sha256_map(root: Path, rel_paths: tuple[str, ...]) -> dict[str, str]:
    return {
        rel: hashlib.sha256((root / rel).read_bytes()).hexdigest()
        for rel in rel_paths
    }


def _reseal_receipt(receipt: dict) -> dict:
    updated = copy.deepcopy(receipt)
    updated["receiptSha256"] = receipt_contract.canonical_digest(updated)
    return updated


def _copy_shipped_tree(tmp_path: Path) -> tuple[Path, Path, Path, Path]:
    for rel in SHIPPED_FILES:
        src = checker.REPO_ROOT / rel
        dst = tmp_path / rel
        dst.parent.mkdir(parents=True, exist_ok=True)
        dst.write_bytes(src.read_bytes())
    return (
        tmp_path / "docs/vf-cl-task-registry.json",
        tmp_path / "docs/vf-cl-registry-manifest.json",
        tmp_path / "docs/vf-cl-ci-receipts/VF-CL-04.json",
        tmp_path / "docs/vf-cl-ci-attestations/VF-CL-04.bundle.json",
    )


def _pinned_tree(
    tmp_path: Path,
    *,
    created_at: str = "2026-12-02T05:45:05Z",
    expires_at: str = "2027-01-01T05:45:04Z",
) -> tuple[Path, Path, Path, Path]:
    """Build an isolated canonical tree with pinned createdAt/expiresAt timestamps.

    Keeps literal clock-boundary assertions deterministic even after future
    legitimate 4-file VF-CL-04 rotations on the shipped files.
    """
    reg_path, man_path, rec_path, bun_path = _copy_shipped_tree(tmp_path)
    receipt = json.loads(rec_path.read_text(encoding="utf-8"))
    receipt["evidenceArtifact"]["createdAt"] = created_at
    receipt["evidenceArtifact"]["expiresAt"] = expires_at
    receipt = _reseal_receipt(receipt)
    rec_path.write_text(json.dumps(receipt, indent=2), encoding="utf-8")

    registry = json.loads(reg_path.read_text(encoding="utf-8"))
    four = next(c for c in registry["cards"] if c["id"] == "VF-CL-04")
    four["ciVerifiedAttestation"]["evidenceArtifact"]["expiresAt"] = expires_at
    reg_path.write_text(json.dumps(registry, indent=2), encoding="utf-8")
    return reg_path, man_path, rec_path, bun_path


def _shipped_vf_cl_04_parts() -> tuple[dict, dict, dict, dict, dt.datetime]:
    registry = checker.load_json_strictly(checker.DEFAULT_REGISTRY, "registry")
    manifest = checker.load_json_strictly(checker.DEFAULT_MANIFEST, "manifest")
    four = next(c for c in registry["cards"] if c["id"] == "VF-CL-04")
    expectation = manifest["cards"]["VF-CL-04"]["ciVerifiedAttestation"]
    receipt = checker.load_json_strictly(
        checker.REPO_ROOT / expectation["receiptPath"], "receipt"
    )
    expires_dt = countdown.parse_utc_timestamp(
        receipt["evidenceArtifact"]["expiresAt"], "receipt.evidenceArtifact.expiresAt"
    )
    return registry, manifest, four, receipt, expires_dt


# --- 1. Shipped canonical registry binding (rotation-safe) & read-only invariant ---------


def test_shipped_registry_countdown_binds_dynamically_to_committed_receipt():
    """Read-only countdown binds to the committed canonical VF-CL-04 receipt without hardcoding a run."""
    registry, _manifest, four, receipt, expires_dt = _shipped_vf_cl_04_parts()
    refresh_by_dt = expires_dt - dt.timedelta(days=countdown.DEFAULT_REFRESH_LEAD_DAYS)
    created_dt = countdown.parse_utc_timestamp(
        receipt["evidenceArtifact"]["createdAt"], "receipt.evidenceArtifact.createdAt"
    )
    # Evaluate 1 second after creation (guaranteed before refresh-by for 30-day retention).
    eval_clock = min(created_dt + dt.timedelta(seconds=1), refresh_by_dt - dt.timedelta(seconds=1))
    report = countdown.build_countdown_report(now=eval_clock)

    assert report["schemaVersion"] == countdown.SCHEMA_VERSION
    assert report["readOnly"] is True
    assert report["registryPath"] == "docs/vf-cl-task-registry.json"
    assert report["registryVersion"] == registry["version"]
    assert report["refreshLeadDays"] == countdown.DEFAULT_REFRESH_LEAD_DAYS
    assert report["summary"]["totalTracked"] == 1
    assert report["summary"]["worstStatus"] == "ok"
    assert report["summary"]["earliestCardId"] == "VF-CL-04"
    assert report["summary"]["earliestExpiresAtUtc"] == receipt["evidenceArtifact"]["expiresAt"]
    assert report["summary"]["earliestRefreshByUtc"] == countdown._format_utc(refresh_by_dt)
    assert report["summary"]["earliestRefreshByKst"] == countdown._format_kst(refresh_by_dt)

    [card] = report["cards"]
    assert card["cardId"] == "VF-CL-04"
    assert card["ciVerified"] is four["ciVerified"]
    assert card["operationallyAccepted"] is four["operationallyAccepted"]
    assert card["runId"] == receipt["runId"]
    assert card["artifactId"] == receipt["evidenceArtifact"]["id"]
    assert card["artifactDigest"] == receipt["evidenceArtifact"]["digest"]
    assert card["headSha"] == receipt["headSha"]
    assert card["headRef"] == receipt["headRef"]
    assert card["createdAtUtc"] == receipt["evidenceArtifact"]["createdAt"]
    assert card["expiresAtUtc"] == receipt["evidenceArtifact"]["expiresAt"]
    assert card["refreshByUtc"] == countdown._format_utc(refresh_by_dt)
    assert card["status"] == "ok"
    assert card["expired"] is False
    assert card["refreshDue"] is False

    # Text output must stay ASCII-safe so Windows CP949 terminals never fail.
    rendered = countdown.format_text_report(report)
    rendered.encode("ascii")
    rendered.encode("cp949")
    assert card["expiresAtUtc"] in rendered
    assert card["refreshByUtc"] in rendered
    assert f"operationallyAccepted={four['operationallyAccepted']}" in rendered


def test_countdown_is_strictly_read_only_across_all_canonical_files(capsys):
    _registry, _manifest, _four, _receipt, expires_dt = _shipped_vf_cl_04_parts()
    refresh_by_iso = countdown._format_utc(
        expires_dt - dt.timedelta(days=countdown.DEFAULT_REFRESH_LEAD_DAYS)
    )
    expires_iso = countdown._format_utc(expires_dt)

    before = _sha256_map(checker.REPO_ROOT, SHIPPED_FILES)
    assert countdown.main(["--now", refresh_by_iso, "--json"]) == 0
    assert countdown.main(["--now", expires_iso]) == 1
    capsys.readouterr()
    after = _sha256_map(checker.REPO_ROOT, SHIPPED_FILES)
    assert after == before


# --- 2. Pinned clock boundary matrix (UTC, KST, EST, microsecond boundaries) -------------


@pytest.mark.parametrize(
    (
        "now_iso",
        "expected_status",
        "expected_expired",
        "expected_refresh_due",
        "expected_remaining",
        "expected_overdue",
        "expected_until_refresh",
        "expected_exit",
    ),
    [
        # Creation instant: full 30-day retention minus 1 second (2,591,999s)
        ("2026-12-02T05:45:05Z", "ok", False, False, 2_591_999, 0, 1_987_199, 0),
        # 1 second before refresh-by (2026-12-25T05:45:04Z)
        ("2026-12-25T05:45:03Z", "ok", False, False, 604_801, 0, 1, 0),
        # 1 microsecond before refresh-by: still ok, ceiling avoids reporting 0s
        ("2026-12-25T05:45:03.999999Z", "ok", False, False, 604_801, 0, 1, 0),
        # Exact refresh-by boundary: enters refresh-due immediately
        ("2026-12-25T05:45:04Z", "refresh-due", False, True, 604_800, 0, 0, 0),
        # KST equivalent of exact refresh-by boundary
        ("2026-12-25T14:45:04+09:00", "refresh-due", False, True, 604_800, 0, 0, 0),
        # 1 second before expiry: still active, refresh-due, 1s remaining
        ("2027-01-01T05:45:03Z", "refresh-due", False, True, 1, 0, 0, 0),
        # KST equivalent of 1 second before expiry
        ("2027-01-01T14:45:03+09:00", "refresh-due", False, True, 1, 0, 0, 0),
        # 1 microsecond before expiry: still unexpired, reports 1s remaining (never 0s)
        ("2027-01-01T05:45:03.999999Z", "refresh-due", False, True, 1, 0, 0, 0),
        # Exact expiry instant: EXPIRED (matches check_vf_cl_registry.py expiresAt <= now)
        ("2027-01-01T05:45:04Z", "expired", True, True, 0, 0, 0, 1),
        # KST equivalent of exact expiry instant: EXPIRED
        ("2027-01-01T14:45:04+09:00", "expired", True, True, 0, 0, 0, 1),
        # Negative-offset equivalent of exact expiry instant (UTC-05:00): EXPIRED
        ("2027-01-01T00:45:04-05:00", "expired", True, True, 0, 0, 0, 1),
        # 1 microsecond after expiry: EXPIRED
        ("2027-01-01T05:45:04.000001Z", "expired", True, True, 0, 0, 0, 1),
        # 1 second after expiry: EXPIRED, 1s overdue
        ("2027-01-01T05:45:05Z", "expired", True, True, 0, 1, 0, 1),
    ],
)
def test_clock_boundaries_across_refresh_and_expiry_thresholds(
    tmp_path,
    now_iso,
    expected_status,
    expected_expired,
    expected_refresh_due,
    expected_remaining,
    expected_overdue,
    expected_until_refresh,
    expected_exit,
    capsys,
):
    reg_path, man_path, _rec, _bun = _pinned_tree(tmp_path)
    exit_code = countdown.main(
        [
            "--registry", str(reg_path),
            "--manifest", str(man_path),
            "--root", str(tmp_path),
            "--now", now_iso,
            "--json",
        ]
    )
    captured = capsys.readouterr()
    assert exit_code == expected_exit
    assert captured.err == ""

    payload = json.loads(captured.out)
    [card] = payload["cards"]
    assert card["status"] == expected_status
    assert card["expired"] is expected_expired
    assert card["refreshDue"] is expected_refresh_due
    assert card["secondsRemaining"] == expected_remaining
    assert card["secondsOverdue"] == expected_overdue
    assert card["secondsUntilRefreshBy"] == expected_until_refresh
    assert card["enforcementStatus"] == (
        "refused-expired" if expected_expired else "active-before-expiry"
    )


def test_exact_expiry_and_subsecond_overdue_labels():
    expires = dt.datetime(2027, 1, 1, 5, 45, 4, tzinfo=dt.timezone.utc)
    at_exact = countdown.compute_expiry_countdown(expires, expires)
    assert at_exact["countdownLabel"] == "EXPIRED (at exact expiry instant)"
    assert at_exact["exactDeltaMicroseconds"] == 0

    after_1us = countdown.compute_expiry_countdown(
        expires, expires + dt.timedelta(microseconds=1)
    )
    assert after_1us["countdownLabel"] == "EXPIRED (<1s overdue)"
    assert after_1us["exactDeltaMicroseconds"] == -1

    after_90s = countdown.compute_expiry_countdown(
        expires, expires + dt.timedelta(seconds=90)
    )
    assert after_90s["countdownLabel"] == "EXPIRED (0d 00h 01m 30s overdue)"
    assert after_90s["secondsOverdue"] == 90


def test_fail_on_refresh_due_flag_exits_1_only_at_or_after_refresh_by(tmp_path, capsys):
    reg_path, man_path, _rec, _bun = _pinned_tree(tmp_path)
    base_args = [
        "--registry", str(reg_path),
        "--manifest", str(man_path),
        "--root", str(tmp_path),
        "--fail-on-refresh-due",
        "--json",
    ]
    assert countdown.main([*base_args, "--now", "2026-12-25T05:45:03Z"]) == 0
    capsys.readouterr()
    assert countdown.main([*base_args, "--now", "2026-12-25T05:45:04Z"]) == 1
    payload = json.loads(capsys.readouterr().out)
    assert payload["cards"][0]["status"] == "refresh-due"


def test_zero_lead_days_collapses_refresh_window_onto_expiry():
    expires = dt.datetime(2027, 1, 1, 5, 45, 4, tzinfo=dt.timezone.utc)
    before = countdown.compute_expiry_countdown(
        expires, expires - dt.timedelta(seconds=1), refresh_lead_days=0
    )
    assert before["status"] == "ok"
    assert before["refreshByUtc"] == before["expiresAtUtc"]
    assert before["expired"] is False

    exact = countdown.compute_expiry_countdown(expires, expires, refresh_lead_days=0)
    assert exact["status"] == "expired"
    assert exact["expired"] is True


def test_earliest_selection_orders_by_exact_instant_not_iso_string(tmp_path):
    """Fractional '.500000Z' sorts before 'Z' lexically ('.' < 'Z') despite being 0.5s later."""
    reg_path, man_path, rec_path, bun_path = _pinned_tree(tmp_path)
    registry = json.loads(reg_path.read_text(encoding="utf-8"))
    manifest = json.loads(man_path.read_text(encoding="utf-8"))
    base_receipt = json.loads(rec_path.read_text(encoding="utf-8"))

    # Add a second attested card (VF-CL-01) expiring 0.5s LATER than VF-CL-04.
    second_receipt = copy.deepcopy(base_receipt)
    second_receipt["card"] = "VF-CL-01"
    second_receipt["evidenceArtifact"]["expiresAt"] = "2027-01-01T05:45:04.500000Z"
    second_receipt = _reseal_receipt(second_receipt)
    second_rec_rel = "docs/vf-cl-ci-receipts/VF-CL-01.json"
    second_bun_rel = "docs/vf-cl-ci-attestations/VF-CL-01.bundle.json"
    (tmp_path / second_rec_rel).write_text(json.dumps(second_receipt, indent=2), encoding="utf-8")
    (tmp_path / second_bun_rel).write_bytes(bun_path.read_bytes())

    card_one = next(c for c in registry["cards"] if c["id"] == "VF-CL-01")
    card_one["ciVerified"] = True
    card_one["ciVerifiedAttestation"] = {
        "runId": second_receipt["runId"],
        "headSha": second_receipt["headSha"],
        "headRef": second_receipt["headRef"],
        "receipt": second_rec_rel,
        "bundle": second_bun_rel,
        "evidenceArtifact": {
            "id": second_receipt["evidenceArtifact"]["id"],
            "digest": second_receipt["evidenceArtifact"]["digest"],
            "expiresAt": second_receipt["evidenceArtifact"]["expiresAt"],
        },
    }
    manifest["cards"]["VF-CL-01"]["impliesCiVerified"] = True
    manifest["cards"]["VF-CL-01"]["ciVerifiedChecks"] = [
        {"kind": "path-exists", "path": second_rec_rel},
        {"kind": "path-exists", "path": second_bun_rel},
    ]
    manifest["cards"]["VF-CL-01"]["ciVerifiedAttestation"] = {
        **manifest["cards"]["VF-CL-04"]["ciVerifiedAttestation"],
        "receiptPath": second_rec_rel,
        "bundlePath": second_bun_rel,
    }
    reg_path.write_text(json.dumps(registry, indent=2), encoding="utf-8")
    man_path.write_text(json.dumps(manifest, indent=2), encoding="utf-8")

    report = countdown.build_countdown_report(
        registry_path=reg_path,
        manifest_path=man_path,
        root=tmp_path,
        now=dt.datetime(2027, 1, 1, 5, 45, 4, tzinfo=dt.timezone.utc),
    )
    assert report["summary"]["totalTracked"] == 2
    assert report["summary"]["earliestCardId"] == "VF-CL-04"
    assert report["summary"]["earliestExpiresAtUtc"] == "2027-01-01T05:45:04Z"
    assert report["summary"]["expired"] == 1
    assert report["summary"]["refreshDue"] == 1
    assert report["summary"]["worstStatus"] == "expired"


# --- 3. Fail-closed input, clock, and drift validation -----------------------------------


@pytest.mark.parametrize(
    "bad_clock",
    [
        "2026-12-25T05:45:04",  # naive (no offset)
        "2026-12-25 05:45:04Z",  # space separator
        "2026-12-25t05:45:04z",  # lowercase separators
        "2026-12-25T05:45:04-00:00",  # RFC3339 unknown offset
        "2026-02-30T05:45:04Z",  # invalid calendar date
        "2026-12-25T05:45:04.1234567Z",  # >6 fractional digits
        "not-a-timestamp",
        "",
    ],
)
def test_invalid_clock_string_fails_closed(bad_clock, capsys):
    with pytest.raises(countdown.CountdownError):
        countdown.parse_clock(bad_clock)
    assert countdown.main(["--now", bad_clock]) == 2
    assert "unusable:" in capsys.readouterr().err


@pytest.mark.parametrize("bad_lead", [-1, True, False, "7", 1.5])
def test_invalid_refresh_lead_days_fails_closed(bad_lead):
    with pytest.raises(countdown.CountdownError):
        countdown.validate_refresh_lead_days(bad_lead)


def test_naive_datetime_api_call_fails_closed():
    expires = dt.datetime(2027, 1, 1, 5, 45, 4, tzinfo=dt.timezone.utc)
    with pytest.raises(countdown.CountdownError, match="timezone-aware"):
        countdown.compute_expiry_countdown(expires, dt.datetime(2026, 12, 2, 5, 45, 5))


def test_cli_negative_lead_days_exits_2(capsys):
    assert countdown.main(["--refresh-lead-days", "-1"]) == 2
    assert "unusable:" in capsys.readouterr().err


def test_duplicate_json_key_in_registry_fails_closed(tmp_path, capsys):
    reg_path, man_path, _rec, _bun = _copy_shipped_tree(tmp_path)
    reg_path.write_text('{"version": "1", "version": "2", "cards": []}', encoding="utf-8")
    assert (
        countdown.main(
            ["--registry", str(reg_path), "--manifest", str(man_path), "--root", str(tmp_path)]
        )
        == 2
    )
    assert "duplicate JSON key" in capsys.readouterr().err


def test_registry_vs_receipt_expiry_drift_fails_closed(tmp_path, capsys):
    reg_path, man_path, _rec, _bun = _copy_shipped_tree(tmp_path)
    registry = json.loads(reg_path.read_text(encoding="utf-8"))
    four = next(c for c in registry["cards"] if c["id"] == "VF-CL-04")
    four["ciVerifiedAttestation"]["evidenceArtifact"]["expiresAt"] = "2099-01-01T00:00:00Z"
    reg_path.write_text(json.dumps(registry, indent=2), encoding="utf-8")

    assert (
        countdown.main(
            ["--registry", str(reg_path), "--manifest", str(man_path), "--root", str(tmp_path)]
        )
        == 2
    )
    assert "evidenceArtifact.expiresAt differs" in capsys.readouterr().err


def test_tampered_receipt_digest_fails_closed(tmp_path, capsys):
    reg_path, man_path, rec_path, _bun = _copy_shipped_tree(tmp_path)
    receipt = json.loads(rec_path.read_text(encoding="utf-8"))
    receipt["evidenceArtifact"]["expiresAt"] = "2099-01-01T00:00:00Z"
    rec_path.write_text(json.dumps(receipt, indent=2), encoding="utf-8")

    assert (
        countdown.main(
            ["--registry", str(reg_path), "--manifest", str(man_path), "--root", str(tmp_path)]
        )
        == 2
    )
    assert "canonical digest does not match" in capsys.readouterr().err


def test_non_utc_expires_at_in_both_registry_and_resealed_receipt_fails_closed(tmp_path):
    reg_path, man_path, rec_path, _bun = _copy_shipped_tree(tmp_path)
    bad_expiry = "2027-01-01T14:45:04+09:00"
    receipt = json.loads(rec_path.read_text(encoding="utf-8"))
    receipt["evidenceArtifact"]["expiresAt"] = bad_expiry
    rec_path.write_text(json.dumps(_reseal_receipt(receipt), indent=2), encoding="utf-8")

    registry = json.loads(reg_path.read_text(encoding="utf-8"))
    four = next(c for c in registry["cards"] if c["id"] == "VF-CL-04")
    four["ciVerifiedAttestation"]["evidenceArtifact"]["expiresAt"] = bad_expiry
    reg_path.write_text(json.dumps(registry, indent=2), encoding="utf-8")

    with pytest.raises(countdown.CountdownError, match="UTC RFC3339"):
        countdown.build_countdown_report(
            registry_path=reg_path, manifest_path=man_path, root=tmp_path
        )


def test_inverted_retention_window_created_after_expires_fails_closed(tmp_path):
    reg_path, man_path, rec_path, _bun = _copy_shipped_tree(tmp_path)
    receipt = json.loads(rec_path.read_text(encoding="utf-8"))
    receipt["evidenceArtifact"]["createdAt"] = receipt["evidenceArtifact"]["expiresAt"]
    rec_path.write_text(json.dumps(_reseal_receipt(receipt), indent=2), encoding="utf-8")

    with pytest.raises(countdown.CountdownError, match="must precede expiresAt"):
        countdown.build_countdown_report(
            registry_path=reg_path, manifest_path=man_path, root=tmp_path
        )


def test_missing_or_empty_bundle_fails_closed(tmp_path):
    reg_path, man_path, _rec, bun_path = _copy_shipped_tree(tmp_path)
    bun_path.write_bytes(b"")
    with pytest.raises(countdown.CountdownError, match="missing or empty"):
        countdown.build_countdown_report(
            registry_path=reg_path, manifest_path=man_path, root=tmp_path
        )
    bun_path.unlink()
    with pytest.raises(countdown.CountdownError, match="missing or empty"):
        countdown.build_countdown_report(
            registry_path=reg_path, manifest_path=man_path, root=tmp_path
        )


def test_path_traversal_in_manifest_fails_closed(tmp_path):
    reg_path, man_path, _rec, _bun = _copy_shipped_tree(tmp_path)
    manifest = json.loads(man_path.read_text(encoding="utf-8"))
    manifest["cards"]["VF-CL-04"]["ciVerifiedAttestation"]["receiptPath"] = "../outside.json"
    man_path.write_text(json.dumps(manifest, indent=2), encoding="utf-8")
    with pytest.raises(countdown.CountdownError, match="escapes the repository root"):
        countdown.build_countdown_report(
            registry_path=reg_path, manifest_path=man_path, root=tmp_path
        )


def test_manifest_implies_true_but_registry_ci_verified_false_fails_closed(tmp_path):
    reg_path, man_path, _rec, _bun = _copy_shipped_tree(tmp_path)
    registry = json.loads(reg_path.read_text(encoding="utf-8"))
    four = next(c for c in registry["cards"] if c["id"] == "VF-CL-04")
    four["ciVerified"] = False
    reg_path.write_text(json.dumps(registry, indent=2), encoding="utf-8")

    with pytest.raises(countdown.CountdownError, match="impliesCiVerified=True"):
        countdown.build_countdown_report(
            registry_path=reg_path, manifest_path=man_path, root=tmp_path
        )


# --- 4. Expiration enforcement preservation (tools/check_vf_cl_registry.py) --------------


@pytest.mark.parametrize(
    ("delta", "tz", "expect_expired"),
    [
        (dt.timedelta(seconds=-1), dt.timezone.utc, False),
        (dt.timedelta(microseconds=-1), dt.timezone.utc, False),
        (dt.timedelta(0), dt.timezone.utc, True),
        (dt.timedelta(0), countdown.KST, True),
        (dt.timedelta(microseconds=1), dt.timezone.utc, True),
        (dt.timedelta(seconds=1), dt.timezone.utc, True),
    ],
)
def test_countdown_and_checker_attestation_enforcement_agree_at_every_clock_boundary(
    monkeypatch, delta, tz, expect_expired
):
    """Adding the read-only countdown preserves check_vf_cl_registry.py's exact <= boundary."""
    _registry, manifest, four, shipped_receipt, expires_dt = _shipped_vf_cl_04_parts()
    expectation = manifest["cards"]["VF-CL-04"]["ciVerifiedAttestation"]
    clock = (expires_dt + delta).astimezone(tz)
    expected_expiry_iso = shipped_receipt["evidenceArtifact"]["expiresAt"]

    monkeypatch.setattr(checker, "verify_ci_attestation", lambda *_args: shipped_receipt)

    checker_findings = checker.ci_attestation_findings(
        "VF-CL-04",
        four["ciVerifiedAttestation"],
        expectation,
        checker.REPO_ROOT,
        now=clock,
    )
    report = countdown.build_countdown_report(now=clock)
    [card] = report["cards"]

    assert bool(checker_findings) is expect_expired
    assert card["expired"] is expect_expired
    assert bool(checker_findings) == card["expired"]
    if expect_expired:
        assert any(f"expired at {expected_expiry_iso}" in item for item in checker_findings)
        assert card["status"] == "expired"
        assert card["enforcementStatus"] == "refused-expired"
    else:
        assert checker_findings == []
        assert card["status"] == "refresh-due"
        assert card["enforcementStatus"] == "active-before-expiry"


@pytest.mark.parametrize(
    ("clock", "expect_expired"),
    [
        (dt.datetime(2027, 1, 1, 5, 45, 3, tzinfo=dt.timezone.utc), False),
        (dt.datetime(2027, 1, 1, 5, 45, 4, tzinfo=dt.timezone.utc), True),
        (dt.datetime(2027, 1, 1, 5, 45, 5, tzinfo=dt.timezone.utc), True),
    ],
)
def test_checker_ci_run_findings_preserves_exact_expiry_boundary(
    tmp_path, monkeypatch, clock, expect_expired
):
    """Legacy ci_run_findings path also keeps strict expiresAt <= now rejection."""
    head = "a" * 40
    receipt_rel = "docs/vf-cl-ci-receipts/VF-CL-0X.json"
    receipt = {
        "schemaVersion": "vf-cl-ci-receipt:1",
        "card": "VF-CL-0X",
        "repository": checker.RECEIPT_REPOSITORY,
        "workflowPath": ".github/workflows/fixture.yml",
        "runId": "46819299476",
        "event": "workflow_dispatch",
        "conclusion": "success",
        "headSha": head,
        "headBranch": "integration/all-agents-unified",
        "claimedTree": head,
        "headRelationToClaimedTree": "same",
        "requiredSteps": ["Run gate"],
        "artifact": {
            "id": "15575800051",
            "name": f"fixture-{head}",
            "digest": "sha256:" + "c" * 64,
            "expiresAt": "2027-01-01T05:45:04Z",
        },
        "inputDigests": {key: "1" * 64 for key in sorted(checker.RECEIPT_INPUT_KEYS)},
        "recordedAt": "2026-12-02T05:45:05Z",
    }
    body = {k: v for k, v in receipt.items() if k not in ("receiptSha256", "recordedAt")}
    receipt["receiptSha256"] = hashlib.sha256(
        json.dumps(body, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
    ).hexdigest()

    rec_file = tmp_path / receipt_rel
    rec_file.parent.mkdir(parents=True, exist_ok=True)
    rec_file.write_text(json.dumps(receipt), encoding="utf-8")

    recorded_block = {
        "workflowPath": ".github/workflows/fixture.yml",
        "runId": "46819299476",
        "headSha": head,
        "conclusion": "success",
        "requiredSteps": ["Run gate"],
        "artifact": {"id": "15575800051", "digest": "sha256:" + "c" * 64},
        "receipt": receipt_rel,
    }
    receipt_expectation = {
        "path": receipt_rel,
        "workflowPath": ".github/workflows/fixture.yml",
        "requiredSteps": ["Run gate"],
        "artifactNamePrefix": "fixture-",
    }
    monkeypatch.setattr(checker, "ancestry", lambda *_args: True)

    findings = checker.ci_run_findings(
        "VF-CL-0X", recorded_block, receipt_expectation, head, tmp_path, clock
    )
    if expect_expired:
        assert any("expired at 2027-01-01T05:45:04Z" in item for item in findings), findings
    else:
        assert findings == []
