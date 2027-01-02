"""NB-183 static bundle checks. No network or installer privileges required."""
import hashlib
import ipaddress
import json
import re
import stat
import zipfile
from pathlib import Path


def check(ok, reason):
    if not ok:
        raise ValueError(reason)


def sha(raw):
    return hashlib.sha256(raw).hexdigest()


def unique(items):
    check(len(dict(items)) == len(items), "duplicate key")
    return dict(items)


def unpack(folder, pin, revision, out):
    raw = (folder/"web.json").read_bytes()
    check(sha(raw) == pin, "unapproved manifest")
    m = json.loads(raw, object_pairs_hook=unique)
    check(m["schemaVersion"] == "1.0.0" and m["codeSHA"] == revision and re.fullmatch("[0-9a-f]{40}", revision)
          and m["workflow"] == "frontend.yml" and m["runAttempt"] == 1
          and m["artifactName"] == "saintvision-web-dist"
          and all(type(m[k]) is int and m[k] > 0 for k in ("runId","artifactId"))
          and m["zipFile"] == str(m["artifactId"])+".zip", "wrong source")
    src = folder/m["zipFile"]
    with src.open("rb") as stream:
        data = stream.read(128*1024*1024+1)
        check(len(data) == m["zipBytes"] <= 128*1024*1024 and sha(data) == m["zipSHA256"], "wrong ZIP")
        stream.seek(0)
        with zipfile.ZipFile(stream) as z:
            infos = z.infolist()
            check(set(z.namelist()) == set(m["files"]) and len(infos) == len(m["files"]) == m["fileCount"]
                  and {"index.html","auth-config.js"} <= set(m["files"])
                  and sum(x.file_size for x in infos) <= 256*1024*1024, "file list differs")
            payload = {}
            for x in infos:
                name = x.filename
                check(re.fullmatch(r"[a-zA-Z0-9_.@/-]+",name) and not any(
                      part in ("",".","..") or part.startswith(".") for part in name.split("/"))
                      and stat.S_IFMT(x.external_attr >> 16) in (0,stat.S_IFREG), "unsafe entry")
                contents = z.read(x)
                check(sha(contents) == m["files"][name], "member differs")
                payload[name] = contents
    check(b'/auth-config.js' in payload["index.html"] and b'/assets/' in payload["index.html"], "missing web entry")
    out.mkdir()
    for name, contents in payload.items():
        p = out/name
        p.parent.mkdir(parents=True,exist_ok=True)
        p.write_bytes(contents)
    return m


def render(template, pc5, issuer, port, upstream, cert, key, ca):
    from urllib.parse import urlsplit
    origin = urlsplit(issuer)
    ip = ipaddress.IPv4Address(pc5)
    check(not ip.is_unspecified and not ip.is_multicast and ip.is_private and
          origin.scheme == "https" and re.fullmatch(r"[A-Za-z0-9.-]+(:[0-9]{1,5})?",origin.netloc), "address")
    check(all(re.fullmatch(r"/[a-zA-Z0-9_./-]+",str(p)) for p in (cert,key,ca)), "certificate path")
    vals = dict(HTTPS_PORT=int(port),UPSTREAM_SCHEME="http",UPSTREAM_HOST="127.0.0.1",
                UPSTREAM_PORT=int(upstream),UPSTREAM_TLS_NAME="localhost",UPSTREAM_CA=ca,
                PORTAL_CERTIFICATE=cert,PORTAL_CERTIFICATE_KEY=key)
    s = template
    for k,v in vals.items():
        s = s.replace("@"+k+"@",str(v))
    s = re.sub(r"connect-src 'self' https://[^;]+;", "connect-src 'self' https://"+origin.netloc+";", s)
    check("@" not in s and s.count("server {")==1 and s.count("location / {")==1,"template changed")
    return s.replace("server {",f'''server {{
    if ($remote_addr != {ip}) {{ return 403; }}
    etag off;
    if_modified_since off;
    add_header Cache-Control "no-store" always;
    location ~* \\.map$ {{ return 404; }}''').replace('location ^~ /assets/ {','location /assets/ {')
