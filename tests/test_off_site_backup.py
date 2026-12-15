"""G-21: an off-site backup is recorded only from the copy's own bytes.

Real PostgreSQL through the application role (RLS and grants apply), real files
through a pinned ReadRoot. Every refusal is checked after commit/rollback: the
catalogue must hold no off-site row and no audit event for it.
"""

from __future__ import annotations

import argparse
import concurrent.futures
import datetime as dt
import hashlib
import sys
import threading
from pathlib import Path

import pytest
from sqlalchemy import func, select, text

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


def _verified_source(factory, tenant, local, payload=PAYLOAD, *, retention_days=35):
    path = local / "base.dump"
    path.write_bytes(payload)
    with factory() as s, s.begin(), tenant_scope(s, tenant):
        row = service.record_backup(
            s,
            tenant_id=tenant,
            kind="logical",
            location_ref="host://cp-01/backups/base.dump",
            now=_now(),
            byte_size=len(payload),
            retention_days=retention_days,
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


def _record(factory, tenant, source, copy, root, *, location="nas://dr-site/inv/base.dump",
            domain="second building, separate power and network", **extra):
    with factory() as s, s.begin(), tenant_scope(s, tenant):
        return off_site_backup.record_off_site_copy(
            s,
            tenant_id=tenant,
            source_backup_id=source,
            copy_path=copy,
            allowed_root=ReadRoot(root),
            location_ref=location,
            failure_domain=domain,
            actor_id="usr_operator",
            now=_now(),
            os_type=OS_TYPE,
            **extra,
        )


def _off_site_rows(factory, tenant):
    with factory() as s, s.begin(), tenant_scope(s, tenant):
        return [
            (r.backup_id, r.location_ref, r.verified, r.checksum_sha256, r.byte_size)
            for r in s.scalars(
                select(BackupRecord)
                .where(BackupRecord.tenant_id == tenant, BackupRecord.off_site.is_(True))
                .order_by(BackupRecord.started_at)
            )
        ]


def _audit_count(owner_engine, tenant):
    with owner_engine.begin() as c:
        return c.execute(
            text("SELECT count(*) FROM audit_events WHERE tenant_id=:t AND action=:a"),
            {"t": tenant, "a": off_site_backup.AUDIT_ACTION},
        ).scalar_one()


def _blockers(factory, tenant):
    with factory() as s, s.begin(), tenant_scope(s, tenant):
        return service.pilot_readiness(s, tenant_id=tenant, now=_now())["blockers"]


def _refused(factory, tenant, source, copy, root, match, **extra):
    with pytest.raises(InvError, match=match):
        _record(factory, tenant, source, copy, root, **extra)


# --------------------------------------------------------------------------- success


def test_matching_bytes_record_one_verified_off_site_row_and_clear_the_ac12_blocker(
    app_sessionmaker, owner_engine, pilot, roots
):
    tenant = pilot["tenant_a"]
    local, remote = roots
    source = _verified_source(app_sessionmaker, tenant, local)
    assert OFF_SITE_BLOCKER in _blockers(app_sessionmaker, tenant)
    copy = remote / "base.dump"
    copy.write_bytes(PAYLOAD)

    result = _record(app_sessionmaker, tenant, source, copy, remote)

    digest = hashlib.sha256(PAYLOAD).hexdigest()
    assert result.replayed is False
    assert result.observation.sha256 == digest
    assert _off_site_rows(app_sessionmaker, tenant) == [
        (result.backup_id, "nas://dr-site/inv/base.dump", True, digest, len(PAYLOAD))
    ]
    assert OFF_SITE_BLOCKER not in _blockers(app_sessionmaker, tenant)
    with owner_engine.begin() as c:
        detail = c.execute(
            text("SELECT detail FROM audit_events WHERE tenant_id=:t AND action=:a AND target_id=:b"),
            {"t": tenant, "a": off_site_backup.AUDIT_ACTION, "b": result.backup_id},
        ).scalar_one()
    assert detail["sourceBackupId"] == source
    assert detail["observedSha256"] == digest
    assert detail["observedBytes"] == len(PAYLOAD)
    assert detail["failureDomainDeclaration"] == "second building, separate power and network"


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
    app_sessionmaker, owner_engine, pilot, roots, copy_bytes, match
):
    tenant = pilot["tenant_a"]
    local, remote = roots
    source = _verified_source(app_sessionmaker, tenant, local)
    copy = remote / "base.dump"
    copy.write_bytes(copy_bytes)
    _refused(app_sessionmaker, tenant, source, copy, remote, match)
    assert _off_site_rows(app_sessionmaker, tenant) == []
    assert _audit_count(owner_engine, tenant) == 0
    assert OFF_SITE_BLOCKER in _blockers(app_sessionmaker, tenant)


# ------------------------------------------------- evidence absent: declaration alone


def test_unverified_source_is_refused_even_when_the_copy_is_byte_identical(
    app_sessionmaker, owner_engine, pilot, roots
):
    tenant = pilot["tenant_a"]
    _, remote = roots
    source = _unverified_source(app_sessionmaker, tenant)
    copy = remote / "base.dump"
    copy.write_bytes(PAYLOAD)
    _refused(app_sessionmaker, tenant, source, copy, remote, "no verified digest")
    assert _off_site_rows(app_sessionmaker, tenant) == []
    assert _audit_count(owner_engine, tenant) == 0


def test_missing_copy_file_is_refused(app_sessionmaker, pilot, roots):
    tenant = pilot["tenant_a"]
    local, remote = roots
    source = _verified_source(app_sessionmaker, tenant, local)
    _refused(app_sessionmaker, tenant, source, remote / "never-copied.dump", remote, "does not exist")
    assert _off_site_rows(app_sessionmaker, tenant) == []


def test_copy_outside_the_authorised_root_is_refused(app_sessionmaker, pilot, roots, tmp_path):
    tenant = pilot["tenant_a"]
    local, remote = roots
    source = _verified_source(app_sessionmaker, tenant, local)
    stray = tmp_path / "stray.dump"
    stray.write_bytes(PAYLOAD)
    _refused(app_sessionmaker, tenant, source, stray, remote, "could not be read")
    assert _off_site_rows(app_sessionmaker, tenant) == []


def test_unknown_and_foreign_tenant_sources_are_refused(app_sessionmaker, pilot, roots):
    tenant_a, tenant_b = pilot["tenant_a"], pilot["tenant_b"]
    local, remote = roots
    source = _verified_source(app_sessionmaker, tenant_a, local)
    copy = remote / "base.dump"
    copy.write_bytes(PAYLOAD)
    _refused(app_sessionmaker, tenant_a, "bkp_doesnotexist", copy, remote, "unavailable")
    _refused(app_sessionmaker, tenant_b, source, copy, remote, "unavailable")
    assert _off_site_rows(app_sessionmaker, tenant_a) == []
    assert _off_site_rows(app_sessionmaker, tenant_b) == []


def test_source_outside_retention_is_refused(app_sessionmaker, owner_engine, pilot, roots):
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
    _refused(app_sessionmaker, tenant, source, copy, remote, "retention")
    assert _off_site_rows(app_sessionmaker, tenant) == []


@pytest.mark.parametrize(
    ("extra", "match"),
    [
        ({"domain": "   "}, "failure_domain is required"),
        ({"location": "host://cp-01/backups/base.dump"}, "somewhere other than its source"),
        ({"location": "s3://bucket/base.dump?X-Amz-Signature=abc"}, "query or fragment"),
        ({"location": "sftp://user:secret@dr-site/base.dump"}, "credentials"),
        ({"location": ""}, "location_ref is required"),
        ({"retention_days": 0}, "retention_days"),
    ],
)
def test_declaration_fields_are_validated_and_never_enough(
    app_sessionmaker, owner_engine, pilot, roots, extra, match
):
    tenant = pilot["tenant_a"]
    local, remote = roots
    source = _verified_source(app_sessionmaker, tenant, local)
    copy = remote / "base.dump"
    copy.write_bytes(PAYLOAD)
    _refused(app_sessionmaker, tenant, source, copy, remote, match, **extra)
    assert _off_site_rows(app_sessionmaker, tenant) == []
    assert _audit_count(owner_engine, tenant) == 0


# ------------------------------------------------------------------------ retries


def test_retry_after_a_failed_transfer_records_once_then_replays(
    app_sessionmaker, owner_engine, pilot, roots
):
    tenant = pilot["tenant_a"]
    local, remote = roots
    source = _verified_source(app_sessionmaker, tenant, local)
    copy = remote / "base.dump"

    copy.write_bytes(PAYLOAD[:100])  # interrupted transfer
    _refused(app_sessionmaker, tenant, source, copy, remote, "different size")
    assert _off_site_rows(app_sessionmaker, tenant) == []

    copy.write_bytes(PAYLOAD)  # operator re-copies
    first = _record(app_sessionmaker, tenant, source, copy, remote)
    second = _record(app_sessionmaker, tenant, source, copy, remote)  # lost response, retried

    assert first.replayed is False and second.replayed is True
    assert second.backup_id == first.backup_id
    assert len(_off_site_rows(app_sessionmaker, tenant)) == 1
    assert _audit_count(owner_engine, tenant) == 1


def test_a_replay_still_reads_the_bytes_and_refuses_a_copy_that_changed(
    app_sessionmaker, owner_engine, pilot, roots
):
    tenant = pilot["tenant_a"]
    local, remote = roots
    source = _verified_source(app_sessionmaker, tenant, local)
    copy = remote / "base.dump"
    copy.write_bytes(PAYLOAD)
    first = _record(app_sessionmaker, tenant, source, copy, remote)
    before = _off_site_rows(app_sessionmaker, tenant)

    copy.write_bytes(PAYLOAD[:-1] + b"Z")
    _refused(app_sessionmaker, tenant, source, copy, remote, "does not hash")
    assert _off_site_rows(app_sessionmaker, tenant) == before
    assert before[0][0] == first.backup_id
    assert _audit_count(owner_engine, tenant) == 1


def test_a_location_that_already_holds_other_bytes_is_not_overwritten(
    app_sessionmaker, pilot, roots, tmp_path
):
    tenant = pilot["tenant_a"]
    local, remote = roots
    first_source = _verified_source(app_sessionmaker, tenant, local)
    copy = remote / "base.dump"
    copy.write_bytes(PAYLOAD)
    recorded = _record(app_sessionmaker, tenant, first_source, copy, remote)

    other_local = tmp_path / "local2"
    other_local.mkdir()
    other_payload = b"a different backup" * 10
    second_source = _verified_source(app_sessionmaker, tenant, other_local, other_payload)
    copy.write_bytes(other_payload)
    _refused(app_sessionmaker, tenant, second_source, copy, remote, "already records different bytes")
    rows = _off_site_rows(app_sessionmaker, tenant)
    assert [r[0] for r in rows] == [recorded.backup_id]
    assert rows[0][3] == hashlib.sha256(PAYLOAD).hexdigest()


def test_concurrent_recorders_of_one_copy_write_one_row(app_sessionmaker, owner_engine, pilot, roots):
    tenant = pilot["tenant_a"]
    local, remote = roots
    source = _verified_source(app_sessionmaker, tenant, local)
    copy = remote / "base.dump"
    copy.write_bytes(PAYLOAD)
    barrier = threading.Barrier(2)

    def attempt():
        barrier.wait(timeout=10)
        return _record(app_sessionmaker, tenant, source, copy, remote)

    with concurrent.futures.ThreadPoolExecutor(max_workers=2) as pool:
        results = [f.result(timeout=60) for f in [pool.submit(attempt), pool.submit(attempt)]]

    assert sorted(r.replayed for r in results) == [False, True]
    assert len({r.backup_id for r in results}) == 1
    assert len(_off_site_rows(app_sessionmaker, tenant)) == 1
    assert _audit_count(owner_engine, tenant) == 1


# ---------------------------------------------------------------------- re-verify


def test_reverify_reads_the_copy_and_refuses_local_rows_and_changed_copies(
    app_sessionmaker, pilot, roots
):
    tenant = pilot["tenant_a"]
    local, remote = roots
    source = _verified_source(app_sessionmaker, tenant, local)
    copy = remote / "base.dump"
    copy.write_bytes(PAYLOAD)
    recorded = _record(app_sessionmaker, tenant, source, copy, remote)

    def reverify(backup_id, path, root):
        with app_sessionmaker() as s, s.begin(), tenant_scope(s, tenant):
            return off_site_backup.reverify_off_site_copy(
                s, tenant_id=tenant, backup_id=backup_id, copy_path=path,
                allowed_root=ReadRoot(root), now=_now(), os_type=OS_TYPE,
            )

    assert reverify(recorded.backup_id, copy, remote).sha256 == hashlib.sha256(PAYLOAD).hexdigest()
    with pytest.raises(InvError, match="not an off-site record"):
        reverify(source, local / "base.dump", local)
    copy.write_bytes(PAYLOAD[:-1] + b"Q")
    with pytest.raises(InvError, match="no longer hashes"):
        reverify(recorded.backup_id, copy, remote)
    assert _off_site_rows(app_sessionmaker, tenant)[0][2] is True  # earlier verification kept


# --------------------------------------------------------------------------- CLI


def _args(tenant, root, copy, **kw):
    base = dict(dsn_env="INV_OFFSITE_TEST_DSN_UNSET", tenant=str(tenant), read_root=root,
                copy_path=copy, json=True)
    base.update(kw)
    return argparse.Namespace(**base)


def test_cli_exit_codes_record_replay_refuse_and_unavailable(app_engine, app_sessionmaker, pilot, roots):
    tenant = pilot["tenant_a"]
    local, remote = roots
    source = _verified_source(app_sessionmaker, tenant, local)
    copy = remote / "base.dump"
    copy.write_bytes(PAYLOAD[:-3])
    record = dict(command="record", source_backup_id=source, location_ref="nas://dr/base.dump",
                  failure_domain="other site", actor="usr_operator", retention_days=35)

    code, body = cli.run(_args(tenant, remote, copy, **record), engine=app_engine)
    assert (code, body["status"]) == (cli.EXIT_REFUSED, "refused")

    copy.write_bytes(PAYLOAD)
    code, body = cli.run(_args(tenant, remote, copy, **record), engine=app_engine)
    assert (code, body["status"]) == (cli.EXIT_OK, "recorded")
    code, again = cli.run(_args(tenant, remote, copy, **record), engine=app_engine)
    assert (code, again["status"], again["backupId"]) == (cli.EXIT_OK, "replayed", body["backupId"])

    code, verified = cli.run(
        _args(tenant, remote, copy, command="verify", backup_id=body["backupId"]), engine=app_engine
    )
    assert (code, verified["status"]) == (cli.EXIT_OK, "verified")

    code, missing = cli.run(_args(tenant, remote, copy, **record))  # no DSN in the environment
    assert (code, missing["status"]) == (cli.EXIT_UNAVAILABLE, "unavailable")
    code, bad = cli.run(_args("not-a-uuid", remote, copy, **record), engine=app_engine)
    assert code == cli.EXIT_UNAVAILABLE
    assert len(_off_site_rows(app_sessionmaker, tenant)) == 1
