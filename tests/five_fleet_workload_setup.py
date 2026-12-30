"""Provision static inventory and credentials before the disposable fleet opens assignment."""
import json
from pathlib import Path
import secrets

import psycopg
from psycopg import sql
from psycopg.conninfo import make_conninfo

from inv.ids import new_id
from five_fleet_bootstrap import private_write


def provision(request):
    tenant = request["tenant"]
    home = Path(request["workspace"], "operator")
    login = "fixture_cpu_" + request["runId"]
    password = secrets.token_urlsafe(32)
    dsn = request["database"]["dsn"]
    with psycopg.connect(dsn) as conn:
        conn.execute(sql.SQL("CREATE ROLE {} LOGIN IN ROLE inv_kernel PASSWORD {}").format(
            sql.Identifier(login), sql.Literal(password)))
        conn.execute(sql.SQL("GRANT SELECT ON public.fixture_writer_sample TO {}").format(sql.Identifier(login)))
        project = new_id("prj")
        conn.execute("INSERT INTO inv.projects(tenant_id,project_id) VALUES(%s,%s)", (tenant,project))
        conn.execute("INSERT INTO inv.storage_budgets(tenant_id,project_id,quota_bytes) VALUES(%s,%s,%s)",
                     (tenant, project, 8*1024*1024))
        for name in ("requester","one","two"):
            conn.execute("INSERT INTO inv.project_grants(tenant_id,project_id,subject_id,can_request,can_approve) "
                         "VALUES(%s,%s,%s,%s,%s)",(tenant,project,"fixture-cpu-"+name,name=="requester",name!="requester"))
        if request.get("scenario") == "cpu-continuity":
            conn.execute("INSERT INTO inv.node_execution_limits(tenant_id,node_id,protocol_max,max_concurrent,changed_by)"
                         " VALUES(%s,%s,2,1,'operator')", (tenant, request["nodes"]["node2"]["nodeId"]))
        resources = {}
        for slot, node in request["nodes"].items():
            resources[slot] = {}
            for kind, amount in (("cpu",500),("memory",67108864)):
                rid = new_id("res")
                conn.execute("INSERT INTO inv.resources(tenant_id,resource_id,node_id,kind,capacity,offered) "
                             "VALUES(%s,%s,%s,%s,%s,%s)",(tenant,rid,node["nodeId"],kind,amount,amount))
                resources[slot][kind] = rid
    (home.parent/"cpu"/"objects").mkdir(mode=0o700, parents=True, exist_ok=False)
    private_write(home/"workload.dsn", make_conninfo(dsn,user=login,password=password).encode())
    private_write(home/"workload.json", json.dumps(dict(project=project,resources=resources)).encode())
