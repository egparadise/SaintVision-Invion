"""Disposable PostgreSQL only. Registration evidence of a replaced slot, and the lineage through it."""
from datetime import timedelta
from unittest.mock import patch
import json
from uuid import uuid4

import psycopg
import pytest
from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from psycopg.types.json import Jsonb

import node_replacement_registration as registration
import node_requester_identity as requester
import peer_policy_phase as peer
import pg_withdrawal_command as fixture
from inv.ids import new_id
from inv.node_channels import node_uri, provision_channel
from inv.tooling import NodePrincipal
from lan_pki import ca_pair, fingerprint, issue, pem
from node_departure_receipt import canonical, digest
from pg_withdrawal_command import database, site_modules  # noqa: F401


class Replaced(fixture.Renewed):
    """The first device failed during an interrupted publication. A new device took its slot."""

    def __init__(self, tmp_path, dsn, epoch, monkeypatch, *, enroll=True):
        self.enroll = enroll
        super().__init__(tmp_path, dsn, epoch, monkeypatch)

    def run(self, action, **changes):
        if hasattr(self, "stored"):
            return super().run(action, **changes)

        # Recreate a historical record only. All signature and database
        # checks stay active, and the normal CLI guard applies on replay.
        command = fixture.command
        original = command.require

        def historical_check(condition, message):
            if message != command.LEGACY_REFUSAL:
                original(condition, message)

        if action == "prepare":
            self.departed.clear()
            changes["termination"] = self.write("termination", self.interrupt())
        with patch.object(command, "require", historical_check):
            result = super().run(action, **changes)
        if action == "record":
            assert super().run("record", **changes) == result
            if self.enroll:
                self.stored = result
                self.register()
        return result

    def interrupt(self):
        """Store an expired final-publication attempt, as the database holds it after the device stopped."""
        receipts = {path.stem: path.read_bytes() for path in self.commits.iterdir()}
        from node_overlap_recovery import committed_fleet
        origin, _ = committed_fleet(self.batch, self.bundles, receipts, (self.root/"control-cert.pem").read_bytes())
        with psycopg.connect(self.dsn, autocommit=True) as db:
            db.execute("SELECT set_config('inv.tenant_id',%s,false),set_config('TimeZone','UTC',false)", (self.tenant,))
            issued, = db.execute("SELECT clock_timestamp()").fetchone()
            ends = issued+timedelta(seconds=1)
            grant = canonical(dict(id=str(uuid4()), issuedAt=issued.isoformat(), expiresAt=ends.isoformat()))
            stop = dict(attemptId=str(uuid4()), grantSha256=digest(grant),
                        stoppedInterval="after-container-stop-without-floor")
            db.execute("""INSERT INTO sv_transition.overlap_attempts(attempt_id,tenant,epoch,node_id,original_commit,
                tip,grant_sha,grant_bytes,signatures,issued_at,expires_at)
                VALUES(%s,%s,%s,%s,%s,NULL,%s,%s,%s,%s,%s)""",
                (stop["attemptId"], self.tenant, self.epoch, self.node, origin, digest(grant), grant, b"{}", issued, ends))
            db.execute("SELECT pg_sleep(1.1)")
        self.observe("onsite-evidence", 2, overlapTermination=stop, result="isolated-interrupted-publication")
        self.stop = stop
        return stop

    def signatures(self, raw):
        purpose = json.loads(raw)["purpose"]
        return dict(requester=self.keys[self.requester].sign(requester.request_message(purpose, raw)).hex(),
                    approvals={person: key.sign(purpose.encode()+b"\0"+raw).hex()
                               for person, key in self.keys.items() if person != self.requester})

    def register(self, *, grant=None, signatures=None, floor=None, ready=True, archive=None, lifetime=600):
        self.added = new_id("nod")
        principal, key = NodePrincipal(self.tenant, self.added), Ed25519PrivateKey.generate()
        cert = issue(*ca_pair(), key.public_key(), node_uri(principal, self.epoch), address="127.0.0.1")
        self.leaf, leaf = pem(cert), fingerprint(cert)
        survivors = sorted(node for node in self.fleet.values() if node != self.node)
        disposition = dict(originalCommitSha256=self.stored["originalCommitSha256"], removedNodeId=self.node,
                           withdrawalReceiptSha256=self.stored["receiptSha256"], termination=self.stop,
                           withdrawalApprovalSha256=self.stored["approvalSha256"],
                           finalized={node: "c"*64 for node in survivors})
        self.predecessor = archive or canonical(dict(interruptedWithdrawal=disposition, fixture=self.added))
        with psycopg.connect(self.dsn) as db:
            db.execute("SET LOCAL TimeZone='UTC'")
            now, = db.execute("SELECT clock_timestamp()").fetchone()
            doc = dict(purpose=registration.PURPOSE, id=str(uuid4()), tenant=self.tenant, epoch=self.epoch,
                       requester=self.requester, expires=(now+timedelta(seconds=lifetime)).isoformat(), slot="node2",
                       added=self.added, nonce=uuid4().hex*2, certificate=leaf, csr="c"*64,
                       previousArchive=digest(self.predecessor), disposition=disposition, uncheckedFingerprints=0)
            raw = canonical({**doc, **(grant or {})})
            db.execute("SELECT set_config('inv.tenant_id',%s,true)", (self.tenant,))
            db.execute("INSERT INTO inv.nodes(tenant_id,node_id,status,recovery_epoch) VALUES(%s,%s,'online',%s)",
                       (self.tenant, self.added, self.epoch))
            assert provision_channel(db, principal, epoch=self.epoch, endpoint="https://fixture.invalid",
                certificate_der=cert.public_bytes(serialization.Encoding.DER), expected_version=0) == 1
            policy = canonical(dict(tenantId=self.tenant, nodeId=self.added, recoveryEpoch=self.epoch, version=1,
                                    clientFingerprints=["d"*64], expiresAt=doc["expires"]))
            withdrawal, = db.execute("SELECT authorization_id FROM sv_transition.membership_withdrawals WHERE tenant=%s",
                                     (self.tenant,)).fetchone()
            registered, = db.execute("""INSERT INTO sv_transition.replacement_enrollments(withdrawal_id,grant_id,nonce,
                node_id,certificate,approval,signatures,unchecked,retired_config,policy,registered_at)
                VALUES(%s,%s,%s,%s,%s,%s,%s,0,%s,%s,clock_timestamp()) RETURNING registered_at""",
                (withdrawal, doc["id"], doc["nonce"], self.added, leaf, raw, Jsonb(signatures or self.signatures(raw)),
                 Jsonb(dict(nodeId=self.node, credentialRevoked=True)), policy)).fetchone()
            if ready:
                body = dict(schemaVersion="saintvision-node-peer-policy-floor:2", tenantId=self.tenant,
                            nodeId=self.added, recoveryEpoch=self.epoch, nonce=doc["nonce"], journalUID=1000,
                            observedAt=int(registered.timestamp())+1, certificateDER_SHA256=leaf, peerPolicyVersion=1,
                            peerPolicySHA256=digest(policy), servingPID=1, plainServingProcess=True,
                            **{name: "a"*64 for name in ("floorSHA256", "journalIdentitySHA256",
                                                       "servingProcessSHA256", "servingExecutableSHA256")})
                body.update(floor or {})
                signed = canonical(dict(body, nodeSignature=key.sign(peer.DOMAIN+peer.floor_canonical(body)).hex()))
                db.execute("INSERT INTO sv_transition.replacement_readiness VALUES(%s,%s,%s,clock_timestamp())",
                           (doc["id"], signed, digest(signed)))
        self.grant = doc
        (self.archives/"predecessor.json").write_bytes(self.predecessor)
        self.fleet = dict(self.fleet, node2=self.added)
        self.nodes[1] = dict(nodeId=self.added)

    def verify(self, **changes):
        values = dict(predecessor_archive=self.predecessor, certificate_pem=self.leaf) | changes
        with psycopg.connect(self.dsn) as db:
            before = self.facts(db)
            try:
                return registration.verify_registered_replacement(db, dict(tenantId=self.tenant, epoch=self.epoch), **values)
            finally:
                db.commit()
                assert self.facts(db) == before

    def facts(self, db):
        return db.execute("""SELECT (SELECT jsonb_agg(to_jsonb(c) ORDER BY node_id) FROM inv.node_channels c
            WHERE tenant_id=%(t)s),(SELECT to_jsonb(k) FROM inv.tenant_controls k WHERE tenant_id=%(t)s),
            (SELECT count(*) FROM sv_transition.replacement_readiness)""", dict(t=self.tenant)).fetchone()


@pytest.fixture
def replaced(tmp_path, database, monkeypatch, site_modules):  # noqa: F811
    from functools import partial
    monkeypatch.setattr(registration, "secure", lambda path: path)
    monkeypatch.setattr(registration, "approved", partial(registration.approved, trust=tmp_path/"trust"))
    return lambda **options: Replaced(tmp_path, *database, monkeypatch, **options)


def renew_channel(site, node, change="version=version+1"):
    with psycopg.connect(site.dsn, autocommit=True) as db:
        db.execute("UPDATE inv.node_channels SET "+change+" WHERE node_id=%s", (node,))


def test_registered_replacement_is_verified_again(replaced):
    site = replaced()
    result = site.verify()
    assert result["registeredMembers"] == site.fleet and result["channelVersion"] == 1
    assert (result["slot"], result["removedNodeId"], result["addedNodeId"]) == ("node2", site.node, site.added)
    with psycopg.connect(site.dsn) as db:
        path, raw = registration.replacement_archive(db, dict(tenantId=site.tenant, epoch=site.epoch), site.root)
        assert path.name == "predecessor.json" and raw == site.predecessor
    (site.archives/"copy.json").write_bytes(site.predecessor)
    with psycopg.connect(site.dsn) as db, pytest.raises(ValueError, match="missing or ambiguous"):
        registration.replacement_archive(db, dict(tenantId=site.tenant, epoch=site.epoch), site.root)
    (site.archives/"copy.json").unlink()
    (site.archives/"predecessor.json").write_bytes(site.predecessor+b" ")
    with psycopg.connect(site.dsn) as db, pytest.raises(ValueError, match="missing or ambiguous"):
        registration.replacement_archive(db, dict(tenantId=site.tenant, epoch=site.epoch), site.root)
    with pytest.raises(ValueError, match="signed predecessor"):
        site.verify(predecessor_archive=canonical(json.loads(site.predecessor) | dict(extra=1)))
    other = pem(issue(*ca_pair(), Ed25519PrivateKey.generate().public_key(),
                      node_uri(NodePrincipal(site.tenant, site.added), site.epoch), address="127.0.0.1"))
    with pytest.raises(ValueError, match="registered replacement certificate"):
        site.verify(certificate_pem=other)


def test_live_channel_must_match_the_requested_renewal(replaced):
    site = replaced()
    with psycopg.connect(site.dsn) as db:
        principal = NodePrincipal(site.tenant, site.added)
        cert = issue(*ca_pair(), Ed25519PrivateKey.generate().public_key(), node_uri(principal, site.epoch),
                     address="127.0.0.1")
        assert provision_channel(db, principal, epoch=site.epoch, endpoint="https://fixture.invalid",
            certificate_der=cert.public_bytes(serialization.Encoding.DER), expected_version=1) == 2
    with pytest.raises(ValueError, match="channel changed before renewal"):
        site.verify()
    later = site.verify(first_renewal=False)
    assert (later["channelVersion"], later["certificate"]) == (2, fingerprint(cert))
    renew_channel(site, site.added)
    with pytest.raises(ValueError, match="not current"):
        site.verify(first_renewal=False)


@pytest.mark.parametrize("statement", [
    "UPDATE inv.node_channels SET enabled=false,version=version+1 WHERE node_id=%s",
    "UPDATE inv.nodes SET status='quarantined' WHERE node_id=%s"])
def test_unavailable_replacement_is_refused(replaced, statement):
    site = replaced()
    with psycopg.connect(site.dsn, autocommit=True) as db:
        db.execute(statement, (site.added,))
    with pytest.raises(ValueError, match="not current"):
        site.verify()


@pytest.mark.parametrize("options,error,reason", [
    (dict(ready=False), ValueError, "handover is incomplete"),
    (dict(lifetime=-1), ValueError, "outside its approval"), (dict(lifetime=3600), ValueError, "outside its approval"),
    (dict(grant=dict(slot="node3")), ValueError, "withdrawal receipt differs"),
    (dict(grant=dict(nonce="e"*64)), ValueError, "differs from its signed approval"),
    (dict(grant=dict(certificate="e"*64)), ValueError, "differs from its signed approval"),
    (dict(grant=dict(uncheckedFingerprints=1)), ValueError, "differs from its signed approval"),
    (dict(grant=dict(previousArchive="e"*64)), ValueError, "signed predecessor"),
    (dict(floor=dict(nonce="e"*64)), ValueError, "nonce differs"),
    (dict(floor=dict(peerPolicySHA256="e"*64)), ValueError, "floor predates enrollment or differs"),
    (dict(floor=dict(observedAt=1)), ValueError, None),
    (dict(signatures=dict(requester="0"*128, approvals={str(uuid4()): "0"*128, str(uuid4()): "0"*128})),
     InvalidSignature, None)])
def test_recorded_but_unproved_replacement_is_refused(replaced, options, error, reason):
    site = replaced(enroll=False)
    site.register(**options)
    with pytest.raises(error, match=reason):
        site.verify()


def test_unregistered_fleet_has_no_replacement(replaced):
    site = replaced(enroll=False)
    with psycopg.connect(site.dsn) as db:
        assert registration.replacement_archive(db, dict(tenantId=site.tenant, epoch=site.epoch), site.root) is None
    with pytest.raises(ValueError, match="registered replacement missing"):
        registration.verify_registered_replacement(psycopg.connect(site.dsn), dict(tenantId=site.tenant, epoch=site.epoch),
                                                   predecessor_archive=b"{}", certificate_pem=b"")


def renewed_fleet(replaced, monkeypatch, batches=1):
    """The replaced fleet of five finishes regular batches. Every advance is audited as a provision."""
    site = replaced()
    site.versions[site.added] = 1, site.grant["certificate"]
    for _ in range(batches):
        renew(site, site.fleet.values())
    with psycopg.connect(site.dsn, autocommit=True) as db:
        db.execute("UPDATE inv.nodes SET heartbeat_at=%s WHERE node_id=%s", (site.now-timedelta(hours=4), site.added))
    return site


def renew(site, nodes):
    site.issue(nodes)
    for node, item in site.bundles.items():
        item[2]["previous-node-cert.pem"] = site.leaf if node == site.added else b"unused"
    if site.added in site.bundles:
        with psycopg.connect(site.dsn, autocommit=True) as db:
            db.execute("""INSERT INTO inv.node_channel_audit(tenant_id,node_id,version,action,certificate_sha256)
                VALUES(%s,%s,%s,'provision',%s)""", (site.tenant, site.added, *site.versions[site.added]))


@pytest.mark.parametrize("slot", ["node4", "node2"])
@pytest.mark.parametrize("batches", [1, 2])
def test_withdrawal_after_the_replaced_fleet_renewed(replaced, monkeypatch, slot, batches):
    site = renewed_fleet(replaced, monkeypatch, batches)
    failed = site.fleet[slot]
    site.fail(failed)
    # It also stays possible after the remaining four finished another batch.
    renew(site, [node for node in site.fleet.values() if node != failed])
    site.observed(failed)
    (site.home/"document.json").unlink(missing_ok=True)
    site.run("prepare")
    site.sign()
    stored = site.run("record")
    assert stored["generation"] == 2 and stored["removedSlot"] == slot and len(stored["remaining"]) == 4
    with psycopg.connect(site.dsn) as db:
        evidence, = db.execute("""SELECT evidence_records->>'lineage' FROM sv_transition.membership_withdrawals
            WHERE tenant=%s AND generation=2""", (site.tenant,)).fetchone()
    steps = [step["kind"] for step in json.loads(bytes.fromhex(evidence))["steps"]]
    assert steps == ["replacement", *["batch"]*batches, "departure", "batch"]


@pytest.mark.parametrize("fault,reason", [
    ("archive", "missing or ambiguous"), ("certificate", None), ("history", "channel history differs")])
def test_lineage_refuses_an_unproved_replacement(replaced, monkeypatch, fault, reason):
    site = renewed_fleet(replaced, monkeypatch)
    site.fail(site.fleet["node4"])
    (site.home/"document.json").unlink(missing_ok=True)
    if fault == "archive":
        (site.archives/"predecessor.json").unlink()
    elif fault == "certificate":
        site.bundles[site.added][2]["previous-node-cert.pem"] = pem(issue(
            *ca_pair(), Ed25519PrivateKey.generate().public_key(),
            node_uri(NodePrincipal(site.tenant, site.added), site.epoch), address="127.0.0.1"))
        reason = "registered replacement certificate"
    else:
        with psycopg.connect(site.dsn, autocommit=True) as db:
            db.execute("""INSERT INTO inv.node_channel_audit(tenant_id,node_id,version,action,certificate_sha256)
                VALUES(%s,%s,4,'provision',%s)""", (site.tenant, site.added, "e"*64))
    with pytest.raises(ValueError, match=reason):
        site.run("prepare")
    assert not (site.home/"document.json").exists()
