"""Local disposable TLS checks. No endpoints outside loopback."""
import hashlib,json,os,re,socket,ssl,sys,subprocess as sp,threading,time,struct,types,traceback,contextlib,io
from pathlib import Path
assert os.geteuid()==0 and os.environ.get('RUNNER_ENVIRONMENT')=='github-hosted'
base=Path('/root/edge-test')
base.mkdir(mode=0o700)
os.umask(0o077)
def call(*cmd):
    return sp.check_output(cmd,stderr=sp.PIPE)
gw=types.ModuleType('legacy_tls')
source=Path('tests/integration/test_role_gateway_live.py').read_text()
exec(source[:source.index('import psycopg')]+source[source.index('def write_certificate'):source.index('def request')]+source[source.index('def render'):source.index('def portal_candidate')],gw.__dict__)
tls=base/'certs'
gw.certificates(tls)
live=base/'live'
live.mkdir()
main=base/'nginx.conf'
nginx=Path('deploy/release/nginx')
main.write_bytes((nginx/'nginx.conf').read_bytes())
default=live/'default-gateway.conf'
gw.render(nginx/'default-gateway.conf.template',default,8080,8443)
(live/'cp-gateway.conf').write_text("""server {
 listen 8443 ssl;
 server_name cp.sv.lan;
 ssl_certificate /etc/nginx/certs/cp.crt;
 ssl_certificate_key /etc/nginx/certs/cp.key;
 access_log off;
 location / { return 200 "control"; }
}
""")
with open('/etc/hosts','a') as out:out.write('\n127.0.0.1 portal.sv.lan cp.sv.lan\n')
call('docker','run','--restart','unless-stopped','--name','trial-edge','-d','-p','127.0.0.1:443:8443',
    '-v',f'{main}:/etc/nginx/nginx.conf:ro','-v',f'{live}:/etc/nginx/conf.d:ro',
    '-v',f'{tls}:/etc/nginx/certs:ro','-v',f'{live}:/usr/share/nginx:ro','nginx:1.27-alpine')
def sha(a):return hashlib.sha256(a).hexdigest()
ca=tls/'ca.crt'
leaf=sha(ssl.PEM_cert_to_DER_cert((tls/'cp.crt').read_text()))
os.environ.update(LIVE=str(live),INV_GATEWAY_MANAGER='container:trial-edge',INV_GATEWAY_IPV4='127.0.0.1',REPO=os.getcwd(),PYTHON_BIN=sys.executable,S0_CA=str(ca),S0_CA_SHA256=sha(ca.read_bytes()),S0_LEAF_SHA256=leaf)
sys.path.insert(0,'tests/tls-kit')
import s0_portal as check
def safe_probe():
    with contextlib.redirect_stdout(io.StringIO()) as buf:
        value=check.collect()
    return value,buf.getvalue()
def control():
    assert b'control' in call('curl','-fsS','--noproxy','*','--cacert',str(ca),'https://cp.sv.lan/')
time.sleep(2)
control()
loaded=call('docker','exec','trial-edge','nginx','-T')
assert all(f.read_bytes() in loaded for f in [default,main,live/'cp-gateway.conf'])
value,out=safe_probe()
report=json.loads(out.splitlines()[-1])
assert len(report['tlsEndings'])==3 and len(set(report['tlsEndings']))==1 and report['loadedConfigReviewRequired']
print('DEFAULT_444',report['tlsEndings'][0],3,flush=True)
# Dedicated test server on loopback. The second TLS connection drops after the request.
ctx=ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
ctx.load_cert_chain(tls/'cp.crt',tls/'cp.key')
count=[]
def serve(listener):
    for ordinal in (2,):
        conn,_=listener.accept()
        with ctx.wrap_socket(conn,server_side=True) as peer:
            assert peer.recv(8192).startswith(b'GET /callback ')
            count.append(ordinal)
            if ordinal==2:peer.setsockopt(socket.SOL_SOCKET,socket.SO_LINGER,struct.pack('ii',1,0))
with socket.socket() as listener:
    listener.setsockopt(socket.SOL_SOCKET,socket.SO_REUSEADDR,1)
    listener.bind(('127.0.0.1',0))
    listener.listen()
    listener.settimeout(10)
    thread=threading.Thread(target=serve,args=(listener,),daemon=True)
    thread.start()
    # First request goes to the real default gateway. Only request two uses the drop fixture.
    import unittest.mock as mock
    connect=socket.create_connection
    attempts=[]
    def connect_trial(address,*args,**options):
        assert address==('127.0.0.1',443)
        attempts.append(address)
        return connect(address if len(attempts)==1 else listener.getsockname(),*args,**options)
    with mock.patch.object(socket,'create_connection',connect_trial):
        try:safe_probe()
        except ConnectionResetError:print('SECOND_RESET_REFUSED',flush=True)
        except ValueError as e:
            assert any(x.name in ('expect_close','collect') for x in traceback.extract_tb(e.__traceback__))
            print('SECOND_RESET_REFUSED_BY_ENDING_CHECK',flush=True)
        else:raise AssertionError()
    thread.join(10)
    assert count==[2] and len(attempts)==2 and not thread.is_alive()
control()
default.write_text(default.read_text().replace('return 444;', 'return 200 "local";'))
call('docker','exec','trial-edge','nginx','-s','reload')
time.sleep(2)
control()
try:safe_probe()
except ValueError as e:
    assert any(x.name=='expect_close' for x in traceback.extract_tb(e.__traceback__))
else:raise AssertionError()
print('HTTP_RESPONSE_REFUSED',flush=True)
