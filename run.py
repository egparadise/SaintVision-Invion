import subprocess as sp, os, json, sys, hashlib, tempfile, pathlib, shutil
from pathlib import Path
R=Path.cwd()
B=R/'bin'
B.mkdir()
os.environ.update(PATH=str(B)+':'+os.environ['PATH'],OPERATOR='fixture',SOURCE_OID='42',TARGET_SERVICE='target',PGDATABASE='target',SOURCE_DSN='fixture',INV_RELEASE_BACKUP_RECEIPT='fixture',INV_RELEASE_ROLLBACK_MANIFEST='fixture')
def cmd(*a,**kw):
 return sp.check_output(a,stderr=sp.DEVNULL,**kw).decode().strip()
def put(p,s,mode=0o600):
 p=Path(p);p.parent.mkdir(parents=True,exist_ok=True);p.write_text(s);p.chmod(mode)
def stub(n,s):put(B/n,'#!/bin/bash\n'+s+'\n',0o755)

stub('docker','''set -eu
if cmp -s "$CURRENT/fullchain.pem" "$NEXT/fullchain.pem"; then mode=new; else mode=old; fi
case "$*" in
 *"nginx -t") action=test;;
 *"nginx -s reload") action=reload;;
 *) exit 91;;
esac
echo "$mode-$action" >> "$TRACE"
if [[ "$mode-$action" == "$FAIL" ]]; then exit 9; fi
if [[ "$action" == test ]]; then
 /usr/sbin/nginx -p "$PWD/" -c "$PWD/n.conf" -t
else
 /usr/sbin/nginx -p "$PWD/" -c "$PWD/n.conf" -s reload
fi
''')
stub('curl','''set -eu
if cmp -s "$CURRENT/fullchain.pem" "$NEXT/fullchain.pem"; then mode=new; else mode=old; fi
echo "$mode-probe" >> "$TRACE"
if [[ "$mode-probe" == "$FAIL" ]]; then /usr/bin/curl "$@" && exit 22; exit 92; fi
exec /usr/bin/curl "$@"''')
def cert(folder):
 folder.mkdir()
 cmd('openssl','req','-x509','-newkey','rsa:2048','-nodes','-keyout',folder/'key.pem','-out',folder/'fullchain.pem','-days','30','-subj','/CN='+folder.name,'-addext','subjectAltName=DNS:fixture.invalid')
def fingerprint():
 raw=sp.check_output(['openssl','s_client','-connect','127.0.0.1:9444','-servername','fixture.invalid'],input=b'',stderr=sp.DEVNULL)
 return cmd('openssl','x509','-noout','-fingerprint','-sha256',input=raw)
def fp(p):return cmd('openssl','x509','-in',p/'fullchain.pem','-noout','-fingerprint','-sha256')
for test in ['new-test','new-reload','new-probe','key-mismatch','success']:
 with tempfile.TemporaryDirectory(dir=R) as tmp:
  os.chdir(tmp)
  cur,nxt,old=[Path(tmp)/s for s in ['active','next','old']]
  cert(cur);cert(nxt);old.mkdir()
  if test=='key-mismatch':shutil.copy(cur/'key.pem',nxt/'key.pem')
  put('ca.pem',(cur/'fullchain.pem').read_text()+(nxt/'fullchain.pem').read_text())
  put('tls.env',f'INV_UPLOAD_TLS_DIR={cur}\nINV_UPLOAD_CA={tmp}/ca.pem\n')
  put('n.conf','''pid n.pid;
error_log error.log;
events {}
http {
 access_log off;
 server { listen 127.0.0.1:9444 ssl;
 ssl_certificate active/fullchain.pem;
 ssl_certificate_key active/key.pem;
 location / { return 200 "ok"; }
 }
}
''')
  for s in ['rotate.sh','rotate-upload-tls.sh']:shutil.copy(R/s,s)
  args=['/usr/sbin/nginx','-p',tmp+'/','-c',tmp+'/n.conf']
  before=[(cur/f).read_bytes() for f in ['key.pem','fullchain.pem']]
  cmd(*args)
  try:
   assert fingerprint()==fp(cur)
   result=sp.run(['bash','rotate.sh'],env=dict(os.environ,TRACE=tmp+'/trace',CURRENT=str(cur),NEXT=str(nxt),OLD=str(old),TLS_ENV_FILE=tmp+'/tls.env',FAIL=test),capture_output=True,timeout=25)
   calls=Path('trace').read_text().splitlines()
   print(test,'exit',result.returncode,calls)
   assert [(old/f).read_bytes() for f in ['key.pem','fullchain.pem']]==before
   ok=b'UPLOAD_TLS_ROTATE_OK' in result.stdout
   assert fingerprint()==fp(cur)
   if test=='success':
    assert ok and result.returncode==0 and fp(cur)==fp(nxt)
   else:
    assert result.returncode!=0 and not ok
    assert [(cur/f).read_bytes() for f in ['key.pem','fullchain.pem']]==before
    assert calls[-3:]==['old-test','old-reload','old-probe']
    assert calls[-4]==('new-test' if test=='key-mismatch' else test)
    if test=='key-mismatch':assert b'key values mismatch' in result.stderr or b'does not match' in result.stderr
   print('CHECK',test,'PASS')
  finally:
   cmd(*args,'-s','quit')
   import time
   time.sleep(.5)
   os.chdir(R)
