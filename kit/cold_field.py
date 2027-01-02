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
    if first:
        tool.mkdir(mode=0o700,parents=True)
        put(listing,manifest)
    require(listing.read_bytes()==manifest and len(manifest.splitlines())==19,"R7 inputs")
    for line in manifest.decode().splitlines():
        digest,name=line.split()
        value=raw if name=="site.json" else (root/"package"/name).read_bytes()
        require(sha(value)==digest,"R7 source")
        if first:put(tool/name,value)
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
        rc=wait(r"(?m)^COLD_RC_([0-9]+) *$",380)
        if rc[1]!="0":
            import sys
            print("BLOCK_STOP",tag,rc[1],re.findall(r"(?m)^H2_STOP [a-zA-Z]+ \[[0-9, ]+\] [0-9-]+",capture()),flush=True)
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
    require((phase,list(c.setdefault("cold_records",{}))) in [("S1",[]),("S2",["S1"])],"backup order")
    require(c["old_ready"]=="http://127.0.0.1:8080/readyz" and c["old_args"]["LOGIN"]==c["login_id"],"S0 continuity")
    b=c["login_blocks"]
    pin=install(c,first) if first else os.environ["H2_R8_SHA"]
    out=c["private"]/("cold-"+phase)
    out.mkdir(mode=0o700)
    form=out/"approved.json"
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
        cfg=dict.fromkeys(json.loads(Path("/opt/saintvision/cold-backup-r7/approval.json" if first else "/opt/saintvision/cold-backup-r8/approval.json").read_bytes()),"synthetic-only")
        cfg.update(window_start=(now-dt.timedelta(minutes=1)).isoformat(),window_end=(now+dt.timedelta(hours=1)).isoformat(),
            cipher_medium="synthetic-disk",key_medium="synthetic-tmpfs",public_key_home=str(pub),primary_fpr=primary,enc_fpr=enc,
            ca=str(c["login_ca"]),api_ready=c["old_ready"],api_container=c["old_args"]["API"],api_jwks_path="/run/saintvision/jwks.json",backup_dir=str(out))
        put(form,json.dumps(cfg).encode())
        for tag in ("156a","156b"):
            c["phase"](phase+"-"+tag)
            body=render(b[tag],FORM=form)
            if first and tag=="156a":
                body,n=re.subn(r"(?<=')[a-f0-9]{64}(?=  -')",pin,body)
                require(n==1,"156a list placeholder")
            text=terminal(c,tag,body)
            if tag=="156a":require("LOGIN_CONTAINER "+c["login_id"] in text.splitlines() and "LOGIN_BACKUP_PRECHECK_OK " in text,"156a proof")
        require(not first or install(c,False)==pin,"login changed")
        job,=out.glob("cold-job-*")
        c["phase"](phase+"-156c")
        before,cipher=proof(terminal(c,"156c",render(b["156c"],JOB=job,BEFORE=c["login_id"],READY=c["old_ready"])))
        require(before==c["login_id"] and cipher==sha((job/"cipher.sha256").read_bytes()),"backup identity")
        require(sha(plain:=shell(*g,"--decrypt",data=(job/"data.tar.gpg").read_bytes()))==(job/"plain.sha256").read_text().split()[0],"copy integrity")
        c["archive"]=plain
        for path in sec,pub:shell("gpgconf","--homedir",path,"--kill","all")
    result=dict(job=job,form=form,container=before,cipher=cipher,ready=c["old_ready"])
    c["cold_records"][phase]=result
    return result
