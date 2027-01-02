import hashlib,json,os,sys,subprocess,re
from pathlib import Path
assert os.getuid()==0
os.umask(0o077)
here=Path(__file__).parent
root=Path('/root/c19-inputs/candidate')
root.mkdir()
repo=Path('/opt/saintvision/repo')
sha=lambda b:hashlib.sha256(b).hexdigest()
revision=os.environ['SOURCE']
digest=os.environ['INV_MINIO_IMAGE']
def inspect(kind,name,form):
    return subprocess.check_output(['docker',kind,'inspect','--format',form,name],text=True).strip()
record=dict(schemaVersion=1,project='second')
for key in ('postgres','minio'):
    cid,stamp,image=inspect('container','saintvision-'+key,'{{.Id}} {{.State.StartedAt}} {{.Image}}').split()
    record[key]=dict(container=cid,startedAt=stamp,image=image,volume='handover-'+('db' if key=='postgres' else 'store'))
compose=repo/'docker-compose.prod.yml'
images={k:inspect('image','second-'+k,'{{.Id}}') for k in ('control-plane','worker','observer')}
card=dict(project='second',epoch=os.environ['INV_RECOVERY_EPOCH'],postgres=record['postgres']['image'],
          minio=record['minio']['image'],repoDigest=digest,candidate=dict(revision=revision,images=images,
          configFiles=dict(compose=dict(path=str(compose),sha256=sha(compose.read_bytes())))))
env='INV_RELEASE_COMPOSE_PROJECT=second\nINV_MINIO_IMAGE='+digest+'\n'
def run(ok,doc,proof=record,text=env):
    def save(path,data):
        path.write_bytes(data)
        return sha(data)
    e=root.parent/'trial.env'
    f=root.parent/'data-services.json'
    params=dict(CARD_SHA=save(root/'card.json',json.dumps(doc).encode()),ENV_FILE=str(e),ENV_SHA=save(e,text.encode()),
                DATA_FILE=str(f),DATA_SHA=save(f,json.dumps(proof).encode()))
    body=re.sub(r"([A-Z_]+)=''",lambda m:m[1]+'='+params[m[1]],(here/'196.sh').read_text())
    p=subprocess.run(['bash','-c',(here/'T0.sh').read_text()+'\n'+body],
         env=dict(os.environ,PYTHON_BIN=sys.executable,APPROVED_SHA=revision),capture_output=True)
    if (p.returncode==0)!=ok or (b'CHECKED candidate' in p.stdout)!=ok:
        labels=(b'ModuleNotFoundError',b'ImportError',b'PermissionError',b'ValueError',b'CalledProcessError',b'KeyError',b'FileNotFoundError',b'InspectionError')
        raise RuntimeError(('candidate check',p.returncode,[i for i,k in enumerate(labels) if k in p.stderr]))
    assert not (root/'legacy.json').exists()
    return p.stdout
run(False,dict(card,legacy={}))
run(False,dict(card,postgres=card['minio']))
run(False,dict(card,candidate=dict(card['candidate'],images=dict(images,worker=card['postgres']))))
run(False,card,dict(record,minio=dict(record['minio'],volume='other')))
run(False,card,text=env+env)
run(False,card,text=env.splitlines()[0]+'\n')
subprocess.run(['docker','tag','postgres:16-alpine','second-worker'],check=True)
try:
    assert inspect('image','second-worker','{{.Id}}')!=images['worker']
    run(False,card)
finally:
    subprocess.run(['docker','tag',images['worker'],'second-worker'],check=True)
assert not subprocess.check_output(['docker','ps','-aq','--filter','name=saintvision-control-plane','--filter','name=saintvision-worker','--filter','name=saintvision-observer']).strip()
print('REAL_CHANGED_TAG_AND_MISSING_ENV_REFUSED')
assert not (root/'candidate.json').exists()
out=run(True,card)
raw=(root/'candidate.json').read_bytes()
assert sha(raw).encode() in out and json.loads(raw)['alembicVersion']=='0091_single_operator_approval'
assert len(json.loads(raw)['services'])==5
run(False,card)
assert (root/'candidate.json').read_bytes()==raw
print('CANDIDATE_ONLY_AND_REFUSALS_OK')
