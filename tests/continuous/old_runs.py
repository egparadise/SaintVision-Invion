"""Only synthetic pending records, on the hosted trial before S0."""
from pathlib import Path
from hashlib import sha256
from preparation import render
from continuity import require
import re

def call(c,step,when="none"):
    from job_channels import hosted
    hosted()
    args=c["old_args"]
    require(args["DB_NAME"]=="sample" and c["product"]==__import__("preparation").BASE,"synthetic source")
    script=c["preparation"]["T0",1]+"\n"+render(c["old_runs_block"],STEP=step,WHEN=when,PG=args["DB"],DB=args["DB_NAME"])
    if step=="show":
        import pexpect
        with c["spawn"]("pc3","export TERM=xterm-256color\n"+script) as child:
            child.expect_exact("다 보셨으면 q",timeout=60)
            child.send(" ")
            child.expect_exact("다 보셨으면 q",timeout=30)
            child.send("q")
            child.expect_exact("HOLD 를 적으세요: ",timeout=30)
            child.sendline("CANCEL_OK")
            child.expect(pexpect.EOF,timeout=30)
            out=child.before.replace("\r","")
            child.close()
            rc=child.exitstatus
    else:
        rc,out=c["paste"]("pc3",script,())
    require(rc==0 and out.splitlines().count("종료 코드 0")==1,"old runs block")
    return out

def intact(c):
    p=c["old_runs_path"]
    require(p.resolve(strict=True)==p and p.is_file() and p.stat().st_nlink==1,"archive path")
    raw=p.read_bytes()
    require(sha256(raw).hexdigest()==c["old_runs_pin"] and raw.count(b"\n")==c["old_runs_rows"],"archive changed")

def check_old(c):
    intact(c)
    out=call(c,"check","old")
    require(re.findall(r"(?m)^OLD_RUNS_SAME old ([0-9a-f]{12}) ([0-9a-f]{64})$",out)==[(c["old_runs_id"],c["old_runs_pin"])],"old records changed")
    intact(c)
    return True

def preserve(c):
    require("old_runs_pin" not in c and not Path("/var/lib/saintvision-old-runs").exists(),"previous decision")
    out=call(c,"show")
    found=re.findall(r"OLD_RUNS_ANSWER CANCEL_OK ([0-9a-f]{12})$",out,re.M)
    require(len(found)==1,"synthetic decision")
    saved=call(c,"save")
    (rows,pin,path),=re.findall(r"(?m)^OLD_RUNS_SAVED ([1-9][0-9]*) ([0-9a-f]{64}) (/var/lib/saintvision-old-runs/archive-[0-9]{4}\.jsonl)$",saved)
    c.update(old_runs_pin=pin,old_runs_path=Path(path),old_runs_id=found[0],old_runs_rows=int(rows),check_old_runs=check_old)
    intact(c)
    print("OLD_RUNS_DECISION_SURROGATE_ONLY",flush=True)
    return c
