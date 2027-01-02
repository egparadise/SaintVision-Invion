"""On the isolated PC3 test runner only. Start before creating Chromium."""
from contextlib import contextmanager
import os, subprocess
from pathlib import Path

ARGS=['--host-resolver-rules=MAP portal.sv.lan 127.0.0.1']

def cmd(*args,**kw):
    subprocess.run(args,check=True,capture_output=True,timeout=45,**kw)

def trust(ca,name):
    folder=Path('/root/.pki/nssdb')
    folder.mkdir(parents=True,exist_ok=True)
    store='sql:'+str(folder)
    if not (folder/'cert9.db').exists():cmd('certutil','-N','--empty-password','-d',store)
    cmd('certutil','-A','-d',store,'-t','C,,','-n',name,'-i',ca)

def tls(p):
    def ssl(*args):cmd('openssl',*args,cwd=p)
    ssl('req','-x509','-newkey','rsa:3072','-nodes','-days','2','-subj','/CN=Trial portal CA','-addext','basicConstraints=critical,CA:TRUE','-keyout','ca.key','-out','ca.crt')
    ssl('req','-new','-newkey','rsa:2048','-nodes','-subj','/CN=127.0.0.1','-keyout','server.key','-out','req')
    (p/'ext').write_text('subjectAltName=IP:127.0.0.1,DNS:portal.sv.lan\nbasicConstraints=critical,CA:FALSE\nextendedKeyUsage=serverAuth\n')
    ssl('x509','-req','-in','req','-CA','ca.crt','-CAkey','ca.key','-CAcreateserial','-days','1','-extfile','ext','-out','server.crt')
    (p/'ca.key').unlink()
    trust(p/'ca.crt','trial-portal')
    (p/'enroll.conf').write_text(f"""user root;
pid {p}/enroll.pid;
error_log /dev/null crit;
events {{}}
http {{
    access_log off;
    server {{
        listen 127.0.0.1:443 ssl;
        server_name portal.sv.lan;
        ssl_certificate {p}/server.crt;
        ssl_certificate_key {p}/server.key;
        location = /callback {{ default_type text/html; add_header Cache-Control no-store; return 200 '<body>Trial enrollment received</body>'; }}
        location / {{ return 404; }}
    }}
}}""")

def prepare(p,login_ca):
    assert os.environ.get('RUNNER_ENVIRONMENT')=='github-hosted' and os.environ.get('GITHUB_ACTIONS')=='true'
    assert os.geteuid()==0 and p.resolve()==p and not any(p.iterdir())
    assert p.stat().st_uid==0 and p.stat().st_mode & 0o777==0o700
    tls(p)
    trust(login_ca,'trial-login')

@contextmanager
def receiver(p):
    cmd('nginx','-c',p/'enroll.conf')
    try:yield
    finally:cmd('nginx','-c',p/'enroll.conf','-s','quit')
