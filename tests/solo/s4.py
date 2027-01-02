"""Included by the disposable journey before the first writer is launched."""
import shlex,psycopg
from paste import kit,fill,paste
env=os.environ
def render(d):
 return ''.join(k+'='+shlex.quote(str(v))+'\n' for k,v in d.items())
def image(tag):return subprocess.check_output(['docker','image','inspect','-f','{{.Id}}',tag],text=True).strip()
def sha(f):return hashlib.sha256(f.read_bytes()).hexdigest()
project=env['INV_RELEASE_COMPOSE_PROJECT']
services={}
ids={}
for service in ('postgres','minio','control-plane','worker','observer'):
 tag={'postgres':'postgres:16-alpine','minio':env['INV_MINIO_IMAGE']}.get(service,project+'-'+service)
 item=services[service]=dict(container='saintvision-'+service,imageId=image(tag))
 if service=='minio':item.update(external=True,repoDigest=tag)
 elif service!='postgres':ids[service.upper().replace('-','_')+'_ID']=item['imageId']
manifest=Path('/root/c19-inputs/candidate/candidate.json')
manifest.parent.mkdir(parents=True)
manifest.write_text(json.dumps(dict(schemaVersion='role-release-inspection:1',sourceSha=env['PRODUCT'],composeProject=project,alembicVersion='0091_single_operator_approval',controlEpoch=epoch_id,services=services,configFiles={'compose':dict(path=str(Path.cwd()/'docker-compose.prod.yml'),sha256=sha(Path('docker-compose.prod.yml')))})))
with psycopg.connect(owner_dsn) as db:
 logins=db.execute("select u.rolname,g.rolname from pg_roles u join pg_auth_members a on u.oid=a.member join pg_roles g on g.oid=a.roleid where u.rolcanlogin and u.rolname<>'postgres'").fetchall()
 assert sorted(logins)==[('fixture_business','inv_app'),('fixture_kernel','inv_kernel')]
 print('SEPARATE_SERVICE_LOGINS',file=os.fdopen(3,'w',closefd=False),flush=True)
newenv=tmp_path/'new.env'
settings={k:v for k,v in env.items() if k.startswith(('INV_','MINIO_ROOT_','POSTGRES_PASSWORD','SAINTVISION_')) and not k.startswith(('INV_RELEASE_','INV_MIGRATION','INV_AUDIT','INV_BOOTSTRAP'))}
settings.update(GITHUB_ACTIONS='true',INV_RELEASE_COMPOSE_PROJECT=project)
newenv.write_text(render(settings))
migration=tmp_path/'migrate.dsn';migration.write_text(owner_dsn.replace('postgresql://','postgresql+psycopg://'))
audit=tmp_path/'audit.dsn';audit.write_text(owner_dsn)
card=tmp_path/'card'
approval=json.loads((tmp_path/'s3/approved').read_bytes())
fields=dict(**ids,**approval,SPACE='keep',APPROVED_SHA=env['PRODUCT'],MANIFEST_SHA256=sha(manifest),REPO=Path.cwd(),PYTHON_BIN=sys.executable,CANDIDATE=manifest,NEW_ENV=newenv,DIR=bundle,ORIGIN=origin,ISSUER=issuer,RECEIPT=env['INV_RELEASE_BACKUP_RECEIPT'],MIGRATION_FILE=migration,AUDIT_FILE=audit)
card.write_text(render(fields))
start='kit='+shlex.quote(str(kit))+'\n'+fill(8,card)
prefix=start.removesuffix('candidate ready CHECK\n')
answer='FROZEN_74_BACKUP_VERIFIED\n'
trace="""set -T
trap 'case "$BASH_COMMAND" in "test "*FROZEN_74_BACKUP_VERIFIED) echo AT_FROZEN_TEST >&2;; esac' DEBUG
"""
paste('229d-missing',trace+start,'REFUSED','NO\n',bad=True)
paste('229d-ready',start,'PRE_MIGRATION_LIST_CONFIRMED',answer)
paste('229d-upgrade',prefix+fill(9),'BASE_PROFILE_OK',answer)
command('bash','tests/pc3_frozen_copy.sh')
paste('229d-start',prefix+fill(10),'CANDIDATE_UP_CONFIRMED')
command('curl','-fsS','--retry','30','--retry-all-errors','--retry-delay','1','http://127.0.0.1:8080/readyz')
for _ in range(60):
 if subprocess.check_output(['docker','inspect','-f','{{.State.Health.Status}}','saintvision-observer']).strip()==b'healthy':break
 time.sleep(1)
paste('229d-verify',prefix+fill(11),'CANDIDATE_VERIFIED')
