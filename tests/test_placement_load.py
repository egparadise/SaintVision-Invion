"""No network or services. Synthetic observations never qualify as field evidence."""
from datetime import timedelta
from decimal import Decimal
import json
import threading
import time
from types import SimpleNamespace

import pytest

from inv import placement
from inv.scheduler import Candidate, Request, place
from tools import placement_load as load
from tools import placement_field_probe as field
from test_run_five_node_release_load import reduced_manifest


def setup():
    m = reduced_manifest()
    m["rungs"] = [2]
    m["windows"] = {"evidence": {"start": "2020-01-01T00:00:00Z", "end": "2099-01-01T00:00:00Z"},
                    "cancellation": {"start": "2099-01-01T00:00:00Z", "end": "2099-01-02T00:00:00Z"}}
    m["placement"] = dict(tenantId="tenant", projectId="project", images={"api": "a" * 64},
                          model=dict(modelId="m", modelVersion="v", workload=dict(
                              tenantId="tenant", projectId="project",
                              resources=dict(load.RESOURCES, minVramBytes=0))))
    return m


class Fixture:
    workers = ["node1", "node2", "node3", "node4"]
    colocated = "other"
    backup = {}
    failure = False
    alarm = False
    lost = False

    def __init__(self):
        self.arrivals = None
        self.records = {}
        self.responses = {}
        self.active = set()
        self.lock = threading.Lock()

    def health(self):
        if self.alarm and self.active:
            raise load.plan.ManifestError("health stop")

    def preflight(self):
        return "a" * 40, {"api": "a" * 64}

    def resource_usage(self, node):
        count = sum(self.records[r]["placement"]["nodeId"] == node for r in self.active)
        return dict(nodeId=node, source="execution-kernel", resources=[
            dict(kind=k, resourceId=k, offered=amount * 16, measured=True,
                 capacity=amount * 16, reserved=amount * count)
            for k, amount in (("cpu", 100), ("memory", 134217728))])

    def prepare_model_run(self, body, *, idempotency_key):
        assert body["nodeIds"] == self.workers and "targetNodeId" not in body["workload"]
        if self.arrivals is not None:
            self.arrivals.wait(timeout=30)
        with self.lock:
            run = str(len(self.records))
            at = load.now()
            candidates = [Candidate(n, "online", at, 400, 536870912, (), 0, None,
                                    Decimal(0 if j == int(run) % 4 else "0.1"),
                                    clock_skew_seconds=Decimal(0)) for j, n in enumerate(self.workers)]
            request = Request(100, 134217728)
            snapshot = "a" * 64
            explain = place(request, candidates, now=at, snapshot_id=snapshot, policy_version="p")
            record = placement._scheduler_record(request, candidates, at, snapshot, "p")
            leases = [dict(runId=run, fencingToken=run, expiresAt=(at + timedelta(minutes=1)).isoformat())]
            self.records[run] = dict(placement=explain, leases=leases, **record)
            self.active.add(run)
            result = dict(run=dict(runId=run, version=1), nodeId=explain["nodeId"],
                          leases=leases, snapshotId=snapshot)
            self.responses[idempotency_key] = result
        time.sleep(0.02)
        if self.failure:
            raise load.ApiError(503)
        return result

    def events(self, ids):
        return self.records

    def unused(self, keys):
        # An early synthetic response must not finish before the last simulated
        # client has entered prepare on a busy CI runner. Real HTTP is untouched.
        self.arrivals = threading.Barrier(len(keys))
        assert not self.responses.keys() & set(keys)

    def lookup(self, key):
        return self.responses.get(key)

    def idle(self):
        assert not self.active

    def run(self, run):
        return dict(state="planned" if run in self.active else "cancelled", resourceReleasePending=run in self.active)

    def cancel(self, run, version, *, idempotency_key):
        if self.lost:
            raise RuntimeError
        self.active.remove(run)
        return dict(resourceReleasePending=False)


def trial(tmp_path, f):
    return load.drive(f, f, setup(), tmp_path / "trial", load.now() + timedelta(minutes=3),
                      threading.Event())


@pytest.mark.parametrize("fault", ["none", "alarm", "failure", "lost"])
def test_trial(tmp_path, fault):
    f = Fixture()
    setattr(f, fault, True)
    result = trial(tmp_path, f)
    assert result["status"] == "UNMEASURED"
    assert not (tmp_path / "trial/placement-axis.json").exists()
    rows = json.loads((tmp_path / "trial/1/measurements.json").read_text())["raw"]
    assert len(rows["requests"]) == 2
    if fault == "none":
        assert not rows["interruptions"] and result["observedCandidates"] == 4
    if fault == "failure":
        assert any(r["error"] == "HTTP_503" for r in rows["requests"])
    if fault == "alarm":
        assert rows["interruptions"]
    assert bool(result["residue"]) == bool(f.active) == (fault == "lost")
    if fault == "lost":
        f.lost = False
        intent = tmp_path / "trial/1/intent.json"
        original = json.loads(intent.read_text())
        load.save(intent, dict(original, keys=["unrelated"]))
        with pytest.raises(load.plan.ManifestError, match="keys differ"):
            load.recover(f, f, setup(), tmp_path / "trial")
        assert f.active
        load.save(intent, original)
        report = load.recover(f, f, setup(), tmp_path / "trial")
        assert not report["residue"] and not f.active


def test_limits_and_no_approval(tmp_path, monkeypatch):
    m = setup()
    f = Fixture()
    args = SimpleNamespace(confirm_run=m["runId"], approval_file=tmp_path / "missing",
                           approval_public_key=tmp_path / "key")
    assert load.run(m, args)["status"] == "UNMEASURED"
    args.confirm_run = None
    assert load.run(m, args)["status"] == "UNMEASURED"
    f.workers = f.workers[:3]
    with pytest.raises(load.plan.ManifestError):
        trial(tmp_path, f)
    assert not f.active
    probe = object.__new__(field.FieldProbe)
    probe.manifest = m
    monkeypatch.setattr(field, "checkout", lambda: ("b" * 40, "a" * 40))
    with pytest.raises(load.plan.ManifestError, match="different commit"):
        probe.preflight()
    with pytest.raises(load.plan.ManifestError):
        field.check_release(dict(schemaVersion="role-release-inspection-result:1", status="DIFFERS"), m)


def test_event_size_bound_and_old_event(monkeypatch):
    monkeypatch.setattr(placement, "MAX_SCHEDULER_INPUT_BYTES", 1)
    data = placement._scheduler_record(Request(100, 134217728), [], load.now(), "s", "p")
    assert data == dict(schedulerInput=None, schedulerInputSha256=None, schedulerInputUnavailable="size_limit")
    assert not {"placement": {}}.get("schedulerInput")


def test_independent_input_reader(tmp_path):
    verifier = pytest.importorskip("tools.ac11_field_input")
    f = Fixture()
    trial(tmp_path, f)
    data = json.loads((tmp_path / "trial/1/measurements.json").read_text())
    nodes = {f"worker{i}": field.node_hash(n) for i, n in enumerate(f.workers, 1)}
    measured = verifier.placement(data["raw"], 10**9, nodes, load.plan._time(data["startedAt"]))
    assert measured["concurrency"] == 2 and measured["determinismMismatchCount"] == 0
    assert measured["reservationOverflowCount"] == 0


def test_full_ladder_exports_only_final_wave(tmp_path):
    f = Fixture()
    m = setup()
    m.update(rungs=[20, 35, 50], waves=3)
    result = load.drive(f, f, m, tmp_path / "complete", load.now() + timedelta(minutes=5),
                        threading.Event())
    assert result["status"] == "COLLECTED" and not result["executionMeasured"], result
    assert len(f.records) == 315 and not f.active
    axis = json.loads((tmp_path / "complete/placement-axis.json").read_text())
    assert len(axis["raw"]["requests"]) == 50 and not axis["residue"]
    assert len(list((tmp_path / "complete").glob("*/request-*.json"))) == 315
    assert all(r["schedulerInput"] for r in axis["raw"]["requests"])


def test_memory_wal_and_observation_fail_closed(tmp_path):
    from test_run_five_node_release_load import FakeAdapter

    probe = object.__new__(field.FieldProbe)
    probe.manifest = m = setup()
    probe.folder = tmp_path
    stamp = load.now()
    times = dict(runId=m["runId"], observedAt=stamp.isoformat(),
                 validUntil=(stamp + timedelta(seconds=60)).isoformat())
    wal = dict(at=times["observedAt"], state="on", alarms=[], dataDiskFreeBytes=4096,
               dataDiskFloorBytes=1024, archiveDiskFreeBytes=4096, missingAfterBackup=0,
               lastArchived="example", newestBackup={"encryptedBytes": 1024})
    data = dict(FakeAdapter(m).preflight(m), **times, pitr=wal)
    load.save(tmp_path / "health.json", data)
    for free, duration, ok in [(512, 0, True), (255, 0, False), (511, 30, False), (511, 29, True)]:
        load.save(tmp_path / "pc5.json", dict(times, pc5MemoryFreeMiB=free,
                                              pc5MemoryBelow512Seconds=duration))
        if ok:
            probe.health()
        else:
            with pytest.raises(load.plan.ManifestError):
                probe.health()
    for value in (1, None, False):
        wal["missingAfterBackup"] = value
        load.save(tmp_path / "health.json", data)
        with pytest.raises(load.plan.ManifestError):
            probe.health()

@pytest.mark.parametrize("offset", [-1, 0, 1])
def test_evidence_window_stops_admission_and_preserves_cleanup(monkeypatch, tmp_path, offset):
    m = setup()
    f = Fixture()
    start = load.plan._time(m["windows"]["evidence"]["start"])
    end = load.plan._time(m["windows"]["evidence"]["end"])
    clock = {-1: start - timedelta(seconds=1), 0: end, 1: end - timedelta(seconds=1)}
    monkeypatch.setattr(load, "now", lambda: end if f.active else clock[offset])
    if offset <= 0:
        with pytest.raises(load.plan.ManifestError, match="window"):
            load.drive(f, f, m, tmp_path / "blocked", end + timedelta(hours=1), threading.Event())
        assert not f.records
    else:
        report = load.drive(f, f, m, tmp_path / "stopped", end + timedelta(hours=1), threading.Event())
        assert report["status"] == "UNMEASURED" and report["interruptions"]
        assert f.records and not f.active
        assert not (tmp_path / "stopped/placement-axis.json").exists()


def test_signed_cli_signal_cleans_without_axis(tmp_path, monkeypatch):
    import base64
    import signal
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
    from tools import five_node_http_adapter as http

    key = Ed25519PrivateKey.generate()
    pub = tmp_path / "key.pub"
    pub.write_bytes(key.public_key().public_bytes_raw())
    m = setup()
    m["placement"]["origin"] = "https://trial.invalid"
    manifest = tmp_path / "manifest.json"
    load.save(manifest, m)
    approval = tmp_path / "approval.json"
    times = dict(approvedBy="trial", approvedAt="2020-01-01T00:00:00Z",
                 expiresAt="2099-01-01T00:00:00Z", sourceSha=m["sourceSha"])

    def sign(path, schema, data):
        signature = base64.b64encode(key.sign(load.plan._canonical(data))).decode()
        load.save(path, dict(schemaVersion=schema, payload=data, signature=signature))

    sign(approval, load.plan.APPROVAL_SCHEMA, dict(
        times, runId=m["runId"], manifestSha256=load.plan._digest(m), windows=m["windows"],
        deviceIds=[d["deviceId"] for d in m["devices"]], requestBudget=load.plan._request_budget(m)))
    sign(tmp_path / "http-approval.json", http.APPROVAL_SCHEMA, dict(
        times, tenantId="tenant", projectId="project", dataClass="synthetic",
        allowedBaseUrls=[m["placement"]["origin"]]))
    output = tmp_path / "result.json"
    journal = tmp_path / "journal"
    args = ["--manifest", str(manifest), "--output", str(output), "--placement-field", str(tmp_path)]
    assert load.plan.main(args) == 3
    assert json.loads(output.read_text())["reason"] == "PLAN_ONLY"
    args += ["--execute", "--journal", str(journal), "--approval-file", str(approval),
             "--approval-public-key", str(pub)]
    assert load.plan.main(args) == 3 and not journal.exists()
    f = Fixture()

    def stop_when_active():
        if f.active:
            signal.raise_signal(signal.SIGINT)

    f.health = stop_when_active
    monkeypatch.setattr(load, "FieldProbe", lambda *_: f)
    for method in ("resource_usage", "prepare_model_run", "run", "cancel"):
        monkeypatch.setattr(load.ApprovedHttpAdapter, method, getattr(f, method))
    previous = signal.getsignal(signal.SIGINT)
    assert load.plan.main(args + ["--confirm-run", m["runId"]]) == 3
    assert signal.getsignal(signal.SIGINT) == previous
    result = json.loads(output.read_text())
    assert result["interruptions"] and result["residue"] == []
    assert len(f.records) == 2 and not f.active and not (journal / "placement-axis.json").exists()
