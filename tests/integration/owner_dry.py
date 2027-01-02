"""Disposable guide walk. No acceptance records or artifacts."""
import os, json, traceback, time, re
from pathlib import Path
from card25_real_login import KEPT
from single_operator_journey import OperatorLogin
from test_next_core_resume_journey import official_journey, pytestmark
from official_install import extract_run_id
from playwright.sync_api import expect

d = {}
ACTOR = "requester"
def mark(key,value=True):
    d[key]=bool(value)
    (Path(os.environ["RUNNER_TEMP"])/"guide.json").write_text(json.dumps(d))

def test_owner(monkeypatch,tmp_path):
    mark("start")
    try:
        with official_journey(monkeypatch,tmp_path,eval_stub=False,login=OperatorLogin,single_operator=True) as j:
            mark("setup")
            with j._orig_psycopg_connect(j.owner_dsn) as c:
                subject,person=c.execute("""SELECT o.subject_id,o.person_id FROM inv.operator_grants o
                    JOIN inv.business_subjects b USING(tenant_id,subject_id) WHERE b.user_id=%s AND b.tenant_id=%s""",
                    (j.user_ids[ACTOR],j.tenant_id)).fetchone()
                scope=c.execute("SELECT can_request,can_approve,created_as_owner,single_approval_version IS NOT NULL FROM inv.project_grants WHERE tenant_id=%s AND project_id=%s AND subject_id=%s",(j.tenant_id,j.project_id,subject)).fetchone()
                mark("creator_both",scope==(True,True,True,True))
                assert d["creator_both"]
                mark("audit",c.execute("""SELECT count(*) FROM public.audit_events WHERE tenant_id=%s AND action='project.created'
                    AND detail->>'projectId'=%s AND detail->>'singleOperatorApprovalGranted'='true'""",(j.tenant_id,j.project_id)).fetchone()[0]==1)
            mark("single")
            ids = [j.workspace_id]
            page = j.req_page
            for index in (2, 3):
                page.get_by_role("button", name="Workspaces (S03)", exact=True).click()
                page.get_by_role("button", name="+ 새 Workspace 생성").first.click()
                page.locator("[role='dialog'], form").last.locator("input").first.fill(f"work-journey-0{index}")
                with page.expect_response(lambda r: r.url.endswith("/workspaces") and r.request.method == "POST") as saved:
                    page.get_by_role("button", name="Workspace 생성", exact=True).click()
                assert saved.value.status == 201
                item = saved.value.json()["workspaceId"]
                ids.append(item)
                expect(page.get_by_test_id("workspace-card-" + item)).to_be_visible()
            assert len(set(ids)) == 3
            mark("previously_created_three")
            walk(j,ids)
        assert all(d.get(key) for key in """
            creator_both audit mode no_sim topology badge_online beat_value cert_date classic
            main_no_start main_waiting main_review main_approved main_accepted main_workspace_match
            success verified artifact download evidence same terminal wait_no_start wait_waiting
            wait_review wait_approved wait_accepted wait_workspace_match wait_terminal_requested
            terminal_shown prompt echo cancel stop warning expired logout
        """.split())
        mark("end")
    except Exception as exc:
        for f in traceback.extract_tb(exc.__traceback__):
            if "/tests/" in f.filename or "/src/inv/" in f.filename:
                mark(Path(f.filename).stem.lower()+"_"+str(f.lineno),False)
        if getattr(exc,"sqlstate",None):mark("sql_"+exc.sqlstate.lower(),False)
        mark("error_"+type(exc).__name__.lower(),False)
        raise
    finally:
        KEPT.close()

def walk(j,ids):
    login=j.idp
    p=j.browser.new_page(viewport={"width":1520,"height":980},accept_downloads=True)
    p.set_default_timeout(14000)
    t=p.get_by_test_id
    def b(label):return p.get_by_role("button",name=label).first
    def see(txt,ms=7000):
        try:expect(p.locator("body")).to_contain_text(txt,timeout=ms)
        except AssertionError:return False
        return True
    stage="entry"
    def capture():
        if p.url.startswith(j.origin):
            for label in p.evaluate("() => Array.from(window.guideVisible || [])"):mark("visible_"+label)
    p.add_init_script("""(() => {
      if (window.top !== window) return;
      const labels={res:"RES-0004",auth:"AUTH-0031",shard:"Shard plan not found",approval:"Approval is expired, stale, or unavailable",
        checkpoint:"Workspace checkpoint not found",output:"Committed output file unavailable"};
      const shown=window.guideVisible=new Set();
      document.addEventListener("DOMContentLoaded", () => {
        let busy=false;
        new MutationObserver(() => {
          if (busy) return;
          busy=true;
          requestAnimationFrame(() => {
            busy=false;
            const txt=document.body?.innerText || "";
            for (const [key,value] of Object.entries(labels)) if(txt.includes(value))shown.add(key);
          });
        }).observe(document.documentElement,{childList:true,characterData:true,subtree:true});
      });
    })()""")
    def response(r):
        if "/v1/" in r.url and r.status>=400:
            try:code=r.json()["code"]
            except Exception:code=""
            if code in ("RES-0004","AUTH-0031"):
                path=r.url.split("?",1)[0]
                segment=path.split("/")[-1]
                known={"shards","result","logs","changes","review","artifacts","attempts","checkpoint","start","checkpoints","challenge","decision","model-retry-eligibility","resume","builds","evidence","plan","storage-samples","handoff"}
                target=segment if segment in known else "id"
                target=target.replace("-","_")
                prefix="res" if code=="RES-0004" else "auth"
                mark(prefix+"_"+stage+"_"+target)
                mark(prefix+"_get",r.request.method=="GET")
                detail=r.json().get("detail")
                for key,value in {"shard":"Shard plan not found","expired":"Approval is expired, stale, or unavailable","checkpoint":"Workspace checkpoint not found","output":"Committed output file unavailable","run":"Run not found","workspace":"Workspace unavailable"}.items():
                    if detail==value:mark(prefix+"_cause_"+key)
            for category in ("workspace","terminal","approvals","artifacts","session","nodes","runs","projects","operations"):
                if "/"+category in r.url.split("?",1)[0]:
                    mark(category+"_"+str(r.status))
                    break
            mark("http_"+str(r.status)+("_"+code.lower().replace("-","_") if re.fullmatch("[A-Z]{2,8}-[A-Z0-9]{1,12}",str(code)) else ""))
    p.on("response",response)
    def portal(tag):
        seen=[]
        p.on("popup",lambda q:seen.append(q))
        b("조직 계정으로 로그인").click()
        p.wait_for_timeout(1200)
        mark(tag+"_popup",bool(seen))
        if seen and not seen[0].is_closed() and seen[0].locator("#password").is_visible():login.sign_in(seen[0],ACTOR)
        p.locator("#password").or_(b("로그아웃")).first.wait_for()
        mark(tag+"_password",p.locator("#password").is_visible())
        if p.locator("#password").is_visible():login.sign_in(p,ACTOR)
        b("로그아웃").wait_for()
        if tag!="entry":mark(tag+"_project_retained",t("project-selector").input_value()==j.project_id)
        if t("project-selector").input_value()!=j.project_id:t("project-selector").select_option(j.project_id)
        mark(tag+"_portal")
    p.add_init_script(login.config)
    p.goto(j.origin+"/")
    portal("entry")
    for index, item in enumerate(ids, 1):
        b("Workspaces (S03)").click()
        card = t("workspace-card-" + item)
        expect(card).to_be_visible()
        expect(card).to_contain_text(f"work-journey-0{index}")
        card.get_by_role("button", name="Studio에서 열기").click()
        expect(t("studio-workspace-chip")).to_contain_text(item)
        mark("existing_open_" + str(index))
    mark("no_sim","모의" not in p.locator("header").first.inner_text())
    b("보안·감사 (S08)").click()
    b("승인 방식 다시 읽기").click()
    mark("mode",see("한 사람 승인 (다른 사람이 확인하지 않음)") and see("변경 번호"))
    b("Web Desktop").click()
    mark("topology",see("패브릭 및 토폴로지"))
    for k,v in [("online","ONLINE"),("heartbeat","마지막 하트비트:"),("certificate","인증서 만료 (KST):"),("one","기기 1대 중 1대 연결됨")]:
        mark(k,see(v,2500))
    card=p.locator('[data-testid^="node-card-"]').first
    for status in ("ACTIVE","ONLINE","DRAINING","UNKNOWN","OFFLINE","LOST"):
        mark("badge_"+status.lower(),card.get_by_text(status,exact=True).count()>0)
    mark("cert_date",bool(re.search(r"인증서 만료 \(KST\):\s*20[0-9]{2}",card.inner_text())))
    mark("cert_unexpired","만료됨" not in card.inner_text())
    mark("beat_value","미관측 (Heartbeat Absent)" not in card.inner_text())
    p.get_by_text("📑 클래식 포털 뷰로 전환",exact=True).first.click()
    mark("classic")
    def runs(rid):
        b("Runs 실행").click()
        t("run-select-btn-"+rid).first.click()
    for n,program in enumerate(PROGRAMS):
        k=["main","wait"][n]
        stage=k+"_edit"
        b("🚀 개발 Studio (통합)").click()
        if n and not b("워크스페이스 work-journey-01 선택").is_visible():
            t("studio-stepper-step-1").click()
            mark("reopen_step")
        b("워크스페이스 work-journey-01 선택").click()
        b("다음: 자원 배치 & 노드 검토 →").click()
        b("다음: 코드 편집 & 실행 설정 →").click()
        if n and b("scripts/main.py 빼기").is_visible():b("scripts/main.py 빼기").click()
        mark(k+"_empty",t("studio-remove-file").count()==0)
        t("studio-new-file-path").fill("scripts/"+k+".py")
        b("파일 만들기").click()
        p.locator("textarea").first.fill(program)
        if n:
            cb=t("studio-start-terminal")
            mark("terminal",cb.is_enabled())
            if cb.is_enabled():cb.check()
            else:p.locator("textarea").first.fill("import time\ntime.sleep(600)")
            limit=t("long-run-timeout-input")
            limit.fill(str(min(300,int(limit.get_attribute("max") or "300"))))
        obj=t("studio-run-objective-input")
        if not obj.input_value():obj.fill("터미널 확인" if n else "소유자 확인")
        mark(k+"_edited")
        mark(k+"_held",b("실행 준비 보류").is_visible())
        mark(k+"_unavailable",b("실행 준비 불가").is_visible())
        with p.expect_response(lambda r:r.url.endswith("/start/prepare")) as pr:
            b("⚡ 실행 준비 요청 (Create + Prepare)").click()
        data=pr.value.json()
        rid=extract_run_id(pr.value,data)
        aid=data["approval"]["approvalId"]
        b("작업 내용 확인 및 승인").wait_for()
        mark(k+"_no_start",not b("승인된 작업 시작 접수").is_visible())
        stage=k+"_request"
        b("작업 내용 확인 및 승인").click()
        if not see("남은 기다림:",3000):t("approval-item-"+aid).first.click()
        btn=t("single-approval-login")
        mark(k+"_waiting",btn.is_disabled() and see("남은 기다림:"))
        expect(btn).to_be_enabled(timeout=80000)
        capture()
        btn.click()
        p.locator("#password").wait_for()
        p.wait_for_timeout(1200)
        user=p.locator("#username")
        if user.is_visible() and user.is_editable():
            user.fill("ci."+ACTOR)
        p.locator("#password").fill(login.passwords[ACTOR])
        p.locator("#kc-login").click()
        p.locator("#otp").wait_for()
        import hmac
        while int(time.time()//30)==login.ticks[ACTOR] or time.time()%30>25:
            p.wait_for_timeout(500)
        tick=login.ticks[ACTOR]=int(time.time()//30)
        mac=hmac.digest(login.seeds[ACTOR],tick.to_bytes(8,"big"),"sha1")
        pos=mac[-1]&15
        number=f"{(int.from_bytes(mac[pos:pos+4],'big')&0x7fffffff)%1000000:06d}"
        p.locator("#otp").fill(number)
        p.locator("#kc-login").click()
        t("approval-confirm-approve").wait_for()
        mark(k+"_confirmed_login")
        mark(k+"_review",see("마지막 확인: 이 내용을 승인할까요?") and see("실행 번호") and see(rid))
        b("이 내용을 승인합니다").click()
        mark(k+"_approved",see("승인했습니다") and see("아직 실행되지 않았습니다."))
        p.get_by_text("포털로 돌아가 로그인하기",exact=True).click()
        stage=k+"_portal"
        portal(k)
        stage=k+"_runs"
        runs(rid)
        stage=k+"_studio"
        b("Developer Studio에서 열기").click()
        with p.expect_response(lambda r:r.url.endswith("/runs/"+rid+"/start") and r.request.method=="GET") as refreshed:
            b("승인 상태 다시 확인").click()
        workload=refreshed.value.json()["workload"]
        mark(k+"_workspace_match",workload.get("workspaceId")==j.workspace_id)
        mark(k+"_terminal_requested",bool(workload.get("terminal")))
        mark(k+"_chip",t("studio-workspace-chip").is_visible())
        with p.expect_response(lambda r:r.url.endswith("/start/enqueue")) as accepted:
            b("승인된 작업 시작 접수").click()
        mark(k+"_accepted",accepted.value.status==202)
        stage=k+"_running"
        mark(k+"_started")
        if not n:
            for _ in range(30):
                b("상태 새로고침").click()
                if see("SUCCEEDED",1400):break
            mark("success",see("SUCCEEDED"))
            mark("verified",see("산출물 검증 완료"))
            stage="artifacts"
            runs(rid)
            p.get_by_text("3. 산출물 (Artifacts)",exact=True).click()
            mark("artifact",see("3. 산출물 (Artifacts)") and see("outputs/result.txt"))
            with p.expect_download() as dl:b("📥 다운로드").click()
            mark("download",dl.value.path().read_bytes()==b"OK")
            b("불변 증거 열람").click()
            mark("evidence",see("evd_") and see("출력 무결성 검증 통과 (PASS)"))
            stage="center"
            b("승인 센터").click()
            t("approval-item-"+aid).first.click()
            mark("same",see("요청한 사람과 결정한 사람이 같습니다."))
            p.wait_for_timeout(1000)
            capture()
        else:
            box=t("web-terminal-container")
            try:expect(box).to_contain_text("Type a name",timeout=45000)
            except AssertionError:mark("prompt",False)
            else:mark("prompt")
            mark("terminal_shown",box.is_visible())
            if d["terminal"] and d["prompt"]:
                field=t("terminal-command-input")
                field.fill("Sample")
                field.press("Enter")
                expect(box).to_contain_text("Received: Sample",timeout=20000)
                mark("echo")
            runs(rid)
            b("Run 취소 (S04)").click()
            b("즉시 취소 실행").click()
            mark("cancel",see("CANCELLED"))
            mark("stop",see("정지 확인됨",40000))
    capture()
    mark("warning",see("로그인이 1분 안에 끝납니다.",270000))
    mark("expired",see("인증 세션이 만료되었습니다. 다시 로그인하세요.",80000))
    portal("final")
    b("로그아웃").click()
    confirm=p.locator("#kc-logout")
    confirm.or_(b("조직 계정으로 로그인")).first.wait_for()
    mark("kc_logout_confirm",confirm.is_visible())
    if confirm.is_visible():confirm.click()
    b("조직 계정으로 로그인").wait_for()
    p.go_back()
    p.wait_for_timeout(1500)
    mark("logout",not b("Runs 실행").is_visible() and not b("로그아웃").is_visible())
    p.close()

PROGRAMS=['from pathlib import Path\nPath("outputs").mkdir(exist_ok=True)\nPath("outputs/result.txt").write_text("OK")\nprint("OK")\n', 'import time\nprint("Type a name", flush=True)\nname = input()\nprint("Received:", name, flush=True)\ntime.sleep(600)\n']
