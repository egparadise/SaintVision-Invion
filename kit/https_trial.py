import os,secrets,subprocess as sp,json,ssl,socket,time,sys,traceback
from pathlib import Path
from job_channels import hosted
from trial_tls import cmd
IMAGE='quay.io/keycloak/keycloak@sha256:d6fa62cdbf02f731d58ecc23d26dc90d3696a7bd839d6452189ad19b454bb165'
root=Path('/srv/only-trial')
host='login.test'
name='trial-tls'
def d(*args):
    return sp.run(['docker',*args],capture_output=True,timeout=200,check=True).stdout.decode().strip()
def handshake(ip,port):
    ctx=ssl.create_default_context(cafile=root/'ca.pem')
    with socket.create_connection((ip,port),timeout=3) as sock:
        with ctx.wrap_socket(sock,server_hostname=host) as t:
            t.sendall(b'GET /realms/master/.well-known/openid-configuration HTTP/1.1\r\nHost: login.test\r\nConnection: close\r\n\r\n')
            return b' 200 ' in t.recv(128)
def main():
    hosted()
    os.umask(0o077)
    root.mkdir()
    os.chdir(root)
    cmd('openssl','req','-x509','-newkey','rsa:3072','-nodes','-days','3','-subj','/CN=Ephemeral CA','-addext','keyUsage=critical,keyCertSign,cRLSign','-keyout','ca.key','-out','ca.pem')
    cmd('openssl','req','-new','-newkey','rsa:2048','-nodes','-subj','/CN='+host,'-keyout','server.key','-out','req')
    Path('ext').write_text('subjectAltName=DNS:login.test\nbasicConstraints=critical,CA:FALSE\nkeyUsage=critical,digitalSignature,keyEncipherment\nextendedKeyUsage=serverAuth\nsubjectKeyIdentifier=hash\nauthorityKeyIdentifier=keyid\n')
    cmd('openssl','x509','-req','-in','req','-CA','ca.pem','-CAkey','ca.key','-CAcreateserial','-days','2','-extfile','ext','-out','server.pem')
    Path('ca.key').unlink()
    Path('env').write_text('KC_BOOTSTRAP_ADMIN_USERNAME=trial-admin\nKC_BOOTSTRAP_ADMIN_PASSWORD='+secrets.token_hex(32)+'\n')
    # Only a public CA, never a private key, goes into this JKS.
    cmd('keytool','-importcert','-noprompt','-storetype','JKS','-alias','issuer','-file','ca.pem','-keystore','public.jks','-storepass','public-only')
    d('network','create','trial-only')
    addr=d('network','inspect','-f','{{(index .IPAM.Config 0).Gateway}}','trial-only')
    for mode in ('tls','loop'):
        args=['run','-d','--log-driver','none','--name',name,'--network','trial-only','--add-host',host+':127.0.0.1','--env-file','env','-p',addr+':443:8443','-p','127.0.0.1:8443:8443']
        for f in ['public.jks','server.key','server.pem']:
            os.chown(f,1000,0)
            args+=['-v',str(root/f)+':/run/'+f+':ro']
        d(*args,IMAGE,'start','--db=dev-file','--cache=local','--hostname=https://login.test','--hostname-strict=true','--https-certificate-file=/run/server.pem','--https-certificate-key-file=/run/server.key',*(['--http-enabled=false'] if mode=='tls' else ['--http-enabled=true','--http-host=127.0.0.1']))
        for i in range(100):
            if d('inspect','-f','{{.State.Running}}',name)!='true':raise RuntimeError()
            try:d('exec',name,'bash','-c','exec 3<>/dev/tcp/127.0.0.1/8443')
            except Exception:time.sleep(1);continue
            break
        else:raise TimeoutError()
        time.sleep(2)
        ok=[]
        for addr_,port in [(addr,443),('127.0.0.1',8443)]:
            try:ok.append(handshake(addr_,port))
            except OSError:ok.append(False)
        print('TLS_RESULT',mode,ok,flush=True)
        if mode=='tls':
            assert all(ok)
            k=['exec',name,'/opt/keycloak/bin/kcadm.sh']
            d(*k,'config','truststore','--trustpass','public-only','/run/public.jks')
            d('exec',name,'bash','-ec','export KC_CLI_PASSWORD="$KC_BOOTSTRAP_ADMIN_PASSWORD"; exec /opt/keycloak/bin/kcadm.sh config credentials --server https://login.test:8443 --realm master --user trial-admin')
            assert json.loads(d(*k,'get','realms/master','--fields','realm'))['realm']=='master'
            print('ADMIN_TLS_OK',flush=True)
        d('stop',name)
        d('rm',name)
try:main()
except BaseException as e:
    print('FAIL',type(e).__name__,[t.lineno for t in traceback.extract_tb(e.__traceback__) if t.filename==__file__])
    sys.exit(1)
