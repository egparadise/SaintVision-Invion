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
def inspect_bytes(data):
    # Collect categories only, including matches in overwritten or removed layers.
    tests={
        "key":rb"-----BEGIN (?:[A-Z0-9 ]*PRIVATE KEY|OPENSSH KEY)-----|gh[pousr]_[A-Za-z0-9]{35,}|AKIA[A-Z0-9]{16}",
        "home":rb"[A-Z]:[\\/]Users[\\/]|/home[/][^/\s]+/",
        "address":rb"(?<![\d.])(?:192\.168|10\.[0-9]{1,3}|172\.(?:1[6-9]|2[0-9]|3[01]))\.[0-9]{1,3}\.[0-9]{1,3}(?![\d.])|\.lan\b",
        "mail":rb"[A-Za-z0-9._+-]@[A-Za-z0-9.-]{1,128}\.[A-Za-z]{2,}",
        "dsn":rb"(?:postgres(?:ql)?|redis|mysql|amqp|mongodb)(?:\+\w+)?://[^/\s]+|://[^/@\s]{1,128}:[^/@\s]{1,128}@",
        "setting":rb"(?:password|secret|access_token|private_key)\s*[:=]\s*[\x22']?[a-z0-9_+/-]{6,}",
    }
    folded=data.lower()
    for category,rx in tests.items():
        if category=="key" and not any(s in folded for s in (b"-----begin",b"gh",b"akia")):continue
        if category=="setting" and not any(s in folded for s in (b"password",b"secret",b"access_token",b"private_key")):continue
        if category=="home" and b"/home"+b"/" not in folded and b"users" not in folded:continue
        if category=="dsn" and b"://" not in folded:continue
        if category=="mail" and b"@" not in data:continue
        if category=="address" and not any(s in folded for s in (b"192.",b"10.",b"172.",b".lan")):continue
        if re.search(rx,data,re.I):yield category

def audit(path,ref,base):
    from distribution import base_layers,digest_layer,wheels,debs
    from installation import installation_stage,member as snapshot,complete,environment
    rows=[]
    known=base_layers(base)
    flagged={}
    installed={}
    findings={}
    need(known,"base layers")
    from hashlib import sha1
    from collections import Counter
    from receive_images import parse
    raw=Path(__file__).with_name("allow.json").read_bytes()
    need(sha(raw)=="3a76ea86b7d0214475281050cd495a2f1dc425cda9b95c57f2ba1ef790d83517","allowlist changed")
    allow=parse(raw)
    members=0
    def header(m):
        return json.dumps([m.name,m.linkname,m.uname,m.gname,m.pax_headers],ensure_ascii=False).encode()
    from installation import detector
    compressed=detector()
    totals=Counter()
    exempt={}
    counts=Counter()
    def review(group,data):
        if environment(data):counts[group+"-builder"]+=1
        for category in inspect_bytes(data):counts[group+"-"+category]+=1
    review("metadata",docker("image","inspect",ref).encode())
    review("history",docker("history","--no-trunc","--format","{{.CreatedBy}}",ref).encode())
    with tarfile.open(path) as t:
        entry,=json.load(t.extractfile("manifest.json"))
        cfg=parse(t.extractfile(entry["Config"]).read())
        history=[h["created_by"] for h in cfg["history"] if not h.get("empty_layer")]
        need(len(history)==len(entry["Layers"]),"layer map")
        for member in t:
            review("outer",header(member))
            if member.isfile() and member.name not in entry["Layers"]:
                review("archive",t.extractfile(member).read())
        need(len(entry["Layers"])>len(known),"base boundary")
        for i,layer in enumerate(entry["Layers"]):
            if i<len(known):
                need(digest_layer(t.extractfile(layer))==known[i],"base layer mismatch")
                continue
            stage=installation_stage(history[i])
            with tarfile.open(fileobj=t.extractfile(layer),mode="r|*") as content:
                for m in content:
                    parts=Path(m.name).parts
                    need(not Path(m.name).is_absolute() and not {"..",".git",".env",".work"}.intersection(parts),"unapproved path")
                    members+=1
                    if stage!="application":
                        totals[stage]+=1
                        need(not (parts and parts[0]=="app" and m.isfile()),"unexpected installation output")
                    review("name",header(m))
                    if not m.isfile() and stage!="application":
                        rows.append(snapshot(stage,i,m,header(m),b"",[],None))
                    restricted="private" in Path(m.name).name.lower()
                    if restricted and (not m.isfile() or parts[0]=="app"):counts["restricted-name"]+=1
                    if parts and parts[0]=="app":
                        need(not m.issym() and not m.islnk(),"nonpublic application path")
                        if m.isfile():
                            data=content.extractfile(m).read()
                            if compressed(m.name,data):counts["app-compressed"]+=1
                            source=Path(*parts[1:])
                            need(source.is_file() and source.read_bytes()==data,"untracked app data")
                            blob=run("git","rev-parse","HEAD:"+source.as_posix()).decode()
                            need(sha1(b"blob "+str(len(data)).encode()+b"\0"+data).hexdigest()==blob,"source differs")
                            if allow.get(str(source))==sha(data):exempt[str(source)]=blob
                            else:review("application",data)
                    elif m.isfile():
                        data=content.extractfile(m).read()
                        name=str(Path(m.name))
                        if name.endswith((".dist-info/RECORD",".dist-info/METADATA",".md5sums")) or name in ("var/lib/dpkg/status","var/lib/dpkg/status-old","var/cache/debconf/templates.dat"):
                            installed[name]=data
                        need(stage!="application","non-application outside install")
                        compression=None
                        labels=set(inspect_bytes(data))
                        if environment(data):labels.add("environment")
                        if restricted:labels.add("restricted-name")
                        if name=="var/log/apt/eipp.log.xz":
                            import lzma
                            unpack=lzma.LZMADecompressor(format=lzma.FORMAT_XZ,memlimit=256<<20)
                            payload=unpack.decompress(data,max_length=64<<20)
                            need(unpack.eof and not unpack.unused_data,"incomplete xz")
                            need(not compressed("inner",payload) and not environment(payload),"nested xz or builder")
                            compression="xz-complete"
                            labels.update(inspect_bytes(payload))
                            print("APT_INNER",sorted(labels),flush=True)
                        elif compressed(m.name,data):
                            labels.add("compressed")
                            compression="package"
                        rows.append(snapshot(stage,i,m,header(m),data,labels,compression))
                        if labels:
                            if name in flagged and flagged[name]!=sha(data):counts["overwritten-match"]+=1
                            flagged[name]=sha(data)
                            findings[name]=sorted(labels)
    variants=[n for n in flagged if n.endswith(".pyc")]
    cache_program=Path(__file__).with_name("check_cache.py").read_text()
    caches=json.loads(run("docker","run","-i","--rm","--pull=never","--network=none","--read-only",
        "--tmpfs","/tmp:rw,noexec,nosuid,nodev,size=128m","--entrypoint","/usr/local/bin/python3",ref,
        "-ISB","-c",cache_program,raw=json.dumps(variants).encode()))
    need(set(caches)==set(variants),"cache coverage")
    candidates=flagged.copy()
    for name,row in caches.items():
        if row[0]=="ok" and row[1]==flagged[name]:
            candidates.setdefault(row[2],row[3])
    proofs=wheels(base,installed,candidates)
    orphaned=[row[2] for row in caches.values() if row[0]=="ok" and row[2] not in proofs]
    get_base="""from pathlib import Path
import sys,hashlib,json
data={}
for name in json.load(sys.stdin):
    p=Path("/")/name
    if p.resolve()==p and p.is_file():
        data[name]=hashlib.sha256(p.read_bytes()).hexdigest()
print(json.dumps(data))"""
    baseline=json.loads(run("docker","run","-i","--rm","--pull=never","--network=none","--read-only",
        "--entrypoint","/usr/local/bin/python3",base,"-ISB","-c",get_base,raw=json.dumps(orphaned).encode()))
    for name in orphaned:
        if baseline.get(name)==candidates[name]:
            proofs[name]=dict(base=base,file=baseline[name])
    print("CACHE_SOURCES",dict(Counter("wheel" if "wheel" in proofs.get(row[2],{}) else
        "base-pip" if "base" in proofs.get(row[2],{}) and "/site-packages/" in row[2] else
        "base-stdlib" if "base" in proofs.get(row[2],{}) else "unknown" for row in caches.values() if row[0]=="ok")),flush=True)
    results=Counter()
    for name,row in caches.items():
        if row[0]!="ok":results[row[0]]+=1
        elif row[1]!=flagged[name]:results["layer-mismatch"]+=1
        elif proofs.get(row[2],{}).get("file")!=row[3]:results["source-not-proven"]+=1
        else:
            proofs[name]=dict(source=row[2],sourceSha256=row[3],file=row[1],optimize=row[4])
            results["verified"]+=1
    print("CACHE_COUNTS",dict(results),flush=True)
    proofs.update(debs(base,installed,flagged))
    from mail_proof import prove,templates
    proofs.update(templates(base,installed,findings,inspect_bytes))
    proofs.update(prove(base,installed,findings,inspect_bytes))
    types=Counter()
    for name in set(flagged)-set(proofs):
        ext=Path(name).suffix
        types[ext if ext in (".pyc",".py",".pem",".zip",".gz",".so",".ini",".sh",".txt",".json",".cfg",".log") else "other"]+=1
        for category in findings[name]:counts["unverified-"+category]+=1
    paths=("var/lib/dpkg/status","var/lib/dpkg/status-old","var/cache/ldconfig/aux-cache",
           "var/log/apt/eipp.log.xz","var/log/apt/history.log","var/log/apt/term.log","var/log/dpkg.log","etc/ld.so.cache",
           "var/cache/debconf/templates.dat","var/cache/debconf/config.dat","etc/ssl/certs/ca-certificates.crt",
           "usr/share/ca-certificates/mozilla","var/cache/debconf/templates.dat-old")
    for n in sorted(set(flagged)-set(proofs)):
        if not n.endswith(".pyc"):
            print("REVIEW_GROUP",n if n in paths else ("RECORD" if n.endswith(".dist-info/RECORD") else "other"),findings[n],sha(n.encode())[:16])
    print("ORIGIN_COUNTS",len(known),len(proofs),dict(sorted(types.items())),flush=True)
    need(Counter(r["stage"] for r in rows)==totals,"installation count mismatch")
    report=complete(rows,proofs,counts)
    report["expectedByStage"]=totals
    record(path.parent/"distributions.json",dict(base=base,diffIds=known,files=proofs,installation=report,
        archive=filehash(path),imageId="sha256:"+Path(entry["Config"]).name,engineId=inspect(ref)["Id"]))
    need(set(exempt)==set(allow),"public exceptions")
    record(path.parent/"public-blobs.json",exempt)
    unresolved={n:dict(categories=findings[n],sha256=flagged[n]) for n in sorted(set(flagged)-set(proofs))}
    record(path.parent/"audit.json",dict(unresolved=unresolved,archive=filehash(path),allowlist=sha(raw),members=members,
        distributions=filehash(path.parent/"distributions.json"),layers=len(entry["Layers"]),findings=dict(counts),publicBlobs=filehash(path.parent/"public-blobs.json")))
    print("LAYER_REVIEW",dict(sorted(counts.items())),flush=True)
    if counts:
        need(os.environ["PACKAGE_KIND"]=="rehearsal","publication blocked")
        record(path.parent/"DO-NOT-PUBLISH",dict(counts))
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
    run(sys.executable,"-B","tools/ci_images.py","python:3.12-slim")
    need(inspect("python:3.12-slim")["Id"]==inspect(base)["Id"],"wrong local base")
    run("docker","build","--pull=false","--platform","linux/amd64","--provenance=false","--sbom=false",
        "--build-arg","INV_RELEASE_SOURCE_SHA="+revision,"-f","deploy/Dockerfile.backend","-t",tag,".")
    identity(revision)
    docker("image","save","-o",str(tar),tag)
    tar.chmod(0o600)
    with tarfile.open(tar) as stream:
        names=stream.getnames()
        fixed=("repositories","manifest.json","index.json","oci-layout")
        print("SAVED",[x for x in fixed if x in names],len(names),sum(m.isfile() and m.name not in fixed
              and not re.fullmatch(r"blobs/sha256/[a-f0-9]{64}",m.name) for m in stream),flush=True)
    result=archive(tar,tag,revision)
    result.update(tree=tree,base=base,dockerfile=filehash(Path("deploy/Dockerfile.backend")),services=["control-plane","worker","observer"],buildSpecSha256=sha(buildspec.encode()),run=os.environ["GITHUB_RUN_ID"],attempt=1,
                  dockerImageId=check(inspect(tag),result),kind=os.environ["PACKAGE_KIND"])
    audit(tar,tag,base)
    record(out/"evidence.json",result)
    print("ARCHIVE_CHECKED",result["archive"],flush=True)
def audit_pending(out):
    audit=json.loads((out/"audit.json").read_bytes())
    return bool(audit["findings"] or audit["unresolved"] or os.path.lexists(out/"DO-NOT-PUBLISH"))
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
    need(not set(inspect_bytes(inventory.read_bytes())),"inventory content")
    need(meta["kind"]=="official" and os.environ["GITHUB_REF"]=="refs/heads/ci/codex/backend-once" and not audit_pending(out),"not release")
    audit=json.loads((out/"audit.json").read_bytes())
    need(audit["archive"]==meta["archive"] and audit["distributions"]==filehash(out/"distributions.json")
         and audit["publicBlobs"]==filehash(out/"public-blobs.json")
         and audit["allowlist"]==filehash(Path(__file__).with_name("allow.json")),"review binding")
    from installation import binding
    binding(json.loads((out/"distributions.json").read_bytes()),meta,filehash(tar))
    need(bool(audit["findings"])==(out/"DO-NOT-PUBLISH").exists(),"unclear publication hold")
    record(out/"verified.json",dict(publishable=True,workflow=os.environ["GITHUB_SHA"],audit=filehash(out/"audit.json"),archive=meta["archive"],revision=revision,tree=tree,image=ident,executable=cp,
        packages=filehash(inventory),evidence=filehash(out/"evidence.json"),run=meta["run"],attempt=1,kind=meta["kind"]))
    from publish_plain import check as review_bundle
    review_bundle(out,meta["run"],meta["kind"])
    print("BACKEND_RELOADED",meta["kind"],revision,meta["archive"],ident)
if __name__=="__main__":
    try:
        op,out,rev=sys.argv[1:]
        {"build":build,"verify":verify}[op](Path(out),rev)
    except Exception as err:
        import traceback
        if isinstance(err,sp.CalledProcessError):
            details=(err.stderr or b"").decode(errors="replace")
            print("CAUSES",[x for x in ("no space left","permission denied","not found","failed to resolve","timeout","unavailable","temporary failure","could not resolve","failed to fetch","network is unreachable","too many requests","failed to solve","not permitted","Temporary failure resolving","Could not find a version","No matching distribution","failed to authorize","429","403","502","503") if x in details])
        print("BUILD_STOP",type(err).__name__,"blocked",
              [x.lineno for x in traceback.extract_tb(err.__traceback__) if Path(x.filename).name in ("export_backend.py","receive_images.py")])
        sys.exit(1)
