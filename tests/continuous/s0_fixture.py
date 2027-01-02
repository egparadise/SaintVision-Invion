"""Stand-ins S0 reads: an old 0068 database, a real login server on 443, the record probe and its node image. Synthetic only."""
from hashlib import sha256
from pathlib import Path
import json, os, re, secrets, ssl, subprocess as sp, time
from prepare_fixture import HERE, PRODUCT, cmd, docker, need

OLD_DB="postgres@sha256:ab8380566c3ea09690a9ecaa85a59d82bfc6eb86744151a2a54335866c83a3e9"
HOST="login.test"
ISSUER="https://"+HOST+"/realms/saintvision"
ROOT=Path("/root/s0-input")
TRIAL_NODE=Path("/root/trial-node")
pin=lambda p:sha256(Path(p).read_bytes()).hexdigest()

def old_database(legacy,python):
    """An empty 0068 database built by the old release's own migrations."""
    password=secrets.token_hex(24)
    docker("pull","-q",OLD_DB)
    docker("volume","create","trial-old-data")
    docker("run","-d","--name","trial-old-db","--restart","unless-stopped","-p","127.0.0.1:25434:5432","-v","trial-old-data:/var/lib/postgresql/data","-e","POSTGRES_DB=sample","-e","POSTGRES_PASSWORD",OLD_DB,env=dict(os.environ,POSTGRES_PASSWORD=password))
    for _ in range(60):
        if sp.run(["docker","exec","trial-old-db","pg_isready","-h","127.0.0.1","-U","postgres","-d","sample"],capture_output=True).returncode==0: break
        time.sleep(1)
    need(cmd("git","-C",legacy,"rev-parse","HEAD")=="96afd799d49717fd40e4ddabd538d82accbe1958","old release")
    cmd(python,"-B","-m","alembic","upgrade","0068",cwd=legacy,env=dict(os.environ,INV_MIGRATION_DSN="postgresql+psycopg://postgres:"+password+"@127.0.0.1:25434/sample"))
    return dict(PG="trial-old-db",DB="sample",read="/root/s0/old-base.json",checked="/root/s0/old-checked.json")

def login(repo,address,start_idp=None):
    """The product's own start and realm scripts behind verified TLS on the one approved address."""
    home=Path("/srv/trial-idp"); home.mkdir(mode=0o700); cert=home/"cert"; cert.mkdir()
    at=ROOT/"ca"; at.mkdir()
    def ssl_(*a): cmd("openssl",*a,cwd=at)
    ssl_("req","-x509","-newkey","rsa:3072","-nodes","-days","3","-subj","/CN=Trial login root","-addext","keyUsage=critical,keyCertSign,cRLSign","-keyout","root.key","-out","ca.pem")
    ssl_("req","-new","-newkey","rsa:3072","-nodes","-subj","/CN="+HOST,"-keyout",cert/"server-key.pem","-out","req")
    (at/"ext").write_text("subjectAltName=DNS:"+HOST+"\nbasicConstraints=critical,CA:FALSE\nkeyUsage=critical,digitalSignature,keyEncipherment\nextendedKeyUsage=serverAuth\nsubjectKeyIdentifier=hash\nauthorityKeyIdentifier=keyid\n")
    ssl_("x509","-req","-in","req","-CA","ca.pem","-CAkey","root.key","-CAcreateserial","-days","2","-extfile","ext","-out",cert/"server-chain.pem")
    ssl_("verify","-x509_strict","-purpose","sslserver","-verify_hostname",HOST,"-CAfile","ca.pem",cert/"server-chain.pem")   # Python 3.13 and later check this strictly
    (at/"root.key").unlink()
    need(sp.run(["getent","hosts",HOST],capture_output=True,timeout=30).returncode==2,"fixture requires unresolved login")
    (home/"env-users").write_text("SV_USER1=trial.owner\nSV_USER1_PASSWORD="+secrets.token_hex(24)+"\nSV_USER2=trial.other\nSV_USER2_PASSWORD="+secrets.token_hex(24)+"\n")
    cmd("chown","-R","1000:1000",home)
    for f in (home/"env-users",cert/"server-key.pem"): f.chmod(0o600)
    if start_idp is None:
        import grp
        public_ca=home/"issuer.pem"
        with public_ca.open("xb") as fp:
            fp.write((at/"ca.pem").read_bytes())
            os.fchmod(fp.fileno(),0o444)
        start=home/"start"; start.write_bytes((repo/"deploy/intranet/idp-up.sh").read_bytes()); os.chown(start,1000,1000); start.chmod(0o500)
        cmd("setpriv","--reuid=1000","--regid="+str(grp.getgrnam("docker").gr_gid),"--clear-groups","env","HOME="+str(home),"SV_IDP_HOME="+str(home),"SV_IDP_CERT_DIR="+str(cert),
            "S0_LOGIN_HOST="+HOST,"S0_CA="+str(public_ca),"SV_IDP_HOSTNAME_URL=https://"+HOST,"SV_IDP_HTTPS_PORT="+address+":443","bash",start,cwd="/")
    else: start_idp(repo,address,home,cert)   # leaves sv-idp running and home/env, as the product's script does
    realm=repo/"deploy/intranet/idp-realm.sh"
    if start_idp:
        need(pin(realm)=="4480bf59e6b10dbbd1798c01323c9c9477182c52dc781ef8760bf98b2f2be9aa","realm trial source")
    cmd("bash",realm,cwd=repo,env=dict(os.environ,S0_LOGIN_HOST=HOST,SV_IDP_USERS_ENV=str(home/"env-users"),SV_IDP_PORTAL_ORIGINS="https://portal.sv.lan",SV_REALM_CHECKER=str(repo/"tools/check_idp_realm_config.py")))
    kc=lambda *a,**k:docker("exec","-i","sv-idp","/opt/keycloak/bin/kcadm.sh",*a,**k)
    users={u["username"]:u["id"] for u in json.loads(kc("get","users","-r","saintvision","--fields","id,username"))}
    need(len(users)==2,"people")
    kc("update","users/"+users["trial.owner"],"-r","saintvision","-f","-",data='{"requiredActions":["CONFIGURE_TOTP"]}')
    kc("update","users/"+users["trial.other"],"-r","saintvision","-f","-",data='{"requiredActions":[]}')
    rid=json.loads(kc("get","realms/saintvision","--fields","id"))["id"]
    docker("exec","sv-idp","rm","-f","/opt/keycloak/.keycloak/kcadm.config")
    cid=docker("inspect","-f","{{.Id}}","sv-idp")
    kit=Path("/root/sv-tools/s2-kit")
    ca=ROOT/"login-ca.pem"; ca.write_bytes((at/"ca.pem").read_bytes()); ca.chmod(0o600)
    env=dict(l.split("=",1) for l in (home/"env").read_text().splitlines())
    values=dict(S0_LOGIN_HOST=HOST,S0_LOGIN_IPV4=address,S0_LOGIN_ID=cid,S0_LOGIN_PORT="8443",S0_DNS_SHA256=sha256(b"synthetic review of names").hexdigest(),IDP_ID=cid,
                S2_KIT=kit,S0_CA=ca,S0_CA_SHA256=pin(ca),S0_LEAF_SHA256=sha256(ssl.PEM_cert_to_DER_cert((cert/"server-chain.pem").read_text())).hexdigest())
    admin=dict(IDP_ID=cid,REALM="saintvision",REALM_ID=rid,OWNER_ID=users["trial.owner"],ADMIN=env["SV_IDP_ADMIN_USER"])
    def other_waiting(on):
        """Another person starts waiting for a phone, or stops. For the refusal only."""
        docker("exec",cid,"sh","-ec",r"""
            . /run/secrets/keycloak.env
            K=/opt/keycloak/bin/kcadm.sh
            C=$(mktemp -d)/trial.config
            trap 'rm -f "$C"; rmdir "${C%/*}"' EXIT
            "$K" config truststore --config "$C" --trustpass public-only /run/public.jks
            KC_CLI_PASSWORD="$KC_BOOTSTRAP_ADMIN_PASSWORD" "$K" config credentials --config "$C" --server "https://$3:8443" --realm master --user "$KC_BOOTSTRAP_ADMIN_USERNAME"
            "$K" update "users/$1" --config "$C" -r saintvision -s "requiredActions=$2"
        ""","sh",users["trial.other"],'["CONFIGURE_TOTP"]' if on else "[]",HOST)
    return values,admin,env["SV_IDP_ADMIN_PASSWORD"],other_waiting

def node_image(m,repo,package_only=False):
    """The product's node image, loaded into each machine's own engine. An ID belongs to the engine that reports it."""
    work=TRIAL_NODE if package_only else ROOT/"node"; work.mkdir()
    env=dict(os.environ,CGO_ENABLED="0",GOOS="linux",GOARCH="amd64",HOME="/root",GOFLAGS="",GOTOOLCHAIN="local")
    need(cmd("go","env","GOVERSION",env=env)=="go1.26.12","Go version")
    need(cmd("git","-c","safe.directory="+str(repo),"-C",repo,"rev-parse","HEAD")==PRODUCT,"node source")
    archives=[]
    for n in ("1","2"):
        env["GOCACHE"]=str(work/("cache-"+n))
        binary=work/("inv-node" if n=="1" else "inv-node-check")
        cmd("go","build","-mod=readonly","-trimpath","-buildvcs=false","-ldflags=-s -w -buildid=","-o",binary,"./cmd/inv-node",cwd=repo/"services/node-agent",env=env)
        need(pin(binary)=="59a1876f4354bfef90db04dca40f4144b922e84088027b56ffa83975a87c4872","node digest")
        dest=work/("package-"+n)
        cmd("python3","-B",repo/"tools/package_node_candidate.py",binary,PRODUCT,dest)
        archives.append(dest/"node-image.tar")
    evidence=json.loads((work/"package-1/evidence.json").read_bytes())
    need(evidence["revision"]==PRODUCT and evidence["platform"]=="linux/amd64" and
         pin(archives[0])==pin(archives[1])==evidence["archive"].removeprefix("sha256:"),"node package")
    if package_only:return evidence,archives[0]
    tag=evidence["tag"]
    docker("load","-i",archives[0])
    found={"pc3":docker("image","inspect","-f","{{.Id}}",tag)}
    for pc in ("pc1","pc2","pc4"):
        with open(archives[0],"rb") as f: need(sp.run(["docker","exec","-i",m.ids[pc],"docker","load","-q"],stdin=f,capture_output=True,timeout=200).returncode==0,"image "+pc)
        found[pc]=m.on(pc,"docker","image","inspect","-f","{{.Id}}",tag)
    need(set(found.values())<={evidence["imageId"],evidence["manifest"]},"node identity")
    return found

def inputs(m,repo,legacy,python,address,old_db=None,login_result=None,received=None):
    """Everything s0.run reads, and the answers a person gives. An assembled run passes its own old DB and the one login() result."""
    if login_result is None: ROOT.mkdir(mode=0o700)
    else: need(ROOT.is_dir() and not ROOT.is_symlink() and ROOT.stat().st_uid==0 and ROOT.stat().st_mode&0o777==0o700,"input folder")   # the caller made it before login()
    Path("/root/s0/private").mkdir(mode=0o700,parents=True)
    at="/opt/saintvision/repo/fieldtrial/node_record_trial.py"
    images=node_image(m,repo) if received is None else received
    values,admin,password,other=login_result or login(repo,address)
    originals={}
    originals["login-ca"]=(values["S0_CA"],values["S0_CA_SHA256"])
    m.sh("pc4","install -d -m 0700 /srv/keep")
    tool=Path("/root/sv-tools/login_keys.py")
    cfg=dict(private="/root/s0/private",old_db=old_db or old_database(legacy,python),originals=originals,backup_folder="/srv/keep/founding",
             record={pc:dict(python="/usr/bin/python3",probe=at,image=images[pc]) for pc in ("pc1","pc2","pc3","pc4")},
             login_keys=dict(TOOL=tool,ISSUER=ISSUER,CA=values["S0_CA"]),login=values,admin=admin)
    return cfg,password,other

def review(ctx,name,*facts):
    """Stand-in for the second person: each value is read again by another way."""
    if name=="NB-222":
        path,seen=facts; doc=json.loads(Path(path).read_bytes())
        box,=json.loads(docker("inspect","trial-old-db"))
        return pin(path)==seen and doc["imageId"]==box["Image"] and OLD_DB.endswith(doc["digest"]) and doc["mount"][1]=="trial-old-data" and doc["revision"]=="0068_first_workspace_intent"
    if name=="NB-198a":
        return public_keys_pin(ctx)==facts[0]
    return name=="NB-200s" and bool(re.fullmatch("[0-9a-f]{64}",facts[0]))

def pc5_resource(m):
    """NB-190b is Windows PowerShell. This gives the same three numbers from Linux and is not a run of the block."""
    def read(ctx,body):
        cpu,memory=docker("info","-f","{{.NCPU}} {{.MemTotal}}").split()
        return f"RESOURCE node5 {cpu}:{memory}:{memory}"
    return read

def pc5_names(m,address):
    """The same two facts NB-200s asks on Windows: one approved address for the login name, and no answer for the old portal."""
    def read(ctx,body):
        import ipaddress
        need(str(ipaddress.IPv4Address(address))==address,"approved DNS target")
        def names(pc,key):
            prefix=["docker","exec",m.ids[pc]] if pc=="pc5" else []
            return sp.run(prefix+["getent","hosts",key],capture_output=True,text=True,timeout=30)
        pcs=("pc3","pc5")
        need(all(names(pc,HOST).returncode==2 for pc in pcs),"S0 names were already configured")
        ctx["surrogates"].append("NB-200s approved DNS registration by operator simulated by hosts on PC3 and PC5")
        with open("/etc/hosts","a") as f:f.write("\n"+address+" "+HOST+"\n")
        m.sh("pc5","printf '\\n%s %s\\n' "+address+" "+HOST+" >>/etc/hosts")
        return all([row.split()[0] for row in names(pc,HOST).stdout.splitlines()]==[address] and names(pc,"portal.sv.lan").returncode==2 for pc in pcs)
    return read

def public_keys_pin(ctx,fixture_address=None):
    opts=[]
    if fixture_address is not None:
        need(fixture_address==ctx["fixture_login_address"]==ctx["s0_inputs"]["login"]["S0_LOGIN_IPV4"],"fixture DNS address")
        opts=["--noproxy","*","--resolve",HOST+":443:"+fixture_address]
    raw=cmd("curl","-fsS",*opts,"--cacert",ctx["s0_inputs"]["login_keys"]["CA"],ISSUER+"/protocol/openid-connect/certs")
    rows=sorted([k["kid"],k["n"],k["e"]] for k in json.loads(raw)["keys"] if k["use"]=="sig")
    return sha256(json.dumps(rows,separators=(",",":")).encode()).hexdigest()
