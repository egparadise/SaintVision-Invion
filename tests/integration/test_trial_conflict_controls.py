"""Trial only. The old and the new save-conflict test against a slow answer, and the new one against two product faults."""

import base64
import json

import pytest

import test_expiry_warning as new
import test_trial_conflict_old as old
from test_card25_records import OUT_DIR, fresh_install, pytestmark  # noqa: F401

BUFFER = new.BUFFER


def text(view):
    return [base64.b64decode(f["dataBase64"]).decode() for f in view["snapshot"]["files"] if f["path"].endswith("run_demo.py")][0]


def order(a, look, other, saved, asked, before, first, when, mine):
    """When my save was answered, what the server has, when the other window asked again, and what it showed when."""
    path = saved.url[len(a.origin):]
    server = a.api("requester", "GET", path, status=200).json()
    a.until(lambda: len(asked) > before and asked[before].response() is not None)
    again = asked[before].response()
    view = again.json()
    other.get_by_text(view["sha256"], exact=True).wait_for()
    zero = saved.request.timing["startTime"]
    ms = lambda at: round(at - zero, 1)
    timing = asked[before].timing
    look.note("order", {
        "ms 0": "my save was sent", "my save was answered": ms(zero + saved.request.timing["responseStart"]), "its status": saved.status,
        "its revision": saved.json()["revision"], "its answer has mine": text(saved.json()) == mine,
        "server has mine": text(server) == mine, "server revision": server["revision"],
        "the other window asked again": ms(timing["startTime"]), "was answered": ms(timing["startTime"] + timing["responseStart"]),
        "that answer has mine": text(view) == mine, "the test read the screen": ms(when * 1000), "and read mine": first == mine,
        "the screen has mine once it shows that answer": other.locator(BUFFER).input_value() == mine})


def run(module, monkeypatch, tmp_path, name, change):
    """The unchanged body of the test, in an installation whose two windows get `change`."""
    body = module.test_save_conflict.__closure__
    test = next(cell.cell_contents for cell in body if callable(cell.cell_contents))
    with fresh_install(monkeypatch, tmp_path, OUT_DIR / name) as a:
        login, seen = a.login, set()

        def changed(actor):
            page = login(actor)
            if page not in seen:
                seen.add(page)
                change(a, page, len(seen) == 1)
            return page
        a.login = changed
        try:
            test(a)
        finally:
            (OUT_DIR / name / "trouble.json").write_text(json.dumps(a.seen.get("trouble"), ensure_ascii=False, indent=1))


def slow(a, page, other):
    def later(route):
        if other and route.request.method == "GET":
            page.wait_for_timeout(700)
        route.continue_()
    page.route("**/checkouts/*/files", later)


def stale(a, page, other):
    """The product fault "saved, but the other person still gets the old text"."""
    last = {}

    def answer(route):
        got = route.fetch()
        if got.ok and "print('mine" in text(got.json()) and last:
            return route.fulfill(response=got, body=last["body"])
        if got.ok:
            last["body"] = got.text()
        route.fulfill(response=got)
    if other:
        page.route("**/checkouts/*/files", answer)


def lost(a, page, other):
    """The product fault "the screen says saved, but the server does not keep mine"."""
    def answer(route):
        got = route.fetch()
        if got.ok and route.request.method == "POST":
            view = got.json()
            file = next(f for f in view["snapshot"]["files"] if f["path"].endswith("run_demo.py"))
            a.api("requester", "POST", route.request.url[len(a.origin):], {
                "expectedRevision": view["revision"], "expectedSha256": view["sha256"], "changes": [{
                    "path": file["path"], "expectedSha256": file["sha256"], "executable": file["executable"],
                    "dataBase64": base64.b64encode(text(view).replace("mine", "theirs").encode()).decode()}]}, status=200)
        route.fulfill(response=got)
    if not other:
        page.route("**/checkouts/*/files", answer)


def test_old_slow(monkeypatch, tmp_path):
    with pytest.raises(AssertionError) as failed:
        run(old, monkeypatch, tmp_path, "old_slow", slow)
    assert str(failed.value).count("not what the server has") >= 1, failed.value


def test_new_slow(monkeypatch, tmp_path):
    run(new, monkeypatch, tmp_path, "new_slow", slow)


def test_new_stale(monkeypatch, tmp_path):
    with pytest.raises(AssertionError) as failed:
        run(new, monkeypatch, tmp_path, "new_stale", stale)
    assert '"keep mine", "not what the screen shows"' in str(failed.value), failed.value


def test_new_lost(monkeypatch, tmp_path):
    with pytest.raises(AssertionError) as failed:
        run(new, monkeypatch, tmp_path, "new_lost", lost)
    assert '"keep mine", "not what the server has"' in str(failed.value), failed.value
