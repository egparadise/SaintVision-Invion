"""Exercise the live v2 supervisor and a PostgreSQL stop gate. Only run on disposable Linux."""
import json
import os
import psycopg
import pytest
from test_approvals import approval
from test_containment import operators, change
from test_dispatch_node import prepare_queue
from test_live_renewal import live, command, identity, wait_until
from test_node_runtime import node_runtime, container
from test_snapshots import storage
from test_long_runs_real_pg import poll, session
from test_overlap_idle_pg import check

pytestmark = pytest.mark.postgres


def test_live_overlap_stop_guard(live):
    assert os.environ["INV_LIVE_RENEWAL"]=="1"
    a=operators(live)
    a.workload.update(command=["/probe","renewal-continuity"],timeoutSeconds=90)
    prepare_queue(a)
    assert a.worker.once(a.e.tenant)=="progress"

    def confirmed():
        poll(a)
        return session(a)["node_state"]=="running" and session(a)["acked_sequence"]==1

    wait_until(confirmed)
    before=identity(a)
    change(a,"kill")
    check(a,psycopg.errors.RaiseException)
    assert identity(a)==before and session(a)["node_state"]=="running"
    report=json.loads(command(*a.args,"--adoption-check","--limits",a.path/"limits.json"))
    assert any(item["Decision"]!="complete" for item in report["Items"])
    assert identity(a)==before
    wait_until(lambda: poll(a)=="stopped",45)
    assert session(a)["node_state"]=="stopped" and container(a) is None
    check(a)
    report=json.loads(command(*a.args,"--adoption-check","--limits",a.path/"limits.json"))
    assert report["Ready"] and all(item["Decision"]=="complete" and item["Reason"]=="receipt_bound"
                                   for item in report["Items"])
    command("sudo","systemctl","restart",a.unit)
    wait_until(a.ready)
    assert session(a)["node_state"]=="stopped" and container(a) is None
