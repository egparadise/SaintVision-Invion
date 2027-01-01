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
        journal["phase"] = "switched"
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
