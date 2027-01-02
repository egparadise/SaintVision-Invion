"""One hosted process. The local preview cannot run field operations."""
from pathlib import Path
import os,re,time,hashlib
from types import SimpleNamespace
from continuity import require,check_import
PATHS="private repo driver trust public evidence state dsn_file env_file receipt config_dir".split()
LABELS="tenant epoch product db_container db_volume".split()
def frozen(ctx):
    require(all(isinstance(ctx[k],Path) and ctx[k].is_absolute() for k in PATHS),"absolute paths")
    require(all(type(ctx[k]) is str and ctx[k] for k in LABELS),"identity")
    require(callable(ctx["run"]),"command channel")
    return tuple(ctx[k] for k in PATHS+LABELS)
def bind_project(ctx,db,revision):
    if revision!="0074_device_withdrawal":return
    row=db.execute("SELECT project_id FROM inv.projects WHERE tenant_id=%s ORDER BY project_id LIMIT 1",(ctx["tenant"],)).fetchone()
    project=row[0] if row else None
    require(ctx.setdefault("s0_project",project)==project,"original project changed")
    if project is None:print("S0_PROJECT_MISSING",flush=True)

def check_live(ctx,revision="0091_single_operator_approval"):
    import psycopg,subprocess,json
    value=ctx['installer']().strip().replace("postgresql+psycopg://","postgresql://")
    with psycopg.connect(value,connect_timeout=8) as c:
        c.read_only=True
        require(c.execute("select version_num from public.alembic_version").fetchall()==[(revision,)],"revision")
        require(c.execute("select tenant_id::text from inv.tenants").fetchall()==[(ctx['tenant'],)],"tenant")
        require(c.execute("select epoch::text from inv.control_epoch where singleton").fetchall()==[(ctx['epoch'],)],"epoch")
        bind_project(ctx,c,revision)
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

def connect(ctx,run_middle,approved,observe=check_live):
    original=frozen(ctx)
    expected,files,pins=approved
    def verify():
        require(frozen(ctx)==original and observe(ctx)==expected,"229d DB changed")
        require(tuple(ctx["bound_files"])==files,"wrong evidence paths")
        verify_files(files,pins)
    verify()
    result=run_middle(ctx)
    require(result is ctx,"S4 context replaced")
    verify()
    require(callable(result["read_registered"]) and result["session"] is not None and re.fullmatch("[a-f0-9]{64}",result["backup_pin"]),"S8 evidence")
    from uuid import UUID
    require(str(UUID(result["requester"]))==result["requester"],"requester")
    return result
def move_with_backup(ctx,manifest):
    from snapshot_gate import attach
    import db_stages
    from pathlib import Path
    require(hashlib.sha256(Path(db_stages.__file__).read_bytes()).hexdigest()==manifest["jobSources"]["db_stages.py"],"DB stage source changed")
    attach(ctx,ctx["db_blocks"],manifest["backupSources"])
    db_stages.move(ctx)
    require("backup_credentials" in ctx,"NB-240a and NB-191b not complete")
    return ctx

def start_plan(ctx):
    from relay_prepare import clock_check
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
    clock_check(ctx,"S9")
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
def part_pins(blocks):
    result={}
    for (n,i),body in blocks.items():
        require(re.fullmatch("[A-Za-z0-9_-]+",n) and type(i) is int and i>0 and type(body) is str and body,"invalid field part")
        result[n+"."+str(i)]=hashlib.sha256(body.encode()).hexdigest()
    require(result,"empty field parts")
    return result

def bind_inputs(ctx,manifest,preparation_blocks,later_blocks,prepare_inputs,later,*,relay_trial=False):
    require(part_pins(preparation_blocks)==manifest["preparation"] and part_pins(later_blocks)==manifest["later"],"field sources changed")
    require(isinstance(prepare_inputs,dict) and prepare_inputs.get("sha")==manifest["product"] and isinstance(later,dict),"private inputs")
    method=later.get("boot_method","screen")
    require(type(relay_trial) is bool and (method=="screen" and not relay_trial or
            method=="relay" and relay_trial and manifest["state"]=="draft"),"boot method not approved")
    ctx.update(preparation=dict(preparation_blocks),later_blocks=dict(later_blocks),
               prepare_inputs=dict(prepare_inputs),later=dict(later,boot_method=method))
    return ctx

def bind_sites(ctx):
    import ipaddress
    addresses=ctx["address"]
    require(set(addresses)=={"pc1","pc2","pc3","pc4"} and len(set(addresses.values()))==4,"site map")
    require(all(ipaddress.IPv4Address(ip).is_private and not ipaddress.IPv4Address(ip).is_loopback
                for ip in addresses.values()),"trial addresses")
    s14=ctx["later"].setdefault("s14",{})
    for key,value in dict(account="sv-relay",pc4_addr=addresses["pc4"],cp_host=addresses["pc3"],cp_port=22).items():
        require(s14.setdefault(key,value)==value,"S14 site mismatch")

def single_job(manifest,front,finish):
    require(manifest["state"]=="final" and not manifest["pending"] and not manifest["missing"] and manifest["timeoutMinutes"]==180,"unapproved preview")
    require(os.environ.get("GITHUB_ACTIONS")=="true" and os.environ.get("RUNNER_ENVIRONMENT")=="github-hosted" and os.environ.get("GITHUB_REF")=="refs/heads/ci/codex/s11-link" and os.geteuid()==0,"hosted only")
    import s5_s8
    begin=time.monotonic()
    ctx,approved=front(manifest)
    # This entry point has already verified the disposable hosted branch.
    require(ctx.setdefault("s15_synthetic",True) is True,"S15 trial scope")
    bind_sites(ctx)
    owner_kit=ctx.get("owner_kit")
    require(owner_kit==ctx["later"]["home5"]==Path("/root/SaintVisionIssuance"),"owner install directory")
    require(ctx["product"]==manifest["product"]==os.environ["S9_PRODUCT"],"product")
    require(ctx["database"]==approved[0][1],"229d database")
    blocks=ctx["middle_blocks"]
    require({n+"."+lang:hashlib.sha256(raw.encode()).hexdigest() for (n,lang),raw in blocks.items()}==manifest["middle"],"S5-S8 sources changed")
    from snapshot_gate import bind_backup
    bind_backup(ctx)
    gate=ctx["workspace_gate"]
    gate.check(gate.version)
    connect(ctx,s5_s8.run,approved)
    gate.after_kill()
    require(part_pins(ctx["later_blocks"])==manifest["later"] and ctx["later"]["boot_method"]=="screen","S9 input mismatch")
    import owner_prepare
    require(ctx["owner_kit"]==owner_kit==ctx["later"]["home5"],"owner kit replaced")
    require(owner_prepare.run(ctx) is True and ctx["owner_kit"]==owner_kit,"recovery ledger missing")
    out,registered=start_plan(ctx)
    import s9_s13
    require(s9_s13.run(ctx,out,registered) is ctx,"S9-S13 context replaced")
    require(gate.made and check_live(ctx)==approved[0],"S13 state mismatch")
    require(part_pins(ctx["first_blocks"])==manifest["first"],"first renewal sources")
    times=finish(ctx,out,registered)
    check_import(**times)
    require(part_pins(ctx["second_blocks"])==manifest["second"],"second renewal sources")
    run_after_first(ctx,out,registered,manifest)
    require(time.monotonic()-begin<10800,"job limit")

def run_after_first(ctx,out,registered,manifest):
    import s15_after
    require(ctx.get("s15_synthetic") is True and "s0_project" in ctx,"missing trial scope")
    original=ctx["s0_project"]
    require(part_pins(s15_after.collect(ctx["s15_sources"]))==manifest["s15"],"S15 sources")
    require(s15_after.after_second(ctx,out,registered) is ctx and ctx.get("s15_verified") is True,"S15 missing")
    require(ctx.get("s15_project") and ctx["s15_project"]!=original and ctx["s0_project"]==original,
            "trial project separation")
    import s16_after
    require(part_pins(s16_after.collect(ctx["s16_sources"]))==manifest["s16"],"S16 sources")
    require(s16_after.run(ctx) is ctx,"S16 context replaced")

def attach_browser(ctx,browser,realm):
    # BrowserContext must belong to the existing synthetic realm and its trusted CA.
    require(realm is ctx["realm"] and ctx["origin"]=="https://127.0.0.1:18443","S2 origin")
    def login(page):
        from playwright.sync_api import expect
        require(page.context is browser,"browser context")
        try:
            page.goto(ctx["origin"]+"/",wait_until="domcontentloaded")
            button=page.get_by_role("button",name="조직 계정으로 로그인")
            expect(button).to_be_visible(timeout=15000)
            button.click()
            realm.sign_in(page,"requester")
            expect(page.get_by_role("button",name="로그아웃")).to_be_visible(timeout=20000)
        except Exception:
            raise RuntimeError("S6 screen login failed") from None
    ctx.update(browser=browser,login=login)
