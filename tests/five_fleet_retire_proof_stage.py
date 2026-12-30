"""Wrap the existing hosted renewal stage and observe the installed CP retirement command."""
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys

import psycopg
from five_fleet_regular_cycle import RegularCycle,publish_json


def digest(raw):
    return hashlib.sha256(raw).hexdigest()


def retirement(request,cycle,actual,args):
    state=json.loads((cycle.state/"private-state.json").read_bytes())
    assert state["tenantId"]==request["tenant"] and state["epoch"]==request["epoch"]
    scope=state["tenantId"]+"/"+state["epoch"]
    journal=cycle.state/"leaf-rotation-batch.json"
    before=journal.read_bytes()
    assert json.loads(before)["phase"]=="switched"
    receipts={json.loads(Path(args[i+1]).read_bytes())["nodeId"]:Path(args[i+1])
              for i in range(0,len(args),2) if args[i]=="--finalized-receipt"}
    batch=json.loads((cycle.bundle/"batch.json").read_bytes())
    assert set(receipts)==set(cycle.workers)=={r["nodeId"] for r in batch["nodes"]}
    def rows(conn):
        return conn.execute("SELECT node_id,channel_version,certificate_sha256,evidence_digest "
                            "FROM sv_transition.closed_node_steps s JOIN sv_transition.operations o USING(operation) "
                            "WHERE o.scope=%s ORDER BY node_id,channel_version",(scope,)).fetchall()
    with psycopg.connect(state["adminDSN"],autocommit=True) as conn:
        prior=rows(conn)
        for node,path in receipts.items():
            selection=conn.execute("SELECT fixed FROM sv_transition.renewal_layouts WHERE scope=%s AND node_id=%s",
                                   (scope,node)).fetchone()
            assert selection is not None
            version="4" if selection[0] else "3"
            proof=json.loads(path.read_bytes())
            assert proof["schemaVersion"]=="saintvision-node-finalized-attestation:"+version
            assert json.loads(proof["evidence"])["schemaVersion"]=="saintvision-node-finalized-rotation:"+version
            changed=dict(proof,schemaVersion="saintvision-node-finalized-attestation:"+("3" if selection[0] else "4"))
            bad=cycle.output/(node+"-wrong-format.json")
            publish_json(bad,changed)
            wrong=[bad if str(x)==str(path) else x for x in args]
            command=[sys.executable,str(cycle.pilot),"--state",str(cycle.state),"retire-leaf-rotation-batch",*map(str,wrong)]
            result=subprocess.run(command,capture_output=True,timeout=90,stdin=subprocess.DEVNULL)
            assert result.returncode!=0 and journal.read_bytes()==before and rows(conn)==prior
        value=actual(cycle,"retire-leaf-rotation-batch",*args)
        assert json.loads(journal.read_bytes())["phase"]=="finalized"
        archive=cycle.state/"leaf-rotation-finalized"/(batch["batchId"]+".json")
        archived=json.loads(archive.read_bytes())
        assert {k:v.encode() for k,v in archived["nodeFinalizations"].items()}=={k:v.read_bytes() for k,v in receipts.items()}
        observed=rows(conn)
        for proposal in batch["nodes"]:
            n=proposal["nodeId"]
            assert (n,proposal["targetChannelVersion"],proposal["nextNodeCertificateSHA256"],
                    digest(receipts[n].read_bytes())) in observed
    evidence=cycle.state.parent/"retirement-proof"
    stage=request["command"]
    previous={"four-renew":"three-renew","five-renew":"four-renew","five-rerenew":"five-renew"}.get(stage)
    if previous:
        old=json.loads((evidence/(previous+".json")).read_bytes())
        assert old["batch"]!=batch["batchId"] and digest(Path(old["archive"]).read_bytes())==old["sha"]
        for proposal in batch["nodes"]:
            n=proposal["nodeId"]
            if n in old["versions"]:
                assert proposal["currentChannelVersion"]==old["versions"][n]
    publish_json(evidence/(stage+".json"),dict(batch=batch["batchId"],archive=str(archive),
                 sha=digest(archive.read_bytes()),versions={n:r["targetChannelVersion"] for r in batch["nodes"] for n in [r["nodeId"]]}))
    return value


def main():
    from five_fleet_renew_stage import run
    request=json.loads(Path(os.environ["NODE_FIVE_FLEET_INPUT"]).read_bytes())
    assert os.environ.get("GITHUB_ACTIONS")=="true" and os.geteuid()==0
    assert Path(request["workspace"]).resolve().is_relative_to("/var/lib")
    assert not os.path.samefile("/proc/self/ns/mnt","/proc/1/ns/mnt")
    seen=[]
    original=RegularCycle.cp
    def checked(cycle,command,*args):
        if command!="retire-leaf-rotation-batch":
            return original(cycle,command,*args)
        result=retirement(request,cycle,original,args)
        seen.append(True)
        return result
    RegularCycle.cp=checked
    try:
        result=run(request)
    finally:
        RegularCycle.cp=original
    assert seen==[True] and result["status"]=="PASS"
    publish_json(Path(os.environ["NODE_FIVE_FLEET_OUTPUT"]),result)


if __name__=="__main__":
    main()
