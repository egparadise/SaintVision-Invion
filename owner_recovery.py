"""Private site adapter. PC3 closes locally after retirement, never over SSH."""
from pathlib import Path
import os
from node_overlap_recovery import canonical
from node_issuance_authority import parse
from node_transition_approval import digest, require, HEX
from node_bootstrap_issuance import pin
from node_overlap_authorization import uuid_text


def records(raw, proof, result, issuer):
    body = parse(raw)["request"]
    operation = body["operation"]
    uuid_text(operation)
    record = canonical(dict(requestHash=digest(raw), approvalHash=digest(proof),
                            approvalMode=body["approvalMode"], approvalModeVersion=body["approvalModeVersion"],
                            serials=body["serials"]))
    issue = "issue-" + operation
    confirm = "confirm-" + operation
    pc2 = {issue:record, issue+".result":result,
           issue+".done":canonical(dict(record=digest(record),response=digest(result)))}
    if result==b"spent":
        pc2={issue:record}
    for serial in body["serials"].values():
        pc2["serial-"+pin(issuer.public_key())+"-"+serial] = record
    pc5 = {confirm:canonical(parse(proof)["confirmation"]), confirm+".ack":proof}
    return pc2, pc5


def image(files):
    return {n:digest(data) for n,data in files.items()}


def check(t, body, files):
    uuid_text(body["tenant"])
    folder = t.secure(t.TRUST/"issuance"/"regular"/body["tenant"])
    for name, data in files.items():
        require(t.read(folder/name) == data, "local spent evidence differs")


def evidence(t, raw, proof, result, issuer, role):
    pc2, pc5 = records(raw,proof,result,issuer)
    if role:
        check(t,parse(raw)["request"],pc2 if role=="node2" else pc5)
    # Never forward opaque file contents. The receiving side derives every byte too.
    return canonical(dict(pc2=image(pc2),pc5=image(pc5),request=digest(raw),
                          approval=digest(proof),response=digest(result)))


def scope(t, raw):
    body = parse(raw)["request"]
    for field in ("tenant","epoch","operation"):
        uuid_text(body[field])
    folder = t.secure(t.TRUST/"issuance"/"recovery"/body["tenant"])
    require(folder.stat().st_mode & 0o777 == 0o700, "PC3 private archive required")
    seed = parse(t.read(folder/"origin.json"))
    require(set(seed)=={"tenant","epoch","pc2","pc5"} and seed["tenant"]==body["tenant"]
            and seed["epoch"]==body["epoch"] and all(HEX.fullmatch(seed[k]) for k in ("pc2","pc5")),
            "missing or changed founding record")
    return folder, body, digest(canonical(seed))


def chain(t, folder, previous):
    names = {p.name for p in folder.iterdir()}-{"origin.json"}
    n = 1
    while str(n)+".closed" in names or str(n)+".spent" in names or str(n)+".historical" in names:
        stem = str(n)
        pending = t.read(folder/(stem+".pending"))
        staged = t.read(folder/(stem+".ready"))
        terminal="spent" if stem+".spent" in names else ("historical" if stem+".historical" in names else "closed")
        receipt = t.read(folder/(stem+"."+terminal))
        require((terminal=="spent")== (t.read(folder/(stem+".response"))==b"spent"),"wrong terminal record")
        request = parse(pending)
        require(request["previous"]==previous and request["sequence"]==n and
                parse(staged)["pending"]==digest(pending) and parse(receipt)["ready"]==digest(staged)
                and parse(receipt)["sequence"]==n, "archive chain mismatch")
        check_stage(t,folder,n,request,parse(staged))
        names -= {stem+"."+ext for ext in ("pending","ready",terminal,"request","approval","response")}
        previous = digest(receipt)
        n += 1
    require(names <= {str(n)+"."+ext for ext in ("pending","ready","request","approval","response")}
            and (not names or str(n)+".pending" in names), "unexpected or incomplete history")
    return n,previous,names


def check_stage(t,folder,n,pending,stage):
    for ext in ("request","approval","response"):
        value = digest(t.read(folder/(str(n)+"."+ext)))
        require(stage["ledger"][ext]==value and (ext!="request" or value==pending["request"]),
                "archived file differs")


def start(t, token, raw):
    folder, b, initial = scope(t,raw)
    n,previous,names = chain(t,folder,initial)
    data = canonical(dict(sequence=n,previous=previous,operation=b["operation"],token=token,request=digest(raw)))
    if names:
        require(t.read(folder/(str(n)+".pending"))==data,"different operation still pending")
    else:
        require(all(parse(t.read(folder/(str(i)+".pending")))["operation"]!=b["operation"]
                    for i in range(1,n)), "operation already closed")
        t.append(folder/(str(n)+".pending"),data)
    return folder,n,data


def stage(t,token,raw,proof,result,ledger):
    folder,n,data = start(t,token,raw)
    for ext,value in zip(("request","approval","response"),(raw,proof,result)):
        t.save(folder/(str(n)+"."+ext),value)
    t.save(folder/(str(n)+".ready"),canonical(dict(pending=digest(data),ledger=parse(ledger))))


def retired(t,token,state):
    # Only the PC3 root retirement wrapper calls this, under the same exchange lock.
    raw,proof,result = [t.read(p) for p in t.paths("import",token)]
    folder,b,initial = scope(t,raw)
    n,previous,names = chain(t,folder,initial)
    if not names:
        require(n>1,"no pending renewal")
        n -= 1
    pending = t.read(folder/(str(n)+".pending"))
    row = parse(pending)
    ready = t.read(folder/(str(n)+".ready"))
    require(row["token"]==token and row["request"]==digest(raw) and row["sequence"]==n
            and parse(ready)["pending"]==digest(pending),"wrong closure")
    check_stage(t,folder,n,row,parse(ready))
    import json
    journal = json.loads(t.read(state/"leaf-rotation-batch.json"))
    batch = digest(canonical([t.regular.PURPOSE,digest(raw),digest(result)]))[:32]
    require(journal["phase"]=="finalized" and journal["batchId"]==batch and
            t.read(state/("renewal-"+b["operation"]+".request"))==raw and
            parse(ready)["ledger"]["approval"]==digest(proof) and parse(ready)["ledger"]["response"]==digest(result),
            "retirement not verified")
    out = canonical(dict(sequence=n,ready=digest(ready),batch=batch,operation=b["operation"]))
    t.save(folder/(str(n)+".closed"),out)
    return n,digest(out)


def latest(t,raw,seq,expected):
    folder,_,initial = scope(t,raw)
    n,previous,names = chain(t,folder,initial)
    require(not names and n==seq+1 and previous==expected and seq>0,
            "pending, missing or stale recovery anchor")
    return folder

def active(t,state):
    """Only an independently identified current publication can close."""
    import json, re
    journal=json.loads(t.read(state/"leaf-rotation-batch.json"))
    require(journal["phase"]=="finalized","retirement is incomplete")
    found=[]
    for folder in t.secure(t.EX).iterdir():
        if not re.fullmatch("[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}",folder.name):
            continue
        request,proof,response=t.paths("import",folder.name)
        if not response.exists():
            continue
        batch=digest(canonical([t.regular.PURPOSE,digest(t.read(request)),digest(t.read(response))]))[:32]
        if batch==journal["batchId"]:
            found.append(folder.name)
    require(len(found)==1,"ambiguous or missing retired exchange")
    return found[0]

def originals(t,state):
    import re
    actual={}
    for path in state.glob("renewal-*.request"):
        raw=t.read(path)
        operation=parse(raw)["request"]["operation"]
        uuid_text(operation)
        require(path.name=="renewal-"+operation+".request","wrong operation filename")
        actual[operation]=digest(raw)
    seen=set()
    for home in t.secure(t.EX).iterdir():
        if not re.fullmatch("[0-9a-f-]{36}",home.name):continue
        p=t.paths("request",home.name)[0]
        marker=p.parent/"recovery-pending.json"
        if not os.path.lexists(marker):continue
        raw=t.read(p)
        op=parse(raw)["request"]["operation"]
        require(op not in seen and actual.get(op)==digest(raw) and
                t.read(marker)==canonical(dict(operation=op,request=digest(raw))),"orphan or different pending request")
        seen.add(op)
    return actual


def compare_local(t,folder,state):
    """The product writes a second copy before publication, independent of the transfer account."""
    records={}
    for item in folder.glob("*.pending"):
        row=parse(t.read(item))
        uuid_text(row["operation"])
        require(row["operation"] not in records,"duplicate operation")
        records[row["operation"]]=row["request"]
    require(originals(t,state)==records,
            "local CP request missing or additional pending operation")


def note(t,token,raw):
    """Local CP original is already durable. A lost side record cannot authorize recovery."""
    req=parse(raw)["request"]
    where=t.paths("request",token)[0].parent
    t.save(where/"recovery-pending.json",canonical(dict(operation=req["operation"],request=digest(raw))))
    folder,b,seed=scope(t,raw)
    n,_,names=chain(t,folder,seed)
    state=t.secure(Path(t.read(t.TRUST/"layout-state").decode("utf8").strip()))
    history=[parse(t.read(folder/(str(i)+".pending"))) for i in range(1,n)]
    wanted={row["operation"]:row["request"] for row in history}
    wanted[req["operation"]]=digest(raw)
    bad=bool(names) or len(wanted)!=n or originals(t,state)!=wanted
    return b"HOLD" if bad else b"NOTED"


def verify_history(t,raw,proof,result,ca):
    from datetime import timedelta
    from cryptography import x509
    b=parse(raw)["request"]
    at=t.regular.utc(b["created"]) if result==b"spent" else (
        x509.load_pem_x509_certificate(parse(result)["leaves"]["CP"].encode()).not_valid_before_utc+timedelta(minutes=5))
    b,issuer,current=t.regular.validate(raw,ca,at)
    require(b["approvalMode"]==t.regular.ONE,"unexpected mode")
    t.regular.verify_approval(t.TRUST,b,raw,proof,current,issuer)
    if result!=b"spent":
        t.regular.check_result(raw,result,ca,at)
    return issuer


def live(t,raw,proof,result,role):
    b=parse(raw)["request"]
    uuid_text(b["tenant"])
    where=t.TRUST/"issuance/regular"/b["tenant"]
    issuer=verify_history(t,raw,proof,result,t.read(where/"ca.pem"))
    if result==b"spent" and role=="node2":
        for ext in (".result",".done"):
            require(not os.path.lexists(where/("issue-"+b["operation"]+ext)),"existing result or partial write")
    return evidence(t,raw,proof,result,issuer,role)


def archive(t,token,raw,proof,result,record,*,local=False,current=None):
    source=t.paths("request",token)[0]
    b=parse(raw)["request"]
    state=t.secure(Path(t.read(t.TRUST/"layout-state").decode("utf8").strip()))
    uuid_text(b["operation"])
    require(t.read(state/("renewal-"+b["operation"]+".request"))==raw==t.read(source),"wrong CP history")
    issuer=verify_history(t,raw,proof,result,t.read(t.TRUST/"issuance/renewal-ca.pem"))
    require(record==evidence(t,raw,proof,result,issuer,None),"wrong archived record")
    if result!=b"spent":
        require(t.read(source.parent/"approval.json")==proof and t.read(source.parent/"response.json")==result,
                "import files missing")
    else:
        require(not os.path.lexists(source.parent/"response.json"),"completed request")
    if not local:
        t.save(source.parent/"backup-proof.json",proof)
        t.save(source.parent/"backup-ledger.json",record)
        return
    require(current is not None,"local finalization required")
    stage(t,token,raw,proof,result,record)
    if token!=current:
        folder,_,initial=scope(t,raw)
        n,_,_=chain(t,folder,initial)
        ready=t.read(folder/(str(n)+".ready"))
        t.save(folder/(str(n)+(".spent" if result==b"spent" else ".historical")),canonical(dict(sequence=n,ready=digest(ready),operation=b["operation"])))


def missing(t,token,raw):
    folder,b,seed=scope(t,raw)
    seq,_,names=chain(t,folder,seed)
    known={parse(t.read(folder/(str(i)+".pending")))["operation"] for i in range(1,seq)}
    state=t.secure(Path(t.read(t.TRUST/"layout-state").decode("utf8").strip()))
    actual=originals(t,state)
    for i in range(1,seq):
        row=parse(t.read(folder/(str(i)+".pending")))
        require(actual.get(row["operation"])==row["request"],"closed source differs")
    wanted={sha for op,sha in actual.items() if op not in known}
    jobs={}
    for home in t.secure(t.EX).iterdir():
        import re
        if not re.fullmatch("[0-9a-f-]{36}",home.name): continue
        file=t.paths("request",home.name)[0]
        if not file.exists():continue
        sha=digest(t.read(file))
        if sha in wanted:
            require(sha not in jobs,"ambiguous operation")
            jobs[sha]=home.name
    require(set(jobs)==wanted and len(jobs)<=64,"missing CP attempts")
    order=sorted(jobs.values(),key=lambda s:(s==token,s))
    if names:
        first=parse(t.read(folder/(str(seq)+".pending")))["token"]
        order.remove(first)
        order.insert(0,first)
    return order

def finalize(t,state,token):
    require(active(t,state)==token,"current retirement required")
    raw=t.read(t.paths("request",token)[0])
    folder,_,_=scope(t,raw)
    for job in missing(t,token,raw):
        source,approval,result=t.paths("import",job)
        proof=t.read(source.parent/"backup-proof.json")
        record=t.read(source.parent/"backup-ledger.json")
        response=t.read(result) if os.path.lexists(result) else b"spent"
        archive(t,job,t.read(source),proof,response,record,local=True,current=token)
    compare_local(t,folder,state)
    return retired(t,token,state)
