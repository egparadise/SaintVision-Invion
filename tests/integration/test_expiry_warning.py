"""The warning one minute before the login ends, and what becomes of unsaved edits after it.

The two expiry tests wait for the real end of real (synthetic) logins at 400%, at 390 pixels and in an ordinary window.
The warning has to be on the screen where the person is writing, and the edits come back after signing in again.
The third one sends the browser's own event for the warning, so that every page can be looked at while it is there:
no control may be covered, wherever the page is scrolled. The last one is the conflict of two people's saves, which
only some of the windows of the expiry test meet.
"""

import base64
import json
import re
import shutil
import time
from urllib.parse import urlsplit

from fresh_install import run_program
from test_card25_records import installed, pytestmark  # noqa: F401
from test_run_detail_browser import PRINTS
from test_zoom_reflow import POINT, SEEN, SURVEY, Hands, magnified, narrow

LOGIN = 'button:has-text("조직 계정으로 로그인")'
OUT = 'button:has-text("로그아웃")'
BUFFER = '[data-testid="workspace-buffer"]'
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


WARNING = '[data-testid="session-expiring"]'
# Counts how often the warning is put on the page; a screen reader says it each time.
COUNT = """() => { window.__said = 0; new MutationObserver(all => all.forEach(one => one.addedNodes.forEach(node => {
  if (node.matches?.('[data-testid="session-expiring"]') || node.querySelector?.('[data-testid="session-expiring"]')) window.__said += 1;
}))).observe(document.body, {childList: true, subtree: true}); }"""
# The whole warning is on the screen, and nothing lies over it, at the top, the middle and the end of the page.
STANDS = """() => { const bar = document.querySelector('[data-testid="session-expiring"]'), wrong = [];
  for (const part of [0, .5, 1]) { scrollTo(0, part * document.documentElement.scrollHeight); const r = bar.getBoundingClientRect();
    const hit = document.elementFromPoint(r.left + r.width / 2, r.top + r.height / 2);
    if (r.top < -1 || r.bottom > innerHeight + 1 || hit !== bar) wrong.push([part, r.top, r.bottom, hit?.tagName]); }
  return wrong; }"""
# The focused control is seen and starts below the warning, unless it is taller than what is left.
BELOW = """() => { const el = document.activeElement, bar = document.querySelector('[data-testid="session-expiring"]').getBoundingClientRect().bottom;
  if (!el || el === document.body) return null; const r = el.getBoundingClientRect();
  return {name: el.dataset.testid || el.getAttribute('aria-label') || el.innerText?.slice(0, 40), seen: (""" + SEEN + """)(el),
    under: r.top < bar - 1 && r.height < innerHeight - bar}; }"""


@installed
def test_warning_covers_nothing(a):
    folder, trouble, looks = a.out / "browser", [], []
    views = sizes(a, folder, normal=True)
    try:
        for (prefix, mode), view in views.items():
            look = Look(a, view, prefix, mode, trouble)
            looks.append(look)
            page, hands = look.page, look.hands
            look.login("requester")
            page.evaluate(COUNT)
            page.get_by_test_id("header-tab-studio").evaluate("el => { el.click(); el.focus(); }")
            page.wait_for_timeout(1000)
            page.evaluate("() => { scrollTo(0, document.documentElement.scrollHeight); window.dispatchEvent(new Event('session-expiring')); }")
            page.locator(WARNING).wait_for()
            page.wait_for_timeout(300)
            if page.evaluate("document.activeElement?.dataset.testid") != "header-tab-studio":
                trouble.append([look.name, "the warning took the focus"])
            hands.picture("warning-at-the-end")
            emergency = '[data-testid="emergency-kill-switch-toggle-btn"]'

            def stands(name, surveyed=True):
                page.wait_for_timeout(900)
                wrong = page.evaluate(STANDS)
                found = page.evaluate(SURVEY) if surveyed else {"controls": 0, "unreachable": []}
                look.note(name, {"controls": found["controls"], "unreachable": found["unreachable"], "warning": wrong})
                trouble.extend([look.name, name, "covered", *each] for each in found["unreachable"])
                if wrong:
                    trouble.append([look.name, name, "the warning is not seen", wrong])

            def pages():
                for tab in page.locator('[data-testid^="header-tab-"]').evaluate_all("els => els.map(el => el.dataset.testid)"):
                    page.get_by_test_id(tab).evaluate("el => el.click()")
                    stands(tab)

            def emergency_stop():
                hands.press("security page", '[data-testid="header-tab-admin"]', emergency)
                hands.press("emergency stop", emergency, '[role="dialog"]')
                hands.picture("emergency-stop")
                stands("emergency stop dialog")
                hands.press("do not stop", '[role="dialog"] button:has-text("취소")', gone='[role="dialog"]')

            def keys():
                """Backwards through the page, where what gets the focus comes in from above."""
                page.evaluate("() => scrollTo(0, document.documentElement.scrollHeight)")
                page.locator("main button:visible:enabled").last.focus()
                for _ in range(60):
                    page.keyboard.press("Shift+Tab")
                    at = page.evaluate(BELOW)
                    if at and (at["under"] or not at["seen"]):
                        trouble.append([look.name, "focus under the warning", at])

            def dialogs():
                for name, tab, button in (("new project", "header-tab-dashboard", 'button:has-text("+ 새 프로젝트")'),
                                          ("new workspace", "header-tab-workspaces", 'button:has-text("+ 새 Workspace 생성")')):
                    page.get_by_test_id(tab).evaluate("el => el.click()")
                    page.locator(button).first.evaluate("el => el.click()")
                    page.locator('[role="dialog"]').wait_for()
                    stands(name)
                    page.locator('[role="dialog"] button:has-text("취소")').first.evaluate("el => el.click()")
                    page.locator('[role="dialog"]').wait_for(state="detached")

            def desktop():
                page.locator('button[aria-label="Web Desktop으로 전환"]').evaluate("el => el.click()")
                shell = page.get_by_test_id("desktop-shell-container")
                shell.wait_for()
                stands("web desktop", surveyed=False)
                edge = [shell.bounding_box()["y"], page.locator(WARNING).bounding_box()["height"]]
                if not -0.1 <= edge[0] - edge[1] <= 1.1:
                    trouble.append([look.name, "web desktop", "does not start where the warning ends", edge])
                hands.picture("web-desktop")

            look.part("emergency stop", emergency_stop)
            if mode == "keyboard":
                look.part("keys", keys)
            else:
                look.part("pages", pages)
                look.part("dialogs", dialogs)
            look.part("web desktop", desktop)
            said = page.evaluate("window.__said")
            look.note("said", said)
            if said != 1:
                trouble.append([look.name, "said more than once", said])
    finally:
        finish(a, views, folder, trouble, looks)
    assert not trouble, json.dumps(trouble[:40], ensure_ascii=False)


@installed
def test_save_conflict(a):
    """Someone else saves the same file first: the save is refused. Keep mine, and the next time take theirs."""
    run = run_program(a, "printed", PRINTS.decode(), "succeeded")
    folder, trouble, looks = a.out / "browser", [], []
    views = sizes(a, folder)
    row = 'button:has(> span:has-text("run_demo.py"))'
    conflict, save = '[data-testid="editor-conflict"]', '[data-testid="editor-save-btn"]'
    try:
        # The other person: an ordinary window on the same checkout.
        other = a.login("requester")

        def files(method):
            return lambda r: r.request.method == method and urlsplit(r.url).path.endswith("/files") and "/checkouts/" in r.url

        def opened(page, checkout=None):
            """Opens the checkout. Until the server answers, the screen keeps the text it had, and it never reads again
            by itself; so this waits for the answer to this very press and for the screen to show that answer."""
            page.get_by_test_id("header-tab-editor").click()
            page.locator('label:has-text("실행 번호") input').fill(run)
            if checkout:
                page.locator('label:has-text("체크아웃 번호") input').fill(checkout)
            with page.expect_response(files("GET")) as answer:
                page.get_by_role("button", name="체크아웃 열기" if checkout else "현재 차수의 파일 열기").click()
            assert answer.value.ok, answer.value.status
            page.get_by_text(answer.value.json()["sha256"], exact=True).wait_for()
            page.locator(BUFFER).wait_for()
            page.locator(row).first.click()
            return page.locator('label:has-text("체크아웃 번호") input').input_value(), urlsplit(answer.value.url).path

        checkout, path = opened(other)

        def agree(look, name, wanted, page):
            """What was chosen is what the server has, asked without any screen, and what this screen shows."""
            view = a.api("requester", "GET", path, status=200).json()
            stored = [base64.b64decode(f["dataBase64"]).decode() for f in view["snapshot"]["files"] if f["path"].endswith("run_demo.py")]
            shown = page.locator(BUFFER).input_value()
            look.note(name + " in the end", {"revision": view["revision"], "server": stored, "screen": shown})
            if stored != [wanted]:
                trouble.append([look.name, name, "not what the server has", stored])
            if shown != wanted:
                trouble.append([look.name, name, "not what the screen shows", shown])

        for (prefix, mode), view in views.items():
            look = Look(a, view, prefix, mode, trouble)
            looks.append(look)
            page, hands = look.page, look.hands

            def both(name, theirs, mine):
                """Mine is being written when theirs is saved."""
                look.view.normal()
                opened(page, checkout)
                opened(other, checkout)
                page.locator(BUFFER).fill(mine)
                look.view.zoom()
                other.locator(BUFFER).fill(theirs)
                with other.expect_response(files("POST")) as answer:
                    other.locator(save).click()
                assert answer.value.ok, answer.value.status
                refused = '[data-testid="editor-save-error-banner"]'
                hands.press(name + ": save", save, refused)
                look.note(name + " refusal says", page.locator(refused).inner_text())
                # The refusal asks the person to open the checkout again, and there the conflict is shown.
                hands.press(name + ": open again", 'button:has-text("체크아웃 열기")', conflict)
                look.note(name + " conflict says", page.locator(conflict).inner_text())
                hands.picture(name.replace(" ", "-") + "-conflict")

            def conflicts():
                look.login("requester")
                mine, theirs = f"print('mine {look.name}')\n", f"print('theirs {look.name}')\n"
                both("keep mine", theirs, mine)
                hands.press("compare with the server", 'button:has-text("서버 내용과 비교")')
                page.wait_for_timeout(400)
                hands.picture("conflict-compare")
                hands.press("keep mine", '[data-testid="conflict-keep-mine"]', gone=conflict)
                if page.locator(BUFFER).count():
                    look.note("kept", page.locator(BUFFER).input_value())
                with page.expect_response(files("POST")) as answer:
                    hands.press("save mine", save)
                assert answer.value.ok, answer.value.status
                page.get_by_text("커널 체크아웃 파일 저장 완료").wait_for()
                opened(other, checkout)
                agree(look, "keep mine", mine, other)
                hands.press("back to the code", 'button:has-text("코드 편집")', BUFFER)
                both("take theirs", theirs + "# again\n", mine + "# again\n")
                hands.press("take theirs", '[data-testid="conflict-discard"]', gone=conflict)
                agree(look, "take theirs", theirs + "# again\n", page)
                hands.picture("theirs-taken")
            look.part("conflicts", conflicts)
    finally:
        finish(a, views, folder, trouble, looks)
    assert not trouble, json.dumps(trouble[:40], ensure_ascii=False)
