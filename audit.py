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
 for state in ['ready','uploading','deleting','deleted']:
  o=uid()
  q("INSERT INTO inv.storage_objects(tenant_id,project_id,object_id,content_hash,size_bytes,provider_id,locator) VALUES(%s,%s,%s,%s,3,'fixture',%s)",(t,p,o,h(b'abc'),str(o)))
  q("INSERT INTO inv.storage_parts VALUES(%s,%s,%s,0,%s,3)",(t,p,o,h(b'abc')))
  if state!='uploading':q("UPDATE inv.storage_objects SET state=%s WHERE object_id=%s",('deleting' if state=='deleted' else state,o))
  if state=='deleted':q("UPDATE inv.storage_objects SET state='deleted' WHERE object_id=%s",(o,))
 for state in ['ready','uploading','cancelled','expired','verifying']:
  u=q("INSERT INTO inv.user_uploads(tenant_id,project_id,requester,request_key,name,size_bytes) VALUES(%s,%s,'fixture',%s,'fixture',4) RETURNING upload_id",(t,p,state)).fetchone()[0]
  q("INSERT INTO inv.user_upload_parts(tenant_id,project_id,upload_id,part_index,attempt_id,provider_id,locator,content_hash,size_bytes) VALUES(%s,%s,%s,0,%s,'fixture',%s,%s,4)",(t,p,u,uid(),str(u),h(b'data')))
  q("UPDATE inv.user_upload_parts SET phase='linked' WHERE upload_id=%s",(u,))
  if state!='uploading':q("UPDATE inv.user_uploads SET state=%s WHERE upload_id=%s",('verifying' if state=='ready' else state,u))
  if state=='ready':q("UPDATE inv.user_uploads SET state='ready',content_hash=%s,verified_bytes=4 WHERE upload_id=%s",(h(b'data'),u))
 q('CREATE ROLE limited')
 q('GRANT USAGE ON SCHEMA inv TO limited')
 q('GRANT SELECT ON public.alembic_version,inv.storage_objects,inv.storage_parts,inv.user_uploads,inv.user_upload_parts,inv.build_preparations TO limited')
def check(label,aa,bb,success=False,limited=False):
 for folder,vals in zip(['source','target'],[aa,bb]):
  root=Path(label,folder);root.mkdir(parents=True)
  for k,v in enumerate(vals):(root/str(k)).write_bytes(v)
  sp.run([sys.executable,'tools/on_site_evidence.py','objects','--folder',str(root),'--out',str(root)+'.json'],check=True,stdout=sp.DEVNULL)
 import shutil
 shutil.copy(label+'/source.json','objects-source.json')
 shutil.copy(label+'/target.json','objects-target.json')
 r=sp.run(['bash','-c',"bash -euo pipefail -c '\n  : \"${INVENTORY_DSN:?}\"\n  printf \"%s  %s\\n\" a57c3ebbec27e120d48b0c7a989d02339b40ed2fc896ebd88c7ff6fbf5040d9e compare-retained-objects.py | sha256sum -c -\n  python3 -B compare-retained-objects.py objects-source.json objects-target.json\n'"],capture_output=True,text=True,env=dict(env,PGOPTIONS='-c role=limited' if limited else ''))
 print('AUDIT',label,r.returncode,r.stdout.strip(),r.stderr.strip()[:100])
 assert r.returncode==int(not success) and ('INVENTORY_MATCH' in r.stdout)==success
 if success:assert 'database 3 10' in r.stdout
allrows=[b'abc',b'abc',b'data']
check('full',allrows,allrows,True)
check('same-omission',allrows[1:],allrows[1:])
check('one-side',allrows,allrows[1:])
for label,rows in [('size',allrows[:2]+[b'longer']),('digest',allrows[:2]+[b'xxxx']),('empty',[]),('extra',allrows+[b'x'])]:check(label,rows,rows)
check('rls',allrows,allrows,limited=True)
Path("compare-retained-objects.py").write_text("print('INVENTORY_MATCH')")
check('wrong-script',allrows,allrows)
print('FINISHED 9')