"""Disposable Docker writer and unavailable peer. No network login or production config."""
import json,os,sys,subprocess,tempfile
from unittest.mock import patch
from pathlib import Path
sys.path.insert(0,str(Path(__file__).parent/"cutover-backup"))
import cutover
if os.environ.get("GITHUB_ACTIONS")!="true":raise SystemExit(2)
def cmd(*a):return subprocess.check_output(a,text=True).strip()
with tempfile.TemporaryDirectory() as d:
    vol=cmd("docker","volume","create")
    cid=cmd("docker","run","-d","-v",vol+":/fixture","alpine:3.21","sh","-c","trap 'exit 0' TERM; while :; do sleep 1; done")
    try:
        __import__("time").sleep(2)
        cmd("docker","stop","-t","5",cid)
        cfg=dict(engine=cmd("docker","info","-f","{{.ID}}"),volume=vol,containers=[cid],machine="fixture")
        cfg["launcher_probe"]=["echo",json.dumps(dict(machine="fixture",transaction="trial",fenced=True))]
        cfg["writer_probe"]=["echo",json.dumps(dict(machine="fixture",writer="closed"))]
        f=Path(d)/"config";f.write_text(json.dumps(cfg))
        arc=dict(cfg,probe=[sys.executable,str(Path(cutover.__file__).with_name("engine.py")),str(f)])
        c=dict(source=cfg,archive=arc,transaction="trial")
        status=lambda:cutover.watch_status(c,{})
        assert status()=="closed"
        arc["probe"]=["false"];assert status()=="unknown"
        cmd("docker","start",cid);assert status()=="active"
        arc["probe"]=[sys.executable,str(Path(cutover.__file__).with_name("engine.py")),str(f)]
        with patch.object(cutover.engine,"inventory",side_effect=OSError()):
            assert status()=="active"
        cmd("docker","stop","-t","5",cid)
        arc["probe"]=["sh","-c","exit 255"]
        c["target_machine"]="target"
        c["target_probe"]=["echo",json.dumps(dict(machine="target",transaction="trial",closed=True,phase="unattempted",journalHash="0"*64))]
        assert cutover.host_check(dict(c,active=cid),cutover.CLOSED,prior_archive="prior")["archive"]=="prior"
        c["target_probe"]=["false"]
        try:cutover.host_check(dict(c,active=cid),cutover.CLOSED,prior_archive="prior")
        except subprocess.CalledProcessError:pass
        else:raise AssertionError("target unknown accepted")
        print("ACTUAL_DOCKER_SOURCE_START_DETECTED_DURING_PEER_LOSS")
    finally:
        cmd("docker","rm","-f",cid);cmd("docker","volume","rm",vol)
