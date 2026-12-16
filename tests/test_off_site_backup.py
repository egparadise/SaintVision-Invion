"""G-21: an off-site backup is recorded only from the copy's own bytes.

Real PostgreSQL through the application role (RLS and grants apply), real files
read through a pinned ReadRoot. Every refusal is checked after commit/rollback:
the catalogue must hold no new off-site row and no audit event for it.

The isolated "off-site" directory sits on the same disk as the "local" one, so
the device seam is modelled per root (``separate_devices``); one test switches
it back to the real ``st_dev`` to show that an object on the source's device is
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
from saintvision.ids import parse_id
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


def _domain_document(local, remote, *, dr_root="same"):
    return {
        "schemaVersion": off_site_backup.DOMAINS_SCHEMA,
        "domains": [
            {"id": "cp-site", "mounts": [{"locationPrefix": "host://cp-01/", "readRoot": str(local)}]},
            {
                "id": "dr-site",
                "mounts": [
                    {"locationPrefix": "nas://dr-site/", "readRoot": str(remote if dr_root == "same" else dr_root)}
                    if dr_root is not None
                    else {"locationPrefix": "nas://dr-site/"}
                ],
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


def _expected_id(tenant, source, remote, location=TARGET_REF, *, linked=None, local=None):
    domains = off_site_backup.FailureDomains.from_document(
        _domain_document(local or remote.parent / "local", remote)
    )
    return off_site_backup.copy_backup_id(
        tenant, source, location, target=domains.resolve(location), linked_legacy_backup_id=linked
    )


def _object(remote, location=TARGET_REF, payload=PAYLOAD):
    """Put bytes at the object path a nas://dr-site/ location names."""
    path = remote.joinpath(*location[len("nas://dr-site/") :].split("/"))
    path.parent.mkdir(parents=True, exist_ok=True)
    if payload is not None:
        path.write_bytes(payload)
    return path


def _verified_source(factory, tenant, local, payload=PAYLOAD, *, name="base.dump", now=None):
    path = local / name
    path.write_bytes(payload)
    with factory() as s, s.begin(), tenant_scope(s, tenant):
        row = service.record_backup(
            s,
            tenant_id=tenant,
            kind="logical",
            location_ref=f"host://cp-01/backups/{name}",
            now=now or _now(),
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


def _legacy_row(factory, tenant, *, location=TARGET_REF, payload=PAYLOAD):
    """A copy row as revision 19eef1e1 wrote it: random ID, started_at = copy time."""
    with factory() as s, s.begin(), tenant_scope(s, tenant):
        row = service.record_backup(
            s, tenant_id=tenant, kind="logical", location_ref=location, now=_now(),
            off_site=True, byte_size=len(payload),
        )
        service.verify_backup(s, tenant_id=tenant, backup_id=row.backup_id,
                              checksum_sha256=hashlib.sha256(payload).hexdigest(), now=_now())
        return row.backup_id


def _record(factory, tenant, source, domains, *, location=TARGET_REF, **extra):
    with factory() as s, s.begin(), tenant_scope(s, tenant):
        return off_site_backup.record_off_site_copy(
            s,
            tenant_id=tenant,
            source_backup_id=source,
            location_ref=location,
            domains=domains,
            actor_id="usr_operator",
            now=_now(),
            os_type=OS_TYPE,
            **extra,
        )


def _reverify(factory, tenant, backup_id, domains):
    with factory() as s, s.begin(), tenant_scope(s, tenant):
        return off_site_backup.reverify_off_site_copy(
            s,
            tenant_id=tenant,
            backup_id=backup_id,
            domains=domains,
            actor_id="usr_operator",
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
                .order_by(BackupRecord.location_ref, BackupRecord.backup_id)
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


def _refused(factory, tenant, source, domains, match, **extra):
    with pytest.raises(InvError, match=match):
        _record(factory, tenant, source, domains, **extra)


# --------------------------------------------------------------------------- success


def test_matching_bytes_record_one_verified_bound_row_and_clear_the_ac12_blocker(
    app_sessionmaker, owner_engine, pilot, roots, domains
):
    tenant = pilot["tenant_a"]
    local, remote = roots
    source = _verified_source(app_sessionmaker, tenant, local)
    assert OFF_SITE_BLOCKER in _blockers(app_sessionmaker, tenant)
    _object(remote)

    result = _record(app_sessionmaker, tenant, source, domains)

    digest = hashlib.sha256(PAYLOAD).hexdigest()
    assert result.replayed is False
    assert result.backup_id == _expected_id(tenant, source, remote)
    assert parse_id(result.backup_id)[1][:10] == parse_id(source)[1][:10]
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
    assert detail["objectPath"] == str(remote / "inv" / "base.dump")
    assert (detail["observedSha256"], detail["observedBytes"]) == (digest, len(PAYLOAD))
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
def test_object_bytes_that_differ_are_refused_and_write_nothing(
    app_sessionmaker, owner_engine, pilot, roots, domains, copy_bytes, match
):
    tenant = pilot["tenant_a"]
    local, remote = roots
    source = _verified_source(app_sessionmaker, tenant, local)
    _object(remote, payload=copy_bytes)
    _refused(app_sessionmaker, tenant, source, domains, match)
    assert _off_site_rows(app_sessionmaker, tenant) == []
    assert _audit_count(owner_engine, tenant) == 0
    assert OFF_SITE_BLOCKER in _blockers(app_sessionmaker, tenant)


# ------------------------------------------------- evidence absent: declaration alone


def test_unverified_source_is_refused_even_when_the_object_is_byte_identical(
    app_sessionmaker, owner_engine, pilot, roots, domains
):
    tenant = pilot["tenant_a"]
    _, remote = roots
    source = _unverified_source(app_sessionmaker, tenant)
    _object(remote)
    _refused(app_sessionmaker, tenant, source, domains, "no verified digest")
    assert _off_site_rows(app_sessionmaker, tenant) == []
    assert _audit_count(owner_engine, tenant) == 0


def test_a_location_with_no_object_is_refused(app_sessionmaker, pilot, roots, domains):
    tenant = pilot["tenant_a"]
    local, remote = roots
    source = _verified_source(app_sessionmaker, tenant, local)
    _object(remote, payload=None)
    _refused(app_sessionmaker, tenant, source, domains, "does not exist")
    assert _off_site_rows(app_sessionmaker, tenant) == []


def test_unknown_and_foreign_tenant_sources_are_refused(app_sessionmaker, pilot, roots, domains):
    tenant_a, tenant_b = pilot["tenant_a"], pilot["tenant_b"]
    local, remote = roots
    source = _verified_source(app_sessionmaker, tenant_a, local)
    _object(remote)
    _refused(app_sessionmaker, tenant_a, "bkp_01JABCDEFGHJKMNPQRSTVWXYZ0", domains, "unavailable")
    _refused(app_sessionmaker, tenant_b, source, domains, "unavailable")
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
    _object(remote)
    _refused(app_sessionmaker, tenant, source, domains, "retention")
    assert _off_site_rows(app_sessionmaker, tenant) == []


@pytest.mark.parametrize(
    ("extra", "match"),
    [
        ({"location": SOURCE_REF}, "somewhere other than its source"),
        ({"location": "nas://dr-site/base.dump?X-Amz-Signature=abc"}, "query or fragment"),
        ({"location": "sftp://user:secret@dr-site/base.dump"}, "credentials"),
        ({"location": ""}, "location_ref is required"),
        ({"location": "nas://dr-site/inv/../../local/base.dump"}, "does not name an object"),
        ({"location": "nas://dr-site/"}, "does not name an object"),
        ({"location": "nas://dr-site/inv//base.dump"}, "does not name an object"),
        ({"location": "nas://dr-site/C:\\local\\base.dump"}, "does not name an object"),
        ({"retention_days": 0}, "retention_days"),
    ],
)
def test_location_and_retention_inputs_are_validated(
    app_sessionmaker, owner_engine, pilot, roots, domains, extra, match
):
    tenant = pilot["tenant_a"]
    local, remote = roots
    source = _verified_source(app_sessionmaker, tenant, local)
    _object(remote)
    _refused(app_sessionmaker, tenant, source, domains, match, **extra)
    assert _off_site_rows(app_sessionmaker, tenant) == []
    assert _audit_count(owner_engine, tenant) == 0


# ------------------------------------------------- same or unconfirmed failure domain


def test_reading_the_source_file_under_a_same_domain_alias_is_refused(
    app_sessionmaker, owner_engine, pilot, roots, domains
):
    tenant = pilot["tenant_a"]
    local, _ = roots
    source = _verified_source(app_sessionmaker, tenant, local)
    _refused(app_sessionmaker, tenant, source, domains, "same failure domain",
             location="host://cp-01/base.dump")
    assert _off_site_rows(app_sessionmaker, tenant) == []
    assert _audit_count(owner_engine, tenant) == 0
    assert OFF_SITE_BLOCKER in _blockers(app_sessionmaker, tenant)


def test_a_target_mount_inside_the_source_domain_is_refused(app_sessionmaker, pilot, roots):
    tenant = pilot["tenant_a"]
    local, _ = roots
    nested = local / "pretend-offsite"
    nested.mkdir()
    domains = off_site_backup.FailureDomains.from_document(
        _domain_document(local, None, dr_root=nested)
    )
    source = _verified_source(app_sessionmaker, tenant, local)
    _object(nested)
    _refused(app_sessionmaker, tenant, source, domains, "source's failure domain")
    assert _off_site_rows(app_sessionmaker, tenant) == []


def test_a_target_mount_not_readable_here_is_refused(app_sessionmaker, pilot, roots):
    tenant = pilot["tenant_a"]
    local, remote = roots
    domains = off_site_backup.FailureDomains.from_document(
        _domain_document(local, remote, dr_root=None)
    )
    source = _verified_source(app_sessionmaker, tenant, local)
    _refused(app_sessionmaker, tenant, source, domains, "not readable on this worker")


def test_an_object_on_the_sources_device_is_refused_under_a_map_that_calls_it_off_site(
    app_sessionmaker, pilot, roots, domains, monkeypatch
):
    tenant = pilot["tenant_a"]
    local, remote = roots
    monkeypatch.setattr(off_site_backup, "_device_of", REAL_DEVICE_OF)  # one real disk
    source = _verified_source(app_sessionmaker, tenant, local)
    _object(remote)
    _refused(app_sessionmaker, tenant, source, domains, "same device")
    assert _off_site_rows(app_sessionmaker, tenant) == []


def test_unapproved_source_or_target_domains_are_refused(app_sessionmaker, owner_engine, pilot,
                                                          roots, domains):
    tenant = pilot["tenant_a"]
    local, remote = roots
    source = _verified_source(app_sessionmaker, tenant, local)
    _object(remote)
    _refused(app_sessionmaker, tenant, source, domains, "copy's failure domain",
             location="s3://unlisted-bucket/base.dump")
    with app_sessionmaker() as s, s.begin(), tenant_scope(s, tenant):
        stray = service.record_backup(s, tenant_id=tenant, kind="logical",
                                      location_ref="host://unlisted/base.dump", now=_now(),
                                      byte_size=len(PAYLOAD)).backup_id
        service.verify_backup(s, tenant_id=tenant, backup_id=stray,
                              checksum_sha256=hashlib.sha256(PAYLOAD).hexdigest(), now=_now())
    _refused(app_sessionmaker, tenant, stray, domains, "source's failure domain is not")
    assert _off_site_rows(app_sessionmaker, tenant) == []
    assert _audit_count(owner_engine, tenant) == 0


@pytest.mark.parametrize(
    ("mutate", "match"),
    [
        (lambda d: d.update(schemaVersion="inv-off-site-failure-domains:1"), "schemaVersion"),
        (lambda d: d.update(note="x"), "unknown fields"),
        (lambda d: d["domains"].pop(), "at least two"),
        (lambda d: d["domains"][1].update(id="cp-site"), "listed twice"),
        (lambda d: d["domains"][1]["mounts"][0].update(locationPrefix="host://cp-01/dr/"), "overlap"),
        (lambda d: d["domains"][1]["mounts"][0].update(locationPrefix="nas://dr-site"), "end with"),
        (lambda d: d["domains"][1]["mounts"][0].update(readRoot="relative/path"), "not absolute"),
        (lambda d: d["domains"][1]["mounts"][0].update(note="x"), "unknown or missing"),
        (lambda d: d["domains"][1].update(mounts=[]), "no mounts"),
        (lambda d: d["domains"][1].update(readRoots=["/x"]), "unknown or missing"),
    ],
)
def test_the_failure_domain_map_is_parsed_strictly(roots, mutate, match):
    local, remote = roots
    document = _domain_document(local, remote)
    mutate(document)
    with pytest.raises(InvError, match=match):
        off_site_backup.FailureDomains.from_document(document)


# ----------------------------------------- the copy is bound to its exact source ID


def test_a_different_source_with_the_same_bytes_cannot_replay_anothers_record(
    app_sessionmaker, owner_engine, pilot, roots, domains
):
    tenant = pilot["tenant_a"]
    local, remote = roots
    source_a = _verified_source(app_sessionmaker, tenant, local, name="a.dump")
    source_b = _verified_source(app_sessionmaker, tenant, local, name="b.dump")
    _object(remote)
    recorded = _record(app_sessionmaker, tenant, source_a, domains)

    _refused(app_sessionmaker, tenant, source_b, domains, "copy of another backup")
    replay = _record(app_sessionmaker, tenant, source_a, domains)

    [(target, _, detail)] = _audit(owner_engine, tenant)
    assert replay.replayed and replay.backup_id == recorded.backup_id == target
    assert replay.source_backup_id == detail["sourceBackupId"] == source_a
    assert len(_off_site_rows(app_sessionmaker, tenant)) == 1


def test_twin_sources_racing_for_one_location_never_split_response_and_audit(
    app_sessionmaker, owner_engine, pilot, roots, domains
):
    """The r2 probe: equal tenant, kind, started_at, size, digest and location, distinct IDs."""
    tenant = pilot["tenant_a"]
    local, remote = roots
    moment = _now()
    twins = [_verified_source(app_sessionmaker, tenant, local, now=moment) for _ in range(2)]
    first, second = (_row(app_sessionmaker, tenant, t) for t in twins)
    assert twins[0] != twins[1]
    assert (first.started_at, first.location_ref, first.checksum_sha256) == (
        second.started_at, second.location_ref, second.checksum_sha256
    )
    _object(remote)
    barrier = threading.Barrier(2)

    def attempt(source):
        barrier.wait(timeout=10)
        try:
            return _record(app_sessionmaker, tenant, source, domains)
        except InvError as refusal:
            return refusal

    with concurrent.futures.ThreadPoolExecutor(max_workers=2) as pool:
        outcomes = list(pool.map(attempt, twins))

    recorded = [o for o in outcomes if not isinstance(o, InvError)]
    refused = [o for o in outcomes if isinstance(o, InvError)]
    assert len(recorded) == 1 and len(refused) == 1
    assert "copy of another backup" in refused[0].message
    [(target, _, detail)] = _audit(owner_engine, tenant)
    assert target == recorded[0].backup_id
    assert detail["sourceBackupId"] == recorded[0].source_backup_id
    assert recorded[0].backup_id == _expected_id(tenant, recorded[0].source_backup_id, remote)
    assert len(_off_site_rows(app_sessionmaker, tenant)) == 1


# ------------------------------------------------------------------------ retries


def test_retry_after_a_failed_transfer_records_once_then_replays(
    app_sessionmaker, owner_engine, pilot, roots, domains
):
    tenant = pilot["tenant_a"]
    local, remote = roots
    source = _verified_source(app_sessionmaker, tenant, local)
    _object(remote, payload=PAYLOAD[:100])  # interrupted transfer
    _refused(app_sessionmaker, tenant, source, domains, "different size")
    assert _off_site_rows(app_sessionmaker, tenant) == []

    _object(remote)  # operator re-copies
    first = _record(app_sessionmaker, tenant, source, domains)
    second = _record(app_sessionmaker, tenant, source, domains)  # lost response

    assert first.replayed is False and second.replayed is True
    assert second.backup_id == first.backup_id
    assert len(_off_site_rows(app_sessionmaker, tenant)) == 1
    assert _audit_count(owner_engine, tenant) == 1


def test_a_replay_still_reads_the_bytes_and_refuses_an_object_that_changed(
    app_sessionmaker, owner_engine, pilot, roots, domains
):
    tenant = pilot["tenant_a"]
    local, remote = roots
    source = _verified_source(app_sessionmaker, tenant, local)
    _object(remote)
    first = _record(app_sessionmaker, tenant, source, domains)
    before = _off_site_rows(app_sessionmaker, tenant)

    _object(remote, payload=PAYLOAD[:-1] + b"Z")
    _refused(app_sessionmaker, tenant, source, domains, "does not hash")
    assert _off_site_rows(app_sessionmaker, tenant) == before
    assert before[0][0] == first.backup_id
    assert _audit_count(owner_engine, tenant) == 1


def test_an_expired_record_of_the_same_copy_is_renewed_in_place(
    app_sessionmaker, owner_engine, pilot, roots, domains
):
    tenant = pilot["tenant_a"]
    local, remote = roots
    source = _verified_source(app_sessionmaker, tenant, local)
    _object(remote)
    first = _record(app_sessionmaker, tenant, source, domains)
    with owner_engine.begin() as c:
        c.execute(text("UPDATE backup_records SET retention_until = now() - interval '1 second' "
                       "WHERE backup_id = :b"), {"b": first.backup_id})
    assert OFF_SITE_BLOCKER in _blockers(app_sessionmaker, tenant)

    renewed = _record(app_sessionmaker, tenant, source, domains)

    assert (renewed.backup_id, renewed.renewed, renewed.replayed) == (first.backup_id, True, False)
    assert OFF_SITE_BLOCKER not in _blockers(app_sessionmaker, tenant)
    assert len(_off_site_rows(app_sessionmaker, tenant)) == 1
    assert [d["renewed"] for _, _, d in _audit(owner_engine, tenant)[1:]] == [True]


def test_a_location_that_already_holds_other_bytes_is_not_overwritten(
    app_sessionmaker, pilot, roots, domains
):
    tenant = pilot["tenant_a"]
    local, remote = roots
    first_source = _verified_source(app_sessionmaker, tenant, local)
    _object(remote)
    recorded = _record(app_sessionmaker, tenant, first_source, domains)

    other_payload = b"a different backup" * 10
    second_source = _verified_source(app_sessionmaker, tenant, local, other_payload, name="o.dump")
    _object(remote, payload=other_payload)
    _refused(app_sessionmaker, tenant, second_source, domains, "already records different bytes")
    rows = _off_site_rows(app_sessionmaker, tenant)
    assert [r[0] for r in rows] == [recorded.backup_id]
    assert rows[0][3] == hashlib.sha256(PAYLOAD).hexdigest()


def test_concurrent_recorders_of_one_copy_write_one_row(app_sessionmaker, owner_engine, pilot,
                                                        roots, domains):
    tenant = pilot["tenant_a"]
    local, remote = roots
    source = _verified_source(app_sessionmaker, tenant, local)
    _object(remote)
    barrier = threading.Barrier(2)

    def attempt():
        barrier.wait(timeout=10)
        return _record(app_sessionmaker, tenant, source, domains)

    with concurrent.futures.ThreadPoolExecutor(max_workers=2) as pool:
        results = [f.result(timeout=60) for f in [pool.submit(attempt), pool.submit(attempt)]]

    assert sorted(r.replayed for r in results) == [False, True]
    assert len({r.backup_id for r in results}) == 1
    assert {r.source_backup_id for r in results} == {source}
    assert len(_off_site_rows(app_sessionmaker, tenant)) == 1
    assert _audit_count(owner_engine, tenant) == 1


def test_concurrent_record_and_verify_of_one_location_share_one_lock_order(
    app_sessionmaker, owner_engine, pilot, roots, domains
):
    """Verify takes the location lock before the row, as record does: no deadlock (40P01)."""
    tenant = pilot["tenant_a"]
    local, remote = roots
    source = _verified_source(app_sessionmaker, tenant, local)
    _object(remote)
    recorded = _record(app_sessionmaker, tenant, source, domains)

    for _ in range(5):
        barrier = threading.Barrier(2)

        def replay():
            barrier.wait(timeout=10)
            return _record(app_sessionmaker, tenant, source, domains)

        def verify():
            barrier.wait(timeout=10)
            return _reverify(app_sessionmaker, tenant, recorded.backup_id, domains)

        with concurrent.futures.ThreadPoolExecutor(max_workers=2) as pool:
            replayed, verified = pool.submit(replay), pool.submit(verify)
            assert replayed.result(timeout=60).replayed
            assert verified.result(timeout=60).passed
    assert len(_off_site_rows(app_sessionmaker, tenant)) == 1
    assert _audit_count(owner_engine, tenant) == 1
    assert _audit_count(owner_engine, tenant, off_site_backup.AUDIT_REVERIFIED) == 5


def test_a_failure_after_the_row_is_flushed_rolls_back_both_row_and_audit(
    app_sessionmaker, owner_engine, pilot, roots, domains, monkeypatch
):
    tenant = pilot["tenant_a"]
    local, remote = roots
    source = _verified_source(app_sessionmaker, tenant, local)
    _object(remote)

    def fail(*args, **kwargs):
        raise RuntimeError("audit write failed")

    with monkeypatch.context() as m:
        m.setattr(off_site_backup.audit_service, "record_event", fail)
        with pytest.raises(RuntimeError, match="audit write failed"):
            _record(app_sessionmaker, tenant, source, domains)
    assert _off_site_rows(app_sessionmaker, tenant) == []
    assert _audit_count(owner_engine, tenant) == 0
    retried = _record(app_sessionmaker, tenant, source, domains)
    assert retried.replayed is False
    assert len(_off_site_rows(app_sessionmaker, tenant)) == _audit_count(owner_engine, tenant) == 1


# ------------------------------------------- rows written before the identity binding


def test_a_pre_binding_row_is_linked_only_when_named_and_then_replays(
    app_sessionmaker, owner_engine, pilot, roots, domains
):
    tenant = pilot["tenant_a"]
    local, remote = roots
    source = _verified_source(app_sessionmaker, tenant, local)
    _object(remote)
    legacy = _legacy_row(app_sessionmaker, tenant)

    # Not automatic: the catalogue cannot say which backup it copied.
    _refused(app_sessionmaker, tenant, source, domains, "named explicitly")
    with pytest.raises(InvError, match="not re-verified"):  # and verify never promotes it
        _reverify(app_sessionmaker, tenant, legacy, domains)

    linked = _record(app_sessionmaker, tenant, source, domains, link_legacy_backup_id=legacy)

    assert linked.linked_legacy_backup_id == legacy and linked.replayed is False
    assert linked.backup_id == _expected_id(tenant, source, remote, linked=legacy)
    rows = {r[0]: r[2] for r in _off_site_rows(app_sessionmaker, tenant)}
    assert rows == {legacy: False, linked.backup_id: True}  # superseded, history kept
    [(target, _, detail)] = _audit(owner_engine, tenant)
    assert target == linked.backup_id
    assert (detail["sourceBackupId"], detail["linkedLegacyBackupId"]) == (source, legacy)
    assert "operator named" in detail["linkEvidence"]
    assert OFF_SITE_BLOCKER not in _blockers(app_sessionmaker, tenant)

    again = _record(app_sessionmaker, tenant, source, domains)
    assert again.replayed and again.backup_id == linked.backup_id
    assert again.linked_legacy_backup_id == legacy  # the link the record carries
    assert _audit_count(owner_engine, tenant) == 1


def test_a_link_retry_succeeds_only_with_the_record_it_was_bound_to(
    app_sessionmaker, owner_engine, pilot, roots, domains
):
    """The r4 probe: after linking X, naming another record must not replay."""
    tenant = pilot["tenant_a"]
    local, remote = roots
    source = _verified_source(app_sessionmaker, tenant, local)
    _object(remote)
    legacy = _legacy_row(app_sessionmaker, tenant)
    other = _legacy_row(app_sessionmaker, tenant)  # a second pre-binding record, same object
    with owner_engine.begin() as c:
        c.execute(text("UPDATE backup_records SET verified = false WHERE backup_id = :b"),
                  {"b": other})
    linked = _record(app_sessionmaker, tenant, source, domains, link_legacy_backup_id=legacy)

    for wrong in (other, "bkp_01JABCDEFGHJKMNPQRSTVWXYZ0"):
        _refused(app_sessionmaker, tenant, source, domains, f"as a link of {legacy}",
                 link_legacy_backup_id=wrong)
    same = _record(app_sessionmaker, tenant, source, domains, link_legacy_backup_id=legacy)
    plain = _record(app_sessionmaker, tenant, source, domains)

    for retry in (same, plain):
        assert retry.replayed and retry.backup_id == linked.backup_id
        assert retry.linked_legacy_backup_id == legacy
    [(_, _, detail)] = _audit(owner_engine, tenant)
    assert detail["linkedLegacyBackupId"] == legacy
    assert _reverify(app_sessionmaker, tenant, linked.backup_id, domains).passed
    [(_, _, verified)] = _audit(owner_engine, tenant, off_site_backup.AUDIT_REVERIFIED)
    assert (verified["sourceBackupId"], verified["linkedLegacyBackupId"]) == (source, legacy)


def test_an_unlinked_record_is_not_replayed_for_a_named_link(app_sessionmaker, owner_engine,
                                                             pilot, roots, domains):
    tenant = pilot["tenant_a"]
    local, remote = roots
    source = _verified_source(app_sessionmaker, tenant, local)
    _object(remote)
    recorded = _record(app_sessionmaker, tenant, source, domains)
    stray = _legacy_row(app_sessionmaker, tenant)
    with owner_engine.begin() as c:
        c.execute(text("UPDATE backup_records SET verified = false WHERE backup_id = :b"),
                  {"b": stray})
    _refused(app_sessionmaker, tenant, source, domains, "without a link",
             link_legacy_backup_id=stray)
    assert _record(app_sessionmaker, tenant, source, domains).backup_id == recorded.backup_id
    assert _audit_count(owner_engine, tenant) == 1


def test_a_superseded_id_cannot_be_reverified_into_a_second_current_record(
    app_sessionmaker, owner_engine, pilot, roots, domains
):
    """The r3 probe: after linking, the old ID must not come back and outlive a failure."""
    tenant = pilot["tenant_a"]
    local, remote = roots
    source = _verified_source(app_sessionmaker, tenant, local)
    obj = _object(remote)
    legacy = _legacy_row(app_sessionmaker, tenant)
    linked = _record(app_sessionmaker, tenant, source, domains, link_legacy_backup_id=legacy)

    with pytest.raises(InvError, match="not re-verified"):
        _reverify(app_sessionmaker, tenant, legacy, domains)
    assert _row(app_sessionmaker, tenant, legacy).verified is False

    obj.write_bytes(b"corrupt")
    assert not _reverify(app_sessionmaker, tenant, linked.backup_id, domains).passed
    assert [r[2] for r in _off_site_rows(app_sessionmaker, tenant)] == [False, False]
    assert OFF_SITE_BLOCKER in _blockers(app_sessionmaker, tenant)


def test_a_failed_read_demotes_every_current_record_of_that_object(
    app_sessionmaker, owner_engine, pilot, roots, domains
):
    tenant = pilot["tenant_a"]
    local, remote = roots
    source = _verified_source(app_sessionmaker, tenant, local)
    obj = _object(remote)
    bound = _record(app_sessionmaker, tenant, source, domains)
    stale = _legacy_row(app_sessionmaker, tenant)  # e.g. a hand-written or pre-binding row
    obj.write_bytes(b"corrupt")

    failed = _reverify(app_sessionmaker, tenant, bound.backup_id, domains)

    assert not failed.passed
    assert {r[0]: r[2] for r in _off_site_rows(app_sessionmaker, tenant)} == {
        bound.backup_id: False, stale: False,
    }
    [(_, _, detail)] = _audit(owner_engine, tenant, off_site_backup.AUDIT_REVERIFY_FAILED)
    assert detail["alsoDemoted"] == [stale]
    assert OFF_SITE_BLOCKER in _blockers(app_sessionmaker, tenant)


def test_a_pre_binding_row_is_not_linked_when_its_source_is_ambiguous(
    app_sessionmaker, owner_engine, pilot, roots, domains
):
    tenant = pilot["tenant_a"]
    local, remote = roots
    source_a = _verified_source(app_sessionmaker, tenant, local, name="a.dump")
    source_b = _verified_source(app_sessionmaker, tenant, local, name="b.dump")
    _object(remote)
    legacy = _legacy_row(app_sessionmaker, tenant)

    for source in (source_a, source_b):  # even when named explicitly
        _refused(app_sessionmaker, tenant, source, domains, "named explicitly",
                 link_legacy_backup_id=legacy)

    assert _off_site_rows(app_sessionmaker, tenant) == [
        (legacy, TARGET_REF, True, hashlib.sha256(PAYLOAD).hexdigest(), len(PAYLOAD))
    ]
    assert _audit_count(owner_engine, tenant) == 0
    # A fresh copy at a new location is the explicit re-registration path.
    fresh_ref = "nas://dr-site/inv/a-fresh.dump"
    _object(remote, fresh_ref)
    fresh = _record(app_sessionmaker, tenant, source_a, domains, location=fresh_ref)
    assert fresh.source_backup_id == source_a and fresh.linked_legacy_backup_id is None


def test_a_pre_binding_row_whose_original_source_was_deleted_is_not_inherited(
    app_sessionmaker, owner_engine, pilot, roots, domains
):
    """The r3 probe: A recorded the row, A is deleted, B (same content) is now unique."""
    tenant = pilot["tenant_a"]
    local, remote = roots
    original = _verified_source(app_sessionmaker, tenant, local, name="a.dump")
    heir = _verified_source(app_sessionmaker, tenant, local, name="b.dump")
    _object(remote)
    legacy = _legacy_row(app_sessionmaker, tenant)
    with owner_engine.begin() as c:
        c.execute(text("DELETE FROM backup_records WHERE backup_id = :b"), {"b": original})

    _refused(app_sessionmaker, tenant, heir, domains, "named explicitly")
    assert {r[0]: r[2] for r in _off_site_rows(app_sessionmaker, tenant)} == {legacy: True}
    assert _audit_count(owner_engine, tenant) == 0


def test_a_named_link_must_name_a_current_record_at_that_location(app_sessionmaker, pilot, roots,
                                                                  domains):
    tenant = pilot["tenant_a"]
    local, remote = roots
    source = _verified_source(app_sessionmaker, tenant, local)
    _object(remote)
    _refused(app_sessionmaker, tenant, source, domains, "not a current record",
             link_legacy_backup_id="bkp_01JABCDEFGHJKMNPQRSTVWXYZ0")
    assert _off_site_rows(app_sessionmaker, tenant) == []


def test_a_derived_row_whose_source_was_deleted_is_never_linked_to_a_twin(
    app_sessionmaker, owner_engine, pilot, roots, domains
):
    """With its source gone, the twin is the only candidate; the row's identity still names C."""
    tenant = pilot["tenant_a"]
    local, remote = roots
    gone = _verified_source(app_sessionmaker, tenant, local, name="c.dump")
    twin = _verified_source(app_sessionmaker, tenant, local, name="s.dump")
    _object(remote)
    derived = _record(app_sessionmaker, tenant, gone, domains)
    with owner_engine.begin() as c:
        c.execute(text("DELETE FROM backup_records WHERE backup_id = :b"), {"b": gone})

    _refused(app_sessionmaker, tenant, twin, domains, "copy of another backup")
    assert _off_site_rows(app_sessionmaker, tenant)[0][:3] == (derived.backup_id, TARGET_REF, True)
    assert _audit_count(owner_engine, tenant) == 1


def test_derived_copy_ids_are_recognisable_and_random_ids_are_not(pilot, roots):
    tenant = pilot["tenant_a"]
    local, remote = roots
    source = "bkp_01JABCDEFGHJKMNPQRSTVWXYZ0"

    def target(document=None):
        return off_site_backup.FailureDomains.from_document(
            document or _domain_document(local, remote)
        ).resolve(TARGET_REF)

    derived = off_site_backup.copy_backup_id(tenant, source, TARGET_REF, target=target())
    assert off_site_backup.is_copy_backup_id(tenant, TARGET_REF, derived)
    assert not off_site_backup.is_copy_backup_id(tenant, "nas://dr-site/other.dump", derived)
    assert not off_site_backup.is_copy_backup_id(pilot["tenant_b"], TARGET_REF, derived)
    from saintvision.ids import new_id
    assert not any(
        off_site_backup.is_copy_backup_id(tenant, TARGET_REF, new_id("backup")) for _ in range(200)
    )
    renamed = _domain_document(local, remote)
    renamed["domains"][1]["id"] = "dr-site-2"
    reprefixed = _domain_document(local, remote)
    reprefixed["domains"][1]["mounts"][0]["locationPrefix"] = "nas://dr-site/inv/"
    rerooted = _domain_document(local, remote / "elsewhere")
    variants = [
        dict(source_backup_id="bkp_01JABCDEFGHJKMNPQRSTVWXYZ1", target=target()),
        dict(source_backup_id=source, target=target(renamed)),
        dict(source_backup_id=source, target=target(reprefixed)),  # same root, other object
        dict(source_backup_id=source, target=target(rerooted)),
        dict(source_backup_id=source, target=target(), linked_legacy_backup_id=new_id("backup")),
    ]
    for other in variants:
        assert derived != off_site_backup.copy_backup_id(tenant, location_ref=TARGET_REF, **other)
    # Two mounts that resolve the location to the same file name the same object.
    same_file = _domain_document(local, remote / "inv")
    same_file["domains"][1]["mounts"][0]["locationPrefix"] = "nas://dr-site/inv/"
    assert derived == off_site_backup.copy_backup_id(
        tenant, source, TARGET_REF, target=target(same_file)
    )


def test_a_pre_binding_row_with_other_bytes_is_still_a_conflict(app_sessionmaker, pilot, roots,
                                                                 domains):
    tenant = pilot["tenant_a"]
    local, remote = roots
    source = _verified_source(app_sessionmaker, tenant, local)
    _object(remote)
    _legacy_row(app_sessionmaker, tenant, payload=b"other bytes" * 9)
    _refused(app_sessionmaker, tenant, source, domains, "already records different bytes")


# ---------------------------------- a failed re-verification reaches readiness


def test_a_failed_reverify_is_committed_and_the_copy_stops_counting_until_it_matches_again(
    app_sessionmaker, owner_engine, pilot, roots, domains
):
    tenant = pilot["tenant_a"]
    local, remote = roots
    source = _verified_source(app_sessionmaker, tenant, local)
    obj = _object(remote)
    recorded = _record(app_sessionmaker, tenant, source, domains)
    first_verified_at = _row(app_sessionmaker, tenant, recorded.backup_id).verified_at
    assert OFF_SITE_BLOCKER not in _blockers(app_sessionmaker, tenant)

    obj.write_bytes(PAYLOAD[:-1] + b"Q")
    failed = _reverify(app_sessionmaker, tenant, recorded.backup_id, domains)

    assert failed.passed is False and "no longer hashes" in failed.reason
    demoted = _row(app_sessionmaker, tenant, recorded.backup_id)
    assert demoted.verified is False
    assert demoted.checksum_sha256 == hashlib.sha256(PAYLOAD).hexdigest()  # history kept
    assert demoted.verified_at == first_verified_at
    assert OFF_SITE_BLOCKER in _blockers(app_sessionmaker, tenant)
    [(target, outcome, detail)] = _audit(owner_engine, tenant, off_site_backup.AUDIT_REVERIFY_FAILED)
    assert (target, outcome) == (recorded.backup_id, "error")
    assert detail["observedSha256"] == hashlib.sha256(PAYLOAD[:-1] + b"Q").hexdigest()
    assert detail["objectPath"] == str(obj)

    # A record request cannot paper over the demotion; the existing record is re-verified.
    obj.write_bytes(PAYLOAD)
    _refused(app_sessionmaker, tenant, source, domains, "re-verify the existing record")
    healed = _reverify(app_sessionmaker, tenant, recorded.backup_id, domains)
    assert healed.passed is True
    restored = _row(app_sessionmaker, tenant, recorded.backup_id)
    assert restored.verified is True and restored.verified_at > first_verified_at
    assert OFF_SITE_BLOCKER not in _blockers(app_sessionmaker, tenant)
    assert _audit_count(owner_engine, tenant, off_site_backup.AUDIT_REVERIFIED) == 1
    assert len(_off_site_rows(app_sessionmaker, tenant)) == 1


def test_good_bytes_in_a_sibling_file_cannot_heal_the_recorded_object(
    app_sessionmaker, pilot, roots, domains
):
    """The r2 probe: re-verification is bound to the object the record names."""
    tenant = pilot["tenant_a"]
    local, remote = roots
    source = _verified_source(app_sessionmaker, tenant, local)
    obj = _object(remote)
    recorded = _record(app_sessionmaker, tenant, source, domains)
    obj.write_bytes(b"corrupt")
    assert not _reverify(app_sessionmaker, tenant, recorded.backup_id, domains).passed
    _object(remote, "nas://dr-site/inv/unrelated.dump")  # the old bytes, elsewhere in the root

    again = _reverify(app_sessionmaker, tenant, recorded.backup_id, domains)

    assert again.passed is False and obj.read_bytes() == b"corrupt"
    assert _row(app_sessionmaker, tenant, recorded.backup_id).verified is False
    assert OFF_SITE_BLOCKER in _blockers(app_sessionmaker, tenant)


def test_a_mount_moved_into_the_source_domain_cannot_heal_a_corrupt_copy(
    app_sessionmaker, pilot, roots, domains
):
    """The r3 probe: same logical location, mount re-pointed at good bytes in the source domain."""
    tenant = pilot["tenant_a"]
    local, remote = roots
    source = _verified_source(app_sessionmaker, tenant, local)
    obj = _object(remote)
    recorded = _record(app_sessionmaker, tenant, source, domains)
    obj.write_bytes(b"corrupt")
    assert not _reverify(app_sessionmaker, tenant, recorded.backup_id, domains).passed
    good = local / "good"
    _object(good)
    moved = off_site_backup.FailureDomains.from_document(_domain_document(local, None, dr_root=good))

    _refused(app_sessionmaker, tenant, source, moved, "source's failure domain")
    again = _reverify(app_sessionmaker, tenant, recorded.backup_id, moved)

    assert again.passed is False and "no longer reproduces" in again.reason
    assert obj.read_bytes() == b"corrupt"
    assert _row(app_sessionmaker, tenant, recorded.backup_id).verified is False
    assert OFF_SITE_BLOCKER in _blockers(app_sessionmaker, tenant)


def test_a_prefix_change_that_resolves_the_location_elsewhere_restores_nothing(
    app_sessionmaker, owner_engine, pilot, roots, domains
):
    """The r4 probe: same domain and root, prefix nas://dr-site/ -> nas://dr-site/inv/."""
    tenant = pilot["tenant_a"]
    local, remote = roots
    source = _verified_source(app_sessionmaker, tenant, local)
    original = _object(remote)  # root/inv/base.dump
    recorded = _record(app_sessionmaker, tenant, source, domains)
    original.write_bytes(b"corrupt")
    assert not _reverify(app_sessionmaker, tenant, recorded.backup_id, domains).passed
    assert OFF_SITE_BLOCKER in _blockers(app_sessionmaker, tenant)
    decoy = remote / "base.dump"  # what the new prefix resolves the same location to
    decoy.write_bytes(PAYLOAD)
    document = _domain_document(local, remote)
    document["domains"][1]["mounts"][0]["locationPrefix"] = "nas://dr-site/inv/"
    reprefixed = off_site_backup.FailureDomains.from_document(document)
    assert reprefixed.resolve(TARGET_REF).path == decoy

    again = _reverify(app_sessionmaker, tenant, recorded.backup_id, reprefixed)
    assert again.passed is False and "no longer reproduces" in again.reason
    assert _row(app_sessionmaker, tenant, recorded.backup_id).verified is False
    assert OFF_SITE_BLOCKER in _blockers(app_sessionmaker, tenant)

    # Recording under the new mapping is an explicit new binding of the object it
    # now names -- never a replay of the old ID, which stays demoted.
    rebound = _record(app_sessionmaker, tenant, source, reprefixed)
    assert rebound.replayed is False and rebound.backup_id != recorded.backup_id
    assert rebound.backup_id == off_site_backup.copy_backup_id(
        tenant, source, TARGET_REF, target=reprefixed.resolve(TARGET_REF)
    )
    assert _row(app_sessionmaker, tenant, recorded.backup_id).verified is False
    [_, (_, _, detail)] = _audit(owner_engine, tenant)
    assert (detail["objectPath"], detail["mountPrefix"]) == (str(decoy), "nas://dr-site/inv/")

    # Under the original mapping the old record is still the original object: it is
    # healed only by that object, and the right ID then replays.
    assert not _reverify(app_sessionmaker, tenant, recorded.backup_id, domains).passed
    original.write_bytes(PAYLOAD)
    assert _reverify(app_sessionmaker, tenant, recorded.backup_id, domains).passed
    replay = _record(app_sessionmaker, tenant, source, domains)
    assert replay.replayed and replay.backup_id == recorded.backup_id


def test_a_changed_mapping_demotes_the_record_until_it_is_recorded_again(
    app_sessionmaker, owner_engine, pilot, roots, domains
):
    tenant = pilot["tenant_a"]
    local, remote = roots
    source = _verified_source(app_sessionmaker, tenant, local)
    _object(remote)
    first = _record(app_sessionmaker, tenant, source, domains)
    elsewhere = remote / "remounted"
    _object(elsewhere)
    remapped = off_site_backup.FailureDomains.from_document(
        _domain_document(local, None, dr_root=elsewhere)
    )

    # The old record conflicts until verify has seen that it no longer reproduces.
    _refused(app_sessionmaker, tenant, source, remapped, "different approved mapping")
    stale = _reverify(app_sessionmaker, tenant, first.backup_id, remapped)
    assert stale.passed is False and "no longer reproduces" in stale.reason
    assert OFF_SITE_BLOCKER in _blockers(app_sessionmaker, tenant)

    rebound = _record(app_sessionmaker, tenant, source, remapped)  # the explicit rebind
    assert rebound.backup_id == _expected_id(tenant, source, elsewhere) != first.backup_id
    assert {r[0]: r[2] for r in _off_site_rows(app_sessionmaker, tenant)} == {
        first.backup_id: False, rebound.backup_id: True,
    }
    assert OFF_SITE_BLOCKER not in _blockers(app_sessionmaker, tenant)
    assert _reverify(app_sessionmaker, tenant, rebound.backup_id, remapped).passed


def test_a_map_that_puts_the_copy_inside_the_source_domain_demotes_it(
    app_sessionmaker, pilot, roots, domains
):
    tenant = pilot["tenant_a"]
    local, remote = roots
    source = _verified_source(app_sessionmaker, tenant, local)
    _object(remote)
    recorded = _record(app_sessionmaker, tenant, source, domains)
    document = _domain_document(local, remote)
    document["domains"][0]["mounts"].append({"locationPrefix": "host://cp-02/", "readRoot": str(remote)})
    widened = off_site_backup.FailureDomains.from_document(document)

    result = _reverify(app_sessionmaker, tenant, recorded.backup_id, widened)

    assert result.passed is False and "no longer separate" in result.reason
    assert OFF_SITE_BLOCKER in _blockers(app_sessionmaker, tenant)


def test_a_location_dropped_from_the_map_demotes_its_record(app_sessionmaker, pilot, roots, domains):
    tenant = pilot["tenant_a"]
    local, remote = roots
    source = _verified_source(app_sessionmaker, tenant, local)
    _object(remote)
    recorded = _record(app_sessionmaker, tenant, source, domains)
    document = _domain_document(local, remote)
    document["domains"][1]["mounts"][0]["locationPrefix"] = "nas://other-site/"
    dropped = off_site_backup.FailureDomains.from_document(document)

    result = _reverify(app_sessionmaker, tenant, recorded.backup_id, dropped)

    assert result.passed is False and "not in the current approved" in result.reason
    assert OFF_SITE_BLOCKER in _blockers(app_sessionmaker, tenant)


def _reprefixed(local, remote, prefix="nas://dr-site/inv/"):
    document = _domain_document(local, remote)
    document["domains"][1]["mounts"][0]["locationPrefix"] = prefix
    return off_site_backup.FailureDomains.from_document(document)


def _withdrawn(local, remote):
    document = _domain_document(local, remote)
    document["domains"][1]["mounts"][0]["locationPrefix"] = "nas://other-site/"
    return off_site_backup.FailureDomains.from_document(document)


def _current(factory, tenant, location=TARGET_REF):
    return [r[0] for r in _off_site_rows(factory, tenant) if r[1] == location and r[2]]


def test_a_map_round_trip_leaves_one_current_record_and_removal_leaves_none(
    app_sessionmaker, owner_engine, pilot, roots, domains
):
    """The r5 probe: map A -> map B (rebind) -> map A again -> location removed."""
    tenant = pilot["tenant_a"]
    local, remote = roots
    source = _verified_source(app_sessionmaker, tenant, local)
    original = _object(remote)
    first = _record(app_sessionmaker, tenant, source, domains)
    original.write_bytes(b"corrupt")
    assert not _reverify(app_sessionmaker, tenant, first.backup_id, domains).passed
    map_b = _reprefixed(local, remote)
    (remote / "base.dump").write_bytes(PAYLOAD)
    second = _record(app_sessionmaker, tenant, source, map_b)  # explicit rebind under map B
    assert _current(app_sessionmaker, tenant) == [second.backup_id]

    original.write_bytes(PAYLOAD)
    back = _reverify(app_sessionmaker, tenant, first.backup_id, domains)  # map A again

    assert back.passed
    assert _current(app_sessionmaker, tenant) == [first.backup_id]  # B superseded, not kept
    [*_, (_, _, detail)] = _audit(owner_engine, tenant, off_site_backup.AUDIT_REVERIFIED)
    assert detail["superseded"] == [second.backup_id]
    assert _record(app_sessionmaker, tenant, source, domains).replayed

    gone = _reverify(app_sessionmaker, tenant, first.backup_id, _withdrawn(local, remote))
    assert gone.passed is False and _current(app_sessionmaker, tenant) == []
    assert OFF_SITE_BLOCKER in _blockers(app_sessionmaker, tenant)


def test_verifying_any_record_at_a_withdrawn_location_demotes_all_of_it(
    app_sessionmaker, owner_engine, pilot, roots, domains
):
    tenant = pilot["tenant_a"]
    local, remote = roots
    source = _verified_source(app_sessionmaker, tenant, local)
    original = _object(remote)
    first = _record(app_sessionmaker, tenant, source, domains)
    original.write_bytes(b"corrupt")
    assert not _reverify(app_sessionmaker, tenant, first.backup_id, domains).passed
    (remote / "base.dump").write_bytes(PAYLOAD)
    second = _record(app_sessionmaker, tenant, source, _reprefixed(local, remote))
    assert OFF_SITE_BLOCKER not in _blockers(app_sessionmaker, tenant)

    # The already-demoted record is the one verified; the current one still goes.
    result = _reverify(app_sessionmaker, tenant, first.backup_id, _withdrawn(local, remote))

    assert result.passed is False and _current(app_sessionmaker, tenant) == []
    [*_, (_, _, detail)] = _audit(owner_engine, tenant, off_site_backup.AUDIT_REVERIFY_FAILED)
    assert detail["alsoDemoted"] == [second.backup_id]
    assert OFF_SITE_BLOCKER in _blockers(app_sessionmaker, tenant)


def test_existing_duplicate_current_records_collapse_to_the_verified_one(
    app_sessionmaker, owner_engine, pilot, roots, domains
):
    """Rows an earlier revision left both current at one location."""
    tenant = pilot["tenant_a"]
    local, remote = roots
    source = _verified_source(app_sessionmaker, tenant, local)
    _object(remote)
    bound = _record(app_sessionmaker, tenant, source, domains)
    duplicate = _legacy_row(app_sessionmaker, tenant)  # verified, same location
    assert sorted(_current(app_sessionmaker, tenant)) == sorted([bound.backup_id, duplicate])
    _refused(app_sessionmaker, tenant, source, domains, "named explicitly")  # record never adds

    assert _reverify(app_sessionmaker, tenant, bound.backup_id, domains).passed
    assert _current(app_sessionmaker, tenant) == [bound.backup_id]
    assert _row(app_sessionmaker, tenant, duplicate).checksum_sha256 is not None  # history kept


def test_superseding_is_atomic_with_its_audit(app_sessionmaker, owner_engine, pilot, roots,
                                              domains, monkeypatch):
    tenant = pilot["tenant_a"]
    local, remote = roots
    source = _verified_source(app_sessionmaker, tenant, local)
    _object(remote)
    bound = _record(app_sessionmaker, tenant, source, domains)
    duplicate = _legacy_row(app_sessionmaker, tenant)
    before = sorted(_current(app_sessionmaker, tenant))

    def fail(*args, **kwargs):
        raise RuntimeError("audit write failed")

    with monkeypatch.context() as m:
        m.setattr(off_site_backup.audit_service, "record_event", fail)
        with pytest.raises(RuntimeError):
            _reverify(app_sessionmaker, tenant, bound.backup_id, domains)
    assert sorted(_current(app_sessionmaker, tenant)) == before == sorted([bound.backup_id, duplicate])
    assert _audit_count(owner_engine, tenant, off_site_backup.AUDIT_REVERIFIED) == 0


def test_concurrent_verifies_at_one_location_never_leave_two_current(
    app_sessionmaker, owner_engine, pilot, roots, domains
):
    tenant = pilot["tenant_a"]
    local, remote = roots
    source = _verified_source(app_sessionmaker, tenant, local)
    original = _object(remote)
    first = _record(app_sessionmaker, tenant, source, domains)
    original.write_bytes(b"corrupt")
    _reverify(app_sessionmaker, tenant, first.backup_id, domains)
    map_b = _reprefixed(local, remote)
    (remote / "base.dump").write_bytes(PAYLOAD)
    second = _record(app_sessionmaker, tenant, source, map_b)
    original.write_bytes(PAYLOAD)

    for _ in range(5):
        barrier = threading.Barrier(2)

        def verify(backup_id, mapping):
            barrier.wait(timeout=10)
            return _reverify(app_sessionmaker, tenant, backup_id, mapping)

        with concurrent.futures.ThreadPoolExecutor(max_workers=2) as pool:
            a = pool.submit(verify, first.backup_id, domains)
            b = pool.submit(verify, second.backup_id, map_b)
            a.result(timeout=60), b.result(timeout=60)
        assert len(_current(app_sessionmaker, tenant)) == 1


def test_reconcile_withdraws_only_unmapped_locations_of_one_tenant(
    app_engine, app_sessionmaker, owner_engine, pilot, roots, domains, tmp_path
):
    tenant, other_tenant = pilot["tenant_a"], pilot["tenant_b"]
    local, remote = roots
    source = _verified_source(app_sessionmaker, tenant, local)
    other_source = _verified_source(app_sessionmaker, other_tenant, local, name="t2.dump")
    kept_ref = "nas://dr-site/keep/base.dump"
    _object(remote)
    _object(remote, kept_ref)
    dropped = _record(app_sessionmaker, tenant, source, domains)
    kept = _record(app_sessionmaker, tenant, source, domains, location=kept_ref)
    foreign = _record(app_sessionmaker, other_tenant, other_source, domains)
    document = _domain_document(local, remote)
    document["domains"][1]["mounts"][0]["locationPrefix"] = "nas://dr-site/keep/"
    narrowed = off_site_backup.FailureDomains.from_document(document)

    with app_sessionmaker() as s, s.begin(), tenant_scope(s, tenant):
        withdrawn = off_site_backup.withdraw_unmapped_off_site_copies(
            s, tenant_id=tenant, domains=narrowed, actor_id="usr_operator", now=_now()
        )
    assert withdrawn == [dropped.backup_id]
    assert {r[0]: r[2] for r in _off_site_rows(app_sessionmaker, tenant)} == {
        dropped.backup_id: False, kept.backup_id: True,
    }
    assert _off_site_rows(app_sessionmaker, other_tenant)[0][:3] == (foreign.backup_id, TARGET_REF, True)
    [(target, outcome, _)] = _audit(owner_engine, tenant, off_site_backup.AUDIT_WITHDRAWN)
    assert (target, outcome) == (dropped.backup_id, "error")
    assert OFF_SITE_BLOCKER not in _blockers(app_sessionmaker, tenant)  # kept still counts

    domains_file = tmp_path / "narrowed.json"
    domains_file.write_text(json.dumps(document), encoding="utf-8")
    code, body = cli.run(argparse.Namespace(
        dsn_env="INV_OFFSITE_TEST_DSN_UNSET", tenant=str(tenant), failure_domains=domains_file,
        actor="usr_operator", json=True, command="reconcile"), engine=app_engine)
    assert (code, body) == (cli.EXIT_OK, {"status": "reconciled", "withdrawn": []})  # idempotent


def test_the_tenant_filter_holds_even_on_a_connection_that_bypasses_rls(
    app_sessionmaker, owner_engine, pilot, roots, domains
):
    """Defence in depth: RLS hides other tenants from the app role; the query must too."""
    from sqlalchemy.orm import sessionmaker

    tenant, other_tenant = pilot["tenant_a"], pilot["tenant_b"]
    local, remote = roots
    source = _verified_source(app_sessionmaker, tenant, local)
    other_source = _verified_source(app_sessionmaker, other_tenant, local, name="t2.dump")
    _object(remote)
    mine = _record(app_sessionmaker, tenant, source, domains)
    theirs = _record(app_sessionmaker, other_tenant, other_source, domains)
    owner = sessionmaker(bind=owner_engine, future=True)

    with owner() as s, s.begin():
        withdrawn = off_site_backup.withdraw_unmapped_off_site_copies(
            s, tenant_id=tenant, domains=_withdrawn(local, remote), actor_id="usr_operator",
            now=_now(),
        )
    assert withdrawn == [mine.backup_id]
    assert _off_site_rows(app_sessionmaker, other_tenant)[0][:3] == (theirs.backup_id, TARGET_REF, True)


def _reconcile(factory, tenant, domains, *, lock_timeout_ms=None, scoped=True):
    with factory() as s, s.begin():
        if lock_timeout_ms is not None:
            s.execute(text(f"SET LOCAL lock_timeout = '{int(lock_timeout_ms)}ms'"))
        if scoped:
            with tenant_scope(s, tenant):
                return off_site_backup.withdraw_unmapped_off_site_copies(
                    s, tenant_id=tenant, domains=domains, actor_id="usr_operator", now=_now()
                )
        return off_site_backup.withdraw_unmapped_off_site_copies(
            s, tenant_id=tenant, domains=domains, actor_id="usr_operator", now=_now()
        )


def _two_location_tenant(factory, tenant, local, remote, domains):
    """A current at nas://dr-site/a/…; B's object staged at nas://dr-site/b/… but not recorded."""
    source = _verified_source(factory, tenant, local)
    a_ref, b_ref = "nas://dr-site/a/base.dump", "nas://dr-site/b/base.dump"
    _object(remote, a_ref)
    _object(remote, b_ref)
    a = _record(factory, tenant, source, domains, location=a_ref)
    new_map = _withdrawn(local, remote)  # excludes both a and b
    return source, a, a_ref, b_ref, new_map


def test_a_record_in_flight_when_reconcile_starts_is_withdrawn_by_that_reconcile(
    app_sessionmaker, owner_engine, pilot, roots, domains, monkeypatch
):
    """The r6 probe: record(B) under the old map overlaps reconcile under the new one."""
    tenant = pilot["tenant_a"]
    local, remote = roots
    source, a, a_ref, b_ref, new_map = _two_location_tenant(
        app_sessionmaker, tenant, local, remote, domains
    )
    inside, release = threading.Event(), threading.Event()
    real_read = off_site_backup._read_object  # noqa: SLF001

    def paused_read(target, **kw):
        if threading.current_thread().name == "writer":
            inside.set()
            assert release.wait(timeout=30)
        return real_read(target, **kw)

    monkeypatch.setattr(off_site_backup, "_read_object", paused_read)
    writer = threading.Thread(
        name="writer",
        target=lambda: _record(app_sessionmaker, tenant, source, domains, location=b_ref),
    )
    writer.start()
    assert inside.wait(timeout=30)  # record(B) holds the tenant (shared) and location locks
    with concurrent.futures.ThreadPoolExecutor(max_workers=1) as pool:
        reconciled = pool.submit(_reconcile, app_sessionmaker, tenant, new_map)
        assert not reconciled.done() and not _wait_done(reconciled, 1.0)  # ordered after B
        release.set()
        writer.join(timeout=60)
        withdrawn = reconciled.result(timeout=60)

    b = off_site_backup.copy_backup_id(tenant, source, b_ref, target=domains.resolve(b_ref))
    assert sorted(withdrawn) == sorted([a.backup_id, b])  # nothing left for a second run
    assert _current(app_sessionmaker, tenant, a_ref) == _current(app_sessionmaker, tenant, b_ref) == []
    assert OFF_SITE_BLOCKER in _blockers(app_sessionmaker, tenant)
    assert _reconcile(app_sessionmaker, tenant, new_map) == []


def test_a_verify_in_flight_when_reconcile_starts_is_withdrawn_by_that_reconcile(
    app_sessionmaker, owner_engine, pilot, roots, domains, monkeypatch
):
    """verify(A) under the old map re-promotes A while reconcile under the new one starts."""
    tenant = pilot["tenant_a"]
    local, remote = roots
    source, a, a_ref, _b_ref, new_map = _two_location_tenant(
        app_sessionmaker, tenant, local, remote, domains
    )
    obj = remote / "a" / "base.dump"
    obj.write_bytes(b"corrupt")
    assert not _reverify(app_sessionmaker, tenant, a.backup_id, domains).passed  # A not current
    obj.write_bytes(PAYLOAD)
    inside, release = threading.Event(), threading.Event()
    real_read = off_site_backup._read_object  # noqa: SLF001

    def paused_read(target, **kw):
        if threading.current_thread().name == "writer":
            inside.set()
            assert release.wait(timeout=30)
        return real_read(target, **kw)

    monkeypatch.setattr(off_site_backup, "_read_object", paused_read)
    writer = threading.Thread(
        name="writer", target=lambda: _reverify(app_sessionmaker, tenant, a.backup_id, domains)
    )
    writer.start()
    assert inside.wait(timeout=30)
    with concurrent.futures.ThreadPoolExecutor(max_workers=1) as pool:
        reconciled = pool.submit(_reconcile, app_sessionmaker, tenant, new_map)
        assert not _wait_done(reconciled, 1.0)
        release.set()
        writer.join(timeout=60)
        withdrawn = reconciled.result(timeout=60)

    assert withdrawn == [a.backup_id]
    assert _current(app_sessionmaker, tenant, a_ref) == []
    assert OFF_SITE_BLOCKER in _blockers(app_sessionmaker, tenant)


def test_a_record_started_during_reconcile_runs_after_it_under_its_own_map(
    app_sessionmaker, owner_engine, pilot, roots, domains, monkeypatch
):
    tenant = pilot["tenant_a"]
    local, remote = roots
    source, a, a_ref, b_ref, new_map = _two_location_tenant(
        app_sessionmaker, tenant, local, remote, domains
    )
    holding, release = threading.Event(), threading.Event()
    real_lock = off_site_backup._lock_tenant  # noqa: SLF001

    def paused_lock(session, *, tenant_id, exclusive):
        real_lock(session, tenant_id=tenant_id, exclusive=exclusive)
        if exclusive:
            holding.set()
            assert release.wait(timeout=30)

    monkeypatch.setattr(off_site_backup, "_lock_tenant", paused_lock)
    with concurrent.futures.ThreadPoolExecutor(max_workers=2) as pool:
        reconciled = pool.submit(_reconcile, app_sessionmaker, tenant, new_map)
        assert holding.wait(timeout=30)
        recorded = pool.submit(_record, app_sessionmaker, tenant, source, domains, location=b_ref)
        assert not _wait_done(recorded, 1.0)  # waits for the reconcile, not interleaved with it
        release.set()
        withdrawn = reconciled.result(timeout=60)
        b = recorded.result(timeout=60)

    # Serial order reconcile -> record(B, old map): A withdrawn, B recorded under its map.
    assert withdrawn == [a.backup_id]
    assert _current(app_sessionmaker, tenant, b_ref) == [b.backup_id]
    assert _reconcile(app_sessionmaker, tenant, new_map) == [b.backup_id]  # the next run


def _wait_done(future, seconds):
    try:
        future.result(timeout=seconds)
    except concurrent.futures.TimeoutError:
        return False
    return True


def _hold_advisory(owner_engine, key, *, shared=False):
    connection = owner_engine.connect()
    transaction = connection.begin()
    function = "pg_advisory_xact_lock_shared" if shared else "pg_advisory_xact_lock"
    connection.execute(text(f"SELECT {function}(:k)"), {"k": key})
    return connection, transaction


def test_records_and_verifies_at_other_locations_of_a_tenant_do_not_wait_on_each_other(
    app_sessionmaker, owner_engine, pilot, roots, domains, monkeypatch
):
    """record/verify take the tenant lock shared: only reconcile serialises a tenant.

    Two sources, so the source row lock (which does order two copies of one
    source) is not what is measured here.
    """
    tenant = pilot["tenant_a"]
    local, remote = roots
    source = _verified_source(app_sessionmaker, tenant, local)
    other_payload = b"another backup" * 40
    other = _verified_source(app_sessionmaker, tenant, local, other_payload, name="o.dump")
    one_ref, two_ref = "nas://dr-site/one/base.dump", "nas://dr-site/two/o.dump"
    _object(remote, one_ref)
    _object(remote, two_ref, payload=other_payload)
    existing = _record(app_sessionmaker, tenant, other, domains, location=two_ref)
    inside, release = threading.Event(), threading.Event()
    real_read = off_site_backup._read_object  # noqa: SLF001

    def paused_read(target, **kw):
        if threading.current_thread().name == "writer":
            inside.set()
            assert release.wait(timeout=30)
        return real_read(target, **kw)

    monkeypatch.setattr(off_site_backup, "_read_object", paused_read)
    writer = threading.Thread(
        name="writer",
        target=lambda: _record(app_sessionmaker, tenant, source, domains, location=one_ref),
    )
    writer.start()
    try:
        assert inside.wait(timeout=30)  # record(one) holds its locks
        with app_sessionmaker() as s, s.begin(), tenant_scope(s, tenant):
            s.execute(text("SET LOCAL lock_timeout = '1000ms'"))
            replay = off_site_backup.record_off_site_copy(
                s, tenant_id=tenant, source_backup_id=other, location_ref=two_ref,
                domains=domains, actor_id="usr_operator", now=_now(), os_type=OS_TYPE,
            )
        with app_sessionmaker() as s, s.begin(), tenant_scope(s, tenant):
            s.execute(text("SET LOCAL lock_timeout = '1000ms'"))
            verified = off_site_backup.reverify_off_site_copy(
                s, tenant_id=tenant, backup_id=existing.backup_id, domains=domains,
                actor_id="usr_operator", now=_now(), os_type=OS_TYPE,
            )
    finally:
        release.set()
        writer.join(timeout=60)
    assert replay.replayed and verified.passed
    assert len(_current(app_sessionmaker, tenant, one_ref)) == 1


def test_reconcile_waits_only_on_its_own_tenant_and_withdrawn_locations(
    app_sessionmaker, owner_engine, pilot, roots, domains
):
    """X08: lock contention of unrelated tenants and locations is not reconcile's to wait on.

    Run on an RLS-bypassing (owner) connection, so the tenant filter of the
    location enumeration -- not RLS -- is what keeps another tenant's location
    out of the locks taken. A positive control shows the timeout does bite.
    """
    from psycopg.errors import LockNotAvailable
    from sqlalchemy.exc import OperationalError
    from sqlalchemy.orm import sessionmaker

    tenant, other_tenant = pilot["tenant_a"], pilot["tenant_b"]
    local, remote = roots
    source = _verified_source(app_sessionmaker, tenant, local)
    other_source = _verified_source(app_sessionmaker, other_tenant, local, name="t2.dump")
    mine_ref, kept_ref = "nas://dr-site/a/base.dump", "nas://dr-site/keep/base.dump"
    theirs_ref = "nas://dr-site/only-theirs/base.dump"
    for ref in (mine_ref, kept_ref, theirs_ref):
        _object(remote, ref)
    mine = _record(app_sessionmaker, tenant, source, domains, location=mine_ref)
    _record(app_sessionmaker, tenant, source, domains, location=kept_ref)
    _record(app_sessionmaker, other_tenant, other_source, domains, location=theirs_ref)
    document = _domain_document(local, remote)
    document["domains"][1]["mounts"][0]["locationPrefix"] = "nas://dr-site/keep/"
    narrowed = off_site_backup.FailureDomains.from_document(document)
    owner = sessionmaker(bind=owner_engine, future=True)

    unrelated = [
        off_site_backup.tenant_lock_key(other_tenant),
        off_site_backup.location_lock_key(other_tenant, theirs_ref),
        off_site_backup.location_lock_key(tenant, theirs_ref),  # the X08 key
        off_site_backup.location_lock_key(tenant, kept_ref),  # still approved
    ]
    held = [_hold_advisory(owner_engine, key) for key in unrelated]
    try:
        assert _reconcile(owner, tenant, narrowed, lock_timeout_ms=500, scoped=False) == [
            mine.backup_id
        ]
    finally:
        for connection, transaction in held:
            transaction.rollback()
            connection.close()
    assert _off_site_rows(app_sessionmaker, other_tenant)[0][2] is True

    # Positive control: this tenant's own lock does make it wait (and time out).
    connection, transaction = _hold_advisory(owner_engine, off_site_backup.tenant_lock_key(tenant),
                                             shared=True)
    try:
        with pytest.raises(OperationalError) as caught:
            _reconcile(owner, tenant, narrowed, lock_timeout_ms=300, scoped=False)
        assert isinstance(caught.value.orig, LockNotAvailable)
    finally:
        transaction.rollback()
        connection.close()


def test_an_absent_object_is_a_trusted_failure_and_another_valid_copy_keeps_readiness(
    app_sessionmaker, pilot, roots, domains
):
    tenant = pilot["tenant_a"]
    local, remote = roots
    source = _verified_source(app_sessionmaker, tenant, local)
    one_ref, two_ref = "nas://dr-site/inv/one.dump", "nas://dr-site/inv/two.dump"
    one_obj, two_obj = _object(remote, one_ref), _object(remote, two_ref)
    one = _record(app_sessionmaker, tenant, source, domains, location=one_ref)
    two = _record(app_sessionmaker, tenant, source, domains, location=two_ref)
    assert one.backup_id != two.backup_id

    one_obj.unlink()
    assert _reverify(app_sessionmaker, tenant, one.backup_id, domains).reason == (
        "the off-site copy is absent"
    )
    assert OFF_SITE_BLOCKER not in _blockers(app_sessionmaker, tenant)  # two still verified

    two_obj.write_bytes(PAYLOAD[:10])
    assert not _reverify(app_sessionmaker, tenant, two.backup_id, domains).passed
    assert OFF_SITE_BLOCKER in _blockers(app_sessionmaker, tenant)
    assert [r[2] for r in _off_site_rows(app_sessionmaker, tenant)] == [False, False]


def test_an_observation_that_says_nothing_about_the_object_writes_nothing(
    app_sessionmaker, owner_engine, pilot, roots, domains
):
    tenant = pilot["tenant_a"]
    local, remote = roots
    source = _verified_source(app_sessionmaker, tenant, local)
    obj = _object(remote)
    recorded = _record(app_sessionmaker, tenant, source, domains)
    obj.unlink()
    obj.mkdir()  # a directory where the object was: not an observation of the copy
    with pytest.raises(InvError, match="directory"):
        _reverify(app_sessionmaker, tenant, recorded.backup_id, domains)
    with pytest.raises(InvError, match="not an off-site record"):
        _reverify(app_sessionmaker, tenant, source, domains)
    assert _row(app_sessionmaker, tenant, recorded.backup_id).verified is True
    assert _audit_count(owner_engine, tenant, off_site_backup.AUDIT_REVERIFY_FAILED) == 0


# --------------------------------------------------------------------------- CLI


def _args(tenant, domains_file, **kw):
    base = dict(dsn_env="INV_OFFSITE_TEST_DSN_UNSET", tenant=str(tenant),
                failure_domains=domains_file, actor="usr_operator", json=True)
    base.update(kw)
    return argparse.Namespace(**base)


def test_cli_exit_codes_and_a_failed_verify_is_committed(app_engine, app_sessionmaker, pilot,
                                                        roots, tmp_path):
    tenant = pilot["tenant_a"]
    local, remote = roots
    domains_file = tmp_path / "domains.json"
    domains_file.write_text(json.dumps(_domain_document(local, remote)), encoding="utf-8")
    source = _verified_source(app_sessionmaker, tenant, local)
    obj = _object(remote, payload=PAYLOAD[:-3])
    record = dict(command="record", source_backup_id=source, location_ref=TARGET_REF,
                  retention_days=35)

    def run(**kw):
        return cli.run(_args(tenant, domains_file, **kw), engine=app_engine)

    code, body = run(**record)
    assert (code, body["status"]) == (cli.EXIT_REFUSED, "refused")

    obj.write_bytes(PAYLOAD)
    code, body = run(**record)
    assert (code, body["status"], body["targetDomainId"]) == (cli.EXIT_OK, "recorded", "dr-site")
    code, again = run(**record)
    assert (code, again["status"], again["backupId"]) == (cli.EXIT_OK, "replayed", body["backupId"])
    code, verified = run(command="verify", backup_id=body["backupId"])
    assert (code, verified["status"]) == (cli.EXIT_OK, "verified")

    obj.write_bytes(PAYLOAD[:-1] + b"Z")
    code, failed = run(command="verify", backup_id=body["backupId"])
    assert (code, failed["status"]) == (cli.EXIT_REFUSED, "failed")
    assert _off_site_rows(app_sessionmaker, tenant)[0][2] is False
    assert OFF_SITE_BLOCKER in _blockers(app_sessionmaker, tenant)

    code, missing = cli.run(_args(tenant, domains_file, **record))  # no DSN
    assert (code, missing["status"]) == (cli.EXIT_UNAVAILABLE, "unavailable")
    code, _ = cli.run(_args("not-a-uuid", domains_file, **record), engine=app_engine)
    assert code == cli.EXIT_UNAVAILABLE
    bad_map = tmp_path / "bad.json"
    bad_map.write_text("{}", encoding="utf-8")
    code, bad = cli.run(_args(tenant, bad_map, **record), engine=app_engine)
    assert (code, bad["status"]) == (cli.EXIT_UNAVAILABLE, "unavailable")
    assert len(_off_site_rows(app_sessionmaker, tenant)) == 1


# ------------------------------------------------- isolation contract (READ COMMITTED)

LEVELS = ("READ COMMITTED", "REPEATABLE READ", "SERIALIZABLE")


def _session_default_engine(app_engine, level):
    """An app-role engine whose *session default* is ``level`` (server settings untouched)."""
    from sqlalchemy import create_engine, event

    engine = create_engine(app_engine.url, future=True)

    @event.listens_for(engine, "connect")
    def _default(dbapi_connection, _record):
        with dbapi_connection.cursor() as cursor:
            cursor.execute(f"SET SESSION CHARACTERISTICS AS TRANSACTION ISOLATION LEVEL {level}")
        dbapi_connection.commit()

    return engine


def _run_operation(factory, tenant, operation, ids, domains, explicit_level=None):
    """Run one entry point; return (result, isolation seen afterwards in the same transaction)."""
    with factory() as s, s.begin():
        if explicit_level is not None:
            s.execute(text(f"SET TRANSACTION ISOLATION LEVEL {explicit_level}"))
        with tenant_scope(s, tenant):
            try:
                if operation == "record":
                    result = off_site_backup.record_off_site_copy(
                        s, tenant_id=tenant, source_backup_id=ids["source"],
                        location_ref=ids["new_ref"], domains=domains, actor_id="usr_operator",
                        now=_now(), os_type=OS_TYPE,
                    )
                elif operation == "verify":
                    result = off_site_backup.reverify_off_site_copy(
                        s, tenant_id=tenant, backup_id=ids["existing"], domains=domains,
                        actor_id="usr_operator", now=_now(), os_type=OS_TYPE,
                    )
                else:
                    result = off_site_backup.withdraw_unmapped_off_site_copies(
                        s, tenant_id=tenant, domains=ids["narrowed"], actor_id="usr_operator",
                        now=_now(),
                    )
            except off_site_backup.UnsupportedIsolation as refusal:
                result = refusal
            seen = s.execute(text("SHOW transaction_isolation")).scalar_one()
        return result, seen


def _isolation_fixture(app_sessionmaker, tenant, local, remote, domains):
    source = _verified_source(app_sessionmaker, tenant, local)
    existing_ref, new_ref = "nas://dr-site/old/base.dump", "nas://dr-site/new/base.dump"
    _object(remote, existing_ref)
    _object(remote, new_ref)
    existing = _record(app_sessionmaker, tenant, source, domains, location=existing_ref)
    document = _domain_document(local, remote)
    document["domains"][1]["mounts"][0]["locationPrefix"] = "nas://dr-site/new/"
    narrowed = off_site_backup.FailureDomains.from_document(document)  # withdraws "old"
    return {"source": source, "existing": existing.backup_id, "new_ref": new_ref,
            "existing_ref": existing_ref, "narrowed": narrowed}


def _snapshot(app_sessionmaker, owner_engine, tenant):
    with owner_engine.begin() as c:
        audits = c.execute(text("SELECT count(*) FROM audit_events WHERE tenant_id=:t"),
                           {"t": tenant}).scalar_one()
    return _off_site_rows(app_sessionmaker, tenant), audits, _blockers(app_sessionmaker, tenant)


@pytest.mark.parametrize("operation", ["record", "verify", "reconcile"])
@pytest.mark.parametrize("level", LEVELS)
@pytest.mark.parametrize("mode", ["session-default", "explicit"])
def test_only_read_committed_runs_and_other_levels_are_refused_before_any_write(
    app_engine, app_sessionmaker, owner_engine, pilot, roots, domains, operation, level, mode
):
    from sqlalchemy.orm import sessionmaker

    tenant = pilot["tenant_a"]
    local, remote = roots
    ids = _isolation_fixture(app_sessionmaker, tenant, local, remote, domains)
    before = _snapshot(app_sessionmaker, owner_engine, tenant)
    if mode == "session-default":
        engine = _session_default_engine(app_engine, level)
        factory, explicit = sessionmaker(bind=engine, future=True, expire_on_commit=False), None
    else:
        engine, factory, explicit = None, app_sessionmaker, level
    try:
        result, seen = _run_operation(factory, tenant, operation, ids, domains, explicit)
    finally:
        if engine is not None:
            engine.dispose()

    assert seen == level.lower()  # the caller's transaction level is never changed
    after = _snapshot(app_sessionmaker, owner_engine, tenant)
    if level != "READ COMMITTED":
        assert isinstance(result, off_site_backup.UnsupportedIsolation)
        assert level in result.message and "Nothing was locked or written" in result.message
        assert after == before  # rows, audit and readiness untouched
        return
    if operation == "record":
        assert result.replayed is False and result.backup_id == _expected_id(
            tenant, ids["source"], remote, ids["new_ref"]
        )
    elif operation == "verify":
        assert result.passed is True
    else:
        assert result == [ids["existing"]]
        assert _current(app_sessionmaker, tenant, ids["existing_ref"]) == []
    assert after != before


@pytest.mark.parametrize("level", LEVELS)
@pytest.mark.parametrize("mode", ["session-default", "explicit"])
def test_cli_exit_codes_follow_the_isolation_contract(
    app_engine, app_sessionmaker, owner_engine, pilot, roots, domains, tmp_path, level, mode
):
    tenant = pilot["tenant_a"]
    local, remote = roots
    ids = _isolation_fixture(app_sessionmaker, tenant, local, remote, domains)
    narrowed_file = tmp_path / "narrowed.json"
    document = _domain_document(local, remote)
    document["domains"][1]["mounts"][0]["locationPrefix"] = "nas://dr-site/new/"
    narrowed_file.write_text(json.dumps(document), encoding="utf-8")
    before = _snapshot(app_sessionmaker, owner_engine, tenant)
    if mode == "session-default":
        engine = _session_default_engine(app_engine, level)
    else:
        engine = app_engine.execution_options(isolation_level=level)
    try:
        code, body = cli.run(argparse.Namespace(
            dsn_env="INV_OFFSITE_TEST_DSN_UNSET", tenant=str(tenant),
            failure_domains=narrowed_file, actor="usr_operator", json=True, command="reconcile",
        ), engine=engine)
    finally:
        if mode == "session-default":
            engine.dispose()

    if level == "READ COMMITTED":
        assert (code, body) == (cli.EXIT_OK, {"status": "reconciled", "withdrawn": [ids["existing"]]})
        assert OFF_SITE_BLOCKER in _blockers(app_sessionmaker, tenant)
    else:
        assert (code, body["status"]) == (cli.EXIT_UNAVAILABLE, "unsupported-isolation")
        assert level in body["reason"]
        assert _snapshot(app_sessionmaker, owner_engine, tenant) == before
        assert OFF_SITE_BLOCKER not in _blockers(app_sessionmaker, tenant)


def test_a_repeatable_read_reconcile_during_a_write_is_refused_not_silently_short(
    app_engine, app_sessionmaker, owner_engine, pilot, roots, domains, monkeypatch, tmp_path
):
    """The r7 probe: under REPEATABLE READ reconcile used to wait, then enumerate a stale snapshot."""
    tenant = pilot["tenant_a"]
    local, remote = roots
    source, a, a_ref, b_ref, new_map = _two_location_tenant(
        app_sessionmaker, tenant, local, remote, domains
    )
    map_file = tmp_path / "new.json"
    document = _domain_document(local, remote)
    document["domains"][1]["mounts"][0]["locationPrefix"] = "nas://other-site/"
    map_file.write_text(json.dumps(document), encoding="utf-8")
    inside, release = threading.Event(), threading.Event()
    real_read = off_site_backup._read_object  # noqa: SLF001

    def paused_read(target, **kw):
        if threading.current_thread().name == "writer":
            inside.set()
            assert release.wait(timeout=30)
        return real_read(target, **kw)

    monkeypatch.setattr(off_site_backup, "_read_object", paused_read)
    writer = threading.Thread(
        name="writer",
        target=lambda: _record(app_sessionmaker, tenant, source, domains, location=b_ref),
    )
    writer.start()
    try:
        assert inside.wait(timeout=30)
        rr = app_engine.execution_options(isolation_level="REPEATABLE READ")
        args = argparse.Namespace(dsn_env="INV_OFFSITE_TEST_DSN_UNSET", tenant=str(tenant),
                                  failure_domains=map_file, actor="usr_operator", json=True,
                                  command="reconcile")
        code, body = cli.run(args, engine=rr)  # refused at once: it does not wait or enumerate
        assert (code, body["status"]) == (cli.EXIT_UNAVAILABLE, "unsupported-isolation")
    finally:
        release.set()
        writer.join(timeout=60)

    code, body = cli.run(args, engine=app_engine)  # READ COMMITTED
    b = off_site_backup.copy_backup_id(tenant, source, b_ref, target=domains.resolve(b_ref))
    assert code == cli.EXIT_OK and sorted(body["withdrawn"]) == sorted([a.backup_id, b])
    assert OFF_SITE_BLOCKER in _blockers(app_sessionmaker, tenant)
