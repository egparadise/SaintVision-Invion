"""S5-S8 private hosted rehearsal. No initialization or fixture inserts."""
from pathlib import Path
from hashlib import sha256
from uuid import UUID
import json, os, re, shlex, time
from contextlib import contextmanager

BASE = "825de23c349467ee959921bf426ded0194bdb7a8"
RESTORE = "383ddb34c3bc658fe4808fc6d30b189e2c97652dae8bfc1cffc24c5d7538b92c"
HEX = r"[0-9a-f]{64}"
ORIGIN = "https://127.0.0.1:18443"
PY = "/opt/saintvision/venv/bin/python"
ORDER = {
    "S5": "@confirm-S4 167:hold 227 @seal @witness 167:release @carry @close-bootstrap",
    "S6": "199b 199c 157 @idp-enable 166 199d @measure 199e @prepare-enable @sign-enable 157 @enable",
    "S7": "158:stop @kill 158:worker 229d:worker 158:after 229d:observer 229d:verify 190c:table 190c:make",
    "S8": "51a 178 191 @inventory 169a 169b 151a",
}

def need(ok, label):
    if not ok:
        raise RuntimeError(label)

def pin(p):
    need(p.is_file() and not p.is_symlink(), "missing file")
    from hashlib import file_digest
    with p.open("rb") as stream:
        return file_digest(stream,"sha256").hexdigest()

def cmd(*args):
    return shlex.join(list(map(str, args)))

def collect(route, sources):
    """Local builder. Export only these verified strings to the hosted harness."""
    need(route["product"] == BASE, "preview product")
    out = {}
    def take(n, part, shell, digest):
        name, lang, raw = sources[n][part-1]
        need(lang == shell and sha256(raw.encode()).hexdigest() == digest, "source drift "+n)
        if n!="191":out[n, lang] = raw
    for n in ("T0","T1"):
        take(n, 1, "bash", route["support"][n])
    for stage, expected in ORDER.items():
        rows = [r for r in route["route"] if r["stage"] == stage]
        need([r["action"] for r in rows] == expected.split(), stage+" route")
        for r in rows:
            n = r["action"].split(":")[0]
            if n=="191":need([p["part"] for p in r["parts"]]==[1,2],"both transfer blocks")
            if n=="229d":continue  # Bound by db_stages.
            need(bool(r["parts"]) == (not n.startswith("@")), "route parts")
            for p in r["parts"]:
                take(n, p["part"], p["shell"], p["sha256"])
    return out

def render(raw, **values):
    def sub(m):
        if m[0].endswith("=''") and m[1] not in values:
            return m[0]
        v = str(values.pop(m[1]))
        need(v and not re.search(r"[\r\n\x00]",v), "blank input")
        return m[1]+"="+shlex.quote(v)
    result = re.sub(r"\b([A-Z][A-Z0-9_]*)='(?:<[^'\n]+>)?'", sub, raw)
    need(not values and "'<" not in result and "{{C19" not in result, "unfilled block")
    return result

def backup_script(raw, c, folder):
    pairs = ["restore_repo","service","service_file","pass_file","restore_python",None,"owner"]
    values = iter([folder if k is None else c[k] for k in pairs])
    need(raw.count("{{C19_PC3_RESTORE_SHA256}}")==1 and len(re.findall(r"'<[^']+>'",raw))==7,"51a fields")
    return re.sub(r"'<[^']+>'",lambda _:shlex.quote(str(next(values))),raw.replace("{{C19_PC3_RESTORE_SHA256}}",RESTORE))

def one(pattern, text):
    match, = re.findall(pattern, text, re.M)
    return match

def db(c, sql, *args):
    import psycopg
    with psycopg.connect(c["installer"]().strip().replace("postgresql+psycopg://","postgresql://"),connect_timeout=8) as con:
        con.read_only = True
        con.execute("SET LOCAL statement_timeout='10s'")
        return con.execute(sql, args).fetchall()

def grants_pin(c):
    rows=db(c,"""SELECT system_identifier::text,current_database(),d.oid::text,
        (SELECT jsonb_agg(to_jsonb(g) ORDER BY g.subject_id)::text
           FROM inv.operator_grants g WHERE g.tenant_id=%s)
        FROM pg_control_system(),pg_database d WHERE d.datname=current_database()""",c["tenant"])
    need(len(rows)==1 and rows[0][1]==c["database"] and rows[0][3],"operator list missing")
    return sha256(json.dumps([c["tenant"],*rows[0]],separators=(",",":")).encode()).digest()

def same_grants(c):
    need(grants_pin(c)==c["s6_grants"],"operator list changed")

def registered(c, reg):
    (raw,), = db(c, """SELECT d.document FROM inv.single_documents d JOIN inv.single_requests r
      ON r.tenant_id=d.tenant_id AND r.kind='document' AND r.ref=d.purpose||'/'||d.operation::text
      AND r.digest=d.sha256 AND r.approval_mode_version=d.approval_mode_version
      WHERE d.tenant_id=%s AND d.document_id=%s AND r.request_id=%s AND d.sha256=%s
      AND r.operator_person_id=%s AND d.approval_mode_version=%s AND r.expires_at>clock_timestamp()""",
      c["tenant"],reg["documentId"],reg["requestId"],reg["sha256"],c["requester"],c["mode_version"])
    need(sha256(raw).hexdigest()==reg["sha256"], "registered hash")
    return bytes(raw)

def room(c):
    from cryptography import x509
    cert = x509.load_pem_x509_certificate(c["cp_cert"].read_bytes())
    left = int(cert.not_valid_after_utc.timestamp()-time.time())
    need(left>14400 and time.monotonic()<c["job_deadline"], "temporary CP or job expiry")
    c["cp_remaining_seconds"] = left

def terminal_end(child):
    import pexpect
    child.expect(pexpect.EOF)
    child.close()
    need(child.exitstatus == 0 and child.signalstatus is None, "terminal exit")

# The Windows-only CLI dispatch is represented by the same Linux product functions.
ACK = """import sys, argparse
from pathlib import Path
sys.path.insert(0,str(Path(sys.argv[1]).parent))
import bootstrap_exchange as b
p=argparse.ArgumentParser(allow_abbrev=False)
p.add_argument('--tenant',required=True)
p.add_argument('--key',type=Path,required=True)
p.add_argument('action',choices=['ack'])
p.add_argument('--request',type=Path,required=True)
p.add_argument('--reviewed-sha256',required=True)
a=p.parse_args(sys.argv[2:])
b.gate.uuid_text(a.tenant)
raw=b.read(a.request)
b.require(b.gate.digest(raw)==a.reviewed_sha256,'request pin')
packet=b.parse(raw)
sig=b.acknowledge(b.TRUST,a.tenant,packet,b.unlock(a.key))
path=b.TRUST/'issuance'/'exchange'/(packet['request']['nonce']+'.ack')
if not path.exists():
    b.append(path,sig.encode())
b.require(b.read(path)==sig.encode(),'reply')
print('Public acknowledgement:',path.name)
"""

def check_limits(folder,pins):
    need(folder.resolve()==folder and set(pins)=={"node"+str(i) for i in range(1,6)},"limits directory")
    need({p.name for p in folder.iterdir()}=={n+".json" for n in pins},"limits file set")
    for name,digest in pins.items():
        path=folder/(name+".json")
        need(pin(path)==digest and path.stat().st_nlink==1,"changed node limit")

def approved_tools(c):
    from s1_s4 import restore_identity
    kit=c["restore_tools"]
    folder=kit["path"]
    files=kit["files"]
    need(folder==c["private"]/"approved-restore" and folder.resolve(strict=True)==folder
         and set(files)=={"verify.tar","pc4_restore.py","pc4_founding_restore.py"},"first restore kit")
    for name,expected in files.items():
        path=folder/name
        need(path.is_file() and not path.is_symlink() and path.stat().st_nlink==1 and pin(path)==expected,"S8 approved kit")
        if name!="verify.tar":need(pin(c["repo"]/"tools"/name)==expected,"launcher")
    need(restore_identity(c,folder,dict(files),kit["source_image"])==kit,"S8 restore identity")
    return kit

class Middle:
    def __init__(self,c):
        self.c=c
        self.f=c["middle"]
        self.blocks=c["middle_blocks"]

    def call(self,pc,script,marker=None):
        rc, text=self.c["channels"][pc](script,"")
        need(rc==0 and (not marker or marker in text),pc+" command")
        return text

    def script(self,n,pc,**kw):
        get=lambda key:self.blocks[key,"bash"]
        env=render(get("T1"),REPO=self.f["repos"][pc],APPROVED_SHA=BASE,PRIVATE=self.f["dirs"][pc])
        if n=="166":
            values=self.c["login_inputs"]["direct"]
            host=values["S0_LOGIN_HOST"]
            ident=values["S0_LOGIN_ID"]
            need(pc=="pc3" and values.get("S0_LOGIN_PORT")=="8443" and ident==values["IDP_ID"]==kw["IDP_ID"]==self.c["login_id"]
                 and re.fullmatch(HEX,ident) and re.fullmatch(r"[a-z0-9.-]+",host)
                 and self.c["issuer"].split("/")[2]==host,"S0 login target changed")
            env+="\nexport S0_LOGIN_HOST="+shlex.quote(host)+" S0_LOGIN_ID="+ident+" S0_LOGIN_PORT="+values["S0_LOGIN_PORT"]
        body=backup_script(get(n),self.f,self.folder) if n=="51a" else render(get(n),**kw)
        return "\n".join(("set -e",get("T0"),env,body))

    def block(self,n,pc,marker=None,**kw):
        rc,text=self.c["paste"](pc,self.script(n,pc,**kw),())
        need(rc==0 and (not marker or marker in text),"block "+n)
        if n=="166":
            flags=["ADMIN_LOGOUT_ACCEPTED","ADMIN_FILE_ABSENT","ADMIN_SESSION_CLEARED"]
            need([line for line in text.splitlines() if line in flags]==flags,"administrator logout incomplete")
        return text

    def mode(self,action,*args):
        c=self.c
        script="set +x\nset -eu\ncd "+shlex.quote(str(c["repo"]))+"\nIFS= read -r INV_PROVISION_DSN\nexport INV_PROVISION_DSN\nexec "+cmd(PY,"-B","tools/approval_mode.py",action,"--tenant",c["tenant"],*args)
        value=c["installer"]().strip()
        need(value and not re.search(r"[\r\n]",value),"installer")
        rc,out=c["run"](script,value+"\n")
        need(rc==0,"approval mode "+action)
        return json.loads(out)

    @contextmanager
    def pc2_window(self):
        from owner_prepare import KeyUse
        c=self.c
        need(self.call("pc2",KeyUse.HELD).strip()=="FREE","PC2 already held")
        def request(step):
            body=self.script("167","pc2",STEP=step,ACCESS=self.f["access"])
            return c["paste"]("pc2",body,())
        rc,out=request("hold")
        rows=[line for line in out.splitlines() if line.startswith("KEY_USE_CLEAR")]
        clear=rc==0 and len(rows)==1 and re.fullmatch(r"KEY_USE_CLEAR \d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ 중계 접속 [01]개",rows[0])
        ours=clear or KeyUse.STOPPED in out.splitlines()
        fault=None
        try:
            need(clear,"PC2 hold incomplete")
            yield
        except BaseException as exc:
            fault=exc
            raise
        finally:
            if ours:
                try:
                    rc,out=request("release")
                    replies=[line for line in out.splitlines() if line.startswith("RELEASED")]
                    need(rc==0 and replies in (["RELEASED"],["RELEASED. 멈춘 기록이 없습니다"]),"PC2 release")
                except Exception as cleanup:
                    c["phase"]("PC2-release-failed" if fault is None else "PC2-operation-and-release-failed")
                    if fault is not None:raise fault from cleanup
                    raise

    def carry(self):
        from relay_prepare import round_command
        with self.c["spawn"]("pc5",round_command(self.c,"carry")) as child:
            terminal_end(child)
            rows=[line for line in child.before.splitlines() if "CARRIED" in line]
            need(len(rows)==1 and re.fullmatch(r"CARRIED (?:[1-9][0-9]* 파일|0 파일\. 새로 옮길 것이 없습니다)",rows[0]),"carry result")

    def seal(self):
        c,f=self.c,self.f
        room(c)
        need("CAPACITY_CONFIRMED enough=true" in c["capacity_confirm"].splitlines(), "S4 capacity")
        home=c["trust"]/"issuance"/"bootstrap"/c["tenant"]
        need(pin(home/"installation.json")==c["installation_pin"] and not (home/"closure.json").exists()," S3 ledger")
        with self.pc2_window():
            self.block("227","pc2",**f["code_check"])
            with c["spawn"]("pc2",cmd(PY,"-B",f["exchange"],"--tenant",c["tenant"],"--key",f["issuer_key"],"seal")) as child:
                child.expect_exact("Key passphrase: ")
                child.sendline(c["answer"]("issuer"))
                child.expect(r"Public request: ([a-f0-9]{64}\.json) SHA256 ("+HEX+")")
                name,review=child.match.groups()
                child.expect_exact("then press Enter: ")
                c["copy"]("pc2",f["ex2"]/name,"pc5",f["ex5"]/name,review)
                with c["spawn"]("pc5",cmd(PY,"-I","-B","-c",ACK,f["ack"],"--tenant",c["tenant"],"--key",f["bootstrap_key"],"ack","--request",f["ex5"]/name,"--reviewed-sha256",review)) as witness:
                    witness.expect_exact("Key passphrase: ")
                    witness.sendline(c["answer"]("bootstrap"))
                    ack=name[:-5]+".ack"
                    witness.expect_exact("Public acknowledgement: "+ack)
                    terminal_end(witness)
                ackpin=self.call("pc5",cmd("sha256sum",f["ex5"]/ack)).split()[0]
                c["copy"]("pc5",f["ex5"]/ack,"pc2",f["ex2"]/ack,ackpin)
                child.sendline("")
                child.expect_exact("Closed.")
                terminal_end(child)
        c["phase"]("S5-PC5-carry")
        self.carry()
        c["phase"]("S5-close-bootstrap")
        incoming=Path("/etc/saintvision/handover/closure/closure.json")
        digest=pin(incoming)
        c["copy"]("pc3",incoming,"pc3",home/"closure.json",digest)
        need(pin(home/"closure.json")==digest,"closure transport")
        result=self.mode("close-bootstrap")
        need(result["ledgerSha256"]==digest and result["planSha256"]==c["installation_pin"] and result["closedAt"],"closure")
        c["closure_pin"]=digest
        print("S5_CLOSE_BOOTSTRAP_LEDGER_MATCH",flush=True)

    def screen_prepare(self):
        f,c=self.f,self.c
        src=f["auth_out"]/"public/auth-config.js"
        log=self.block("199b","pc3",ISSUER=f["issuer"],LOGIN_CA=f["login_ca"],DIR=c["config_dir"],API_SHA=f["api_pin"],OUT=f["auth_out"])
        auth=one("^("+HEX+")  "+re.escape(str(src))+"$",log)
        root=f["screen"]
        c["copy"]("pc3",src,"pc5",root/"auth-config.js",auth)
        names={"known_hosts","nginx.exe","mime.types","portal-gateway.conf.template","nginx.conf"}
        need(set(f["checks"])==names,"screen inputs")
        for name,expected in f["checks"].items():
            need(self.call("pc5",cmd("sha256sum",root/name)).split()[0]==expected,"screen file")
        args=[f["pc3_ip"],f["issuer"],BASE,f["web"],auth,f["leaf"]]
        log=self.call("pc5", "cd "+shlex.quote(str(root))+" && "+cmd(PY,"-B","-c","import screen_setup,sys; screen_setup.seal(*sys.argv[1:])",*args))
        self.screen_pin=one("^SCREEN PIN ("+HEX+")$",log)

    @contextmanager
    def screen(self):
        f,c=self.f,self.c
        self.block("199d","pc3")
        try:
            code="""import sys,json,screen
from pathlib import Path
from hashlib import sha256
home=screen.HOME
raw=(home/'screen.json').read_bytes()
screen.check(sha256(raw).hexdigest()==sys.argv[1],'seal')
site=json.loads(raw,object_pairs_hook=screen.unique)
screen.check(set(site['pins'])==screen.NAMES,'files')
for n,p in site['pins'].items():
    a=home/n
    screen.check(a.resolve()==a and a.stat().st_nlink==1 and sha256(a.read_bytes()).hexdigest()==p,'file')
with screen.active(home,site,Path('/usr/bin/ssh'),home/'nginx.exe'):
    print('SCREEN READY',flush=True)
    input()
"""
            with c["spawn"]("pc5","cd "+shlex.quote(str(f["screen"]))+" && "+cmd(PY,"-B","-c",code,self.screen_pin)) as ch:
                ch.expect_exact("SCREEN READY")
                try:
                    yield
                finally:
                    ch.sendline("")
                    terminal_end(ch)
        finally:
            self.block("199e","pc3")
            self.call("pc5","set -eu\nports=$(ss -Hln 'sport = :18081 or sport = :18443')\ntest -z \"$ports\"")

    def page(self):
        page=self.c["browser"].new_page()
        self.c["login"](page)
        page.get_by_role("button",name="보안·감사 (S08)",exact=True).click()
        return page

    def login(self):
        c,f=self.c,self.f
        self.screen_prepare()
        self.block("157","pc3","APPROVALS_OPEN 0",TENANT=c["tenant"])
        need(set(f["idp_fields"])=={"REALM","ORIGIN","OWNER_ID","PRIVATE","IDP_ID","REALM_ID"} and f["idp_fields"]["ORIGIN"]==ORIGIN and f["idp_fields"]["IDP_ID"]==f["idp_id"],"S2 identity")
        if "login_step" in c:
            need(c["login_admin"](c) is True,"S2 administrator")
        else:c["admin_login"]()
        try:
            if "login_step" in c:
                need(c["login_step"](c,"enable").splitlines().count("OK enable")==1,"S2 enable")
            else:
                self.call("pc3","set -eu\ncd "+shlex.quote(str(c["repo"]))+"\n"+cmd("env",*[k+"="+str(v) for k,v in f["idp_fields"].items()],"bash","deploy/intranet/idp-approval-client.sh","enable"),"OK enable")
        finally:
            self.block("166","pc3","ADMIN_SESSION_CLEARED",IDP_ID=f["idp_id"],ADMIN=f["admin"])
        with self.screen():
            page=self.page()
            start=time.monotonic()
            page.get_by_test_id("login-check-start").click()
            c["realm"].sign_in(page,"requester")
            def field(label):
                return page.get_by_text(label,exact=True).locator("xpath=following-sibling::dd/code").inner_text().strip()
            need(page.get_by_test_id("login-check-result").get_attribute("data-passed")=="true","login refused")
            measurement=str(UUID(field("확인 번호")))
            result=field("결과 해시")
            need(time.monotonic()-start<300 and re.fullmatch(HEX,result),"login proof")
            page.close()
        doc=c["private"]/"enable.json"
        sig=c["private"]/"enable.sig"
        got=self.mode("prepare-enable","--user-id",f["user_id"],"--measurement",measurement,
            "--receipt-spki",f["receipt_spki"],"--decision",f["decision"],"--reason",f["reason"],"--out",doc)
        digest=pin(doc)
        data=json.loads(doc.read_bytes())
        need(digest==got["documentSha256"] and data["tenant"]==c["tenant"] and data["measurementId"]==measurement
             and data["measurementResultSha256"]==result and data["receiptSpki"]==f["receipt_spki"]
             and data["decisionSha256"]==pin(f["decision"]),"enable evidence")
        remote=f["dirs"]["pc5"]/doc.name
        c["copy"]("pc3",doc,"pc5",remote,digest)
        with c["spawn"]("pc5",cmd(PY,f["repos"]["pc5"]/"tools/approval_mode.py","sign-enable","--document",remote,"--key",f["owner_key"],"--out",remote.with_suffix(".sig"))) as child:
            child.expect_exact("Key passphrase: ")
            child.sendline(c["answer"]("owner"))
            terminal_end(child)
        remote_sig=remote.with_suffix(".sig")
        c["copy"]("pc5",remote_sig,"pc3",sig,self.call("pc5",cmd("sha256sum",remote_sig)).split()[0])
        self.block("157","pc3","APPROVALS_OPEN 0",TENANT=c["tenant"])
        enabled=self.mode("enable-single","--document",doc,"--signature",sig,"--confirm",digest)
        status=self.mode("status")
        last=status["changes"][-1]
        need(status["historyIntact"] and status["mode"]==enabled["mode"]=="single-operator"
             and status["version"]==enabled["version"]==last["version"]==data["previousVersion"]+1
             and last["documentSha256"]==enabled["documentSha256"]==digest
             and last["operatorPersonId"]==data["operatorPersonId"] and status["firstCertificatePathClosedAt"],"enable status")
        c.update(requester=str(UUID(data["operatorPersonId"])),mode_version=status["version"],enable_pin=digest)

        c["s6_grants"]=grants_pin(c)

    def api_only(self):
        active=set(self.call("pc3","docker ps --format '{{.Names}}'").splitlines())
        need("saintvision-control-plane" in active and not active.intersection(
            {"saintvision-worker","saintvision-observer","control-plane-approval-only"}),"S4 API only")

    def old_check(self,when):
        c=self.c
        text=self.block("158","pc3",STEP="check",WHEN=when,PG=c["db_container"],DB=c["database"])
        if when=="after":
            return one(r"^OLD_RUNS_CANCELLED 4 ([0-9a-f]{12}) 증거 4 전달 8$",text)
        ident,digest=one(r"^OLD_RUNS_SAME "+when+r" ([0-9a-f]{12}) ("+HEX+")$",text)
        need(digest==c["old_runs_pin"],"old archive changed")
        return ident

    def pending(self):
        rows=db(self.c,"""SELECT to_jsonb(r) FROM inv.runs r
          WHERE state NOT IN ('succeeded','failed','cancelled') ORDER BY tenant_id,run_id""")
        need(len(rows)==4 and sorted(r["state"] for r, in rows)==["awaiting_approval","draft","draft","draft"]
             and all(r["tenant_id"]==self.c["tenant"] for r, in rows),"four pending")
        return [row for row, in rows]

    def cancelled(self,before):
        rows=db(self.c,"""SELECT to_jsonb(r),
          (SELECT jsonb_agg(jsonb_build_array(o.sequence,o.event_type,o.payload->>'reason',
                   coalesce(o.payload->>'state',o.payload->'run'->>'state')) ORDER BY o.sequence)
           FROM inv.outbox o WHERE o.tenant_id=r.tenant_id AND o.run_id=r.run_id
             AND o.sequence > r.event_sequence-2)
          FROM inv.runs r WHERE r.tenant_id=%s AND r.run_id::text=ANY(%s) ORDER BY r.tenant_id,r.run_id""",
          self.c["tenant"],[r["run_id"] for r in before])
        need(len(rows)==len(before)==4,"missing run")
        for old,(new,events) in zip(before,rows,strict=True):
            seq=old["event_sequence"]
            expected=old|dict(state="cancelled",version=old["version"]+1,event_sequence=seq+2)
            if "updated_at" in old:expected["updated_at"]=new["updated_at"]
            need(new==expected and events==[
                [seq+1,"inv.run.state_changed",None,"cancelled"],
                [seq+2,"inv.containment.run_cancelled","kill_switch","cancelled"]],"unexpected cancellation")

    def start_after_kill(self,identity,before,end):
        c=self.c
        checked=False
        def check_pending(ctx):
            nonlocal checked
            need(ctx is c and not checked and c["kill_202"] is True and time.monotonic()<end,"worker order")
            need(self.old_check("worker")==identity and self.pending()==before,"changed runs")
            need(db(c,"SELECT kill_switch,approval_mode_version FROM inv.tenant_controls WHERE tenant_id=%s",
                    c["tenant"])==[(True,c["mode_version"])],"kill not committed")
            same_grants(c)
            checked=True
            return True
        c.update(kill_202=True,check_pending=check_pending)
        try:
            need(c["start_worker"](c) is True and checked,"worker gate")
        finally:
            c.pop("check_pending",None)
            c.pop("kill_202",None)
        while time.monotonic()<end:
            if self.stopped():
                need(self.old_check("after")==identity,"cancelled identity")
                self.cancelled(before)
                need(self.stopped() and c["start_observer"](c) is True and self.stopped(),"five services")
                c.update(session=c["browser"],approval_screen=self.screen)
                print("S7_FOUR_CANCELLED_FIVE_SERVICES",flush=True)
                return
            time.sleep(1)
        raise RuntimeError("pending work")

    def stop(self):
        c=self.c
        need(c["cancel_confirmed"] is True,"cancellation not authorized")
        with self.screen():
            page=self.page()
            page.get_by_test_id("containment-single-mode").wait_for()
            page.get_by_test_id("containment-operation").select_option("kill")
            page.get_by_test_id("containment-reason").select_option(self.f["kill_reason"])
            self.api_only()
            identity=self.old_check("stop")
            before=self.pending()
            same_grants(c)
            end=time.monotonic()+300
            with page.expect_response(lambda r:r.request.method=="POST" and r.url.endswith("/operations/kill-switch"),timeout=295000) as reply:
                page.get_by_test_id("containment-propose").click()
            response=reply.value
            need(response.status==202 and response.json()["applied"] is True and time.monotonic()<end,"kill result")
            page.close()
        self.start_after_kill(identity,before,end)

    def stopped(self):
        c=self.c
        return db(c,"""SELECT kill_switch,approval_mode,approval_mode_version,
            (SELECT count(*) FROM inv.runs WHERE state NOT IN ('succeeded','failed','cancelled')),
            (SELECT epoch::text FROM inv.control_epoch WHERE singleton)
            FROM inv.tenant_controls WHERE tenant_id=%s""",c["tenant"])==[(True,"single-operator",c["mode_version"],0,c["epoch"])]

    def limits(self):
        c=self.c
        l=c["later"]
        home=Path("/etc/saintvision/handover")
        folder=home/"limits"
        args={k:l["capacity"][k] for k in ("NODE1","NODE2","NODE3","NODE4","NODE5")}
        args["PUBLIC"]=c["config_dir"]/"renewal-public.json"
        need(self.stopped() and not folder.exists() and not folder.is_symlink(),"fresh limits")
        text=self.block("190c","pc3","NODE_LIMITS_OK table",STEP="table",TABLE_SHA="none",OUT="none",**args)
        table=one("^TABLE_SHA256 ("+HEX+")$",text)
        need(c["approve_limits"](text,table) is True,"limit table not approved")
        made=self.block("190c","pc3","NODE_LIMITS_OK make",STEP="make",TABLE_SHA=table,OUT=folder,**args)
        need(one("^TABLE_SHA256 ("+HEX+")$",made)==table,"limit table changed")
        pins={"node"+str(i):one("^LIMITS node"+str(i)+" ("+HEX+")$",made) for i in range(1,6)}
        check_limits(folder,pins)
        c.update(limit_table_pin=table,limits=pins)

    def backup(self):
        need(self.c["backup_check"](self.c) is True,"S8 backup binding")
        c,f=self.c,self.f
        from s1_s4 import transfer
        from snapshot_gate import credentials
        need(c["backup_credentials"]==credentials(),"S8 service")
        f.update(backup=c["private"]/"s8-backup",
                 restore_repo=c["restore_repo"],restore_python=c["python"],owner=c["founding_owner"],**credentials())
        self.folder=f["backup"]
        need(not self.folder.exists() and self.stopped(),"new backup required")
        output=self.block("51a","pc3","transferSha256")
        data,=[json.loads(x) for x in output.splitlines() if x.startswith("{")]
        digest=data["transferSha256"]
        need(data["revision"]=="0091_single_operator_approval" and pin(self.folder/"manifest.json")==digest,"backup source")
        manifest=json.loads((self.folder/"manifest.json").read_bytes())
        (system,oid),=db(c,"SELECT system_identifier::text,oid::text FROM pg_control_system(),pg_database WHERE datname=current_database()")
        need(manifest["operational"]["systemIdentifier"]==system and str(manifest["sourceOid"])==oid and
             manifest["ledgerOwner"]==c["founding_owner"]==f["owner"] and self.stopped(),"backup database")
        kit=approved_tools(c)
        tar=kit["files"]["verify.tar"]
        launcher=kit["files"]["pc4_restore.py"]
        program=self.blocks["T0","bash"]+"\n"+render(self.blocks["178","bash"],PROFILE="extended",OWNER=f["owner"],
            TOOLS=kit["image"],POSTGRES=c["pg_ids"]["pc4"],DIGEST=c["pg_digest"],
            TAR_SHA=tar,LAUNCHER_SHA=launcher,PIN=digest)
        with c["spawn"]("pc4-user",program) as pc4:
            pc4.expect(r"WORK (/\S+/saintvision-share/pc4-check\.\w{8})\r?\n")
            work=Path(pc4.match[1])
            pc4.expect(r"번호 ([0-9]{4}): ")
            code=pc4.match[1]
            transfer(c,work,"S8",self.folder)
            pc4.sendline("COPIED "+code)
            pc4.expect(r"("+HEX+r")  pc4-restore.json\r?\nPC4_RESTORE_OK")
            result_pin=pc4.match[1]
            pc4.expect_exact("PC3 화면에 나온 해시를 적으세요: ")
            returned=transfer(c,work,"S8",seen={"pc4-restore.json":result_pin})/"pc4-restore.json"
            need(pin(returned)==result_pin and pin(self.folder/"manifest.json")==digest,"PC3 return")
            receipt=json.loads(returned.read_bytes())
            need(receipt["manifestSha256"]==digest and receipt["archiveSha256"]==manifest["archiveSha256"]==pin(self.folder/"snapshot.dump")
                 and receipt["pinConfirmed"] is True and receipt["network"]=="none" and receipt["removed"] is True,"restore receipt")
            pc4.sendline(result_pin)
            pc4.expect_exact("PC4_COPY_REMOVED")
            terminal_end(pc4)
        self.call("pc4-user",'set -eu\nids=$(docker ps -aq --filter name=pc3-restore-)\nvol=$(docker volume ls -q --filter name=pc3-restore-)\ntest -z "$ids$vol"\n'+cmd("test","!","-e",work/"copy"))
        c.update(backup_pin=digest,restore_pin=result_pin,archive_pin=receipt["archiveSha256"],restore_result=returned)

    def inventory(self):
        c,f=self.c,self.f
        need(self.stopped() and pin(c["trust"]/"issuance/bootstrap"/c["tenant"]/"closure.json")==c["closure_pin"],"state")
        rows=db(c,"SELECT node_id,status FROM inv.nodes WHERE tenant_id=%s",c["tenant"])
        need(rows and {n for n,_ in rows}==set(f["legacy_ids"]) and all(x=="offline" for _,x in rows),"legacy")
        need(db(c,"""SELECT NOT EXISTS(SELECT FROM inv.execution_sessions WHERE tenant_id=%s AND node_state<>'stopped')
            AND NOT EXISTS(SELECT FROM inv.resource_leases WHERE tenant_id=%s AND released_at IS NULL)""",
            c["tenant"],c["tenant"])==[(True,)],"sessions or leases")
        need(len(f["addresses"])==len(set(f["addresses"]))==5 and not f["original_matches"],"inventory")
        need(set(c["bound_files"])<=set(f["pins"]) and all(pin(p)==v for p,v in f["pins"].items()),"S3 proof")
        linux=("pc1","pc2","pc3","pc4")
        for pc in linux:
            path,expected=f["stop_keys"][pc]
            need(self.call(pc,cmd("sha256sum",path)).split()[0]==expected,"operator key")
            self.block("169a",pc,"OLD_NODES_OFF ")
        # Same inv-node state and restart policy predicates as 169b on the PC5 Linux daemon.
        self.call("pc5",OLD,"OLD_NODES_OFF ")
        for pc in linux:
            roles=["endpoint","observe","backup","s14-install"]
            if pc=="pc3":
                roles+=["gate","close","s14-check"]
            if pc=="pc4":
                roles+=["release"]
            for role in roles:
                self.block("151a",pc,"LAYOUT_COMMAND_READY "+role,ROLE=role,TOOLS="/opt/saintvision/repo/tools",
                           PY=PY,SSH_USER="none",STATE=c["state"] if role in ("gate","close") else "none")
        room(c)
        need(self.stopped(),"gate changed")
        c["read_registered"]=lambda reg:registered(c,reg)

OLD = """set -euo pipefail
ids=$(docker ps -aq --no-trunc)
n=0
for id in $ids; do
  row=$(docker inspect --format '{{.Path}}|{{.State.Status}}|{{.HostConfig.RestartPolicy.Name}}|{{.Name}}' "$id")
  IFS='|' read -r program status policy name <<<"$row"
  [[ ${program##*/} == inv-node ]] || continue
  [[ $status == exited || $status == created || $status == dead ]]
  [[ $policy == no || -z $policy ]]
  n=$((n+1))
done
echo "OLD_NODES_OFF $n"
"""

def run(ctx):
    need(os.environ.get("GITHUB_ACTIONS")=="true" and os.environ.get("RUNNER_ENVIRONMENT")=="github-hosted"
         and os.environ.get("GITHUB_REF")=="refs/heads/ci/codex/new-inputs-s04" and os.geteuid()==0,"hosted only")
    need(ctx["product"]==BASE and ctx["origin"]==ORIGIN and ctx["cancel_confirmed"] is True,"preview binding")
    need(ctx["trust"]==Path("/etc/saintvision/node-transition-approval") and
         pin(ctx["repo"]/"tools/pc3_restore.py")==RESTORE,"product tree")
    need(ctx["cp_cert"]==ctx["bound_files"][3] and pin(ctx["bound_files"][0])==ctx["installation_pin"],"S3 binding")
    if "screen_container" in ctx:
        from trial_screen import LinuxScreen
        m=LinuxScreen(ctx)
    else:m=Middle(ctx)
    for action in (m.api_only,m.seal,m.api_only,m.login,m.stop,m.limits,m.backup,m.inventory):
        try:
            action()
        except Exception:
            raise RuntimeError("S5-S8 stopped at "+action.__name__) from None
    return ctx
