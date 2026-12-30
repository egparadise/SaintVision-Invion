"""Run only on a disposable GitHub-hosted Linux runner."""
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
    secret=r/"synthetic-key";pub=r/"public";secret.mkdir(mode=0o700);pub.mkdir(mode=0o700)
    g=["gpg","--homedir",str(secret),"--batch","--pinentry-mode","loopback","--passphrase",""]
    command(*g,"--quick-gen-key","fixture-user","rsa2048","cert","3d")
    def fprs():return [l.split(":")[9] for l in command(*g,"--with-colons","--list-keys").splitlines() if l.startswith("fpr:")]
    primary=fprs()[0];command(*g,"--quick-add-key",primary,"rsa2048","encrypt","3d")
    fpr=fprs()[-1];data=sp.check_output([*g,"--export",primary])
    sp.run(["gpg","--homedir",str(pub),"--batch","--import"],input=data,check=True)
    sp.run(["gpg","--homedir",str(pub),"--import-ownertrust"],input=(primary+":6:\n").encode(),check=True)
    t=dt.datetime.now(dt.timezone.utc)
    trace=r/"diagnostic";trace.mkdir()
    (trace/"sitecustomize.py").write_text("import sys\ndef trace(f,e,a):\n if e=='exception' and f.f_code.co_filename.endswith(('backup.py','watch.py')): print(f.f_code.co_name,f.f_lineno,a[0].__name__,file=sys.stderr)\n return trace\nsys.settrace(trace)\n")
    for case in ("normal","killed","fired"):
        out=r/case;out.mkdir(mode=0o700)
        conf=json.loads((pkg/"approval.json").read_text())
        conf.update(dict.fromkeys(conf,"fixture"))
        conf.update(window_start=(t-dt.timedelta(minutes=1)).isoformat(),window_end=(t+dt.timedelta(hours=1)).isoformat(),cipher_medium="medium-a",key_medium="medium-b",public_key_home=str(pub),primary_fpr=primary,enc_fpr=fpr,ca=str(tls/"cert.pem"),api_ready="http://127.0.0.1:18080/ready",api_container=cid,api_jwks_path=site["jwks"],backup_dir=str(out))
        cfg=r/(case+".json");cfg.write_text(json.dumps(conf))
        shim=r/("bin-"+case);shim.mkdir()
        (shim/"gpg").write_text("#!/bin/bash\n"+("if [[ \" $* \" == *' --encrypt '* ]]; then touch "+str(out/"copy-entered")+"; sleep 35; fi\n" if case!="normal" else "")+'exec /usr/bin/gpg "$@"\n')
        (shim/"gpg").chmod(0o700)
        entry=r/("entry-"+case);entry.write_text("#!/bin/bash\necho $$ > "+str(out/"pid")+"\nexec unshare --mount --propagation private python3 -B "+sh(pkg/"backup.py",cfg)+"\n");entry.chmod(0o700)
        cmd="export PYTHONPATH="+str(trace)+"; export PATH="+str(shim)+":$PATH; "+sh(entry)+" >"+str(out/"log")+" 2>&1; echo $? >"+str(out/"rc")
        launcher=r/("launch-"+case)
        launcher.write_text("#!/bin/bash\nset +e\n"+cmd+"\n")
        launcher.chmod(0o700)
        command("tmux","new-session","-d","-s","fixture-"+case,"exec /bin/bash "+sh(launcher))

        try:
            if case=="normal":
                wait(lambda:(out/"rc").exists());assert (out/"rc").read_text().strip()=="0"
            else:
                wait(lambda:(out/"copy-entered").exists() or (out/"rc").exists())
                assert (out/"copy-entered").exists()
                pid=int((out/"pid").read_text());assert "backup.py" in Path(f"/proc/{pid}/cmdline").read_bytes().decode()
                os.kill(pid,signal.SIGKILL if case=="killed" else signal.SIGSTOP)
                wait(lambda:list(out.glob("cold-job-*/fired")))
                wait(lambda:command("docker","inspect","-f","{{.State.Running}}",cid)=="true")
                if case=="killed":wait(lambda:list(out.glob("cold-job-*/watch-verified")))
                if case=="fired":os.kill(pid,signal.SIGCONT)
                wait(lambda:(out/"rc").exists())
                assert (out/"rc").read_text().strip()==("1" if case=="fired" else "137")
            archives=list(out.rglob("data.tar.gpg"));assert len(archives)==int(case=="normal")
            assert command("docker","inspect","-f","{{.State.Running}}",cid)=="true"
            print("PASS",case,"rc="+(out/"rc").read_text().strip(),"published="+str(len(archives)),flush=True)
        finally:
            print("fixture",case,"files",sorted(p.name for p in out.rglob("*")),flush=True)
            if (out/"log").exists():print((out/"log").read_text()[-700:],flush=True)
    # Real kernel namespace and tmpfs, no external interfaces or host mounts altered.
    child="import tempfile,pathlib,restore; p=pathlib.Path(tempfile.mkdtemp()); cm=restore.ram_space(p); d=cm.__enter__(); (d/'synthetic').write_bytes(bytes(1024)); cm.__exit__(None,None,None); assert not d.exists(); p.rmdir(); print('PASS isolated tmpfs unmounted')"
    command("unshare","--net","--mount","--propagation","private","python3","-B","-c",child,cwd=pkg)
    print("PASS isolated tmpfs unmounted",flush=True)
if __name__=="__main__":
    import runpy
    runpy.run_path(str(pkg/"ci_restore.py"),run_name="__main__")
    main()

