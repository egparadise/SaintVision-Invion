"""Stand-ins S0 reads: an old 0068 database, a real login server on 443, the record probe and its node image. Synthetic only."""
from hashlib import sha256
from pathlib import Path
import json, os, re, secrets, ssl, subprocess as sp, time
from prepare_fixture import HERE, PRODUCT, cmd, docker, need

HOST="login.test"
ISSUER="https://"+HOST+"/realms/saintvision"
ROOT=Path("/root/s0-input")
pin=lambda p:sha256(Path(p).read_bytes()).hexdigest()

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
    with open("/etc/hosts","a") as f: f.write("\n"+address+" "+HOST+"\n")
    (home/"env-users").write_text("SV_USER1=trial.owner\nSV_USER1_PASSWORD="+secrets.token_hex(24)+"\nSV_USER2=trial.other\nSV_USER2_PASSWORD="+secrets.token_hex(24)+"\n")
    cmd("chown","-R","1000:1000",home)
    for f in (home/"env-users",cert/"server-key.pem"): f.chmod(0o600)
    if start_idp is None:
        import grp
        start=home/"start"; start.write_bytes((repo/"deploy/intranet/idp-up.sh").read_bytes()); os.chown(start,1000,1000); start.chmod(0o500)
        cmd("setpriv","--reuid=1000","--regid="+str(grp.getgrnam("docker").gr_gid),"--clear-groups","env","HOME="+str(home),"SV_IDP_HOME="+str(home),"SV_IDP_CERT_DIR="+str(cert),
            "SV_IDP_HOSTNAME_URL=https://"+HOST,"SV_IDP_HTTPS_PORT="+address+":443","bash",start,cwd="/")
    else: start_idp(repo,address,home,cert)   # leaves sv-idp running and home/env, as the product's script does
    cmd("bash","deploy/intranet/idp-realm.sh",cwd=repo,env=dict(os.environ,SV_IDP_USERS_ENV=str(home/"env-users"),SV_IDP_PORTAL_ORIGINS="https://portal.sv.lan",SV_REALM_CHECKER=str(repo/"tools/check_idp_realm_config.py")))
    kc=lambda *a,**k:docker("exec","-i","sv-idp","/opt/keycloak/bin/kcadm.sh",*a,**k)
    users={u["username"]:u["id"] for u in json.loads(kc("get","users","-r","saintvision","--fields","id,username"))}
    need(len(users)==2,"people")
    kc("update","users/"+users["trial.owner"],"-r","saintvision","-f","-",data='{"requiredActions":["CONFIGURE_TOTP"]}')
    kc("update","users/"+users["trial.other"],"-r","saintvision","-f","-",data='{"requiredActions":[]}')
    rid=json.loads(kc("get","realms/saintvision","--fields","id"))["id"]
    docker("exec","sv-idp","rm","-f","/opt/keycloak/.keycloak/kcadm.config")
    cid=docker("inspect","-f","{{.Id}}","sv-idp")
    kit=ROOT/"kit"; kit.mkdir(mode=0o700)
    for name in ("s0_portal.py","s2_loopback.py","s0_login.py"):
        (kit/name).write_bytes((HERE/name).read_bytes()); (kit/name).chmod(0o600)
    ca=ROOT/"login-ca.pem"; ca.write_bytes((at/"ca.pem").read_bytes()); ca.chmod(0o600)
    env=dict(l.split("=",1) for l in (home/"env").read_text().splitlines())
    values=dict(S0_LOGIN_HOST=HOST,S0_LOGIN_IPV4=address,S0_LOGIN_ID=cid,S0_LOGIN_PORT="8443",S0_DNS_SHA256=sha256(b"synthetic review of names").hexdigest(),IDP_ID=cid,
                S2_KIT=kit,S0_CA=ca,S0_CA_SHA256=pin(ca),S0_LEAF_SHA256=sha256(ssl.PEM_cert_to_DER_cert((cert/"server-chain.pem").read_text())).hexdigest())
    admin=dict(IDP_ID=cid,REALM="saintvision",REALM_ID=rid,OWNER_ID=users["trial.owner"],ADMIN=env["SV_IDP_ADMIN_USER"])
    def other_waiting(on):
        """Another person starts waiting for a phone, or stops. For the refusal only."""
        docker("exec","sv-idp","sh","-c",". /run/secrets/keycloak.env; export KC_CLI_PASSWORD=$KC_BOOTSTRAP_ADMIN_PASSWORD; K=/opt/keycloak/bin/kcadm.sh; C=/tmp/trial.config; $K config credentials --config $C --server http://localhost:8080 --realm master --user $KC_BOOTSTRAP_ADMIN_USERNAME >/dev/null 2>&1; $K update users/$1 --config $C -r saintvision -s \"requiredActions=$2\"; rm -f $C","sh",users["trial.other"],'["CONFIGURE_TOTP"]' if on else "[]")
    return values,admin,env["SV_IDP_ADMIN_PASSWORD"],other_waiting

