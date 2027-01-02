"""Run the rollback paste against a synthetic realm, on a network-less hosted server."""
from linux import *
import pexpect,shlex
image="quay.io/keycloak/keycloak@sha256:4ee8200b0fd00de0e3743b48220f4feadbdb52deb29730ed804f9364bc2be23f"
os.environ.update(KC_BOOTSTRAP_ADMIN_USERNAME="fixture",KC_BOOTSTRAP_ADMIN_PASSWORD=secrets.token_hex(26))
cid=run("docker","run","--network=none","--rm","-d","-e","KC_BOOTSTRAP_ADMIN_USERNAME","-e","KC_BOOTSTRAP_ADMIN_PASSWORD",image,"start-dev")
def kc(*args,data=None):
    return run("docker","exec","-i",cid,"/opt/keycloak/bin/kcadm.sh",*args,input=json.dumps(data).encode() if data else b"")
try:
    for _ in range(36):
        try:
            kc("config","credentials","--server","http://localhost:8080","--realm","master","--user","fixture","--password",os.environ["KC_BOOTSTRAP_ADMIN_PASSWORD"])
            break
        except sp.CalledProcessError:time.sleep(2)
    else:raise RuntimeError("test server unavailable")
    realm="sample"
    kc("create","realms","-s","realm="+realm,"-s","enabled=true")
    rid=json.loads(kc("get","realms/"+realm))["id"]
    kit=Path("/root/kit")
    sys.path.insert(0,str(kit))
    import s2_loopback as app
    portal=dict(clientId=app.PORTAL,protocol="openid-connect",publicClient=True,standardFlowEnabled=True,enabled=True,
                attributes={"pkce.code.challenge.method":"S256"},redirectUris=[app.OLD+"/callback"],webOrigins=[app.OLD])
    kc("create","clients","-r",realm,"-f","-",data=portal)
    approval=dict(portal,clientId=app.APPROVAL,enabled=False,redirectUris=[app.ORIGIN+"/approval-callback"],webOrigins=[app.ORIGIN])
    kc("create","clients","-r",realm,"-f","-",data=approval)
    def read(path,*args):return json.loads(kc("get",path,"-r",realm,*args))
    def update(path,row):kc("update",path,"-r",realm,"-n","-f","-",data=row)
    uid=str(uuid.uuid4())
    key=[realm,app.ORIGIN,uid,cid,rid]
    aid=app.get_client(read,app.APPROVAL)["id"]
    private=Path("/root/prior")
    backup=Path("/root/saved")
    private.mkdir()
    backup.mkdir()
    put(private/"before",dict(key=key))
    put(private/"client",aid)
    def current():return app.normalized(app.subset(app.get_client(read,app.PORTAL)))
    original=current()
    app.apply("register",read,update,backup/"portal-before.json",scope=key,approval_id=aid)
    changed=current()
    assert original!=changed
    os.environ.update(REALM=realm,ORIGIN=app.ORIGIN,IDP_ID=cid,REALM_ID=rid,OWNER_ID=uid,PRIVATE=str(private),S2_RECORD=str(backup))
    test=Path("/root/rollback.sh")
    test.write_text(B["T0"][0]+'\ns2_checked() { "$PYTHON_BIN" -I -B /root/kit/s2_loopback.py "$1"; }\n'+B["200c"][0])
    def attempt(accept):
        term=pexpect.spawn("/bin/bash",[str(test)],encoding="utf8",timeout=150)
        term.expect(r"번호 (\d{4}): ")
        term.sendline(("sv-portal " if accept else "wrong ")+term.match[1])
        term.expect("OK rollback" if accept else "실행하지 않았습니다")
        term.expect(pexpect.EOF)
        term.close()
        assert term.exitstatus==(0 if accept else 2)
    attempt(False)
    assert current()==changed
    attempt(True)
    assert current()==original
    ok("200c")
finally:
    run("docker","rm","-f",cid)
