"""One isolated OIDC client. No realm import, human-user update or credential reset."""
import argparse
import getpass
import http.client
import json
import os
from pathlib import Path
import re
import socket
import ssl
import subprocess
import sys
import uuid
from urllib.parse import quote, urlencode


def need(value):
    if not value:raise ValueError("observer gate")


class Loopback(http.client.HTTPSConnection):
    def connect(self):
        sock=socket.create_connection(("127.0.0.1",self.port),self.timeout)
        self.sock=self._context.wrap_socket(sock,server_hostname=self.host)


def provision(api,client,scope,audience,realm):
    role="inv-node-observer"
    baseflags=dict(protocol="openid-connect",enabled=True,publicClient=False,bearerOnly=False,
        serviceAccountsEnabled=True,standardFlowEnabled=False,directAccessGrantsEnabled=False,
        implicitFlowEnabled=False,fullScopeAllowed=False,clientAuthenticatorType="client-secret",
        redirectUris=[],webOrigins=[],defaultClientScopes=[scope],optionalClientScopes=[])
    attrs={"access.token.lifespan":"300","client_credentials.use_refresh_token":"false",
           "use.refresh.tokens":"false","access.token.header.type.rfc9068":"true"}
    def mapper(name,kind,details):
        return dict(name=name,protocol="openid-connect",protocolMapper=kind,
                    config={"access.token.claim":"true","id.token.claim":"false","userinfo.token.claim":"false",**details})
    maps=[mapper(audience+"-audience","oidc-audience-mapper",{"included.client.audience":audience}),
          mapper("client-id","oidc-hardcoded-claim-mapper",{"claim.name":"client_id","claim.value":client,"jsonType.label":"String"}),
          mapper("service-role","oidc-usermodel-client-role-mapper",{"usermodel.clientRoleMapping.clientId":client,
            "claim.name":"inv_service_roles","jsonType.label":"String","multivalued":"true","userinfo.token.claim":"false"})]
    url="clients?clientId="+quote(client,safe="")
    existing=api("GET",url)
    fresh=not existing
    need(fresh)
    attempt_id=str(uuid.uuid4())
    if fresh:
        api("POST","clients",dict(id=attempt_id,clientId=client,**baseflags,attributes=attrs,protocolMappers=maps))
        existing=api("GET",url)
    need(len(existing)==1 and existing[0]["clientId"]==client and existing[0]["id"]==attempt_id)
    cid=quote(existing[0]["id"],safe="")
    path="clients/"+cid
    # Keycloak applies realm defaults when an empty optional-scope array is imported.
    # Explicitly remove those grants only while creating our own fresh client.
    if fresh:
        scopes=api("GET","client-scopes")
        approved=[s for s in scopes if s["name"]==scope]
        need(len(approved)==1 and approved[0]["protocol"]=="openid-connect")
        for category in ("default-client-scopes","optional-client-scopes"):
            route=path+"/"+category
            items=api("GET",route)
            for item in items:
                if category=="optional-client-scopes" or item["name"]!=scope:
                    api("DELETE",route+"/"+quote(item["id"],safe=""))
            if category=="default-client-scopes" and not any(s["name"]==scope for s in items):
                api("PUT",route+"/"+quote(approved[0]["id"],safe=""))
    rep=api("GET",path)
    for key,category in (("defaultClientScopes","default-client-scopes"),("optionalClientScopes","optional-client-scopes")):
        rep[key]=sorted(s["name"] for s in api("GET",path+"/"+category))
    need(all(rep.get(k)==v for k,v in baseflags.items()))
    actual=dict(rep["attributes"])
    # Keycloak 26.4.7 stamps a creation time and serializes these server defaults.
    stamp=actual.pop("client.secret.creation.time",None)
    if stamp is not None:need(isinstance(stamp,str) and re.fullmatch("[0-9]{1,12}",stamp))
    for k,v in {"realm_client":"false","backchannel.logout.session.required":"true","backchannel.logout.revoke.offline.tokens":"false"}.items():
        if k in actual:need(actual.pop(k)==v)
    need(actual==attrs)
    def normal(m):
        return {k:v for k,v in m.items() if k not in ("id","consentRequired") or k=="consentRequired" and v}
    need(sorted(map(normal,rep["protocolMappers"]),key=lambda v:v["name"])==sorted(maps,key=lambda v:v["name"]))
    if fresh: api("POST",path+"/roles",{"name":role})
    roles=api("GET",path+"/roles")
    need(len(roles)==1 and roles[0]["name"]==role and not roles[0]["composite"])
    user=api("GET",path+"/service-account-user")
    need(user.get("serviceAccountClientId",client)==client and user.get("username")=="service-account-"+client)
    need(api("GET",path+"/service-account-user")["id"]==user["id"])
    binding="users/"+quote(user["id"],safe="")+"/role-mappings/clients/"+cid
    if fresh:
        api("POST",binding,[roles[0]])
        api("POST",path+"/scope-mappings/clients/"+cid,[roles[0]])
    for route in (binding,path+"/scope-mappings/clients/"+cid):
        found=api("GET",route)
        need([r["id"] for r in found]==[roles[0]["id"]])
    mappings=api("GET","users/"+quote(user["id"],safe="")+"/role-mappings")
    need(set(mappings.get("clientMappings",{}))=={client})
    need(all(r["name"]=="default-roles-"+realm.lower() for r in mappings.get("realmMappings",[])))
    admin=api("GET","clients?clientId=realm-management")
    need(len(admin)==1 and admin[0]["clientId"]=="realm-management")
    need(api("GET","users/"+quote(user["id"],safe="")+"/role-mappings/clients/"+quote(admin[0]["id"],safe="")+"/composite")==[])
    return path


def main():
    p=argparse.ArgumentParser()
    for key in ("realm","client","scope","audience","hostname","ca","output","reader-sid"):p.add_argument("--"+key,required=True)
    a=p.parse_args()
    need(os.name=="nt" and sys.stdin.isatty() and all(re.fullmatch("[a-zA-Z0-9._-]+",s) for s in (a.realm,a.client,a.scope,a.audience,a.hostname)))
    need(a.client not in (a.audience,"sv-portal","admin-cli","account","realm-management","security-admin-console","broker"))
    dest=Path(a.output).resolve()
    subprocess.run(["powershell.exe","-NoProfile","-File",str(Path(__file__).with_name("secret-dir.ps1")),str(dest.parent),a.reader_sid],check=True)
    need(not dest.exists())
    tls=ssl.create_default_context(cafile=a.ca)
    # Only the administrator of this isolated copy. No shell, cache, redirect or transcript.
    username=input("Isolated copy administrator: ")
    password=getpass.getpass("Isolated copy password: ")
    conn=Loopback(a.hostname,9443,timeout=8,context=tls)
    try:
        conn.request("POST","/realms/"+a.realm+"/protocol/openid-connect/token",
                     urlencode(dict(grant_type="password",client_id="admin-cli",username=username,password=password)),
                     {"Content-Type":"application/x-www-form-urlencoded"})
        response=conn.getresponse()
        need(response.status==200)
        auth=json.loads(response.read())["access_token"]
        need(isinstance(auth,str) and auth)
    finally:
        del password
        conn.close()
    def api(method,path,payload=None):
        conn=Loopback(a.hostname,9443,timeout=8,context=tls)
        try:
            conn.request(method,"/admin/realms/"+a.realm+"/"+path,
                None if payload is None else json.dumps(payload),{"Authorization":"Bearer "+auth,"Content-Type":"application/json"})
            res=conn.getresponse()
            need(res.status in (200,201,204))
            body=res.read()
            return json.loads(body) if body else None
        finally:conn.close()
    path=provision(api,a.client,a.scope,a.audience,a.realm)
    secret=api("GET",path+"/client-secret")
    need(secret["type"]=="secret" and isinstance(secret["value"],str) and secret["value"])
    with dest.open("xb") as f:
        f.write(secret["value"].encode())
        f.flush()
        os.fsync(f.fileno())
    print("OBSERVER_STAGED")
if __name__=="__main__":
    try:main()
    except Exception:sys.exit("OBSERVER_REFUSED: discard candidate if partially staged")

