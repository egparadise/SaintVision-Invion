from termtest import *
import shlex
from test_server_container import PREPARE,docker,business_login,jwt_fixture
from sqlalchemy import URL
from psycopg.conninfo import make_conninfo,conninfo_to_dict
import uuid
def test_toggle(env,tmp_path,business_login):
    identity=jwt_fixture(tmp_path,env.tenant)
    config={"identity":{"tenant_id":env.tenant,"issuer":identity.issuer,"audience":identity.audience,
        "client_ids":["synthetic-web"],"jwks_file":"/run/saintvision/jwks.json"}}
    volume=docker("volume","create","trial-api-config")
    docker("run","--rm","-i","--network","none","--user","0:0","--mount",f"type=volume,source={volume},target=/config",
        "trial-control-plane","python","-c",PREPARE,data=json.dumps({"files":{"api.json":config,"jwks.json":identity.bundle},"workspace":False,"case":"healthy"}))
    for volume_name in ('trial-data','trial-db-data','trial-worker','trial-worker-observer'):
        docker('volume','create',volume_name)
    role,password=business_login
    settings=dict(INV_RUNTIME_DSN=make_conninfo(env.runtime,host='trial-db',port=5432),
        INV_RECOVERY_EPOCH=env.epoch,SAINTVISION_DEV_CERT_DIR='/etc/ssl/certs',INV_CONFIG_VOLUME=volume,INV_BUSINESS_DSN=URL.create('postgresql+psycopg',username=role,password=password,
        host='trial-db',port=5432,database=conninfo_to_dict(env.runtime)['dbname']).render_as_string(hide_password=False),
        INV_RELEASE_COMPOSE_PROJECT='trial',INV_RELEASE_SOURCE_SHA=sha,INV_UPLOAD_TLS='1',INV_WEB_AUTH_CONFIG='/etc/hosts',
        INV_UPLOAD_CA_BUNDLE='/etc/ssl/certs/ca-certificates.crt',INV_UPLOAD_PROOF_DIR='/var/lib/saintvision/trialproof',
        INV_MINIO_IMAGE='minio/minio:trial',INV_MINIO_VOLUME='trial-data',INV_POSTGRES_VOLUME='trial-db-data',INV_WORKER_CONFIG_VOLUME='trial-worker',
        MINIO_ROOT_USER='trial',MINIO_ROOT_PASSWORD=uuid.uuid4().hex,POSTGRES_PASSWORD=uuid.uuid4().hex)
    d=here.parent/'private'
    d.mkdir(mode=0o700)
    cfg=d/'test.env'
    cfg.write_text(''.join(k+'='+shlex.quote(v)+'\n' for k,v in settings.items()))
    cfg.chmod(0o600)
    def check():
        for _ in range(45):
            if not sp.run(['docker','exec','saintvision-control-plane','curl','-fsS','http://localhost:8080/readyz'],capture_output=True).returncode:
                print('ready confirmed')
                return
            time.sleep(1)
        raise AssertionError('startup')
    comp=['docker','compose','--project-name','trial','-f','docker-compose.prod.yml','-f','deploy/release/pc3-upload-client.compose.yml']
    def call(*args):
        proc=sp.run(comp+list(args),env={**os.environ,**settings},capture_output=True)
        if proc.returncode:
            for kind in ['missing','volume','image','not found','invalid','denied','required','unknown flag','not exist']:
                if kind.encode() in proc.stderr: print('terminal issue',kind)
            raise AssertionError(proc.returncode)
    try:
        call('up','--no-start','--no-build','--pull','never','--no-deps','control-plane')
        docker('network','connect','trial_saintvision-net','trial-db')
        call('start','control-plane')
        check()
        ac=here.parent/'reference/tests/fixtures/terminal'
        pins=ac/'pins.json'
        pins.write_text(json.dumps(dict(source=sha,files={n:hashlib.sha256((root/n).read_bytes()).hexdigest() for n in json.loads((here/'pinlist.json').read_text())})))
        c=shell()
        run(c,245,root,d)
        blocks['3671']=blocks['3671'].replace('{{AC12_PINS_SHA256}}',hashlib.sha256(pins.read_bytes()).hexdigest())
        run(c,3671,ac)
        for n in (3749,3862):
            run(c,n,cfg,confirm='saintvision-control-plane')
            check()
    finally:
        cfg.unlink()
        sp.run(['docker','rm','-f','saintvision-control-plane'],capture_output=True)
