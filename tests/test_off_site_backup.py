"""G-21: an off-site backup is recorded only from the copy's own bytes.

Real PostgreSQL through the application role (RLS and grants apply), real files
through a pinned ReadRoot. Every refusal is checked after commit/rollback: the
catalogue must hold no off-site row and no audit event for it.

The isolated "off-site" directory sits on the same disk as the "local" one, so
the device seam is modelled per root (``separate_devices``); one test switches
it back to the real ``st_dev`` to show that a copy on the source's device is
refused even under a map that calls it another domain.
"""

from __future__ import annotations

import argparse
import concurrent.futures
import datetime as dt
import hashlib
import json
import sys
import threading
from pathlib import Path

import pytest
from sqlalchemy import select, text

from saintvision.db.models import BackupRecord
from saintvision.db.session import tenant_scope
from saintvision.errors import InvError
from saintvision.services import off_site_backup, pilot as service, verification
from saintvision.storage.readroot import ReadRoot
from test_pilot import pilot  # noqa: F401  (fixture)

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
import record_off_site_backup as cli  # noqa: E402

OS_TYPE = "windows" if sys.platform == "win32" else "linux"
PAYLOAD = b"pg_dump custom archive bytes \x00\x01\x02" * 64
OFF_SITE_BLOCKER = "no verified off-site backup"
SOURCE_REF = "host://cp-01/backups/base.dump"
TARGET_REF = "nas://dr-site/inv/base.dump"
REAL_DEVICE_OF = off_site_backup._device_of  # noqa: SLF001


def _now() -> dt.datetime:
    # Wall clock: audit_events is partitioned from the wall clock.
    return dt.datetime.now(dt.timezone.utc)


@pytest.fixture
def roots(tmp_path):
    local = tmp_path / "local"
    remote = tmp_path / "offsite"
    local.mkdir()
    remote.mkdir()
    return local, remote


def _domain_document(local, remote, *, dr_root=None):
    return {
        "schemaVersion": off_site_backup.DOMAINS_SCHEMA,
        "domains": [
            {"id": "cp-site", "locationPrefixes": ["host://cp-01/"], "readRoots": [str(local)]},
            {
                "id": "dr-site",
                "locationPrefixes": ["nas://dr-site/"],
                "readRoots": [str(dr_root or remote)],
            },
        ],
    }


@pytest.fixture
def domains(roots):
    local, remote = roots
    return off_site_backup.FailureDomains.from_document(_domain_document(local, remote))


@pytest.fixture(autouse=True)
def separate_devices(monkeypatch, tmp_path):
    """Model the off-site directory as another device; everything else is device 1."""

    def device_of(path):
        try:
            Path(path).resolve().relative_to((tmp_path / "offsite").resolve())
        except ValueError:
            return 1
        return 2

    monkeypatch.setattr(off_site_backup, "_device_of", device_of)


def _verified_source(factory, tenant, local, payload=PAYLOAD, *, name="base.dump"):
    path = local / name
    path.write_bytes(payload)
    with factory() as s, s.begin(), tenant_scope(s, tenant):
        row = service.record_backup(
            s,
            tenant_id=tenant,
            kind="logical",
            location_ref=f"host://cp-01/backups/{name}",
            now=_now(),
            byte_size=len(payload),
        )
        key = row.backup_id
        verification.verify_backup_bytes(
            s,
            tenant_id=tenant,
            backup_id=key,
            path=path,
            now=_now(),
            allowed_root=ReadRoot(local),
            os_type=OS_TYPE,
        )
    return key


def _unverified_source(factory, tenant, size=len(PAYLOAD)):
    with factory() as s, s.begin(), tenant_scope(s, tenant):
        return service.record_backup(
            s,
            tenant_id=tenant,
            kind="logical",
            location_ref="host://cp-01/backups/unverified.dump",
            now=_now(),
            byte_size=size,
        ).backup_id


def _record(factory, tenant, source, copy, root, domains, *, location=TARGET_REF, **extra):
    with factory() as s, s.begin(), tenant_scope(s, tenant):
        return off_site_backup.record_off_site_copy(
            s,
            tenant_id=tenant,
            source_backup_id=source,
            copy_path=copy,
            allowed_root=ReadRoot(root),
            location_ref=location,
            domains=domains,
            actor_id="usr_operator",
            now=_now(),
            os_type=OS_TYPE,
            **extra,
        )


def _reverify(factory, tenant, backup_id, copy, root, domains=None):
    with factory() as s, s.begin(), tenant_scope(s, tenant):
        return off_site_backup.reverify_off_site_copy(
            s,
            tenant_id=tenant,
            backup_id=backup_id,
            copy_path=copy,
            allowed_root=ReadRoot(root),
            actor_id="usr_operator",
            domains=domains,
            now=_now(),
            os_type=OS_TYPE,
        )


def _off_site_rows(factory, tenant):
    with factory() as s, s.begin(), tenant_scope(s, tenant):
        return [
            (r.backup_id, r.location_ref, r.verified, r.checksum_sha256, r.byte_size)
            for r in s.scalars(
                select(BackupRecord)
                .where(BackupRecord.tenant_id == tenant, BackupRecord.off_site.is_(True))
                .order_by(BackupRecord.location_ref)
            )
        ]


def _row(factory, tenant, backup_id):
    with factory() as s, s.begin(), tenant_scope(s, tenant):
        return s.get(BackupRecord, backup_id)


def _audit(owner_engine, tenant, action=off_site_backup.AUDIT_RECORDED):
    with owner_engine.begin() as c:
        return c.execute(
            text(
                "SELECT target_id, outcome, detail FROM audit_events "
                "WHERE tenant_id=:t AND action=:a ORDER BY occurred_at, event_id"
            ),
            {"t": tenant, "a": action},
        ).all()


def _audit_count(owner_engine, tenant, action=off_site_backup.AUDIT_RECORDED):
    return len(_audit(owner_engine, tenant, action))


def _blockers(factory, tenant):
    with factory() as s, s.begin(), tenant_scope(s, tenant):
        return service.pilot_readiness(s, tenant_id=tenant, now=_now())["blockers"]


def _refused(factory, tenant, source, copy, root, domains, match, **extra):
    with pytest.raises(InvError, match=match):
        _record(factory, tenant, source, copy, root, domains, **extra)


# --------------------------------------------------------------------------- success


def test_matching_bytes_record_one_verified_off_site_row_and_clear_the_ac12_blocker(
    app_sessionmaker, owner_engine, pilot, roots, domains
):
    tenant = pilot["tenant_a"]
    local, remote = roots
    source = _verified_source(app_sessionmaker, tenant, local)
    assert OFF_SITE_BLOCKER in _blockers(app_sessionmaker, tenant)
    copy = remote / "base.dump"
    copy.write_bytes(PAYLOAD)

    result = _record(app_sessionmaker, tenant, source, copy, remote, domains)

    digest = hashlib.sha256(PAYLOAD).hexdigest()
    assert result.replayed is False
    assert (result.source_domain_id, result.target_domain_id) == ("cp-site", "dr-site")
    assert _off_site_rows(app_sessionmaker, tenant) == [
        (result.backup_id, TARGET_REF, True, digest, len(PAYLOAD))
    ]
    copy_row, source_row = (
        _row(app_sessionmaker, tenant, result.backup_id),
        _row(app_sessionmaker, tenant, source),
    )
    assert (copy_row.kind, copy_row.started_at) == (source_row.kind, source_row.started_at)
    assert OFF_SITE_BLOCKER not in _blockers(app_sessionmaker, tenant)
    [(target, outcome, detail)] = _audit(owner_engine, tenant)
    assert (target, outcome) == (result.backup_id, "allow")
    assert detail["sourceBackupId"] == source
    assert detail["observedSha256"] == digest
    assert detail["observedBytes"] == len(PAYLOAD)
    assert (detail["sourceDomainId"], detail["targetDomainId"]) == ("cp-site", "dr-site")
    assert detail["failureDomainsSha256"] == domains.sha256
    assert detail["sourceRootsDeviceCompared"] == [str(local)]


# ---------------------------------------------------------- mismatch: nothing recorded


@pytest.mark.parametrize(
    ("copy_bytes", "match"),
    [
        (PAYLOAD[:-1] + b"X", "does not hash"),  # same size, one byte flipped
        (PAYLOAD[:-7], "different size"),  # truncated transfer
        (PAYLOAD + b"tail", "different size"),  # appended bytes
        (b"", "different size"),  # empty placeholder file
    ],
)
def test_copy_bytes_that_differ_are_refused_and_write_nothing(
    app_sessionmaker, owner_engine, pilot, roots, domains, copy_bytes, match
):
    tenant = pilot["tenant_a"]
    local, remote = roots
    source = _verified_source(app_sessionmaker, tenant, local)
    copy = remote / "base.dump"
    copy.write_bytes(copy_bytes)
    _refused(app_sessionmaker, tenant, source, copy, remote, domains, match)
    assert _off_site_rows(app_sessionmaker, tenant) == []
    assert _audit_count(owner_engine, tenant) == 0
    assert OFF_SITE_BLOCKER in _blockers(app_sessionmaker, tenant)


# ------------------------------------------------- evidence absent: declaration alone


def test_unverified_source_is_refused_even_when_the_copy_is_byte_identical(
    app_sessionmaker, owner_engine, pilot, roots, domains
):
    tenant = pilot["tenant_a"]
    _, remote = roots
    source = _unverified_source(app_sessionmaker, tenant)
    copy = remote / "base.dump"
    copy.write_bytes(PAYLOAD)
    _refused(app_sessionmaker, tenant, source, copy, remote, domains, "no verified digest")
    assert _off_site_rows(app_sessionmaker, tenant) == []
    assert _audit_count(owner_engine, tenant) == 0


def test_missing_copy_file_is_refused(app_sessionmaker, pilot, roots, domains):
    tenant = pilot["tenant_a"]
    local, remote = roots
    source = _verified_source(app_sessionmaker, tenant, local)
    _refused(app_sessionmaker, tenant, source, remote / "never.dump", remote, domains, "does not exist")
    assert _off_site_rows(app_sessionmaker, tenant) == []


def test_copy_outside_the_authorised_root_is_refused(
    app_sessionmaker, pilot, roots, domains, tmp_path, monkeypatch
):
    tenant = pilot["tenant_a"]
    local, remote = roots
    source = _verified_source(app_sessionmaker, tenant, local)
    stray = tmp_path / "stray.dump"
    stray.write_bytes(PAYLOAD)
    # Another device, so that the ReadRoot boundary -- not the device rule -- refuses it.
    monkeypatch.setattr(off_site_backup, "_device_of", lambda p: 1 if Path(p) == local else 3)
    _refused(app_sessionmaker, tenant, source, stray, remote, domains, "could not be read")
    assert _off_site_rows(app_sessionmaker, tenant) == []


def test_unknown_and_foreign_tenant_sources_are_refused(app_sessionmaker, pilot, roots, domains):
    tenant_a, tenant_b = pilot["tenant_a"], pilot["tenant_b"]
    local, remote = roots
    source = _verified_source(app_sessionmaker, tenant_a, local)
    copy = remote / "base.dump"
    copy.write_bytes(PAYLOAD)
    _refused(app_sessionmaker, tenant_a, "bkp_doesnotexist", copy, remote, domains, "unavailable")
    _refused(app_sessionmaker, tenant_b, source, copy, remote, domains, "unavailable")
    assert _off_site_rows(app_sessionmaker, tenant_a) == []
    assert _off_site_rows(app_sessionmaker, tenant_b) == []


def test_source_outside_retention_is_refused(app_sessionmaker, owner_engine, pilot, roots, domains):
    tenant = pilot["tenant_a"]
    local, remote = roots
    source = _verified_source(app_sessionmaker, tenant, local)
    with owner_engine.begin() as c:
        c.execute(
            text("UPDATE backup_records SET retention_until = now() - interval '1 day' "
                 "WHERE backup_id = :b"),
            {"b": source},
        )
    copy = remote / "base.dump"
    copy.write_bytes(PAYLOAD)
    _refused(app_sessionmaker, tenant, source, copy, remote, domains, "retention")
    assert _off_site_rows(app_sessionmaker, tenant) == []


@pytest.mark.parametrize(
    ("extra", "match"),
    [
        ({"location": SOURCE_REF}, "somewhere other than its source"),
        ({"location": "nas://dr-site/base.dump?X-Amz-Signature=abc"}, "query or fragment"),
        ({"location": "sftp://user:secret@dr-site/base.dump"}, "credentials"),
        ({"location": ""}, "location_ref is required"),
        ({"retention_days": 0}, "retention_days"),
    ],
)
def test_location_and_retention_inputs_are_validated(
    app_sessionmaker, owner_engine, pilot, roots, domains, extra, match
):
    tenant = pilot["tenant_a"]
    local, remote = roots
    source = _verified_source(app_sessionmaker, tenant, local)
    copy = remote / "base.dump"
    copy.write_bytes(PAYLOAD)
    _refused(app_sessionmaker, tenant, source, copy, remote, domains, match, **extra)
    assert _off_site_rows(app_sessionmaker, tenant) == []
    assert _audit_count(owner_engine, tenant) == 0


# --------------------------------------- review P1-2: same or unconfirmed failure domain


def test_reading_the_source_file_under_a_same_domain_alias_is_refused(
    app_sessionmaker, owner_engine, pilot, roots, domains
):
    """The reviewer's probe: no copy at all, the source file read under another name."""
    tenant = pilot["tenant_a"]
    local, _ = roots
    source = _verified_source(app_sessionmaker, tenant, local)
    _refused(app_sessionmaker, tenant, source, local / "base.dump", local, domains,
             "same failure domain", location="host://cp-01/backups/alias.dump")
    assert _off_site_rows(app_sessionmaker, tenant) == []
    assert _audit_count(owner_engine, tenant) == 0
    assert OFF_SITE_BLOCKER in _blockers(app_sessionmaker, tenant)


def test_an_off_site_location_read_from_the_source_root_is_refused(
    app_sessionmaker, pilot, roots, domains
):
    """The location string and the bytes read are independent inputs: bind them."""
    tenant = pilot["tenant_a"]
    local, _ = roots
    source = _verified_source(app_sessionmaker, tenant, local)
    _refused(app_sessionmaker, tenant, source, local / "base.dump", local, domains,
             "not one of the target domain's roots")
    assert _off_site_rows(app_sessionmaker, tenant) == []


def test_a_target_root_inside_the_source_domain_is_refused(app_sessionmaker, pilot, roots):
    tenant = pilot["tenant_a"]
    local, _ = roots
    nested = local / "pretend-offsite"
    nested.mkdir()
    domains = off_site_backup.FailureDomains.from_document(
        _domain_document(local, None, dr_root=nested)
    )
    source = _verified_source(app_sessionmaker, tenant, local)
    copy = nested / "base.dump"
    copy.write_bytes(PAYLOAD)
    _refused(app_sessionmaker, tenant, source, copy, nested, domains, "source's failure domain")
    assert _off_site_rows(app_sessionmaker, tenant) == []


def test_a_copy_on_the_sources_device_is_refused_under_a_map_that_calls_it_off_site(
    app_sessionmaker, pilot, roots, domains, monkeypatch
):
    tenant = pilot["tenant_a"]
    local, remote = roots
    monkeypatch.setattr(off_site_backup, "_device_of", REAL_DEVICE_OF)  # one real disk
    source = _verified_source(app_sessionmaker, tenant, local)
    copy = remote / "base.dump"
    copy.write_bytes(PAYLOAD)
    _refused(app_sessionmaker, tenant, source, copy, remote, domains, "same device")
    assert _off_site_rows(app_sessionmaker, tenant) == []


def test_unapproved_source_or_target_domains_are_refused(app_sessionmaker, owner_engine, pilot,
                                                          roots, domains):
    tenant = pilot["tenant_a"]
    local, remote = roots
    source = _verified_source(app_sessionmaker, tenant, local)
    copy = remote / "base.dump"
    copy.write_bytes(PAYLOAD)
    _refused(app_sessionmaker, tenant, source, copy, remote, domains, "copy's failure domain",
             location="s3://unlisted-bucket/base.dump")
    with app_sessionmaker() as s, s.begin(), tenant_scope(s, tenant):
        stray = service.record_backup(s, tenant_id=tenant, kind="logical",
                                      location_ref="host://unlisted/base.dump", now=_now(),
                                      byte_size=len(PAYLOAD)).backup_id
        service.verify_backup(s, tenant_id=tenant, backup_id=stray,
                              checksum_sha256=hashlib.sha256(PAYLOAD).hexdigest(), now=_now())
    _refused(app_sessionmaker, tenant, stray, copy, remote, domains, "source's failure domain is not")
    assert _off_site_rows(app_sessionmaker, tenant) == []
    assert _audit_count(owner_engine, tenant) == 0


@pytest.mark.parametrize(
    ("mutate", "match"),
    [
        (lambda d: d.update(schemaVersion="other"), "schemaVersion"),
        (lambda d: d["domains"].pop(), "at least two"),
        (lambda d: d["domains"][1].update(id="cp-site"), "listed twice"),
        (lambda d: d["domains"][1].update(locationPrefixes=["host://cp-01/dr/"]), "overlap"),
        (lambda d: d["domains"][1].update(readRoots=["relative/path"]), "not absolute"),
        (lambda d: d["domains"][1].update(note="free text"), "unknown or missing"),
    ],
)
def test_the_failure_domain_map_is_parsed_strictly(roots, mutate, match):
    local, remote = roots
    document = _domain_document(local, remote)
    mutate(document)
    with pytest.raises(InvError, match=match):
        off_site_backup.FailureDomains.from_document(document)


# -------------------------------------- review P1-3: replay must match the stored source


def test_a_different_source_with_the_same_bytes_cannot_replay_anothers_record(
    app_sessionmaker, owner_engine, pilot, roots, domains
):
    """The reviewer's probe: A recorded, B (same bytes) asks for the same location."""
    tenant = pilot["tenant_a"]
    local, remote = roots
    source_a = _verified_source(app_sessionmaker, tenant, local, name="a.dump")
    source_b = _verified_source(app_sessionmaker, tenant, local, name="b.dump")
    copy = remote / "base.dump"
    copy.write_bytes(PAYLOAD)
    recorded = _record(app_sessionmaker, tenant, source_a, copy, remote, domains)

    _refused(app_sessionmaker, tenant, source_b, copy, remote, domains, "copy of another backup")
    replay = _record(app_sessionmaker, tenant, source_a, copy, remote, domains)

    [(target, _, detail)] = _audit(owner_engine, tenant)
    assert replay.replayed and replay.backup_id == recorded.backup_id == target
    assert replay.source_backup_id == detail["sourceBackupId"] == source_a
    assert len(_off_site_rows(app_sessionmaker, tenant)) == 1


# ------------------------------------------------------------------------ retries


def test_retry_after_a_failed_transfer_records_once_then_replays(
    app_sessionmaker, owner_engine, pilot, roots, domains
):
    tenant = pilot["tenant_a"]
    local, remote = roots
    source = _verified_source(app_sessionmaker, tenant, local)
    copy = remote / "base.dump"

    copy.write_bytes(PAYLOAD[:100])  # interrupted transfer
    _refused(app_sessionmaker, tenant, source, copy, remote, domains, "different size")
    assert _off_site_rows(app_sessionmaker, tenant) == []

    copy.write_bytes(PAYLOAD)  # operator re-copies
    first = _record(app_sessionmaker, tenant, source, copy, remote, domains)
    second = _record(app_sessionmaker, tenant, source, copy, remote, domains)  # lost response

    assert first.replayed is False and second.replayed is True
    assert second.backup_id == first.backup_id
    assert len(_off_site_rows(app_sessionmaker, tenant)) == 1
    assert _audit_count(owner_engine, tenant) == 1


def test_a_replay_still_reads_the_bytes_and_refuses_a_copy_that_changed(
    app_sessionmaker, owner_engine, pilot, roots, domains
):
    tenant = pilot["tenant_a"]
    local, remote = roots
    source = _verified_source(app_sessionmaker, tenant, local)
    copy = remote / "base.dump"
    copy.write_bytes(PAYLOAD)
    first = _record(app_sessionmaker, tenant, source, copy, remote, domains)
    before = _off_site_rows(app_sessionmaker, tenant)

    copy.write_bytes(PAYLOAD[:-1] + b"Z")
    _refused(app_sessionmaker, tenant, source, copy, remote, domains, "does not hash")
    assert _off_site_rows(app_sessionmaker, tenant) == before
    assert before[0][0] == first.backup_id
    assert _audit_count(owner_engine, tenant) == 1


def test_a_location_that_already_holds_other_bytes_is_not_overwritten(
    app_sessionmaker, pilot, roots, domains
):
    tenant = pilot["tenant_a"]
    local, remote = roots
    first_source = _verified_source(app_sessionmaker, tenant, local)
    copy = remote / "base.dump"
    copy.write_bytes(PAYLOAD)
    recorded = _record(app_sessionmaker, tenant, first_source, copy, remote, domains)

    other_payload = b"a different backup" * 10
    second_source = _verified_source(app_sessionmaker, tenant, local, other_payload, name="o.dump")
    copy.write_bytes(other_payload)
    _refused(app_sessionmaker, tenant, second_source, copy, remote, domains,
             "already records different bytes")
    rows = _off_site_rows(app_sessionmaker, tenant)
    assert [r[0] for r in rows] == [recorded.backup_id]
    assert rows[0][3] == hashlib.sha256(PAYLOAD).hexdigest()


def test_concurrent_recorders_of_one_copy_write_one_row(app_sessionmaker, owner_engine, pilot,
                                                        roots, domains):
    tenant = pilot["tenant_a"]
    local, remote = roots
    source = _verified_source(app_sessionmaker, tenant, local)
    copy = remote / "base.dump"
    copy.write_bytes(PAYLOAD)
    barrier = threading.Barrier(2)

    def attempt():
        barrier.wait(timeout=10)
        return _record(app_sessionmaker, tenant, source, copy, remote, domains)

    with concurrent.futures.ThreadPoolExecutor(max_workers=2) as pool:
        results = [f.result(timeout=60) for f in [pool.submit(attempt), pool.submit(attempt)]]

    assert sorted(r.replayed for r in results) == [False, True]
    assert len({r.backup_id for r in results}) == 1
    assert len(_off_site_rows(app_sessionmaker, tenant)) == 1
    assert _audit_count(owner_engine, tenant) == 1


def test_a_failure_after_the_row_is_flushed_rolls_back_both_row_and_audit(
    app_sessionmaker, owner_engine, pilot, roots, domains, monkeypatch
):
    tenant = pilot["tenant_a"]
    local, remote = roots
    source = _verified_source(app_sessionmaker, tenant, local)
    copy = remote / "base.dump"
    copy.write_bytes(PAYLOAD)

    def fail(*args, **kwargs):
        raise RuntimeError("audit write failed")

    with monkeypatch.context() as m:
        m.setattr(off_site_backup.audit_service, "record_event", fail)
        with pytest.raises(RuntimeError, match="audit write failed"):
            _record(app_sessionmaker, tenant, source, copy, remote, domains)
    assert _off_site_rows(app_sessionmaker, tenant) == []
    assert _audit_count(owner_engine, tenant) == 0
    retried = _record(app_sessionmaker, tenant, source, copy, remote, domains)
    assert retried.replayed is False
    assert len(_off_site_rows(app_sessionmaker, tenant)) == _audit_count(owner_engine, tenant) == 1


# ---------------------------------- review P1-1: a failed re-verification reaches readiness


def test_a_failed_reverify_is_committed_and_the_copy_stops_counting_until_it_matches_again(
    app_sessionmaker, owner_engine, pilot, roots, domains
):
    tenant = pilot["tenant_a"]
    local, remote = roots
    source = _verified_source(app_sessionmaker, tenant, local)
    copy = remote / "base.dump"
    copy.write_bytes(PAYLOAD)
    recorded = _record(app_sessionmaker, tenant, source, copy, remote, domains)
    first_verified_at = _row(app_sessionmaker, tenant, recorded.backup_id).verified_at
    assert OFF_SITE_BLOCKER not in _blockers(app_sessionmaker, tenant)

    copy.write_bytes(PAYLOAD[:-1] + b"Q")
    failed = _reverify(app_sessionmaker, tenant, recorded.backup_id, copy, remote, domains)

    assert failed.passed is False and "no longer hashes" in failed.reason
    demoted = _row(app_sessionmaker, tenant, recorded.backup_id)
    assert demoted.verified is False
    assert demoted.checksum_sha256 == hashlib.sha256(PAYLOAD).hexdigest()  # history kept
    assert demoted.verified_at == first_verified_at
    assert OFF_SITE_BLOCKER in _blockers(app_sessionmaker, tenant)
    [(target, outcome, detail)] = _audit(owner_engine, tenant, off_site_backup.AUDIT_REVERIFY_FAILED)
    assert (target, outcome) == (recorded.backup_id, "error")
    assert detail["observedSha256"] == hashlib.sha256(PAYLOAD[:-1] + b"Q").hexdigest()

    # A record request cannot paper over the demotion; the existing record is re-verified.
    copy.write_bytes(PAYLOAD)
    _refused(app_sessionmaker, tenant, source, copy, remote, domains, "re-verify the existing record")
    healed = _reverify(app_sessionmaker, tenant, recorded.backup_id, copy, remote, domains)
    assert healed.passed is True
    restored = _row(app_sessionmaker, tenant, recorded.backup_id)
    assert restored.verified is True and restored.verified_at > first_verified_at
    assert OFF_SITE_BLOCKER not in _blockers(app_sessionmaker, tenant)
    assert _audit_count(owner_engine, tenant, off_site_backup.AUDIT_REVERIFIED) == 1
    assert len(_off_site_rows(app_sessionmaker, tenant)) == 1


def test_an_absent_copy_is_a_trusted_failure_and_another_valid_copy_keeps_readiness(
    app_sessionmaker, pilot, roots, domains
):
    tenant = pilot["tenant_a"]
    local, remote = roots
    source = _verified_source(app_sessionmaker, tenant, local)
    first_copy, second_copy = remote / "one.dump", remote / "two.dump"
    first_copy.write_bytes(PAYLOAD)
    second_copy.write_bytes(PAYLOAD)
    one = _record(app_sessionmaker, tenant, source, first_copy, remote, domains,
                  location="nas://dr-site/inv/one.dump")
    two = _record(app_sessionmaker, tenant, source, second_copy, remote, domains,
                  location="nas://dr-site/inv/two.dump")

    first_copy.unlink()
    assert _reverify(app_sessionmaker, tenant, one.backup_id, first_copy, remote).reason == (
        "the off-site copy is absent"
    )
    assert OFF_SITE_BLOCKER not in _blockers(app_sessionmaker, tenant)  # two still verified

    second_copy.write_bytes(PAYLOAD[:10])
    assert not _reverify(app_sessionmaker, tenant, two.backup_id, second_copy, remote).passed
    assert OFF_SITE_BLOCKER in _blockers(app_sessionmaker, tenant)
    assert [r[2] for r in _off_site_rows(app_sessionmaker, tenant)] == [False, False]


def test_an_observation_that_says_nothing_about_the_copy_writes_nothing(
    app_sessionmaker, owner_engine, pilot, roots, domains, tmp_path
):
    tenant = pilot["tenant_a"]
    local, remote = roots
    source = _verified_source(app_sessionmaker, tenant, local)
    copy = remote / "base.dump"
    copy.write_bytes(PAYLOAD)
    recorded = _record(app_sessionmaker, tenant, source, copy, remote, domains)
    stray = tmp_path / "stray.dump"
    stray.write_bytes(b"x")
    with pytest.raises(InvError, match="could not be read"):
        _reverify(app_sessionmaker, tenant, recorded.backup_id, stray, remote, domains)
    with pytest.raises(InvError, match="not an off-site record"):
        _reverify(app_sessionmaker, tenant, source, local / "base.dump", local)
    with pytest.raises(InvError, match="copy's domain roots"):
        _reverify(app_sessionmaker, tenant, recorded.backup_id, local / "base.dump", local, domains)
    assert _row(app_sessionmaker, tenant, recorded.backup_id).verified is True
    assert _audit_count(owner_engine, tenant, off_site_backup.AUDIT_REVERIFY_FAILED) == 0


# --------------------------------------------------------------------------- CLI


def _args(tenant, root, copy, domains_file, **kw):
    base = dict(dsn_env="INV_OFFSITE_TEST_DSN_UNSET", tenant=str(tenant), read_root=root,
                copy_path=copy, failure_domains=domains_file, actor="usr_operator", json=True)
    base.update(kw)
    return argparse.Namespace(**base)


def test_cli_exit_codes_and_a_failed_verify_is_committed(app_engine, app_sessionmaker, pilot,
                                                        roots, tmp_path):
    tenant = pilot["tenant_a"]
    local, remote = roots
    domains_file = tmp_path / "domains.json"
    domains_file.write_text(json.dumps(_domain_document(local, remote)), encoding="utf-8")
    source = _verified_source(app_sessionmaker, tenant, local)
    copy = remote / "base.dump"
    copy.write_bytes(PAYLOAD[:-3])
    record = dict(command="record", source_backup_id=source, location_ref=TARGET_REF,
                  retention_days=35)

    def run(**kw):
        return cli.run(_args(tenant, remote, copy, domains_file, **kw), engine=app_engine)

    code, body = run(**record)
    assert (code, body["status"]) == (cli.EXIT_REFUSED, "refused")

    copy.write_bytes(PAYLOAD)
    code, body = run(**record)
    assert (code, body["status"], body["targetDomainId"]) == (cli.EXIT_OK, "recorded", "dr-site")
    code, again = run(**record)
    assert (code, again["status"], again["backupId"]) == (cli.EXIT_OK, "replayed", body["backupId"])
    code, verified = run(command="verify", backup_id=body["backupId"])
    assert (code, verified["status"]) == (cli.EXIT_OK, "verified")

    copy.write_bytes(PAYLOAD[:-1] + b"Z")  # the reviewer's probe
    code, failed = run(command="verify", backup_id=body["backupId"])
    assert (code, failed["status"]) == (cli.EXIT_REFUSED, "failed")
    assert _off_site_rows(app_sessionmaker, tenant)[0][2] is False
    assert OFF_SITE_BLOCKER in _blockers(app_sessionmaker, tenant)

    code, missing = cli.run(_args(tenant, remote, copy, domains_file, **record))  # no DSN
    assert (code, missing["status"]) == (cli.EXIT_UNAVAILABLE, "unavailable")
    code, _ = cli.run(_args("not-a-uuid", remote, copy, domains_file, **record), engine=app_engine)
    assert code == cli.EXIT_UNAVAILABLE
    bad_map = tmp_path / "bad.json"
    bad_map.write_text("{}", encoding="utf-8")
    code, bad = cli.run(_args(tenant, remote, copy, bad_map, **record), engine=app_engine)
    assert (code, bad["status"]) == (cli.EXIT_UNAVAILABLE, "unavailable")
    assert len(_off_site_rows(app_sessionmaker, tenant)) == 1
