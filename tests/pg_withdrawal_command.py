"""Disposable PostgreSQL only. The operator command from the committed batch to the stored receipt.

The batch files are synthetic and carry a real CP signature. Owner and mode checks of the
protected files need an installed Linux host, so this test replaces only that path check.
"""
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4

import psycopg
import pytest
from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

import node_departure_receipt as receipt
import node_device_withdrawal as withdrawal
import node_requester_identity as requester
import node_withdrawal_command as command
from install_transition_guards import install
from inv.ids import new_id
from inv.node_channels import revoke_channel
from inv.tooling import NodePrincipal
from lan_pki import ca_pair, fingerprint as cert_digest, issue, pem
from node_departure_receipt import canonical, digest
from pg_full_schema import upgrade
from pg_withdrawal_cp_fixture import signed_fleet
from withdrawal_departure_fixture import departure_guard

SPKI = serialization.Encoding.DER, serialization.PublicFormat.SubjectPublicKeyInfo
PEM = serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo


@pytest.fixture(scope="module")
def database():
    assert os.environ.get("WITHDRAWAL_DISPOSABLE") == "1"
    dsn, epoch = os.environ["TRANSITION_FIXTURE_DSN"], str(uuid4())
    upgrade(dsn)
    with psycopg.connect(dsn, autocommit=True) as db:
        db.execute("CREATE ROLE withdrawal_ledger NOLOGIN NOINHERIT")
        db.execute("GRANT CREATE ON DATABASE postgres TO withdrawal_ledger")
        install(db, "withdrawal_ledger")
        # Departure facts are supplied directly here. pg_withdrawal_departure_ledger.py keeps the guard on.
        departure_guard(db, enabled=False)
        db.execute("INSERT INTO inv.control_epoch VALUES(true,%s)", (epoch,))
    return dsn, epoch


class Site:
    def __init__(self, tmp_path, dsn, epoch):
        self.dsn, self.epoch, self.tenant = dsn, epoch, str(uuid4())
        self.root, self.commits, self.home = tmp_path/"state", tmp_path/"commits", tmp_path
        for folder in (self.root, self.commits, tmp_path/"bundle"):
            folder.mkdir()
        self.fleet = {"node"+str(i): new_id("nod") for i in range(1, 6)}
        self.node = self.fleet["node2"]
        self.batch, self.bundles, receipts, control = signed_fleet(self.tenant, epoch, self.fleet)
        for _, proposal, _ in self.bundles.values():
            assert proposal["targetChannelVersion"] == 2
        for node, raw in receipts.items():
            (self.commits/(node+".json")).write_bytes(raw)
        (self.root/"control-cert.pem").write_bytes(control)
        self.journal = dict(phase="finalized", bundlePath=str(tmp_path/"bundle"), stagedNodeIds=sorted(self.bundles))
        self.nodes = [dict(nodeId=node) for node in self.fleet.values()]
        self.nodes[1]["credentialRevoked"] = True
        self.now = datetime.now(timezone.utc)
        self.isolated = self.now-timedelta(hours=3)
        with psycopg.connect(dsn, autocommit=True) as db:
            db.execute("INSERT INTO inv.tenants VALUES(%s,'fixture')", (self.tenant,))
            db.execute("UPDATE inv.tenant_controls SET kill_switch=true WHERE tenant_id=%s", (self.tenant,))
            for node in self.fleet.values():
                db.execute("INSERT INTO inv.nodes(tenant_id,node_id,status,heartbeat_at,recovery_epoch) "
                           "VALUES(%s,%s,%s,%s,%s)", (self.tenant, node, "quarantined" if node == self.node else "online",
                                                      self.now-timedelta(hours=4), epoch))
                db.execute("INSERT INTO inv.node_channels VALUES(%s,%s,%s,2,'https://fixture.invalid',%s,%s,true,true)",
                           (self.tenant, node, epoch, "a"*64, self.now+timedelta(days=3)))
            db.execute("SELECT set_config('inv.tenant_id',%s,false)", (self.tenant,))
            assert revoke_channel(db, NodePrincipal(self.tenant, self.node), expected_version=2) == 3
        self.keys = {}
        for index in range(3):
            person, key = str(uuid4()), Ed25519PrivateKey.generate()
            role = "requester" if index == 0 else "approver"
            folder = tmp_path/"trust"/("requesters" if index == 0 else "withdrawal-approvers")/person
            folder.mkdir(parents=True)
            (folder/(role+".pub")).write_bytes(key.public_key().public_bytes(*PEM))
            (folder/(role+".spki-sha256")).write_text(digest(key.public_key().public_bytes(*SPKI)))
            (folder/"custody").write_text("offline-independent")
            self.keys[person] = key
        self.requester = next(iter(self.keys))
        self.departed = {}
        self.depart(self.node, 3, "a"*64, {node: 2 for node in self.fleet.values() if node != self.node})
        self.write("roster", self.fleet)
        for name, ago in (("first-probe", 90), ("second-probe", 1), ("onsite-evidence", 2)):
            self.observe(name, ago)

    def depart(self, node, version, certificate, remaining, *, closed=True, batch=None, installed=True):
        """The facts of one verified regular departure. Its own ledger and signatures are tested elsewhere."""
        self.departed[node] = dict(
            nodeId=node, generation=len(self.departed)+1, revokedVersion=version, certificate=certificate,
            installed=installed,
            remaining=remaining, batchSha256=batch or digest(self.batch), approvalSha256=uuid4().hex*2,
            archiveSha256=uuid4().hex*2 if closed else None, originalCommitSha256=uuid4().hex*2)

    def write(self, name, value):
        path = self.home/(name+".json")
        path.write_bytes(value if isinstance(value, bytes) else canonical(value))
        return path

    def observe(self, name, ago, **changes):
        body = dict(tenant=self.tenant, epoch=self.epoch, node=self.node, certificate="a"*64, channelVersion=3,
                    utc=(self.now-timedelta(minutes=ago)).isoformat(), result="no-authenticated-response")
        if name == "onsite-evidence":
            body.update(result="hardware-failure", author=str(uuid4()), hostBoot="inactive-disabled",
                        physicalOrNetworkIsolationConfirmed=True,
                        stopConfirmation=dict(nodeContainer="stopped", restartPolicy="disabled",
                                              workContainers="none-running"))
        self.write(name, {**body, **changes})

    def pilot(self):
        @contextmanager
        def lock(path):
            with open(path, "x"):
                pass
            try:
                yield
            finally:
                path.unlink()

        def owned(journal, *, manifest_raw, manifest, bundle):
            assert manifest_raw == self.batch and str(bundle) == journal["bundlePath"]
        return SimpleNamespace(exclusive_file=lock, load=lambda root: dict(
            adminDSN=self.dsn, tenantId=self.tenant, epoch=self.epoch, nodes=self.nodes),
            configured_nodes=lambda state: state["nodes"], _load_batch_journal=lambda root: self.journal,
            _batch_material=lambda path: (self.batch, json.loads(self.batch), self.bundles), _assert_batch_journal=owned)

    def run(self, action, **changes):
        names = ["first-probe", "second-probe", "onsite-evidence"]
        values = {name: self.home/(name+".json") for name in names} | {"state": self.root, "commits": self.commits}
        if action == "prepare":
            values |= {"roster": self.home/"roster.json", "output": self.home/"document.json", "node": self.node,
                       "requester": self.requester, "isolated-at": self.isolated.isoformat()}
        else:
            values |= {"approval": self.home/"document.json", "signatures": self.home/"signatures.json"}
        values |= {name.replace("_", "-"): value for name, value in changes.items()}
        argv = [action, *(str(item) for name, value in values.items() for item in ("--"+name, value))]
        return command.run(self.pilot(), command.parser().parse_args(argv))

    def sign(self, raw=None, people=None):
        raw = raw or (self.home/"document.json").read_bytes()
        purpose = json.loads(raw)["purpose"]
        self.write("document", raw)
        self.write("signatures", dict(
            requester=self.keys[self.requester].sign(requester.request_message(purpose, raw)).hex(),
            approvals={person: key.sign(purpose.encode()+b"\0"+raw).hex() for person, key in self.keys.items()
                       if person != self.requester and (people is None or person in people)}))

    def rows(self):
        with psycopg.connect(self.dsn) as db:
            found, = db.execute("SELECT count(*) FROM sv_transition.membership_withdrawals WHERE tenant=%s",
                                (self.tenant,)).fetchone()
            assert db.execute("SELECT kill_switch FROM inv.tenant_controls WHERE tenant_id=%s",
                              (self.tenant,)).fetchone() == (True,)
        assert not (self.root/"leaf-rotation.lock").exists()
        return found

    def refused(self, action="record", error=ValueError, match=None, **changes):
        with pytest.raises(error, match=match):
            self.run(action, **changes)
        assert self.rows() == 0


@pytest.fixture
def site_modules(tmp_path, monkeypatch):
    for module in (command, receipt, requester):
        monkeypatch.setattr(module, "secure", lambda path: path)
    monkeypatch.setattr(receipt, "TRUST", tmp_path/"trust")
    if not Path("/proc/sys/kernel/random/boot_id").exists():
        import time
        boot = str(uuid4())
        monkeypatch.setattr(withdrawal, "clock_anchor", lambda conn: dict(
            bootId=boot, bootNs=time.monotonic_ns(),
            utc=conn.execute("SELECT sv_transition.withdrawal_now()").fetchone()[0].isoformat()))


def stub_departures(monkeypatch, current):
    import node_withdrawal_lineage as lineage
    monkeypatch.setattr(lineage, "regular_departures", lambda conn, state, references=(): current.departed)
    return current


@pytest.fixture
def site(tmp_path, database, site_modules, monkeypatch):
    return stub_departures(monkeypatch, Site(tmp_path, *database))


def test_prepare_sign_record_and_replay(site):
    prepared = site.run("prepare")
    raw = (site.home/"document.json").read_bytes()
    assert prepared["sha256"] == digest(raw) and site.rows() == 0
    with pytest.raises(FileExistsError):
        site.run("prepare")
    assert (site.home/"document.json").read_bytes() == raw
    site.sign()
    stored = site.run("record")
    assert stored["approvalSha256"] == digest(raw) and stored["removedNodeId"] == site.node
    assert [row["nodeId"] for row in stored["remaining"]] == [site.fleet["node"+str(i)] for i in (1, 3, 4, 5)]
    assert site.run("record") == stored and site.rows() == 1
    with psycopg.connect(site.dsn) as db:
        assert db.execute("SELECT version,enabled FROM inv.node_channels WHERE node_id=%s",
                          (site.node,)).fetchone() == (4, False)
        with pytest.raises(psycopg.errors.CheckViolation, match="permanently withdrawn"):
            db.execute("UPDATE inv.node_channels SET enabled=true,version=version+1 WHERE node_id=%s", (site.node,))


def test_record_requires_two_approvals_over_the_exact_document(site):
    site.run("prepare")
    raw = (site.home/"document.json").read_bytes()
    site.sign(people=list(site.keys)[1:2])
    site.refused(match="two detached approvals")
    site.sign()
    changed = canonical(dict(json.loads(raw), isolatedAt=(site.isolated+timedelta(seconds=1)).isoformat()))
    site.write("document", changed)
    site.refused(error=InvalidSignature)
    expired = dict(json.loads(raw), expires=(datetime.now(timezone.utc)-timedelta(seconds=1)).isoformat())
    site.sign(canonical(expired))
    site.refused(match="stale approval")


def test_record_uses_the_committed_batch_and_not_the_document(site):
    site.run("prepare")
    raw = (site.home/"document.json").read_bytes()
    doc = json.loads(raw)
    site.sign()
    site.journal["phase"] = "staged"
    site.refused(match="committed batch is required")
    site.journal["phase"] = "switched"
    first, second = (site.commits/(site.fleet[slot]+".json") for slot in ("node1", "node3"))
    original = first.read_bytes()
    first.write_bytes(second.read_bytes())
    site.refused(match="commitment differs")
    first.unlink()
    site.refused(match="one original commitment per device")
    forged = dict(json.loads(original), controlSignature="0"*128)
    first.write_bytes(canonical(forged))
    site.refused(error=InvalidSignature)
    first.write_bytes(original)
    (site.commits/"other.json").write_bytes(original)
    site.refused(match="one original commitment per device")
    (site.commits/"other.json").unlink()
    # Correctly signed documents which describe another fleet, version or channel.
    other = dict(doc["original"], node5=new_id("nod"))
    site.sign(canonical(dict(doc, original=other)))
    site.refused(match="original roster differs")
    remaining = [dict(row, channelVersion=3) for row in doc["receipt"]["remaining"]]
    site.sign(canonical(dict(doc, receipt=dict(doc["receipt"], remaining=remaining))))
    site.refused(match="signed survivors differ")
    site.sign(canonical(dict(doc, channelVersion=2)))
    site.refused(match="revoked channel")
    site.sign(canonical(dict(doc, receipt=dict(doc["receipt"], originalCommitSha256="d"*64))))
    site.refused(match="trusted CP checkpoint differs")
    site.nodes[1].pop("credentialRevoked")
    site.sign(raw)
    site.refused(match="revoke the device credential")
    site.nodes[1]["credentialRevoked"] = True
    site.nodes.append(dict(nodeId=new_id("nod")))
    site.refused(match="registered roster differs")
    site.nodes.pop()
    assert site.run("record")["approvalSha256"] == digest(raw)


def test_record_rechecks_evidence_gate_and_survivors(site):
    site.run("prepare")
    site.sign()
    original = (site.home/"onsite-evidence.json").read_bytes()
    site.observe("onsite-evidence", 2, hostBoot="enabled")
    site.refused(match="supervision stop evidence")
    site.observe("onsite-evidence", 2, author=str(uuid4()))
    site.refused(match="failure evidence differs")
    (site.home/"onsite-evidence.json").write_bytes(original)
    with psycopg.connect(site.dsn, autocommit=True) as db:
        db.execute("UPDATE inv.node_channels SET version=version+1 WHERE node_id=%s", (site.fleet["node3"],))
    site.refused(match="live survivor channel changed")


def test_record_requires_closed_assignment(site):
    site.run("prepare")
    site.sign()
    with psycopg.connect(site.dsn, autocommit=True) as db:
        db.execute("UPDATE inv.tenant_controls SET kill_switch=false WHERE tenant_id=%s", (site.tenant,))
    with pytest.raises(ValueError, match="closed assignment required"):
        site.run("record")
    with psycopg.connect(site.dsn) as db:
        assert db.execute("SELECT count(*) FROM sv_transition.membership_withdrawals WHERE tenant=%s",
                          (site.tenant,)).fetchone() == (0,)


def test_reserved_slot_must_match_the_signed_roster(site):
    with psycopg.connect(site.dsn, autocommit=True) as db:
        operation = uuid4()
        db.execute("INSERT INTO sv_transition.operations(operation,scope,batch,plan_digest,digest,phase) "
                   "VALUES(%s,%s,%s,'fixture',%s,'complete')",
                   (operation, site.tenant+"/"+site.epoch, uuid4().hex*2, uuid4().hex*2))
        db.execute("INSERT INTO sv_transition.reservations(operation,scope,slot,node_id) VALUES(%s,%s,'node1',%s)",
                   (operation, site.tenant+"/"+site.epoch, site.fleet["node1"]))
    swapped = dict(site.fleet, node1=site.fleet["node3"], node3=site.fleet["node1"])
    site.refused("prepare", match="slot differs from its reservation", roster=site.write("swapped", swapped))
    site.run("prepare")


@pytest.mark.parametrize("name,ago,changes,reason", [
    ("first-probe", 30, {}, "observation interval"), ("second-probe", 16, {}, "observation interval"),
    ("second-probe", 1, dict(result="authenticated-response"), "device answered"),
    ("onsite-evidence", 2, dict(physicalOrNetworkIsolationConfirmed=False), "onsite isolation"),
    ("onsite-evidence", 2, dict(channelVersion=2), "evidence scope")])
def test_prepare_refuses_incomplete_observation(site, name, ago, changes, reason):
    site.observe(name, ago, **changes)
    site.refused("prepare", match=reason)
    assert not (site.home/"document.json").exists()


def test_prepare_refuses_a_live_or_unknown_device(site):
    site.refused("prepare", match="revoked channel required", node=site.fleet["node3"])
    site.refused("prepare", match="not in the committed batch", node=new_id("nod"))


def test_interrupted_publication_needs_its_recorded_attempt(site):
    stop = dict(attemptId=str(uuid4()), grantSha256="4"*64, stoppedInterval="after-container-stop-without-floor")
    path = site.write("termination", stop)
    site.departed.clear()
    site.refused("prepare", match="onsite interruption evidence differs", termination=path)
    site.observe("onsite-evidence", 2, overlapTermination=stop, result="isolated-interrupted-publication")
    # The database guard finds no such attempt. The rehearsal shows that before anyone signs.
    site.refused("prepare", error=psycopg.Error, termination=path)
    assert not (site.home/"document.json").exists()


class Renewed(Site):
    """After the first withdrawal the four survivors finish further regular batches."""

    def __init__(self, tmp_path, dsn, epoch, monkeypatch, *, withdraw=True):
        super().__init__(tmp_path, dsn, epoch)
        import node_transition_closure as closure
        stub_departures(monkeypatch, self)
        # The real attestation check needs a device installation. This one keeps its binding to the proposal.
        def attested(conn, state, value, raw, files):
            if value != dict(nodeId=json.loads(raw)["nodeId"], proposal=digest(raw)):
                raise ValueError("device finalization differs")
        monkeypatch.setattr(closure, "verify_device_finalization", attested)
        self.archives = self.root/"leaf-rotation-finalized"
        self.archives.mkdir()
        self.material, self.operation = {}, str(uuid4())
        manifest = json.loads(self.batch)
        self.control = manifest["nextControlCertificateSHA256"]
        with psycopg.connect(dsn, autocommit=True) as db:
            db.execute("INSERT INTO sv_transition.operations(operation,scope,batch,plan_digest,digest,phase) "
                       "VALUES(%s,%s,%s,'fixture',%s,'complete')",
                       (self.operation, self.tenant+"/"+epoch, uuid4().hex*2, uuid4().hex*2))
        self.versions = {node: (2, "a"*64) for node in self.fleet.values()}
        self.first = signed_control(self.tenant, epoch)
        # Reissue the first batch with a control key held by the fixture, so it can also sign the archive.
        self.issue(self.fleet.values(), advance=False)
        if not withdraw:
            return
        self.run("prepare")
        self.sign()
        self.stored = self.run("record")
        (self.home/"document.json").unlink()

    def issue(self, nodes, *, advance=True, finalize=True, close=True):
        import peer_policy_phase as phase
        key, cert = signed_control(self.tenant, self.epoch) if advance else self.first
        control, fingerprint = pem(cert), cert_digest(cert)
        rotation, nodes = uuid4().hex, sorted(nodes)
        common = dict(tenantId=self.tenant, recoveryEpoch=self.epoch, nextControlCertificateSHA256=fingerprint)
        self.bundles, rows = {}, []
        for path in self.commits.iterdir():
            path.unlink()
        for node in nodes:
            before, old = self.versions.get(node, (1, "9"*64))
            version, new = (before+1, uuid4().hex*2) if advance else (before, old)
            proposal = dict(common, schemaVersion=phase.SCHEMA, rotationId=rotation, nodeId=node,
                            currentChannelVersion=version-1, targetChannelVersion=version,
                            currentNodeCertificateSHA256=old, nextNodeCertificateSHA256=new,
                            currentPeerPolicyVersion=6, overlapPeerPolicyVersion=7, finalPeerPolicyVersion=8,
                            **{name: "b"*64 for name in ("currentPeerPolicySHA256", "overlapPeerPolicySHA256",
                                                       "finalPeerPolicySHA256", "floorObservationSHA256")})
            raw = phase.canonical(proposal)
            self.bundles[node] = raw, proposal, {"control-cert.pem": control}
            rows.append(dict(nodeId=node, proposalDigest=phase.digest(raw)))
            body = phase.commit_body(proposal, raw)
            (self.commits/(node+".json")).write_bytes(phase.canonical(dict(
                body, controlSignature=key.sign(phase.canonical(body)+b"\n").hex())))
            self.versions[node] = version, new
        manifest = dict(common, batchId=rotation, schemaVersion=phase.BATCH_SCHEMA, nodes=rows,
                        currentControlCertificateSHA256=self.control)
        self.batch, self.control = phase.canonical(manifest), fingerprint
        folder = self.home/("bundle-"+rotation)
        folder.mkdir()
        self.material[str(folder)] = self.batch, manifest, self.bundles
        (self.root/"control-cert.pem").write_bytes(control)
        self.journal = dict(phase="finalized" if finalize else "switched", bundlePath=str(folder), stagedNodeIds=nodes)
        closes = {node: canonical(dict(nodeId=node, proposal=digest(self.bundles[node][0]))).decode() for node in nodes}
        with psycopg.connect(self.dsn, autocommit=True) as db:
            for node in nodes:
                version, pin = self.versions[node]
                if advance:
                    db.execute("UPDATE inv.node_channels SET version=%s,certificate_sha256=%s WHERE node_id=%s",
                               (version, pin, node))
                if finalize and close:
                    db.execute("INSERT INTO sv_transition.closed_node_steps VALUES(%s,%s,%s,%s,%s)",
                               (self.operation, node, pin, version, digest(closes[node].encode())))
        body = dict(schemaVersion="saintvision-lan-finalized-batch:3", batchManifest=self.batch.decode(),
                    journalRaw=canonical(self.journal).decode(), nodeFinalizations=closes)
        self.archive = self.archives/(rotation+".json")
        if finalize:
            self.archive.write_bytes(phase.canonical(dict(
                body, controlSignature=key.sign(phase.canonical(body)).hex())))
        return self.archive

    def pilot(self):
        import peer_policy_phase as phase
        value = super().pilot()
        value._batch_material = lambda path: self.material[str(path)]
        value._batch_archive_path = lambda root, batch: root/"leaf-rotation-finalized"/(batch["batchId"]+".json")
        value._canonical_json = phase.canonical
        value.worker_rotation = SimpleNamespace(_require_settled_archive=lambda path: path.stat(),
                                                _history_bytes=lambda path, limit: path.read_bytes())
        return value

    def fail(self, node):
        """Quarantine, revoke and observe the next failed device."""
        self.node = node
        version, pin = self.versions[node]
        for entry in self.nodes:
            if entry["nodeId"] == node:
                entry["credentialRevoked"] = True
        with psycopg.connect(self.dsn, autocommit=True) as db:
            db.execute("UPDATE inv.nodes SET status='quarantined' WHERE node_id=%s", (node,))
            db.execute("SELECT set_config('inv.tenant_id',%s,false)", (self.tenant,))
            revoke_channel(db, NodePrincipal(self.tenant, node), expected_version=version)
        live = [item for item in self.bundles if item not in self.departed and item != node]
        self.depart(node, version+1, pin, {item: self.versions[item][0] for item in live})
        self.observed(node)

    def observed(self, node):
        self.node = node
        version, pin = self.versions[node]
        for name, ago in (("first-probe", 90), ("second-probe", 1), ("onsite-evidence", 2)):
            self.observe(name, ago, certificate=pin, channelVersion=version+1)
        self.write("roster", {slot: item for slot, item in self.fleet.items()
                              if item == node or item in self.bundles and item not in self.departed})

    def rows(self):
        return super().rows()-1

    def refused_after_first(self, match):
        with pytest.raises(ValueError, match=match):
            self.run("prepare")
        assert not (self.home/"document.json").exists()


def signed_control(tenant, epoch):
    key = Ed25519PrivateKey.generate()
    return key, issue(*ca_pair(), key.public_key(), f"spiffe://saintvision.ai/tenant/{tenant}/control-plane/epoch/{epoch}")


@pytest.fixture
def renewed(tmp_path, database, monkeypatch, site_modules):
    return Renewed(tmp_path, *database, monkeypatch)


def test_second_withdrawal_follows_two_finished_batches(renewed):
    survivors = [renewed.fleet[slot] for slot in ("node1", "node3", "node4", "node5")]
    renewed.issue(survivors)
    renewed.issue(survivors)
    renewed.fail(renewed.fleet["node4"])
    renewed.run("prepare")
    doc = json.loads((renewed.home/"document.json").read_bytes())
    assert doc["receipt"]["generation"] == 2 and doc["previouslyRemoved"] == {} and "node2" not in doc["original"]
    renewed.sign()
    second = renewed.run("record")
    assert second["previousReceiptSha256"] == renewed.stored["receiptSha256"]
    assert renewed.run("record") == second and renewed.rows() == 1
    # The next loss in the same batch needs no lineage. It continues the same receipt chain.
    (renewed.home/"document.json").unlink()
    renewed.fail(renewed.fleet["node5"])
    renewed.refused_after_first("original roster differs")
    renewed.write("roster", {slot: item for slot, item in renewed.fleet.items() if slot != "node2"})
    renewed.run("prepare")
    renewed.sign()
    third = renewed.run("record")
    assert third["generation"] == 3 and third["previousReceiptSha256"] == second["receiptSha256"]
    with psycopg.connect(renewed.dsn) as db:
        scope = dict(tenant=renewed.tenant, epoch=renewed.epoch)
        origin = third["originalCommitSha256"]
        assert receipt.read_chain(db, original_commit_sha256=origin, **scope) == [renewed.stored, second, third]
        with pytest.raises(ValueError, match="different committed fleet"):
            receipt.read_chain(db, original_commit_sha256=renewed.stored["originalCommitSha256"], **scope)
        facts = receipt.read_withdrawn_devices(db, **scope)
        assert facts[renewed.fleet["node4"]]["withdrawnVersion"] == 6
        from node_overlap_recovery import remaining_fleet
        versions = {node: 4 for node in survivors}
        assert remaining_fleet(db, renewed.tenant, renewed.epoch, origin, versions) == (
            {renewed.fleet["node1"]: 4, renewed.fleet["node3"]: 4}, third["receiptSha256"])
        # Evidence altered or removed inside the database no longer verifies.
        rows = db.execute("""SELECT approval,signatures,confirmed_at,receipt,work_snapshot,original_commit,
            evidence_records,authorization_id::text,removed_node,removed_slot,generation
            FROM sv_transition.membership_withdrawals WHERE tenant=%s ORDER BY generation""",
            (renewed.tenant,)).fetchall()
        check = lambda value: receipt.verify_withdrawal_rows(value, renewed.tenant, renewed.epoch, db)
        assert len(check(rows)) == 3
        for altered in (rows[1:], [rows[0], rows[2]], [rows[1], rows[0], rows[2]]):
            with pytest.raises(ValueError):
                check(altered)
        evidence = dict(rows[1][6])
        for value in (None, evidence["lineage"][:-2]+"20"):
            changed = {**evidence, "lineage": value} if value else {k: v for k, v in evidence.items() if k != "lineage"}
            with pytest.raises(ValueError, match="complete lineage"):
                check([rows[0], (*rows[1][:6], changed, *rows[1][7:]), rows[2]])


def test_second_withdrawal_from_a_batch_waiting_for_closes(renewed):
    survivors = [node for node in renewed.fleet.values() if node != renewed.node]
    renewed.issue(survivors)
    renewed.issue(survivors, finalize=False)
    renewed.fail(renewed.fleet["node5"])
    renewed.run("prepare")
    renewed.sign()
    assert renewed.run("record")["generation"] == 2


@pytest.mark.parametrize("fault,reason", [
    ("missing-archive", "missing or ambiguous"), ("duplicate-archive", "missing or ambiguous"),
    ("altered-archive", None), ("missing-close", "differ from the ledger"), ("skipped-version", "not consecutive"),
    ("open-departure", "DEPARTURE_NOT_CLOSED"), ("unsigned-loss", "registered roster differs"),
    ("other-batch-departure", "belongs to another batch"), ("unsigned-join", "without a signed registration"),
    ("first-batch-missing", "missing or ambiguous"), ("swapped-slots", "signed fleet differs from its lineage")])
def test_broken_lineage_is_refused(renewed, fault, reason):
    survivors = [node for node in renewed.fleet.values() if node != renewed.node]
    start = renewed.archive
    middle = renewed.issue(survivors, close=fault != "missing-close")
    if fault == "skipped-version":
        node = survivors[0]
        renewed.versions[node] = renewed.versions[node][0]+1, uuid4().hex*2
        with psycopg.connect(renewed.dsn, autocommit=True) as db:
            db.execute("UPDATE inv.node_channels SET version=%s,certificate_sha256=%s WHERE node_id=%s",
                       (*renewed.versions[node], node))
    loss = fault in ("unsigned-loss", "open-departure", "other-batch-departure")
    members = survivors[1:] if loss else survivors
    if fault == "unsigned-join":
        new = new_id("nod")
        renewed.nodes.append(dict(nodeId=new))
        renewed.fleet["node2"] = new
        members = [*survivors, new]
    if loss:
        renewed.nodes[0]["credentialRevoked"] = True
        if fault != "unsigned-loss":
            # "other-batch": signed for survivors which had already advanced, but naming the earlier batch.
            ahead = fault == "other-batch-departure"
            renewed.depart(survivors[0], 4, "7"*64, {node: 3+ahead for node in members}, closed=ahead)
    renewed.issue(members)
    renewed.fail(renewed.fleet["node4"])
    if fault == "missing-archive":
        middle.unlink()
    elif fault == "first-batch-missing":
        start.unlink()
    elif fault == "duplicate-archive":
        (renewed.archives/"copy.json").write_bytes(middle.read_bytes())
    elif fault == "altered-archive":
        body = json.loads(middle.read_bytes())
        body["journalRaw"] += " "
        middle.write_bytes(canonical(body))
    elif fault == "swapped-slots":
        roster = json.loads((renewed.home/"roster.json").read_bytes())
        roster["node1"], roster["node3"] = roster["node3"], roster["node1"]
        renewed.write("roster", roster)
    renewed.refused("prepare", error=(ValueError, InvalidSignature), match=reason)


def test_signed_departure_is_part_of_the_lineage(renewed):
    survivors = [node for node in renewed.fleet.values() if node != renewed.node]
    renewed.issue(survivors)
    renewed.depart(survivors[0], 4, renewed.versions[survivors[0]][1], {node: 3 for node in survivors[1:]})
    renewed.nodes[0]["credentialRevoked"] = True
    renewed.issue(survivors[1:])
    renewed.fail(renewed.fleet["node4"])
    renewed.run("prepare")
    renewed.sign()
    signed = renewed.departed[survivors[0]]
    renewed.departed[survivors[0]] = dict(signed, archiveSha256="8"*64)
    renewed.refused(match="complete lineage")
    renewed.departed[survivors[0]] = signed
    assert [row["slot"] for row in renewed.run("record")["remaining"]] == ["node3", "node5"]


def test_signed_document_cannot_replace_the_rebuilt_lineage(renewed):
    survivors = [node for node in renewed.fleet.values() if node != renewed.node]
    renewed.issue(survivors)
    renewed.fail(renewed.fleet["node4"])
    renewed.run("prepare")
    raw = (renewed.home/"document.json").read_bytes()
    doc = json.loads(raw)
    renewed.sign(canonical(dict(doc, lineage="e"*64)))
    renewed.refused(match="complete lineage")
    renewed.sign(canonical({key: value for key, value in doc.items() if key != "lineage"}))
    renewed.refused(match="complete lineage")
    renewed.sign(canonical(dict(doc, receipt=dict(doc["receipt"], generation=1, previousReceiptSha256=None))))
    renewed.refused(match="different withdrawal predecessor")
    renewed.sign(raw)
    assert renewed.run("record")["generation"] == 2


def test_ordinary_withdrawal_requires_its_closed_departure(site):
    record = site.departed.pop(site.node)
    site.refused("prepare", match="DEPARTURE_NOT_CLOSED")
    site.departed[site.node] = dict(record, archiveSha256=None)
    site.refused("prepare", match="DEPARTURE_NOT_CLOSED")
    assert not (site.home/"document.json").exists()
    site.departed[site.node] = record
    site.run("prepare")
    raw = (site.home/"document.json").read_bytes()
    doc = json.loads(raw)
    assert doc["departure"] == {name: record[name] for name in ("approvalSha256", "archiveSha256", "originalCommitSha256")}
    site.sign()
    site.departed[site.node] = dict(record, archiveSha256=None)
    site.refused(match="DEPARTURE_NOT_CLOSED")
    for name in ("approvalSha256", "archiveSha256", "originalCommitSha256"):
        site.departed[site.node] = dict(record, **{name: "7"*64})
        site.refused(match="differs from the closed departure")
    site.departed[site.node] = record
    site.sign(canonical({name: value for name, value in doc.items() if name != "departure"}))
    site.refused(match="DEPARTURE_NOT_CLOSED")
    site.sign(raw)
    assert site.run("record")["generation"] == 1


def test_prepare_refuses_what_record_would_refuse(site):
    def refused(match):
        site.refused("prepare", match=match)
        assert not (site.home/"document.json").exists()
    site.observe("onsite-evidence", 2, hostBoot="enabled")
    refused("supervision stop evidence")
    site.observe("onsite-evidence", 2)
    survivor = site.fleet["node3"]
    with psycopg.connect(site.dsn, autocommit=True) as db:
        db.execute("UPDATE inv.node_channels SET version=version+1 WHERE node_id=%s", (survivor,))
        refused("live survivor channel changed")
        db.execute("UPDATE inv.node_channels SET enabled=false,version=version+1 WHERE node_id=%s", (survivor,))
        refused("survivor channel inactive")


def test_prepare_requires_closed_assignment(site):
    with psycopg.connect(site.dsn, autocommit=True) as db:
        db.execute("UPDATE inv.tenant_controls SET kill_switch=false WHERE tenant_id=%s", (site.tenant,))
    with pytest.raises(ValueError, match="closed assignment required"):
        site.run("prepare")
    assert not (site.home/"document.json").exists()


def test_document_expires_with_its_second_observation(site):
    site.observe("second-probe", 14)
    limit = datetime.fromisoformat(site.run("prepare")["expires"])
    assert limit == site.now-timedelta(minutes=14)+timedelta(minutes=15)


def test_replay_needs_only_the_ledger(site):
    site.run("prepare")
    site.sign()
    stored = site.run("record")
    site.journal["phase"] = "staged"
    for path in site.commits.iterdir():
        path.unlink()
    assert site.run("record") == stored
    site.observe("second-probe", 2)
    with pytest.raises(ValueError, match="original signed approval"):
        site.run("record")


def test_refusal_names_only_our_own_reason():
    def text(action):
        try:
            action()
        except Exception as error:
            return command.reason(error)
    assert text(lambda: command.require(False, "fixed sentence")) == ": fixed sentence."
    assert text(lambda: int("secret")) == " (ValueError)."
    assert text(lambda: {}["secret"]) == " (KeyError)."


@pytest.mark.parametrize("batches", [0, 1, 2])
def test_first_withdrawal_follows_the_departure_through_renewals(tmp_path, database, monkeypatch, site_modules, batches):
    site = Renewed(tmp_path, *database, monkeypatch, withdraw=False)
    live = [node for node in site.fleet.values() if node != site.node]
    site.issue(live) if batches else None
    for _ in range(batches-1):
        site.issue(live)
    result = site.run("prepare")
    doc = json.loads((site.home/"document.json").read_bytes())
    assert ("lineage" in doc) == bool(batches) and doc["channelVersion"] == 3 and result["sha256"]
    raw = (site.home/"document.json").read_bytes()
    if batches:
        site.sign(canonical({name: value for name, value in doc.items() if name != "lineage"}))
        with pytest.raises(ValueError, match="complete lineage"):
            site.run("record")
    site.sign(raw)
    stored = site.run("record")
    assert stored["generation"] == 1 and stored["previousReceiptSha256"] is None and site.run("record") == stored
    with psycopg.connect(site.dsn) as db:
        fact = receipt.read_withdrawn_devices(db, tenant=site.tenant, epoch=site.epoch)[site.node]
        assert fact["departure"] == doc["departure"] and fact["withdrawnVersion"] == 4
        left = {row["nodeId"]: row["channelVersion"] for row in stored["remaining"]}
        from node_overlap_recovery import remaining_fleet
        versions = {node: site.versions[node][0] for node in site.bundles}
        assert remaining_fleet(db, site.tenant, site.epoch, stored["originalCommitSha256"], versions) == (
            left, stored["receiptSha256"])


@pytest.mark.parametrize("batches", [0, 1, 2])
def test_departed_device_is_withdrawn_before_or_after_renewal(renewed, batches):
    survivors = [node for node in renewed.fleet.values() if node != renewed.node]
    renewed.issue(survivors)
    gone = renewed.fleet["node4"]
    renewed.fail(gone)
    live = [node for node in survivors if node != gone]
    for _ in range(batches):
        renewed.issue(live)
    renewed.observed(gone)
    renewed.run("prepare")
    doc = json.loads((renewed.home/"document.json").read_bytes())
    assert "lineage" in doc and doc["channelVersion"] == 4 and doc["original"]["node4"] == gone
    assert {row["channelVersion"] for row in doc["receipt"]["remaining"]} == {3+batches}
    renewed.sign()
    second = renewed.run("record")
    assert second["generation"] == 2 and renewed.run("record") == second
    # Another device fails later. The earlier withdrawal of the departed one stays part of the path.
    (renewed.home/"document.json").unlink()
    renewed.issue(live)
    renewed.fail(renewed.fleet["node5"])
    renewed.run("prepare")
    renewed.sign()
    assert [row["slot"] for row in renewed.run("record")["remaining"]] == ["node1", "node3"]


def test_two_departed_devices_are_withdrawn_in_either_order(renewed):
    survivors = [node for node in renewed.fleet.values() if node != renewed.node]
    renewed.issue(survivors)
    first, second = renewed.fleet["node4"], renewed.fleet["node5"]
    renewed.fail(first)
    renewed.issue([node for node in survivors if node != first])
    renewed.fail(second)
    renewed.issue([renewed.fleet["node1"], renewed.fleet["node3"]])
    # The later loss goes first. The older departure then has its own path, and joins this batch's record.
    for generation, node in ((2, second), (3, first)):
        renewed.observed(node)
        renewed.write("roster", {slot: item for slot, item in renewed.fleet.items()
                                 if slot in ("node1", "node3") or item == node or generation == 3 and item == second})
        renewed.run("prepare")
        renewed.sign()
        assert renewed.run("record")["generation"] == generation
        (renewed.home/"document.json").unlink()


@pytest.mark.parametrize("interval", ["after-policy-replacement-without-floor", "after-container-stop-without-floor",
                                      "no-renewal-in-progress", "stop-not-confirmed"])
@pytest.mark.parametrize("broken", [False, True])
def test_quarantine_interval_neither_blocks_nor_proves_a_stop(site, interval, broken):
    """The quarantine receipt cannot be changed later. Only the signed onsite confirmation counts."""
    receipt_body = dict(quarantineReceipt=dict(nodeId=site.node, evidence=dict(stoppedInterval=interval)))
    with psycopg.connect(site.dsn, autocommit=True) as db:
        db.execute("""INSERT INTO inv.containment_requests(tenant_id,request_id,subject_id,key,reason_code,operation,node_id,
            request_hash,response) VALUES(%s,%s,'fixture','fixture','incident','quarantine',%s,%s,%s)""",
            (site.tenant, uuid4(), site.node, "a"*64, psycopg.types.json.Jsonb(receipt_body)))
    powered_off = dict(hostBoot="powered-off-physically-isolated",
                       stopConfirmation=dict(power="disconnected", equipment="recovered"))
    running = dict(nodeContainer="stopped", restartPolicy="disabled", workContainers="running")
    for changes in (dict(stopConfirmation=None), dict(stopConfirmation=interval), dict(stopConfirmation=running),
                    dict(powered_off, stopConfirmation=dict(power="disconnected")),
                    dict(powered_off, hostBoot="inactive-disabled")):
        site.observe("onsite-evidence", 2, **changes)
        site.refused("prepare", match="supervision stop evidence")
    site.observe("onsite-evidence", 2, **(powered_off if broken else {}))
    site.run("prepare")
    site.sign()
    assert site.run("record")["removedNodeId"] == site.node


class Restored:
    """Signed backup and restore documents plus the tool output, for the latest withdrawal of a site."""

    def __init__(self, site, stored, monkeypatch, tmp_path):
        import node_withdrawal_release as release
        from contextlib import nullcontext
        self.site, self.module, self.keys = site, release, {}
        # Ciphertext, ownership and age need an installed Linux host. Their digests stay bound here.
        self.archive = "5"*64
        monkeypatch.setattr(release, "TRUST", tmp_path/"trust")
        monkeypatch.setattr(release, "secure", lambda path: path)
        monkeypatch.setattr("node_fixed_backup.secure", lambda path: path)
        monkeypatch.setattr(release, "retained_backups", lambda directory, inventory: nullcontext(lambda contents: None))
        monkeypatch.setattr(release, "verify_private_backup",
                            lambda directory, name, expected, authenticate: authenticate(name, None))
        found = {}
        monkeypatch.setattr(release, "age_authenticator", lambda identity: None)
        monkeypatch.setattr(release, "plaintext_digest", lambda identity: (
            lambda name, stream: found.update({name: self.archive}) if name == release.DATABASE else None, found))
        for role in ("withdrawal-backup", "withdrawal-restore"):
            self.keys[role] = key = Ed25519PrivateKey.generate()
            folder = tmp_path/"trust"/role
            folder.mkdir(parents=True)
            (folder/"operator.pub").write_bytes(key.public_key().public_bytes(*PEM))
            (folder/"operator.spki-sha256").write_text(digest(key.public_key().public_bytes(*SPKI)))
        with psycopg.connect(site.dsn) as db:
            oid, system, revision = db.execute("""SELECT d.oid::bigint,s.system_identifier::text,
                (SELECT version_num FROM public.alembic_version) FROM pg_database d,pg_control_system() s
                WHERE d.datname=current_database()""").fetchone()
            count, = db.execute("SELECT count(*) FROM sv_transition.membership_withdrawals").fetchone()
            gate, now = db.execute("SELECT version,clock_timestamp() FROM inv.tenant_controls WHERE tenant_id=%s",
                                   (site.tenant,)).fetchone()
            closes = db.execute("SELECT node_id,operation::text,evidence_digest,channel_version "
                                "FROM sv_transition.closed_node_steps").fetchall()
        members = []
        for row in sorted(stored["remaining"], key=lambda item: item["nodeId"]):
            version, pin = site.versions[row["nodeId"]]
            operation, evidence = next(item[1:3] for item in closes if item[0] == row["nodeId"] and item[3] == version)
            members.append(dict(nodeId=row["nodeId"], channelVersion=version, certificate=pin, operation=operation,
                                closeEvidence=evidence))
        names = [release.DATABASE, *(f"{row['nodeId']}-{role}.tar.age" for row in members for role in ("config", "state"))]
        now = now.astimezone(timezone.utc)
        self.expires = (now+timedelta(minutes=10)).isoformat()
        self.manifest = dict(sourceOid=oid, operational=dict(systemIdentifier=system), revision=revision,
                             archiveSha256=self.archive, inventory=dict(tables=[
                                 ["sv_transition", "membership_withdrawals", count]]))
        self.result = dict.fromkeys(("pinConfirmed", "contentMatched", "databasePropertiesMatched", "ownerAclMatched",
                                     "rowCountsMatched", "sequencesMatched", "rebind", "removed"), True) | dict(
            network="none", archiveSha256=self.archive, revision=revision, restoredAt=now.isoformat())
        self.backup = dict(purpose=release.BACKUP, expires=self.expires, tenant=site.tenant, epoch=site.epoch,
                           receiptSha256=stored["receiptSha256"], originalCommitSha256=stored["originalCommitSha256"],
                           gateVersion=gate, members=members, backups=dict.fromkeys(names, "6"*64))

    def run(self, *, manifest=None, result=None, backup=None, restore=None, resign=True):
        site, raw = self.site, {}
        raw["manifest"] = canonical(self.manifest | (manifest or {}))
        raw["restore-result"] = canonical(self.result | dict(manifestSha256=digest(raw["manifest"])) | (result or {}))
        raw["backup"] = canonical(self.backup | (backup or {}))
        raw["restore"] = canonical(dict(
            purpose=self.module.TOOL_RESTORE, expires=self.expires, backupSha256=digest(raw["backup"]),
            restored=self.backup["backups"], receiptSha256=self.backup["receiptSha256"],
            manifestSha256=digest(raw["manifest"]), resultSha256=digest(raw["restore-result"]),
            restoredAt=json.loads(raw["restore-result"])["restoredAt"]) | (restore or {}))
        for name in ("backup", "restore"):
            purpose = json.loads(raw[name])["purpose"]
            raw[name+"-signature"] = self.keys["withdrawal-"+name].sign(purpose.encode()+b"\0"+raw[name])
        values = {name: site.write(name, value) for name, value in raw.items()} | {
            "state": site.root, "commits": site.commits, "backups": site.home, "recovery-identity": site.home/"identity"}
        argv = ["record-restore", *(str(item) for name, value in values.items() for item in ("--"+name, value))]
        return command.run(site.pilot(), command.parser().parse_args(argv))

    def releases(self):
        with psycopg.connect(self.site.dsn) as db:
            return db.execute("""SELECT count(*) FROM sv_transition.withdrawal_releases r JOIN
                sv_transition.membership_withdrawals w USING(authorization_id) WHERE w.tenant=%s""",
                (self.site.tenant,)).fetchone()[0]


def revoked_before_stage(site, certificate="8"*64):
    """The device left while the batch was being installed. It kept its old certificate and was never staged."""
    with psycopg.connect(site.dsn, autocommit=True) as db:
        # The fixture starts one version later. Only this setup connection may step back.
        db.execute("SET session_replication_role=replica")
        db.execute("UPDATE inv.node_channels SET version=2,certificate_sha256=%s WHERE node_id=%s", (certificate, site.node))
    site.journal["stagedNodeIds"] = sorted(set(site.bundles)-{site.node})
    for name, ago in (("first-probe", 90), ("second-probe", 1), ("onsite-evidence", 2)):
        site.observe(name, ago, certificate=certificate, channelVersion=2)
    return certificate


def test_device_which_left_before_its_installation(tmp_path, database, monkeypatch, site_modules):
    site = Renewed(tmp_path, *database, monkeypatch, withdraw=False)
    certificate = revoked_before_stage(site)
    remaining = {node: 2 for node in site.fleet.values() if node != site.node}

    def refused(action="prepare", match="committed batch scope differs"):
        with pytest.raises(ValueError, match=match):
            site.run(action)
        with psycopg.connect(site.dsn) as db:
            assert db.execute("SELECT count(*) FROM sv_transition.membership_withdrawals WHERE tenant=%s",
                              (site.tenant,)).fetchone() == (0,)
    refused()  # The recorded departure says the new certificate was installed.
    site.depart(site.node, 2, certificate, remaining, installed=False, batch="7"*64)
    refused()
    site.depart(site.node, 2, certificate, remaining, installed=False, closed=False)
    refused(match="DEPARTURE_NOT_CLOSED")
    site.depart(site.node, 2, certificate, remaining, installed=False)
    staged = site.journal["stagedNodeIds"]
    for changed in (staged[1:], [*staged, staged[0]], [*staged[1:], "nod_"+"Z"*26]):
        site.journal["stagedNodeIds"] = changed
        refused()
    site.journal["stagedNodeIds"] = staged
    site.run("prepare")
    site.sign()
    site.journal["stagedNodeIds"] = staged[1:]
    refused("record")
    site.journal["stagedNodeIds"] = staged
    stored = site.run("record")
    assert stored["removedNodeId"] == site.node and site.run("record") == stored
    restored = Restored(site, stored, monkeypatch, tmp_path)
    site.journal["stagedNodeIds"] = staged[1:]
    with pytest.raises(ValueError, match="committed batch scope differs"):
        restored.run()
    site.journal["stagedNodeIds"] = staged
    assert restored.run()["receiptSha256"] == stored["receiptSha256"] and restored.releases() == 1


@pytest.fixture
def restored(renewed, monkeypatch, tmp_path):
    return Restored(renewed, renewed.stored, monkeypatch, tmp_path)


def test_restore_result_is_recorded_for_the_latest_withdrawal(restored):
    result = restored.run()
    assert result["receiptSha256"] == restored.backup["receiptSha256"] and restored.releases() == 1
    assert result["gateVersion"] == restored.backup["gateVersion"]
    assert restored.site.rows() == 0  # nothing else was withdrawn, and assignment is still closed


@pytest.mark.parametrize("part,changes,reason", [
    ("manifest", dict(sourceOid=1), "another database"),
    ("manifest", dict(operational=dict(systemIdentifier="1")), "another database"),
    ("manifest", dict(revision="0001"), "did not verify this backup"),
    ("manifest", dict(inventory=dict(tables=[["sv_transition", "membership_withdrawals", 0]])), "predates the withdrawal"),
    ("manifest", dict(inventory=dict(tables=[])), "predates the withdrawal"),
    ("manifest", dict(archiveSha256="7"*64), "did not verify this backup"),
    ("result", dict(contentMatched=False), "did not verify this backup"),
    ("result", dict(manifestSha256="7"*64), "did not verify this backup"),
    ("result", dict(restoredAt="2020-01-01T00:00:00+00:00"), "restore time"),
    ("result", dict(restoredAt="2999-01-01T00:00:00+00:00"), "restore time"),
    ("restore", dict(restoredAt="2020-01-01T00:00:00+00:00"), "restore time"),
    ("restore", dict(resultSha256="7"*64), "another tool result"),
    ("restore", dict(receiptSha256="7"*64), "restore report differs"),
    ("backup", dict(gateVersion=999), "scope differs"), ("backup", dict(receiptSha256="7"*64), "scope differs")])
def test_unproved_restore_is_refused(restored, part, changes, reason):
    with pytest.raises(ValueError, match=reason):
        restored.run(**{part: changes})
    assert restored.releases() == 0


def test_restore_must_name_every_live_survivor(restored):
    members = restored.backup["members"]
    for changed, reason in ((members[1:], "survivor set differs"),
                            ([dict(members[0], certificate="7"*64), *members[1:]], "another channel"),
                            ([dict(members[0], closeEvidence="7"*64), *members[1:]], "completed close required")):
        with pytest.raises(ValueError, match=reason):
            restored.run(backup=dict(members=changed))
    manifest = dict(archiveSha256="7"*64)
    with pytest.raises(ValueError, match="differs from the restored archive"):
        restored.run(manifest=manifest, result=manifest)
    assert restored.releases() == 0
