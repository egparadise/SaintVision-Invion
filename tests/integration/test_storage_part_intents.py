"""Real PG locks and transaction boundaries, deterministic provider delays."""

from concurrent.futures import ThreadPoolExecutor
from hashlib import sha256
from threading import Event
from uuid import uuid4

import psycopg
import pytest
from db_integrity import suspended_triggers

from inv import part_authority, part_publication
from inv.errors import DomainError
from inv.s3_client import HttpResponse
from inv.s3_object_store import S3Objects
from inv.snapshots import SnapshotStore

pytestmark = pytest.mark.postgres


class Bucket:
    def __init__(self):
        self.data = {}
        self.before = lambda: None
        self.mode = "normal"

    def put(self, key, body, digest, *, owner=None):
        self.before()
        assert key not in self.data
        if self.mode == "timeout":
            self.late = key, owner
            raise TimeoutError
        if self.mode in {"partial", "foreign"}:
            body = body[:1]
            digest = sha256(body).hexdigest()
        self.data[key] = HttpResponse(200, {"x-amz-meta-content-sha256": digest,
            "x-amz-meta-part-owner": str(uuid4() if self.mode == "foreign" else owner)}, body)
        return HttpResponse(200, {}, b"")

    def get(self, key):
        return self.data.get(key, HttpResponse(404, {}, b""))

    head = get

    def delete(self, key):
        self.data.pop(key, None)
        return HttpResponse(204, {}, b"")


@pytest.fixture
def upload(env, monkeypatch):
    with psycopg.connect(env.owner) as conn:
        conn.execute("INSERT INTO inv.storage_budgets VALUES(%s,%s,%s)",
                     (env.tenant, env.project, 100000))
    bucket = Bucket()
    store = SnapshotStore(env.db, S3Objects("test", "fixture", bucket))
    monkeypatch.setattr(part_authority, "require_exclusive_writer", lambda _: None)
    args = env.tenant, env.project, str(uuid4())
    store.begin(*args, sha256(b"abc").hexdigest(), 3)
    return store, args, bucket


def test_winner_is_immutable_during_slow_put(env, upload):
    store, args, bucket = upload
    entered, release = Event(), Event()

    def slow():
        bucket.before = lambda: None
        entered.set()
        assert release.wait(10)

    bucket.before = slow
    with ThreadPoolExecutor(1) as pool:
        first = pool.submit(store.put_part, *args, 0, b"abc")
        try:
            assert entered.wait(5)
            assert part_publication.pending(store, env.tenant, retry=True) == {"pending": 1}
            winner = store.put_part(*args, 0, b"abc")
            key = next(iter(bucket.data))
        finally:
            release.set()
        assert first.result() == winner
    assert list(bucket.data) == [key]
    assert store.put_part(*args, 0, b"abc") == winner
    assert store.finalize(*args) == winner
    assert part_publication.pending(store, env.tenant) == {"recheck": 1}
    with env.db.transaction(env.tenant) as conn, pytest.raises(psycopg.errors.CheckViolation):
        with conn.transaction():
            conn.execute("UPDATE inv.storage_part_intents SET phase='failed' WHERE phase='linked'")
    store.collect(*args)
    assert not bucket.data


def test_legacy_part_survives_upgrade(env, upload):
    store, args, bucket = upload
    digest = sha256(b"abc").hexdigest()
    legacy = store._part_locator(*args, 0)
    bucket.put(legacy, b"abc", digest)
    with env.db.transaction(env.tenant) as conn:
        conn.execute("INSERT INTO inv.storage_parts VALUES(%s,%s,%s,0,%s,3)", (*args, digest))
    assert store.put_part(*args, 0, b"abc") == digest
    assert store.finalize(*args) == digest
    assert part_publication.pending(store, env.tenant, retry=True) == {}
    assert bucket.data[legacy].body == b"abc"


def test_interrupted_delete_resumes_without_second_unlink(env, upload, monkeypatch):
    store, args, bucket = upload
    bucket.mode = "partial"
    original = bucket.delete
    def interrupted(key):
        original(key)
        raise ConnectionError
    monkeypatch.setattr(bucket, "delete", interrupted)
    with pytest.raises(DomainError) as exc:
        store.put_part(*args, 0, b"abc")
    assert exc.value.code == "VERIFY-0010"
    assert not bucket.data
    assert part_publication.pending(store, env.tenant) == {"failed": 1}
    assert part_publication.pending(store, env.tenant, retry=True) == {"recheck": 1}


def test_unavailable_authority_preserves_error_and_retry(env, upload, monkeypatch):
    store, args, bucket = upload
    bucket.mode = "partial"
    def unavailable(_):
        raise RuntimeError("audit not ready")
    monkeypatch.setattr(part_authority, "require_exclusive_writer", unavailable)
    with pytest.raises(DomainError) as error:
        store.put_part(*args, 0, b"abc")
    assert error.value.code == "VERIFY-0010"
    assert len(bucket.data) == 1
    assert part_publication.pending(store, env.tenant, retry=True) == {"failed": 1}
    assert part_publication.pending(store, env.other, retry=True) == {}
    with env.db.transaction(env.tenant) as conn:
        assert conn.execute("""SELECT relrowsecurity AND relforcerowsecurity AS forced
                              FROM pg_class WHERE oid='inv.storage_part_intents'::regclass""").fetchone()["forced"]
        assert not conn.execute("""SELECT has_column_privilege(current_user,
            'inv.storage_part_intents','locator','UPDATE') OR has_table_privilege(
            current_user,'inv.storage_part_intents','DELETE') AS unsafe""").fetchone()["unsafe"]
    monkeypatch.setattr(part_authority, "require_exclusive_writer", lambda _: None)
    assert part_publication.pending(store, env.tenant, retry=True) == {"recheck": 1}
    assert not bucket.data


def test_arrival_after_closed_is_reported_and_reconciled(env, upload):
    store, args, bucket = upload
    bucket.mode = "timeout"
    with pytest.raises(DomainError):
        store.put_part(*args, 0, b"abc")
    with psycopg.connect(env.owner) as conn, suspended_triggers(
        conn, "inv.storage_part_intents", "check_part_progress"
    ):
        conn.execute("UPDATE inv.storage_part_intents SET due_at=clock_timestamp()")
    assert part_publication.pending(store, env.tenant, retry=True) == {}
    key, tag = bucket.late
    bucket.mode = "partial"
    bucket.put(key, b"abc", "", owner=tag)
    assert part_publication.pending(store, env.tenant) == {"late": 1}
    assert key in bucket.data
    assert part_publication.pending(store, env.tenant, retry=True) == {"recheck": 1}
    assert not bucket.data


@pytest.mark.parametrize("mode", ["foreign", "partial", "timeout"])
def test_cleanup_rechecks_and_never_deletes_foreign(env, upload, mode):
    store, args, bucket = upload
    bucket.mode = mode
    with pytest.raises(DomainError):
        store.put_part(*args, 0, b"abc")
    if mode == "foreign":
        assert part_publication.pending(store, env.tenant, retry=True) == {"failed": 1}
        assert len(bucket.data) == 1
        return
    assert not bucket.data
    assert part_publication.pending(store, env.tenant) == {"recheck": 1}
    if mode == "timeout":
        key, owner = bucket.late
        bucket.mode = "partial"
        bucket.put(key, b"abc", "", owner=owner)
    with psycopg.connect(env.owner) as conn, suspended_triggers(
        conn, "inv.storage_part_intents", "check_part_progress"
    ):
        conn.execute("UPDATE inv.storage_part_intents SET due_at=clock_timestamp()")
    assert part_publication.pending(store, env.tenant, retry=True) == (
        {"recheck": 1} if mode == "timeout" else {})
    assert not bucket.data
