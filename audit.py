import os,subprocess as sp,sys,uuid,hashlib,psycopg,json
from pathlib import Path
env=dict(os.environ,INVENTORY_DSN='dbname=fixture')
uid=uuid.uuid4
t,p=uid(),'prj_'+'A'*26
h=lambda b:hashlib.sha256(b).hexdigest()
with psycopg.connect('dbname=fixture') as c:
 q=c.execute
 q("INSERT INTO inv.tenants VALUES(%s,'synthetic')",(t,))
 q('INSERT INTO inv.projects VALUES(%s,%s)',(t,p))
 q('INSERT INTO inv.storage_budgets(tenant_id,project_id,quota_bytes) VALUES(%s,%s,1000000)',(t,p))
 q('INSERT INTO inv.user_upload_limits(tenant_id,max_active,max_bytes) VALUES(%s,10,1000000)',(t,))
 for state in ['ready','deleted']:
  o=uid()
  q("INSERT INTO inv.storage_objects(tenant_id,project_id,object_id,content_hash,size_bytes,provider_id,locator) VALUES(%s,%s,%s,%s,3,'fixture',%s)",(t,p,o,h(b'abc'),str(o)))
  q("INSERT INTO inv.storage_parts VALUES(%s,%s,%s,0,%s,3)",(t,p,o,h(b'abc')))
  if state!='uploading':q("UPDATE inv.storage_objects SET state=%s WHERE object_id=%s",('deleting' if state=='deleted' else state,o))
  if state=='deleted':q("UPDATE inv.storage_objects SET state='deleted' WHERE object_id=%s",(o,))
 for state in ['ready']:
  u=q("INSERT INTO inv.user_uploads(tenant_id,project_id,requester,request_key,name,size_bytes) VALUES(%s,%s,'fixture',%s,'fixture',4) RETURNING upload_id",(t,p,state)).fetchone()[0]
  q("INSERT INTO inv.user_upload_parts(tenant_id,project_id,upload_id,part_index,attempt_id,provider_id,locator,content_hash,size_bytes) VALUES(%s,%s,%s,0,%s,'fixture',%s,%s,4)",(t,p,u,uid(),str(u),h(b'data')))
  q("UPDATE inv.user_upload_parts SET phase='linked' WHERE upload_id=%s",(u,))
  if state!='uploading':q("UPDATE inv.user_uploads SET state=%s WHERE upload_id=%s",('verifying' if state=='ready' else state,u))
  if state=='ready':q("UPDATE inv.user_uploads SET state='ready',content_hash=%s,verified_bytes=4 WHERE upload_id=%s",(h(b'data'),u))
 q('CREATE ROLE limited')
 q('GRANT USAGE ON SCHEMA inv TO limited')
 q('GRANT SELECT ON public.alembic_version,inv.storage_objects,inv.storage_parts,inv.user_uploads,inv.user_upload_parts,inv.build_preparations,inv.workspace_edits,inv.storage_part_intents TO limited')
def check(label,aa,bb,success=False,limited=False):
 for folder,vals in zip(['source','target'],[aa,bb]):
  root=Path(label,folder);root.mkdir(parents=True)
  for k,v in enumerate(vals):(root/str(k)).write_bytes(v)
  sp.run([sys.executable,'tools/on_site_evidence.py','objects','--folder',str(root),'--out',str(root)+'.json'],check=True,stdout=sp.DEVNULL)
 import shutil
 shutil.copy(label+'/source.json','objects-source.json')
 shutil.copy(label+'/target.json','objects-target.json')
 r=sp.run(['bash','-c',"bash -euo pipefail -c '\n  : \"${INVENTORY_DSN:?}\"\n  printf \"%s  %s\\n\" 7009f7853ec67f855481aa20c53aa9769b4cc73e0f72c8acc1d198cff0b9a386 compare-retained-objects.py | sha256sum -c -\n  python3 -B compare-retained-objects.py objects-source.json objects-target.json\n'"],capture_output=True,text=True,env=dict(env,PGOPTIONS='-c role=limited' if limited else ''))
 if label in ('full','same-omission'):
  y=sp.run(['bash','-c',"bash -euo pipefail -c '\n  : \"${INVENTORY_DSN:?}\"\n  printf \"%s  %s\\n\" 7009f7853ec67f855481aa20c53aa9769b4cc73e0f72c8acc1d198cff0b9a386 compare-retained-objects.py | sha256sum -c -\n  python3 -B compare-retained-objects.py --source objects-source.json\n'"],capture_output=True,text=True,env=env)
  assert y.returncode==int(not success) and ('SOURCE_MATCH' in y.stdout)==success
  print('AUDIT baseline',label,y.returncode)
 print('AUDIT',label,r.returncode,r.stdout.strip(),r.stderr.strip()[:100])
 assert r.returncode==int(not success) and ('INVENTORY_MATCH' in r.stdout)==success
 if success:assert f'database {len(aa)} {sum(map(len,aa))}' in r.stdout
allrows=[b'abc',b'abc',b'data']
check('full',allrows,allrows,True)
check('same-omission',allrows[1:],allrows[1:])
check('one-side',allrows,allrows[1:])
for label,rows in [('size',allrows[:2]+[b'longer']),('digest',allrows[:2]+[b'xxxx']),('empty',[]),('extra',allrows+[b'x'])]:check(label,rows,rows)
check('rls',allrows,allrows,limited=True)
def pre(good):
 r=sp.run(['bash','-c',"bash -euo pipefail -c '\n  : \"${INVENTORY_DSN:?}\"\n  printf \"%s  %s\\n\" 7009f7853ec67f855481aa20c53aa9769b4cc73e0f72c8acc1d198cff0b9a386 compare-retained-objects.py | sha256sum -c -\n  python3 -B compare-retained-objects.py --preflight\n'"],env=env)
 assert r.returncode==int(not good)
pre(True)
def upload(t,parts,miss=False):
 with psycopg.connect('dbname=fixture') as c:
  q=c.execute
  u=q("INSERT INTO inv.user_uploads(tenant_id,project_id,requester,request_key,name,size_bytes) VALUES(%s,%s,'fixture',%s,'fixture',%s) RETURNING upload_id",(t,p,str(uid()),sum(map(len,parts)))).fetchone()[0]
  for i,b in enumerate(parts):
   if i and miss:continue
   q("INSERT INTO inv.user_upload_parts(tenant_id,project_id,upload_id,part_index,attempt_id,provider_id,locator,content_hash,size_bytes) VALUES(%s,%s,%s,%s,%s,'fixture',%s,%s,%s)",(t,p,u,i,uid(),str(uid()),h(b),len(b)))
  q("UPDATE inv.user_upload_parts SET phase='linked' WHERE upload_id=%s",(u,))
  q("UPDATE inv.user_uploads SET state='verifying' WHERE upload_id=%s",(u,))
  q("UPDATE inv.user_uploads SET state='ready',content_hash=%s,verified_bytes=size_bytes WHERE upload_id=%s",(h(b''.join(parts)),u))
t2=uid()
with psycopg.connect('dbname=fixture') as c:
 q=c.execute
 q("INSERT INTO inv.tenants VALUES(%s,'second')",(t2,))
 q('INSERT INTO inv.projects VALUES(%s,%s)',(t2,p))
 q('INSERT INTO inv.storage_budgets(tenant_id,project_id,quota_bytes) VALUES(%s,%s,100000000)',(t2,p))
 q('INSERT INTO inv.user_upload_limits(tenant_id,max_active,max_bytes) VALUES(%s,10,100000000)',(t2,))
upload(t2,[b'data'])
rows=allrows+[b'data']
check('tenant',rows,rows,True)
check('tenant-missing',allrows,allrows)
parts=[b'x'*(16*1024*1024),b'xxx']
upload(t2,parts)
rows+=parts
check('multi',rows,rows,True)
with psycopg.connect('dbname=fixture') as c:
 q=c.execute
 for tab in ['workspace_edits','build_preparations']:
  q(f'ALTER TABLE inv.{tab} RENAME TO original_{tab}')
  q(f'CREATE TABLE inv.{tab} AS SELECT * FROM inv.original_{tab} WITH NO DATA')
 co=uid()
 q("INSERT INTO inv.build_preparations(tenant_id,project_id,checkout_id,source_revision,source_capsule_locator,source_capsule_sha256) SELECT %s,%s,%s,1,'fixture',%s FROM generate_series(1,2)",(t,p,co,h(b'capsule')))
check('missing-edit',rows,rows)
with psycopg.connect('dbname=fixture') as c:
 c.execute("INSERT INTO inv.workspace_edits(tenant_id,project_id,checkout_id,revision,content_hash,snapshot) VALUES(%s,%s,%s,1,%s,%s)",(t,p,co,h(b'capsule'),b'capsule'))
rows+=[b'capsule']
check('capsule',rows,rows,True)
with psycopg.connect('dbname=fixture') as c:c.execute("UPDATE inv.workspace_edits SET content_hash=%s",(h(b'bad'),))
check('wrong-edit',rows,rows)
with psycopg.connect('dbname=fixture') as c:c.execute("UPDATE inv.workspace_edits SET content_hash=%s",(h(b'capsule'),))
upload(t2,parts,True)
check('missing-part',rows,rows)
with psycopg.connect('dbname=fixture') as c:c.execute("INSERT INTO inv.storage_objects(tenant_id,project_id,object_id,content_hash,size_bytes,provider_id,locator) VALUES(%s,%s,%s,%s,3,'fixture','pending')",(t,p,uid(),h(b'abc')))
pre(False)
check('pending',rows,rows)
Path("compare-retained-objects.py").write_text("print('INVENTORY_MATCH')")
check('wrong-script',allrows,allrows)
print('FINISHED 21')