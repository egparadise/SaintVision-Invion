"""Disposable runner only. Artifacts contain exclusively this script's synthetic realm."""
import hashlib,json,os,shutil,subprocess,sys,time,zipfile
from pathlib import Path
from urllib import request,parse,error
stage=sys.argv[1]
if os.getenv("GITHUB_ACTIONS")!="true" or stage not in ("source","target","reverse"):raise SystemExit(2)
root=Path.cwd();kc=root/"keycloak-26.4.7"; exchange=root/"transfer";exchange.mkdir(exist_ok=True)
bundle=exchange/"fixture.mv.db";db=kc/"data/h2/keycloakdb.mv.db";state=exchange/"evidence.json"
def sha(p):return hashlib.sha256(p.read_bytes()).hexdigest()
if stage!="source":
    proof=json.loads(state.read_text())
    assert proof["stage"]==("source" if stage=="target" else "target") and sha(bundle)==proof["database"]
    db.parent.mkdir(parents=True,exist_ok=True);shutil.copyfile(bundle,db)
else:proof={}
subprocess.run(["javac","RehearsalStop.java"],check=True)
(root/"agent.mf").write_text("Premain-Class: RehearsalStop\n\n")
subprocess.run(["jar","cfm","stop.jar","agent.mf","RehearsalStop.class"],check=True)
port="18080";base="http://127.0.0.1:"+port
# Fixed, disposable fixture inputs accepted only on the runner's loopback listener.
env=os.environ.copy()
env.update(KC_BOOTSTRAP_ADMIN_USERNAME="fixture-admin",KC_BOOTSTRAP_ADMIN_PASSWORD="fixture-only",
           JAVA_OPTS_APPEND="-javaagent:"+str(root/"stop.jar")+"="+str(root/"stop.marker"))
cmd=kc/"bin"/("kc.bat" if os.name=="nt" else "kc.sh")
if os.name!="nt":cmd.chmod(0o755)
proc=subprocess.Popen([str(cmd),"start-dev","--http-host=127.0.0.1","--http-port="+port,"--hostname="+base],env=env,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
def api(path,method="GET",body=None,auth=None,form=False):
    h={"Content-Type":"application/x-www-form-urlencoded" if form else "application/json"}
    if auth:h["Authorization"]="Bearer "+auth
    data=None if body is None else (parse.urlencode(body) if form else json.dumps(body)).encode()
    with request.urlopen(request.Request(base+path,data=data,method=method,headers=h),timeout=5) as resp:
        raw=resp.read();return json.loads(raw) if raw else None
def token(realm,user,pwd):
    return api("/realms/"+realm+"/protocol/openid-connect/token","POST",dict(grant_type="password",client_id="admin-cli",username=user,password=pwd),form=True)["access_token"]
def add(user,pwd):
    api("/admin/realms/trial/users","POST",dict(enabled=True,username=user,firstName="Test",lastName="Only",email=user+"@example.invalid",emailVerified=True,credentials=[dict(type="password",value=pwd,temporary=False)]),admin)
def uid(user):
    return api("/admin/realms/trial/users?exact=true&username="+user,auth=admin)[0]["id"]
try:
    for _ in range(150):
        if proc.poll() is not None:raise RuntimeError("fixture stopped")
        try:api("/realms/master/.well-known/openid-configuration");break
        except OSError:time.sleep(1)
    admin=token("master","fixture-admin","fixture-only")
    if stage=="source":
        api("/admin/realms","POST",dict(realm="trial",enabled=True),admin);add("before","fixture-before")
        proof["before"]=uid("before")
    if stage=="source":
        import importlib.util
        from prepare_counts import prepare
        (root/"baseline/site.json").write_text(json.dumps({"realm":"trial"}))
        prepare(root/"baseline",root/"count-only")
        spec=importlib.util.spec_from_file_location("isolated_counts",root/"count-only/restore.py")
        module=importlib.util.module_from_spec(spec);spec.loader.exec_module(module)
        r=module.count_api(base,"fixture-admin","fixture-only",int(time.time()*1000))
        assert r["trial"][0]==1 and r["trial"][3]>0 and r["master"][0]==0
        print("REAL_IDP_COUNT_AND_TEMP_ADMIN_CORRECTION_PASS")
    assert uid("before")==proof["before"]
    assert api("/realms/trial/.well-known/openid-configuration")["issuer"]==base+"/realms/trial"
    keys=hashlib.sha256(json.dumps(api("/realms/trial/protocol/openid-connect/certs"),sort_keys=True).encode()).hexdigest()
    if stage=="source":proof["keys"]=keys
    assert keys==proof["keys"]
    if stage!="reverse":assert token("trial","before","fixture-before")
    if stage=="target":
        add("after","fixture-after");proof["after"]=uid("after")
        api("/admin/realms/trial/users/"+uid("before")+"/reset-password","PUT",dict(type="password",temporary=False,value="fixture-changed"),admin)
    if stage=="reverse":
        assert proof["after"]==uid("after") and token("trial","after","fixture-after") and token("trial","before","fixture-changed")
        try:token("trial","before","fixture-before")
        except error.HTTPError as e:assert e.code in (400,401) and json.load(e)["error"]=="invalid_grant"
        else:raise ValueError("previous credential accepted")
finally:
    (root/"stop.marker").touch()
    if proc.wait(timeout=90)!=0:raise RuntimeError("unclean stop")
if stage!="reverse":
    shutil.copyfile(db,bundle);proof.update(stage=stage,database=sha(db))
    assert sha(bundle)==proof["database"]
    state.write_text(json.dumps(proof))
print("SYNTHETIC_CLOSED_COPY_AND_LOGIN_VERIFIED",stage)

