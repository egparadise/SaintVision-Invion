"""Run from a clean separate checkout of the approved product."""
import json,os,re,subprocess as sp,sys,tarfile
from pathlib import Path
from receive_images import archive,check,inspect,need,docker,sha,filehash

def run(*args,raw=None):
    return sp.run(args,input=raw,check=True,capture_output=True).stdout.strip()
def record(path,data):
    with path.open("xb") as f:f.write(json.dumps(data,sort_keys=True,separators=(",",":")).encode()+b"\n")
def identity(revision):
    need(os.environ.get("GITHUB_RUN_ATTEMPT")=="1" and os.environ.get("RUNNER_ENVIRONMENT")=="github-hosted","first attempt only")
    need(run("git","rev-parse","HEAD").decode()==revision and not run("git","status","--porcelain","--untracked-files=all"),"source checkout")
    return run("git","rev-parse","HEAD^{tree}").decode()
def scan(raw):
    # Public package metadata and source examples may contain addresses. Never export local material.
    forbidden=rb"(?i)(?:-----BEGIN (?:OPENSSH |RSA |EC |ENCRYPTED )?PRIVATE KEY-----|[A-Z]:[\\/]Users[\\/]|/home/runner/|gh[pousr]_[A-Za-z0-9]{35,}|AKIA[A-Z0-9]{16})"
    need(not re.search(forbidden,raw),"private marker")
def audit(path,ref):
    from hashlib import sha1
    allow=json.loads(Path(__file__).with_name("allow.json").read_bytes())
    exempt={}
    scan(docker("image","inspect",ref).encode())
    scan(docker("history","--no-trunc","--format","{{.CreatedBy}}",ref).encode())
    with tarfile.open(path) as t:
        entry,=json.load(t.extractfile("manifest.json"))
        for layer in entry["Layers"]:
            with tarfile.open(fileobj=t.extractfile(layer),mode="r|*") as content:
                for m in content:
                    parts=Path(m.name).parts
                    need(not {".git",".env",".work"}.intersection(parts),"unapproved path")
                    if parts and parts[0]=="app":
                        need("private" not in Path(m.name).name.lower() and not m.issym() and not m.islnk(),"nonpublic application path")
                        if m.isfile():
                            data=content.extractfile(m).read()
                            source=Path(*parts[1:])
                            need(source.is_file() and source.read_bytes()==data,"untracked app data")
                            blob=run("git","rev-parse","HEAD:"+source.as_posix()).decode()
                            need(sha1(b"blob "+str(len(data)).encode()+b"\0"+data).hexdigest()==blob,"source differs")
                            if allow.get(str(source))==sha(data):exempt[str(source)]=blob
                            else:scan(data)
    need(set(exempt)==set(allow),"public exceptions")
    record(path.parent/"public-blobs.json",exempt)
def build(out,revision):
    tree=identity(revision)
    compose=Path("docker-compose.prod.yml").read_text()
    buildspec="    build:\n      context: .\n      dockerfile: deploy/Dockerfile.backend\n      args:\n        INV_RELEASE_SOURCE_SHA: $"+'{INV_RELEASE_SOURCE_SHA:-}\n'
    for role in ("control-plane","worker","observer"):
        need(compose.count("\n  "+role+":\n"+buildspec)==1,"compose changed")
    base=run(sys.executable,"-B","-c","import sys;sys.path.insert(0,'tools');import ci_images;print('python@sha256:'+ci_images.PINS['python:3.12-slim'])").decode()
    need(re.fullmatch(r"python@sha256:[a-f0-9]{64}",base),"base digest")
    text=Path("deploy/Dockerfile.backend").read_text()
    need(re.findall("(?im)^FROM .+$",text)==["FROM python:3.12-slim"],"Dockerfile input")
    tag="localhost/saintvision-backend:"+revision
    out.mkdir()
    tar=out/"backend.tar"
    print("BUILD_PINNED",revision,tree,base,flush=True)
    run("docker","build","--platform","linux/amd64","--provenance=false","--sbom=false",
        "--build-arg","INV_RELEASE_SOURCE_SHA="+revision,"-f","-","-t",tag,".",
        raw=text.replace("FROM python:3.12-slim","FROM "+base).encode())
    identity(revision)
    docker("image","save","-o",str(tar),tag)
    tar.chmod(0o600)
    print("SAVED",flush=True)
    result=archive(tar,tag,revision)
    result.update(tree=tree,base=base,run=os.environ["GITHUB_RUN_ID"],attempt=1,
                  dockerImageId=check(inspect(tag),result),kind=os.environ["PACKAGE_KIND"])
    audit(tar,tag)
    record(out/"evidence.json",result)
    print("ARCHIVE_CHECKED",result["archive"],flush=True)
def verify(out,revision):
    tree=identity(revision)
    meta=json.loads((out/"evidence.json").read_bytes())
    tar=out/"backend.tar"
    tag="localhost/saintvision-backend:"+revision
    need(meta["revision"]==revision and meta["tree"]==tree and meta["run"]==os.environ["GITHUB_RUN_ID"]
         and meta["attempt"]==1 and meta["kind"]==os.environ["PACKAGE_KIND"],"wrong build")
    need(all(meta[k]==v for k,v in archive(tar,tag,revision).items()),"download mismatch")
    need(not docker("image","ls","-q",tag),"not clean")
    docker("image","load","-i",str(tar))
    ident=check(inspect(tag),meta)
    need(meta["dockerImageId"] in (meta["imageId"],meta["manifest"]) and filehash(tar)==meta["archive"],"reload")
    def call(*args):
        return docker("run","--rm","--pull=never","--network=none","--read-only","--entrypoint",args[0],ident,*args[1:])
    packages=json.loads(call("python","-IBc","import importlib.metadata as m,json;print(json.dumps(sorted((d.name,d.version) for d in m.distributions())))"))
    deb=call("dpkg-query","-W","-f=$"+"{binary:Package}\\t$"+"{Version}\\n").splitlines()
    need(packages and deb,"package inventory")
    cp=call("/usr/local/bin/python3","-IBc","import hashlib;print(hashlib.file_digest(open('/proc/self/exe','rb'),'sha256').hexdigest())")
    need(re.fullmatch("[a-f0-9]{64}",cp),"control executable")
    inventory=out/"packages.json"
    record(inventory,dict(archive=meta["archive"],python=packages,dpkg=sorted(deb)))
    scan(inventory.read_bytes())
    record(out/"verified.json",dict(archive=meta["archive"],revision=revision,tree=tree,image=ident,executable=cp,
        packages=filehash(inventory),evidence=filehash(out/"evidence.json"),run=meta["run"],attempt=1,kind=meta["kind"]))
    print("BACKEND_RELOADED",meta["kind"],revision,meta["archive"],ident)
if __name__=="__main__":
    try:
        op,out,rev=sys.argv[1:]
        {"build":build,"verify":verify}[op](Path(out),rev)
    except Exception as err:
        import traceback
        print("BUILD_STOP",type(err).__name__,str(err) if type(err)==ValueError else "-",
              [x.lineno for x in traceback.extract_tb(err.__traceback__) if Path(x.filename).name in ("export_backend.py","receive_images.py")])
        sys.exit(1)
