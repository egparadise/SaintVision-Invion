"""One disposable realm; no real credentials. Never read or print its observer secret."""
import json
import secrets
import subprocess
import tempfile
import time
from pathlib import Path
from urllib import request,parse,error
from observer_client import provision

with tempfile.TemporaryDirectory() as d:
    path=Path(d)
    pwd=secrets.token_hex(20)
    # Bootstrap only the synthetic realm. Admin secret stays on a disposable runner.
    realm="fixture"
    (path/"realm.json").write_text(json.dumps({"realm":realm,"enabled":True,
        "users":[{"username":"fixture-operator","firstName":"Fixture","lastName":"Operator","email":"fixture@example.invalid","emailVerified":True,"enabled":True,
            "credentials":[{"type":"password","value":pwd,"temporary":False}],
            "clientRoles":{"realm-management":["realm-admin"]}}]}))
    image="quay.io/keycloak/keycloak:26.4.7"
    name=subprocess.check_output(["docker","run","-d","-p","127.0.0.1::8080","-v",str(path/"realm.json")+":/opt/keycloak/data/import/fixture-realm.json:ro",image,"start-dev","--import-realm"],text=True).strip()
    try:
        port=subprocess.check_output(["docker","port",name,"8080"],text=True).strip().split(":")[-1]
        url="http://127.0.0.1:"+port
        for i in range(120):
            try:
                request.urlopen(url+"/realms/fixture/.well-known/openid-configuration",timeout=2).close()
                break
            except OSError:time.sleep(1)
        form=parse.urlencode(dict(grant_type="password",client_id="admin-cli",username="fixture-operator",password=pwd)).encode()
        token=json.load(request.urlopen(url+"/realms/fixture/protocol/openid-connect/token",data=form))["access_token"]
        def api(method,path,data=None):
            headers={"Authorization":"Bearer "+token,"Content-Type":"application/json"}
            try:
                with request.urlopen(request.Request(url+"/admin/realms/fixture/"+path,method=method,headers=headers,data=None if data is None else json.dumps(data).encode()),timeout=8) as r:
                    raw=r.read()
                    obj=json.loads(raw) if raw else None
                    if method=="GET" and isinstance(obj,dict) and obj.get("clientId")=="fixture-reader":
                        for k in ("protocol","enabled","publicClient","bearerOnly","serviceAccountsEnabled","standardFlowEnabled","directAccessGrantsEnabled","implicitFlowEnabled","fullScopeAllowed","clientAuthenticatorType","redirectUris","webOrigins","defaultClientScopes","optionalClientScopes"):
                            print("FIXTURE_SETTING",k,obj.get(k))
                        print("FIXTURE_ATTRIBUTE_KEYS",sorted(obj.get("attributes",{})))
                    return obj
            except error.HTTPError as e:
                raise ValueError("fixture Admin API returned "+str(e.code)) from None
        api("POST","client-scopes",dict(name="fixture-scope",protocol="openid-connect"))
        for _ in range(2):
            provision(api,"fixture-reader","fixture-scope","fixture-api",realm)
        print("KEYCLOAK_26_4_7_CREATE_AND_RECOMPARE_PASS")
    finally:
        subprocess.run(["docker","rm","-f",name],check=True,stdout=subprocess.DEVNULL)

