"""One interactive browser session per decision. Never cache credentials."""
import argparse, base64, hashlib, json, os, re, secrets, ssl, subprocess, sys, time, webbrowser
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from urllib.parse import urlsplit,parse_qs,urlencode
import httpx
from register import require,read,pin,HERE,digest

CALLBACK="http://127.0.0.1:3005/callback"
CLIENT="sv-portal"

def login(issuer,client,opener=webbrowser.open):
    require(issuer.startswith("https://") and not any(c in issuer for c in "?#@"))
    state=secrets.token_urlsafe(32)
    verifier=secrets.token_urlsafe(64)
    challenge=base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
    endpoint=issuer+"/protocol/openid-connect/"
    params=dict(client_id=CLIENT,response_type="code",scope="openid inv.api",prompt="login",
                max_age=300,redirect_uri=CALLBACK,state=state,nonce=secrets.token_urlsafe(32),
                code_challenge=challenge,code_challenge_method="S256")
    codes=[]
    class Callback(BaseHTTPRequestHandler):
        def log_message(self,*a):pass
        def setup(self):
            super().setup()
            self.connection.settimeout(3)
        def do_GET(self):
            url=urlsplit(self.path)
            q=parse_qs(url.query)
            ok=(self.headers.get("Host")=="127.0.0.1:3005" and url.path=="/callback"
                and not url.netloc and q.get("state")==[state] and q.get("iss",[issuer])==[issuer]
                and len(q.get("code",[]))==1 and "error" not in q)
            if ok:codes.append(q["code"][0])
            self.send_response(200 if ok else 400)
            self.send_header("Cache-Control","no-store")
            self.send_header("Referrer-Policy","no-referrer")
            self.send_header("Content-Type","text/plain")
            self.end_headers()
            self.wfile.write(b"Return to the acceptance command." if ok else b"Invalid callback.")
    with HTTPServer(("127.0.0.1",3005),Callback) as server:
        server.handle_error=lambda *args:None
        server.timeout=1
        require(opener(endpoint+"auth?"+urlencode(params)))
        until=time.monotonic()+240
        while not codes and time.monotonic()<until:server.handle_request()
    require(len(codes)==1,"login incomplete")
    r=client.post(endpoint+"token",data=dict(client_id=CLIENT,grant_type="authorization_code",
             redirect_uri=CALLBACK,code=codes.pop(),code_verifier=verifier))
    require(r.status_code==200)
    return r.json()["access_token"]

def api_call(client,base,token):
    def request(method,path,body=None):
        headers={"Authorization":"Bearer "+token}
        if method=="POST":headers["Idempotency-Key"]=secrets.token_hex(24)
        r=client.request(method,base+path,json=body,headers=headers)
        if r.status_code not in (200,201,202):
            raise ValueError("API refused "+str(r.status_code))
        return r.json()
    return request

def limits_ok(items):
    return isinstance(items,list) and 0<len(items)<=64 and all(
        isinstance(x,str) and x.strip() and len(x)<=300 for x in items)

def sequence(c,tenant,bundle):
    import uuid
    rid=bundle["releaseId"]
    manifest=bundle["review"]["manifestSha256"]
    require(re.fullmatch("[0-9a-f]{64}",manifest))
    c.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY")
    c.execute("SELECT set_config('inv.tenant_id',%s,true)",(str(uuid.UUID(tenant)),))
    rows=c.execute("""SELECT a.acceptance_id,a.known_limitations,w.withdrawn_at,clock_timestamp()
        FROM public.release_manifests m
        JOIN public.acceptance_records a USING(tenant_id,release_id)
        LEFT JOIN public.release_acceptance_withdrawals w
         ON (w.tenant_id,w.release_id,w.acceptance_id,w.accepted_manifest_sha256)
          = (a.tenant_id,a.release_id,a.acceptance_id,a.accepted_manifest_sha256)
         AND w.withdrawn_at BETWEEN a.decided_at AND clock_timestamp()
        WHERE m.tenant_id=%s AND m.release_id=%s AND m.manifest_sha256=%s
         AND a.accepted_manifest_sha256=m.manifest_sha256
         AND a.outcome='conditional' AND a.acceptance_id_ref='AC-12'
        ORDER BY a.decided_at DESC,a.acceptance_id""",(tenant,rid,manifest)).fetchall()
    if not rows or not all(limits_ok(x[1]) for x in rows):
        raise SystemExit("NB-75로 돌아가 같은 선언서의 조건부 인수와 한계를 확인하세요.")
    if not all(x[2] for x in rows):
        raise SystemExit("NB-76으로 돌아가 같은 결정의 철회를 확인하세요.")
    aid,_,_,now=rows[0]
    return f"AC12 {manifest} {aid} {int(now.timestamp())}"

def prerequisite(detail,rid,manifest,phrase=None):
    row=detail["release"]
    records={x["acceptanceId"] for x in detail["acceptances"]
        if x["outcome"]=="conditional" and x["acceptanceIdRef"]=="AC-12"
        and x["manifestMatches"] is True and x["acceptedManifestSha256"]==manifest
        and limits_ok(x["knownLimitations"])}
    if row["releaseId"]!=rid or row["manifestSha256"]!=manifest or not records:
        raise SystemExit("NB-75로 돌아가 같은 선언서의 조건부 인수와 한계를 확인하세요.")
    if phrase is not None:
        parts=phrase.split()
        if not (len(parts)==4 and parts[:2]==["AC12",manifest] and parts[2] in records
                and re.fullmatch("[0-9]{10}",parts[3]) and 0<=time.time()-int(parts[3])<=300):
            raise SystemExit("NB-77 첫 블록에서 철회 확인 문구를 다시 받으세요.")

def decide(call,bundle,target,ask=input):
    review=bundle["review"]
    rid=bundle["releaseId"]
    require(re.fullmatch(r"[a-z]+_[0-9A-Z]{26}",rid))
    root="/v1/release-manifests/"+rid
    decisions=root+"/acceptance-decisions"
    manifest=review["manifestSha256"]
    require(re.fullmatch("[a-f0-9]{64}",manifest))
    def check():
        detail=call("GET",root)
        current=detail["release"]
        require(current["releaseId"]==rid and current["manifestSha256"]==manifest and
                current["version"]==review["version"],"manifest changed")
        components=current["components"]
        require(digest(components)==manifest,"component hash differs")
        by_key={(item["kind"],item["name"]):item["digest"] for item in components}
        require(len(components)==len(by_key) and by_key["source",review["source"]]==hashlib.sha256(review["source"].encode()).hexdigest())
        require(by_key["observation","bounded-deployment-v1"]==digest(review["window"]))
        require(by_key["deployment","images"]==digest(review["images"]))
        require(by_key["human","summary"]==digest([review["version"],review["author"],review["verdict"],review["limitations"]]))
        require(by_key["observations","sources"]==digest(review["observations"]))
        require({k:v for (kind,k),v in by_key.items() if kind=="proof"}==review["proof"])
        require({k:v for (kind,k),v in by_key.items() if kind=="image"}=={k:v["imageId"] for k,v in review["images"].items()})
        page=call("GET",root+"/acceptance-evidence?acceptanceIdRef=AC-12")
        require(page["scopeVerified"] and not page["nextCursor"] and page["releaseId"]==rid)
        require(page["policyRegistrySha256"]==review["policy"] and page["targetRegistryFileSha256"]==review["targets"])
        def refs(rows):
            from datetime import datetime
            return sorted((x["evidenceId"],x["evidenceSha256"],datetime.fromisoformat(x["observedAt"])) for x in rows)
        require(refs(page["items"])==refs(bundle["measurementRefs"]))
        return detail
    detail=check()
    print(json.dumps(bundle,ensure_ascii=False,indent=2))
    print("구간 양끝의 배포를 관측했습니다. 제품이 실행마다 판본을 기록한 영수증은 없습니다.")
    print("제품 목록에는 실제 승인 상태가 표시되지 않습니다. 등록한 제한과 원문을 직접 확인하세요.")
    choice=ask("결정 입력 (조건부 / 최종 / 확인 / 철회 / 중단) ").strip()
    phrase=None
    if choice in ("최종","확인"):
        prerequisite(detail,rid,manifest)
        phrase=ask("NB-77 PC3 철회 확인 문구 (5분 이내) ")
        prerequisite(detail,rid,manifest,phrase)
    common=dict(acceptanceIdRef="AC-12",targetManifestSha256=manifest,
                targetRefs=[dict(targetId=target["targetId"],targetSha256=target["targetSha256"])],
                measurementRefs=bundle["measurementRefs"])
    if choice in ("조건부","최종"):
        conditional=choice=="조건부"
        if not conditional:print("잔여 제한이 있어도 추가 조건 없이 인수하는 제안입니다.",review["limitations"])
        limitations=[]
        if conditional:
            while True:
                item=ask("실제 조건 한 줄 (입력 완료 시 빈 줄) ").strip()
                if not item:break
                require(0<len(item)<=300 and len(limitations)<64)
                limitations.append(item)
            require(limitations)
        reason=ask("결정 사유 코드 ").strip()
        require(re.fullmatch("[A-Z][A-Z0-9_]{2,63}",reason))
        path=decisions
        body=dict(**common,reasonCode=reason,outcome="conditional" if conditional else "accepted",
                  knownLimitations=limitations)
    elif choice=="확인":
        proposal=ask("제안 번호 ").strip()
        require(re.fullmatch("[a-z]+_[0-9A-Z]{26}",proposal))
        path=decisions+"/"+proposal
        pending=call("GET",path)
        require(pending["proposalId"]==proposal and pending["releaseId"]==rid and pending["outcome"]=="accepted")
        for k,v in common.items():require(pending[k]==v,"proposal differs")
        print(json.dumps(pending,ensure_ascii=False,indent=2))
        print("확인 시 남은 제한과 함께 최종 인수합니다.",review["limitations"])
        body=dict(proposalDigest=pending["proposalDigest"],targetManifestSha256=manifest)
        path+="/confirm"
    elif choice=="철회":
        aid=ask("철회할 결정 번호 ").strip()
        require(re.fullmatch("[a-z]+_[0-9A-Z]{26}",aid))
        reason=ask("철회 사유 (manifest-superseded / acceptance-error / security-concern / operator-request) ").strip()
        require(reason in ("manifest-superseded","acceptance-error","security-concern","operator-request"))
        body=dict(acceptedManifestSha256=manifest,reasonCode=reason)
        path=root+"/acceptances/"+aid+"/withdrawals"
    else:raise ValueError("stopped")
    print(path,json.dumps(body,ensure_ascii=False,indent=2))
    require(ask("직접 진행하려면 결정 종류와 선언서 해시를 공백으로 구분해 입력 ")==choice+" "+manifest)
    detail=check()
    if phrase is not None:prerequisite(detail,rid,manifest,phrase)
    answer=call("POST",path,body)
    print({k:v for k,v in answer.items() if k in ("proposalId","acceptanceId","withdrawalId","state","outcome")})
    return answer

def browser_proof(source,folder,run_number):
    import io, zipfile
    raw=(folder/"proof"/"web").read_bytes()
    obj=read(folder/"proof"/"web")
    if obj.get("codeSha") or obj.get("gitSha"):
        require(all(obj[k]==source for k in ("codeSha","gitSha") if k in obj))
        return source
    require(re.fullmatch("[1-9][0-9]{1,19}",str(run_number)),"browser run required")
    def api(path):
        return subprocess.run(["gh","api","repos/egparadise/SaintVision-Invion/actions/"+path],
            capture_output=True,timeout=60,check=True).stdout
    run=json.loads(api("runs/"+str(run_number)))
    require(run["head_sha"]==source and run["path"]==".github/workflows/desktop-browser.yml"
            and run["status"]=="completed" and run["conclusion"]=="success" and run["run_attempt"]==1)
    meta=json.loads(api("runs/"+str(run_number)+"/artifacts?per_page=100"))
    require(meta["total_count"]==len(meta["artifacts"]))
    item,=[x for x in meta["artifacts"] if x["name"]=="desktop-browser-safe-evidence"]
    require(not item["expired"] and item["size_in_bytes"]<=50000000)
    content=api("artifacts/"+str(int(item["id"]))+"/zip")
    require(item["digest"]=="sha256:"+hashlib.sha256(content).hexdigest())
    with zipfile.ZipFile(io.BytesIO(content)) as z:
        proof,=[x for x in z.infolist() if x.filename=="vf-desktop-browser-ci.json"]
        require(proof.file_size==len(raw) and z.read(proof)==raw)
    return run["head_sha"]

def readiness(root, tenant, bundle, collect=None, browser_run=None):
    from types import SimpleNamespace
    from observe import observe
    import operational_readiness as op
    import psycopg
    review=bundle["review"]
    rid=bundle["releaseId"]
    current=observe(review["source"])["deployment"]
    dsn=os.environ["INV_READINESS_DSN"]
    with psycopg.connect(dsn) as c:
        rows=c.execute("select epoch,version_num from inv.control_epoch cross join public.alembic_version where singleton").fetchall()
        require(len(rows)==1)
        current.update(epoch=str(rows[0][0]),revision=rows[0][1])
    args=SimpleNamespace(tenant=tenant,release=rid,project=None,user=None,snapshot=False,
                         acceptance_evidence=True,dsn=dsn,observation=(review["window"],current))
    def status():
        data=op.report(args)["acceptanceEvidence"]
        require(data["manifestSha256"]==review["manifestSha256"] and data["releaseId"]==rid
                and type(data["operatorSignOff"]) is bool)
        print("운영 승인",data["operatorSignOff"],"미충족",data["signOffUnmet"])
        return data["operatorSignOff"]
    if collect:
        with psycopg.connect(dsn) as c:sequence(c,tenant,bundle)
    signed=status()
    if not collect:
        print("수집기 전체 판정이 없어 완료로 표시하지 않습니다.")
        return False
    source=review["source"]
    name="ac12-"+secrets.token_hex(12)
    folder=collect.resolve()
    command=[sys.executable,"-B",str(root/"tools/collect_s12_acceptance_evidence.py"),
        "--tenant",tenant,"--release",rid,"--executor",os.environ["INV_S12_EXECUTOR"],
        "--label",name,"--out-dir",str(folder),"--on-site-evidence",str(folder/"on-site"),
        "--release-manifest",str(folder/"images.json"),"--web-smoke-proof",str(folder/"proof"/"web"),
        "--pitr-archive",str(folder/"archive"),"--pitr-backups",str(folder/"backups")]
    require(hashlib.sha256((folder/"proof"/"web").read_bytes()).hexdigest()==review["proof"]["web"])
    require(read(folder/"images.json")["services"]==review["images"])
    env={k:v for k,v in os.environ.items() if k in ("PATH","SYSTEMROOT","TEMP","TMP","HOME","INV_READINESS_DSN","INV_PITR_DSN")}
    env["PYTHONPATH"]=os.pathsep.join(str(root/x) for x in ("","src","services/control-plane/src"))
    command.extend(["--web-smoke-sha",browser_proof(source,folder,browser_run)])
    r=subprocess.run(command,cwd=root,env=env,capture_output=True,timeout=600)
    result=read(folder/(name+".json"))
    require(result["codeSha"]==source and result["acceptance"]=="AC-12" and result["inputs"]["releaseGiven"] is True)
    print("수집기 전체 판정",result["verdict"],name)
    live=observe(source)["deployment"]
    require(live=={k:v for k,v in current.items() if k not in ("epoch","revision")})
    return complete(signed and status(),result,r.returncode)

def complete(signed,result,code):
    return signed is True and code==0 and result["verdict"]=="PASS" and bool(result["items"]) and all(
        item["status"]=="PASS" for item in result["items"].values())

def main():
    p=argparse.ArgumentParser()
    p.add_argument("root",type=Path)
    p.add_argument("bundle",type=Path)
    mode=p.add_mutually_exclusive_group(required=True)
    mode.add_argument("--sequence",action="store_true")
    mode.add_argument("--status",action="store_true")
    mode.add_argument("--check-off",action="store_true")
    mode.add_argument("--interactive-only",action="store_true")
    p.add_argument("--browser-run")
    p.add_argument("--collect",type=Path)
    a=p.parse_args()
    require(not a.collect or a.status)
    require(not a.browser_run or a.collect)
    root=a.root.resolve()
    source=pin(root)
    bundle=read(a.bundle)
    require(source==bundle["review"]["source"])
    site=read(HERE/"site.json")
    target=read(root/"contracts/release-acceptance-target-registry-v1.json")["targets"][0]
    if a.sequence:
        import psycopg
        with psycopg.connect(os.environ["INV_READINESS_DSN"]) as c:
            print(sequence(c,site["tenant"],bundle))
        return
    if not a.status:
        require(sys.stdin.isatty(),"direct input required")
        require(re.fullmatch("https://[A-Za-z0-9.-]+(:[0-9]+)?",site["api"]))
        ctx=ssl.create_default_context(cafile=str(HERE/"site-ca.pem"))
        with httpx.Client(verify=ctx,trust_env=False,follow_redirects=False,timeout=15) as c:
            token=login(site["issuer"],c)
            if a.check_off:
                rid=bundle["releaseId"]
                require(re.fullmatch(r"[a-z]+_[0-9A-Z]{26}",rid))
                r=c.get(site["api"]+"/v1/release-manifests/"+rid+"/acceptance-decisions",headers={"Authorization":"Bearer "+token})
                require(r.status_code==503 and "SYS-0003" in r.text and "Release acceptance prerequisites are unavailable." in r.text)
                print("인수 대기 목록 접근 차단 확인. 서버의 쓰기 설정 제거도 별도로 확인하세요.")
            else:
                decide(api_call(c,site["api"],token),bundle,target)
            del token
    if a.check_off or a.interactive_only:
        print("실측 운영 판정은 배포 호스트에서 --status로 확인하세요. 이 단계에서는 완료로 표시하지 않습니다.")
        return
    if readiness(root,site["tenant"],bundle,a.collect,a.browser_run):
        print("확인용 판정 통과. 08 순서 ④ 정식 수집이 필요합니다.")
    elif a.collect:sys.exit("인수 미완료")

if __name__=="__main__":
    try:main()
    except Exception as e:sys.exit("Decision or readback incomplete. Check status before another action. "+type(e).__name__)
