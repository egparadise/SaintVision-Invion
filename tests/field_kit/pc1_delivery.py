import hashlib, os, re, stat, sys, json, shutil
from pathlib import Path
from hashlib import sha256

def need(ok, name):
    if not ok:
        raise SystemExit("STOP: " + str(name))

def safe(name):
    need(all(re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9._+-]*", x) for x in name.split("/")), name)
    return name

def readfile(p):
    s = p.lstat()
    need(stat.S_ISREG(s.st_mode) and s.st_nlink == 1 and not getattr(s, "st_file_attributes", 0) & 1024, p.name)
    return p.open("rb")

def digest(f, size=None):
    h = sha256()
    while size is None or size:
        b = f.read(min(size, 1048576) if size is not None else 1048576)
        if not b:
            break
        h.update(b)
        if size is not None:
            size -= len(b)
    need(not size, "short file")
    return h.hexdigest()

def tree(top, names):
    expect = set(names)
    for n in names:
        expect.update(str(x).replace("\\", "/") for x in Path(n).parents if str(x) != ".")
    def walk(d):
        need(not d.is_symlink() and d.is_dir() and not getattr(d.lstat(),"st_file_attributes",0) & 1024, d.name)
        for p in d.iterdir():
            name = p.relative_to(top).as_posix()
            need(name in expect, name)
            if name in names:
                readfile(p).close()
            else:
                walk(p)
    walk(top)

RECEIVER = "import hashlib, os, re, stat, sys, json, shutil\nfrom pathlib import Path\nfrom hashlib import sha256\n\ndef need(ok, name):\n    if not ok:\n        raise SystemExit(\"STOP: \" + str(name))\n\ndef safe(name):\n    need(all(re.fullmatch(r\"[a-zA-Z0-9][a-zA-Z0-9._+-]*\", x) for x in name.split(\"/\")), name)\n    return name\n\ndef readfile(p):\n    s = p.lstat()\n    need(stat.S_ISREG(s.st_mode) and s.st_nlink == 1 and not getattr(s, \"st_file_attributes\", 0) & 1024, p.name)\n    return p.open(\"rb\")\n\ndef digest(f, size=None):\n    h = sha256()\n    while size is None or size:\n        b = f.read(min(size, 1048576) if size is not None else 1048576)\n        if not b:\n            break\n        h.update(b)\n        if size is not None:\n            size -= len(b)\n    need(not size, \"short file\")\n    return h.hexdigest()\n\ndef tree(top, names):\n    expect = set(names)\n    for n in names:\n        expect.update(str(x).replace(\"\\\\\", \"/\") for x in Path(n).parents if str(x) != \".\")\n    def walk(d):\n        need(not d.is_symlink() and d.is_dir() and not getattr(d.lstat(),\"st_file_attributes\",0) & 1024, d.name)\n        for p in d.iterdir():\n            name = p.relative_to(top).as_posix()\n            need(name in expect, name)\n            if name in names:\n                readfile(p).close()\n            else:\n                walk(p)\n    walk(top)\ndef receive():\n    import fcntl\n    os.umask(0o077)\n    src = sys.stdin.buffer\n    raw = src.readline(1048577)\n    need(len(raw) <= 1048576 and raw.endswith(b\"\\n\"), \"list\")\n    entries = json.loads(raw)\n    pin = sha256(raw).hexdigest()\n    folder = Path.home() / (\"sv-in-\" + pin)\n    need(os.geteuid() != 0 and not Path.home().is_symlink(), \"account\")\n    need(shutil.disk_usage(Path.home()).free >= sum(row[1] for row in entries) + 67108864 or folder.exists(), \"space\")\n    folder.mkdir(mode=0o700, exist_ok=True)\n    def own(p, mode):\n        s = p.lstat()\n        need(s.st_uid == os.getuid() and s.st_mode == mode, p.name)\n    own(folder,stat.S_IFDIR | 0o700)\n    lock = os.open(folder, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)\n    fcntl.flock(lock,fcntl.LOCK_EX | fcntl.LOCK_NB)\n    names = {safe(n) for n,_,_ in entries}\n    need(len(names)==len(entries) and \"LIST\" not in names,\"names\")\n    tree(folder,names | {\"LIST\"})\n    state = []\n    for n,size,h in entries:\n        p = folder / n\n        offset = 0\n        prefix = sha256().hexdigest()\n        if p.exists():\n            own(p, stat.S_IFREG | 0o600)\n            with readfile(p) as f:\n                offset = os.fstat(f.fileno()).st_size\n                need(offset <= size, n)\n                prefix = digest(f)\n        state.append([offset,prefix])\n    free = shutil.disk_usage(folder).free\n    remaining = sum(row[1]-part[0] for row,part in zip(entries,state))\n    print(json.dumps([free,remaining,state]),flush=True)\n    need(free >= remaining + 67108864 and src.readline() == b\"SEND\\n\",\"space/approval\")\n    for (n,size,h),(offset,prefix) in zip(entries,state):\n        p = folder / n\n        p.parent.mkdir(mode=0o700,parents=True,exist_ok=True)\n        own(p.parent,stat.S_IFDIR | 0o700)\n        flags = os.O_WRONLY|os.O_NOFOLLOW|os.O_APPEND\n        if not p.exists():\n            flags |= os.O_CREAT|os.O_EXCL\n        with os.fdopen(os.open(p,flags,0o600),\"ab\") as dst:\n            s = os.fstat(dst.fileno())\n            need(stat.S_ISREG(s.st_mode) and s.st_nlink==1 and s.st_size==offset,n)\n            left = size-offset\n            while left:\n                b = src.read(min(left,1048576))\n                need(b,n)\n                dst.write(b)\n                left -= len(b)\n            dst.flush()\n            os.fsync(dst.fileno())\n        with readfile(p) as f:\n            need(digest(f)==h,n)\n    need(src.read(1)==b\"\", \"trailing\")\n    target = folder / \"LIST\"\n    if not target.exists():\n        import tempfile\n        import ctypes\n        with tempfile.TemporaryDirectory(dir=folder.parent) as scratch:\n            q=Path(scratch)/\"LIST\"\n            with q.open(\"xb\") as t:\n                t.write(raw)\n                t.flush()\n                os.fsync(t.fileno())\n            need(ctypes.CDLL(None).renameat2(-100,os.fsencode(q),-100,os.fsencode(target),1)==0,\"LIST publish\")\n            os.fsync(lock)\n            os.fsync(os.open(scratch,os.O_RDONLY|os.O_DIRECTORY))\n    with readfile(target) as f:\n        need(f.read()==raw,\"LIST\")\n    os.fsync(lock)\n    print(\"RECEIVED\",pin,flush=True)\nreceive()\n"
PINS = {"access":"8b3b7967d5a888a973f27869f3804fdeaa6e4490dddf5180fa38fbf166fe5ea7","revision":"825de23c349467ee959921bf426ded0194bdb7a8","image":"519abae540669fec059a707c9c8777c157b38ee14f60ea33806451bc0f43c0f9","workload":"addd4ad798f79ec2a81171b91943d2b773ef6f5cb5e16f36b27d813305e2ffa9"}
def prepare(paths, pins, work):
    kit, wheels, renewal, images, access, guide = map(Path,paths)
    files = {}
    def add(p,name,want,small=False):
        safe(name)
        need(name not in files and re.fullmatch("[0-9a-f]{64}", want),name)
        q = work/name
        q.parent.mkdir(parents=True,exist_ok=True)
        with readfile(p) as f, q.open("xb") as out:
            shutil.copyfileobj(f,out,1048576)
        size = q.stat().st_size
        with q.open("rb") as f:
            need(size and (not small or size<=4194304) and digest(f)==want,name)
        files[name]=[name,size,want]
        return q
    def group(top,prefix,pin,kind):
        raw = add(top/"SHA256SUMS",prefix+"/SHA256SUMS",pin,True).read_bytes()
        items = []
        for line in raw.decode().splitlines():
            m = re.fullmatch(r"([a-f0-9]{64})  ([a-zA-Z0-9][a-zA-Z0-9_.+-]*)",line)
            need(m, prefix)
            h,n = m.groups()
            need(kind!="wheel" or n.endswith(".whl"),n)
            add(top/n,prefix+"/"+n,h,kind!="wheel")
            items.append(n)
        need(items,prefix)
        if kind=="wheel":
            need(raw==b"".join((files[prefix+"/"+n][2]+"  "+n+"\n").encode() for n in sorted(items)),prefix)
        if kind!="kit":
            tree(top,set(items)|{"SHA256SUMS"})
        return len(items)
    data = add(kit/"sv-tools.list","kit/sv-tools.list",pins["kit"],True)
    for row in data.read_text(encoding="utf8").splitlines():
        pcs,stage,mode,h,n,place = row.split(" ")
        if "1" not in pcs or stage not in ("F","S","R"):
            continue
        safe(n)
        if stage=="S":
            need(n=="ac12/SHA256SUMS" and group(kit/"ac12","kit/ac12",h,"kit")==7,n)
        else:
            add(kit/n,"kit/"+n,h,True)
    need(len(files)==21,"kit")
    group(wheels,"wheels",pins["wheels"],"wheel")
    need(group(access,"sv-access",pins["access"],"access")==18,"access")
    add(renewal,"renewal/normal.tar",pins["renewal"])
    tree(images,{"approval.json","node-image.tar","workload-image.tar"})
    obj = json.loads(add(images/"approval.json","images/approval.json",pins["approval"],True).read_bytes())
    need(set(obj)=={"revision","tree","node"} and obj["revision"]==pins["revision"],"approval.json")
    node = obj["node"]
    need(set(node)=={"revision","tag","platform","archive","imageId","manifest"} and node["revision"]==obj["revision"] and node["platform"]=="linux/amd64" and node["archive"]==pins["image"],"node")
    add(images/"node-image.tar","images/node-image.tar",pins["image"])
    add(images/"workload-image.tar","images/workload-image.tar",pins["workload"])
    group(guide,"guide",pins["guide"],"guide")
    need("guide/INDEX.txt" in files,"guide")
    return [files[n] for n in sorted(files)]

def send(cmd,work,entries,rate,confirm):
    import subprocess, math
    raw = (json.dumps(entries,separators=(",",":"))+"\n").encode()
    need(0 < len(raw) <= 1048576 and 0 < rate <= 1000000,"list/rate")
    pin = sha256(raw).hexdigest()
    total = sum(t[1] for t in entries)
    print("LIST_SHA",pin,"FILES",len(entries),"BYTES",total,"MINUTES_EST",math.ceil(total*8/1000000/rate/60))
    with subprocess.Popen(cmd,stdin=subprocess.PIPE,stdout=subprocess.PIPE) as p:
        try:
            p.stdin.write(raw)
            p.stdin.flush()
            free,left,state = json.loads(p.stdout.readline())
            need(len(state)==len(entries),"state")
            print("FREE",free,"REMAINING",left,"RESERVE",67108864)
            need(left==sum(t[1]-s[0] for t,s in zip(entries,state)) and free>=left+67108864,"space")
            for (n,size,h),(offset,prefix) in zip(entries,state):
                with readfile(work/n) as f:
                    need(0<=offset<=size and digest(f,offset)==prefix,n)
            need(confirm("SEND: ")=="SEND","cancel")
            p.stdin.write(b"SEND\n")
            for (n,size,h),(offset,_) in zip(entries,state):
                with readfile(work/n) as f:
                    f.seek(offset)
                    shutil.copyfileobj(f,p.stdin,1048576)
            p.stdin.close()
            need(p.stdout.readline().strip()==("RECEIVED "+pin).encode() and p.wait(timeout=30)==0,"receipt")
        finally:
            if p.poll() is None:
                p.kill()
    print("PC1_SENT",pin)

def public_keys(folder,owner,oldfp,spki,work,confirm):
    import base64
    names={"agent-old.pub","agent-read.pub","relay.pub","bootstrap.pub","bootstrap.spki-sha256"}
    need(owner in ("yes","no"),"owner")
    if owner=="yes":
        names.add("owner.pub")
    tree(folder,names)
    rows=[]
    seen=set()
    for n in sorted(names):
        with readfile(folder/n) as f:
            raw=f.read(4097)
        need(0<len(raw)<=4096,n)
        if n=="bootstrap.spki-sha256":
            need(raw.strip()==spki.encode(),n)
        elif n=="bootstrap.pub":
            m=re.fullmatch(rb"-----BEGIN PUBLIC KEY-----\r?\n([A-Za-z0-9+/=\r\n]+)-----END PUBLIC KEY-----\s*",raw)
            need(m,n)
            der=base64.b64decode(b"".join(m[1].split()),validate=True)
            need(sha256(der).hexdigest()==spki and len(der)==44 and der[:12]==bytes.fromhex("302a300506032b6570032100"),n)
        else:
            m=re.fullmatch(rb"ssh-ed25519 ([A-Za-z0-9+/]{68})(?: [^\r\n]*)?(?:\r?\n)?",raw)
            need(m,n)
            blob=base64.b64decode(m[1],validate=True)
            need(blob.startswith(b"\0\0\0\x0bssh-ed25519\0\0\0\x20") and blob not in seen,n)
            seen.add(blob)
            fp="SHA256:"+base64.b64encode(sha256(blob).digest()).decode().rstrip("=")
            need((oldfp if n=="agent-old.pub" else confirm(n+" SHA256: "))==fp,n)
            raw=b"ssh-ed25519 "+m[1]+b"\n"
        (work/n).write_bytes(raw)
        rows.append([n,len(raw),sha256(raw).hexdigest()])
    return rows

def main():
    import subprocess,ipaddress,tempfile,shlex
    user,addr,key,known,fp,rate,wheel,approval,renewal,*paths = sys.argv[1:]
    need(re.fullmatch("[a-z_][a-z0-9_-]*",user) and str(ipaddress.IPv4Address(addr))==addr,"endpoint")
    need(all(Path(x).is_absolute() and Path(x).is_file() for x in (key,known)),"files")
    ssh = Path(os.environ["SystemRoot"])/"System32/OpenSSH"
    host = subprocess.check_output([ssh/"ssh-keygen.exe","-F",addr,"-f",known],text=True)
    keys = [l.split()[2] for l in host.splitlines() if not l.startswith("#") and l.split()[1]=="ssh-ed25519"]
    import base64
    need(len(keys)==1 and "SHA256:"+base64.b64encode(sha256(base64.b64decode(keys[0],validate=True)).digest()).decode().rstrip("=")==fp,"host")
    with tempfile.TemporaryDirectory() as tmp:
        work = Path(tmp)
        if wheel=="keys":
            entries = public_keys(Path(paths[0]),approval,renewal,paths[1],work,input)
        else:
            kitpin,guidepin,*folders = paths
            entries = prepare(folders,dict(PINS,kit=kitpin,guide=guidepin,wheels=wheel,approval=approval,renewal=renewal),work)
        (work/"host").write_text(addr+" ssh-ed25519 "+keys[0]+"\n",encoding="ascii")
        os.chdir(work)
        opts = "IdentitiesOnly=yes IdentityAgent=none BatchMode=yes PreferredAuthentications=publickey StrictHostKeyChecking=yes UserKnownHostsFile=host GlobalKnownHostsFile=none HostKeyAlgorithms=ssh-ed25519 UpdateHostKeys=no ConnectTimeout=10 ServerAliveInterval=15 ServerAliveCountMax=3 ClearAllForwardings=yes ControlMaster=no"
        cmd = [ssh/"ssh.exe","-T","-F","none","-i",key,*("-o"+o for o in opts.split()),user+"@"+addr,"/usr/bin/python3 -ISB -c "+shlex.quote(RECEIVER)]
        try:
            send(cmd,work,entries,float(rate),input)
        finally:
            os.chdir(work.parent)
if __name__=="__main__":
    main()
