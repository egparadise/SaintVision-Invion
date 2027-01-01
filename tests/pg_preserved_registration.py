"""Real PostgreSQL checks of two-person preservation and immutable fleet inventory."""
import json
import os
from pathlib import Path
from uuid import uuid4

from db_integrity import suspended_triggers
from pg_full_schema import upgrade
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
        upgrade(dsn, "0091_single_operator_approval")
        with psycopg.connect(dsn, autocommit=True) as setup:
            for name in ("ledger.sql","preserve_registration.sql"):
                setup.execute((ROOT/"deploy/lan/transition"/name).read_text(encoding="utf-8-sig"))
        yield dsn
    finally:
        with psycopg.connect(source,autocommit=True) as admin:
            admin.execute(sql.SQL("DROP DATABASE {}").format(sql.Identifier(dbname)))


def legacy_projection(conn):
    """Recreate the pre-0087 row shape only within a rolled-back projection test."""
    conn.execute("ALTER TABLE inv.nodes DROP COLUMN observed_version, "
                 "DROP COLUMN observed_certificate, DROP COLUMN link_guard")


def test_integrated_registration_projection(database, grant):
    doc, sign, trust = grant
    scope = tenant, epoch, node = tuple(doc[k] for k in ("tenant", "epoch", "node"))
    evidence = json.dumps(dict(node=node, tenant=tenant, epoch=epoch, resolution="confirmed", sourceDigest="1"*64)).encode()
    doc["identityEvidence"] = preservation.digest(evidence)
    with psycopg.connect(database) as conn:
        conn.execute("INSERT INTO inv.tenants VALUES(%s,'fixture')", (tenant,))
        conn.execute("INSERT INTO inv.nodes(tenant_id,node_id,recovery_epoch,status,heartbeat_at)"
                     " VALUES(%s,%s,%s,'offline',now()-interval '1 day')", (tenant,node,epoch))
        legacy_projection(conn)
        assert "columns" not in preservation.proposal(conn, *scope, trust)
        # Omit the CHECK here so a corrupt false value can reach the verifier.
        conn.execute("ALTER TABLE inv.nodes ADD observed_version bigint, ADD observed_certificate text,"
                     " ADD link_guard boolean NOT NULL DEFAULT true")
        doc.update(preservation.proposal(conn, *scope, trust))
        assert doc["columns"] == preservation.INTEGRATED
        for change in ("observed_version=1", "observed_certificate='unexpected'", "link_guard=false"):
            with pytest.raises(ValueError, match="preserved observation state differs"), conn.transaction():
                conn.execute("UPDATE inv.nodes SET " + change + " WHERE tenant_id=%s", (tenant,))
                preservation.preserve(conn, *sign(), trust, tenant, epoch, evidence)
        with pytest.raises(ValueError, match="unapproved columns"), conn.transaction():
            conn.execute("ALTER TABLE inv.nodes ADD unexpected text")
            preservation.proposal(conn, *scope, trust)
        with pytest.raises(ValueError, match="missing or changed columns"), conn.transaction():
            conn.execute("ALTER TABLE inv.nodes ALTER observed_version TYPE int")
            preservation.preserve(conn, *sign(), trust, tenant, epoch, evidence)
        preservation.preserve(conn, *sign(), trust, tenant, epoch, evidence)
        assert preservation.check_inventory(conn, tenant, epoch, trust=trust) == [node]
        with pytest.raises(ValueError, match="unapproved columns"), conn.transaction():
            conn.execute("ALTER TABLE inv.nodes ADD unexpected text")
            preservation.check_inventory(conn, tenant, epoch, trust=trust)
        conn.rollback()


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
        doc.update(preservation.proposal(conn,tenant,epoch,node,trust))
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
            from five_fleet_enrollment import require_enrolled_members
            require_enrolled_members(members(conn),keep,node,active)
            with conn.transaction(force_rollback=True):
                assert conn.execute("DELETE FROM inv.node_controls WHERE tenant_id=%s AND node_id=%s",
                                    (tenant,active[0])).rowcount == 1
                assert conn.execute("DELETE FROM inv.nodes WHERE tenant_id=%s AND node_id=%s",
                                    (tenant,active[0])).rowcount == 1
                with pytest.raises(ValueError, match="inventory differ"):
                    require_enrolled_members(members(conn),keep,node,active)
            with conn.transaction(force_rollback=True):
                register(conn,"nod_"+"F"*26)
                with pytest.raises(ValueError, match="inventory differ"):
                    require_enrolled_members(members(conn),keep,node,active)
        with pytest.raises(psycopg.errors.RaiseException,match="cannot be changed"):
            with conn.transaction():
                conn.execute("UPDATE inv.nodes SET status='online' WHERE node_id=%s",(node,))
        with pytest.raises(psycopg.errors.RaiseException,match="cannot be changed"):
            with conn.transaction():
                conn.execute("INSERT INTO inv.node_channels VALUES(%s,%s,%s,1,%s,%s,now(),true,true)",
                             (tenant,node,epoch,"https://127.0.0.1:8443","3"*64))
        assert preservation.measure(conn,tenant,epoch,node) == doc["rowDigest"]


@pytest.mark.parametrize("legacy",[False, True])
def test_additive_schema_rebind(database, grant, legacy):
    doc, sign, trust = grant
    tenant, epoch, node = scope = tuple(doc[k] for k in ("tenant","epoch","node"))
    evidence = json.dumps(dict(node=node,tenant=tenant,epoch=epoch,resolution="confirmed",sourceDigest="1"*64)).encode()
    doc["identityEvidence"] = preservation.digest(evidence)
    with psycopg.connect(database) as conn:
        conn.execute("INSERT INTO inv.tenants VALUES(%s,'fixture')",(tenant,))
        conn.execute("INSERT INTO inv.nodes(tenant_id,node_id,recovery_epoch,status,heartbeat_at,clock_skew_seconds)"
                     " VALUES(%s,%s,%s,'offline',now()-interval '20 days',1.2000)",(tenant,node,epoch))
        if legacy:
            legacy_projection(conn)
            conn.execute("SET LOCAL TIME ZONE 'UTC'")
            raw_row = conn.execute("SELECT to_jsonb(n)::text FROM inv.nodes n WHERE tenant_id=%s",(tenant,)).fetchone()[0]
            doc.update(purpose=preservation.LEGACY,rowDigest=preservation.digest(raw_row.encode()))
            raw, votes = sign()
            conn.execute("INSERT INTO sv_transition.preserved_registrations "
                         "(authorization_id,tenant,epoch,node_id,row_digest,grant_digest,approval,signatures) "
                         "VALUES(%s,%s,%s,%s,%s,%s,%s,%s::jsonb)",
                         (doc["authorization"],*scope,doc["rowDigest"],preservation.digest(raw),raw,
                          json.dumps({p:v.hex() for p,v in votes.items()})))
        else:
            doc.update(preservation.proposal(conn,*scope,trust))
            with pytest.raises(ValueError, match="handover in progress"):
                with conn.transaction():
                    conn.execute("INSERT INTO sv_transition.operations(operation,scope,batch,plan_digest,digest,phase) "
                                 "VALUES(%s,%s,%s,'fixture',%s,'prepared')",
                                 (str(uuid4()),tenant+"/"+epoch,"a"*64,"b"*64))
                    preservation.preserve(conn,*sign(),trust,tenant,epoch,evidence)
            with pytest.raises(ValueError, match="persistent audit guards not installed"):
                with conn.transaction():
                    with suspended_triggers(conn, "sv_transition.preservation_revisions", "immutable_revision_audit"):
                        preservation.preserve(conn,*sign(),trust,tenant,epoch,evidence)
            preservation.preserve(conn,*sign(),trust,tenant,epoch,evidence)
        assert preservation.check_inventory(conn,tenant,epoch,trust=trust) == [node]
        with pytest.raises(ValueError, match="unsupported column codec: unsupported_field"):
            with conn.transaction():
                conn.execute("ALTER TABLE inv.nodes ADD COLUMN unsupported_field jsonb")
                preservation.proposal(conn,*scope,trust)
        conn.execute("ALTER TABLE inv.nodes ADD COLUMN fixture_note text DEFAULT 'fixture'")
        with pytest.raises(ValueError,match="unapproved columns: fixture_note"):
            preservation.check_inventory(conn,tenant,epoch,trust=trust)
        doc.update(preservation.proposal(conn,*scope,trust),authorization=str(uuid4()))
        conn.execute("SET LOCAL TIME ZONE 'America/New_York'")
        conn.execute("SET LOCAL DateStyle='SQL, DMY'")
        assert doc["rowDigest"] == preservation.measure(conn,*scope,columns=doc["columns"])
        def install():
            preservation.preserve(conn,*sign(),trust,tenant,epoch,evidence)
        original_node = doc["node"]
        other = "nod_"+"Y"*26
        doc["node"] = other
        other_evidence = json.dumps(dict(node=other,tenant=tenant,epoch=epoch,resolution="confirmed",
                                         sourceDigest="1"*64)).encode()
        doc["identityEvidence"] = preservation.digest(other_evidence)
        with pytest.raises(ValueError,match="previous preservation for this row required"):
            preservation.preserve(conn,*sign(),trust,tenant,epoch,other_evidence)
        doc.update(node=original_node, identityEvidence=preservation.digest(evidence))
        previous = doc["previousGrant"]
        doc["previousGrant"]="f"*64
        with pytest.raises(ValueError,match="previous approval differs"):
            install()
        doc["previousGrant"]=previous
        with pytest.raises(ValueError,match="handover in progress"):
            with conn.transaction():
                conn.execute("INSERT INTO sv_transition.operations(operation,scope,batch,plan_digest,digest,phase) "
                             "VALUES(%s,%s,%s,'fixture',%s,'prepared')",(str(uuid4()),tenant+"/"+epoch,"a"*64,"b"*64))
                install()
        # Simulate a change which happened outside the normal application guards.
        for assignment in ("heartbeat_at=heartbeat_at+interval '1 second'", "clock_skew_seconds=7", "status='online'"):
            with pytest.raises(ValueError,match="changed"):
                with conn.transaction():
                    with suspended_triggers(conn, "inv.nodes", "preserve_unlinked_row"):
                        conn.execute("UPDATE inv.nodes SET "+assignment+" WHERE tenant_id=%s",(tenant,))
                    install()
        with pytest.raises(ValueError,match="acquired an association"):
            with conn.transaction():
                with suspended_triggers(conn, "inv.node_channels", "preserve_unlinked_row"):
                    conn.execute("INSERT INTO inv.node_channels VALUES(%s,%s,%s,1,%s,%s,now(),false,true)",
                                 (tenant,node,epoch,"https://localhost","3"*64))
                install()
        # A same-transaction DDL hook changes the projection immediately before the final measurement.
        with conn.transaction():
            conn.execute("""
                CREATE FUNCTION pg_temp.late_schema() RETURNS trigger LANGUAGE plpgsql AS $$
                BEGIN ALTER TABLE inv.nodes ADD COLUMN late_field text; RETURN NEW; END $$;
                CREATE TRIGGER late_schema AFTER INSERT ON sv_transition.preservation_revisions
                FOR EACH ROW EXECUTE FUNCTION pg_temp.late_schema()
            """)
            with pytest.raises(ValueError,match="unapproved columns: late_field"):
                install()
            assert conn.execute("SELECT count(*) FROM sv_transition.preservation_revisions WHERE previous_digest=%s",
                                (previous,)).fetchone() == (0,)
            conn.execute("DROP TRIGGER late_schema ON sv_transition.preservation_revisions")
        install()
        assert preservation.check_inventory(conn,tenant,epoch,trust=trust) == [node]
        assert conn.execute("SELECT count(*) FROM sv_transition.preservation_revisions WHERE previous_digest=%s",
                            (previous,)).fetchone() == (1,)
        with pytest.raises(ValueError, match="previous approval differs"):
            install()
        conn.rollback()


def test_concurrent_writer_before_preservation(database, grant):
    doc, sign, trust = grant
    tenant, epoch, node = scope = tuple(doc[k] for k in ("tenant","epoch","node"))
    evidence = json.dumps(dict(node=node,tenant=tenant,epoch=epoch,resolution="confirmed",sourceDigest="2"*64)).encode()
    with psycopg.connect(database) as first, psycopg.connect(database) as writer:
        first.execute("INSERT INTO inv.tenants VALUES(%s,'fixture')",(tenant,))
        first.execute("INSERT INTO inv.nodes(tenant_id,node_id,recovery_epoch,status,heartbeat_at) "
                      "VALUES(%s,%s,%s,'offline',now()-interval '1 day')",(tenant,node,epoch))
        first.commit()
        doc.update(preservation.proposal(first,*scope,trust),identityEvidence=preservation.digest(evidence))
        writer.execute("UPDATE inv.nodes SET clock_skew_seconds=0 WHERE tenant_id=%s",(tenant,))
        with pytest.raises(psycopg.errors.LockNotAvailable):
            with first.transaction():
                first.execute("SET LOCAL lock_timeout = '100ms'")
                preservation.preserve(first,*sign(),trust,tenant,epoch,evidence)
        writer.commit()
        with pytest.raises(ValueError,match="signed registration row differs"):
            preservation.preserve(first,*sign(),trust,tenant,epoch,evidence)
