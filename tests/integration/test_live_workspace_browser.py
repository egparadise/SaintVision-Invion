"""Exercise two distinct recovery checkpoints and three real bounded executions."""
import os
import time
import pytest
from test_workspace_start import first, remote, storage, node_runtime, approval
from test_server_container import business_login
from browser_routing import stop_routing

pytestmark = [pytest.mark.postgres, pytest.mark.skipif(
    os.getenv("INV_LIVE_WORKSPACE_BROWSER") != "1", reason="dedicated production Chromium lane")]


def test_two_resume_attempts(first, tmp_path, monkeypatch, business_login, record_property):
    from playwright.sync_api import expect
    from inv.dispatch import DeliveryQueue, DeliveryWorker
    from inv.leases import fence
    from inv.workspace_files import PrivateTree, RestoreGenerations
    from inv.workspace_recovery import WorkspaceRecovery
    from test_workspace_start import prepare, enqueue, run
    from test_workspace_api import approve
    from test_configured_workspace_writes import configured
    from live_workspace_browser import browser_server

    a = first
    source = tmp_path / "checkpoint-source"
    source.mkdir(mode=0o700)
    (source / "src").mkdir(mode=0o700)
    root = tmp_path / "restores"
    root.mkdir(mode=0o700)
    recovery = WorkspaceRecovery(a.storage, RestoreGenerations(root))
    # First and second executions fail, each with its own fenced checkpoint.
    # A person corrects the second one in the editor and the third execution runs exactly that file.
    a.prepare_input["workload"]["command"] = [
        "/usr/local/bin/python3", "-B", "-c",
        "from pathlib import Path;p=Path('src/input');raise SystemExit(0 if p.exists() and p.read_text()=='corrected' else 7)"]
    with configured(a,tmp_path,monkeypatch,business_login,record_property):
        prepare(a)
        approve(a)
        initial = enqueue(a)
        assert initial.status_code == 202
        command = initial.json()["commandId"]
        with browser_server(a,recover=True) as page_for:
            step = a.prepare_input["stepId"]
            for number in (1,2):
                queue = DeliveryQueue(a.e.db)
                # The UI polls under a short Run lock. The dispatcher uses SKIP LOCKED.
                deadline = time.monotonic()+8
                delivery = queue.acquire(a.e.tenant,command_id=command)
                while delivery is None and time.monotonic() < deadline:
                    time.sleep(0.1)
                    delivery = queue.acquire(a.e.tenant,command_id=command)
                assert delivery is not None, f"dispatch unavailable for attempt {number}"
                with a.e.db.transaction(a.e.tenant) as conn:
                    leases = conn.execute(
                        "SELECT * FROM inv.resource_leases WHERE run_id=%s AND released_at IS NULL",
                        (a.run["runId"],)).fetchall()
                file = source / "src" / "input"
                file.write_text("synthetic")
                file.chmod(0o600)
                recovery.checkpoint(a.e.tenant,a.e.project,a.run["runId"],a.workspace_id,
                                    step,PrivateTree(source),proofs={r["lease_id"]:fence(r) for r in leases})
                result = a.delivery.deliver(delivery.node,delivery.envelope)
                assert result["receipt"]["processStarted"] and result["receipt"]["exitCode"] == 7
                assert queue.finish(delivery) == "stopped"
                # Recover before terminal output ingestion, while the physical execution is stopped.
                current = run(a)
                assert current["attempt"] == number and current["state"] == "running"
                a.e.runs.transition(a.e.tenant,a.run["runId"],"recovering",expected_version=current["version"])
                checkout = None
                if number == 2:
                    editor = page_for(editor=True)
                    with editor.expect_response(lambda r:r.url.endswith("/files")) as opened:
                        editor.get_by_role("button",name="현재 차수의 파일 열기").click()
                    checkout = opened.value.json()["checkoutId"]
                    editor.get_by_text("input",exact=True).first.click()
                    buffer = editor.get_by_test_id("workspace-buffer")
                    expect(buffer).to_have_value("synthetic")
                    buffer.fill("corrected")
                    with editor.expect_response(
                        lambda r:r.url.endswith(f"/checkouts/{checkout}/files") and r.request.method == "POST") as saved:
                        editor.get_by_test_id("editor-save-btn").click()
                    assert saved.value.status == 200
                    editor.close()
                page = page_for()
                with page.expect_response(lambda r:r.url.endswith("/resume/prepare")) as prepared:
                    page.get_by_test_id("resume-prepare").click()
                assert prepared.value.status == 201
                a.prepared = prepared.value.json()
                ref = a.prepared["workload"]["workspaceResume"]
                assert ref["stepId"] != step and ref["checkpointAttempt"] == number
                assert checkout in (None, ref["checkoutId"])
                step = ref["stepId"]
                # Two other people find the resume request in their own list and approve it on screen.
                approval_id = a.prepared["approval"]["approvalId"]
                for person in ("alice","bob"):
                    voter = page_for(person,approver=True)
                    voter.get_by_test_id(f"approval-item-{approval_id}").click()
                    confirm = voter.get_by_role("button",exact=True,
                                                      name="승인 확정" if person == "alice" else "2차 최종 승인 확정")
                    expect(confirm).to_be_enabled()
                    with voter.expect_response(lambda r:r.url.endswith(f"/approvals/{approval_id}/decision")) as voted:
                        confirm.click()
                    assert voted.value.status == 200
                    assert voted.value.json()["status"] == ("pending" if person == "alice" else "approved")
                    voter.close()
                with page.expect_response(lambda r:r.url.endswith("/resume/enqueue")) as queued:
                    page.get_by_test_id("resume-enqueue").click()
                assert queued.value.status == 202
                assert queued.value.json()["resumeId"] == a.prepared["resumeId"]
                command = queued.value.json()["commandId"]
                if number == 1:
                    page.close()
            worker = DeliveryWorker(a.e.db,a.delivery,output_provider=a.storage.provider)
            deadline = time.monotonic()+8
            outcome = worker.once(a.e.tenant,command_id=command)
            while outcome == "idle" and time.monotonic() < deadline:
                time.sleep(0.1)
                outcome = worker.once(a.e.tenant,command_id=command)
            assert outcome == "stopped"
            assert run(a)["attempt"] == 3 and run(a)["state"] == "succeeded"
            expect(page.get_by_test_id("resume-progress")).to_contain_text("succeeded", timeout=15000)


CONTRAST = """button => {
  const parse = c => (c.match(/[\\d.]+/g) || []).map(Number);
  const light = ([r,g,b]) => [r,g,b].map(v => (v /= 255) <= .04045 ? v/12.92 : ((v+.055)/1.055)**2.4)
    .reduce((sum,v,i) => sum + v*[.2126,.7152,.0722][i], 0);
  const layers = [];
  for (let e = button; e; e = e.parentElement) {
    const [r,g,b,a=1] = parse(getComputedStyle(e).backgroundColor);
    layers.push([r,g,b,a]);
    if (a === 1) break;
  }
  let back = [255,255,255];
  for (const [r,g,b,a] of layers.reverse()) back = [r,g,b].map((v,i) => v*a + back[i]*(1-a));
  const [x,y] = [light(parse(getComputedStyle(button).color)), light(back)].sort((p,q) => q-p);
  return (x+.05)/(y+.05);
}"""


class OnlyTheHostIsReplaced:
    """Stands in for the GitHub host; proposal, votes and dispatch stay in the real server."""

    base = "a" * 40
    published = []

    @staticmethod
    def install(monkeypatch):
        from inv.remote_git import GitHubRepository, git_files
        from inv.workspace_files import FORMAT, canonical

        fake = OnlyTheHostIsReplaced
        fake.published = []

        def empty(_self, commit, workspace):
            assert commit == fake.base
            return canonical(
                {"format": FORMAT, "workspaceId": workspace, "directories": [], "files": []}), {}

        def publish(_self, operation, head, changes):
            assert head == fake.base
            fake.published.append((operation, changes))
            return "c" * 40

        def reconcile(_self, operation, head, raw, workspace, candidate=None):
            (sent, changes), = fake.published
            files = git_files(raw, workspace)
            assert sent == operation and head == fake.base and candidate == "c" * 40
            assert {f["path"]: f["contents"] for f in changes["additions"]} == {
                path: f["dataBase64"] for path, f in files.items()}
            return candidate

        monkeypatch.setattr(GitHubRepository, "snapshot", empty)
        monkeypatch.setattr(GitHubRepository, "publish", publish)
        monkeypatch.setattr(GitHubRepository, "reconcile", reconcile)


def test_a_succeeded_run_is_downloaded_edited_and_published_by_three_people(
    first, tmp_path, monkeypatch, business_login, record_property
):
    """Run screen -> verified download -> editor -> save -> Git proposal -> two other people -> push.

    INV_TEST_GIT_REPOSITORY, _BRANCH, _BASE and _TOKEN_FILE select a real, test-only branch.
    """
    from pathlib import Path
    from uuid import uuid4
    import psycopg
    from playwright.sync_api import expect
    from inv.dispatch import DeliveryWorker
    from inv.workspace_files import decode_snapshot
    from test_workspace_start import prepare, enqueue, run
    from test_workspace_api import approve
    from test_configured_workspace_writes import configured
    from test_succeeded_run_editor import result_state
    from live_workspace_browser import browser_server

    a = first
    real = os.getenv("INV_TEST_GIT_REPOSITORY")
    if real:
        branch, base = os.environ["INV_TEST_GIT_BRANCH"], os.environ["INV_TEST_GIT_BASE"]
        assert branch.startswith("test/"), "real pushes go to a test-only branch"
        token = Path(os.environ["INV_TEST_GIT_TOKEN_FILE"])
    else:
        OnlyTheHostIsReplaced.install(monkeypatch)
        branch, base, token = "test/synthetic", OnlyTheHostIsReplaced.base, tmp_path / "git-token"
        token.write_text("synthetic-credential-never-sent")
        token.chmod(0o600)
    record_property("git_remote", "real test-only branch" if real else "replaced host")
    repository = dict(alias="sample", projectId=a.e.project, repository=real or "owner/repo",
                      branch=branch, tokenFile=str(token))
    edited = "print('edited after success')\n"
    (tmp_path / "restores").mkdir(mode=0o700)

    with configured(a, tmp_path, monkeypatch, business_login, record_property, repos=[repository]):
        with psycopg.connect(a.e.owner) as conn:
            for actor in ("requester", "alice", "bob"):
                conn.execute(
                    "INSERT INTO inv.operator_grants(tenant_id,subject_id,person_id,can_git,can_approve) "
                    "VALUES(%s,%s,%s,%s,%s)",
                    (a.e.tenant, a.jwt.subject(actor), uuid4(), actor == "requester", actor != "requester"))
        prepare(a)
        approve(a)
        assert enqueue(a).status_code == 202
        with browser_server(a, result=True) as page_for:
            # The list was read before the end; the held result answer must correct the shown state.
            held = []

            page = page_for(before=lambda new: new.route("**/result", lambda route: held.append(route)))
            page.evaluate("document.documentElement.setAttribute('data-theme','dark')")
            expect(page.get_by_test_id("run-detail-status-badge")).to_have_text("SCHEDULED")
            deadline = time.monotonic() + 8
            while not held and time.monotonic() < deadline:
                page.wait_for_timeout(50)
            assert held
            worker = DeliveryWorker(a.e.db, a.delivery, output_provider=a.storage.provider)
            outcome = worker.once(a.e.tenant)
            while outcome == "idle" and time.monotonic() < deadline + 8:
                time.sleep(0.1)
                outcome = worker.once(a.e.tenant)
            assert outcome == "stopped" and run(a)["state"] == "succeeded"
            before = result_state(a)
            for route in held:
                route.continue_()
            stop_routing(page, "**/result")
            expect(page.get_by_test_id("run-detail-status-badge")).to_have_text("SUCCEEDED")

            _, stored = decode_snapshot(a.storage.restore(
                a.e.tenant, a.e.project, a.run["runId"], 1, a.prepare_input["stepId"]), a.workspace_id)

            def download():
                page.get_by_test_id("tab-artifacts").click()
                button = page.get_by_test_id("download-artifact-src/app.py")
                with page.expect_response(lambda r: "/artifacts/content" in r.url) as answer:
                    with page.expect_download() as saved:
                        button.click()
                assert answer.value.status == 200
                raw = Path(saved.value.path()).read_bytes()
                expect(page.get_by_test_id("artifact-download-error")).to_have_count(0)
                return raw

            result_bytes = download()
            assert result_bytes == stored["src/app.py"]

            page.get_by_test_id("run-open-editor").click()
            open_files = page.get_by_role("button", name="현재 차수의 파일 열기")
            expect(open_files).to_be_enabled()
            with page.expect_response(lambda r: r.url.endswith("/files")) as opened:
                open_files.click()
            assert opened.value.status == 200
            checkout = opened.value.json()["checkoutId"]
            expect(page.get_by_test_id("workspace-origin")).to_contain_text("실행 1차")
            buttons = page.locator("button:visible:enabled")
            ratios = {b.inner_text(): b.evaluate(CONTRAST) for b in buttons.all()}
            assert len(ratios) >= 4 and min(ratios.values()) >= 4.5, ratios

            page.get_by_text("app.py", exact=True).first.click()
            buffer = page.get_by_test_id("workspace-buffer")
            expect(buffer).to_have_value(stored["src/app.py"].decode())
            buffer.fill(edited)
            with page.expect_response(
                lambda r: r.url.endswith(f"/checkouts/{checkout}/files") and r.request.method == "POST"
            ) as saved:
                page.get_by_test_id("editor-save-btn").click()
            assert saved.value.status == 200 and saved.value.json()["revision"] == 1

            page.get_by_test_id("git-propose").click()
            page.get_by_test_id("git-remote-alias-input").fill("sample")
            page.get_by_test_id("commit-base-input").fill(base)
            with page.expect_response(
                lambda r: r.url.endswith("/git") and r.request.method == "POST", timeout=30000
            ) as proposed:
                page.get_by_test_id("commit-submit-btn").click()
            assert proposed.value.status == 201, proposed.value.text()
            operation = proposed.value.json()["operationId"]
            expect(page.get_by_test_id("git-id")).to_have_text(operation)
            apply = page.get_by_role("button", name="Git 제안 적용")
            expect(apply).to_be_disabled()

            for person in ("alice", "bob"):
                voter = page_for(person, editor=True)
                voter.get_by_label("Git 제안 번호").fill(operation)
                voter.get_by_role("button", name="Git 제안 열기").click()
                with voter.expect_response(lambda r: r.url.endswith("/votes")) as voted:
                    voter.get_by_role("button", name="Git 제안 승인").click()
                assert voted.value.status == 200, voted.value.text()
                # A second person opens the same Run and sees the same checkout, not a new one.
                voter.get_by_role("button", name="현재 차수의 파일 열기").click()
                voter.get_by_text("app.py", exact=True).first.click()
                expect(voter.get_by_test_id("workspace-buffer")).to_have_value(edited)
                voter.close()

            page.get_by_role("button", name="Git 제안 열기").click()
            expect(apply).to_be_enabled()
            with page.expect_response(lambda r: r.url.endswith("/apply"), timeout=60000) as applied:
                apply.click()
            assert applied.value.status == 200, applied.value.text()
            if applied.value.json()["phase"] == "dispatched":
                page.get_by_role("button", name="원격 Git 결과 확인").click()
            expect(page.get_by_test_id("workspace-git-phase")).to_have_text("completed", timeout=60000)
            commit = page.get_by_test_id("git-result").inner_text()
            assert len(commit) == 40 and commit != base
            record_property("git_commit", commit)

            # Coming back later opens the same edited files, and the Run still has its own result.
            page = page_for()
            assert download() == result_bytes
            page.get_by_test_id("run-open-editor").click()
            with page.expect_response(lambda r: r.url.endswith("/files")) as reopened:
                page.get_by_role("button", name="현재 차수의 파일 열기").click()
            assert (reopened.value.json()["checkoutId"], reopened.value.json()["revision"]) == (checkout, 1)
            assert result_state(a) == before
            with psycopg.connect(a.e.owner) as conn:
                assert conn.execute("SELECT count(*) FROM inv.workspace_checkouts WHERE tenant_id=%s",
                                    (a.e.tenant,)).fetchone()[0] == 1
