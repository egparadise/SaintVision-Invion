import os, json, hashlib, psycopg
def seed(c,T,E,N,*,owner=None):
  Pj,U,W,L,R=[s+'_'+'0'*26 for s in ['prj','usr','wsp','wld','run']]
  S=owner if owner is not None else 'oidc:'+'1'*64
  def insert(tab,cols,*vals):
   c.execute('insert into '+tab+'('+cols+') values('+','.join(['%s']*len(vals))+')',vals)
  with c.transaction():
   insert('inv.control_epoch','singleton,epoch',True,E)
   insert('inv.tenants','tenant_id,name',T,'sample')
   c.execute("insert into inv.tenant_controls(tenant_id,kill_switch) values(%s,false) on conflict do nothing",(T,))
   insert('inv.projects','tenant_id,project_id',T,Pj)
   insert('inv.nodes','tenant_id,node_id,status,recovery_epoch,clock_skew_seconds',T,N,'offline',E,0)
   insert('inv.project_grants','tenant_id,project_id,subject_id,can_request',T,Pj,S,True)
   insert('public.tenants','tenant_id,slug,display_name',T,T,'sample')
   insert('public.projects','tenant_id,project_id,code,display_name',T,Pj,Pj,'sample')
   insert('public.users','tenant_id,user_id,external_subject,display_name',T,U,S,'sample')
   insert('public.project_members','tenant_id,project_id,user_id,role_code',T,Pj,U,'owner')
   insert('inv.business_subjects','tenant_id,subject_id,user_id',T,S,U)
   insert('inv.business_projects','tenant_id,project_id',T,Pj)
   insert('public.workspaces','tenant_id,project_id,workspace_id,name,status,created_by_user_id',T,Pj,W,'sample','ready',U)
   # Target in the historical workload is not an active node.
   spec=dict(apiVersion='inv.saintvision.ai/v1alpha1',kind='Workload',workloadId=L,tenantId=T,projectId=Pj,workspaceId=W,targetNodeId=N,imageDigest='sha256:'+'a'*64,command=['/usr/local/bin/python3','-B','src/app.py'],resources=dict(cpuMillis=1,memoryBytes=8388608,gpuCount=0,minVramBytes=0),timeoutSeconds=10)
   s=json.dumps(spec,sort_keys=True,separators=(',',':')); h=hashlib.sha256(s.encode()).hexdigest()
   insert('public.workloads','tenant_id,project_id,workload_id,kind,objective,spec,spec_sha256,contract_version,created_by_user_id,version',T,Pj,L,'batch','sample',s,h,'1.0.0',U,1)
   insert('inv.runs','tenant_id,project_id,run_id',T,Pj,R)
   insert('public.runs','tenant_id,run_id,workspace_id,workload_id,requested_by_user_id,state,attempt_count,retry_budget,version',T,R,W,L,U,'draft',0,2,1)
   insert('inv.business_runs','tenant_id,project_id,run_id,workspace_id',T,Pj,R,W)
   assert c.execute('select kill_switch from inv.tenant_controls').fetchall()==[(False,)]
  c.execute("create role prior_api login in role inv_kernel")
  c.execute("create role prior_biz login in role inv_app")
