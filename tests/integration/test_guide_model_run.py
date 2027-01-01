"""Guide 05 number 13 followed as written: a stored model run, its failure and its repeat by hand.

The server, its model folder and the small synthetic model are those of test_model_run_browser.py. Each
person has an own window, as three people would. Trial only; not part of any release check.
"""

import os
from types import SimpleNamespace

import pytest

from business_start_support import own
from guide_walkthrough_steps import COLLECT, SECOND, Walk, squash
from test_model_run_browser import (  # noqa: F401
    ROOT, approval, deliver, deliveries, holding, node_runtime, pytestmark, remote, screen, storage,
)

TAB = "모델 실행과 재시도"
START = "모델 실행 시작"


def walk_of(a, name):
    config = a.page.evaluate("window.__SAINTVISION_CONFIG__")
    pages = {"requester": a.page}
    for person in ("alice", "bob"):
        page = a.page.context.browser.new_context(viewport={"width": 1600, "height": 1000}).new_page()
        page.add_init_script("window.__SAINTVISION_CONFIG__ = " + __import__("json").dumps(config))
        page.set_default_timeout(20_000)
        pages[person] = page
    for page in pages.values():
        page.add_init_script(COLLECT)
    return Walk(SimpleNamespace(OUT_DIR=ROOT / ".work" / "guide-walkthrough" / name, pages=pages,
                                source_sha=os.getenv("GITHUB_SHA", "local")))


def finish(k):
    k.save()
    for name, page in k.w.pages.items():
        if name != "requester":
            page.context.close()
    wrong = [(r["ref"], r.get("error"), r["seen"], r["absent"]) for r in k.rows if r["result"] == "다름"]
    assert k.rows and not wrong, wrong


def login(a, k, person):
    page = k.w.pages[person]
    a.who.name = person
    page.goto(a.origin + "/studio")
    with page.expect_response(lambda r: r.url.endswith("/v1/session")) as session:
        k.press(page, "조직 계정으로 로그인")
    assert session.value.status == 200
    k.button(page, "로그아웃", 20)


def tab(k, page):
    k.press(page, "Web Desktop")
    if not k.sees(page, TAB, 2):
        # The icon on the desktop lies under the window that opens first, so the guide sends people to the dock.
        page.get_by_label("앱 도크").get_by_role("button", name="Model Studio").click()
    k.press(page, TAB)


def is_off(page, label):
    button = page.get_by_role("button", name=label, exact=True)
    assert button.count() == 1 and button.is_disabled(), f"{label}: {button.count()}개 또는 켜짐"


def prepare(a, k, page, label="실행 준비", status=(201,)):
    with page.expect_response(lambda r: r.url.endswith("/model-runs/prepare")) as got:
        k.press(page, label)
    assert got.value.status in status, got.value.text()[:400]
    return got.value.json()


def vote(a, k, person, run, label):
    login(a, k, person)
    page = k.w.pages[person]
    k.press(page, "승인 센터")
    (wanted,), = own(a, "SELECT approval_id FROM inv.approval_requests WHERE run_id=%s", (run,))
    item = page.get_by_test_id(f"approval-item-{wanted}")
    item.wait_for()
    assert "PENDING" in item.inner_text(), item.inner_text()
    item.click()
    with page.expect_response(lambda r: r.url.endswith("/decision")) as got:
        k.press(page, label, 20)
    assert got.value.status == 200, got.value.text()[:400]


def classic(k, page):
    """The desktop covers the menu of the portal."""
    menu = page.get_by_role("button", name="Runs 실행", exact=True)
    if not (menu.count() and menu.first.is_visible()):
        k.missing("클래식 포털로 돌아오기")
        k.press(page, "📑 클래식 포털 뷰로 전환")
    k.press(page, "Runs 실행")


def open_run(k, page, run):
    classic(k, page)
    page.get_by_test_id(f"run-select-btn-{run}").click()
    page.get_by_test_id("run-detail-status-badge").wait_for()


def fill_form(a, k, page, fail):
    # The window has a second "모델 ID" above the tabs, for looking up records; the guide means the one under the tab.
    panel = page.get_by_test_id("model-run-panel")
    panel.get_by_label("모델 ID", exact=True).fill(a.model["modelId"])
    panel.get_by_label("모델 버전", exact=True).fill(a.model["version"])
    panel.get_by_label("작업 공간").first.select_option(label="work")
    assert panel.get_by_label("실행할 노드").first.input_value() == ""
    command(k, page, fail)


def command(k, page, fail):
    k.press(page, "예제 명령 넣기")
    if fail:
        box = page.get_by_label("명령 인수 (한 줄에 하나씩)").first
        box.fill(box.input_value() + "; raise SystemExit(7)")


def test_guide_05_13_is_followed_from_the_first_run_to_the_repeat(screen):  # noqa: F811
    a, req = screen, screen.page
    k = walk_of(a, "model-run")
    k.prepared("운영자가 모델 폴더를 등록하고 숫자 두 개짜리 합성 모델을 준비함. 처음 실행은 명령 끝에 실패를 넣음")
    try:
        k.step("05-13-1", req, "모델 실행과 재시도 탭 열기", lambda: (login(a, k, "requester"), tab(k, req))[1],
               ["저장된 모델의 새 실행", "실패한 모델 실행의 재시도"])

        def fields():
            assert req.get_by_label("저장된 모델의 새 실행").is_checked()
            fill_form(a, k, req, fail=True)
        k.step("05-13-2~4", req, "모델과 명령 적기", fields, ["직접 정하지 않음 (서버가 배치)", "명령 인수 (한 줄에 하나씩)"])

        def ask():
            a.run1 = prepare(a, k, req)["run"]["runId"]
            assert k.sees(req, f"준비한 실행 {a.run1}")
            assert k.sees(req, "승인: 두 사람 중 0명")
            is_off(req, START)
            assert deliveries(a, a.run1) == 0
        if not k.step("05-13-5", req, "실행 준비", ask):
            return

        def first():
            vote(a, k, "alice", a.run1, "승인 확정")
            assert k.sees(req, "승인: 두 사람 중 1명", 20)
            is_off(req, START)
        k.step("05-13-6 첫째", req, "첫 승인 뒤 숫자가 오르고 시작은 꺼져 있음", first)

        def second():
            vote(a, k, "bob", a.run1, SECOND)
            assert k.sees(req, "승인: 두 사람 중 2명", 20)
            assert k.button(req, START)[1].is_enabled()
        k.step("05-13-6 둘째", req, "둘째 승인 뒤 시작이 켜짐", second)

        def same_tab():
            open_run(k, req, a.run1)
            assert k.button(req, START)[1].is_enabled()
        k.step("05-13-7 같은 탭", req, "로그아웃하지 않고 Runs 실행에서 열면 같은 단추가 있음", same_tab)

        def after_logout():
            k.press(req, "로그아웃")
            login(a, k, "requester")
            open_run(k, req, a.run1)
            req.wait_for_timeout(3000)
            assert req.get_by_role("button", name=START).count() == 0, "로그아웃한 뒤에도 단추가 있음"
        k.step("05-13-7 로그아웃 뒤", req, "로그아웃한 뒤에는 Runs 실행에 단추가 없음", after_logout)

        def by_id():
            tab(k, req)
            k.field(req, "이미 준비한 실행 이어서 보기", a.run1, "model-run-open-id")
            k.press(req, "열기")
            with req.expect_response(lambda r: r.url.endswith("/model-enqueue")) as got:
                k.press(req, START, 20)
            assert got.value.status == 202, got.value.text()[:400]
        k.step("05-13-7 이어서", req, "적어 둔 실행 ID로 열어 시작", by_id,
               ["시작 요청이 접수됐습니다. 노드는 아직 시작을 알리지 않았습니다"])

        def failed():
            deliver(a)
            assert k.sees(req, "실패로 끝났습니다", 40)
            assert own(a, "SELECT count(*) FROM inv.model_retry_lineage WHERE parent_run_id=%s", (a.run1,)) == [(0,)]
        k.step("05-13 실패", req, "실패해도 저절로 다시 실행되지 않음", failed, ["저절로 다시 실행되지 않습니다."])

        def repeat():
            open_run(k, req, a.run1)
            assert k.sees(req, "모델 실행 재시도", 20)
            k.button(req, "예제 명령 넣기", 20)
            command(k, req, fail=False)
            a.run2 = prepare(a, k, req, "재시도 실행 준비")["run"]["runId"]
            assert a.run2 != a.run1 and k.sees(req, "승인: 두 사람 중 0명")
            is_off(req, START)
        if not k.step("05-13-8 준비", req, "실패한 실행의 재시도 준비", repeat):
            return

        def again():
            vote(a, k, "alice", a.run2, "승인 확정")
            vote(a, k, "bob", a.run2, SECOND)
            with req.expect_response(lambda r: r.url.endswith("/model-enqueue")) as got:
                k.press(req, START, 20)
            assert got.value.status == 202, got.value.text()[:400]
            deliver(a)
            assert k.sees(req, "성공으로 끝났습니다", 40)
        k.step("05-13-8 승인과 시작", req, "6번과 7번을 다시 해서 성공", again)

        def used_up():
            k.press(req, "로그아웃")
            login(a, k, "requester")
            open_run(k, req, a.run1)
            assert k.sees(req, "이 실행에는 이미 재시도가 하나 있어 더 붙일 수 없습니다.", 20)
            k.field(req, "이미 준비한 실행 이어서 보기", a.run2, "model-run-open-id")
            k.press(req, "열기")
        k.step("05-13 재시도 한도", req, "재시도는 하나만. 번호로 그 재시도를 열어 봄", used_up, ["성공으로 끝났습니다"])
    finally:
        finish(k)


def test_guide_05_13_refusals(screen):  # noqa: F811
    a, req = screen, screen.page
    k = walk_of(a, "model-run-refusals")
    try:
        def full():
            login(a, k, "requester")
            tab(k, req)
            fill_form(a, k, req, fail=False)
            with holding(a, 900):
                prepare(a, k, req, status=(409, 503))
                assert k.sees(req, "지금은 실행할 자리가 없습니다")
        k.step("05-13 자리 없음", req, "다른 실행이 자리를 쓰고 있을 때", full)

        def cancel():
            a.run = prepare(a, k, req)["run"]["runId"]
            k.press(req, "이 준비 취소", 20)
            assert k.sees(req, "취소됐습니다", 20)
        k.step("05-13 준비 취소", req, "같은 단추를 다시 눌러 준비한 뒤 취소", cancel)

        def forbidden():
            run = prepare(a, k, req)["run"]["runId"]
            vote(a, k, "alice", run, "승인 확정")
            vote(a, k, "bob", run, SECOND)
            # Take the permission away only after the page has read both approvals; without it the page cannot read.
            assert k.sees(req, "승인: 두 사람 중 2명", 20)
            assert k.button(req, START)[1].is_enabled()
            own(a, "UPDATE inv.project_grants SET can_request=false WHERE project_id=%s AND subject_id=%s",
                (a.project, a.jwt.subject("requester")))
            with req.expect_response(lambda r: r.url.endswith("/model-enqueue")) as got:
                k.press(req, START, 20)
            assert got.value.status == 403, got.value.text()[:400]
            assert deliveries(a, run) == 0
        k.step("05-13 권한 없음", req, "요청 권한을 잃은 사람의 시작", forbidden, ["이 요청을 할 권한이 없습니다"])
        for what in ("서버가 잠시 처리하지 못했습니다", "예약 시간이 지났습니다 · 승인 시간이 지났습니다", "요청이 접수됐는지 확인하지 못했습니다 · 보낸 재시도 준비 확인"):
            k.skip("05-13 다른 거절", what, "안내서 순서로는 만들지 않음. 문구만 소스와 대조")
    finally:
        finish(k)


@pytest.mark.parametrize("screen", ["not_configured"], indirect=True)  # noqa: F811
def test_guide_05_13_without_a_model_folder(screen):  # noqa: F811
    a, req = screen, screen.page
    k = walk_of(a, "model-run-not-configured")
    try:
        def closed():
            login(a, k, "requester")
            tab(k, req)
            assert k.sees(req, "이 서버에는 모델 실행이 설정되어 있지 않습니다.", 20)
            is_off(req, "실행 준비")
            return squash(req.get_by_test_id("model-run-panel").inner_text())[:600]
        k.step("05-13 설정 없음", req, "모델 폴더를 등록하지 않은 서버", closed)
    finally:
        finish(k)
