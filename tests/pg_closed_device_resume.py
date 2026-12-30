"""PostgreSQL contract for resuming a closed device through the ordinary L2 API.

The installer and fixture writer provision a disposable database, identities and
upstream ledger/observation inputs. All proposal, vote, consume and resume calls
use a separate non-owner login inheriting only the deployed inv_kernel grants.
"""
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import subprocess
from threading import Barrier
import time
from uuid import uuid4

import psycopg
from psycopg import sql
from psycopg.conninfo import conninfo_to_dict, make_conninfo
import pytest

from inv.approvals import Principal
from inv.containment import Containment
from inv.containment_approvals import ControlApprovals
from inv.db import Database
from inv.errors import DomainError
from inv.ids import new_id
from pg_full_schema import upgrade
from test_node_preserved_registration import grant, preservation

ROOT = Path(__file__).resolve().parents[1]
INSTALL = ROOT / "deploy/lan/transition"
READER = "sv_transition_registration_reader"
DENIED = (DomainError, psycopg.errors.RaiseException)


@pytest.fixture(scope="module")
def cluster():
    admin = os.environ["TRANSITION_FIXTURE_DSN"]
    name = "resume_" + uuid4().hex
    ledger_owner = "ledger_" + uuid4().hex
    login = "runner_" + uuid4().hex
    password = uuid4().hex
    owner = make_conninfo(admin, dbname=name)
    runtime = make_conninfo(owner, user=login, password=password, options="-c search_path=pg_temp,public")
    with psycopg.connect(admin, autocommit=True) as provision:
        provision.execute(sql.SQL("CREATE DATABASE {}").format(sql.Identifier(name)))
        try:
            provision.execute(sql.SQL("CREATE ROLE {} LOGIN PASSWORD {}").format(sql.Identifier(login), sql.Literal(password)))
            upgrade(owner)
            with psycopg.connect(owner) as conn:
                conn.execute(sql.SQL("GRANT inv_kernel TO {}").format(sql.Identifier(login)))
            provision.execute(sql.SQL("CREATE ROLE {} NOLOGIN NOINHERIT").format(sql.Identifier(ledger_owner)))
            provision.execute(sql.SQL("GRANT CREATE ON DATABASE {} TO {}").format(
                sql.Identifier(name),sql.Identifier(ledger_owner)))
            from install_transition_guards import install
            with psycopg.connect(owner,autocommit=True) as conn:
                install(conn,ledger_owner)
            yield owner, runtime
        finally:
            provision.execute(sql.SQL("DROP DATABASE {}").format(sql.Identifier(name)))
            for role in (login, ledger_owner):
                provision.execute(sql.SQL("DROP ROLE IF EXISTS {}").format(sql.Identifier(role)))


class Scenario:
    def __init__(self, cluster, epoch=None):
        self.owner, runtime = cluster
        self.tenant, self.epoch = str(uuid4()), epoch or str(uuid4())
        self.runtime = runtime
        self.node, self.peer = new_id("nod"), new_id("nod")
        self.operation = str(uuid4())
        self.db = Database(runtime, recovery_epoch=self.epoch)
        self.people = {key: Principal(self.tenant, key) for key in ("operator","one","two")}
        self.approvals = ControlApprovals(self.db)
        self.controls = Containment(self.db)
        with psycopg.connect(self.owner) as conn:
            conn.execute("INSERT INTO inv.control_epoch VALUES(true,%s) ON CONFLICT(singleton) DO UPDATE SET epoch=excluded.epoch",
                         (self.epoch,))
            conn.execute("INSERT INTO inv.tenants VALUES(%s,'fixture')",(self.tenant,))
            for name in self.people:
                conn.execute("INSERT INTO inv.operator_grants(tenant_id,subject_id,person_id,can_resume,can_approve) "
                             "VALUES(%s,%s,%s,%s,%s)",(self.tenant,name,uuid4(),name=="operator",name!="operator"))
            for node in (self.node,self.peer):
                conn.execute("INSERT INTO inv.nodes(tenant_id,node_id,status,recovery_epoch,clock_skew_seconds) "
                             "VALUES(%s,%s,'draining',%s,0)",(self.tenant,node,self.epoch))
                conn.execute("INSERT INTO inv.node_channels(tenant_id,node_id,recovery_epoch,version,endpoint,"
                             "certificate_sha256,certificate_not_after,enabled) "
                             "VALUES(%s,%s,%s,1,'https://fixture.invalid',%s,now()+interval '1 day',true)",
                             (self.tenant,node,self.epoch,"a"*64))
                conn.execute("INSERT INTO inv.node_resource_snapshots VALUES(%s,%s,%s,1,now(),'{}')",
                             (self.tenant,node,self.epoch))

    def begin(self, closed, phase="switched"):
        with psycopg.connect(self.owner) as conn:
            conn.execute("INSERT INTO sv_transition.operations(operation,scope,batch,plan_digest,digest,phase) "
                         "VALUES(%s,%s,%s,'fixture',%s,%s)",
                         (self.operation,self.tenant+"/"+self.epoch,"1"*64,"2"*64,phase))
            for node in closed:
                conn.execute("INSERT INTO sv_transition.closed_node_steps VALUES(%s,%s,%s,1,%s)",
                             (self.operation,node,"a"*64,"b"*64))

    def propose(self, node=None):
        return self.approvals.propose(self.people["operator"],dict(operation="resume",nodeId=node or self.node,
                                     expectedVersion=0,reasonCode="maintenance"),str(uuid4()))

    def vote(self, approval, name):
        person = self.people[name]
        challenge = self.approvals.challenge(person,approval)
        return self.approvals.decide(person,approval,{**challenge,"decision":"approve"},str(uuid4()))

    def approved(self, node=None):
        grant_id = self.propose(node)["approvalId"]
        assert self.vote(grant_id,"one")["status"] == "pending"
        assert self.vote(grant_id,"two")["status"] == "approved"
        return grant_id

    def resume(self, approval, node=None):
        return self.controls.change(self.people["operator"],"resume",
                                    dict(expectedVersion=0,reasonCode="maintenance",approvalId=approval),
                                    str(uuid4()),node or self.node)

    def state(self, node=None):
        with self.db.transaction(self.tenant) as conn:
            return tuple(conn.execute("""
                SELECT n.status,c.version,
                       (SELECT count(*) FROM inv.containment_requests WHERE node_id=n.node_id AND response IS NOT NULL)
                FROM inv.nodes n JOIN inv.node_controls c USING(tenant_id,node_id) WHERE n.node_id=%s
            """,(node or self.node,)).fetchone().values())

    def renew(self, node):
        with psycopg.connect(self.owner) as conn:
            conn.execute("UPDATE inv.node_channels SET version=version+1,certificate_sha256=%s,"
                         "certificate_not_after=certificate_not_after+interval '1 day' WHERE tenant_id=%s AND node_id=%s",
                         ("c"*64,self.tenant,node))
            conn.execute("UPDATE inv.node_resource_snapshots SET channel_version=channel_version+1,received_at=now() "
                         "WHERE tenant_id=%s AND node_id=%s",(self.tenant,node))
            conn.execute("INSERT INTO sv_transition.closed_node_steps VALUES(%s,%s,%s,2,%s)",
                         (self.operation,node,"c"*64,"d"*64))


@pytest.fixture
def fleet(cluster):
    return Scenario(cluster)


def test_transition_channel_observation(fleet):
    from inv.observation import NodeObservation
    from inv.tooling import NodePrincipal

    fleet.begin([], phase="prepared")
    node = NodePrincipal(fleet.tenant, fleet.node)
    observer = NodeObservation(fleet.db, None)
    for version, phase in enumerate(("prepared", "staged", "switched", "complete"), 1):
        if version > 1:
            with psycopg.connect(fleet.owner) as conn:
                conn.execute("UPDATE sv_transition.operations SET phase=%s WHERE operation=%s",
                             (phase, fleet.operation))
                conn.execute("UPDATE inv.node_channels SET version=%s,certificate_sha256=%s,"
                             "certificate_not_after=certificate_not_after+interval '1 day' "
                             "WHERE tenant_id=%s AND node_id=%s",
                             (version, str(version)*64, fleet.tenant, fleet.node))
        proof, request = observer.begin(node)
        response = dict(nonce=request["nonce"], tenantId=fleet.tenant, nodeId=fleet.node,
                        recoveryEpoch=fleet.epoch, profileVersion="a"*64,
                        observedAt=datetime.now(timezone.utc).isoformat())
        assert observer.accept(node, proof, request, response)["status"] == "draining"
        with fleet.db.transaction(fleet.tenant) as conn:
            row = conn.execute("SELECT observed_version,observed_certificate,link_guard "
                               "FROM inv.nodes WHERE node_id=%s", (fleet.node,)).fetchone()
            assert tuple(row.values()) == (version, proof.certificate_sha256, True)


@pytest.mark.parametrize("version,certificate,guard", [
    (1, "a", True), (2, "a", True), (1, "b", True), (1, "a", False),
])
def test_transition_binding_consistency(fleet, version, certificate, guard):
    fleet.begin([])
    with psycopg.connect(fleet.owner) as conn:
        started, finished = conn.execute("SELECT clock_timestamp(),clock_timestamp()").fetchone()
        conn.execute("INSERT INTO inv.node_probes(tenant_id,node_id,nonce,issued_at,consumed_at) "
                     "VALUES(%s,%s,%s,%s,%s)", (fleet.tenant, fleet.node, "a"*64, started, finished))
        if version == 1 and certificate == "a" and guard:
            conn.commit()
        with pytest.raises(psycopg.errors.RaiseException), conn.transaction():
            conn.execute("UPDATE inv.nodes SET observed_version=%s,observed_certificate=%s,"
                         "link_guard=%s,probe_started_at=%s,heartbeat_at=%s WHERE node_id=%s",
                         (version, certificate*64, guard, started, finished, fleet.node))


def test_closed_resume_spends_one_approval_once_under_contention(fleet):
    fleet.begin([fleet.node])
    approval = fleet.approved()
    barrier = Barrier(2)
    def request():
        barrier.wait(timeout=10)
        try:
            return fleet.resume(approval)["control"]["nodeStatus"]
        except DomainError as error:
            assert error.code in {"GRAPH-0003","AUTH-0063","RES-0007"}
            return "rejected"
    with ThreadPoolExecutor(2) as pool:
        assert sorted(pool.map(lambda _:request(), range(2))) == ["online","rejected"]
    assert fleet.state() == ("online",1,1)
    with pytest.raises(DomainError):
        fleet.resume(approval)
    assert fleet.state() == ("online",1,1)


def test_one_person_cannot_vote_twice(fleet):
    fleet.begin([fleet.node])
    approval = fleet.propose()["approvalId"]
    fleet.vote(approval,"one")
    with pytest.raises(DomainError):
        fleet.vote(approval,"one")
    with pytest.raises(DomainError):
        fleet.resume(approval)
    assert fleet.state() == ("draining",0,0)


def test_standard_device_remains_on_normal_approval_path(fleet):
    fleet.resume(fleet.approved())
    assert fleet.state() == ("online",1,1)


def test_expired_votes_cannot_resume(fleet):
    fleet.begin([fleet.node])
    proposed = fleet.propose()
    approval = proposed["approvalId"]
    fleet.vote(approval,"one")
    fleet.vote(approval,"two")
    # Keep the real issued votes, digest and expiry intact; do not rewrite history or clocks.
    until = datetime.fromisoformat(proposed["expiresAt"])
    time.sleep(max(0, (until-datetime.now(timezone.utc)).total_seconds())+0.1)
    with pytest.raises(DomainError) as expired:
        fleet.resume(approval)
    assert expired.value.code == "AUTH-0063" and "expired" in expired.value.detail
    assert fleet.state() == ("draining",0,0)


def test_cancellation_blocks_an_otherwise_closed_device(fleet):
    fleet.begin([fleet.node])
    approval = fleet.approved()
    grant_id = uuid4()
    with psycopg.connect(fleet.owner) as conn:
        conn.execute("INSERT INTO sv_transition.reservations(operation,scope,slot,node_id) VALUES(%s,%s,'node5',%s)",
                     (fleet.operation,fleet.tenant+"/"+fleet.epoch,fleet.node))
        conn.execute("INSERT INTO sv_transition.membership_additions "
                     "(grant_id,tenant,epoch,generation,grant_digest,previous_archive,before_nodes,after_nodes,"
                     "added_node,leaf_digest,phase) VALUES(%s,%s,%s,1,%s,%s,%s,%s,%s,%s,'cancelled')",
                     (grant_id,fleet.tenant,fleet.epoch,"5"*64,"6"*64,[fleet.peer],[fleet.peer,fleet.node],fleet.node,"a"*64))
        conn.execute("INSERT INTO sv_transition.membership_cancellations VALUES(%s,%s,%s,'node5',%s,%s,'{}')",
                     (grant_id,uuid4(),fleet.operation,"7"*64,b"synthetic upstream cancellation"))
    with pytest.raises(DENIED):
        fleet.resume(approval)
    assert fleet.state() == ("draining",0,0)


def test_preserved_offline_registration_cannot_resume(fleet,grant):
    doc, sign, trust = grant
    node = doc["node"]
    scope = (fleet.tenant,fleet.epoch,node)
    evidence = json.dumps(dict(node=node,tenant=fleet.tenant,epoch=fleet.epoch,
                               resolution="confirmed",sourceDigest="9"*64)).encode()
    with psycopg.connect(fleet.owner) as conn:
        conn.execute("INSERT INTO inv.nodes(tenant_id,recovery_epoch,node_id,status,heartbeat_at) "
                     "VALUES(%s,%s,%s,'offline',now()-interval '2 hours')",scope)
        doc.update(tenant=fleet.tenant,epoch=fleet.epoch,**preservation.proposal(conn,*scope,trust),
                   identityEvidence=preservation.digest(evidence))
        preservation.preserve(conn,*sign(),trust,fleet.tenant,fleet.epoch,evidence)
    fleet.begin([fleet.peer])
    with pytest.raises(DENIED):
        fleet.resume(fleet.approved(node),node)
    assert fleet.state(node) == ("offline",0,0)


def test_function_owner_and_runtime_privileges(cluster):
    owner, runtime = cluster
    with psycopg.connect(owner) as conn:
        rows = conn.execute("""
            SELECT pg_get_userbyid(proowner),prosecdef,proconfig FROM pg_proc
            WHERE oid IN ('sv_transition.guard_registration()'::regprocedure,
                          'sv_transition.guard_truncate()'::regprocedure)
        """).fetchall()
        assert len(rows) == 2
        assert all(row == (READER,True,["search_path=pg_catalog, pg_temp"]) for row in rows)
        conn.execute(sql.SQL("SET LOCAL ROLE {}").format(sql.Identifier(READER)))
        assert conn.execute("SELECT current_user").fetchone() == (READER,)
        for table, column in (("containment_requests","xmin"),("containment_approvals","xmin"),
                              ("containment_votes","person_id"),("node_controls","version")):
            conn.execute(sql.SQL("SELECT {} FROM inv.{} LIMIT 0").format(sql.Identifier(column),sql.Identifier(table)))
        conn.execute("SELECT tenant_id,node_id,issued_at,consumed_at,xmin FROM inv.node_probes LIMIT 0")
        for statement in ("SELECT nonce FROM inv.node_probes LIMIT 0",
                          "SELECT * FROM inv.projects LIMIT 0",
                          "UPDATE inv.node_controls SET version=version WHERE false",
                          "DELETE FROM sv_transition.closed_node_steps WHERE false"):
            with pytest.raises(psycopg.errors.InsufficientPrivilege), conn.transaction():
                conn.execute(statement)
    with psycopg.connect(runtime) as conn:
        assert conn.execute("SHOW search_path").fetchone()[0].replace(" ","") == "pg_temp,public"
        assert conn.execute("SELECT pg_has_role(current_user,%s,'MEMBER')",(READER,)).fetchone() == (False,)
        with pytest.raises(psycopg.errors.InsufficientPrivilege), conn.transaction():
            conn.execute("SELECT * FROM sv_transition.closed_node_steps LIMIT 0")



@pytest.mark.parametrize("partial",[False,True])
def test_missing_device_closure(fleet, partial):
    fleet.begin([fleet.peer] if partial else [])
    with pytest.raises(DENIED):
        fleet.resume(fleet.approved())
    assert fleet.state() == ("draining",0,0)


def test_other_device_and_tenant(fleet):
    fleet.begin([fleet.node,fleet.peer])
    approval = fleet.approved()
    with pytest.raises(DomainError):
        fleet.resume(approval,fleet.peer)
    # A second real tenant has independent grants, device and control records.
    other = Scenario((fleet.owner, fleet.runtime), epoch=fleet.epoch)
    other.begin([other.node])
    with pytest.raises(DomainError) as rejected:
        other.resume(approval)
    assert rejected.value.code == "RES-0004"
    assert other.state() == ("draining",0,0)


@pytest.mark.parametrize("when",["between_votes","before_resume"])
def test_own_generation_must_still_match(fleet, when):
    fleet.begin([fleet.node])
    approval = fleet.propose()["approvalId"]
    fleet.vote(approval,"one")
    if when == "between_votes":
        fleet.renew(fleet.node)
        with pytest.raises(DENIED):
            fleet.vote(approval,"two")
    else:
        fleet.vote(approval,"two")
        fleet.renew(fleet.node)
        with pytest.raises(DENIED):
            fleet.resume(approval)
    assert fleet.state() == ("draining",0,0)


def test_peer_renewal_preserves_own_approval(fleet):
    fleet.begin([fleet.node,fleet.peer])
    approval = fleet.approved()
    fleet.renew(fleet.peer)
    fleet.resume(approval)
    assert fleet.state() == ("online",1,1)


def test_approval_issued_before_device_closure_is_not_grandfathered(fleet):
    approval = fleet.approved()
    fleet.begin([fleet.node])
    with pytest.raises(DENIED):
        fleet.resume(approval)
    assert fleet.state() == ("draining",0,0)


def test_closed_tenant_gate_stays_closed(fleet):
    fleet.begin([fleet.node])
    with psycopg.connect(fleet.owner) as conn:
        conn.execute("UPDATE inv.tenant_controls SET kill_switch=true WHERE tenant_id=%s",(fleet.tenant,))
    approval = fleet.approved()
    with pytest.raises(DomainError) as rejected:
        fleet.resume(approval)
    assert rejected.value.code == "AUTH-0061"
    with fleet.db.transaction(fleet.tenant) as conn:
        assert conn.execute("SELECT kill_switch FROM inv.tenant_controls").fetchone()["kill_switch"] is True
    assert fleet.state() == ("draining",0,0)
