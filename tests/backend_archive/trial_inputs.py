"""Hosted Ubuntu only. All names, keys, reports and containers are disposable."""
import sys,subprocess as sp,os,re,json,shlex,shutil,traceback
from pathlib import Path
from uuid import uuid4
from receive_images import sha,filehash,docker,inspect,archive,PG,need,tags
kit=Path(__file__).resolve().parent
repo=Path("/opt/saintvision/repo")
sys.path.insert(0,str(repo/"tools"))
from package_node_candidate import pack,archive as layer
D=Path("/root/sv-images")
rev="6d33bc7117cb51c2d1932ff6a769c3e3c17df3dc"
tree="009f4974ef76ba8ac28c3ed189757f84b946034f"
project="synthetic255"
def log(*args):print(*args,flush=True)
def encode(obj):return json.dumps(obj,sort_keys=True,separators=(",",":")).encode()
def run(n,ok=True,**fields):
    body=(kit/("NB-"+n+".bash")).read_text()
    for k,v in fields.items():
        body,count=re.subn(r"\b"+k+"='[^']*'",lambda _:k+"="+shlex.quote(str(v)),body)
        need(count==1,"fill")
    script=(kit/"T0.bash").read_text()+"\n"+body
    r=sp.run(["bash"],input=script.encode(),capture_output=True,env=dict(os.environ,REPO=str(repo),PYTHON_BIN=sys.executable,APPROVED_SHA=rev))
    if (r.returncode==0)!=ok:
        log("STOP",n,r.returncode,re.findall(r"IMAGE_STOP \w+ [a-zA-Z _-]+|[A-Za-z]+Error|No such file|Permission denied|Traceback",r.stderr.decode())[-5:])
        raise ValueError("unexpected result")
    if ok:need("종료 코드 0" in r.stdout.decode().splitlines(),"block exit")
    return r.stdout.decode()
def images():
    D.mkdir(mode=0o700)
    shutil.copyfile(kit/"receive_images.py",D/"receive_images.py")
    (D/"receive_images.py").chmod(0o600)
    doc=dict(revision=rev,tree=tree,project=project)
    raw,doc["node"]=pack(layer({"node":(b"synthetic payload",0o644)}),{"Cmd":["/bin/false"]},"sv-node-candidate",rev)
    (D/"node-image.tar").write_bytes(raw)
    server=Path(sys.argv[2])
    saved=json.loads((server/"evidence.json").read_bytes())
    need(saved["revision"]==rev and saved["tree"]==tree and saved["kind"]=="rehearsal","wrong rehearsal package")
    shutil.copyfile(server/"backend.tar",D/"backend.tar")
    doc["backend"]={k:saved[k] for k in doc["node"]}
    card=D/"approval.json"
    card.write_bytes(encode(doc))
    def load(good,pc="PC3",pin=None):
        return run("255",good,PC=pc,SHA=rev,TREE=tree,PIN=pin or filehash(card))
    load(False,pin="0"*64)
    changed=dict(doc,backend=dict(doc["backend"],archive="0"*64))
    card.write_bytes(encode(changed))
    load(False)
    card.write_bytes(encode(doc))
    need(doc["node"]["tag"] not in tags(),"unexpected import")
    log("WRONG_APPROVAL_AND_ARCHIVE_REFUSED")
    # Stop after only the node was loaded.
    docker("load","-i",str(D/"node-image.tar"))
    node=inspect(doc["node"]["tag"])["Id"]
    conflict="other255-worker:latest"
    docker("image","tag",node,conflict)
    card.write_bytes(encode(dict(doc,project="other255")))
    load(False)
    need(inspect(conflict)["Id"]==node and doc["backend"]["tag"] not in tags(),"collision overwritten")
    log("TAG_COLLISION_REFUSED")
    card.write_bytes(encode(doc))
    for _ in range(2):
        text=load(True)
        need(text.count("SERVICE_IMAGE ")==3 and text.count("IMAGES_READY PC3 ")==1,"receipt")
        need(inspect(doc["node"]["tag"])["Id"]==node,"existing node changed")
    log("RESUME_AND_REPEAT_OK")
    home=Path("/etc/saintvision")
    image=inspect(doc["backend"]["tag"])["Id"]
    digest=docker("run","--rm","--read-only","--network=none","--entrypoint","/usr/local/bin/python3",image,
                  "-IBc","import hashlib;print(hashlib.file_digest(open('/proc/self/exe','rb'),'sha256').hexdigest())")
    ip=sp.check_output(["hostname","-I"]).decode().split()[0]
    v=dict(STEP="server",CP_ID=image,CP_SHA=digest,CP_IP=ip)
    first=run("195",**v)
    pin,=re.findall(r"^Review CP ([a-f0-9]{64})$",first,re.M)
    run("195",False,**v)
    run("195",False,CP_REVIEW="0"*64,**v)
    for role in ("control","signer"):
        key=home/"founding-server"/(role+"-key.pem")
        ino=key.stat().st_ino
        key.chmod(0o400)
        run("195",False,CP_REVIEW=pin,**v)
        need(key.stat().st_ino==ino and key.stat().st_mode&0o777==0o400,"unexpected overwrite")
        key.chmod(0o600)
    need("Review CP "+pin in run("195",CP_REVIEW=pin,**v),"key replay")
    log("195_KEY_MODES_REFUSED_REPEAT_OK")
    docker("image","save","-o",str(D/"postgres.tar"),"postgres:16-alpine")
def digest_gate():
    docker("image","load","-i",str(D/"postgres.tar"))
    image=inspect("postgres:16-alpine")
    digest=PG.split("@")[1]
    def stop(*_):raise ValueError("missing digest")
    def compare(expect):
        try:exec((kit/"222.part").read_text(),dict(image=image,stop=stop,re=re))
        except ValueError:need(not expect,"222 rejected")
        else:need(expect,"222 accepted")
        for n in ("178","164b"):
            rc=sp.run(["bash"],input=(kit/(n+".part")).read_bytes(),env=dict(os.environ,DIGEST=digest,POSTGRES=image["Id"]),capture_output=True).returncode
            need(rc==(0 if expect else 2),"restore digest check")
    need(not image.get("RepoDigests"),"not a detached image")
    compare(False)
    docker("pull","--platform","linux/amd64",PG)
    image=inspect(PG)
    compare(True)
    log("222_178_164B_DIGEST_REFUSED_THEN_ACCEPTED")
def evidence():
    home=Path("/etc/saintvision")
    home.mkdir(mode=0o700)
    public=home/"founding-public"
    trust=home/"node-transition-approval"
    for p in (public,trust,trust/"executables"):p.mkdir(mode=0o700)
    def put(n,data):
        path=home/n
        path.write_bytes(data)
        return filehash(path)
    stamp="2025-01-01T00:00:00Z"
    dump=b"PGDMPsynthetic"
    put("snapshot.dump",dump)
    common=dict(archiveSha256=sha(dump),archiveBytes=len(dump))
    src=dict(common,scope="local-pilot-database-snapshot",sourceInventory=["sample"],sourceHeads=["0074"],createdAt=stamp,tenantId=str(uuid4()),recoveryEpoch=str(uuid4()))
    flags="independentClusterRestore securitySchemaMatched restoreExactRows oldColumnRowsPreserved replayExactRows permissionGroupsSafe runtimeTransactionPassed sourceBackupUnchanged disposableClusterRemoved"
    dst=dict(common,scope="independent-disposable-cluster-retained-backup-restore",status="passed",startedAt=stamp,completedAt=stamp,finalHeads=["0074"],differentTenantNodesVisible=0,cleanup={"status":"confirmed-removed"},**dict.fromkeys(flags.split(),True))
    put("witness.json",encode(dict(backup=str(home),manifest=put("manifest.json",encode(src)),archive=sha(dump),result=put("result.json",encode(dst)))))
    v=dict(STEP="evidence",SEARCH=home/"report",SEARCH_SHA=put("report",b"synthetic"),RESTORE=home,LEGACY_DIR=home,CA_SHA=put("ca.pem",b"old"),DEV_SHA=put("devices.pem",b"devices"),SIGN_SHA=put("signer.pub",b"A"*32),NODE_EXE=home/"node",NODE_SHA=put("node",b"node"),LOGIN_CA=home/"ca",LOGIN_SHA=put("ca",b"login"))
    for i in range(1,6):(public/f"node{i}.json").write_bytes(encode(dict(executable=v["NODE_SHA"])))
    run("195",False,**dict(v,DEV_SHA="0"*64))
    kept=public/"old-chain.pem"
    ino=kept.stat().st_ino
    out=home/"founding-evidence"
    out.mkdir(mode=0o700)
    (out/"search.md").write_bytes(b"synthetic")
    before=(out/"search.md").stat().st_ino
    for _ in range(2):need("FOUNDING_INPUT_OK evidence" in run("195",**v),"evidence marker")
    need(len(list(out.iterdir()))==6 and kept.stat().st_ino==ino and (out/"search.md").stat().st_ino==before,"resume altered files")
    run("195",False,**dict(v,SEARCH_SHA=put("report",b"different")))
    need((out/"search.md").read_bytes()==b"synthetic","changed old report")
    log("195_PARTIAL_RESUME_REPEAT_DIFFERENCE_REFUSED")
if __name__=="__main__":
    try:
        os.umask(0o077)
        need(os.environ["RUNNER_ENVIRONMENT"]=="github-hosted" and os.getuid()==0,"disposable only")
        {"evidence":evidence,"images":images,"digest":digest_gate}[sys.argv[1]]()
    except Exception as exc:
        log(type(exc).__name__,[f.lineno for f in traceback.extract_tb(exc.__traceback__) if f.filename==__file__])
        sys.exit(1)
