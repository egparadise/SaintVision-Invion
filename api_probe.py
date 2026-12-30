"""Readiness, negative control and a protected GET; print only the transaction receipt."""
import hashlib,json,ssl,subprocess,sys
from pathlib import Path
from urllib import error,request,parse

class NoRedirect(request.HTTPRedirectHandler):
    def redirect_request(self,*args):return None

def probe(c,side):
    def origin(url):
        u=parse.urlsplit(url)
        if u.username or u.password or u.fragment or u.scheme not in ("https","http"):raise ValueError()
        if u.scheme=="http" and u.hostname not in ("127.0.0.1","::1"):raise ValueError()
        return u.scheme,u.hostname,u.port
    origin(c["ready"])
    if origin(c["protected"])!=origin(c["api_origin"]):raise ValueError()
    client=request.build_opener(request.ProxyHandler({}),NoRedirect(),request.HTTPSHandler(context=ssl.create_default_context(cafile=c.get("ca"))))
    with client.open(c["ready"],timeout=4) as r:
        if r.status!=200:raise ValueError()
    try:client.open(c["protected"],timeout=4).close()
    except error.HTTPError as e:
        if e.code not in (401,403):raise ValueError()
    else:raise ValueError()
    token=subprocess.check_output(c["approved_token_command"],stderr=subprocess.DEVNULL,timeout=4).decode().strip()
    if not token or any(x.isspace() for x in token):raise ValueError()
    with client.open(request.Request(c["protected"],headers={"Authorization":"Bearer "+token}),timeout=4) as r:
        if r.status!=200:raise ValueError()
        data=json.load(r)
    for key in c["json_path"]:data=data[key]
    if data!=c["expected"]:raise ValueError()
    digest=hashlib.sha256(Path(c["public_bundle"]).read_bytes()).hexdigest()
    print(json.dumps(dict(side=side,ready=True,authenticated=True,bundle=digest)))
if __name__=="__main__":
    try:probe(json.loads(Path(sys.argv[1]).read_text()),sys.argv[2])
    except Exception:sys.exit("PROTECTED_API_UNVERIFIED")

