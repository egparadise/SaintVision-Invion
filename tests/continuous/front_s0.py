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
            and box["HostConfig"]["NetworkMode"]=="host" and doc["mount"][3]=="/keep"
            and sum(x.get("Type")=="volume" and x.get("Name")!="fixture-old-db-keep" and x["Destination"]=="/var/lib/postgresql/data" for x in box["Mounts"])==1
            and doc["mount"][1]=="fixture-old-db-keep"
            and any(x.get("Type")=="volume" and x.get("Name")=="fixture-old-db-keep"
                    and x.get("Destination")=="/keep" for x in box["Mounts"])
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
    from cryptography import x509
    from cryptography.hazmat.primitives.serialization import Encoding
    from datetime import datetime,timedelta,timezone
    folder.mkdir(mode=0o700)
    report=folder.parent/"legacy-search.md"
    report.write_bytes(b"Disposable source fixture only. No previous issuance ledger was created.\n")
    report.chmod(0o600)
    originals["search"]=(report,sha256(report.read_bytes()).hexdigest())
    retired=Ed25519PrivateKey.generate()
    name=x509.Name([x509.NameAttribute(x509.NameOID.COMMON_NAME,"Trial legacy CA")])
    now=datetime.now(timezone.utc)
    cert=(x509.CertificateBuilder().subject_name(name).issuer_name(name)
          .public_key(retired.public_key()).serial_number(x509.random_serial_number())
          .not_valid_before(now-timedelta(minutes=1)).not_valid_after(now+timedelta(days=3))
          .add_extension(x509.BasicConstraints(ca=True,path_length=None),critical=True)
          .sign(retired,None).public_bytes(Encoding.PEM))
    signer=Ed25519PrivateKey.generate().public_key().public_bytes_raw()
    for name,data in (("ca.pem",cert),("devices.pem",cert),("signer.pub",signer)):
        p=folder/name
        p.write_bytes(data)
        p.chmod(0o600)
        originals[name]=(p,sha256(data).hexdigest())

def prepare_screen(c,m,home):
    from job_channels import hosted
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
    c["screen_public"]=pub

def run(c,m,address,phase):
    from job_channels import hosted
    hosted()
    import db_stages,old_runs,s0,s0_fixture as g,re
    require(c["prepared"]["pc3"]["repo"]==c["repo"] and c["source_image"]==g.OLD_DB,"source setup")
    require(not any(k in c for k in ("s0_result","old_runs_pin")),"front repeated")
    login=c.pop("seed_login")
    expected=direct_pin(login[0],address,c["login_id"])
    require(c["legacy_db"]==c["old_args"]["DB"] and c["login_id"]==login[0]["IDP_ID"],"old fixture continuity")
    phase("NB-158-show-save")
    require(old_runs.preserve(c) is c,"old run decision")
    c["cancel_confirmed"]=True
    c["surrogates"].append("Synthetic decision for four pending runs only")
    phase("S0-inputs")
    old=dict(PG="fixture-old-db",DB=c["old_args"]["DB_NAME"],read="/root/s0/old-base.json",checked="/root/s0/old-checked.json")
    cfg,password,_=g.inputs(m,c["repo"],c["legacy_repo"],c["python"],address,old_db=old,login_result=login,received=c["received_nodes"])
    require(g.pin(g.TRIAL_NODE/"inv-node")=="59a1876f4354bfef90db04dca40f4144b922e84088027b56ffa83975a87c4872","node build mismatch")
    require(cfg["old_db"] is old and cfg["login"] is login[0],"S0 sources replaced")
    cfg["originals"].update(c.pop("seed_public"))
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
            inbox="/root/trial-screen-source"
            m.sh("pc5","umask 077; mkdir "+inbox)
            for name,pin in items:
                require(g.pin(Path(__file__).parent/"portal"/name)==pin,"screen kit hash")
                m.give("pc5",Path(__file__).parent/"portal"/name,inbox+"/"+name)
            kit=raw[raw.index("$kit=@{"):raw.index('& $Py -IB')]
            ps="$ErrorActionPreference='Stop'; $Src='"+inbox+"'; $H='"+home+"'\n"+kit
            m.sh("pc5","umask 077; mkdir -m 700 "+home)
            m.on("pc5","pwsh","-NonInteractive","-NoProfile","-Command",ps)
            m.sh("pc5","cd "+home+"; umask 077; ssh-keygen -q -t ed25519 -N '' -C sv-screen -f screen.identity; /root/issuance/venv/bin/python -B -c 'import screen_setup as s; s.keys()'")
            c["surrogates"].append("199a Windows SID/ACL and SystemRoot OpenSSH path use Linux permissions and OpenSSH on PC5")
            c["screen_key_pin"]=m.sh("pc5","cd "+home+"; ssh-keygen -lf screen.identity.pub").split()[1]
            c["screen_leaf"]=m.sh("pc5","cd "+home+"; sha256sum localhost.cer").split()[0]
            return bool(re.fullmatch(r"SHA256:[A-Za-z0-9+/]{43}",c["screen_key_pin"]))
        require(raw==c["s0"]["199a",2],"unexpected screen step")
        leaf=m.sh("pc5","cd "+home+"; openssl verify -CAfile ca.pem -verify_ip 127.0.0.1 -purpose sslserver localhost.pem >/dev/null; openssl x509 -in localhost.pem -outform DER | sha256sum").split()[0]
        require(leaf==c["screen_leaf"],"PC5 leaf mismatch")
        phase("NB-199a-screen")
        prepare_screen(c,m,home)
        phase("S0-after-screen")
        c["surrogates"].append("Linux local trust file only, no Windows certificate import")
        return True
    c["pc5_surrogate"]=pc5
    if c.get("login_upgrade"):
        from copy import deepcopy
        baseline=deepcopy(cfg["login"])
        identity=deepcopy(cfg["admin"])
        old_id=c["login_id"]
        def review_upgraded_login(current):
            require(current is c and current["login_id"]==current["old_args"]["LOGIN"]==old_id
                    and cfg["login"]==baseline and cfg["admin"]==identity
                    and current["s0_result"]["login_review"]==expected,"old login drift")
            phase("S1-upgraded-login")
            new=current["upgraded_login_id"]
            require(re.fullmatch(s0.HEX,new) and new!=old_id,"new login identity")
            require(g.docker("inspect","--type","container","-f","{{.Id}} {{.State.Running}} {{.Config.Image}}",new)
                    ==new+" true "+h2_front.IMAGE and
                    g.docker("inspect","--type","container","-f","{{.State.Running}}",old_id)=="false","login image or runtime")
            target=dict(baseline,IDP_ID=new,S0_LOGIN_ID=new)
            new_pin=direct_pin(target,address,new)
            updated=dict(cfg,login=target,admin=dict(identity,IDP_ID=new))
            next_result=dict(current["s0_result"])
            def new_review(ctx,name,*facts):
                if name=="NB-200s":return review_direct(new_pin,*facts)
                if name=="NB-198a" and facts!=(original_keys,):return False
                return review(ctx,name,*facts)
            staged=dict(current,s0_inputs=updated,s0_review=new_review)
            s0.login_checks(staged,updated,next_result,"upgrade")
            require(next_result["admin_cleared"] is True and next_result["login_review"]==new_pin
                    and next_result["login_keys"]==original_keys,"new approval")
            current.update(login_id=new,s0_inputs=updated,s0_result=next_result,s0_review=new_review)
            phase("S1-upgraded-verified")
            return True
        original_keys=g.public_keys_pin(c)
        c["review_upgraded_login"]=review_upgraded_login
    require(s0.run(c) is c,"S0 context")
    result=c["s0_result"]
    require(result["login_tls_strict"] is True and (("admin_cleared" not in result and "login_keys" not in result) if c.get("login_upgrade") else result["admin_cleared"] is True)
            and len(result["records"])==4 and len(result["resources"])==5,"S0 evidence")
    old_runs.intact(c)
    require(review_db(c,old["read"],result["old_db"]["sha256"],g.docker),"S0 database changed")
    return c

def seed_site(c,address,phase):
    from job_channels import hosted
    hosted()
    import db_stages,s0_fixture as g
    phase("fixture-login")
    g.ROOT.mkdir(mode=0o700)
    import h2_front
    login=g.login(c["repo"],address,start_idp=lambda *a:h2_front.start(c,*a))
    if c["login_upgrade"]:
        phase("fixture-H2")
        h2_front.old_source(c,login,address)
    c["login_owner"]=login[1]["OWNER_ID"]
    c["login_id"]=login[0]["IDP_ID"]
    expected=direct_pin(login[0],address,c["login_id"])
    phase("source-0068")
    g.docker("pull","-q",g.OLD_DB)
    image,=json.loads(g.docker("image","inspect",g.OLD_DB))
    versions=[v.partition("=")[2] for v in image["Config"]["Env"] if v.startswith("PG_VERSION=")]
    require(g.OLD_DB in image["RepoDigests"] and len(versions)==1 and
            __import__("re").fullmatch(r"16[.]10(?:[-+].+)?",versions[0]),"0068 PostgreSQL version")
    import legacy_api_trial
    def start_legacy(ctx):
        phase("fixture-legacy-api")
        return legacy_api_trial.start(ctx)
    c.update(start_legacy_api=start_legacy,login_ca=login[0]["S0_CA"])
    db_stages.prepare68(c)
    require(c["old_args"]["LOGIN"]==c["login_id"],"different login")
    c["seed_login"]=login
    c["seed_public"]={}
    legacy_public(g.ROOT/"legacy-public",c["seed_public"])
    with c["connect"]["old"]() as conn:
        tables=conn.execute("select schemaname||'.'||tablename from pg_tables where schemaname in ('inv','public') order by 1").fetchall()
    require(tables and all(__import__("re").fullmatch(r"[a-z0-9_.]+",t[0]) for t in tables),"fixture table names")
    return ",".join(t[0] for t in tables)
