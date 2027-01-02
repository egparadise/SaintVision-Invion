"""Synthetic local fixtures on a fresh hosted VM only."""
from pathlib import Path
import os, sys, json, re, subprocess as sp, hashlib, secrets, time, uuid, datetime as dt, tempfile, traceback
assert os.getuid()==0 and os.environ["RUNNER_ENVIRONMENT"]=="github-hosted"
os.umask(0o077)
here=Path(__file__).resolve().parent
B=json.loads((here/"blocks.json").read_text())
sha=lambda b:hashlib.sha256(b).hexdigest()
def run(*a,**kw):
    return sp.run(a,check=True,capture_output=True,timeout=150,**kw).stdout.decode().strip()
def put(path,obj):
    path.write_bytes(json.dumps(obj,sort_keys=True,separators=(",",":")).encode())
    return sha(path.read_bytes())
def block(n,fields,marker="",bad=False,idx=0,user=None):
    text=B[n][idx]
    for k,v in fields.items():
        text,num=re.subn(r"\b"+k+"='[^']*'",lambda _:k+"='"+str(v)+"'",text,count=1)
        assert num==1,k
    cmd=["bash","-c",B["T0"][0]+"\n"+text]
    if user:cmd=["sudo","-Hu",user,*cmd]
    p=sp.run(cmd,capture_output=True,timeout=120)
    if bool(p.returncode)!=bad or marker not in p.stdout.decode():
        print("MISMATCH",n,idx,bad,p.returncode,flush=True)
        for line in p.stderr.decode().splitlines():
            if "Error" in line: print(re.sub("[^A-Za-z]","",line.split(":")[0])[:30])
        raise ValueError(n)
    print("REJECT" if bad else "PART",n,idx,flush=True)
    return p.stdout.decode()
def ok(n):
    print("COMPLETE",n,*(sha(x.encode()) for x in B[n]),flush=True)

def exchange():
    home=Path("/home/runner")
    source=home/"fixture"
    source.mkdir()
    remote=home/"pc4-check.12345678"
    for sub in ("copy","verified"):(remote/sub).mkdir(parents=True)
    for name in ("verify.tar","pc4_restore.py","pc4_founding_restore.py","manifest.json","snapshot.dump"):
        (source/name).write_bytes(secrets.token_bytes(40))
    for name in ("pc4-restore.json","verified/result.json","verified/witness.json"):
        (remote/name).write_bytes(secrets.token_bytes(50))
    run("chown","-R","runner:runner",source,remote)
    opt=dict(P4="localhost",WORK=remote)
    block("191",dict(opt,OUT=source,MODE="invalid"),bad=True,user="runner")
    assert not list((remote/"copy").iterdir())
    for mode in ("163b","178"):
        block("191",dict(opt,OUT=source,MODE=mode),user="runner")
        for item in source.iterdir():
            target=remote/("copy" if item.name in ("manifest.json","snapshot.dump") else "")/item.name
            assert target.read_bytes()==item.read_bytes()
    for step in ("S1","S3","S8"):
        before=set(home.glob("pc4-return.*"))
        block("191",dict(opt,STAGE=step),idx=1,user="runner")
        dest,=set(home.glob("pc4-return.*"))-before
        for name in (["verified/result.json","verified/witness.json"] if step=="S3" else ["pc4-restore.json"]):
            saved=dest/Path(name).name
            assert saved.read_bytes()==(remote/name).read_bytes() and saved.stat().st_mode&0o777==0o600
    block("191",dict(opt,STAGE="other"),idx=1,bad=True,user="runner")
    run("pg_ctlcluster","16","main","start")
    run("sudo","-u","postgres","createdb","saintvision")
    pwd=secrets.token_hex(20)
    run("sudo","-u","postgres","psql","-v","ON_ERROR_STOP=1","saintvision",input=("""
        CREATE ROLE trialreader LOGIN PASSWORD '"""+pwd+"""';
        CREATE SCHEMA inv; CREATE SCHEMA sv_transition;
        CREATE TABLE inv.control_epoch(epoch text,singleton bool);
        CREATE TABLE inv.node_channels(node_id text,certificate_sha256 text, tenant_id text,recovery_epoch text,enabled bool,certificate_not_after text);
        CREATE TABLE sv_transition.operations(operation text,scope text,phase text,digest text);
        CREATE TABLE sv_transition.fleet_foundings(operation text,scope text,approval text);
        CREATE TABLE sv_transition.transition_closures(operation text,archive text);
        GRANT USAGE ON SCHEMA inv,sv_transition TO trialreader;
        GRANT SELECT ON ALL TABLES IN SCHEMA inv,sv_transition TO trialreader;
    """).encode())
    with Path("/root/.pg_service.conf").open("x") as f:f.write("[trial]\nhost=127.0.0.1\nuser=trialreader\ndbname=saintvision\n")
    with Path("/root/.pgpass").open("x") as f:f.write("127.0.0.1:5432:saintvision:trialreader:"+pwd+"\n")
    args=dict(SLOT="node3",WHEN="S12",SERVICE="trial",ROLE="wrong")
    block("191",args,bad=True,idx=2)
    for stage in ("S0","S12"):
        for slot in range(1,5):
            block("191",dict(args,SLOT="node"+str(slot),WHEN=stage,ROLE="trialreader"),"BACKUP_HOST_OK",idx=2)
    ok("191")

def setup():
    trust=Path("/etc/saintvision/node-transition-approval")
    trust.mkdir(parents=True)
    endpoint=Path("/opt/saintvision/founding-backup-endpoint")
    endpoint.write_text('#!/bin/sh\nexec /opt/saintvision/venv/bin/python -B /opt/saintvision/repo/tools/node_founding_backup.py "$@"\n')
    endpoint.chmod(0o700)
    who=Path("/root/trial-keys")
    who.mkdir()
    key=who/"age"
    run("age-keygen","-o",key)
    addr=run("age-keygen","-y",key)
    auth=who/"approval"
    stamps=lambda hrs:(dt.datetime.now(dt.timezone.utc)+dt.timedelta(hours=hrs)).strftime("%Y-%m-%dT%H:%M:%SZ")
    members={"node"+str(i):dict(id="nod_"+str(i)*26) for i in range(1,6)}
    meta=dict(tenant=str(uuid.uuid4()),epoch=str(uuid.uuid4()))
    pin=put(auth,dict(meta,members=members,renewal=dict(controlExpiry=stamps(3),nodeExpiries={k:stamps(2) for k in members})))
    out=trust/"founding-backup.json"
    for slot in list(members)[:4]:
        work=Path("/srv/saintvision-node")/slot/"worker"
        work.mkdir(parents=True)
        put(work/"fixed-host.json",dict(meta,node=members[slot]["id"]))
        args=dict(SLOT=slot,APPROVAL=auth,PIN=pin,RECIPIENT=addr,SERVICE="trial" if slot=="node3" else "none",
                  IDENTITY=key if slot=="node4" else "none",FOLDER=who/"store" if slot=="node4" else "none",
                  END=stamps(1) if slot=="node4" else "none")
        block("192",dict(args,PIN="0"*64),bad=True)
        assert not out.exists()
        block("192",args,"BACKUP_CONFIG_READY")
        saved=out.read_bytes()
        assert json.loads(saved)["slot"]==slot and out.stat().st_mode&0o777==0o600
        block("192",args,bad=True)
        assert saved==out.read_bytes()
        out.rename(who/slot)
    ok("192")

def pair():
    folder=Path("/root/c19-inputs/pair")
    folder.mkdir(mode=0o700)
    image=lambda:"sha256:"+secrets.token_hex(32)
    cfg=folder/"config"
    data=dict(path=str(cfg),sha256=put(cfg,{}))
    def entry(rev,roles):
        return dict(revision=rev,images={k:image() for k in roles},configFiles={"compose":data})
    roles=["control-plane","worker"]
    card=dict(project="trial",epoch=str(uuid.uuid4()),postgres=image(),minio=image(),
              repoDigest="test.local/minio@"+image(),legacy=entry(secrets.token_hex(20),roles),
              candidate=entry(os.environ["APPROVED_SHA"],roles+["observer"]))
    pin=put(folder/"card.json",card)
    run("git","-C","/opt/saintvision/repo","rev-parse","HEAD")
    # Check the installed repository and card before testing the pasted entry point.
    check="""import runpy,sys
from pathlib import Path
m=runpy.run_path('/root/c19-inputs/site_inputs.py')
fe=m["fe"]
fe.secure(fe.ROOT)
fe.candidate(sys.argv[1])
raw=fe.load(Path("/root/c19-inputs/pair/card.json"),True)
assert m['sha'](raw)==m['fixed'](sys.argv[2])
assert fe.parse(raw)['candidate']['revision']==sys.argv[1]
list(m['manifest'](fe.parse(raw)))"""
    sp.run([sys.executable,"-IBc",check,os.environ["APPROVED_SHA"],pin],check=True)
    block("196",dict(CARD_SHA="0"*64),bad=True)
    assert not (folder/"legacy.json").exists()
    block("196",dict(CARD_SHA=pin),"candidate.json")
    paths=[folder/(k+".json") for k in ("legacy","candidate")]
    originals=[p.read_bytes() for p in paths]
    block("196",dict(CARD_SHA=pin),bad=True)
    assert originals==[p.read_bytes() for p in paths]
    ok("196")

if __name__=="__main__":
    failures=[]
    for fn in [pair,setup,exchange]:
        try:fn()
        except Exception as exc:
            print("FAILED",fn.__name__,type(exc).__name__,[f.lineno for f in traceback.extract_tb(exc.__traceback__)])
            failures.append(fn.__name__)
    sys.exit(bool(failures))
