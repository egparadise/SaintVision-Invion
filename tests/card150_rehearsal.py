"""Run explicitly on disposable GitHub Linux with a loopback-only PostgreSQL."""
import os
import sys
from pathlib import Path
from uuid import uuid4

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
import lan_pilot
from inv.observer_release import DuplicateObserver, singleton


def test_continuous_cli_excludes_second_observer_and_releases(monkeypatch, capsys, tmp_path):
    dsn = os.environ["CARD150_DISPOSABLE_DSN"]
    tenant = str(uuid4())
    monkeypatch.setattr(sys, "argv", ["lan_pilot.py", "--state", str(tmp_path), "observe"])
    monkeypatch.setattr(lan_pilot, "load", lambda _: {"tenantId": tenant, "runtimeDSN": dsn})
    entered = []

    def check(args, lock):
        assert not args.once and lock.execute("SELECT 1").fetchone() == (1,)
        with pytest.raises(DuplicateObserver):
            singleton(dsn, tenant)
        entered.append(True)

    monkeypatch.setattr(lan_pilot, "observe", check)
    with singleton(dsn, tenant):
        with pytest.raises(SystemExit) as failure:
            lan_pilot.main()
        assert failure.value.code == 1 and not entered
        error = capsys.readouterr().err
        assert "DuplicateObserver" in error and dsn not in error and tenant not in error
    lan_pilot.main()
    assert entered == [True]
    with singleton(dsn, tenant) as new_owner:
        assert new_owner.execute("SELECT 1").fetchone() == (1,)
