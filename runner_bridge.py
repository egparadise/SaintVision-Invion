"""Separate compact-runner integration trial. No live installation entry point."""
import base64
import json
import os
from pathlib import Path
import re
from publication import publish, TIMEOUT_TEXT
from wait_contract import digest, require, unique, secure, utc

PIN = "62d80eac0061d9f8605a166dd6a1e16e72080dfa5539079516d0603b7bb038be"
OUT = 'OUT="/etc/saintvision/s14-files/$BATCH/permits"'


def numbered(full):
    require(re.fullmatch(r"[0-9a-f]{64}",full),"invalid full digest")
    return "\n".join(f"{i+1}  {full[i*8:i*8+8]}" for i in range(8))


def boot_screen(status, lines, slot, grant):
    require(type(status) is int and status==0 and re.fullmatch("node[1-4]",slot),"boot status")
    rows=lines.splitlines()
    require(rows and rows[-1]=="종료 코드 0" and sum(row.startswith("종료 코드") for row in rows)==1,"boot trailer")
    require([row for row in rows if row.startswith("BOOT_KEPT")]==["BOOT_KEPT grant "+slot+" "+digest(grant)],"boot kept")
    rows=rows[:-1]
    hashes=[row for row in rows if row.startswith("BOOT_GRANT_SHA")]
    require(len(hashes)==1 and rows[-1]==hashes[0] and
            hashes[0]=="BOOT_GRANT_SHA "+digest(grant),"boot digest")
    return numbered(digest(grant))


def packet(body):
    return "-|" + base64.b64encode(body.encode()).decode("ascii")


def prepare(scope, card, out):
    src = Path(__file__).with_name("NB-142a.bash").read_bytes()
    require(digest(src) == PIN, "142a changed")
    body = src.decode()
    fields = dict(NODE=scope["node"], OPERATION=scope["operation"], BATCH=scope["batch"])
    for name in ("LAYOUT","BACKUPS","IDENTITY","ISOLATED","CP_HOST","CP_PORT","CP_USER","PY"):
        fields[name] = card[name]
    require(set(card)==set(fields)-{"NODE","OPERATION","BATCH"}, "card fields")
    for name,value in fields.items():
        require(re.fullmatch(r"[a-zA-Z0-9_./:-]+", value) and ".." not in value.split("/"), "field")
        body,n = re.subn(r"\b"+name+r"='<[^'\n]+>'",name+"='"+value+"'",body)
        require(n==1,"field binding")
    require(body.count(OUT)==1 and re.fullmatch(r"/[a-zA-Z0-9_./-]+",str(out))
            and out.name=="permits" and out.parent.parent.name==scope["batch"],"output binding")
    return packet(body.replace(OUT,"OUT='"+str(out)+"'"))


def terminal_result(stdout, status):
    require(type(status) is int and status in (0,1),"terminal status")
    suffix=f"종료 코드 {status}\n".encode()
    require(stdout.endswith(suffix),"terminal trailer")
    body=stdout[:-len(suffix)]
    require((status==1 and not body) or
            (status==0 and body.endswith(b"\n") and body.count(b"\n")==1),"terminal payload")
    return body


def run_pc4(base,scope,card,pem,pin,history,launch,display,confirm=None):
    def issue(out):
        with launch(prepare(scope,card,out)) as child:
            line=child.stderr.readline(4097)
            require(len(line)<=4096 and line.endswith(b"\n"),"request line")
            report=json.loads(line,object_pairs_hook=unique)
            require(set(report)=={"request","requestSHA256","expires"} and
                    re.fullmatch("[0-9a-f]{64}",report["requestSHA256"]),"request diagnostic")
            from wait_contract import stamp
            require(stamp(report["expires"])>utc(),"request expired")
            display(scope["node"],numbered(report["requestSHA256"]),report["expires"])
            # The first line is consumed through an unbuffered pipe before communicate.
            stdout,rest=child.communicate(timeout=320)
            stdout=terminal_result(stdout,child.returncode)
            if child.returncode==1 and rest==(TIMEOUT_TEXT+"\n").encode() and stdout==b"":
                return 1,"",dict(request=report,stderr=TIMEOUT_TEXT)
            require(not rest and child.returncode==0 and stdout.count(b"\n")==1 and
                    stdout.endswith(b"\n"),"issue failed")
            return child.returncode,stdout,report
    return publish(base,scope,pem,pin,issue,history=history,confirm=confirm)


def run_node(gate, state, ask, execute):
    """A durable per-action marker prevents replay after process loss."""
    secure(state)
    name=("boot-"+gate.reference if gate.boot else "first-"+gate.scope["batch"])+"-"+gate.slot
    marker=state/name
    require(not os.path.lexists(marker),"already started")
    def consent(slot, prompt, sha, end):
        answer=ask(f"{slot} {prompt} {sha} {end.isoformat()} | GO {slot}")
        require(answer=="GO "+slot,"no owner confirmation")
        with marker.open("xb") as stream:
            stream.write((sha+"\n").encode())
            stream.flush()
            os.fsync(stream.fileno())
        from publication import sync_dir
        sync_dir(state)
        return answer
    def dispatch(action,body):
        rc=execute(action,packet(body))
        require(type(rc) is int and rc==0,"execution uncertain")
        return action
    return gate.once(consent,dispatch)
