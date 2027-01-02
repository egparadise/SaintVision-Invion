"""The exceptional installation login is never an alternative general-purpose connection."""
from types import SimpleNamespace

import pytest
from pathlib import Path

@pytest.fixture
def session(monkeypatch):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1] / "tools"))
    import node_departure_session
    return node_departure_session


def inputs():
    device = "nod_" + "1"*26
    live = "nod_" + "2"*26
    pilot = SimpleNamespace(active_configured_nodes=lambda _: [{"nodeId":live}])
    args = SimpleNamespace(command="authorize-renewal-departure", installation_login="unused",
                           previous_archive=None, peer_floor_observations=None, stopped_node=device,
                           inspect=True, check=False, apply=False)
    return args, {"origin":"fleet-founding"}, {"phase":"finalized"}, {device,live}, pilot


@pytest.mark.parametrize("case", ["other-command","wrong-stage","wrong-origin","missing-stop",
                                  "different-stop","ambiguous","abort","another-removed"])
def test_refuse_before_open(session, monkeypatch, case):
    args,state,journal,members,pilot = inputs()
    if case == "other-command":
        args.command = "request-leaf-renewal"
    elif case == "wrong-stage":
        journal["phase"] = "unprepared"
    elif case == "wrong-origin":
        state["origin"] = "legacy"
    elif case == "missing-stop":
        args.stopped_node = None
    elif case == "different-stop":
        args.stopped_node = "nod_"+"2"*26
    elif case == "ambiguous":
        args.apply = True
    elif case == "abort":
        args.previous_archive = "archive"
    else:
        members.add("nod_"+"3"*26)
    monkeypatch.setattr(session.psycopg,"connect",lambda *a,**k: pytest.fail("connection opened"))
    with pytest.raises(ValueError),session.departure_connection(args,state,journal,members,pilot):
        pytest.fail("unexpected admission")


def test_no_secret_before_witness(session, monkeypatch):
    args,state,journal,members,pilot = inputs()
    state["adminDSN"] = "witness"
    def refuse(dsn):
        assert dsn == "witness"
        raise ValueError("wrong database")
    monkeypatch.setattr(session.psycopg,"connect",refuse)
    monkeypatch.setattr(session,"credentials",lambda _: pytest.fail("login read"))
    with pytest.raises(ValueError,match="wrong database"),session.departure_connection(args,state,journal,members,pilot):
        pytest.fail("unexpected admission")


@pytest.mark.parametrize("persisted", [False, True])
def test_withdrawal_refused_under_membership_lock(session, monkeypatch, persisted):
    import node_departure_receipt as receipt
    import node_renewal_survivors as departure
    state = dict(tenantId="organization", epoch="generation")
    calls = []
    def execute(sql, params=()):
        if "membership_withdrawals" in sql:
            assert calls == ["locked"] and params == ("organization","generation")
            calls.append("withdrawn")
            return SimpleNamespace(fetchone=lambda: (1,))
    monkeypatch.setattr(receipt,"draft_mode",lambda *_: {})
    monkeypatch.setattr(departure,"history",lambda *_: calls.append("locked") or {})
    with pytest.raises(ValueError, match="permanent withdrawal history"):
        departure.authorize(SimpleNamespace(execute=execute),None,None,state,None,(None,None,None),
                            None,None,apply=True,persisted=persisted,exceptional=True)
    assert calls == ["locked","withdrawn"]


@pytest.mark.parametrize("record", [(), (1,)])
def test_any_stale_generation_row_blocks_closure(session, record):
    import node_renewal_unknown as work
    def execute(query, params):
        assert query.count("recovery_epoch IS DISTINCT FROM") == 2
        assert params == ("tenant", ["run"], "tenant", ["run"])
        return SimpleNamespace(fetchone=lambda:record)
    with pytest.raises(ValueError):
        work._rows(SimpleNamespace(execute=execute),"tenant","node",["run"],False)

@pytest.mark.parametrize("command,phases", [
    ("authorize-renewal-departure", ("prepared","staging","staged","switched","finalized")),
    ("fleet-preflight", ("prepared","staging")),
    ("stage-leaf-rotation-batch", ("prepared","staging","staged")),
    ("commit-leaf-rotation-batch", ("prepared","staging","staged","switched")),
    ("retire-leaf-rotation-batch", ("switched","finalized")),
])
def test_live_departure_scope_before_login(session, monkeypatch, command, phases):
    args,state,journal,members,pilot = inputs()
    state["adminDSN"] = "witness"
    args.command = command
    args.departure, args.revocations = "archive", "pins"
    def witness(dsn):
        assert dsn == "witness"
        raise RuntimeError("witness reached")
    monkeypatch.setattr(session.psycopg,"connect",witness)
    for phase in ("prepared","staging","staged","switched","finalized"):
        journal["phase"] = phase
        with pytest.raises(RuntimeError if phase in phases else ValueError):
            with session.departure_connection(args,state,journal,members,pilot):
                pytest.fail("unexpected admission")
    if command != "authorize-renewal-departure":
        journal["phase"] = phases[0]
        args.revocations = None
        with pytest.raises(ValueError, match="evidence required"):
            with session.departure_connection(args,state,journal,members,pilot):
                pytest.fail("unexpected admission")
