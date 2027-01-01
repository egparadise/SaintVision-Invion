"""The portal in a 1280 by 1024 window magnified to 400%, and at 390 pixels: can every main button be pressed?

The zoom is Chromium's own (chrome.tabs.setZoom from a small extension), not a narrow viewport. Each step is
done once with the mouse and once with the keyboard. A step that cannot be done that way is noted and then
made by script, so that a failing run still shows all of them; the verdict comes at the end.
"""

import base64
import json
import shutil
import time
from types import SimpleNamespace

from fresh_install import open_run, run_program
from test_card25_records import installed, pytestmark  # noqa: F401
from test_run_detail_browser import PRINTS

TABS = ("timeline", "logs", "artifacts", "explain", "shards", "attempts", "seal")

# Where a person can put the pointer on this element, scrolling the page in the ways they can.
POINT = """el => {
  const say = e => e ? e.tagName.toLowerCase() + (e.dataset?.testid ? '#' + e.dataset.testid : '') +
    (e.className && typeof e.className === 'string' ? '.' + e.className.split(' ')[0] : '') : 'nothing';
  let covered = null;
  for (const block of ['nearest', 'center', 'start', 'end']) {
    el.scrollIntoView({block, inline: 'center', behavior: 'instant'});
    const r = el.getBoundingClientRect(), w = document.documentElement.clientWidth, h = innerHeight;
    const left = Math.max(r.left, 0), right = Math.min(r.right, w), top = Math.max(r.top, 0), bottom = Math.min(r.bottom, h);
    if (right - left < 2 || bottom - top < 2) { covered = covered || 'outside the window'; continue; }
    for (const [fx, fy] of [[.5, .5], [.15, .5], [.85, .5], [.5, .15], [.5, .85]]) {
      const x = left + (right - left) * fx, y = top + (bottom - top) * fy, hit = document.elementFromPoint(x, y);
      if (hit && (el === hit || el.contains(hit) || hit.closest('label')?.contains(el))) return {x, y, covered: null};
      covered = say(hit?.closest('header, nav, [role=dialog], [data-testid]') || hit);
    }
  }
  return {x: null, y: null, covered};
}"""
# Whether the element that has the focus can be seen, without scrolling for it.
SEEN = """el => {
  const r = el.getBoundingClientRect(), w = document.documentElement.clientWidth, h = innerHeight;
  const left = Math.max(r.left, 0), right = Math.min(r.right, w), top = Math.max(r.top, 0), bottom = Math.min(r.bottom, h);
  if (right - left < 2 || bottom - top < 2) return false;
  return [[.5, .5], [.1, .5], [.9, .5], [.5, .1], [.5, .9]].some(([fx, fy]) => {
    const hit = document.elementFromPoint(left + (right - left) * fx, top + (bottom - top) * fy);
    return !!hit && (el === hit || el.contains(hit));
  });
}"""
SIZE = """() => ({window: [outerWidth, outerHeight], screen: [document.documentElement.clientWidth, innerHeight],
  pixelRatio: devicePixelRatio, wider: document.documentElement.scrollWidth - document.documentElement.clientWidth,
  header: Math.round(document.querySelector('header')?.getBoundingClientRect().height ?? 0)})"""
FURTHEST = """() => [...document.querySelectorAll('body *')].map(el => [el.getBoundingClientRect().right + scrollX, el])
  .sort((a, b) => b[0] - a[0]).slice(0, 4).map(([right, el]) => [right, el.tagName, el.dataset.testid || el.innerText?.slice(0, 40)])"""
# What makes the page itself wider than the screen: the innermost parts past the right edge that no box of their
# own scrolls. Whether each belongs to a table is noted, since WCAG 1.4.10 lets a table need both directions.
PAST_THE_EDGE = """() => { const w = document.documentElement.clientWidth;
  const held = el => { for (let box = el.parentElement; box && box !== document.body; box = box.parentElement)
    if (getComputedStyle(box).overflowX !== 'visible') return true; return false; };
  const past = [...document.querySelectorAll('body *')].filter(el => { const r = el.getBoundingClientRect();
    return r.width > 0 && r.height > 0 && r.right + scrollX > w + 1 && getComputedStyle(el).position !== 'fixed' && !held(el); });
  const path = el => { const names = []; for (let box = el; box && names.length < 5; box = box.parentElement)
    names.push(box.tagName.toLowerCase() + (box.dataset.testid ? '#' + box.dataset.testid : '') +
      '{' + [getComputedStyle(box).display, getComputedStyle(box).flexWrap, box.style.minWidth || box.style.gridTemplateColumns || box.style.width].join(' ') + '}'); return names.join(' < '); };
  return past.filter(el => !past.some(other => other !== el && el.contains(other))).slice(0, 25)
    .map(el => ({right: Math.round(el.getBoundingClientRect().right + scrollX), table: !!el.closest('table, [role=table], [role=grid], pre, svg, canvas'),
      text: (el.innerText || el.placeholder || '').trim().slice(0, 50), path: path(el)})); }"""
# Every control on the screen that cannot be reached with the pointer, and text squeezed to a letter a line.
SURVEY = "() => { const point = " + POINT + """;
  const shown = el => { const r = el.getBoundingClientRect(), s = getComputedStyle(el);
    return r.width > 1 && r.height > 1 && s.visibility !== 'hidden' && !el.closest('[aria-hidden=true], [inert]'); };
  const name = el => (el.dataset.testid || el.getAttribute('aria-label') || el.innerText || el.placeholder || el.tagName).trim().slice(0, 60);
  // While a dialog or menu is open, only what is in it is meant to be reached.
  const layer = [...document.querySelectorAll('[role=dialog]')].filter(shown).at(-1);
  const within = layer?.matches('[aria-modal=true]') || layer?.id === 'desktop-start-menu-dropdown' ? layer : document;
  const controls = [...within.querySelectorAll('button, a[href], input, select, textarea, [role=button], [role=tab]')]
    .filter(el => shown(el) && !el.disabled).slice(0, 250);
  const unreachable = controls.map(el => [name(el), point(el).covered]).filter(([, covered]) => covered);
  const squeezed = [...document.querySelectorAll('main *, [role=dialog] *')].filter(el => shown(el) && !el.children.length &&
    el.innerText?.trim().length >= 6).map(el => { const range = document.createRange(); range.selectNodeContents(el);
      const lines = new Set([...range.getClientRects()].map(r => Math.round(r.top))).size;
      return [el.innerText.trim().slice(0, 40), el.innerText.trim().length / lines]; }).filter(([, each]) => each < 2).slice(0, 20);
  // Tables wider than the box that scrolls them: allowed, and named.
  const wideTables = [...document.querySelectorAll('main table')].filter(shown).map(el => [el.querySelector('th')?.innerText || '', el.scrollWidth,
    el.parentElement.clientWidth]).filter(([, wide, box]) => wide > box);
  scrollTo(0, 0);
  return {controls: controls.length, unreachable, squeezed, wideTables}; }"""

# Where the icons, windows and title bars of the Web Desktop are, now and without the portal's rules for a narrow
# window. Those rules are for the portal only, so the two must be the same.
DESKTOP = """() => {
  const box = el => { const r = el.getBoundingClientRect(); return [r.x, r.y, r.width, r.height].map(v => Math.round(v * 10) / 10); };
  const measure = () => ({
    icons: [...document.querySelectorAll('[data-testid=desktop-shortcuts-grid] > *')].map(el => [el.innerText.trim(), ...box(el)]),
    windows: [...document.querySelectorAll('[role=dialog][aria-labelledby^=window-title-]')].map(el =>
      [document.getElementById(el.getAttribute('aria-labelledby')).innerText.trim(), box(el), [...el.firstElementChild.querySelectorAll('*')].map(box),
       box(el.firstElementChild)])});
  const now = measure(), removed = [];
  for (const sheet of document.styleSheets) for (const rule of sheet.cssRules)
    if (rule instanceof CSSMediaRule && rule.conditionText.includes('640px'))
      for (let i = rule.cssRules.length - 1; i >= 0; i--) if (/\\bmain\\b/.test(rule.cssRules[i].selectorText)) {
        removed.push(rule.cssRules[i].selectorText); rule.deleteRule(i); }
  return {now, without: measure(), removed, columns: new Set(now.icons.map(each => each[1])).size}; }"""


def magnified(a, folder, zoom):
    """A real browser window of 1280 by 1024 whose page is magnified by the browser itself."""
    extension = folder / "zoom-extension"
    extension.mkdir()
    (extension / "manifest.json").write_text(json.dumps({
        "manifest_version": 3, "name": "zoom", "version": "1", "background": {"service_worker": "worker.js"}}))
    (extension / "worker.js").write_text("self.ready = true;")
    context = a.page.context.browser.browser_type.launch_persistent_context(
        str(folder / "profile"), channel="chromium", headless=True, no_viewport=True, accept_downloads=True,
        args=[f"--disable-extensions-except={extension}", f"--load-extension={extension}", "--window-size=1280,1024"])
    worker = context.service_workers[0] if context.service_workers else context.wait_for_event("serviceworker")
    page = context.pages[0]

    def set_zoom(factor):
        worker.evaluate("""async factor => { for (const tab of await chrome.tabs.query({active: true}))
            await chrome.tabs.setZoom(tab.id, factor); }""", factor)
        page.wait_for_function("factor => Math.abs(devicePixelRatio - factor) < 0.01", arg=factor)
    return SimpleNamespace(page=page, context=context, zoom=lambda: set_zoom(zoom), normal=lambda: set_zoom(1))


def narrow(a, width, height):
    context = a.page.context.browser.new_context(viewport={"width": 1280, "height": 980}, accept_downloads=True)
    page = context.new_page()
    return SimpleNamespace(page=page, context=context,
                           zoom=lambda: page.set_viewport_size({"width": width, "height": height}),
                           normal=lambda: page.set_viewport_size({"width": 1280, "height": 980}))


class Hands:
    """Presses one control after the other, with the mouse or with the keyboard, and notes what stood in the way."""

    def __init__(self, a, view, mode, prefix):
        self.a, self.page, self.mode, self.prefix = a, view.page, mode, prefix
        self.steps = a.seen.setdefault(f"{prefix} {mode}", {})
        self.failed = []

    def picture(self, name):
        # Playwright's own screenshot cuts a magnified page at the wrong place.
        session = self.page.context.new_cdp_session(self.page)
        raw = session.send("Page.captureScreenshot", {"format": "png"})["data"]
        session.detach()
        (self.a.out / "screenshots" / f"{self.prefix}-{self.mode}-{name}.png").write_bytes(base64.b64decode(raw))

    def press(self, name, selector, then=None, gone=None, typed=None, leaves=False):
        page = self.page
        target = page.locator(selector).first
        target.wait_for(state="attached")
        page.wait_for_function("el => !el.disabled", arg=target.element_handle(), timeout=20_000)
        target.evaluate("el => { window.__pressed = false; el.addEventListener('click', () => { window.__pressed = true; }, {once: true, capture: true}); }")
        # Answers that are still arriving move the page; a person presses what has come to rest.
        rest = None
        for _ in range(20):
            now = target.evaluate("el => { const r = el.getBoundingClientRect(); return [r.x + scrollX, r.y + scrollY, document.body.scrollHeight]; }")
            if now == rest:
                break
            rest = now
            page.wait_for_timeout(250)
        step = self.steps[name] = {}
        if self.mode == "mouse":
            at = target.evaluate(POINT)
            step["covered"] = at["covered"]
            if at["covered"] is None:
                page.mouse.move(at["x"], at["y"])
                page.mouse.click(at["x"], at["y"])
            done = at["covered"] is None and (leaves or page.evaluate("window.__pressed"))
        else:
            handle = target.element_handle()
            for count in range(400):
                if handle.evaluate("el => document.activeElement === el"):
                    break
                page.keyboard.press("Tab")
            step["tabs"] = count
            step["focused"] = handle.evaluate("el => document.activeElement === el")
            step["focusSeen"] = step["focused"] and handle.evaluate(SEEN)
            done = step["focused"] and step["focusSeen"]
            if step["focused"] and typed is None:
                page.keyboard.press("Enter")
                done = done and (leaves or page.evaluate("window.__pressed"))
        if done and leaves:  # the page itself is replaced, so what follows is the only sign of the press
            try:
                page.locator(then).first.wait_for(state="attached", timeout=10_000)
            except Exception:
                done = False
        step["done"] = bool(done)
        if not done:
            self.failed.append([self.prefix, self.mode, name, step.copy()])
            self.picture("blocked-" + name.replace(" ", "-"))
            if leaves or not page.evaluate("window.__pressed"):
                target.evaluate("el => { el.focus(); el.click(); }")
        if typed is not None:
            page.keyboard.press("Control+A")
            page.keyboard.type(typed)
        if then:
            page.locator(then).first.wait_for(state="attached")
        if gone:
            page.locator(gone).first.wait_for(state="detached")


def approved(a, operation):
    """Two other people agree to the emergency stop, or to its end, through the API."""
    def control(actor, path, body=None):
        return a.api(actor, "GET" if body is None else "POST", "/v1/operations/" + path, body).raise_for_status().json()
    now = control("requester", "kill-switch")
    wanted = control("requester", "containment-approvals", {
        "expectedVersion": now["version"], "reasonCode": "operator_request", "operation": operation, "nodeId": None})
    for person in ("approver1", "approver2"):
        path = "containment-approvals/" + wanted["approvalId"]
        control(person, path + "/decision", dict(control(person, path + "/challenge", {}), decision="approve"))
    return wanted["approvalId"]


def stopped(a):
    return a.api("requester", "GET", "/v1/operations/kill-switch", status=200).json()["killSwitchActive"]


def walk(a, view, mode, prefix, run):
    """One person's way through the main buttons, from the list of Runs to signing out."""
    page = a.pages["requester"] = a.page = view.page
    page.set_default_timeout(20_000)
    view.normal() if page.url.startswith("http") else None
    a.login("requester")
    view.zoom()
    hands, wide = Hands(a, view, mode, prefix), {}
    a.seen[f"{prefix} {mode} window"] = page.evaluate(SIZE)
    hands.press("Runs", '[data-testid="header-tab-runs"]', f'[data-testid="run-select-btn-{run}"]')
    hands.press("open the Run", f'[data-testid="run-select-btn-{run}"]', '[data-testid="run-detail-status-badge"]')
    for tab in TABS:
        hands.press("tab " + tab, f'[data-testid="tab-{tab}"]')
        page.wait_for_timeout(600)
        # One pixel is left for rounding: widths are fractions of a pixel when the browser magnifies.
        wide[tab] = page.evaluate(SIZE)["wider"]
        if wide[tab] > 0:
            a.seen[f"{prefix} {mode} furthest right on {tab}"] = page.evaluate(FURTHEST)
        hands.picture("tab-" + tab)
        if tab == "artifacts":
            hands.press("download", '[data-testid^="download-artifact-"]')
        if tab == "seal":
            hands.press("check a sealed file", '[data-testid^="seal-verify-btn-"]', '[data-testid^="seal-artifact-verify-status-"]')
    a.seen[f"{prefix} {mode} Run page wider than the screen by"] = wide
    hands.press("evidence", 'button:has-text("불변 증거 열람")', 'button:has-text("이전으로 돌아가기")')
    hands.press("back from evidence", 'button:has-text("이전으로 돌아가기")', gone='button:has-text("이전으로 돌아가기")')
    if page.locator('button:has-text("← 목록으로")').count():
        hands.press("back to the list", 'button:has-text("← 목록으로")', f'[data-testid="run-select-btn-{run}"]')
    else:  # the evidence page may return to the list itself
        hands.steps["back to the list"] = "already there"

    operation = "clear" if stopped(a) else "kill"
    approval = approved(a, operation)
    hands.press("security page", '[data-testid="header-tab-admin"]', '[data-testid="emergency-kill-switch-toggle-btn"]')
    dialog = '[data-testid="kill-switch-modal"]'
    hands.press("approval number", '[data-testid="input-kill-switch-approval-id"]', typed=approval)
    hands.press("emergency stop", '[data-testid="emergency-kill-switch-toggle-btn"]', dialog)
    hands.picture("emergency-stop-dialog")
    hands.press("cancel the stop", '[data-testid="kill-switch-cancel-btn"]', gone=dialog)
    assert stopped(a) is (operation == "clear")
    hands.press("emergency stop again", '[data-testid="emergency-kill-switch-toggle-btn"]', dialog)
    hands.press("confirm the stop", '[data-testid="kill-switch-confirm-btn"]', gone=dialog)
    a.until(lambda: stopped(a) is (operation == "kill"), 20)
    a.seen[f"{prefix} {mode} emergency stop"] = {"operation": operation, "serverSaysActive": stopped(a)}
    hands.press("sign out", 'button:has-text("로그아웃")', 'button:has-text("조직 계정으로 로그인")', leaves=True)
    return hands.failed + [[prefix, mode, "wider than the screen", tab, by] for tab, by in wide.items() if by > 1]


def sealed_run(a):
    run = run_program(a, "printed", PRINTS.decode(), "succeeded")
    a.api("approver1", "POST", f"{a.base}/runs/{run}/record", {"roles": {}}, 200)
    return run


@installed
def test_zoom_400(a):
    run = sealed_run(a)
    folder = a.out / "browser"
    folder.mkdir()
    view = magnified(a, folder, 4)
    try:
        trouble = walk(a, view, "mouse", "400-percent", run) + walk(a, view, "keyboard", "400-percent", run)
        size = a.seen["400-percent mouse window"]
        assert size["window"] == [1280, 1024] and abs(size["pixelRatio"] - 4) < 0.01, size
    finally:
        view.context.close()
        shutil.rmtree(folder)  # the profile holds a synthetic session and is no evidence
    a.seen["trouble"] = trouble
    assert not trouble, json.dumps(trouble, ensure_ascii=False)


@installed
def test_width_390(a):
    from playwright.sync_api import expect
    run = sealed_run(a)
    view = narrow(a, 390, 844)
    trouble = walk(a, view, "mouse", "390", run) + walk(a, view, "keyboard", "390", run)
    # A file list that stays after a failed read says that it is an earlier answer.
    view.normal()
    page = a.login("requester")
    view.zoom()
    open_run(page, run)
    page.get_by_test_id("tab-artifacts").click()
    expect(page.locator('[data-testid^="artifact-row-"]').first).to_be_visible()
    page.get_by_test_id("tab-logs").click()
    a.faults.append({"what": "the browser has no network", "how": "Chromium is set offline"})
    page.context.set_offline(True)
    page.get_by_test_id("tab-artifacts").click()
    expect(page.get_by_test_id("artifacts-error")).to_be_visible()
    earlier = page.get_by_test_id("run-artifacts-earlier")
    a.seen["file list without a network"] = {"rows": page.locator('[data-testid^="artifact-row-"]').count(),
                                             "says": earlier.inner_text() if earlier.count() else None}
    a.shot("390-files-offline", page)
    page.context.set_offline(False)
    if not earlier.count():
        trouble.append(["390", "file list", "not called an earlier answer"])
    a.seen["trouble"] = trouble
    assert not trouble, json.dumps(trouble, ensure_ascii=False)


@installed
def test_every_portal_page(a):
    """Every page of the portal at 400% and at 390: no control is covered, and no text or button lies past the edge.

    Tables may need both directions (WCAG 1.4.10). Text squeezed to a letter or two a line and the Web Desktop,
    whose windows lie over its icons as on any desktop, are only recorded. The icons and title bars of the Web Desktop
    have to be where they are without the portal's rules for a narrow window.
    """
    run = sealed_run(a)
    folder = a.out / "browser"
    folder.mkdir()
    views = {"400-percent": magnified(a, folder, 4), "390": narrow(a, 390, 844)}
    desktops = {}
    try:
        for prefix, view in views.items():
            page = a.pages["requester"] = a.page = view.page
            page.set_default_timeout(20_000)
            a.login("requester")
            view.zoom()
            hands = Hands(a, view, "survey", prefix)
            found = a.seen[f"{prefix} survey"] = {}

            def look(name):
                page.wait_for_timeout(1200)
                started = time.monotonic()
                found[name] = dict(page.evaluate(SIZE), **page.evaluate(SURVEY), past=page.evaluate(PAST_THE_EDGE), seconds=round(time.monotonic() - started, 1))
                hands.picture(name)

            def go(selector):
                page.locator(selector).first.evaluate("el => el.click()")

            tabs = page.locator('[data-testid^="header-tab-"]').evaluate_all("els => els.map(el => el.dataset.testid)")
            for tab in tabs:
                go(f'[data-testid="{tab}"]')
                look(tab.removeprefix("header-tab-"))
            go('[data-testid="header-tab-mlops"]')
            page.wait_for_timeout(800)
            for tab in page.locator('main [data-testid^="tab-"]').evaluate_all("els => els.map(el => el.dataset.testid)"):
                go(f'[data-testid="{tab}"]')
                look("mlops-" + tab)
            go('[data-testid="header-tab-runs"]')
            go(f'[data-testid="run-select-btn-{run}"]')
            look("run-detail")
            dialogs = {"new-workspace": ("header-tab-workspaces", 'button:has-text("+ 새 Workspace 생성")'),
                       "new-project": ("header-tab-dashboard", 'button:has-text("+ 새 프로젝트")'),
                       "emergency-stop": ("header-tab-admin", '[data-testid="emergency-kill-switch-toggle-btn"]')}
            for name, (tab, button) in dialogs.items():
                go(f'[data-testid="{tab}"]')
                page.wait_for_timeout(800)
                if not page.locator(button).count():
                    found["dialog-" + name] = "its button was not on the page"
                    continue
                go(button)
                look("dialog-" + name)
                page.keyboard.press("Escape")
                page.wait_for_timeout(300)
                if page.locator('[role="dialog"]').count():
                    go('[role="dialog"] button:has-text("취소")')
            if page.locator('button[aria-label="Web Desktop으로 전환"]').count():
                go('button[aria-label="Web Desktop으로 전환"]')
                look("web-desktop")
                go("#desktop-start-menu-trigger")
                look("web-desktop-start-menu")
                page.keyboard.press("Escape")
                # Last on this page, because it takes the portal's rules for a narrow window away.
                desktops[prefix] = a.seen[f"{prefix} Web Desktop layout"] = page.evaluate(DESKTOP)
    finally:
        for view in views.values():
            view.context.close()
        shutil.rmtree(folder)
    trouble = []
    for prefix in views:
        for name, page_seen in a.seen[f"{prefix} survey"].items():
            if isinstance(page_seen, str):
                trouble.append([prefix, name, page_seen])
            elif not name.startswith("web-desktop"):
                trouble += [[prefix, name, "covered", *each] for each in page_seen["unreachable"]]
                trouble += [[prefix, name, "past the edge", each["right"], each["text"], each["path"]]
                            for each in page_seen["past"] if not each["table"]]
        desktop = desktops.get(prefix)
        if not desktop or not desktop["removed"] or not desktop["now"]["icons"] or not desktop["now"]["windows"]:
            trouble.append([prefix, "web-desktop", "its layout could not be compared", desktop])
        elif desktop["now"] != desktop["without"]:
            trouble.append([prefix, "web-desktop", "the portal's rules for a narrow window move it",
                            {"with": desktop["now"], "without": desktop["without"]}])
    a.seen["trouble"] = trouble
    assert not trouble, json.dumps(trouble[:40], ensure_ascii=False)
