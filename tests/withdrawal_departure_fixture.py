"""Signed rows for the installed regular departure ledger of a disposable database.

Before that ledger is installed these helpers do nothing, so the same tests run on both schemas.
"""
from contextlib import contextmanager
from datetime import timedelta, timezone
from uuid import uuid4

import psycopg
from psycopg import sql
from psycopg.types.json import Jsonb

from node_departure_receipt import canonical, digest
from node_requester_identity import request_message

TABLES = "inv.renewal_departures, inv.renewal_departure_closures"


def installed(db):
    return db.execute("SELECT to_regclass('inv.renewal_departures') IS NOT NULL").fetchone()[0]


def departure_guard(db, *, enabled):
    """Tests which insert withdrawals or departure facts directly run without this one trigger."""
    if db.execute("""SELECT 1 FROM pg_trigger WHERE tgname='renewal_exclusion'
            AND tgrelid='sv_transition.membership_withdrawals'::regclass""").fetchone():
        db.execute("ALTER TABLE sv_transition.membership_withdrawals "
                   + ("ENABLE" if enabled else "DISABLE") + " TRIGGER renewal_exclusion")


def allow_reading(db, role):
    if installed(db):
        db.execute(sql.SQL("GRANT SELECT ON "+TABLES+" TO {}").format(sql.Identifier(role)))


def record_departure(dsn, *, tenant, epoch, node, version, certificate, remaining, batch, requester, keys, installation=None):
    """Write one open departure through its admission trigger. Return what close_departure needs."""
    from node_renewal_survivors import INSTALL, SWITCHED
    purpose = SWITCHED if installation is None else INSTALL
    old, new = ("0"*64, certificate) if installation is None else (certificate, "0"*64)
    with psycopg.connect(dsn) as db:
        db.execute("SELECT set_config('inv.tenant_id',%s,true)", (tenant,))
        db.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s,0))", (tenant+"/"+epoch,))
        earlier = db.execute("SELECT approval_sha FROM inv.renewal_departures WHERE tenant=%s AND epoch=%s "
                             "ORDER BY generation", (tenant, epoch)).fetchall()
        now = db.execute("SELECT clock_timestamp()").fetchone()[0].astimezone(timezone.utc)
        doc = dict(
            purpose=purpose, authorization=str(uuid4()), requester=requester, tenant=tenant, epoch=epoch,
            issuedAt=now.isoformat(), expires=(now+timedelta(minutes=1)).isoformat(), batchId=uuid4().hex,
            batchSHA256=digest(batch), originalCommitSHA256=uuid4().hex*2, journalSHA256="1"*64, removedNodeId=node,
            revokedVersion=version, revokedAt=now.isoformat(), reason="cessation-of-operation",
            oldCertificate=old, nextCertificate=new, keySHA256="2"*64, workSHA256="3"*64, attempts=[],
            generation=len(earlier)+1, previousApprovalSHA256=earlier[-1][0] if earlier else None,
            quarantine=dict(mode="automatic", status="quarantined", cause="fixture"),
            remaining=[dict(nodeId=name, channelVersion=remaining[name], certificate="4"*64)
                       for name in sorted(remaining)])
        if installation is not None:
            doc["installation"] = installation
        raw = canonical(doc)
        signatures = dict(
            requester=keys[requester].sign(request_message(purpose, raw)).hex(),
            approvals={person: key.sign(purpose.encode()+b"\0"+raw).hex() for person, key in keys.items()
                       if person != requester})
        db.execute("""INSERT INTO inv.renewal_departures(authorization_id,tenant,epoch,batch_sha,original_commit,
            removed_node,revoked_version,generation,previous_sha,approval,signatures,approval_sha)
            VALUES(%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)""",
            (doc["authorization"], tenant, epoch, doc["batchSHA256"], doc["originalCommitSHA256"], node, version,
             doc["generation"], doc["previousApprovalSHA256"], raw, Jsonb(signatures), digest(raw)))
    archive = canonical(dict(departureApprovalSHA256=digest(raw), batchManifest=batch.decode()))
    return dict(authorization=doc["authorization"], archive=archive, tenant=tenant, epoch=epoch, reference=dict(
        approvalSha256=digest(raw), archiveSha256=digest(archive), originalCommitSha256=doc["originalCommitSHA256"]))


def close_departure(dsn, item):
    with psycopg.connect(dsn) as db:
        db.execute("SELECT set_config('inv.tenant_id',%s,true)", (item["tenant"],))
        db.execute("""INSERT INTO inv.renewal_departure_closures(authorization_id,tenant,epoch,archive,archive_sha)
            VALUES(%s,%s,%s,%s,%s)""", (item["authorization"], item["tenant"], item["epoch"], item["archive"],
                                       item["reference"]["archiveSha256"]))
    return item["reference"]


@contextmanager
def without_departure(dsn):
    """Exercise ordinary-withdrawal refusals for a device which later leaves through an interrupted one."""
    import node_withdrawal_lineage as lineage
    original = lineage.regular_departures
    with psycopg.connect(dsn, autocommit=True) as db:
        departure_guard(db, enabled=False)
        lineage.regular_departures = lambda conn, state, references=(): None
        try:
            yield
        finally:
            lineage.regular_departures = original
            departure_guard(db, enabled=True)
