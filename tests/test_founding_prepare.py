"""Disposable synthetic inputs only. No external service, shell or real machine."""

from datetime import timedelta
import json
from types import SimpleNamespace
from uuid import uuid4

import pytest
from cryptography.hazmat.primitives import serialization as ser

from tests.test_single_founding_issuance import f, boot, seed, start, initial, issue, deliver, auth
from tests.test_founding_issuance import ca, leaf, new_key, canonical, sha
import founding_prepare as prep
import node_transition_approval
import node_overlap_authorization


@pytest.fixture
def local(monkeypatch):
    for module in (
        prep,
        prep.approval,
        node_transition_approval,
        node_overlap_authorization,
        prep.bootstrap,
        prep.gate,
    ):
        monkeypatch.setattr(module, "secure", lambda path: path)
    monkeypatch.setattr(prep, "append", lambda path, data: path.open("xb").write(data))


def results(root, f):
    report = b"synthetic completed search"
    (root / "search.md").write_bytes(report)
    archive = b"PGDMP-synthetic"
    (root / "snapshot.dump").write_bytes(archive)
    common = dict(archiveSha256=sha(archive), archiveBytes=len(archive))
    (root / "manifest.json").write_bytes(
        canonical(
            dict(
                common,
                scope="local-pilot-database-snapshot",
                sourceInventory={"nodes": 1},
                sourceHeads=["before"],
                createdAt=f.now.isoformat(),
                tenantId=f.plan["tenant"],
                recoveryEpoch=f.plan["epoch"],
            )
        )
    )
    (root / "result.json").write_bytes(
        canonical(
            dict(
                common,
                scope="independent-disposable-cluster-retained-backup-restore",
                status="passed",
                finalHeads=["after"],
                differentTenantNodesVisible=0,
                cleanup={"status": "confirmed-removed"},
                independentClusterRestore=True,
                securitySchemaMatched=True,
                restoreExactRows=True,
                oldColumnRowsPreserved=True,
                replayExactRows=True,
                permissionGroupsSafe=True,
                runtimeTransactionPassed=True,
                sourceBackupUnchanged=True,
                disposableClusterRemoved=True,
                startedAt=f.now.isoformat(),
                completedAt=f.now.isoformat(),
            )
        )
    )
    (root / "witness.json").write_bytes(
        canonical(
            dict(
                backup=str(root),
                manifest=sha((root / "manifest.json").read_bytes()),
                archive=sha(archive),
                result=sha((root / "result.json").read_bytes()),
            )
        )
    )
    return SimpleNamespace(
        legacy=root,
        restore=root,
        search=root / "search.md",
        confirm_not_found=sha(report),
        out=root / "evidence",
    )


@pytest.mark.parametrize("case", ["missing", "failed", "other", "incomplete", "search", "archive"])
def test_evidence_fails_closed(local, tmp_path, f, case):
    args = results(tmp_path, f)
    receipt = json.loads((args.restore / "result.json").read_bytes())
    if case == "missing":
        (args.restore / "result.json").unlink()
    elif case == "search":
        args.confirm_not_found = sha(b"another report")
    elif case == "archive":
        (tmp_path / "snapshot.dump").write_bytes(b"changed")
    else:
        receipt.update(
            {
                "failed": {"status": "failed"},
                "other": {"archiveSha256": sha(b"x")},
                "incomplete": {"replayExactRows": False},
            }[case]
        )
        (args.restore / "result.json").write_bytes(canonical(receipt))
    with pytest.raises((ValueError, FileNotFoundError)):
        prep.evidence(args)
    assert not args.out.exists()


def test_prepare_until_begin(local, boot, tmp_path, monkeypatch):
    f = boot
    args = results(tmp_path, f)
    prep.evidence(args)
    public = tmp_path / "public"
    public.mkdir()
    (tmp_path / "executables").mkdir()
    monkeypatch.setattr(prep.socket, "socket", lambda *a: DummySocket())
    for role, key in (
        ("root", f.root),
        ("issuer", f.issuer),
        ("bootstrap", f.owner),
        ("transfer", f.transfer),
    ):
        (public / (role + ".pub")).write_bytes(
            key.public_key().public_bytes(ser.Encoding.PEM, ser.PublicFormat.SubjectPublicKeyInfo)
        )
        (public / (role + ".spki-sha256")).write_text(prep.bootstrap.pin(key.public_key()))
        if role in ("root", "issuer"):
            (public / role).mkdir()
            for ext in (".pub", ".spki-sha256"):
                (public / role / (role + ext)).write_bytes((public / (role + ext)).read_bytes())
    layout = tmp_path / "layout"
    layout.write_bytes(
        canonical(
            [
                "--client-ca",
                "/config/client-ca.pem",
                "--tls-cert",
                "/config/node-cert.pem",
                "--tls-key",
                "/config/node-key.pem",
                "--peer-policy",
                "/state/peer-policy.json",
            ]
        )
    )
    for index, slot in enumerate(prep.ROLES):
        executable = tmp_path / "executables" / slot.lower()
        executable.write_bytes(slot.encode())
        state = tmp_path / ("state" + slot)
        params = SimpleNamespace(
            command="server" if not index else "node",
            executable=executable,
            slot=slot,
            port=8443,
            layout=layout,
            local=public if index in (2, 3, 5) else None,
            ip=f"192.0.2.{index+1}",
            out=state,
        )
        prep.local_identity(params)
        with pytest.raises(FileExistsError):
            prep.local_identity(params)
        for path in (state / "public").iterdir():
            assert b"PRIVATE KEY" not in path.read_bytes()
            (public / path.name).write_bytes(path.read_bytes())
        f.csrs[slot] = (public / (slot + ".csr")).read_bytes()
    scope = dict(tenant=f.tenant, epoch=f.plan["epoch"], systemIdentifier="123", database="test")
    retired = new_key()
    old_pem = leaf.pem(ca(retired, retired, f.now, True))
    (public / "old-chain.pem").write_bytes(old_pem)
    (public / "old-devices.pem").write_bytes(old_pem)
    (public / "old-signer.pub").write_bytes(new_key().public_key().public_bytes_raw())
    old = prep.legacy_keys(public, [])
    for x, y in (
        ("ca.pem", "old-chain.pem"),
        ("signer.pub", "old-signer.pub"),
        ("devices.pem", "old-devices.pem"),
    ):
        (tmp_path / x).write_bytes((public / y).read_bytes())
    (args.out / "confirmed.json").write_bytes(
        canonical({slot: prep.bundle(public, slot) for slot in prep.SLOTS})
    )
    f.grant, _ = prep.installation(public, scope, args.out, f.now)
    for path in (
        tmp_path / "manifest.json",
        tmp_path / "result.json",
        tmp_path / "signer.pub",
        public / "node2.json",
    ):
        saved = path.read_bytes()
        path.write_bytes(saved + b" ")
        with pytest.raises(ValueError):
            prep.installation(public, scope, args.out, f.now)
        path.write_bytes(saved)
    seed(f)
    start(f)
    (public / "chain.pem").write_bytes(f.chain)
    roles, observations = prep.collect(public)
    ids = ["nod_" + "8" * 26]
    records, closing = prep.exchange.local_state(f.trust)
    assert closing is None
    (public / "history.json").write_bytes(canonical(dict(history=records)))
    for version in (0, 1):
        grant, leaves, chain = prep.history(f.trust, f.tenant, not version, public)
        assert len(leaves) == version
        plan, census, use = prep.make_plan(
            scope, roles, grant, leaves, chain, old, ids, f.requester, version, f.now
        )
        f.plan = plan
        f.home = f.trust / "founding" / plan["operation"]
        for name, data in (("legacy.json", census), ("use01b.json", use)):
            f.files[f.home / name] = canonical(data)
            (public / name).write_bytes(canonical(data))
        if not version:
            issue(f, initial(f), initial=True)
            deliver(f)
    (tmp_path / "executables").rename(f.trust / "executables")
    (f.trust / "issuance/spent").mkdir(parents=True)
    signatures = full(f)
    for slot in prep.ROLES:
        (public / (plan["operation"] + "-" + slot + ".pem")).write_bytes(issue(f, signatures, slot))
    (public / "plan.json").write_bytes(canonical(plan))
    (public / "plan-signatures.json").write_bytes(signatures)
    login = new_key()
    (f.trust / "login-ca.pem").write_bytes(leaf.pem(ca(login, login, f.now, True)))
    for path, data in f.files.items():
        if path.is_relative_to(f.trust / "issuance"):
            path.parent.mkdir(exist_ok=True)
            path.write_bytes(data)
    db = Ledger(scope, f.now, ids[0])
    monkeypatch.setattr(prep, "TRUST", f.trust)
    # The fixture seals on the CA; this test models the PC3 installation at that path.
    db_args = SimpleNamespace(
        command="assemble", evidence=args.out, out=tmp_path / "assembled", public=public, previous=None
    )
    db.receipt = json.loads(signatures)["receipt"]
    db.plan = plan
    prep.database(db_args, db)
    doc = prep.parse((db_args.out / "founding.json").read_bytes())
    assert prep.approval.read_approval(canonical(doc), b"{}", f.trust, f.now) == doc
    with pytest.raises(ValueError):
        prep.approval.read_approval(canonical(doc), b"{}", f.trust, f.now + timedelta(hours=1))
    # A successor must read the current operation and use a new cohort and next policy version.
    db.previous = doc
    db_args.previous = db_args.out / "founding.json"
    db_args.command, db_args.temporary = "plan", False
    db_args.out, db_args.requester = tmp_path / "successor", f.requester
    monkeypatch.setattr(prep, "verified_legacy_ids", lambda *a: set(ids))
    prep.database(db_args, db)
    original_home = f.home
    f.plan = db.plan = prep.parse((db_args.out / "plan.json").read_bytes())
    f.home = f.trust / "founding" / f.plan["operation"]
    for path in db_args.out.iterdir():
        f.files[f.home / path.name] = path.read_bytes()
        (public / path.name).write_bytes(path.read_bytes())
    signatures = full(f)
    db.receipt = json.loads(signatures)["receipt"]
    (public / "plan-signatures.json").write_bytes(signatures)
    for slot in prep.ROLES:
        (public / (f.plan["operation"] + "-" + slot + ".pem")).write_bytes(issue(f, signatures, slot))
    db_args.command, db_args.out = "assemble", tmp_path / "next"
    prep.database(db_args, db)
    after = prep.parse((db_args.out / "founding.json").read_bytes())
    assert after["predecessor"]["operation"] == doc["operation"]
    assert after["purpose"] == prep.approval.PURPOSE + "/succeed"
    assert prep.parse((f.home / "material/node1/peer-policy.json").read_bytes())["version"] == 2
    (original_home / "material/node1/peer-policy.json").write_bytes(b"{}")
    with pytest.raises(ValueError, match="policy"):
        prep.approval.read_approval(canonical(doc), b"{}", f.trust, f.now)


class DummySocket:
    def __enter__(self):
        return self

    def bind(self, address):
        assert address[1] == 0

    def __exit__(self, *args):
        pass


class Ledger:
    autocommit = False
    previous = None

    def __init__(self, scope, now, legacy):
        self.scope, self.now, self.legacy = scope, now, legacy
        self.kill = str(uuid4())

    def execute(self, sql, params=None):
        rows = []
        if "pg_control_system()" in sql:
            rows = [("123", "test", self.scope["epoch"], self.now)]
        elif "FROM inv.nodes n" in sql:
            rows = [
                (
                    self.legacy,
                    json.dumps(dict(status="offline", recovery_epoch=self.scope["epoch"])),
                    None,
                    "[]",
                )
            ]
            if self.previous:
                rows += [(v["id"], "{}", None, "[]") for v in self.previous["members"].values()]
        elif "inv.lock_approval_mode" in sql:
            rows = [(prep.SINGLE, 1)]
        elif "FROM sv_transition.fleet_foundings" in sql:
            if self.previous:
                raw = canonical(self.previous)
                rows = [(self.previous["operation"], sha(raw), "switched", None, "begin", raw)]
        elif "FROM inv.node_channels" in sql:
            rows = [(v["id"], 1) for v in self.previous["members"].values()]
        elif "sv_transition.approved_kill" in sql:
            rows = [(1, self.kill, prep.SINGLE, 1)]
        elif "inv.single_use_proof" in sql:
            if "used_now" in sql:
                checksum = sha(canonical(self.plan))
                rows = [(checksum, 1, "approve", checksum, False)]
            else:
                doc = self.receipt
                rows = [
                    (
                        doc["requestId"],
                        doc["operatorPersonId"],
                        prep.utc(doc["decidedAt"]),
                        prep.utc(doc["usedAt"]),
                    )
                ]
        else:
            assert sql.startswith(("SET ", "SELECT set_config"))
        return SimpleNamespace(fetchall=lambda: rows)


def full(f):
    raw = canonical(f.plan)
    receipt = auth.receipt(
        f.plan,
        raw,
        request_id=str(uuid4()),
        operator_person_id=str(uuid4()),
        decided_at=f.now - timedelta(seconds=1),
        used_at=f.now,
        expires=f.now + timedelta(hours=1),
    )
    return auth.transfer(f.plan, raw, auth.sign_receipt(receipt, f.product), f.transfer, f.trust)


@pytest.mark.parametrize("status,removed", [("remove-error", True), ("confirmed-removed", False)])
def test_restore_cleanup_must_finish_before_publishing(local, tmp_path, monkeypatch, status, removed):
    import sys

    report = dict(status="passed", cleanup={"status": status}, disposableClusterRemoved=removed)
    monkeypatch.setitem(sys.modules, "rehearse_independent_restore", SimpleNamespace(rehearse=lambda *a: report))
    (tmp_path / "manifest.json").write_bytes(b"{}")
    (tmp_path / "snapshot.dump").write_bytes(b"PGDMP")
    args = SimpleNamespace(out=tmp_path / "result", backup=tmp_path, image="unused")
    with pytest.raises(ValueError, match="restore incomplete"):
        prep.restore(args)
    assert not list(args.out.iterdir())


@pytest.mark.parametrize("platform,options", [("nt", {}), ("posix", {"mode": 0o700})])
def test_folder_inherits_only_on_windows_and_rechecks_before_use(monkeypatch, platform, options):
    events = []
    child = SimpleNamespace(parent="parent", mkdir=lambda **kw: events.append(("mkdir", kw)))

    def verify(path):
        if path is child:
            events.append("child")
            raise ValueError("unexpected ACL")
        events.append(path)

    monkeypatch.setattr(prep, "os", SimpleNamespace(name=platform))
    monkeypatch.setattr(prep, "secure", verify)
    with pytest.raises(ValueError, match="unexpected ACL"):
        prep.folder(child)
    assert events == ["parent", ("mkdir", options), "child"]


def test_founding_gate_does_not_shadow_r3():
    import sys
    from pathlib import Path

    assert prep.gate is not sys.modules.get("issuance_gate")
    directory = Path(prep.gate.__file__).resolve().parent
    assert str(directory) not in sys.path
    assert directory.name == "fleet5-node-ca-founding"
