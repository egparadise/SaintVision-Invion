"""Run only on a disposable GitHub-hosted Linux runner."""
import threading,urllib.request
import datetime as dt,json,os,shlex,signal,subprocess as sp,tempfile,time
from pathlib import Path
assert os.environ.get("GITHUB_ACTIONS")=="true" and os.geteuid()==0
pkg=Path(__file__).resolve().parent
r=Path(tempfile.mkdtemp(prefix="fixture-"));tls=r/"tls";tls.mkdir()
def command(*a,**kw):return sp.check_output(a,text=True,**kw).strip()
def wait(fn,seconds=100):
    end=time.monotonic()+seconds
    while time.monotonic()<end:
        v=fn()
        if v:return v
        time.sleep(.25)
    raise TimeoutError("fixture deadline")
def sh(*a):return shlex.join(map(str,a))
def main():
    img="python:3.12-alpine"
    command("docker","pull",img)
    command("openssl","req","-x509","-newkey","rsa:2048","-nodes","-days","3","-subj","/CN=issuer.example.invalid","-addext","subjectAltName=DNS:issuer.example.invalid","-keyout",str(tls/"key.pem"),"-out",str(tls/"cert.pem"),stderr=sp.DEVNULL)
    vol="example-test-data"
    command("docker","volume","create",vol)
    for name in ("example-old","example-current"):
        args=["docker","run","-d","--init","--name",name,"--restart","unless-stopped","-v",vol+":/fixture-data","-v",str(tls)+":/fixture-tls:ro","-v",str(pkg/"ci_fixture.py")+":/app.py:ro"]
        if name=="example-current":args+=["-p","127.0.0.1:18443:8443","-p","127.0.0.1:19443:8443","-p","127.0.0.1:18080:8080"]
        cid=command(*args,img,"python","/app.py")
        if name=="example-old":command("docker","stop",cid)
    command("docker","exec",cid,"sh","-c","mkdir -p /fixture-data/h2; echo example >/fixture-data/h2/keycloakdb.mv.db; echo '{}' >/fixture-jwks.json")
    site=dict(id=cid,old="example-old",volume=vol,issuer="https://issuer.example.invalid/realms/demo",container="example-current",tls_mount="/fixture-tls",cert_file="cert.pem",key_file="key.pem",jwks="/fixture-jwks.json",endpoints=[["127.0.0.1",18443],["127.0.0.1",19443]],portal="http://127.0.0.1:18080/config",seconds=22,realm="demo",lock=str(r/"fixture.lock"),prefix="example-cold-",database_file="h2/keycloakdb.mv.db")
    (pkg/"site.json").write_text(json.dumps(site))
    baseline=r/"earlier";baseline.mkdir()
    for filename in ("backup.py","watch.py","restore.py"):
        (baseline/filename).write_bytes(sp.check_output(["git","-c","safe.directory="+str(pkg),"-C",str(pkg),"show","809bd069:"+filename]))
    (baseline/"site.json").write_text(json.dumps(site))
    for revision,directory in (("old",baseline),("new",pkg)):
        sp.run(["python3","-B",str(pkg/"compare_revisions.py"),str(directory),revision],check=True)
    secret=r/"synthetic-key";pub=r/"public";secret.mkdir(mode=0o700);pub.mkdir(mode=0o700)
    g=["gpg","--homedir",str(secret),"--batch","--pinentry-mode","loopback","--passphrase",""]
    command(*g,"--quick-gen-key","fixture-user","rsa2048","cert","3d")
    def fprs():return [l.split(":")[9] for l in command(*g,"--with-colons","--list-keys").splitlines() if l.startswith("fpr:")]
    primary=fprs()[0];command(*g,"--quick-add-key",primary,"rsa2048","encrypt","3d")
    fpr=fprs()[-1];data=sp.check_output([*g,"--export",primary])
    sp.run(["gpg","--homedir",str(pub),"--batch","--import"],input=data,check=True)
    import backup
    probe_config=dict(public_key_home=str(pub),enc_fpr=fpr,primary_fpr=primary)
    try:backup.check_public_recipient(probe_config)
    except ValueError:print("PASS actual untrusted recipient refused before stop",flush=True)
    else:raise AssertionError("untrusted recipient unexpectedly accepted")
    sp.run(["gpg","--homedir",str(pub),"--import-ownertrust"],input=(primary+":6:\n").encode(),check=True)
    t=dt.datetime.now(dt.timezone.utc)
    trace=r/"diagnostic";trace.mkdir()
    (trace/"sitecustomize.py").write_text("import sys\ndef trace(f,e,a):\n if e=='exception' and f.f_code.co_filename.endswith(('backup.py','watch.py')): print(f.f_code.co_name,f.f_lineno,a[0].__name__,file=sys.stderr)\n return trace\nsys.settrace(trace)\n")
    for case in [f"normal-{i:02d}" for i in range(1,21)]+["retry","full","external","killed","fired"]:
        normal=case.startswith("normal")

        out=r/case;out.mkdir(mode=0o700)
        conf=json.loads((pkg/"approval.json").read_text())
        conf.update(dict.fromkeys(conf,"fixture"))
        conf.update(window_start=(t-dt.timedelta(minutes=1)).isoformat(),window_end=(t+dt.timedelta(hours=1)).isoformat(),cipher_medium="medium-a",key_medium="medium-b",public_key_home=str(pub),primary_fpr=primary,enc_fpr=fpr,ca=str(tls/"cert.pem"),api_ready="http://127.0.0.1:18080/ready",api_container=cid,api_jwks_path=site["jwks"],backup_dir=str(out))
        cfg=r/(case+".json");cfg.write_text(json.dumps(conf))
        shim=r/("bin-"+case);shim.mkdir()
        if case=="full":
            command("mount","-t","tmpfs","-o","size=72m","tmpfs",str(out))
            out.chmod(0o700)
        # The first encryption is the dummy preflight. Inject only into the real archive writer.
        delay="if [[ \" $* \" == *data.gpg.partial* ]]; then touch "+str(r/(case+"-entered"))+"; sleep "+("35" if case in ("killed","fired") else "2")+"; fi\n"
        (shim/"gpg").write_text("#!/bin/bash\n"+(delay if case in ("killed","fired","external","full") else "")+'exec /usr/bin/gpg "$@"\n')
        (shim/"gpg").chmod(0o700)
        # Query real Docker, alternating only the ordering of its mount objects.
        docker=shim/"docker"
        docker.write_text("#!/usr/bin/python3\nimport sys,subprocess,json,pathlib,os\na=sys.argv[1:]\nflag=pathlib.Path("+repr(str(r/(case+"-flag")))+")\n"
            +("if a[0]=='start' and not flag.with_suffix('.failed').exists():\n import socket\n with socket.socket() as holder:\n  holder.setsockopt(socket.SOL_SOCKET,socket.SO_REUSEADDR,1);holder.bind(('127.0.0.1',18443));holder.listen();first=subprocess.run(['/usr/bin/docker',*a],capture_output=True);assert first.returncode!=0;flag.with_suffix('.failed').touch();sys.exit(first.returncode)\n" if case=="retry" else "")
            +"if '{{json .Mounts}}' in a:\n v=sorted(json.loads(subprocess.check_output(['/usr/bin/docker',*a])),key=lambda m:m['Destination']);i=int(flag.read_text()) if flag.exists() else 0;flag.write_text(str(i+1));print(json.dumps(v if i%2 else v[::-1]));sys.exit(0)\nos.execv('/usr/bin/docker',['docker',*a])\n")
        docker.chmod(0o700)
        entry=r/("entry-"+case);entry.write_text("#!/bin/bash\necho $$ > "+str(out/"pid")+"\nexec unshare --mount --propagation private python3 -B "+sh(pkg/"backup.py",cfg)+"\n");entry.chmod(0o700)
        cmd="export PYTHONPATH="+str(trace)+"; export PATH="+str(shim)+":$PATH; "+sh(entry)+" >"+str(r/(case+"-log"))+" 2>&1; echo $? >"+str(r/(case+"-rc"))
        launcher=r/("launch-"+case)
        launcher.write_text("#!/bin/bash\nset +e\n"+cmd+"\n")
        launcher.chmod(0o700)
        running=threading.Event()
        unavailable=[];samples=[]
        def sample():
            while not running.is_set():
                at=time.monotonic()
                try:
                    with urllib.request.urlopen("http://127.0.0.1:18080/ready",timeout=.35) as resp:ok=resp.status==200
                except OSError:ok=False
                samples.append((at,time.monotonic(),ok));running.wait(.05)
        worker=threading.Thread(target=sample);worker.start()
        wait(lambda:samples and samples[-1][2])
        command("tmux","new-session","-d","-s","fixture-"+case,"exec /bin/bash "+sh(launcher))
        try:
            if case in ("killed","fired","external","full"):
                wait(lambda:(r/(case+"-entered")).exists() or (out/"rc").exists())
                assert (r/(case+"-entered")).exists()
                if case=="external":command("docker","start",cid)
                elif case=="full":
                    fill=sp.run(["dd","if=/dev/zero","of="+str(out/"filler"),"bs=1M","count=80"],capture_output=True)
                    assert fill.returncode!=0 and os.statvfs(out).f_bavail==0
                else:
                    pid=int((out/"pid").read_text());assert "backup.py" in Path(f"/proc/{pid}/cmdline").read_bytes().decode()
                    state=Path("/run")/("offline-state-"+next(out.glob("cold-job-*")).name)
                    os.kill(pid,signal.SIGKILL if case=="killed" else signal.SIGSTOP)
                    wait(lambda:(state/"fired").exists())
                    wait(lambda:(state/"watch-verified").exists())
                    if case=="fired":os.kill(pid,signal.SIGCONT)
            wait(lambda:(r/(case+"-rc")).exists() and (r/(case+"-rc")).stat().st_size)
            expected=0 if normal or case=="retry" else (137 if case=="killed" else 1)
            rc=int((r/(case+"-rc")).read_text())
            print("compare",case,"expected_rc="+str(expected),"actual_rc="+str(rc),flush=True)
            assert rc==expected,(case,expected,rc)
            if case=="retry":assert (r/(case+"-flag")).with_suffix(".failed").exists()
            archives=list(out.rglob("data.tar.gpg"));assert len(archives)==int(expected==0)
            assert command("docker","inspect","-f","{{.State.Running}}",cid)=="true"
            wait(lambda:samples[-1][2]);running.set();worker.join()
            last_good=None;gap=False
            for begin,end,ok in samples:
                if ok:
                    if gap and last_good is not None:unavailable.append(end-last_good)
                    last_good=begin;gap=False
                else:gap=True
            assert unavailable
            print("PASS",case,"rc="+str(rc),"published="+str(len(archives)),"outage_upper_seconds="+format(max(unavailable),".3f"),flush=True)
        finally:
            running.set();worker.join()
            print("fixture",case,"files",sorted(p.name for p in out.rglob("*")),flush=True)
            if (r/(case+"-log")).exists():
                log=(r/(case+"-log")).read_text()
                print("\\n".join(line for line in log.splitlines() if line.startswith("cold_copy")),flush=True)
                print(log[-700:],flush=True)
    # Real kernel namespace and tmpfs, no external interfaces or host mounts altered.
    child="import tempfile,pathlib,restore; p=pathlib.Path(tempfile.mkdtemp()); cm=restore.ram_space(p); d=cm.__enter__(); (d/'synthetic').write_bytes(bytes(1024)); cm.__exit__(None,None,None); assert not d.exists(); p.rmdir(); print('PASS isolated tmpfs unmounted')"
    command("unshare","--net","--mount","--propagation","private","python3","-B","-c",child,cwd=pkg)
    print("PASS isolated tmpfs unmounted",flush=True)
if __name__=="__main__":
    import runpy
    runpy.run_path(str(pkg/"ci_restore.py"),run_name="__main__")
    main()

