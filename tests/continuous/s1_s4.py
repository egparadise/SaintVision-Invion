"""Hosted continuity after front_s0. No replacement database, idp or browser identity."""
import os,re,shlex
from pathlib import Path
from continuity import require
from preparation import BASE,render

def paste(c,pc,tag,values,marker,*,t1=False,steps=()):
    b=c["db_blocks"]
    c["phase"]("NB-"+tag+"-"+pc)
    src=b[tag] if tag in b else c["parts"][tag,1]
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
        import trial_tls
        folder=ctx["private"]/"s2-tls"
        folder.mkdir(mode=0o700)
        trial_tls.prepare(folder,Path(ctx["login_ca"]))
        with sync_playwright() as pw:
            browser=pw.chromium.launch(headless=True,args=[*trial_tls.ARGS,"--no-proxy-server"])
            try:
                with trial_tls.receiver(folder):return ctx["realm"].enroll(browser)
            finally:browser.close()
    users=dict(l.split("=",1) for l in Path("/srv/trial-idp/env-users").read_text().splitlines())
    require(users["SV_USER1"]=="trial.owner" and "realm" not in c,"trial identity")
    c.update(realm=trial_realm.TrialLogin(c["issuer"],users["SV_USER1_PASSWORD"],lambda tag,*_:c["phase"]("S2-"+tag)),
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
    for pc in ("pc1","pc2","pc3"):stop_node(c,pc)
    storage_request(c)
    role_keys(c)
    for pc in ("pc1","pc2","pc3","pc5"):observe_node(c,pc)
    c["phase"]("S3-pre-complete")
    require(move(c) is c,"S1 DB context")
    paste(c,"pc3","157",dict(TENANT=c["tenant"]),"APPROVALS_OPEN 0",t1=True)
    c["phase"]("S1-db-complete")
    snapshot(c)
    observe_node(c,"pc4")
    founding_evidence(c)
    c["phase"]("S3-evidence-complete")
    issuance(c)
    c["phase"]("S3-complete")
    raise RuntimeError("S4 stats not assembled")

def pc4_setup(c):
    from db_stages import pin,docker,REF
    import json
    from job_channels import hosted
    hosted()
    require("pc4" in c["stopped_nodes"],"PC4 node not stopped")
    c["phase"]("229b-pc4-setup")
    def pc4_call(script,data=""):
        rc,out=c["channels"]["pc4"]("set -euo pipefail\numask 077\n"+script,data)
        require(rc==0,"PC4 setup")
        return out.strip()
    pc4=docker("inspect","-f","{{.Id}}","pc4")
    require(re.fullmatch("[0-9a-f]{64}",pc4) and pc4_call("docker info -f '{{.ID}}'")!=docker("info","-f","{{.ID}}"),"shared daemon")
    image=c["data_inputs"]["PG_IMAGE_ID"]
    ref=c["pg_ref"]
    require(re.fullmatch(r"[a-zA-Z0-9./:_-]+@sha256:[a-f0-9]{64}",ref),"PG digest")
    require(image==c["pg_ids"]["pc3"],"PC3 PG changed")
    packages=set()
    for pc in ("pc3","pc4"):
        spec=json.loads(remote(c,pc,"docker image inspect postgres:16-alpine"))[0]
        require(spec["Id"]==c["pg_ids"][pc] and (spec["Os"],spec["Architecture"])==("linux","amd64") and any(x.endswith("@"+ref.split("@")[1]) for x in spec["RepoDigests"]),"unverified PG image")
        package,=[v for v in spec["Config"]["Env"] if v.startswith("PG_VERSION=16.")]
        packages.add(package)
    require(len(packages)==1,"different PG package")
    c["pg_digest"]=ref.split("@")[1]
    root=Path("/root/continuous/move/pc4")
    kit=root/"kit"
    pc4_call("mkdir -p /root/continuous/move\nmkdir "+str(root)+" "+str(kit)+" "+str(root/"bundle"))
    for name in ("move.sh","move68.py","replace_guard.py","approved-ref.json"):
        src=c["ref"] if name=="approved-ref.json" else c["kit"]/name
        expected=REF if name=="approved-ref.json" else c["manifest"]["move"][name]
        require(pin(src)==expected,"transfer source")
        path=kit/name
        require(pc4_call("set -C\ncat > "+str(path)+"\nsha256sum < "+str(path),src.read_bytes().decode()).split()==[expected,"-"],"PC4 kit bytes")
    pc4_call("""cd /root/continuous/move/pc4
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
        value=pc4_call("""cd /opt/saintvision/repo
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
    require(image(c["pg_ref"])==image("postgres:16-alpine"),"PG before move")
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
    dest.parent.mkdir(mode=0o755,exist_ok=True)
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

def transfer(c,work,stage,source=None,seen=None):
    from db_stages import cmd,pin
    from cold_login import put
    user=c["users"]["pc3"]
    settings=c["prepare_inputs"]["transfer"]
    require(work.parent==Path(settings["DEST"]) and re.fullmatch(r"pc4-check\.[a-zA-Z0-9]{8}",work.name),"PC4 destination")
    args={k:settings[k] for k in ("P4","KNOWN","KEY")}
    sent=source is not None
    if sent:
        out=Path(settings["OUT"])/stage
        cmd("install","-d","-o",user,"-g",user,"-m","0700",out)
        files={n:source/n for n in ("manifest.json","snapshot.dump")}
        kit=c["restore_tools"]
        for n,val in kit["files"].items():
            if n=="pc4_founding_restore.py" and stage!="S3":continue
            files[n]=kit["path"]/n
            require(pin(files[n])==val,"restore kit changed")
        for name,f in files.items():
            cmd("install","-o",user,"-g",user,"-m","0600",f,out/name)
            require(pin(f)==pin(out/name),"outbox changed")
        args.update(OUT=out,MODE="163b" if stage=="S3" else "178")
    else:args.update(STAGE=stage)
    script=c["db_blocks"]["T0"]+"\n"+render(c["parts"]["191",1 if sent else 2],WORK=work,**args)
    rc,text=c["prompt"]("pc3-user",script,())
    require(rc==0 and "종료 코드 0" in text.splitlines(),"PC4 transfer")
    if sent:
        for n,f in files.items():require(pin(f)+"  "+n in text.splitlines(),"sent bytes")
        return
    folder=Path(re.findall(r"(?m)^/home/"+re.escape(user)+r"/pc4-return\.[a-zA-Z0-9]{8}$",text)[0])
    dest=c["private"]/("returned-"+stage)
    dest.mkdir(mode=0o700)
    for name,key in seen.items():
        f=folder/name
        require(f.resolve(strict=True)==f and f.is_file() and f.stat().st_nlink==1 and f.stat().st_mode&0o777==0o600,"return folder")
        require(key+"  "+name in text.splitlines(),"received hash")
        put(dest/name,f.read_bytes())
        require(pin(dest/name)==key,"PC4 result replaced")
    return dest

def backup_fields(c):
    from snapshot_gate import credentials
    require(c["backup_credentials"]==credentials() and c["backup_check"](c) is True,"backup login")
    return {k.upper():v for k,v in credentials().items()}

def snapshot(c):
    from db_stages import pin
    import json
    src=c["private"]/"s3-snapshot"
    result=paste(c,"pc3","162a",dict(backup_fields(c),TENANT=c["tenant"],EPOCH=c["epoch"],ORIGINAL=src),"manifestSha256",t1=True)
    manifest,archive=(pin(src/x) for x in ("manifest.json","snapshot.dump"))
    require(manifest in result and archive in result,"snapshot hashes")
    out=paste(c,"pc4-user","163b",{},"WORK ")
    work,=re.findall(r"(?m)^WORK (/\S+)$",out)
    work=Path(work)
    transfer(c,work,"S3",src)
    tools=c["restore_tools"]
    files=tools["files"]
    args=dict(WORK=work,ORIGINAL=src,TOOLS=tools["image"],POSTGRES=c["pg_ids"]["pc4"],
        DIGEST=c["pg_digest"],TAR_SHA=files["verify.tar"],LAUNCHER_SHA=files["pc4_restore.py"],
        FOUNDING_SHA=files["pc4_founding_restore.py"],PIN=manifest,ARCHIVE=archive)
    answer=paste(c,"pc4-user","164b",args,"PC4_FOUNDING_RESTORE_OK")
    hashes={n:re.findall(r"(?m)^([a-f0-9]{64})  verified/"+re.escape(n)+"$",answer)[0] for n in ("result.json","witness.json")}
    dest=transfer(c,work,"S3",seen=hashes)
    paste(c,"pc3","162b",dict(RESTORE=dest,RESULT_SHA=hashes["result.json"],WITNESS_SHA=hashes["witness.json"]),"RESTORE_FILES_READY ",t1=True)
    tool,db=[re.search(pattern+"[a-f0-9]{32}",answer)[0] for pattern in ("pc4-verify-","sv-independent-restore-")]
    paste(c,"pc4-user","165",dict(WORK=work,TOOL_NAME=tool,DB_NAME=db,PIN=manifest),"PC4_COPY_REMOVED")
    c["founding_restore"]=dest

def role_cmd(c,pc,*args):
    f=c["prepared"][pc]
    return "cd "+shlex.quote(str(f["repo"]))+"\n"+shlex.join([str(f["python"]),"-B",*map(str,args)])

def role_keys(c):
    import secrets
    from db_stages import pin,one,docker
    from cold_login import put
    c["phase"]("S3-role-keys")
    trust=Path("/etc/saintvision/node-transition-approval")
    c.update(trust=trust,public=Path("/etc/saintvision/founding-public"),evidence=Path("/etc/saintvision/founding-evidence"),
             state=c["private"]/"state",key_files={},node_reviews={})
    c["dsn_file"]=c["state"]/"admin.dsn"
    c["public"].mkdir(mode=0o700)
    passwords={}
    prior=c["answer"]
    c["answer"]=lambda role:passwords[role] if role in passwords else prior(role)
    c["surrogates"].append("Linux PC5 key generation, public key checks and record inputs replace Windows NB-170a/215b/136c/146/171/147b/148b. No Windows ACL proof.")
    def generate(pc,role):
        pwd=passwords[role]=secrets.token_hex(32)
        path=Path("/root/founding-keys")/role
        c["key_files"][role]=path/(role+".pem")
        result=remote(c,pc,"mkdir -p /root/founding-keys\nmkdir "+str(path)+"\ncd "+str(path)+"\n"+r"""
set -C
IFS= read -r secret
printf '%s\n' "$secret" | openssl genpkey -algorithm ED25519 -aes-256-cbc -pass stdin -out ROLE.pem
printf '%s\n' "$secret" | openssl pkey -in ROLE.pem -passin stdin -pubout -out ROLE.pub
unset secret
openssl pkey -pubin -in ROLE.pub -outform DER | sha256sum | cut -d' ' -f1 > ROLE.spki-sha256
cat ROLE.spki-sha256 ROLE.pub
""".replace("ROLE",role),pwd+"\n")
        digest,pem=result.split("\n",1)
        require(re.fullmatch("[a-f0-9]{64}",digest),"role key")
        local=c["private"]/(role+".pub")
        put(local,(pem+"\n").encode())
        require(remote(c,"pc3","openssl pkey -pubin -in "+str(local)+" -outform DER | sha256sum").split()==[digest,"-"],"public key mismatch")
        if role in ("operator","owner"):
            paste(c,"pc3","147a",dict(ROLE=role,SRC=local,PIN=digest),"PUBLIC_KEY_INSTALLED "+role+" "+digest)
        return digest
    for name in ("operator","owner"):generate("pc5",name)
    remote(c,"pc5","install -d -m700 "+str(trust/"issuance")+"\ncp /root/founding-keys/operator/operator.{pub,spki-sha256} "+str(trust)+"/")
    cp=c["prepare_inputs"]["firewall"]["pc3"]
    docker("build","-q","-t","trial-control-plane","--build-arg","INV_RELEASE_SOURCE_SHA="+BASE,"-f","deploy/Dockerfile.backend",".",cwd=c["repo"])
    image=docker("image","inspect","-f","{{.Id}}","trial-control-plane")
    digest=docker("run","--rm","--network","none","--entrypoint","/usr/local/bin/python3",image,"-IBc","import hashlib;print(hashlib.file_digest(open('/proc/self/exe','rb'),'sha256').hexdigest())")
    paste(c,"pc3","195",dict(STEP="server",CP_ID=image,CP_SHA=digest,CP_IP=cp),"FOUNDING_INPUT_OK server",t1=True)
    c["control_image"]=image
    out=c["private"]/"product-key"
    fp=one(paste(c,"pc3","145",dict(OUT=out),"PRODUCT_KEY_READY ",t1=True),"PRODUCT_KEY_READY")
    paste(c,"pc3","147a",dict(ROLE="product",SRC=out/"product.pub",PIN=fp),"PUBLIC_KEY_INSTALLED product "+fp)
    for f in out/"product.pub",out/"product.spki-sha256":send_text(c,"pc5",f.read_bytes(),trust/"issuance"/f.name,pin(f))
    for role in ("bootstrap","transfer"):
        generate("pc5",role)
        remote(c,"pc5","cp /root/founding-keys/"+role+"/"+role+".{pub,spki-sha256} /root/founding-keys/")
    args=dict(ACCESS="/root/key-code")
    paste(c,"pc2","167",dict(args,STEP="hold"),"KEY_USE_CLEAR")
    try:
        for role in ("root","issuer"):
            paste(c,"pc2","227",c["pc2_review"],"PC2_FILES_MATCH ")
            generate("pc2",role)
    finally:paste(c,"pc2","167",dict(args,STEP="release"),"RELEASED")

def observe_node(c,pc):
    from db_stages import docker,pin
    from cold_login import put
    import base64,hashlib
    slot="node"+pc[-1]
    out=Path("/root/node-observed")
    exe=out/"inv-node"
    argv=out/"argv.json"
    node_sha="8d6a1c5706098f8034721947c0549752afa88d82c63b33fca907291232f652ed"
    if pc!="pc5":
        f=c["s0_inputs"]["record"][pc]
        paste(c,pc,"215a",dict(SLOT=slot,PY=f["python"],PROBE=f["probe"],IMAGE=f["image"],CHECK="prepare"),
              "RECORD_PREPARED "+slot+" "+c["s0_result"]["records"][slot])
        paste(c,pc,"148a",dict(IMAGE=f["image"],OUT=out),"NODE_ARGV_READY")
    else:
        require(pin(exe)==node_sha,"PC3 binary")
        remote(c,pc,"mkdir "+str(out))
        for f in (exe,argv):docker("cp",f,"pc5:"+str(f))
        remote(c,pc,"chown root:root "+str(exe)+" "+str(argv)+"\nchmod 700 "+str(exe)+"\nchmod 600 "+str(argv))
    require(remote(c,pc,"sha256sum <"+str(exe)).split()==[node_sha,"-"],"node executable")
    address={"pc1":"192.0.2.1","pc3":docker("network","inspect","-f","{{(index .IPAM.Config 0).Gateway}}","bridge")}
    ip=address[pc] if pc in address else docker("inspect","-f",'{{(index .NetworkSettings.Networks "trial-private").IPAddress}}',pc)
    home=Path("/etc/saintvision/founding-node")
    remote(c,pc,"mkdir -p /etc/saintvision")
    args=["tools/founding_prepare.py","node","--slot",slot,"--ip",ip,"--port","34501","--executable",exe,"--layout",argv,"--out",home]
    if pc in ("pc2","pc3","pc5"):args.extend(["--local","/etc/saintvision/founding-server/public" if pc=="pc3" else "/root/founding-keys"])
    result=remote(c,pc,role_cmd(c,pc,*args))
    digest,=re.findall(r"(?m)^Review "+slot+" ([0-9a-f]{64})$",result)
    c["node_reviews"][slot]=digest
    for name in remote(c,pc,"ls -1 "+str(home/"public")).splitlines():
        require(re.fullmatch(r"[A-Za-z0-9_-]+\.[a-z0-9.-]+",name),"public input")
        path=home/"public"/name
        raw=base64.b64decode(remote(c,pc,"base64 -w0 "+str(path)),validate=True)
        require(remote(c,pc,"sha256sum <"+str(path)).split()==[hashlib.sha256(raw).hexdigest(),"-"],"public artifact changed")
        put(c["public"]/name,raw)
    c.update(node_sha=node_sha,node_exe=exe)

def founding_evidence(c):
    from db_stages import pin
    f=c["s0_result"]["originals"]
    require(len(c["node_reviews"])==5 and all(pin(Path(p))==sha for p,sha in f.values()),"changed S0 files")
    paste(c,"pc3","195",dict(STEP="evidence",SEARCH=f["search"][0],SEARCH_SHA=f["search"][1],RESTORE=c["founding_restore"],
        LEGACY_DIR=Path(f["ca.pem"][0]).parent,CA_SHA=f["ca.pem"][1],DEV_SHA=f["devices.pem"][1],SIGN_SHA=f["signer.pub"][1],
        NODE_EXE=c["node_exe"],NODE_SHA=c["node_sha"],LOGIN_CA=f["login-ca"][0],LOGIN_SHA=f["login-ca"][1]),"FOUNDING_INPUT_OK evidence",t1=True)

def issuance(c):
    """One product ledger per issuer and witness. Only public artifacts leave the corresponding machine."""
    import base64,json,pexpect
    from uuid import uuid4
    from hashlib import sha256
    from db_stages import pin,write
    from cold_login import put
    from continuous_job import check_live
    from s5_s8 import ACK
    c["phase"]("S3-installation")
    trust=c["trust"]
    private=c["private"]/"s3"
    public=c["public"]
    tenant=c["tenant"]
    prep="tools/founding_prepare.py"
    signing=Path("contracts/proposed/fleet5-node-ca-founding")
    keys=c["key_files"]
    ins=private/"installation"
    grant=ins/"installation.json"
    home=trust/"issuance/bootstrap"/tenant
    exchange=trust/"issuance/exchange"
    c["state"].mkdir(mode=0o700)
    private.mkdir(mode=0o700)
    write(c["dsn_file"],c["installer"]()+"\n")
    c["admin_pin"]=pin(c["dsn_file"])
    paste(c,"pc3","180",dict(STEP="read",STATE=c["state"],TENANT=tenant,EPOCH=c["epoch"],OWNER="none",BEFORE="none",
          SERVICE="none",SERVICE_FILE="none",PASS_FILE="none"),"ADMIN_DSN 계정=postgres DB=saintvision sha256="+c["admin_pin"],t1=True)
    require(check_live(c,"0074_device_withdrawal")==c["move_live"],"S3 DB changed")
    common=["--public",public,"--dsn-file",c["dsn_file"],"--evidence",c["evidence"]]
    def run(pc,args,steps=()):
        rc,out=c["prompt"](pc,"set -eu\numask 077\n"+role_cmd(c,pc,*args),steps)
        require(rc==0,pc+" issuance command")
        return out
    def get(pc,path):
        raw=base64.b64decode(remote(c,pc,"base64 -w0 "+str(path)),validate=True)
        require(remote(c,pc,"sha256sum <"+str(path)).split()==[sha256(raw).hexdigest(),"-"],"public bytes")
        return raw
    def deliver(pc,src,dst=None):
        send_text(c,pc,src.read_bytes(),dst or src,pin(src))
    def install_all(src,dst):
        put(dst,src.read_bytes())
        for pc in ("pc2","pc5"):deliver(pc,src,dst)
    def sign(kind,src,target,*extra):
        deliver("pc5",src)
        run("pc5",[signing/"sign_issuance.py",kind,"--plan",src,"--reviewed-sha256",pin(src),"--key",keys["bootstrap"],"--output",target,*extra],
            [("Key passphrase: ",c["answer"]("bootstrap"))])
        put(target,get("pc5",target))
    for pc in ("pc2","pc5"):
        remote(c,pc,"mkdir -p "+str(trust/"issuance")+" "+str(private)+"\nmkdir "+str(exchange)+" "+str(ins))
    for role in ("root","issuer","bootstrap","transfer"):
        for suffix in (".pub",".spki-sha256"):
            name=role+suffix
            install_all(public/name,trust/"issuance"/name)
    run("pc3",[prep,"installation",*common,"--out",ins],[("Confirm "+s+" SHA256: ",v) for s,v in sorted(c["node_reviews"].items())])
    require((ins/"installation.sha256").read_text()==pin(grant),"installation bytes")
    sign("installation",grant,ins/"installation.sig")
    for pc in ("pc2","pc3","pc5"):
        remote(c,pc,"mkdir -p "+str(home.parent)+"\nmkdir "+str(home))
    for name in ("installation.json","installation.sig","installation.sha256","bootstrap.spki-sha256"):
        install_all((public if name.startswith("bootstrap.") else ins)/name,home/name)
    c["installation_pin"]=pin(grant)
    mid=c.setdefault("middle",{})
    mid.update(ex2=exchange,ex5=exchange,issuer_key=keys["issuer"],bootstrap_key=keys["bootstrap"],owner_key=keys["owner"],
        code_check=c["pc2_review"],access="/root/key-code",exchange=c["prepared"]["pc2"]["repo"]/signing/"bootstrap_exchange.py",
        ack=c["prepared"]["pc5"]["repo"]/signing/"bootstrap_exchange.py")
    def issue(role,args):
        paste(c,"pc2","227",c["pc2_review"],"PC2_FILES_MATCH ")
        with c["spawn"]("pc2","set -eu\numask 077\n"+role_cmd(c,"pc2",*args)) as child:
            child.expect_exact("Key passphrase: ",timeout=45)
            child.sendline(c["answer"](role))
            child.expect(r"Public request: ([a-f0-9]{64}\.json) SHA256 ([a-f0-9]{64})",timeout=45)
            name,digest=child.match.groups()
            child.expect_exact("then press Enter: ",timeout=30)
            c["copy"]("pc2",exchange/name,"pc5",exchange/name,digest)
            ack=name[:-5]+".ack"
            out=run("pc5",["-I","-c",ACK,mid["ack"],"--tenant",tenant,"--key",keys["bootstrap"],"ack","--request",exchange/name,
                "--reviewed-sha256",digest],[("Key passphrase: ",c["answer"]("bootstrap"))])
            require("Public acknowledgement: "+ack in out,"witness did not confirm")
            ref=remote(c,"pc5","sha256sum <"+str(exchange/ack)).split()[0]
            c["copy"]("pc5",exchange/ack,"pc2",exchange/ack,ref)
            child.sendline("")
            child.expect(pexpect.EOF,timeout=60)
            child.close()
            require(child.exitstatus==0,"issuer failed")
    def history(label):
        output=private/label
        run("pc2",[prep,"history","--installation",home/"installation.json","--out",output])
        output.mkdir(mode=0o700)
        h=output/"history.json"
        put(h,get("pc2",h))
        return h
    hold=dict(ACCESS="/root/key-code")
    paste(c,"pc2","167",dict(hold,STEP="hold"),"KEY_USE_CLEAR")
    try:
        c["phase"]("S3-initial-CA")
        root=private/"root.pem"
        csr=private/"issuer.csr"
        ca=["contracts/proposed/fleet5-node-ca-r3/bootstrap_ca.py","--tenant",tenant,"--root-key",keys["root"]]
        issue("root",[*ca,"--output",root])
        paste(c,"pc2","227",c["pc2_review"],"PC2_FILES_MATCH ")
        remote(c,"pc2","openssl req -new -key "+str(keys["issuer"])+" -passin stdin -subj '/CN=SaintVision node issuer' -out "+str(csr),c["answer"]("issuer")+"\n")
        chain=private/"chain.pem"
        issue("root",[*ca,"--root",root,"--issuer-csr",csr,"--output",chain])
        put(public/"chain.pem",get("pc2",chain))
        put(public/"history.json",history("prior").read_bytes())
        c["phase"]("S3-temporary")
        temp=private/"temporary"
        c["temporary_requester"]=str(uuid4())
        run("pc3",[prep,"plan","--temporary","--requester",c["temporary_requester"],*common,"--out",temp])
        plan=temp/"plan.json"
        op=json.loads(plan.read_bytes())["operation"]
        require(str(__import__("uuid").UUID(op))==op,"temporary operation")
        ph=trust/"founding"/op
        for pc in ("pc2","pc3","pc5"):remote(c,pc,"mkdir -p "+str(ph.parent)+"\nmkdir "+str(ph))
        for f in temp.iterdir():
            require(f.is_file() and not f.is_symlink() and re.fullmatch("[A-Za-z0-9_.-]+",f.name),"plan file")
            put(ph/f.name,f.read_bytes())
        sign("control",ph/"plan.json",ph/"plan-signatures.json","--installation",grant)
        for f in ph.iterdir():deliver("pc2",f)
        deliver("pc2",public/"CP.csr",private/"CP.csr")
        cp=private/"CP.pem"
        issue("issuer",[signing/"prepare_leaf.py","CP","--operation",op,"--initial-01b","--csr",private/"CP.csr","--chain",chain,
                        "--issuer-key",keys["issuer"],"--output",cp])
        put(cp,get("pc2",cp))
        h=history("after")
    finally:paste(c,"pc2","167",dict(hold,STEP="release"),"RELEASED")
    require(check_live(c,"0074_device_withdrawal")==c["move_live"] and pin(grant)==c["installation_pin"]
            and pin(plan)==pin(ph/"plan.json") and len(json.loads(h.read_bytes())["history"])==3,"temporary issuance mismatch")
    approval=dict(MOVE_TENANT=tenant,TEMP_OPERATION=op,INSTALL_PIN=pin(grant),TEMP_PIN=pin(plan),HISTORY_FILE=str(h),
                  HISTORY_PIN=pin(h),CP_FILE=str(cp),CP_PIN=pin(cp),CP_SECONDS="172800",INSTALL_SECONDS="0",CP_COUNT="1")
    write(private/"approved",json.dumps(approval,sort_keys=True))
    c.update(cp_cert=cp,temporary_plan=ph,history=h)

def s4_stats(c):
    import json,hashlib
    from db_stages import pin,cmd,docker
    from continuity import stats_round,provisional
    from continuous_job import check_live
    here=Path(__file__).parent
    trace=Path("/opt/continuous-trial")
    variants=c["manifest"]["variants"]
    c["phase"]("S4-WAL-inputs")
    trace.mkdir(mode=0o755)
    (trace/"tools").mkdir(mode=0o755)
    for item in (trace,trace/"tools"):item.chmod(0o755)
    for name,dest,digest in [("pitr_archive.py",trace/"tools",variants["tools/pitr_archive.py"]["trial"]),
                             ("wal_import_trace.py",trace,variants["NB-214-launch"]["launcher"])]:
        require(pin(here/name)==digest,"wrong trial code")
        cmd("install","-m","0644",here/name,dest/name)
        require(pin(dest/name)==digest,"trial installation")
    orig={n:c["parts"][n,1] for n in ("213","214")}
    trial={n:(here/("NB-"+n+".bash")).read_text() for n in orig}
    for k,before,after in [("NB-213",orig["213"],trial["213"]),("NB-214-launch",orig["214"],trial["214"]),
            ("tools/pitr_archive.py",(c["repo"]/"tools/pitr_archive.py").read_text(),(trace/"tools/pitr_archive.py").read_text())]:
        v=variants[k]
        require(hashlib.sha256(before.encode()).hexdigest()==v["original"] and hashlib.sha256(after.encode()).hexdigest()==v["trial"]
                and before.count(v["before"])==1 and before.replace(v["before"],v["after"])==after,"extra WAL change")
    def identity():
        live=check_live(c,c["wal_revision"])
        require(live==c["move_live"],"WAL database changed")
        return dict(system=live[0],oid=live[2],volume=live[5],statsReset=live[3].strftime("%Y-%m-%dT%H:%M:%SZ"))
    c["wal_revision"]="0074_device_withdrawal"
    home=Path("/srv/continuous-wal")
    far=Path("/home")/c["users"]["pc4"]/"archive"
    host=c["users"]["pc4"]+"@walpc4"
    baseline=identity()
    setup=remote(c,"pc3-runner",r"""
test -c /dev/fuse
test -x /opt/saintvision/venv/bin/python
test -r /opt/saintvision/repo/tools/pitr_archive.py
test ! -e /srv/continuous-wal
sudo -n install -d -o runner -g "$(id -gn)" -m 700 /srv/continuous-wal
cd /srv/continuous-wal
mkdir archive base mount private work
mkdir -p ~/.ssh
test ! -e ~/.ssh/config
ssh-keygen -q -t ed25519 -N '' -C trial-wal -f private/peer
cat private/peer.pub""")
    require(re.fullmatch(r"ssh-ed25519 [A-Za-z0-9+/=]+ trial-wal",setup),"WAL transfer identity")
    remote(c,"pc4-user","cat >> ~/.ssh/authorized_keys",setup+"\n")
    public=remote(c,"pc4","cat /etc/ssh/ssh_host_ed25519_key.pub").split()[:2]
    addr=docker("inspect","-f",'{{(index .NetworkSettings.Networks "trial-private").IPAddress}}',"pc4")
    require(str(__import__("ipaddress").IPv4Address(addr))==addr and public[0]=="ssh-ed25519","PC4 archive address")
    remote(c,"pc3-runner","set -C\ncat > /srv/continuous-wal/private/hosts","walpc4 "+" ".join(public)+"\n")
    remote(c,"pc3-runner","set -C\ncat > ~/.ssh/config\nssh -n -o BatchMode=yes "+host+" true",
           "Host walpc4\n HostName "+addr+"\n IdentityFile /srv/continuous-wal/private/peer\n IdentitiesOnly yes\n UserKnownHostsFile /srv/continuous-wal/private/hosts\n HostKeyAlias walpc4\n StrictHostKeyChecking yes\n")
    key=far.parent/"backup.identity"
    recipient=remote(c,"pc4-user","age-keygen -o "+str(key)+" 2>/dev/null\nage-keygen -y "+str(key))
    require(re.fullmatch(r"age1[a-z0-9]+",recipient),"PC4 recipient")
    c.update(wal_home=home,wal_far=far,wal_host=host,recipient=recipient,recovery_key=key)
    prefix=c["db_blocks"]["T0"]+"\n"+render(c["db_blocks"]["T1"],REPO=c["repo"],APPROVED_SHA=BASE,PRIVATE=home/"private")+"\n"
    def call(script,data="",steps=()):
        require(data=="","WAL input")
        return c["prompt"]("pc3-runner",prefix+script,steps)
    def run(n,marker,steps=(),**values):
        c["phase"]("NB-"+n+"-runner")
        rc,out=call(render(c["parts"][n,1],**values),steps=steps)
        require(rc==0 and marker in out and "종료 코드 0" in out.splitlines(),"WAL "+n)
        return out
    c["wal_run"]=run
    def prepare():
        paste(c,"pc4-user","90a",dict(FAR_WAL=far),"FAR_WAL_OK "+c["users"]["pc4"])
        config=dict(container="saintvision-postgres",archive=str(home/"archive"),backups=str(home/"base"),offsite=str(home/"mount/wal"),
                    recipient=recipient,minFreeGiB=2,keepDays=14)
        path=home/"private/config.json"
        remote(c,"pc3-runner","set -C\ncat >"+str(path),json.dumps(config))
        run("90b","OFFSITE_READY",CONFIG=path,FAR_HOST=host,FAR_WAL=far,SEEN=home/"mount")
        out=run("91","CHECK_OK",EVERY=7)
        rows=[json.loads(line) for line in out.splitlines() if line.startswith("{") and '"enough"' in line]
        require(len(rows)==1 and rows[0]["enough"] is None and "walPerDay" in rows[0]["unmeasured"],"unmeasured day")
        return True
    mod=variants["tools/pitr_archive.py"]["trial"]
    c["wal_since"]=stats_round(orig,trial,call,identity,prepare,"saintvision-postgres",7,mod)
    def later(confirm=False):
        since=c["wal_since"] if confirm else None
        def record(script,stdin):
            rc,out=call(script,stdin)
            if confirm and rc==0:c["capacity_confirm"]=out
            return rc,out
        return provisional(trial["214"],record,baseline,identity,7,mod,since)
    c["wal_compare"]=later
    c["phase"]("S4-stats-provisional")

def freeze74(c):
    import pexpect,json
    from db_stages import pin
    from s5_s8 import RESTORE
    c["phase"]("S4-frozen-backup")
    backup=c["private"]/"frozen74"
    values=backup_fields(c)
    args=iter([values["SERVICE"],values["SERVICE_FILE"],values["PASS_FILE"],"",c["repo"],c["python"],backup])
    body=c["parts"]["54a",1]
    require(body.count("{{C19_PC3_RESTORE_SHA256}}")==1 and pin(c["repo"]/"tools/pc3_restore.py")==RESTORE,"restore tool")
    body,count=re.subn(r"'<[^'\n]+>'",lambda m:shlex.quote(str(next(args))),body.replace("{{C19_PC3_RESTORE_SHA256}}",RESTORE))
    require(count==7,"backup parameters")
    b=c["db_blocks"]
    prefix=b["T0"]+"\n"+render(b["T1"],REPO=c["repo"],APPROVED_SHA=BASE,PRIVATE=c["private"])+"\n"
    rc,out=c["prompt"]("pc3",prefix+body,())
    manifest=backup/"manifest.json"
    digest=pin(manifest)
    require(rc==0 and digest in out and "transferSha256" in out,"frozen manifest")
    tools=c["restore_tools"]
    body=c["parts"]["178",1]
    body,count=re.subn(r"OWNER='<[^'\n]+>'","OWNER=''",body)
    require(count==1,"0074 no ledger owner")
    script=b["T0"]+"\n"+render(body,PROFILE="0074",TOOLS=tools["image"],POSTGRES=c["pg_ids"]["pc4"],
        DIGEST=c["pg_digest"],TAR_SHA=tools["files"]["verify.tar"],LAUNCHER_SHA=tools["files"]["pc4_restore.py"],PIN=digest)
    c["phase"]("S4-frozen-restore")
    with c["spawn"]("pc4-user",script) as child:
        child.expect(r"WORK (/\S+/saintvision-share/pc4-check\.\w{8})\r?\n")
        work=Path(child.match[1])
        child.expect(r"번호 ([0-9]{4}): ")
        reply="COPIED "+child.match[1]
        transfer(c,work,"S1",backup)
        child.sendline(reply)
        child.expect(r"([a-f0-9]{64})  pc4-restore.json\r?\nPC4_RESTORE_OK")
        result=child.match[1]
        child.expect_exact("PC3 화면에 나온 해시를 적으세요: ")
        returned=transfer(c,work,"S1",seen={"pc4-restore.json":result})/"pc4-restore.json"
        require(pin(returned)==result and pin(manifest)==digest and json.loads(returned.read_bytes())["manifestSha256"]==digest,"wrong transfer")
        child.sendline(result)
        child.expect_exact("PC4_COPY_REMOVED")
        child.expect(pexpect.EOF)
        child.close()
        require(child.exitstatus==0,"PC4 cleanup")
    c.update(frozen_manifest=manifest,frozen_pin=digest,pc4_result=returned)
