import os,sys,subprocess,json,ssl,time,socket,http.client,zipfile,traceback
from pathlib import Path
import portal_stage as st
from portal_bundle import sha
import portal_pc5

def run(*args):
    return subprocess.check_output([str(x) for x in args],stderr=subprocess.DEVNULL,timeout=45)

def dump(p,x):
    p.write_text(json.dumps(x))
    return sha(p.read_bytes())

def trial():
    assert os.environ['TRIAL']=='yes' and os.geteuid()==0
    rev=os.environ['REV']
    live=Path('/etc/nginx/conf.d')
    assert not list(live.iterdir())
    work=Path('/opt/sv-gateway-trial')
    work.mkdir()
    os.environ.update(INV_GATEWAY_MANAGER='systemd:nginx.service',INV_GATEWAY_IPV4='127.0.0.1',PORTAL_DECISION='APPROVED-PC5-ONLY')
    # Two isolated endpoints; no external routes in the second namespace.
    pc3,pc5="192.168.254.241","192.168.254.242"
    run("ip","netns","add","trial5")
    run("ip","link","add","sv3","type","veth","peer","name","sv5")
    run("ip","link","set","sv5","netns","trial5")
    run("ip","addr","add",pc3+"/30","dev","sv3")
    run("ip","link","set","sv3","up")
    run("ip","-n","trial5","addr","add",pc5+"/30","dev","sv5")
    run("ip","-n","trial5","link","set","sv5","up")
    run("ip","-n","trial5","link","set","lo","up")
    origin='https://field.test'
    issuer='https://idp.test:8443/realms/saintvision'
    liveca=Path(sys.argv[1])
    def oidc(endpoint):
        return json.loads(run("curl","-fsS","--cacert",liveca,issuer+endpoint))
    discovery=oidc('/.well-known/openid-configuration')
    public=oidc('/protocol/openid-connect/certs')
    ca=work/'ca.pem'
    key=work/'key.pem'
    run('openssl','req','-x509','-newkey','rsa:2048','-nodes','-keyout',key,'-out',ca,
        '-days','1','-subj','/CN=field.test','-addext','subjectAltName=DNS:field.test,DNS:login.test,DNS:api.test')
    with Path('/etc/hosts').open('a') as f:
        f.write('\n'+pc3+' field.test login.test api.test\n')
    Path('/usr/share/nginx/portal-assets').symlink_to(live/'portal-assets')
    base=Path('deploy/release/nginx/nginx.conf').read_text()
    Path('/etc/nginx/nginx.conf').write_text('user www-data;\npid /run/nginx.pid;\n'+base)
    hdr=f'listen 443 ssl; ssl_certificate {ca}; ssl_certificate_key {key};'
    (live/'cp-gateway.conf').write_text(f"""
    server {{ {hdr} server_name login.test;
      location / {{ proxy_pass https://127.0.0.1:8443/realms/saintvision/.well-known/openid-configuration;
      proxy_set_header Host idp.test:8443; proxy_ssl_verify on; proxy_ssl_trusted_certificate {liveca};
      proxy_ssl_server_name on; proxy_ssl_name idp.test; }} }}
    server {{ {hdr} server_name api.test; location / {{ proxy_pass http://127.0.0.1:8080/readyz; }} }}
    """)
    (live/'default-gateway.conf').write_text('server { '+hdr.replace('443 ssl','443 ssl default_server')+' server_name _; return 444; }')
    run('systemctl','enable','nginx')
    run('systemctl','restart','nginx')
    ctx=ssl.create_default_context(cafile=ca)
    def fetch(host,url='/',source=None):
        c=http.client.HTTPSConnection(host+'.test',443,timeout=3,context=ctx,source_address=source)
        c.request("GET",url)
        r=c.getresponse()
        data=r.read()
        c.close()
        return r.status,data
    def unchanged():
        for host in ['login','api']:
            code,data=fetch(host)
            assert code==200
            if host=="login":
                assert json.loads(data)==discovery
            else:
                assert json.loads(data)["scope"]=="authenticated-control-api"
    unchanged()
    print("baseline OK",flush=True)
    trust=dict(issuer=issuer,expiresAt=int(time.time())+7200,keys=public["keys"])
    service=work/"service"
    service.mkdir()
    api_hash=dump(service/'api.json',dict(identity=dict(issuer=issuer,audience="sv-api",client_ids=["sv-portal"],
        jwks_file="/run/saintvision/jwks.json"),workspace={"nodeId":"trial"},business=True,
        allowedOrigins=[origin],approvalLogin=dict(portalOrigin=origin)))
    dump(service/'jwks.json',trust)
    dump(service/'readyz',dict(status="ready"))
    run('docker','run','-d','--name','saintvision-control-plane','--label','org.opencontainers.image.revision='+rev,
        '-v',str(service)+':/run/saintvision:ro','-w','/run/saintvision','--network','none',
        'python:3.12-slim','sleep','300')
    def prepare(tag,bad=False):
        folder=work/tag
        folder.mkdir(mode=0o700)
        for client,path in [('sv-portal','/callback'),('sv-approval','/approval-callback')]:
            dump(folder/(client+'.json'),dict(clientId=client,redirectUris=[origin+path],webOrigins=[origin],
             attributes={'pkce.code.challenge.method':'S256'},publicClient=True,standardFlowEnabled=True,enabled=client=='sv-portal'))
        dump(folder/'discovery.json',discovery)
        dump(folder/'live-jwks.json',trust)
        dist=Path("apps/web/dist")
        files={p.relative_to(dist).as_posix():p.read_bytes() for p in dist.rglob("*") if p.is_file()}
        files["index.html"]+=b"<!--"+tag.encode()+b"-->"
        with zipfile.ZipFile(folder/'1.zip','w') as z:
            for k,v in files.items():z.writestr(k,v)
        raw=(folder/'1.zip').read_bytes()
        web=dump(folder/'web.json',dict(schemaVersion='1.0.0',runId=1,runAttempt=1,artifactId=1,
            workflow='frontend.yml',codeSHA=rev,artifactName='saintvision-web-dist',zipFile='1.zip',
            zipSHA256=sha(raw),zipBytes=len(raw),files={k:sha(v) for k,v in files.items()},fileCount=len(files)))
        pin=dump(folder/'site.json',dict(revision=rev,apiHash=api_hash,webHash=web,origin=origin,pc5=pc5,
            pc3='127.0.0.1',manager='systemd:nginx.service',live=str(live),approvalEnabled=False,
            cert=str(ca),key=str(work/'missing.pem' if bad else key),ca=str(ca),
            portalLeafSHA256=sha(ssl.PEM_cert_to_DER_cert(ca.read_text()))))
        st.main('check',str(folder),pin)
        def act(action):
            os.environ['RECORD_SHA']=sha((folder/'stage/record.json').read_bytes())
            st.main(action,str(folder),pin)
            time.sleep(1)
            unchanged()
        def verify():
            doc=folder/'stage/pc5.json'
            probe=Path(__file__).with_name("portal_pc5.py")
            run("ip","netns","exec","trial5","python3",probe,doc,sha(doc.read_bytes()),ca)
            print("verified from client namespace",flush=True)
            assert fetch("field","/",("127.0.0.1",0))[0]==403
        return act,verify
    before=st.gate._tree_digest(live)
    broken,_=prepare("broken",True)
    try:broken("apply")
    except subprocess.CalledProcessError as e:
        assert e.cmd[-1]=="-t"
    else:raise AssertionError
    time.sleep(1)
    unchanged()
    assert before==st.gate._tree_digest(live)
    print("failed validation restored both vhosts",flush=True)
    first,check1=prepare("first")
    first("apply")
    check1()
    second,check2=prepare("second")
    second("apply")
    check2()
    second("rollback")
    check1()
    first("rollback")
    assert before==st.gate._tree_digest(live)
    try:fetch('field')
    except http.client.RemoteDisconnected:pass
    else:raise AssertionError
    print("install replace rollback absence OK",flush=True)

try:
    trial()
except Exception as exc:
    print(type(exc).__name__,[(Path(f.filename).name,f.lineno) for f in traceback.extract_tb(exc.__traceback__)])
    if isinstance(exc,st.gate.ApplyError):
        print(str(exc).split(":")[0])
    if isinstance(exc,subprocess.CalledProcessError):
        print(exc.cmd[0],exc.returncode)
    sys.exit(1)
