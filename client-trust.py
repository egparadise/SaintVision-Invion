"""Run on each real client: effective name resolution, platform trust, destination and issuer."""
import hashlib
import ipaddress
import json
import os
from pathlib import Path
import socket
import ssl
import subprocess
import sys
import urllib.parse

def run(argv,data=None):
    return subprocess.check_output(argv,input=data,timeout=12,stderr=subprocess.DEVNULL)
def verify(c):
    u=urllib.parse.urlsplit(c["issuer"])
    if u.scheme!="https" or not u.hostname or u.username or u.password or u.query or u.fragment:raise ValueError()
    port=u.port or 443
    ips={ipaddress.ip_address(s[4][0]) for s in socket.getaddrinfo(u.hostname,port,type=socket.SOCK_STREAM)}
    if ips!={ipaddress.ip_address(c["address"])}:raise ValueError()
    cafile=Path(c["root"])
    if hashlib.sha256(ssl.PEM_cert_to_DER_cert(cafile.read_text())).hexdigest()!=c["root_sha256"]:raise ValueError()
    # Platform trust and the approved root must both validate a connection to the same endpoint.
    for context in (ssl.create_default_context(),ssl.create_default_context(cafile=str(cafile))):
        with socket.create_connection((c["address"],port),timeout=5) as con,context.wrap_socket(con,server_hostname=u.hostname) as tls:
            if hashlib.sha256(tls.getpeercert(binary_form=True)).hexdigest()!=c["leaf_sha256"]:raise ValueError()
    curl=["curl.exe" if os.name=="nt" else "curl","-q","--silent","--show-error","--fail","--noproxy","*","--max-time","8"]
    if os.name=="nt":
        if b"Schannel" not in run(["curl.exe","-q","-V"]):raise ValueError()
        ps="$h='"+c["root_sha256"]+"';$s=[Security.Cryptography.SHA256]::Create();if(!@(Get-ChildItem Cert:\\LocalMachine\\Root | Where-Object {([BitConverter]::ToString($s.ComputeHash($_.RawData))).Replace('-','').ToLowerInvariant() -eq $h}).Count){exit 2}"
        run(["powershell.exe","-NoProfile","-Command",ps])
    else:
        curl+=["--crlfile",c["crl"]]
    doc=json.loads(run(curl+[c["issuer"]+"/.well-known/openid-configuration"]))
    if doc.get("issuer")!=c["issuer"] or doc.get("jwks_uri")!=c["issuer"]+"/protocol/openid-connect/certs":raise ValueError()
    jwks=json.loads(run(curl+[doc["jwks_uri"]]))
    kids=sorted(k["kid"] for k in jwks["keys"])
    if not kids or kids!=sorted(c["kids"]):raise ValueError()
    print("NAME_PLATFORM_TRUST_REVOCATION_ISSUER_KEYS_VERIFIED")
if __name__=="__main__":
    try:verify(json.loads(Path(sys.argv[1]).read_text()))
    except Exception:sys.exit("CLIENT_TRUST_UNVERIFIED")

