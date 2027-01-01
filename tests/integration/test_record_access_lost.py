"""What a Run page keeps on screen after the project is lost, and how the sealed file error reads when narrow.

The same tests run before and after the fix. Each looks at every case first and judges at the end, so that a
failing run still shows all of them.
"""

from types import SimpleNamespace

from fresh_install import confirmed, open_run, run_program
from test_card25_records import fault, installed, pytestmark, remove_member, sealed_page  # noqa: F401
from test_run_detail_browser import PRINTS, open_tab, verify

READER = "approver1"
ROW = '[data-testid^="seal-artifact-row-"]'
FILE = '[data-testid^="artifact-row-"]'


def rejoin(a, actor):
    """Leaving turned the grant off; the operator's role tool turns the existing one on again."""
    a.api("requester", "PUT", f"{a.base}/members/{a.users[actor]}", {"roleCode": "approver"}, 200)
    done = confirmed(["tools/provision_project_role.py", "--tenant", a.tenant, "--project", a.project,
                      "--user-id", a.users[actor], "--role", "approver"], [], a.env, "Joined again")
    assert done["applied"] is True, done


@installed
def test_lost_access(a):
    from playwright.sync_api import expect
    run = run_program(a, "printed", PRINTS.decode(), "succeeded")
    a.api(READER, "POST", f"{a.base}/runs/{run}/record", {"roles": {}}, 200)

    def press(page, selector, part):
        with page.expect_response(lambda r: part in r.url) as answer:
            page.locator(selector).first.click()
        return answer.value

    surfaces = {  # the tab, what it reads, what it shows, and the next read of it
        "logs": ("logs", "logs", '[data-testid="run-log-stdout"]', None),
        "attempts": ("attempts", "attempts", '[data-testid="run-attempt-row-1"]', None),
        "files": ("artifacts", "artifacts", FILE, None),
        "download": ("artifacts", "artifacts", FILE, ('[data-testid^="download-artifact-"]', "/artifacts/content")),
        "sealed record": ("seal", "record", ROW, ('[data-testid^="seal-verify-btn-"]', "/verify")),
    }
    kept = {}
    for number, (name, (tab, path, shown, button)) in enumerate(surfaces.items()):
        if number:
            rejoin(a, READER)
        reader = SimpleNamespace(page=a.login(READER))
        page = reader.page
        open_run(page, run)
        assert open_tab(reader, run, tab, path).status == 200
        expect(page.locator(shown).first).to_be_visible()
        expect(page.get_by_test_id("run-stop-receipt")).to_be_visible()
        remove_member(a, READER)
        refused = press(page, *button) if button else open_tab(reader, run, tab, path)
        assert refused.status == 403, refused.text()
        page.wait_for_timeout(1000)  # what is left once the answer has been drawn
        expect(page.get_by_test_id("run-detail-status-badge")).to_be_visible()
        a.seen[name] = {"status": 403, "shownStill": page.locator(shown).count(),
                        "resultShownStill": page.get_by_test_id("run-stop-receipt").count(),
                        "earlierNotice": page.locator('[data-testid$="-earlier"]').count(),
                        "alerts": page.get_by_role("alert").all_inner_texts()}
        a.shot("lost-" + name.replace(" ", "-"), page)
        if a.seen[name]["shownStill"] or a.seen[name]["resultShownStill"] or a.seen[name]["earlierNotice"] \
                or not any("볼 권한이 없습니다" in text for text in a.seen[name]["alerts"]):
            kept[name] = a.seen[name]
    assert not kept, kept


MEASURE = """el => {
  el.scrollIntoView({block: 'center', inline: 'center'});
  const range = document.createRange(); range.selectNodeContents(el);
  const lines = new Set([...range.getClientRects()].map(r => Math.round(r.top))).size;
  let box = el.parentElement;
  while (box && getComputedStyle(box).overflowX !== 'auto') box = box.parentElement;
  const seen = (box || document.documentElement).getBoundingClientRect(), r = el.getBoundingClientRect();
  return {letters: el.innerText.length, lines, width: Math.round(r.width),
    cutOff: r.left < Math.max(0, seen.left) - 1 || r.right > Math.min(innerWidth, seen.right) + 1,
    pageWiderThanScreen: document.documentElement.scrollWidth - innerWidth, screen: innerWidth};
}"""


@installed
def test_sealed_file_error_layout(a):
    run = run_program(a, "printed", PRINTS.decode(), "succeeded")
    a.api(READER, "POST", f"{a.base}/runs/{run}/record", {"roles": {}}, 200)
    (locator,), = a.query("""SELECT o.locator FROM inv.storage_objects o
        JOIN inv.result_commitments p USING(tenant_id,project_id,object_id)
        JOIN inv.execution_attempts x ON (x.tenant_id,x.command_id)=(p.tenant_id,p.command_id)
        WHERE x.run_id=%s""", run)
    file = a.snapshots / locator
    original = file.read_bytes()
    fault(a, "the stored result changed after sealing", "one bit of the stored file is flipped, its size kept")
    fault(a, "the stored result is gone after sealing", "the stored file is removed")

    def put(raw):
        if file.exists():
            file.chmod(0o600)
            file.unlink()
        if raw is not None:
            file.write_bytes(raw)
            file.chmod(0o400)

    browser, bad = a.page.context.browser, {}
    # 320 wide with four device pixels each is a 1280 window at 400%. Its real height would be about 256, where
    # the fixed header covers the whole screen and nothing can be pressed, so a taller window is used to press
    # and the height of the header in the real one is only recorded.
    for name, size, scale in (("1520", (1520, 980), 1), ("390", (390, 844), 1), ("400-percent", (320, 900), 4)):
        context = browser.new_context(viewport={"width": 1280, "height": 980}, device_scale_factor=scale)
        a.pages["requester"] = a.page = context.new_page()
        a.page.set_default_timeout(25_000)
        page = a.login("requester")
        open_run(page, run)
        assert open_tab(a, run, "seal", "record").status == 200
        page.set_viewport_size({"width": size[0], "height": size[1]})
        for state, raw in (("missing", None), ("mismatch", original[:-1] + bytes([original[-1] ^ 1])),
                           ("match", original)):
            put(raw)
            artifact, = sealed_page(a, page, run)
            row = verify(a, artifact)
            assert row["tone"] == {"missing": "error"}.get(state, state), row
            shown = page.get_by_test_id(f"seal-artifact-row-{artifact}").get_by_text("오류:").first \
                if state == "missing" else page.get_by_test_id(f"seal-artifact-verify-status-{artifact}")
            measured = a.seen[f"{name} {state}"] = shown.evaluate(MEASURE)
            page.screenshot(path=str(a.out / "screenshots" / f"{name}-{state}.png"))
            if measured["letters"] / measured["lines"] < 6 or measured["cutOff"]:
                bad[f"{name} {state}"] = measured
    page.set_viewport_size({"width": 320, "height": 256})
    a.seen["1280x1024 at 400%"] = page.locator("header").first.evaluate(
        "el => ({headerHeight: Math.round(el.getBoundingClientRect().height), screenHeight: innerHeight})")
    page.screenshot(path=str(a.out / "screenshots" / "400-percent-real-height.png"))
    assert not bad, bad
