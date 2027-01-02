"""S5 to S9 continuity. Product verifies both signatures before producing the plan."""
import json
from hashlib import sha256
from s5_s8 import need, pin

def verify(ctx):
    home=ctx["trust"]/"issuance"/"bootstrap"/ctx["tenant"]
    path=home/"closure.json"
    for i in ("3","2"):
        rc,text=ctx["run_block"]("pc"+i,"241",dict(SLOT="node"+i,TENANT=ctx["tenant"],CLOSURE_SHA=ctx["closure_pin"]))
        need(rc==0 and text.splitlines().count("SEALED_HISTORY_SAME node"+i+" "+ctx["closure_pin"])==1,"NB-241")
    remote=ctx["read_pc2_closure"]()
    need(type(remote) is bytes and remote and pin(path)==ctx["closure_pin"]
         and path.read_bytes()==remote and sha256(remote).hexdigest()==ctx["closure_pin"],"closure drift")
    installation=home/"installation.json"
    need(pin(installation)==ctx["installation_pin"],"installation drift")
    plan=json.loads(installation.read_bytes())
    req=json.loads(remote)["body"]["request"]
    need(req["slot"]=="close" and req["planSha256"]==ctx["installation_pin"] and req["planId"]==plan["planId"]
         and req["tenant"]==plan["tenant"]==ctx["tenant"] and req["epoch"]==plan["epoch"]==ctx["epoch"],"another installation")
    print("NB241_PC3_PC2_SEALED_HISTORY_SAME",flush=True)
    return True
