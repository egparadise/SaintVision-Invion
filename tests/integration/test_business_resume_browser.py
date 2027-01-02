"""A business Run stops on a real Node and people resume it on screen from its last collected savepoint.

The first attempt is started through the API, as test_live_checkpoint_node.py does. From the stop on,
people only use the screen: correct a file, prepare, two approvals and start. No answer is
faked; some responses are lost on purpose.
"""

from contextlib import contextmanager
import json
import re
import socket
import sys
import time
from types import SimpleNamespace
from unittest.mock import patch

import psycopg
import pytest

from business_start_support import linked_project, own
from db_integrity import suspended_triggers
from inv.object_store import LocalObjectStore, ObjectStoreRegistry
from inv.workspace_api import WorkspaceAPI
from inv.workspace_files import RestoreGenerations
from inv.workspace_recovery import WorkspaceRecovery
from test_approval_browser import ROOT, browser_page, pytestmark as browser_marks
from test_approvals import approval  # noqa: F401
from test_node_delivery import remote  # noqa: F401
from test_node_runtime import node_runtime  # noqa: F401
from test_snapshots import storage  # noqa: F401
from test_start_browser import served, sign_in, watched
from test_studio_browser import synthetic_idp
from test_workspace_start import first  # noqa: F401
from browser_routing import stop_routing

pytestmark = [*browser_marks, pytest.mark.skipif(sys.platform != "linux", reason="Linux Workspace Node")]


def record_reads(page, who):
    """What the browser asked of the API and what came back, so a list that stays empty can be explained."""
    began, reads, open_reads = time.monotonic(), [], {}

    def now():
        return round(time.monotonic() - began, 2)

    def asked(request):
        path = request.url.split("?")[0].partition("/v1/")[2]
        if path:
            row = dict(person=who.name, method=request.method, path=path, at=now(), result="unanswered")
            reads.append(row)
            open_reads[request] = row

    def ended(request, result):
        row = open_reads.pop(request, None)
        if row:
            row.update(result=result, ended=now())

    page.on("request", asked)
    page.on("response", lambda response: ended(response.request, response.status))
    page.on("requestfailed", lambda request: ended(request, f"failed: {request.failure}"))
    return reads


@pytest.fixture
def portal(first, monkeypatch, tmp_path, request):  # noqa: F811
    f = first
    f.runtime.observe()
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
    origin = f"http://127.0.0.1:{port}"
    from jwt_support import jwt_fixture
    realm, root = tmp_path / "resume-browser", tmp_path / "restore"
    realm.mkdir()
    root.mkdir(mode=0o700)
    jwt = jwt_fixture(realm, f.e.tenant, issuer=f"https://synthetic-idp.invalid/{f.e.tenant}")
    who = SimpleNamespace(name="requester")
    identity = SimpleNamespace(token=lambda *_args, **_more: jwt.token(who.name))
    workspace = WorkspaceAPI(f.e.db, f.working, f.runtime)
    workspace.recovery = WorkspaceRecovery(f.storage, RestoreGenerations(root))
    with linked_project(
        f.e, jwt, monkeypatch, workspace, allowed_origins=[origin],
        object_stores=ObjectStoreRegistry([LocalObjectStore(f.storage.provider)]),
    ) as a, synthetic_idp(identity, origin) as (config, _), served(a.app) as api, \
            browser_page(api, port, entry="/studio", config=config) as page:
        a.node, a.page, a.origin, a.who = f, page, origin, who
        page.set_default_timeout(20_000)
        a.errors = []
        a.reads = record_reads(page, who)
        page.on("pageerror", lambda error: a.errors.append(str(error)))
        try:
            yield a
        finally:
            (ROOT / ".work").mkdir(exist_ok=True)
            # One pair of files for each test: a later test must not replace what a failed one left.
            left = ROOT / ".work" / f"business-resume-browser-{request.node.originalname}"
            left.with_suffix(".json").write_text(json.dumps(a.reads, indent=1), encoding="utf-8")
            page.screenshot(path=str(left.with_suffix(".png")), full_page=True)


@contextmanager
def person(a, name):
    """One person signs in with a new page load while the operator's loop keeps the Node observed."""
    with watched(a.node.runtime):
        sign_in(a, name)
        yield a.page


def open_run(a, run):
    from playwright.sync_api import TimeoutError as NotShown
    a.page.get_by_role("button", name="Runs 실행", exact=True).click()
    try:
        a.page.get_by_test_id(f"run-select-btn-{run}").click()
    except NotShown as error:
        # Which read never gave the list, and what the screen said about it.
        lists = [row for row in a.reads if row["person"] == a.who.name
                 and (row["path"] in ("session", "projects") or row["path"].endswith("/runs"))]
        shown = dict(alerts=a.page.get_by_role("alert").all_inner_texts(),
                     listError=a.page.get_by_test_id("run-fetch-error-state").count(),
                     projectChosen=any(row["path"].endswith("/runs") for row in lists))
        raise AssertionError(f"Run {run} is not on the list. Screen: {shown}. Reads: {lists[-12:]}") from error


def forget_session(a):
    """The browser session ends: what the page kept for an unfinished request is gone."""
    a.page.evaluate("sessionStorage.clear()")


def lose_answer(a, pattern):
    """The server commits the first matching request and the browser never gets the answer."""
    sent = []

    def handle(route):
        sent.append((a.who.name, route.request.headers["idempotency-key"], route.request.post_data_json))
        if len(sent) > 1:
            return route.continue_()
        assert route.fetch().status == 201
        route.abort()

    a.page.route(pattern, handle)
    return sent


def open_approval(page, approval_id):
    page.get_by_role("button", name="승인 센터", exact=True).click()
    page.get_by_test_id(f"approval-item-{approval_id}").click()


def approve(a, name, approval_id, line):
    from playwright.sync_api import expect
    with person(a, name) as page:
        open_approval(page, approval_id)
        # Before deciding, this person sees which file differs from the savepoint and the added line.
        changes = page.get_by_test_id("resume-changes")
        expect(changes).to_contain_text("저장점과 달라진 파일 1개")
        expect(changes).to_contain_text("app.py · 수정")
        expect(changes).to_contain_text("+" + line.strip())
        expect(page.get_by_test_id("resume-changes-unavailable")).to_have_count(0)
        button = page.get_by_role("button", name="승인 확정")
        expect(button).to_be_enabled()
        with page.expect_response(lambda r: r.url.endswith("/decision")) as decision:
            button.click()
        assert decision.value.status == 200, decision.value.text()
        assert f"/approvals/{approval_id}/" in decision.value.url


def held_locks(a, run):
    return own(a, """SELECT count(*), count(*) FILTER (WHERE released_at IS NULL)
        FROM public.workspace_edit_locks WHERE run_id=%s""", (run,))[0]


def bindings(a, run):
    return own(a, "SELECT binding_id::text, approval_id FROM public.execution_bindings WHERE run_id=%s", (run,))


def correct(a, run, line):
    """Add one line to the stopped program in the editor, then come back to the Run."""
    from playwright.sync_api import expect
    page = a.page
    page.get_by_test_id("run-open-editor").click()
    with page.expect_response(lambda r: r.url.endswith("/files")) as opened:
        page.get_by_role("button", name="현재 차수의 파일 열기").click()
    checkout = opened.value.json()["checkoutId"]
    page.get_by_text("app.py", exact=True).first.click()
    buffer = page.get_by_test_id("workspace-buffer")
    expect(buffer).to_have_value(re.compile("inv-checkpoint-v1"))
    buffer.fill(buffer.input_value() + line)
    with page.expect_response(
        lambda r: r.url.endswith(f"/checkouts/{checkout}/files") and r.request.method == "POST"
    ) as saved:
        page.get_by_test_id("editor-save-btn").click()
    assert saved.value.status == 200, saved.value.text()
    open_run(a, run)
    return checkout


@pytest.mark.parametrize("env", ["empty_resources"], indirect=True)
def test_a_stopped_business_run_continues_from_its_last_savepoint(portal, tmp_path):
    from playwright.sync_api import expect
    from test_business_start_node import renewable_node
    from test_live_checkpoint_node import dispatch, result, until, worker_env

    a, page = portal, portal.page
    env = worker_env(a, renewable_node(a), tmp_path)
    run, path, _ = dispatch(a)
    # The worker process ends after each step, so nothing renews the execution and the Node stops it.
    assert until(a, env, path, "recovering", 95)["attempt"] == 1

    line = "Path('corrected').write_text('yes')\n"
    with person(a, "requester"):
        open_run(a, run)
        source = page.get_by_test_id("resume-live-checkpoint")
        expect(source).to_contain_text("마지막으로 확정한 2번 저장점부터")
        expect(source).to_contain_text("가져오지 못한 저장은 포함되지 않습니다")
        expect(page.get_by_test_id("resume-unavailable")).to_have_count(0)
        # The person first corrects the stopped files; the resume must use that checkout, not a new one.
        checkout = correct(a, run, line)
        # The answer to the edit lock is lost: nobody may take a second lock.
        sent = lose_answer(a, "**/v1/workspaces/*/edit-lock")
        prepare = page.get_by_test_id("resume-prepare")
        prepare.click()
        expect(page.get_by_text("재개 준비 실패")).to_be_visible()
        expect(page.get_by_test_id("resume-unbound-lock")).to_contain_text("내가 건 편집 잠금이 남아 있습니다")
        assert held_locks(a, run) == (1, 1) and bindings(a, run) == []

    # Another person uses the same tab: they neither see nor spoil the unfinished request.
    with person(a, "alice"):
        open_run(a, run)
        expect(page.get_by_test_id("resume-live-checkpoint")).to_be_visible()
        expect(page.get_by_test_id("resume-unbound-lock")).to_have_count(0)
        page.get_by_test_id("resume-prepare").click()
        expect(page.get_by_text("재개 준비 실패")).to_be_visible()
        assert held_locks(a, run) == (1, 1) and bindings(a, run) == []

    with person(a, "requester"):
        open_run(a, run)
        expect(page.get_by_test_id("resume-unbound-lock")).to_be_visible()
        bound = lose_answer(a, "**/v1/runs/*/bindings")
        page.get_by_test_id("resume-prepare").click()
        expect(page.get_by_text("재개 준비 실패")).to_be_visible()
        mine = [key for who, key, _ in sent if who == "requester"]
        assert len(mine) == 2 and len(set(mine)) == 1
        assert mine[0] not in [key for who, key, _ in sent if who == "alice"]
        stop_routing(page, "**/v1/workspaces/*/edit-lock")
        stop_routing(page, "**/v1/runs/*/bindings")
        forget_session(a)

    # The binding exists although its answer was lost, and a new browser session goes on with it.
    with person(a, "requester"):
        open_run(a, run)
        expect(page.get_by_test_id("resume-progress")).to_contain_text("pending")
        expect(page.get_by_test_id("resume-edit-lock")).to_contain_text("실행이 멈추고 자원이 반납되면")
        expect(page.get_by_test_id("resume-unbound-lock")).to_have_count(0)
        expect(page.get_by_test_id("resume-enqueue")).to_have_count(0)
    assert len(bound) == 1
    assert held_locks(a, run) == (1, 1)
    (binding, approval_id), = bindings(a, run)

    # Without the savepoint nothing is called unchanged.
    with patch.object(a.node.storage, "restore", side_effect=OSError()), person(a, "alice"):
        open_approval(page, approval_id)
        expect(page.get_by_test_id("resume-changes-unavailable")).to_contain_text("바뀐 파일이 없다는 뜻이 아닙니다")
        expect(page.get_by_test_id("resume-changes")).to_have_count(0)
    approve(a, "alice", approval_id, line)
    with person(a, "requester"):
        open_run(a, run)
        expect(page.get_by_test_id("resume-progress")).to_contain_text("pending")
        expect(page.get_by_test_id("resume-enqueue")).to_have_count(0)
    approve(a, "bob", approval_id, line)
    with person(a, "requester"):
        open_run(a, run)
        with page.expect_response(lambda r: r.url.endswith("/enqueue")) as accepted:
            page.get_by_test_id("resume-enqueue").click()
        assert accepted.value.url.endswith(f"/v1/bindings/{binding}/enqueue")
        assert accepted.value.status == 202, accepted.value.text()

    assert until(a, env, path, "succeeded", 45)["attempt"] == 2
    files = result(a, run, 2, bound[0][2]["prepare"]["stepId"])
    # It went on after step 40, the second savepoint, and reached the sum of 1..100 squared.
    assert files["started-at"] == b"40" and files["result"] == b"338350"
    assert files["corrected"] == b"yes"
    assert own(a, "SELECT checkout_id::text FROM inv.workspace_checkouts WHERE run_id=%s", (run,)) == [(checkout,)]

    # The database released the edit lock with the settled result, so nobody has to.
    assert held_locks(a, run) == (1, 0)
    with person(a, "requester"):
        open_run(a, run)
        expect(page.get_by_test_id("run-detail-status-badge")).to_contain_text("SUCCEEDED")
        expect(page.get_by_test_id("resume-live-checkpoint")).to_have_count(0)
        expect(page.get_by_test_id("resume-progress")).to_contain_text("실행 2차 · succeeded")
        expect(page.get_by_test_id("resume-edit-lock")).to_have_count(0)
    assert len(bindings(a, run)) == 1
    assert not a.errors


@contextmanager
def without_automatic_release(a):
    """The database releases the lock itself, in the transaction that settles the Run. Only without
    those two triggers is a lock left for a person, so this is the one way to meet the button."""
    with psycopg.connect(a.e.owner, autocommit=True) as conn, \
         suspended_triggers(conn, "inv.runs", "business_run_settlement"), \
         suspended_triggers(conn, "inv.resource_leases", "business_lease_settlement"):
        yield


@pytest.mark.parametrize("env", ["empty_resources"], indirect=True)
def test_only_the_holder_releases_a_lock_and_only_after_the_resume_has_ended(portal, tmp_path):
    from playwright.sync_api import expect
    from business_start_support import approve as vote, call
    from test_business_start_node import renewable_node
    from test_live_checkpoint_node import dispatch, until, worker_env

    a, page = portal, portal.page
    env = worker_env(a, renewable_node(a), tmp_path)
    run, path, _ = dispatch(a)
    until(a, env, path, "recovering", 95)
    with person(a, "requester"):
        open_run(a, run)
        # The lock is taken, its answer is lost and the browser session ends with it.
        lose_answer(a, "**/v1/workspaces/*/edit-lock")
        page.get_by_test_id("resume-prepare").click()
        expect(page.get_by_text("재개 준비 실패")).to_be_visible()
        assert held_locks(a, run) == (1, 1)
        stop_routing(page, "**/v1/workspaces/*/edit-lock")
        forget_session(a)
    with person(a, "requester"):
        open_run(a, run)
        with page.expect_response(lambda r: "/v1/edit-locks/" in r.url) as unlocked:
            page.get_by_test_id("resume-release-unbound-lock").click()
        assert unlocked.value.status == 200, unlocked.value.text()
        expect(page.get_by_test_id("resume-unbound-lock")).to_have_count(0)
        assert held_locks(a, run) == (1, 0)
        # Editing is open again, and the next preparation takes a lock of its own.
        checkout = correct(a, run, "time.sleep(15)\n")
        with page.expect_response(lambda r: r.url.endswith(f"/v1/runs/{run}/bindings")) as bound:
            page.get_by_test_id("resume-prepare").click()
        assert bound.value.status == 201, bound.value.text()
    binding = bound.value.json()
    vote(a, binding["approval"])
    files = f"{path}/checkouts/{checkout}/files"
    before = call(a, "GET", files, status=200).json()

    def in_use(state):
        """The screen offers no release, and the server refuses one that is sent anyway."""
        with person(a, "requester"):
            open_run(a, run)
            expect(page.get_by_test_id("resume-progress")).to_contain_text(state)
            expect(page.get_by_test_id("resume-edit-lock")).to_contain_text("실행이 멈추고 자원이 반납되면")
            expect(page.get_by_test_id("resume-release-lock")).to_have_count(0)
        refused = call(a, "POST", f"/v1/bindings/{binding['bindingId']}/reconcile", {}, status=409)
        assert refused.json()["code"] == "GRAPH-0003"
        assert held_locks(a, run) == (2, 1)
        assert call(a, "GET", files, status=200).json() == before

    in_use("approved")
    with without_automatic_release(a):
        call(a, "POST", f"/v1/bindings/{binding['bindingId']}/enqueue", {}, status=202)
        until(a, env, path, "running", 20)
        in_use("running")
        until(a, env, path, "succeeded", 45)
    assert held_locks(a, run) == (2, 1)

    def press(status):
        open_run(a, run)
        with page.expect_response(lambda r: r.url.endswith("/reconcile")) as answer:
            page.get_by_test_id("resume-release-lock").click()
        assert answer.value.status == status, answer.value.text()
        return answer.value.json()

    with person(a, "alice"):
        assert press(403)["code"] == "AUTH-0030"
        expect(page.get_by_test_id("resume-progress").get_by_role("alert")).to_contain_text("권한이 없습니다")
        expect(page.get_by_test_id("resume-edit-lock")).to_be_visible()
    assert held_locks(a, run) == (2, 1)
    with person(a, "requester"):
        assert press(200)["releasedAt"]
        expect(page.get_by_test_id("resume-edit-lock")).to_have_count(0)
    assert held_locks(a, run) == (2, 0)
    assert not a.errors


@pytest.mark.parametrize("env", ["empty_resources"], indirect=True)
def test_another_member_ends_a_run_whose_holder_left_an_edit_lock(portal, tmp_path):
    from playwright.sync_api import expect
    from test_business_start_node import renewable_node
    from test_live_checkpoint_node import dispatch, until, worker_env

    a, page = portal, portal.page
    env = worker_env(a, renewable_node(a), tmp_path)
    run, path, _ = dispatch(a)
    until(a, env, path, "recovering", 95)
    with person(a, "requester"):
        open_run(a, run)
        lose_answer(a, "**/v1/workspaces/*/edit-lock")
        page.get_by_test_id("resume-prepare").click()
        expect(page.get_by_text("재개 준비 실패")).to_be_visible()
        stop_routing(page, "**/v1/workspaces/*/edit-lock")
    assert held_locks(a, run) == (1, 1)

    # Bob may now request work here, but did not take the lock.
    own(a, "UPDATE public.project_members SET role_code='operator' WHERE user_id=%s", (a.users["bob"],))
    # A role that no longer allows what was granted turns the grant off, so the operator grants again.
    granted = "SELECT enabled, can_request, can_approve FROM inv.project_grants WHERE subject_id=%s"
    assert own(a, granted, (a.jwt.subject("bob"),)) == [(False, False, False)]
    own(a, "UPDATE inv.project_grants SET enabled=true, can_request=true WHERE subject_id=%s", (a.jwt.subject("bob"),))
    with person(a, "bob"):
        open_run(a, run)
        page.get_by_test_id("resume-prepare").click()
        expect(page.get_by_text("편집이 이미 잠겨 있습니다")).to_be_visible()
        expect(page.get_by_test_id("resume-unbound-lock")).to_have_count(0)
        assert held_locks(a, run) == (1, 1)
        page.get_by_role("button", name="Run 취소").click()
        expect(page.get_by_test_id("cancel-ends-resume")).to_contain_text("다시 재개할 수 없습니다")
        with page.expect_response(lambda r: r.url.endswith(f"/runs/{run}/cancel")) as cancelled:
            page.get_by_role("button", name="즉시 취소 실행").click()
        assert cancelled.value.status == 200, cancelled.value.text()
        expect(page.get_by_test_id("run-detail-status-badge")).to_contain_text("CANCELLED")
        expect(page.get_by_test_id("resume-prepare")).to_have_count(0)
    assert held_locks(a, run) == (1, 0) and bindings(a, run) == []
    assert own(a, """SELECT payload->>'releasedBy', payload->>'reason' FROM inv.outbox
        WHERE run_id=%s AND event_type='inv.workspace.editing_resumed'""", (run,)) == [(a.jwt.subject("bob"), "run_cancelled")]
    assert not a.errors


def test_a_failed_business_run_claims_no_unmeasured_reason(portal):
    from playwright.sync_api import expect
    from business_start_support import approve as vote, call, new_request, prepare
    from inv.dispatch import DeliveryWorker

    a, page = portal, portal.page
    run, body = new_request(a, files={"app.py": b"raise SystemExit(3)\n"})
    body["workload"]["command"].append("app.py")
    body["workload"]["resources"] = a.node.workload["resources"]
    body["workload"]["timeoutSeconds"] = 10
    prepared = prepare(a, run, body, status=201).json()
    vote(a, prepared["approval"])
    call(a, "POST", f"{a.base}/runs/{run}/start/enqueue", {
        "startId": body["startId"], "approvalId": prepared["approval"]["approvalId"],
        "expectedVersion": prepared["run"]["version"]}, status=202)
    DeliveryWorker(a.e.db, a.node.delivery, output_provider=a.node.storage.provider).once(a.e.tenant)
    assert call(a, "GET", f"{a.base}/runs/{run}", status=200).json()["state"] == "failed"
    with person(a, "requester"):
        open_run(a, run)
        expect(page.get_by_test_id("resume-unavailable")).to_contain_text("실패로 끝난 실행이라 이어서 실행할 수 없습니다")
        expect(page.get_by_test_id("resume-prepare")).to_have_count(0)
        expect(page.get_by_test_id("resume-live-checkpoint")).to_have_count(0)
    assert bindings(a, run) == [] and held_locks(a, run) == (0, 0)
    assert not a.errors
