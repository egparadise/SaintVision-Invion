"""Acceptance tests for evidence that can be measured without stopping any host process."""
from copy import deepcopy
from pathlib import Path
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
import node_writer_window as window


class Result:
    def __init__(self, rows):
        self.rows = rows

    def fetchone(self):
        return self.rows[0]

    def fetchall(self):
        return self.rows


class Database:
    def __init__(self):
        self.monitor = ("fixture_monitor", False, True)
        self.known = [("fixture_writer",)]
        self.connected = False
        self.prepared = False

    def execute(self, query, params=None):
        if "pg_is_in_recovery" in query:
            assert "pg_has_role(current_user,'pg_read_all_stats','USAGE')" in query
            return Result([self.monitor])
        if "pg_roles" in query:
            return Result(self.known)
        if "pg_stat_clear_snapshot" in query:
            return Result([()])
        if "pg_catalog.pg_prepared_xacts" in query:
            assert "WHERE database=current_database()" in query
            return Result([(not self.prepared,)])
        assert "pg_stat_activity" in query
        assert params == (["fixture_writer"],)
        return Result([(self.connected,)])


@pytest.fixture
def stopped(monkeypatch):
    row = ["a"*64, "exited", 0, False, False, "2026-01-01T01:00:00Z",
           "2026-01-01T01:02:00Z", 0, "unless-stopped"]
    spec = {"writers": {"fixture-api": deepcopy(row)}, "logins": ["fixture_writer"]}
    monkeypatch.setattr(window, "inspect_stopped", lambda name: row)
    return Database(), spec, row


def test_confirmed_stopped(stopped):
    db, spec, _ = stopped
    window.check_window(db, spec)


@pytest.mark.parametrize("index,value", [(0, "b"*64), (1,"running"), (2, 27), (3,True),
    (4,True), (5,"2026-01-01T01:03:00Z"), (6,"2026-01-01T01:04:00Z"), (7,1)])
def test_writer_replacement_or_restart_stops_next_step(stopped, index, value):
    db, spec, row = stopped
    row[index] = value
    with pytest.raises(ValueError, match="restarted or was replaced"):
        window.check_window(db, spec)


def test_db_writer_or_pool_blocks_even_with_exited_container(stopped):
    db, spec, _ = stopped
    db.connected = True
    with pytest.raises(ValueError, match="session exists"):
        window.check_window(db, spec)


@pytest.mark.parametrize("identity", [("fixture_writer",False,True),
    ("fixture_monitor",True,True), ("fixture_monitor",False,False)])
def test_no_independent_primary_visibility(stopped, identity):
    db, spec, _ = stopped
    db.monitor = identity
    with pytest.raises(ValueError, match="independent primary"):
        window.check_window(db, spec)


def test_unknown_writer_login_denied(stopped):
    db, spec, _ = stopped
    db.known = []
    with pytest.raises(ValueError, match="login inventory"):
        window.check_window(db, spec)

def test_prepared_after_capture_survives_client_disconnect(stopped):
    db, spec, _ = stopped
    window.check_window(db, spec)
    db.prepared = True
    with pytest.raises(ValueError, match="unsettled transaction"):
        window.check_window(db, spec)
