import os,sys,shutil,uuid,subprocess as sp
from pathlib import Path
from paste import initial,paste,fill,kit
from reference import select,p,up,r,m,pw
from seed import seed
tenant,epoch=[str(uuid.uuid4()) for _ in range(2)]
shutil.copyfile('/out/ref.json',p/'approved.json')
select(35165);up('/legacy','0068')
with m.connect() as c:seed(c,tenant,epoch,'nod_'+'1'*26)
def setup(bundle):
 return initial('/src',os.environ['PGSERVICEFILE'],os.environ['PGPASSFILE'],bundle,p/'approved.json',m.pin(r))
bundle=p/'archive'
s=setup(bundle)
paste('229a-precheck',s+fill(1),'SOURCE_68_OK')
manifest=paste('229a-backup',s+fill(2),'BACKUP_68')
for port in [35166,35167]:
 select(port)
 b=bundle
 if port==35166:
  b=p/'copy';shutil.copytree(bundle,b)
 s=setup(b)
 empty=paste(str(port),s+fill(3,manifest),'EMPTY_TARGET')
 assert empty!=locals().get('prior')
 prior=empty
 paste('229b' if port==35166 else '229c-restore',s+'manifest='+manifest+'\n'+fill(4,empty),'RESTORED_68')
s+='manifest='+manifest+'\ntarget='+empty+'\n'
confirm=paste('229c-check',s+fill(5),'CHECK_68')
paste('229c-apply',s+fill(6,confirm),'FORWARD_72_OK')
paste('229c-base',s+fill(7),'ORIGINAL_ROWS_OK 0074_device_withdrawal')
os.environ.update(PRIVATE=str(p),FIXTURE_TENANT=tenant,INV_RECOVERY_EPOCH=epoch,INV_MIGRATION_DSN='postgresql+psycopg:///?service=move')
with m.connect() as c:
 assert c.execute("select rolname from pg_roles where rolcanlogin").fetchall()==[('postgres',)]
 c.execute('create role fixture_kernel login in role inv_kernel')
 c.execute('create role fixture_business login in role inv_app')
 c.commit()
from real_s3 import trial
trial()
