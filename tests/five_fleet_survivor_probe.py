"""Exercise the measured first-release exception on a disposable five-member fleet."""
from datetime import timezone
from uuid import uuid4
from pathlib import Path

import psycopg
from psycopg import sql
from psycopg.conninfo import make_conninfo

from first_release_two_hosts import docker, issuance_hosts, issue_for_node, paused, resume_rejected
from fixed_renewal_interruptions import Scenario, inspect
import sys
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/"services/control-plane/src"))
from inv.approvals import Principal
from inv.containment import Containment
from inv.containment_approvals import ControlApprovals
from inv.db import Database


def record(label):
    with Path("/var/tmp/sv-survivor-checkpoints").open("a", encoding="ascii") as stream:
        print(label, file=stream, flush=True)


def quarantine(target, epoch):
    login, password = "fixture_control_" + uuid4().hex, uuid4().hex
    tenant, identity = target.tenant, target.identity
    subjects = [Principal(tenant, "fixture-gate-" + part) for part in ("requester", "one", "two")]
    with psycopg.connect(target.dsn, autocommit=True) as setup:
        setup.execute(sql.SQL("CREATE ROLE {} LOGIN IN ROLE inv_kernel PASSWORD {}").format(
            sql.Identifier(login), sql.Literal(password)))
        try:
            db = Database(make_conninfo(target.dsn,user=login,password=password), recovery_epoch=epoch)
            ops, approvals = Containment(db), ControlApprovals(db)
            with db.transaction(tenant) as conn:
                event = conn.execute("""SELECT version,certificate_sha256,recorded_at FROM inv.node_channel_audit
                    WHERE tenant_id=%s AND node_id=%s AND action='revoke' ORDER BY version DESC LIMIT 1""",
                    (tenant,identity)).fetchone()
            prior = ops.get(subjects[0],identity)
            assert prior["channelDisabled"] and "operatorQuarantineReceipt" not in prior
            evidence = dict(mode="already-revoked", stoppedInterval="after-container-stop-without-floor",
                            certificate=event["certificate_sha256"],channelVersion=event["version"],
                            revokedAt=event["recorded_at"].astimezone(timezone.utc).isoformat())
            body = dict(expectedVersion=prior["version"], reasonCode="incident", quarantine=evidence)
            proposal = approvals.propose(subjects[0],dict(body,operation="quarantine",nodeId=identity),str(uuid4()))
            approval = proposal["approvalId"]
            for voter,expected in zip(subjects[1:],("pending","approved"),strict=True):
                challenge = approvals.challenge(voter,approval)
                result = approvals.decide(voter,approval,dict(challenge,decision="approve"),str(uuid4()))
                assert result["status"] == expected
            result = ops.change(subjects[0],"quarantine",dict(body,approvalId=approval),str(uuid4()),identity)
            assert result["control"]["nodeStatus"]=="quarantined"
            return result["quarantineReceipt"]["receiptId"]
        finally:
            setup.execute(sql.SQL("DROP ROLE {}").format(sql.Identifier(login)))


def run(request, cycle, commits):
    record("five-commit-complete")
    stopped = Scenario(request,"node2",cycle.bundle,cycle.output)
    with issuance_hosts(request,cycle,commits) as hosts:
        stopped.worker_call("finalize","--commit-receipt",commits/(stopped.identity+".json"),case="stopped")
        assert not inspect(stopped.name)["State"]["Running"]
        stopped.verify_preserved()
        record("SIGKILL-after-target-stop")
        cycle.cp("revoke-node-certificate","--node-id",stopped.identity,"--reason","cessation-of-operation")
        cmd = hosts.command("node5")
        docker(*cmd,"--isolated-receipt",str(uuid4()),reject=True)
        record("revocation-only-refused")
        receipt = quarantine(stopped,request["epoch"])
        record("two-votes-and-quarantine-receipt")
        docker(*cmd,"--isolated-receipt",str(uuid4()),reject=True)
        docker(*cmd,reject=True)
        for slot in ("node1","node3","node4","node5"):
            survivor = Scenario(request,slot,cycle.bundle,cycle.output)
            flags = issue_for_node(hosts,cycle,slot,isolated_receipt=receipt) if slot=="node5" else []
            survivor.worker_call("finalize","--commit-receipt",commits/(survivor.identity+".json"),*flags)
            proof = survivor.worker_call("attest-finalized")
            assert proof["nodeId"]==survivor.identity and survivor.floor()["nodeId"]==survivor.identity
            survivor.verify_preserved()
            record(slot+"-finalized-signed-floor")
        with paused(hosts,[*cmd,"--isolated-receipt",receipt],"age") as (child,pid):
            from inv.node_channels import revoke_channel
            from inv.tooling import NodePrincipal
            peer = Scenario(request,"node1",cycle.bundle,cycle.output)
            with psycopg.connect(peer.dsn) as conn:
                conn.execute("SET LOCAL lock_timeout='2s'")
                conn.execute("SELECT set_config('inv.tenant_id',%s,true)",(peer.tenant,))
                version = peer.channel_version()
                assert revoke_channel(conn, NodePrincipal(peer.tenant,peer.identity),expected_version=version)==version+1
            resume_rejected(hosts,child,pid)
        docker(*cmd,"--isolated-receipt",receipt,reject=True)
        record("second-disabled-channel-and-race-refused")
