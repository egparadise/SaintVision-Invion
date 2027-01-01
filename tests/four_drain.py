"""Four assignments on a hosted test project, changed by the actual PC3 terminal script."""
from pathlib import Path
import os
import time
import shutil

import pexpect
import psycopg
from inv.ids import new_id
from four_live import LAB, SLOTS
from pg_founding_handover import clean, sha


def members(r, conn):
    return set(conn.execute("SELECT project_id,node_id FROM inv.project_nodes WHERE tenant_id=%s AND enabled",(r.tenant,)).fetchall())


def call(linux,action):
    r=linux.r
    assert os.getenv("RUNNER_ENVIRONMENT")=="github-hosted" and os.getenv("GITHUB_ACTIONS")=="true"
    tool=Path("/usr/local/sbin/sv-drain")
    if action=="out":
        Path("/etc/saintvision/sv-approval").mkdir(mode=0o700,exist_ok=True)
        for name in ("scope.json","slot"):
            target=Path("/etc/saintvision/sv-approval")/name
            data=(LAB/"node3/settings/sv-approval"/name).read_bytes()
            if not target.exists():r.put(target,data)
            assert target.read_bytes()==data
        if os.getenv("INV_PENDING")!="1":return
        import provision_project_execution as product
        with psycopg.connect(r.owner,autocommit=True) as db:
            project=linux.project=new_id("prj")
            db.execute("INSERT INTO inv.projects(tenant_id,project_id) VALUES(%s,%s)",(r.tenant,project))
            for slot in SLOTS:
                target=product.target(r.tenant,project,assign=linux.ids[slot])
                product.apply(db,target,reason="hosted renewal preparation",confirm=product.inspect(db,target)["confirm"])
            linux.assignments=members(r,db)
            assert {n for _,n in linux.assignments}=={linux.ids[s] for s in SLOTS}
        return
    if not hasattr(linux,"assignments"):return
    child=pexpect.spawn(str(tool),[action,*SLOTS],env=dict(clean(),INV_PROVISION_DSN=r.owner),encoding="utf8",echo=False,timeout=110)
    try:
        child.expect(r"번호 ([0-9]{4})를 적으세요: ")
        child.sendline(child.match[1])
        child.expect_exact(("DRAINED " if action=="out" else "RESTORED ")+" ".join(SLOTS))
        child.expect(pexpect.EOF)
    except (pexpect.TIMEOUT,pexpect.EOF):
        raise RuntimeError("drain refused",action) from None
    finally:
        child.close(force=True)
    assert child.exitstatus==0
    with psycopg.connect(r.owner) as db:
        assert members(r,db)==(set() if action=="out" else linux.assignments)
    print("RESTART_DRAIN",action,len(linux.assignments),round(time.monotonic()-linux.drain_start,3),flush=True)
