"""Synthetic H2 pair with direct TLS and a second loopback binding, only in the disposable job."""
import json,os,secrets,threading,time
from http.server import BaseHTTPRequestHandler,ThreadingHTTPServer
from continuity import require
from job_channels import hosted

IMAGE="quay.io/keycloak/keycloak@sha256:d6fa62cdbf02f731d58ecc23d26dc90d3696a7bd839d6452189ad19b454bb165"
LEGACY="quay.io/keycloak/keycloak@sha256:4ee8200b0fd00de0e3743b48220f4feadbdb52deb29730ed804f9364bc2be23f"
VOL="continuous-h2"
OLD="continuous-old-login"

class Portal(BaseHTTPRequestHandler):
    def do_GET(self):
        if self.path!="/index.html":
            self.send_error(404)
            return
        raw=b"<!doctype html><title>Disposable portal fixture</title>"
        self.send_response(200)
        self.send_header("Content-Type","text/html")
        self.send_header("Content-Length",str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)
    def log_message(self,*a):pass

def start(c,repo,address,home,cert):
    hosted()
    from s0_fixture import HOST,ROOT,cmd,docker
    require(address==docker("network","inspect","-f","{{(index .IPAM.Config 0).Gateway}}","trial-private"),"trial gateway")
    # The pinned product supplies the realm setup. The source image depends on the selected trial.
    require(IMAGE in (repo/"deploy/intranet/idp-up.sh").read_text(),"product login image")
    image=LEGACY if c["login_upgrade"] else IMAGE
    store=home/"public.jks"
    require(not os.path.lexists(store),"existing store")
    cmd("keytool","-importcert","-noprompt","-storetype","JKS","-keystore",store,"-storepass","public-only","-alias","trial-root","-file",ROOT/"ca/ca.pem")
    store.chmod(0o444)
    require(VOL not in docker("volume","ls","-q").splitlines(),"volume reuse")
    def private(file,body):
        with file.open("x") as f:
            os.fchmod(f.fileno(),0o400)
            f.write(body)
            os.fchown(f.fileno(),1000,0)
    password=secrets.token_hex(32)
    private(home/"env","SV_IDP_ADMIN_USER=trial-admin\nSV_IDP_ADMIN_PASSWORD="+password+"\n")
    private(home/"keycloak.env","KC_BOOTSTRAP_ADMIN_USERNAME=trial-admin\nKC_BOOTSTRAP_ADMIN_PASSWORD="+password+"\n")
    docker("volume","create",VOL)
    dest=VOL+":/opt/keycloak/data"
    docker("run","--rm","--network","none","--user","0","-v",dest,"--entrypoint","/bin/sh",image,"-ec","chown 1000:0 /opt/keycloak/data")
    for name in (OLD,"sv-idp"):
        temporary=c["login_upgrade"] and name=="sv-idp"
        opts=["--rm"] if temporary else ["--restart","unless-stopped"]
        cid=docker("run","-d",*opts,"--name",name,
            "--add-host",HOST+":127.0.0.1","-v",str(store)+":/run/public.jks:ro",
            "-p",address+":443:8443","-p","127.0.0.1:8443:8443","-v",dest,
            "-v",str(cert)+":/run/certs:ro","-v",str(home/"keycloak.env")+":/run/secrets/keycloak.env:ro",
            "-e","KC_DB=dev-file","-e","KC_HEALTH_ENABLED=true","--entrypoint","/bin/bash",image,"-ec",
            "set -a; . /run/secrets/keycloak.env; set +a; exec /opt/keycloak/bin/kc.sh start --hostname=https://"+HOST+
            " --hostname-strict=true --http-enabled=false --https-certificate-file=/run/certs/server-chain.pem --https-certificate-key-file=/run/certs/server-key.pem")
        issuer="https://"+HOST+"/realms/master"
        endpoints=[[address,443],["127.0.0.1",8443]]
        for _ in range(120):
            try:
                seen=[json.loads(cmd("curl","-fsS","--noproxy","*","--max-time","3","--cacert",ROOT/"ca/ca.pem",
                    "--connect-to",f"{HOST}:443:{ip}:{port}",issuer+"/.well-known/openid-configuration"))["issuer"] for ip,port in endpoints]
            except Exception:
                time.sleep(1)
                continue
            require(seen==[issuer,issuer],"unexpected issuer")
            break
        else:raise RuntimeError("H2 not ready")
        docker("exec",cid,"test","-s","/opt/keycloak/data/h2/keycloakdb.mv.db")
        if name==OLD:docker("stop","-t","60",cid)
    require(set(docker("ps","-a","--filter","volume="+VOL,"--format","{{.Names}}").splitlines())=={OLD,"sv-idp"} and
            docker("inspect","-f","{{.State.Status}}",OLD)=="exited","cold pair")
    server=ThreadingHTTPServer(("127.0.0.1",0),Portal)
    threading.Thread(target=server.serve_forever,daemon=True).start()
    c["portal_fixture"]=server
    c["h2"]=dict(volume=VOL,old=OLD,tls_mount="/run/certs",cert_file="server-chain.pem",key_file="server-key.pem",
                 endpoints=endpoints,portal=f"http://127.0.0.1:{server.server_port}/index.html")
    print("TRIAL_H2_TWO_BINDINGS_STATIC_PORTAL",flush=True)

def old_source(c,login,address):
    """Finish seeding before S0. Only the disposable bootstrap process is ephemeral."""
    hosted()
    from s0_fixture import HOST,ROOT,cmd,docker
    values,admin=login[:2]
    before=values["IDP_ID"]
    require(c["login_upgrade"] is True and before==values["S0_LOGIN_ID"]==admin["IDP_ID"]
            and docker("inspect","-f","{{.Id}} {{.Config.Image}} {{.HostConfig.AutoRemove}}","sv-idp")==before+" "+LEGACY+" true","bootstrap identity")
    docker("stop","-t","60",before)
    for _ in range(30):
        if before not in docker("ps","-aq","--no-trunc").splitlines():break
        time.sleep(1)
    else:raise TimeoutError("bootstrap disposal")
    cid=docker("run","-d","--restart","unless-stopped","--name","sv-idp",
        "-p",address+":443:8443","-p","127.0.0.1:8443:8443","-v",VOL+":/opt/keycloak/data",
        "-v","/srv/trial-idp/cert:/run/certs:ro","-e","KC_DB=dev-file","-e","KC_HEALTH_ENABLED=true",
        LEGACY,"start","--hostname=https://"+HOST,"--hostname-strict=true","--http-enabled=false","--cache=local",
        "--https-certificate-file=/run/certs/server-chain.pem","--https-certificate-key-file=/run/certs/server-key.pem")
    for _ in range(120):
        try:
            for ip,port in c["h2"]["endpoints"]:
                payload=cmd("curl","-fsS","--noproxy","*","--max-time","3","--cacert",ROOT/"ca/ca.pem",
                    "--connect-to",f"{HOST}:443:{ip}:{port}","https://"+HOST+"/realms/saintvision/protocol/openid-connect/certs")
                require(json.loads(payload)["keys"],"old realm keys")
        except Exception:
            time.sleep(1)
            continue
        break
    else:raise TimeoutError("legacy H2 startup")
    require("26.4.7" in docker("exec",cid,"/opt/keycloak/bin/kc.sh","--version"),"legacy release")
    admin["IDP_ID"]=values["IDP_ID"]=values["S0_LOGIN_ID"]=cid
