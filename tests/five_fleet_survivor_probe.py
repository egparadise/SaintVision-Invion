"""Record only fixed diagnostic labels from the disposable five-device rollout."""
from pathlib import Path

import psycopg

from first_release_two_hosts import issuance_hosts, issue_for_node
from fixed_renewal_interruptions import Scenario, inspect


def record(label):
    with Path("/var/tmp/sv-survivor-checkpoints").open("a", encoding="ascii") as stream:
        print(label, file=stream, flush=True)


def run(request, cycle, commits):
    stopped = Scenario(request, "node2", cycle.bundle, cycle.output)
    with issuance_hosts(request, cycle, commits) as hosts:
        stopped.worker_call("finalize", "--commit-receipt", commits/(stopped.identity+".json"), case="stopped")
        assert not inspect(stopped.name)["State"]["Running"]
        stopped.verify_preserved()
        record("five-device-commit / SIGKILL-after-target-stop")
        cycle.cp("revoke-node-certificate", "--node-id", stopped.identity, "--reason", "cessation-of-operation")
        with psycopg.connect(stopped.dsn) as conn:
            conn.execute("SELECT set_config('inv.tenant_id',%s,true)",(stopped.tenant,))
            enabled = dict(conn.execute("SELECT node_id,enabled FROM inv.node_channels WHERE tenant_id=%s",(stopped.tenant,)))
            assert len(enabled)==5 and sum(enabled.values())==4 and not enabled[stopped.identity]
            assert conn.execute("SELECT kill_switch FROM inv.tenant_controls WHERE tenant_id=%s",(stopped.tenant,)).fetchone()==(True,)
        record("PostgreSQL / target-channel-closed / four-survivor-channels-enabled / assignments-closed")
        for slot in ("node1","node3","node4","node5"):
            survivor = Scenario(request,slot,cycle.bundle,cycle.output)
            if slot == "node5":
                try:
                    flags = issue_for_node(hosts,cycle,slot)
                except RuntimeError:
                    record(slot+" / first-release-refused")
                    continue
            else:
                flags = []
            survivor.worker_call("finalize","--commit-receipt",commits/(survivor.identity+".json"),*flags)
            proof=survivor.worker_call("attest-finalized")
            assert proof["nodeId"]==survivor.identity and survivor.floor()["nodeId"]==survivor.identity
            survivor.verify_preserved()
            record(slot+" / finalized / signed-attestation / fresh-floor")
