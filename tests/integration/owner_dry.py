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
            walk(j)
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
        assert d["first_refused"] and d["retry_refused"] and not d["retried_blocked_db"] and d["still_no_kill"]
        p.close()
        return
    mark("blocked",see("차단됨",20000))
    assert d["blocked"] and state("applied")==initial+1 and d["applied_blocked_db"]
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
    mark("applied",see("적용됨",20000))
    mark("within_limit",time.monotonic()-start<1200)
    b("재배포 전 긴 작업 상태 조회").click()
    t("long-run-gate-active").wait_for()
    mark("long_status",see("실행 중인 긴 작업:"))
    p.close()
    assert all(d[x] for x in ("waiting","ten_minutes","expired","approved","applied","within_limit","long_status"))
