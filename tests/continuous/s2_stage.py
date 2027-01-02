"""Connect the two login backups on the same disposable identity provider."""
from continuity import require
from preparation import render
from pathlib import Path
import re,shlex

def proof(output):
    rows=output.splitlines()
    def line(pattern):
        hits=[m for x in rows if (m:=re.fullmatch(pattern,x))]
        require(len(hits)==1,"backup evidence")
        return hits[0][1]
    return line(r"LOGIN_BACKUP_OK ([a-f0-9]{64})"),line(r"([a-f0-9]{64})  cipher\.sha256")

def portal_flags(text,actions):
    rows=[line for line in text.splitlines() if re.match(r"^OK (?:preflight|register|check)(?:\s|$)",line)]
    require(len(rows)==len(actions),"portal result count")
    flags=[]
    for row,action in zip(rows,actions):
        m=re.fullmatch("OK "+action+" LEGACY_PATH_WILDCARD ([01])",row)
        require(m,"portal result shape")
        flags.append(m[1])
    require(len(set(flags))==1,"portal wildcard changed")
    return flags[0]

def run(c):
    from job_channels import hosted
    hosted()
    cfg=c["login_inputs"]
    b=c["login_blocks"]
    if c["login_upgrade"]:
        from cold_login import upgraded_blocks
        b=dict(b,**upgraded_blocks(c))
    first=cfg["first"]
    cid=cfg["direct"]["IDP_ID"]
    require(cid==cfg["direct"]["S0_LOGIN_ID"]==first["container"],"login container")
    direct=cfg["direct"]
    require(direct.get("S0_LOGIN_PORT")=="8443" and c["issuer"].split("/")[2]==direct["S0_LOGIN_HOST"]
            and cid==c["login_id"],"login endpoint")
    logout_env="export "+" ".join(k+"="+shlex.quote(direct[k]) for k in ("S0_LOGIN_HOST","S0_LOGIN_ID","S0_LOGIN_PORT"))+"\n"
    def paste(body,steps=()):
        rc,out=c["paste"]("pc3",b["T0"]+"\n"+body,steps)
        require(rc==0,"login terminal")
        return out
    def verify(job):
        return proof(paste(render(b["156c"],JOB=job,BEFORE=cid,READY=first["ready"])))
    require(verify(first["job"])==(cid,first["cipher"]),"S1 backup changed")
    values=cfg["public"]
    require(set(values)==set("REALM REALM_ID OWNER_ID PRIVATE REPO PYTHON_BIN".split()),"public inputs")
    require(Path(values["PRIVATE"])!=Path(cfg["record"]),"separate record")
    def prefix():
        env=dict(values,ORIGIN="https://127.0.0.1:18443",S2_RECORD=cfg["record"],S0_REVIEWED_SHA256=cfg["review"])
        return "".join("export "+k+"="+shlex.quote(str(v))+"\n" for k,v in env.items())+render(b["200s"],**cfg["direct"])+"\n"
    def evidence(s):
        require(re.findall(r"(?m)^REVIEW_REQUIRED ([a-f0-9]{64})$",s)==[cfg["review"]],"direct evidence")
    try:
        require(c["login_admin"](c) is True,"synthetic admin login")
        out=paste(prefix()+render(b["200a"],S0_REVIEWED_SHA256=cfg["review"],S2_RECORD=cfg["record"]))
        evidence(out)
        wildcard=portal_flags(out,["preflight"])
        for step in ("inspect","open","assign","close","flow","password","otp","client"):
            if step=="open" and not cfg["needs_open"]:continue
            if step=="close":require(c["register_mfa"](c) is True,"registration")
            result=c["login_step"](c,step)
            require(result.splitlines().count("OK "+step)==1,"login step")
        require(c["review_dns"](c)==cfg["direct"]["S0_DNS_SHA256"],"DNS changed")
        out=paste(prefix()+b["200b"],[(re.compile(r"번호 ([0-9]{4}): "),lambda m:"sv-portal "+m[1])])
        evidence(out)
        require(portal_flags(out,["register","check"])==wildcard,"legacy portal changed")
    finally:
        cleared=paste(logout_env+render(b["166"],IDP_ID=cid,ADMIN=cfg["admin"]))
        expected=["ADMIN_LOGOUT_ACCEPTED","ADMIN_FILE_ABSENT","ADMIN_SESSION_CLEARED"]
        require([line for line in cleared.splitlines() if line.startswith("ADMIN_")]==expected,"admin cleanup")
    second=c["cold_backup"](c,"S2")
    require(second["job"]!=first["job"] and second["form"]!=first["form"],"backup reuse")
    actual=verify(second["job"])
    require(actual==(cid,second["cipher"]) and actual[1]!=first["cipher"],"second backup")
    c["login_backup"]=second
    return c
