"""Read a separately approved list. No compose up, image removal or build."""
from pathlib import Path
import hashlib,json,os,re,shutil,stat,subprocess,sys,tarfile

PG="postgres@sha256:e7642ac3e515e24afb33f63eb6a21f3326e4c0ae6110129f5ef206ee48502c93"
PG_TOOL="postgres@sha256:8c56a5f8982cf54400049fdfa1887ac6c3894f9a3c2e1c96646a69a7b9751084"
STORAGE="coollabsio/minio@sha256:72b4794d7faa001823364f8ee239717141327fc450a3264414f573a6abf3c629"
PROXY="nginx@sha256:83cc137be6094da4a311e2882a048eb15d463ff06250f4c05dd611d27468bdce"
LOGIN="quay.io/keycloak/keycloak@sha256:d6fa62cdbf02f731d58ecc23d26dc90d3696a7bd839d6452189ad19b454bb165"
EXTERNAL={PG:"postgres:16-alpine",PG_TOOL:"postgres:16",STORAGE:None,PROXY:None,LOGIN:None}
ROLES=("control-plane","worker","observer")
def need(ok,msg):
    if not ok:raise ValueError(msg)
def unique(items):
    d=dict(items)
    need(len(d)==len(items),"duplicate key")
    return d
def parse(data):return json.loads(data,object_pairs_hook=unique)
def sha(data):return hashlib.sha256(data).hexdigest()
def filehash(path):
    with path.open("rb") as stream:return hashlib.file_digest(stream,"sha256").hexdigest()
def regular(path):
    s=path.lstat()
    need(path.resolve(strict=True)==path and stat.S_ISREG(s.st_mode) and s.st_nlink==1,"file type")
    if os.name!="nt":need(s.st_uid==os.geteuid() and stat.S_IMODE(s.st_mode)==0o600,"file owner")
ENGINE=["docker"]
def local_engine():
    if os.name=="nt":
        binary=Path(os.environ["ProgramFiles"])/"Docker/Docker/resources/bin/docker.exe"
        need(binary.is_absolute() and binary.resolve(strict=True)==binary and binary.is_file(),"Desktop executable")
        ENGINE[:]=[str(binary),"--host=npipe:////./pipe/dockerDesktopLinuxEngine"]
    else:
        sock=Path("/run/docker.sock")
        need(sock.resolve(strict=True)==sock and sock.is_socket() and sock.stat().st_uid==0,"local socket")
        ENGINE[:]=["/usr/bin/docker","--host=unix:///run/docker.sock"]
    need(docker("info","--format","{{.OSType}}")=="linux","Linux engine")
def docker(*args):
    return subprocess.run([*ENGINE,*args],capture_output=True,timeout=1800,check=True).stdout.decode().strip()
def inspect(ref):
    row,=parse(docker("image","inspect",ref))
    need(row["Os"]=="linux" and row["Architecture"]=="amd64","platform")
    return row
def tags():
    result={}
    for row in docker("image","ls","--no-trunc","--format","{{.Repository}}:{{.Tag}} {{.ID}}").splitlines():
        name,ident=row.split()
        if "<none>" not in name:
            need(result.setdefault(name,ident)==ident,"duplicate tag")
    return result

# The reviewed manager has no revision label. Bind its exact saved bytes to the full source.
MANAGER={'revision': '825de23c349467ee959921bf426ded0194bdb7a8', 'tag': 'sv-pc5-manager:825de23c', 'platform': 'linux/amd64', 'archive': '113948879394997f061da56be45e63748c0d4ddc52eb63213bc834f5f87b8dd6', 'imageId': 'sha256:ddc634dda84b19d7f945b16643894a08925f548b627a71bda9c5e45d083fca54', 'manifest': 'sha256:31d0bd7b872b72db26a8da14a1e02dffd0f1ac8dff2faf6fbbafa50941c925a3'}
def manager_id():
    status=parse(docker("info","--format","{{json .DriverStatus}}"))
    kinds=[v for k,v in status if k=="driver-type"]
    if kinds==["io.containerd.snapshotter.v1"]:return MANAGER["manifest"]
    need(not kinds and docker("info","--format","{{.Driver}}") in ("overlay2","vfs"),"unknown image store")
    return MANAGER["imageId"]
def manager_tags(current,expected):
    for name in current:
        if name.removeprefix("docker.io/").removeprefix("library/").startswith("sv-pc5-manager:"):
            need(current[name]==expected and inspect(name)["Id"]==expected,"manager tag conflict")

def archive(path,tag,revision):
    regular(path)
    with tarfile.open(path,"r:") as t:
        files={}
        for m in t:
            if m.isdir():continue
            need(m.isfile() and m.name not in files and re.fullmatch(r"manifest\.json|index\.json|oci-layout|repositories|blobs/sha256/[a-f0-9]{64}",m.name),"tar layout")
            files[m.name]=m
        def raw(name):
            need(files[name].size<16*1024*1024,"metadata size")
            return t.extractfile(files[name]).read()
        def blob(desc):
            digest=desc["digest"]
            need(re.fullmatch("sha256:[a-f0-9]{64}",digest),"blob name")
            name="blobs/sha256/"+digest[7:]
            need(files[name].size==desc["size"],"blob size")
            with t.extractfile(files[name]) as stream:
                need(hashlib.file_digest(stream,"sha256").hexdigest()==digest[7:],"blob hash")
            return name
        if "repositories" in files:
            repo,version=tag.rsplit(":",1)
            legacy=parse(raw("repositories"))
            need(set(legacy)=={repo} and set(legacy[repo])=={version} and
                 re.fullmatch("[0-9a-f]{64}",legacy[repo][version]),"legacy tag")
        item,=parse(raw("manifest.json"))
        need(item["RepoTags"]==[tag],"archive tag")
        top,=parse(raw("index.json"))["manifests"]
        ann=top.get("annotations",{})
        manager=tag==MANAGER["tag"]
        if manager:
            need(ann.get("io.containerd.image.name")=="docker.io/library/"+tag and
                 ann.get("org.opencontainers.image.ref.name")==revision[:8],"manager OCI tag")
        else:need(ann.get("io.containerd.image.name")==tag and ann.get("org.opencontainers.image.ref.name") in (tag,revision),"OCI tag")
        manifest=parse(raw(blob(top)))
        config=blob(manifest["config"])
        layers=[blob(layer) for layer in manifest["layers"]]
        need(config==item["Config"] and layers==item["Layers"] and layers,"archive mismatch")
        cfg=parse(raw(config))
        need((cfg["os"],cfg["architecture"])==("linux","amd64") and
             (manager or cfg["config"]["Labels"]["org.opencontainers.image.revision"]==revision),"image revision")
        record=dict(revision=revision,tag=tag,platform="linux/amd64",archive=filehash(path),
                    imageId=manifest["config"]["digest"],manifest=top["digest"])
        if manager:need(record==MANAGER,"manager release")
        return record

def check(row,entry):
    need(row["Id"] in (entry["imageId"],entry["manifest"]) and
         row["Config"]["Labels"]["org.opencontainers.image.revision"]==entry["revision"],"unapproved ID or revision")
    return row["Id"]
def available():
    if os.name=="nt":
        result=docker("system","df","--format","json")
        need(result,"Docker Desktop disk check")
        approved=os.environ.get("SV_DESKTOP_FREE","")
        need(re.fullmatch("[1-9][0-9]{0,14}",approved),"confirmed Desktop bytes")
        return int(approved)
    root=Path(docker("info","--format","{{.DockerRootDir}}"))
    need(root.is_absolute() and root.is_dir() and root.resolve(strict=True)==root,"Docker data root")
    return min(shutil.disk_usage(p).free for p in (root,Path("/var/lib/containerd")) if p.is_dir())
def unused(project):
    for args in (("ps","-aq"),("volume","ls","-q"),("network","ls","-q")):
        need(not docker(*args,"--filter","label=com.docker.compose.project="+project),"project in use")
def link(ref,tag):
    ident=inspect(ref)["Id"]
    current=tags()
    if tag not in current:docker("image","tag",ident,tag)
    need(inspect(tag)["Id"]==ident,"tag conflict")
def external(ref):
    row=inspect(ref)
    names={s.removeprefix("docker.io/").removeprefix("library/") for s in row["RepoDigests"] or []}
    need(ref in names,"repository digest")
    if ref==PG:need("PG_VERSION=16.16" in row["Config"]["Env"] or any(x.startswith("PG_VERSION=16.16-") for x in row["Config"]["Env"]),"Postgres package")
    return row["Id"]
def receive(pc,root,pin,revision,tree):
    need(re.fullmatch("PC[1-5]",pc) and re.fullmatch("[a-f0-9]{40}",revision) and re.fullmatch("[a-f0-9]{40}",tree),"inputs")
    need(root.is_absolute() and root.resolve(strict=True)==root and root.is_dir(),"folder")
    if os.name!="nt":need(os.geteuid()==0 and root.stat().st_uid==0 and not root.stat().st_mode&0o022,"folder owner")
    path=root/"approval.json"
    regular(path)
    raw=path.read_bytes()
    need(sha(raw)==pin,"approval hash")
    local_engine()
    data=parse(raw)
    server=pc=="PC3"
    desktop=pc=="PC5"
    required={"revision","tree","node"}
    if server:required.update(("backend","project"))
    if desktop:required.add("manager")
    need(set(data)==required and
         data["revision"]==revision and data["tree"]==tree,"source approval")
    entries=[("node",root/"node-image.tar","localhost/sv-node-candidate:"+revision)]
    aliases=[]
    if desktop:
        need(data["manager"]==MANAGER and revision==MANAGER["revision"],"manager approval")
        entries.append(("manager",root/"pc5-manager.tar",MANAGER["tag"]))
    if server:
        project=data["project"]
        need(re.fullmatch("[a-z0-9][a-z0-9_-]{2,60}",project),"project")
        unused(project)
        aliases=[project+"-"+r+":latest" for r in ROLES]
        entries.append(("backend",root/"backend.tar","localhost/saintvision-backend:"+revision))
    for _,f,_ in entries:regular(f)
    size=sum(f.stat().st_size for _,f,_ in entries)
    need(available()>size*4+(10 if server else 2)*1024**3,"disk space")
    current=tags()
    for k,f,tag in entries:
        entry=data[k]
        need(archive(f,tag,revision)==entry,"archive approval")
        if k=="manager":
            expected=manager_id()
            manager_tags(current,expected)
            continue
        for target in [tag]+(aliases if k=="backend" else []):
            if target in current:check(inspect(target),entry)
    if server:
        for ref,alias in EXTERNAL.items():
            if alias in current:
                need(external(ref)==inspect(alias)["Id"],"existing official tag differs")
        for ref,alias in EXTERNAL.items():
            docker("pull","--platform","linux/amd64",ref)
            ident=external(ref)
            if alias:link(ref,alias)
            print("OFFICIAL_IMAGE",ref,ident,flush=True)
    for k,f,tag in entries:
        entry=data[k]
        regular(f)
        need(filehash(f)==entry["archive"],"file changed before load")
        before=tags()
        if k=="manager":manager_tags(before,expected)
        if tag not in before:docker("image","load","-i",str(f))
        if k=="manager":
            ident=inspect(tag)["Id"]
            need(ident==expected==manager_id() and ident!=node_id,"manager engine ID")
            manager_tags(tags(),expected)
        else:ident=check(inspect(tag),entry)
        if k=="node":node_id=ident
        need(filehash(f)==entry["archive"],"file changed after load")
        if k=="backend":
            unused(project)
            for name in aliases:
                link(tag,name)
                need(check(inspect(name),entry)==ident,"compose tag")
                print("SERVICE_IMAGE",name,ident,flush=True)
        print("APPROVED_IMAGE",k,ident,flush=True)
    need(filehash(path)==pin,"approval changed")
    print("IMAGES_READY",pc,revision,pin)
if __name__=="__main__":
    try:
        pc,root,pin,revision,tree=sys.argv[1:]
        receive(pc,Path(root),pin,revision,tree)
    except Exception as e:
        print("IMAGE_STOP",type(e).__name__,e.args[0] if type(e)==ValueError else "-",file=sys.stderr)
        sys.exit(2)
