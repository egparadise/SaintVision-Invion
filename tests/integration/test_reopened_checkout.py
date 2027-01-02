"""Two people, the real server and Chromium: reading and saving a checkout never overlap, and neither locks the editor for good.

The answers are held back or kept away on purpose; what the server has is always asked without the screen."""

import base64
import json
from urllib.parse import urlsplit

from fresh_install import run_program
from test_card25_records import installed, pytestmark  # noqa: F401
from test_run_detail_browser import PRINTS
from browser_routing import stop_routing

BUFFER, SAVE, CONFLICT = ('[data-testid="%s"]' % n for n in ("workspace-buffer", "editor-save-btn", "editor-conflict"))
# Right behind the taking in of an answer, before anything else can happen: one more character at the end.
BEHIND = """() => { const real = atob; let once = true; window.atob = text => { if (once) { once = false; queueMicrotask(() => queueMicrotask(() => {
  const area = document.querySelector('[data-testid="workspace-buffer"]'); window.__shown = area.value;
  Object.getOwnPropertyDescriptor(HTMLTextAreaElement.prototype, 'value').set.call(area, area.value + '# mine');
  area.dispatchEvent(new Event('input', {bubbles: true})); window.atob = real; })); } return real(text); }; }"""


@installed
def test_reopened_checkout(a):
    run = run_program(a, "printed", PRINTS.decode(), "succeeded")
    page = a.login("requester")
    page.get_by_test_id("header-tab-editor").click()
    page.locator('label:has-text("실행 번호") input').fill(run)
    files = lambda method: lambda r: r.request.method == method and "/checkouts/" in r.url and r.url.endswith("/files")
    with page.expect_response(files("GET")) as first:
        page.get_by_role("button", name="현재 차수의 파일 열기").click()
    path = urlsplit(first.value.url).path
    page.locator('button:has(> span:has-text("run_demo.py"))').first.click()
    opening = page.get_by_role("button", name="체크아웃 열기")

    def server():
        view = a.api("requester", "GET", path, status=200).json()
        file = next(f for f in view["snapshot"]["files"] if f["path"].endswith("run_demo.py"))
        return view, file, base64.b64decode(file["dataBase64"]).decode()

    def someone_saves(text):
        view, file, _ = server()
        a.api("requester", "POST", path, {"expectedRevision": view["revision"], "expectedSha256": view["sha256"], "changes": [{
            "path": file["path"], "expectedSha256": file["sha256"], "executable": file["executable"],
            "dataBase64": base64.b64encode(text.encode()).decode()}]}, status=200)

    def shows(sha):
        page.get_by_text(sha, exact=True).wait_for()

    def reopen():
        with page.expect_response(files("GET")):
            opening.click()
        page.locator('button[type="submit"]:enabled', has_text="체크아웃 열기").wait_for()
        if page.locator(CONFLICT).count():
            page.get_by_test_id("conflict-discard").click()
        shows(server()[0]["sha256"])

    held = []

    def hold(method):
        """The server does what it was asked at once; its answer waits until it is let go."""
        def keep(route):
            if route.request.method == method:
                held.append((route, route.fetch()))
            else:
                route.continue_()
        page.route("**/checkouts/*/files", keep)

        def let_go():
            route, got = held.pop()
            with page.expect_response(files(method)):
                route.fulfill(response=got)
            stop_routing(page, "**/checkouts/*/files", keep)
            free()
        return let_go

    def free():
        """Neither a read nor a save is under way."""
        page.locator('button[type="submit"]:enabled', has_text="체크아웃 열기").wait_for(timeout=45_000)
        page.wait_for_function("() => !document.querySelector('[data-testid=\"workspace-buffer\"]').readOnly")
        page.get_by_role("button", name="파일 저장", exact=True).wait_for()

    def ends():
        """Whether the waiting ends although no answer comes."""
        try:
            free()
            return True
        except Exception:
            return False

    def keys(text):
        page.locator(BUFFER).focus()
        page.keyboard.press("Control+End")
        page.keyboard.type(text)

    def state():
        return {"screen": page.locator(BUFFER).input_value(), "conflict": page.locator(CONFLICT).count() > 0,
                "read only": page.locator(BUFFER).evaluate("el => el.readOnly"), "save can be pressed": page.locator(SAVE).is_enabled(),
                "open can be pressed": opening.is_enabled(), "waits": page.get_by_test_id("workspace-waits").all_inner_texts(), "server": server()[2]}

    def save():
        with page.expect_response(files("POST")) as answer:
            page.locator(SAVE).click()
        page.locator('[data-testid="editor-save-success-notice"], [data-testid="editor-save-error-banner"]').first.wait_for()
        free()
        return answer.value.status

    def open_again():
        with page.expect_response(files("GET")):
            opening.click()
        free()

    wrong = []

    def must(name, seen, right):
        a.seen[name] = seen
        a.shot(name.replace(" ", "-"))
        if not right:
            wrong.append([name, seen])

    # 1. While the files are read, real keys change nothing, and the text written before stays.
    someone_saves("base 1\n"); reopen(); keys("# mine"); someone_saves("theirs 1\n"); let_go = hold("GET")
    opening.click(); a.until(lambda: held); keys("# more"); now = state()
    must("typed while the files are read", now, now["screen"] == "base 1\n# mine" and now["read only"] and not now["save can be pressed"] and not now["open can be pressed"])
    let_go(); now = state()
    must("the files are read", now, now["screen"] == "base 1\n# mine" and now["conflict"] and not now["read only"] and now["server"] == "theirs 1\n")
    # 2. A key right behind the answer, before it is drawn. Saved, it must not replace what nobody has shown.
    reopen(); someone_saves("theirs 2\n"); let_go = hold("GET")
    opening.click(); a.until(lambda: held); page.evaluate(BEHIND); let_go(); now = dict(state(), shown=page.evaluate("window.__shown"))
    now["saved with"] = save() if now["save can be pressed"] else None
    now["server afterwards"] = server()[2]
    must("key right behind the answer", now, now["shown"] is not None and "theirs 2" in now["server afterwards"])
    # 3. While a save is under way the person types on, and the checkout cannot be opened again. Someone saves over it.
    someone_saves("base 3\n"); reopen(); keys("# mine"); let_go = hold("POST")
    page.locator(SAVE).click(); a.until(lambda: held); stored = server()[2]; someone_saves("theirs 3\n")
    keys("# more"); now = dict(state(), stored=stored)
    must("typed during the save", now, stored == "base 3\n# mine" and now["screen"] == "base 3\n# mine# more" and not now["open can be pressed"]
         and not now["save can be pressed"] and not now["read only"])
    if now["open can be pressed"]:
        let_go(); reopen()
    else:
        let_go(); status = save(); open_again(); now = dict(state(), status=status)
        must("opened after the save", now, status == 409 and now["screen"] == "base 3\n# mine# more" and now["conflict"] and now["server"] == "theirs 3\n")
    # 4. An answer that never comes ends by itself after half a minute, for a read and for a save that was stored.
    reopen(); keys("# mine"); let_go = hold("GET")
    opening.click(); a.until(lambda: held); ended = ends(); now = dict(state(), ended=ended, says=page.get_by_test_id("workspace-open-error").all_inner_texts())
    must("a read without an answer", now, ended and now["screen"] == now["server"] + "# mine" and now["says"] and now["save can be pressed"])
    let_go(); let_go = hold("POST"); page.locator(SAVE).click(); a.until(lambda: held); ended = ends()
    now = dict(state(), ended=ended, says=page.get_by_test_id("editor-save-error-banner").all_inner_texts())
    must("a save without an answer", now, ended and now["screen"] == now["server"] and "저장됐는지 확인하지 못했습니다" in "".join(now["says"]))
    let_go(); open_again(); now = state()
    must("opened after a save without an answer", now, now["screen"] == now["server"] and not now["conflict"] and not now["save can be pressed"])
    # 5. A person who goes on typing (real keys) while the answer comes in, over and over.
    count = {"rounds": 0, "asked": 0, "the new text is there": 0, "silently over the other save": 0}
    for n in range(40):
        reopen(); someone_saves(f"theirs 5.{n}\n")
        page.locator(BUFFER).focus(); page.keyboard.press("Control+End")
        opening.evaluate("el => el.click()")  # the focus stays in the text
        page.keyboard.type("x" * 60)
        free(); now = state(); count["rounds"] += 1
        if now["conflict"]:
            count["asked"] += 1
        elif f"theirs 5.{n}" in now["screen"]:
            count["the new text is there"] += 1
        if now["save can be pressed"]:
            save()
            if f"theirs 5.{n}" not in server()[2]:
                count["silently over the other save"] += 1
    must("typing on while the answer comes", count, not count["silently over the other save"])
    assert not wrong, json.dumps(wrong, ensure_ascii=False)
