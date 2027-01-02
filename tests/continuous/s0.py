"""S0 adapter. Site blocks run verbatim with their blanks filled. Nothing here starts, stops or changes a server."""
from hashlib import sha256
import re, shlex
from pathlib import Path
from preparation import BASE, HOME, LINUX, need, render

ORDER = "222:old P 199a 195:search 266 215c 215a 190a 190b 213:reference 245 200s".split()
UPGRADE="251a 251b 200s 245 200t 198a 166 251d".split()
HEX = "[0-9a-f]{64}"
POWERSHELL = {("199a",1),("199a",2),("190b",1),("200s",1)}
RESOURCE5 = r"RESOURCE node5 [1-9]\d*:[1-9]\d*:[1-9]\d*"
ORIGINALS = {"search","ca.pem","devices.pem","signer.pub","login-ca"}

def collect(route, sources):
    """Local builder. Every body must be the one pinned in the route."""
    need(route["product"]==BASE,"product")
    rows=[r for r in route["route"] if r["stage"]=="S0"]
    need([r["action"] for r in rows]==ORDER,"S0 order")
    upgrade=[r for r in route["route"] if r["stage"]=="S1-가"]
    need([r["action"] for r in upgrade]==UPGRADE,"S1 upgrade order")
    rows.extend(r for r in upgrade if r["action"] in ("200s","245","200t","198a","166"))
    out={}
    for k in ("T0","T1"):
        _,lang,s=sources[k][0]
        need(lang=="bash" and sha256(s.encode()).hexdigest()==route["support"][k],k)
        out[k,1]=s
    for row in rows:
        k=row["action"].split(":")[0]
        need(len(row["parts"])==(2 if k in ("199a","200s") else 1),"S0 parts "+k)
        for p in row["parts"]:
            name,lang,s=sources[k][p["part"]-1]
            need((p["file"],p["shell"],p["sha256"])==(name,lang,sha256(s.encode()).hexdigest()) and
                 lang==("powershell" if (k,p["part"]) in POWERSHELL else "bash"),"S0 source "+k)
            out[k,p["part"]]=s
    return out

def one(pattern,text):
    found=re.findall("(?m)^"+pattern+"$",text)
    need(len(found)==1,"S0 output")
    return found[0]

def checks(ctx,cfg):
    src=ctx["s0"]
    def paste(pc,body,markers,steps=(),t1=False,code=0):
        script=src["T0",1]+"\n"
        if t1: script+=render(src["T1",1],REPO=HOME/"repo",APPROVED_SHA=BASE,PRIVATE=cfg["private"])+"\n"
        rc,text=ctx["prompt"](pc,script+body,steps)
        text=text.replace("\r","")
        lines=text.splitlines()
        need(rc==code and "종료 코드 "+str(code) in lines and all(m in lines for m in markers),"S0 terminal "+pc)
        return text
    def approve(name,*facts):
        # A person compares the values. Only an explicit True is an approval.
        need(ctx["s0_review"](ctx,name,*facts) is True,"S0 review "+name)
    return paste,approve

def run(ctx):
    from job_channels import hosted
    hosted()
    src,cfg=ctx["s0"],ctx["s0_inputs"]
    need(ctx.get("prepared"),"preparation first")
    need("s0_result" not in ctx,"S0 once")
    done={}
    paste,approve=checks(ctx,cfg)
    def surrogate(k,part):
        need(ctx["pc5_surrogate"](ctx,k,src[k,part]) is True,"Linux surrogate "+k)
        ctx.setdefault("surrogates",[]).append("pc5 Linux only NB-"+k)

    db=cfg["old_db"]
    def base(out,expected,pin,mark):
        return paste("pc3",render(src["222",1],PG=db["PG"],DB=db["DB"],USE="old",OUT=out,EXPECTED=expected,EXPECTED_SHA=pin),mark)
    text=base(db["read"],"none","none",[])
    need("DB_BASE_READ old 아직 승인된 것이 아닙니다. 더 가지 않습니다" in text.splitlines() and "DB_BASE_APPROVED" not in text,"S0 read")
    need(one(r"REVISION (\S+)",text)=="0068_first_workspace_intent","S0 revision")
    pin=one("FILE_SHA256 ("+HEX+")",text)
    approve("NB-222",db["read"],pin)
    base(db["checked"],db["read"],pin,["DB_BASE_APPROVED old"])
    done["old_db"]=dict(file=db["read"],sha256=pin)

    text=paste("pc3",src["P",1],[],t1=True)
    need(len(re.findall(r"(?m)^GUARD_P_OK ",text))==1,"S0 package")
    surrogate("199a",1)
    surrogate("199a",2)

    # NB-195 has no S0 command. Its text asks for the originals and their separately received fingerprints.
    need(set(cfg["originals"])==ORIGINALS,"S0 originals")
    folder=Path("/root/trial-legacy-in")
    folder.mkdir(mode=0o700)
    fields=dict(FROM=folder)
    for name,key,field in [("search.md","search","SEARCH_SHA"),("ca.pem","ca.pem","CA_SHA"),("devices.pem","devices.pem","DEV_SHA"),("signer.pub","signer.pub","SIGN_SHA"),("login-ca.pem","login-ca","LOGIN_SHA")]:
        orig,digest=cfg["originals"][key]
        data=Path(orig).read_bytes()
        need(sha256(data).hexdigest()==digest,"original maker digest")
        with (folder/name).open("xb") as out:out.write(data)
        (folder/name).chmod(0o600)
        fields[field]=digest
    paste("pc3",render(src["322",1],**fields),["S0_LEGACY_READY /root/s0-legacy"],t1=True)
    for key,(orig,digest) in list(cfg["originals"].items()):
        root=Path("/root/s0-legacy")
        path=root/{"search":"search.md","login-ca":"login-ca.pem"}.get(key,"public/"+key)
        need(sha256(path.read_bytes()).hexdigest()==digest,"installed evidence")
        cfg["originals"][key]=(path,digest)
    ca,ca_pin=cfg["originals"]["ca.pem"]
    devices,dev_pin=cfg["originals"]["devices.pem"]
    folder=Path(ca).parent
    need(folder/"ca.pem"==Path(ca) and folder/"devices.pem"==Path(devices),"legacy source pair")
    checked=paste("pc3",render(src["266",1],LEGACY_DIR=folder,CA_SHA=ca_pin,DEV_SHA=dev_pin),[],t1=True)
    rows=[line for line in checked.splitlines() if line.startswith(("CHAIN ","DEVICES "))]
    need(len(rows)==2 and all(re.fullmatch(label+" Ed25519 [1-9][0-9]*",row)
        for label,row in zip(("CHAIN","DEVICES"),rows)),"legacy certificate counts")
    done["originals"]=dict(cfg["originals"])

    text=paste("pc4",render(src["215c",1],FOLDER=cfg["backup_folder"],CHECK="prepare"),[])
    done["backup_folder"]=dict(folder=cfg["backup_folder"],check=one("BACKUP_RECORD_PREPARED ("+HEX+")",text),place=one("확정 핀 시험 위치 (/.*)",text))
    done["records"]={}
    done["resources"]={}
    for pc in LINUX:
        slot="node"+pc[-1]
        f=cfg["record"][pc]
        text=paste(pc,render(src["215a",1],SLOT=slot,PY=f["python"],PROBE=f["probe"],IMAGE=f["image"],CHECK="prepare"),[])
        done["records"][slot]=one("RECORD_PREPARED "+slot+" ("+HEX+")",text)
        text=paste(pc,render(src["190a",1],SLOT=slot),[])
        done["resources"][slot]=one("RESOURCE "+slot+r" ([1-9]\d*:[1-9]\d*)",text)
    seen=ctx["pc5_resource"](ctx,src["190b",1])
    need(isinstance(seen,str) and re.fullmatch(RESOURCE5,seen.strip()),"S0 PC5 resources")
    done["resources"]["node5"]=seen.split()[2]
    ctx["surrogates"].append("pc5 Linux only NB-190b")

    # Reference only: the old DB may be younger than a day. Anything else than OK or SHORT stops.
    rc,text=ctx["prompt"]("pc3",src["T0",1]+"\n"+render(src["T1",1],REPO=HOME/"repo",APPROVED_SHA=BASE,PRIVATE=cfg["private"])+"\n"+
                          render(src["213",1],CONTAINER=db["PG"]),())
    text=text.replace("\r","")
    short=len(re.findall(r"(?m)^WAL_STATS_SHORT \d+\.\d시간 더 기다려야 합니다$",text))
    good=len(re.findall(r"(?m)^WAL_STATS_OK 하루 평균 \d+\.\d\dGiB$",text))
    need((rc,good,short) in ((0,1,0),(3,0,1)) and "종료 코드 "+str(rc) in text.splitlines(),"S0 WAL")
    done["wal_reference"]="ok" if good else "short"

    login_checks(ctx,cfg,done,"before" if ctx.get("login_upgrade") else "direct")
    ctx["s0_result"]=done
    return ctx

def login_checks(ctx,cfg,done,mode):
    need(mode in ("before","direct","upgrade"),"login stage")
    src=ctx["s0"]
    paste,approve=checks(ctx,cfg)
    k=cfg["login_keys"]
    def strict():
        # Strict reading first. Python 3.13 and later refuses a login root without its key usage, and NB-198a would stop.
        text=paste("pc3",render(src["245",1],ISSUER=k["ISSUER"],CA=k["CA"]),[])
        host=re.match(r"https://([A-Za-z0-9.-]+)(?::([0-9]{1,5}))?(?:/|$)",k["ISSUER"])
        need(host and one(r"LOGIN_TLS_STRICT_OK (\S+)",text)==host[1]+":"+(host[2] or "443"),"S0 strict login TLS")
        done["login_tls_strict"]=True
    def check_keys():
        def keys(pin):
            return paste("pc3",render(src["198a",1],TOOL=k["TOOL"],ISSUER=k["ISSUER"],CA=k["CA"],KEYS_SHA=pin),[],t1=True)
        text=keys("none")
        need("아직 고정하지 않았습니다" in text and "LOGIN_KEYS_PINNED" not in text,"S0 keys read")
        pin=one("KEYS_SHA256 ("+HEX+")",text)
        approve("NB-198a",pin)
        need("LOGIN_KEYS_PINNED" in keys(pin).splitlines(),"S0 keys pin")
        done["login_keys"]=pin

    if mode!="upgrade":strict()
    if mode=="direct":check_keys()
    need(ctx["pc5_login_dns"](ctx,src["200s",1]) is True,"S0 PC5 names")
    ctx["surrogates"].append("pc5 Linux only NB-200s names")
    a=cfg["admin"]
    need(cfg["login"]["S0_LOGIN_ID"]==cfg["login"]["IDP_ID"]==a["IDP_ID"],"S0 login server")
    target=cfg["login"]
    need(target["S0_LOGIN_PORT"]=="8443" and re.fullmatch("[a-z0-9.-]+",target["S0_LOGIN_HOST"]) and re.fullmatch(HEX,a["IDP_ID"]),"logout target")
    env="export "+" ".join(k+"="+shlex.quote(target[k]) for k in ("S0_LOGIN_HOST","S0_LOGIN_ID","S0_LOGIN_PORT"))+"\n"
    direct=render(src["200s",2],**cfg["login"])
    proof="LOGIN_DIRECT_TLS_MATCH PORTAL_LOCAL_NONAME REVIEW_ONLY"
    pin=one("REVIEW_REQUIRED ("+HEX+")",paste("pc3",direct,[proof],t1=True))
    approve("NB-200s",pin)
    if mode=="before":
        done["login_review"]=pin
        return
    if mode=="upgrade":strict()
    # NB-200t uses the variables and functions NB-200s left in the same window.
    steps=[("로그인 서버 컨테이너 번호: ",a["IDP_ID"]),("영역 이름: ",a["REALM"]),("영역 번호: ",a["REALM_ID"]),
           ("소유자 번호: ",a["OWNER_ID"]),("관리자 로그인 이름: ",a["ADMIN"]),(re.compile("(?i)enter password: ?"),ctx["answer"]("login-admin"))]
    try:
        text=paste("pc3",direct+"\n"+src["200t",1],["PORTAL_MATCH 1 OTHER_OTP_PENDING 0","OK S0_LOGIN"],steps,t1=True)
        lines=text.splitlines()
        need(lines[lines.index("PORTAL_MATCH 1 OTHER_OTP_PENDING 0")+1]=="OK S0_LOGIN" and
             one("REVIEW_REQUIRED ("+HEX+")",text)==pin and lines.count("종료 코드 0")==2,"S0 login read")
        if mode=="upgrade":check_keys()
    finally:
        # Required after success and failure alike, before any S1 backup.
        expected=["ADMIN_LOGOUT_ACCEPTED","ADMIN_FILE_ABSENT","ADMIN_SESSION_CLEARED","종료 코드 0"]
        cleared=paste("pc3",env+render(src["166",1],IDP_ID=a["IDP_ID"],ADMIN=a["ADMIN"]),expected)
        need([x for x in cleared.splitlines() if x in expected]==expected,"logout order")
        done["admin_cleared"]=True
    done["login_review"]=pin
