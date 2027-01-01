"""sv-drain against a real PostgreSQL with the product's own migrations, leases and assignment tool."""
from importlib.machinery import SourceFileLoader
import importlib.util
import json
from pathlib import Path
import re
from threading import Timer

import psycopg
import pytest
from inv.dispatch import DeliveryWorker
from inv.ids import new_id
from inv.leases import Allocation
from node_overlap_recovery import canonical
from test_approvals import approval  # noqa: F401
from test_control_api import api  # noqa: F401

pytestmark = pytest.mark.postgres


@pytest.fixture
def d(api, tmp_path, monkeypatch, capsys):  # noqa: F811
    loader = SourceFileLoader("sv_drain", str(Path(__file__).resolve().parents[3] / "access/sv-drain"))
    spec = importlib.util.spec_from_loader("sv_drain", loader)
    m = importlib.util.module_from_spec(spec)
    loader.exec_module(m)
    e, trust, home, state = api.e, tmp_path / "trust", tmp_path / "home", tmp_path / "state"
    for path in (trust, home, state):
        path.mkdir()
    (state / "admin.dsn").write_text(e.owner)
    (trust / "layout-state").write_text(str(state))
    (home / "slot").write_text("node3")
    (home / "scope.json").write_bytes(canonical({"tenant": e.tenant, "epoch": e.epoch, "nodes": {"node2": e.node}}))
    monkeypatch.setattr(m, "TRUST", trust), monkeypatch.setattr(m, "HOME", home), monkeypatch.setattr(m, "RECORD", tmp_path / "record")
    monkeypatch.setattr(m, "read", lambda p: Path(p).read_bytes()), monkeypatch.setattr(m, "secure", lambda p: p)
    monkeypatch.setattr(m.os, "geteuid", lambda: 0)
    m.api, m.record, m.capsys = api, tmp_path / "record/node2.json", capsys
    m.other = new_id("prj")
    with psycopg.connect(e.owner) as conn:
        conn.execute("INSERT INTO inv.projects VALUES (%s,%s)", (e.tenant, m.other))
        for project in (e.project, m.other):
            conn.execute("INSERT INTO inv.project_nodes(tenant_id,project_id,node_id,enabled) VALUES(%s,%s,%s,true) ON CONFLICT(tenant_id,project_id,node_id) DO UPDATE SET enabled=true", (e.tenant, project, e.node))
    m.answer = lambda text: re.search(r"번호 (\d+)", text)[1]
    monkeypatch.setattr("builtins.input", lambda text="": m.answer(text))
    return m


def assigned(d):
    with psycopg.connect(d.api.e.owner) as conn:
        return {r[0] for r in conn.execute("SELECT project_id FROM inv.project_nodes WHERE node_id=%s AND enabled", (d.api.e.node,))}


def test_out_and_back(d):
    both = {d.api.e.project, d.other}
    d.main("show", "node2")
    assert "배정된 프로젝트 2" in d.capsys.readouterr().out and not d.record.exists()
    good, d.answer = d.answer, lambda text: "0"
    with pytest.raises(SystemExit, match="바꾸지 않았습니다"):
        d.main("out", "node2")
    assert assigned(d) == both and not d.record.exists()
    d.answer = good
    d.main("out", "node2")
    out = d.capsys.readouterr().out
    assert "DRAINED node2" in out and "배정된 프로젝트 0" in out and assigned(d) == set()
    d.main("out", "node2")          # repeated: the record of what to give back stays complete
    assert set(json.loads(d.record.read_text())["projects"]) == both
    d.main("back", "node2")
    assert "RESTORED node2" in d.capsys.readouterr().out and assigned(d) == both and not d.record.exists()
    with pytest.raises(SystemExit, match="뺀 기록이 없습니다"):
        d.main("back", "node2")
    with psycopg.connect(d.api.e.owner) as conn:
        assert conn.execute("SELECT count(*) FROM public.audit_events WHERE tenant_id=%s AND action='project.execution.provision'", (d.api.e.tenant,)).fetchone()[0] == 4


def test_waits_for_work_and_never_stops_it(d, monkeypatch):
    a = d.api
    a.e.leases.reserve(a.e.tenant, a.e.project, a.run["runId"], [Allocation(a.e.resource, 1)], key="held", ttl_seconds=8)
    monkeypatch.setattr(d, "WAIT", 1)
    with pytest.raises(SystemExit, match="작업이 아직 끝나지 않았습니다"):
        d.main("out", "node2")
    assert a.e.project in assigned(d) and "DRAINED" not in d.capsys.readouterr().out
    monkeypatch.setattr(d, "WAIT", 60)
    timer = Timer(9, lambda: DeliveryWorker(a.e.db, None).once(a.e.tenant))
    timer.start()
    d.main("out", "node2")
    timer.join()
    out = d.capsys.readouterr().out
    assert "기다리는 중" in out and "DRAINED node2" in out and assigned(d) == set()


def test_only_node3_and_known_slots(d):
    for action, slot in (("out", "node4"), ("clear", "node2")):
        with pytest.raises(SystemExit):
            d.main(action, slot)
    (d.HOME / "slot").write_text("node1")
    with pytest.raises(SystemExit):
        d.main("out", "node2")
    assert len(assigned(d)) == 2


def test_hidden_rows_are_not_zero(d):
    with psycopg.connect(d.api.e.runtime, autocommit=True) as conn, pytest.raises(SystemExit, match="가려진 행"):
        d.counts(conn, d.api.e.tenant, d.api.e.node)
