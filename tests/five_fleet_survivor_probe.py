"""Exercise the measured first-release exception on a disposable five-member fleet."""
from datetime import timezone
import json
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


def quarantine(target, epoch, *, revoked=True):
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
                    WHERE tenant_id=%s AND node_id=%s AND action=%s ORDER BY version DESC LIMIT 1""",
                    (tenant,identity,'revoke' if revoked else 'provision')).fetchone()
                history = conn.execute("""SELECT version,recorded_at FROM inv.node_channel_audit
                    WHERE tenant_id=%s AND node_id=%s ORDER BY version""",(tenant,identity)).fetchall()
                assert [r["version"] for r in history]==list(range(1,event["version"]+1))
                assert all(a["recorded_at"]<b["recorded_at"] for a,b in zip(history,history[1:]))
            prior = ops.get(subjects[0],identity)
            assert prior.get("channelDisabled",False) is revoked and "operatorQuarantineReceipt" not in prior
            evidence = dict(mode="already-revoked", stoppedInterval="after-container-stop-without-floor",
                            certificate=event["certificate_sha256"],channelVersion=event["version"],
                            revokedAt=event["recorded_at"].astimezone(timezone.utc).isoformat())
            if not revoked:
                evidence.pop("revokedAt")
                evidence["mode"]="quarantine-before-revoke"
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
        except Exception as exc:
            import traceback
            from inv.errors import DomainError
            if isinstance(exc,DomainError) and exc.code in {"AUTH-0063","NODE-0062","GRAPH-0003","VAL-0003"}:
                record(exc.code)
            if isinstance(exc,psycopg.Error) and exc.sqlstate:
                record("SQLSTATE-"+exc.sqlstate)
            for frame in traceback.extract_tb(exc.__traceback__):
                filename=Path(frame.filename).name
                if filename in {"operator_quarantine.py","quarantine_order.py","containment.py",
                                "containment_approvals.py","contracts.py","db.py","approvals.py"}:
                    record(f"{filename}-{frame.lineno}")
            raise
        finally:
            setup.execute(sql.SQL("DROP ROLE {}").format(sql.Identifier(login)))


def run(request, cycle, commits):
    from five_fleet_stop import publication, provision_scope

    class InterruptedAfterStop(Exception):
        """The child proved the requested SIGKILL and its fsynced marker."""

    def stop_during_finalize(*extra):
        assert "--stop-exchange" in extra
        stopped.worker_call("finalize", "--commit-receipt", commits / (stopped.identity + ".json"),
                            *extra, case="stopped")
        # No restart proof is possible for the intentionally stopped peer.
        # Do not let publication mark it verified.
        raise InterruptedAfterStop

    record("five-commit-complete")
    stopped = Scenario(request,"node2",cycle.bundle,cycle.output)
    # The scope installer requires the entire committed batch to remain active.
    # Prepare only the scope here. Each one-use grant is requested at publication.
    for slot in ("node1", "node2", "node3", "node4"):
        node = request["nodes"][slot]["nodeId"]
        assert (cycle.workers[node] / "first-fixed-finalized.json").is_file()
        cycle.prepared_scopes[node, "finalize"] = provision_scope(cycle, request, node, "finalize")
    interrupted = cycle.prepared_scopes[stopped.identity, "finalize"]
    record("regular-finalization-scopes-ready")
    with issuance_hosts(request,cycle,commits) as hosts:
        try:
            publication(cycle, request, stopped.identity, "finalize", stop_during_finalize, lambda value: value)
        except InterruptedAfterStop:
            pass
        else:
            raise AssertionError("finalization completed without the required interruption")
        assert not inspect(stopped.name)["State"]["Running"]
        stopped.verify_preserved()
        record("SIGKILL-after-target-stop")
        cycle.cp("revoke-node-certificate","--node-id",stopped.identity,"--reason","cessation-of-operation")
        cmd = hosts.command("node5")
        docker(*cmd,"--isolated-receipt",str(uuid4()),reject=True)
        record("revocation-only-refused")
        receipt = quarantine(stopped,request["epoch"])
        record("two-votes-and-quarantine-receipt")
        # Complete the same handoff as node_renewal_control.py. A stopped
        # container alone cannot release the active renewal for the fleet.
        assert interrupted.status()["phase"] == "restarting"
        assert interrupted.handoff() == "isolated"
        assert interrupted.status()["phase"] == "isolated"
        record("interrupted-renewal-handed-to-quarantine")
        docker(*cmd,"--isolated-receipt",str(uuid4()),reject=True)
        docker(*cmd,reject=True)
        for slot in ("node1","node3","node4","node5"):
            survivor = Scenario(request,slot,cycle.bundle,cycle.output)
            flags = issue_for_node(hosts,cycle,slot,isolated_receipt=receipt) if slot=="node5" else []
            def finalize(*extra):
                return survivor.worker_call("finalize", "--commit-receipt",
                                            commits / (survivor.identity + ".json"), *flags, *extra)
            publication(cycle, request, survivor.identity, "finalize", finalize, lambda value: value)
            proof = survivor.worker_call("attest-finalized")
            assert proof["nodeId"]==survivor.identity and survivor.floor()["nodeId"]==survivor.identity
            survivor.verify_preserved()
            record(slot+"-finalized-signed-floor")
        assert interrupted.status()["phase"] == "isolated"
        assert not cycle.prepared_scopes
        assert not inspect(stopped.name)["State"]["Running"]
        stopped.verify_preserved()
        other = Scenario(request,"node1",cycle.bundle,cycle.output)
        # A paused issuer owns the operation/node flock. Query the same
        # packaged read-only CP endpoint directly instead of issuing twice.
        pkg = Path(request["workspace"])/"operator"/"normal"
        layout = json.loads((hosts.vault/"node5"/"layout.json").read_bytes())
        scope = {field:layout[field] for field in ("tenant","epoch","generation","node")}
        scope.update(operation=hosts.operation,batch=cmd[cmd.index("--batch-digest")+1])
        frames = b"".join(json.dumps(frame).encode()+b"\n" for frame in (scope,"measure","close"))
        measure = ["exec","-i","-e",f"PYTHONPATH={pkg}/tools:{pkg}/deploy/lan",hosts.control,
                   "python",cmd[3],"serve","--state",cycle.state,"--batch",cycle.bundle,"--commits",commits]
        assert json.loads(docker(*measure,input=frames))["isolation"]["receiptId"]==receipt
        with paused(hosts,[*cmd,"--isolated-receipt",receipt],"age") as (child,pid):
            wrong_receipt = quarantine(other,request["epoch"],revoked=False)
            assert wrong_receipt!=receipt
            docker(*measure,input=frames,reject=True)
            record("quarantined-survivor-refused-at-measurement")
            from inv.node_channels import revoke_channel
            from inv.tooling import NodePrincipal
            peer = Scenario(request,"node1",cycle.bundle,cycle.output)
            with psycopg.connect(peer.dsn) as conn:
                conn.execute("SET LOCAL lock_timeout='2s'")
                conn.execute("SELECT set_config('inv.tenant_id',%s,true)",(peer.tenant,))
                version = peer.channel_version()
                assert revoke_channel(conn, NodePrincipal(peer.tenant,peer.identity),expected_version=version)==version+1
            resume_rejected(hosts,child,pid)
        docker(*cmd,"--isolated-receipt",wrong_receipt,reject=True)
        record("other-device-quarantine-receipt-refused")
        docker(*cmd,"--isolated-receipt",receipt,reject=True)
        record("second-disabled-channel-and-race-refused")
