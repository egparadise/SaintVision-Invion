"""Synthetic field receipts only. No operator keys, hardware or release acceptance."""
import json
from pathlib import Path
from types import SimpleNamespace

import pytest
from cryptography.exceptions import InvalidSignature

from tools import ac11_field_input as field
import test_aggregate_ac11_evidence as base
import test_import_ac11_accessibility_evidence as human
from test_run_ac11_exact_sha_aggregate import zip_bytes, json_bytes

SHA, NOW = base.SOURCE, human.NOW
START, END = "2026-09-01T00:00:00Z", "2026-09-28T02:00:00Z"
EXPIRES = "2026-11-01T00:00:00Z"
IMAGE = {"worker": "1" * 64}
NODES = {key: field.digest(key.encode()) for i, key in enumerate("worker1 worker2 worker3 worker4 colocated".split())}
REV = "d" * 64


def scheduler_input():
    return dict(request=dict(cpu_millis=1, memory_bytes=1, gpu_count=0, min_vram_bytes=0,
                             required_bytes=0, max_host_load="0.4", runtime="container"),
                candidates=[dict(node_id="worker1", status="online", observed_at=START, cpu_millis=60,
                                 memory_bytes=60, gpu_devices=[], local_bytes=0, bandwidth_bps=None,
                                 host_load="0.2", allowed=True, runtime="container", cache="0",
                                 reliability="1", thermal="0", cost="0", clock_skew_seconds="0")],
                now="2026-09-01T00:00:01Z", snapshot_id=REV, policy_version="synthetic")


def load():
    return dict(sourceHeadSha=SHA, images=IMAGE, interruptions=[],
                workers={k: {"capacity": dict(cpuMillis=60, memoryBytes=60, gpuCount=0),
                             "reserved": dict(cpuMillis=1, memoryBytes=1, gpuCount=0)} for k in list(NODES)[:4]},
                requests=[dict(requestIndex=i, status="success", error=None, startUs=i, endUs=i + 2000000,
                               decision="worker1", snapshotId=REV, schedulerInput=scheduler_input(),
                               schedulerInputSha256=field.gate._canonical_sha256(scheduler_input()),
                               resources=dict(cpuMillis=1, memoryBytes=1, gpuCount=0)) for i in range(50)])


def pitr():
    def restore(day):
        t = f"2026-09-{day:02d}T00:"
        return dict(restoredThrough=t + "00:00Z", incident=t + "15:00Z", ready=t + "45:00Z",
                    expected=REV, observed=REV)

    return dict(smokes=[restore(2), restore(9)], deleted=[], residue=[],
                archive=[{"from": "2026-08-01T00:00:00Z", "through": END, "sha256": REV, "observedSha256": REV}],
                faults={k: dict(restore(i + 12), sourceExit=int("SILENT" not in k), verifierExit=1)
                        for i, k in enumerate(field.FAULTS)})


def trials(n):
    return [dict(kind=kind, worker=worker, trial=i, lastSignal=START, detected="2026-09-01T00:01:00Z",
                 staleWrites=0, expected=REV, observed=REV, restoredAt=END)
            for kind in ("disk", "power", "network") for worker in list(NODES)[:4] for i in range(1, n + 1)]


class Git(base.FakeGit):
    def show(self, commit, path):
        if path == field.gate.ALLOWLIST_REPO_PATH:
            return json.dumps(base.APPROVED_ALLOWLIST)
        if path != field.gate.TARGET_REGISTRY_PATH:
            return super().show(commit, path)
        registry = json.loads(super().show(commit, path))
        actual = json.loads((field.gate.ROOT / path).read_text(encoding="utf8"))
        for row in registry["targets"]:
            axis = row["axis"]
            if axis in (field.LOAD, field.PITR, field.ACCESS):
                registered = next(t for t in actual["targets"] if t["axis"] == axis)
                row.update({k: registered[k] for k in ("targetId", "criteria", "requiredEnvironment")})
            if axis == field.RECOVERY:
                row["criteria"] = {k: {"operator": "eq", "value": v} for k, v in
                                   dict(trialCount=60, maxDetectionSeconds=60, staleWriteCount=0,
                                        powerRecoveryCount=20, diskRecoveryCount=20, networkRecoveryCount=20).items()}
        return json.dumps(registry)


@pytest.fixture
def field_sample(tmp_path, monkeypatch):
    git = Git()
    monkeypatch.setattr(field.gate, "rls_table_census", lambda: frozenset(base.ANCHOR_TABLES))
    monkeypatch.setattr(field, "RECOVERY_TRIALS", 60)
    monkeypatch.setitem(field.TARGETS, field.RECOVERY, "target-" + field.RECOVERY)
    policy = dict(inventoryRevision=REV, nodes=NODES, approvedAt=START, images=IMAGE)
    axes = {}
    targets = json.loads(git.show(SHA, field.gate.TARGET_REGISTRY_PATH))["targets"]
    for axis in field.FIELD:
        target = next(t for t in targets if t["targetId"] == field.TARGETS[axis])
        axes[axis] = dict(sourceHeadSha=SHA, checkoutTreeSha=base.TREE, cleanCheckout=True,
                          sourceRunId=axis, inventoryRevision=REV, nodes=NODES.copy(), residue=[],
                          environment=dict(target["requiredEnvironment"], comparableGroup=REV),
                          startedAt=START, finishedAt=END)
    axes[field.LOAD]["raw"] = load()
    axes[field.PITR]["raw"] = pitr()
    axes[field.RECOVERY]["raw"] = {"trials": trials(5)}
    report = dict(axes[field.SOAK], runPurpose="s11-ac11-composite-long-soak", artifactExpiresAt=EXPIRES,
                  cleanup={"residueCount": 0})
    for name in ("samples", "progress"):
        (tmp_path / (name + ".jsonl")).write_bytes(b"synthetic")
    axes[field.SOAK]["raw"] = dict(report=report, storage={}, hosted={"artifactExpiresAt": EXPIRES},
                                   samplesSha256=field.digest(b"synthetic"), progressSha256=field.digest(b"synthetic"))
    bundle = dict(axes=axes, signedAt="2026-10-02T00:50:00Z", expiresAt=EXPIRES)

    def rows():
        return field.field_rows(tmp_path, policy, bundle, SHA, git, field.digest(json_bytes(bundle)), NOW)

    return SimpleNamespace(axes=axes, policy=policy, bundle=bundle, git=git, rows=rows)


@pytest.fixture
def sample(field_sample, monkeypatch):
    # Lightweight mutation tests. The signed-window test below uses the real importer.
    monkeypatch.setattr(field.soak, "import_report", lambda *args, **kwargs: base.envelope(field.SOAK))
    return field_sample


@pytest.mark.parametrize("axis", field.FIELD)
@pytest.mark.parametrize("mutation", ["absent", "other-sha", "other-inventory", "summary", "duplicate-run"])
def test_each_axis_is_mandatory_and_bound(sample, axis, mutation):
    row = sample.axes[axis]
    if mutation == "absent":
        del sample.axes[axis]
    elif mutation == "other-sha":
        row["sourceHeadSha"] = "b" * 40
    elif mutation == "other-inventory":
        row["nodes"]["worker4"] = REV
    elif mutation == "summary":
        row["raw"] = {"verdict": "MEASURED_PASS"}
    else:
        row["sourceRunId"] = next(k for k in field.FIELD if k != axis)
    with pytest.raises((ValueError, KeyError)):
        sample.rows()


def test_unapproved_is_closed(sample, monkeypatch):
    monkeypatch.setattr(field, "RECOVERY_TRIALS", None)
    with pytest.raises(field.Pending, match="RECOVERY"):
        sample.rows()
    monkeypatch.setattr(field, "RECOVERY_TRIALS", 12)
    assert not any(k.endswith("RecoveryCount") for k in field.recovery(
        {"trials": trials(1)}, field.utc(START), field.utc(END)))


def test_soak_samples_must_be_original(sample, tmp_path):
    (tmp_path / "samples.jsonl").write_bytes(b"changed")
    with pytest.raises(ValueError):
        sample.rows()


@pytest.mark.parametrize("change", [{"decision": "colocated"}, {"requestIndex": 1},
                                    {"endUs": 10**15}, {"status": "failure"}, {"schedulerInputSha256": REV},
                                    {"schedulerInput": None}, {"snapshotId": "1" * 64}])
def test_invalid_request(sample, change):
    sample.axes[field.LOAD]["raw"]["requests"][0].update(change)
    with pytest.raises(ValueError):
        sample.rows()


def test_actual_scheduler_decision_must_match(sample):
    sample.axes[field.LOAD]["raw"]["requests"][0]["decision"] = "worker2"
    assert sample.rows()[1]["verdict"] == "MEASURED_FAIL"


def test_raw_failures(sample):
    sample.axes[field.LOAD]["raw"]["workers"]["worker1"]["capacity"]["cpuMillis"] = 50
    sample.axes[field.PITR]["raw"]["smokes"][1]["incident"] = "2026-09-09T00:14:00Z"
    sample.axes[field.RECOVERY]["raw"]["trials"][0]["staleWrites"] = 1
    assert [r["verdict"] for r in sample.rows()[:3]] == ["MEASURED_FAIL"] * 3


def test_reject_duplicate_json_and_archive_gaps(sample):
    with pytest.raises(ValueError):
        field.read(b'{"a":1,"a":2}')
    sample.axes[field.PITR]["raw"]["archive"][0]["through"] = START
    with pytest.raises(ValueError):
        sample.rows()


def test_same_sha_before_and_after_field_import(sample):
    allowlist = base.APPROVED_ALLOWLIST
    manifest = base.manifest(allowlist)
    manifest["axes"] = [row for row in manifest["axes"] if row["axis"] not in field.FIELD]
    before = json_bytes(manifest)
    assert not field.gate.aggregate(manifest, sample.git, allowlist, NOW)["done"]
    automatic = human._import(manual=human._manual(), receipt=human._receipt())
    after = field.finish(manifest, sample.rows(), automatic, sample.git, allowlist, NOW)
    assert after["done"], [(a["axis"], a["reasons"]) for a in after["axes"] if a["verdict"] != "MEASURED_PASS"]
    assert json_bytes(manifest) == before and manifest["releaseSha"] == SHA



class SyntheticVerifier:
    """Test-only byte comparisons. No signing key or signing functionality."""
    def __init__(self, label):
        self.label = label

    def public_bytes(self, *_):
        return self.label

    def verify(self, signature, message):
        if signature != bytes.fromhex(field.digest(self.label + message)):
            raise InvalidSignature


@pytest.fixture
def signed_input(sample, tmp_path, monkeypatch):
    people = [str(field.UUID(int=n)) for n in (1, 2, 3)]
    policy = dict(sample.policy, purpose="ac11-approval-v1", sourceHeadSha=SHA, requester=people[0],
                  measurementKey="a" * 64, expiresAt=EXPIRES, oidc=dict.fromkeys(
                      ["tenant_id", "client_id", "issuer", "audience"], "synthetic"),
                  jwksSha256=field.digest(b"synthetic"))
    (tmp_path / "jwks.json").write_bytes(b"synthetic")
    raw = json_bytes(policy)
    (tmp_path / "approval.json").write_bytes(raw)
    signatures = {p: field.digest(p.encode() + b"ac11-approval-v1\0" + raw) for p in people[1:]}
    (tmp_path / "approval.signatures.json").write_bytes(json_bytes(signatures))
    monkeypatch.setattr(field, "approver", lambda person: SyntheticVerifier(person.encode()))
    monkeypatch.setattr(field, "Ed25519PublicKey", SimpleNamespace(from_public_bytes=SyntheticVerifier))
    bundle = dict(sample.bundle, purpose="ac11-measurement-v1", sourceHeadSha=SHA, hosted={},
                  approvalSha256=field.digest(raw), manual=human._manual())

    def save():
        raw = json_bytes(bundle)
        (tmp_path / "measurement.json").write_bytes(raw)
        (tmp_path / "measurement.sig").write_bytes(bytes.fromhex(field.digest(
            bytes.fromhex(policy["measurementKey"]) + b"ac11-measurement-v1\0" + raw)))

    save()
    return bundle, save


@pytest.mark.parametrize("mutation", ["expired", "wrong-key", "tampered", "single", "foreign", "unknown"])
def test_designation_and_signature_rejections(signed_input, tmp_path, mutation, monkeypatch):
    bundle, save = signed_input
    field.authenticate(tmp_path, SHA, NOW)
    if mutation == "expired":
        bundle["expiresAt"] = NOW.isoformat()
        save()
    elif mutation == "foreign":
        bundle["sourceHeadSha"] = "b" * 40
        save()
    elif mutation == "wrong-key":
        (tmp_path / "measurement.sig").write_bytes(b"x")
    elif mutation == "tampered":
        (tmp_path / "measurement.json").write_bytes(json_bytes(bundle) + b" ")
    elif mutation == "unknown":
        monkeypatch.setattr(field, "approver", lambda _: SyntheticVerifier(b"unknown"))
    else:
        (tmp_path / "approval.signatures.json").write_text('{"one":"00"}')
    with pytest.raises((ValueError, InvalidSignature)):
        field.authenticate(tmp_path, SHA, NOW)


def test_end_to_end_zip_manual_and_junit(sample, signed_input, tmp_path, monkeypatch):
    from tools import collect_release_verdict as verdict

    bundle, save = signed_input
    git = sample.git
    monkeypatch.setattr(field.gate, "RepositoryGit", lambda root: git)
    monkeypatch.setattr(git, "_run", lambda *args: SHA if args[0] == "rev-parse" else "", raising=False)
    monkeypatch.setattr(field, "datetime", SimpleNamespace(now=lambda tz: NOW))
    monkeypatch.setattr(field.access, "_token_from_stdin", lambda: "synthetic")
    monkeypatch.setattr(field.access, "verify_human_token", lambda *a, **k: human._receipt(
        jwksSha256=field.digest(b"synthetic")))
    manifest = base.manifest(base.APPROVED_ALLOWLIST)
    manifest["axes"] = [row for row in manifest["axes"] if row["axis"] not in field.FIELD]
    runs = []
    (tmp_path / "archives").mkdir()
    (tmp_path / "logs").mkdir()
    policy = json.loads(verdict.POLICY.read_text(encoding="utf8"))
    entries = {e["workflow"]: e for e in policy["runs"]}
    policy.update(runs=[], requiredTests=[], exceptions=[])
    policy.pop("onSite")
    producers = field.exact.load_producers()
    aggregate = field.exact.Producer(field.exact.AGGREGATE_WORKFLOW, field.exact.AGGREGATE_ARTIFACT_PREFIX, (), True)
    for i, producer in enumerate((*producers, aggregate), 1):
        workflow = Path(producer.workflow).name
        name = producer.artifact_prefix + SHA
        run_id = int(human.RUN_ID) if field.ACCESS in producer.axes else 100 + i
        entry = entries[workflow]
        if producer != aggregate and field.ACCESS not in producer.axes:
            entry = {"workflow": workflow, "title": workflow, "jobs": [{"name": "synthetic"}]}
        policy["runs"].append(entry)
        members = {}
        if field.ACCESS in producer.axes:
            original = human._producer()
            xml = tmp_path / "junit.xml"
            human.collector.write_junit(original, xml)
            members = {field.access.REPORT_MEMBER: json_bytes(original), field.access.JUNIT_MEMBER: xml.read_bytes()}
        if producer == aggregate:
            initial = field.gate.aggregate(manifest, git, base.APPROVED_ALLOWLIST, NOW)
            members = {"ac11-aggregate-manifest.json": json_bytes(manifest), field.RESULT: json_bytes(initial),
                       "ac11-checkout.json": json_bytes(dict(schemaVersion="ac11-aggregate-checkout:1", sourceSha=SHA,
                           checkoutSha=SHA, event="workflow_dispatch", runId=str(run_id), correlationId="fixture"))}
        archive = zip_bytes(members)
        (tmp_path / "archives" / f"{i}.zip").write_bytes(archive)
        checksum = "sha256:" + field.digest(archive)
        for row in manifest["axes"]:
            if row["axis"] in producer.axes:
                if row["axis"] == field.ACCESS:
                    row.update(human._import())
                row.update(sourceRunId=str(run_id), artifactSha256=checksum[7:], artifactObservedSha256=checksum[7:])
        bundle["hosted"][workflow] = dict(run=run_id, artifact=i, digest=checksum, expiresAt=EXPIRES)
        folder = tmp_path / "artifacts" / str(run_id) / name
        folder.mkdir(parents=True)
        for member, raw in members.items():
            (folder / member).write_bytes(raw)
        (tmp_path / "logs" / f"{i}.log").write_bytes(b"fixture")
        runs.append(dict(id=run_id, workflow=workflow, path=producer.workflow, repository=field.access.REPOSITORY, sha=SHA, attempt=1, event="workflow_dispatch", createdAt=START,
                         status="completed", conclusion="success", jobs=[dict(id=i, name=entry["jobs"][0]["name"],
                         conclusion="success", steps=[], logSha256=field.digest(b"fixture"))],
                         artifacts=[dict(id=i, name=name, digest=checksum, expired=False, expiresAt=EXPIRES,
                                         files={k: field.digest(v) for k, v in members.items()})]))
    save()
    monkeypatch.setattr(verdict, "ACCEPTANCE", verdict.second_line(policy))
    (tmp_path / "runs.json").write_bytes(json_bytes(dict(sha=SHA, testFiles=[], runs=runs)))
    originals = {p: p.read_bytes() for p in (tmp_path / "artifacts").rglob("*") if p.is_file()}
    assert verdict.judge(SHA, tmp_path, policy)["lines"]["acceptance"] == "FAIL"
    result = verdict.judge(SHA, tmp_path, policy, ac11_field=tmp_path)
    assert result["lines"] == {"code": "PASS", "acceptance": "PASS"}, result["problems"]
    assert all(p.read_bytes() == raw for p, raw in originals.items())
    for key, value in (("expiresAt", START), ("id", 999), ("digest", "sha256:" + REV)):
        item = runs[-1]["artifacts"][0]
        old = item[key]
        item[key] = value
        with pytest.raises(ValueError):
            field.hosted(tmp_path, SHA, runs, bundle["hosted"], NOW)
        item[key] = old
    (tmp_path / "archives" / "1.zip").write_bytes(b"changed")
    with pytest.raises(verdict.Unreadable):
        verdict.judge(SHA, tmp_path, policy, ac11_field=tmp_path)


def test_two_approvers_and_real_separate_window_import(tmp_path, field_sample, monkeypatch):
    """Exercise the signed boundary and the actual 24-hour importer using only synthetic data."""
    from datetime import timedelta
    from cryptography.hazmat.primitives import serialization as fmt
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
    import test_import_ac11_composite_long_soak as physical

    class CombinedGit(physical.FakeGit):
        def show(self, commit, path):
            reg = json.loads(super().show(commit, path))
            other = json.loads(field_sample.git.show(commit, path))
            reg["targets"].extend(t for t in other["targets"] if t["axis"] == field.RECOVERY)
            return json.dumps(reg)

    # Only emulate installed root ownership. The public-key loader, pins and signatures are real.
    monkeypatch.setattr(field, "TRUST", tmp_path)
    monkeypatch.setattr(field, "secure", lambda path: path)
    people = [str(field.UUID(int=i)) for i in (1, 2, 3)]
    signer = Ed25519PrivateKey.generate()
    first = field.utc("2026-09-03T00:00:00Z")
    window = {"from": first.isoformat(), "through": (first + timedelta(hours=1)).isoformat()}
    policy = dict(field_sample.policy, purpose="ac11-approval-v1", sourceHeadSha=SHA,
                  requester=people[0], measurementKey=signer.public_key().public_bytes_raw().hex(),
                  expiresAt=EXPIRES, oidc={}, jwksSha256=REV, faultWindow=window)
    approval = json_bytes(policy)
    (tmp_path / "approval.json").write_bytes(approval)
    signatures = {}
    for person in people[1:]:
        folder = tmp_path / "ac11-approvers" / person
        folder.mkdir(parents=True)
        key = Ed25519PrivateKey.generate()
        public = key.public_key()
        form = fmt.PublicFormat.SubjectPublicKeyInfo
        (folder / "approver.pub").write_bytes(public.public_bytes(fmt.Encoding.PEM, form))
        pin = field.digest(public.public_bytes(fmt.Encoding.DER, form))
        (folder / "approver.spki-sha256").write_text(pin, encoding="ascii")
        signatures[person] = key.sign(b"ac11-approval-v1\0" + approval).hex()
        del key
    (tmp_path / "approval.signatures.json").write_bytes(json_bytes(signatures))
    report, storage, hosted = physical._fixture(REV)
    report["artifactExpiresAt"] = hosted["artifactExpiresAt"] = EXPIRES
    report["hostedReferenceSha256"] = physical._canonical_sha(hosted)
    samples, _, keepalive, progress = physical._observer_evidence(REV)
    events = {}
    for name in report["caseIdentities"]:
        metric = field.soak.FAULT_TIMINGS.get(name.split("/")[0])
        if metric:
            events[name] = dict(injectedAt=first.isoformat(), recoveredAt=(
                first + timedelta(seconds=report["metrics"][metric])).isoformat())
    raw = dict(report=report, storage=storage, hosted=hosted, faultEvents=events)
    for name, source in (("samples", samples), ("progress", progress)):
        data = source.read_bytes()
        (tmp_path / (name + ".jsonl")).write_bytes(data)
        raw[name + "Sha256"] = field.digest(data)
    row = field_sample.axes[field.SOAK]
    row.update({key: report[key] for key in row if key in report})
    row["raw"] = raw
    bundle = dict(field_sample.bundle, purpose="ac11-measurement-v1", sourceHeadSha=SHA, hosted={},
                  approvalSha256=field.digest(approval), manual=human._manual())

    def seal():
        data = json_bytes(bundle)
        (tmp_path / "measurement.json").write_bytes(data)
        (tmp_path / "measurement.sig").write_bytes(signer.sign(b"ac11-measurement-v1\0" + data))

    def verify():
        designation, measured, checksum = field.authenticate(tmp_path, SHA, NOW)
        git = CombinedGit()
        rows = field.field_rows(tmp_path, designation, measured, SHA, git, checksum, NOW)
        imported, = [r for r in rows if r["axis"] == field.SOAK]
        assert imported["externalObserverProgress"]["verifiedIntervals"] == 144
        assert field.gate.evaluate_axis(imported, git, {}, NOW).verdict == field.gate.Verdict.MEASURED_PASS

    seal()
    verify()
    (tmp_path / "approval.json").write_bytes(approval + b" ")
    with pytest.raises(InvalidSignature):
        verify()
    (tmp_path / "approval.json").write_bytes(approval)
    event = next(iter(events.values()))
    event["injectedAt"] = START
    seal()
    with pytest.raises(field.soak.EvidenceImportError, match="outside"):
        verify()
    event["injectedAt"] = first.isoformat()
    path = tmp_path / "progress.jsonl"
    path.write_bytes(b"".join(path.read_bytes().splitlines(keepends=True)[1:]))
    with pytest.raises(ValueError, match="contract mismatch"):
        verify()
    raw["progressSha256"] = field.digest(path.read_bytes())
    seal()
    del signer
    with pytest.raises(field.soak.EvidenceImportError, match="ten-minute"):
        verify()
