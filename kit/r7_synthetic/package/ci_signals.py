"""Check terminal job control against real Docker on the disposable hosted runner."""
import json
import os
from pathlib import Path
import shlex
import subprocess as sp
import sys
import tempfile
import time

def cmd(*args):
    return sp.check_output(args,text=True).strip()

def until(test,seconds=25):
    end=time.monotonic()+seconds
    while time.monotonic()<end:
        if test():return
        time.sleep(.1)
    raise TimeoutError("signal fixture did not settle")

def suite():
    assert os.environ["GITHUB_ACTIONS"]=="true" and os.geteuid()==0
    pkg=Path(__file__).resolve().parent
    with tempfile.TemporaryDirectory() as temp:
        root=Path(temp)
        for version in ("old","new"):
            copy=root/version;copy.mkdir()
            for n in ("watch.py","backup.py"):
                data=(pkg/n).read_bytes() if version=="new" else sp.check_output(["git","-c","safe.directory="+str(pkg),"-C",str(pkg),"show","797198b5:"+n])
                (copy/n).write_bytes(data)
            for action in ("interrupt","suspend","hangup"):
                tag=version+"-"+action
                state=root/tag;state.mkdir()
                program="import signal,time,pathlib; signal.signal(signal.SIGTERM,lambda *a:(pathlib.Path('/tmp/draining').touch(),time.sleep(8),exit()));pathlib.Path('/tmp/listening').touch();time.sleep(180)"
                vol="example-signal-"+tag
                cid=cmd("docker","run","-d","--name",vol,"-v",vol+":/data","python:3.12-alpine","python","-c",program)
                until(lambda:sp.run(["docker","exec",cid,"test","-f","/tmp/listening"],capture_output=True).returncode==0)
                (copy/"site.json").write_text(json.dumps(dict(id=cid,old="example-unused",volume=vol,issuer="example.invalid")))
                worker=copy/"entry.py"
                worker.write_text("import sys,signal,pathlib,backup,watch,os\nroot=pathlib.Path(sys.argv[1]); action=sys.argv[2]\nif action=='stop':\n (root/'pgid').write_text(str(os.getpgrp()))\nwatch.control(backup,root,action)\n")
                session="sig-"+tag
                oldgen=cmd("docker","inspect","-f","{{.State.StartedAt}}",cid)
                cmd("tmux","new-session","-d","-s",session,"bash --norc -i")
                try:
                    cmd("tmux","send-keys","-t",session,shlex.join(["python3","-B",str(worker),str(state),"stop"]),"Enter")
                    until(lambda:sp.run(["docker","exec",cid,"test","-f","/tmp/draining"],capture_output=True).returncode==0)
                    if action=="hangup":cmd("tmux","kill-session","-t",session)
                    else:cmd("tmux","send-keys","-t",session,"C-c" if action=="interrupt" else "C-z")
                    time.sleep(.2)
                    def recovery():
                        p=sp.run(["python3","-B",str(worker),str(state),"start"],capture_output=True)
                        if p.returncode:return False
                        return True
                    until(recovery)
                    now=cmd("docker","inspect","-f","{{.State.Status}} {{.State.StartedAt}}",cid)
                    confirmed=now.startswith("running ") and now.split()[1]!=oldgen
                    print("SIGNAL",tag,"confirmed_new_running_generation="+str(confirmed),flush=True)
                    assert confirmed==(version=="new"),(tag,now)
                finally:
                    if (state/"pgid").exists():
                        import signal
                        pg=int((state/"pgid").read_text())
                        try:os.killpg(pg,signal.SIGCONT)
                        except ProcessLookupError:pass
                    sp.run(["tmux","kill-session","-t",session],capture_output=True)
                    sp.run(["docker","rm","-f",cid],check=True,capture_output=True)
                    sp.run(["docker","volume","rm",vol],check=True,capture_output=True)
if __name__=="__main__":suite()
