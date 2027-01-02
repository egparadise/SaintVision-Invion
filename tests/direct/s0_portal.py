"""Read-only direct-login evidence. No portal traffic or implied approval."""
import hashlib
import ipaddress
import json
import os
from pathlib import Path
import re
import socket
import ssl
import stat
import subprocess
import sys


def need(ok):
    if not ok:
        raise ValueError("unverified")


def sha(data):
    return hashlib.sha256(data).hexdigest()


def pin(name):
    value = os.environ[name]
    need(re.fullmatch("[a-f0-9]{64}", value) and len(set(value)) > 1)
    return value


def dns(host, address):
    try:
        socket.getaddrinfo("portal.sv.lan", 443, type=socket.SOCK_STREAM)
    except socket.gaierror as error:
        need(error.errno == socket.EAI_NONAME)
    else:
        raise ValueError("portal resolved")
    rows = socket.getaddrinfo(host, 443, type=socket.SOCK_STREAM)
    need({row[4][0] for row in rows} == {address})


def binding(cid, port, address):
    fields = "{{.Id}} {{.State.Running}} {{.State.StartedAt}} {{json .NetworkSettings.Ports}}"
    out = subprocess.run(["docker","container","inspect","--format",fields,cid],
                         stdin=subprocess.DEVNULL,capture_output=True,check=True,timeout=15).stdout
    ident, running, started, ports = out.decode().strip().split(" ",3)
    need(ident == cid and running == "true" and started)
    observed = sorted((key, item["HostIp"]) for key, entries in json.loads(ports).items()
                      for item in entries or [] if item["HostPort"] == "443" and key.endswith("/tcp"))
    need(observed in ([(port+"/tcp", address)], [(port+"/tcp","0.0.0.0")],
                      [(port+"/tcp","0.0.0.0"),(port+"/tcp","::")]))
    return sha(out)


def collect():
    cid = pin("S0_LOGIN_ID")
    need(cid == os.environ["IDP_ID"])
    host = os.environ["S0_LOGIN_HOST"]
    need(re.fullmatch(r"(?=.{1,253}$)(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z]{2,63}",host))
    need(host != "portal.sv.lan")
    address = os.environ["S0_LOGIN_IPV4"]
    ip = ipaddress.IPv4Address(address)
    need(not (ip.is_multicast or ip.is_unspecified or ip.is_link_local))
    port = os.environ["S0_LOGIN_PORT"]
    need(re.fullmatch("[1-9][0-9]{0,4}",port) and int(port)<=65535)
    dns_pin = pin("S0_DNS_SHA256")
    path = Path(os.environ["S0_CA"])
    need(path.is_absolute() and path.resolve(strict=True)==path)
    st = path.lstat()
    need(stat.S_ISREG(st.st_mode) and st.st_uid==0 and st.st_nlink==1
         and not st.st_mode & 0o022 and 0 < st.st_size < 1048576)
    ca = path.read_bytes()
    need(sha(ca)==pin("S0_CA_SHA256") and ca.count(b"-----BEGIN ")==1)
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    ctx.load_verify_locations(cadata=ca.decode("ascii"))
    need(ctx.cert_store_stats()["x509_ca"]==1)
    dns(host,address)
    before = binding(cid,port,address)
    with socket.create_connection((address,443),timeout=8) as sock:
        with ctx.wrap_socket(sock,server_hostname=host) as tls:
            leaf = sha(tls.getpeercert(binary_form=True))
            need(leaf==pin("S0_LEAF_SHA256"))
    need(before==binding(cid,port,address))
    dns(host,address)
    print("LOGIN_DIRECT_TLS_MATCH PORTAL_LOCAL_NONAME REVIEW_ONLY")
    return sha(json.dumps(["direct-v1",cid,port,host,address,sha(ca),leaf,before,dns_pin]).encode())


if __name__=="__main__":
    try:
        print("REVIEW_REQUIRED", collect())
    except Exception:
        sys.exit("STOP S0 DIRECT")
