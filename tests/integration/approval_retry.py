from approval_login_trial import Trial, ACTOR, REALM, checks, check, invoke
from test_approval_only_postgres import transition, kill
from test_approvals import approval
from inv.identity import AccessTokens
from inv.approval_only import create
from inv.app import create_app
from fastapi import FastAPI
from fastapi.testclient import TestClient
from official_install import served_prod_app, free_port
from test_portal_login_journey_harness import _generate_server_cert, _generate_test_ca
from render_portal_idp_config import render_security_headers
from playwright.sync_api import sync_playwright, expect
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from contextlib import contextmanager
from pathlib import Path
from uuid import uuid4
import hashlib,json,os,psycopg,pytest,re,subprocess,tempfile,time,traceback,httpx

def setup(login, tmp, a, token):
    e=a.e
    a.jwt=SimpleNamespace(subject=lambda actor:login.api.verify(token).principal.subject_id)
    a.headers=lambda key:{"Authorization":"Bearer "+token,"Idempotency-Key":key}
    e.db.approval_origin=login.origin
    with TestClient(create_app(e.db,login.api,allowed_origins=[login.origin])) as a.client:
        gate=[1,kill(a,True)]
    old=json.dumps(dict(planDigest="a"*64)).encode()
    prev=dict(operation=str(uuid4()),digest=hashlib.sha256(old).hexdigest(),phase="prepared",checkpoint="e"*64)
    scope=e.tenant+"/"+e.epoch
    common=dict(epoch=e.epoch,operation=str(uuid4()),approvalMode="single-operator",approvalModeVersion=1)
    plan=dict(common,purpose="saintvision/node-fleet-founding/issuance/v1",tenant=e.tenant,
              requester=str(uuid4()),expires=(datetime.now(timezone.utc)+timedelta(hours=1)).isoformat(),
              renewal={},control={"spki":"0"*64},members={f"node{i}":{"spki":str(i)*64} for i in range(1,6)})
    raw=json.dumps(plan,sort_keys=True,separators=(",",":")).encode()
    digest=hashlib.sha256(raw).hexdigest()
    options=dict(common,purpose="leaf-issuance",newLeaf=True,planDigest=digest,documentDigest=digest,predecessor=prev,kill=gate)
    with psycopg.connect(e.owner) as conn:
        conn.execute("INSERT INTO sv_transition.operations VALUES(%s,%s,NULL,%s,%s,'prepared')",(scope,prev["operation"],prev["digest"],"a"*64))
        conn.execute("INSERT INTO sv_transition.fleet_foundings VALUES(%s,%s,'begin',%s)",(scope,prev["operation"],old))
        conn.execute("SELECT set_config('inv.tenant_id',%s,false)",(e.tenant,))
        before=time.monotonic()
        doc,request_id=conn.execute("SELECT document_id,request_id FROM inv.register_single_document(%s,%s,%s,%s)",(e.tenant,"leaf-issuance",plan["operation"],raw)).fetchone()
        from single_operator_db import pass_wait
        pass_wait(conn,e.tenant,request_id)
    return create(e.db,login.api,options,[login.origin]), str(doc), plan, raw, digest, request_id

@contextmanager
def gateway(login,tmp,port,app):
    cp=free_port()
    key,ca,pem,_=_generate_test_ca("Disposable Upstream")
    _,crt,priv=_generate_server_cert(key,ca,"cp.sv.lan")
    for name,value in [("server-chain.pem",crt),("server-key.pem",priv),("ca-bundle.crt",pem)]:
        (tmp/name).write_bytes(value)
    root=Path("deploy/intranet/portal")
    dist=Path("apps/web/dist").resolve()
    (dist/"auth-config.js").write_text(login.config)
    (tmp/"security-headers.conf").write_text(render_security_headers((root/"security-headers.conf").read_text(),"https://idp.test:8443"))
    (tmp/"upstream.conf").write_text((root/"conf.d/upstream.conf").read_text().replace("cp.sv.lan:443",f"127.0.0.1:{cp}"))
    tls=login.tls["portal.test"]
    config=(root/"nginx.conf").read_text()
    for old,new in [("/etc/nginx/certs/portal.crt",tls/"server-chain.pem"),("/etc/nginx/certs/portal.key",tls/"server-key.pem"),
                    ("/etc/nginx/certs/ca-bundle.crt",tmp/"ca-bundle.crt"),("/etc/nginx/conf.d/",str(tmp)+"/"),
                    ("/etc/nginx/security-headers.conf",tmp/"security-headers.conf"),("/usr/share/nginx/html",dist),
                    ("listen 80;",f"listen 127.0.0.1:{free_port()};"),("listen [::]:80;",""),
                    ("listen 443 ssl;",f"listen 127.0.0.1:{port} ssl;"),("listen [::]:443 ssl;",""),
                    ("/dev/stdout",tmp/"access"),("/dev/stderr",tmp/"errors")]:
        config=config.replace(old,str(new))
    conf=tmp/"nginx.conf"
    conf.write_text(config)
    with served_prod_app(app,cp,tmp):
        nginx=subprocess.Popen(["/usr/sbin/nginx","-c",str(conf),"-g","daemon off;"],stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
        try:
            for _ in range(50):
                assert nginx.poll() is None
                try:
                    if httpx.get(login.origin+"/healthz").is_success:break
                except httpx.TransportError:pass
                time.sleep(.1)
            check("nginx",httpx.get(login.origin+"/").is_success)
            yield
        finally:
            nginx.terminate()
            nginx.wait(timeout=10)

def journey(tmp,mp,a):
    port=free_port()
    login=Trial(tmp,port,mp)
    login.api=AccessTokens(tenant_id=a.e.tenant,issuer=login.issuer,audience=login.audience,client_ids=[login.client_id],jwks_file=login.path)
    check("version",b"Keycloak 26.4.7" in login._command("docker","exec","sv-idp","/opt/keycloak/bin/kc.sh","--version"))
    for name in login.actors:
        login.write("update","users/"+login.subject(name),{"requiredActions":[]})
    private=tmp/"state"
    private.mkdir(mode=0o700)
    for k,v in dict(REALM=REALM,ORIGIN=login.origin,OWNER_ID=login.subject(ACTOR),PRIVATE=str(private),
        IDP_ID=login._command("docker","inspect","--format","{{.Id}}","sv-idp").decode().strip(),
        REALM_ID=json.loads(login._kc("get","realms/"+REALM,"--fields","id"))["id"]).items():mp.setenv(k,v)
    invoke("inspect")
    mp.setenv("IMPACT_ACCEPTED","yes")
    invoke("open")
    invoke("assign")
    with sync_playwright() as pw:
        browser=login.browser=pw.chromium.launch(env={**os.environ,"HOME":str(login.home)})
        initial=FastAPI()
        login.add_return_address(initial)
        with served_prod_app(initial,port,login.tls["portal.test"]):
            token=login._ask_token(ACTOR)
        for step in ("close","flow","password","otp","client","enable"):invoke(step)
        check("installed",True)
        app,doc,plan,raw,digest,request_id=setup(login,tmp,a,token)
        check("registered",True)
        logs=[]
        forbidden={token,*login.passwords.values()}
        checks["private_referer"]=True
        def request(req):
            if re.search(r"[?&#](?:access_token|id_token|refresh_token|code)=",req.headers.get("referer","")):
                checks["private_referer"]=False
        def response(r):
            if r.url.endswith("/v1/operations/approval-mode"):
                if r.status!=200:
                    checks["mode_http_"+str(r.status)]=True
            for path,name in (("/callback?","portal_headers"),("/approval-callback?","approval_headers")):
                if r.url.startswith(login.origin+path):
                    policies=[v.strip() for h in r.header_values("referrer-policy") for v in re.split(r"[,\n]",h) if v.strip()]
                    checks[name]=checks.get(name,True) and policies[-1:]==["no-referrer"] and "no-store" in r.header_values("cache-control")
            if r.url.endswith("/protocol/openid-connect/token") and r.ok:
                data=r.json()
                forbidden.update(data[k] for k in ("access_token","refresh_token","id_token") if data.get(k))
        def scan(p):
            storage=p.evaluate("JSON.stringify([localStorage, sessionStorage])")
            visible=[p.url,p.locator("body").inner_text(),storage,*logs]
            if re.search(r'"(?:verifier|code_verifier|access_token|refresh_token|id_token)"',storage.replace(chr(92),"")):
                return False
            if re.search(r"[?&#](?:code|access_token|refresh_token|id_token|state)=",p.url):
                return False
            if p.evaluate("async () => (await indexedDB.databases()).length > 0"):
                checks["database_present"]=True
            for file in (tmp/"access",tmp/"errors"):
                if file.exists():visible.append(file.read_text())
            if any(re.search(r"[?&#](?:code|id_token|access_token|refresh_token)=",s) for s in visible):
                return False
            return not any(value in s for s in visible for value in forbidden) and not re.search(r'eyJ[\w-]+\.eyJ[\w-]+\.'," ".join(visible))
        mode=login.origin+"/v1/operations/approval-mode"
        def denied(r):
            return r.status==503 and r.json().get("code")=="AUTH-0031"
        def lock(conn):
            assert conn.execute("SELECT pg_try_advisory_xact_lock(hashtextextended(%s,0))",(a.e.tenant+"/"+a.e.epoch,)).fetchone()==(True,)
        def count():
            with psycopg.connect(a.e.owner) as q:
                q.execute("SELECT set_config('inv.tenant_id',%s,true)",(a.e.tenant,))
                return q.execute("SELECT count(*) FROM inv.single_decisions WHERE tenant_id=%s AND request_id=%s",(a.e.tenant,request_id)).fetchone()[0]
        def enter(which):
            ctx=browser.new_context(viewport={"width":1550,"height":980},accept_downloads=True)
            p=ctx.new_page()
            p.on("console",lambda m:logs.append(m.text))
            p.on("pageerror",lambda err:logs.append(str(err)))
            p.on("response",response)
            p.on("request",request)
            replies=[]
            navigations=[]
            writes=[]
            p.on("framenavigated",lambda f:navigations.append(True) if f==p.main_frame else None)
            p.on("response",lambda r:replies.append(r) if r.url==mode else None)
            p.on("request",lambda req:writes.append(True) if req.url.endswith(("/decision","/challenge")) else None)
            with psycopg.connect(a.e.owner) as holder:
                armed=True
                def before_read(route):
                    nonlocal armed
                    if armed:
                        lock(holder)
                        armed=False
                    route.continue_()
                p.route(mode,before_read)
                p.goto(login.origin+"/")
                p.get_by_role("button",name="조직 계정으로 로그인").click()
                login.sign_in(p,ACTOR)
                p.get_by_role("button",name="보안·감사 (S08)").click()
                panel=p.get_by_test_id("approval-mode-panel")
                alert=p.get_by_test_id("approval-mode-failure")
                expect(alert).to_contain_text("AUTH-0031")
                expect(alert).to_contain_text("저절로 다시 읽습니다")
                expect(panel.get_by_test_id("approval-mode-hold")).to_contain_text("AUTH-0031")
                check(which+"_reason",not armed and bool(replies) and all(denied(r) for r in replies))
                expect(panel).to_have_attribute("data-mode","unknown")
                controls=p.locator('[data-testid="approval-confirm-approve"],[data-testid="single-approval-login"],[data-testid="containment-approve"]')
                checks[which+"_absent"]=not controls.count()
                check(which+"_blocked",not writes and not p.get_by_test_id("single-document-id").count()
                      and not p.locator('button:enabled[data-testid="single-approval-login"],button:enabled[data-testid="approval-confirm-approve"],button:enabled[data-testid="containment-approve"]').count()
                      and not p.get_by_role("button",name="승인",exact=True).count() and count()==0)
                before=len(navigations)
                if which=="manual":
                    with p.expect_response(lambda r:r.url==mode,timeout=10000) as again:
                        pass
                    check("second_failure",denied(again.value))
                    expect(p.get_by_test_id("approval-mode-retry")).to_have_text("다시 시도")
                holder.commit()
                with p.expect_response(lambda r:r.url==mode and r.status==200,timeout=12000) as ok:
                    if which=="manual":
                        p.get_by_test_id("approval-mode-retry").click(timeout=2000)
                assert ok.value.json()["approvalMode"]=="single-operator"
                expect(panel).to_have_attribute("data-mode","single-operator")
                expect(alert).not_to_be_visible()
                check(which+"_recovered",len(navigations)==before and not writes and scan(p))
            p.get_by_test_id("single-document-id").fill(doc)
            p.get_by_test_id("single-document-open").click()
            expect(p.get_by_test_id("single-document")).to_contain_text(digest,timeout=15000)
            expect(p.get_by_test_id("single-approval-login")).to_be_enabled(timeout=15000)
            check(which+"_ready",len(navigations)==before)
            return p
        with gateway(login,tmp,port,app):
            enter("auto").context.close()
            def review():
                p=enter("manual")
                p.get_by_test_id("single-approval-login").click()
                p.locator("#password").wait_for()
                p.wait_for_timeout(1200)
                user=p.locator("#username")
                if user.is_visible() and user.is_editable():
                    user.fill("ci."+ACTOR)
                p.locator("#password").fill(login.passwords[ACTOR])
                p.locator("#kc-login").click()
                p.locator("#otp").wait_for()
                import hmac
                while int(time.time()//30)==login.ticks[ACTOR] or time.time()%30>25:
                    p.wait_for_timeout(500)
                tick=login.ticks[ACTOR]=int(time.time()//30)
                mac=hmac.digest(login.seeds[ACTOR],tick.to_bytes(8,"big"),"sha1")
                pos=mac[-1]&15
                number=f"{(int.from_bytes(mac[pos:pos+4],'big')&0x7fffffff)%1000000:06d}"
                p.locator("#otp").fill(number)
                p.locator("#kc-login").click()
                check("password_otp",True)
                expect(p.get_by_test_id("approval-confirm-digest")).to_have_text(digest,timeout=15000)
                assert raw.decode() in p.locator("body").inner_text()
                check("otp_not_retained",number not in p.url+p.locator("body").inner_text()+p.evaluate("JSON.stringify([localStorage,sessionStorage])"))
                assert p.url==login.origin+"/approval-callback"
                assert not p.evaluate("!!sessionStorage.getItem('saintvision.approval.transaction')")
                check("clean_callback",scan(p))
                return p
            p=review()
            approve=p.get_by_test_id("approval-confirm-approve")
            confirm=p.get_by_test_id("approval-confirm")
            reread=p.get_by_test_id("approval-confirm-reread")
            expect(approve).to_be_enabled()
            results=[]
            p.on("response",lambda r:results.append(r.status) if r.url.endswith("/decision") else None)
            with psycopg.connect(a.e.owner) as holder:
                lock(holder)
                with p.expect_response(lambda r:r.url.endswith("/decision")) as attempt:
                    approve.click()
                check("decision_refused",denied(attempt.value) and count()==0)
                expect(confirm).to_have_attribute("data-phase","unconfirmed")
                expect(reread).to_have_text("승인 상태 다시 확인")
                expect(confirm).to_contain_text("두 번 승인되지 않습니다")
                check("uncertain_blocked",not approve.count() and scan(p))
                with p.expect_response(lambda r:r.url.endswith("/"+doc)) as read:
                    reread.click()
                check("reread_refused",denied(read.value) and count()==0 and results==[503])
                expect(p.get_by_test_id("approval-confirm-problem")).to_be_visible()
            reread.click()
            expect(confirm).to_have_attribute("data-phase","review")
            expect(approve).to_be_enabled()
            check("no_automatic_vote",count()==0 and results==[503])
            approve.click()
            expect(confirm).to_have_attribute("data-phase","done",timeout=15000)
            p.wait_for_timeout(1000)
            check("one_decision",count()==1 and results==[503,200] and not approve.count() and scan(p))
            p.context.close()
        browser.close()
@pytest.mark.postgres
def test_product_login(approval, transition):
    assert os.environ.get("RUNNER_ENVIRONMENT") == "github-hosted"
    assert os.environ["GITHUB_REF"] == "refs/heads/ci/codex/single-approval-browser"
    assert not any(k.startswith("SV_IDP_") for k in os.environ)
    os.umask(0o077)
    output = Path(os.environ["RUNNER_TEMP"]) / "claims-check.json"
    try:
        with tempfile.TemporaryDirectory() as folder, pytest.MonkeyPatch.context() as mp:
            journey(Path(folder), mp, approval)
        checks["completed"] = True
    except Exception as error:
        import traceback
        for frame in traceback.extract_tb(error.__traceback__):
            if frame.filename.endswith(("approval_retry.py","approval_browser.py","test_approval_only_postgres.py","card25_real_login.py","approval_login_trial.py")):
                checks["line_" + str(frame.lineno)] = False
        raise
    finally:
        checks.setdefault("completed", False)
        output.write_text(json.dumps(checks))
