import os,subprocess as sp,re
from pathlib import Path
def need(ok):
    if not ok:raise ValueError("GPG transport refused")
def home(p):
    p=Path(p).resolve(strict=True)
    return "/"+p.drive[0].lower()+p.as_posix()[2:] if os.name=="nt" else str(p)
def args(binary,d):
    return [binary,"--no-options","--homedir",home(d),"--batch","--no-tty","--no-auto-key-retrieve"]
def import_public(binary,d,data,fpr):
    need(re.fullmatch("[0-9A-F]{40}",fpr) and data.startswith(b"-----BEGIN PGP PUBLIC KEY BLOCK-----") and data.count(b"-----BEGIN")==1)
    base=args(binary,d)
    rows=sp.check_output(base+["--with-colons","--show-keys"],input=data,stderr=sp.DEVNULL).decode().splitlines()
    need([r.split(":")[0] for r in rows if r.startswith(("pub:","sec:","sub:","ssb:"))]==["pub"])
    need([r.split(":")[9] for r in rows if r.startswith("fpr:")]==[fpr])
    pub=next(r.split(":") for r in rows if r.startswith("pub:"))
    need(pub[3]=="1" and int(pub[2])>=3072 and "e" in pub[11])
    sp.run(base+["--import"],input=data,check=True,capture_output=True)
def encrypt(binary,d,fpr):
    need(re.fullmatch("[0-9A-F]{40}",fpr))
    return args(binary,d)+["--no-encrypt-to","--trust-model","always","--cipher-algo","AES256","--force-aead","--aead-algo","OCB","--compress-algo","none","--recipient",fpr+"!","--output","-","--encrypt"]
def packets(path,fpr):
    with path.open("rb") as f:
        size=os.fstat(f.fileno()).st_size
        def num(n):
            b=f.read(n)
            need(len(b)==n)
            return int.from_bytes(b,"big")
        def length():
            v=num(1)
            if v<192:return v,False
            if v<224:return (v-192)*256+num(1)+192,False
            if v==255:return num(4),False
            return 1<<(v&31),True
        tag=num(1)
        need(tag in (0x84,0x85,0x86,0xc1))
        n,part=length() if tag==0xc1 else (num(1<<(tag&3)),False)
        need(not part and 12<n<2048 and num(1)==3)
        kid=num(8)
        need(kid!=0 and kid==int(fpr[-16:],16) and num(1)==1)
        f.seek(n-10,1)
        need(num(1)==0xd4)
        n,part=length()
        need(n>3 and num(3)==0x010902)
        f.seek(n-3,1)
        while part:
            n,part=length()
            f.seek(n,1)
        need(f.tell()==size)
def decrypt(binary,d,fpr,path,out):
    packets(path,fpr)
    with path.open("rb") as src:
        r=sp.run(args(binary,d)+["--status-fd","2","--output","-","--decrypt"],stdin=src,stdout=out,stderr=sp.PIPE,timeout=900)
    need(r.returncode==0)
    rows=[line[9:].split() for line in r.stderr.decode(errors="replace").splitlines() if line.startswith("[GNUPG:] ")]
    def one(tag):
        vals=[r[1:] for r in rows if r[0]==tag]
        need(len(vals)==1)
        return vals[0]
    need(one("DECRYPTION_KEY")[:2]==[fpr,fpr] and one("ENC_TO")[0]==fpr[-16:])
    need(one("DECRYPTION_INFO")==["0","9","2"] and one("GOODMDC")==[] and one("DECRYPTION_OKAY")==[])
