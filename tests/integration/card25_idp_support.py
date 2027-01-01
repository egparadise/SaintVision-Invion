"""Ephemeral real realm. No token or credential output."""
import base64, hashlib, hmac, json, os, secrets, subprocess, time, grp, sys
from pathlib import Path
from queue import Queue
from urllib.parse import urlencode
import httpx
from playwright.sync_api import expect
from render_portal_idp_config import render

ISSUER = "https://idp.test:8443/realms/saintvision"
OIDC = ISSUER + "/protocol/openid-connect/"
actors = ("requester", "approver1", "approver2", "viewer", "unassigned")
facts = {}


def phase(step):
    facts["step"] = step
    print("CHECK", step, flush=True)


def command(*args, data=None, **env):
    proc = subprocess.run(args, input=data, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                          env={**os.environ, **env}, timeout=460)
    if proc.returncode:
        facts["commandExit"] = proc.returncode
        for marker in [b"permission denied", b"manifest unknown", b"not found", b"unauthorized", b"too many requests", b"timeout", b"idp did not answer", b"invalid", b"connection refused", b"cannot connect", b"denied", b"not allowed", b"forbidden", b"unavailable"]:
            if marker in proc.stderr.lower():
                facts["reason"]=marker.decode()
                break
        raise RuntimeError("setup failed")
    return proc.stdout


def kc(*args, record=None):
    return command("docker", "exec", "-i", "sv-idp", "/opt/keycloak/bin/kcadm.sh", *args,
                   data=json.dumps(record).encode() if record else b"")


def start(folder, origin):
    global config
    phase("trust")
    folder.mkdir(mode=0o700)
    ca = folder / "ca.crt"
    key = folder / "server-key.pem"
    cert = folder / "server-chain.pem"
    command("openssl","req","-x509","-newkey","rsa:2048","-nodes","-days","1","-subj","/CN=TestRoot","-keyout",folder/"root.key","-out",ca)
    command("openssl","req","-newkey","rsa:2048","-nodes","-subj","/CN=portal.test","-keyout",key,"-out",folder/"leaf.csr")
    ext = folder / "ext"
    ext.write_text("subjectAltName=DNS:idp.test,DNS:portal.test\nextendedKeyUsage=serverAuth\n")
    command("openssl","x509","-req","-in",folder/"leaf.csr","-CA",ca,"-CAkey",folder/"root.key","-CAcreateserial","-days","1","-extfile",ext,"-out",cert)
    os.environ["SSL_CERT_FILE"] = str(ca)
    for path in (".pki/nssdb", ".local/share/pki/nssdb"):
        db = Path.home()/path
        db.mkdir(parents=True, exist_ok=True)
        if not (db/"cert9.db").exists():
            command("certutil","-N","--empty-password","-d","sql:"+str(db))
        command("certutil","-A","-n","Journey","-t","C,,","-i",ca,"-d","sql:"+str(db))
    phase("pinned-start")
    home = "/tmp/card25-" + secrets.token_hex(8)
    command("sudo","install","-o","1000","-m700","-d",home,home+"/cert")
    for source in (key,cert):
        command("sudo","install","-o","1000","-m400",source,home+"/cert/"+source.name)
    command("sudo","install","-o","1000","-m500","deploy/intranet/idp-up.sh",home+"/start")
    command("sudo","setpriv","--reuid=1000","--regid="+str(grp.getgrnam("docker").gr_gid),"--clear-groups",
            "env","HOME="+home,"SV_IDP_HOME="+home,"SV_IDP_CERT_DIR="+home+"/cert",
            "SV_IDP_HOSTNAME_URL="+ISSUER.split("/realms")[0],"SV_IDP_HTTPS_PORT=127.0.0.1:8443","bash",home+"/start")
    phase("pinned-realm")
    account_file = folder/"accounts"
    account_file.touch(mode=0o600)
    account_file.write_text("".join(f"SV_USER{i}=ci.{a}\nSV_USER{i}_PASSWORD={codes[a]}\n" for i,a in enumerate(actors[:2],1)))
    try:
        command("bash","deploy/intranet/idp-realm.sh", SV_IDP_USERS_ENV=str(account_file),
                SV_IDP_PORTAL_ORIGINS=origin, SV_REALM_CHECKER=str(Path("tools/check_idp_realm_config.py").resolve()))
    finally:
        account_file.unlink()
    phase("enrollment")
    for a in actors[2:]:
        kc("create","users","-r","saintvision","-f","-",record=dict(username="ci."+a,enabled=True,
           firstName="Test",lastName=a,email="ci."+a+"@example.test",emailVerified=True,
           credentials=[dict(type="password",value=codes[a],temporary=False)]))
    users=json.loads(kc("get","users","-r","saintvision","--fields","id,username"))
    subjects={a: next(u["id"] for u in users if u["username"]=="ci."+a) for a in actors}
    assert len(set(subjects.values()))==5
    for uid in subjects.values():
        kc("update","users/"+uid,"-r","saintvision","-f","-",record={"requiredActions":["CONFIGURE_TOTP"]})
    phase("discovery")
    public=httpx.get(OIDC+"certs").raise_for_status().json()
    discovery=httpx.get(ISSUER+"/.well-known/openid-configuration").raise_for_status().json()
    config=render("cutover",discovery=discovery,live_jwks=public,issuer=ISSUER,redirect_uri=origin+"/callback")["auth-config.js"]
    command(sys.executable,"tools/make_oidc_trust_bundle.py","--issuer",ISSUER,"--jwks-url",OIDC+"certs","--output",folder/"trust.json")
    facts["realRealmAndVerifiedTLS"]=True
    return subjects


codes={a:secrets.token_hex(24) for a in actors}
seeds={}
ticks={}
responses=Queue()


def callback(app):
    @app.get("/setup-return")
    def receive(state: str, code: str):
        responses.put((state,code))
        return {"received":True}


def authenticate(page,a):
    phase("password-"+a)
    def enter(value):
        page.locator("#username").fill("ci."+a)
        page.locator("#password").fill(value)
        page.locator("#kc-login").click()
    if a=="requester" and not seeds:
        enter(secrets.token_hex(24))
        expect(page.locator("#input-error, #input-error-username, #input-error-password")).to_be_visible()
        assert responses.empty()
        expect(page.locator("#username")).to_be_visible()
        facts["badPasswordRejected"]=True
    enter(codes[a])
    enrolling=a not in seeds
    phase(("enroll-" if enrolling else "otp-")+a)
    if enrolling:
        page.locator("#mode-manual").click()
        raw=page.locator("#kc-totp-secret-key").inner_text().replace(" ","").strip()
        seeds[a]=base64.b32decode(raw+"="*(-len(raw)%8),casefold=True)
        page.locator("#userLabel").fill("authenticator")
    field=page.locator("#totp" if enrolling else "#otp")
    expect(field).to_be_visible()
    while int(time.time()//30)==ticks.get(a) or time.time()%30>25:
        page.wait_for_timeout(500)
    ticks[a]=int(time.time()//30)
    digest=hmac.digest(seeds[a],ticks[a].to_bytes(8,"big"),"sha1")
    i=digest[-1]&15
    field.fill(f"{(int.from_bytes(digest[i:i+4],'big')&0x7fffffff)%1000000:06d}")
    page.locator("#saveTOTPBtn" if enrolling else "#kc-login").click()


def setup_session(browser,a,origin):
    ctx=browser.new_context()
    try:
        page=ctx.new_page()
        state=secrets.token_urlsafe(32)
        verifier=secrets.token_urlsafe(48)
        challenge=base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).decode().rstrip("=")
        args=dict(client_id="sv-portal", redirect_uri=origin+"/setup-return")
        page.goto(OIDC+"auth?"+urlencode(dict(args,response_type="code",scope="openid inv.api",state=state,
                  code_challenge=challenge,code_challenge_method="S256",nonce=secrets.token_urlsafe(32))))
        authenticate(page,a)
        page.wait_for_url(origin+"/setup-return*")
        returned,code=responses.get(timeout=5)
        assert hmac.compare_digest(returned,state)
        return httpx.post(OIDC+"token",data=dict(args,code=code,code_verifier=verifier,
                          grant_type="authorization_code")).raise_for_status().json()["access_token"]
    finally:
        ctx.close()
