"""Disposable loopback journey with the same field launcher core."""
import os, ssl, json, socket, tempfile, shutil, zipfile, http.client, subprocess
from contextlib import contextmanager, ExitStack
from screen import active, Path, sha
from official_install import served_prod_app


@contextmanager
def via_gateway(app,port,idp):
    assert port==18443 and idp.portal_host=="127.0.0.1"
    tls=idp.tls[idp.portal_host]
    with ExitStack() as stack:
        setup=stack.enter_context(ExitStack())
        setup.enter_context(served_prod_app(app,port,tls))
        def activate():
            setup.close()
            work=Path(stack.enter_context(tempfile.TemporaryDirectory()))
            for p,q in [(tls/"server-chain.pem","localhost.pem"),(tls/"server-key.pem","localhost.key"),
                        (idp.ca,"ca.pem"),(Path(os.environ["TRIAL_ID"]),"screen.identity"),
                        (Path(os.environ["TRIAL_HOSTS"]),"known_hosts"),
                        (Path("/etc/nginx/mime.types"),"mime.types")]:
                shutil.copy(p,work/q)
            for name in ("portal-gateway.conf.template","nginx.conf"):
                shutil.copy(Path("deploy/release/nginx")/name,work/name)
            root=Path("apps/web/dist")
            files={p.relative_to(root).as_posix():sha(p.read_bytes()) for p in root.rglob("*") if p.is_file()}
            with zipfile.ZipFile(work/"1.zip","w") as z:
                for name in files:z.write(root/name,name)
            raw=(work/"1.zip").read_bytes()
            rev=os.environ["GITHUB_SHA"]
            m=dict(schemaVersion="1.0.0",codeSHA=rev,workflow="frontend.yml",runId=1,runAttempt=1,
                   artifactName="saintvision-web-dist",artifactId=1,zipFile="1.zip",zipSHA256=sha(raw),
                   zipBytes=len(raw),fileCount=len(files),files=files)
            (work/"web.json").write_text(json.dumps(m))
            (work/"auth-config.js").write_bytes(idp.config.encode())
            pem=(tls/"server-chain.pem").read_text().split("-----END CERTIFICATE-----")[0]+"-----END CERTIFICATE-----"
            site=dict(issuer=idp.issuer,revision=rev,webHash=sha((work/"web.json").read_bytes()),pc3="127.0.0.1",
                      leaf=sha(ssl.PEM_cert_to_DER_cert(pem)),pins={"auth-config.js":sha(idp.config.encode())})
            def open_screen():
                return active(work,site,shutil.which("ssh"),shutil.which("nginx"))
            with served_prod_app(idp.before_workspace,8080):
                with open_screen() as (ssh,ng):
                    for p in (18081,18443):
                        x=subprocess.check_output(["ss","-Hlnt","sport","=",str(p)]).decode().splitlines()
                        assert len(x)==1 and "127.0.0.1:"+str(p) in x[0]
                        with socket.socket() as probe:
                            assert probe.connect_ex(("127.0.0.2",p))!=0
                    other=http.client.HTTPSConnection("127.0.0.1",port,context=ssl.create_default_context(cafile=idp.ca),
                                                      source_address=("127.0.0.2",0),timeout=5)
                    other.request("GET","/")
                    assert other.getresponse().status==403
                    other.close()
                    idp.measure()
                    ssh.terminate()
                    ssh.wait(6)
                assert ng.poll() is not None
            stack.enter_context(served_prod_app(app,8080))
            stack.enter_context(open_screen())
            idp.restarted()
        try:
            yield activate
        finally:
            idp.restore()
