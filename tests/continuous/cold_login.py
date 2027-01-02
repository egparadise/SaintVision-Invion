"""Two cold copies of the same synthetic Keycloak volume on the hosted PC3."""
import datetime as dt
import hashlib,json,os,re,secrets,shlex,subprocess,tempfile,time
from pathlib import Path
from continuity import require
from preparation import render
from s2_stage import proof

def sha(raw):
    return hashlib.sha256(raw).hexdigest()

def shell(*args,data=b''):
    p=subprocess.run(args,input=data,capture_output=True,timeout=120)
    require(p.returncode==0,"login fixture "+str(args[0]))
    return p.stdout

def put(path,raw):
    with path.open("xb") as f:
        os.fchmod(f.fileno(),0o600)
        f.write(raw)

def kit_material(c):
    root=Path(__file__).parent/"r7_synthetic"
    base=Path("/opt/saintvision")
    tool=base/"cold-backup-r7"
    listing=base/"r7.sha256"
    h=c["h2"]
    obs=json.loads(shell("docker","inspect","sv-idp",h["old"]))
    require(len(obs)==2 and obs[0]["Id"]==c["login_id"] and obs[1]["Id"]!=obs[0]["Id"],"wrong H2 owners")
    for box,status in zip(obs,("running","exited")):
        require(box["State"]["Status"]==status and [m.get("Name") for m in box["Mounts"] if m["Destination"]=="/opt/keycloak/data"]==[h["volume"]],"login mount")
    site={k:h[k] for k in ("volume","old","tls_mount","cert_file","key_file","endpoints","portal")}
    site.update(id=c["login_id"],container="sv-idp",issuer=c["issuer"],jwks="/run/saintvision/jwks.json",
        seconds=180,realm=c["seed_login"][1]["REALM"],lock="/run/sv-idp-cold-synthetic.lock",
        prefix="sv-idp-cold-synthetic-",database_file="h2/keycloakdb.mv.db")
    raw=json.dumps(site,sort_keys=True).encode()+b"\n"
    template=(root/"list.in").read_bytes()
    require(sha(template)=="bbcd62cffa405a5348de5be2adfe71b5681fe85ada8d4ef166767dfb646002ee","R7 list")
    manifest=template.replace(b"@SITE@",sha(raw).encode())
    files={}
    for line in manifest.decode().splitlines():
        h,n=line.split()
        files[n]=raw if n=="site.json" else (root/"package"/n).read_bytes()
        require(sha(files[n])==h,"R7 synthetic source")
    return manifest,files

def install(c,first):
    root=Path(__file__).parent/"r7_synthetic"
    base=Path("/opt/saintvision")
    tool=base/"cold-backup-r7"
    listing=base/"r7.sha256"
    h=c["h2"]
    obs=json.loads(shell("docker","inspect","sv-idp",h["old"]))
    require(len(obs)==2 and obs[0]["Id"]==c["login_id"] and obs[1]["Id"]!=obs[0]["Id"],"wrong H2 owners")
    for box,status in zip(obs,("running","exited")):
        require(box["State"]["Status"]==status and [m.get("Name") for m in box["Mounts"] if m["Destination"]=="/opt/keycloak/data"]==[h["volume"]],"login mount")
    site={k:h[k] for k in ("volume","old","tls_mount","cert_file","key_file","endpoints","portal")}
    site.update(id=c["login_id"],container="sv-idp",issuer=c["issuer"],jwks="/run/saintvision/jwks.json",
        seconds=180,realm=c["s0_inputs"]["admin"]["REALM"],lock="/run/sv-idp-cold-synthetic.lock",
        prefix="sv-idp-cold-synthetic-",database_file="h2/keycloakdb.mv.db")
    raw=json.dumps(site,sort_keys=True).encode()+b"\n"
    template=(root/"list.in").read_bytes()
    require(sha(template)=="bbcd62cffa405a5348de5be2adfe71b5681fe85ada8d4ef166767dfb646002ee","R7 list")
    manifest=template.replace(b"@SITE@",sha(raw).encode())
    require(listing.read_bytes()==manifest and len(manifest.splitlines())==19,"R7 inputs")
    for line in manifest.decode().splitlines():
        digest,name=line.split()
        value=raw if name=="site.json" else (root/"package"/name).read_bytes()
        require(sha(value)==digest,"R7 source")
        require((tool/name).read_bytes()==value,"R7 installed")
    return sha(manifest)

def terminal(c,tag,body):
    name="cold"+secrets.token_hex(8)
    tm=["tmux","-L",name,"-f","/dev/null"]
    # Bracketed paste into interactive Bash. Keep its scrollback private.
    shell(*tm,"new-session","-d","-s",name,"-x","250","-y","55","bash --norc --noprofile -i")
    def capture():
        return shell(*tm,"capture-pane","-p","-S","-1000","-t",name).decode()
    def wait(pattern,seconds):
        end=time.monotonic()+seconds
        while time.monotonic()<end:
            match=re.search(pattern,capture())
            if match:return match
            time.sleep(.25)
        raise TimeoutError(tag)
    done=False
    try:
        shell(*tm,"send-keys","-t",name,"unset HISTFILE; umask 077; bind 'set enable-bracketed-paste on'; PS1='COLD_READY> '","Enter")
        wait(r"(?m)^COLD_READY> *$",15)
        script="export CURL_CA_BUNDLE="+shlex.quote(str(c["login_ca"]))+"\n"+c["login_blocks"]["T0"]+"\n"+body.rstrip()+"\n"+'printf "COLD_RC_%s\\n" "$?"'
        shell(*tm,"load-buffer","-",data=script.encode())
        shell(*tm,"paste-buffer","-d","-p","-t",name)
        shell(*tm,"send-keys","-t",name,"Enter")
        if tag=="156b" or tag.startswith("251"):
            q=wait(r"번호 ([1-9][0-9]{3}):",45)
            shell(*tm,"send-keys","-t",name,"login-server "+q[1],"Enter")
        rc=wait(r"(?m)^COLD_RC_([0-9]+) *$",680)
        done=True
        text=capture()
        require(rc[1]=="0" and "event not found" not in text and (tag!="156b" or "종료 코드 0" in text.splitlines()),"NB-"+tag)
        return text
    finally:
        if done:shell(*tm,"kill-session","-t",name)

def cold(c,phase):
    from job_channels import hosted
    hosted()
    first=phase=="S1"
    order=["S1","S1-new","S2"] if c["login_upgrade"] else ["S1","S2"]
    require(list(c.setdefault("cold_records",{}))==order[:order.index(phase)],"backup order")
    modern=not first and c["login_upgrade"]
    require(c["old_ready"]=="http://127.0.0.1:8080/readyz" and c["old_args"]["LOGIN"]==c["login_id"],"S0 continuity")
    b=c["login_blocks"]
    if modern:b=dict(b,**upgraded_blocks(c))
    pin=c["r8_pin"] if modern else install(c,first)
    out=Path("/var/backups/sv-idp-cold")
    out.mkdir(mode=0o700,exist_ok=not first)
    existing=set(out.glob("cold-job-*"))
    form=c["private"]/("approved-"+phase+".json")
    with tempfile.TemporaryDirectory(dir="/dev/shm") as stage:
        sec,pub=[Path(stage)/n for n in ("sec","pub")]
        for path in sec,pub:path.mkdir(mode=0o700)
        g=["gpg","--homedir",sec,"--batch","--pinentry-mode","loopback","--passphrase",""]
        def keys():
            return [r.split(":")[9] for r in shell(*g,"--with-colons","--list-keys").decode().splitlines() if r.startswith("fpr:")]
        shell(*g,"--quick-gen-key","synthetic-only","rsa2048","cert","3d")
        primary,=keys()
        shell(*g,"--quick-add-key",primary,"rsa2048","encrypt","3d")
        primary,enc=keys()
        shell("gpg","--homedir",pub,"--batch","--import",data=shell(*g,"--export",primary))
        shell("gpg","--homedir",pub,"--import-ownertrust",data=(primary+":6:\n").encode())
        now=dt.datetime.now(dt.timezone(dt.timedelta(hours=9)))
        cfg=dict.fromkeys(json.loads((BASE/("cold-backup-r8" if modern else "cold-backup-r7")/"approval.json").read_bytes()),"synthetic-only")
        cfg.update(window_start=(now-dt.timedelta(minutes=1)).isoformat(),window_end=(now+dt.timedelta(hours=1)).isoformat(),
            cipher_medium="synthetic-disk",key_medium="synthetic-tmpfs",public_key_home=str(pub),primary_fpr=primary,enc_fpr=enc,
            ca=str(c["login_ca"]),api_ready=c["old_ready"],api_container=c["old_args"]["API"],api_jwks_path="/run/saintvision/jwks.json",backup_dir=str(out))
        put(form,json.dumps(cfg).encode())
        for tag in ("156a","156b"):
            c["phase"](phase+"-"+tag)
            body=render(b[tag],FORM=form)
            if tag=="156a" and not modern:
                body,n=re.subn(r"(?<=')[a-f0-9]{64}(?=  -')",pin,body)
                require(n==1,"156a list placeholder")
            text=terminal(c,tag,body)
            if tag=="156a":require("LOGIN_CONTAINER "+c["login_id"] in text.splitlines() and "LOGIN_BACKUP_PRECHECK_OK " in text,"156a proof")
        require((sha((BASE/"r8.sha256").read_bytes()) if modern else install(c,False))==pin,"login changed")
        job,=set(out.glob("cold-job-*"))-existing
        c["phase"](phase+"-156c")
        before,cipher=proof(terminal(c,"156c",render(b["156c"],JOB=job,BEFORE=c["login_id"],READY=c["old_ready"])))
        require(before==c["login_id"] and cipher==sha((job/"cipher.sha256").read_bytes()),"backup identity")
        from s1_s4 import paste,confirm_target
        text=paste(c,"pc3","331",dict(JOB=job,TO="runner"),"CIPHER_FROM ",steps=confirm_target("runner"))
        location,=re.findall(r"CIPHER_FROM (/var/tmp/sv-cipher[.][A-Za-z0-9]{8})",text)
        pc5=Path(stage)/"pc5-copy"
        pc5.mkdir(mode=0o700)
        for name in ("data.tar.gpg","cipher.sha256","plain.sha256","stopped.utc"):
            data=(Path(location)/name).read_bytes()
            require(sha(data)+"  "+name in text.splitlines() and data==(job/name).read_bytes(),"331 digest")
            put(pc5/name,data)
        c["surrogates"].append("330/331 Windows disk and 332 pinentry: separate synthetic encrypted files on tmpfs and isolated Linux export, no physical D volume")
        plain=shell(*g,"--decrypt",data=(pc5/"data.tar.gpg").read_bytes())
        require(sha(plain)==(pc5/"plain.sha256").read_text().split()[0],"copy integrity")
        restored=offline(c,plain,modern) if c["login_upgrade"] else None
        del plain
        for path in sec,pub:shell("gpgconf","--homedir",path,"--kill","all")
    result=dict(job=job,form=form,container=before,cipher=cipher,ready=c["old_ready"],pin=pin,restored=restored)
    c["cold_records"][phase]=result
    return result

BASE=Path("/opt/saintvision")
TOOL_PIN="7265956ad1ce2cd5597c105bec986d620fccdcf8b3ca16bfc2161d01ff432bf2"
IMAGES=("quay.io/keycloak/keycloak@sha256:4ee8200b0fd00de0e3743b48220f4feadbdb52deb29730ed804f9364bc2be23f",
        "quay.io/keycloak/keycloak@sha256:d6fa62cdbf02f731d58ecc23d26dc90d3696a7bd839d6452189ad19b454bb165")

def offline(c,archive,new):
    from job_channels import hosted
    hosted()
    vol="trial-cold-"+secrets.token_hex(16)
    require(vol not in shell("docker","volume","ls","-q").decode().splitlines(),"volume exists")
    require(shell("docker","volume","create",vol).decode().strip()==vol,"restore volume")
    path=Path(shell("docker","volume","inspect","-f","{{.Mountpoint}}",vol).decode().strip())
    require(path==Path("/var/lib/docker/volumes")/vol/"_data" and path.resolve()==path and not any(path.iterdir()),"offline target")
    shell("tar","-xpf","-","--numeric-owner","-C",path,data=archive)
    require((path/"h2/keycloakdb.mv.db").stat().st_size>0,"restored H2")
    shell("docker","run","--pull=never","--rm","--network","none","-v",vol+":/opt/keycloak/data",
          "-e","KC_DB=dev-file",IMAGES[int(new)],"export","--realm",c["s0_inputs"]["admin"]["REALM"],
          "--dir","/tmp/verify","--users","realm_file")
    return sha(archive)

def upgraded_blocks(c):
    pin=c["r8_pin"]
    require(sha((BASE/"r8.sha256").read_bytes())==pin and re.fullmatch("[a-f0-9]{64}",pin),"R8 changed")
    cid=c["login_id"]
    require(cid==c["upgraded_login_id"] and re.fullmatch("[a-f0-9]{64}",cid),"R8 login changed")
    prefix="export H2_R8_SHA="+pin+" IDP_ID="+cid+"\n"
    return {"156"+tag:prefix+c["parts"]["251d",i] for i,tag in enumerate("abc",2)}

def upgrade(c,first):
    from job_channels import hosted
    hosted()
    old=c["login_id"]
    require(old==first["container"]==c["old_args"]["LOGIN"] and first["restored"] and
            "upgraded_login_id" not in c and c["login_upgrade"] is True,"H2 starting state")
    tool=Path(__file__).with_name("h2-transition.py").read_bytes()
    require(sha(tool)==TOOL_PIN,"H2 tool")
    put(BASE/"h2-transition.py",tool)
    job=first["job"]
    values=c["s0_inputs"]["login"]
    params={k:str(values[k]) for k in ("S0_CA","S0_CA_SHA256","S0_LEAF_SHA256","S0_LOGIN_HOST","IDP_ID")}
    require(params["IDP_ID"]==values["S0_LOGIN_ID"]==old and values["S0_LOGIN_PORT"]=="8443","old endpoint")
    params.update(H2_R7_SHA=first["pin"],H2_JOB=str(job),H2_CIPHER=(job/"cipher.sha256").read_text().split()[0],
                  H2_RESTORE_PLAIN=first["restored"],H2_RESTORED="ISOLATED_OK",H2_FROZEN="YES")
    import follow_inputs
    follow_inputs.h2(c,params,first,"initial")
    def block(n,i,pattern):
        c["phase"](n+"-"+str(i))
        env="".join("export "+k+"="+shlex.quote(v)+"\n" for k,v in params.items())
        body=c["parts"][n,i]
        require(body.count(TOOL_PIN)==1,"251 tool mismatch")
        text=terminal(c,n,env+body)
        hit,=re.findall("(?m)^"+pattern+"$",text)
        return hit
    params["H2_PLAN"]=block("251a",1,r"H2_READY ([a-f0-9]{64})")
    follow_inputs.h2(c,params,first,"plan")
    ids={old}
    for index,role in enumerate(("TRIAL","LIVE"),1):
        cid=block("251b",index,"H2_"+role+r" ([a-f0-9]{64}) 26\.8\.4")
        require(cid not in ids,"H2 copy reused")
        ids.add(cid)
        require(verify_h2_admin(c,cid) is True,"H2 admin login and logout")
        follow_inputs.h2(c,params,first,role.lower(),cid)
        params["H2_LOGIN_VERIFIED"]=cid
    require(block("251b",3,r"LOGIN_CONTAINER ([a-f0-9]{64}) KEYCLOAK_26\.8\.4")==cid,"H2 confirm")
    c["upgraded_login_id"]=cid
    require(c["review_upgraded_login"](c) is True and c["s0_result"]["admin_cleared"] is True,"new login review")
    direct=c["s0_inputs"]["login"]
    require(c["login_id"]==direct["S0_LOGIN_ID"]==direct["IDP_ID"]==c["s0_inputs"]["admin"]["IDP_ID"]==cid and
            direct["S0_LOGIN_HOST"]==params["S0_LOGIN_HOST"] and c["old_args"]["LOGIN"]==old,"new login handoff")
    c["old_args"]["LOGIN"]=cid
    pin=block("251d",1,"H2_NEW_BACKUP_REVIEW ([a-f0-9]{64}) "+cid)
    require(review_r8(c,pin) is True,"R8 independent comparison")
    follow_inputs.h2(c,params,first,"package",cid,pin)
    c["r8_pin"]=pin
    return cold(c,"S1-new")

def admin(ctx):
    a=ctx['s0_inputs']['admin']
    values=ctx["login_inputs"]["direct"]
    require(values["IDP_ID"]==values["S0_LOGIN_ID"]==a["IDP_ID"]==ctx["login_id"] and
            values.get("S0_LOGIN_PORT")=="8443" and ctx["issuer"].split("/")[2]==values["S0_LOGIN_HOST"],"S0 login host or container changed")
    raw=ctx["s0"]["200t",1].splitlines()
    begin,=[i for i,row in enumerate(raw) if row.startswith('test "$(docker inspect --type container ')]
    trust,=[i for i,row in enumerate(raw) if row.startswith("docker exec ") and " config truststore " in row]
    cred,=[i for i,row in enumerate(raw) if row.startswith("docker exec -it ") and " config credentials " in row]
    require(begin<trust and cred==trust+1 and "/run/public.jks" in raw[trust] and
            'https://${S0_LOGIN_HOST}:8443' in raw[cred],"NB-200t TLS pair")
    fields={k:values[k] for k in ("IDP_ID","S0_LOGIN_ID","S0_LOGIN_HOST","S0_LOGIN_PORT")}
    fields["ADMIN"]=a["ADMIN"]
    script="set -eu\nset +x\n"+"".join(k+"="+shlex.quote(v)+"\n" for k,v in fields.items())+"\n".join(raw[begin:cred+1])
    rc,_=ctx["prompt"]("pc3",script,[(re.compile("(?i)password:"),ctx["answer"]("login-admin"))])
    return rc==0

def verify_h2_admin(c,cid):
    direct=dict(c["s0_inputs"]["login"],S0_LOGIN_ID=cid,IDP_ID=cid)
    a=dict(c["s0_inputs"]["admin"],IDP_ID=cid)
    trial=dict(c,login_id=cid,login_inputs=dict(direct=direct),s0_inputs=dict(c["s0_inputs"],admin=a))
    require(admin(trial),"251 admin")
    env="export S0_LOGIN_HOST="+shlex.quote(direct["S0_LOGIN_HOST"])+" S0_LOGIN_ID="+cid+" S0_LOGIN_PORT=8443\n"
    b=c["login_blocks"]
    rc,out=c["prompt"]("pc3",b["T0"]+"\n"+env+render(b["166"],IDP_ID=cid,ADMIN=a["ADMIN"]),())
    return rc==0 and [x for x in out.splitlines() if x.startswith("ADMIN_")]==[
        "ADMIN_LOGOUT_ACCEPTED","ADMIN_FILE_ABSENT","ADMIN_SESSION_CLEARED"]

def review_r8(c,pin):
    # Disposable run only. Compare generated files with the reviewed R7 changes.
    r7,r8=BASE/"cold-backup-r7",BASE/"cold-backup-r8"
    listing=(BASE/"r7.sha256").read_bytes()
    require(sha(listing)==c["cold_records"]["S1"]["pin"],"R7 pin")
    items={}
    for row in listing.decode().splitlines():
        h,n=row.split()
        require(n==Path(n).name and n not in items,"R7 name")
        items[n]=(r7/n).read_bytes()
        require(sha(items[n])==h,"R7 source changed")
    require(len(items)==19 and set(items)=={p.name for p in r8.iterdir()},"R8 file set")
    site=json.loads(items["site.json"])
    cid=c["upgraded_login_id"]
    box,=json.loads(shell("docker","inspect",cid))
    name=box["Name"].removeprefix("/")
    image=shell("docker","image","inspect","-f","{{.Id}}",IMAGES[1]).decode().strip()
    require(box["Id"]==cid and box["Image"]==image and box["State"]["Status"]=="running" and
            re.fullmatch("sv-h2-[a-f0-9]{24}-live",name) and
            [m.get("Name") for m in box["Mounts"] if m["Destination"]=="/opt/keycloak/data"]==[name],"R8 source")
    old=site["id"]
    require(old==c["cold_records"]["S1"]["container"] and old!=cid,"R8 old source")
    site.update(id=cid,old=site["container"],container=name,volume=name)
    items["site.json"]=json.dumps(site,sort_keys=True).encode()+b"\n"
    pattern=b'require(set(refs)=={OLD,SITE["container"]})'
    require(items["backup.py"].count(pattern)==1,"R7 reference check")
    items["backup.py"]=items["backup.py"].replace(pattern,('require(set(refs)=={SITE["container"]} and inspect(ID,"{{.Image}}")=="'+image+'" and inspect(OLD,"{{.Id}}")=="'+old+'")').encode())
    expected="".join(sha(data)+"  "+n+"\n" for n,data in sorted(items.items())).encode()
    require(sha(expected)==pin and (BASE/"r8.sha256").read_bytes()==expected and
            all((r8/n).read_bytes()==v for n,v in items.items()),"R8 approval mismatch")
    c["surrogates"].append("Generated R8 tool manifest compared in lieu of operator approval")
    return True
