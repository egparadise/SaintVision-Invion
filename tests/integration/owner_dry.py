"""Disposable guide walk. No acceptance records or artifacts."""
import os, json, traceback, time, re
from pathlib import Path
from card25_real_login import RealLogin, KEPT
from approval_login_trial import invoke, checks as d
from single_operator_db import enable_single
from test_next_core_resume_journey import official_journey, extract_run_id, pytestmark
from playwright.sync_api import expect

ACTOR="requester"
REALM="saintvision"
def mark(key,value=True):
    d[key]=bool(value)
    (Path(os.environ["RUNNER_TEMP"])/"guide.json").write_text(json.dumps(d))

class Login(RealLogin):
    def enroll(self,browser):
        super().enroll(browser)
        mark("enrolled")
        private=self.folder/"private-state"
        private.mkdir(mode=0o700)
        os.environ.update(REALM=REALM,ORIGIN=self.origin,OWNER_ID=self.subject(ACTOR),PRIVATE=str(private),
            IDP_ID=self._command("docker","inspect","--format","{{.Id}}","sv-idp").decode().strip(),
            REALM_ID=json.loads(self._kc("get","realms/"+REALM,"--fields","id"))["id"],IMPACT_ACCEPTED="yes")
        for step in ("inspect","open","assign","close","flow","password","otp","client","enable"):
            invoke(step)
            mark("installed_"+step)

def test_owner(monkeypatch,tmp_path):
    mark("start")
    try:
        with official_journey(monkeypatch,tmp_path,eval_stub=False,login=Login) as j:
            mark("setup")
            with j._orig_psycopg_connect(j.owner_dsn) as c:
                subject,person=c.execute("""SELECT o.subject_id,o.person_id FROM inv.operator_grants o
                    JOIN inv.business_subjects b USING(tenant_id,subject_id) WHERE b.user_id=%s AND b.tenant_id=%s""",
                    (j.user_ids[ACTOR],j.tenant_id)).fetchone()
                scope=c.execute("SELECT can_request,can_approve FROM inv.project_grants WHERE tenant_id=%s AND project_id=%s AND subject_id=%s",(j.tenant_id,j.project_id,subject)).fetchone()
                mark("creator_both",scope==(True,True))
                assert d["creator_both"]
                mark("audit",c.execute("""SELECT count(*) FROM public.audit_events WHERE tenant_id=%s AND action='project.created'
                    AND detail->>'projectId'=%s AND detail->>'singleOperatorApprovalGranted'='true'""",(j.tenant_id,j.project_id)).fetchone()[0]==1)
            mark("single")
            try:walk(j)
            except Exception as trouble:
                for frame in traceback.extract_tb(trouble.__traceback__):
                    if frame.filename.endswith("owner_dry.py"):mark("walk_"+str(frame.lineno),False)
                for sign in ("timeout","response body","closed","selector","strict mode","javascript","certificate","protocol error","target page","waiting for","locator","not found","expect","visible","disabled","intercept"):
                    if sign in str(trouble).lower():mark("saw_"+sign.replace(" ","_"))
                raise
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

def walk(j):
    login=j.idp
    p=j.browser.new_page(viewport={"width":1520,"height":980},accept_downloads=True)
    p.set_default_timeout(14000)
    t=p.get_by_test_id
    def b(label):return p.get_by_role("button",name=label).first
    def see(txt,ms=7000):
        try:expect(p.locator("body")).to_contain_text(txt,timeout=ms)
        except AssertionError:return False
        return True
    def response(r):
        if "/v1/" in r.url and r.status>=400:
            try:code=r.json()["code"]
            except Exception:code=""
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
    def security():
        b("보안·감사 (S08)").click()
        b("승인 요청·결정").click()
        t("containment-single-mode").wait_for()
    variant=os.environ["VARIANT"]
    if variant=="recent":
        for n,program in enumerate(PROGRAMS[:1]):
            k=["main","wait"][n]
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
            b("작업 내용 확인 및 승인").click()
            if not see("남은 기다림:",3000):t("approval-item-"+aid).first.click()
            btn=t("single-approval-login")
            mark(k+"_waiting",btn.is_disabled() and see("남은 기다림:"))
            expect(btn).to_be_enabled(timeout=80000)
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
            portal(k)
        assert d["main_approved"]
    security()
    t("containment-operation").select_option(label="비상 정지")
    t("containment-reason").select_option(label="점검")
    def state(label):
        with j._orig_psycopg_connect(j.owner_dsn) as c:
            c.execute("SELECT set_config('inv.tenant_id',%s,true)",(str(j.tenant_id),))
            gate=c.execute("SELECT kill_switch FROM inv.tenant_controls WHERE tenant_id=%s",(j.tenant_id,)).fetchone()[0]
            mark(label+"_blocked_db",gate)
            mark(label+"_no_work",not c.execute("SELECT 1 FROM inv.runs WHERE tenant_id=%s AND state NOT IN ('succeeded','failed','cancelled')",(j.tenant_id,)).fetchone())
            mark(label+"_no_pending",not c.execute("SELECT 1 FROM inv.approval_requests WHERE tenant_id=%s AND status='pending' UNION ALL SELECT 1 FROM inv.containment_approvals WHERE tenant_id=%s AND status='pending'",(j.tenant_id,j.tenant_id)).fetchone())
            return c.execute("SELECT count(*) FROM inv.containment_requests WHERE tenant_id=%s AND operation='kill'",(j.tenant_id,)).fetchone()[0]
    initial=state("before")
    def press(label,btn):
        with p.expect_response(lambda r:r.url.endswith("/decision") and r.request.method=="POST") as captured:
            btn.click()
        res=captured.value
        body=res.request.post_data_json
        mark(label+"_route",bool(re.search(r"/v1/operations/containment-approvals/[0-9a-f-]+/decision$",res.url)))
        mark(label+"_fields",set(body)=={"decision","contentDigest"} and body["decision"]=="protective" and bool(body["contentDigest"]))
        mark(label+"_key",bool(res.request.header_value("idempotency-key")))
        mark(label+"_refused",res.status==422 and res.json().get("code")=="VAL-0003" and res.json().get("detail")=="Idempotency-Key required")
        mark(label+"_ok",res.status==200)
        return res
    def confirm_once(action):
        ident=t("containment-approval-id").inner_text()
        with j._orig_psycopg_connect(j.owner_dsn) as c:
            c.execute("SELECT set_config('inv.tenant_id',%s,true)",(str(j.tenant_id),))
            row=c.execute("""SELECT count(*) FROM inv.containment_approvals a
                JOIN inv.single_requests s ON s.tenant_id=a.tenant_id AND s.ref=a.approval_id::text AND s.kind='containment'
                JOIN inv.single_decisions d ON d.tenant_id=s.tenant_id AND d.request_id=s.request_id
                JOIN inv.containment_requests r ON r.tenant_id=a.tenant_id AND r.request_id=a.consumed_request_id
                WHERE a.tenant_id=%s AND a.approval_id=%s AND a.status='consumed' AND r.operation=%s AND r.response IS NOT NULL""",
                (j.tenant_id,ident,action)).fetchone()
            mark(action+"_once",row==(1,))
            assert d[action+"_once"]
            if action in ("drain","quarantine"):
                status=c.execute("SELECT status FROM inv.nodes WHERE tenant_id=%s AND node_id=%s",(j.tenant_id,j.node_id)).fetchone()[0]
                mark(action+"_db",status=={"drain":"draining","quarantine":"quarantined"}[action])
                assert d[action+"_db"]
    def lose_next(suffix):
        # The native browser still sends the unchanged request. Discard just one completed reply.
        p.evaluate("""suffix => {
          const original = window.fetch;
          window.fetch = async (...args) => {
            const url = new URL(args[0].url || args[0], location.href);
            if (url.pathname.endsWith(suffix) && args[1]?.method === 'POST') {
              window.fetch = original;
              const reply = await original(...args);
              await reply.arrayBuffer();
              window.lastDroppedStatus = reply.status;
              throw new TypeError('Test lost reply');
            }
            return original(...args);
          };
        }""",suffix)
    if variant=="node":
        for op,label in (("drain","비우기 적용됨"),("quarantine","격리됨")):
            t("containment-operation").select_option(op)
            t("containment-node").select_option(j.node_id)
            if op=="quarantine":
                t("quarantine-interval").select_option("stop-not-confirmed")
            if op=="drain":
                # Lose the first decision response and stop just the first application request in transit.
                p.evaluate("""() => {
                  const send=window.fetch;
                  let interrupted=false;
                  window.fetch=async (...args) => {
                    if (!interrupted && String(args[0]).endsWith('/drain') && args[1]?.method==='POST') {
                      interrupted=true;
                      window.drainInterrupted=true;
                      throw new TypeError('Test interrupted before send');
                    }
                    return send(...args);
                  };
                }""")
                lose_next("/decision")
                t("containment-propose").click()
                t("containment-stop-failed").wait_for()
                mark("real_decision",p.evaluate("window.lastDroppedStatus===200"))
                mark("automatic_after_decision_loss",p.evaluate("window.drainInterrupted===true"))
                mark("explained",bool(t("containment-stop-failed-reason").inner_text().removeprefix("이유:").strip()))
                mark("uncertain",t("containment-stop-failed").get_attribute("data-uncertain")=="true")
                retry=t("containment-stop-retry")
                mark("retry_offered",retry.is_enabled() and retry.is_visible())
                retry.click()
            else:
                press(op,t("containment-propose"))
            expect(t("containment-status")).to_contain_text(label,timeout=20000)
            mark(op+"_display")
            confirm_once(op)
        assert all(d[key] for key in ("real_decision","automatic_after_decision_loss","explained","uncertain","retry_offered","quarantine_ok"))
        p.close()
        return
    if variant=="failure":
        def advance(route):
            if route.request.method!="POST":
                route.continue_()
                return
            with j._orig_psycopg_connect(j.owner_dsn) as c:
                c.execute("SELECT set_config('inv.tenant_id',%s,true)",(str(j.tenant_id),))
                assert c.execute("UPDATE inv.tenant_controls SET version=version+1 WHERE tenant_id=%s",(j.tenant_id,)).rowcount==1
            route.continue_()
        guard="**/operations/kill-switch"
        p.route(guard,advance)
        with p.expect_response(lambda r:r.url.endswith("/kill-switch") and r.request.method=="POST") as reply:
            b("비상 정지 바로 적용").click()
        p.unroute(guard,advance)
        title=t("containment-stop-failed-title")
        expect(title).to_have_text("차단되지 않았습니다")
        mark("changed_version",d.get("http_409_graph_0003"))
        mark("rejection_clear","차단됨" not in t("containment-status").inner_text() and bool(t("containment-stop-failed-reason").inner_text().removeprefix("이유:").strip()))
        assert initial==state("denied") and not d["denied_blocked_db"]
        retry=t("containment-stop-retry")
        expect(retry).to_have_text("다시 시도")
        lose_next("/kill-switch")
        retry.click()
        expect(t("containment-stop-failed")).to_have_attribute("data-uncertain","true")
        mark("unknown",title.inner_text() in ("차단됐는지 확인하지 못했습니다","이번 요청이 적용됐는지 확인하지 못했습니다"))
        mark("applied_then_lost",p.evaluate("window.lastDroppedStatus===202"))
        assert state("lost")==initial+1 and d["lost_blocked_db"]
        retry.click()
        expect(t("containment-status")).to_contain_text("차단됨",timeout=15000)
        assert state("replayed")==initial+1 and d["replayed_blocked_db"]
        confirm_once("kill")
        # An uncertain second stop resolved by the five-second poll must not swallow a later, new stop.
        lose_next("/kill-switch")
        with p.expect_response(lambda r:r.url.endswith("/containment-approvals") and r.request.method=="POST") as requested:
            t("containment-propose").click()
        old=requested.value.json()["approvalId"]
        expect(t("containment-stop-failed")).to_have_attribute("data-uncertain","true")
        assert p.evaluate("window.lastDroppedStatus===202")
        expect(t("containment-status")).to_contain_text("차단됨",timeout=17000)
        expect(t("containment-stop-retry")).to_have_count(0)
        mark("poll_confirmed",state("polled")==initial+2)
        with p.expect_response(lambda r:r.url.endswith("/containment-approvals") and r.request.method=="POST") as fresh:
            t("containment-propose").click()
        new=fresh.value.json()["approvalId"]
        expect(t("containment-approval-id")).to_have_text(new)
        expect(t("containment-status")).to_contain_text("차단됨",timeout=15000)
        mark("fresh_after_poll",new!=old and state("fresh")==initial+3)
        assert d["poll_confirmed"] and d["fresh_after_poll"]
        t("containment-operation").select_option("clear")
        t("containment-propose").click()
        t("single-approval-login").wait_for()
        aid=t("containment-approval-id").inner_text()
        with p.expect_response(lambda r:r.url.endswith("/"+aid+"/decision")) as decision:
            t("containment-single-reject").click()
        mark("rejected",decision.value.status==200 and bool(decision.value.request.header_value("idempotency-key")))
        expect(t("containment-status")).to_contain_text("거절됨")
        with j._orig_psycopg_connect(j.owner_dsn) as c:
            c.execute("SELECT set_config('inv.tenant_id',%s,true)",(str(j.tenant_id),))
            mark("rejected_db",c.execute("SELECT status FROM inv.containment_approvals WHERE tenant_id=%s AND approval_id=%s",(j.tenant_id,aid)).fetchone()==("rejected",))
        state("after_reject")
        assert all(d[x] for x in ("changed_version","rejection_clear","applied_then_lost","unknown","rejected","rejected_db","after_reject_blocked_db"))
        p.close()
        return
    res=press("first",b("비상 정지 바로 적용"))
    if res.status==422:
        err=t("containment-error")
        err.wait_for()
        mark("error_text",bool(err.inner_text()))
        mark("reason_shown","Idempotency-Key" in err.inner_text())
        mark("code_shown","VAL-0003" in err.inner_text())
        retry=t("containment-apply-now")
        mark("retry_offered",retry.is_visible() and retry.is_enabled())
        mark("no_kill",initial==state("after"))
        press("retry",retry)
        mark("still_no_kill",initial==state("retried"))
        raise AssertionError("protective refusal")
    expect(t("containment-status")).to_contain_text("차단됨",timeout=20000)
    mark("blocked",d["first_ok"] and d["first_key"] and d["first_fields"] and d["first_route"])
    assert d["blocked"] and state("applied")==initial+1 and d["applied_blocked_db"]
    confirm_once("kill")
    if variant=="recent":
        p.close()
        return
    t("containment-operation").select_option(label="비상 정지 해제")
    b("비상 정지 해제 승인 요청").click()
    t("single-approval-login").wait_for()
    aid=t("containment-approval-id").inner_text()
    mark("waiting",t("single-approval-login").is_disabled())
    start=time.monotonic()
    p.wait_for_timeout(605000)
    mark("ten_minutes",time.monotonic()-start>=600)
    mark("expired",see("인증 세션이 만료되었습니다. 다시 로그인하세요."))
    portal("second")
    security()
    t("containment-open-"+aid).click()
    expect(t("single-approval-login")).to_be_enabled(timeout=15000)
    t("single-approval-login").click()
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
    b("이 내용을 승인합니다").click()
    mark("approved",see("승인했습니다"))
    p.get_by_text("포털로 돌아가 로그인하기",exact=True).click()
    portal("third")
    security()
    p.wait_for_timeout(2500)
    mark("auto_selected",b("승인된 비상 정지 해제 실행").is_visible())
    if not d["auto_selected"] and t("containment-open-"+aid).is_visible():t("containment-open-"+aid).click()
    expect(t("containment-approval-id")).to_have_text(aid)
    b("승인된 비상 정지 해제 실행").click()
    expect(t("containment-status")).to_contain_text("적용됨",timeout=20000)
    mark("applied")
    confirm_once("clear")
    state("released")
    assert not d["released_blocked_db"]
    mark("within_limit",time.monotonic()-start<1200)
    b("재배포 전 긴 작업 상태 조회").click()
    t("long-run-gate-active").wait_for()
    mark("long_status",see("실행 중인 긴 작업:"))
    p.close()
    assert all(d[x] for x in ("waiting","ten_minutes","expired","approved","applied","within_limit","long_status"))

PROGRAMS=['from pathlib import Path\nPath("outputs").mkdir(exist_ok=True)\nPath("outputs/result.txt").write_text("OK")\nprint("OK")\n', 'import time\nprint("Type a name", flush=True)\nname = input()\nprint("Received:", name, flush=True)\ntime.sleep(600)\n']
