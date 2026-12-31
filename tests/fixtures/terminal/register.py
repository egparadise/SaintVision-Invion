"""Local AC-12 registration. No decision is made by this command."""
import argparse, hashlib, json, os, re, sys, uuid
from pathlib import Path
from datetime import datetime, timezone
from sqlalchemy import create_engine, text
from sqlalchemy.orm import Session
from psycopg.conninfo import conninfo_to_dict

HERE = Path(__file__).resolve().parent
VERSION = "ac12-field/1"

def require(ok, message="input differs"):
    if not ok:
        raise ValueError(message)

def unique(items):
    obj = dict(items)
    require(len(items) == len(obj), "duplicate field")
    return obj

def read(path):
    return json.loads(path.read_text(encoding="utf8"), object_pairs_hook=unique)

def sha(data):
    return hashlib.sha256(data).hexdigest()

def digest(x):
    return sha(json.dumps(x, sort_keys=True, separators=(",",":"), allow_nan=False).encode())

def pin(root):
    lock = read(HERE/"pins.json")
    for name, expected in lock["files"].items():
        f = root/name
        require(f.resolve() == f and sha(f.read_bytes()) == expected, "source differs")
    sys.dont_write_bytecode = True
    sys.path[:0] = [str(root/x) for x in ("src","services/control-plane/src","tools")]
    return lock["source"]

SOURCE = """
SELECT r.run_id,r.project_id,r.attempt,a.node_id,a.command_id,b.workspace_id,
 e.evidence_id,e.envelope,p.envelope AS commitment,p.content_hash AS fingerprint,
 p.object_id,s.receipt_id,s.envelope AS receipt,s.content_hash AS receipt_hash,
 o.content_hash AS object_hash,o.size_bytes,c.completed_at,r.created_at
 FROM inv.runs r JOIN inv.business_runs b USING(tenant_id,project_id,run_id)
 JOIN inv.execution_attempts a USING(tenant_id,project_id,run_id,attempt)
 JOIN inv.result_completions c USING(tenant_id,run_id,attempt,command_id)
 JOIN inv.result_commitments p USING(tenant_id,project_id,run_id,attempt,command_id,evidence_id)
 JOIN inv.evidence e USING(tenant_id,run_id,evidence_id,command_id)
 JOIN inv.node_stop_receipts s USING(tenant_id,command_id)
 JOIN inv.storage_objects o USING(tenant_id,project_id,object_id)
 WHERE r.tenant_id=:tenant AND r.project_id=:project AND r.run_id=:run
 AND r.state='succeeded' AND o.state='ready' AND e.evidence_id=:evidence AND e.command_id=a.command_id
"""

def verify(row, spec):
    from inv.contracts import validate_contract
    from inv.output_ingestion import output_bytes
    e,r = row.envelope,row.receipt
    validate_contract("EvidenceEnvelope",e)
    validate_contract("NodeStopReceipt",r)
    require(row.commitment == e and e["result"] == "succeeded")
    require(e["tenantId"] == spec["tenant"] and e["runId"] == spec["run"] and e["evidenceId"] == spec["evidence"])
    for key, expected in dict(tenantId=spec["tenant"],projectId=spec["project"],runId=spec["run"],
                              commandId=str(row.command_id),nodeId=row.node_id,receiptId=str(row.receipt_id)).items():
        require(r[key] == expected)
    require(r["processStarted"] is True and r["exitCode"] == 0 and r["reason"] == "exited")
    require(digest(r) == row.receipt_hash == spec["receiptSha256"])
    require(digest(e) == spec["evidenceSha256"])
    require(digest(dict(command=str(row.command_id),object=str(row.object_id),evidence=e)) == row.fingerprint)
    raw = output_bytes(r)
    require(sha(raw) == row.object_hash == e["outputSha256"] and len(raw)==row.size_bytes)
    return dict(origin="transcribed-from-inv.evidence",tool=VERSION,runId=row.run_id,
                projectId=row.project_id,sourceEvidenceId=row.evidence_id,sourceSha256=digest(e),
                receiptId=str(row.receipt_id),receiptSha256=digest(r),commitmentSha256=row.fingerprint,
                outputSha256=row.object_hash,completedAt=row.completed_at.isoformat())

def register(s, plan, source, apply):
    from saintvision.services import pilot, evidence, release_acceptance_policy as policy
    from saintvision.services.release_acceptance_resolver import bind_evidence,load_target_registry
    from saintvision.services.release_acceptance_digest import format_instant
    from saintvision.db.session import tenant_scope
    tenant = uuid.UUID(plan["tenant"])
    require(str(tenant)==plan["tenant"] and plan["source"]==source)
    require(re.fullmatch(r"[\w.-]{1,32}",plan["version"]) and str(plan["verdict"]).isdigit())
    require(isinstance(plan["limitations"],list) and all(isinstance(x,str) and 0<len(x)<=300 for x in plan["limitations"]))
    require(1<=len(plan["records"])<=64 and len({r["evidence"] for r in plan["records"]})==len(plan["records"]))
    require(set(plan["proof"])=={"journey","targets","recovery","web","verdict"} and
            all(re.fullmatch("[0-9a-f]{64}",h) for h in plan["proof"].values()))
    require(s.execute(text("SELECT version_num FROM public.alembic_version")).scalar_one()==plan["images"]["alembicVersion"])
    actor=s.scalar(text("select session_user"))
    with tenant_scope(s,tenant):
        s.execute(text("SET LOCAL ROLE inv_kernel"))
        require(str(s.execute(text("SELECT epoch FROM inv.control_epoch WHERE singleton")).scalar_one())==plan["images"]["controlEpoch"])
        rows=[]
        for item in plan["records"]:
            args={**item,"tenant":str(tenant)}
            row=s.execute(text(SOURCE),args).one()
            window=plan["window"]
            start,end=(datetime.fromisoformat(window[x]) for x in ("start","end"))
            now=s.scalar(text("select clock_timestamp()"))
            from datetime import timedelta
            require(now-timedelta(days=14)<=start<=row.created_at<=row.completed_at<=end<=now)
            rows.append((row,verify(row,args)))
        s.execute(text("SET LOCAL ROLE inv_app"))
        require(s.scalar(text("select count(*) from public.users where tenant_id=:t and user_id=:u and status='active'"),
                         dict(t=tenant,u=plan["author"]))==1)
        for row,orig in rows:
            s.execute(text("""SELECT r.run_id FROM public.runs r JOIN public.workloads w USING(tenant_id,workload_id)
                JOIN public.workspaces x USING(tenant_id,workspace_id)
                WHERE r.tenant_id=:t AND r.run_id=:r AND r.workspace_id=:w AND w.project_id=:p AND x.project_id=:p"""),
                dict(t=tenant,r=row.run_id,w=row.workspace_id,p=row.project_id)).one()
            orig.update(author=plan["author"],writer=actor)
        pol=policy.load(pinned_sha256=policy.digest_of(),pinned_version=1)
        require(pol.usable)
        registry=load_target_registry()
        payload=[dict(kind="observation",name="bounded-deployment-v1",digest=digest(plan["window"])),dict(kind="source",name=source,digest=sha(source.encode())),
                 dict(kind="deployment",name="images",digest=digest(plan["images"]["services"])),
                 dict(kind="input",name="review",digest=digest(plan)),
                 dict(kind="human",name="summary",digest=digest([plan["version"],plan["author"],plan["verdict"],plan["limitations"]])),
                 dict(kind="observations",name="sources",digest=digest([x for _,x in rows]))]
        payload.extend(dict(kind="proof",name=k,digest=v) for k,v in plan["proof"].items())
        for k,v in plan["images"]["services"].items():
            payload.append(dict(kind="image",name=k,digest=v["imageId"]))
        payload.sort(key=lambda c:(c["kind"],c["name"]))
        expected=pilot.canonical_digest(payload)
        preview=dict(window=plan["window"],version=plan["version"],source=source,manifestSha256=expected,author=plan["author"],
                     policy=pol.registry_sha256,targets=registry.file_sha256,observations=[x for _,x in rows],
                     images=plan["images"]["services"],proof=plan["proof"],verdict=plan["verdict"],limitations=plan["limitations"])
        previous=s.execute(text("""SELECT release_id,manifest_sha256,components,policy_version,policy_registry_sha256,
         target_registry_file_sha256,created_by_user_id FROM public.release_manifests WHERE tenant_id=:t AND version=:v"""),
         dict(t=tenant,v=plan["version"])).one_or_none()
        if previous:
            require(previous.manifest_sha256==expected and previous.components==payload and
                    previous.created_by_user_id==plan["author"] and previous.policy_version==pol.policy_version
                    and previous.policy_registry_sha256==pol.registry_sha256 and previous.target_registry_file_sha256==registry.file_sha256)
        if not apply:
            return dict(preview=preview,confirm=digest(preview),existing=bool(previous))
        require(apply==digest(preview),"preview changed")
        now=s.scalar(text("SELECT clock_timestamp()"))
        if not previous:
            release=pilot.create_release_manifest(s,tenant_id=tenant,version=plan["version"],
              components=[pilot.ReleaseComponent(**x) for x in payload],created_by_user_id=plan["author"],now=now)
            require(release.manifest_sha256==expected)
            release.policy_version=pol.policy_version
            release.policy_registry_sha256=pol.registry_sha256
            s.flush()
            rid=release.release_id
            for row,orig in rows:
                eid=evidence.record_evidence(s,tenant_id=tenant,run_id=row.run_id,action="ac12.transcribed",
                   actor_type="user",actor_id=plan["author"],input_schema="ac12-transcription-v1",
                   input_payload=orig,result=row.envelope["result"],now=now,telemetry=orig,
                   component_versions={"fieldTool":VERSION})
                bind_evidence(s,tenant_id=tenant,release_id=rid,evidence_id=eid,observed_at=now,now=now)
        else:
            rid=previous.release_id
        actual=s.execute(text("""SELECT e.evidence_id,e.recorded_at,e.envelope_sha256,e.input_sha256,e.actor_id,e.run_id
          FROM public.release_evidence_bindings b JOIN public.evidence_envelopes e ON e.tenant_id=b.tenant_id
          AND e.evidence_id=b.evidence_id AND b.evidence_recorded_at=e.recorded_at AND e.envelope_sha256=b.envelope_sha256
          WHERE b.tenant_id=:t AND b.release_id=:r AND e.action='ac12.transcribed' ORDER BY e.evidence_id"""),
          dict(t=tenant,r=rid)).all()
        require(sorted((x.run_id,x.input_sha256,x.actor_id) for x in actual)==
                sorted((r.run_id,evidence.canonical_sha256(o),plan["author"]) for r,o in rows))
        return dict(releaseId=rid,review=preview,measurementRefs=[dict(evidenceId=x.evidence_id,
                    observedAt=format_instant(x.recorded_at),evidenceSha256=x.envelope_sha256) for x in actual])

def main():
    import psycopg
    from observe import observe,same_interval
    p=argparse.ArgumentParser()
    p.add_argument("root",type=Path)
    p.add_argument("plan",type=Path)
    p.add_argument("--existing",type=Path)
    a=p.parse_args()
    source=pin(a.root.resolve())
    from role_release_manifest import _manifest,CANDIDATE,inspect
    from saintvision.services import release_acceptance_policy as policy,release_acceptance_resolver as targets
    images=_manifest(a.plan.with_name("images.json"))
    require(set(images["services"])==CANDIDATE and images["sourceSha"]==source)
    dsn=os.environ["AC12_INSTALL_DSN"]
    def clock():
        with psycopg.connect(dsn) as c:return c.execute("SELECT clock_timestamp()").fetchone()[0].isoformat()
    def live():
        require(inspect(images)["status"]=="VERIFIED")
        value=observe(source)
        now=value["deployment"]
        require(now["images"]=={k:v["imageId"] for k,v in images["services"].items()})
        require(now["policy"]==policy.digest_of() and now["targets"]==targets.load_target_registry().file_sha256)
        now.update(epoch=images["controlEpoch"],revision=images["alembicVersion"])
        return value
    require(a.existing or sys.stdin.isatty())
    if a.existing:
        window=read(a.existing)["review"]["window"]
        require(window["before"]["deployment"]==live()["deployment"])
    else:
        before=live()
        start=clock()
        print("지금 전용 실행을 시작하고 확정 뒤 계획 파일을 완성하세요. 완료 시 측정종료 입력",file=sys.stderr)
        require(input()=="측정종료")
        end=clock()
        after=live()
        same_interval(before,after)
        window=dict(before=before,after=after,start=start,end=end)
    plan=read(a.plan)
    require("window" not in plan and plan["images"]==images)
    plan["window"]=window
    require(set(plan["proof"])=={"journey","targets","recovery","web","verdict"})
    for label,expected in plan["proof"].items():
        with (a.plan.parent/"proof"/label).open("rb") as f:
            require(hashlib.file_digest(f,"sha256").hexdigest()==expected,"proof file differs")
    engine=create_engine("postgresql+psycopg://",connect_args=conninfo_to_dict(dsn),
                         isolation_level="SERIALIZABLE",hide_parameters=True)
    def run(confirm=None):
        with Session(engine) as s,s.begin():
            if not confirm or a.existing:s.execute(text("SET TRANSACTION READ ONLY"))
            s.execute(text("SET LOCAL lock_timeout='5s'"))
            return register(s,plan,source,confirm)
    preview=run()
    require(not a.existing or preview["existing"])
    print(json.dumps(preview,ensure_ascii=False,indent=2),file=sys.stderr)
    if a.existing:confirm=preview["confirm"]
    else:
        print("구간 앞뒤 관측이며 실행별 판본 영수증은 없습니다. 적용하려면 확인해시를 입력하세요.",file=sys.stderr)
        confirm=input().strip()
        require(confirm==preview["confirm"])
        require(live()["deployment"]==window["before"]["deployment"])
    result=run(confirm)
    print(json.dumps(result,ensure_ascii=False,indent=2))

if __name__=="__main__":
    try:main()
    except Exception as exc:sys.exit("Registration refused: "+type(exc).__name__)
