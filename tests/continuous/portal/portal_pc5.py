"""Check only public paths from PC5 with its normal HTTPS trust plus an approved CA."""
import json, ssl, sys, http.client, hashlib
from pathlib import Path
from urllib.parse import urlsplit

def require(test):
    if not test:
        raise ValueError("Portal check failed")

def sha(data):
    return hashlib.sha256(data).hexdigest()

def verify(path,pin,ca):
    data=Path(path).read_bytes()
    require(sha(data)==pin)
    info=json.loads(data)
    origin=urlsplit(info["origin"])
    require(origin.scheme=="https" and (origin.hostname==origin.netloc or info["origin"]=="https://127.0.0.1:18443"))
    context=ssl.create_default_context(cafile=ca)
    for name,expected in info["files"].items():
        url="/"+name
        c=http.client.HTTPSConnection(origin.hostname,origin.port or 443,context=context,timeout=10)
        c.connect()
        require(sha(c.sock.getpeercert(binary_form=True))==info["leaf"])
        c.request("GET",url)
        r=c.getresponse()
        if name.endswith(".map"):
            require(r.status==404)
        elif name=="readyz":
            require(r.status==200 and json.loads(r.read())["status"]=="ready")
        else:
            require(r.status==200 and sha(r.read())==expected)
            if not name.startswith("assets/"):
                require("no-store" in r.getheader("Cache-Control",""))
                require("connect-src 'self' "+info["login"]+";" in r.getheader("Content-Security-Policy",""))
                require(r.getheader("X-Frame-Options")=="DENY" and r.getheader("X-Content-Type-Options")=="nosniff")
        c.close()
    print("PC5 public files, TLS and API ready")

if __name__=="__main__":
    verify(*sys.argv[1:])
