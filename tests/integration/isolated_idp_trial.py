"""Disposable PG-backed login exercise. Never persist browser output, tokens, or credentials."""
import base64, hashlib, json, os, secrets, ssl, sys, tempfile, time, traceback
from pathlib import Path
from urllib.parse import urlencode, urlsplit, parse_qs
import httpx, jwt, pytest
from playwright.sync_api import sync_playwright
from card25_real_login import RealLogin, ISSUER, OIDC
from inv.identity import AccessTokens, DomainError

class Trial(RealLogin):
    actors = ("requester","approver1")

    def _command(self,*args,**kw):
        if args[:2]==("sudo","setpriv"):
            import subprocess
            home=next(x for x in args if x.startswith("SV_IDP_HOME=")).split("=",1)[1]
            self.admin_check=self.secret(secrets.token_hex(32))
            raw=f"SV_IDP_ADMIN_USER=sv-idp-admin\nSV_IDP_ADMIN_PASSWORD={self.admin_check}\nSV_IDP_DB_PASSWORD={secrets.token_hex(32)}\n"
            self._command("sudo","install","-o","1000","-m600","/dev/stdin",home+"/env",data=raw.encode())
            for invalid in (("S0_LOGIN_HOST=wrong.test",),("S0_CA="+home+"/absent",),
                            ("S0_LOGIN_HOST=wrong.test","SV_IDP_HOSTNAME_URL=https://wrong.test:8443")):
                attempt=subprocess.run([*args[:-2],*invalid,*args[-2:]],capture_output=True,timeout=30)
                assert attempt.returncode and self.admin_check.encode() not in attempt.stdout+attempt.stderr
                if len(invalid)==2:
                    assert b"hostname mismatch" in attempt.stderr.lower()
                assert not self._command("docker","ps","-aq","--filter","name=sv-idp").strip()
            self.step("MISSING_CA_WRONG_HOST_REFUSED")
            if os.environ["USE_OLD_DB"]=="no":
                return super()._command(*args,**kw)

        if args[:2]==("sudo","setpriv"):
            self.restart_args=args
            args=(*args[:-2],"SV_IDP_DB_IMAGE=postgres@sha256:ab8380566c3ea09690a9ecaa85a59d82bfc6eb86744151a2a54335866c83a3e9",*args[-2:])
        return super()._command(*args,**kw)

    def upgrade_db(self):
        def sql(query):
            return self._command("docker","exec","sv-idp-db","psql","-U","keycloak","-XAt","-v","ON_ERROR_STOP=1","-c",query).strip()
        def state():
            return sql("""SELECT system_identifier,datlocprovider,datcollate,datctype,coalesce(datcollversion,'none'),
                coalesce(pg_database_collation_actual_version(oid),'none'),datcollversion IS NOT DISTINCT FROM pg_database_collation_actual_version(oid)
                FROM pg_database CROSS JOIN pg_control_system() WHERE datname=current_database()""")
        def account():
            return sql("select id from user_entity where username='ci.requester'")
        assert sql("show server_version_num")==b"160010"
        old=state()
        assert old.endswith(b"|t")
        owner=account()
        assert len(owner)==36
        self.step("PG_1610_ACCOUNT_READY")
        self._command("docker","stop","sv-idp","sv-idp-db")
        super()._command(*self.restart_args)
        assert sql("show server_version_num")==b"160016"
        assert state()==old and account()==owner
        print("COLLATION",*old.decode().split("|")[1:])
        self._command("docker","exec","sv-idp","sh","-c",
            'set -eu; . /run/secrets/keycloak.env; /opt/keycloak/bin/kcadm.sh config truststore --trustpass public-only /run/public.jks; KC_CLI_PASSWORD="$KC_BOOTSTRAP_ADMIN_PASSWORD" /opt/keycloak/bin/kcadm.sh config credentials --server https://idp.test:8443 --realm master --user "$KC_BOOTSTRAP_ADMIN_USERNAME"')
        import subprocess
        duplicate=subprocess.run(["docker","exec","-i","sv-idp","/opt/keycloak/bin/kcadm.sh","create","users","-r","saintvision","-f","-"],
            input=b'{"username":"ci.requester","enabled":true}',capture_output=True,timeout=60)
        assert duplicate.returncode!=0
        assert b"user exists with same username" in duplicate.stderr.lower() or b"username already exists" in duplicate.stderr.lower()
        assert account()==owner
        self.step("PG_1616_SAME_DATABASE_ACCOUNT_DUPLICATE_REFUSED")

    def _realm(self):
        self.step("configure-new-realm")
        accounts=self.folder/"accounts"
        accounts.touch(mode=0o600)
        try:
            accounts.write_text("".join(f"SV_USER{i}=ci.{actor}\nSV_USER{i}_PASSWORD={self.passwords[actor]}\n"
                                        for i,actor in enumerate(self.actors,1)))
            self._command("bash","deploy/intranet/idp-realm.sh", SV_IDP_USERS_ENV=str(accounts), S0_LOGIN_HOST="idp.test",
                          SV_IDP_PORTAL_ORIGINS=self.origin,
                          SV_REALM_CHECKER=str(Path.cwd()/"tools/check_idp_realm_config.py"))
        finally:
            accounts.unlink()
        if os.environ["USE_OLD_DB"]=="yes":
            self.upgrade_db()
        import subprocess
        def connect(port):
            return subprocess.run(["docker","exec","sv-idp","bash","-c",
                                   f"export LC_ALL=C; exec 3<>/dev/tcp/127.0.0.1/{port}"],
                                  capture_output=True,timeout=8)
        assert connect(8443).returncode==0
        plain=connect(8080)
        assert plain.returncode!=0 and b"Connection refused" in plain.stderr
        self.step("HTTP_CLOSED")
        self.step("check-versions")
        db=self._command("docker","exec","sv-idp-db","psql","-U","keycloak","-Atc","show server_version_num")
        assert db.strip()==b"160016"
        self.rid=json.loads(self._kc("get","realms/saintvision","--fields","id"))["id"]
        user,=json.loads(self._kc("get","users","-r","saintvision","-q","username=ci.requester","--fields","id"))
        self.cid=self._command("docker","inspect","-f","{{.Id}}","sv-idp").decode().strip()
        self.private=self.folder/"approval"
        self.private.mkdir(mode=0o700)
        self.args=dict(S0_LOGIN_HOST="idp.test",REALM="saintvision",OWNER_ID=user["id"],REALM_ID=self.rid,
                       IDP_ID=self.cid,ORIGIN=self.origin,PRIVATE=str(self.private),IMPACT_ACCEPTED="yes")
        info=httpx.get(ISSUER+"/.well-known/openid-configuration").raise_for_status().json()
        assert info["issuer"]==ISSUER and info["jwks_uri"]==OIDC+"certs"
        assert not self._command("docker","port","sv-idp-db").strip()
        assert b"9000" not in self._command("docker","port","sv-idp")
        ip=self._command("docker","inspect","-f","{{range .NetworkSettings.Networks}}{{.IPAddress}}{{end}}","sv-idp").decode().strip()
        import socket,http.client
        for attempt in range(30):
            with socket.create_connection((ip,9000),timeout=8) as conn:
                with ssl.create_default_context(cafile=str(self.ca)).wrap_socket(conn,server_hostname="idp.test") as tls:
                    tls.sendall(b"GET /health/ready HTTP/1.1\r\nHost: idp.test:9000\r\nConnection: close\r\n\r\n")
                    response=http.client.HTTPResponse(tls);response.begin()
                    status=response.status
                    print("READY_HTTP",status,attempt)
                    state=json.loads(response.read())["status"]
                    if status==200 and state=="UP":
                        break
                    assert status==503 and state=="DOWN"
            time.sleep(2)
        else:
            raise AssertionError("readiness deadline")
        import subprocess
        for action in ("inspect","logs","top"):
            cmd=subprocess.run(["docker",action,"sv-idp"],capture_output=True,timeout=60)
            assert cmd.returncode==0 and self.admin_check.encode() not in cmd.stdout+cmd.stderr
        self.step("NO_ADMIN_VALUE_IN_INSPECT_LOGS_TOP")
        self.step("PG_1616_DISCOVERY_PRIVATE_9000_READY_OK")

    def stage(self,name):
        self.step("approval-"+name)
        import subprocess,re
        run=subprocess.run(["bash","deploy/intranet/idp-approval-client.sh",name],env={**os.environ,**self.args},capture_output=True,timeout=460)
        if run.returncode:
            reason=re.fullmatch(rb"STOP [0-9]{1,4}",run.stderr.strip())
            print(reason[0].decode() if reason else "APPROVAL_STAGE_FAILED")
            raise RuntimeError(name)

    def renew(self):
        self._command(sys.executable,"tools/make_oidc_trust_bundle.py","--issuer",ISSUER,
                      "--jwks-url",OIDC+"certs","--output",self.path,"--force")

    def authorize(self,page,approve=False,silent=False):
        client="sv-approval" if approve else "sv-portal"
        redirect=self.origin+("/approval-callback" if approve else "/callback")
        state,nonce,verifier=[secrets.token_urlsafe(32) for _ in range(3)]
        challenge=base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).decode().rstrip("=")
        values=dict(client_id=client,redirect_uri=redirect,response_type="code",scope="openid inv.api",
                    nonce=nonce,state=state,code_challenge=challenge,code_challenge_method="S256",
                    prompt="none" if silent else "login")
        page.goto(OIDC+"auth?"+urlencode(values))
        if not silent:
            self.sign_in(page,"requester")
        try:
            page.wait_for_url(redirect+"?*",timeout=15000)
        except Exception:
            print("CALLBACK_MISSING",urlsplit(page.url).hostname in ("idp.test","portal.test"),
                  [sel for sel in ("#kc-info-message","#kc-error-message","#kc-form-totp","#input-error","#kc-login","#kc-accept","#kc-totp-settings-form","#kc-update-profile-form","#kc-otp-login-form","#kc-info","#backToApplication") if page.locator(sel).count()])
            raise
        q=parse_qs(urlsplit(page.url).query)
        assert q["state"]==[state]
        if silent:
            assert q.get("error")==["login_required"] and "code" not in q
            return
        result=httpx.post(OIDC+"token",data=dict(grant_type="authorization_code",client_id=client,
                          redirect_uri=redirect,code=q["code"][0],code_verifier=verifier)).raise_for_status().json()
        if approve:
            assert not result.get("refresh_token")
        return result,nonce

def refuse(check,token):
    try:check(token)
    except DomainError:return
    raise AssertionError("token not rejected")

def main():
    assert os.environ["RUNNER_ENVIRONMENT"]=="github-hosted" and os.environ["GITHUB_ACTIONS"]=="true"
    os.umask(0o077)
    with tempfile.TemporaryDirectory() as tmp, pytest.MonkeyPatch.context() as mp, sync_playwright() as pw:
        mp.setenv("INV_LOGIN_SECRET_VALUES",str(Path(tmp)/"private"))
        trial=Trial(Path(tmp),18443,mp)
        browser=pw.chromium.launch(headless=True,env=dict(os.environ,HOME=str(trial.home)),args=["--no-proxy-server"])
        from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
        from threading import Thread
        class Callback(BaseHTTPRequestHandler):
            def log_message(self,*args):
                pass
            def do_GET(self):
                self.send_response(200 if urlsplit(self.path).path in ("/callback","/approval-callback") else 404)
                self.send_header("Cache-Control","no-store")
                self.send_header("Content-Length","0")
                self.end_headers()
        receiver=ThreadingHTTPServer(("127.0.0.1",18443),Callback)
        tls=ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        directory=trial.tls["portal.test"]
        tls.load_cert_chain(directory/"server-chain.pem",directory/"server-key.pem")
        receiver.socket=tls.wrap_socket(receiver.socket,server_side=True)
        from contextlib import ExitStack
        Thread(target=receiver.serve_forever,daemon=True).start()
        with ExitStack() as closing:
            closing.callback(receiver.server_close)
            closing.callback(receiver.shutdown)
            closing.callback(browser.close)
            def page():
                return browser.new_page()
            import subprocess
            bad=subprocess.run(["bash","deploy/intranet/idp-approval-client.sh","inspect"],
                env={**os.environ,**trial.args,"S0_LOGIN_HOST":"wrong.test"},capture_output=True,timeout=40)
            assert bad.returncode and not (trial.private/"before").exists()
            for name in ("inspect","open","assign"):trial.stage(name)
            p=page()
            trial.authorize(p)
            p.close()
            trial.step("TOTP_ENROLLED")
            for name in ("close","flow","password","otp","client","enable"):trial.stage(name)
            trial.renew()
            def verifier(issuer=ISSUER,audience="sv-api",path=trial.path):
                return AccessTokens(tenant_id="00000000-0000-4000-8000-000000000001",issuer=issuer,audience=audience,
                                    client_ids=["sv-portal"],jwks_file=path)
            v=verifier()
            p=page()
            result,_=trial.authorize(p)
            ordinary=result["access_token"]
            u=v.verify(ordinary)
            assert u.auth_time and set(u.amr)=={"pwd","otp"}
            refuse(v.verify_approval,ordinary)
            refuse(verifier(audience="wrong-api").verify,ordinary)
            other=ISSUER+"-other"
            wrong=trial.folder/"other.json"
            wrong.write_text(json.dumps(dict(json.loads(trial.path.read_bytes()),issuer=other)))
            refuse(verifier(issuer=other,path=wrong).verify,ordinary)
            trial.step("NORMAL_LOGIN_WRONG_AUDIENCE_ISSUER_REFUSED")
            logout=httpx.post(OIDC+"logout",data={"client_id":"sv-portal","refresh_token":result["refresh_token"]})
            assert logout.status_code==204
            trial.authorize(p,silent=True)
            p.close()
            trial.step("LOGOUT_OK")
            p=page()
            answer,nonce=trial.authorize(p,approve=True)
            token=answer["access_token"]
            identity=v.verify_approval(token)
            assert identity.approval_nonce==nonce and identity.auth_time and set(identity.amr)=={"pwd","otp"}
            refuse(v.verify,token)
            trial.step("APPROVAL_PWD_OTP_NONCE_OK")
            p.close()
            trial._kc("create","components","-r","saintvision","-f","-",record=dict(
                name="trial-rotation",providerId="rsa-generated",providerType="org.keycloak.keys.KeyProvider",
                parentId=trial.rid,config={"priority":["200"],"enabled":["true"],"active":["true"],
                                          "algorithm":["RS256"],"keySize":["2048"]}))
            trial.step("NEW_SIGNING_KEY")
            trial._kc("update","realms/saintvision","-n","-f","-",record=dict(
                      ssoSessionMaxLifespan=75,ssoSessionIdleTimeout=60,accessTokenLifespan=35))
            p=page()
            answer,_=trial.authorize(p)
            fresh=answer["access_token"]
            assert jwt.get_unverified_header(fresh)["kid"]!=jwt.get_unverified_header(ordinary)["kid"]
            refuse(v.verify,fresh)
            trial.renew()
            assert v.verify(fresh).principal==u.principal and v.verify(ordinary).principal==u.principal
            trial.step("ROTATION_AND_JWKS_REFRESH_OK")
            time.sleep(80)
            refuse(v.verify,fresh)
            trial.authorize(p,silent=True)
            trial.step("TOKEN_AND_SESSION_EXPIRED_OK")

if __name__=="__main__":
    try:main()
    except Exception as exc:
        print("STOP",type(exc).__name__,[(Path(x.filename).name,x.lineno) for x in traceback.extract_tb(exc.__traceback__)][-8:])
        raise SystemExit(1) from None
