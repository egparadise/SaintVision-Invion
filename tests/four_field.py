from pathlib import Path
import os, sys, subprocess as sp, time, json
from pg_founding_handover import BLOCKS, sha, clean
from node_transition_approval import TRUST
import renewal_relay as relay

def field(cycle, step, value):
    import re, shlex
    source=(BLOCKS/("NB-"+step+".bash")).read_text()
    name="RECEIPT" if step=="140" else "COMMITS"
    block,n=re.subn(name+"='<[^']+>'",name+"="+shlex.quote(str(value)),source)
    if step=="144":
        from four_live import REMOVED
        proofs=Path("/etc/saintvision/renewal-relay")/sha(cycle.bundle/"batch.json")/"finalize"
        assert not (proofs/REMOVED).exists()
        assert len(value)==4 and set(value)==set(proofs.glob("node*/issue/accepted.json"))
        block,n=re.subn(r"PROOFS='<[^']+>'","PROOFS="+shlex.quote(str(proofs)),source)
        assert n==1
    else:
        assert n==1
    body=(BLOCKS/"NB-T0.bash").read_text()+block
    env=dict(clean(),PYTHON_BIN=sys.executable,NORMAL=str(cycle.pilot.parents[1]),
             BUNDLE=str(cycle.bundle),STATE=str(cycle.state))
    answer=sp.run(["bash","-c",body],env=env,capture_output=True,timeout=120)
    if answer.returncode:raise RuntimeError("NB-"+step+" failed",answer.returncode)
    if step=="144":
        assert re.findall(r"묶음에 없던 자리로 봅니다: (node[1-5])",answer.stdout.decode())==[REMOVED]
        assert all((sha(f)+"  "+str(f)).encode() in answer.stdout for f in value)
        print("RESTART_PROOFS_MATCHED",len(value),"excluded",REMOVED,flush=True)
        assert b"RECOVERY ON HOLD" in answer.stderr and b"Traceback" not in answer.stderr
        assert json.loads((cycle.state/"leaf-rotation-batch.json").read_bytes())["phase"]=="finalized"
    print("FIELD_BLOCK_OK",step,flush=True)

def run_slot(linux,batch,action,slot,renewal,slots,env,plans):
    assert os.getenv("RUNNER_ENVIRONMENT")=="github-hosted" and os.getenv("GITHUB_ACTIONS")=="true"
    command=[sys.executable,"-B","/opt/saintvision/repo/fieldtrial/renewal_step.py",action,batch]
    def child(target):
        return sp.Popen([*command,target],env=env,stdin=sp.DEVNULL,stdout=sp.PIPE,stderr=sp.DEVNULL)
    def complete(p):
        try:return p.communicate(timeout=280)[0]
        finally:
            if p.poll() is None:p.kill();p.wait()
    path=plans/batch/action/slot/"issue/accepted.json"
    if slot==slots[0]:
        import selectors
        with child(slot) as proc:
            with selectors.DefaultSelector() as watcher:
                watcher.register(proc.stdout,selectors.EVENT_READ)
                transcript=b""
                end=time.monotonic()+210
                while b"published;" not in transcript:
                    assert watcher.select(timeout=max(0,end-time.monotonic())), "no publication"
                    line=os.read(proc.stdout.fileno(),4096)
                    if not line:raise RuntimeError("before publication",slot,action,renewal.status()["phase"])
                    transcript+=line
            assert path.is_file()
            identity=sha(path),path.stat().st_mtime_ns
            if action=="install":
                cid=linux.live[slot][0]
                sp.run(["docker","pause",cid],check=True,capture_output=True)
                try:
                    complete(proc)
                    assert proc.returncode and renewal.status()["phase"]=="restarting"
                    print("NO_FRESH_HEARTBEAT_BLOCKED",flush=True)
                finally:sp.run(["docker","unpause",cid],check=True,capture_output=True)
            else:
                proc.kill()
                proc.wait(timeout=8)
                assert renewal.status()["phase"]=="restarting"
                print("FINALIZE_INTERRUPTED",flush=True)
            late=child(slots[1])
            complete(late)
            assert late.returncode and not (plans/batch/action/slots[1]/"issue/accepted.json").exists()
            print("NEXT_SLOT_REFUSED",action,flush=True)
    proc=child(slot)
    output=complete(proc)
    if proc.returncode or (slot+" verified").encode() not in output:
        raise RuntimeError("relay refused",action,slot,b"published" in output,renewal.status()["phase"])
    assert renewal.status()["phase"]=="verified"
    if slot==slots[0]:
        assert identity==(sha(path),path.stat().st_mtime_ns)
        print("RESUMED_SAME_RECEIPT",action,flush=True)

def rejected_write(linux,batch,action,slot,plans):
    cfg=json.loads((TRUST/"relay.json").read_bytes())
    node=linux.ids[slot]
    entry=relay.ssh(cfg["hosts"][slot])
    reply=sp.run([*entry,"worker",slot,batch,action,node],input=b"",timeout=40,capture_output=True)
    assert reply.returncode==64 and not reply.stdout
    assert not (plans/batch/action/slot/"issue").exists()
    assert sp.check_output(["docker","inspect","-f","{{.State.Running}}",linux.live[slot][0]]).strip()==b"false"
    print("DEPARTED_WRITE_REFUSED",action,slot,flush=True)
