"""Completed kernel records for registry fixtures. Live execution uses test_business_start_node."""
from uuid import uuid4

from sqlalchemy import text

from inv.ids import new_id


def seed_execution(c, tenant, project, run, *, state="succeeded", voters=2, epoch=None, claim_epoch=None):
    args = dict(t=tenant, p=project, r=run, a=new_id("apr"), h="a"*64, epoch=epoch or uuid4(),
                cmd=uuid4(), obj=uuid4(), node="nod_"+uuid4().hex[:26].upper(),
                ev="evd_"+uuid4().hex[:26].upper())

    def run_sql(sql, **more):
        return c.execute(text(sql), {**args, **more})

    run_sql("INSERT INTO inv.tenants VALUES (:t,'fixture') ON CONFLICT DO NOTHING")
    run_sql("INSERT INTO inv.projects VALUES (:t,:p) ON CONFLICT DO NOTHING")
    run_sql("INSERT INTO inv.business_projects(tenant_id,project_id) VALUES (:t,:p) ON CONFLICT DO NOTHING")
    run_sql("INSERT INTO inv.nodes(tenant_id,node_id,status) VALUES (:t,:node,'online')")
    run_sql("INSERT INTO inv.runs(tenant_id,project_id,run_id) VALUES (:t,:p,:r)")
    run_sql("""INSERT INTO inv.business_runs(tenant_id,project_id,run_id,workspace_id)
               SELECT tenant_id,:p,run_id,workspace_id FROM public.runs WHERE run_id=:r AND tenant_id=:t""")
    run_sql("""INSERT INTO inv.project_grants(tenant_id,project_id,subject_id,can_request)
               VALUES(:t,:p,'fixture',true) ON CONFLICT DO NOTHING""")
    run_sql("""INSERT INTO inv.approval_requests(tenant_id,project_id,run_id,approval_id,requester_id,
        action_digest,policy_decision_id,policy_version,recovery_epoch,bound_run_version,required_approvals,
        status,expires_at) VALUES(:t,:p,:r,:a,'fixture',:h,'fixture','v1',:epoch,4,2,'dispatched',
        clock_timestamp()+interval '1 minute')""")
    for i in range(voters):
        run_sql("""INSERT INTO inv.approval_nonces(tenant_id,approval_id,actor_id,nonce_hash,expires_at,consumed_at)
            VALUES(:t,:a,:actor,:h,clock_timestamp()+interval '1 minute',clock_timestamp())""", actor=str(i))
        run_sql("""INSERT INTO inv.approval_votes(tenant_id,approval_id,actor_id,decision,nonce_hash)
            VALUES(:t,:a,:actor,'approve',:h)""", actor=str(i))
    run_sql("INSERT INTO inv.approval_dispatches(tenant_id,approval_id,command_id) VALUES(:t,:a,:cmd)")
    for phase in ("validated","planned","scheduled","running","verifying"):
        run_sql("""UPDATE inv.runs SET state=:phase,version=version+1,
            attempt=attempt+CASE WHEN :phase='running' THEN 1 ELSE 0 END WHERE tenant_id=:t AND run_id=:r""",
                phase=phase)
    run_sql("""INSERT INTO inv.tool_claims(tenant_id,project_id,run_id,command_id,claim_id,node_id,request_hash,
        action_digest,plan_digest,policy_version,profile_version,policy_decision_id,recovery_epoch,not_after)
        VALUES(:t,:p,:r,:cmd,gen_random_uuid(),:node,:h,:h,:h,'v1','v1','fixture',:epoch,clock_timestamp()+interval '1 minute')""",
            epoch=claim_epoch or args["epoch"])
    run_sql("INSERT INTO inv.run_attempts(tenant_id,run_id,attempt) VALUES(:t,:r,1) ON CONFLICT DO NOTHING")
    run_sql("INSERT INTO inv.execution_attempts VALUES(:t,:p,:r,:node,:cmd,1,'{}')")
    run_sql("INSERT INTO inv.storage_budgets VALUES(:t,:p,2147483648) ON CONFLICT DO NOTHING")
    run_sql("""INSERT INTO inv.storage_objects(tenant_id,project_id,object_id,content_hash,size_bytes,provider_id,locator)
               VALUES(:t,:p,:obj,:h,1,'local-bounded-v1',CAST(:obj AS text))""")
    run_sql("UPDATE inv.storage_objects SET state='ready' WHERE object_id=:obj")
    run_sql("""INSERT INTO inv.evidence(tenant_id,run_id,evidence_id,envelope) VALUES(:t,:r,:ev,
        jsonb_build_object('tenantId',CAST(:t AS text),'runId',CAST(:r AS text),
                           'evidenceId',CAST(:ev AS text),'result','succeeded'))""")
    run_sql("""INSERT INTO inv.result_commitments(tenant_id,project_id,run_id,attempt,command_id,object_id,
               evidence_id,envelope,content_hash) SELECT tenant_id,:p,run_id,1,:cmd,:obj,evidence_id,envelope,:h
               FROM inv.evidence WHERE tenant_id=:t AND evidence_id=:ev""")
    run_sql("""INSERT INTO inv.result_completions(tenant_id,run_id,attempt,command_id,evidence_id)
               VALUES(:t,:r,1,:cmd,:ev)""")
    run_sql("UPDATE inv.runs SET state=:state,version=version+1 WHERE tenant_id=:t AND run_id=:r",state=state)
    return run
