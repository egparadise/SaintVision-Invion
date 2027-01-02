"""Hosted continuity after front_s0. No replacement database, idp or browser identity."""
import os,re,shlex
from pathlib import Path
from continuity import require
from preparation import BASE,render

def paste(c,pc,tag,values,marker,*,t1=False,steps=()):
    b=c["db_blocks"]
    c["phase"]("NB-"+tag+"-"+pc)
    src=b[tag] if tag in b else c["s0"][tag,1]
    prefix=b["T0"]+"\n"
    if t1:prefix+=render(b["T1"],REPO=c["repo"],APPROVED_SHA=BASE,PRIVATE=c["private"])+"\n"
    rc,text=c["prompt"](pc,prefix+render(src,**values),steps)
    text=text.replace("\r","")
    require(rc==0 and marker in text and "종료 코드 0" in text.splitlines() and "event not found" not in text,tag+" failed")
    return text

def stop_node(c,pc):
    from contextlib import nullcontext
    from db_stages import one
    require(pc in ("pc1","pc2","pc3","pc4") and len(set(c["old_node_ids"]))==4,"node list")
    args={k:c["old_args"][k] for k in ("DB","DB_NAME","DB_USER")}
    args.update(TENANT=c["tenant"],NODES=c["old_node_ids"][int(pc[-1])-1])
    def check():paste(c,"pc3","228b",args,"NODE_WORK_NONE ",t1=True)
    check()
    with c["around_old_stack"](c,"node") if pc=="pc3" else nullcontext():
        rc,host=c["channels"][pc]("hostname","")
        host=host.strip()
        require(rc==0 and re.fullmatch("[a-zA-Z0-9_.-]+",host),"node host")
        out=paste(c,pc,"228a",dict(STEP="look",PIN="none"),"OLD_NODE_PIN ")
        pin=one(out,"OLD_NODE_PIN")
        paste(c,pc,"228a",dict(STEP="stop",PIN=pin),"OLD_NODE_STOPPED ",steps=[
            (re.compile(r"번호 ([1-9][0-9]{3}): "),lambda m:host+" "+m[1])])
    check()
    c.setdefault("stopped_nodes",{})[pc]=pin

def restore_tools(c):
    from db_stages import pin
    dest=c["private"]/"approved-restore"
    text=paste(c,"pc3","163a",dict(SOURCE=c["repo"],APPROVED_SHA=BASE,EXPORT=dest),"TOOLS sha256:")
    image,=re.findall(r"(?m)^TOOLS (sha256:[a-f0-9]{64})$",text)
    files={f:pin(dest/f) for f in ("verify.tar","pc4_restore.py","pc4_founding_restore.py")}
    for f,digest in files.items():require(text.splitlines().count(digest+"  "+f)==1,"restore pin")
    c["restore_tools"]=dict(path=dest,files=files,image=image)
    first=c["s0_result"]["backup_folder"]
    now=paste(c,"pc4","215c",dict(FOLDER=first["folder"],CHECK="prepare"),"BACKUP_RECORD_PREPARED ")
    require("BACKUP_RECORD_PREPARED "+first["check"] in now.splitlines() and "확정 핀 시험 위치 "+first["place"] in now.splitlines(),"PC4 folder changed")

def login(c,first):
    import cold_login,s2_stage,trial_realm
    from db_stages import cmd
    from playwright.sync_api import sync_playwright
    a=c["s0_inputs"]["admin"]
    require(a["OWNER_ID"]==c["login_owner"] and a["IDP_ID"]==c["login_id"],"owner continuity")
    fields={k:a[k] for k in ("REALM","REALM_ID","OWNER_ID")}
    fields.update(REPO=c["repo"],PYTHON_BIN=c["python"],PRIVATE=c["private"]/"approval")
    record=c["private"]/"registration"
    for p in fields["PRIVATE"],record:p.mkdir(mode=0o700)
    c["login_inputs"]=dict(public=fields,record=record,first=first,admin=a["ADMIN"],direct=c["s0_inputs"]["login"],
        review=c["s0_result"]["login_review"],needs_open=True)
    def admin(ctx):
        line,=[x for x in ctx["s0"]["200t",1].splitlines() if x.startswith("docker exec -it ") and "config credentials" in x]
        rc,_=ctx["prompt"]("pc3","set +x\nIDP_ID="+shlex.quote(a["IDP_ID"])+"\nADMIN="+shlex.quote(a["ADMIN"])+"\n"+line,
            [(re.compile("(?i)password:"),ctx["answer"]("login-admin"))])
        return rc==0
    def step(ctx,name):
        ctx["phase"]("S2-"+name)
        env=dict(os.environ,**{k:str(v) for k,v in fields.items()},IDP_ID=c["login_id"],ORIGIN=c["origin"])
        if name!="inspect":env["IMPACT_ACCEPTED"]="yes"
        result=cmd("bash","deploy/intranet/idp-approval-client.sh",name,cwd=c["repo"],env=env)
        if name=="inspect":require("others_pending False" in result and "owner_registered False" in result,"OTP baseline")
        return result
    def dns(ctx):
        require(ctx["pc5_login_dns"](ctx,ctx["s0"]["200s",1]) is True,"DNS review")
        return ctx["s0_inputs"]["login"]["S0_DNS_SHA256"]
    def enroll(ctx):
        folder=Path("/root/.pki/nssdb")
        folder.mkdir(parents=True,exist_ok=True)
        store="sql:"+str(folder)
        if not (folder/"cert9.db").exists():cmd("certutil","-N","--empty-password","-d",store)
        cmd("certutil","-A","-d",store,"-t","C,,","-n","S2-login","-i",ctx["login_ca"])
        with sync_playwright() as pw:
            browser=pw.chromium.launch(headless=True,args=["--no-proxy-server"])
            try:return ctx["realm"].enroll(browser)
            finally:browser.close()
    users=dict(l.split("=",1) for l in Path("/srv/trial-idp/env-users").read_text().splitlines())
    require(users["SV_USER1"]=="trial.owner" and "realm" not in c,"trial identity")
    c.update(realm=trial_realm.TrialLogin(c["issuer"],users["SV_USER1_PASSWORD"],c["phase"]),
        login_admin=admin,login_step=step,review_dns=dns,register_mfa=enroll,cold_backup=cold_login.cold)
    require(s2_stage.run(c) is c and c["login_backup"] is c["cold_records"]["S2"],"S2 return")
    c["approval_home"]=fields["PRIVATE"]

def run(c):
    from job_channels import hosted
    import cold_login,old_runs
    hosted()
    require(c["product"]==BASE==c["manifest"]["product"] and c["s0_result"]["admin_cleared"] is True,"S0 required")
    require("cold_records" not in c and c["targets"].keys()=={"old"},"run once")
    old_runs.intact(c)
    first=cold_login.cold(c,"S1")
    stop_node(c,"pc4")
    restore_tools(c)
    c["phase"]("S1-complete")
    login(c,first)
    c["phase"]("S2-complete")
    old_runs.intact(c)
    raise RuntimeError("S3-pre not assembled")

def pc4_setup(c):
    from db_stages import pin,docker,REF
    import subprocess,tempfile
    from job_channels import hosted
    hosted()
    require("pc4" in c["stopped_nodes"],"PC4 node not stopped")
    c["phase"]("229b-pc4-setup")
    def remote(script,data=""):
        rc,out=c["channels"]["pc4"]("set -euo pipefail\numask 077\n"+script,data)
        require(rc==0,"PC4 setup")
        return out.strip()
    pc4=docker("inspect","-f","{{.Id}}","pc4")
    require(re.fullmatch("[0-9a-f]{64}",pc4) and remote("docker info -f '{{.ID}}'")!=docker("info","-f","{{.ID}}"),"shared daemon")
    image=c["data_inputs"]["PG_IMAGE_ID"]
    with tempfile.TemporaryFile() as tar:
        subprocess.run(["docker","save","postgres:16-alpine"],stdout=tar,stderr=subprocess.PIPE,check=True,timeout=300)
        tar.seek(0)
        subprocess.run(["docker","exec","-i",pc4,"docker","load","-q"],stdin=tar,capture_output=True,check=True,timeout=300)
    require(remote("docker image inspect -f '{{.Id}}' postgres:16-alpine")==image,"PC4 PG image")
    root=Path("/root/continuous/move/pc4")
    kit=root/"kit"
    remote("mkdir -p /root/continuous/move\nmkdir "+str(root)+" "+str(kit)+" "+str(root/"bundle"))
    for name in ("move.sh","move68.py","replace_guard.py","approved-ref.json"):
        src=c["ref"] if name=="approved-ref.json" else c["kit"]/name
        expected=REF if name=="approved-ref.json" else c["manifest"]["move"][name]
        require(pin(src)==expected,"transfer source")
        path=kit/name
        require(remote("set -C\ncat > "+str(path)+"\nsha256sum < "+str(path),src.read_bytes().decode()).split()==[expected,"-"],"PC4 kit bytes")
    remote("""cd /root/continuous/move/pc4
POSTGRES_PASSWORD="$(openssl rand -hex 32)"
[[ $POSTGRES_PASSWORD =~ ^[0-9a-f]{64}$ ]]
export POSTGRES_PASSWORD
printf '[move]\nhost=127.0.0.1\nport=25435\ndbname=saintvision\nuser=postgres\n' >service
printf '127.0.0.1:25435:saintvision:postgres:%s\n' "$POSTGRES_PASSWORD" >pass
docker run -d --pull=never --name trial-independent --network host -e PGPORT=25435 -e POSTGRES_PASSWORD -e POSTGRES_DB=saintvision postgres:16-alpine postgres -c listen_addresses=127.0.0.1 -p 25435 >/dev/null
export PGSERVICEFILE="$PWD/service" PGPASSFILE="$PWD/pass" PGSERVICE=move
for i in {1..90}; do if psql -XAtqc 'select 1' 2>/dev/null | grep -qx 1; then exit 0; fi; sleep 1; done
exit 1""")
    local=c["prepared"]["pc4"]
    target=dict(kit=kit,repo=local["repo"],py=local["python"],sha=BASE,service=root/"service",bundle=root/"bundle",
        ref=kit/"approved-ref.json",refpin=REF,space_record=root/"space.json",space_pin=c["space_pin"])
    target["pass"]=root/"pass"
    c["targets"]["pc4"]=target
    def observe():
        require(docker("inspect","-f","{{.Id}}","pc4")==pc4,"PC4 changed")
        value=remote("""cd /opt/saintvision/repo
export PGSERVICEFILE=/root/continuous/move/pc4/service PGPASSFILE=/root/continuous/move/pc4/pass PGSERVICE=move
/opt/saintvision/venv/bin/python -IB - <<'PY'
import sys
sys.path[:0]=['/root/continuous/move/pc4/kit','tools','src','services/control-plane/src']
import move68
with move68.connect() as db:
    print(move68.identity(db))
PY""")
        require(re.fullmatch("[a-f0-9]{64}",value),"PC4 identity")
        return value
    c["pc4_observe"]=observe

def store(c):
    from db_stages import pin
    require(pin(Path("/var/lib/sv-old-stack/folders-empty"))==c["old_folders"],"old storage receipt")
    for step,marker in [("check","STORAGE_ACCOUNT_USABLE"),("apply","STORAGE_ACCOUNT_READY")]:
        text=paste(c,"pc3","188a",dict(STEP=step,ENV_FILE=c["env_file"]),marker,t1=True)
        if step=="check":require("ACCOUNT_NOW new bucket no policy no pitr no server none" in text.splitlines(),"storage already used")
        else:require("WRITER_SCOPE ok" in text.splitlines(),"storage permissions")
    return True

def move(c):
    import continuous_job,json
    from db_stages import cmd,docker
    def image(ref):return docker("image","inspect","-f","{{.Id}}",ref)
    def load(ref):return cmd(c["python"],"tools/ci_images.py","--ref",ref,cwd=c["repo"])
    cmd(c["python"],"tools/ci_images.py","postgres:16-alpine",cwd=c["repo"])
    store_image=load("docker.io/coollabsio/minio@sha256:72b4794d7faa001823364f8ee239717141327fc450a3264414f573a6abf3c629")
    ng=load("nginx@sha256:83cc137be6094da4a311e2882a048eb15d463ff06250f4c05dd611d27468bdce")
    digests=json.loads(docker("image","inspect","-f","{{json .RepoDigests}}",store_image))
    if store_image not in digests:store_image=store_image.removeprefix("docker.io/")
    require(store_image in digests,"store digest")
    c.update(pc4_setup=pc4_setup,prepare188a=store,data_inputs=dict(PROJECT="trial",PG_IMAGE_ID=image("postgres:16-alpine"),
        MINIO_IMAGE=store_image,NGINX_IMAGE_ID=image(ng),PG_VOLUME="trial_pg",MINIO_VOLUME="trial_store",API_VOLUME="trial_api",WORKER_VOLUME="trial_worker"))
    require(continuous_job.move_with_backup(c,c["manifest"]) is c,"moving DB")
    return c

def remote(c,pc,script,data=""):
    rc,out=c["channels"][pc]("set -eu -o pipefail\numask 077\n"+script,data)
    require(rc==0,"S3 "+pc+" operation failed")
    return out.strip()

def send_text(c,pc,raw,target,pin):
    from hashlib import sha256
    require(sha256(raw).hexdigest()==pin and Path(target).is_absolute(),"wrong source")
    path=shlex.quote(str(target))
    check=remote(c,pc,"set -C\ncat >"+path+"\nsha256sum <"+path,raw.decode("utf8"))
    require(check.split()==[pin,"-"],"wrong received file")

def inventory(c):
    from job_channels import hosted
    hosted()
    require("prepared" in c and "pc2_review" not in c and "s0_result" not in c,"inventory order")
    here=Path(__file__).parent
    remote(c,"pc2","mkdir /root/key-code\ninstall -d -m 0755 /etc/saintvision")
    for name,pin in [("pc2_code_check.py","79898cdda623f91247807f6fd18c9aeb5b9417c4f72688ee312cdf57b7aa0ab4"),
                     ("sv-access/sv-keytime.sh","2021408a9b48fe555882fc6e07aaf98d10d970f6359ee1094385a30047af6544")]:
        send_text(c,"pc2",(here/name).read_bytes(),Path("/root/key-code")/Path(name).name,pin)
    path="/root/key-code/pc2_code_check.py"
    baseline=remote(c,"pc2","/usr/bin/python3 -ISB "+path+" inventory trialuser")
    result=re.fullmatch("INVENTORY_ONLY ([0-9a-f]{64})",baseline)
    require(result,"PC2 inventory")
    c["pc2_review"]=dict(T=path,CHECK=result[1],OPERATOR="trialuser")
    c.setdefault("surrogates",[]).append("PC2 initial synthetic inventory stored at preparation, no external site approval")
    return True

def storage_request(c):
    import secrets
    from db_stages import pin
    dest=Path("/etc/saintvision/gateway-request")
    val=dict.fromkeys(("ENV_FILE","IMAGE","CERT","CA","CERT_SHA256","CA_SHA256"),"none")
    text=paste(c,"pc3","188c",dict(val,NEW=dest,STEP="request"),"GATEWAY_REQUEST_READY ",t1=True)
    digest,=re.findall(r"(?m)^GATEWAY_REQUEST_READY "+re.escape(str(dest))+"/request.csr REQUEST_SHA256=([a-f0-9]{64})$",text)
    csr="/root/key-code/request.csr"
    send_text(c,"pc2",(dest/"request.csr").read_bytes(),csr,digest)
    args=dict(ACCESS="/root/key-code")
    paste(c,"pc2","167",dict(args,STEP="hold"),"KEY_USE_CLEAR")
    try:
        pwd=secrets.token_hex(32)
        for step in ("ca","sign"):
            paste(c,"pc2","227",c["pc2_review"],"PC2_FILES_MATCH ")
            prompts=[("저장소 CA 키의 새 암호(다른 키와 다르게): ",pwd),("같은 암호를 한 번 더: ",pwd)] if step=="ca" else [("저장소 CA 키의 암호: ",pwd)]
            text=paste(c,"pc2","188b",dict(REQUEST=csr,REQUEST_SHA256=digest,STEP=step),
                       "STORAGE_CA_READY " if step=="ca" else "STORAGE_CERT_READY ",steps=prompts)
            if step=="ca":root_pin,=re.findall(r"STORAGE_CA_READY CA_SHA256=([a-f0-9]{64})",text)
        folder,leaf,ca=re.findall(r"(?m)^STORAGE_CERT_READY (/[^ ]+) CERT_SHA256=([a-f0-9]{64}) CA_SHA256=([a-f0-9]{64})$",text)[0]
        require(ca==root_pin and Path(folder)==Path("/etc/saintvision/storage-ca/issued")/digest[:16],"storage CA")
        from cold_login import put
        for name,d in [("fullchain.pem",leaf),("ca.pem",ca)]:
            content=remote(c,"pc2","cat -- "+shlex.quote(folder+"/"+name))+"\n"
            put(dest/name,content.encode())
            require(pin(dest/name)==d,"storage certificate transport")
        c["gateway_request"]=dict(NEW=dest,CERT=dest/"fullchain.pem",CA=dest/"ca.pem",CERT_SHA256=leaf,CA_SHA256=ca)
        c["storage_passphrase"]=lambda:pwd
    finally:
        paste(c,"pc2","167",dict(args,STEP="release"),"RELEASED")
