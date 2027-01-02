"""Hosted continuation. All local paths are on PC3 unless a role is explicit."""
from pathlib import Path
import base64,json,re,shlex,time
from hashlib import sha256
from datetime import datetime,timezone
from s5_s8 import check_limits,BASE,HEX,PY,OLD,Middle,RESTORE,backup_script,cmd,db,need,one,pin,render,room,terminal_end
from job_channels import hosted

H=Path("/etc/saintvision/handover")
SLOTS=tuple("node"+str(i) for i in range(1,6))
CA="contracts/proposed/fleet5-node-ca-founding"
SURE=re.compile(r"대상: ([^\r\n]+)\r?\n  사유: [^\r\n]+\r?\n.*?번호 ([0-9]{4}): ",re.S)
def check_restore(ctx,fields,raw):
    need(sha256(raw.encode()).hexdigest()=="ceeee83b9c6bc58afba1253eedace4e077dad31d864182ec5fe753ff980893b4","NB-137a version")
    need(set(fields)=={"OWNER","ROLLBACK","TOOL_PYTHON"} and str(fields["TOOL_PYTHON"])==PY
         and str(fields["ROLLBACK"]).startswith("/") and Path(fields["ROLLBACK"]).name=="begin_rollback.py","fixed restore inputs")
    need(ctx["backup_check"](ctx) is True,"NB-240a before NB-137a")

def stop_screen(screen,h):
    import gzip,io
    rows=screen.splitlines()
    i,=[i for i,line in enumerate(rows) if line.startswith("SVSTOP1 ")]
    m=re.fullmatch(r"SVSTOP1 ([1-9][0-9]{1,4}) ([0-9a-f]{64})",rows[i])
    need(m and i and rows[i-1]=="----- 아래 줄부터" and rows.count("----- 위 줄까지")==1,"stop header")
    pieces=rows[i+1:rows.index("----- 위 줄까지")]
    body="".join(pieces)
    need(len(body)==int(m[1]) and pieces==[body[j:j+64] for j in range(0,len(body),64)] and
         sha256(body.encode()).hexdigest()==m[2],"stop lines")
    with gzip.GzipFile(fileobj=io.BytesIO(base64.b64decode(body,validate=True))) as f:raw=f.read(32769)
    need(0<len(raw)<=32768 and sha256(raw).hexdigest()==h,"stop digest")
    return raw

def collect(route,sources):
    need(route["product"]==BASE,"product")
    out={}
    def take(n,i,digest,lang):
        _,shell,raw=sources[n][i-1]
        need(shell==lang and sha256(raw.encode()).hexdigest()==digest,"changed "+n)
        out[n,i]=raw
    for n in ("T0","T1","T4"):
        take(n,1,route["support"][n],"bash")
    for row in route["route"]:
        if row["stage"] in ("S9","S10","S11","S12","S13"):
            for part in row["parts"]:
                take(row["action"].split(":")[0],part["part"],part["sha256"],part["shell"])
    return out

def plan_failure(n,rc,text):
    need(n in ("220a","220b"),"plan label")
    kind="other"
    for name in ("ROOT","REVISION","PYTHON","CHECKOUT","TRACKED_EMPTY","TRACKED_FLAGS","TOOL_FILE","TOOL_MODE","TOOL_SHA","CalledProcessError","ValueError","FileNotFoundError","PermissionError","OSError","ModuleNotFoundError"):
        if "PLAN47_STOP "+name+" " in text:
            kind=name
            break
    else:
        if "fieldtrial 밖" in text:kind="dirty"
        elif "제품 원문이 승인본과" in text:kind="tracked"
        elif "등록 대기 중인 변경" in text:kind="staged"
        elif "PLAN47_STOP" in text:kind="tool"
    return "S9-NB-"+n+"-rc"+(str(rc) if rc in (1,2,126,127) else "other")+"-"+kind

def attach(c):
    hosted()
    obj=Later(c)
    c.update(read_pc2_closure=obj.closure,run_block=obj.invoke)

def digest(raw):
    return sha256(raw).hexdigest()

def install(p,raw):
    need(p.is_absolute() and p.parent.resolve()==p.parent and not p.is_symlink(),"public path")
    if not p.exists():
        import os
        with p.open("xb") as f:
            os.fchmod(f.fileno(),0o600)
            f.write(raw)
            f.flush()
            os.fsync(f.fileno())
    need(pin(p)==digest(raw),"public mismatch")

def expires(x):
    d=datetime.fromisoformat(x)
    need(d.tzinfo is not None,"UTC")
    return d.timestamp()

STOP_QUESTION=re.compile(r"(?m)^  대상: (sv_stop_[0-9a-f]{24})\r?\n  사유: /etc/saintvision/stop-permit/worker\.dsn\r?\n대상 이름과 번호를 한 칸 띄어 적으세요\. 번호 ([1-9][0-9]{3}): ")

def stop_login(nb):
    targets=[]
    def confirm(m):
        need(not targets,"repeated stop question")
        targets.append(m.groups())
        return m[1]+" "+m[2]
    text=nb("181",marker="STOP_LOGIN_READY",STEP="create",steps=[(STOP_QUESTION,confirm)])
    matches=list(STOP_QUESTION.finditer(text))
    need(len(matches)==1 and targets==[matches[0].groups()] and text.count("대상 이름과 번호를 한 칸 띄어 적으세요.")==1,"stop question")
    rows=text[matches[0].end():].splitlines()
    expected="STOP_LOGIN_READY "+targets[0][0]
    need([line for line in rows if line.startswith("STOP_LOGIN_READY")]==[expected] and
         [line for line in rows if line.startswith("종료 코드")]==["종료 코드 0"] and
         rows.index(expected)<rows.index("종료 코드 0"),"stop result")

class Later(Middle):
    def __init__(self,c):
        super().__init__(c)
        self.l=c["later"]
        self.b=c["later_blocks"]
        self.five=self.l["home5"]
        self.repo5=self.f["repos"]["pc5"]

    def closure(self):
        p=self.c["trust"]/"issuance"/"bootstrap"/self.c["tenant"]/"closure.json"
        return base64.b64decode(self.call("pc2",cmd(PY,"-I","-c",
          "import sys,base64,pathlib;p=pathlib.Path(sys.argv[1]);assert p.resolve()==p and p.is_file() and p.stat().st_nlink==1;print(base64.b64encode(p.read_bytes()).decode())",p)).strip(),validate=True)

    def invoke(self,pc,n,fields,part=1,steps=()):
        raw=self.b[n,part]
        values=dict(fields)
        if n in ("220a","220b"):values["TOOL"]=self.l["plan47"]
        if n=="137a":
            raw=raw.replace("{{C19_PC3_RESTORE_SHA256}}",RESTORE).replace("'<승인 SHA 복원 도구 체크아웃 폴더>'",shlex.quote(str(self.f["restore_repo"])))
        if n=="10b":raw=raw.replace("<PC3 영구 LAN 폴더>/node_host_boot.py","<TOOL>")
        body=backup_script(raw,self.f,self.l["backup"]) if n=="51a" else render(raw,**values)
        env=render(self.b["T4",1],**self.l["t4"][pc]) if n in ("10a","10c") else render(self.b["T1",1],REPO=self.f["repos"][pc],PRIVATE=self.f["dirs"][pc],APPROVED_SHA=BASE)
        phase=self.c.get("phase") if n in ("220a","220b") else None
        if phase:phase("S9-NB-"+n)
        result=self.c["paste"](pc,"\n".join(("set -e",self.b["T0",1],env,body)),steps)
        if phase and result[0]:phase(plan_failure(n,*result))
        return result

    def nb(self,n,pc="pc3",marker=None,part=1,steps=(),**kw):
        rc,out=self.invoke(pc,n,kw,part,steps)
        need(rc==0 and (not marker or marker in out),"NB-"+n)
        return out

    def talk(self,pc,script,steps=(),marker=None):
        rc,text=self.c["paste"](pc,script,steps)
        need(rc==0 and (marker is None or marker in text),"role command "+pc)
        return text

    def py5(self,*args):
        return "cd "+shlex.quote(str(self.repo5))+" && "+cmd(PY,"-B",*args)

    def authority(self,action,path):
        result=json.loads(self.call("pc3",cmd(PY,self.c["repo"]/"tools/node_authority.py",action,"--document",path,"--confirm",pin(path),"--dsn-file",self.c["dsn_file"])))
        need(result["sha256"]==pin(path),"document hash")
        return result

    def approve(self,path,reg,issuance):
        c=self.c
        raw=path.read_bytes()
        need(c["read_registered"](reg)==raw and pin(path)==reg["sha256"],"wrong document")
        (delay,left,),=db(c,"""SELECT extract(epoch from not_before-created_at),
          extract(epoch from not_before-clock_timestamp()) FROM inv.single_requests
          WHERE tenant_id=%s AND request_id=%s AND digest=%s AND not_before<expires_at""",
          c["tenant"],reg["requestId"],reg["sha256"])
        need(delay==600 and left<=600 and time.time()+max(0,float(left))<self.until,"approval window")
        time.sleep(max(0,float(left)))
        def read():
            page=self.page()
            page.get_by_test_id("single-document-id").fill(reg["documentId"])
            page.get_by_test_id("single-document-open").click()
            doc=page.get_by_test_id("single-document")
            need(doc.locator("pre").text_content().encode()==raw,"displayed bytes")
            doc.get_by_text(reg["sha256"],exact=True).wait_for()
            return page
        with c["approval_screen"]():
            page=read()
            try:
                need(expires(reg["notBefore"])<=time.time()<min(self.until,expires(reg["expires"])),"approval time")
                page.get_by_test_id("single-approval-login").click()
                c["realm"].sign_in(page,"requester")
                need(page.get_by_test_id("approval-confirm-digest").text_content()==reg["sha256"],"callback")
                page.get_by_test_id("approval-confirm-approve").click()
                page.get_by_test_id("approval-confirm-next").wait_for()
            finally:page.close()
            if issuance:
                result=self.authority("export-issuance",path)
                need(result["operation"]==self.op,"export operation")
                self.carry()  # NB-321 checks PC5 plan.json against the PC3 registration.
                page=read()
                try:
                    with page.expect_download() as down:
                        page.get_by_test_id("use-proof-save").click()
                    need(down.value.suggested_filename=="proof.json","proof")
                    self.place_proof(down.value.path().read_bytes(),reg["sha256"])
                    down.value.delete()
                finally:page.close()

    def place_proof(self,data,plan):
        raw=self.b["321",1]
        need(digest(raw.encode())=="bf64f48a606734ff693f49ce3c17c31cc6d2c56415d28e119e293bb69c2ef067"
             and re.fullmatch(HEX,plan) and 0<len(data)<=65536,"NB-321 inputs")
        source=self.five.parent/"Downloads"
        sha=digest(data)
        # Browser runs on the host. Only its download crosses into the Linux PC5 fixture.
        rc,_=self.c["channels"]["pc5"](cmd(PY,"-IB","-c",WRITE,source/"proof.json",sha),base64.b64encode(data).decode())
        need(rc==0,"PC5 download")
        code=one(r"(?s)\$code = @'\n(.*?)\n'@",raw)
        output=self.call("pc5","umask 077\n"+self.pc5("inline",code,self.repo5,source,plan))
        folder=self.five/"handover/plan-full"
        lines=output.splitlines()
        expected=[key+"="+str(folder/name) for key,name in
                  (("PLAN","plan.json"),("PROOF","proof.json"),("OUTPUT","plan-signatures.json"))]
        need([x for x in lines if x.startswith(("PLAN=","PROOF=","OUTPUT="))]==expected
             and not any(x.startswith("ALREADY_SIGNED") for x in lines)
             and len([x for x in lines if x.startswith("PROOF_READY")])==1
             and re.fullmatch("PROOF_READY node5 "+sha+r" minutes [0-9]+",lines[-1]),"NB-321 result")
        self.checkfile("pc5",folder/"proof.json",sha)

    def write5(self,path,data):
        need(path.is_relative_to(self.five) and ".." not in path.parts and data,"PC5 public transfer")
        script=cmd(PY,"-I","-c",WRITE,path,digest(data))
        rc,_=self.c["channels"]["pc5"](script,base64.b64encode(data).decode())
        need(rc==0,"PC5 exclusive delivery")

    def founding(self,action):
        return self.call("pc3",cmd(PY,self.c["repo"]/"tools/node_fleet_founding.py",action,"--approval",self.path,
              "--state",self.c["state"],"--dsn-file",self.c["dsn_file"]))

    def status(self,expected):
        r=json.loads(self.call("pc3",cmd(PY,self.c["repo"]/"tools/node_founding_status.py","--approval",self.path,
             "--dsn-file",self.c["dsn_file"],"--expect",expected,"--json")))
        need(r["ok"] is True and r["expected"]==expected,"founding status")

    def issue(self,out,reg):
        c,l=self.c,self.l
        need(out==H/"plan-full","handover")
        path=out/"plan.json"
        plan=json.loads(path.read_bytes())
        self.op=plan["operation"]
        self.until=expires(plan["expires"])
        renewal=plan["renewal"]
        need(renewal["overlapSeconds"]==14400 and set(renewal["nodeExpiries"])==set(SLOTS)
             and set(renewal["nodeExpiries"].values())=={renewal["controlExpiry"]}
             and expires(renewal["controlExpiry"])-self.until==43*3600,"47h")
        self.approve(path,reg,True)
        folder=self.five/"handover/plan-full"
        self.talk("pc5",self.py5(CA+"/sign_issuance.py","transfer","--plan",folder/"plan.json","--key",l["transfer_key"],
           "--proof",folder/"proof.json","--reviewed-sha256",reg["sha256"],"--output",folder/"plan-signatures.json"),
           [("Key passphrase: ",c["answer"]("transfer"))])
        self.carry()
        home=c["trust"]/"founding"/self.op
        home.mkdir(mode=0o700,parents=True,exist_ok=True)
        for name in ("plan.json","legacy.json","use01b.json","plan-signatures.json"):
            raw=(out/name).read_bytes()
            install(home/name,raw)
            install(c["public"]/name,raw)
            self.call("pc2",cmd(PY,"-I","-c",INSTALL,out/name,home/name,digest(raw)))
        with self.pc2_window():
            self.nb("227","pc2",**self.f["code_check"])
            for slot in ("CP",*SLOTS):
                self.talk("pc2",cmd(PY,"-B",self.f["repos"]["pc2"]/CA/"prepare_leaf.py",slot,"--operation",self.op,
                     "--csr",l["csr"][slot],"--chain",l["chain"],"--issuer-key",self.f["issuer_key"],"--output",out/(slot+".pem")),
                     [("Key passphrase: ",c["answer"]("issuer"))],"Founding leaf issued.")
        self.carry()
        for slot in ("CP",*SLOTS):
            install(c["public"]/(self.op+"-"+slot+".pem"),(out/(slot+".pem")).read_bytes())
        time.sleep(1.05)
        need(time.time()+600<self.until,"plan expiry")
        self.call("pc3",cmd(PY,c["repo"]/"tools/founding_prepare.py","assemble","--public",c["public"],"--dsn-file",c["dsn_file"],
                            "--evidence",c["evidence"],"--out",l["final"]))
        self.path=l["final"]/"founding.json"
        self.doc=json.loads(self.path.read_bytes())
        self.sha=pin(self.path)
        need(all(self.doc[k]==plan[k] for k in ("tenant","epoch","operation","requester","renewal"))
             and self.doc["predecessor"] is None and self.doc["planDigest"]==reg["sha256"] and set(self.doc["members"])==set(SLOTS),"founding identity")
        self.founding("inspect")
        second=self.authority("register",self.path)
        need(second["documentId"]!=reg["documentId"] and second["requestId"]!=reg["requestId"],"reused approval")
        self.approve(self.path,second,False)
        c.update(founding_pin=self.sha,founding_file=self.path,founding_operation=self.op)

    def stop_and_backup(self):
        c,l=self.c,self.l
        for i in range(1,5):self.nb("169a","pc"+str(i),"OLD_NODES_OFF ")
        self.call("pc5",OLD,"OLD_NODES_OFF ")
        need(self.stopped() and c["backup_check"](c) is True,"S11 state")
        stopped=self.nb("136a",marker="FOUNDING_STOP_DONE",ENV_FILE=c["env_file"],CONFIRMED="YES")
        c["stopped_ids"]=one("^STOPPED_IDS ("+HEX+")$",stopped)
        output=self.nb("51a",marker="transferSha256")
        data,=[json.loads(x) for x in output.splitlines() if x.startswith("{")]
        folder=l["backup"]
        needle=data["transferSha256"]
        need(folder!=self.f["backup"] and pin(folder/"manifest.json")==needle and data["revision"]=="0091_single_operator_approval","snapshot")
        check_restore(c,l["rollback"],self.b["137a",1])
        self.nb("137a",marker="RESTORE_CHECK_OK",**l["rollback"],EPOCH=c["epoch"],OPERATION=self.op,BACKUP=folder,PIN=needle)
        self.stop_limit=time.time()+3600
        work=l["stopped"]
        work.mkdir(mode=0o700)
        self.stop_window("capture")
        result=self.nb("136b",TENANT=c["tenant"],STATE=c["state"],OUT=work)
        h=one("^capture OK ("+HEX+")$",result)
        need(pin(work/"stopped.json")==h,"stop evidence")
        remote=self.five/"stopped"/self.op
        send=render(self.b["258a",1],OUT=work,PIN=h)
        rc,screen=c["paste"]("pc3",self.b["T0",1]+"\n"+send,())
        need(rc==0 and screen.splitlines().count("종료 코드 0")==1,"NB-258a")
        raw=stop_screen(screen,h)
        need(raw==(work/"stopped.json").read_bytes(),"NB-258a evidence")
        self.write5(remote/"stopped.json",raw)
        c["surrogates"].append("NB-258b Windows display replaced by Linux PC5 signing")
        self.talk("pc5",self.pc5("node_writer_evidence","sign","--folder",remote,"--pc3-sha256",h),
            [("inventory with SIGN: ","SIGN"),self.operator()],"sign OK")
        sig=base64.b64decode(self.call("pc5",cmd("base64","-w0",remote/"stopped.sig")),validate=True)
        need(len(sig)==64,"signature")
        token=base64.b64encode(sig).decode("ascii")
        lines="SVSIG1 88 "+sha256(token.encode()).hexdigest()+"\n"+token[:64]+"\n"+token[64:]
        body,count=re.subn(r"SIG='<[^'\n]+>'","SIG='"+lines+"'",self.b["258c",1])
        need(count==1,"NB-258c input")
        rc,out=c["paste"]("pc3",self.b["T0",1]+"\n"+render(body,OUT=work,PIN=h),())
        need(rc==0 and out.splitlines().count("종료 코드 0")==1 and
             out.splitlines().count("STOP_SIGNATURE_PLACED "+str(work/"stopped.sig"))==1 and
             (work/"stopped.sig").read_bytes()==sig,"NB-258c")
        self.nb("136d",marker="STOP_EVIDENCE_READY",TENANT=c["tenant"],EPOCH=c["epoch"],OUT=work,PIN=h)
        c["begin_backup_pin"]=needle

    def operator(self):
        return ("Operator key password: ",self.c["answer"]("operator"))

    def pc5(self,name,*args):
        return self.py5("-c",PC5,name,*args)

    def stop_window(self,when):
        marker="CONTINUE " if when=="after" else "GO "
        out=self.nb("263a",WHEN=when,TENANT=self.c["tenant"],EPOCH=self.c["epoch"],
                    FOUNDING=self.path,OUT="none" if when=="capture" else self.l["stopped"])
        rows=[line for line in out.splitlines() if line.startswith(("GO ","CONTINUE ","REDO_EVIDENCE ","GIVE_UP "))]
        need(len(rows)==1 and rows[0].startswith(marker),"stop window "+when)

    def nodes(self):
        c,l=self.c,self.l
        limit=min(self.until,self.stop_limit)
        need(time.time()<limit and l["ready"]() is True,"before begin")
        check_limits(H/"limits",c["limits"])
        self.stop_window("begin")
        self.founding("begin")
        self.stop_window("after")
        self.founding("status")
        self.status("prepared")
        self.founding("enroll")
        self.status("switched")
        bundles=self.nb("149",marker="NODE_BUNDLES_READY",APPROVAL=self.path,STATE=c["state"],OUT=H/"bundles")
        self.bundle_pins={}
        check_limits(H/"limits",c["limits"])
        self.carry()
        for i,slot in enumerate(SLOTS,1):
            pc="pc"+str(i)
            args=l["node"][slot]
            tar=one("^("+HEX+")  "+slot+r"\.tar$",bundles)
            self.bundle_pins[slot]=tar
            limits=c["limits"][slot]
            need(tar==pin(H/"bundles"/(slot+".tar")) and pin(H/"limits"/(slot+".json"))==limits,"S7 limits or bundle")
            if i<5:
                self.nb("150",pc,"NODE_CREATED "+slot+" "+self.doc["members"][slot]["id"],SLOT=slot,TAR_SHA=tar,LIMITS_SHA=limits,**args)
            else:self.node5(args,tar,limits)
        for i,slot in enumerate(SLOTS,1):
            pc="pc"+str(i)
            check=l["record"][slot]
            need(re.fullmatch(HEX,check),"preparation record")
            image=l["node"][slot]["IMAGE"]
            if i<5:self.nb("215a",pc,"RECORD_READY",SLOT=slot,PY=PY,PROBE=l["probe"][pc],IMAGE=image,CHECK=check)
            else:
                probe=l["probe"][pc]
                self.checkfile(pc,probe,"1781b51dbe73c7b412c4586a3bc8997a62498366ad6bf6fce6fe1e11fe389f01")
                self.call(pc,cmd(PY,"-I","-B",probe,"--slot",slot,"--node",image,"--manager",l["manager"],"--check",check),"RECORD_READY")
        dates=l["grant_dates"]
        need(len(dates)==3 and all(expires(d)>time.time() for d in dates),"layout limits")
        end=min(dates,key=expires)
        text=self.talk("pc5",self.pc5("layout",self.approved,self.sha,image,end),
                    [("Confirm all five with START FIVE: ","START FIVE"),self.operator()])
        need(set(re.findall("^([a-z0-9]+) verified "+HEX+"$",text,re.M))==set(SLOTS),"five bindings")
        c["node_grant_until"]=end
        self.checkfile("pc5",l["s12"],"f9605991db1ce5bd6f73d5794fe2d11612fdef64467911cc1ec61a1a632c627b")
        self.talk("pc5",self.pc5("s12_linux",l["s12"],self.op,self.sha))
        self.status("complete")
        need(time.time()<limit,"late close")
        self.pin_plan()
        import installation_access
        with installation_access.session(c):
            stop_login(self.nb)
        need(c["install_step"]=="close" and not Path("/run/sv-install-db").exists(),"install access remains")

    def pin_plan(self):
        c=self.c
        plan=self.doc["planDigest"]
        need(re.fullmatch(HEX,plan) and pin(self.path)==self.sha==c["founding_pin"]
             and pin(c["trust"]/"founding"/self.op/"plan.json")==plan,"founding plan changed")
        need(digest(self.b["364",1].encode())=="7bfe09475900971686eec433bcc6b9584bdaa142bfe5dc3182eadd6b044cc91e","364 source")
        seen=[]
        prompt=re.compile(r"(?m)^  대상: PC3\r?\n  사유: 첫 갱신 전 복구 기준\r?\n대상 이름과 번호를 한 칸 띄어 적으세요\. 번호 ([1-9][0-9]{3}): ")
        def confirm(m):
            need(not seen,"repeated 364 prompt")
            seen.append(m[1])
            return "PC3 "+m[1]
        text=self.nb("364",steps=[(prompt,confirm)],OP=self.op,PIN=self.sha)
        match,=prompt.finditer(text)
        need(seen==[match[1]] and text.count("대상 이름과 번호를 한 칸 띄어 적으세요.")==1,"364 confirmation")
        rows=text[match.end():].splitlines()
        result,=[x for x in rows if x.startswith("FOUNDING_PIN")]
        need(result in ("FOUNDING_PIN PLACED "+plan,"FOUNDING_PIN SAME "+plan)
             and [x for x in rows if x.startswith("종료 코드")]==["종료 코드 0"]
             and rows.index(result)<rows.index("종료 코드 0"),"364 result")
        path=c["trust"]/"issuance/founding-plan"/c["tenant"]
        need(path.resolve()==path and path.stat().st_nlink==1 and path.read_bytes()==(plan+"\n").encode(),"364 file")
        spent=c["trust"]/"issuance/spent"
        for slot in ("CP",*SLOTS):
            raw=self.call("pc2",cmd(PY,"-IBc",READ_SPENT,spent/(plan+"-"+slot),plan,slot))
            need(raw.splitlines()==["SPENT_MATCH "+slot],"364 PC2 record")
        c["founding_plan_pin"]=plan

    def node5(self,a,tar,limits):
        l=self.l
        self.approved=self.five/"founding-approved/node5/founding.json"
        self.checkfile("pc5",a["TAR"],tar)
        self.checkfile("pc5",a["LIMITS"],limits)
        self.call("pc5",cmd(PY,"-I","-c",EXTRACT,a["TAR"],self.five,self.sha,"approval"))
        code=one(r"(?s)\$code = @'\n(.*?)\n'@",self.b["151b",1])
        self.call("pc5",self.pc5("inline",code,self.repo5/"tools",self.approved,l["hosts"],self.sha,l["manager"]),"RELAY_READY")
        self.call("pc5",cmd(PY,"-I","-c",EXTRACT,a["TAR"],self.five,self.sha,"material",a["KEY"],a["LIMITS"]))
        self.call("pc5","set -eu\nvolumes=$(docker volume ls -q)\n! grep -Fxq sv-pc5-fixed <<<\"$volumes\" || exit 2\ndocker volume create --driver local sv-pc5-fixed","sv-pc5-fixed")
        self.call("pc5",self.py5("tools/pc5_manager.py","import-node5","--sha256",self.sha,"--image",a["IMAGE"],
              "--cpu-image",a["WORK_IMAGE"],"--profile",a["PROFILE"],"--executable",a["WORK_EXECUTABLE"],"--limits-sha256",limits))
        self.call("pc5",self.py5("tools/pc5_manager.py","create-founding"))
        self.call("pc5",cmd(PY,"-I","-c",COPY5,l["operator_public"],self.five/"operator-node5/operator.pub"))
        self.call("pc5",self.py5("tools/pc5_manager.py","trust-operator","--pin",l["operator_pin"]))

    def checkfile(self,pc,path,pin_value):
        need(re.fullmatch(HEX,pin_value) and self.call(pc,cmd("sha256sum","--",path)).split()[0]==pin_value,"role file "+pc)

    def custody(self):
        c,l=self.c,self.l
        self.call("pc5",cmd(PY,"-I","-c",COPY5,self.approved,self.five/"backup-node5/founding.json"))
        self.call("pc5",self.py5("tools/pc5_manager.py","backup-setup","--sha256",self.sha,"--recipient",l["recipient"]))
        need(c["backup_check"](c) is True,"S12 backup gate")
        for i,slot in enumerate(SLOTS[:-1],1):
            self.nb("191","pc"+str(i),"BACKUP_HOST_OK "+slot+" S12",part=3,SLOT=slot)
        for i,slot in enumerate(SLOTS[:-1],1):
            pc="pc"+str(i)
            file=c["trust"]/"founding"/self.op/"founding.json"
            if i!=3:
                file="/etc/saintvision/founding-approved/founding.json"
                body=render(self.b["260",1],SLOT=slot,TAR_SHA=self.bundle_pins[slot],PIN=self.sha)
                rc,text=c["paste"](pc,self.b["T0",1]+"\n"+body,())
                lines=text.splitlines()
                need(rc==0 and lines.count("FOUNDING_APPROVED "+slot+" "+file+" "+self.sha)==1
                     and lines.count("종료 코드 0")==1,"NB-260 approval")
            self.checkfile(pc,file,self.sha)
            self.nb("192",pc,"BACKUP_CONFIG_READY "+slot,SLOT=slot,APPROVAL=file,PIN=self.sha,RECIPIENT=l["recipient"],
                 SERVICE="sv_backup" if i==3 else "none",IDENTITY=l["identity"] if i==4 else "none",
                 FOLDER=l["store"] if i==4 else "none",END=l["end"] if i==4 else "none")
        self.nb("215c","pc4","BACKUP_RECORD_READY",FOLDER=l["store"],CHECK=l["record_folder"])
        self.pc5_engine("look")
        self.pc5_engine("stop")
        self.pc5_engine("check")
        script=self.pc5("node_founding_backup_relay","collect","--approval",self.approved,"--sha256",self.sha,"--expires",l["end"],"--work",l["work5"])
        text=self.talk("pc5",script,[(re.compile("Inventory SHA256 ("+HEX+r")\r?\nRetype inventory SHA256: "),lambda m:m[1]),self.operator()])
        proof=one("^Verified and pinned ("+HEX+")$",text)
        need(proof==one("^Inventory SHA256 ("+HEX+")$",text),"inventory")
        c["founding_backup_pin"]=proof
        self.pc5_engine("check")
        self.receipt("S12",c["env_file"])
        self.pc5_engine("check")
        self.renewal_ca()
        self.checkfile("pc5",self.f["round"],one(r"Hash -ne '("+HEX+")'",self.b["174",1]))
        self.talk("pc5",self.pc5("external",self.f["round"],"seal"),
                  [("BACKUP DONE 를 적으세요: ","BACKUP DONE"),("Key passphrase: ",c["answer"]("bootstrap"))],"RENEWAL ONLY")

        self.pc5_engine("check")
        need(self.stopped() and "s12_restart_at" not in c,"pre-restart state")
        (at,),=db(c,"SELECT clock_timestamp()")
        self.pc5_engine("start")
        c["s12_restart_at"]=at

    def renewal_ca(self):
        c,l=self.c,self.l
        chain=c["chain_sha"]
        need(re.fullmatch(HEX,chain) and pin(c["public"]/"chain.pem")==chain==self.doc["caDigest"]
             and self.doc["tenant"]==c["tenant"] and pin(self.path)==self.sha,"S3 chain and approval")
        for n,h in (("270b","05aca3d995d5812be52fe6643d0f1e0748dbebdc480d11c10d9ecb1c002531f9"),
                    ("270a","1d420a24d403fe7f29f1260ee2e5c2c9696b49ac140bed01aaac2e384e0dbeb9")):
            need(digest(self.b[n,1].encode())==h,"NB-"+n)
        ledger=Path("issuance/regular")/c["tenant"]/"ca.pem"
        for pc,source,paper,out in (
            ("pc2",l["chain"],Path("/etc/saintvision/founding-approved/founding.json"),c["trust"]/ledger),
            ("pc3",c["public"]/"chain.pem",self.path,c["trust"]/"issuance/renewal-ca.pem")):
            slot="node"+pc[-1]
            text=self.nb("270b",pc,SLOT=slot,CHAIN=source,CHAIN_SHA=chain,FOUNDING=paper,PIN=self.sha)
            need([r for r in text.splitlines() if r.startswith("RENEWAL_CA_READY")]==
                 [" ".join(("RENEWAL_CA_READY",slot,c["tenant"],chain,str(out)))] and
                 [r for r in text.splitlines() if r.startswith("종료 코드")]==["종료 코드 0"],"CA install "+pc)
            self.checkfile(pc,out,chain)
        code=one(r"(?s)\$code = @'\n(.*?)\n'@",self.b["270a",1])
        text=self.call("pc5",self.pc5("inline",code,self.repo5/"tools",l["node"]["node5"]["TAR"],
                       self.approved,self.bundle_pins["node5"],self.sha,chain))
        need(text.splitlines()==["RENEWAL_CA_READY node5 "+c["tenant"]+" "+chain],"CA install pc5")
        self.checkfile("pc5",self.five/ledger,chain)

    def receipt(self,stage,env):
        c,l=self.c,self.l
        inputs=dict(STAGE=stage,ENV_FILE=env,NB193=l["nb193"],SERVICE="sv_backup",RECIPIENT=l["recipient"])
        result=self.nb("193",marker="COPY_TO_CUSTODIAN",STEP="copy",D="none",SET="none",REMOTE="none",**inputs)
        folder=Path(one("^D (/[^\\n]+)$",result))
        need(folder.parent==self.f["dirs"]["pc3"] and folder.name.startswith("release."),"receipt folder")
        encrypted=folder/"release.tar.age"
        sealed=pin(encrypted)
        manifest=pin(folder/"set.json")
        need([r for r in result.splitlines() if r.startswith("COPY_TO_CUSTODIAN")]==
             [f"COPY_TO_CUSTODIAN {encrypted} {sealed} SET {manifest}"] and
             sum(r.startswith("MINIO_RESTORE_OK ") for r in result.splitlines())==1 and
             result.splitlines().count("종료 코드 0")==1,"copy pins")
        from s1_s4 import archive_receipt
        need(archive_receipt(c,folder,sealed,l["identity"],stage=stage) is True,"receipt channel")
        result=self.nb("193",STEP="finish",D=folder,SET=manifest,REMOTE=sealed,**inputs)
        c["receipt"]=folder/"receipt.json"
        c["receipt_pin"]=pin(c["receipt"])
        need([r for r in result.splitlines() if r.startswith("RELEASE_RECEIPT_OK")]==
             ["RELEASE_RECEIPT_OK "+stage+" "+str(c["receipt"])+" "+c["receipt_pin"]] and
             result.splitlines().count("종료 코드 0")==1,"receipt")

    def servers(self):
        import shutil
        c,l=self.c,self.l
        images=dict(STATE=c["state"],IMAGES=l["images"],IMAGES_SHA=l["images_pin"])
        fixed=dict(**images,SELECTED=l["selected"])
        preview=self.nb("197",STEP="preview",**fixed)
        need(l["baseline"] in preview and re.fullmatch(HEX,l["baseline"]),"baseline")
        fixed.update(TENANT=c["tenant"],EPOCH=c["epoch"],BASE=l["baseline"])
        self.nb("197",STEP="install",**fixed)
        log=self.nb("159",marker="BINDINGS_READY",LOGIN=c["founding_owner"],IMAGES=l["images"],IMAGES_SHA=l["images_pin"])
        bindings=Path(one(r"^저장: (/.*?/bindings\.json)$",log))
        folder=l["config"]
        need(folder!=c["config_dir"] and not folder.exists() and not any(p.is_symlink() for p in c["config_dir"].rglob("*")),"fresh config")
        shutil.copytree(c["config_dir"],folder)
        volumes=dict(API_VOLUME=l["api_volume"],WORKER_VOLUME=l["worker_volume"])
        api=folder/"api.json"
        fields=dict(USE="first",APPROVAL=self.path,STATE=c["state"],DIR=folder,BINDINGS=bindings,DSN_FILE=l["runtime"],
                    IMAGE=l["backend"],**volumes)
        need(pin(self.path)==self.sha,"changed founding")
        c["workspace_gate"].make(api,self.doc["members"],lambda:self.invoke("pc3","154",fields))
        self.nb("197",STEP="source",DIR=folder,API_SHA=pin(api),WORKER_SHA=pin(folder/"worker.json"),
                BINDINGS=bindings,BINDINGS_SHA=pin(bindings),OLD=l["old"],**fixed)
        def confirm(m):
            need(m[1]==BASE,"wrong server target")
            return BASE+" "+m[2]
        output=self.nb("155",marker="FOUNDED_SERVER_READY",steps=[(SURE,confirm)],ENV_FILE=l["env"],
            RECEIPT=c["receipt"],RECEIPT_SHA=c["receipt_pin"],NB193=l["nb193"],NB193_SHA=one(r' ([a-f0-9]{64}) \"\$NB193',self.b["193",1]),
            TENANT=c["tenant"],GATE="closed",**volumes)
        need("WORKSPACE_NODES 5" in output.splitlines(),"workspace count")
        c.update(config_dir=folder,api_pin=pin(api),env_file=l["env"],bindings=bindings)
        auth=l["auth_out"]
        log=self.nb("199b",ISSUER=self.f["issuer"],LOGIN_CA=self.f["login_ca"],DIR=folder,API_SHA=pin(api),OUT=auth)
        src=auth/"public/auth-config.js"
        expected=one("^("+HEX+")  "+re.escape(str(src))+"$",log)
        if "s13_screen_copy" in c:
            hosted()
            need(pin(src)==expected and c["s13_screen_copy"](c,src,expected) is True,"S13 screen copy")
        self.checkfile("pc5",self.f["screen"]/"auth-config.js",expected)
        with c["approval_screen"]():
            page=self.page()
            try:
                ids={m["id"] for m in self.doc["members"].values()}
                c["workspace_gate"].after_kill()
                page.get_by_test_id("kill-switch-active-banner").wait_for()
                page.get_by_role("button",name="Nodes 인벤토리",exact=True).click()
                from playwright.sync_api import expect
                for node in ids:
                    expect(page.get_by_test_id("node-status-badge-"+node)).to_have_text("ONLINE",timeout=60000)
                shown=page.locator('[data-testid^="node-status-badge-"]').evaluate_all(
                    "els => els.filter(e=>e.textContent.trim()==='ONLINE').map(e=>e.dataset.testid.slice('node-status-badge-'.length))")
                need(len(shown)==5 and set(shown)==ids,"five online, blocked")
                at=c["s12_restart_at"]
                fresh=db(c,"""SELECT node_id FROM inv.nodes WHERE tenant_id=%s AND status='online'
                         AND heartbeat_at>%s AND probe_started_at>%s""",c["tenant"],at,at)
                need(len(fresh)==5 and {k for k, in fresh}==ids,"five new signals")
                c["workspace_gate"].after_kill()
            finally:page.close()

    def check_pc5_others(self,node):
        # Linux-only exploration has no operator-owned containers to resume.
        text=self.call("pc5",cmd(PY,"-I","-c",LOOK5,node),"PC5_OTHERS_NONE")
        need(text.splitlines()==["PC5_OTHERS_NONE"],"PC5 operator action required")

    def pc5_engine(self,step):
        import boot_trial
        node=self.doc["members"]["node5"]["id"]
        if step=="look":
            return boot_trial.run5(self,"261",dict(step=step,node=node,line="none"),"PC5_OTHERS_NONE")
        need(step in ("stop","check","start"),"PC5 step")
        return boot_trial.run5(self,"235c",dict(step=step,node=node,repo=self.repo5,python=PY),
                               "PC5_NODE_ON" if step=="start" else "PC5_NODE_OFF")

    def boot(self):
        import boot_trial
        hosted()
        c,l=self.c,self.l
        check=c.get("k1_check")
        need(l["boot_method"]=="relay" and l.get("relay_trial") is True and callable(check)
             and "s13_boot_register" not in c and "boot_seconds" not in c,"file boot and K1 required")
        self.checkfile("pc5",l["boot_round"],"691e5f32dc9e0819fd55e7393ca9cab3f60387b6e6eca06aaf4383ba76c5f59d")
        for i in range(1,5):
            self.checkfile("pc"+str(i),"/usr/local/sbin/sv-round","e7c806ddae8c8693df80cd9e3699d8ae384c407ca8b2d8ac2a52fae0f71c612f")
            self.checkfile("pc"+str(i),l["relay_gate"],"8a2ca23e4a7f180289e58bb661c2f16720a34ac55cf5c4c208dfce31a0fef7f7")
        self.checkfile("pc5",l["boot_sign"],"8a4e33962ebdf5bde7bff60dc683cbcfd13e57bff0e2927635fb7fefd7a7d2e6")
        self.pc5_engine("look")
        self.pc5_engine("stop")
        times={}
        for i,slot in enumerate(SLOTS[:-1],1):
            pc="pc"+str(i)
            node=self.doc["members"][slot]["id"]
            began=time.monotonic()
            out=self.nb("10a",pc,LINEAGE="founding",SLOT=slot)
            need(one(r"^노드 (\S+)$",out)==node,"boot node")
            container=one("^컨테이너 ("+HEX+")$",out)
            request,h=public_line(out,"REQUEST",slot)
            transport=self.pc5("external",l["boot_round"],"boot",slot)
            def asked(child):
                child.expect_exact(f"[{slot}] 요청을 놓음 {h}.",timeout=100)
            def confirmed(child):
                child.expect_exact(f"[{slot}] 확인을 놓음 {g}.",timeout=100)
                child.expect_exact("서명할 폴더 "+str(folder)+"\r\n",timeout=30)
            with c["spawn"]("pc5",transport) as child:
                asked(child)
                need(0<=time.monotonic()-began<900,"request expired")
                start=time.monotonic()
                out=self.nb("10b",REQUEST=request,REQUEST_SHA=h,NODE=node,DSN_FILE=l["runtime"],TOOL=l["boot_tool"])
                grant,g=public_line(out,"GRANT",slot)
                folder=self.five/"handover"/("boot-"+g)
                confirmed(child)
                import pexpect
                child.sendintr()
                child.expect_exact("중단: KeyboardInterrupt",timeout=30)
                child.expect(pexpect.EOF,timeout=30)
                child.close()
                need(child.exitstatus==1 and child.signalstatus is None,"boot transport not stopped")
            self.pc5_engine("check")
            self.pc5_engine("look")
            need(check(slot,"boot") is True,"K1 refused")
            def remaining(minimum=0):
                now=time.monotonic()
                need(began<=start<=now and now-began<900 and now-start<300
                     and min(began+900,start+300)-now>=minimum,"boot request or grant expired")
                return now-start
            def sign(_):
                remaining(60)
                return "SIGN "+slot
            remaining(60)
            marker="BOOT_SIGNED "+slot+" "+g
            text=boot_trial.run5(self,"235a",dict(python=PY,repo=self.repo5,tool=l["boot_sign"],slot=slot,
                tenant=c["tenant"],epoch=c["epoch"],node=node,container=container,grant="relay",sha=g),
                marker,[("맞으면 SIGN "+slot+" 을 적으세요: ",sign),self.operator()])
            one("^BOOT_SIGNATURE ([0-9a-f]{128})$",text)
            remaining()
            with c["spawn"]("pc5",transport) as child:
                asked(child)
                confirmed(child)
                child.expect_exact("BOOT FILES DONE "+slot+" "+g,timeout=80)
                terminal_end(child)
            remaining()
            text=self.nb("10c",pc,GRANT=grant,GRANT_SHA=g,SIGNATURE="none")
            times[slot]=remaining()
            need(0<=times[slot]<300 and text.splitlines().count("BOOT_REGISTERED")==1,"boot registration")
        (stamp,),=db(c,"SELECT clock_timestamp()")
        self.pc5_engine("start")
        end=time.monotonic()+90
        while time.monotonic()<end:
            rows=db(c,"""SELECT 1 FROM inv.nodes WHERE tenant_id=%s AND node_id=%s AND status='online'
                         AND probe_started_at>%s AND heartbeat_at>%s""",c["tenant"],self.doc["members"]["node5"]["id"],stamp,stamp)
            if rows==[(1,)] and time.monotonic()<end:
                c["boot_seconds"]=times
                return
            time.sleep(2)
        need(False,"node5 signal missing")

READ_SPENT="""from pathlib import Path
import json,sys,stat
p=Path(sys.argv[1])
st=p.lstat()
assert p.resolve()==p and stat.S_ISREG(st.st_mode) and st.st_nlink==1 and st.st_uid==0 and not st.st_mode & 0o022
pairs=json.loads(p.read_bytes(),object_pairs_hook=list)
assert len(pairs)==2 and dict(pairs)==dict(planSha256=sys.argv[2],slot=sys.argv[3])
print("SPENT_MATCH",sys.argv[3])
"""

def public_line(text,key,slot):
    h=one("^BOOT_"+key+"_SHA ("+HEX+")$",text)
    if slot:return slot,h
    value=one("^BOOT_"+key+" ([A-Za-z0-9+/=]+)$",text)
    need(digest(base64.b64decode(value,validate=True))==h,"public digest")
    return value,h

def run(ctx,out,registered):
    hosted()
    room(ctx)
    x=Later(ctx)
    x.issue(out,registered)
    x.stop_and_backup()
    x.nodes()
    x.custody()
    x.servers()
    x.boot()
    ctx["workspace_gate"].after_kill()
    return ctx

LOOK5="""import json,sys,subprocess as sp
from pathlib import Path
def docker(*args):return sp.check_output(['docker',*args],text=True)
cid,=docker('ps','-aq','--no-trunc').split()
row,=json.loads(docker('inspect',cid))
state=row['State']
if not (row['Id']==cid and Path(row['Path']).name=='inv-node' and sys.argv[1] in row['Args'] and
        state['Status']=='running' and state['Running'] and not state['Paused'] and not state['Restarting']):
    sys.exit(2)
print('PC5_OTHERS_NONE')"""
STOP5="""import json,sys,subprocess as sp
from pathlib import Path
def docker(*args):return sp.check_output(['docker',*args],text=True)
ids=docker('ps','-q','--no-trunc').split()
if ids:
    cid,=ids
    row,=json.loads(docker('inspect',cid))
    assert Path(row['Path']).name=='inv-node' and sys.argv[1] in row['Args'] and row['HostConfig']['RestartPolicy']['Name'] in ('no','')
    docker('stop','-t','60',cid)
assert not docker('ps','-q','--no-trunc').strip()
print('PC5_NODE_OFF')"""
WRITE="""import pathlib,hashlib,os,sys,base64
os.umask(0o077)
p=pathlib.Path(sys.argv[1])
assert p.resolve()==p
p.parent.mkdir(parents=True,exist_ok=True,mode=0o700)
data=base64.b64decode(sys.stdin.buffer.read(),validate=True)
assert hashlib.sha256(data).hexdigest()==sys.argv[2]
with p.open('xb') as f:f.write(data)
"""
INSTALL="""from pathlib import Path
import hashlib,os,sys
os.umask(0o077)
src,dst=map(Path,sys.argv[1:3])
assert src.resolve()==src and dst.resolve()==dst
raw=src.read_bytes()
assert hashlib.sha256(raw).hexdigest()==sys.argv[3]
dst.parent.mkdir(mode=0o700,parents=True,exist_ok=True)
if not dst.exists():
    with dst.open('xb') as f:f.write(raw)
assert dst.read_bytes()==raw
"""
COPY5="""from pathlib import Path
import os,sys
os.umask(0o077)
src,dst=map(Path,sys.argv[1:])
assert src.resolve()==src and dst.resolve()==dst
dst.parent.mkdir(mode=0o700)
with dst.open('xb') as f:f.write(src.read_bytes())
"""
EXTRACT="""import tarfile,sys,hashlib,os
from pathlib import Path
os.umask(0o077)
tar,home=map(Path,sys.argv[1:3])
names={'node5/'+x for x in ['ca.pem','founding.json','node-cert.pem','peer-policy.json','signer.pub']}
with tarfile.open(tar) as t:
    assert len(t.getmembers())==6 and set(t.getnames())==names|{'node5'} and t.getmember('node5').isdir()
    assert all(t.getmember(n).isreg() for n in names)
    doc=t.extractfile('node5/founding.json').read()
    assert hashlib.sha256(doc).hexdigest()==sys.argv[3]
    if sys.argv[4]=='approval':
        target=home/'founding-approved/node5'
        target.mkdir(parents=True)
        with (target/'founding.json').open('xb') as f:f.write(doc)
    else:
        target=home/'node5'
        target.mkdir()
        for n in names:
            with (home/n).open('xb') as f:f.write(t.extractfile(n).read())
        for name,path in zip(['node-key.pem','limits.json'],sys.argv[5:],strict=True):
            with (target/name).open('xb') as f:f.write(Path(path).read_bytes())
"""

# Linux roles replace only Desktop transport, filesystem ACL checks and PowerShell.
# PC5's protected home and /etc/saintvision are two mounts of the same directory.
PC5="""import sys,os,runpy,json
from pathlib import Path
sys.path.insert(0,str(Path.cwd()/'tools'))
import node_bootstrap_windows as win
from node_transition_approval import secure
def local(path,owner_only=False):
    assert path.is_relative_to(win.TRUST) and '..' not in path.parts
    secure(path)
    assert path.is_dir() or path.stat().st_nlink==1
    assert not owner_only or not path.stat().st_mode & 0o077
    return path
win.secure=local
assert win.TRUST.samefile('/etc/saintvision')
import node_offline_renewal as regular
regular.TRUST=win.TRUST
name=sys.argv[1]
sys.argv=sys.argv[1:]
if name=='layout':
    import node_layout_fleet as fleet, renewal_relay as relay
    path,h,image,end=sys.argv[1:]
    raw=local(Path(path)).read_bytes()
    assert fleet.digest(raw)==h and sys.stdin.isatty() and sys.stdout.isatty()
    cfg=relay.decode(local(win.TRUST/'relay.json').read_bytes())
    routes=relay.routes(cfg)
    assert routes['node5'][0]=='/usr/bin/docker' and cfg['managerImage'] in routes['node5']
    fleet.run(relay.decode(raw),cfg['nodes'],{s:[*v[:-1],fleet.ENTRY] for s,v in routes.items()},image,end,
        gate=[*routes['node3'][:-1],'/opt/saintvision/layout-gate'],founding=h)
elif name=='s12_linux':
    from renewal_relay import decode
    path,op,h=sys.argv[1:]
    cfg=decode(local(win.TRUST/'relay.json').read_bytes())
    runpy.run_path(path)['run'](cfg,dict(operation=op,approvalDigest=h))
elif name=='external':
    sys.argv=sys.argv[1:]
    sys.path.insert(0,str(Path(sys.argv[0]).parent))
    runpy.run_path(sys.argv[0],run_name='__main__')
elif name=='inline':
    code=sys.argv.pop(1)
    exec(code,dict(globals(),__name__="__main__"))
else:
    runpy.run_module(name,run_name='__main__')
"""
