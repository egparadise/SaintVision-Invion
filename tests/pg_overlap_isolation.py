"""Determine whether isolated re-enrollment can retire a device with an unsettled attempt."""
from pathlib import Path
from tempfile import TemporaryDirectory
from uuid import uuid4

import psycopg
from psycopg import sql
from psycopg.conninfo import make_conninfo
import pytest

import node_device_withdrawal
from node_overlap_attempt import admit
from pg_overlap_attempts import OBSERVED, envelope, setup_keys


def check_isolated_replacement(operator, admin_dsn, document, raw, signatures, args, members):
    tenant,epoch = args["tenant"],args["epoch"]
    node = document["receipt"]["removedNodeId"]
    origin = args["original_commit_sha256"]
    # Begin at the crash boundary: no final archive exists. This test covers
    # the DB prerequisite for replacement, not the preceding host transition.
    with psycopg.connect(admin_dsn,autocommit=True) as setup:
        oid = setup.execute("SELECT oid FROM pg_database WHERE datname=current_database()").fetchone()[0]
        login = "sv_overlap_operator_" + str(oid)
        password = uuid4().hex
        setup.execute(sql.SQL("ALTER ROLE {} PASSWORD {}").format(sql.Identifier(login),sql.Literal(password)))
    with TemporaryDirectory(dir="/var/lib") as home, psycopg.connect(
            make_conninfo(admin_dsn,user=login,password=password)) as recovery:
        trust = Path(home)
        grant, sig = envelope(setup_keys(trust), node, (tenant,epoch,origin,None))
        admit(recovery,grant,sig,trust,node=node,tenant=tenant,epoch=epoch,origin=origin,
              tip=None,members=members,observed_state=OBSERVED)
        recovery.commit()
        def snapshot():
            return (operator.execute("SELECT kill_switch,version FROM inv.tenant_controls WHERE tenant_id=%s",
                                     (tenant,)).fetchone(),
                    operator.execute("SELECT node_id,enabled,version FROM inv.node_channels WHERE tenant_id=%s "
                                     "ORDER BY node_id",(tenant,)).fetchall(),
                    recovery.execute("SELECT grant_bytes,archive_sha,superseded_by FROM sv_transition.overlap_attempts "
                                     "WHERE node_id=%s",(node,)).fetchone())
        before = snapshot()
        assert before[0][0] and before[2] == (grant,None,None)
        assert (node,False,members[node]) in before[1]
        with pytest.raises(psycopg.errors.RaiseException,match="unsettled final publication"):
            node_device_withdrawal.apply(operator,raw,signatures,**args)
        operator.commit()
        assert snapshot() == before
        assert operator.execute("SELECT count(*) FROM sv_transition.membership_withdrawals").fetchone() == (0,)
        print("Isolated replacement blocked at withdrawal: unsettled final publication")
