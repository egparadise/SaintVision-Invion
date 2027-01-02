"""Bind every mail-bearing dpkg status line to base image or signed repository package metadata."""
from receive_images import docker,sha,need
import re,json,base64
def records(data):
    for row in data.strip(b"\n").split(b"\n\n"):
        fields={}
        for line in row.split(b"\n"):
            if line.startswith(b" "):
                fields[key]+=b"\n"+line
                continue
            key,sep,value=line.partition(b":")
            need(sep and key not in fields,"dpkg record")
            fields[key]=value
        pkg,version,arch=[fields[k].strip().decode("ascii") for k in (b"Package",b"Version",b"Architecture")]
        need(re.fullmatch(r"[a-z0-9][a-z0-9.+-]*",pkg) and re.fullmatch(r"[A-Za-z0-9.+:~-]+",version) and arch in ("amd64","all"),"dpkg identity")
        yield (pkg,version,arch),fields
def prove(base,installed,findings,scan):
    sources={}
    for name in ("var/lib/dpkg/status","var/lib/dpkg/status-old"):
        if findings.get(name)==["mail"]:sources[name]=installed[name]
    if not sources:return {}
    baseline=docker("run","--rm","--network=none","--read-only","--entrypoint","cat",base,"/var/lib/dpkg/status").encode()
    origin={key:(fields,base) for key,fields in records(baseline)}
    pending=set()
    checks={}
    for name,data in sources.items():
        checks[name]=[]
        for package,fields in records(data):
            for key,value in fields.items():
                if "mail" not in scan(key+b":"+value):continue
                if origin.get(package,({},None))[0].get(key)!=value:pending.add(package)
                checks[name].append((package,key,value))
        need(checks[name],"mail without proof")
    if pending:
        script="""set -eu
cd /tmp
apt-get update >&2
apt-get download "$@" >&2
for f in ./*.deb; do
 sha256sum < "$f"
 dpkg-deb --ctrl-tarfile "$f" | tar -xOf - ./control | base64 -w0
 echo
done"""
        out=docker("run","--rm",base,"sh","-ec",script,"deb",*sorted(p+"="+v for p,v,a in pending)).splitlines()
        need(len(out)==2*len(pending),"deb count")
        for i in range(0,len(out),2):
            digest=out[i].split()[0]
            need(re.fullmatch("[a-f0-9]{64}",digest),"deb digest")
            (key,fields),=records(base64.b64decode(out[i+1],validate=True))
            need(key in pending,"package mismatch")
            pending.remove(key)
            origin[key]=(fields,digest)
    result={}
    for name,rows in checks.items():
        evidence=[]
        for package,key,value in rows:
            fields,ref=origin[package]
            need(fields.get(key)==value,"unmatched status field")
            evidence.append([package,key.decode("ascii"),sha(value),ref])
        result[name]=dict(file=sha(sources[name]),verifiedFields=evidence)
        print("STATUS_FIELDS",name,len(rows),sha(sources[name]),flush=True)
    return result

def fields(data,scan):
    result={}
    for paragraph in data.strip(b"\n").split(b"\n\n"):
        current={}
        for line in paragraph.split(b"\n"):
            if line.startswith((b" ",b"\t")):
                current[key]+=b"\n"+line
                continue
            key,sep,value=line.partition(b":")
            need(sep and key not in current,"debconf field")
            current[key]=value
        name=current[b"Name"]
        for field,value in current.items():
            if "mail" not in scan(field+b":"+value):continue
            need((name,field) not in result,"debconf duplicate")
            result[name,field]=value
    return result
def templates(base,installed,findings,scan):
    path="var/cache/debconf/templates.dat"
    if findings.get(path)!=["mail"]:return {}
    raw=installed[path]
    known=fields(docker("run","--rm","--network=none","--read-only","--entrypoint","cat",base,"/"+path).encode(),scan)
    rows=fields(raw,scan)
    need(rows and all(known.get(key)==v for key,v in rows.items()),"template origin")
    print("BASE_TEMPLATE_FIELDS",len(rows),sha(raw),flush=True)
    return {path:dict(fieldBase=base,file=sha(raw),verifiedFields=[[sha(n),sha(k),sha(v)] for (n,k),v in rows.items()])}
