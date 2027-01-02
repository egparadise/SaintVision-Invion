"""Disposable NB-255 inputs only. Never load images or change engine tags here."""
import hashlib,json,re,subprocess as sp
from pathlib import Path
from continuity import require
from preparation import BASE

ROOT=Path("/root/sv-images")
PC5_IMAGES=Path("/root/SaintVisionIssuance/sv-images")
ROLES=("pc1","pc2","pc3","pc4","pc5")
def file_pin(path):
    require(path.is_file() and not path.is_symlink(),"image input type")
    with path.open("rb") as stream:return hashlib.file_digest(stream,"sha256").hexdigest()

def record(kind,approved,path):
    tag="localhost/"+{"node":"sv-node-candidate","backend":"saintvision-backend"}[kind]+":"+BASE
    require(approved["revision"]==BASE and approved["tag"]==tag and approved["platform"]=="linux/amd64","release identity")
    digest=approved["archive"].removeprefix("sha256:")
    require(file_pin(path)==digest,"archive changed")
    ids={k:approved[k] for k in ("imageId","manifest")}
    require(all(re.fullmatch("sha256:[a-f0-9]{64}",v) for v in ids.values()),"image identifiers")
    return dict(revision=BASE,tag=tag,platform="linux/amd64",archive=digest,**ids)

def approvals(tree,node,backend):
    require(re.fullmatch("[a-f0-9]{40}",tree),"tree")
    common=dict(revision=BASE,tree=tree,node=record("node",*node))
    server=record("backend",*backend)
    return {pc:json.dumps(dict(common,project="trial",backend=server) if pc=="pc3" else common,
              sort_keys=True,separators=(",",":")).encode() for pc in ROLES}

def backend_input(folder,tree,run_id):
    """Accept only the current rehearsal producer's first-attempt evidence."""
    path=folder/"evidence.json"
    require(path.is_file() and not path.is_symlink(),"backend receipt")
    info=json.loads(path.read_bytes())
    require(info["kind"]=="official" and type(info["attempt"]) is int and info["attempt"]==1
            and info["tree"]==tree and run_id.isdecimal() and info["run"]==run_id,"backend origin")
    archive=folder/"backend.tar"
    pin=record("backend",info,archive)
    require(info["dockerImageId"] in (pin["imageId"],pin["manifest"]),"backend engine ID")
    return info,archive

def stage(m,repo,node,backend):
    from job_channels import hosted
    hosted()
    def git(ref):
        return sp.check_output(["git","-c","safe.directory="+str(repo),"-C",str(repo),"rev-parse",ref],
                               text=True,stderr=sp.PIPE).strip()
    require(git("HEAD")==BASE,"product")
    import os
    tree=git("HEAD^{tree}")
    require(os.environ.get("GITHUB_RUN_ATTEMPT")=="1" and backend_input(backend[1].parent,tree,"53294696110")==backend,"server receipt changed")
    cards=approvals(tree,node,backend)
    pc3,pc5=json.loads(Path("approved.json").read_bytes())["cards"]
    require(json.loads(cards["pc3"])==pc3 and pc5["node"]==pc3["node"],"approved cards")
    cards["pc5"]=json.dumps(pc5,sort_keys=True,separators=(",",":")).encode()
    ids=[m.ids[pc] for pc in ROLES if pc!="pc3"]
    require(len(set(ids))==4 and all(re.fullmatch("[0-9a-f]{64}",i) for i in ids),"disposable engines")
    pins={}
    for pc,data in cards.items():
        prefix=[] if pc=="pc3" else ["docker","exec","-i",m.ids[pc]]
        def run(*args,**kw):
            return sp.run(prefix+list(args),check=True,capture_output=True,timeout=300,**kw).stdout
        folder=PC5_IMAGES if pc=="pc5" else ROOT
        tool=Path("receive_images.py").read_bytes()
        require(hashlib.sha256(tool).hexdigest()=="4b9b29e5643958d4d3cda943c1a847405a9a4fe8de17a6ec7f70c72229106310","receiver")
        require(run("cat",str(folder/"receive_images.py"))==tool,"313/314 receiver")
        inputs={"node-image.tar":node}
        if pc=="pc3":inputs["backend.tar"]=backend
        if pc=="pc5":inputs["pc5-manager.tar"]=(pc5["manager"],Path("/root/s04-input/pc5-manager.tar"))
        for name,(meta,source) in inputs.items():
            target=str(folder/name)
            with source.open("rb") as stream:
                run("bash","-ec",'umask 077; set -C; cat > "$1"',"copy",target,stdin=stream)
            require(run("sha256sum",target).split()[0].decode()==meta["archive"].removeprefix("sha256:"),"delivered archive")
        dest=str(folder/"approval.json")
        run("bash","-ec",'umask 077; set -C; cat > "$1"',"copy",dest,input=data)
        pins[pc]=hashlib.sha256(data).hexdigest()
        require(run("sha256sum",dest).split()[0].decode()==pins[pc],"delivered approval")
    return pins

def receive(c,m,repo):
    import os,preparation,s0_fixture
    tree=c["prepare_inputs"]["tree"]
    folder=Path("/root/s04-input")
    authority=json.loads(Path("approved.json").read_bytes())["authority"]
    require(all(file_pin(folder/k)==h for k,h in authority["files"].items()),"backend evidence")
    backend=backend_input(folder,tree,"53294696110")
    v=json.loads((folder/"verified.json").read_bytes())
    require(all(v[k]==backend[0][k] for k in ("revision","tree","archive","kind","run","attempt")) and
            v["evidence"]==file_pin(folder/"evidence.json") and v["packages"]==file_pin(folder/"packages.json")
            and v["image"] in (backend[0]["imageId"],backend[0]["manifest"]) and re.fullmatch("[0-9a-f]{64}",v["executable"]),"verification")
    require(v["publishable"] is True and backend[0]["imageId"]==authority["imageId"],"official")
    built=s0_fixture.node_image(m,repo,package_only=True)
    node=(built[0],folder/"node-image.tar")
    require(file_pin(node[1])==file_pin(built[1]),"node mismatch")
    pins=stage(m,repo,node,backend)
    src=c["preparation"]
    paste=preparation.terminal(c,src)
    nodes={}
    for pc,pin in pins.items():
        c["phase"]("NB-255-"+pc)
        ready="IMAGES_READY "+pc.upper()+" "+BASE+" "+pin
        if pc=="pc5":
            for role in ("pc4","pc5"):
                driver=m.on(role,"docker","info","--format","{{.Driver}}")
                status=json.loads(m.on(role,"docker","info","--format","{{json .DriverStatus}}"))
                require(driver in ("vfs","overlay2"),"fixture storage")
                c["phase"]("S04-"+role+"-"+driver+"-"+("null" if status is None else "rows"))
            result=sp.run(["docker","exec","-i",m.ids[pc],"python3","-IB",str(PC5_IMAGES/"receive_images.py"),"PC5",str(PC5_IMAGES),pin,BASE,tree],capture_output=True,timeout=300)
            if result.returncode:
                flags=("TypeError","ValueError","CalledProcessError","disk space","manager approval","manager engine ID","unknown image store","KeyError","archive approval","file owner","platform","image store","FileNotFoundError","OSError","TimeoutExpired","tar layout","approval hash","UnicodeDecodeError","AssertionError")
                c["phase"]("S04-receive-"+str(result.returncode)+"-"+"".join(str(int(k.encode() in result.stderr)) for k in flags))
                raise ValueError("PC5 Linux receive")
            text=result.stdout.decode()
            c["surrogates"].append("NB-255 PC5 Linux receiver instead of Windows")
        else:
            text=paste(pc,preparation.render(src["255",1],PC=pc.upper(),SHA=BASE,TREE=tree,PIN=pin),[ready,"종료 코드 0"])
        require(text.splitlines().count(ready)==1,"receiver output")
        ident,=re.findall(r"(?m)^APPROVED_IMAGE node (sha256:[a-f0-9]{64})$",text)
        require(ident in (node[0]["manifest"],node[0]["imageId"]),"local node")
        nodes[pc]=ident
        if pc=="pc5":
            manager,=re.findall(r"(?m)^APPROVED_IMAGE manager (sha256:[a-f0-9]{64})$",text)
            record=json.loads(Path("approved.json").read_bytes())["cards"][1]["manager"]
            require(manager in (record["manifest"],record["imageId"]) and manager!=ident,"local manager")
            c["manager_image"]=manager
        if pc=="pc3":
            server,=re.findall(r"(?m)^APPROVED_IMAGE backend (sha256:[a-f0-9]{64})$",text)
            rows=re.findall(r"(?m)^SERVICE_IMAGE trial-([\w-]+):latest (sha256:[a-f0-9]{64})$",text)
            require(server in (backend[0]["manifest"],backend[0]["imageId"]) and len(rows)==3 and
                    dict(rows)==dict.fromkeys(("control-plane","worker","observer"),server),"local service images")
            c.update(approved_images=dict(rows),approved_cp_sha=v["executable"])
    c["received_nodes"]=nodes
