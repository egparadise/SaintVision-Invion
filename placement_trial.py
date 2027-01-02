"""Exercise the pasted sender blocks with the disposable SSH trial's actual paths."""
from pathlib import Path
from base64 import b64encode,b64decode
from hashlib import sha256
import json,re
from cryptography.hazmat.primitives import serialization as ser

blocks=json.loads(Path("public_consumers.json").read_text("utf8"))
blocks.update(re.findall(r"### NB-(36[0-3])\n.*?\x60{3}(?:bash|powershell)\n(.*?)\n\x60{3}",Path("public-send.md").read_text("utf8"),re.S))
assert len(blocks)==9
base="/etc/saintvision/handover"
gw=base+"/gateway"
def fill(n,**values):
    body=blocks[n]
    for key,val in values.items():
        body,count=re.subn(r"(?m)^(\$?"+key+r" *= *)'<[^>]+>'$",lambda m:m[1]+"'"+val+"'",body)
        assert count==1,(n,key)
    assert not re.search(r"(?m)^\$?\w+ *= *'<[^>]+>'",body)
    return body

def bash(at,slot,n,tty=False,cut=None,**values):
    script=blocks["t0"]+"\nPYTHON_BIN=/opt/saintvision/venv/bin/python\n"+fill(n,**values)+"\n"
    if cut:
        point = "            if rename(" if cut=="before" else "        finally:"
        assert script.count(point)==1
        script=script.replace(point,"            os._exit(77)\n"+point)
        script+="echo CUT_RC=$?\n"
    if tty:
        encoded=b64encode(script.encode()).decode()
        script=(f"umask 077; echo {encoded} | base64 -d >/root/pub.sh\n"
                "{ sleep 0.5; printf 'temporary test passphrase\\ntemporary test passphrase\\n'; } | timeout 20 script -qefc 'bash /root/pub.sh' /dev/null")
    return at(slot,script)
def must(out,marker):
    if marker not in out:
        raise AssertionError((marker,[line[:120] for line in out.splitlines() if "Error" in line or "중단" in line or "No such" in line]))
def pin(raw):
    key=ser.load_pem_public_key(raw)
    return sha256(key.public_bytes(ser.Encoding.DER,ser.PublicFormat.SubjectPublicKeyInfo)).hexdigest()
def fetch(at,slot,path):
    return b64decode(at(slot,"base64 -w0 "+path).strip(),validate=True)
def interrupted(at,slot,n,first,**values):
    for cut in ("before","after"):
        out=bash(at,slot,n,cut=cut,**values)
        must(out,"CUT_RC=77")
        assert "PUBLIC_READY" not in out
        if cut=="before":
            assert not at(slot,f"test ! -e {first} || echo bad")
        else:
            assert at(slot,f"stat -c %h:%a:%u {first}").strip()=="1:600:0"
        print("PUBLIC interruption",n,cut,flush=True)

def request(at):
    path="/etc/saintvision/gateway-s3"
    out=bash(at,"node3","188c",STEP="request",NEW=path,**dict.fromkeys("ENV_FILE IMAGE CERT CA CERT_SHA256 CA_SHA256".split(),"none"))
    raw=fetch(at,"node3",path+"/request.csr")
    h=sha256(raw).hexdigest()
    must(out,"REQUEST_SHA256="+h)
    assert "PUBLIC_READY" not in bash(at,"node3","360",NEW=path,REQUEST_SHA256="0"*64)
    interrupted(at,"node3","360",gw+"/request.csr",NEW=path,REQUEST_SHA256=h)
    for _ in range(2):
        out=bash(at,"node3","360",NEW=path,REQUEST_SHA256=h)
        must(out,"PUBLIC_READY 360")
        must(out,"request.csr "+h)
    return raw
def certs(at,data):
    req=sha256(data["gateway/request.csr"]).hexdigest()
    for step,result in [("ca","STORAGE_CA_READY"),("sign","STORAGE_CERT_READY")]:
        out=bash(at,"node2","188b",tty=True,STEP=step,REQUEST=gw+"/request.csr",REQUEST_SHA256=req)
        must(out,result)
    src="/etc/saintvision/storage-ca/issued/"+req[:16]
    leaf,ca=re.search(r"CERT_SHA256=([a-f0-9]{64}) CA_SHA256=([a-f0-9]{64})",out).groups()
    assert "PUBLIC_READY" not in bash(at,"node2","361",OUT=src,CERT_SHA256=leaf,CA_SHA256="0"*64)
    assert not at("node2",f"test ! -e {gw}/fullchain.pem || echo early")
    interrupted(at,"node2","361",gw+"/fullchain.pem",OUT=src,CERT_SHA256=leaf,CA_SHA256=ca)
    for _ in range(2):
        must(bash(at,"node2","361",OUT=src,CERT_SHA256=leaf,CA_SHA256=ca),"PUBLIC_READY 361")
    for name,h in (("fullchain.pem",leaf),("ca.pem",ca)):
        data["gateway/"+name]=fetch(at,"node2",src+"/"+name)
        assert sha256(data["gateway/"+name]).hexdigest()==h
def product(at,raw):
    src="/root/nb145"
    h=pin(raw)
    at("node3",f"umask 077; mkdir {src}; echo PRIVATE > {src}/product.pem; echo {b64encode(raw).decode()} | base64 -d >{src}/product.pub")
    assert "PUBLIC_READY" not in bash(at,"node3","363",OUT=src,PIN="0"*64)
    interrupted(at,"node3","363",base+"/product-key/product.pub",OUT=src,PIN=h)
    for _ in range(2):
        out=bash(at,"node3","363",OUT=src,PIN=h)
        must(out,"PUBLIC_READY 363")
        must(out,"PRODUCT_SPKI "+h)
    names=at("node3",f"ls -A {base}/product-key").splitlines()
    assert "product.pub" in names and len(names)==2
    pending,=[n for n in names if n.startswith(".pending-")]
    assert fetch(at,"node3",base+"/product-key/"+pending)==raw
    at("node3",f"echo other > {src}/product.pub")
    assert "PUBLIC_READY" not in bash(at,"node3","363",OUT=src,PIN=h)
    assert fetch(at,"node3",base+"/product-key/product.pub")==raw
def consumers(at,data,check):
    for role,name,slots in [("operator","stop-key/operator.pub","1234"),("owner","mode-key/operator.pub","3"),("product","product-key/product.pub","2")]:
        for slot in slots:
            h=pin(data[name])
            out=bash(at,"node"+slot,"147a",ROLE=role,SRC=base+"/"+name,PIN=h)
            check("NB147a "+role+" "+slot,"PUBLIC_KEY_INSTALLED "+role+" "+h in out,out)
    out=at("node3",f"cd {gw} && openssl verify -x509_strict -purpose sslserver -verify_hostname storage.sv.internal -CAfile ca.pem fullchain.pem")
    check("NB188c certificate inputs","fullchain.pem: OK" in out,out)

def windows(w,t,python,repo,home,data,check,*,receive):
    def execute(body):
        (t/"public.ps1").write_text("$ErrorActionPreference='Stop'\nif ($PSVersionTable.PSVersion.Major -ne 5 -or $PSVersionTable.PSVersion.Minor -ne 1){throw 'version'}\n"+body,encoding="utf-8-sig")
        return w.line("powershell.exe -NoProfile -NonInteractive -ExecutionPolicy Bypass -File C:\\trial\\public.ps1")
    if receive:
        path=home+r"\SaintVisionIssuance\handover\product-key\product.pub"
        h=pin(data["product-key/product.pub"])
        out=execute(fill("147b",python=python,repo=repo,src=path,fingerprint=h))
        check("NB147b verified","PUBLIC_KEY_INSTALLED product "+h in out and w.code()==0,out)
        return
    values=[]
    for group,sub in [("stop-key","writer-operator"),("mode-key","approval-mode/writer-operator")]:
        raw=data[group+"/operator.pub"]
        h=pin(raw)
        values.append(h)
        fixture=(r"$p=Join-Path $env:USERPROFILE 'SaintVisionIssuance/"+sub+"'\n"
                 "$p=[IO.Path]::GetFullPath($p)\n"
                 "if(Test-Path -LiteralPath $p){throw 'fixture exists'}\n"
                 "$sid=[Security.Principal.WindowsIdentity]::GetCurrent().User\n"
                 "$acl=[Security.AccessControl.DirectorySecurity]::new()\n"
                 "$acl.SetAccessRuleProtection($true,$false)\n"
                 "$acl.SetOwner($sid)\n"
                 "$acl.AddAccessRule([Security.AccessControl.FileSystemAccessRule]::new($sid,'FullControl','ContainerInherit, ObjectInherit','None','Allow'))\n"
                 "[IO.Directory]::CreateDirectory($p,$acl) | Out-Null\n"
                 f"[IO.File]::WriteAllBytes((Join-Path $p 'operator.pub'),[Convert]::FromBase64String('{b64encode(raw).decode()}'))\n"
                 f"[IO.File]::WriteAllText((Join-Path $p 'operator.spki-sha256'),'{h}'+[char]10,[Text.Encoding]::ASCII)\n"
                 "foreach($leaf in 'operator.pub','operator.spki-sha256'){\n"
                 "  $rules=(Get-Acl -LiteralPath (Join-Path $p $leaf)).GetAccessRules($true,$true,[Security.Principal.SecurityIdentifier])\n"
                 "  if($rules.Count -ne 1 -or $rules[0].IdentityReference.Value -ne $sid.Value){throw 'fixture file ACL'}\n"
                 "}\n"
                 "'KEY_FIXTURE_READY'")
        must(execute(fixture),"KEY_FIXTURE_READY")
    def send(a,b):
        return execute(fill("362",python=python,repo=repo,stopPin=a,modePin=b))
    out=send(*reversed(values))
    check("NB362 reversed","public key check failed" in out and "PUBLIC_READY 362" not in out and w.code()==1,out)
    swap = r"""
$a=Join-Path $env:USERPROFILE 'SaintVisionIssuance/writer-operator/operator.pub'
$b=Join-Path $env:USERPROFILE 'SaintVisionIssuance/approval-mode/writer-operator/operator.pub'
$bytes=[IO.File]::ReadAllBytes($a)
[IO.File]::WriteAllBytes($a,[IO.File]::ReadAllBytes($b))
[IO.File]::WriteAllBytes($b,$bytes)
'SWAP_FIXTURE'
"""
    must(execute(swap),"SWAP_FIXTURE")
    out=send(*values)
    check("NB362 swapped source files","public key check failed" in out and "PUBLIC_READY 362" not in out and w.code()==1,out)
    must(execute(swap),"SWAP_FIXTURE")
    for i in range(2):
        out=send(*values)
        check("NB362 5.1 "+str(i),"PUBLIC_READY 362" in out and all(h in out for h in values) and w.code()==0,out)
