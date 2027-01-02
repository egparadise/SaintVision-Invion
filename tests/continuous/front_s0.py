"""Single hosted trial. Carry one 0068 database and one login service into S0."""
import json
from pathlib import Path
from continuity import require

def review_db(c, path, seen, inspect):
    from hashlib import sha256
    raw=Path(path).read_bytes()
    doc=json.loads(raw)
    box,=json.loads(inspect("inspect","fixture-old-db"))
    a=c["old_args"]
    return (sha256(raw).hexdigest()==seen and box["Id"]==a["DB"]
            and box["State"]["Running"] is True and doc["imageId"]==box["Image"]
            and c["source_image"]=="postgres@"+doc["digest"]
            and doc["mount"][1]=="fixture_source_data"
            and any(x.get("Type")=="volume" and x.get("Name")=="fixture_source_data"
                    and x.get("Destination")=="/sample" for x in box["Mounts"])
            and doc["revision"]=="0068_first_workspace_intent")

def direct_pin(login,address,cid):
    from hashlib import sha256
    digest=lambda data:sha256(data).hexdigest()
    ca=digest(Path(login["S0_CA"]).read_bytes())
    dns=digest(b"synthetic review of names")
    require(login["S0_LOGIN_HOST"]=="login.test" and login["S0_LOGIN_PORT"]=="8443"
            and login["S0_LOGIN_IPV4"]==address and login["S0_LOGIN_ID"]==cid==login["IDP_ID"]
            and login["S0_CA_SHA256"]==ca and login["S0_DNS_SHA256"]==dns,"unexpected login inputs")
    binding=digest(json.dumps([cid,[["8443/tcp",address]]],separators=(",",":")).encode())
    return digest(json.dumps(["direct-v1",cid,"8443","login.test",address,ca,
                              login["S0_LEAF_SHA256"],binding,dns]).encode())

def review_direct(expected,seen):
    import re
    return bool(re.fullmatch("[0-9a-f]{64}",expected) and seen==expected)

def legacy_public(folder,originals):
    from hashlib import sha256
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
    import subprocess
    folder.mkdir(mode=0o700)
    report=folder.parent/"legacy-search.md"
    report.write_bytes(b"Disposable source fixture only. No previous issuance ledger was created.\n")
    report.chmod(0o600)
    originals["search"]=(report,sha256(report.read_bytes()).hexdigest())
    cert=subprocess.run(["openssl","req","-x509","-newkey","rsa:3072","-nodes","-days","3",
        "-subj","/CN=Trial legacy CA","-keyout","/dev/null"],capture_output=True,check=True).stdout
    signer=Ed25519PrivateKey.generate().public_key().public_bytes_raw()
    for name,data in (("ca.pem",cert),("devices.pem",cert),("signer.pub",signer)):
        p=folder/name
        p.write_bytes(data)
        p.chmod(0o600)
        originals[name]=(p,sha256(data).hexdigest())

def register_screen(c,m,home):
    from job_channels import hosted
    from hashlib import sha256
    import ipaddress,re,subprocess
    hosted()
    ip=m.address("pc5")
    require(ip==c["pc5_seen"]["pc3"] and ipaddress.IPv4Address(ip).is_private,"screen address drift")
    raw=m.sh("pc5","cat "+home+"/screen.identity.pub").strip()
    require(re.fullmatch(r"ssh-ed25519 [A-Za-z0-9+/]{68} sv-screen",raw),"screen public key")
    pub=c["private"]/"screen.pub"
    with pub.open("x") as stream:stream.write(raw+"\n")
    def call(*args):
        return subprocess.run(args,check=True,capture_output=True,text=True,timeout=90).stdout
    require(call("ssh-keygen","-lf",pub).split()[1]==c["screen_key_pin"],"screen pin")
    source=Path(__file__).parent/"sv-access/sv-screen"
    tool=Path("/usr/local/sbin/sv-screen")
    pin="292ed558bca9c54a210b69693e7f709d35854ec12316138d7449bbff4cd94190"
    require(sha256(source.read_bytes()).hexdigest()==pin and not tool.is_symlink(),"screen source")
    if not tool.exists():call("install","-o","root","-g","root","-m","0755",source,tool)
    require(sha256(tool.read_bytes()).hexdigest()==pin and tool.stat().st_uid==0 and tool.stat().st_mode&0o777==0o755,"screen installation")
    slot=Path("/etc/saintvision/sv-approval/slot")
    slot.parent.mkdir(parents=True,exist_ok=True,mode=0o700)
    require(slot.resolve()==slot,"slot path")
    if not slot.exists():
        with slot.open("x") as stream:stream.write("node3\n")
        slot.chmod(0o600)
    require(slot.read_text().strip()=="node3","PC3 only")
    call(tool,"add",ip,pub)
    require(call(tool,"check").splitlines().count("SCREEN CLOSED")==1,"screen must stay closed")
    line=Path("/home/sv-screen/.ssh/registered").read_text().strip()
    require(line==f'restrict,port-forwarding,permitopen="127.0.0.1:8080",from="{ip}",command="/bin/false" '+raw,"screen registration")

def run(c,m,address,phase):
    from job_channels import hosted
    hosted()
    import db_stages,old_runs,s0,s0_fixture as g
    require(c["prepared"]["pc3"]["repo"]==c["repo"] and c["source_image"]==g.OLD_DB,"source setup")
    require(not any(k in c for k in ("targets","login_id","s0_result","old_runs_pin")),"front repeated")
    phase("S0-login-fixture")
    g.ROOT.mkdir(mode=0o700)
    import h2_front
    login=g.login(c["repo"],address,start_idp=lambda *a:h2_front.start(c,*a))
    c["login_owner"]=login[1]["OWNER_ID"]
    c["login_id"]=login[0]["IDP_ID"]
    expected=direct_pin(login[0],address,c["login_id"])
    phase("source-0068")
    g.docker("pull","-q",g.OLD_DB)
    import legacy_api_trial
    def start_legacy(ctx):
        phase("fixture-legacy-api")
        return legacy_api_trial.start(ctx)
    c.update(start_legacy_api=start_legacy,login_ca=login[0]["S0_CA"])
    db_stages.prepare68(c)
    require(c["old_args"]["LOGIN"]==c["login_id"],"different login")
    phase("NB-158-show-save")
    old_runs.preserve(c)
    phase("S0-inputs")
    old=dict(PG="fixture-old-db",DB=c["old_args"]["DB_NAME"],read="/root/s0/old-base.json",checked="/root/s0/old-checked.json")
    cfg,password,_=g.inputs(m,c["repo"],c["legacy_repo"],c["python"],address,old_db=old,login_result=login)
    require(g.pin(g.ROOT/"node/inv-node")=="8d6a1c5706098f8034721947c0549752afa88d82c63b33fca907291232f652ed","node build mismatch")
    require(cfg["old_db"] is old and cfg["login"] is login[0],"S0 sources replaced")
    legacy_public(g.ROOT/"legacy-public",cfg["originals"])
    def review(ctx,name,*facts):
        if name=="NB-200s":return review_direct(expected,*facts)
        if name=="NB-222":return review_db(ctx,*facts,g.docker)
        return g.review(ctx,name,*facts)
    def answer(key):
        require(key=="login-admin","unknown S0 question")
        return password
    c.update(s0_inputs=cfg,answer=answer,s0_review=review,pc5_resource=g.pc5_resource(m),pc5_login_dns=g.pc5_names(m,address))
    phase("S0")
    previous=c["pc5_surrogate"]
    def pc5(ctx,n,raw):
        if n!="199a":return previous(ctx,n,raw)
        import re
        home="/root/continuous-screen"
        if raw==c["s0"]["199a",1]:
            items=re.findall(r"'([a-z_5]+\.py)'='([0-9a-f]{64})'",raw)
            require(len(items)==4 and len(dict(items))==4,"PC5 screen kit")
            m.sh("pc5","umask 077; mkdir "+home)
            for name,pin in items:
                dst=home+"/"+name
                m.give("pc5",Path(__file__).parent/"portal"/name,dst)
                require(m.sh("pc5","sha256sum "+dst).split()[0]==pin,"PC5 kit pin")
            m.sh("pc5","cd "+home+"; umask 077; ssh-keygen -q -t ed25519 -N '' -C sv-screen -f screen.identity; /root/issuance/venv/bin/python -B -c 'import screen_setup as s; s.keys()'")
            c["screen_key_pin"]=m.sh("pc5","cd "+home+"; ssh-keygen -lf screen.identity.pub").split()[1]
            c["screen_leaf"]=m.sh("pc5","cd "+home+"; sha256sum localhost.cer").split()[0]
            return bool(re.fullmatch(r"SHA256:[A-Za-z0-9+/]{43}",c["screen_key_pin"]))
        require(raw==c["s0"]["199a",2],"unexpected screen step")
        leaf=m.sh("pc5","cd "+home+"; openssl verify -CAfile ca.pem -verify_ip 127.0.0.1 -purpose sslserver localhost.pem >/dev/null; openssl x509 -in localhost.pem -outform DER | sha256sum").split()[0]
        require(leaf==c["screen_leaf"],"PC5 leaf mismatch")
        phase("NB-199a-screen")
        register_screen(c,m,home)
        phase("S0-after-screen")
        c["surrogates"].append("Linux local trust file only, no Windows certificate import")
        return True
    c["pc5_surrogate"]=pc5
    require(s0.run(c) is c,"S0 context")
    result=c["s0_result"]
    require(result["login_tls_strict"] is True and result["admin_cleared"] is True
            and len(result["records"])==4 and len(result["resources"])==5,"S0 evidence")
    old_runs.intact(c)
    require(review_db(c,old["read"],result["old_db"]["sha256"],g.docker),"S0 database changed")
    return c
