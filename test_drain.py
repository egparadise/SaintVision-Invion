"""sv-drain against a real PostgreSQL with the product's own migrations, transition guards, leases and assignment tool."""
from importlib.machinery import SourceFileLoader
import contextlib
import importlib.util
import json
from pathlib import Path
import re
import sys
from threading import Timer
from uuid import uuid4

import psycopg
from psycopg import sql
from psycopg.conninfo import make_conninfo
import pytest
from inv.dispatch import DeliveryWorker
from inv.ids import new_id
from inv.leases import Allocation
from node_overlap_recovery import canonical
import provision_project_execution as product
from test_approvals import approval  # noqa: F401
from test_control_api import api  # noqa: F401

pytestmark = pytest.mark.postgres
ROOT = Path(__file__).resolve().parents[2]
SLOTS = [f"node{i}" for i in range(1, 6)]


def own(e, query, values=()):
    with psycopg.connect(e.owner) as conn:
        cursor = conn.execute(query, values)
        return cursor.fetchall() if cursor.description else None


@pytest.fixture(scope="session")
def after_transition(postgres):
    """The accounts as they are once the founding tables are installed and admin.dsn belongs to the limited one."""
    from install_transition_guards import install
    sys.path.insert(0, str(ROOT / "tests"))
    from transition_operator_rights import operator_rights
    limited, business, password = "ledger_" + uuid4().hex, "business_" + uuid4().hex, uuid4().hex
    with psycopg.connect(postgres.owner, autocommit=True) as conn:
        conn.execute(sql.SQL("CREATE ROLE {} LOGIN NOINHERIT NOSUPERUSER NOBYPASSRLS PASSWORD {}").format(sql.Identifier(limited), sql.Literal(password)))
        conn.execute(sql.SQL("CREATE ROLE {} LOGIN NOSUPERUSER NOBYPASSRLS PASSWORD {} IN ROLE inv_app").format(sql.Identifier(business), sql.Literal(password)))
        conn.execute(sql.SQL("GRANT CREATE ON DATABASE {} TO {}").format(sql.Identifier(postgres.database_name), sql.Identifier(limited)))
        install(conn, limited)
        for statement in operator_rights(limited):
            conn.execute(statement)
    return {name: make_conninfo(postgres.owner, user=name_, password=password) for name, name_ in (("founding", limited), ("business", business))} | {"kernel": postgres.runtime}


@pytest.fixture
def d(api, after_transition, tmp_path, monkeypatch, capsys):  # noqa: F811
    loader = SourceFileLoader("sv_drain", str(Path(__file__).resolve().parents[3] / "access/sv-drain"))
    spec = importlib.util.spec_from_loader("sv_drain", loader)
    m = importlib.util.module_from_spec(spec)
    loader.exec_module(m)
    e, home = api.e, tmp_path / "home"
    home.mkdir()
    nodes = {slot: e.node if slot == "node2" else new_id("nod") for slot in SLOTS}
    (home / "slot").write_text("node3")
    (home / "scope.json").write_bytes(canonical({"tenant": e.tenant, "epoch": e.epoch, "nodes": nodes}))
    monkeypatch.setattr(m, "HOME", home), monkeypatch.setattr(m, "RECORD", tmp_path / "record")
    monkeypatch.setattr(m, "read", lambda p: Path(p).read_bytes()), monkeypatch.setattr(m, "secure", lambda p: p)
    monkeypatch.setattr(m.os, "geteuid", lambda: 0)
    m.api, m.record, m.capsys, m.nodes, m.accounts, m.tmp = api, tmp_path / "record/node2.json", capsys, nodes, after_transition, tmp_path
    m.other = new_id("prj")
    own(e, "INSERT INTO inv.projects VALUES (%s,%s)", (e.tenant, m.other))
    for slot, node in nodes.items():
        if slot != "node2":
            own(e, "INSERT INTO inv.nodes(tenant_id,node_id,status,recovery_epoch,clock_skew_seconds) VALUES (%s,%s,'online',%s,0)", (e.tenant, node, e.epoch))
    for slot, projects in (("node1", [m.other]), ("node2", [e.project, m.other]), ("node3", [e.project]), ("node5", [m.other])):       # none on node4
        for project in projects:
            own(e, "INSERT INTO inv.project_nodes(tenant_id,project_id,node_id,enabled) VALUES(%s,%s,%s,true) ON CONFLICT(tenant_id,project_id,node_id) DO UPDATE SET enabled=true", (e.tenant, project, nodes[slot]))
    m.answer = lambda text: re.search(r"번호 (\d+)", text)[1]
    m.asked = []
    monkeypatch.setattr("builtins.input", lambda text="": m.asked.append(text) or m.answer(text))
    m.typed = []
    m.dsn = e.owner
    monkeypatch.setattr(m, "getpass", lambda text: m.typed.append(text) or m.dsn)
    return m


def every(d):
    return {(r[0], r[1]) for r in own(d.api.e, "SELECT node_id,project_id FROM inv.project_nodes WHERE tenant_id=%s AND enabled", (d.api.e.tenant,))}


def assigned(d):
    return {p for n, p in every(d) if n == d.api.e.node}


def by_user(d, project, slot, on):
    """What the owner does with the product's command while the host is empty."""
    with psycopg.connect(d.api.e.owner, autocommit=True) as conn:
        t = product.target(d.api.e.tenant, project, **{"assign" if on else "unassign": d.nodes[slot]})
        assert product.apply(conn, t, reason="사용자가 바꿈", confirm=product.inspect(conn, t)["confirm"])["applied"]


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
    assert own(d.api.e, "SELECT count(*) FROM public.audit_events WHERE tenant_id=%s AND action='project.execution.provision'", (d.api.e.tenant,))[0][0] == 4
    assert d.dsn not in out and not any(d.dsn in p.read_text(errors="replace") for p in d.tmp.rglob("*") if p.is_file())


def test_the_accounts_that_were_tried_first_cannot_do_it(d):
    """Neither the limited founding login nor the logins of the two services may change assignments, and none sees every row."""
    before = every(d)
    for name in ("founding", "business", "kernel"):
        d.dsn = d.accounts[name]
        for action in ("show", "out", "back"):
            with pytest.raises((SystemExit, psycopg.errors.InsufficientPrivilege)):
                d.main(action, "node2")
        with psycopg.connect(d.dsn, autocommit=True) as conn, pytest.raises((product.Refused, psycopg.errors.InsufficientPrivilege)):
            t = product.target(d.api.e.tenant, d.other, unassign=d.api.e.node)
            plan = product.inspect(conn, t)
            product.apply(conn, t, reason="x", confirm=plan["confirm"])
        with psycopg.connect(d.dsn, autocommit=True) as conn, contextlib.suppress(psycopg.errors.InsufficientPrivilege):
            print(name, conn.execute("SELECT has_schema_privilege('inv','USAGE'),has_table_privilege('inv.project_nodes','SELECT'),has_table_privilege('inv.project_nodes','INSERT'),has_table_privilege('inv.project_nodes','UPDATE'),pg_has_role(current_user,'inv_app','SET')").fetchone())
    assert every(d) == before and not d.record.exists()


def test_all_five_with_one_connection_and_one_number(d, monkeypatch):
    before = every(d)
    monkeypatch.setenv("INV_PROVISION_DSN", d.dsn)
    monkeypatch.setenv("PGHOST", "elsewhere.invalid")
    d.main("out", "all")
    out = d.capsys.readouterr().out
    assert "DRAINED node1 node2 node3 node4 node5" in out and every(d) == set() and len(d.asked) == 1 and not d.typed
    assert not (d.tmp / "record/node4.json").exists() and "INV_PROVISION_DSN" not in d.os.environ
    d.main("back", *SLOTS)
    assert "RESTORED node1 node2 node3 node5" in d.capsys.readouterr().out and every(d) == before and len(d.typed) == 1


def test_four_after_one_left(d):
    """The withdrawal has already taken every assignment of the host that left. It is neither waited for nor given back."""
    e = d.api.e
    own(e, "UPDATE inv.project_nodes SET enabled=false WHERE tenant_id=%s AND node_id=%s", (e.tenant, d.nodes["node1"]))
    own(e, "UPDATE inv.nodes SET status='offline' WHERE tenant_id=%s AND node_id=%s", (e.tenant, d.nodes["node1"]))
    before = every(d)
    for slots in (("node2", "node3", "node4", "node5"), ("all",)):
        d.main("out", *slots)
        assert "DRAINED" in d.capsys.readouterr().out and every(d) == set()
        d.main("back", *slots)
        assert every(d) == before and not any(n == d.nodes["node1"] for n, _ in every(d))


@pytest.mark.parametrize("after", [True, False])
@pytest.mark.parametrize("action", ["out", "back"])
def test_cut_off_at_any_change(d, monkeypatch, action, after):
    """Killed just before or just after the database commit of the second change, then started again."""
    before = every(d)
    if action == "back":
        d.main("out", "all")
    real, calls = product.apply, []

    def cut(*a, **k):
        calls.append(1)
        if len(calls) == 2 and not after:
            raise KeyboardInterrupt
        done = real(*a, **k)
        if len(calls) == 2:
            raise KeyboardInterrupt
        return done
    monkeypatch.setattr(product, "apply", cut)
    with pytest.raises(KeyboardInterrupt):
        d.main(action, "all")
    monkeypatch.setattr(product, "apply", real)
    assert every(d) == set() if action == "back" else every(d) not in (set(), before)      # all of it or nothing goes back
    d.main(action, "all")
    assert every(d) == (set() if action == "out" else before)
    if action == "out":
        d.main("back", "all")
        assert every(d) == before


def test_cut_off_out_can_go_straight_back(d, monkeypatch):
    before, real, calls = every(d), product.apply, []
    monkeypatch.setattr(product, "apply", lambda *a, **k: (calls.append(1), real(*a, **k), (_ for _ in ()).throw(KeyboardInterrupt) if len(calls) == 2 else None)[1])
    with pytest.raises(KeyboardInterrupt):
        d.main("out", "all")
    monkeypatch.setattr(product, "apply", real)
    d.main("back", "all")
    assert every(d) == before


def test_cut_off_after_all_went_back(d, monkeypatch):
    before = every(d)
    d.main("out", "all")
    real = d.os.replace
    monkeypatch.setattr(d.os, "replace", lambda *a: (_ for _ in ()).throw(KeyboardInterrupt))
    with pytest.raises(KeyboardInterrupt):
        d.main("back", "all")
    monkeypatch.setattr(d.os, "replace", real)
    assert every(d) == before and d.record.exists()
    d.main("back", "all")
    assert every(d) == before and not d.record.exists()


@pytest.mark.parametrize("keep", [(), ("keep",)])
def test_a_choice_made_while_the_number_is_typed(d, keep):
    """Assigned and taken away again by somebody else: the state looks the same, the last record does not."""
    before = every(d)
    d.main("out", "all")
    good = d.answer
    d.answer = lambda text: (by_user(d, d.other, "node2", True), by_user(d, d.other, "node2", False), good(text))[2]
    if keep:
        d.main("back", "all", *keep)
        assert every(d) == before - {(d.nodes["node2"], d.other)} and not d.record.exists()
    else:
        with pytest.raises(SystemExit, match="아무것도 바꾸지 않았습니다"):
            d.main("back", "all")
        assert every(d) == set() and d.record.exists()


def test_the_official_command_running_elsewhere(d):
    """Somebody else's change is under way: nothing is given back around it."""
    d.main("out", "all")
    with psycopg.connect(d.api.e.owner) as conn:
        conn.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s,0))", (f"project-execution:{d.api.e.tenant}:{d.other}",))
        with pytest.raises(SystemExit, match="아무것도 바꾸지 않았습니다"):
            d.main("back", "all")
    assert every(d) == set() and d.record.exists()
    d.main("back", "all")
    assert len(every(d)) == 5


def test_a_record_of_another_epoch_or_tenant_is_not_merged(d):
    d.main("out", "node2")
    saved = json.loads(d.record.read_text())
    for name in ("epoch", "tenant", "node"):
        d.record.write_bytes(canonical({**saved, name: str(uuid4())}))
        for action in ("out", "back"):
            with pytest.raises(SystemExit, match="기록이 남아 있습니다"):
                d.main(action, "node2")
    d.record.write_bytes(canonical({k: v for k, v in saved.items() if k != "epoch"}))
    with pytest.raises(SystemExit, match="기록이 남아 있습니다"):
        d.main("back", "node2")
    assert assigned(d) == set()


def test_nothing_is_typed_where_it_would_show(d, monkeypatch):
    import getpass
    monkeypatch.setattr(d, "getpass", getpass.fallback_getpass)
    with pytest.raises(SystemExit, match="숨길 수 없는"):
        d.main("show", "node2")


def test_a_choice_made_meanwhile_is_not_overwritten(d):
    """The owner gives a project back and takes it away again: that is now the owner's choice."""
    before, mine = every(d), (d.nodes["node2"], d.other)
    d.main("out", "all")
    by_user(d, d.other, "node2", True), by_user(d, d.other, "node2", False)
    by_user(d, d.api.e.project, "node5", True)          # a new one. It is left alone
    now = every(d)
    d.capsys.readouterr()
    with pytest.raises(SystemExit, match="아무것도 바꾸지 않았습니다"):
        d.main("back", "all")
    out = d.capsys.readouterr().out
    assert every(d) == now and d.record.exists() and d.other in out and "누군가 이 배정을 뺐습니다" in out and "건드리지 않습니다" in out
    d.main("back", "all", "keep")
    assert every(d) == (before - {mine}) | {(d.nodes["node5"], d.api.e.project)} and not d.record.exists()


def test_a_project_closed_meanwhile_stops_before_any_change(d, monkeypatch):
    d.main("out", "all")
    e = d.api.e
    own(e, "UPDATE inv.nodes SET status='offline' WHERE tenant_id=%s AND node_id=%s", (e.tenant, d.nodes["node5"]))
    with pytest.raises(SystemExit, match="아무것도 바꾸지 않았습니다"):
        d.main("back", "all")
    assert every(d) == set()
    own(e, "UPDATE inv.nodes SET status='online' WHERE tenant_id=%s AND node_id=%s", (e.tenant, d.nodes["node5"]))
    d.main("back", "all")
    assert len(every(d)) == 5


def test_another_database_is_refused(d):
    good = (d.HOME / "scope.json").read_bytes()
    for other in (dict(tenant=str(uuid4())), dict(nodes={**d.nodes, "node5": new_id("nod")})):
        (d.HOME / "scope.json").write_bytes(canonical({**json.loads(good), **other}))
        with pytest.raises(SystemExit, match="조직과 노드가 없습니다"):
            d.main("out", "all")
    (d.HOME / "scope.json").write_bytes(canonical({"tenant": d.api.e.tenant, "epoch": str(uuid4()), "nodes": d.nodes}))
    with pytest.raises(SystemExit, match="운영 DB가 아닙니다"):
        d.main("out", "all")
    assert len(every(d)) == 5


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
    for action, slot in (("out", "node6"), ("clear", "node2")):
        with pytest.raises(SystemExit):
            d.main(action, slot)
    (d.HOME / "slot").write_text("node1")
    with pytest.raises(SystemExit):
        d.main("out", "node2")
    assert len(assigned(d)) == 2


def test_a_host_still_working_is_named(d, monkeypatch):
    a = d.api
    a.e.leases.reserve(a.e.tenant, a.e.project, a.run["runId"], [Allocation(a.e.resource, 1)], key="held", ttl_seconds=300)
    monkeypatch.setattr(d, "WAIT", 1)
    with pytest.raises(SystemExit, match="작업이 아직 끝나지 않았습니다"):
        d.main("out", "all")
    assert "DRAINED" not in d.capsys.readouterr().out and assigned(d)


def test_hidden_rows_are_not_zero(d):
    with psycopg.connect(d.api.e.runtime, autocommit=True) as conn, pytest.raises(SystemExit, match="가려진 행"):
        d.counts(conn, d.api.e.tenant, d.api.e.node)
