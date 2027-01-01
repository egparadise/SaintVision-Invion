import os, ssl, time, subprocess, socket, zipfile, tempfile
from contextlib import contextmanager, ExitStack
from portal_bundle import Path, json, sha, render, unpack
from official_install import served_prod_app, free_port


@contextmanager
def via_gateway(app,port,idp):
    tls = idp.tls["portal.test"]
    with ExitStack() as stack:
        setup=ExitStack()
        stack.enter_context(setup)
        setup.enter_context(served_prod_app(app,port,tls))
        def activate():
            setup.close()
            backend=free_port()
            stack.enter_context(served_prod_app(app,backend))
            work=Path(stack.enter_context(tempfile.TemporaryDirectory()))
            root=work/"portal-assets"
            src=Path("apps/web/dist")
            files={p.relative_to(src).as_posix():sha(p.read_bytes()) for p in src.rglob("*") if p.is_file()}
            with zipfile.ZipFile(work/"1.zip","w") as z:
                for name in files:z.write(src/name,name)
            raw=(work/"1.zip").read_bytes()
            rev=os.environ['GITHUB_SHA']
            m=dict(schemaVersion="1.0.0",codeSHA=rev,workflow="frontend.yml",runId=1,runAttempt=1,
                   artifactName="saintvision-web-dist",artifactId=1,zipFile="1.zip",zipSHA256=sha(raw),
                   zipBytes=len(raw),fileCount=len(files),files=files)
            (work/"web.json").write_text(json.dumps(m))
            pin=sha((work/"web.json").read_bytes())
            unpack(work,pin,rev,root)
            (root/"auth-config.js").write_text(idp.config)
            source=Path("deploy/release/nginx")
            s=render((source/"portal-gateway.conf.template").read_text(),"127.0.0.1",idp.issuer,port,backend,
                tls/"server-chain.pem",tls/"server-key.pem",idp.ca)
            import re
            s=re.sub(r"server_name [^;]+;","server_name portal.test;",s)
            s=s.replace("/usr/share/nginx/portal-assets",str(root)).replace("/dev/stdout",str(work/"access.log"))
            base=(source/"nginx.conf").read_text().split("    include /etc/nginx/conf.d/")[0]
            base=base.replace("http {","http {\naccess_log off;\n"+"".join(f"{name}_temp_path {work}/{name};\n" for name in ("client_body","proxy","fastcgi","uwsgi","scgi")))
            (work/"nginx.conf").write_text("pid "+str(work/"nginx.pid")+";\nerror_log "+str(work/"error.log")+";\n"+base+s+"\n}\n")
            args=["nginx","-e","stderr","-p",str(work),"-c",str(work/"nginx.conf")]
            dry=subprocess.run([*args,"-t"],capture_output=True)
            if dry.returncode:
                errors=dry.stderr.decode(errors="ignore")
                for idx,text in enumerate(["Permission denied","duplicate","unknown","unexpected","invalid","not found","failed","could not","certificate"]):
                    if text in errors:
                        raise type("NginxCheck"+str(idx),(Exception,),{})()
                raise ValueError("gateway")
            nginx=subprocess.Popen(["nginx","-e","stderr","-p",str(work),"-c",str(work/"nginx.conf"),"-g","daemon off;"],stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
            def stop():
                nginx.terminate()
                nginx.wait(timeout=8)
            stack.callback(stop)
            for _ in range(80):
                try:
                    with socket.create_connection(("127.0.0.1",port),timeout=1):break
                except OSError:time.sleep(.1)
            import http.client
            normal=next((root/"assets").glob("*.js"))
            source_map=next((root/"assets").glob("*.map"),None)
            if source_map is None:
                source_map=root/"assets"/"trial.map"
                source_map.write_bytes(b"test")
            assert source_map.is_file() and source_map.stat().st_size > 0
            asset="/"+normal.relative_to(root).as_posix()
            hidden="/"+source_map.relative_to(root).as_posix()
            for ip,url,code in [("127.0.0.1","/",200),("127.0.0.1","/callback",200),
                ("127.0.0.1","/approval-callback",200),("127.0.0.1","/auth-config.js",200),
                ("127.0.0.2","/",403),("127.0.0.2","/v1/anything",403),("127.0.0.1",asset,200),("127.0.0.1",hidden,404)]:
                c=http.client.HTTPSConnection("portal.test",port,context=ssl.create_default_context(cafile=idp.ca),
                                             source_address=(ip,0),timeout=5)
                c.request("GET",url,headers={"X-Forwarded-For":"127.0.0.1"})
                r=c.getresponse()
                assert r.status==code
                if url==asset:
                    assert r.read()==normal.read_bytes()
                elif code==200:
                    assert "no-store" in r.getheader("Cache-Control")
                    assert r.read()==(root/("auth-config.js" if url.endswith(".js") else "index.html")).read_bytes()
                c.close()
        yield activate
