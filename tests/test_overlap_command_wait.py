"""Recovery command interleavings without a network or a production database."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from datetime import datetime, timezone
import json
from pathlib import Path
import sys
from threading import Event, Lock
from types import SimpleNamespace

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "tools"), str(ROOT / "deploy/lan")]
import node_overlap_command as cp


@pytest.fixture
def run(monkeypatch, tmp_path):
    """Only the transaction and external services are stand-ins; run cp_command."""
    rotation, fleet, exclusive = Lock(), Lock(), Lock()
    now = datetime.now(timezone.utc)
    grant = dict(nodeId="target", originalCommitSha256="original", withdrawalTip=None,
                 attemptId="attempt", expiresAt="2099-01-01T00:00:00+00:00")
    inputs = {"overlap-cp.json": json.dumps(dict(state=str(tmp_path), recoveryDSN="test")).encode(),
              "approval": b"approved", "signature": b"signed"}
    args = SimpleNamespace(command="apply", node="target", grant="approval", signature="signature")
    state = SimpleNamespace(args=args, calls=[], commits=[], changes={}, pending=None, action=lambda _: None,
                            rotation=rotation, fleet=fleet, inputs=inputs)

    @contextmanager
    def lease(path):
        if not exclusive.acquire(False):
            raise BlockingIOError()
        try:
            yield lambda: rotation
        finally:
            exclusive.release()

    class Connection:
        def execute(self, *args):
            assert rotation.locked()
            return SimpleNamespace(fetchone=lambda: (True,))

        def rollback(self):
            state.pending = None
            if fleet.locked():
                fleet.release()

        def commit(self):
            if state.pending:
                state.commits.append(state.pending)
            self.rollback()

    @contextmanager
    def connect(dsn):
        conn = Connection()
        try:
            yield conn
        finally:
            conn.rollback()

    def measure(conn, cfg, node, *, settling):
        assert rotation.locked()
        if not fleet.locked():
            assert fleet.acquire(False)
        return ("original", state.changes.get("tip"), b"manifest",
                dict(tenantId="tenant", recoveryEpoch="epoch"), {"node-cert.pem": b"cert"},
                b"commit", b"control", {"target": 1, "other": state.changes.get("version", 2)},
                (dict(state.changes), state.changes.get("ancestors", ())))

    def network(action):
        assert not rotation.locked() and not fleet.locked() and state.pending is None
        state.calls.append(action)
        state.action(action)
        if action == "observe":
            return {"journal": {}, "floor": {}}
        if action == "fence":
            return dict(attemptId="attempt", grantSha256=cp.digest(b"approved"))
        return dict(attemptId="attempt", archiveSHA256="a"*64)

    def record(conn, grant, raw, sig, m, files, inspect):
        result = inspect("nonce")
        assert rotation.locked() and fleet.locked()
        state.pending = "archive"
        return result

    def admission(*a, **kw):
        assert rotation.locked() and fleet.locked()
        state.pending = "attempt"

    monkeypatch.setattr(cp, "read", lambda path: inputs.get(Path(path).name, b"pilot"))
    monkeypatch.setattr(cp, "REVIEWED_PILOT", cp.digest(b"pilot"))
    monkeypatch.setattr(cp, "secure", lambda path: path)
    monkeypatch.setattr(cp, "cp_lock", lease)
    monkeypatch.setattr(cp.psycopg, "connect", connect)
    monkeypatch.setattr(cp, "measure", measure)
    monkeypatch.setattr(cp, "database_time", lambda _: now)
    monkeypatch.setattr(cp, "authorized", lambda *a: (grant, set()))
    monkeypatch.setattr(cp, "verify_host", lambda *a, **kw: None)
    monkeypatch.setattr(cp, "admit", admission)
    monkeypatch.setattr(cp, "host_state_sha256", lambda *a: "host")
    monkeypatch.setattr(cp, "resume_live", lambda *a: None)
    monkeypatch.setattr(cp, "idle_proof", lambda *a: {})
    monkeypatch.setattr(cp, "floor_at_node", lambda *a: network("observe"))
    monkeypatch.setattr(cp, "remote", lambda cfg, node, req: network(req["action"]))
    monkeypatch.setattr(cp, "record_settlement", record)
    state.invoke = lambda: cp.cp_command(args)
    return state


def test_revocation_while_waiting_and_no_duplicate(run):
    entered, release = Event(), Event()

    def pause(action):
        if action == "apply":
            entered.set()
            assert release.wait(5)

    run.action = pause
    with ThreadPoolExecutor(1) as pool:
        task = pool.submit(run.invoke)
        try:
            assert entered.wait(5)
            with pytest.raises(BlockingIOError):
                run.invoke()
            assert run.rotation.acquire(False)
            assert run.fleet.acquire(False)
            run.changes["revoked"] = True
            run.fleet.release()
            run.rotation.release()
        finally:
            release.set()
        with pytest.raises(ValueError, match="scope changed"):
            task.result(5)
    assert run.calls.count("apply") == 1 and run.commits == ["attempt"]


@pytest.mark.parametrize("field", ["tip", "roster", "version", "journal", "gate"])
@pytest.mark.parametrize("when", ["observe", "fence", "settle"])
def test_drift_refuses_stale_response(run, field, when):
    def change(action):
        if action == when:
            run.changes[field] = 3

    run.action = change
    with pytest.raises(ValueError, match="scope changed"):
        run.invoke()
    assert run.calls[-1] == when
    assert run.commits == (["attempt"] if when == "settle" else [])


@pytest.mark.parametrize("when", ["fence", "apply", "settle"])
def test_lost_response_releases_locks_and_can_continue(run, when):
    def disconnect(action):
        if action == when:
            raise TimeoutError()

    run.action = disconnect
    with pytest.raises(TimeoutError):
        run.invoke()
    assert not run.rotation.locked() and not run.fleet.locked()
    assert run.commits == ([] if when == "fence" else ["attempt"])
    run.action = lambda _: None
    run.args.command = {"fence": "apply", "apply": "resume", "settle": "settle"}[when]
    run.invoke()
    assert run.commits == ["attempt", "archive"]


def test_changed_approval_rejected_before_fence_commit(run):
    def replace(action):
        if action == "fence":
            run.inputs["approval"] = b"different"

    run.action = replace
    with pytest.raises(ValueError, match="inputs changed"):
        run.invoke()
    assert not run.commits

def test_command_lease_survives_rotation_unlock(tmp_path, monkeypatch):
    # Real files and nonblocking OS locks. The test is not installed as root.
    import os
    import stat

    if os.name == "nt":
        import msvcrt

        def lock(fd, flags):
            msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)

        monkeypatch.setitem(sys.modules, "fcntl", SimpleNamespace(flock=lock, LOCK_EX=1, LOCK_NB=2))

    def info(fd):
        actual = os.fstat(fd)
        return SimpleNamespace(st_uid=0, st_mode=stat.S_IFREG | 0o600,
                               st_dev=actual.st_dev, st_ino=actual.st_ino, st_nlink=actual.st_nlink)

    monkeypatch.setattr(cp, "os", SimpleNamespace(
        open=os.open, close=os.close, fstat=info, link=os.link, path=os.path,
        O_CREAT=os.O_CREAT, O_RDWR=os.O_RDWR, O_CLOEXEC=getattr(os,"O_CLOEXEC",0),
        O_NOFOLLOW=getattr(os,"O_NOFOLLOW",0)))
    path = tmp_path / "leaf-rotation.lock"
    with cp.cp_lock(tmp_path) as rotation:
        with rotation():
            assert path.exists()
        assert not path.exists()
        with pytest.raises(OSError), cp.cp_lock(tmp_path):
            pytest.fail("concurrent recovery entered")
        with path.open("xb"):
            with pytest.raises(ValueError, match="another CP writer"), rotation():
                pytest.fail("overwrote revocation lock")
        assert path.exists()
        path.unlink()
        with rotation():
            assert path.exists()
    assert not path.exists()
    with cp.cp_lock(tmp_path) as fresh, fresh():
        assert path.exists()


def test_settlement_relocks_and_refuses_changed_attempt():
    rows = iter([(b"grant", b"sig", None), None])

    def query(statement, params):
        assert "FOR UPDATE NOWAIT" in statement
        return SimpleNamespace(fetchone=lambda: next(rows))

    with pytest.raises(ValueError, match="settlement attempt changed"):
        cp.record_settlement(SimpleNamespace(execute=query), {"attemptId": "one"},
                             b"grant", b"sig", {}, {}, lambda nonce: {})

@pytest.mark.parametrize("command", ["settle", "resume"])
def test_surviving_attempt_after_verified_departure(run, command):
    def revoke(action):
        if action == "apply":
            run.changes.update(tip="d"*64)

    run.action = revoke
    with pytest.raises(ValueError, match="scope changed"):
        run.invoke()
    run.action = lambda _: None
    run.args.command = command
    with pytest.raises(ValueError, match="lineage differs"):
        run.invoke()
    run.changes["ancestors"] = (None,)
    run.args.command = "apply"
    with pytest.raises(ValueError, match="lineage differs"):
        run.invoke()
    run.args.command = command
    run.invoke()
    assert run.commits == ["attempt", "archive"]


def test_removed_attempts_bind_each_unfinished_recovery():
    from node_renewal_survivors import removed_attempts

    class Proof:
        def execute(self, sql, args):
            if "node_renewal_scopes" in sql:
                return SimpleNamespace(fetchall=lambda: [("scope", "install", "sent")])
            assert "overlap_attempts" in sql and "archive_sha IS NULL" in sql
            assert "superseded_by IS NULL" in sql and "overlap_withdrawal_closures" in sql
            assert args == ("tenant", "epoch", "node", "origin")
            return SimpleNamespace(fetchall=lambda: [("attempt", "a"*64)])

    assert removed_attempts(Proof(), "tenant", "epoch", "node", "batch", "origin") == [
        ("scope", "install", "sent"), ("attempt", "overlap", "a"*64)]
