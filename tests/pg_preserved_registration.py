"""Real PostgreSQL checks of two-person preservation and immutable fleet inventory."""
import json
import os
from pathlib import Path
from uuid import uuid4

import psycopg
from psycopg import sql
from psycopg.conninfo import make_conninfo
import pytest

from test_node_preserved_registration import grant, preservation
from node_membership_claim import resumed_membership

ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture(scope="module")
def database():
    source = os.environ["TRANSITION_FIXTURE_DSN"]
    dbname = "preservation_" + uuid4().hex
    with psycopg.connect(source, autocommit=True) as admin:
        admin.execute(sql.SQL("CREATE DATABASE {}").format(sql.Identifier(dbname)))
    dsn = make_conninfo(source, dbname=dbname)
    try:
        with psycopg.connect(dsn, autocommit=True) as setup:
            for migration in sorted((ROOT/"services/control-plane/src/inv/migrations").glob("*.sql"))[:9]:
                setup.execute(migration.read_text(encoding="utf-8-sig"))
            for name in ("ledger.sql","preserve_registration.sql"):
                setup.execute((ROOT/"deploy/lan/transition"/name).read_text(encoding="utf-8-sig"))
        yield dsn
    finally:
        with psycopg.connect(source,autocommit=True) as admin:
            admin.execute(sql.SQL("DROP DATABASE {}").format(sql.Identifier(dbname)))


def test_one_preserved_registration_across_fleet_generations(database, grant):
    doc, sign, trust = grant
    tenant, epoch, node = (doc[k] for k in ("tenant","epoch","node"))
    evidence = json.dumps(dict(node=node,tenant=tenant,epoch=epoch,resolution="confirmed",sourceDigest="1"*64)).encode()
    doc["identityEvidence"]=preservation.digest(evidence)
    active = ["nod_"+letter*26 for letter in "ABC"]
    def register(conn, node):
        conn.execute("INSERT INTO inv.nodes(tenant_id,node_id,recovery_epoch,status,heartbeat_at) "
                     "VALUES(%s,%s,%s,'offline',now()-interval '20 days')",(tenant,node,epoch))
    def members(conn):
        return sorted(r[0] for r in conn.execute("SELECT node_id FROM inv.nodes WHERE tenant_id=%s",(tenant,)))
    def install(conn):
        preservation.preserve(conn,*sign(),trust,tenant,epoch,evidence)
    with psycopg.connect(database) as conn:
        conn.execute("INSERT INTO inv.tenants VALUES(%s,'synthetic')",(tenant,))
        for device in active:
            register(conn, device)
        template={"before":active,"after":active+["nod_"+"D"*26]}
        assert resumed_membership(template,b"example",None,members(conn),active,False) is False
        register(conn,node)
        with pytest.raises(ValueError,match="registered membership differs"):
            resumed_membership(template,b"example",None,members(conn),active,False)
        doc["rowDigest"]=preservation.measure(conn,tenant,epoch,node)
        with pytest.raises(ValueError,match="signed registration row differs"):
            with conn.transaction():
                conn.execute("UPDATE inv.nodes SET clock_skew_seconds=1 WHERE node_id=%s",(node,))
                install(conn)
        with pytest.raises(ValueError,match="acquired an association"):
            with conn.transaction():
                conn.execute("INSERT INTO inv.node_channels VALUES(%s,%s,%s,1,%s,%s,now(),false,true)",
                             (tenant,node,epoch,"https://127.0.0.1:8443","3"*64))
                install(conn)
        # A writer in this transaction changes the row between admission and confirmation.
        with pytest.raises(ValueError, match="registration changed before confirmation"):
            with conn.transaction():
                conn.execute("""
                    CREATE FUNCTION pg_temp.change_before_confirmation() RETURNS trigger
                    LANGUAGE plpgsql AS $$
                    BEGIN
                        UPDATE inv.nodes SET clock_skew_seconds=1
                         WHERE tenant_id=NEW.tenant AND node_id=NEW.node_id;
                        RETURN NEW;
                    END $$;
                    CREATE TRIGGER synthetic_confirmation_race
                    BEFORE INSERT ON sv_transition.preserved_registrations
                    FOR EACH ROW EXECUTE FUNCTION pg_temp.change_before_confirmation();
                """)
                install(conn)
        assert preservation.measure(conn,tenant,epoch,node) == doc["rowDigest"]
        assert conn.execute("SELECT count(*) FROM sv_transition.preserved_registrations").fetchone() == (0,)
        install(conn)
    with psycopg.connect(database) as conn:
        for device in [None,"nod_"+"D"*26,"nod_"+"E"*26]:
            if device:
                register(conn,device)
                active.append(device)
            keep = preservation.check_inventory(conn,tenant,epoch,trust=trust)
            assert keep == [node]
            assert preservation.effective_members(members(conn),keep) == active
        with pytest.raises(psycopg.errors.RaiseException,match="cannot be changed"):
            with conn.transaction():
                conn.execute("UPDATE inv.nodes SET status='online' WHERE node_id=%s",(node,))
        with pytest.raises(psycopg.errors.RaiseException,match="cannot be changed"):
            with conn.transaction():
                conn.execute("INSERT INTO inv.node_channels VALUES(%s,%s,%s,1,%s,%s,now(),true,true)",
                             (tenant,node,epoch,"https://127.0.0.1:8443","3"*64))
        assert preservation.measure(conn,tenant,epoch,node) == doc["rowDigest"]
