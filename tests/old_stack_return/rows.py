"""Made-up rows for the 0068 database: three drafts, one run that waits for an approval, one node, three workspaces. argv: dsn tenant epoch node subject"""
import sys
import psycopg
from seed import seed
dsn, T, E, N, S = sys.argv[1:]
with psycopg.connect(dsn, autocommit=True) as c:
    seed(c, T, E, N, owner=S)
    c.execute("update inv.tenant_controls set kill_switch=true")
    for i in "123": c.execute("insert into inv.runs(tenant_id,project_id,run_id) select tenant_id,project_id,%s from inv.projects", ("run_" + i * 26,))
    run = "run_" + "0" * 26
    for state in ("validated", "planned", "awaiting_approval"): c.execute("update inv.runs set state=%s,version=version+1 where run_id=%s", (state, run))
    c.execute("insert into inv.approval_requests(tenant_id,project_id,run_id,approval_id,requester_id,action_digest,policy_decision_id,policy_version,recovery_epoch,bound_run_version,required_approvals,expires_at,created_at) "
              "select tenant_id,project_id,%s,%s,%s,%s,'made-up','trial',%s,4,2,clock_timestamp()-interval '1 hour',clock_timestamp()-interval '3 hours' from inv.projects", (run, "apr_" + "3" * 26, S, "f" * 64, E))
    c.execute("insert into inv.node_channels(tenant_id,node_id,recovery_epoch,version,endpoint,certificate_sha256,certificate_not_after,enabled) values(%s,%s,%s,1,'https://node.invalid:1',%s,clock_timestamp()+interval '9 days',true)", (T, N, E, "a" * 64))
    for i in "23": c.execute("insert into public.workspaces(tenant_id,project_id,workspace_id,name,status,created_by_user_id) select tenant_id,project_id,%s,%s,'ready',created_by_user_id from public.workspaces where workspace_id=%s", ("wsp_" + i * 26, "sample" + i, "wsp_" + "0" * 26))
    assert dict(c.execute("select state,count(*) from inv.runs group by state").fetchall()) == {"draft": 3, "awaiting_approval": 1}
