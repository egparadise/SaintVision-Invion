"""Hosted continuity after front_s0. No replacement database, idp or browser identity."""
import os,re,shlex
from pathlib import Path
from continuity import require
from preparation import BASE,render

def paste(c,pc,tag,values,marker,*,t1=False,steps=()):
    b=c["db_blocks"]
    c["phase"]("NB-"+tag+"-"+pc)
    src=b[tag] if tag in b else c["parts"][tag,1]
    if pc=="pc5" and tag in ("281","282"):
        require(src.count("TOOL=/root/place_public.py")==1,"PC5 proxy path")
        src=src.replace("TOOL=/root/place_public.py","TOOL=/root/SaintVisionIssuance/place_public.py")
        c["surrogates"].append("Linux PC5 runs "+tag+" Bash with the 314 Windows tool location")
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
    require("cold_records" not in c and c["targets"]=={} and set(c["connect"])=={"old"} and c["legacy_db"]==c["old_args"]["DB"],"run once")
    import bridge
    import follow_inputs
    follow_inputs.recovery(c)
    bridge.capacity(c)
    old_runs.intact(c)
    first=cold_login.cold(c,"S1")
    stop_node(c,"pc4")
    restore_tools(c)
    c["phase"]("S1-complete")
    if c["login_upgrade"]:first=cold_login.upgrade(c,first)
    else:c["surrogates"].append("Direct login fixture, no NB-251 upgrade or isolated restore")
    login(c,first)
    c["phase"]("S2-complete")
    import kit_hosted
    kit_hosted.desktop(c,"check")
    old_runs.intact(c)
    require(c["verify_field_tools"]("pc3"),"S3 tools")
    paste(c,"pc3","290",{},"PLAN_TREE_OK",t1=True)
    for pc in ("pc1","pc2","pc3"):stop_node(c,pc)
    c["phase"]("S3-access-install")
    require(c["relay_install"](c) is True,"PC2 PC3 PC1 access")
    c["relay_installed"]=True
    c["phase"]("S3-PC2-inventory")
    require(inventory(c) is True,"PC2 inventory")
    c["phase"]("S3-pre-complete")
    follow_inputs.before_stop(c)
    require(move(c) is c,"S1 DB context")
    paste(c,"pc3","157",dict(TENANT=c["tenant"]),"APPROVALS_OPEN 0",t1=True)
    c["phase"]("S1-db-complete")
    snapshot(c)
    import bridge
    bridge.setup(c)
    c["phase"]("S3-access-finish")
    require(c["relay_finish"](c) is True,"PC4 access and connection tables")
    c["relay_tables_ready"]=True
    remote(c,"pc5","mkdir -p /root/SaintVisionIssuance/handover")
    storage_request(c)
    role_keys(c)
    for pc in ("pc1","pc2","pc3","pc5"):observe_node(c,pc)
    install_stop_key(c,"pc4")
    observe_node(c,"pc4")
    gather_public(c)
    founding_evidence(c)
    c["phase"]("S3-evidence-complete")
    follow_inputs.clock(c)
    issuance(c)
    c["phase"]("S3-complete")
    s4_stats(c)
    freeze74(c)
    prepare_candidate(c)
    c["phase"]("S4-0091")
    import db_stages
    if "wal_sample" in c:c["wal_sample"]("before-0091")
    with installation_session(c):_,approved=db_stages.upgrade(c)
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
    kit=Path("/root/sv-tools/db-move")
    pc4_call("mkdir -p /root/continuous/move\nmkdir "+str(root)+" "+str(root/"bundle"))
    for name in ("move.sh","move68.py","replace_guard.py"):
        require(pc4_call("sha256sum < "+str(kit/name)).split()==[c["manifest"]["move"][name],"-"],"313 PC4 kit bytes")
    require(pin(c["ref"])==REF,"transfer reference")
    require(pc4_call("set -C\ncat > "+str(root/"approved-ref.json")+"\nsha256sum < "+str(root/"approved-ref.json"),c["ref"].read_text()).split()==[REF,"-"],"PC4 reference")
    import follow_inputs
    c["restore_package"]=next(iter(packages)).split("=",1)[1]
    follow_inputs.restore(c,"up")
    restored=Path("/root/sv-move-check-1")
    local=c["prepared"]["pc4"]
    target=dict(kit=kit,repo=local["repo"],py=local["python"],sha=BASE,service=restored/"service",bundle=root/"bundle",
        ref=root/"approved-ref.json",refpin=REF,space_record=root/"space.json",space_pin=c["space_pin"])
    target["pass"]=restored/"pass"
    c["targets"]["pc4"]=target
    def observe():
        require(docker("inspect","-f","{{.Id}}","pc4")==pc4,"PC4 changed")
        value=pc4_call("""cd /opt/saintvision/repo
export PGSERVICEFILE=/root/sv-move-check-1/service PGPASSFILE=/root/sv-move-check-1/pass PGSERVICE=move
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

HAND=Path("/etc/saintvision/handover")
def carry_public(c,name,source,targets):
    from s5_s8 import Middle
    require(c.get("relay_tables_ready") is True and c["middle"]["round"] and targets,"four hosts")
    c["phase"]("S3-carry-"+name)
    def sha(pc,x):
        value=remote(c,pc,"sha256sum <"+shlex.quote(str(x))).split()
        require(len(value)==2 and value[1]=="-" and re.fullmatch("[a-f0-9]{64}",value[0]),"file digest")
        return value[0]
    for file,(path,digest) in source.items():
        out=HAND/name/file
        require(path.is_absolute() and path.name==file and sha(targets[0],path)==digest,"maker file")
        if out!=path and name not in ("gateway","product-key"):
            require(targets[0]=="pc5","only Linux PC5 sender surrogate")
            remote(c,targets[0],"set -C\nmkdir -p "+shlex.quote(str(out.parent))+"\ncat "+shlex.quote(str(path))+" >"+shlex.quote(str(out)))
        require(sha(targets[0],out)==digest,"outgoing")
    Middle(dict(c,middle_blocks=c.get("middle_blocks",{}))).carry()
    for file,(_,digest) in source.items():
        for pc in targets[1:]:
            require(sha(pc,HAND/name/file)==digest,"delivered file")

def public_send(c,pc,tag,**values):
    import hashlib
    body=c["parts"][tag,1]
    require(hashlib.sha256(body.encode()).hexdigest()==PUBLIC_SEND_PINS[int(tag)-360],"sender pin")
    prepared=c["prepared"][pc]["python"]
    require(Path(prepared).is_absolute(),"sender Python")
    prefix=c["db_blocks"]["T0"]+"\nexport PYTHON_BIN="+shlex.quote(str(prepared))+"\n"
    c["phase"]("NB-"+tag+"-"+pc)
    rc,out=c["prompt"](pc,prefix+render(body,**values),())
    lines=out.splitlines()
    require(rc==0 and lines[-2:]==["PUBLIC_READY "+tag,"종료 코드 0"] and lines.count("PUBLIC_READY "+tag)==1 and lines.count("종료 코드 0")==1,"sender result")

PUBLIC_SEND_PINS=['6393d5b4902ca77f9758f5f9219cae47ad12a2d99c023357cdd52bfd962b6f51', '48b72fd712c259c302c12f958980440418a9932e040563ff0467aec88463eadc', 'a7f1fcf2b648c8d6099e7b0c1c2db9cacc0e6bc059d6ecafd376a40ab400bc55', 'df8a121b4e76ab2b2b84e8a922db9bba2654f5ce71a097efad2841cbf72dd8e7']

def storage_request(c):
    import secrets
    from db_stages import pin
    dest=Path("/etc/saintvision/gateway-request")
    dest.parent.mkdir(mode=0o755,exist_ok=True)
    val=dict.fromkeys(("ENV_FILE","IMAGE","CERT","CA","CERT_SHA256","CA_SHA256"),"none")
    text=paste(c,"pc3","188c",dict(val,NEW=dest,STEP="request"),"GATEWAY_REQUEST_READY ",t1=True)
    digest,=re.findall(r"(?m)^GATEWAY_REQUEST_READY "+re.escape(str(dest))+"/request.csr REQUEST_SHA256=([a-f0-9]{64})$",text)
    csr=HAND/"gateway/request.csr"
    public_send(c,"pc3","360",NEW=dest,REQUEST_SHA256=digest)
    carry_public(c,"gateway",{"request.csr":(dest/"request.csr",digest)},("pc3","pc2"))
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
        public_send(c,"pc2","361",OUT=folder,CERT_SHA256=leaf,CA_SHA256=ca)
        carry_public(c,"gateway",{"fullchain.pem":(Path(folder)/"fullchain.pem",leaf),"ca.pem":(Path(folder)/"ca.pem",ca)},("pc2","pc3"))
        c["gateway_request"]=dict(NEW=dest,CERT=HAND/"gateway/fullchain.pem",CA=HAND/"gateway/ca.pem",CERT_SHA256=leaf,CA_SHA256=ca)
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
    copy=HAND/"stop-key/operator.pub"
    pem,spki=c["operator_pins"]
    require(remote(c,pc,"sha256sum <"+str(copy)).split()==[pem,"-"],"operator source")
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
    require(not os.path.lexists(c["public"]),"previous gathered data")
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
        import hashlib
        fingerprint=hashlib.sha256((pem+"\n").encode()).hexdigest()
        if role in ("operator","owner"):
            operators[role]=(path/"operator.pub",fingerprint,digest)
        if role=="bootstrap":
            old="/etc/saintvision/sv-approval/issuance/"
            require(remote(c,pc,"cmp /run/first.pub "+str(path/"bootstrap.pub")+" && sha256sum </run/first.pub").split()==[fingerprint,"-"]
                    and remote(c,"pc1","cat "+old+"bootstrap.spki-sha256")==digest
                    and remote(c,"pc1","sha256sum <"+old+"bootstrap.pub").split()==[fingerprint,"-"],"prepared relay bootstrap differs")
            c["bootstrap_pin"]=digest
        c.setdefault("made_pins",{})[role]=digest
        return digest
    operators={}
    for name in ("operator","owner"):generate("pc5",name)
    require(operators["operator"][2]!=operators["owner"][2],"operator key separation")
    c["phase"]("NB-362-Linux-PC5-surrogate")
    for role,group,receivers in (("operator","stop-key",("pc1","pc2","pc3","pc4")),("owner","mode-key",("pc3",))):
        src,fingerprint,digest=operators[role]
        require(remote(c,"pc5","openssl pkey -pubin -in "+shlex.quote(str(src))+" -outform DER | sha256sum").split()==[digest,"-"],"operator SPKI")
        carry_public(c,group,{"operator.pub":(src,fingerprint)},("pc5",*receivers))
    c["operator_pins"]=operators["operator"][1:]
    for target in ("pc2","pc3","pc1"):install_stop_key(c,target)
    digest=operators["owner"][2]
    paste(c,"pc3","147a",dict(ROLE="owner",SRC=HAND/"mode-key/operator.pub",PIN=digest),"PUBLIC_KEY_INSTALLED owner "+digest)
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
    cp_review=paste(c,"pc3","195",dict(STEP="server",CP_ID=image,CP_SHA=digest,CP_IP=cp),"FOUNDING_INPUT_OK server",t1=True)
    c["cp_review"],=re.findall(r"(?m)^Review CP ([a-f0-9]{64})$",cp_review)
    c["control_image"]=image
    out=c["private"]/"product-key"
    fp=one(paste(c,"pc3","145",dict(OUT=out),"PRODUCT_KEY_READY ",t1=True),"PRODUCT_KEY_READY")
    paste(c,"pc3","147a",dict(ROLE="product",SRC=out/"product.pub",PIN=fp),"PUBLIC_KEY_INSTALLED product "+fp)
    pc2_product=HAND/"product-key/product.pub"
    public_send(c,"pc3","363",OUT=out,PIN=fp)
    carry_public(c,"product-key",{"product.pub":(out/"product.pub",pin(out/"product.pub"))},("pc3","pc2","pc5"))
    paste(c,"pc2","147a",dict(ROLE="product",SRC=pc2_product,PIN=fp),"PUBLIC_KEY_INSTALLED product "+fp)
    ready=paste(c,"pc2","262",{},"SPENT_READY ")
    require([x for x in ready.splitlines() if x.startswith("SPENT_READY")]==["SPENT_READY 0"],"PC2 prior issuance records")
    remote(c,"pc5","set -C\ncd "+str(trust/"issuance")+"\ncat "+str(pc2_product)+" >product.pub\nopenssl pkey -pubin -in product.pub -outform DER | sha256sum | cut -d' ' -f1 >product.spki-sha256\ntest $(cat product.spki-sha256) = "+fp)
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
        observed=paste(c,pc,"148a",dict(IMAGE=f["image"],OUT=out),"NODE_ARGV_READY")
        layout_pin,=re.findall(r"(?m)^([a-f0-9]{64})  "+re.escape(str(argv))+"$",observed)
        require(node_sha+"  "+str(exe) in observed.splitlines(),"148 executable")
    else:
        require(pin(exe)==node_sha,"PC3 binary")
        remote(c,pc,"mkdir "+str(out))
        for f in (exe,argv):docker("cp",f,"pc5:"+str(f))
        remote(c,pc,"chown root:root "+str(exe)+" "+str(argv)+"\nchmod 700 "+str(exe)+"\nchmod 600 "+str(argv))
    require(remote(c,pc,"sha256sum <"+str(exe)).split()==[node_sha,"-"],"node executable")
    address={"pc1":"192.0.2.1","pc3":docker("network","inspect","-f","{{(index .IPAM.Config 0).Gateway}}","bridge")}
    ip=address[pc] if pc in address else docker("inspect","-f",'{{(index .NetworkSettings.Networks "trial-private").IPAddress}}',pc)
    home=Path("/etc/saintvision/founding-node")
    if pc=="pc5":
        result=pc5_observation(c,ip,pin(argv))
    else:
        hold=dict(ACCESS="/root/key-code")
        if pc=="pc2":paste(c,pc,"167",dict(hold,STEP="hold"),"KEY_USE_CLEAR")
        try:
            if pc=="pc2":paste(c,pc,"227",c["pc2_review"],"PC2_FILES_MATCH ")
            values=dict(SLOT=slot,IP=ip,PORT=34501,SRC=out,ARGV_SHA=layout_pin,
                        ROOT_PIN=c["made_pins"]["root"] if pc=="pc2" else "none",
                        ISSUER_PIN=c["made_pins"]["issuer"] if pc=="pc2" else "none",
                        CP_PIN=c["cp_review"] if pc=="pc3" else "none")
            result=founding_call(c,pc,"390a",values,"NODE_PUBLIC_READY "+slot)
        finally:
            if pc=="pc2":paste(c,pc,"167",dict(hold,STEP="release"),"RELEASED")
    digest,=re.findall(r"(?m)^Review "+slot+" ([0-9a-f]{64})$",result)
    c["node_reviews"][slot]=digest
    c.setdefault("node_addresses",{})[slot]=ip
    c.update(node_sha=node_sha,node_exe=exe)

def founding_call(c,pc,k,fields,marker,steps=()):
    f=c["prepared"][pc]
    prefix=c["db_blocks"]["T0"]+"\n"+render(c["db_blocks"]["T1"],REPO=f["repo"],APPROVED_SHA=BASE,PRIVATE=c["private"] if pc=="pc3" else "/root")+"\n"
    c["phase"]("NB-"+k+"-"+pc)
    rc,text=c["prompt"](pc,prefix+render(c["parts"][k,1],**fields),confirm_target(pc.upper())+list(steps))
    text=text.replace("\r","")
    # The harness disables terminal echo. Only split our challenge, never arbitrary output.
    text=re.sub(r"(대상 이름과 번호를 한 칸 띄어 적으세요\. 번호 [1-9][0-9]{3}: )(?=\S)",r"\1\n",text)
    require(rc==0 and text.splitlines().count("종료 코드 0")==1 and text.splitlines().count(marker)==1,"founding result "+k)
    return text

def pc5_observation(c,ip,layout):
    # Linux PC5 shares its issuance volume at both Linux and user paths.
    c["phase"]("NB-390b-Linux-PC5")
    c["surrogates"].append("390b PowerShell on Linux PC5: POSIX account, ACL and paths, 148b inputs from identical image")
    body=c["parts"]["390b",1]
    a=body.index("$Check=@")
    b=body.index("& $Py -IB",a)
    proof=body[a:b].replace("from node_bootstrap_windows import secure,TRUST","from node_transition_approval import secure\nTRUST=Path('/root/SaintVisionIssuance')").replace("str(root/'product/tools'),str(root/'product/deploy/lan')","'/root/issuance/product/tools','/root/issuance/product/deploy/lan'")
    proof=proof.replace("src=root/sys.argv[2]","src=Path('/root/node-observed')")
    prefix="""$ErrorActionPreference='Stop'
$Root='/root/SaintVisionIssuance'
$Py='/root/issuance/venv/bin/python'
$Tool='/root/issuance/product/tools/founding_prepare.py'
$Out=Join-Path $Root founding-node
$Source='/root/node-observed'
$LocalKeys=Join-Path $Root issuance
$Name='node-observed'
$Port='34501'
"""
    for name,v in dict(Address=ip,ArgvPin=layout,Bootstrap=c["made_pins"]["bootstrap"],Transfer=c["made_pins"]["transfer"]).items():
        require(re.fullmatch("[a-f0-9.]+",v),"PC5 input")
        prefix+="$"+name+"='"+v+"'\n"
    prefix+=body[body.index("if ((Get-FileHash"):a]
    command=prefix+proof+body[b:body.rindex("}")]
    remote(c,"pc5","set -C\nfor role in bootstrap transfer; do for ext in pub spki-sha256; do cat /root/founding-keys/$role.$ext >/root/SaintVisionIssuance/issuance/$role.$ext; done; done")
    out=remote(c,"pc5","pwsh -NonInteractive -NoProfile -Command "+shlex.quote(command))
    require(out.splitlines().count("NODE_PUBLIC_READY node5")==1,"PC5 node result")
    return out

def gather_public(c):
    from relay_prepare import round_command
    from s5_s8 import terminal_end
    require(c.get("relay_tables_ready") is True and len(c["node_reviews"])==5,"all five reviews before gather")
    c["phase"]("S3-gather")
    with c["spawn"]("pc5",round_command(c,"gather")) as child:
        terminal_end(child)
        rows=[x for x in child.before.splitlines() if x.startswith("GATHERED ")]
        require(rows==["GATHERED 26 파일, 제어 서버의 "+str(c["public"])],"gather output")
    require(len(list(c["public"].iterdir()))==26,"gather file count")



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
    hand=Path("/etc/saintvision/handover")
    ins=hand/"installation"
    grant=ins/"installation.json"
    home=trust/"issuance/bootstrap"/tenant
    exchange=trust/"issuance/exchange"
    private.mkdir(mode=0o700)
    install_db(c,"state")
    import follow_inputs
    follow_inputs.bind(c)
    paste(c,"pc3","180",dict(STEP="read",STATE=c["state"],TENANT=tenant,EPOCH=c["epoch"],OWNER="none",BEFORE="none",
          SERVICE="none",SERVICE_FILE="none",PASS_FILE="none"),"ADMIN_DSN 계정=postgres DB=saintvision sha256="+c["admin_pin"],t1=True)
    require(check_live(c,"0074_device_withdrawal")==c["move_live"],"S3 DB changed")
    common=dict(DSN_SHA=c["admin_pin"],SEARCH_SHA=c["s0_result"]["originals"]["search"][1])
    def run(pc,args,steps=()):
        rc,out=c["prompt"](pc,"set -eu\numask 077\n"+role_cmd(c,pc,*args),steps)
        require(rc==0,pc+" issuance command")
        return out
    def deliver(pc,src,dst=None):
        send_text(c,pc,src.read_bytes(),dst or src,pin(src))
    def place(pc,tag,marker,**fields):
        f=c["prepared"][pc]
        for _ in range(2):
            text=paste(c,pc,tag,dict(REPO=f["repo"],PY=f["python"],**fields),marker)
            require(len([x for x in text.splitlines() if x.startswith(marker)])==1,"placement result")
    def digest(pc,src):
        return remote(c,pc,"sha256sum <"+str(src)).split()[0]
    def sign(kind,src,target,*extra):
        names=["installation.json","installation.sha256"] if kind=="installation" else ["plan.json","legacy.json","use01b.json"]
        carry_public(c,src.parent.name,{n:(src.parent/n,pin(src.parent/n)) for n in names},("pc3","pc2","pc5"))
        if kind=="installation":require(digest("pc5",ins/"inventory.json")==pin(ins/"inventory.json"),"PC5 inventory")
        run("pc5",[signing/"sign_issuance.py",kind,"--plan",src,"--reviewed-sha256",pin(src),"--key",keys["bootstrap"],"--output",target,*extra],
            [("Key passphrase: ",c["answer"]("bootstrap"))])
        carry_public(c,src.parent.name,{target.name:(target,digest("pc5",target))},("pc5","pc2","pc3"))
    tool=Path(__file__).with_name("place_public.py")
    for pc in ("pc2","pc3","pc5"):
        if pc=="pc5":require(digest(pc,Path("/root/SaintVisionIssuance/place_public.py"))==pin(tool),"314 public tool")
        else:require(digest(pc,Path("/root/place_public.py"))==pin(tool),"313 placement")
        remote(c,pc,"mkdir -p "+str(hand))
    for pc in ("pc2","pc5"):
        remote(c,pc,"mkdir -p "+str(private))
    paste(c,"pc2","271a",dict(TENANT="-"),"ISSUANCE_FOLDERS_READY node2 3")
    remote(c,"pc5","mkdir "+str(exchange)+" "+str(exchange.parent/"sealed")+" "+str(exchange.parent/"rescue"))

    for pc in ("pc2","pc3"):
        place(pc,"280","PUBLIC_ISSUANCE_READY bootstrap ",ROLE="bootstrap",PUB_SHA=digest("pc5","/root/founding-keys/bootstrap.pub"),
              SPKI_SHA=digest("pc5","/root/founding-keys/bootstrap.spki-sha256"))
    src=Path("/etc/saintvision/founding-node/public")
    carry_public(c,"transfer-key",{n:(src/n,pin(public/n)) for n in ("transfer.pub","transfer.spki-sha256")},("pc5","pc2"))
    for pc in ("pc2","pc3"):
        place(pc,"280","PUBLIC_ISSUANCE_READY transfer ",ROLE="transfer"+pc[-1],PUB_SHA=pin(public/"transfer.pub"),SPKI_SHA=pin(public/"transfer.spki-sha256"))
    c["phase"]("S3-confirm-nodes")
    result=founding_call(c,"pc3","391",common,"INSTALLATION_WRITTEN",[("Confirm "+s+" SHA256: ",v) for s,v in sorted(c["node_reviews"].items())])
    confirmed=c["evidence"]/"confirmed.json"
    for p in (confirmed,ins/"inventory.json",grant,ins/"installation.sha256"):
        require(pin(p)+"  "+str(p) in result.splitlines(),"installation print")
    confirmed_sha=pin(confirmed)
    require((ins/"installation.sha256").read_text()==pin(grant),"installation bytes")
    sign("installation",grant,ins/"installation.sig")
    for pc in ("pc2","pc3","pc5"):
        place(pc,"281","INSTALLATION_READY ",TENANT=tenant,JSON_SHA=pin(grant),REVIEW_SHA=pin(ins/"installation.sha256"),SIG_SHA=pin(ins/"installation.sig"))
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
        output=hand/("history-temporary" if label=="prior" else "history-issued")
        fields=dict(TENANT=tenant,INSTALL_SHA=c["installation_pin"])
        if label=="prior":fields["ROOT_PEM"]=root
        expected="HISTORY_WRITTEN "+("temporary 2" if label=="prior" else "issued 3")
        result=founding_call(c,"pc2","392" if label=="prior" else "394",fields,expected)
        for p in ([root,chain] if label=="prior" else [])+[output/"history.json"]:
            require(digest("pc2",p)+"  "+str(p) in result.splitlines(),"history print")
        h=output/"history.json"
        carry_public(c,output.name,{h.name:(h,digest("pc2",h))},("pc2","pc3"))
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
        chain=ins/"chain.pem"
        issue("root",[*ca,"--root",root,"--issuer-csr",csr,"--output",chain])
        carry_public(c,"installation",{chain.name:(chain,digest("pc2",chain))},("pc2","pc3"))
        first=history("prior")
        place("pc3","283","PUBLIC_SET_READY temporary ",STAGE="temporary",TENANT=tenant,CHAIN_SHA=pin(chain),HISTORY_SHA=pin(first),ROOT_SHA=digest("pc2",root))

        c["phase"]("S3-temporary")
        temp=hand/"plan-temporary"
        c["temporary_requester"]=follow_inputs.show(c)
        result=founding_call(c,"pc3","393",dict(common,REQUESTER=c["temporary_requester"],CONFIRMED_SHA=confirmed_sha,
                                CHAIN_SHA=pin(chain),HISTORY_SHA=pin(first)),"TEMP_PLAN_WRITTEN")
        for p in (temp/"plan.json",temp/"legacy.json",temp/"use01b.json"):
            require(pin(p)+"  "+str(p) in result.splitlines(),"plan print")
        plan=temp/"plan.json"
        op=json.loads(plan.read_bytes())["operation"]
        require(str(__import__("uuid").UUID(op))==op,"temporary operation")
        ph=trust/"founding"/op
        sign("control",plan,temp/"plan-signatures.json","--installation",home/"installation.json")
        for pc in ("pc2","pc3","pc5"):
            place(pc,"282","PLAN_READY temporary ",STAGE="temporary",TENANT=tenant,OPERATION=op,PLAN_SHA=pin(plan),
                  LEGACY_SHA=pin(temp/"legacy.json"),USE_SHA=pin(temp/"use01b.json"),SIG_SHA=pin(temp/"plan-signatures.json"))
        place("pc3","284","CSR_READY temporary 1",CP_SHA=digest("pc3",src/"CP.csr"))
        req=hand/"csr-temporary/CP.csr"
        carry_public(c,"csr-temporary",{req.name:(req,pin(req))},("pc3","pc2"))
        paste(c,"pc2","287",dict(CP_SHA=digest("pc3",src/"CP.csr")),"CSR_RECEIVED temporary 1")
        cp=temp/"CP.pem"
        issue("issuer",[signing/"prepare_leaf.py","CP","--operation",op,"--initial-01b","--csr",req,"--chain",chain,
                        "--issuer-key",keys["issuer"],"--output",cp])
        carry_public(c,"plan-temporary",{cp.name:(cp,digest("pc2",cp))},("pc2","pc3"))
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
        match=re.fullmatch(r"((?:DB|WAL 보관|기준 백업)(?: \+ (?:WAL 보관|기준 백업))* 디스크|복원 PC의 보관 폴더) 실제 여유 ([0-9]{1,9})\.([0-9]{2})GiB 필요 ([0-9]{1,9})\.([0-9]{2})GiB(?: 이상)?",line)
        if match:
            name="-".join({"DB":"db","WAL 보관":"wal","기준 백업":"base","복원 PC의 보관 폴더":"far"}[x] for x in match[1].removesuffix(" 디스크").split(" + "))
            phase("NB-214-"+name+"-free"+match[2]+"p"+match[3]+"-need"+match[4]+"p"+match[5])

def archive_account(c):
    from ipaddress import IPv4Address
    account=c["archive_account"]
    addr,top,keeper,reader=account
    require(type(account) is tuple and str(IPv4Address(addr))==addr and top==Path("/mnt/trial-wal-far/archive")
            and keeper=="runner" and reader==c["users"]["pc4"] and re.fullmatch("[a-z_][a-z0-9_-]*",reader)
            and reader not in ("root","sv-archive"),"archive account")
    if "wal_account" in c:require(account==c["wal_account"],"archive account changed")
    return account

def archive_render(c,n,**values):
    script=c["parts"][n,1]
    if n in ("90b","82b"):
        addr,top,_,_=archive_account(c)
        host="sv-archive@"+addr
        require(values.pop("FAR_HOST")==host and script.count("FAR_HOST='sv-archive@<PC4의 주소>'")==1,"archive host")
        script=script.replace("FAR_HOST='sv-archive@<PC4의 주소>'","FAR_HOST='"+host+"'")
        if n=="82b":
            slot="FAR='<NB-259b의 TOP>/base'"
            require(values.pop("FAR")==top/"base" and script.count(slot)==1,"archive base folder")
            script=script.replace(slot,"FAR='"+str(top/"base")+"'")
        else:require(values["FAR_WAL"]==top/"wal","archive WAL folder")
    return render(script,**values)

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
    addr,top,keeper,reader=archive_account(c)
    c["wal_account"]=c["archive_account"]
    far=top/"wal"
    require(os.path.ismount("/srv/trial-wal-local"),"local trial mount")
    cmd("chown","runner","/srv/trial-wal-local")
    remote(c,"pc4","mountpoint -q /mnt/trial-wal-far")
    require(docker("inspect","-f",'{{(index .NetworkSettings.Networks "trial-private").IPAddress}}',"pc4")==addr,"archive endpoint")
    c["surrogates"].append("WAL and base storage use two sparse ext4 filesystems on a shared 3 GiB tmpfs. No physical capacity evidence.")
    host="sv-archive@"+addr
    baseline=identity()
    import follow_inputs
    key=Path("/etc/saintvision/pc4-recovery/identity")
    recipient=c["recovery_public"]
    follow_inputs.wal(c,home,recipient,host,top)
    c.update(wal_home=home,wal_far=far,wal_host=host,recipient=recipient,recovery_key=key)
    prefix=c["db_blocks"]["T0"]+"\n"+render(c["db_blocks"]["T1"],REPO=c["repo"],APPROVED_SHA=BASE,PRIVATE=home/"work")+"\n"
    def call(script,data="",steps=()):
        require(data=="","WAL input")
        trial214="/var/lib/continuous-trial/wal_import_trace.py" in script
        if trial214:
            import shutil
            if "wal_sample" in c:c["wal_sample"]("capacity")
            c["phase"]("NB-214-trial")
            for label,path in (("local",home/"wal"),("far",far/"wal")):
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
        rc,out=call(archive_render(c,n,**values),steps=steps)
        require(rc==0 and marker in out and "종료 코드 0" in out.splitlines(),"WAL "+n)
        return out
    c["wal_run"]=run
    def prepare():
        ready=paste(c,"pc4-user","90a",dict(TOP=top),"FAR_WAL_OK ")
        require([x for x in ready.splitlines() if x.startswith("FAR_WAL_OK")]==["FAR_WAL_OK sv-archive "+str(far)],"archive WAL ready")
        path=home/"pitr.json"
        run("90b","OFFSITE_READY",CONFIG=path,FAR_HOST=host,FAR_WAL=far,SEEN=Path("/mnt/sv-wal"))
        out=run("91","CHECK_OK",EVERY=7)
        rows=[json.loads(line) for line in out.splitlines() if line.startswith("{") and '"enough"' in line]
        require(len(rows)==1 and rows[0]["enough"] is None and "walPerDay" in rows[0]["unmeasured"],"unmeasured day")
        return True
    mod=variants["tools/pitr_archive.py"]["trial"]
    inputs=c["wal_inputs"]
    c["wal_since"]=stats_round(orig,trial,call,identity,prepare,"saintvision-postgres",7,mod,inputs)
    def later(confirm=False,opening=False):
        require(inputs==c["wal_inputs"]==(c["old_daily"],c["moved"]),"changed capacity inputs")
        since=c["wal_since"] if confirm or opening else None
        def record(script,stdin):
            rc,out=call(script,stdin)
            if confirm and rc==0:c["capacity_confirm"]=out
            return rc,out
        return provisional(trial["214"],record,baseline,identity,7,mod,inputs,since,opening)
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
    import bridge
    folder=bridge.outbox(c,backup,digest,"make")
    c["phase"]("S4-frozen-restore")
    with c["spawn"]("pc4-user",script) as child:
        child.expect(r"WORK (/\S+/saintvision-share/pc4-check\.\w{8})\r?\n")
        work=Path(child.match[1])
        child.expect(r"번호 ([0-9]{4}): ")
        reply="COPIED "+child.match[1]
        bridge.send(c,work,folder)
        child.sendline(reply)
        child.expect(r"([a-f0-9]{64})  pc4-restore.json\r?\nPC4_RESTORE_OK")
        result=child.match[1]
        child.expect_exact("PC3 화면에 나온 해시를 적으세요: ")
        returned=bridge.result(c,work,folder,result)
        require(pin(returned)==result and pin(manifest)==digest and json.loads(returned.read_bytes())["manifestSha256"]==digest,"wrong transfer")
        child.sendline(result)
        child.expect_exact("PC4_COPY_REMOVED")
        child.expect(pexpect.EOF)
        child.close()
        require(child.exitstatus==0,"PC4 cleanup")
    returned=bridge.outbox(c,backup,digest,"done")
    require(pin(returned)==result,"saved restore result")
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
    src=Path(__file__).parent/"site_inputs.py"
    require(pin(src)==c["manifest"]["fieldTools"]["input-prep/site_inputs.py"],"candidate preparation tool")
    require(pin(root/"site_inputs.py")==pin(src),"313 input tool")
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
    import shutil
    evidence=Path("/root/trial-images-evidence")
    evidence.mkdir(mode=0o700)
    for p in (Path(__file__).parent/"public-evidence").rglob("*.json"):
        path=evidence/p.relative_to(Path(__file__).parent/"public-evidence")
        path.parent.mkdir(mode=0o700,exist_ok=True)
        put(path,p.read_bytes())
    approval=json.dumps(json.loads(Path("approved.json").read_bytes())["cards"][0],sort_keys=True,separators=(",",":")).encode()
    from hashlib import sha256
    response=paste(c,"pc3","325",dict(OUT=c["env_file"].parent,DATA_SHA=c["data_services_pin"],IMAGE_PIN=sha256(approval).hexdigest(),FROM=evidence,IMAGES_SHA="23ed804541616fffb5e47811f4a0be4da9926e241f8942fcf57ea02eb88e2141"),"RELEASE_INPUTS_READY ",t1=True)
    require("CARD_SHA='"+pin(file)+"'" in response.splitlines() and json.loads(file.read_bytes())==card,"candidate maker values")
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
    text=paste(c,"pc3","295",{},"LISTEN_PIN ",t1=True)
    c["listen_pin"],=re.findall("(?m)^LISTEN_PIN ([0-9a-f]{64})$",text)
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

def archive_receipt(c,folder,cipher,store,identity):
    from db_stages import pin
    require(folder.is_absolute() and re.fullmatch(r"release\.[a-zA-Z0-9]{8}",folder.name)
            and store==Path("/srv/sv-receipts/S4-new-1") and pin(folder/"release.tar.age")==cipher,"receipt source")
    addr,top,keeper,_=archive_account(c)
    sent=paste(c,"pc3","259d",dict(D=folder,PIN=cipher,KEEPER=keeper,HOST=addr,TOP=top),"RELEASE_SENT ")
    source=top/"release"/("release-"+cipher[:16]+".tar.age")
    require([x for x in sent.splitlines() if x.startswith("RELEASE_SENT")]==["RELEASE_SENT "+str(source)],"receipt destination")
    import follow_inputs
    follow_inputs.receipt(c,store)
    pc4=c["db_blocks"]["T0"]+"\n"+render(c["parts"]["259d",2],FROM=source,STORE=store,IDENTITY=identity,PIN=cipher)
    c["phase"]("S4-36take")
    rc,answer=c["prompt"]("pc4",pc4,())
    require(rc==0 and answer.splitlines().count(cipher+"  "+str(store/"release.tar.age"))==1
            and [x for x in answer.splitlines() if x.startswith("종료 코드")]==["종료 코드 0"],"PC4 custody")
    return True

def receipt(c):
    from db_stages import pin
    from cold_login import put
    import json
    src=Path(__file__).parent
    root=Path("/root/sv-tools/receipt")
    for n,digest in [("NB-158.bash",c["old_runs_block"]),("NB-T0.bash",c["db_blocks"]["T0"])]:
        require((src/n).read_bytes()==digest.encode(),"receipt block drift")
        require(pin(root/n)==pin(src/n),"313 receipt body")
    tool=root/"release_receipt.py"
    require(pin(tool)==pin(src/tool.name),"313 receipt tool")
    require(pin(tool)==c["manifest"]["fieldTools"]["release_receipt.py"],"receipt code")
    args=dict(STAGE="S4-new",ENV_FILE=c["env_file"],NB193=tool,SERVICE=backup_fields(c)["SERVICE"],RECIPIENT=c["recipient"])
    text=paste(c,"pc3","193",dict(args,STEP="copy",D="none",SET="none",REMOTE="none"),"COPY_TO_CUSTODIAN ",t1=True)
    path,cipher,group=re.findall(r"(?m)^COPY_TO_CUSTODIAN (/\S+/release.tar.age) ([a-f0-9]{64}) SET ([a-f0-9]{64})$",text)[0]
    folder=Path(path).parent
    require(folder.parent==c["private"] and pin(path)==cipher and pin(folder/"set.json")==group,"S4 release archive")
    store=Path("/srv/sv-receipts/S4-new-1")
    require(archive_receipt(c,folder,cipher,store,c["recovery_key"]),"receipt custody")
    c["middle"].setdefault("dirs",{})["pc3"]=c["private"]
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
    require(c.get("install_step") in {"state":(None,),"open":("state","close"),"close":("opening","open")}[step],"installation order")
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
    require(c.get("install_step") in ("state","close"),"installation session order")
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
        args=dict(CARD_PIN=pin(c["candidate_card"]))
        for _ in range(2):
            paste(c,"pc3","297",args,"TRANSITION_RIGHTS_OK "+owner,t1=True,steps=[("창설 표 계정 입력: ",owner)])
            paste(c,"pc3","298",args,"TRANSITION_PROFILE_OK matches_reviewed_policy "+owner,t1=True)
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
    import follow_inputs
    require(follow_inputs.show(c)==c["temporary_requester"],"operator binding changed")
    from installation_access import session
    with session(c):
        for attempt in range(2):
            steps=[(x+" 부여에 동의하면 사용자 번호 입력: ",user) for x in ("can_approve","can_contain","can_resume")] if attempt==0 else []
            out=paste(c,"pc3","299",args,"OPERATOR_GRANTS_OK "+user,t1=True,steps=steps)
            require(out.count("GRANT_OK ")==3 and not re.search(r"\b[0-9a-f]{24}\b",out),"verified grants")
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
    ca=c["public"].parent/"founding-public-temporary/root.pem"
    require(ca.read_bytes()==root.public_bytes(Encoding.PEM),"root placement")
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
    seen=Path("/mnt/sv-base")
    path=home/"failure-domains.json"
    require(far==archive_account(c)[1]/"base","PC4 base archive")
    c["surrogates"].append("PC4 recovery role has a separate engine and SSH filesystem on the same runner. No independent physical failure domain.")
    args=dict(TENANT=c["tenant"],ACTOR=c["middle"]["user_id"],KEEP=home/"base",NAME="base-rehearsal.tar.age")
    import bridge
    try:
        bridge.record(c,"record")
        out=c["wal_run"]("82a","BASE_BACKUP_OK recorded ",**args,WORK=home/"work",CONTAINER="saintvision-postgres",RECIPIENT=c["recipient"])
        result,=[json.loads(x) for x in out.splitlines() if x.startswith("{") and '"plaintextSha256"' in x]
        require(result["status"]=="recorded" and result["sha256"]==pin(args["KEEP"]/args["NAME"]),"base backup bytes")
        c["wal_run"]("82b","OFFSITE_OK 원본 "+result["backupId"]+" 장비 밖 사본 ",**args,BACKUP=result["backupId"],SHA256=result["sha256"],
                     MAP=path,FAR_HOST=c["wal_host"],FAR=far,SEEN=seen)
    finally:
        bridge.record(c,"record-close")
    paste(c,"pc4","82c",dict(NAME=args["NAME"],SHA256=result["sha256"],PLAIN_SHA256=result["plaintextSha256"],FAR=far,
          KEY=c["recovery_key"],OPEN=c["recovery_key"].parent/"review-base",IMAGE=c["pg_ids"]["pc4"],AFTER="delete"),"OPEN_OK "+args["NAME"]+" delete")
    require(c["wal_compare"](True) is True,"S4 capacity")
    require(check_live(c)==c["approved"][0] and stamp("control-plane")==c["api_start"],"first start continuity")
    absent("worker","observer")
    verify_files(*c["approved"][1:])
    c["workspace_gate"].check(c["workspace_gate"].version)
    c["phase"]("S4-complete")
