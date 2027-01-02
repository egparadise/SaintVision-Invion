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
    checkout=c["private"]/"restore-repo"
    from db_stages import cmd
    cmd("git","clone","--no-local","--no-checkout",c["repo"],checkout)
    cmd("git","-C",checkout,"checkout","--detach",BASE)
    require(cmd("git","-C",checkout,"rev-parse","HEAD")==BASE and checkout.resolve()!=c["repo"].resolve(),"separate restore checkout")
    c["restore_repo"]=checkout
    dest=c["private"]/"approved-restore"
    text=paste(c,"pc3","163a",dict(SOURCE=checkout,APPROVED_SHA=BASE,EXPORT=dest),"TOOLS sha256:")
    image,=re.findall(r"(?m)^TOOLS (sha256:[a-f0-9]{64})$",text)
    files={f:pin(dest/f) for f in ("verify.tar","pc4_restore.py","pc4_founding_restore.py")}
    for f,digest in files.items():require(text.splitlines().count(digest+"  "+f)==1,"restore pin")
    c["restore_tools"]=restore_identity(c,dest,files,image)
    first=c["s0_result"]["backup_folder"]
    now=paste(c,"pc4","215c",dict(FOLDER=first["folder"],CHECK="prepare"),"BACKUP_RECORD_PREPARED ")
    require("BACKUP_RECORD_PREPARED "+first["check"] in now.splitlines() and "확정 핀 시험 위치 "+first["place"] in now.splitlines(),"PC4 folder changed")

def restore_identity(c,dest,files,image):
    # Docker containerd exports an index ID. PC4's vfs loader identifies the same
    # immutable image by its config digest. Pin it from the approved export BEFORE transfer.
    import tarfile,json,hashlib
    from db_stages import docker,pin
    info,=json.loads(docker("image","inspect",image))
    require(info["Id"]==image and (info["Os"],info["Architecture"])==("linux","amd64"),"restore image")
    with tarfile.open(dest/"verify.tar","r:") as archive:
        def metadata(name):
            member,=[m for m in archive if m.name==name]
            require(member.isfile() and 0<member.size<4194304,"restore metadata")
            return archive.extractfile(member).read()
        entry,=json.loads(metadata("manifest.json"))
        raw=metadata(entry["Config"])
    config=json.loads(raw)
    layers=info["RootFS"]["Layers"]
    require((config["os"],config["architecture"])==("linux","amd64") and layers
            and config["rootfs"]["diff_ids"]==layers and len(entry["Layers"])==len(layers)
            and pin(dest/"verify.tar")==files["verify.tar"],"restore config and layers")
    local="sha256:"+hashlib.sha256(raw).hexdigest()
    require(remote(c,"pc4","docker info -f '{{.Driver}}'")=="vfs","PC4 restore engine")
    return dict(path=dest,files=files,image=local,source_image=image)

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
    import time
    trial_realm.readiness(c,"post_upgrade")
    admin=cold_login.admin
    def step(ctx,name):
        before=time.monotonic()
        ctx["phase"]("S2-"+name)
        began=time.monotonic()
        trial_realm.event("STEP",name,"guard_s",round(began-before,3))
        direct=ctx["login_inputs"]["direct"]
        require(direct["IDP_ID"]==direct["S0_LOGIN_ID"]==ctx["login_id"] and direct["S0_LOGIN_PORT"]=="8443"
                and direct["S0_LOGIN_HOST"]==ctx["issuer"].split("/")[2],"approval endpoint changed")
        env=dict(os.environ,**{k:str(v) for k,v in fields.items()},IDP_ID=ctx["login_id"],ORIGIN=ctx["origin"],
                 S0_LOGIN_HOST=direct["S0_LOGIN_HOST"],S0_LOGIN_ID=direct["S0_LOGIN_ID"],S0_LOGIN_PORT=direct["S0_LOGIN_PORT"])
        if name!="inspect":env["IMPACT_ACCEPTED"]="yes"
        result=cmd("bash","deploy/intranet/idp-approval-client.sh",name,cwd=c["repo"],env=env)
        trial_realm.event("STEP_END",name,"duration_s",round(time.monotonic()-began,3))
        if name=="inspect":require("others_pending False" in result and "owner_registered False" in result,"OTP baseline")
        return result
    def dns(ctx):
        require(ctx["pc5_login_dns"](ctx,ctx["s0"]["200s",1]) is True,"DNS review")
        return ctx["s0_inputs"]["login"]["S0_DNS_SHA256"]
    def enroll(ctx):
        import trial_tls
        trial_realm.readiness(ctx,"pre_enroll")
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
    require(c["product"]==BASE==c["manifest"]["product"] and type(c["login_upgrade"]) is bool and
            (c["login_upgrade"] or c["s0_result"]["admin_cleared"] is True),"S0 required")
    require("cold_records" not in c and c["targets"].keys()=={"old"},"run once")
    old_runs.intact(c)
    first=cold_login.cold(c,"S1")
    stop_node(c,"pc4")
    restore_tools(c)
    c["phase"]("S1-complete")
    if c["login_upgrade"]:first=cold_login.upgrade(c,first)
    else:c["surrogates"].append("Direct login fixture, no NB-251 upgrade or isolated restore")
    login(c,first)
    c["phase"]("S2-complete")
    require(c["verify_field_tools"]("pc3") is True,"S3 field tools")
    tree=paste(c,"pc3","290",{},"PLAN_TREE_OK",t1=True)
    lines=tree.splitlines()
    require(lines.count("PLAN_TREE_OK")==lines.count("종료 코드 0")==1 and
            lines.index("PLAN_TREE_OK")<lines.index("종료 코드 0"),"S3 tree result")
    old_runs.intact(c)
    for pc in ("pc1","pc2","pc3"):stop_node(c,pc)
    c["phase"]("S3-access-install")
    require(c["relay_install"](c) is True,"PC2 PC3 PC1 access")
    c["relay_installed"]=True
    c["phase"]("S3-PC2-inventory")
    require(inventory(c) is True,"PC2 inventory")
    c["phase"]("S3-pre-complete")
    require(move(c) is c,"S1 DB context")
    paste(c,"pc3","157",dict(TENANT=c["tenant"]),"APPROVALS_OPEN 0",t1=True)
    c["phase"]("S1-db-complete")
    snapshot(c)
    c["phase"]("S3-access-finish")
    require(c["relay_finish"](c) is True,"PC4 access and connection tables")
    c["relay_tables_ready"]=True
    if "wal_sample" in c:c["wal_sample"]("keys-start")
    storage_request(c)
    role_keys(c)
    for pc in ("pc1","pc2","pc3","pc5"):observe_node(c,pc)
    install_stop_key(c,"pc4")
    observe_node(c,"pc4")
    for pc in ("pc1","pc2","pc3","pc4","pc5"):gather_node(c,pc)
    if "wal_sample" in c:c["wal_sample"]("keys-end")
    founding_evidence(c)
    c["phase"]("S3-evidence-complete")
    from relay_prepare import clock_check
    clock_check(c,"S3")
    issuance(c)
    c["phase"]("S3-complete")
    s4_stats(c)
    freeze74(c)
    prepare_candidate(c)
    c["phase"]("S4-0091")
    import db_stages
    if "wal_sample" in c:c["wal_sample"]("before-0091")
    _,approved=db_stages.upgrade(c)
    if "wal_sample" in c:c["wal_sample"]("after-0091")
    c["wal_revision"]="0091_single_operator_approval"
    transition(c)
    activate(c)
    base_backup(c)
    return c,approved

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
    require("prepared" in c and "pc2_review" not in c and c.get("relay_installed") is True
            and c["s0_result"]["admin_cleared"] is True and set(c["stopped_nodes"])=={"pc1","pc2","pc3","pc4"},"inventory order")
    here=Path(__file__).parent
    remote(c,"pc2","test -d /etc/saintvision && test ! -L /etc/saintvision || exit 1\nmkdir /root/key-code")
    for name,pin in [("pc2_code_check.py","79898cdda623f91247807f6fd18c9aeb5b9417c4f72688ee312cdf57b7aa0ab4"),
                     ("sv-access/sv-keytime.sh","2021408a9b48fe555882fc6e07aaf98d10d970f6359ee1094385a30047af6544")]:
        send_text(c,"pc2",(here/name).read_bytes(),Path("/root/key-code")/Path(name).name,pin)
    path="/root/key-code/pc2_code_check.py"
    baseline=remote(c,"pc2","/usr/bin/python3 -ISB "+path+" inventory trialuser")
    result=re.fullmatch("INVENTORY_ONLY ([0-9a-f]{64})",baseline)
    require(result,"PC2 inventory")
    c["pc2_review"]=dict(T=path,CHECK=result[1],OPERATOR="trialuser")
    c.setdefault("surrogates",[]).append("PC2 synthetic inventory stored after access installation, before first key use, no external site approval")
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

def founding_outbox(c,source,approved):
    import hashlib
    user=c["users"]["pc3"]
    parent=Path(c["prepare_inputs"]["transfer"]["OUT"])
    require((user,parent)==c["approved_outbox"] and parent.is_absolute(),"NB-191a account or folder changed")
    body=c["parts"]["191c",1]
    require("191c" not in c["db_blocks"] and hashlib.sha256(body.encode()).hexdigest()==
            "0f68371372a6cfb86cf291d909a8baf6cd49771580064d9fe9236dea742aa0b3","NB-191c source")
    kit=c["restore_tools"]
    names=("verify.tar","pc4_restore.py","pc4_founding_restore.py","manifest.json","snapshot.dump")
    require(set(kit["files"])==set(names[:3]) and isinstance(approved,tuple) and len(approved)==2,"S3 approvals")
    pins={**kit["files"],**dict(zip(names[3:],approved))}
    require(all(re.fullmatch("[a-f0-9]{64}",h) for h in pins.values()),"S3 file pins")
    out=parent/("S3-"+os.urandom(8).hex())
    args=dict(ACCOUNT=user,PARENT=parent,KIT=kit["path"],SOURCE=source,OUT=out,MODE="163b",
              TAR_SHA=pins[names[0]],LAUNCHER_SHA=pins[names[1]],FOUNDING_SHA=pins[names[2]],
              MANIFEST_SHA=approved[0],ARCHIVE_SHA=approved[1])
    ready="BACKUP_OUT_READY 163b 5"
    lines=paste(c,"pc3","191c",args,ready).splitlines()
    require(lines.count("종료 코드 0")==1 and lines.index(ready)<lines.index("종료 코드 0"),"S3 completion")
    checks=[line for line in lines if line.startswith(("ORIGINAL ","COPY ","BACKUP_OUT_READY"))]
    require(checks==[kind+" "+pins[n]+" "+n for n in names for kind in ("ORIGINAL","COPY")]+[ready],
            "S3 original and copy receipts")
    return out,pins

def transfer(c,work,stage,source=None,seen=None,*,approved=None):
    from db_stages import cmd,pin
    from cold_login import put
    user=c["users"]["pc3"]
    settings=c["prepare_inputs"]["transfer"]
    require(work.parent==Path(settings["DEST"]) and re.fullmatch(r"pc4-check\.[a-zA-Z0-9]{8}",work.name),"PC4 destination")
    args={k:settings[k] for k in ("P4","KNOWN","KEY")}
    sent=source is not None
    if sent and stage=="S3":
        out,expected=founding_outbox(c,source,approved)
        args.update(OUT=out,MODE="163b")
    elif sent:
        require(stage in ("S1","S8"),"unknown transfer stage")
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
        expected={n:pin(f) for n,f in files.items()}
        args.update(OUT=out,MODE="178")
    else:args.update(STAGE=stage)
    script=c["db_blocks"]["T0"]+"\n"+render(c["parts"]["191",1 if sent else 2],WORK=work,**args)
    rc,text=c["prompt"]("pc3-user",script,())
    require(rc==0 and "종료 코드 0" in text.splitlines(),"PC4 transfer")
    if sent:
        for n,h in expected.items():require(text.splitlines().count(h+"  "+n)==1,"sent bytes")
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
    transfer(c,work,"S3",src,approved=(manifest,archive))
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

def install_stop_key(c,pc):
    from db_stages import pin
    keys=c.setdefault("middle",{}).setdefault("stop_keys",{})
    require(pc in ("pc1","pc2","pc3","pc4") and pc not in keys,"operator installation order")
    if pc=="pc4":require(c.get("relay_tables_ready") is True and "founding_restore" in c,"restore first")
    src=c["private"]/"operator.pub"
    pem,spki=c["operator_pins"]
    require(pin(src)==pem,"operator source")
    copy=src if pc=="pc3" else Path("/root/received-operator.pub")
    if pc!="pc3":send_text(c,pc,src.read_bytes(),copy,pem)
    paste(c,pc,"147a",dict(ROLE="operator",SRC=copy,PIN=spki),"PUBLIC_KEY_INSTALLED operator "+spki)
    dst=c["trust"]/"operator.pub"
    require(remote(c,pc,"sha256sum <"+str(dst)).split()==[pem,"-"],"installed operator public key")
    keys[pc]=(dst,pem)

def accepted_services(c,project):
    from db_stages import docker
    if c["image_mode"]=="explore":
        require("approved_images" not in c and "approved_cp_sha" not in c,"ambiguous image inputs")
        return None
    roles=("control-plane","worker","observer")
    ids=c["approved_images"]
    require(c["image_mode"]=="approved" and set(ids)==set(roles) and len(set(ids.values()))==1 and
            re.fullmatch("[a-f0-9]{64}",c["approved_cp_sha"]),"backend receipt")
    for role in roles:
        actual=docker("image","inspect","-f",'{{.Id}} {{index .Config.Labels "org.opencontainers.image.revision"}}',project+"-"+role+":latest")
        require(re.fullmatch("sha256:[a-f0-9]{64}",ids[role]) and actual==ids[role]+" "+BASE,"backend tag")
    return ids.copy()

def role_path(pc,role):
    if role in ("root","issuer"):
        require(pc=="pc2","issuance key location")
        return Path("/var/lib/saintvision-issuance")/role/"encrypted.key"
    require(pc=="pc5" and role in ("operator","owner","bootstrap","transfer"),"owner key location")
    base=Path("/root/SaintVisionIssuance")
    if role=="operator":return base/"writer-operator/operator.pk8"
    if role=="owner":return base/"approval-mode/writer-operator/operator.pk8"
    return base/role/"encrypted.key"

def role_keys(c):
    import secrets
    from db_stages import pin,one,docker
    from cold_login import put
    c["phase"]("S3-role-keys")
    trust=Path("/etc/saintvision/node-transition-approval")
    c.update(trust=trust,public=Path("/etc/saintvision/founding-public"),evidence=Path("/etc/saintvision/founding-evidence"),
             state=Path("/etc/saintvision/founding-server"),key_files={},node_reviews={})
    c["dsn_file"]=c["state"]/"admin.dsn"
    c["public"].mkdir(mode=0o700)
    passwords={}
    prior=c["answer"]
    c["answer"]=lambda role:passwords[role] if role in passwords else prior(role)
    c["surrogates"].append("Linux PC5 key generation, public key checks and record inputs replace Windows NB-170a/215b/136c/146/171/147b/148b. No Windows ACL proof.")
    def generate(pc,role):
        pwd=passwords[role]=secrets.token_hex(32)
        key=role_path(pc,role)
        path=key.parent
        c["key_files"][role]=key
        make="openssl genpkey -algorithm ED25519 -aes-256-cbc -pass stdin -out ROLE.pem"
        if role=="bootstrap":
            require(pc=="pc5","bootstrap location")
            make="openssl pkey -in /run/first-key.pem -aes-256-cbc -passout stdin -out ROLE.pem"
        result=remote(c,pc,"mkdir -p /root/founding-keys "+str(path.parent)+"\nmkdir -m700 "+str(path)+"\ncd "+str(path)+"\n"+r"""
set -C
IFS= read -r secret
printf '%s\n' "$secret" | MAKEKEY
printf '%s\n' "$secret" | openssl pkey -in ROLE.pem -passin stdin -pubout -out ROLE.pub
unset secret
openssl pkey -pubin -in ROLE.pub -outform DER | sha256sum | cut -d' ' -f1 > ROLE.spki-sha256
cat ROLE.spki-sha256 ROLE.pub
""".replace("MAKEKEY",make).replace("ROLE.pem",key.name).replace("ROLE","operator" if role=="owner" else role),pwd+"\n")
        digest,pem=result.split("\n",1)
        require(re.fullmatch("[a-f0-9]{64}",digest),"role key")
        local=c["private"]/(role+".pub")
        put(local,(pem+"\n").encode())
        require(remote(c,"pc3","openssl pkey -pubin -in "+str(local)+" -outform DER | sha256sum").split()==[digest,"-"],"public key mismatch")
        if role=="bootstrap":
            old="/etc/saintvision/sv-approval/issuance/"
            require(remote(c,pc,"cmp /run/first.pub "+str(path/"bootstrap.pub")+" && sha256sum </run/first.pub").split()==[pin(local),"-"]
                    and remote(c,"pc1","cat "+old+"bootstrap.spki-sha256")==digest
                    and remote(c,"pc1","sha256sum <"+old+"bootstrap.pub").split()==[pin(local),"-"],"prepared relay bootstrap differs")
            c["bootstrap_pin"]=digest
        if role=="operator":
            c["operator_pins"]=(pin(local),digest)
            for target in ("pc2","pc3","pc1"):install_stop_key(c,target)
        if role=="owner":
            paste(c,"pc3","147a",dict(ROLE=role,SRC=local,PIN=digest),"PUBLIC_KEY_INSTALLED "+role+" "+digest)
        return digest
    for name in ("operator","owner"):generate("pc5",name)
    remote(c,"pc5","install -d -m700 "+str(trust/"issuance")+"\ncp /root/SaintVisionIssuance/writer-operator/operator.{pub,spki-sha256} "+str(trust)+"/")
    cp=c["prepare_inputs"]["firewall"]["pc3"]
    require("initial_backend" not in c,"duplicate server preparation")
    approved=accepted_services(c,"trial")
    c["initial_backend"]=(c["image_mode"],"trial",tuple(sorted((approved or {}).items())),c.get("approved_cp_sha"))
    if approved is None:
        c["surrogates"].append("Exploration only: disposable backend builds instead of approved archive.")
        docker("build","-q","-t","trial-control-plane","--build-arg","INV_RELEASE_SOURCE_SHA="+BASE,"-f","deploy/Dockerfile.backend",".",cwd=c["repo"])
    image=docker("image","inspect","-f","{{.Id}}","trial-control-plane")
    if approved is not None:require(image==approved["control-plane"],"first CP identity")
    digest=docker("run","--rm","--network","none","--entrypoint","/usr/local/bin/python3",image,"-IBc","import hashlib;print(hashlib.file_digest(open('/proc/self/exe','rb'),'sha256').hexdigest())")
    if approved is not None:require(digest==c["approved_cp_sha"],"CP executable approval")
    paste(c,"pc3","195",dict(STEP="server",CP_ID=image,CP_SHA=digest,CP_IP=cp),"FOUNDING_INPUT_OK server",t1=True)
    c["control_image"]=image
    out=c["private"]/"product-key"
    fp=one(paste(c,"pc3","145",dict(OUT=out),"PRODUCT_KEY_READY ",t1=True),"PRODUCT_KEY_READY")
    paste(c,"pc3","147a",dict(ROLE="product",SRC=out/"product.pub",PIN=fp),"PUBLIC_KEY_INSTALLED product "+fp)
    pc2_product=Path("/root/initial-product.pub")
    send_text(c,"pc2",(out/"product.pub").read_bytes(),pc2_product,pin(out/"product.pub"))
    paste(c,"pc2","147a",dict(ROLE="product",SRC=pc2_product,PIN=fp),"PUBLIC_KEY_INSTALLED product "+fp)
    ready=paste(c,"pc2","262",{},"SPENT_READY ")
    require([x for x in ready.splitlines() if x.startswith("SPENT_READY")]==["SPENT_READY 0"],"PC2 prior issuance records")
    for f in out/"product.pub",out/"product.spki-sha256":send_text(c,"pc5",f.read_bytes(),trust/"issuance"/f.name,pin(f))
    for role in ("bootstrap","transfer"):
        generate("pc5",role)
        remote(c,"pc5","cp /root/SaintVisionIssuance/"+role+"/"+role+".{pub,spki-sha256} /root/founding-keys/")
    args=dict(ACCESS="/root/key-code")
    paste(c,"pc2","167",dict(args,STEP="hold"),"KEY_USE_CLEAR")
    try:
        for role in ("root","issuer"):
            paste(c,"pc2","227",c["pc2_review"],"PC2_FILES_MATCH ")
            generate("pc2",role)
    finally:paste(c,"pc2","167",dict(args,STEP="release"),"RELEASED")

def observe_node(c,pc):
    from db_stages import docker,pin
    slot="node"+pc[-1]
    out=Path("/root/node-observed")
    exe=out/"inv-node"
    argv=out/"argv.json"
    node_sha="59a1876f4354bfef90db04dca40f4144b922e84088027b56ffa83975a87c4872"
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
    if pc in ("pc2","pc3","pc5"):args.extend(["--local","/etc/saintvision/founding-server/public" if pc=="pc3" else "/var/lib/saintvision-issuance" if pc=="pc2" else "/root/founding-keys"])
    result=remote(c,pc,role_cmd(c,pc,*args))
    digest,=re.findall(r"(?m)^Review "+slot+" ([0-9a-f]{64})$",result)
    c["node_reviews"][slot]=digest
    c.setdefault("node_addresses",{})[slot]=ip
    c.update(node_sha=node_sha,node_exe=exe)

def gather_node(c,pc):
    import base64,hashlib
    from cold_login import put
    require(c.get("relay_tables_ready") is True and len(c["node_reviews"])==5,"connection tables before gather")
    home=Path("/etc/saintvision/founding-node")
    for name in remote(c,pc,"ls -1 "+str(home/"public")).splitlines():
        require(re.fullmatch(r"[A-Za-z0-9_-]+\.[a-z0-9.-]+",name),"public input")
        path=home/"public"/name
        raw=base64.b64decode(remote(c,pc,"base64 -w0 "+str(path)),validate=True)
        require(remote(c,pc,"sha256sum <"+str(path)).split()==[hashlib.sha256(raw).hexdigest(),"-"],"public artifact changed")
        put(c["public"]/name,raw)

def founding_evidence(c):
    import json,ipaddress
    from db_stages import pin
    mid=c["middle"]
    require(set(mid["stop_keys"])=={"pc1","pc2","pc3","pc4"},"operator coverage")
    addresses=[]
    for slot in ("node1","node2","node3","node4","node5"):
        ip=json.loads((c["public"]/(slot+".json")).read_bytes())["ip"]
        require(str(ipaddress.IPv4Address(ip))==ip==c["node_addresses"][slot],"node address changed")
        addresses.append(ip)
    require(len(set(addresses))==5,"node address overlap")
    mid["addresses"]=tuple(addresses)
    # Only inspect the disposable ledger and custody roots, before creating any issuance history.
    matches=[]
    for pc in ("pc1","pc2","pc3","pc4","pc5"):
        result=remote(c,pc,r"""
for path in /etc/saintvision/node-transition-approval/issuance/bootstrap /etc/saintvision/node-transition-approval/founding /etc/saintvision/node-transition-approval/issuance/recovery /root/SaintVisionIssuance/issuance/bootstrap /root/SaintVisionIssuance/issuance/recovery; do
  test ! -L "$path"
  if test -e "$path"; then
    test -d "$path"
    find "$path" -mindepth 1 -printf 'FOUND\n' -quit
  fi
done""")
        require(set(result.splitlines())<={"FOUND"},"ledger review")
        if result:matches.append(pc)
    mid["original_matches"]=tuple(matches)
    require(not matches,"prior issuance exists")
    c["surrogates"].append("Synthetic ledger and custody directories inspected before issuance. External custodian search not rehearsed.")
    f=c["s0_result"]["originals"]
    require(len(c["node_reviews"])==5 and all(pin(Path(p))==sha for p,sha in f.values()),"changed S0 files")
    paste(c,"pc3","195",dict(STEP="evidence",SEARCH=f["search"][0],SEARCH_SHA=f["search"][1],RESTORE=c["founding_restore"],
        LEGACY_DIR=Path(f["ca.pem"][0]).parent,CA_SHA=f["ca.pem"][1],DEV_SHA=f["devices.pem"][1],SIGN_SHA=f["signer.pub"][1],
        NODE_EXE=c["node_exe"],NODE_SHA=c["node_sha"],LOGIN_CA=f["login-ca"][0],LOGIN_SHA=f["login-ca"][1]),"FOUNDING_INPUT_OK evidence",t1=True)

    evidence=json.loads((c["evidence"]/"search.json").read_bytes())
    require(evidence["completed"] is True and evidence["originalLedger"]=="not-found" and
            evidence["reportDigest"]==f["search"][1]==pin(c["evidence"]/"search.md"),"ledger search changed")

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
    private.mkdir(mode=0o700)
    install_db(c,"state")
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
    c["phase"]("S3-confirm-nodes")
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
        chain_bytes=get("pc2",chain)
        c["chain_sha"]=sha256(chain_bytes).hexdigest()
        put(public/"chain.pem",chain_bytes)
        require(pin(public/"chain.pem")==c["chain_sha"],"S3 chain receipt")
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

def capacity_diagnostics(phase,rc,text):
    # Whitelist anchored numeric values. Terminal text never enters the report.
    phase("NB-214-rc"+str(rc if type(rc) is int else "unknown"))
    kinds=("enough가 false","보관 디스크가 ","복원 PC의 보관 폴더가 ","DB 디스크가 ",
           "경보가 있습니다","보관 상태가 ","하루 WAL 양을","NB-91의 점검","읽지 못했습니다",
           "enough가 null","enough가 아직","Traceback","Permission denied","TRIAL_MODULE ","CAPACITY_")
    for i,k in enumerate(kinds):
        if k in text:phase("NB-214-class-"+str(i))
    for line in text.splitlines():
        match=re.fullmatch(r"(보관 디스크 쓸 수 있음|복원 PC 쓸 수 있음|DB 디스크 남음) (-?[0-9]{1,9})\.([0-9]{2})GiB (?:필요|최소) ([0-9]{1,9})\.([0-9]{2})GiB",line)
        if match:
            name={"보관":"local","복원":"far","DB":"db"}[match[1].split()[0]]
            phase("NB-214-"+name+"-free"+match[2]+"p"+match[3]+"-need"+match[4]+"p"+match[5])

def s4_stats(c):
    import json,hashlib
    from db_stages import pin,cmd,docker
    from continuity import stats_round,provisional
    from continuous_job import check_live
    here=Path(__file__).parent
    trace=Path("/var/lib/continuous-trial")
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
    retention=c["repo"]/"tools/pitr_archive_retention.py"
    target=trace/"tools"/retention.name
    require(pin(retention)==variants["NB-214-launch"]["retention"],"retention source")
    cmd("install","-m","0644",retention,target)
    require(pin(target)==variants["NB-214-launch"]["retention"],"retention copy")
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
    home=Path("/srv/trial-wal-local/continuous-wal")
    far=Path("/mnt/trial-wal-far/archive")
    require(os.path.ismount("/srv/trial-wal-local"),"local trial mount")
    cmd("chown","runner","/srv/trial-wal-local")
    remote(c,"pc4","mountpoint -q /mnt/trial-wal-far && chown "+shlex.quote(c["users"]["pc4"])+" /mnt/trial-wal-far")
    c["surrogates"].append("WAL and base storage use two sparse ext4 filesystems on a shared 3 GiB tmpfs. No physical capacity evidence.")
    host=c["users"]["pc4"]+"@walpc4"
    baseline=identity()
    setup=remote(c,"pc3-runner",r"""
test -c /dev/fuse
test -x /opt/saintvision/venv/bin/python
test -r /opt/saintvision/repo/tools/pitr_archive.py
test ! -e /srv/trial-wal-local/continuous-wal
sudo -n install -d -o runner -g "$(id -gn)" -m 700 /srv/trial-wal-local/continuous-wal
cd /srv/trial-wal-local/continuous-wal
mkdir archive base private work
test ! -e /mnt/continuous-offsite && test ! -L /mnt/continuous-offsite
sudo -n mkdir -m700 /mnt/continuous-offsite
sudo -n chown runner:"$(id -gn)" /mnt/continuous-offsite
mkdir /mnt/continuous-offsite/wal-mount
mkdir -p ~/.ssh
test ! -e ~/.ssh/config
ssh-keygen -q -t ed25519 -N '' -C trial-wal -f private/peer
cat private/peer.pub""")
    require(re.fullmatch(r"ssh-ed25519 [A-Za-z0-9+/=]+ trial-wal",setup),"WAL transfer identity")
    remote(c,"pc4-user","cat >> ~/.ssh/authorized_keys",setup+"\n")
    public=remote(c,"pc4","cat /etc/ssh/ssh_host_ed25519_key.pub").split()[:2]
    addr=docker("inspect","-f",'{{(index .NetworkSettings.Networks "trial-private").IPAddress}}',"pc4")
    require(str(__import__("ipaddress").IPv4Address(addr))==addr and public[0]=="ssh-ed25519","PC4 archive address")
    remote(c,"pc3-runner","set -C\ncat > /srv/trial-wal-local/continuous-wal/private/hosts","walpc4 "+" ".join(public)+"\n")
    remote(c,"pc3-runner","set -C\ncat > ~/.ssh/config\nssh -n -o BatchMode=yes "+host+" true",
           "Host walpc4\n HostName "+addr+"\n IdentityFile /srv/trial-wal-local/continuous-wal/private/peer\n IdentitiesOnly yes\n UserKnownHostsFile /srv/trial-wal-local/continuous-wal/private/hosts\n HostKeyAlias walpc4\n StrictHostKeyChecking yes\n")
    key=far.parent/"backup.identity"
    recipient=remote(c,"pc4-user","age-keygen -o "+str(key)+" 2>/dev/null\nage-keygen -y "+str(key))
    require(re.fullmatch(r"age1[a-z0-9]+",recipient),"PC4 recipient")
    c.update(wal_home=home,wal_far=far,wal_host=host,recipient=recipient,recovery_key=key)
    prefix=c["db_blocks"]["T0"]+"\n"+render(c["db_blocks"]["T1"],REPO=c["repo"],APPROVED_SHA=BASE,PRIVATE=home/"private")+"\n"
    def call(script,data="",steps=()):
        require(data=="","WAL input")
        trial214="/var/lib/continuous-trial/wal_import_trace.py" in script
        if trial214:
            import shutil
            if "wal_sample" in c:c["wal_sample"]("capacity")
            c["phase"]("NB-214-trial")
            for label,path in (("local",home/"archive"),("far",far/"wal")):
                if label=="local":free=shutil.disk_usage(path).free
                else:
                    raw=remote(c,"pc4-user","stat -f -c '%a %S' "+shlex.quote(str(path)))
                    require(re.fullmatch(r"[0-9]+ [0-9]+",raw),"offsite available blocks")
                    count,size=map(int,raw.split())
                    free=count*size
                c["phase"]("NB-214-"+label+"-freeMiB-"+str(free//1048576))
        elif "CAPACITY_PROVISIONAL_OK" in script:c["phase"]("NB-214-original")
        rc,out=c["prompt"]("pc3-runner",prefix+script,steps)
        if trial214:capacity_diagnostics(c["phase"],rc,out)
        return rc,out
    def run(n,marker,steps=(),**values):
        c["phase"]("NB-"+n+"-runner")
        rc,out=call(render(c["parts"][n,1],**values),steps=steps)
        require(rc==0 and marker in out and "종료 코드 0" in out.splitlines(),"WAL "+n)
        return out
    c["wal_run"]=run
    def prepare():
        paste(c,"pc4-user","90a",dict(FAR_WAL=far),"FAR_WAL_OK "+c["users"]["pc4"])
        config=dict(container="saintvision-postgres",archive=str(home/"archive"),backups=str(home/"base"),offsite="/mnt/continuous-offsite/wal-mount/wal",
                    recipient=recipient,minFreeGiB=2,keepDays=14)
        path=home/"private/config.json"
        remote(c,"pc3-runner","set -C\ncat >"+str(path),json.dumps(config))
        run("90b","OFFSITE_READY",CONFIG=path,FAR_HOST=host,FAR_WAL=far,SEEN=Path("/mnt/continuous-offsite/wal-mount"))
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
    args=iter([values["SERVICE"],values["SERVICE_FILE"],values["PASS_FILE"],"",c["restore_repo"],c["python"],backup])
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

def prepare_candidate(c):
    import json,hashlib
    from db_stages import pin,write,cmd,docker
    from cold_login import put
    c["phase"]("S4-candidate-images")
    inputs=c["data_inputs"]
    project=inputs["PROJECT"]
    repo=c["repo"]
    root=Path("/root/c19-inputs")
    folder=root/"candidate"
    folder.mkdir(mode=0o700,parents=True)
    root.chmod(0o700)
    src=Path(__file__).parent/"site_inputs.py"
    require(pin(src)==c["manifest"]["fieldTools"]["input-prep/site_inputs.py"],"candidate preparation tool")
    put(root/"site_inputs.py",src.read_bytes())
    env=dict(os.environ)
    env.update(dict(x.split("=",1) for x in c["env_file"].read_text().splitlines()))
    env.update(INV_RELEASE_SOURCE_SHA=BASE,INV_RELEASE_APPROVED_SHA=BASE,INV_RELEASE_EXECUTE="1")
    compose=repo/"docker-compose.prod.yml"
    approved=accepted_services(c,project)
    require(c["initial_backend"]==(c["image_mode"],project,tuple(sorted((approved or {}).items())),c.get("approved_cp_sha")),"backend selection changed")
    if approved is None:cmd("docker","compose","--project-name",project,"-f",compose,"build","worker","observer",cwd=repo,env=env)
    images={role:docker("image","inspect","-f","{{.Id}}",project+"-"+role) for role in ("control-plane","worker","observer")}
    if approved is not None:require(images==approved,"NB-196 image identities")
    require(images["control-plane"]==c["control_image"],"CP image changed")
    card=dict(project=project,epoch=c["epoch"],postgres=inputs["PG_IMAGE_ID"],minio=c["data_facts"]["minio"]["image"],
        repoDigest=inputs["MINIO_IMAGE"],candidate=dict(revision=BASE,images=images,configFiles=dict(compose=dict(path=str(compose),sha256=pin(compose)))))
    file=folder/"card.json"
    write(file,json.dumps(card,sort_keys=True))
    target=folder/"candidate.json"
    data=c["env_file"].parent/"data-services.json"
    c["phase"]("NB-252b-pc3")
    previous=list(c.get("field_tool_records",[]))
    require(c["verify_field_tools"]("pc3") is True,"field tools before 196")
    records=c["field_tool_records"]
    require(records[:-1]==previous and len(records)==len(previous)+1,"field tools evidence count")
    pc,name,digest=records[-1]
    path=Path(name)
    require(pc=="pc3" and re.fullmatch(r"/etc/saintvision/field-tools/[0-9]{8}T[0-9]{6}Z-[a-zA-Z0-9]{6}",name)
            and all(row[1]!=name for row in previous) and path.resolve(strict=True)==path and path.is_file()
            and path.stat().st_nlink==1 and path.stat().st_uid==0 and pin(path)==digest,"field tools record")
    text=paste(c,"pc3","196",dict(CARD_SHA=pin(file),ENV_FILE=c["env_file"],ENV_SHA=pin(c["env_file"]),DATA_FILE=data,
        DATA_SHA=c["data_services_pin"]),"CHECKED candidate",t1=True)
    require("candidate.json "+pin(target) in text.splitlines(),"candidate output")
    p=c["private"]
    write(p/"migrate",c["installer"]().replace("postgresql:","postgresql+psycopg:"))
    write(p/"audit",c["installer"]())
    require(c['ssh_service_ready'](c) is True,'SSH service is not active before listener review')
    cmd('systemctl','is-active','--quiet','ssh.service')
    outside=sorted((r.split()[3],sorted(set(re.findall(r'"([^"]+)"',r)))) for r in cmd("ss","-H","-lntp").splitlines()
                   if not r.split()[3].startswith(("127.","[::1]:")))
    require(not any(x[0].endswith(":8080") for x in outside),"external application listener")
    c["listen_pin"]=hashlib.sha256(json.dumps(outside,sort_keys=True).encode()).hexdigest()
    c["surrogates"].append("Synthetic listener baseline captured with only data services and closed screen before ready")
    ids={k.upper().replace("-","_")+"_ID":v for k,v in images.items()}
    c.update(candidate_fields=dict(**ids,MANIFEST_SHA256=pin(target),CANDIDATE=target,ORIGIN=c["origin"],ISSUER=c["issuer"],
        MIGRATION_FILE=p/"migrate",AUDIT_FILE=p/"audit"),config_dir=p/"config",receipt=p/"s4-release/receipt.json")
    def candidate(script,data):
        require(data in ("","FROZEN_74_BACKUP_VERIFIED\n"),"candidate input")
        prompts=[("FROZEN_74_BACKUP_VERIFIED 입력: ",data.strip())] if data else []
        return c["prompt"]("pc3",script,prompts)
    c["run_candidate"]=candidate
    channel=c["run"]
    def route(script,data):
        if script.startswith("kit="+shlex.quote(str(c["kit"]))+"\ncard="):return candidate(script,data)
        return channel(script,data)
    c["run"]=route

def archive_account(c):
    from ipaddress import IPv4Address
    account=c["archive_account"]
    addr,top,keeper,reader=account
    require(type(account) is tuple and str(IPv4Address(addr))==addr and top==Path("/mnt/trial-wal-far/archive")
            and keeper=="runner" and reader==c["users"]["pc4"] and re.fullmatch("[a-z_][a-z0-9_-]*",reader)
            and reader not in ("root","sv-archive"),"archive account")
    if "wal_account" in c:require(account==c["wal_account"],"archive account changed")
    return account

def archive_transport_ready(c,stage):
    c["phase"](stage+"-259d-preflight")
    rc,out=c["channels"]["pc3-runner"]("""command -v sshfs >/dev/null || exit 41
command -v fusermount3 >/dev/null || exit 42
test -c /dev/fuse && test -r /dev/fuse && test -w /dev/fuse || exit 43
echo ARCHIVE_TRANSPORT_READY""","")
    if rc:
        c["phase"](stage+"-259d-"+{41:"sshfs",42:"fusermount3",43:"fuse"}.get(rc,"channel"))
    require(rc==0 and out.splitlines()==["ARCHIVE_TRANSPORT_READY"],"archive transport unavailable")

def receipt_store(c,stage):
    from hashlib import sha256
    require(stage in ("S4","S4-new","S4-api","S12"),"receipt stage")
    body=c["parts"]["326",1]
    require(sha256(body.encode()).hexdigest()=="faadd630504ff0125331c2914c5159505a80923324e115196ccb1888271a9569","326 source")
    disk=c.get("receipt_disk","/srv")
    require(re.fullmatch(r"(/[A-Za-z0-9][A-Za-z0-9._-]*)+",disk),"receipt disk")
    attempts=c.setdefault("receipt_attempts",{})
    attempts[stage]=attempts.get(stage,0)+1
    require(attempts[stage]<=99,"receipt attempts")
    use=stage+"-"+str(attempts[stage])
    store=Path(disk)/"sv-receipts"/use
    ready="RECEIPT_STORE_READY "+use
    script=render(body,DISK=disk,USE=use)
    prefix=c["db_blocks"]["T0"]+"\n"
    c["phase"](stage+"-326-original")
    rc,answer=c["prompt"]("pc4",prefix+script,())
    verdict="separate"
    if rc:
        reason="중단: 물리 디스크를 알아낼 수 없습니다. 별도 디스크를 적습니다. 없으면 소유자의 승인을 받습니다"
        observed=[x for x in answer.splitlines() if x.strip()]
        require(rc==1 and observed in (["DISK unknown",reason,"종료 코드 1"],[reason,"DISK unknown","종료 코드 1"]),"326 refusal")
        from job_channels import hosted
        hosted()
        c["phase"](stage+"-326-UNKNOWN-REFUSED")
        c["surrogates"].append("NB-326 PC4 physical disk unverified on GitHub, owner decision simulated")
        c["phase"](stage+"-326-PC4-DISK-UNVERIFIED")
        require(script.count("ACCEPT='none'")==1,"326 default")
        verdict="unknown"
        rc,answer=c["prompt"]("pc4",prefix+script.replace("ACCEPT='none'","ACCEPT='unknown'"),())
    lines=[x for x in answer.splitlines() if x.startswith(("DISK ","STORE=","RECEIPT_STORE_READY","종료 코드","중단:"))]
    require(rc==0 and lines==["DISK "+verdict,"STORE='"+str(store)+"'",ready,"종료 코드 0"],"326 result")
    return store

def archive_receipt(c,folder,cipher,identity,*,stage="S4"):
    from db_stages import pin
    require(folder.is_absolute() and re.fullmatch(r"release\.[a-zA-Z0-9]{8}",folder.name)
            and pin(folder/"release.tar.age")==cipher,"receipt source")
    addr,top,keeper,_=archive_account(c)
    archive_transport_ready(c,stage)
    sent=paste(c,"pc3","259d",dict(D=folder,PIN=cipher,KEEPER=keeper,HOST=addr,TOP=top),"RELEASE_SENT ")
    source=top/"release"/("release-"+cipher[:16]+".tar.age")
    require([x for x in sent.splitlines() if x.startswith("RELEASE_SENT")]==["RELEASE_SENT "+str(source)],"receipt destination")
    store=receipt_store(c,stage)
    pc4=c["db_blocks"]["T0"]+"\n"+render(c["parts"]["259d",2],FROM=source,STORE=store,IDENTITY=identity,PIN=cipher)
    c["phase"](stage+"-36take")
    rc,answer=c["prompt"]("pc4",pc4,())
    require(rc==0 and answer.splitlines().count(cipher+"  "+str(store/"release.tar.age"))==1
            and [x for x in answer.splitlines() if x.startswith("종료 코드")]==["종료 코드 0"],"PC4 custody")
    return True

def receipt(c):
    from db_stages import pin
    from cold_login import put
    import json
    src=Path(__file__).parent
    root=c["private"]/"receipt-tools"
    root.mkdir(mode=0o700)
    for n,digest in [("NB-158.bash",c["old_runs_block"]),("NB-T0.bash",c["db_blocks"]["T0"])]:
        require((src/n).read_bytes()==digest.encode(),"receipt block drift")
        put(root/n,(src/n).read_bytes())
    tool=root/"release_receipt.py"
    put(tool,(src/tool.name).read_bytes())
    require(pin(tool)==c["manifest"]["fieldTools"]["release_receipt.py"],"receipt code")
    args=dict(STAGE="S4-new",ENV_FILE=c["env_file"],NB193=tool,SERVICE=backup_fields(c)["SERVICE"],RECIPIENT=c["recipient"])
    text=paste(c,"pc3","193",dict(args,STEP="copy",D="none",SET="none",REMOTE="none"),"COPY_TO_CUSTODIAN ",t1=True)
    path,cipher,group=re.findall(r"(?m)^COPY_TO_CUSTODIAN (/\S+/release.tar.age) ([a-f0-9]{64}) SET ([a-f0-9]{64})$",text)[0]
    folder=Path(path).parent
    require(folder.parent==c["private"] and pin(path)==cipher and pin(folder/"set.json")==group,"S4 release archive")
    store=Path("/root")/folder.name
    remote(c,"pc4","mkdir "+str(store))
    c["middle"].setdefault("dirs",{})["pc3"]=c["private"]
    c.setdefault("release_transfers",set()).add((folder,store))
    try:c["copy"]("pc3",Path(path),"pc4",store/"release.tar.age",cipher)
    finally:c["release_transfers"].remove((folder,store))
    pc4=c["db_blocks"]["T0"]+"\n"+render(c["parts"]["193",2],STORE=store,IDENTITY=c["recovery_key"],PIN=cipher)
    rc,answer=c["prompt"]("pc4",pc4,())
    require(rc==0 and cipher+"  "+str(store/"release.tar.age") in answer.splitlines() and "종료 코드 0" in answer.splitlines(),"PC4 custody")
    final=paste(c,"pc3","193",dict(args,STEP="finish",D=folder,SET=group,REMOTE=cipher),"RELEASE_RECEIPT_OK S4 ",t1=True)
    require("RELEASE_RECEIPT_OK S4 "+str(folder/"receipt.json")+" "+pin(folder/"receipt.json") in final.splitlines(),"S4 receipt result")
    dest=c["receipt"].parent
    dest.mkdir(mode=0o700)
    for n in ("working.tar","objects.tar","restore.tar","receipt.json"):
        put(dest/n,(folder/n).read_bytes())
        require(pin(dest/n)==pin(folder/n),"release evidence changed")
    value=json.loads(c["receipt"].read_bytes())
    require(value["setSha256"]==group and value["encryptedSha256"]==cipher and value["sourceSha"]==BASE,"S4 receipt changed")
    c.update(release_folder=folder,receipt_pin=pin(c["receipt"]))
    return True

def confirm_target(label):
    return [(re.compile(r"번호 ([1-9][0-9]{3}): "),lambda m:label+" "+m[1])]

def transition_prompt(label):
    return [(re.compile(r"(?m)^  대상: "+re.escape(label)+r"\r?\n  사유: [^\r\n]+\r?\n대상 이름과 번호를 한 칸 띄어 적으세요\. 번호 ([1-9][0-9]{3}): "),lambda m:label+" "+m[1])]

def transition_result(rc,text,marker,expected,label=None):
    require(rc==0 and text.count(marker)==1,"transition command")
    if label is not None:
        prompt,=transition_prompt(label)
        matches=list(prompt[0].finditer(text))
        require(len(matches)==1 and text.count("대상 이름과 번호를 한 칸 띄어 적으세요.")==1,"transition confirmation")
        text=text[matches[0].end():]
    lines=text.splitlines()
    require([line for line in lines if line.startswith(marker)]==[expected]
            and [line for line in lines if line.startswith("종료 코드")]==["종료 코드 0"]
            and lines.index(expected)<lines.index("종료 코드 0"),"transition result")

def install_db(c,step):
    from installation_access import contract
    extra,suffix,names=contract(c)
    from db_stages import pin
    source=c["install_source"] if step=="close" else (c["env_file"].parent,c["data_services_pin"])
    require(pin(source[0]/"data-services.json")==source[1] and (step=="close" or c["env_file"].name=="server.env"),"installation source")
    require(c["state"]==Path("/etc/saintvision/founding-server") and c["dsn_file"]==c["state"]/"admin.dsn","founding state")
    require(c.get("install_step") in {"state":(None,),"open":("state",),"close":("opening","open")}[step],"installation order")
    if step!="state":require(c["install_source"]==source,"installation source changed")
    markers={"state":"ADMIN_DSN_PLACED","open":"INSTALL_DB_OPEN","close":"INSTALL_DB_CLOSED"}
    if step=="open":c["install_step"]="opening"
    text=paste(c,"pc3","256",dict(STEP=step,OUT=source[0],PIN=source[1],LEDGER="none",**extra),markers[step],t1=True)
    expected=markers[step]
    if step=="state":
        expected+=" "+str(c["state"])+" "+pin(c["dsn_file"])
    elif step=="open":
        expected+=" PGSERVICE=sv_install SERVICE_FILE=/run/sv-install-db/service.conf PASS_FILE=/run/sv-install-db/pass"+suffix
    else:require(not os.path.lexists("/run/sv-install-db"),"installation service remains")
    require([line for line in text.splitlines() if line.startswith(tuple(markers.values()))]==[expected],"installation result")
    if step=="state":c.update(install_source=source,admin_pin=expected.split()[-1])
    if step=="open":c["install_files"]=tuple(pin(Path("/run/sv-install-db")/n) for n in names)
    c["install_step"]=step

from contextlib import contextmanager

@contextmanager
def installation_session(c):
    require(c.get("install_step")=="state","installation session order")
    original=None
    try:
        install_db(c,"open")
        yield
    except BaseException as exc:
        original=exc
        raise
    finally:
        if c.get("install_step") in ("opening","open"):
            failed_at=c["current_phase"]() if original is not None and "current_phase" in c else None
            try:install_db(c,"close")
            except BaseException as cleanup:
                c["install_close_unverified"]=True
                c["phase"]("S4-install-failed-close-unverified" if original is not None else "S4-install-close-unverified")
                if original is not None:raise original from cleanup
                raise
            if failed_at:c["phase"](failed_at)

def transition_service(c):
    from db_stages import cmd,pin
    from continuous_job import check_live
    service,password=(Path("/run/sv-install-db")/n for n in ("service.conf","pass"))
    from installation_access import contract
    names=contract(c)[2]
    require(c["install_step"]=="open" and tuple(pin(service.parent/n) for n in names)==c["install_files"],"install service changed")
    values=dict(SERVICE="sv_install",SERVICE_FILE=service,PASS_FILE=password)
    env={k:v for k,v in os.environ.items() if not k.startswith("PG")}
    env.update(PGSERVICE="sv_install",PGSERVICEFILE=str(service),PGPASSFILE=str(password))
    live=check_live(c)
    require(live==c["move_live"],"transition target changed")
    query="""SELECT system_identifier::text,current_database(),oid::text,current_user,
             current_setting('transaction_read_only'),(SELECT version_num FROM public.alembic_version),
             (SELECT tenant_id::text FROM inv.tenants),(SELECT epoch::text FROM inv.control_epoch WHERE singleton)
             FROM pg_control_system(),pg_database WHERE datname=current_database()"""
    observed=cmd("psql","-XqAtw","-v","ON_ERROR_STOP=1","-c",query,env=env)
    require(observed=="|".join((*live[:3],"postgres","off","0091_single_operator_approval",c["tenant"],c["epoch"])),
            "install service identity or write mode")
    return values,env

def transition(c):
    from db_stages import cmd,pin
    import json
    from continuous_job import check_live
    c["phase"]("S4-transition-install")
    repo=c["repo"]
    owner="trial_founding"
    c["founding_owner"]=owner
    with installation_session(c):
        values,env=transition_service(c)
        digest="b72e75e49f98a10981ad4cb167bc093818a69d4bee88568bd80e868ea1e87c2d"
        require(pin(repo/"tools/install_transition_guards.py")==digest,"transition installer")
        flags=c["parts"]["138",1]
        require(flags.count("{{C19_INSTALL_GUARDS_SHA256}}")==1,"guard placeholder")
        b=c["db_blocks"]
        script=b["T0"]+"\n"+render(b["T1"],REPO=repo,APPROVED_SHA=BASE,PRIVATE=c["private"])+"\n"+render(
            flags.replace("{{C19_INSTALL_GUARDS_SHA256}}",digest),OWNER=owner,**values)
        c["phase"]("NB-138-pc3")
        rc,text=c["prompt"]("pc3",script,transition_prompt(c["database"]))
        transition_result(rc,text,"FOUNDING_TABLES_INSTALLED","FOUNDING_TABLES_INSTALLED",c["database"])
        c["phase"]("S4-transition-rights")
        doc=(repo/"deploy/lan/transition/SUCCESSION.md").read_text()
        rights,=re.findall(r"(?m)^("+re.escape("-- transition operator rights")+r"\n[\s\S]+?)^"+chr(96)*3,doc)
        check,=re.findall(r"(?m)^(-- transition operator check\n[\s\S]+?)^"+chr(96)*3,doc)
        expected,=re.findall(r"(?m)^(execution_deliveries\|node_id,phase,tenant_id\n[\s\S]+?)^"+chr(96)*3,doc)
        require(transition_service(c)[0]==values,"operator service changed")
        psql=["psql","-XqAt","--single-transaction","-v","ON_ERROR_STOP=1","-v","operator="+owner,"-f","-"]
        cmd(*psql,input=rights,env=env)
        require(cmd(*psql,input=check,env=env)==expected.strip(),"operator rights")
        audit=cmd(c["python"],"-B","tools/check_transition_definer_profile.py","--expect","transition","--operator-role",owner,"--json",
                  cwd=repo,env=dict(os.environ,INV_AUDIT_DSN=c["installer"]()))
        require(json.loads(audit)["status"]=="matches_reviewed_policy","definer review")
        for step in ("swap","check"):
            changes=transition_service(c)[0] if step=="swap" else dict.fromkeys(values,"none")
            out=paste(c,"pc3","180",dict(changes,STEP=step,STATE=c["state"],TENANT=c["tenant"],EPOCH=c["epoch"],OWNER=owner,
                BEFORE=c["admin_pin"] if step=="swap" else "none"),"FOUNDING_LOGIN_OK ",t1=True,steps=transition_prompt(owner) if step=="swap" else ())
            expected_login="FOUNDING_LOGIN_OK 계정="+owner+" DB="+c["database"]+" sha256="+pin(c["dsn_file"])
            transition_result(0,out,"FOUNDING_LOGIN_OK",expected_login,owner if step=="swap" else None)
    c["founding_dsn_pin"]=pin(c["dsn_file"])
    with c["connect"]["new"]() as db:
        user,=db.execute("SELECT user_id FROM public.users WHERE tenant_id=%s and external_subject=%s and status='active'",
                         (c["tenant"],c["legacy_subject"])).fetchone()
    env=dict(os.environ,INV_PROVISION_DSN=c["installer"]())
    for item in ("can_approve","can_contain","can_resume"):
        args=[c["python"],"-B","tools/provision_operator_grants.py","--tenant",c["tenant"],"--user-id",user,"--person-id",c["temporary_requester"],"--grant",item]
        def action(*opts):return json.loads(cmd(*args,*opts,cwd=repo,env=env))
        plan=action("--check")
        require(plan["confirm"] and set(plan["after"])-set(plan["before"])=={item},"grant preview")
        applied=action("--apply","--reason","Isolated rehearsal","--confirm",plan["confirm"])
        require(applied["applied"] is True and action("--check")["confirm"] is None,"grant check")
    c["middle"]["user_id"]=user
    require(check_live(c)==c["move_live"],"transition DB changed")

def activate(c):
    import json
    from cold_login import put
    from db_stages import start,absent,stamp,pin
    from continuous_job import check_live
    from cryptography import x509
    from cryptography.hazmat.primitives.serialization import Encoding
    c["phase"]("S4-WAL-before-restart")
    c["wal_since"]=c["wal_compare"]()
    c["wal_run"]("92","ENABLE_DONE RESTART=yes",confirm_target("saintvision-postgres"),CONTAINER="saintvision-postgres",RESTART="yes")
    require(check_live(c)==c["move_live"],"WAL restart identity")
    c["wal_run"]("93","ARCHIVING_OK ")
    jwks=c["private"]/"jwks.json"
    paste(c,"pc3","198b",dict(STEP="fetch",HOURS=166,OUT=jwks),"LOGIN_KEYS_READY ",t1=True)
    issuer,root=x509.load_pem_x509_certificates((c["public"]/"chain.pem").read_bytes())
    cp,parent=x509.load_pem_x509_certificates(c["cp_cert"].read_bytes())
    root.verify_directly_issued_by(root)
    issuer.verify_directly_issued_by(root)
    cp.verify_directly_issued_by(issuer)
    require(issuer==parent,"temporary chain")
    ca=c["private"]/"root.pem"
    put(ca,root.public_bytes(Encoding.PEM))
    c["config_inputs"]=dict(IMAGE=c["control_image"],POLICY="trial-1",
        PROFILE=json.loads((c["repo"]/"deploy/release/training-profile.example.json").read_bytes())["version"],STORE="start",
        STORE_KEY="/etc/saintvision/upload/object-store.json",CA=ca,KEY="/etc/saintvision/founding-server/control-key.pem",
        PRODUCT=c["private"]/"product-key/product.pem",JWKS=jwks)
    c["receipt193"]=receipt
    c["phase"]("S4-API-only")
    require(start(c) is c["approved"] and pin(c["receipt"])==c["receipt_pin"],"S4 start")
    absent("worker","observer")
    require(c["api_start"]==stamp("control-plane"),"unexpected API restart")
    c["workspace_gate"].check(c["workspace_gate"].version)
    paste(c,"pc3","157",dict(TENANT=c["tenant"]),"APPROVALS_OPEN 0",t1=True)

def base_backup(c):
    import json
    from db_stages import pin,stamp,absent
    from continuous_job import check_live,verify_files
    home=c["wal_home"]
    far=c["wal_far"].parent/"base"
    seen=Path("/mnt/continuous-offsite/base-view")
    path=home/"private/domains.json"
    remote(c,"pc4-user","mkdir "+str(far))
    document=dict(schemaVersion="inv-off-site-failure-domains:2",domains=[
        dict(id="trial-source",mounts=[dict(locationPrefix="control-server/base/",readRoot=str(home/"base"))]),
        dict(id="trial-recovery",mounts=[dict(locationPrefix="restore-host/base/",readRoot=str(seen))])])
    remote(c,"pc3-runner","mkdir "+str(seen)+"\nset -C\ncat >"+str(path),json.dumps(document))
    c["surrogates"].append("PC4 recovery role has a separate engine and SSH filesystem on the same runner. No independent physical failure domain.")
    args=dict(TENANT=c["tenant"],ACTOR=c["middle"]["user_id"],KEEP=home/"base",NAME="base-rehearsal.tar.age")
    dsn=[("DSN(화면에 나오지 않음): ",c["installer"]())]
    out=c["wal_run"]("82a","BASE_BACKUP_OK recorded ",dsn,**args,WORK=home/"work",CONTAINER="saintvision-postgres",RECIPIENT=c["recipient"])
    result,=[json.loads(x) for x in out.splitlines() if x.startswith("{") and '"plaintextSha256"' in x]
    require(result["status"]=="recorded" and result["sha256"]==pin(args["KEEP"]/args["NAME"]),"base backup bytes")
    c["wal_run"]("82b","OFFSITE_OK 원본 "+result["backupId"]+" 장비 밖 사본 ",dsn,**args,BACKUP=result["backupId"],SHA256=result["sha256"],
                 MAP=path,FAR_HOST=c["wal_host"],FAR=far,SEEN=seen)
    paste(c,"pc4-user","82c",dict(NAME=args["NAME"],SHA256=result["sha256"],PLAIN_SHA256=result["plaintextSha256"],FAR=far,
          KEY=c["recovery_key"],OPEN=far.parent/"review-base",IMAGE=c["pg_ids"]["pc4"],AFTER="delete"),"OPEN_OK "+args["NAME"]+" delete")
    require(c["wal_compare"](True) is True,"S4 capacity")
    require(check_live(c)==c["approved"][0] and stamp("control-plane")==c["api_start"],"first start continuity")
    absent("worker","observer")
    verify_files(*c["approved"][1:])
    c["workspace_gate"].check(c["workspace_gate"].version)
    c["phase"]("S4-complete")
