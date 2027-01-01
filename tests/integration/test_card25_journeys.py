"""Card 25 cases that start where the release journey starts: a new official installation with a ready Workspace.

official_journey() makes the installation, signs three people in and ends the initial stop with two approvals.
Only the login server is synthetic, and in the evaluation case the evaluation adapter. compare() also shows
that the same comparison rejects a wrong value.
"""
from datetime import datetime, timezone
from operator import attrgetter
from pathlib import Path
import time
from uuid import uuid4

import httpx
import psycopg
import pytest

from card25_approval_clock import WARNING, WATCH, problems, seconds
from test_next_core_resume_journey import (
    CHECKPOINT_PROGRAM,
    DEMO_PROGRAM,
    DISCONNECT_PROGRAM,
    official_journey,
    pytestmark as journey_marks,
)
from test_supplement_screen import ask, vote

pytestmark = [*journey_marks]  # the same runner, tools and services as the release journey


def compare(actual, expected, wrong):
    def match(value):
        assert actual == value
    match(expected)
    with pytest.raises(AssertionError):
        match(wrong)


@pytest.mark.parametrize("mode", ["short", "expired", "no-checkpoint"])
def test_node_cut_during_long_run(mode, monkeypatch, tmp_path):
    """The real Node is killed while a renewable run is on. The screens, the API and the container agree."""
    from card25_live import observe  # needs Playwright

    with official_journey(monkeypatch, tmp_path, required={"renewal"}) as j:
        (
            approve_two_people_strict, daemon_holder, node_down, node_id, owner_dsn, record_check, req_page,
            restart_node, studio_prepare_run, workspace_id
        ) = attrgetter(*"""
            approve_two_people_strict daemon_holder node_down node_id owner_dsn record_check req_page
            restart_node studio_prepare_run workspace_id
        """.split())(j)
        expect = j.expect
        plain = mode == "no-checkpoint"
        ckpt_code = DISCONNECT_PROGRAM if plain else CHECKPOINT_PROGRAM.replace("여기에-작업공간-번호", workspace_id)
        disc_run_id, disc_appr_id, _, _ = studio_prepare_run(
            "main.py",
            ckpt_code,
            "저장점 참여 실행 끊김 및 재개 검증",
            extra_files=[] if plain else [("inv-checkpoint-v1.enabled", "1")],
            enable_terminal=False,
        )
        approve_two_people_strict(disc_appr_id, "09_disc")
        req_page.get_by_role("button", name="승인 상태 다시 확인", exact=True).click()
        expect(req_page.get_by_test_id("studio-start-approval-status")).to_contain_text("approved", timeout=15_000)
        with req_page.expect_response(lambda r: r.url.endswith("/start/enqueue")) as enq_d:
            req_page.get_by_role("button", name="승인된 작업 시작 접수", exact=True).click()
        assert enq_d.value.status == 202, enq_d.value.text()

        # Wait until real Go inv-node is running AND DeliveryWorker has pinned 2 live checkpoints!
        ckpt_deadline = time.monotonic() + 45.0
        disc_container_id = None
        while time.monotonic() < ckpt_deadline:
            with psycopg.connect(owner_dsn) as conn:
                row = conn.execute(
                    "SELECT r.state, COALESCE(s.acked_sequence, 0), "
                    "(SELECT count(*) FROM inv.checkpoints c WHERE c.run_id=r.run_id AND c.attempt=1), "
                    "s.container_id "
                    "FROM inv.runs r LEFT JOIN inv.execution_sessions s ON s.run_id=r.run_id "
                    "WHERE r.run_id=%s",
                    (disc_run_id,),
                ).fetchone()
            if row and row[0] == "running" and row[1] >= 1 and (row[2] == 0 if plain else row[2] >= 2) and row[3]:
                disc_container_id = row[3]
                break
            time.sleep(0.5)
        assert disc_container_id
        observe(mode, req_page, disc_run_id, node_id, owner_dsn, disc_container_id, node_down, daemon_holder, restart_node)
        record_check("renewal", "PASS", {"mode": mode, "runId": disc_run_id})


def test_model_conditions_are_missing(monkeypatch, tmp_path):
    """No evaluation adapter, no configured model folder and a person who may only look: each is said on the screen."""
    with official_journey(monkeypatch, tmp_path, eval_stub=False, viewer=True, required={"missing"}) as j:
        (
            app1_page, browser, contexts, login_actor, project_id, record_check, report, req_page, take_shot
        ) = attrgetter(*"""
            app1_page browser contexts login_actor project_id record_check report req_page take_shot
        """.split())(j)
        expect = j.expect
        report["phase"]="no adapter"
        page=app1_page
        page.get_by_test_id("header-tab-mlops").click()
        with page.expect_response(lambda r:r.url.endswith("/v1/adapters")) as adapters:
            page.get_by_test_id("tab-eval-run").click()
        assert adapters.value.status==200
        compare(any(x["installed"] for x in adapters.value.json()["adapters"]),False,True)
        expect(app1_page.get_by_test_id("btn-create-suite")).to_be_disabled()
        expect(app1_page.get_by_test_id("eval-suite-list-empty")).to_be_visible()
        # 1) Create PASSING eval suite in UI + run synthetic stub evaluation -> passedGate=true
        app1_page.get_by_test_id("input-suite-name").fill("journey-stub-pass-suite")
        app1_page.get_by_test_id("input-suite-version").fill("1.0")
        app1_page.get_by_test_id("input-suite-case-key-0").fill("greeting-pass")
        app1_page.get_by_test_id("input-suite-case-input-0").fill("인사해 주세요")
        app1_page.get_by_test_id("input-suite-case-must-contain-0").fill("안녕")
        with app1_page.expect_response(
            lambda r: r.url.endswith("/eval/suites") and r.request.method == "POST"
        ) as ps_r:
            app1_page.get_by_test_id("btn-create-suite").click()
        assert ps_r.value.status == 201, ps_r.value.text()
        pass_suite_id = ps_r.value.json()["suiteId"]
        expect(app1_page.get_by_test_id("created-suite-id")).to_have_text(pass_suite_id, timeout=10_000)
        expect(app1_page.get_by_test_id("select-eval-suite")).to_have_value(pass_suite_id, timeout=10_000)

        expect(page.get_by_test_id("eval-start-blocked")).to_contain_text("설치되어 있지 않습니다")
        expect(page.get_by_test_id("btn-start-eval-run")).to_be_disabled()
        take_shot(page,"no-adapter.png")
        report["phase"]="missing model folder"
        req_page.get_by_role("button",name="Web Desktop").click()
        req_page.get_by_test_id("desktop-dock-tile-model-studio").click()
        req_page.get_by_test_id("workbench-tab-run-retry").click()
        expect(req_page.get_by_test_id("model-run-unavailable")).to_contain_text("모델 실행이 설정되어 있지 않습니다")
        expect(req_page.get_by_test_id("model-run-prepare")).to_be_disabled()
        expect(req_page.get_by_test_id("model-run-args")).to_have_count(0)
        take_shot(req_page,"missing-folder.png")
        report["phase"]="viewer"
        ctx=contexts["viewer"]=browser.new_context()
        page=ctx.new_page()
        page.on("pageerror", lambda err:report["pageErrors"].append(type(err).__name__))
        login_actor("removed_req",page)
        for tab, title, sentence in (
            ("runs","Run 작업 목록을 볼 권한 없음","이 계정에는 Run 작업 목록을 볼 권한이 없습니다"),
            ("approvals","승인 안건을 볼 권한 없음","이 계정에는 승인 요청 목록을 볼 권한이 없습니다"),
        ):
            with page.expect_response(lambda r:r.url.split("?")[0].endswith(f"/projects/{project_id}/{tab}")) as answer:
                page.get_by_test_id("header-tab-"+tab).click()
            compare(answer.value.status,403,503)
            compare(answer.value.json()["code"],"AUTH-0030","VAL-0003")
            expect(page.get_by_text(title,exact=True)).to_be_visible()
            expect(page.get_by_text(sentence)).to_contain_text("AUTH-0030")
            expect(page.get_by_text("통신할 수 없")).to_have_count(0)
            take_shot(page,tab+".png",allow_alert_substrings=("[AUTH-0030]",))
        record_check("missing","PASS",dict(noAdapter=True,notConfigured=True,viewer=True,wrongRejected=True))


def test_evaluation_gate(monkeypatch, tmp_path):
    """One passing and one failing evaluation, next to what the server lists, and a repeated name."""
    with official_journey(monkeypatch, tmp_path, required={"evaluation"}) as j:
        (
            app1_page, eval_stub_info, jwt_fix, origin, project_id, record_check, report, take_shot
        ) = attrgetter(*"""
            app1_page eval_stub_info jwt_fix origin project_id record_check report take_shot
        """.split())(j)
        expect = j.expect
        def listing(part):
            r = httpx.get(f"{origin}/v1/projects/{project_id}/eval/{part}?limit=100",
                          headers={"Authorization":"Bearer "+jwt_fix.token("approver1")})
            assert r.status_code == 200
            return r.json()["items"]

        def verify(suite, answer, passed):
            report["phase"] = "listing " + str(passed)
            saved, = [r for r in listing("runs") if r["evalRunId"]==answer["evalRunId"]]
            assert saved["projectId"]==project_id and saved["suiteId"]==suite
            compare(saved["passedGate"], passed, not passed)
            assert saved["passedCases"]==answer["passedCases"]==int(passed)
            assert saved["totalCases"]==answer["totalCases"]==1
            compare(app1_page.get_by_test_id("eval-run-id").inner_text(),saved["evalRunId"],suite)
            expect(app1_page.get_by_text("GATE PASS" if passed else "GATE FAIL", exact=True).first).to_be_visible()
            expect(app1_page.get_by_text(f"통과: {int(passed)} / 1 케이스",exact=False).first).to_be_visible()
            take_shot(app1_page, "passed.png" if passed else "failed.png")
            assert any(r["suiteId"]==suite and r["projectId"]==project_id for r in listing("suites"))

        report["phase"] = "suites"
        app1_page.get_by_test_id("header-tab-mlops").click()
        app1_page.get_by_test_id("tab-eval-run").click()
        expect(app1_page.get_by_test_id("btn-create-suite")).to_be_visible(timeout=15_000)

        expect(app1_page.get_by_test_id("btn-create-suite")).to_be_disabled()
        expect(app1_page.get_by_test_id("eval-suite-list-empty")).to_be_visible()
        # 1) Create PASSING eval suite in UI + run synthetic stub evaluation -> passedGate=true
        app1_page.get_by_test_id("input-suite-name").fill("journey-stub-pass-suite")
        app1_page.get_by_test_id("input-suite-version").fill("1.0")
        app1_page.get_by_test_id("input-suite-case-key-0").fill("greeting-pass")
        app1_page.get_by_test_id("input-suite-case-input-0").fill("인사해 주세요")
        app1_page.get_by_test_id("input-suite-case-must-contain-0").fill("안녕")
        with app1_page.expect_response(
            lambda r: r.url.endswith("/eval/suites") and r.request.method == "POST"
        ) as ps_r:
            app1_page.get_by_test_id("btn-create-suite").click()
        assert ps_r.value.status == 201, ps_r.value.text()
        pass_suite_id = ps_r.value.json()["suiteId"]
        expect(app1_page.get_by_test_id("created-suite-id")).to_have_text(pass_suite_id, timeout=10_000)
        expect(app1_page.get_by_test_id("select-eval-suite")).to_have_value(pass_suite_id, timeout=10_000)
        app1_page.get_by_test_id("input-eval-adapter").select_option("claude-code")
        expect(app1_page.get_by_test_id("btn-start-eval-run")).to_be_enabled(timeout=15_000)
        with app1_page.expect_response(
            lambda r: f"/eval/suites/{pass_suite_id}/runs" in r.url and r.request.method == "POST",
            timeout=30_000,
        ) as pe_r:
            app1_page.get_by_test_id("btn-start-eval-run").click()
        assert pe_r.value.status == 201, pe_r.value.text()
        pass_eval_json = pe_r.value.json()
        pass_eval_run_id = pass_eval_json["evalRunId"]
        assert pass_eval_json["passedGate"] is True, pass_eval_json
        assert pass_eval_json["passedCases"] == 1 and pass_eval_json["totalCases"] == 1, pass_eval_json
        expect(app1_page.get_by_test_id("eval-run-id")).to_have_text(pass_eval_run_id, timeout=10_000)

        verify(pass_suite_id, pass_eval_json, True)
        # 2) Create FAILING eval suite in UI + run synthetic stub evaluation -> passedGate=false
        app1_page.get_by_test_id("input-suite-name").fill("journey-stub-fail-suite")
        app1_page.get_by_test_id("input-suite-version").fill("1.0")
        app1_page.get_by_test_id("input-suite-case-key-0").fill("greeting-fail")
        app1_page.get_by_test_id("input-suite-case-input-0").fill("FAIL_CASE_TRIGGER")
        app1_page.get_by_test_id("input-suite-case-must-contain-0").fill("EXPECTED_UNMATCHED_ANSWER")
        with app1_page.expect_response(
            lambda r: r.url.endswith("/eval/suites") and r.request.method == "POST"
        ) as fs_r:
            app1_page.get_by_test_id("btn-create-suite").click()
        assert fs_r.value.status == 201, fs_r.value.text()
        fail_suite_id = fs_r.value.json()["suiteId"]
        expect(app1_page.get_by_test_id("created-suite-id")).to_have_text(fail_suite_id, timeout=10_000)
        expect(app1_page.get_by_test_id("select-eval-suite")).to_have_value(fail_suite_id, timeout=10_000)
        app1_page.get_by_test_id("input-eval-adapter").select_option("claude-code")
        expect(app1_page.get_by_test_id("btn-start-eval-run")).to_be_enabled(timeout=15_000)
        with app1_page.expect_response(
            lambda r: f"/eval/suites/{fail_suite_id}/runs" in r.url and r.request.method == "POST",
            timeout=30_000,
        ) as fe_r:
            app1_page.get_by_test_id("btn-start-eval-run").click()
        assert fe_r.value.status == 201, fe_r.value.text()
        fail_eval_json = fe_r.value.json()
        fail_eval_run_id = fail_eval_json["evalRunId"]
        assert fail_eval_json["passedGate"] is False, fail_eval_json
        assert fail_eval_json["passedCases"] == 0 and fail_eval_json["totalCases"] == 1, fail_eval_json
        expect(app1_page.get_by_test_id("eval-run-id")).to_have_text(fail_eval_run_id, timeout=10_000)

        verify(fail_suite_id, fail_eval_json, False)
        assert pass_suite_id != fail_suite_id and pass_eval_run_id != fail_eval_run_id
        with app1_page.expect_response(lambda r: r.url.endswith("/eval/suites") and r.request.method=="POST") as dup:
            app1_page.get_by_test_id("btn-create-suite").click()
        assert dup.value.status==409
        expect(app1_page.get_by_test_id("suite-create-error")).to_contain_text("이미 있습니다")
        calls = Path(eval_stub_info["stubCallLogPath"]).read_text().splitlines()
        assert len(calls)>=2
        report["syntheticEvaluationStub"]["stubInvocationCount"]=len(calls)
        record_check("evaluation","PASS",dict(passed=pass_eval_run_id,failed=fail_eval_run_id,duplicate=409,wrongRejected=True))


def test_approvals_are_rejected_outdated_and_expire(monkeypatch, tmp_path):
    """A rejection, a target that changed after the approvals, and the real ten-minute deadline."""
    with official_journey(monkeypatch, tmp_path, required={"expiry"}) as j:
        (
            app1_page, app2_page, browser, contexts, control, jwt_fix, login_actor, node_id, origin,
            project_id, record_check, report, req_page, studio_prepare_run, take_shot
        ) = attrgetter(*"""
            app1_page app2_page browser contexts control jwt_fix login_actor node_id origin project_id
            record_check report req_page studio_prepare_run take_shot
        """.split())(j)
        expect = j.expect

        report["phase"] = "approval"
        run, aid, proposed, _ = studio_prepare_run("scripts/main.py", DEMO_PROGRAM, "만료 확인")
        ends = datetime.fromisoformat(proposed["expiresAt"].replace("Z", "+00:00"))
        def left():
            return (ends - datetime.now(timezone.utc)).total_seconds()

        report["secondsAtStart"] = left()
        assert 400 < left() <= 601
        report["phase"] = "reject"
        for viewer in (req_page, app1_page, app2_page):
            viewer.get_by_role("button", name="보안·감사 (S08)", exact=True).click()
            expect(viewer.get_by_test_id("containment-approval-panel")).to_be_visible()
        root = "containment-approvals/"
        rid = ask(req_page, "kill")
        vote(app1_page, rid, "reject")
        denied = control("requester", root + rid)
        compare(denied["status"], "rejected", "approved")
        expect(req_page.get_by_test_id("containment-unusable")).to_contain_text("거절된 승인", timeout=15000)
        expect(req_page.get_by_test_id("containment-execute")).to_have_count(0)
        take_shot(req_page, "rejected.png",allow_alert_substrings=("거절된 승인이라 쓸 수 없습니다.",))
        report["phase"] = "outdated"
        old = ask(req_page, "drain", node_id)
        vote(app1_page, old)
        vote(app2_page, old)
        expect(req_page.get_by_test_id("containment-execute")).to_be_visible(timeout=15000)
        previous = control("requester", root + old)
        intent = dict(nodeId=node_id, expectedVersion=previous["expectedVersion"], reasonCode="maintenance")
        new = control("requester", "containment-approvals", dict(intent, operation="drain"))["approvalId"]
        assert new != old
        for actor in ("approver1","approver2"):
            challenge = control(actor, root + new + "/challenge", {})
            control(actor, root + new + "/decision", dict(challenge, decision="approve"))
        headers = {"Authorization":"Bearer " + jwt_fix.token(), "Idempotency-Key":uuid4().hex}
        sent = []
        req_page.on("request", lambda r: sent.append(True) if r.method=="POST" and r.url.endswith("/drain") else None)
        move = httpx.post(origin + "/v1/nodes/" + node_id + "/drain", headers=headers,
                          json=dict(expectedVersion=intent["expectedVersion"], reasonCode="maintenance",approvalId=new))
        report["move"] = move.status_code
        assert move.status_code == 202 and move.json()["control"]["version"] > previous["expectedVersion"]
        expect(req_page.get_by_test_id("containment-unusable")).to_contain_text("대상 상태가 바뀌었습니다", timeout=15000)
        expect(req_page.get_by_test_id("containment-execute")).to_have_count(0)
        assert not sent and control("requester", root + old)["status"]=="approved"
        take_shot(req_page, "outdated.png",allow_alert_substrings=("대상 상태가 바뀌었습니다 (승인 v0, 현재 v1). 새로 요청하세요.",))
        report["phase"] = "wait"
        for context in list(contexts.values()):
            context.close()
        contexts.clear()
        time.sleep(max(0, left()-105))
        report["phase"] = "real deadline"
        ctx = contexts["fresh"] = browser.new_context(viewport={"width":1520,"height":980})
        fresh = ctx.new_page()
        fresh.on("pageerror", lambda err: report["pageErrors"].append(type(err).__name__))
        fresh.add_init_script(WATCH)
        login_actor("approver1", fresh)
        # The screen opens the first request by itself, so its answer can come before the click on the request.
        with fresh.expect_response(lambda r: r.url.endswith("/"+aid+"/review")) as review:
            fresh.get_by_role("button", name="승인 센터", exact=True).click()
            fresh.get_by_test_id("approval-item-"+aid).first.click()
        assert review.value.status == 200
        current = review.value.json()["approval"]
        compare(current["approvalId"], aid, rid)
        assert current["expiresAt"] == proposed["expiresAt"] and current["runId"] == run
        warning = fresh.get_by_test_id("approval-expiry-warning")
        yes = fresh.get_by_role("button",name="승인 확정",exact=True)
        expect(yes).to_be_enabled(timeout=15000)
        expect(warning).to_have_text(WARNING,timeout=72000)
        report["warningSecondsByTheRunner"] = left()  # for reference; the page's own records are judged below
        take_shot(fresh,"warning.png")
        expect(fresh.locator(".approval-time-left")).to_contain_text("만료됨 (00:00)",timeout=75000)
        expect(yes).to_be_disabled()
        expect(fresh.get_by_role("button",name="반려",exact=True)).to_be_disabled()
        take_shot(fresh,"expired.png")
        clock = fresh.evaluate("window.approvalClock")
        wrong = problems(clock["seen"], clock["answers"], ends)
        report["lastMinute"] = dict(seen=[row for row in clock["seen"] if 57 <= (seconds(row["text"]) or 0) <= 63],
                                    answers=clock["answers"], problems=wrong)
        assert not wrong, wrong
        time.sleep(max(0, left()+0.2))
        late = httpx.post(f"{origin}/v1/projects/{project_id}/approvals/{aid}/challenge",
                          headers={"Authorization":"Bearer "+jwt_fix.token("approver1"),"Idempotency-Key":uuid4().hex},json={})
        report["late"] = late.status_code
        assert late.status_code==403
        compare(late.json()["code"],"AUTH-0031","AUTH-0034")
        record_check("expiry","PASS",dict(rejected=True,outdated=True,realExpiry=True,wrongRejected=True))
