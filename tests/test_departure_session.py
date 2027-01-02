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

@pytest.mark.parametrize("case", ["two", "named", "regular", "other", "extra", "oversize", "invalid"])
def test_local_pipe_is_bounded_and_anonymous(session, monkeypatch, case):
    import io, sys, stat
    data = dict(extra=b"a\nb\nc\n", oversize=b"a\n"+b"x"*8192, invalid=b"a\n\xff\n").get(case,b"a\nb\n")
    stream = io.BytesIO(data)
    stream.fileno = lambda: 0
    info = SimpleNamespace(st_mode=stat.S_IFREG if case=="regular" else stat.S_IFIFO,
                           st_uid=int(case=="other"))
    fake = SimpleNamespace(name="posix",geteuid=lambda:0,isatty=lambda _:False,
        fstat=lambda _:info,readlink=lambda _:"named" if case=="named" else "pipe:[123]")
    monkeypatch.setattr(session,"os",fake)
    monkeypatch.setattr(sys,"stdin",SimpleNamespace(buffer=stream))
    if case=="two":
        assert session.credentials(Path("-"))==["a","b"]
    else:
        with pytest.raises(ValueError):
            session.credentials(Path("-"))


@pytest.mark.parametrize("case", ["live", "another-batch", "two-open", "missing", "enabled", "changed-audit",
                                  "extra-stage", "unapproved", "no-gate", "missing-stage", "old-epoch"])
def test_approved_open_departure_is_exact(session,monkeypatch,case):
    import json
    from datetime import datetime, timezone, timedelta
    import node_renewal_survivors as dep
    import renewal_roster as roster
    import node_authority
    nodes = ["nod_"+str(i)*26 for i in range(1,6)]
    names, removed = nodes[:-1], nodes[-1]
    now = datetime.now(timezone.utc)
    canonical = lambda d:json.dumps(d,sort_keys=True).encode()
    state = dict(origin="fleet-founding",tenantId="t",epoch="e")
    pilot = SimpleNamespace(_canonical_json=canonical,
        configured_nodes=lambda _:[dict(nodeId=n,credentialRevoked=n==removed) for n in nodes],
        node_by_id=lambda _,n:dict(nodeId=n,nodeIP="localhost",nodePort=443),
        _channel_row=lambda *a,**k:(2,"b"*64,now+timedelta(hours=2),True,"https://localhost:443"))
    bundles = {n:(b"",dict(currentChannelVersion=1,targetChannelVersion=2,
        currentNodeCertificateSHA256="a"*64,nextNodeCertificateSHA256="b"*64),{}) for n in nodes}
    batch = dict(batchId="batch",nodes=[dict(nodeId=n) for n in nodes],
                 overlapExpiresAt=(now+timedelta(hours=1)).isoformat())
    approved = dict(tenant="t",epoch="other" if case=="old-epoch" else "e",approvalMode="single",
                    approvalModeVersion=1,nodes=names if case=="unapproved" else nodes)
    start = dict(phase="prepared",stagedNodeIds=[],batchDigest="0"*64)
    staged = nodes if case=="extra-stage" else names[:-1] if case=="missing-stage" else names
    journal = dict(start,phase="switched",stagedNodeIds=staged)
    q = dict(mode="operator",receipt={"receiptId":"one"})
    doc = dict(purpose=dep.INSTALL,installation=start,removedNodeId=removed,quarantine=q,
               journalSHA256=dep.digest(canonical(start)),batchSHA256="0"*64,
               batchId="other" if case=="another-batch" else "batch",
               remaining=[dict(nodeId=n,channelVersion=2,certificate="b"*64) for n in names],
               oldCertificate="a"*64,nextCertificate="b"*64,revokedAt=now.isoformat())
    records = {removed:(doc,"1"*64,None)}
    if case=="missing":records.clear()
    if case=="two-open":records[names[0]]=records[removed]
    monkeypatch.setattr(dep,"history",lambda *a:records)
    monkeypatch.setattr(dep,"isolation",lambda *a:q)
    monkeypatch.setattr(dep,"validate_inventory",lambda *a,**kw:set(nodes if case=="enabled" else names))
    monkeypatch.setattr(node_authority,"lock_mode",lambda *a:("single",1))
    audit = [(1,"provision","a"*64,now-timedelta(seconds=1)),
             (2,"revoke","c"*64 if case=="changed-audit" else "a"*64,now)]
    conn=SimpleNamespace(execute=lambda *a:SimpleNamespace(fetchone=lambda:(case!="no-gate",),fetchall=lambda:audit))
    def check():
        active, closed = roster.membership(conn,pilot,None,state,batch,bundles,approved,journal)
        roster.channels(conn,pilot,state,batch,bundles,journal,active)
        return active,closed
    if case=="live":
        assert check()==(names,[removed])
    else:
        with pytest.raises(ValueError):
            check()


@pytest.mark.parametrize("fields", [
    {}, {"stopped_node": "nod_" + "1"*26}, {"departure_id": "bad"},
    {"installation_fd": 0}, {"installation_fd": 1}, {"installation_fd": 2},
])
def test_publication_options(session, fields):
    if not fields:
        assert session.publication_input(SimpleNamespace()) is None
    else:
        with pytest.raises(ValueError):
            session.publication_input(SimpleNamespace(**fields))


@pytest.mark.parametrize("case", ["valid", "wrong-id", "closed", "batch", "different-stop", "phase", "three"])
def test_publication_session(session, monkeypatch, case):
    from contextlib import contextmanager
    import node_renewal_survivors as survivors

    members = ["nod_" + str(i)*26 for i in range(1, 6)]
    pilot = SimpleNamespace(active_configured_nodes=lambda _: [
        {"nodeId": n} for n in members[1 + (case == "three"):]])
    state = dict(tenantId="tenant", epoch="epoch", origin="fleet-founding")
    journal = dict(phase="switched", batchDigest="a"*64)
    ended = []
    rows = [] if case == "closed" else [("old" if case == "wrong-id" else "id",
                                         members[0], "b"*64 if case == "batch" else "a"*64)]

    @contextmanager
    def checked(*args, **kwargs):
        try:
            yield SimpleNamespace(execute=lambda *_: SimpleNamespace(fetchall=lambda: rows))
        finally:
            ended.append(True)

    monkeypatch.setattr(session, "_verified_session", checked)
    monkeypatch.setattr(survivors, "fence", lambda *_: None)
    local = (members[int(case == "different-stop")], "id", [])
    cm = session.publication_session(local, state, journal, members, pilot,
                                     ("staging",) if case == "phase" else ("switched",))
    if case == "valid":
        with pytest.raises(EOFError), cm:
            raise EOFError
    else:
        with pytest.raises(ValueError), cm:
            pytest.fail("invalid publication admitted")
    assert ended == ([] if case in ("different-stop", "phase", "three") else [True])


@pytest.mark.parametrize("partial", [False, True])
def test_close_frame_deadline_releases_both_sessions(session, monkeypatch, partial):
    import io
    import select
    import time
    import node_first_release_cli as cli
    closed = []
    class Connection:
        def __init__(self, name):
            self.name = name
        def __enter__(self):
            return self
        def __exit__(self, *exc):
            closed.append(self.name)
        def execute(self, *args):
            return SimpleNamespace(fetchone=lambda: (True,))

    monkeypatch.setattr(session.psycopg, "connect", lambda *a, **k: Connection("local" if "user" in k else "witness"))
    monkeypatch.setattr(session, "source", lambda *_: ("db", 1, "", 0, "local", 3, "witness"))
    monkeypatch.setattr(session, "admission", lambda *_: None)
    stream = io.BytesIO(b'"cl' if partial else b'"close"\n')
    times = iter(i / 10 for i in range(32))
    monkeypatch.setattr(time, "monotonic", lambda: next(times))
    def ready(read, write, errors, left):
        assert 0 < left < 2
        return ([stream] if stream.tell() < len(stream.getvalue()) else [], [], [])
    monkeypatch.setattr(select, "select", ready)
    from contextlib import nullcontext
    with pytest.raises(ValueError, match="deadline") if partial else nullcontext():
        with session._verified_session({"adminDSN": "fixture"}, "removed", lambda: ("local", "fixture")):
            assert cli.timed_command(stream, 2) == "close"
    assert closed == ["local", "witness"]
