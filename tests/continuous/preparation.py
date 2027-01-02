"""Private preparation adapter. No field inputs or live-site execution."""
from hashlib import sha256
from pathlib import Path, PurePosixPath
if not Path("/").is_absolute():
    Path = PurePosixPath
import re, shlex

BASE = "825de23c349467ee959921bf426ded0194bdb7a8"
ORDER = "225a 225b 242 224 238a 226b 238b 226a 226c 134 243 194 191a".split()
LINUX = ("pc1","pc2","pc3","pc4")
HOME = Path("/opt/saintvision")
# The approved checker refuses any parent folder others can write to, so this cannot be below /var/tmp.
DEB = Path("/root/pg-client-proof/postgresql-client-16.deb")

def need(ok, label):
    if not ok:
        raise RuntimeError("preparation: "+label)

def collect(route, sources):
    need(route["product"]==BASE, "product")
    rows=[r for r in route["route"] if r["stage"]=="prepare"]
    need([r["action"] for r in rows]==ORDER,"order")
    out={}
    for k in ("T0","T1"):
        _,lang,s=sources[k][0]
        need(lang=="bash" and sha256(s.encode()).hexdigest()==route["support"][k],k)
        out[k,1]=s
    for row in rows:
        k=row["action"]
        parts=row["parts"]
        count=2 if k in ("194","191a","238b") else 1
        need(len(parts)==count and not row.get("unresolved"),"missing "+k)
        for i,p in enumerate(parts,1):
            name,lang,s=sources[k][i-1]
            ps=k in ("225b","224") or (k=="194" and i==2)
            need((p["file"],p["shell"],p["part"])==(name,lang,i) and
                 lang==("powershell" if ps else "bash") and
                 sha256(s.encode()).hexdigest()==p["sha256"],"source "+k)
            out[k,i]=s
    return out

def render(raw,**args):
    def sub(m):
        key=m[1]
        if key not in args and m[0].endswith("=''"): return m[0]
        need(key in args,"missing field "+key)
        v=str(args.pop(key))
        need(v and not re.search(r"[\x00\r\n<>]",v),"field "+key)
        return key+"="+shlex.quote(v)
    s=re.sub(r"\b([A-Z][A-Z0-9_]*)='(?:<[^'\n]+>|)'",sub,raw)
    need(not args and "{{C19_" not in s,"unbound value")
    return s

def terminal(ctx,src):
    def paste(pc,body,markers,steps=(),user=False,t0=True,code=0):
        script=(src["T0",1]+"\n" if t0 else "")+body
        rc,txt=ctx["user_prompt" if user else "prompt"](pc,script,steps)
        # PTY has echo disabled. A read -p prompt need not end with a newline.
        offset=0
        for prompt,_ in steps:
            boundary=txt.find(prompt,offset)
            need(boundary>=0,pc+" missing prompt")
            offset=boundary+len(prompt)
            txt=txt[:offset]+"\n"+txt[offset:]
            offset+=1
        need(rc==code and all(m in txt.splitlines() for m in markers),pc+" terminal")
        return txt
    return paste

def first_read(ctx,src,paste):
    """PC1's key for PC5, the first read and the firewall. The preparation day and S3 both begin with these."""
    cfg=ctx["prepare_inputs"]
    a=cfg["registration"]
    paste("pc1",render(src["225a",1],STEP="add",**a),["PC1_KEY_READY","종료 코드 0"],
          [("종이의 값과 같으면 REGISTER 를 적으세요: ","REGISTER")],True,False)
    def surrogate(k,part):
        need(ctx["pc5_surrogate"](ctx,k,src[k,part]) is True,"Linux surrogate "+k)
        ctx.setdefault("surrogates",[]).append("pc5 Linux only NB-"+k)
    surrogate("225b",1)
    # The administrator judges the rules. The shown hash alone is never an approval.
    wall=dict(PC3=cfg["firewall"]["pc3"],PORTS=cfg["firewall"]["ports"])
    seen=paste("pc1",render(src["242",1],PIN="read",**wall),["종료 코드 3"],user=True,t0=False,code=3)
    shown=re.findall(r"(?m)^RULES_SHA256 ([0-9a-f]{64})$",seen)
    need(len(shown)==1 and "PC1_FIREWALL_OK" not in seen and ctx["pc1_firewall_review"](ctx,seen) is True,"firewall review")
    paste("pc1",render(src["242",1],PIN=shown[0],**wall),["PC1_FIREWALL_OK "+shown[0],"종료 코드 0"],user=True,t0=False)
    return surrogate

def run(ctx):
    from job_channels import hosted
    hosted()
    src=ctx["preparation"]
    cfg=ctx["prepare_inputs"]
    need(cfg["sha"]==BASE and re.fullmatch("[0-9a-f]{40}",cfg["tree"]),"revision")
    branch=cfg["branch"]
    need(re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9./_-]+",branch) and ".." not in branch,"branch")
    paste=terminal(ctx,src)
    surrogate=first_read(ctx,src,paste)
    # The setup tool needs PC5's issuance key, which S3 makes. So the key goes out again on the same day.
    need(ctx["pc1_first_key_enters"](ctx) is True,"the registered key enters")
    paste("pc1",render(src["225a",1],STEP="remove",**cfg["registration"]),["PC1_KEY_REMOVED","종료 코드 0"],
          [("종이의 값과 같으면 REMOVE 를 적으세요: ","REMOVE")],True,False)
    need(ctx["pc1_first_key_enters"](ctx) is False,"the removed key is refused")
    ctx["pc1_access"]="REMOVED"
    surrogate("224",1)
    digest=cfg["deb_sha"]
    need(re.fullmatch("[a-f0-9]{64}",digest),"package pin")
    msg="SIGNED_LIST_MATCH "+cfg["deb_version"]+" "+digest
    shown=paste("ubuntu24",src["238a",1],[msg],t0=False)
    digest,=re.findall(r"(?m)^SIGNED_LIST_MATCH "+re.escape(cfg["deb_version"])+r" ([0-9a-f]{64})$",shown)
    need(digest==cfg["deb_sha"],"signed package display")
    paste("ubuntu24","mv -T -- "+str(DEB.parent)+"/postgresql-client-16_*_amd64.deb "+str(DEB),[],t0=False)
    need(ctx["copy"]("ubuntu24",DEB,"pc3",DEB,digest)==digest,"package copy")
    def place_wheels(pc):
        ctx["phase"]("NB-311-"+pc)
        source,pin=cfg["wheels"][pc]
        text=paste(pc,render(src["311",1],FROM=source,LIST_SHA=pin),["WHEELS=/root/sv-wheels LIST_SHA="+pin,"종료 코드 0"])
        need(len(re.findall(r"(?m)^SITE_FOLDERS_READY /opt/saintvision [1-9][0-9]* new$",text))==1,"311 output")
        cfg["wheels"][pc]=("/root/sv-wheels",pin)
    from kit_hosted import staged,place
    place_wheels("pc3")
    staged(ctx,ctx["kit_machines"])
    for pc in ("pc3","pc2","pc4","pc1"):place(ctx,pc,"first")
    for k,pc,role in (("226b","pc3","pc3"),("238b","pc3","pc3pg"),("226a","pc2","pc2"),("226c","pc4","pc4")):
        values=dict(T=cfg["tool"][pc])
        if role=="pc3pg": values.update(DEB=DEB,PIN=digest)
        def install(check):
            return paste(pc,render(src[k,1],CHECK=check,**values),["종료 코드 0"]).splitlines()
        lines=install("preview")
        if "NO_ADDITIONS "+role in lines:
            need(role!="pc3pg" and any(s.startswith("TOOL_OK ") for s in lines),"installed tools")
        else:
            # Somebody reads the shown list and approves its value. Without an approval nothing is installed.
            pin=ctx["additions_review"](ctx,role,lines)
            need(isinstance(pin,str) and re.fullmatch("[a-f0-9]{64}",pin) and "CHECK_ADDITIONS "+role+" "+pin in lines,"approved plan "+role)
            lines=install(pin)
            need("ADDITIONS_INSTALLED "+role+" "+pin in lines,"install "+role)
        if pc=="pc4":
            need("VENV_CREATED pc4" in lines and "VENV_PIP_OK pc4 24.0" in lines,"wheel")
        if k=="238b":
            for user in (False,True):
                paste(pc,src[k,2],["PG16_CLIENT_READY"],user=user)
    need(ctx["pc1_os_install"](ctx) is True,"PC1 packages")
    paste("pc1",src["243",1],["PC1_TOOLS_READY","종료 코드 0"],user=True,t0=False)
    for pc in ("pc1","pc2","pc4"):place_wheels(pc)
    checkout=src["134",1].replace("{{C19_COMMIT}}",BASE).replace("{{C19_TREE}}",cfg["tree"]).replace("{{C19_RELEASE_BRANCH}}",branch)
    for pc in LINUX:
        target=Path("/opt/trial-pc1-checkout") if pc=="pc1" and ctx.get("trial_late_pc1") else HOME/"repo"
        paste(pc,render(checkout,SOURCE=target),["승인 커밋 확인: "+BASE,"종료 코드 0"])
    for pc in LINUX:
        if pc=="pc1" and ctx.get("trial_late_pc1"):
            ctx["surrogates"].append("PC1 checkout staged and tools deferred to S3 after NB-225b")
            continue
        wheels,pin=cfg["wheels"][pc]
        paste(pc,render(src["194",1],PC=pc.upper(),SHA=BASE,TREE=cfg["tree"],WHEELS=wheels,LIST_SHA=pin),
              ["SITE_TOOLS_READY","종료 코드 0"])
    surrogate("194",2)
    for pc in LINUX:
        slot="node"+pc[-1]
        markers=["BACKUP_HOST_OK "+slot+" S0","종료 코드 0"]
        if pc in ("pc3","pc4"): markers.append("PG16_CLIENT_READY")
        paste(pc,render(src["191a",1],SLOT=slot),markers)
    for pc,key in (("pc3","OUT"),("pc4","DEST")):
        ctx["phase"]("NB-312-"+pc)
        paste(pc,render(src["312",1],PC=pc.upper()),[key+"='"+cfg["transfer"][key]+"'","SHARE_FOLDER_READY "+pc.upper(),"종료 코드 0"],user=True)
    paste("pc3",render(src["191a",2],**cfg["transfer"]),["BACKUP_ROUNDTRIP_OK","종료 코드 0"],user=True)
    prepared={pc:dict(repo=HOME/"repo",python=HOME/"venv/bin/python",tool=Path(cfg["tool"][pc]),
                      tools=HOME/"tools") for pc in LINUX}
    prepared["pc3"].update(deb=DEB,known=Path(cfg["transfer"]["KNOWN"]),out=Path(cfg["transfer"]["OUT"]))
    prepared["pc4"]["dest"]=Path(cfg["transfer"]["DEST"])
    prepared["pc5"]={k:Path(cfg["pc5"][k]) for k in ("repo","python","tool")}
    need(all(p.is_absolute() for row in prepared.values() for p in row.values()),"absolute paths")
    ctx["prepared"]=prepared
    return ctx
