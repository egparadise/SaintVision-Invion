"""Prove package provenance by matching installation records and independent downloads."""
from pathlib import Path,PurePosixPath
import base64,csv,hashlib,io,json,re,subprocess as sp,tarfile,tempfile,zipfile
from receive_images import need,sha,docker,inspect

def base_layers(base):
    docker("pull","--platform","linux/amd64",base)
    row=inspect(base)
    need(base in [d.removeprefix("docker.io/").removeprefix("library/") for d in row["RepoDigests"]],"base source")
    return row["RootFS"]["Layers"]

def digest_layer(stream):
    import gzip
    magic=stream.read(2)
    stream.seek(0)
    raw=gzip.GzipFile(fileobj=stream) if magic==b"\x1f\x8b" else stream
    return "sha256:"+hashlib.file_digest(raw,"sha256").hexdigest()

def records(content):
    # Only files flagged for review can receive a package exemption.
    files={}
    for name,data in content.items():
        if name.endswith(".dist-info/RECORD"):
            for rel,ref,size in csv.reader(io.StringIO(data.decode())):
                if not ref.startswith("sha256=") or not size.isdecimal() or ".." in PurePosixPath(rel).parts:continue
                h=base64.urlsafe_b64decode(ref[7:]+"==").hex()
                files[str(PurePosixPath(name).parent.parent/rel)]=(name,h,int(size))
    return files

def wheels(base,installed,flagged):
    index=records(installed)
    todo={}
    for file,hashval in flagged.items():
        if file not in index:continue
        rec,expected,size=index[file]
        if hashval!=expected:continue
        info=installed.get(rec[:-6]+"METADATA",b"")
        name=re.search(rb"(?m)^Name: ([A-Za-z0-9._-]+)$",info)
        version=re.search(rb"(?m)^Version: ([A-Za-z0-9.+!_-]+)$",info)
        if not name or not version:continue
        spec=(name[1]+b"=="+version[1]).decode()
        todo.setdefault(spec,[]).append((file,rec,expected,size))
    evidence={}
    if not todo:return evidence
    with tempfile.TemporaryDirectory() as td:
        docker("run","--rm","--mount","type=bind,src="+td+",dst=/wheels",base,
               "python","-Im","pip","--isolated","download","--disable-pip-version-check",
               "--index-url","https://pypi.org/simple","--no-cache-dir","--only-binary=:all:",
               "--no-deps","--dest","/wheels",*sorted(todo))
        for wheel in Path(td).glob("*.whl"):
            with zipfile.ZipFile(wheel) as z:
                names=set(z.namelist())
                need(len(names)==len(z.namelist()),"duplicate wheel file")
                for spec,items in todo.items():
                    for file,rec,h,size in items:
                        prefix=PurePosixPath(rec).parent.parent
                        path=str(PurePosixPath(file).relative_to(prefix))
                        original=str(PurePosixPath(rec).relative_to(prefix))
                        if original not in names or path not in names:continue
                        metadata=z.read(original[:-6]+"METADATA")
                        name=re.search(rb"(?m)^Name: ([A-Za-z0-9._-]+)$",metadata)
                        version=re.search(rb"(?m)^Version: ([A-Za-z0-9.+!_-]+)$",metadata)
                        pkg,ver=spec.split("==")
                        def norm(text):return re.sub("[-_.]+","-",text).lower()
                        if not name or not version or norm(name[1].decode())!=norm(pkg) or version[1].decode()!=ver:continue
                        raw=z.read(path)
                        if len(raw)!=size or sha(raw)!=h:continue
                        record=records({rec:z.read(original)})
                        if record.get(file)!=(rec,h,size):continue
                        evidence[file]=dict(package=spec,record=sha(installed[rec]),wheel=sha(wheel.read_bytes()),originalRecord=sha(z.read(original)),file=h)
    return evidence

def debs(base,installed,flagged):
    table={}
    for row in installed.get("var/lib/dpkg/status",b"").split(b"\n\n"):
        vals=dict(item.split(b": ",1) for item in row.splitlines() if not item.startswith(b" ") and b": " in item)
        if not {b"Package",b"Version"}.issubset(vals):continue
        name=vals[b"Package"].decode()
        spec=name+"="+vals[b"Version"].decode()
        need(re.fullmatch(r"[a-z0-9][a-z0-9.+-]*=[A-Za-z0-9.+:~-]+",spec),"apt package")
        if vals.get(b"Status")==b"install ok installed" and vals.get(b"Architecture") in (b"amd64",b"all"):
            table[name]=(spec,vals[b"Architecture"].decode())
    todo={}
    for rec,data in installed.items():
        if not rec.endswith(".md5sums"):continue
        pkg=Path(rec).name[:-8].split(":")[0]
        if pkg not in table:continue
        spec,arch=table[pkg]
        if rec not in ("var/lib/dpkg/info/"+pkg+".md5sums","var/lib/dpkg/info/"+pkg+":"+arch+".md5sums"):continue
        for line in data.decode().splitlines():
            md,sep,name=line.partition("  ")
            if sep and name in flagged:todo.setdefault(spec,{})[name]=(rec,md)
    if not todo:return {}
    script="""set -eu
cd /tmp
apt-get update >&2
apt-get download "$@" >&2
for archive in ./*.deb; do
  name=$(dpkg-deb -f "$archive" Package)
  version=$(dpkg-deb -f "$archive" Version)
  arch=$(dpkg-deb -f "$archive" Architecture)
  printf 'Package %s %s=%s ' "$arch" "$name" "$version"
  sha256sum < "$archive"
  dpkg-deb --fsys-tarfile "$archive" | python -Ic 'import hashlib,sys,tarfile,json
for t in [tarfile.open(fileobj=sys.stdin.buffer,mode="r|")]:
 for m in t:
  if m.isfile():
   b=t.extractfile(m).read()
   print(json.dumps([m.name.removeprefix("./"),hashlib.sha256(b).hexdigest(),hashlib.md5(b,usedforsecurity=False).hexdigest()]))'
done"""
    out=docker("run","--rm",base,"sh","-ec",script,"packages",*sorted(todo))
    proof={}
    for line in out.splitlines():
        if line.startswith("Package "):
            _,arch,spec,pin,_=line.split()
            need(table[spec.split("=")[0]]==(spec,arch),"deb architecture")
            need(spec in todo and re.fullmatch("[a-f0-9]{64}",pin),"downloaded deb")
            continue
        name,digest,md=json.loads(line)
        if name in todo[spec]:
            rec,expected=todo[spec][name]
            if md==expected and digest==flagged[name]:
                proof[name]=dict(package=spec,architecture=arch,record=sha(installed[rec]),deb=pin,file=digest)
    return proof
