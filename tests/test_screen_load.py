"""Offline boundaries for the separately approved ten-running screen observer."""
import json
from types import SimpleNamespace

import pytest

from tools import screen_load as screen
from test_run_five_node_release_load import reduced_manifest


@pytest.mark.parametrize("delta", [0, .01])
def test_reference_nearest_rank_is_not_acceptance(delta):
    expected = {kind: 20 for kind in screen.TARGETS}
    rows = [dict(kind=kind, referenceMs=limit + delta + i - 18)
            for kind, limit in screen.TARGETS.items() for i in range(20)]
    result = screen.summarize(rows, expected, True)
    assert [r["targetMs"] for r in result.values()] == [300, 200, 5000]
    for kind, metric in result.items():
        assert metric["referenceP95Ms"] == metric["targetMs"] + delta
        assert metric["p95Ms"] == metric["referenceP95Ms"]
        assert metric["status"] == ("TARGET_EXCEEDED" if delta else "MEETS_TARGET")
    assert all(r["status"] == "UNMEASURED" for r in screen.summarize(rows, expected, False).values())
    del rows[0]["referenceMs"]
    assert screen.summarize(rows, expected, True)["read"]["status"] == "UNMEASURED"


@pytest.mark.parametrize("value", [-1, float("inf"), float("nan")])
def test_bad_clock_samples(value):
    with pytest.raises(screen.plan.ManifestError):
        screen.summarize([dict(kind="read", referenceMs=value)], dict.fromkeys(screen.TARGETS, 1), True)


def test_replayed_state_never_triggers_ready():
    seq = iter([7, 8])
    probe = SimpleNamespace(server_ms=lambda: 90,
                            event=lambda rid: dict(state="draft", sequence=next(seq)))
    http = SimpleNamespace(tokens=SimpleNamespace(current=lambda: "synthetic"))
    page = SimpleNamespace(evaluate=lambda *_: 100)
    with pytest.raises(screen.plan.ManifestError, match="premature"):
        screen.observe_event(page, probe, http, "/", "draft", lambda: None, pytest.fail, 0)


def test_no_screen_approval_never_enters_general_load(tmp_path, monkeypatch):
    manifest = tmp_path/"manifest.json"
    output = tmp_path/"result.json"
    journal = tmp_path/"journal"
    source = reduced_manifest()
    source["screen"] = {}
    manifest.write_text(json.dumps(source))
    monkeypatch.setattr(screen.plan, "execute", lambda *_a, **_kw: pytest.fail("unexpected execution"))
    args = ["--manifest", str(manifest), "--output", str(output)]
    assert screen.plan.main(args) == 3
    assert json.loads(output.read_text())["reason"] == "PLAN_ONLY"
    args.extend(["--execute", "--approval-file", str(tmp_path/"missing"),
                 "--approval-public-key", str(tmp_path/"pub"), "--journal", str(journal),
                 "--confirm-run", source["runId"]])
    for mode in ([], ["--screen-field", str(tmp_path)],
                 ["--screen-field", str(tmp_path), "--placement-field", str(tmp_path)]):
        assert screen.plan.main(args + mode) == 3
        assert json.loads(output.read_text())["status"] == "UNMEASURED"
        assert not journal.exists()


@pytest.mark.parametrize("ticks,expected", [([10, 32], {"policyDurationNs":22}),
                                            ([32, 10], {}), ([None, 2], {}), ([1, None], {})])
def test_timing_does_not_change_policy(monkeypatch, ticks, expected):
    from inv import workspace_start as start
    def tick():
        value = ticks.pop(0)
        if value is None:
            raise RuntimeError()
        return value
    monkeypatch.setattr(start, "perf_counter_ns", tick)
    decision = object()
    def decide(actor, workload, *, for_approval):
        assert for_approval
        return decision
    assert start._prepare_policy(SimpleNamespace(policy=decide), None, {}) == (decision, expected)
    def deny(*a, **kw):
        raise PermissionError("denied")
    with pytest.raises(PermissionError, match="denied"):
        start._prepare_policy(SimpleNamespace(policy=deny), None, {})


@pytest.mark.parametrize("bad", [None, "execution_sessions", "execution_deliveries", "tool_claims", "resource_leases", "expired_lease"])
def test_unrelated_even_terminal_work_blocks(bad):
    probe = object.__new__(screen.Observation)
    probe.workers, probe.colocated, probe.tenant = list("abcd"), "e", "tenant"
    rows = [dict(run_id=i, node_id="abcd"[i%4], command_id=i, lease_id=i, valid=True) for i in range(10)]
    def execute(sql, args):
        result = rows.copy()
        if "inv.nodes" in sql:
            result = [dict(node_id=n) for n in "abcde"]
        elif bad == "expired_lease" and "inv.resource_leases" in sql:
            result[0] = dict(result[0], valid=False)
        elif bad and "inv."+bad in sql and "allocations" not in sql:
            result.append(dict(rows[0], command_id=99, lease_id=99))
        return SimpleNamespace(fetchall=lambda: result)
    conn = SimpleNamespace(execute=execute)
    if not bad:
        probe.check_commands(conn, rows)
    else:
        with pytest.raises(screen.plan.ManifestError):
            probe.check_commands(conn, rows)


@pytest.mark.parametrize("value", [None, True, -1, 0, "55", 200000000])
def test_live_policy_only(monkeypatch, value):
    rows = {"p": dict(state="draft", event_id=None)}
    probe = SimpleNamespace(manifest={"screen":{"policyRuns":["p"]}}, running=lambda:None,
                            decisions=lambda:rows)
    monkeypatch.setattr(screen, "policy_ready", lambda: rows["p"].update(
        state="cancelled",event_id="event",duration=value))
    samples = []
    screen.observe_policy(probe, lambda:None, samples.append)
    assert samples[0].get("referenceMs") == (200 if value == 200000000 else None)


@pytest.mark.parametrize("change", ["valid", "validated", "skip", "serverTime", "occurredAt", "connectedAt"])
def test_matching_cancel_and_calibrated_elapsed(change):
    from datetime import datetime, timezone
    created = datetime.fromtimestamp(12, timezone.utc)
    item = dict(id="e", received=4500, opening=1010, opened=1020, sequence=2,
                occurredAt=created.isoformat(), connectedAt="2020-01-01T00:00:00Z",
                serverTime="2020-01-01T00:00:03Z")
    if change in item:
        item[change] = None
    if change == "skip":
        item["sequence"] = 3
    events = dict(state="cancelled", event_type="inv.run.state_changed", sequence=item["sequence"],
                  event_state="validated" if change == "validated" else "cancelled", created_at=created)
    ticks = iter([1000, 1000, None, item, 5000, 5000])
    db = iter([10000, 14000])
    probe = SimpleNamespace(server_ms=lambda:next(db), running=lambda:None,
        event=lambda rid,*args: events if args else dict(state="draft", sequence=1))
    args = (SimpleNamespace(evaluate=lambda *_:next(ticks)), probe,
            SimpleNamespace(tokens=SimpleNamespace(current=lambda:"test")), "/", "d",
            lambda:None, lambda i:None, 0)
    if change in ("validated","skip"):
        with pytest.raises(screen.plan.ManifestError, match="wrong event"):
            screen.observe_event(*args)
    else:
        assert screen.observe_event(*args).get("referenceMs") == (1500 if change=="valid" else None)



@pytest.fixture
def drafts(tmp_path, monkeypatch):
    from contextlib import nullcontext
    from inv.ids import new_id
    from uuid import uuid4
    # Only the disk primitive is replaced on Windows. The Linux trial uses fsync and flock.
    monkeypatch.setattr(screen, "private", lambda p: p)
    monkeypatch.setattr(screen, "persist", lambda p, v: p.write_bytes(screen.plan._canonical(v)))
    tenant, project, epoch = str(uuid4()), new_id("prj"), str(uuid4())
    manifest = dict(screen=dict(drafts=dict(operator="actor", epoch=epoch, eventCount=1, bodySha256=screen.plan._digest({})),
                                eventRuns=[], policyRuns=[]), sourceSha="a"*40)
    db, states, cancelled, prepared = {}, {}, [], {}
    def query(sql, params=None):
        if "workspace.start.prepare" in sql:
            assert params[:2] == (tenant, project)
            return SimpleNamespace(fetchone=lambda:prepared.get(params[2]))
        if "control_epoch" in sql:
            return SimpleNamespace(fetchone=lambda:dict(epoch=epoch))
        assert params[:2] == (tenant, project) and "api.run.create" in sql
        return SimpleNamespace(fetchall=lambda:[db[k] for k in params[2] if k in db])
    probe = SimpleNamespace(tenant=tenant, project=project, manifest=manifest, running=lambda:None,
                            reader=lambda:nullcontext(SimpleNamespace(execute=query)))
    def create(key):
        progress = json.loads((tmp_path/"progress.json").read_bytes())
        assert progress["attempted"] == len(db)+1 and (tmp_path/"intent.json").is_file()
        rid = new_id("run")
        row = dict(tenantId=tenant, projectId=project, runId=rid, version=1, state="draft", attempt=0)
        db[key] = dict(key=key, request_hash=batch.request_hash, response=row)
        states[rid] = dict(row, resourceReleasePending=False)
        return row
    def cancel(rid, version, idempotency_key):
        assert version == states[rid]["version"]
        cancelled.append(rid)
        states[rid]["state"] = "cancelled"
    http = SimpleNamespace(base_url="https://example.invalid", screen_create=create,
                           run=lambda rid:states[rid], cancel=cancel)
    batch = screen.DraftBatch(manifest, tmp_path, http, probe)
    batch.lock_connection = SimpleNamespace(execute=lambda sql:None)
    batch.begin()
    batch.body = {}
    def prepare(rid, data, key):
        from inv.approvals import digest
        states[rid].update(state="awaiting_approval",version=4)
        response = dict(run=states[rid].copy(),startId=data["startId"])
        prepared[key] = dict(request_hash=digest(dict(subject="actor",epoch=epoch,payload=dict(runId=rid,**data))),
                             response=response)
        return response
    return SimpleNamespace(batch=batch, db=db, states=states, cancelled=cancelled, create=create,
                           prepare=prepare, prepared=prepared)


@pytest.mark.parametrize("lost", [False, True])
def test_creation_interrupt_uses_only_scoped_ledger(drafts, lost):
    b = drafts.batch
    def interrupt(key):
        if lost:
            drafts.create(key)
        raise KeyboardInterrupt
    b.http.screen_create = interrupt
    with pytest.raises(KeyboardInterrupt):
        b.create(lambda:None)
    (b.journal/"drafts.json").write_text('{"runId":"unrelated"}')
    assert b.clean()["unconfirmed"] == ([] if lost else [0])
    assert drafts.cancelled == list(drafts.states)
    assert b.clean()["unconfirmed"] == ([] if lost else [0])
    assert drafts.cancelled == list(drafts.states)


@pytest.mark.parametrize("bad", ["actor", "projectId", "tenantId", "intent", "other_state", "pending"])
def test_clean_refuses_mismatch_or_unreturned(drafts, bad):
    b = drafts.batch
    b.checkpoint("creating", 1)
    row = drafts.create(b.keys[0])
    if bad == "actor":
        drafts.db[b.keys[0]]["request_hash"] = "0"*64
    elif bad == "intent":
        (b.journal/"intent.json").write_text("{}")
    elif bad in ("pending","other_state"):
        drafts.states[row["runId"]].update(state="cancelled" if bad=="pending" else "running",
                                           resourceReleasePending=True)
        assert b.clean()["unconfirmed"] == [0]
        assert not drafts.cancelled
        return
    else:
        row[bad] = "other"
    with pytest.raises(screen.plan.ManifestError):
        b.clean()
    assert not drafts.cancelled


def test_prepare_expiry_stops_then_clean_only(drafts):
    b = drafts.batch
    b.create(lambda:None)
    called = []
    def prepare(rid, data, key):
        called.append(key)
        return drafts.prepare(rid, data, key)
    b.http.screen_prepare = prepare
    def guard():
        if called:
            raise screen.plan.ManifestError("expired")
    with pytest.raises(screen.plan.ManifestError, match="expired"):
        b.prepare(guard)
    assert len(called)==1 and len(drafts.cancelled)==1
    assert b.clean()["unconfirmed"] == [] and len(drafts.cancelled)==31


def test_expired_http_approval_is_only_for_reconciliation(tmp_path):
    from test_five_node_http_adapter import approval
    from tools.five_node_http_adapter import ApprovalError
    path = approval(tmp_path, 1234, expiresAt="2021-01-01T00:00:00Z")
    args = dict(approval_path=path, approval_public_key=tmp_path/"approval.pub",
                source_sha="a"*40, project_id="project", tenant_id="tenant",
                base_url="http://127.0.0.1:1234", token_provider=lambda:pytest.fail("unexpected token"))
    with pytest.raises(ApprovalError):
        screen.ApprovedHttpAdapter(**args)
    adapter = screen.ApprovedHttpAdapter(**args, cleanup_only=True)
    for op in ("screen_create","screen_prepare","create_run","prepare_model_run"):
        with pytest.raises(ApprovalError):
            adapter._approval_for_operation(op)
    for op in ("session","run","cancel"):
        adapter._approval_for_operation(op)



@pytest.mark.parametrize("isolated", [True, False])
def test_approved_checkout_without_pythonpath(tmp_path, isolated):
    import os
    import subprocess
    import sys
    from pathlib import Path
    root = Path(screen.plan.__file__).resolve().parents[1]
    fake = tmp_path/"inv"
    fake.mkdir()
    (fake/"__init__.py").write_text("raise RuntimeError('unapproved import')")
    script = """
import runpy,sys
from pathlib import Path
sys.path.insert(0,sys.argv[1])
sys.path.insert(0,sys.argv[2])
import tools.run_five_node_release_load as plan
plan.screen_contracts()
from inv import contracts
assert Path(contracts.__file__).resolve()==Path(sys.argv[1])/'services/control-plane/src/inv/contracts.py'
"""
    cmd = [sys.executable, *(["-I"] if isolated else []), "-B", "-c", script, str(root), str(tmp_path)]
    subprocess.run(cmd, cwd=tmp_path, env=dict(os.environ,PYTHONPATH=""), check=True)


def test_contract_lookup_failure_is_fixed_before_any_write(tmp_path, monkeypatch, capsys):
    m = tmp_path/"m.json"
    m.write_text('{"screen":{}}')
    def unavailable():
        raise ImportError("do-not-print-raw-error")
    monkeypatch.setattr(screen.plan, "screen_contracts", unavailable)
    monkeypatch.setattr(screen, "run", lambda *_:pytest.fail("unexpected operation"))
    assert screen.plan.main(["--manifest",str(m),"--output",str(tmp_path/"summary.json"),
        "--execute","--approval-file","x","--approval-public-key","p","--journal","j",
        "--screen-field",str(tmp_path),"--screen-drafts","prepare"]) == 3
    text=capsys.readouterr().out
    assert "APPROVED_INV_CONTRACTS_UNAVAILABLE" in text and "do-not-print" not in text


@pytest.mark.parametrize("change", ["event", "draft", "missing", "hash", "startId", "runId", "version", "body", "valid"])
def test_recovery_only_cancels_owned_version(drafts, change):
    b = drafts.batch
    b.create(lambda:None)
    index = 30 if change == "event" else 0
    key = b.keys[index]
    run = drafts.db[key]["response"]
    rid = run["runId"]
    if change == "draft":
        drafts.states[rid]["version"] = 9
    elif change in ("event", "missing"):
        drafts.states[rid].update(state="awaiting_approval",version=4)
    else:
        reply = drafts.prepare(rid,b.preparation(key,run),"prepare-"+key)
        if change == "hash":
            drafts.prepared["prepare-"+key]["request_hash"] = "0"*64
        if change == "startId":
            reply["startId"] = "other"
        if change in ("runId", "version"):
            reply["run"][change] = "other"
        if change == "body":
            b.body = {"stepId":"other"}
    result = b.clean()
    assert result["unconfirmed"] == ([] if change=="valid" else [index])
    assert (rid in drafts.cancelled) == (change=="valid")


def test_shared_signature_lock_across_folders(drafts,tmp_path):
    from contextlib import contextmanager
    held = set()
    @contextmanager
    def reader():
        def query(sql, params):
            assert "pg_try_advisory_xact_lock" in sql
            acquired = params not in held
            if acquired:
                held.add(params)
                mine.append(params)
            return SimpleNamespace(fetchone=lambda:dict(acquired=acquired))
        mine = []
        try:
            yield SimpleNamespace(execute=query)
        finally:
            held.difference_update(mine)
    batch=drafts.batch
    batch.probe.reader=reader
    other=screen.DraftBatch(batch.probe.manifest,tmp_path/"elsewhere",batch.http,batch.probe)
    with pytest.raises(screen.plan.ManifestError, match="missing signature lock"):
        other.begin()
    with batch.exclusive():
        with pytest.raises(screen.plan.ManifestError, match="already active"):
            with other.exclusive():
                pytest.fail("second entry")
    with other.exclusive():
        assert len(held)==1

@pytest.mark.parametrize("case", [
    "ack", "expired", "late", "withdrawn", "node", "instance", "epoch", "gap", "missing", "timeout",
])
def test_renewal_observation_requires_same_ten_confirmed_before_deadline(monkeypatch, case):
    probe = object.__new__(screen.Observation)
    probe.manifest = {"screen": {"drafts": {"epoch": "epoch"}}}
    probe.tenant, probe.project, probe.workers = "tenant", "project", list("abcd")
    ids = list(range(10))
    rows = [dict(run_id=i, node_id="abcd"[i % 4], command_id=i, container_id=i, instance_id=i,
                 recovery_epoch="epoch", last_sequence=1, acked_sequence=1, observed=10,
                 last_not_after=20, prior_bound=20) for i in ids]
    samples = []
    def execute(sql, args=()):
        if "inv.execution_sessions" not in sql:
            return
        samples.append(1)
        result = [r.copy() for r in rows]
        if len(samples) == 1:
            return SimpleNamespace(fetchall=lambda: result)
        first = result[0]
        first.update(last_sequence=2, last_not_after=40, observed=20 if case == "expired" else 11)
        if case == "gap":
            first.update(last_sequence=3)
        if len(samples) >= 3 and case != "missing":
            first.update(acked_sequence=2)
            if case == "late":
                first.update(observed=20)
            elif case == "withdrawn":
                result.pop()
            elif case == "node":
                first.update(node_id="b")
            elif case == "instance":
                first.update(instance_id=99)
            elif case == "epoch":
                first.update(recovery_epoch="other")
        return SimpleNamespace(fetchall=lambda: result)

    conn = SimpleNamespace(execute=execute)
    tick = [0]
    monkeypatch.setattr(screen, "time", SimpleNamespace(
        monotonic=lambda: tick[0], sleep=lambda t: tick.__setitem__(0, tick[0]+(2 if case == "timeout" else 0))))
    probe.confirm_running(conn, ids)
    if case == "ack":
        assert probe.confirm_running(conn, ids)[0]["acked_sequence"] == 2
        assert len(samples) == 3
    else:
        with pytest.raises(screen.plan.ManifestError):
            probe.confirm_running(conn, ids)
        assert len(samples) == {"gap": 2, "expired": 2, "timeout": 2, "missing": 22}.get(case, 3)
