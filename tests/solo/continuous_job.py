from pathlib import Path
import re,hashlib
from datetime import datetime,timedelta,timezone
from continuity import require
def check_live(ctx,revision="0091_single_operator_approval"):
    import psycopg,subprocess,json
    value=ctx['installer']().strip().replace("postgresql+psycopg://","postgresql://")
    with psycopg.connect(value,connect_timeout=8) as c:
        c.read_only=True
        require(c.execute("select version_num from public.alembic_version").fetchall()==[(revision,)],"revision")
        require(c.execute("select tenant_id::text from inv.tenants").fetchall()==[(ctx['tenant'],)],"tenant")
        require(c.execute("select epoch::text from inv.control_epoch where singleton").fetchall()==[(ctx['epoch'],)],"epoch")
        identity,=c.execute("select system_identifier::text,current_database(),oid::text,stats_reset from pg_control_system(),pg_database,pg_stat_wal where datname=current_database()").fetchall()
        require(identity[3] is not None,"missing WAL statistics")
    cid=ctx["db_container"]
    require(re.fullmatch("[a-f0-9]{64}",cid),"container ID")
    result=subprocess.run(["docker","inspect","--type","container","--format","{{json .Mounts}}",cid],capture_output=True,timeout=20)
    require(result.returncode==0,"container inspect")
    mount,=[m for m in json.loads(result.stdout) if m["Destination"]=="/var/lib/postgresql/data"]
    require(mount["Type"]=="volume" and mount["Name"]==ctx["db_volume"] and mount["RW"] is True,"DB mount")
    return (*identity,cid,mount["Name"])
def boundary(ctx,saved,fields,manifest,pc4,observe=check_live):
    from continuity import check_before91,stamp
    from datetime import datetime,timezone
    from uuid import UUID
    op=fields["TEMP_OPERATION"]
    require(str(UUID(op))==op and fields["MOVE_TENANT"]==saved["tenant"]==ctx["tenant"] and saved["epoch"]==ctx["epoch"],"S3 identity")
    require(fields["FROZEN_PIN"]==saved["frozen"] and Path(fields["FROZEN_DIR"])/"manifest.json"==manifest,"frozen path")
    live=observe(ctx,"0074_device_withdrawal")
    current=dict(saved,system=live[0],database=live[1],oid=live[2],volume=live[5],tenant=ctx["tenant"],epoch=ctx["epoch"])
    check_before91(saved,current,pc4,fields,datetime.now(timezone.utc))
    paths=(ctx["trust"]/"issuance/bootstrap"/ctx["tenant"]/"installation.json",
           ctx["trust"]/"founding"/op/"plan.json",Path(fields["HISTORY_FILE"]),Path(fields["CP_FILE"]),manifest)
    pins=tuple(saved[k] for k in ("installation","temporary","history","cp","frozen"))
    expected=(saved["system"],saved["database"],saved["oid"],stamp(saved["statsReset"]),ctx["db_container"],saved["volume"])
    require(live==expected,"229d input DB")
    verify_files(paths,pins)
    return expected,paths,pins
def verify_files(paths,pins):
    require(len(paths)==len(set(paths))==len(pins)==5,"required evidence")
    for path,pin in zip(paths,pins):
        require(path.is_absolute() and path.is_file() and path.resolve()==path and path.stat().st_nlink==1 and hashlib.sha256(path.read_bytes()).hexdigest()==pin,"S3 or S4 evidence changed")
def upgrade_bound(ctx,saved,parts,kit,card,manifest,pc4_result,fields):
    from continuity import promote
    import json
    require(fields.get("SPACE")=="replace","S4 workspace replacement required")
    target=ctx["targets"]["new"]
    record=Path(target["space_record"])
    require(str(record)==str(fields.get("SPACE_RECORD")) and record.is_absolute() and record.is_file()
            and record.resolve()==record and record.stat().st_nlink==1,"workspace approval path")
    require(fields.get("SPACE_PIN")==target["space_pin"]==ctx["space_pin"]==hashlib.sha256(record.read_bytes()).hexdigest(),"workspace approval hash")
    independent=json.loads(pc4_result.read_bytes())["manifestSha256"]
    approved=boundary(ctx,saved,fields,manifest,independent)
    from workspace_gate import WorkspaceGate
    ctx["workspace_gate"]=WorkspaceGate(ctx,approved[0])
    prefix=promote(parts,kit,card,manifest,pc4_result,independent,ctx["run"],fields)
    require(check_live(ctx)==approved[0],"upgrade changed DB")
    ctx["bound_files"]=approved[1]
    verify_files(*approved[1:])
    return prefix,approved

from types import SimpleNamespace
def start_plan(ctx):
    import s9_s13
    s9_s13.attach(ctx)
    from s9_blocks import create,register
    import json
    founding=ctx["state"]/"admin.dsn"
    require(founding.resolve(strict=True)==founding and founding.is_file() and founding==ctx["dsn_file"],"founding DSN")
    rc,text=ctx["run_block"]("pc3","180",dict(STEP="check",STATE=ctx["state"],TENANT=ctx["tenant"],EPOCH=ctx["epoch"],OWNER=ctx["founding_owner"],BEFORE="none",SERVICE="none",SERVICE_FILE="none",PASS_FILE="none"))
    matches=re.findall(r"(?m)^FOUNDING_LOGIN_OK 계정=(\S+) DB=(\S+) sha256=([a-f0-9]{64})$",text)
    require(rc==0 and len(matches)==1 and matches[0]==(ctx["founding_owner"],ctx["database"],ctx["founding_dsn_pin"]),"founding account")
    from s9_closure import verify
    require(verify(ctx) is True,"S5 closure mismatch")
    linux=SimpleNamespace(public=ctx["public"],evidence=ctx["evidence"],dsn=founding,r=SimpleNamespace(person=ctx["requester"]))
    require(ctx["verify_field_tools"]("pc3") is True,"field tools before plan")
    out=create(linux,block=ctx["run_block"])
    raw=(out/"plan.json").read_bytes()
    doc=json.loads(raw)
    require(doc["tenant"]==ctx["tenant"] and doc["epoch"]==ctx["epoch"],"fresh tenant or epoch")
    require(ctx["verify_field_tools"]("pc3") is True,"field tools before registration")
    registered=register(linux,raw,block=ctx["run_block"])
    require(ctx["read_registered"](registered)==raw,"registered bytes")
    return out,registered
