"""Fresh, disposable PostgreSQL only. Reopening assignment without another renewal of the survivors."""
import json
import os
from pathlib import Path
from uuid import uuid4

import psycopg
import pytest
from psycopg.types.json import Jsonb

from five_fleet_containment import change_gate
from install_transition_guards import install
from inv.ids import new_id
from pg_full_schema import upgrade
from withdrawal_departure_fixture import departure_guard

ADDED = Path(__file__).resolve().parents[1]/"deploy/lan/transition/withdrawal_clear_verified_survivors.sql"
SURVIVORS = "survivor closure, fresh channel or heartbeat changed"
PROFILE = """SELECT proowner::regrole::text,proacl::text,prosecdef,proconfig,prosrc FROM pg_proc
    WHERE oid='sv_transition.check_withdrawal_clear(uuid,bigint)'::regprocedure"""


class Fleet:
    """One tenant whose second device is retired. Survivors kept their version and close record."""

    def __init__(self, dsn, epoch, *, recorded=3, live=3, close=True, replaced=False, renewed=False,
                 signed_close=True, release=True, lifetime="3 days", change=None):
        self.dsn, self.tenant, self.epoch = dsn, str(uuid4()), epoch
        with psycopg.connect(dsn, autocommit=True) as db:
            q = db.execute
            q("INSERT INTO inv.tenants VALUES(%s,'fixture')", (self.tenant,))
            change_gate(dsn, self.tenant, epoch, "kill")
            gate, = q("SELECT version FROM inv.tenant_controls WHERE tenant_id=%s", (self.tenant,)).fetchone()
            operation, grant, self.authorization = uuid4(), uuid4(), uuid4()
            q("INSERT INTO sv_transition.operations(operation,scope,batch,plan_digest,digest,phase) "
              "VALUES(%s,%s,%s,'fixture',%s,'complete')",
              (operation, self.tenant+"/"+epoch, uuid4().hex*2, uuid4().hex*2))
            self.nodes = [new_id("nod") for _ in range(6 if replaced else 5)]
            self.retired = self.nodes[1]
            members, remaining, finalized = [], [], {}
            for index, node in enumerate(self.nodes):
                gone, new = node == self.retired, index == 5
                version, cert, proof = 1+renewed if new else live, uuid4().hex*2, uuid4().hex*2
                q("INSERT INTO inv.nodes(tenant_id,node_id,status,heartbeat_at,recovery_epoch,clock_skew_seconds) "
                  "VALUES(%s,%s,%s,clock_timestamp(),%s,0)",
                  (self.tenant, node, "quarantined" if gone else "online", epoch))
                q("INSERT INTO inv.node_channels VALUES(%s,%s,%s,%s,'https://fixture.invalid',%s,"
                  "now()+%s::interval,%s,true)",
                  (self.tenant, node, epoch, version, cert, "3 days" if index else lifetime, not gone))
                if gone:
                    continue
                q("INSERT INTO inv.node_resource_snapshots VALUES(%s,%s,%s,%s,clock_timestamp(),'{}')",
                  (self.tenant, node, epoch, version))
                members.append(dict(nodeId=node, channelVersion=version, certificate=cert,
                                    operation=str(grant if new and not renewed else operation), closeEvidence=proof))
                if new and renewed and close:
                    q("INSERT INTO sv_transition.closed_node_steps VALUES(%s,%s,%s,%s,%s)",
                      (operation, node, cert, version, proof))
                if not new:
                    remaining.append(dict(slot="node"+str(index+1), nodeId=node, channelVersion=recorded))
                    finalized[node] = proof if signed_close else "e"*64
                    if close or index:
                        q("INSERT INTO sv_transition.closed_node_steps VALUES(%s,%s,%s,%s,%s)",
                          (operation, node, cert, version, proof))
            q("INSERT INTO sv_transition.membership_withdrawals VALUES(%s,%s,%s,%s,1,%s,'node2','{}','{}',"
              "now()-interval '1 hour',%s,'{}','{}')",
              (self.authorization, self.tenant, epoch, uuid4().hex*2, self.retired, Jsonb(dict(remaining=remaining))))
            if replaced:
                new = members[-1]
                q("INSERT INTO sv_transition.replacement_enrollments VALUES(%s,%s,%s,%s,%s,%s,'{}',0,'{}','{}',"
                  "now()-interval '2 minutes')", (self.authorization, grant, uuid4().hex*2, new["nodeId"],
                  new["certificate"], json.dumps(dict(disposition=dict(finalized=finalized))).encode()))
                q("INSERT INTO sv_transition.replacement_readiness VALUES(%s,'{}',%s,now()-interval '1 minute')",
                  (grant, new["closeEvidence"]))
            if change:
                change(q, self, members)
            if release:
                q("INSERT INTO sv_transition.withdrawal_releases VALUES(%s,%s,%s,clock_timestamp()+interval "
                  "'5 minutes',%s,'{}','{}','{}','{}',null)",
                  (uuid4().hex*2, self.authorization, gate, Jsonb(members)))
            # Every case starts from equally fresh contact unless it withholds it.
            q("UPDATE inv.nodes SET heartbeat_at=clock_timestamp() WHERE tenant_id=%s AND status='online' "
              "AND heartbeat_at>now()-interval '1 minute'", (self.tenant,))

    def closed(self):
        with psycopg.connect(self.dsn) as db:
            used = db.execute("SELECT count(*) FROM sv_transition.withdrawal_releases WHERE authorization_id=%s "
                              "AND used_by IS NOT NULL", (self.authorization,)).fetchone()[0]
            state, = db.execute("SELECT kill_switch FROM inv.tenant_controls WHERE tenant_id=%s",
                                (self.tenant,)).fetchone()
            assert used == (0 if state else 1)
            return state

    def clear(self):
        change_gate(self.dsn, self.tenant, self.epoch, "clear")

    def refused(self, reason=SURVIVORS):
        with pytest.raises(psycopg.errors.RaiseException, match=reason):
            self.clear()
        assert self.closed()


@pytest.fixture(scope="module")
def installed():
    assert os.environ.get("WITHDRAWAL_DISPOSABLE") == "1"
    dsn, epoch = os.environ["TRANSITION_FIXTURE_DSN"], str(uuid4())
    upgrade(dsn)
    with psycopg.connect(dsn, autocommit=True) as db:
        with pytest.raises(psycopg.errors.RaiseException, match="install device_withdrawal.sql first"):
            db.execute(ADDED.read_text("utf-8"))
        db.execute("CREATE ROLE withdrawal_ledger NOLOGIN NOINHERIT")
        db.execute("GRANT CREATE ON DATABASE postgres TO withdrawal_ledger")
        install(db, "withdrawal_ledger")
        departure_guard(db, enabled=False)
        db.execute("INSERT INTO inv.control_epoch VALUES(true,%s)", (epoch,))
        before = db.execute(PROFILE).fetchone()
        # Restore the first installed text, so this proves the upgrade of an existing database.
        original = (ADDED.with_name("device_withdrawal.sql")).read_text("utf-8")
        start = original.index("CREATE FUNCTION sv_transition.check_withdrawal_clear")
        text = original[start:original.index("END $$;\n", start)+len("END $$;\n")]
        db.execute(text.replace("CREATE FUNCTION", "CREATE OR REPLACE FUNCTION", 1))
        Fleet(dsn, epoch).refused()
        pending = Fleet(dsn, epoch)
        with db.transaction():
            db.execute(ADDED.read_text("utf-8"))
        after = db.execute(PROFILE).fetchone()
        assert after[:4] == before[:4] and "=X/" not in after[1].replace(after[0]+"=X/", "")
        again = db.execute(ADDED.read_text("utf-8")) and db.execute(PROFILE).fetchone()
        assert again == after
        # An unknown or newer body is never replaced.
        with db.transaction(force_rollback=True):
            db.execute(text.replace("CREATE FUNCTION", "CREATE OR REPLACE FUNCTION", 1).replace(
                "BEGIN\n", "BEGIN\n -- newer revision\n", 1))
            with pytest.raises(psycopg.errors.RaiseException, match="not a known revision"), db.transaction():
                db.execute(ADDED.read_text("utf-8"))
    # A fleet which was already waiting when the SQL was added can reopen.
    pending.clear()
    assert not pending.closed()
    return dsn, epoch


def edit(statement):
    def change(q, fleet, members):
        q(statement, (fleet.tenant, fleet.nodes[0]))
    return change


def wrong_member(**values):
    def change(q, fleet, members):
        members[0].update(values)
    return change


def closed_by(phase):
    def change(q, fleet, members):
        operation, first = str(uuid4()), members[0]
        q("INSERT INTO sv_transition.operations(operation,scope,batch,plan_digest,digest,phase) "
          "VALUES(%s,%s,%s,'fixture',%s,%s)",
          (operation, fleet.tenant+"/"+fleet.epoch, uuid4().hex*2, uuid4().hex*2, phase))
        q("INSERT INTO sv_transition.closed_node_steps VALUES(%s,%s,%s,%s,%s)",
          (operation, first["nodeId"], first["certificate"], first["channelVersion"], first["closeEvidence"]))
        first["operation"] = operation
    return change


def swap_retired(q, fleet, members):
    cert, = q("SELECT certificate_sha256 FROM inv.node_channels WHERE node_id=%s", (fleet.retired,)).fetchone()
    q("UPDATE inv.node_channels SET enabled=false,version=version+1 WHERE node_id=%s", (fleet.nodes[0],))
    members[0].update(nodeId=fleet.retired, certificate=cert)


def drop_member(q, fleet, members):
    members.pop(0)


def repeat_member(q, fleet, members):
    """One survivor is disabled and another one is listed twice."""
    q("UPDATE inv.node_channels SET enabled=false,version=version+1 WHERE node_id=%s", (fleet.nodes[0],))
    members[0] = dict(members[1])


def drop_disabled(q, fleet, members):
    q("UPDATE inv.node_channels SET enabled=false,version=version+1 WHERE node_id=%s", (fleet.nodes[0],))
    members.pop(0)


@pytest.mark.parametrize("options", [dict(), dict(recorded=2), dict(replaced=True),
                                     dict(replaced=True, renewed=True, recorded=2)],
                         ids=["unchanged-version", "newer-version", "replacement-signed-close", "replacement-renewed"])
def test_verified_survivors_reopen(installed, options):
    fleet = Fleet(*installed, **options)
    fleet.clear()
    assert not fleet.closed()
    with psycopg.connect(fleet.dsn) as db:
        for change in ("UPDATE inv.node_channels SET enabled=true,version=version+1 WHERE node_id=%s",
                       "UPDATE inv.nodes SET status='online' WHERE node_id=%s"):
            with pytest.raises(psycopg.errors.CheckViolation, match="permanently withdrawn"), db.transaction():
                db.execute(change, (fleet.retired,))


REFUSED = {
    "older-version": dict(recorded=4),
    "no-close": dict(close=False),
    "unfinished-operation": dict(change=closed_by("switched")),
    "superseded-operation": dict(change=closed_by("superseded")),
    "replacement-other-close": dict(replaced=True, signed_close=False),
    "switched-after-close": dict(change=lambda q, f, m: (
        q("UPDATE inv.node_channels SET version=version+1 WHERE node_id=%s", (f.nodes[0],)),
        q("UPDATE inv.node_resource_snapshots SET channel_version=4 WHERE node_id=%s", (f.nodes[0],)),
        m[0].update(channelVersion=4))),
    "other-evidence": dict(change=wrong_member(closeEvidence="e"*64)),
    "other-certificate": dict(change=wrong_member(certificate="e"*64)),
    "retired-as-survivor": dict(change=swap_retired),
    "survivor-missing": dict(change=drop_disabled),
    "survivor-listed-twice": dict(change=repeat_member),
    "replacement-renewed-listed-twice": dict(replaced=True, renewed=True, recorded=2, change=repeat_member),
    "replacement-renewed-other-close": dict(replaced=True, renewed=True, recorded=2, change=lambda q, f, m:
                                            m[-1].update(closeEvidence="e"*64)),
    "disabled": dict(change=edit(
        "UPDATE inv.node_channels SET enabled=false,version=version+1 WHERE tenant_id=%s AND node_id=%s")),
    "expired-certificate": dict(lifetime="-1 second"),
    "old-heartbeat": dict(change=edit(
        "UPDATE inv.nodes SET heartbeat_at=now()-interval '2 minutes' WHERE tenant_id=%s AND node_id=%s")),
    "old-snapshot": dict(change=edit(
        "UPDATE inv.node_resource_snapshots SET received_at=now()-interval '16 seconds' WHERE tenant_id=%s AND node_id=%s")),
    "offline": dict(change=edit("UPDATE inv.nodes SET status='offline' WHERE tenant_id=%s AND node_id=%s")),
}


@pytest.mark.parametrize("name", REFUSED)
def test_unverified_survivor_keeps_assignment_closed(installed, name):
    Fleet(*installed, **REFUSED[name]).refused()


def test_unlisted_channel_or_missing_restore_keeps_assignment_closed(installed):
    Fleet(*installed, change=drop_member).refused("unrecognized active channel")
    Fleet(*installed, release=False).refused("verified restore required")


def test_reopening_again_after_the_replaced_fleet_renewed(installed):
    """A consumed proof stays valid only for the exact roster it named."""
    fleet = Fleet(*installed, replaced=True, renewed=True, recorded=2)
    def close_again():
        with psycopg.connect(fleet.dsn, autocommit=True) as db:
            db.execute("UPDATE inv.tenant_controls SET kill_switch=true,version=version+1 WHERE tenant_id=%s",
                       (fleet.tenant,))
    fleet.clear()
    close_again()
    fleet.clear()
    close_again()
    with psycopg.connect(fleet.dsn, autocommit=True) as db:
        db.execute("UPDATE inv.node_channels SET version=version+1 WHERE node_id=%s", (fleet.nodes[5],))
    with pytest.raises(psycopg.errors.RaiseException, match="previously verified survivor membership changed"):
        fleet.clear()
