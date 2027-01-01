"""Two people, the real server and Chromium: what is typed, saved and chosen while the answer of a reopened checkout is late.

Nothing another person saved may be replaced without a question, whenever the key falls.
"""

import base64
import json
from urllib.parse import urlsplit

from fresh_install import run_program
from test_card25_records import installed, pytestmark  # noqa: F401
from test_run_detail_browser import PRINTS

BUFFER, SAVE, CONFLICT = ('[data-testid="%s"]' % n for n in ("workspace-buffer", "editor-save-btn", "editor-conflict"))
# Right behind the taking in of an answer, before anything else can happen: one more character at the end.
BEHIND = """() => { const real = atob; let once = true; window.atob = text => { if (once) { once = false; queueMicrotask(() => queueMicrotask(() => {
  const area = document.querySelector('[data-testid="workspace-buffer"]'); window.__shown = area.value;
  Object.getOwnPropertyDescriptor(HTMLTextAreaElement.prototype, 'value').set.call(area, area.value + '# mine');
  area.dispatchEvent(new Event('input', {bubbles: true})); window.atob = real; })); } return real(text); }; }"""


@installed
def test_late_answer_of_a_reopened_checkout(a):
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

    def hold(route):
        if route.request.method == "GET":
            held.append((route, route.fetch() if hold.read_now else None))
        else:
            route.continue_()

    def late(read_now):
        hold.read_now = read_now
        page.route("**/checkouts/*/files", hold)
        opening.click()
        a.until(lambda: held)

    def let_go():
        route, got = held.pop()
        with page.expect_response(files("GET")):
            route.fulfill(response=got) if got else route.continue_()
        page.locator('button[type="submit"]:enabled', has_text="체크아웃 열기").wait_for()
        page.wait_for_timeout(500)
        page.unroute("**/checkouts/*/files", hold)

    def keys(text):
        page.locator(BUFFER).focus()
        page.keyboard.press("Control+End")
        page.keyboard.type(text)

    def state():
        return {"screen": page.locator(BUFFER).input_value(), "conflict": page.locator(CONFLICT).count() > 0,
                "save can be pressed": page.locator(SAVE).is_enabled(), "server": server()[2]}

    def save():
        with page.expect_response(files("POST")) as answer:
            page.locator(SAVE).click()
        page.locator('[data-testid="editor-save-success-notice"], [data-testid="editor-save-error-banner"]').first.wait_for()
        return answer.value.status

    wrong = []

    def must(name, seen, right):
        a.seen[name] = seen
        if not right:
            wrong.append([name, seen])

    # 1. Typed while the answer is out.
    someone_saves("base 1\n"); reopen(); someone_saves("theirs 1\n"); late(False)
    keys("# mine"); let_go(); a.shot("1-typed-while-waiting"); now = state()
    must("typed while waiting", now, now["screen"] == "base 1\n# mine" and now["conflict"] and not now["save can be pressed"] and now["server"] == "theirs 1\n")
    # 2. Typed and saved while the answer is out.
    reopen(); someone_saves("theirs 2\n"); late(False)
    keys("# mine"); status = save(); let_go(); a.shot("2-saved-while-waiting"); now = dict(state(), status=status)
    must("saved while waiting", now, status == 409 and now["conflict"] and now["screen"] == "theirs 1\n# mine" and now["server"] == "theirs 2\n")
    # 3. Nobody else saves; my save is taken while an answer read before it is on its way.
    reopen(); late(True)
    keys("# mine"); status = save(); let_go(); a.shot("3-older-answer-after-my-save"); now = dict(state(), status=status)
    must("older answer after my save", now, status == 200 and now["server"] == "theirs 2\n# mine" == now["screen"])
    # 4. One key right behind the answer, then save.
    reopen(); someone_saves("theirs 4\n"); late(False)
    page.evaluate(BEHIND); let_go(); now = dict(state(), shown=page.evaluate("window.__shown"))
    now["saved with"] = save() if now["save can be pressed"] else None
    now["server afterwards"] = server()[2]; a.shot("4-key-right-behind-the-answer")
    # What was on the screen when the key fell: without it the key did not fall right behind the answer.
    must("key right behind the answer", now, now["shown"] == "theirs 4\n" and "theirs 4" in now["server afterwards"])
    # 5. A person who goes on typing (real keys) while the answer comes in, over and over.
    count = {"rounds": 0, "asked": 0, "typed on the new text": 0, "silently over the other save": 0}
    for n in range(60):
        reopen(); someone_saves(f"theirs 5.{n}\n")
        page.locator(BUFFER).focus(); page.keyboard.press("Control+End")
        opening.evaluate("el => el.click()")  # the focus stays in the text
        page.keyboard.type("x" * 60)
        page.locator('button[type="submit"]:enabled', has_text="체크아웃 열기").wait_for()
        page.wait_for_timeout(150)
        now = state(); count["rounds"] += 1
        if now["conflict"]:
            count["asked"] += 1
        elif f"theirs 5.{n}" in now["screen"]:
            count["typed on the new text"] += 1
        elif now["save can be pressed"]:
            save()
            if f"theirs 5.{n}" not in server()[2]:
                count["silently over the other save"] += 1
                count.setdefault("for example", [now, server()[2]])
        if now["save can be pressed"] and page.locator(SAVE).is_enabled():
            save()
    must("typing on while the answer comes", count, not count["silently over the other save"])
    assert not wrong, json.dumps(wrong, ensure_ascii=False)
