"""Emergency control with the production browser, real Keycloak and a disposable PostgreSQL.

The mode and the node are fixtures. No token, decision or HTTP response is substituted.
"""
import hmac
import json
import os
import subprocess
import time
import traceback
from pathlib import Path
from contextlib import contextmanager

import pytest
from playwright.sync_api import expect

from card25_real_login import KEPT, RealLogin
from official_install import extract_run_id
from test_next_core_resume_journey import official_journey, pytestmark as journey_marks

pytestmark = [*journey_marks]
ACTOR = "requester"


def record(label, value):
    print("SECOND", label, str(bool(value)).lower(), flush=True)


def observe(monkeypatch):
    from inv import single_approval as sa
    original = sa.bind_reader
    def observed(conn, identity, kind, ref):
        if not sa.dedicated(identity):
            return original(conn, identity, kind, ref)
        matched = conn.execute("""
            SELECT date_trunc('second', c.issued_at)=to_timestamp(%s) AS simultaneous, c.issued_at<to_timestamp(%s) AS later,
                   c.state='open' AND c.approval_mode_version=t.approval_mode_version AND c.digest=r.digest
                   AND c.expires_at>clock_timestamp() AND r.expires_at>clock_timestamp()
                   AND to_timestamp(%s) BETWEEN clock_timestamp()-interval '300 seconds' AND clock_timestamp() AS valid
            FROM inv.single_challenges c JOIN inv.single_requests r USING(tenant_id,request_id)
              JOIN inv.tenant_controls t USING(tenant_id)
            WHERE r.tenant_id=%s AND r.kind=%s AND r.ref=%s AND c.operator_subject=%s
              AND c.operator_client_id=%s AND c.nonce_hash=%s
        """, (identity.auth_time, identity.auth_time, identity.auth_time,identity.principal.tenant_id, kind,
              str(ref), identity.principal.subject_id,sa.CLIENT,sa.hash_nonce(identity.approval_nonce))).fetchone()
        if matched:
            same,later,current = list(matched.values()) if hasattr(matched,"values") else matched
            record("same_second",same)
            record("strictly_later",later)
            record("other_checks",current and set(identity.amr)=={"pwd","otp"})
        try:
            return original(conn,identity,kind,ref)
        except Exception as e:
            record("refused_0082",getattr(e,"code",None)=="AUTH-0082")
            raise
    monkeypatch.setattr(sa,"bind_reader",observed)


class OperatorLogin(RealLogin):
    def enroll(self, browser):
        super().enroll(browser)
        private = self.folder / "private-state"
        private.mkdir(mode=0o700)
        realm = "saintvision"
        env = dict(
            os.environ, REALM=realm, ORIGIN=self.origin, OWNER_ID=self.subject(ACTOR),
            PRIVATE=str(private), IMPACT_ACCEPTED="yes",
            IDP_ID=self._command("docker", "inspect", "--format", "{{.Id}}", "sv-idp").decode().strip(),
            REALM_ID=json.loads(self._kc("get", "realms/" + realm, "--fields", "id"))["id"],
        )
        for step in ("inspect", "open", "assign", "close", "flow", "password", "otp", "client", "enable"):
            subprocess.run(["bash", "deploy/intranet/idp-approval-client.sh", step],
                           env=env, capture_output=True, timeout=240, check=True)

    def approve(self, page, run=None, *, j, aid, fast=True):
        button = page.get_by_test_id("single-approval-login")
        expect(button).to_be_enabled(timeout=80000)
        if fast:
            while int(time.time() // 30) == self.ticks[ACTOR] or time.time() % 30 > 22:
                page.wait_for_timeout(200)
            page.wait_for_timeout(int((1-time.time()%1)*1000)+5)
        button.click()
        # This flow can preselect the user from the existing portal session.
        try:
            page.locator("#password").wait_for()
            # Keycloak reports whole seconds. A new auth_time must be strictly after the challenge.
            if not fast:page.wait_for_timeout(1200)
            user = page.locator("#username")
            if user.is_visible() and user.is_editable():
                user.fill("ci." + ACTOR)
            page.locator("#password").fill(self.passwords[ACTOR])
            page.locator("#kc-login").click()
            page.locator("#otp").wait_for()
            while int(time.time() // 30) == self.ticks[ACTOR] or time.time() % 30 > 25:
                page.wait_for_timeout(500)
            tick = self.ticks[ACTOR] = int(time.time() // 30)
            digest = hmac.digest(self.seeds[ACTOR], tick.to_bytes(8, "big"), "sha1")
            at = digest[-1] & 15
            code = (int.from_bytes(digest[at:at + 4], "big") & 0x7FFFFFFF) % 1000000
            page.locator("#otp").fill(f"{code:06d}")
            page.locator("#kc-login").click()
        except Exception:
            raise AssertionError("Approval login did not complete") from None
        stopped = page.get_by_test_id("approval-confirm-stopped")
        confirm = page.get_by_test_id("approval-confirm-approve")
        confirm.or_(stopped).first.wait_for()
        if stopped.is_visible():
            record("reason", "이 요청에 맞지 않거나 확인 시간이 지났습니다" in stopped.inner_text())
            record("next_step", "승인 로그인을 다시 하세요" in stopped.inner_text())
            back = page.get_by_text("포털로 돌아가 로그인하기",exact=True)
            record("return_link", back.is_visible())
            record("no_confirm", not confirm.is_visible())
            assert fast
            back.click()
            portal(j,page)
            if run:
                button_named(page,"승인 센터").click()
                page.get_by_test_id("approval-item-"+aid).first.click()
            else:
                security(page)
                page.get_by_test_id("containment-open-"+aid).click()
            self.approve(page,run,j=j,aid=aid,fast=False)
            record("retry_approved",True)
            return
        record("confirm_shown",True)
        if run is not None:
            expect(page.locator("body")).to_contain_text(run)
        button_named(page, "이 내용을 승인합니다").click()
        expect(page.locator("body")).to_contain_text("승인했습니다")
        page.get_by_text("포털로 돌아가 로그인하기", exact=True).click()


def button_named(page, label):
    return page.get_by_role("button", name=label).first


def portal(j, page):
    button_named(page, "조직 계정으로 로그인").click()
    page.locator("#password").or_(button_named(page, "로그아웃")).first.wait_for()
    if page.locator("#password").is_visible():
        j.idp.sign_in(page, ACTOR)
    button_named(page, "로그아웃").wait_for()
    projects = page.get_by_test_id("project-selector")
    if projects.input_value() != j.project_id:
        projects.select_option(j.project_id)


def security(page):
    button_named(page, "보안·감사 (S08)").click()
    button_named(page, "승인 요청·결정").click()
    page.get_by_test_id("containment-single-mode").wait_for()


@contextmanager
def site(monkeypatch, tmp_path):
    observe(monkeypatch)
    try:
        with official_journey(monkeypatch, tmp_path, eval_stub=False, login=OperatorLogin,
                              single_operator=True) as j:
            page = j.browser.new_page(viewport={"width": 1520, "height": 980})
            page.set_default_timeout(15000)
            def read_status(r):
                if "/v1/" in r.url and r.request.method=="GET" and ("/containment-approvals/" in r.url or r.url.endswith("/review")) and r.status==403:
                    record("http_403",True)
                    record("http_0082",r.json().get("code")=="AUTH-0082")
            page.on("response",read_status)
            page.add_init_script(j.idp.config)
            page.goto(j.origin + "/")
            portal(j, page)
            yield j, page
            page.close()
            assert len(j.idp.secrets) > 20
    except Exception as exc:
        # A Playwright error can contain form values. Only report fixed test locations.
        frames = [f"{Path(frame.filename).name}:{frame.lineno}" for frame in traceback.extract_tb(exc.__traceback__)
                  if "/tests/" in frame.filename.replace("\\", "/")]
        pytest.fail(f"{type(exc).__name__} at {frames}", pytrace=False)
    finally:
        KEPT.close()


def gate(j, active, action=None, approval=None):
    with j._orig_psycopg_connect(j.owner_dsn) as conn:
        conn.execute("SELECT set_config('inv.tenant_id',%s,true)", (str(j.tenant_id),))
        assert conn.execute("SELECT kill_switch FROM inv.tenant_controls WHERE tenant_id=%s",
                            (j.tenant_id,)).fetchone() == (active,)
        if action:
            assert conn.execute("""
                SELECT count(*) FROM inv.containment_approvals a
                JOIN inv.single_requests s ON s.tenant_id=a.tenant_id AND s.ref=a.approval_id::text
                    AND s.kind='containment'
                JOIN inv.single_decisions d ON d.tenant_id=s.tenant_id AND d.request_id=s.request_id
                JOIN inv.containment_requests r ON r.tenant_id=a.tenant_id AND r.request_id=a.consumed_request_id
                WHERE a.tenant_id=%s AND a.approval_id=%s AND a.status='consumed'
                    AND r.operation=%s AND r.response IS NOT NULL
            """, (j.tenant_id, approval, action)).fetchone() == (1,)
        return conn.execute("SELECT count(*) FROM inv.containment_requests WHERE tenant_id=%s AND operation='kill'",
                            (j.tenant_id,)).fetchone()[0]


def stop(j, page):
    security(page)
    before = gate(j, False)
    page.get_by_test_id("containment-operation").select_option(label="비상 정지")
    page.get_by_test_id("containment-reason").select_option(label="점검")
    with page.expect_response(lambda r: r.url.endswith("/decision") and r.request.method == "POST") as decision:
        button_named(page, "비상 정지 바로 적용").click()
    assert decision.value.status == 200
    assert decision.value.request.header_value("idempotency-key")
    assert decision.value.request.post_data_json["decision"] == "protective"
    expect(page.get_by_test_id("containment-status")).to_contain_text("차단됨", timeout=20000)
    approval = page.get_by_test_id("containment-approval-id").inner_text()
    assert decision.value.url.endswith(f"/containment-approvals/{approval}/decision")
    assert gate(j, True, "kill", approval) == before + 1


def test_emergency_release(monkeypatch, tmp_path):
    with site(monkeypatch, tmp_path) as (j, page):
        stop(j, page)
        page.get_by_test_id("containment-operation").select_option(label="비상 정지 해제")
        requested = time.monotonic()
        button_named(page, "비상 정지 해제 승인 요청").click()
        login = page.get_by_test_id("single-approval-login")
        expect(login).to_be_visible()
        expect(login).to_be_disabled()
        approval = page.get_by_test_id("containment-approval-id").inner_text()
        wait = time.monotonic()
        page.wait_for_timeout(605000)
        assert time.monotonic() - wait >= 600
        expect(page.locator("body")).to_contain_text("인증 세션이 만료되었습니다. 다시 로그인하세요.")
        portal(j, page)
        security(page)
        page.get_by_test_id("containment-open-" + approval).click()
        expect(page.get_by_test_id("containment-approval-id")).to_have_text(approval)
        j.idp.approve(page,j=j,aid=approval)
        portal(j, page)
        security(page)
        expect(page.get_by_test_id("containment-approval-id")).to_have_text(approval)
        button_named(page, "승인된 비상 정지 해제 실행").click()
        expect(page.get_by_test_id("containment-status")).to_contain_text("적용됨", timeout=20000)
        assert time.monotonic() - requested < 1200
        gate(j, False, "clear", approval)
        button_named(page, "재배포 전 긴 작업 상태 조회").click()
        expect(page.get_by_test_id("long-run-gate-active")).to_contain_text("실행 중인 긴 작업:")


def test_stop_after_approval(monkeypatch, tmp_path):
    with site(monkeypatch, tmp_path) as (j, page):
        button_named(page, "🚀 개발 Studio (통합)").click()
        button_named(page, "워크스페이스 work-journey-01 선택").click()
        button_named(page, "다음: 자원 배치 & 노드 검토 →").click()
        button_named(page, "다음: 코드 편집 & 실행 설정 →").click()
        page.get_by_test_id("studio-new-file-path").fill("scripts/main.py")
        button_named(page, "파일 만들기").click()
        page.locator("textarea").first.fill("print('OK')\n")
        objective = page.get_by_test_id("studio-run-objective-input")
        if not objective.input_value():
            objective.fill("소유자 확인")
        with page.expect_response(lambda r: r.url.endswith("/start/prepare")) as prepared:
            button_named(page, "⚡ 실행 준비 요청 (Create + Prepare)").click()
        data = prepared.value.json()
        run = extract_run_id(prepared.value, data)
        button_named(page, "작업 내용 확인 및 승인").click()
        expect(page.get_by_test_id("single-approval-login")).to_be_disabled()
        j.idp.approve(page,run,j=j,aid=data["approval"]["approvalId"])
        portal(j, page)
        with j._orig_psycopg_connect(j.owner_dsn) as conn:
            conn.execute("SELECT set_config('inv.tenant_id',%s,true)", (str(j.tenant_id),))
            assert conn.execute("SELECT status FROM inv.approval_requests WHERE tenant_id=%s AND run_id=%s AND approval_id=%s",
                                (j.tenant_id, run, data["approval"]["approvalId"])).fetchone() == ("approved",)
        stop(j, page)
