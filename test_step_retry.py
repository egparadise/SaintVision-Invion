"""renewal_step begin and verify against a real PostgreSQL when the observer records a newer heartbeat in between."""
from io import BytesIO
import json
from pathlib import Path
import sys
import time
from types import SimpleNamespace

import psycopg
import pytest
from inv.errors import DomainError
from inv.observation import NodeObservation
from node_renewal_stop import canonical
from test_regular_renewal_fence import scope, stop_window

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "fieldtrial"))
import renewal_step as app  # noqa: E402
import renewal_endpoint  # noqa: E402

pytestmark = pytest.mark.postgres


class Race:
    """The node answers. Before the answer arrives here, the observer has recorded a newer one."""

    def __init__(self, e, r, real, times, other=None):
        self.e, self.r, self.real, self.times, self.other, self.calls = e, r, real, times, other, 0

    def probe(self, channel, request):
        self.calls += 1
        answer = self.real.probe(channel, request)
        if self.calls <= self.times:
            if self.other:
                self.other()
            NodeObservation(self.e.db, self.real).poll(self.r.node)
        return answer


class Busy:
    """The real node, whose one place for questions is taken by the observer at first."""

    def __init__(self, real, times):
        self.real, self.times, self.calls = real, times, 0

    def probe(self, channel, request):
        self.calls += 1
        if self.calls <= self.times:
            raise DomainError("NODE-0050", "Node observation capacity reached", 503, retryable=True)
        return self.real.probe(channel, request)


def rows(e, name):
    with psycopg.connect(e.owner) as c:
        return c.execute("SELECT count(*) FROM inv." + name).fetchone()[0]


TABLES = ("node_renewal_fences", "node_renewal_checks", "renewal_stop_events")


@pytest.fixture
def step(env, monkeypatch, tmp_path):
    r, proof = scope(env)
    plan = dict(node=r.node.node_id)

    def use(client):
        monkeypatch.setattr(app, "renewal", lambda p, q: (r, client))
        monkeypatch.setattr(renewal_endpoint, "control", lambda p, q, what: {"status": r.status}[what]())
    monkeypatch.setattr(app, "read", lambda p: Path(p).read_bytes())
    state = tmp_path / "state"
    state.mkdir()
    (state / "leaf-rotation-batch.json").write_bytes(b"{}")
    NodeObservation(env.db, proof[2]).poll(r.node)          # the observer has seen this node a moment ago
    return SimpleNamespace(e=env, r=r, proof=proof, use=use, home=tmp_path, state=state, begin=lambda until=None: app.begin(
        state, tmp_path, plan, {}, until or time.time() + 3600))


def sql(e, text, *args):
    with psycopg.connect(e.owner) as c:
        c.execute(text, args)


def test_begin_passes_after_one_overtaken_heartbeat(step, capsys):
    race = Race(step.e, step.r, step.proof[2], 1)
    step.use(race)
    step.begin()
    out = capsys.readouterr()
    assert out.out == "restarting\n" and out.err == "retry 1 NODE-0050: Out-of-order heartbeat rejected\n" and race.calls == 2
    kept = [rows(step.e, t) for t in TABLES]
    step.begin()                                            # the same step again changes and asks nothing
    assert capsys.readouterr().out == "restarting\n" and race.calls == 2 and [rows(step.e, t) for t in TABLES] == kept


def test_begin_stops_after_three_with_the_first_words_kept(step, capsys):
    race = Race(step.e, step.r, step.proof[2], 99)
    step.use(race)
    with pytest.raises(DomainError) as seen:
        step.begin()
    assert race.calls == 3 and app.told(seen.value) == "NODE-0050: Out-of-order heartbeat rejected"
    assert step.r.status()["phase"] is None


def test_begin_asks_again_when_the_place_was_taken(step, capsys):
    before = [rows(step.e, t) for t in TABLES]
    busy = Busy(step.proof[2], 99)
    step.use(busy)
    with pytest.raises(DomainError) as seen:
        step.begin()
    assert busy.calls == 3 and app.overtaken(seen.value, True) and not app.overtaken(seen.value, False)
    assert step.r.status()["phase"] is None
    assert [rows(step.e, t) for t in TABLES] == before
    busy = Busy(step.proof[2], 2)
    step.use(busy)
    capsys.readouterr()
    step.begin()
    out = capsys.readouterr()
    assert out.out == "restarting\n" and busy.calls == 3
    assert out.err == "".join(f"retry {n} NODE-0050: Node observation capacity reached\n" for n in (1, 2))


def test_begin_stops_at_once_for_everything_else(step):
    class Broken:
        calls = 0

        def probe(self, *_):
            Broken.calls += 1
            raise OSError("down")
    step.use(Broken())
    with pytest.raises(DomainError) as seen:                # NODE-0050 as well, but another sentence
        step.begin()
    assert Broken.calls == 1 and not app.overtaken(seen.value, True)
    race = Race(step.e, step.r, step.proof[2], 99)
    step.use(race)
    with pytest.raises(DomainError):
        step.begin(until=time.time() - 1)                   # no time left
    assert race.calls == 1
    def error(kind, **change):
        return DomainError(**dict(zip(("code", "detail", "status", "retryable"), kind), **change))

    def held(cause, **change):
        value = error(app.HELD, **change)
        value.__cause__ = cause
        return value
    changes = (dict(code="NODE-0062"), dict(detail="Heartbeat epoch differs"), dict(status=403))
    for holding in (True, False):
        assert app.overtaken(error(app.ORDER), holding)
        for change in (*changes, dict(retryable=False)):
            assert not app.overtaken(error(app.ORDER, **change), holding)
            assert not app.overtaken(error(app.BUSY, **change), holding)
            assert not app.overtaken(held(error(app.BUSY, **change)), holding)
        for change in (*changes, dict(retryable=True)):
            assert not app.overtaken(held(error(app.BUSY), **change), holding)
        down = error(("NODE-0030", "Node delivery unconfirmed; observe the same command", 503, False))
        for other in (down, held(down), held(None), held(held(error(app.BUSY))), ValueError("fresh authenticated heartbeat required")):
            assert not app.overtaken(other, holding)
    assert app.overtaken(held(error(app.BUSY)), True) and not app.overtaken(error(app.BUSY), True)
    assert app.overtaken(error(app.BUSY), False) and not app.overtaken(held(error(app.BUSY)), False)


def test_begin_does_not_repeat_once_a_fence_exists(step):
    race = Race(step.e, step.r, step.proof[2], 99, other=lambda: step.r.hold() if step.r.status()["phase"] is None else None)
    step.use(race)
    with pytest.raises(Exception):
        step.begin()
    assert race.calls == 1 and step.r.status()["phase"] == "waiting"
    with pytest.raises(Exception):
        step.begin()                                        # waiting from the start: one call, as before
    assert race.calls == 2


def finish(step, monkeypatch, client, until=None):
    step.use(client)
    part = step.home / "nodes" / step.r.node.node_id
    part.mkdir(parents=True, exist_ok=True)
    (part / "node-cert.pem").write_bytes(step.proof[1])
    (step.home / "accepted.json").write_bytes(b"{}")
    monkeypatch.setattr(app, "read", lambda p: Path(p).read_bytes())
    given = []

    class Lines(BytesIO):
        def readline(self, *_):                             # PC5 answers the nonce that was printed last
            nonce = shown[-1]
            given.append(nonce)
            return canonical(step.proof[0](nonce)) + b"\n"
    shown = []

    def note(*words, file=None, **_):
        if file is None:
            shown.append(" ".join(map(str, words)))
    monkeypatch.setattr(app, "print", note, raising=False)
    monkeypatch.setattr(app.sys, "stdin", SimpleNamespace(buffer=Lines()))
    try:
        app.finish("verify", "node1", "a" * 64, "finalize", step.r.node.node_id, step.state, step.home, dict(stagedNodeIds=[]),
                   step.home, {}, {}, None, until or time.time() + 3600)
    finally:
        assert len(given) == len(set(given))
    return shown, given


def test_verify_repeats_only_the_observation(step, monkeypatch):
    step.use(step.proof[2])
    step.begin()
    stop_window(step.r, step.proof)
    NodeObservation(step.e.db, step.proof[2]).poll(step.r.node)
    before = [rows(step.e, t) for t in TABLES]
    race = Race(step.e, step.r, step.proof[2], 99)
    with pytest.raises(DomainError) as seen:
        finish(step, monkeypatch, race)
    assert race.calls == 3 and app.overtaken(seen.value, False) and step.r.status()["phase"] == "restarting"
    assert [rows(step.e, t) for t in TABLES] == before
    late = Race(step.e, step.r, step.proof[2], 99)
    with pytest.raises(DomainError):
        finish(step, monkeypatch, late, until=time.time() - 1)
    assert late.calls == 1
    race = Race(step.e, step.r, step.proof[2], 1)
    shown, given = finish(step, monkeypatch, race)
    assert race.calls == 2 and len(given) == 2 and shown[-1] == "verified" and step.r.status()["phase"] == "verified"
    after = [rows(step.e, t) for t in TABLES]
    assert after == [before[0], before[1] + 1, before[2] + 1]   # one restart was recorded, no new permit
    shown, given = finish(step, monkeypatch, race)          # the same step again
    assert (shown, given, race.calls) == (["verified"], [], 2) and [rows(step.e, t) for t in TABLES] == after
    step.begin()
    assert race.calls == 2


OLD = "UPDATE inv.nodes SET heartbeat_at=clock_timestamp()-interval '46 seconds' WHERE node_id=%s"
CHANGES = dict(
    silent=lambda s: sql(s.e, OLD, s.r.node.node_id),
    offline=lambda s: sql(s.e, "UPDATE inv.nodes SET status='offline' WHERE node_id=%s", s.r.node.node_id),
    quarantined=lambda s: sql(s.e, "UPDATE inv.nodes SET status='quarantined' WHERE node_id=%s", s.r.node.node_id),
    journal=lambda s: (s.state / "leaf-rotation-batch.json").write_bytes(b"[]"),
    receipt=lambda s: (s.home / "accepted.json").write_bytes(b"[]"),
    phase=lambda s: force(s.e, "UPDATE inv.node_renewal_fences SET phase='isolated',ended_at=clock_timestamp() WHERE attempt_id=%s", s.r.key[0]),
    stop=lambda s: force(s.e, "UPDATE inv.renewal_stop_events SET expires_at=expires_at-interval '1 millisecond' WHERE attempt_id=%s", s.r.key[0]))


def force(e, text, *args):
    """A change that the product's own rules would not let another program make."""
    with psycopg.connect(e.owner) as c:
        c.execute("SET LOCAL session_replication_role=replica")
        assert c.execute(text, args).rowcount


@pytest.mark.parametrize("when", ["before", "meanwhile", "pause"])
@pytest.mark.parametrize("change", CHANGES)
@pytest.mark.parametrize("stage", ["begin", "verify"])
def test_the_words_alone_are_never_enough(step, monkeypatch, stage, change, when):
    if when == "before" and change in ("journal", "receipt"):
        pytest.skip("a record differs only from an earlier reading")
    if change in ("phase", "stop") and (stage == "begin" or when == "before"):
        pytest.skip("there is a stop record only while the restarted node is verified")
    step.use(step.proof[2])
    if stage == "verify":
        step.begin()
        stop_window(step.r, step.proof)
        NodeObservation(step.e.db, step.proof[2]).poll(step.r.node)
    busy = Busy(step.proof[2], 99)
    ask = busy.probe
    if when == "before":
        CHANGES[change](step)
    elif when == "meanwhile":
        busy.probe = lambda *a: (CHANGES[change](step), ask(*a))
    else:
        monkeypatch.setattr(app.time, "sleep", lambda _: CHANGES[change](step))
    step.use(busy)
    phase = step.r.status()["phase"]
    with pytest.raises(DomainError) as stopped:
        step.begin() if stage == "begin" else finish(step, monkeypatch, busy)
    assert busy.calls == 1 and app.overtaken(stopped.value, stage == "begin")
    assert step.r.status()["phase"] == ("isolated" if change == "phase" else phase)


def test_verify_asks_again_when_the_place_was_taken(step, monkeypatch):
    step.use(step.proof[2])
    step.begin()
    stop_window(step.r, step.proof)
    NodeObservation(step.e.db, step.proof[2]).poll(step.r.node)
    before = [rows(step.e, t) for t in TABLES]
    busy = Busy(step.proof[2], 99)
    with pytest.raises(DomainError) as seen:
        finish(step, monkeypatch, busy)
    assert busy.calls == 3 and app.overtaken(seen.value, False) and step.r.status()["phase"] == "restarting"
    assert [rows(step.e, t) for t in TABLES] == before
    monkeypatch.setattr(app, "VERIFY_FOR", 0)             # the twenty seconds from the first question of verify are over
    busy = Busy(step.proof[2], 99)
    with pytest.raises(DomainError):
        finish(step, monkeypatch, busy)
    assert busy.calls == 1
    monkeypatch.setattr(app, "VERIFY_FOR", 20)
    poll = NodeObservation(step.e.db, step.proof[2]).poll
    both = SimpleNamespace(calls=0)                         # one count for both reasons
    both.probe = lambda c, q: mixed(both, poll, step, c, q)
    with pytest.raises(DomainError):
        finish(step, monkeypatch, both)
    assert both.calls == 3 and step.r.status()["phase"] == "restarting"
    busy = Busy(step.proof[2], 1)
    shown, given = finish(step, monkeypatch, busy)
    assert busy.calls == 2 and len(given) == 2 and shown[-1] == "verified" and step.r.status()["phase"] == "verified"
    assert [rows(step.e, t) for t in TABLES] == [before[0], before[1] + 1, before[2] + 1]


def mixed(both, poll, step, channel, request):
    """First the taken place, then twice a newer heartbeat."""
    both.calls += 1
    if both.calls == 1:
        raise DomainError("NODE-0050", "Node observation capacity reached", 503, retryable=True)
    answer = step.proof[2].probe(channel, request)
    poll(step.r.node)
    return answer


def test_a_failed_reading_or_the_deadline_during_the_pause_stops(step, monkeypatch):
    busy = Busy(step.proof[2], 99)
    step.use(busy)
    journal = step.state / "leaf-rotation-batch.json"
    with monkeypatch.context() as m:
        m.setattr(app.time, "sleep", lambda _: journal.unlink())
        with pytest.raises(DomainError):
            step.begin()
    assert busy.calls == 1
    journal.write_bytes(b"{}")
    with pytest.raises(DomainError):
        step.begin(until=time.time() + .3)                  # passes during the pause
    assert busy.calls == 2 and step.r.status()["phase"] is None
