"""Private field companion. Run only with the reviewed NB-183 instructions."""
import ctypes
import fcntl
import os
import shutil
import subprocess
import sys
import time
from portal_bundle import Path, json, re, check, sha, unpack, render, unique, ipaddress
import role_gateway_apply as gate
import render_portal_idp_config as oidc


def swap(a, b):
    check(a.is_dir() and not a.is_symlink() and not b.is_symlink(), "directory")
    flag = 2 if b.exists() else 1
    if ctypes.CDLL(None, use_errno=True).renameat2(-100, os.fsencode(a), -100, os.fsencode(b), flag):
        raise OSError(ctypes.get_errno(), "atomic publish")
    for parent in {a.parent, b.parent}:
        fd = os.open(parent, os.O_DIRECTORY | os.O_RDONLY)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)


def command(*args):
    return subprocess.check_output(args, timeout=30, stderr=subprocess.DEVNULL)


def document(p):
    return json.loads(p.read_bytes(), object_pairs_hook=unique)


def prepare(site, live, work, src):
    origin = site["origin"]
    check(re.fullmatch(r"https://[a-z0-9.-]+",origin), "origin")
    pc = ipaddress.IPv4Address(site["pc5"])
    check(not pc.is_loopback and pc != ipaddress.IPv4Address(os.environ["INV_GATEWAY_IPV4"]), "PC5")
    container = "saintvision-control-plane"
    revision = command("docker","inspect","--format",'{{index .Config.Labels "org.opencontainers.image.revision"}}', container).decode().strip()
    check(site["revision"] == revision, "API version")
    def get(name):
        check(re.fullmatch(r"[a-zA-Z0-9_.-]+",name) and name not in (".",".."), "name")
        return command("docker","exec",container,"cat","/run/saintvision/"+name)
    api = get("api.json")
    check(sha(api) == site["apiHash"],"S4 config")
    cfg = json.loads(api,object_pairs_hook=unique)
    ident = cfg["identity"]
    issuer = ident["issuer"]
    check(cfg.get("business") is True and cfg["workspace"] and cfg["approvalLogin"]["portalOrigin"] == origin
          and origin in cfg["allowedOrigins"] and ident["audience"]=="sv-api" and ident["client_ids"]==["sv-portal"],"config")
    jwks = json.loads(get(Path(ident["jwks_file"]).name))
    check(jwks["issuer"] == issuer and time.time()+3600 < jwks["expiresAt"] <= time.time()+604800, "JWKS time")
    for client,path in (("sv-portal","/callback"),("sv-approval","/approval-callback")):
        x = document(src/(client+".json"))
        allowed=[[origin+path]]
        if client=="sv-portal":
            allowed.append([origin+"/*"])
        check(x["clientId"]==client and x["redirectUris"] in allowed and x["webOrigins"]==[origin]
              and x["attributes"]["pkce.code.challenge.method"]=="S256"
              and x["publicClient"] is True and x["standardFlowEnabled"] is True
              and x["enabled"] is (client=="sv-portal" or site["approvalEnabled"]), "client")
    discovery = document(src/"discovery.json")
    keys = document(src/"live-jwks.json")
    js = oidc.render("cutover",discovery=discovery, live_jwks=keys, expected_jwks=jwks, issuer=issuer,
                     redirect_uri=origin+"/callback")["auth-config.js"].encode()
    root = work/"portal-assets"
    manifest = unpack(src,site["webHash"],revision,root)
    (root/"auth-config.js").write_bytes(js)
    template=Path("deploy/release/nginx/portal-gateway.conf.template").read_text()
    conf=render(template,site["pc5"],issuer,443,8080,site["cert"],site["key"],site["ca"])
    conf=conf.replace("server_name portal.sv.lan;", "server_name "+origin[8:]+";")
    check("server_name "+origin[8:]+";" in conf, "host")
    (work/"portal-gateway.conf").write_text(conf)
    for p in [root,*root.rglob("*")]:
        p.chmod(0o755 if p.is_dir() else 0o644)
    record=dict(revision=revision,apiHash=sha(api),zip=manifest["zipSHA256"],auth=sha(js),
                nginx=sha(conf.encode()),files=gate._tree_digest(root),before=gate._tree_digest(live))
    (work/"record.json").write_text(json.dumps(record,sort_keys=True))
    return record


def main(action, directory, pin):
    src = Path(directory).resolve(strict=True)
    check(os.geteuid()==0 and src.stat().st_uid==0 and not src.stat().st_mode & 0o077, "private directory")
    os.umask(0o077)
    check(sha((src/"site.json").read_bytes())==pin, "site approval")
    site = document(src/"site.json")
    live=Path(site["live"]).resolve(strict=True)
    check(live==Path(site["live"]) and live not in src.parents and src not in live.parents and src!=live
          and live.stat().st_dev==src.stat().st_dev,"layout")
    lock=live.parent/".nb183.lock"
    with lock.open("a") as fd:
        fcntl.flock(fd,fcntl.LOCK_EX | fcntl.LOCK_NB)
        work=src/"stage"
        name="portal-gateway.conf"
        root=live/"portal-assets"
        staged=work/"portal-assets"
        entry=live/name
        kind, manager=os.environ["INV_GATEWAY_MANAGER"].split(":",1)
        check(kind in ("systemd","container") and re.fullmatch("[a-zA-Z0-9_.-]+",manager),"manager")
        check(site["manager"]==os.environ["INV_GATEWAY_MANAGER"] and site["pc3"]==os.environ["INV_GATEWAY_IPV4"],"manager")
        prefix=[]
        if kind=="container":
            check(command("docker","inspect","--format","{{.HostConfig.NetworkMode}}",manager).strip()==b"host","network")
            prefix=["docker","exec",manager]
        else:
            check(manager=="nginx.service","service")
        def reload():
            command(*prefix,"nginx","-t")
            command(*prefix,"nginx","-s","reload")
        if action=="check":
            state=gate.inspect_manager(live)
            check((live/"default-gateway.conf").is_file() and not any(p.is_symlink() for p in live.rglob("*")),"layout")
            work.mkdir()
            shutil.copytree(live,work/"before")
            r=prepare(site,live,work,src)
            check(gate._tree_digest(work/"before")==r["before"],"snapshot")
            check(not state["portalPresent"] or sha(entry.read_bytes())==r["nginx"],"different existing portal")
            from urllib.parse import urlsplit
            issuer=document(src/"discovery.json")["issuer"]
            public=dict(origin=site["origin"],login="https://"+urlsplit(issuer).netloc,leaf=site["portalLeafSHA256"],
                        files={**r["files"],"":"", "callback":"","approval-callback":"","readyz":""})
            for page in ("","callback","approval-callback"):
                public["files"][page]=r["files"]["index.html"]
            proof=json.dumps(public,sort_keys=True).encode()
            (work/"pc5.json").write_bytes(proof)
            print("PC5",sha(proof))
            print("CHECK",sha((work/"record.json").read_bytes()),r["auth"],r["nginx"])
            return
        check(sha((work/"record.json").read_bytes())==os.environ["RECORD_SHA"],"record")
        r=document(work/"record.json")
        old=r["before"]
        previous=name in old
        def rollback():
            check(gate._tree_digest(work/"before")==old, "previous changed")
            if not previous and entry.exists():
                check(sha(entry.read_bytes())==r["nginx"],"unknown portal")
                entry.rename(work/"retired.conf")
            if root.exists() and gate._tree_digest(root)==r["files"] and (not previous or gate._tree_digest(live)!=old):
                if previous:
                    check(gate._tree_digest(staged)==gate._tree_digest(work/"before"/"portal-assets"),"backup")
                    swap(staged,root)
                else:
                    swap(root,work/"retired")
            check(gate._tree_digest(live)==old,"rollback mismatch")
            reload()
            print("RESTORED")
        if action=="rollback":
            rollback()
            return
        check(action=="apply" and os.environ.get("PORTAL_DECISION")=="APPROVED-PC5-ONLY","no decision")
        gate.inspect_manager(live)
        again=src/"recheck"
        again.mkdir()
        check(prepare(site,live,again,src)==r and gate._tree_digest(staged)==r["files"]
              and sha((work/name).read_bytes())==r["nginx"],"inputs changed")
        try:
            swap(staged,root)
            if not previous:
                (work/name).rename(entry)
            reload()
            check(gate.inspect_manager(live)["portalPresent"] and gate._tree_digest(root)==r["files"],"publish")
        except BaseException:
            rollback()
            raise
        print("PUBLISHED - verify from PC5 before proceeding")


if __name__=="__main__":
    main(*sys.argv[1:])
