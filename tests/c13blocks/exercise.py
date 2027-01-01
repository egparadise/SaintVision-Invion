"""Disposable runner. Print only case identifiers and process status."""
import hashlib,json,os,re,secrets,subprocess as sp,sys,tempfile,traceback,uuid
from pathlib import Path
from datetime import datetime,timedelta,timezone

S=Path(__file__).resolve().parent
R=Path.cwd()
A="17d75f6a6254f92a21f70d2dc54fefe45b324167"
B=json.loads((S/"blocks.json").read_bytes())
def cmd(*args):
    return sp.check_output(args,stderr=sp.PIPE).decode().strip()
def digest(data):return hashlib.sha256(data).hexdigest()
def put(p,val):
    p.parent.mkdir(exist_ok=True,parents=True)
    p.write_bytes(val if isinstance(val,bytes) else json.dumps(val).encode())
    return p
def install(src,dst):
    cmd("sudo","install","-D","-m","0644",src,dst)
def run(i,values=(),ok=True,mark="",env=None,prompts=(),cwd=R):
    import pexpect
    print("block",i,"positive" if ok else "stop",flush=True)
    body=B[str(i)]
    if isinstance(values,dict):
        body=re.sub(r"(?m)^(\w+)='<[^>\n]+>'$",lambda m:m[1]+"='"+str(values[m[1]])+"'",body)
    else:
        for value in values:
            body,n=re.subn(r"<[^<>\n]{1,65}>",lambda _:str(value),body,count=1)
            assert n
    prefix=B["0"]+(B["21"] if i in [*range(22,31),47] else "")
    path=put(P/"block.sh",(prefix+body).encode())
    previous=set(P.glob("ac11.*"))
    e=dict(os.environ,REPO=str(R),PRIVATE=str(P),APPROVED_SHA=A,PYTHON_BIN=sys.executable,THIS_NODE="sample")
    e.update(env or {})
    if i!=26:e.pop("GH_TOKEN",None)
    child=pexpect.spawn("bash",["--noprofile","--norc",str(path)],cwd=str(cwd),env=e,encoding="utf8",codec_errors="replace",echo=False,timeout=900 if i==26 else 90)
    for pattern,answer in prompts:
        child.expect(pattern)
        child.sendline(answer(child.match) if callable(answer) else answer)
    child.expect(pexpect.EOF)
    out=child.before
    child.close()
    rc=child.exitstatus
    print("exit",rc,"marker",mark in out,flush=True)
    if (rc==0)!=ok or mark not in out:print("diagnostic",re.findall(r"(?:Error|Exception|REFUSED|Violation|FAILED|UNKNOWN|not found|NOT_REGISTERED|REFUSED_INPUT|INCOMPLETE_OBSERVATION)",out)[-5:])
    assert rc is not None and (rc==0)==ok and mark in out
    return next(iter(set(P.glob("ac11.*"))-previous),None),out
def keys():
    run(21,mark="AC11_READY")
    bad={"APPROVED_SHA":"0"*40}
    run(21,ok=False,env=bad)
    challenge=r"번호 (\d{4}): "
    def sure(name):return (challenge,lambda match:name+" "+match[1])
    password=secrets.token_hex(24)
    unlock=(r"(?i)pass phrase for [^\r\n]+:",password)
    run(22,ok=False,prompts=[(challenge,"no")],mark="실행하지 않았습니다")
    keys=[run(22,mark="PUBLIC_READY",prompts=[sure("AC11-LOCAL"),(r"(?i)PEM pass phrase:",password),(r"(?i)PEM pass phrase:",password),unlock])[0] for _ in range(3)]
    now=datetime.now(timezone.utc)
    ids=[str(uuid.uuid4()) for _ in keys]
    meta=put(P/"fields.json",dict(requester=ids[2],nodes=N,images={},inventoryRevision=REV,approvedAt=(now-timedelta(minutes=1)).strftime("%Y-%m-%dT%H:%M:%SZ"),expiresAt=(now+timedelta(hours=1)).strftime("%Y-%m-%dT%H:%M:%SZ"),oidc=dict(tenant_id=ids[2],issuer="https://example.invalid",audience="test",client_id="test")))
    empty=put(P/"empty.json",{})
    args=dict(meta=meta,pub=keys[2]/"approver.pub",jwks=empty)
    run(23,dict(args,meta=empty),False)
    doc=run(23,args,mark="APPROVAL_READY")[0]/"approval.json"
    sig=[]
    run(24,dict(doc=empty,key=keys[0]/"private.pem"),False)
    for person,folder in zip(ids[:2],keys):
        for name in ("approver.pub","approver.spki-sha256"):
            install(folder/name,Path("/etc/saintvision/node-transition-approval/ac11-approvers")/person/name)
        sig.append(run(24,dict(doc=doc,key=folder/"private.pem"),mark="APPROVAL_SIGNED",prompts=[sure(A),unlock])[0]/"approval.sig")
    args=dict(doc=doc,a=ids[0],b=ids[1],sa=sig[0],sb=sig[1])
    auth=run(25,args,mark="TWO_APPROVALS_OK")[0]
    run(25,dict(args,b=ids[0]),False)
    run(47,mark="저장:")
    manual,=P.glob("out.*/manual.json")
    assert manual.read_bytes()==(R/"docs/vault/30_Development/Evidence/ac11-accessibility-manual-session-template-v1.json.example").read_bytes()
    run(47,ok=False,env=bad)
    for n in ("runs.json","long-soak-axis.json","samples.jsonl","progress.jsonl"):put(P/n,{})
    args=dict(auth=auth,fetch=P,manual=manual,pitr=empty,load=empty,recovery=empty,soak=P,jwks=empty,until="2030-01-01T00:00:00Z",key=keys[2]/"private.pem")
    run(29,args,False,"AC11_RECOVERY_NOT_REGISTERED")
    run(29,dict(args,auth=P/"absent"),False,"절대 경로")
def fetch():
    run(26,ok=False,env={"GH_TOKEN":"","GITHUB_TOKEN":"","GH_CONFIG_DIR":str(P/"blank"),"GH_PROMPT_DISABLED":"1"})
    dest,_=run(26,mark="FETCH_READY")
    assert json.loads((dest/"runs.json").read_bytes())
REV="d"*64
N={name:digest(name.encode()) for name in ("worker1","worker2","worker3","worker4","colocated")}
def capture():
    import inspect
    sys.path.insert(0,str(R))
    sys.path.insert(0,str(R/"tests"))
    import test_import_ac11_composite_long_soak as fixture
    ns=vars(fixture).copy()
    # Generate synthetic sample files only. The converter runs in a separate isolated interpreter.
    exec(inspect.getsource(fixture._observer_evidence).replace("inventory-five-node-r1",REV),ns)
    samples,summary,keep,progress=ns["_observer_evidence"]()
    tool=S/"field_records.py"
    def catalog(name,docs,start,end):
        common=dict(sourceHeadSha=A,checkoutTreeSha=cmd("git","rev-parse","HEAD^{tree}"),cleanCheckout=True,sourceRunId=name,nodes=N,inventoryRevision=REV,environment={"comparableGroup":REV},startedAt=start,finishedAt=end,residue=[])
        files={k:digest(put(P/k,data).read_bytes()) for k,data in docs.items()}
        install(put(P/"catalog",dict(common=common,files=files)),Path("/etc/saintvision/ac11-captures")/(name+".json"))
        return dict(tool=tool,pin="a5b9365862948809960242fd150f6a946d21e539d0bcd2e806a40a524d3b62e7",src=P,id=name)
    args=catalog("duration",{"samples.jsonl":samples.read_bytes(),"progress.jsonl":progress.read_bytes()},summary["startedAt"],summary["finishedAt"])
    out,_=run(27,args,False,"BLOCKED_EXTERNAL_G24")
    assert json.loads((out/"result/observation-check.json").read_bytes())["verifiedIntervals"]==144
    put(P/"samples.jsonl",{})
    run(27,args,False,"REFUSED_INPUT")
    start,end="2026-09-01T00:00:00Z","2026-09-02T00:00:00Z"
    docs={role:dict(sourceHeadSha=A,sourceRunId="synthetic",inventoryRevision=REV,role=role,records=[]) for role in ("actions","server","observer")}
    for i,kind in enumerate(("power","network","disk")):
        hour=f"2026-09-01T0{i}:"
        for worker in list(N)[:4]:
            key=dict(kind=kind,worker=worker,trial=1)
            docs["actions"]["records"].append(dict(key,actedAt=hour+"00:01Z"))
            docs["server"]["records"].append(dict(key,nodeSha256=N[worker],expected=REV,lastSignal=hour+"00:00Z",detected=hour+"00:45Z",writes=[],auditThrough=end))
            docs["observer"]["records"].append(dict(key,nodeSha256=N[worker],offlineAt=hour+"00:04Z",restoredAt=hour+"02:00Z",observed=REV,monitoredThrough=end))
    args=catalog("synthetic",{k+".json":v for k,v in docs.items()},start,end)
    args.update(count=12,begin=start,end=end)
    out,_=run(28,args,mark="COLLECTED")
    assert len(json.loads((out/"result/recovery-axis.json").read_bytes())["raw"]["trials"])==12
    put(P/"observer.json",{})
    run(28,args,False,"REFUSED_INPUT")

def files():
    worker=P/"worker.json"
    put(worker,dict(renewal=dict(profileVersions=["training:renewable:2"])))
    run(38,[worker],mark="true")
    put(worker,dict(renewal=dict(profileVersions=[])))
    run(38,[worker],False,"false")
    api=put(P/"api.json",dict(workspace=dict(profile=dict(version="training:renewable:2",images=["sha256:"+REV],executables=["/bin/true"]))))
    _,out=run(40,[api])
    fingerprint=out.strip()
    assert re.fullmatch("[a-f0-9]{64}",fingerprint)
    pin=put(P/"workspace-profiles/test/first/baseline.sha256",fingerprint.encode())
    run(39,[api,P,"test","first"],mark=fingerprint)
    put(pin,b"0"*64)
    run(39,[api,P,"test","first"],False)
    put(api,{})
    run(40,[api],False)
    cmd("docker","pull","busybox:1.36")
    archive=P/"workload-image.tar"
    cmd("docker","save","-o",archive,"busybox:1.36")
    put(P/"evidence.json",dict(revision=A,archive=digest(archive.read_bytes())))
    run(41,[A],mark="OK",cwd=P)
    with archive.open("ab") as f:f.write(b"x")
    run(41,[A],False,cwd=P)
    folder=P/"copy"
    data=put(folder/"data.bin",b"[2,1]")
    run(43,[folder,data.name],mark="BYTES='5' SHA256='"+digest(data.read_bytes())+"'")
    result=P/"objects.json"
    run(46,[folder,result.with_suffix("")],mark="wrote objects")
    assert json.loads(result.read_bytes())["objects"]["data.bin"]["sha256"]==digest(data.read_bytes())
    (folder/"link").symlink_to(data)
    run(43,[folder,"link"],False,"링크")
    run(46,[folder,P/"rejected"],False)
    assert not (P/"rejected.json").exists()
def windows():
    tool=S/"observe_five_nodes.py"
    assert digest(tool.read_bytes())=="1ee07a02c77791cb5320de902ea1d66a56b274229ac4ea268f518f0f5d8c72ae"
    for idx,(name,root,sha,expected,marker) in enumerate([
        ("sample",R,A,2,"종료 코드 2"),
        ("!",str(R)+"\\",A,2,"종료 코드 2"),
        ("<empty>",R,A,77,"값을 채우세요"),
        ("sample",A,A,77,"후보 저장소 폴더가 아닙니다"),
        ("sample",R,"0"*40,0,"커밋이 승인 SHA와 다릅니다"),
        ("sample",R,"0"*8,77,"소문자 16진수"),
        ("sample",R/"tools",A,77,"후보 저장소 폴더가 아닙니다"),
        ("sample",R,A,0,"바뀐 파일이 있습니다"),
    ]):
        if idx==7:put(R/"untracked-probe",b"x")
        args=iter([tool,sys.executable,name,root,sha,P/"absent",P/"result"])
        script=re.sub(r"<[^<>\n]+>",lambda _:str(next(args)),B["44"])
        script="if ($PSVersionTable.PSVersion.Major -ne 5) {exit 91}\ntrap { Write-Host ('position=' + $_.InvocationInfo.ScriptLineNumber); exit 90 }\n"+script
        transcript=P/("record"+str(idx))
        script=f"Start-Transcript -Path '{transcript}' | Out-Null\n"+script+"\n$code=$LASTEXITCODE\nStop-Transcript | Out-Null\nif ($null -eq $code) {exit 77}\nexit $code\n"
        ps=put(P/"block.ps1",script.encode("utf-8-sig"))
        os.environ.pop("PSModulePath",None)
        args=["powershell.exe","-NoProfile","-File",ps]
        startup=sp.STARTUPINFO()
        startup.dwFlags |= sp.STARTF_USESHOWWINDOW
        startup.wShowWindow=sp.SW_HIDE
        r=sp.run(args,creationflags=sp.CREATE_NEW_CONSOLE,startupinfo=startup)
        print("block 44",r.returncode)
        assert r.returncode==expected and not (P/"result").exists()
        assert marker in transcript.read_text(encoding="utf-8-sig",errors="replace")
        if idx==7:(R/"untracked-probe").unlink()
def docker(*args):return cmd("docker",*args)
def start(name,*args):
    docker("run","-d","--name","saintvision-"+name,"--label","com.docker.compose.project=exercise",*args)
def db():
    import psycopg,time
    sys.path.insert(0,str(R/"tests"))
    import pg_full_schema
    password=secrets.token_hex(24)
    start("postgres","-e","POSTGRES_DB=saintvision","-e","POSTGRES_PASSWORD="+password,"-p","127.0.0.1:5449:5432","postgres:16")
    dsn="postgresql://postgres:"+password+"@127.0.0.1:5449/saintvision"
    for _ in range(60):
        try:
            with psycopg.connect(dsn):break
        except psycopg.Error:time.sleep(1)
    pg_full_schema.upgrade(dsn)
    tenant,epoch=str(uuid.uuid4()),str(uuid.uuid4())
    with psycopg.connect(dsn) as db:
        version=db.execute("SELECT version_num FROM public.alembic_version").fetchone()[0]
        db.execute("INSERT INTO inv.control_epoch(singleton,epoch) VALUES(true,%s) ON CONFLICT(singleton) DO UPDATE SET epoch=excluded.epoch",(epoch,))
        db.execute("INSERT INTO inv.tenants VALUES (%s,'fixture')",(tenant,))
        db.execute("INSERT INTO public.tenants(tenant_id,slug,display_name) VALUES(%s,'sample','sample')",(tenant,))
        db.execute("INSERT INTO public.nodes(node_id,tenant_id,hostname,os_type,os_version,agent_version,status,enrolled_at,heartbeat_sequence,version) VALUES('trial',%s,'node','linux','test','test','active',now(),0,1)",(tenant,))
    if sys.argv[1]=="inspect":
        inspect(tenant,epoch,version,dsn)
        return
    env=dict(INV_NODE_OPERATOR_DSN=dsn,INV_PROVISION_DSN=dsn)
    for i,marker in [(34,"trial"),(35,"confirmation"),(36,"changes"),(37,"blocked")]:
        extra=["trial"] if i==35 else []
        run(i,[tenant,*extra],mark=marker,env=env)
        run(i,["invalid",*extra],False,env=env)
    run(45,["INV_PROVISION_DSN",P/"before"],mark="wrote snapshot",env=env)
    assert json.loads((P/"before.json").read_bytes())["revision"]==version
    run(45,["UNSET_DSN",P/"after"],False,"REFUSED")
    run(42,mark="|f")
    docker("stop","saintvision-postgres")
    run(42,ok=False)
def inspect(tenant,epoch,version,dsn):
    print("preparing release inspection",flush=True)
    project="exercise"
    docker("build","-f","deploy/Dockerfile.backend","--build-arg","INV_RELEASE_SOURCE_SHA="+A,"-t","exercise-control-plane",".")
    for name in ["control-plane","worker","observer"]:
        if name!="control-plane":docker("tag","exercise-control-plane",project+"-"+name)
        start(name,project+"-"+name,"sleep","1800")
    image=cmd(sys.executable,"tools/ci_images.py","--ref","docker.io/coollabsio/minio@sha256:72b4794d7faa001823364f8ee239717141327fc450a3264414f573a6abf3c629")
    start("minio","-e","MINIO_ROOT_USER=sample","-e","MINIO_ROOT_PASSWORD="+secrets.token_hex(24),image,"server","/data","--address",":9000")
    services={}
    for name in ("postgres","minio","control-plane","worker","observer"):
        container="saintvision-"+name
        services[name]=dict(container=container,imageId=docker("inspect","--format","{{.Image}}",container))
    services["minio"].update(external=True,repoDigest=docker("image","inspect","--format","{{index .RepoDigests 0}}",image))
    spec=dict(schemaVersion="role-release-inspection:1",sourceSha=A,composeProject=project,alembicVersion=version,controlEpoch=epoch,services=services,configFiles={})
    args=dict(fetch=P/"fetch",field=P/"field",site=P/"site",evidence=P/"evidence",manifest=put(P/"manifest",spec),tenant=tenant)
    for name in ("archives","artifacts","logs"):(P/"fetch"/name).mkdir(parents=True)
    for name in ("site","evidence"):(P/name).mkdir()
    put(P/"fetch/runs.json",dict(sha=A,testFiles=[],runs=[]))
    for name in "approval.json approval.signatures.json jwks.json samples.jsonl progress.jsonl measurement.json measurement.sig".split():
        put(P/"field"/name,{})
    prompts=[("읽기 전용 DSN: ",dsn),("새 인증 토큰: ",secrets.token_hex(24))]
    dest,_=run(30,args,False,prompts=prompts)
    assert json.loads((dest/"deployment.json").read_bytes())["status"]=="VERIFIED"
    log=(dest/"judge.log").read_text()
    print("diagnostic",["found" if s in log else "absent" for s in ("release verdict could not be read","AC-11","Traceback","KeyError")])
    assert "AC-11 field verification refused" in log and "release verdict could not be read:" in log
    put(P/"manifest",dict(spec,sourceSha="0"*40))
    dest,_=run(30,args,False,prompts=prompts[:1])
    assert json.loads((dest/"deployment.json").read_bytes())["status"]=="DIFFERS" and not (dest/"judge.log").exists()
    names=set(re.findall(r"\$\{(\w+):\?",(R/"docker-compose.prod.yml").read_text()))
    env={k:"sample" for k in names}
    env.update(INV_RELEASE_COMPOSE_PROJECT=project,INV_POSTGRES_IMAGE_ID=services["postgres"]["imageId"],INV_MINIO_IMAGE=image,SAINTVISION_DEV_CERT_DIR=str(P),INV_WEB_AUTH_CONFIG=str(P/"manifest"))
    file=put(P/"temp.env","".join(k+"="+v+"\n" for k,v in env.items()).encode())
    previous=Path("/etc/saintvision/upload/previous.env")
    install(file,previous)
    run(31,[R],mark="완비 확인 완료")
    install(put(P/"blank",b""),previous)
    run(31,[R],False)
    run(32,[file],mark="PC3_BUILDKIT_DISABLED_CONFIRMED")
    run(32,[put(P/"flags",b"INV_BUILDKIT_PRODUCT_ENABLED=1\n")],False,"enabled-or-nondefault")
    run(33,[R,file,A],mark="revision 확인 완료")
    run(33,[R,file,"0"*40],False,"revision 불일치")
if __name__=="__main__":
    try:
        assert cmd("git","rev-parse","HEAD")==A
        if sys.argv[1] in ("inspect","files","db"):
            cmd("sudo","install","-d","-o",str(os.getuid()),"/opt/saintvision")
            cmd(sys.executable,"-m","venv","--system-site-packages","--without-pip","/opt/saintvision/venv")
        with tempfile.TemporaryDirectory() as folder:
            P=Path(folder).resolve()
            if os.name=="posix":P.chmod(0o700)
            {"keys":keys,"files":files,"capture":capture,"fetch":fetch,"windows":windows,"db":db,"inspect":db}[sys.argv[1]]()
            print("finished",sys.argv[1])
    except Exception as exc:
        if isinstance(exc,ModuleNotFoundError):print("diagnostic",exc.name)
        if isinstance(exc,sp.CalledProcessError):print("diagnostic",exc.cmd[0:2],exc.returncode,[s for s in ("not found","exited","denied","no such file","timeout","invalid","unknown","manifest","failed") if s.encode() in (exc.stderr or b"")])
        print("stopped",type(exc).__name__,[x.lineno for x in traceback.extract_tb(exc.__traceback__) if x.filename==__file__])
        sys.exit(1)
