"""Real expiry and atomic replacement of a single unfinished membership approval."""
import json
import time
from datetime import datetime, timedelta, timezone
from uuid import uuid4

import psycopg
import pytest

from pg_preserved_registration import database
from test_node_membership_approval import approvals, grant
from node_membership_claim import replace_membership


@pytest.mark.parametrize("phase,prepared", [("claimed",False),("enrolled",False),("enrolled",True)])
def test_expired_membership_can_only_resume_the_exact_checkpoint(database, grant, phase, prepared):
    doc, _, key, trust = grant
    tenant, epoch, operation = doc["tenant"], doc["epoch"], str(uuid4())
    scope = tenant + "/" + epoch
    def signed(body):
        raw = json.dumps(body,sort_keys=True).encode()
        return raw, key.sign(body["purpose"].encode() + b"\0" + raw)
    with psycopg.connect(database) as conn:
        conn.execute("INSERT INTO inv.tenants VALUES (%s,'fixture')",(tenant,))
        conn.execute("INSERT INTO sv_transition.operations VALUES (%s,%s,%s,%s,NULL,%s,'switched')",
                     (operation,scope,"f"*64,"fixture","a"*64))
        conn.execute("INSERT INTO sv_transition.reservations VALUES (%s,%s,'node1',%s,%s,%s)",
                     (operation,scope,doc["added"],"e"*64,doc["certificate"]))
        for node in doc["after" if phase=="enrolled" else "before"]:
            conn.execute("INSERT INTO inv.nodes(tenant_id,node_id,status,recovery_epoch) VALUES (%s,%s,'offline',%s)",
                         (tenant,node,epoch))
        expiry = datetime.now(timezone.utc) + timedelta(seconds=2)
        doc["expires"] = expiry.isoformat()
        old,sig = signed(doc)
        original = approvals.verify(old,sig,trust)
        assert approvals.claim(conn,original,old,resume=False) == "claimed"
        if phase=="enrolled":
            conn.execute("INSERT INTO inv.node_channels VALUES (%s,%s,%s,1,%s,%s,now(),true,true)",
                         (tenant,doc["added"],epoch,"https://localhost:8443",doc["certificate"]))
            approvals.advance(conn,doc,"claimed","enrolled")
        candidate = "d"*64 if prepared else None
        evidence = b"original admission evidence"
        if prepared:
            conn.execute("INSERT INTO sv_transition.successor_batches VALUES ('membership',%s,%s,%s,%s,'prepared',%s)",
                         (doc["id"],approvals.digest(old),doc["previousArchive"],candidate,evidence))
    time.sleep(max(0,(expiry-datetime.now(timezone.utc)).total_seconds())+0.02)
    with pytest.raises(ValueError,match="expired"):
        approvals.verify(old,sig,trust)
    next_doc = dict(doc,purpose=approvals.SUCCESSION,predecessor=approvals.digest(old),phase=phase,
                    expires=(datetime.now(timezone.utc)+timedelta(minutes=5)).isoformat(),candidate=candidate,
                    receipt=approvals.digest(evidence) if prepared else None)
    with psycopg.connect(database) as conn:
        with pytest.raises(ValueError,match="predecessor or scope"):
            with conn.transaction():
                replace_membership(conn,*signed(dict(next_doc,certificate="c"*64)),trust)
        raw,signature = signed(next_doc)
        assert replace_membership(conn,raw,signature,trust) == phase
    with psycopg.connect(database) as conn:
        assert approvals.claim(conn,next_doc,raw,resume=True) == phase
        with pytest.raises(ValueError,match="incomplete membership"):
            approvals.claim(conn,doc,old,resume=True)
        with pytest.raises(ValueError,match="predecessor or scope"):
            replace_membership(conn,raw,signature,trust)
        if prepared:
            assert conn.execute("SELECT grant_digest,node_evidence FROM sv_transition.successor_batches "
                                "WHERE authority_id=%s",(doc["id"],)).fetchone() == (approvals.digest(raw), evidence)
