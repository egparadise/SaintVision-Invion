"""Admission cancellation and retry against the actual membership ledger."""
import json
from datetime import datetime, timezone, timedelta
from uuid import uuid4

import psycopg
import pytest
from cryptography import x509
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from cryptography.x509.oid import NameOID

from pg_preserved_registration import database
from test_node_membership_approval import grant, approvals
import node_membership_cancel as cancellation


def test_cancel_unstarted_current_leaf_and_retry_after_renewal(database,grant,monkeypatch):
    doc,_,_,trust=grant
    monkeypatch.setattr(cancellation,"secure",lambda path:path)
    tenant,epoch,node=doc["tenant"],doc["epoch"],doc["added"]
    operation=str(uuid4())
    scope=tenant+"/"+epoch
    key=Ed25519PrivateKey.generate()
    csr=x509.CertificateSigningRequestBuilder().subject_name(x509.Name([
        x509.NameAttribute(NameOID.COMMON_NAME,node)])).sign(key,None).public_bytes(serialization.Encoding.PEM)
    spki=key.public_key().public_bytes(serialization.Encoding.DER,serialization.PublicFormat.SubjectPublicKeyInfo)
    from lan_pki import ca_pair,issue,fingerprint
    authority=ca_pair()
    leaf=issue(*authority,key.public_key(),f"spiffe://saintvision.ai/tenant/{tenant}/node/{node}/epoch/{epoch}",
               address="127.0.0.1",valid_for=timedelta(hours=24))
    assert leaf.not_valid_after_utc > datetime.now(timezone.utc)
    doc["certificate"]=fingerprint(leaf)
    raw=json.dumps(doc).encode()
    with psycopg.connect(database) as conn:
        conn.execute("INSERT INTO inv.tenants VALUES (%s,'fixture')",(tenant,))
        conn.execute("INSERT INTO sv_transition.operations VALUES (%s,%s,%s,%s,NULL,%s,'switched')",
                     (operation,scope,"f"*64,"fixture","a"*64))
        conn.execute("INSERT INTO sv_transition.reservations VALUES (%s,%s,'node1',%s,%s,%s)",
                     (operation,scope,node,approvals.digest(csr),doc["certificate"]))
        approvals.claim(conn,doc,raw,resume=False)
    body=dict(purpose=cancellation.PURPOSE,authorization=str(uuid4()),requester=str(uuid4()),operation=operation,
              slot="node1",grant=doc["id"],grantDigest=approvals.digest(raw),tenant=tenant,epoch=epoch,
              generation=1,attempt=1,archive=doc["previousArchive"],node=node,csr=approvals.digest(csr),
              csrSPKI=approvals.digest(spki),leaf=doc["certificate"],expires=doc["expires"])
    keys={}
    for _ in range(2):
        person=str(uuid4())
        keys[person]=signer=Ed25519PrivateKey.generate()
        folder=trust/"membership-cancellation-approvers"/person
        folder.mkdir(parents=True)
        public=signer.public_key()
        (folder/"approver.pub").write_bytes(public.public_bytes(serialization.Encoding.PEM,
                                                                 serialization.PublicFormat.SubjectPublicKeyInfo))
        (folder/"approver.spki-sha256").write_text(approvals.digest(public.public_bytes(
            serialization.Encoding.DER,serialization.PublicFormat.SubjectPublicKeyInfo)))
    def cancel(connection,**updates):
        proposal=json.dumps(dict(body,**updates)).encode()
        signatures={k:v.sign(cancellation.PURPOSE.encode()+b"\0"+proposal) for k,v in keys.items()}
        cancellation.cancel(connection,proposal,signatures,csr,trust)
    with psycopg.connect(database) as conn:
        with pytest.raises(ValueError,match="exact unstarted"):
            with conn.transaction():
                cancel(conn,slot="node5")
        with pytest.raises(ValueError,match="already exists"):
            with conn.transaction():
                conn.execute("INSERT INTO inv.nodes(tenant_id,node_id,status,recovery_epoch) "
                             "VALUES (%s,%s,'offline',%s)",(tenant,node,epoch))
                cancel(conn)
        with pytest.raises(ValueError,match="handover already started"):
            with conn.transaction():
                conn.execute("INSERT INTO sv_transition.successor_batches "
                             "(kind,authority_id,grant_digest,prior_digest,candidate_digest,phase) "
                             "VALUES ('membership',%s,%s,%s,%s,'prepared')",
                             (doc["id"],"1"*64,"2"*64,"3"*64))
                cancel(conn)
        with pytest.raises(ValueError,match="signed closure"):
            with conn.transaction():
                conn.execute("INSERT INTO sv_transition.closed_node_steps "
                             "(operation,node_id,certificate_sha256,channel_version,evidence_digest) VALUES(%s,%s,%s,1,%s)",
                             (operation,node,doc["certificate"],"a"*64))
                cancel(conn)
        cancel(conn)
        with pytest.raises(ValueError,match="incomplete membership"):
            approvals.claim(conn,doc,raw,resume=True)
        fresh="nod_"+"F"*26
        retry=dict(doc,id=str(uuid4()),added=fresh,certificate="4"*64,after=sorted(doc["before"]+[fresh]))
        with pytest.raises(ValueError,match="renew the remaining"):
            approvals.claim(conn,retry,json.dumps(retry).encode(),resume=False)
        retry["previousArchive"]="2"*64
        assert approvals.claim(conn,retry,json.dumps(retry).encode(),resume=False)=="claimed"
        assert conn.execute("SELECT generation,attempt,phase FROM sv_transition.membership_additions "
                            "WHERE tenant=%s ORDER BY attempt",(tenant,)).fetchall()==[
                                (1,1,"cancelled"),(1,2,"claimed")]
        assert conn.execute("SELECT node_id,csr_digest,leaf_digest FROM sv_transition.reservations "
                            "WHERE operation=%s",(operation,)).fetchone()==(node,approvals.digest(csr),doc["certificate"])
