import json,os,subprocess,time,sys,shutil
from pathlib import Path
from datetime import datetime,timezone
import psycopg
def run(*a):
    return subprocess.check_output(a,text=True,stderr=subprocess.DEVNULL,timeout=100).strip()
def setup(tmp,tenant,node,epoch,profile,image,addr,port,dsn):
    assert os.environ["RUNNER_ENVIRONMENT"]=="github-hosted"
    (tmp/"alarm.dsn").write_text(dsn)
    (tmp/"alarm.tenant").write_text(tenant)
    root="/opt/saintvision"
    run("sudo","mkdir","-p",root+"/current","/etc/saintvision")
    run("sudo","cp","-r","tools","tests","src","services",root+"/current/")
    run("sudo","chmod","-R","go-w,a+rX",root+"/current")
    run("sudo","chmod","755",root)
    run("sudo","ln","-s",sys.prefix,root+"/venv")
    for f in ("alarm.dsn","alarm.tenant"):
        run("sudo","install","-m600",tmp/f,"/etc/saintvision/"+f)
    for suffix in ("service","timer"):
        run("sudo","install","-m644","deploy/release/sv-alarm-check."+suffix,"/etc/systemd/system/")
    run("sudo","install","-d","-m755","/var/lib/sv-order-tools")
    run("sudo","cp","-r","tools","tests","/var/lib/sv-order-tools/")
    run("sudo","chmod","-R","go-w","/var/lib/sv-order-tools")
    root="/var/lib/sv-order-tools"
    subprocess.run(["sudo","env","SV_HOSTED_ORDER=1","PYTHONPATH="+root+"/tools",sys.executable,root+"/tests/order_node.py",tmp,tenant,node,epoch,profile,image,addr,str(port)],check=True)
def probe(certs,dsn,node,api):
    subprocess.run(["bash","tests/order_timers.sh"],check=True)
    names=["postgres","minio","worker","control-plane","observer","web"]
    def docker(*a): return run("docker",*a)
    def stamp():
        return docker("inspect","-f","{{.State.StartedAt}}",*[ "saintvision-"+n for n in names],"order-node").splitlines()
    def url(host,path):
        return run("curl","--noproxy","*","--max-time","2","-fsS","--cacert",certs/"ca.crt","--resolve",host+":443:127.0.0.1","https://"+host+path)
    assert docker("info","-f","{{.LiveRestoreEnabled}}")=="false"
    for case,delay,held in [("all",0,[]),("node-first",20,["control-plane","worker","observer"]),("db-late",125,["postgres"])]:
        old=stamp()
        if held: docker("stop",*["saintvision-"+n for n in held])
        start=time.monotonic()
        utc=datetime.now(timezone.utc)
        results={}
        def elapsed():return time.monotonic()-start
        def note(k):
            if k not in results:
                results[k]=round(elapsed(),3)
                print("ORDER",case,k,results[k],flush=True)
        run("sudo","systemctl","restart","docker.service")
        note("docker")
        if case=="db-late":
            run("sudo","systemctl","enable","--now","sv-alarm-check.timer","sv-upload-writer.timer","sv-upload-maintain.timer")
        released=not held
        while elapsed()<delay+155:
            if not released and elapsed()>=delay:
                docker("start",*["saintvision-"+n for n in held])
                released=True
                note("fixture-release")
            def check(k,fn):
                try:
                    if k not in results and fn():note(k)
                except Exception:pass
            check("node",lambda:docker("inspect","-f","{{.State.Running}}","order-node")=="true" and stamp()[-1]!=old[-1])
            check("storage",lambda:run("curl","-fsS","--max-time","1","http://127.0.0.1:9000/minio/health/live")=="")
            check("portal",lambda:"<html" in url("portal.sv.lan","/").lower())
            if case=="db-late":
                logs=run("sudo","journalctl","-u","sv-alarm-check.service","--since","@"+str(int(utc.timestamp())),"-o","cat","--no-pager")
                if '"status":"unknown"' in logs:note("alarm-unknown")
                if '"evaluatedAt"' in logs:note("alarm-evaluated")
                for task in ("writer","maintain"):
                    unit="sv-upload-"+task+".service"
                    rows=run("sudo","journalctl","-u",unit,"--since","@"+str(int(utc.timestamp())),"-o","cat","--no-pager")
                    if "Failed with result" in rows:note(task+"-failure")
                    if "Deactivated successfully" in rows:note(task+"-success")
            if released:
                def db():
                    with psycopg.connect(dsn,connect_timeout=2) as c:
                        note("db")
                        c.execute("select set_config('inv.tenant_id',%s,true)",(os.environ["FIXTURE_TENANT"],))
                        return c.execute("select count(*) from inv.nodes where status='online' and node_id=%s and heartbeat_at>%s",(node,utc)).fetchone()[0]==1
                check("heartbeat",db)
                check("cp443",lambda:bool(url("cp.sv.lan","/readyz")))
                check("worker-threads",lambda:int(docker("inspect","-f","{{.State.Pid}}","saintvision-worker"))>0 and int(run("sudo","ps","-o","nlwp=","-p",docker("inspect","-f","{{.State.Pid}}","saintvision-worker")))>=8)
                for n in ("control-plane","observer"):
                    check(n,lambda:docker("inspect","-f","{{.State.Health.Status}}","saintvision-"+n)=="healthy")
                if "heartbeat" in results:
                    check("api-fresh",lambda:any(r["nodeId"]==node and r["status"]!="lost" and datetime.fromisoformat(r["lastHeartbeatAt"].replace("Z","+00:00"))>utc for r in api("GET","nodes")["items"]))
                expected={"db","heartbeat","cp443","worker-threads","control-plane","observer","node","storage","portal","api-fresh"}
                if case=="db-late":expected.update(["alarm-unknown","alarm-evaluated","writer-success","maintain-failure","maintain-success"])
                if expected<=results.keys():break
            if elapsed()>delay+50 and not results.get("pending"):
                print("ORDER pending",case,sorted(expected-results.keys()),flush=True)
                note("pending")
            time.sleep(.6)
        print("ORDER result",case,sorted(expected-results.keys()),flush=True)
        assert all(a!=b for a,b in zip(old,stamp()))
        if case=="db-late":
            with psycopg.connect(dsn) as c:
                c.execute("select set_config('inv.tenant_id',%s,true)",(os.environ["FIXTURE_TENANT"],))
                assert c.execute("select count(*) from inv.user_upload_limits where maintenance_at>%s",(utc,)).fetchone()[0]==1
                note("maintenance-db-confirmed")
        assert not expected-results.keys()
        time.sleep(11)
