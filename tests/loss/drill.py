"""Run only on disposable hosted Ubuntu."""
import os, sys, signal, subprocess as sp, shutil, json, runpy
from pathlib import Path

if os.getenv("RUNNER_ENVIRONMENT")!="github-hosted" or os.geteuid()!=0 or not __debug__:
    sys.exit(2)
os.umask(0o077)
repo = Path("/opt/saintvision/repo")
here = repo/"tests/loss"
sys.path[:0]=list(map(str,[here,repo/"tools",repo/"deploy/lan",repo/"src",repo/"services/control-plane/src"]))
etc=Path("/etc/saintvision")
python=[sys.executable,"-IB"]
def call(cmd, data=None, rc=0):
    p=sp.run(cmd,input=data,stdout=sp.PIPE,timeout=90)
    assert p.returncode==rc,(cmd[2:4],p.returncode)
    return p.stdout

def cut(src, needle):
    n,=[i for i,l in enumerate(src.read_text().splitlines(),1) if l.strip().startswith(needle)]
    print("CUT",src.name,n,needle,flush=True)
    def trace(f,event,a):
        if event=="line" and f.f_code.co_filename==str(src) and f.f_lineno==n:
            os.kill(os.getpid(),signal.SIGKILL)
        return trace
    sys.settrace(trace)

def keys():
    etc.mkdir(exist_ok=True)
    server=etc/"founding-server"
    source=repo/"tools/founding_prepare.py"
    cp=etc/"cp"
    shutil.copyfile("/usr/bin/true",cp)
    args=["server","--ip",sp.check_output(["hostname","-I"]).decode().split()[0],"--executable",cp,"--out",server]
    call([*python,__file__,"trace",source,'append(state / "signer.pub"',*args],rc=-9)
    old=(server/"control-key.pem").read_bytes()
    assert not list((server/"public").iterdir())
    cmd=[*python,here/"archive-unused.py",repo,"server",server,"S3-UNUSED-NO-PLAN-NO-PUBLICATION"]
    call(cmd[:-1]+["USED"],rc=1)
    call(cmd[:-3]+["root",*cmd[-2:]],rc=1)
    (etc/"plan.json").touch()
    call(cmd,rc=1)
    (etc/"plan.json").unlink()
    out=call(cmd)
    assert out.startswith(b"UNUSED_ARCHIVED server ")
    kept,=etc.glob("founding-server.unused-*")
    assert (kept/"control-key.pem").read_bytes()==old and not server.exists()
    call([*python,__file__,"plain",source,*args])
    assert (server/"control-key.pem").read_bytes()!=old and (server/"public/CP.csr").is_file()
    call(cmd,rc=1)
    print("S3_UNUSED_ARCHIVE_NEW_PAIR_OK",flush=True)

    layout=etc/"layout"
    layout.write_text(json.dumps(["--client-ca","/config/client-ca.pem","--tls-cert","/config/node-cert.pem",
                                  "--tls-key","/config/node-key.pem","--peer-policy","/state/peer-policy.json"]))
    node=etc/"founding-node"
    args=["node","--slot","node1","--port","4444","--layout",layout,*args[1:-1],node]
    call([*python,__file__,"trace",source,"csr = x509.CertificateSigningRequestBuilder",*args],rc=-9)
    old=(node/"node-key.pem").read_bytes()
    cmd=[*cmd[:-3],"node1",node,cmd[-1]]
    call(cmd[:-3]+["node2",node,cmd[-1]],rc=1)
    assert call(cmd).startswith(b"UNUSED_ARCHIVED node1 ")
    kept,=etc.glob("founding-node.unused-*")
    assert (kept/"node-key.pem").read_bytes()==old
    call([*python,__file__,"plain",source,*args])
    assert (node/"node-key.pem").read_bytes()!=old and (node/"public/node1.csr").is_file()
    call(cmd,rc=1)
    print("S3_NODE_NEW_PAIR_OK",flush=True)

def seals():
    from fixture import r,CHAIN,TENANT,EPOCH,ID,OWNER,ser,b64encode
    scope=dict(tenant=TENANT,epoch=EPOCH,nodes=ID)
    body=dict(scope=scope,ca=r.digest(CHAIN))
    sig=r.sign(b"saintvision/renewal-scope/v1\0",body,OWNER)
    data=r.canonical(dict(scope=scope,ca=b64encode(CHAIN).decode(),signature=sig))
    home=etc/"sv-approval"
    policy=Path("/etc/sudoers.d/sv-relay")
    renewal=Path("/usr/local/share/sv-access/sudoers-sv-relay-renewal")
    renewal.parent.mkdir(parents=True)
    shutil.copyfile(here/renewal.name,renewal)
    renewal.chmod(0o440)
    assert not policy.exists()
    command=[*python,here/"sv-round","seal"]
    def status(slot,expected):
        cmd=[*python,here/"seal-status.py",slot,body["ca"],r.digest(r.canonical(body)),sig]
        try:
            assert call(cmd).decode().strip()=="SEAL_STATUS "+slot+" "+expected
        except AssertionError:
            import runpy
            print("STATUS_DIAG",slot,expected,oct(policy.stat().st_mode & 0o777),flush=True)
            runpy.run_path(str(cmd[2]))["main"](*cmd[3:])
            raise
        if expected=="SEALED":
            call(cmd[:-2]+["0"*64,sig],rc=1)
    def switch(slot,save):
        for path in (home,policy,policy.with_name(".sv-relay.new")):
            store=Path("/root")/(slot+"-"+path.name)
            x,y=(path,store) if save else (store,path)
            if x.exists(): x.rename(y)
    for i in range(1,5):
        slot="node"+str(i)
        (home/"issuance").mkdir(parents=True)
        (home/"slot").write_text(slot)
        (home/"issuance/bootstrap.pub").write_bytes(OWNER.public_key().public_bytes(ser.Encoding.PEM,ser.PublicFormat.SubjectPublicKeyInfo))
        (home/"issuance/bootstrap.spki-sha256").write_text(r.pin(OWNER.public_key()))
        worker=Path("/srv/saintvision-node")/slot/"worker"
        worker.mkdir(parents=True)
        (worker/"fixed-host.json").write_bytes(r.canonical(dict(node=ID[slot],tenant=TENANT,epoch=EPOCH)))
        shutil.copyfile(here/("sudoers-sv-relay-control" if i==3 else "sudoers-sv-relay"),policy)
        policy.chmod(0o440)
        call([*command[:-1],"facts"])
        if i==1:
            call(command,data)
        if i in (2,3):
            needle='put(HOME / "scope.json"' if i==2 else 'os.replace(fresh, SUDOERS)'
            call([*python,__file__,"trace",here/"sv-round",needle,"seal"],data,-9)
        status(slot,["SEALED","CA_ONLY","SIGNED","OPEN"][i-1])
        print("BEFORE",slot,["SEALED","CA_ONLY","SIGNED","OPEN"][i-1],flush=True)
        switch(slot,True)
    for i in range(1,5):
        slot="node"+str(i)
        switch(slot,False)
        def evidence():
            return [(p,p.stat().st_ino,p.stat().st_mtime_ns,r.digest(p.read_bytes())) for p in (policy,home/"ca.pem",home/"scope.json") if p.exists()]
        before=evidence()
        call(command,data.replace(sig.encode(),b"invalid"),64)
        assert before==evidence()
        assert json.loads(call(command,data))==dict(slot=slot,state="renewal-only")
        if i==1: assert evidence()==before
        status(slot,"SEALED")
        after=evidence()
        call(command,data)
        assert after==evidence()
        print("REPLAY_NO_REWRITE",slot,flush=True)
        switch(slot,True)

def storage():
    import release_receipt as rr
    cid=rr.snapshot("S4")["minio"][0]
    rr.healthy(cid)
    for i in range(2):
        path=Path("/root")/("receipt"+str(i))
        path.mkdir(mode=0o700)
        call([*python,__file__,"freeze",path],rc=-9)
        assert rr.inspect(cid)["State"]["Paused"] and not (path/"receipt.json").exists()
        cmd=[*python,here/"release_receipt.py","recover",path]
        if not i:
            assert b"MINIO_RESPONDING" in call(cmd)
            assert rr.snapshot("S4")==json.loads((path/"freeze.json").read_bytes())
            print("PAUSED_KILL_PARENT_RECOVERY_OK",flush=True)
        else:
            frozen=(path/"freeze.json").read_bytes()
            rr.docker("kill","--signal=KILL",cid)
            rr.docker("start",cid)
            rr.healthy(cid)
            assert rr.inspect(cid)["State"]["StartedAt"]!=json.loads((path/"freeze.json").read_bytes())["minio"][1]
            stopped=sp.run(cmd,capture_output=True,timeout=45)
            assert stopped.returncode==1 and stopped.stderr.strip()==b"identity changed"
            assert frozen==(path/"freeze.json").read_bytes()
            assert not (path/"receipt.json").exists()
            print("STORAGE_KILL_RESTART_OLD_RECORD_REJECTED",flush=True)

mode=sys.argv[1]
if mode in ("trace","plain"):
    src=Path(sys.argv[2])
    if mode=="trace":
        cut(src,sys.argv[3])
    sys.argv=[str(src)]+sys.argv[4 if mode=="trace" else 3:]
    runpy.run_path(str(src),run_name="__main__")
elif mode=="freeze":
    import release_receipt as rr
    cut(here/"release_receipt.py",'run("tar","--numeric-owner","-C",base')
    rr.freeze(Path(sys.argv[2]),rr.snapshot("S4"),"S4")
else:
    dict(keys=keys,seals=seals,storage=storage)[mode]()
