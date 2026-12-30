"""Drive the public containment service in a disposable PostgreSQL fleet."""
from uuid import uuid4

import psycopg
from psycopg import sql
from psycopg.conninfo import make_conninfo

from inv.approvals import Principal
from inv.containment import Containment
from inv.containment_approvals import ControlApprovals
from inv.db import Database


def change_gate(dsn, tenant, epoch, action):
    assert action in {"kill", "clear"}
    login = "fixture_gate_" + uuid4().hex
    password = uuid4().hex
    role = sql.Identifier(login)
    people = [Principal(tenant, "fixture-gate-" + part) for part in ("requester","one","two")]
    with psycopg.connect(dsn, autocommit=True) as setup:
        setup.execute(sql.SQL("CREATE ROLE {} LOGIN IN ROLE inv_kernel PASSWORD {}").format(role, sql.Literal(password)))
        try:
            if action == "kill":
                for index, person in enumerate(people):
                    setup.execute("INSERT INTO inv.operator_grants(tenant_id,subject_id,person_id,"
                                  "can_contain,can_resume,can_approve) VALUES(%s,%s,%s,%s,%s,%s)",
                                  (tenant,person.subject_id,uuid4(),index==0,index==0,index>0))
            db = Database(make_conninfo(dsn,user=login,password=password),recovery_epoch=epoch)
            return vote_gate(db, tenant, action)
        finally:
            setup.execute(sql.SQL("DROP ROLE {}").format(role))


def vote_gate(db, tenant, action):
    people = [Principal(tenant, "fixture-gate-" + part) for part in ("requester","one","two")]
    with db.transaction(tenant) as conn:
        version = conn.execute("SELECT version FROM inv.tenant_controls WHERE tenant_id=%s",(tenant,)).fetchone()["version"]
    approvals = ControlApprovals(db)
    body = dict(expectedVersion=version, reasonCode="maintenance")
    approval = approvals.propose(people[0], dict(body,operation=action,nodeId=None), str(uuid4()))["approvalId"]
    for voter, expected in zip(people[1:], ("pending","approved"), strict=True):
        challenge = approvals.challenge(voter,approval)
        assert approvals.decide(voter,approval,dict(challenge,decision="approve"),str(uuid4()))["status"] == expected
    result = Containment(db).change(people[0],action,dict(body,approvalId=approval),str(uuid4()))
    assert result["control"]["killSwitchActive"] is (action=="kill")
    return result["requestId"]
