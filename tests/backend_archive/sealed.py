"""Single-recipient transport. No key material or plaintext filenames in process output."""
from pathlib import Path
from transport import encrypt,decrypt,packets
import hashlib,json,os,re,shutil,stat,subprocess as sp,tarfile,tempfile

NAMES=("backend.tar","evidence.json","verified.json","packages.json","audit.json","distributions.json","public-blobs.json","allow.json")
CIPHER="backend.bundle.gpg"
def need(condition):
    if not condition:raise ValueError("transport check failed")
def pin(p):
    st=p.lstat()
    need(stat.S_ISREG(st.st_mode) and st.st_nlink==1 and p.resolve(strict=True)==p)
    h=hashlib.sha256()
    with p.open("rb") as f:
        for chunk in iter(lambda:f.read(1<<20),b""):h.update(chunk)
    return h.hexdigest()
def digest(b):return hashlib.sha256(b).hexdigest()
def encode(data):return json.dumps(data,sort_keys=True,separators=(",",":")).encode()
def read(p):
    def strict(pairs):
        result=dict(pairs)
        need(len(pairs)==len(result))
        return result
    return json.loads(p.read_bytes(),object_pairs_hook=strict)
def inspect(root,identity):
    items={n:dict(sha256=pin(root/n),size=(root/n).stat().st_size) for n in NAMES}
    need(all(0<m["size"]<=(4<<30 if n=="backend.tar" else 64<<20) for n,m in items.items()))
    e,v,p,a=[read(root/n) for n in NAMES[1:5]]
    for key in ("revision","tree","run","attempt","kind"):
        need(identity[key]==e[key]==v[key])
    need(identity["attempt"]==1 and type(identity["attempt"]) is int)
    need(e["archive"]==v["archive"]==p["archive"]==a["archive"]==items["backend.tar"]["sha256"])
    for doc,field,name in [(v,"evidence","evidence.json"),(v,"packages","packages.json"),(v,"audit","audit.json"),
                           (a,"distributions","distributions.json"),(a,"allowlist","allow.json"),(a,"publicBlobs","public-blobs.json")]:
        need(doc[field]==items[name]["sha256"])
    need(v["image"] in (e["imageId"],e["manifest"]) and e["dockerImageId"] in (e["imageId"],e["manifest"]))
    return items
def seal(root,dest,identity,recipient,binary,home):
    need(identity["recipient"]==recipient and identity["gpg"]==pin(binary))
    need(identity["kind"]=="synthetic" and os.environ.get("RUNNER_ENVIRONMENT")=="github-hosted")
    need(not os.path.lexists(dest))
    items=inspect(root,identity)
    with tempfile.TemporaryDirectory(dir=dest.parent) as temp:
        staging=Path(temp)/"finished"
        staging.mkdir(mode=0o700)
        cipher=staging/CIPHER
        with cipher.open("xb") as out,sp.Popen(encrypt(binary,home,recipient),stdin=sp.PIPE,stdout=out,stderr=sp.DEVNULL) as proc:
            with proc.stdin,tarfile.open(fileobj=proc.stdin,mode="w|",format=tarfile.USTAR_FORMAT) as t:
                for n in NAMES:
                    info=tarfile.TarInfo(n)
                    info.mode=0o600
                    info.size=items[n]["size"]
                    with (root/n).open("rb") as src:t.addfile(info,src)
            need(proc.wait(timeout=300)==0)
            out.flush()
            os.fsync(out.fileno())
        need(items==inspect(root,identity))
        packets(cipher,recipient)
        authority=dict(identity=identity,files=items,cipher=pin(cipher))
        (staging/(CIPHER+".sha256")).write_bytes((authority["cipher"]+"  "+CIPHER+"\n").encode())
        need(set(x.name for x in staging.iterdir())=={CIPHER,CIPHER+".sha256"})
        need(not os.path.lexists(dest))
        staging.rename(dest)
    return authority
def receive(cipher,dest,authority,expected,key,binary,binary_sha):
    need(authority["identity"]==expected and set(authority["files"])==set(NAMES))
    need(authority["cipher"]==pin(cipher) and pin(binary)==binary_sha)
    need(not os.path.lexists(dest))
    with tempfile.TemporaryDirectory(dir=dest.parent) as temp:
        safe=Path(temp)/"checked"
        safe.mkdir(mode=0o700)
        raw=Path(temp)/"plain"
        with raw.open("xb") as out:
            decrypt(binary,key,expected["recipient"],cipher,out)
        with tarfile.open(raw,"r:") as t:
            for n in NAMES:
                m=t.next()
                need(m and m.name==n and m.type==tarfile.REGTYPE and not m.linkname and not m.pax_headers)
                meta=authority["files"][n]
                need(m.size==meta["size"] and 0<m.size<=(4<<30 if n=="backend.tar" else 64<<20))
                with (safe/n).open("xb") as out:shutil.copyfileobj(t.extractfile(m),out)
                need(pin(safe/n)==meta["sha256"])
            end=t.offset
            need(t.next() is None)
        with raw.open("rb") as stream:
            stream.seek(end)
            tail=stream.read(20481)
            need(1024<=len(tail)<=20480 and not tail.strip(b"\0"))
        need(inspect(safe,expected)==authority["files"] and not os.path.lexists(dest))
        safe.rename(dest)
