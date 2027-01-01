"""Sign an output-only command twice with a one-millicore difference. No assignment writes."""
import json
import secrets
import time
from datetime import datetime, timedelta, timezone
from uuid import uuid4
from cryptography.hazmat.primitives.serialization import load_pem_private_key
from inv import renewals
from inv.errors import DomainError
from inv.node_transport import bound_receipt
from provision_node_execution import limits_plan
from lan_execution import NodeChannels, NodePrincipal, permit, digest

def probe(linux,db,client,state,ch):
    for slot,device in linux.ids.items():
        snapshot=NodeChannels(db).snapshot(NodePrincipal(linux.r.tenant,device),observation_only=True)
        nonce=secrets.token_hex(32)
        report=client.capabilities(snapshot,nonce)
        assert report["nonce"]==nonce and report["nodeId"]==device
        limits_plan(linux.configs[slot]/"limits.json",report)
    print("FIVE_LIVE_LIMITS_MATCH",flush=True)
    limit=json.loads((linux.configs["node2"]/"limits.json").read_bytes())["maxCpuMillisPerExecution"]
    renewal_key=load_pem_private_key(linux.initial_worker["renewal.pem"],None)
    for cpu in (limit+1,limit):
        claim,allocations=permit(state,linux.job_image,"output")
        claim.launch["cpuMillis"]=allocations[0]["lease"]["amount"]=cpu
        claim.claim["planDigest"]=digest(claim.launch)
        instance=str(uuid4())
        envelope=renewals.seal_start(claim.claim,claim.launch,allocations,instance_id=instance,
            lease_window_seconds=50,signing_key=linux.keys["signer"])
        now=datetime.now(timezone.utc)
        payload={k:claim.claim[k] for k in ("tenantId","nodeId","recoveryEpoch","runId","commandId","claimId")}
        payload.update(instanceId=instance,permitDigest=renewals.permit_digest(envelope),sequence=1,
            issuedAt=now.isoformat(),notAfter=(now+timedelta(seconds=40)).isoformat(),
            totalNotAfter=renewals.latest_total(claim.claim,claim.launch).isoformat())
        signed=renewals.seal_renewal(payload,lease_window_seconds=50,signing_key=renewal_key)
        try:
            client.long_start(ch,dict(permit=envelope,renewal=signed))
        except DomainError as e:
            assert cpu>limit and e.code=="NODE-0074"
            print("OVER_LIMIT_REFUSED",flush=True)
            continue
        assert cpu==limit
        ref={k:payload[k] for k in ("commandId","claimId","instanceId")}
        for _ in range(50):
            try:
                result=client.long_receipt(ch,ref)
                break
            except DomainError as e:
                assert e.code=="NODE-0074"
                time.sleep(.5)
        else:
            raise RuntimeError("no completed v2 receipt")
        bound_receipt(result["receipt"],envelope)
        assert result["instanceId"]==instance and result["receipt"]["processStarted"] and result["receipt"]["exitCode"]==0
        print("AT_LIMIT_V2_OK",flush=True)
