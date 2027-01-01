"""The editor's file list without a mouse: reach the second file, open it, change it and save it.

A real Run leaves two files in its checkout. Everything after opening the editor is done with the keyboard, and the
saved files are read back from the server. The mouse is tried at the end and has to open files as before.
"""

from fresh_install import run_program
from test_card25_records import installed, pytestmark  # noqa: F401

CODE = "from pathlib import Path\nPath('second.txt').write_text('written by the run')\n"


@installed
def test_second_file_by_keyboard(a):
    import base64
    from playwright.sync_api import expect

    run = run_program(a, "two files", CODE, "succeeded")
    page = a.login("requester")
    page.get_by_test_id("header-tab-editor").click()
    page.get_by_label("실행 번호").fill(run)
    page.get_by_role("button", name="현재 차수의 파일 열기").click()
    buffer = page.get_by_test_id("workspace-buffer")
    expect(buffer).to_be_visible()
    checkout = page.get_by_label("체크아웃 번호").input_value()
    row = lambda name: page.locator("button", has=page.get_by_text(name, exact=True))

    def tab_to(wanted, key="Tab"):
        """Press Tab until the element with this text or test id has the focus, and see that it shows."""
        for _ in range(120):
            page.keyboard.press(key)
            at = page.evaluate("""() => { const el = document.activeElement, s = getComputedStyle(el);
                return {text: el.innerText?.trim() ?? '', id: el.dataset.testid ?? '', tag: el.tagName,
                        ring: s.outlineStyle !== 'none' && parseFloat(s.outlineWidth) >= 2}; }""")
            if wanted == at["id"] or at["text"].split("\n")[0] == wanted:
                assert at["ring"] or at["tag"] == "TEXTAREA", at
                return
        raise AssertionError(f"Tab never reached {wanted}")

    def files():
        view = a.api("requester", "GET", f"{a.base}/runs/{run}/checkouts/{checkout}/files", status=200).json()
        return {f["path"]: base64.b64decode(f["dataBase64"]).decode() for f in view["snapshot"]["files"]}

    before = files()
    assert set(before) == {"second.txt", "scripts/run_demo.py"}, before
    page.get_by_label("실행 번호").focus()
    for name, key in (("second.txt", "Enter"), ("run_demo.py", "Space"), ("second.txt", "Space")):
        page.get_by_label("실행 번호").focus()
        tab_to(name)
        a.shot("focus-" + name)
        page.keyboard.press(key)
        expect(row(name)).to_have_attribute("aria-current", "true")
        expect(page.locator("[aria-current=true]")).to_have_count(1)
        expect(buffer).to_have_value(before["second.txt" if name == "second.txt" else "scripts/run_demo.py"])
        expect(row(name)).to_be_focused()

    tab_to("workspace-buffer")
    page.keyboard.press("Control+End")
    page.keyboard.type(" and by hand")
    expect(buffer).to_have_value("written by the run and by hand")
    # The unsaved edit stays while another file is open.
    tab_to("run_demo.py", "Shift+Tab")
    page.keyboard.press("Enter")
    expect(buffer).to_have_value(CODE)
    page.get_by_label("실행 번호").focus()
    tab_to("second.txt")
    page.keyboard.press("Enter")
    expect(buffer).to_have_value("written by the run and by hand")
    a.shot("edited")
    tab_to("editor-save-btn", "Shift+Tab")
    page.keyboard.press("Enter")
    expect(page.get_by_test_id("editor-save-success-notice")).to_contain_text("저장 완료")
    assert files() == {**before, "second.txt": "written by the run and by hand"}

    row("run_demo.py").click()
    expect(buffer).to_have_value(CODE)
    row("second.txt").click()
    expect(buffer).to_have_value("written by the run and by hand")
    a.seen["files"] = files()
