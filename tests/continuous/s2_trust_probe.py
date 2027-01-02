import os,sys,time,tempfile,subprocess,ssl
from pathlib import Path
from playwright.sync_api import sync_playwright
import trial_tls,trial_realm

assert os.environ["RUNNER_ENVIRONMENT"]=="github-hosted" and os.geteuid()==0
original=os.environ["HOME"]
print("S2_PARENT_HOME_IS_ROOT",int(original=="/root"),flush=True)
with tempfile.TemporaryDirectory() as d:
    p=Path(d)
    trial_tls.tls(p)
    subprocess.run(["openssl","verify","-verify_hostname","portal.sv.lan","-CAfile",p/"ca.crt",p/"server.crt"],check=True,capture_output=True)
    with trial_tls.receiver(p),sync_playwright() as pw:
        for mode,home in [("as_run",original),("root","/root"),("as_run_repeat",original),("root_repeat","/root")]:
            browser=pw.chromium.launch(headless=True,args=[*trial_tls.ARGS,"--no-proxy-server"],env=dict(os.environ,HOME=home))
            try:
                page=browser.new_page()
                try:
                    r=page.goto("https://portal.sv.lan/callback")
                    print("S2_TLS",mode,r.status,int(page.get_by_text("Trial enrollment received",exact=True).count()==1),flush=True)
                except Exception as exc:print("S2_TLS",mode,trial_realm.category(exc),flush=True)
            finally:browser.close()
print("S2_TLS_CONTROL_ONLY NO_LOGIN NOT_ACCEPTANCE")
