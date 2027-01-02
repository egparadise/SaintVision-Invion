"""Card 25, rows 34 and 35: edit locks and Git publication, on a fresh official installation.

`c` carries what the disconnect journey already made through the screens and the official tools.
SQL here only reads. The one fault put in is a lost answer: the real server commits the request and
the browser does not get the reply.
"""
import json
import re
from pathlib import Path
import time
from uuid import uuid4

import httpx
import psycopg
from playwright.sync_api import expect

from card25_git_host import git, push
from card25_stop_attempts import checked, get
from browser_routing import stop_routing

expect.set_options(timeout=20_000)
HELD = "실행이 멈추고 자원이 반납되면 풀 수 있습니다."


def read(c, query, *values):
    with psycopg.connect(c.owner_dsn) as conn:
        return [tuple(row) for row in conn.execute(query, values).fetchall()]


def locks(c, run):
    """(all, still held) edit locks of this Run."""
    rows = read(c, "SELECT released_at FROM public.workspace_edit_locks WHERE run_id=%s", run)
    return len(rows), sum(row[0] is None for row in rows)


def reopened(c, run):
    return read(c, "SELECT payload->>'lockId', payload->>'releasedBy', payload->>'reason' FROM inv.outbox "
                   "WHERE run_id=%s AND event_type='inv.workspace.editing_resumed' ORDER BY created_at", run)


def call(c, actor, method, path, body=None):
    """The public API as this person, next to what the screen shows."""
    return httpx.request(method, c.origin + path, json=body, timeout=15, headers={
        "Authorization": "Bearer " + c.token(actor), "Idempotency-Key": uuid4().hex})


def refused(answer, status):
    assert answer.status_code == status, (answer.status_code, answer.text[:300])
    return answer.json()["code"]


def not_the_holder(c, method, path, body=None):
    """Someone who may only approve, and someone who may request work here but did not take the lock."""
    codes = {who: refused(call(c, who, method, path, body), 403) for who in ("approver1", "member")}
    checked(codes, {"approver1": "AUTH-0030", "member": "AUTH-0045"}, {"approver1": "AUTH-0030", "member": "AUTH-0030"})
    return codes


def snap(c, page, name):
    page.screenshot(path=str(c.shots / name), full_page=True)
    return "screenshots/" + name


def open_run(c, page, run):
    c.login(page)
    page.get_by_role("button", name="Runs 실행", exact=True).click()
    page.get_by_test_id(f"run-select-btn-{run}").click()
    expect(page.get_by_test_id("run-detail-status-badge")).to_be_visible()


def prepare_and_lose_the_lock_answer(c, page, run):
    """The person presses prepare; the lock is committed and its answer never arrives."""
    answers = []

    def lost(route):
        answer = route.fetch()
        answers.append((answer.status, answer.json()))
        route.abort()

    page.route("**/v1/workspaces/*/edit-lock", lost)
    try:
        page.get_by_test_id("resume-prepare").click()
        expect(page.get_by_text("재개 준비 실패")).to_be_visible()
    finally:
        stop_routing(page, "**/v1/workspaces/*/edit-lock")
    (status, lock), = answers
    assert status == 201 and lock["runId"] == run, answers
    return lock["lockId"]


def open_main(page):
    page.get_by_test_id("run-open-editor").click()
    button = page.get_by_role("button", name="현재 차수의 파일 열기")
    expect(button).to_be_enabled()
    with page.expect_response(lambda r: r.url.endswith("/files")) as opened:
        button.click()
    assert opened.value.status == 200, opened.value.text()
    checkout = opened.value.json()["checkoutId"]
    # The list adds "(충돌)" to a file whose kept edit met a changed one.
    page.get_by_text(re.compile(r"^main\.py( \(충돌\))?$")).first.click()
    return checkout, page.get_by_test_id("workspace-buffer")


def says(text, *words, never=()):
    for word in words:
        assert word in text, (word, text)
    for word in never:
        assert word not in text, (word, text)
    return text


def save_refused_by_lock(c, page, line, *words):
    """The screen names the lock the server told about, not a change, and keeps the edit."""
    checkout, problem = edit_main(c, page, line, 409)
    assert (problem["code"], problem["detail"]) == ("GRAPH-0003", "Workspace editing is stopped for approval")
    banner = page.get_by_test_id("editor-save-error-banner")
    expect(banner).to_be_visible()
    shown = says(banner.inner_text(), "편집이 잠겨 있어", "그대로 있습니다", *words, never=["바뀌었습니다"])
    assert page.get_by_test_id("workspace-buffer").input_value().endswith(line)
    kept = call(c, "requester", "GET", f"/v1/projects/{c.project}/runs/{page_run(page)}/checkouts/{checkout}/files")
    assert kept.status_code == 200 and line.strip() not in decoded(kept.json())["main.py"]
    return checkout, shown


def page_run(page):
    return page.get_by_label("실행 번호").input_value()


def edit_main(c, page, line, status):
    """Open the current attempt's files, add a line to main.py and save."""
    checkout, buffer = open_main(page)
    buffer.fill(buffer.input_value() + line)
    with page.expect_response(
            lambda r: r.url.endswith(f"/checkouts/{checkout}/files") and r.request.method == "POST") as saved:
        page.get_by_test_id("editor-save-btn").click()
    assert saved.value.status == status, (saved.value.status, saved.value.text()[:300])
    return checkout, saved.value.json()


def unbound_lock(c, run, last_line):
    """Before the binding: only the holder sees and releases the lock, and it really stops editing."""
    page, other = c.pages["requester"], c.pages["approver1"]
    before = locks(c, run)
    lock = prepare_and_lose_the_lock_answer(c, page, run)
    checked(locks(c, run), (before[0] + 1, before[1] + 1), before)
    own = page.get_by_test_id("resume-unbound-lock")
    expect(own).to_contain_text("내가 건 편집 잠금이 남아 있습니다")
    result = {"lock": lock, "holderSees": own.inner_text(), "lockedShot": snap(c, page, "lock_unbound.png")}

    open_run(c, other, run)
    expect(other.get_by_test_id("resume-live-checkpoint")).to_be_visible()
    time.sleep(3.5)  # One more refresh of the resume panel.
    expect(other.get_by_test_id("resume-unbound-lock")).to_have_count(0)
    result["otherReleaseRefused"] = not_the_holder(c, "DELETE", f"/v1/edit-locks/{lock}")
    checked(locks(c, run), (before[0] + 1, 1), (before[0] + 1, 0))

    checkout, result["saveRefused"] = save_refused_by_lock(
        c, page, "# refused while locked\n", "내가 재개를 준비하며", "편집 잠금 풀기")
    snap(c, page, "lock_save_refused.png")

    open_run(c, page, run)
    with page.expect_response(lambda r: "/v1/edit-locks/" in r.url) as unlocked:
        page.get_by_test_id("resume-release-unbound-lock").click()
    assert unlocked.value.status == 200 and unlocked.value.json()["lockId"] == lock
    assert unlocked.value.json()["releasedAt"]
    expect(page.get_by_test_id("resume-unbound-lock")).to_have_count(0)
    checked(locks(c, run), (before[0] + 1, 0), (before[0] + 1, 1))
    checked(reopened(c, run)[-1], (lock, c.subject("requester"), "holder"),
            (lock, c.subject("approver1"), "holder"))
    saved_in, view = edit_main(c, page, "# saved after release" + last_line, 200)
    # The edit that was refused is still there after leaving the editor, and is saved with the new line.
    says(decoded(view)["main.py"], "# refused while locked\n# saved after release")
    assert saved_in == checkout

    # Someone else saves the same file meanwhile: only now does the screen say that it changed.
    buffer = page.get_by_test_id("workspace-buffer")  # Still open from the save above.
    original = call(c, "requester", "GET", f"/v1/projects/{c.project}/runs/{run}/checkouts/{checkout}/files").json()
    main, = (f for f in original["snapshot"]["files"] if f["path"] == "main.py")
    import base64
    other = call(c, "requester", "POST", f"/v1/projects/{c.project}/runs/{run}/checkouts/{checkout}/files", {
        "expectedRevision": original["revision"], "expectedSha256": original["sha256"], "changes": [{
            "path": "main.py", "expectedSha256": main["sha256"], "executable": False,
            "dataBase64": base64.b64encode(base64.b64decode(main["dataBase64"]) + b"# another tab\n").decode()}]})
    assert other.status_code == 200, other.text
    buffer.fill(buffer.input_value() + "# stale edit\n")
    with page.expect_response(
            lambda r: r.url.endswith(f"/checkouts/{checkout}/files") and r.request.method == "POST") as stale:
        page.get_by_test_id("editor-save-btn").click()
    assert stale.value.status == 409
    banner = page.get_by_test_id("editor-save-error-banner")
    expect(banner).to_be_visible()
    result["reallyChanged"] = says(banner.inner_text(), "서버의 체크아웃이 그사이 바뀌었습니다", never=["잠겨"])
    assert buffer.input_value().endswith("# stale edit\n")
    snap(c, page, "lock_really_changed.png")
    open_run(c, page, run)
    open_main(page)
    conflict = page.get_by_test_id("editor-conflict")
    expect(conflict).to_be_visible()
    result["conflict"] = conflict.inner_text()
    page.get_by_test_id("conflict-discard").click()
    expect(conflict).to_have_count(0)
    assert page.get_by_test_id("workspace-buffer").input_value().endswith("# another tab\n")
    result["savedAfterRelease"] = {"checkout": checkout, "revision": view["revision"]}
    open_run(c, page, run)
    return result


def decoded(view):
    import base64
    return {f["path"]: base64.b64decode(f["dataBase64"]).decode(errors="replace") for f in view["snapshot"]["files"]}


def bound_lock(c, run, binding, phase):
    """While a binding uses the lock the screen offers no release and the server refuses everyone."""
    page = c.pages["requester"]
    open_run(c, page, run)
    expect(page.get_by_test_id("resume-progress")).to_contain_text(phase)
    text = page.get_by_test_id("resume-edit-lock")
    expect(text).to_contain_text(HELD)
    expect(page.get_by_test_id("resume-release-lock")).to_have_count(0)
    shown, before = text.inner_text(), locks(c, run)
    path = f"/v1/bindings/{binding}/reconcile"
    holder = refused(call(c, "requester", "POST", path, {}), 409)
    other = not_the_holder(c, "POST", path, {})
    assert holder == "GRAPH-0003", holder
    checked(locks(c, run), before, (before[0], 0))
    assert before[1] == 1
    view = call(c, "requester", "GET", f"/v1/bindings/{binding}").json()
    assert view["releasedAt"] is None and view["releaseAllowed"] is False
    return {"phase": phase, "shown": shown, "holderRefused": holder, "otherRefused": other,
            "state": view["state"], "shot": snap(c, page, f"lock_bound_{phase}.png")}


def settled_lock(c, run, binding):
    """The stopped and settled result releases the lock by itself; editing is open again."""
    page = c.pages["requester"]
    open_run(c, page, run)
    expect(page.get_by_test_id("run-detail-status-badge")).to_contain_text("SUCCEEDED")
    expect(page.get_by_test_id("resume-progress")).to_contain_text("실행 2차 · succeeded")
    expect(page.get_by_test_id("resume-edit-lock")).to_have_count(0)
    view = call(c, "requester", "GET", f"/v1/bindings/{binding}").json()
    assert view["releasedAt"] and view["state"] == "settled", view
    assert locks(c, run)[1] == 0
    shot = snap(c, page, "lock_settled.png")
    checkout, saved = edit_main(c, page, "# edited after the resume ended\n", 200)
    return {"releasedAt": view["releasedAt"], "editedAgain": checkout, "revision": saved["revision"], "shot": shot}


def holder_leaves(c, run):
    """The holder is taken out of the project by the official member API, twice.

    First the person who left gives the lock back. Then, after joining again and leaving a second
    lock, they do nothing and another member ends the Run on the screen.
    """
    page, result = c.pages["requester"], {}

    def leave_a_lock():
        member = c.fresh_page("member")
        open_run(c, member, run)
        lock = prepare_and_lose_the_lock_answer(c, member, run)
        expect(member.get_by_test_id("resume-unbound-lock")).to_be_visible()
        gone = call(c, "requester", "DELETE", f"/v1/projects/{c.project}/members/{c.users['member']}")
        assert gone.status_code == 200, gone.text
        barred = call(c, "member", "GET", f"/v1/projects/{c.project}/runs/{run}")
        assert barred.status_code in {403, 404}, barred.text
        code = f"{barred.status_code} {barred.json()['code']}"
        return member, lock, code

    member, first, code = leave_a_lock()
    result["first"] = {"lock": first, "runReadRefused": code}
    checked(locks(c, run), (1, 1), (1, 0))
    given = call(c, "member", "DELETE", f"/v1/edit-locks/{first}")
    assert given.status_code == 200 and given.json()["releasedAt"], given.text
    checked(locks(c, run), (1, 0), (1, 1))
    checked(reopened(c, run), [(first, c.subject("member"), "holder_after_losing_project")],
            [(first, c.subject("member"), "holder")])

    c.rejoin("member")
    member, second, code = leave_a_lock()
    assert second != first
    result["second"] = {"lock": second, "runReadRefused": code}
    member = c.fresh_page("member")
    result["second"]["screenStillListsRun"] = member.get_by_test_id(f"run-select-btn-{run}").count()
    assert result["second"]["screenStillListsRun"] == 0
    snap(c, member, "leaver_after_removal.png")

    open_run(c, page, run)
    _, result["saveRefused"] = save_refused_by_lock(
        c, page, "# refused by another lock\n", "내가 건 편집 잠금은 확인되지 않습니다", "서버가 알려 주지 않습니다")
    snap(c, page, "leaver_save_refused.png")
    open_run(c, page, run)
    page.get_by_test_id("resume-prepare").click()
    expect(page.get_by_text("편집이 이미 잠겨 있습니다")).to_be_visible()
    expect(page.get_by_test_id("resume-unbound-lock")).to_have_count(0)
    checked(locks(c, run), (2, 1), (3, 2))
    snap(c, page, "leaver_still_locked.png")
    result["otherReleaseRefused"] = refused(call(c, "requester", "DELETE", f"/v1/edit-locks/{second}"), 403)
    assert result["otherReleaseRefused"] == "AUTH-0045"
    page.get_by_role("button", name="Run 취소").click()
    expect(page.get_by_test_id("cancel-ends-resume")).to_contain_text("다시 재개할 수 없습니다")
    with page.expect_response(lambda r: r.url.endswith(f"/runs/{run}/cancel")) as cancelled:
        page.get_by_role("button", name="즉시 취소 실행").click()
    assert cancelled.value.status == 200, cancelled.value.text()
    expect(page.get_by_test_id("run-detail-status-badge")).to_contain_text("CANCELLED")
    expect(page.get_by_test_id("resume-prepare")).to_have_count(0)
    checked(locks(c, run), (2, 0), (2, 1))
    checked(reopened(c, run)[-1], (second, c.subject("requester"), "run_cancelled"),
            (second, c.subject("member"), "run_cancelled"))
    assert not read(c, "SELECT binding_id FROM public.execution_bindings WHERE run_id=%s", run)
    result["cancelledShot"] = snap(c, page, "leaver_cancelled.png")
    return result


def propose(c, run, base, line):
    """Edit, save, propose and let two other people approve, all on the screens."""
    page = c.pages["requester"]
    open_run(c, page, run)
    checkout, view = edit_main(c, page, line, 200)
    page.get_by_test_id("git-propose").click()
    page.get_by_test_id("git-remote-alias-input").fill("sample")
    page.get_by_test_id("commit-base-input").fill(base)
    with page.expect_response(lambda r: r.url.endswith("/git") and r.request.method == "POST") as proposed:
        page.get_by_test_id("commit-submit-btn").click()
    assert proposed.value.status == 201, proposed.value.text()
    operation = proposed.value.json()["operationId"]
    expect(page.get_by_test_id("git-id")).to_have_text(operation)
    expect(page.get_by_role("button", name="Git 제안 적용")).to_be_disabled()
    for actor in ("approver1", "approver2"):
        voter = c.pages[actor]
        c.login(voter)
        voter.get_by_role("button", name="개발 에디터 (S06)", exact=True).click()
        voter.get_by_label("Git 제안 번호").fill(operation)
        voter.get_by_role("button", name="Git 제안 열기").click()
        with voter.expect_response(lambda r: r.url.endswith("/votes")) as vote:
            voter.get_by_role("button", name="Git 제안 승인").click()
        assert vote.value.status == 200, vote.value.text()
    page.get_by_role("button", name="Git 제안 열기").click()
    expect(page.get_by_role("button", name="Git 제안 적용")).to_be_enabled()
    return operation, decoded(view)


def apply(page, phase):
    with page.expect_response(lambda r: r.url.endswith("/apply"), timeout=40_000) as applied:
        page.get_by_role("button", name="Git 제안 적용").click()
    assert applied.value.status == 200, (applied.value.status, applied.value.text()[:300])
    view = applied.value.json()
    assert view["phase"] == phase, view["phase"]
    expect(page.get_by_test_id("workspace-git-phase")).to_have_text(phase)
    return view


def head(c):
    return git(c.git_root, "ls-remote", c.git_url, "refs/heads/" + c.branch).split()[0]


def remote_files(c, commit, name):
    """Another ordinary client clones the server and checks every object."""
    clone = Path(c.git_root) / name
    git(c.git_root, "clone", "-q", "--branch", c.branch, c.git_url, str(clone))
    git(clone, "fsck", "--full", "--strict")
    assert git(clone, "rev-parse", "HEAD").strip() == commit
    parent, _, message = git(clone, "log", "-1", "--format=%P%n%B").partition("\n")
    return clone, parent, message.strip(), {
        p.relative_to(clone).as_posix(): p.read_text() for p in clone.rglob("*")
        if p.is_file() and ".git" not in p.relative_to(clone).parts}


def history(c, name):
    """What the publication list on the screen says, next to the list the server gives."""
    page = c.pages["requester"]
    c.login(page)
    page.get_by_role("button", name="Runs 실행", exact=True).click()
    page.get_by_test_id("header-tab-mlops").click()
    with page.expect_response(get(f"{c.origin}/v1/projects/{c.project}/git")) as listed:
        page.get_by_test_id("tab-register").click()
    body = listed.value.json()
    assert body["nextCursor"] is None, body
    choice = page.get_by_test_id("select-register-git-operation")
    expect(choice).to_be_visible()
    expect(choice.locator("option")).to_have_count(len(body["items"]) + 1)
    options = [(o.get_attribute("value"), " ".join(o.inner_text().split())) for o in choice.locator("option").all()]
    assert options[0] == ("", "고르지 않음")
    wanted = [(i["operationId"], f"{i['repository']} · {i['branch']} · {i['commit'][:12]} · {i['completedAt']} · {i['runId']}")
              for i in body["items"]]
    if wanted:
        wrong = [(wanted[0][0], wanted[0][1].replace(body["items"][0]["commit"][:12], "0" * 12)), *wanted[1:]]
        checked(options[1:], wanted, wrong)
    else:
        assert options[1:] == []
    return {"server": body["items"], "screen": options[1:], "note": page.get_by_test_id("register-git-note").inner_text(),
            "shot": snap(c, page, name)}


def publications(c, run):
    """Two real publications, one that the remote refuses, and the history of exactly the first two."""
    page, done = c.pages["requester"], []
    result = {"emptyHistory": history(c, "git_history_empty.png")}
    assert result["emptyHistory"]["server"] == []
    base = c.git_base
    for number in (1, 2):
        operation, files = propose(c, run, base, f"# publication {number}\n")
        assert head(c) == base, "nothing may reach the remote before the requester applies"
        view = apply(page, "completed")
        commit = page.get_by_test_id("git-result").inner_text()
        checked(commit, head(c), base)
        assert view["result"]["commit"] == commit
        _, parent, message, stored = remote_files(c, commit, f"clone{number}")
        checked(parent, base, commit)
        assert message == "SaintVision approved Workspace update\n\nSaintVision-Operation: " + operation, message
        checked(stored, files, {**files, "main.py": files["main.py"] + "x"})
        done.append({"operationId": operation, "commit": commit, "parent": parent, "files": sorted(stored),
                     "shot": snap(c, page, f"git_completed_{number}.png")})
        base = commit
    result["published"] = done

    # A member without the Git permission is told so, and nothing is proposed.
    member = c.fresh_page("member")
    open_run(c, member, run)
    open_main(member)
    member.get_by_test_id("git-propose").click()
    member.get_by_test_id("git-remote-alias-input").fill("sample")
    member.get_by_test_id("commit-base-input").fill(base)
    with member.expect_response(lambda r: r.url.endswith("/git") and r.request.method == "POST") as barred:
        member.get_by_test_id("commit-submit-btn").click()
    assert barred.value.status == 403 and barred.value.json()["code"] == "AUTH-0071", barred.value.text()
    result["notAllowed"] = says(member.get_by_test_id("git-commit-error").inner_text(), "권한이 없습니다",
                                never=["원격 브랜치", "알 수 없습니다"])
    snap(c, member, "git_not_allowed.png")

    # Someone else pushes after the approvals. Only the real server can tell, and it must refuse.
    operation, _ = propose(c, run, base, "# publication 3\n")
    clone = Path(c.git_root) / "clone2"
    other = push(clone, c.git_url, c.branch, {"other.txt": "someone else\n"}, "Someone else")
    assert head(c) == other
    view = apply(page, "dispatched")
    assert view["result"] is None, view["result"]
    checked(head(c), other, base)
    expect(page.get_by_test_id("git-result")).to_have_count(0)
    unconfirmed = says(page.get_by_test_id("git-unconfirmed").inner_text(), "게시 절차를 시작했지만 결과를 확인하지 못했습니다",
                       "이유는 서버가 알려 주지 않습니다", never=["권한", "거절", "보냈"])
    snap(c, page, "git_unconfirmed.png")
    with page.expect_response(lambda r: r.url.endswith("/reconcile")) as asked:
        page.get_by_role("button", name="원격 Git 결과 확인").click()
    assert asked.value.status == 409, asked.value.text()
    result["refusedByRemote"] = {"operationId": operation, "apply": view["phase"], "unconfirmed": unconfirmed,
                                 "reconcile": asked.value.json()["code"],
                                 "shown": says(page.get_by_role("alert").first.inner_text(), "지금 커밋은 이 게시의 결과가 아닙니다",
                                               "서버가 알려 주지 않습니다", never=["권한", "제안 번호"]), "shot": snap(c, page, "git_refused.png")}

    listed = history(c, "git_history.png")
    got = [(i["operationId"], i["commit"], i["runId"], i["repository"], i["branch"]) for i in listed["server"]]
    wanted = sorted((d["operationId"], d["commit"], run, c.repository, c.branch) for d in done)
    checked(got, wanted, [*wanted, (operation, other, run, c.repository, c.branch)])
    times = {i["operationId"]: i["completedAt"] for i in listed["server"]}
    assert times[done[0]["operationId"]] < times[done[1]["operationId"]]
    log = git(clone, "log", "--format=%H", c.branch).split()
    assert log == [other, done[1]["commit"], done[0]["commit"], c.git_base], log
    result.update(history=listed, remoteLog=log, frontCalls=c.front.calls)
    assert not [x for x in c.front.calls if x.get("frontError")], c.front.calls
    (c.shots.parent / "git-front-calls.json").write_text(json.dumps(c.front.calls, indent=1), encoding="utf-8")
    return result
