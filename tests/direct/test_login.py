import hashlib, os, re, ssl, subprocess, sys
from pathlib import Path
assert os.getuid()==0 and Path('/root/direct-ca.pem').is_file()
cid,leaf=sys.argv[1:]
sha=lambda b: hashlib.sha256(b).hexdigest()
args=dict(S0_LOGIN_HOST='login.test',S0_LOGIN_IPV4='127.0.0.1',S0_LOGIN_ID=cid,IDP_ID=cid,S0_LOGIN_PORT='8443',
          S0_DNS_SHA256=sha(b'synthetic DNS only'),S0_CA='/root/direct-ca.pem',S2_KIT='/root/direct',
          S0_CA_SHA256=sha(Path('/root/direct-ca.pem').read_bytes()),
          S0_LEAF_SHA256=sha(ssl.PEM_cert_to_DER_cert(Path(leaf).read_text())))
def run(ok,**change):
    data=dict(args,**change)
    body=re.sub(r"export (\w+)='<[^']+>'",lambda m:'export '+m[1]+'='+data[m[1]],Path('200s.sh').read_text())
    p=subprocess.run(['bash','-c',Path('T0.sh').read_text()+'\n'+body],env=dict(os.environ,REPO='/opt/saintvision/repo',PYTHON_BIN=sys.executable),capture_output=True)
    if (p.returncode==0)!=ok:
        tags=(b'STOP S0 DIRECT',b'No such file',b'Permission denied',b'FAILED',b'not found')
        raise RuntimeError(('direct',p.returncode,[i for i,t in enumerate(tags) if t in p.stderr+p.stdout]))
    assert all(x.encode() not in p.stdout+p.stderr for x in (cid,'login.test','127.0.0.1'))
    match=re.findall(rb'REVIEW_REQUIRED ([a-f0-9]{64})',p.stdout)
    assert len(match)==int(ok)
    return match
first=run(True)
assert first==run(True)
subprocess.run(['docker','restart',cid],check=True,stdout=subprocess.DEVNULL)
import time
for _ in range(20):
    if subprocess.run(['docker','exec',cid,'python','-c','import socket; socket.create_connection(("127.0.0.1",8443),1)'],
                      capture_output=True).returncode==0:break
    time.sleep(1)
assert first==run(True)
print('DIRECT_SAME_CONTAINER_RESTART_OK')
for name in ('S0_LOGIN_ID','IDP_ID','S0_CA_SHA256','S0_LEAF_SHA256'):
    run(False,**{name:sha(b'wrong')})
run(False,S0_LOGIN_PORT='9443')
run(False,S0_LOGIN_IPV4='127.0.0.2')
with Path('/etc/hosts').open('a') as f:f.write('\n127.0.0.1 portal.sv.lan\n')
run(False)
print('DIRECT_TLS_RECHECK_AND_REFUSALS_OK')
for n in 'abc':
    p=subprocess.run(['bash','183'+n+'.sh'],capture_output=True)
    assert p.returncode==2 and ('STOP NB-183'+n).encode() in p.stderr
print('OPTIONAL_PORTAL_BLOCKED')
