"""Real operator approvals and channel ledger, synthetic devices only."""
from concurrent.futures import ThreadPoolExecutor
from threading import Event
from uuid import uuid4
from datetime import timezone

import psycopg
import pytest
from inv.errors import DomainError
from inv.node_channels import NodeChannels, node_uri, provision_channel, revoke_channel
from inv.tooling import NodePrincipal
from pki_support import authority, issue
from test_containment import operators, change
from test_approvals import approval

pytestmark = pytest.mark.postgres


@pytest.mark.parametrize("revoked,interval", [
    (False, "after-container-stop-without-floor"),
    (True, "after-policy-replacement-without-floor"),
    # Neither says that the device stopped, and neither holds the quarantine back.
    (False, "no-renewal-in-progress"),
    (True, "stop-not-confirmed"),
])
def test_quarantine_order_and_admission(approval, revoked, interval):
    a = operators(approval)
    node = NodePrincipal(a.e.tenant, a.e.node)
    cert = issue(authority(), node_uri(node, a.e.epoch), server=True)
    with psycopg.connect(a.e.owner) as conn:
        provision_channel(conn, node, epoch=a.e.epoch, endpoint="https://127.0.0.1:8443",
                          certificate_der=cert.der, expected_version=0)
        if revoked:
            revoke_channel(conn, node, expected_version=1)
        version, stamp = conn.execute("SELECT version,recorded_at FROM inv.node_channel_audit "
                                      "WHERE tenant_id=%s AND node_id=%s ORDER BY version DESC LIMIT 1",
                                      (a.e.tenant,a.e.node)).fetchone()
    evidence = dict(mode="already-revoked" if revoked else "quarantine-before-revoke",
                    stoppedInterval=interval, certificate=cert.fingerprint,
                    channelVersion=version)
    if revoked:
        evidence["revokedAt"] = stamp.astimezone(timezone.utc).isoformat()
    # The operator who may quarantine reads exactly these values; reading grants nothing to others.
    from inv.approvals import Principal
    from inv.operator_quarantine import source
    facts = {key: value for key, value in evidence.items() if key != "stoppedInterval"}
    assert source(a.e.db, a.people["requester"], a.e.node) == {"nodeId": a.e.node, **facts}
    for reader in (a.people["alice"], a.people["bob"], Principal(a.e.other, a.people["requester"].subject_id)):
        with pytest.raises(DomainError, match="AUTH-0062"):
            source(a.e.db, reader, a.e.node)
    data = dict(nodeId=a.e.node, operation="quarantine", expectedVersion=0, reasonCode="incident",
                quarantine=evidence)
    requester = a.people["requester"]
    wrong = dict(evidence, mode="quarantine-before-revoke" if revoked else "already-revoked")
    with pytest.raises(DomainError):
        a.control_approvals.propose(requester,dict(data,quarantine=wrong),"wrong")
    if revoked:
        before = a.ops.get(requester, a.e.node)
        assert before["channelDisabled"] and "operatorQuarantineReceipt" not in before
    from inv.operator_quarantine import evidence as check_channel
    with a.e.db.transaction(a.e.tenant) as conn, pytest.raises(DomainError):
        check_channel(conn, a.e.tenant, a.e.node, evidence, uuid4())
    for unstated in (dict(evidence, stoppedInterval="stopped"), dict(evidence, stoppedInterval=None),
                     {key: value for key, value in evidence.items() if key != "stoppedInterval"}):
        with pytest.raises(DomainError):
            a.control_approvals.propose(requester,dict(data,quarantine=unstated),"unstated")
    prop = a.control_approvals.propose(requester,data,"request")
    assert prop["quarantine"] == evidence
    aid = prop["approvalId"]
    execute = dict(expectedVersion=0,reasonCode="incident",quarantine=evidence,approvalId=aid)
    with psycopg.connect(a.e.owner) as conn:
        conn.execute("UPDATE inv.operator_grants SET can_approve=true WHERE tenant_id=%s AND subject_id=%s",
                     (a.e.tenant,requester.subject_id))
    with pytest.raises(DomainError):
        a.control_approvals.challenge(requester,aid)
    for voter in ("alice","carol"):
        with pytest.raises(DomainError):
            a.ops.change(requester,"quarantine",execute,"execute",a.e.node)
        person = a.people[voter]
        challenge = a.control_approvals.challenge(person,aid)
        a.control_approvals.decide(person,aid,dict(challenge,decision="approve"),voter)
    attempting = Event()
    def apply():
        attempting.set()
        return a.ops.change(requester,"quarantine",execute,"execute",a.e.node)
    with ThreadPoolExecutor(max_workers=1) as pool:
        with a.e.db.transaction(a.e.tenant):
            future = pool.submit(apply)
            assert attempting.wait(5)
            with pytest.raises(TimeoutError):
                future.result(timeout=0.1)
        changed = future.result(timeout=10)
    assert changed["control"]["nodeStatus"] == "quarantined"
    receipt = changed["quarantineReceipt"]
    assert a.ops.get(requester, a.e.node)["operatorQuarantineReceipt"] == receipt
    assert receipt["evidence"] == evidence and receipt["approvalDigest"] == prop["contentDigest"]
    assert receipt["receiptId"] == changed["requestId"] and receipt["previousStatus"] == "online"
    assert a.ops.change(requester,"quarantine",execute,"execute",a.e.node) == changed
    with pytest.raises(DomainError):
        NodeChannels(a.e.db).snapshot(node)
    with psycopg.connect(a.e.owner) as conn:
        for target in ("online", "offline", "draining"):
            with pytest.raises(psycopg.Error):
                with conn.transaction():
                    conn.execute("UPDATE inv.nodes SET status=%s WHERE tenant_id=%s AND node_id=%s",
                                 (target,a.e.tenant,a.e.node))
        assert conn.execute("SELECT count(*) FROM inv.containment_requests WHERE tenant_id=%s AND operation='quarantine'",
                            (a.e.tenant,)).fetchone() == (1,)
    if not revoked:
        # Fresh authenticated observations are supplied by the transport suite.
        # Here exercise only the approved DB release path with a current snapshot.
        with psycopg.connect(a.e.owner) as conn:
            conn.execute("UPDATE inv.nodes SET heartbeat_at=clock_timestamp() WHERE tenant_id=%s AND node_id=%s",
                         (a.e.tenant,a.e.node))
            conn.execute("INSERT INTO inv.node_resource_snapshots(tenant_id,node_id,recovery_epoch,channel_version,snapshot) "
                         "VALUES(%s,%s,%s,1,'{}')",(a.e.tenant,a.e.node,a.e.epoch))
        assert change(a,"resume",1)["control"]["nodeStatus"] == "online"


def test_quarantine_source_needs_a_channel_with_an_unbroken_history(approval):
    from inv.approvals import Principal
    from inv.operator_quarantine import source
    a = operators(approval)
    requester = a.people["requester"]
    with pytest.raises(DomainError, match="RES-0004"):
        source(a.e.db, requester, a.e.node)
    node = NodePrincipal(a.e.tenant, a.e.node)
    cert = issue(authority(), node_uri(node, a.e.epoch), server=True)
    with psycopg.connect(a.e.owner) as conn:
        provision_channel(conn, node, epoch=a.e.epoch, endpoint="https://127.0.0.1:8443",
                          certificate_der=cert.der, expected_version=0)
        # The same subject may quarantine in another tenant, and still finds no Node there.
        conn.execute("INSERT INTO inv.operator_grants(tenant_id,subject_id,person_id,can_contain) VALUES(%s,%s,%s,true)",
                     (a.e.other, requester.subject_id, uuid4()))
    with pytest.raises(DomainError, match="RES-0004"):
        source(a.e.db, Principal(a.e.other, requester.subject_id), a.e.node)
    assert source(a.e.db, requester, a.e.node)["channelVersion"] == 1
    with psycopg.connect(a.e.owner) as conn:
        # A channel that moved without an audit record is not evidence.
        conn.execute("UPDATE inv.node_channels SET version=2 WHERE tenant_id=%s AND node_id=%s", (a.e.tenant, a.e.node))
    with pytest.raises(DomainError, match="AUTH-0063"):
        source(a.e.db, requester, a.e.node)
