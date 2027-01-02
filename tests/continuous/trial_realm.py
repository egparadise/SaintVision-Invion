"""Hosted trial only. Keep this one object from S2 to S7. Do not serialize it."""
import base64, hmac, secrets, time
from urllib.parse import urlencode, urlsplit, parse_qs

ORIGIN='https://127.0.0.1:18443'

import sys,ssl,re,http.client
def event(*fields):
    print("S2_OBS",int(time.time()),*fields,flush=True,file=sys.__stdout__)

def category(err):
    msg=str(err)
    for code in ("ERR_CERT_DATE_INVALID","ERR_CERT_AUTHORITY_INVALID","ERR_CERT_COMMON_NAME_INVALID","ERR_CONNECTION_REFUSED","ERR_CONNECTION_RESET","ERR_CONNECTION_CLOSED","ERR_CONNECTION_TIMED_OUT","ERR_NAME_NOT_RESOLVED","ERR_ADDRESS_UNREACHABLE","ERR_SSL_PROTOCOL_ERROR","ERR_TOO_MANY_REDIRECTS","ERR_ABORTED","ERR_FAILED","ERR_EMPTY_RESPONSE","ERR_NETWORK_CHANGED","ERR_TIMED_OUT","ERR_HTTP_RESPONSE_CODE_FAILURE"):
        if "net::"+code in msg:return code
    return next((s for s in ("TimeoutError","AssertionError","ValueError","SSLCertVerificationError","ConnectionRefusedError","Error","gaierror") if type(err).__name__==s),"OTHER")

def readiness(ctx,point):
    started=time.monotonic()
    conn=None
    try:
        conn=http.client.HTTPSConnection("login.test",443,context=ssl.create_default_context(cafile=str(ctx["login_ca"])),timeout=4)
        conn.connect()
        left=int(ssl.cert_time_to_seconds(conn.sock.getpeercert()["notAfter"])-time.time())
        conn.request("GET","/realms/saintvision/.well-known/openid-configuration")
        r=conn.getresponse()
        import json
        same=r.status==200 and json.loads(r.read(262144)).get("issuer")==ctx["issuer"]
        event("DISCOVERY",point,"http",r.status,"issuer_match",int(same),"tls_left_s",left,"elapsed_ms",int(1000*(time.monotonic()-started)))
    except Exception as exc:event("DISCOVERY",point,"error",category(exc))
    finally:
        if conn:conn.close()

class TrialLogin:
    tick=None
    def __init__(self,issuer,password,log):
        assert issuer=='https://login.test/realms/saintvision' and password
        self.issuer=issuer
        self.password=password
        self.log=log

    def enroll(self,browser):
        assert not hasattr(self,'seed')
        old='https://portal.sv.lan'
        page=browser.new_page()
        began=time.monotonic()
        step="navigation"
        def report_response(response):
            if response.request.is_navigation_request():
                host=urlsplit(response.url).hostname
                event("HTTP","issuer" if host=="login.test" else "callback" if host=="portal.sv.lan" else "other",response.status)
        page.on("response",report_response)
        event("ENROLL_START","issuer_match",int(self.issuer=="https://login.test/realms/saintvision"),"access_token_left_s","NOT_ISSUED")
        state=secrets.token_urlsafe(32)
        try:
            page.goto(self.issuer+'/protocol/openid-connect/auth?'+urlencode(dict(client_id='sv-portal',redirect_uri=old+'/callback',
                response_type='code',response_mode='query',scope='openid inv.api',state=state,nonce=secrets.token_urlsafe(32),
                code_challenge=secrets.token_urlsafe(32),code_challenge_method='S256')))
            step="form"
            event("NAVIGATION_OK","elapsed_ms",int(1000*(time.monotonic()-began)))
            self.sign_in(page,'requester',True)
            step="callback"
            page.wait_for_url(lambda u:u.split('?',1)[0]==old+'/callback')
            query=parse_qs(urlsplit(page.url).query)
            assert query.get('state')==[state] and len(query.get('code',[]))==1 and not query.get('error')
            page.get_by_text('Trial enrollment received',exact=True).wait_for()
            return True
        except Exception as exc:
            event("ENROLL_ERROR",step,category(exc),"elapsed_ms",int(1000*(time.monotonic()-began)),"access_token_left_s","NOT_ISSUED")
            codes=['#password','#otp','#totp','#input-error','#kc-error-message','#kc-info-message','#kc-register-form','#kc-logout']
            self.log('DIAG','ENROLL',urlsplit(page.url).hostname=='login.test',[i for i,sel in enumerate(codes) if page.locator(sel).count()])
            raise RuntimeError('enrollment failed') from None
        finally:page.close()

    def sign_in(self,page,actor,first=False):
        assert actor=='requester'
        page.locator('#password').wait_for()
        user=page.locator('#username')
        if user.is_visible() and user.is_editable():user.fill('trial.owner')
        page.locator('#password').fill(self.password)
        page.locator('#kc-login').click()
        if first:
            page.locator('#mode-manual').click()
            raw=''.join(page.locator('#kc-totp-secret-key').inner_text().split())
            self.seed=base64.b32decode(raw+'='*(-len(raw)%8),casefold=True)
            page.locator('#userLabel').fill('trial')
        field=page.locator('#totp' if first else '#otp')
        field.wait_for()
        while self.tick==int(time.time()//30) or time.time()%30>24:page.wait_for_timeout(350)
        self.tick=int(time.time()//30)
        mac=hmac.digest(self.seed,self.tick.to_bytes(8,'big'),'sha1')
        i=mac[-1]&15
        field.fill(f"{(int.from_bytes(mac[i:i+4],'big')&0x7fffffff)%1000000:06d}")
        page.locator('#saveTOTPBtn' if first else '#kc-login').click()
    def login(self,page):
        page.goto(ORIGIN+'/')
        page.get_by_role('button',name='조직 계정으로 로그인').first.click()
        self.sign_in(page,'requester')
        page.get_by_role('button',name='로그아웃').first.wait_for()
        self.log('PORTAL_LOGIN_OK')
