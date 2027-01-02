"""Read-only evidence for review. No approval is inferred from a scan."""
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

NAME = "portal.sv.lan"


def need(ok):
    if not ok:
        raise ValueError(sys._getframe(1).f_lineno)


def sha(data):
    return hashlib.sha256(data).hexdigest()


def run(*args):
    return subprocess.run(args, stdin=subprocess.DEVNULL, capture_output=True, timeout=40,
                          check=True).stdout


def file(path):
    info = path.lstat()
    need(stat.S_ISREG(info.st_mode) and info.st_uid == 0 and not info.st_mode & 0o022
         and info.st_size < 64 * 1024**2 and info.st_nlink == 1)
    raw = path.read_bytes()
    need(len(raw) == info.st_size and info.st_ctime_ns == path.lstat().st_ctime_ns)
    return raw


def scan(main, configs, assets):
    portal = configs["portal-gateway.conf"]
    all_conf = b"\n".join([main, *configs.values()])
    need(len(re.findall(rb"(?m)^\s*server_name\s+portal\.sv\.lan\s*;", all_conf)) == 1)
    need(re.search(rb"(?m)^\s*server_name\s+portal\.sv\.lan\s*;", portal))
    logs = re.findall(rb"(?ms)^\s*log_format\s+.*?;", all_conf)
    destinations = re.findall(rb"(?m)^\s*access_log\s+([^;]+);", all_conf)
    risk = not destinations or not logs or any(
        re.search(rb"\$(?:\{)?(?:request(?:_uri|_body)?|args|query_string|arg_\w+|http_referer|is_args)\b", x)
        for x in logs + destinations)
    for d in destinations:
        parts = d.split()
        if not (parts == [b"off"] or len(parts) >= 2 and parts[1] in (b"privacy", b"gateway_access")
                and any(x.split()[1] == parts[1] for x in logs)):
            risk = True
    redirect = bool(re.search(rb"(?mi)^\s*(?:return\s+30[12378]\b|rewrite\b|error_page\b|alias\b|"
                              rb"add_header\s+location\b|return\s+(?:https?:|//|\$))", portal))
    executable = re.compile(rb"(?i)(?:location(?:\.href)?\s*=(?!=)|location\.(?:assign|replace)\s*\(|"
                            rb"window\.open\s*\(|http-equiv\s*=\s*['\"]?refresh|srcdoc\s*=|"
                            rb"createObjectURL\s*\(|dangerouslySetInnerHTML|<iframe\b)")
    signals = sum(bool(executable.search(x)) for x in assets.values())
    return dict(accessQueryRisk=bool(risk), nginxRedirectOrAlias=redirect,
                staticReviewCount=signals, proxyCount=len(re.findall(rb"\bproxy_pass\s",portal)),
                configSha256=sha(main), portalSha256=sha(portal),
                allConfigSha256=manifest(configs), assetsSha256=manifest(assets), files=len(assets))


def manifest(entries):
    return sha(json.dumps({name:sha(data) for name,data in entries.items()}, sort_keys=True).encode())


def default_only(main, configs):
    # Exact rendered form of the approved default-gateway.conf.template.
    default = configs["default-gateway.conf"]
    need(re.fullmatch(rb"server\s*\{\s*listen\s+[0-9]{1,5}\s+ssl\s+default_server\s*;\s*"
                      rb"server_name\s+_\s*;\s*ssl_certificate\s+/[a-zA-Z0-9_./-]+\s*;\s*"
                      rb"ssl_certificate_key\s+/[a-zA-Z0-9_./-]+\s*;\s*"
                      rb"access_log\s+off\s*;\s*return\s+444\s*;\s*\}\s*", default))
    entire = b"\n".join([main,*configs.values()])
    need(entire.count(b"default_server")==1 and b"portal.sv.lan" not in entire.lower())
    need(set(configs) >= {"cp-gateway.conf","default-gateway.conf"})
    for name,raw in [("main",main),*configs.items()]:
        if name == "default-gateway.conf":
            continue
        directives = re.sub(rb"(?m)#.*$", b"", raw)
        need(not re.search(rb"(?:^|[;{}])\s*stream\s*\{",directives))
        allowed = [b"cp.sv.lan"] if name == "cp-gateway.conf" else []
        names = re.findall(rb"\bserver_name\s+([^;]+?)\s*;",raw)
        need(names == allowed and len(re.findall(rb"\bserver\s*\{",raw)) == len(allowed))
        need(not re.search(rb"\b(?:ssl_preread|ssl_reject_handshake|listen\s+[^;]*default)\b",raw))
    return dict(mode="DEFAULT_444_KEEP", configSha256=sha(main), defaultSha256=sha(default),
                allConfigSha256=manifest(configs), files=0)


def expect_close(server):
    server.sendall(b"GET /callback HTTP/1.1\r\nHost: portal.sv.lan\r\nConnection: close\r\n\r\n")
    try:
        first = server.recv(1)
    except ssl.SSLEOFError as error:
        need(getattr(error, "reason", None) == "UNEXPECTED_EOF_WHILE_READING")
        return error.reason
    need(first == b"")
    return "CLOSE_NOTIFY"


def collect():
    live = Path(os.environ["LIVE"])
    repo = Path(os.environ["REPO"])
    need(live.is_absolute() and live.resolve(strict=True) == live)
    info = json.loads(run(os.environ["PYTHON_BIN"],"-B",str(repo/"tools/role_gateway_apply.py"),
                          "inspect","--live",str(live)))
    need(info["status"] == "INSPECTED" and info["manager"] == os.environ["INV_GATEWAY_MANAGER"])
    print("PORTAL_PRESENT", int(info["portalPresent"]))
    need(type(info["portalPresent"]) is bool)
    absent = not info["portalPresent"]
    address = str(ipaddress.IPv4Address(os.environ["INV_GATEWAY_IPV4"]))
    resolved = {r[4][0] for r in socket.getaddrinfo(NAME,443,type=socket.SOCK_STREAM)}
    local = {a["local"] for i in json.loads(run("ip","-j","addr","show")) for a in i["addr_info"]}
    need(resolved == {address} and address in local and info["address"] == address)
    ca = file(Path(os.environ["S0_CA"]))
    need(sha(ca) == os.environ["S0_CA_SHA256"] and ca.count(b"BEGIN CERTIFICATE") == 1)
    tls = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    tls.load_verify_locations(cadata=ca.decode("ascii"))
    if absent:
        # The rejection vhost uses its own independently pinned certificate.
        # Keep CA validation and SNI. No HTTP bytes go out before the exact pin matches.
        tls.check_hostname = False
        need(tls.verify_mode == ssl.CERT_REQUIRED)
    endings = []
    for _ in range(3 if absent else 1):
        with socket.create_connection((address,443),timeout=6) as conn:
            with tls.wrap_socket(conn,server_hostname=NAME,suppress_ragged_eofs=False) as server:
                leaf = sha(server.getpeercert(binary_form=True))
                need(leaf == os.environ["S0_LEAF_SHA256"])
                if absent:
                    endings.append(expect_close(server))
                    need(endings[-1] == endings[0])
    nginx = Path("/etc/nginx/nginx.conf")
    if info["manager"].startswith("container:"):
        name = info["manager"].split(":",1)[1]
        mounts = json.loads(run("docker","inspect","--type","container","--format","{{json .Mounts}}",name))
        mount, = [x for x in mounts if x["Destination"] == str(nginx)]
        nginx = Path(mount["Source"])
    configs = {p.name:file(p) for p in live.glob("*.conf")}
    root = live/"portal-assets"
    if absent:
        need(not os.path.lexists(root) and not os.path.lexists(live/"portal-gateway.conf"))
        result = default_only(file(nginx),configs)
        result.update(ca=sha(ca),leaf=leaf,localDns=True,tlsNoHttp=True,
                      tlsEndings=endings, loadedConfigReviewRequired=True)
        print(json.dumps(result,sort_keys=True))
        return sha(json.dumps([info,result],sort_keys=True).encode())
    assets = {}
    for p in [root,*root.rglob("*")]:
        if p.is_dir():
            st = p.lstat()
            need(stat.S_ISDIR(st.st_mode) and st.st_uid == 0 and not st.st_mode & 0o022)
        else:
            assets[str(p.relative_to(root))] = file(p)
    need("index.html" in assets and "auth-config.js" in assets)
    result = scan(file(nginx), configs, assets)
    result.update(ca=sha(ca),leaf=leaf,localDns=True)
    print(json.dumps(result,sort_keys=True))
    need(not result["accessQueryRisk"] and not result["nginxRedirectOrAlias"])
    return sha(json.dumps([info,result],sort_keys=True).encode())


if __name__ == "__main__":
    try:
        print("REVIEW_REQUIRED",collect())
    except Exception as exc:
        print("STOP S0",type(exc).__name__,exc.args[0] if type(exc) is ValueError
              and exc.args and type(exc.args[0]) is int else "unverified",file=sys.stderr)
        sys.exit(1)
