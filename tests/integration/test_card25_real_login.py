"""The release journey's first run with nothing synthetic in the login: a real Keycloak realm behind verified TLS,
passwords, one-time codes, two approvals, a real Node, an expired session and a real logout.

A failure prints one cleaned line and no traceback, because a traceback would print what was typed. Whether it
passed or failed, the workflow searches every file and the output of this test before it publishes any of it
(tools/browser_checks/publish_searched.py).
"""
import json
from pathlib import Path
import re
import traceback
from uuid import uuid4

import httpx
import pytest

from official_install import run_cli
from test_card25_journeys import compare
from test_next_core_resume_journey import (
    DEMO_PROGRAM,
    first_run_ends,
    official_journey,
    pytestmark as journey_marks,
)

pytestmark = [*journey_marks]  # the same runner, tools and services as the release journey
ENTER = "조직 계정으로 로그인"


def test_real_login_journey(monkeypatch, tmp_path):
    from card25_real_login import KEPT

    try:
        _whole_journey(monkeypatch, tmp_path)
    finally:
        KEPT.close()  # passed or failed: the list of values is whole


def _whole_journey(monkeypatch, tmp_path):
    from card25_real_login import LoginStepFailed, RealLogin

    made = []

    def login(*args):
        made.append(RealLogin(*args))
        return made[0]

    problem = None
    try:
        with official_journey(monkeypatch, tmp_path, eval_stub=False, required={"login", "editsRestored", "editsGoneForAnother", "editsGoneWithoutPermission"}, login=login) as j:
            _journey(j, made[0])
    except Exception as exc:
        here = [f"{Path(at.filename).name}:{at.lineno}" for at in traceback.extract_tb(exc.__traceback__)
                if "/tests/" in at.filename.replace("\\", "/")]
        text = str(exc) if made or isinstance(exc, LoginStepFailed) else "before the login server was ready"
        problem = f"{type(exc).__name__} at {here}: {made[0].clean(text) if made else text}"[:1500]
    if problem:
        pytest.fail(problem, pytrace=False)

    assert len(made[0].secrets) > 20  # the workflow searches everything for these before it is published


def _signed_in(j, actor, name):
    context = j.contexts[name] = j.browser.new_context(viewport={"width": 1520, "height": 980})
    page = context.new_page()
    page.set_default_timeout(25_000)
    page.on("pageerror", lambda err: j.report["pageErrors"].append({"actor": name, "error": str(err)}))
    j.login_actor(actor, page)
    return page


def _member(j, actor, role):
    answer = httpx.put(f"{j.origin}/v1/projects/{j.project_id}/members/{j.user_ids[actor]}", json={"roleCode": role}, timeout=15,
                       headers={"Authorization": "Bearer " + j.jwt_fix.token("requester"), "Idempotency-Key": uuid4().hex})
    assert answer.status_code == 200


def _open_editor(j, page):
    """The Studio with the Workspace of the journey, at the step where its files are written."""
    page.get_by_role("button", name="Workspaces (S03)", exact=True).click()
    page.get_by_role("button", name="🚀 개발 Studio (통합)", exact=True).click()
    pick, first = page.get_by_role("button", name="워크스페이스 work-journey-01 선택"), page.get_by_test_id("studio-stepper-step-1")
    pick.or_(first).first.wait_for(state="visible")
    if not pick.count():
        first.first.click()
    with page.expect_response(lambda r: "/start-readiness" in r.url) as ready:
        pick.click()
    compare(ready.value.status, 200, 403)
    assert ready.value.json()["canPrepare"] is True
    page.get_by_role("button", name="다음: 자원 배치 & 노드 검토 →").click()
    page.get_by_test_id("studio-cpu-size").select_option("0.5")
    page.get_by_test_id("studio-memory-size").select_option("0.125")
    page.get_by_role("button", name="다음: 코드 편집 & 실행 설정 →").click()


def _viewer_may_edit(j):
    """The role of a member and the operator's first grant to request runs."""
    _member(j, "viewer", "operator")
    linked = json.loads(run_cli(
        ["tools/provision_account.py", "--tenant", j.tenant_id, "--project", j.project_id, "--user", j.user_ids["viewer"],
         "--issuer", j.jwt_fix.issuer, "--sub", j.subject("viewer"), "--grant", "request", "--apply", "--reason",
         "Official CLI project grant request"], env_extra=j.op_env).stdout)
    assert linked["linked"] is True


def _viewer_may_edit_again(j):
    """Taking the role away ended the grant too. The operator's role tool gives both back: a check, then its token."""
    tool = ["tools/provision_project_role.py", "--tenant", j.tenant_id, "--project", j.project_id,
            "--user-id", j.user_ids["viewer"], "--role", "operator"]
    planned = json.loads(run_cli([*tool, "--check"], env_extra=j.op_env).stdout)
    [change] = planned["changes"]
    compare([change["before"], change["after"], change["flags"]], ["viewer", "operator", [True, True, False]], None)
    done = json.loads(run_cli([*tool, "--apply", "--confirm", planned["confirm"], "--reason",
                               "Official CLI project role returned"], env_extra=j.op_env).stdout)
    assert done["applied"] is True


def _edits_after_expiry(j, idp):
    """Three browsers hold unsaved edits when their sessions end, all at about the same time.

    The same person gets the edits back; another person does not; nor does a person who lost the permission,
    also after it was given back. Returns the page of the first, signed in.
    """
    from card25_real_login import OIDC

    expect = j.expect
    _viewer_may_edit(j)  # a second person; until now this one could only look

    pages, marks, asked = {}, {}, []
    for name, actor in (("same", "requester"), ("lost", "viewer"), ("another", "requester")):
        idp.step("draft-" + name)
        page = pages[name] = _signed_in(j, actor, "edits-" + name)
        _open_editor(j, page)
        mark = marks[name] = "unsaved" + uuid4().hex
        page.get_by_test_id("studio-new-file-path").fill("draft.py")
        page.get_by_role("button", name="파일 만들기", exact=True).click()
        page.get_by_test_id("studio-run-objective-input").fill(mark)
        page.locator("textarea").first.fill(mark)
        expect(page.locator("textarea").first).to_have_value(mark)
        expect(page.get_by_test_id("studio-run-objective-input")).to_have_value(mark)

    # The token of the realm ends after five minutes. Each screen warns, hides the edits and asks the server nothing.
    for name, page in pages.items():
        idp.step("expiry-" + name)
        if name == "same":
            expect(page.get_by_test_id("session-expiring")).to_be_visible(timeout=310_000)
        expect(page.get_by_role("button", name=ENTER)).to_be_visible(timeout=310_000)
        expect(page.get_by_text(re.compile("인증 세션이 만료되었습니다")).first).to_be_visible()
        assert marks[name] not in page.locator("body").inner_text()
    page = pages["same"]
    page.on("request", lambda r: asked.append(r.method) if "/v1/" in r.url else None)
    page.wait_for_timeout(6000)
    assert not asked

    def sign_in_again(name, actor=None):
        """The new login happens in a window of its own; the realm asks only whom it does not know any more."""
        idp.step("again-" + name)
        page = pages[name]
        if actor:
            page.context.clear_cookies(domain="idp.test")
        with page.expect_response(lambda r: r.url == OIDC + "token" and r.request.method == "POST", timeout=90_000) as renewed:
            with page.expect_popup() as opened:
                page.get_by_role("button", name=ENTER).click()
            assert opened.value != page
            if actor:
                idp.sign_in(opened.value, actor)
        compare(renewed.value.status, 200, 400)
        expect(page.get_by_role("button", name="로그아웃")).to_be_visible()
        return page

    def nothing_left(name):
        page = pages[name]
        _open_editor(j, page)
        expect(page.get_by_test_id("studio-no-files")).to_be_visible()
        expect(page.get_by_test_id("studio-run-objective-input")).to_have_value("")
        expect(page.get_by_test_id("studio-restored")).to_have_count(0)
        shown = page.locator("body").inner_text() + "".join(area.input_value() for area in page.locator("textarea").all())
        assert marks[name] not in shown and "draft.py" not in shown

    page = sign_in_again("same")
    _open_editor(j, page)
    expect(page.get_by_test_id("studio-restored")).to_be_visible()
    expect(page.locator("textarea").first).to_have_value(marks["same"])
    expect(page.get_by_test_id("studio-run-objective-input")).to_have_value(marks["same"])
    assert "draft.py" in page.locator("body").inner_text()
    assert set(asked) == {"GET"}  # nothing was saved without the person
    assert not page.evaluate("value => [localStorage, sessionStorage].some(s => Object.values(s).some(x => x.includes(value)))",
                             marks["same"])
    page.get_by_role("button", name="복원한 편집 버리기", exact=True).click()
    expect(page.get_by_test_id("studio-no-files")).to_be_visible()
    expect(page.get_by_test_id("studio-run-objective-input")).to_have_value("")
    j.record_check("editsRestored", "PASS", {"file": True, "objective": True, "onlyReads": True})

    sign_in_again("another", "viewer")
    nothing_left("another")
    j.record_check("editsGoneForAnother", "PASS", {"sameWorkspaceOpened": True})

    _member(j, "viewer", "viewer")
    lost = sign_in_again("lost")
    expect(lost.get_by_text("편집 권한이 없는 프로젝트의 저장 전 편집을 버렸습니다.")).to_be_visible()
    _viewer_may_edit_again(j)
    nothing_left("lost")
    j.record_check("editsGoneWithoutPermission", "PASS", {"saidSo": True, "goneAfterPermissionCameBack": True})
    return page


def _journey(j, idp):
    from card25_real_login import OIDC

    expect, facts = j.expect, idp.facts
    run, approval, _, _ = j.studio_prepare_run("scripts/run_demo.py", DEMO_PROGRAM, "실제 로그인 여정")
    j.approve_two_people_strict(approval, "04_run1", strict_bug4_audit=True)
    status, content = first_run_ends(j, run)
    compare(status, 200, 403)
    compare(content, b"final-journey-run1-ok\n", b"wrong")
    facts.update(run=run, approval=approval, twoApprovals=True, downloadCompared=True)

    # One person may only look, and one is in no project.
    for actor in ("viewer", "unassigned"):
        other = _signed_in(j, actor, actor)
        headers = {"Authorization": "Bearer " + idp.token(actor)}
        projects = j.origin + "/v1/projects"
        listed = httpx.get(projects, headers=headers)
        assert listed.status_code == 200
        compare(j.project_id in listed.text, actor == "viewer", actor != "viewer")
        runs = httpx.get(f"{projects}/{j.project_id}/runs", headers=headers)
        facts[actor + "Runs"] = runs.status_code
        assert runs.status_code in (403, 404)
        for part in ("", "/result", "/artifacts"):
            denied = httpx.get(f"{projects}/{j.project_id}/runs/{run}{part}", headers=headers)
            compare(denied.status_code, 403, 200)
            assert "AUTH-0030" in denied.text
        if actor == "viewer":
            assert "AUTH-0030" in runs.text
            with other.expect_response(lambda r: "/runs" in r.url and r.status == 403) as denied:
                other.get_by_role("button", name="Runs 실행", exact=True).click()
            compare(denied.value.status, 403, 200)
            assert "AUTH-0030" in denied.value.text()
            expect(other.get_by_text("Run 작업 목록을 볼 권한 없음", exact=True)).to_be_visible()
            expect(other.get_by_text("Run 작업 목록 동기화 실패", exact=True)).to_have_count(0)

    page = _edits_after_expiry(j, idp)
    leave, enter = page.get_by_role("button", name="로그아웃"), page.get_by_role("button", name=ENTER)
    facts["newLoginAfterExpiry"] = True

    # Logging out ends the realm's session too: the next login asks for the password again.
    idp.step("logout")
    with page.expect_request(lambda r: r.url.startswith(OIDC + "logout")):
        leave.click()
    confirm = page.locator("#kc-logout")
    confirm.or_(enter).first.wait_for(state="visible")
    if confirm.is_visible():
        confirm.click()
    expect(enter).to_be_visible()
    enter.click()
    expect(page.locator("#username")).to_be_visible()
    facts["logoutRequiresLogin"] = True
    assert facts["wrongPasswordRefused"] and facts["oneTimeCodeAccepted"] and facts["realRealmAndVerifiedTls"]
    j.record_check("login", "PASS", {"people": len(idp.actors), "wrongPasswordRefused": True})
