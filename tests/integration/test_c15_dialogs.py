"""Trial only: the dialogs not yet seen at a real 400% zoom and at 390 pixels, pressed by mouse and by keyboard.

The editor with a file open, the Git proposal, approving and rejecting, cancelling a Run, and the end of the login
with unsaved edits followed by signing in again. Synthetic login and Git host; the server, database and Node are real.
"""

import json
import re
import shutil
import time
from uuid import uuid4

import pytest

from fresh_install import confirmed, run_program
from official_install import extract_run_id
from test_card25_records import installed, pytestmark  # noqa: F401
from test_live_workspace_browser import OnlyTheHostIsReplaced
from test_run_detail_browser import PRINTS
from test_zoom_reflow import POINT, Hands, magnified, narrow

LOGIN = 'button:has-text("조직 계정으로 로그인")'
OUT = 'button:has-text("로그아웃")'
BUFFER = '[data-testid="workspace-buffer"]'
PROMPT = 'button:has-text("⚡ 실행 준비 요청")'
# How much of an element is left after every box around it, and the window, has cut it.
LEFT = """el => { let r = el.getBoundingClientRect(), b = {l: Math.max(r.left, 0), t: Math.max(r.top, 0),
    r: Math.min(r.right, document.documentElement.clientWidth), b: Math.min(r.bottom, innerHeight)};
  for (let p = el.parentElement; p && p !== document.body; p = p.parentElement) { const s = getComputedStyle(p), q = p.getBoundingClientRect();
    if (s.overflowX !== 'visible') { b.l = Math.max(b.l, q.left); b.r = Math.min(b.r, q.right); }
    if (s.overflowY !== 'visible') { b.t = Math.max(b.t, q.top); b.b = Math.min(b.b, q.bottom); } }
  return {whole: [Math.round(r.width), Math.round(r.height)], visible: [Math.max(0, Math.round(b.r - b.l)), Math.max(0, Math.round(b.b - b.t))],
    window: [document.documentElement.clientWidth, innerHeight], scrolled: Math.round(scrollY)}; }"""


class Look:
    """One person's window at one size, and how that person presses."""

    def __init__(self, a, view, prefix, mode, trouble):
        self.a, self.view, self.page, self.trouble = a, view, view.page, trouble
        self.hands = Hands(a, view, mode, prefix)
        self.name, self.mode = f"{prefix} {mode}", mode
        self.page.set_default_timeout(20_000)
        # A row that answers Enter by itself makes no click; its answer is a press too.
        self.page.add_init_script("window.addEventListener('keydown', e => { if (e.key === 'Enter' && e.defaultPrevented) window.__pressed = true; });")
        self.page.on("pageerror", lambda err: trouble.append([self.name, "page error", str(err)[:300]]))

    def login(self, actor):
        mine, self.a.pages[actor] = self.a.pages[actor], self.page
        try:
            self.view.normal() if self.page.url.startswith("http") else None
            self.a.login(actor)
            self.view.zoom()
        finally:
            self.a.pages[actor] = mine
        self.since = time.monotonic()

    def named_issuer(self):
        """An installed portal names who issues its logins, and only then keeps edits over an expired one. The login
        window that opens later reads the same settings."""
        config = self.a.login("requester").evaluate("window.__SAINTVISION_CONFIG__")
        config["issuer"] = re.match("https?://[^/]+", config["idpAuthorizeUrl"])[0]
        self.page.context.add_init_script("Object.defineProperty(window, '__SAINTVISION_CONFIG__', "
                                          f"{{value: {json.dumps(config)}, writable: false}});")

    def part(self, name, work):
        """A part that cannot be done is noted, and the next part is still tried."""
        try:
            return work()
        except Exception as exc:
            self.trouble.append([self.name, name, "could not go on: " + str(exc)[:400]])
            try:
                self.hands.picture("stopped-" + name.replace(" ", "-"))
            except Exception:
                pass

    def note(self, name, value):
        self.a.seen.setdefault(self.name + " notes", {})[name] = value

    def left(self, name, selector, least):
        """After bringing it into view as a person can, is enough of it left to use?"""
        target = self.page.locator(selector).first
        target.evaluate("el => el.scrollIntoView({block: 'center', behavior: 'instant'})")
        seen = target.evaluate(LEFT)
        self.note(name, seen)
        if seen["visible"][0] < least[0] or seen["visible"][1] < least[1]:
            self.trouble.append([self.name, name, "too little of it can be seen", seen])

    def reach(self, name, selector):
        covered = self.page.locator(selector).first.evaluate(POINT)["covered"]
        self.note(name, covered or "can be pressed")
        if covered:
            self.trouble.append([self.name, name, covered])


def sizes(a, folder, normal=False):
    """The windows: 400% and 390 pixels, each once for the mouse and once for the keyboard."""
    views = {}
    for mode in ("mouse", "keyboard"):
        place = folder / mode
        place.mkdir(parents=True)
        views["400-percent", mode] = magnified(a, place, 4)
        views["390", mode] = narrow(a, 390, 844)
    if normal:
        views["100-percent", "mouse"] = narrow(a, 1280, 980)
    return views


def finish(a, views, folder, trouble, looks):
    for look in looks:
        trouble.extend(look.hands.failed)
    for view in views.values():
        view.context.close()
    shutil.rmtree(folder)  # the profiles hold synthetic sessions and are no evidence
    a.seen["trouble"] = trouble


def asked(a, name, code):
    """A Run asked for in the Studio on a wide window; nobody has approved it."""
    page = a.login("requester")
    page.get_by_role("button", name="🚀 개발 Studio (통합)", exact=True).click()
    page.wait_for_timeout(500)
    pick = page.get_by_role("button", name="워크스페이스 work-journey-01 선택")
    if not pick.count():
        page.get_by_test_id("studio-stepper-step-1").first.click()
    pick.click()
    page.get_by_role("button", name="다음: 자원 배치 & 노드 검토 →").click()
    page.get_by_test_id("studio-cpu-size").select_option("0.5")
    page.get_by_test_id("studio-memory-size").select_option("0.125")
    page.get_by_role("button", name="다음: 코드 편집 & 실행 설정 →").click()
    while page.get_by_test_id("studio-remove-file").count():
        page.get_by_test_id("studio-remove-file").first.click()
    page.get_by_test_id("studio-new-file-path").fill("scripts/run_demo.py")
    page.get_by_role("button", name="파일 만들기", exact=True).click()
    page.locator("textarea").first.fill(code)
    page.get_by_test_id("studio-run-objective-input").fill(name)
    with page.expect_response(lambda r: r.url.endswith("/start/prepare")) as prepared:
        page.locator(PROMPT).click()
    assert prepared.value.status == 201, prepared.value.text()
    answer = prepared.value.json()
    return extract_run_id(prepared.value, answer), answer["approval"]["approvalId"]


@installed
def test_editor_and_git(a):
    OnlyTheHostIsReplaced.install(pytest.MonkeyPatch())
    done = confirmed(["tools/provision_operator_grants.py", "--tenant", a.tenant, "--user-id", a.users["requester"],
                      "--grant", "can_git"], [], a.env, "Official CLI grant")
    assert done["applied"] is True
    token = a.tmp / "git-token"
    token.write_text("synthetic-credential-never-sent")
    token.chmod(0o600)
    a.serve(workspace={**a.config["workspace"], "gitRepositories": [{
        "alias": "sample", "projectId": a.project, "repository": "owner/repo", "branch": "test/synthetic", "tokenFile": str(token)}]})
    a.faults.append({"what": "the Git host", "how": "OnlyTheHostIsReplaced answers for the remote"})
    run = run_program(a, "printed", PRINTS.decode(), "succeeded")
    folder, trouble, looks = a.out / "browser", [], []
    views = sizes(a, folder)
    dialog = '[data-testid="git-commit-dialog"]'
    try:
        for (prefix, mode), view in views.items():
            look = Look(a, view, prefix, mode, trouble)
            looks.append(look)
            hands, page = look.hands, look.page

            def edit():
                look.login("requester")
                hands.press("editor", '[data-testid="header-tab-editor"]', 'label:has-text("실행 번호") input')
                hands.press("Run number", 'label:has-text("실행 번호") input', typed=run)
                hands.press("open files", 'button:has-text("현재 차수의 파일 열기")', BUFFER)
                page.wait_for_timeout(800)
                hands.press("choose the file", 'button:has(> span:text-is("run_demo.py"))')
                hands.picture("editor")
                look.left("file list", 'button:has(> span:text-is("run_demo.py"))', (40, 20))
                look.left("code", BUFFER, (100, 40))
                hands.press("write in the file", BUFFER, typed=f"print('{look.name}')\nprint('second line')\n")
                look.left("code while writing", BUFFER, (100, 40))
                hands.picture("editor-written")
                hands.press("compare", 'button:has-text("변경 비교")')
                page.wait_for_timeout(400)
                hands.picture("editor-compare")
                hands.press("back to the code", 'button:text-is("코드 편집")', BUFFER)
                hands.press("save", '[data-testid="editor-save-btn"]', '[data-testid="editor-save-success-notice"]')
                look.left("save notice", '[data-testid="editor-save-success-notice"]', (100, 20))
                look.left("code after saving", BUFFER, (100, 40))
                hands.picture("editor-saved")

            def propose():
                hands.press("Git proposal", '[data-testid="git-propose"]', dialog)
                hands.picture("git-dialog")
                hands.press("close the proposal", dialog + ' form button:has-text("취소")', gone=dialog)
                hands.press("Git proposal again", '[data-testid="git-propose"]', dialog)
                hands.press("repository alias", '[data-testid="git-remote-alias-input"]', typed="sample")
                hands.press("base commit", '[data-testid="commit-base-input"]', typed=OnlyTheHostIsReplaced.base)
                look.reach("upper cancel", dialog + ' button:has-text("취소")')
                hands.press("send the proposal", '[data-testid="commit-submit-btn"]', '[data-testid="git-id"]', gone=dialog)
                hands.picture("git-proposed")
                return page.get_by_test_id("git-id").inner_text()
            look.part("editor", edit)
            operation = look.part("git proposal", propose)
            if not operation:
                continue

            def vote(actor):
                look.login(actor)
                hands.press(actor + " editor", '[data-testid="header-tab-editor"]', 'label:has-text("Git 제안 번호") input')
                hands.press(actor + " proposal number", 'label:has-text("Git 제안 번호") input', typed=operation)
                hands.press(actor + " open proposal", 'button:has-text("Git 제안 열기")', '[data-testid="git-id"]')
                look.reach(actor + " reject", 'button:has-text("Git 제안 거절")')
                hands.press(actor + " approve", 'button:has-text("Git 제안 승인")')
                page.get_by_text("승인 1/2" if actor == "approver1" else "승인 2/2").wait_for()
                hands.picture("git-" + actor)

            def apply():
                look.login("requester")
                hands.press("editor to apply", '[data-testid="header-tab-editor"]', 'label:has-text("Git 제안 번호") input')
                hands.press("number to apply", 'label:has-text("Git 제안 번호") input', typed=operation)
                hands.press("open to apply", 'button:has-text("Git 제안 열기")', '[data-testid="git-id"]')
                OnlyTheHostIsReplaced.published.clear()  # the stand-in answers for one publication at a time
                hands.press("apply", 'button:has-text("Git 제안 적용")')
                page.wait_for_timeout(3000)
                look.note("after applying", page.get_by_test_id("workspace-git-operation").inner_text()[-500:])
                page.get_by_test_id("git-result").wait_for()
                hands.picture("git-applied")
            for actor in ("approver1", "approver2"):
                look.part("git " + actor, lambda: vote(actor))
            look.part("git apply", apply)
    finally:
        finish(a, views, folder, trouble, looks)
    assert not trouble, json.dumps(trouble, ensure_ascii=False)


@installed
def test_approve_and_cancel(a):
    folder, trouble, looks = a.out / "browser", [], []
    views = sizes(a, folder)
    try:
        for (prefix, mode), view in views.items():
            look = Look(a, view, prefix, mode, trouble)
            looks.append(look)
            hands, page = look.hands, look.page
            run, wanted = asked(a, look.name, "import time\nprint('started', flush=True)\ntime.sleep(110)\n")

            def vote(actor, label):
                look.login(actor)
                hands.press(actor + " approvals", '[data-testid="header-tab-approvals"]', f'[data-testid="approval-item-{wanted}"]')
                hands.press(actor + " request", f'[data-testid="approval-item-{wanted}"]', '[data-testid="approval-reject-button"]')
                hands.picture(actor + "-request")
                look.left(actor + " time left", '[data-testid="approval-progress"]', (40, 15))
                hands.press(actor + " reject", '[data-testid="approval-reject-button"]', '[role="dialog"]')
                hands.picture(actor + "-reject-dialog")
                look.reach(actor + " confirm rejecting", '[role="dialog"] button:has-text("반려 확인")')
                hands.press(actor + " do not reject", '[role="dialog"] button:has-text("취소")', gone='[role="dialog"]')
                hands.press(actor + " approve", f'button:text-is("{label}")')
                a.until(lambda: len(a.query("SELECT 1 FROM inv.approval_votes WHERE approval_id=%s", wanted))
                        == (1 if actor == "approver1" else 2), 20) if look.votes else page.wait_for_timeout(2500)
                hands.picture(actor + "-approved")
            look.votes = bool(a.query("SELECT to_regclass('inv.approval_votes')")[0][0])
            for actor, label in (("approver1", "승인 확정"), ("approver2", "2차 최종 승인 확정")):
                look.part("approval " + actor, lambda: vote(actor, label))

            def started():
                wide = a.pages["requester"]
                wide.get_by_role("button", name="승인 상태 다시 확인", exact=True).click()
                wide.get_by_test_id("studio-start-enqueue-button").click()
                a.until(lambda: a.api("requester", "GET", f"{a.base}/runs/{run}", status=200).json()["state"] == "running", 60)
                return True
            if not look.part("start", started):
                continue

            def cancel():
                look.login("requester")
                box = '[role="dialog"]'
                hands.press("Runs", '[data-testid="header-tab-runs"]', f'[data-testid="run-select-btn-{run}"]')
                hands.press("open the Run", f'[data-testid="run-select-btn-{run}"]', '[data-testid="run-detail-status-badge"]')
                hands.press("cancel the Run", 'button:has-text("⛔ Run 취소 (S04)")', box)
                hands.picture("cancel-dialog")
                hands.press("do not cancel", box + ' button:has-text("닫기")', gone=box)
                hands.press("cancel the Run again", 'button:has-text("⛔ Run 취소 (S04)")', box)
                hands.press("confirm cancelling", box + ' button:has-text("즉시 취소 실행")', gone=box)
                page.get_by_test_id("run-action-success-notice").wait_for()
                look.left("cancel notice", '[data-testid="run-action-success-notice"]', (100, 20))
                hands.picture("cancelled")
                a.until(lambda: a.api("requester", "GET", f"{a.base}/runs/{run}", status=200).json()["state"] == "cancelled", 60)
                page.get_by_text("정지 확인됨").first.wait_for(timeout=40_000)
                hands.press("evidence of the cancelled Run", 'button:has-text("불변 증거 열람")', 'button:has-text("이전으로 돌아가기")')
                page.wait_for_timeout(1500)
                badge = page.get_by_test_id("evidence-stop-confirmation")
                look.note("evidence says", badge.inner_text() if badge.count() else None)
                hands.picture("cancelled-evidence")
            look.part("cancel", cancel)
            a.until(lambda: a.api("requester", "GET", f"{a.base}/runs/{run}", status=200).json()["state"]
                    in ("cancelled", "succeeded", "failed"), 130)
            a.page.wait_for_timeout(3000)  # the Node gives its slot back
    finally:
        finish(a, views, folder, trouble, looks)
    assert not trouble, json.dumps(trouble, ensure_ascii=False)


def until_the_login_ends(a, looks, editing):
    """Every window waits for the real end of its own login. The warning comes one minute before it."""
    for look in looks:
        def warned():
            page = look.page
            page.get_by_test_id("session-expiring").wait_for(timeout=max(1, 262 - time.monotonic() + look.since) * 1000)
            look.note("warning after seconds", round(time.monotonic() - look.since))
            look.note("warning says", page.get_by_test_id("session-expiring").inner_text())
            # Where the person is writing at that moment, without scrolling anything.
            at = page.get_by_test_id("session-expiring").evaluate(LEFT)
            look.note("warning while writing", at)
            look.hands.picture("warning-while-writing")
            if at["visible"][1] < 10:
                look.trouble.append([look.name, "warning", "not on the screen where the person is writing", at])
        look.part("warning", warned)
    for look in looks:
        def ended():
            page = look.page
            page.locator(LOGIN).wait_for(timeout=max(1, 325 - time.monotonic() + look.since) * 1000)
            look.note("ended after seconds", round(time.monotonic() - look.since))
            look.note("login page says", page.locator("main").inner_text())
            look.hands.picture("login-ended")
            page.get_by_text("이 탭에 저장 전 편집이 남아 있습니다.").wait_for(timeout=3000)
            look.reach("discard the kept edit", 'button:has-text("저장 전 편집 버리기")')
            look.hands.press("sign in again", LOGIN, OUT)
            look.since = time.monotonic()
            look.hands.picture("signed-in-again")
            return True
        look.back = look.part("sign in again", ended)


@installed
def test_expiry_in_studio(a):
    folder, trouble = a.out / "browser", []
    views = sizes(a, folder, normal=True)
    looks = [Look(a, view, prefix, mode, trouble) for (prefix, mode), view in views.items()]
    step = lambda text: f'button:has-text("{text}")'
    chosen = '[aria-label="워크스페이스 work-journey-01 선택"]'
    code = "textarea[aria-label='scripts/kept.py']"
    try:
        for look in looks:
            page = look.page
            look.named_issuer()
            look.login("requester")
            look.view.normal()
            page.get_by_test_id("header-tab-studio").click()
            page.locator(chosen).click()
            page.locator(step("다음: 자원 배치 & 노드 검토")).click()
            page.locator(step("다음: 코드 편집 & 실행 설정")).click()
            page.get_by_test_id("studio-new-file-path").fill("scripts/kept.py")
            page.get_by_role("button", name="파일 만들기", exact=True).click()
            page.get_by_test_id("studio-run-objective-input").fill("목표 " + look.name)
            look.text = f"print('{look.name}')\n"
            page.locator(code).fill(look.text)
            look.view.zoom()
            page.locator(code).evaluate("el => { el.focus(); el.scrollIntoView({block: 'center', behavior: 'instant'}); }")
        until_the_login_ends(a, looks, code)
        for look in looks:
            def restored():
                page, hands = look.page, look.hands
                hands.press("Studio", '[data-testid="header-tab-studio"]')
                if not page.locator(chosen).count():
                    hands.press("first step", '[data-testid="studio-stepper-step-1"]', chosen)
                hands.press("workspace", chosen)
                hands.press("to step 2", step("다음: 자원 배치 & 노드 검토"), step("다음: 코드 편집 & 실행 설정"))
                hands.press("to step 3", step("다음: 코드 편집 & 실행 설정"), code)
                notice = page.get_by_test_id("studio-restored")
                notice.wait_for()
                look.note("restored says", notice.inner_text())
                kept = [page.locator(code).input_value(), page.get_by_test_id("studio-run-objective-input").input_value()]
                look.note("kept", kept)
                if kept != [look.text, "목표 " + look.name]:
                    trouble.append([look.name, "restored", "not what was written", kept])
                hands.picture("restored")
                look.left("restored code", code, (100, 40))
                hands.press("discard the restored edit", step("복원한 편집 버리기"), gone='[data-testid="studio-restored"]')
                if page.locator(code).count():
                    trouble.append([look.name, "discard", "the file is still there"])
                hands.picture("discarded")
            if look.back:
                look.part("restored", restored)
    finally:
        finish(a, views, folder, trouble, looks)
    assert not trouble, json.dumps(trouble, ensure_ascii=False)


@installed
def test_expiry_in_editor(a):
    run = run_program(a, "printed", PRINTS.decode(), "succeeded")
    folder, trouble = a.out / "browser", []
    views = sizes(a, folder, normal=True)
    looks = [Look(a, view, prefix, mode, trouble) for (prefix, mode), view in views.items()]
    number, checkout = 'label:has-text("실행 번호") input', 'label:has-text("체크아웃 번호") input'
    try:
        for look in looks:
            page = look.page
            look.named_issuer()
            look.login("requester")
            look.view.normal()
            page.get_by_test_id("header-tab-editor").click()
            page.locator(number).fill(run)
            page.get_by_role("button", name="현재 차수의 파일 열기").click()
            page.locator(BUFFER).wait_for()
            page.locator('button:has(> span:text-is("run_demo.py"))').first.click()
            look.text = f"print('{look.name}')\n"
            page.locator(BUFFER).fill(look.text)
            look.checkout = page.locator(checkout).input_value()
            look.view.zoom()
            page.locator(BUFFER).evaluate("el => { el.focus(); el.scrollIntoView({block: 'center', behavior: 'instant'}); }")
        until_the_login_ends(a, looks, BUFFER)
        # Those who discard come first: a saved file is a changed file for everyone after.
        for look in sorted(looks, key=lambda look: look.mode != "keyboard"):
            def restored():
                page, hands = look.page, look.hands
                hands.press("editor", '[data-testid="header-tab-editor"]', number)
                hands.press("Run number", number, typed=run)
                hands.press("checkout number", checkout, typed=look.checkout)
                hands.press("open the checkout", 'button:has-text("체크아웃 열기")', BUFFER)
                page.wait_for_timeout(1500)
                notice = page.get_by_test_id("editor-save-success-notice")
                look.note("restored says", notice.inner_text() if notice.count() else None)
                hands.press("choose the file", 'button:has(> span:has-text("run_demo.py"))')
                look.note("kept", page.locator(BUFFER).input_value())
                if page.locator(BUFFER).input_value() != look.text:
                    trouble.append([look.name, "restored", "not what was written", page.locator(BUFFER).input_value()])
                hands.picture("restored")
                look.left("restored code", BUFFER, (100, 40))
                conflict = page.get_by_test_id("editor-conflict")
                if look.mode == "keyboard":
                    hands.press("discard the restored edit", 'button:has-text("이 파일의 복원한 편집 버리기")', gone='button:has-text("이 파일의 복원한 편집 버리기")')
                    look.note("after discarding", page.locator(BUFFER).input_value())
                    hands.picture("discarded")
                    return
                if conflict.count():  # someone saved the same file first
                    look.note("conflict says", conflict.inner_text())
                    hands.picture("conflict")
                    look.reach("discard mine", '[data-testid="conflict-discard"]')
                    hands.press("compare with the server", 'button:has-text("서버 내용과 비교")')
                    page.wait_for_timeout(400)
                    hands.picture("conflict-compare")
                    hands.press("keep mine", '[data-testid="conflict-keep-mine"]', gone='[data-testid="editor-conflict"]')
                hands.press("save the restored edit", '[data-testid="editor-save-btn"]')
                page.get_by_text("커널 체크아웃 파일 저장 완료").wait_for()
                hands.picture("saved")
            if look.back:
                look.part("restored", restored)
    finally:
        finish(a, views, folder, trouble, looks)
    assert not trouble, json.dumps(trouble, ensure_ascii=False)
