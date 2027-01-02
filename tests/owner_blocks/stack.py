"""Use disposable Compose services and a local HTTPS metadata fixture."""
from linux import *
import functools,http.server,threading,ssl
from cryptography.hazmat.primitives.asymmetric import rsa
from jwt.algorithms import RSAAlgorithm
import render_portal_idp_config as portal
base=Path("/root/trial-stack")
base.mkdir()
os.environ["REPO"]=str(base)
script=base/"docker-compose.prod.yml"
env=base/"trial.env"
env.write_text("INV_RELEASE_COMPOSE_PROJECT=trialstack\n")
app=base/"run"
app.mkdir(mode=0o755)
app.chmod(0o755)
workers=["control-plane","worker","observer"]
names=["saintvision-"+n for n in workers]
pg="saintvision-postgres"
prior=set(run("docker","ps","-a","--format","{{.Names}}").split())
assert prior.isdisjoint(names+[pg])
script.write_text("""services:
  postgres:
    image: postgres:16
    container_name: saintvision-postgres
    network_mode: none
    environment:
      POSTGRES_HOST_AUTH_METHOD: trust
      POSTGRES_DB: saintvision
"""+"".join(f"""  {name}:
    image: probe-server:trial
    container_name: saintvision-{name}
    network_mode: none
    command: ["sleep", "900"]
    volumes: ["{app}:/run/saintvision:ro"]
""" for name in workers))
def compose(*args):
    return run("docker","compose","-p","trialstack","-f",script,*args)
def db(statement):
    return run("docker","exec",pg,"psql","-U","postgres","-d","saintvision","-v","ON_ERROR_STOP=1","-c",statement)
def statuses():
    return run("docker","inspect","-f","{{.State.Status}}",*names).split()
def stop():
    for _ in range(60):
        try:
            if run("docker","exec",pg,"cat","/proc/1/comm")!="postgres":
                time.sleep(1)
                continue
            db("select 1")
            break
        except sp.CalledProcessError:time.sleep(1)
    else:raise ValueError("postgres")
    db("""create schema inv; create table inv.resource_leases(released_at timestamp);
    create table inv.execution_deliveries(phase text); create table inv.runs(state text);
    create table public.alembic_version(version_num text); insert into public.alembic_version values ('wrong')""")
    args=dict(ENV_FILE=env,CONFIRMED="YES")
    block("136a",args,bad=True)
    db("update public.alembic_version set version_num='0091_single_operator_approval'; insert into inv.runs values ('pending')")
    block("136a",args,bad=True)
    assert statuses()==["running"]*3
    db("update inv.runs set state='succeeded'")
    block("136a",dict(args,CONFIRMED="NO"),bad=True)
    assert statuses()==["running"]*3
    block("136a",args,"FOUNDING_STOP_DONE")
    assert statuses()==["exited"]*3
    compose("start",*workers)
    assert statuses()==["running"]*3
    ok("136a")
def screen():
    cert=base/"public.pem"
    key=base/"server.key"
    run("openssl","req","-x509","-nodes","-newkey","rsa:2048","-days","1","-subj","/CN=localhost",
        "-addext","subjectAltName=IP:127.0.0.1","-keyout",key,"-out",cert)
    root=base/"www"
    realm=root/"realms"/"trial"
    (realm/".well-known").mkdir(parents=True)
    (realm/"protocol/openid-connect").mkdir(parents=True)
    srv=http.server.ThreadingHTTPServer(("127.0.0.1",0),functools.partial(http.server.SimpleHTTPRequestHandler,directory=str(root)))
    ctx=ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    ctx.load_cert_chain(cert,key)
    srv.socket=ctx.wrap_socket(srv.socket,server_side=True)
    issuer="https://127.0.0.1:"+str(srv.server_port)+"/realms/trial"
    put(realm/".well-known/openid-configuration",dict(issuer=issuer,**{k:issuer+s for k,s in portal.PORTAL_ENDPOINTS.items()}))
    pub=rsa.generate_private_key(public_exponent=65537,key_size=2048).public_key()
    jwk=dict(json.loads(RSAAlgorithm.to_jwk(pub)),kid="fixture",alg="RS256",use="sig")
    published=realm/"protocol/openid-connect/certs"
    put(published,dict(keys=[dict(jwk,kid="wrong")]))
    site="https://127.0.0.1:18443"
    api=put(app/"api.json",dict(business=True,identity=dict(issuer=issuer,audience="sv-api",client_ids=["sv-portal"],jwks_file="/run/saintvision/expected.json"),approvalLogin=dict(portalOrigin=site),allowedOrigins=[site]))
    put(app/"expected.json",dict(issuer=issuer,expiresAt=int(time.time())+7200,keys=[jwk]))
    for f in app.iterdir():f.chmod(0o644)
    (base/"tools").symlink_to("/opt/saintvision/repo/tools")
    threading.Thread(target=srv.serve_forever,daemon=True).start()
    try:
        out=base/"out"
        args=dict(ISSUER=issuer,LOGIN_CA=cert,DIR=app,API_SHA=api,OUT=out)
        block("199b",dict(args,OUT=base/"stale"),bad=True)
        assert (base/"stale/live.json").exists() and not (base/"stale/public/auth-config.js").exists()
        put(published,dict(keys=[jwk]))
        block("199b",dict(args,API_SHA="0"*64,OUT=base/"bad"),bad=True)
        assert not (base/"bad/expected.json").exists()
        block("199b",args,"auth-config.js")
        config=out/"public/auth-config.js"
        saved=config.read_bytes()
        assert issuer.encode() in saved
        block("199b",args,bad=True)
        assert saved==config.read_bytes()
        ok("199b")
    finally:srv.shutdown();srv.server_close()
try:
    compose("up","-d")
    stop()
    screen()
finally:
    compose("down","--volumes")
    assert set(run("docker","ps","-a","--format","{{.Names}}").split())==prior
