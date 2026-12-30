"""Real PG16 renewable work and consumed containment votes, with the fixture Node transport."""
from uuid import uuid4
import psycopg
from psycopg import sql
import pytest
from test_approvals import approval
from test_tool_admission import gateway
from test_containment import operators, change
from test_long_runs_real_pg import long, running, session, poll, state
from tools.install_transition_guards import OVERLAP_OWNERS, grant_rights, install_kill_reader, source

pytestmark = pytest.mark.postgres


def test_overlap_idle_with_live_session(long):
    a = running(operators(long))
    before = session(a)
    assert before["node_state"] == "running"
    check(a,psycopg.errors.NoDataFound)
    change(a,"kill")
    check(a,psycopg.errors.RaiseException)
    assert session(a)==before and state(a)=="running"
    a.fake.stop(a.command["commandId"], "exited", code=3)
    assert poll(a)=="stopped"
    assert session(a)["node_state"]=="stopped"
    check(a)


def check(a,error=None):
    node,tenant,epoch=a.e.node,a.e.tenant,a.e.epoch
    observed=session(a)["node_state"]
    with psycopg.connect(a.e.owner) as db:
        try:
            oid = db.execute("SELECT oid FROM pg_database WHERE datname=current_database()").fetchone()[0]
            db.execute("CREATE SCHEMA sv_transition")
            for kind in ("operator","fleet"):
                name=sql.Identifier(f"sv_overlap_{kind}_{oid}")
                db.execute(sql.SQL("CREATE ROLE {} NOLOGIN NOINHERIT").format(name))
                db.execute(sql.SQL("GRANT USAGE ON SCHEMA inv,sv_transition TO {}").format(name))
            fleet=f"sv_overlap_fleet_{oid}"
            install_kill_reader(db,fleet)
            ddl=source("node_overlap_attempts.sql")
            db.execute(ddl[ddl.index("CREATE FUNCTION sv_transition.overlap_require_idle"):])
            # The rights and the owner the installer gives this function, from the installer's own list.
            grant_rights(db,fleet,next(rights for name,_,rights in OVERLAP_OWNERS if name=="fleet"))
            db.execute(sql.SQL("ALTER FUNCTION sv_transition.overlap_require_idle(uuid,uuid,text) OWNER TO {}").format(sql.Identifier(fleet)))
            db.execute(sql.SQL("GRANT EXECUTE ON FUNCTION sv_transition.overlap_require_idle(uuid,uuid,text) TO {}").format(sql.Identifier(f"sv_overlap_operator_{oid}")))
            def role(kind):
                db.execute(sql.SQL("SET LOCAL ROLE {}").format(sql.Identifier(f"sv_overlap_{kind}_{oid}")))
            role("operator")
            stmt="SELECT * FROM sv_transition.overlap_require_idle(%s,%s,%s)"
            for context,target in (("",node),(str(uuid4()),node),(tenant,"nod_"+"0"*26)):
                with pytest.raises(psycopg.Error), db.transaction():
                    db.execute("SELECT set_config('inv.tenant_id',%s,true)",(context,))
                    db.execute(stmt,(tenant,epoch,target))
            db.execute("SELECT set_config('inv.tenant_id',%s,true)",(tenant,))
            role("fleet")
            assert db.execute("SELECT node_state FROM inv.execution_sessions WHERE tenant_id=%s AND node_id=%s",
                              (tenant,node)).fetchall()==[(observed,)]
            role("operator")
            if error:
                with pytest.raises(error,match="still holds work" if error is psycopg.errors.RaiseException else None), db.transaction():
                    db.execute(stmt,(tenant,epoch,node))
            else:
                assert len(db.execute(stmt,(tenant,epoch,node)).fetchall())==1
        finally:
            db.rollback()
