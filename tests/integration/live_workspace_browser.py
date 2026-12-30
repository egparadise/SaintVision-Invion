"""Production-compiled workspace components served alongside a configured ASGI server."""
from contextlib import contextmanager
import json
import os
from pathlib import Path
import socket
import threading
import time


@contextmanager
def browser_server(a, *, recover=False):
    from playwright.sync_api import sync_playwright
    from saintvision.server import create_app
    from starlette.staticfiles import StaticFiles
    import uvicorn

    path = Path(os.environ["INV_API_CONFIG"])
    config = json.loads(path.read_bytes())
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        origin = f"http://127.0.0.1:{sock.getsockname()[1]}"
        config["allowedOrigins"] = [origin]
        if recover:
            config["workspace"].update(snapshotObjectRoot=str(a.storage.provider.root),
                                       restoreRoot=str(path.parent / "restores"))
        path.write_text(json.dumps(config))
        app = create_app()
        app.mount("/ui", StaticFiles(directory="apps/web/dist/live"))
        server = uvicorn.Server(uvicorn.Config(app, log_level="error", access_log=False))
        thread = threading.Thread(target=server.run, kwargs={"sockets":[sock]}, daemon=True)
        thread.start()
        try:
            deadline = time.monotonic()+15
            while not server.started and thread.is_alive() and time.monotonic() < deadline:
                time.sleep(0.05)
            assert server.started
            with sync_playwright() as pw:
                browser = pw.chromium.launch()
                def open_page(actor="requester", existing=None):
                    page = existing or browser.new_page()
                    page.set_default_timeout(12000)
                    if existing is None:
                        page.on("response", lambda r: print("HTTP",r.status,r.request.method,
                            r.url.split("?")[0].split("/")[-1] if r.url.split("/")[-1] in
                            {"start","prepare","enqueue","current","files","git","votes","apply","reconcile"} else "other")
                            if r.status >= 400 else None)
                    page.goto(origin+"/ui/workspace.html")
                    page.evaluate("input => window.openLiveWorkspace(input)", dict(
                        token=a.jwt.token(actor),projectId=a.e.project,runId=a.run["runId"],
                        workspaceId=a.workspace_id,editor=not recover))
                    return page
                try:
                    yield open_page
                finally:
                    browser.close()
        finally:
            server.should_exit = True
            thread.join(10)
            assert not thread.is_alive()


def publish_in_browser(a, seed, provider):
    from playwright.sync_api import expect
    with browser_server(a) as page_for:
        page = page_for()
        page.get_by_label("체크아웃 번호").fill(a.checkout_id)
        page.get_by_role("button", name="체크아웃 열기").click()
        from hashlib import sha256
        original = "print('synthetic')\n"
        stale = page_for()
        stale.get_by_label("체크아웃 번호").fill(a.checkout_id)
        stale.get_by_role("button", name="체크아웃 열기").click()
        expect(stale.get_by_test_id("workspace-buffer")).to_have_value(original)
        stale.get_by_test_id("workspace-buffer").fill(original + "\n\n")
        for content in (original + "\n", original):
            page.get_by_test_id("workspace-buffer").fill(content)
            with page.expect_response(lambda r:r.url.endswith("/files") and r.request.method=="POST") as saved:
                page.get_by_test_id("editor-save-btn").click()
            assert saved.value.status == 200
            assert saved.value.json()["snapshot"]["files"][0]["sha256"] == sha256(content.encode()).hexdigest()
            expect(page.get_by_test_id("editor-save-success-notice")).to_be_visible()
        with stale.expect_response(lambda r:r.url.endswith("/files") and r.request.method=="POST") as conflict:
            stale.get_by_test_id("editor-save-btn").click()
        assert conflict.value.status == 409
        expect(stale.get_by_test_id("editor-save-error-banner")).to_be_visible()
        stale.close()
        page.get_by_test_id("git-propose").click()
        page.get_by_test_id("git-remote-alias-input").fill("sample")
        page.get_by_test_id("commit-base-input").fill(seed)
        page.get_by_test_id("commit-submit-btn").click()
        operation = page.get_by_test_id("git-id").inner_text()
        for count, actor in enumerate(("alice","bob"),1):
            voter = page_for(actor)
            voter.get_by_label("Git 제안 번호").fill(operation)
            voter.get_by_role("button",name="Git 제안 열기").click()
            expect(voter.get_by_test_id("git-id")).to_have_text(operation)
            voter.get_by_role("button",name="Git 제안 승인").click()
            expect(voter.get_by_test_id("workspace-git-operation")).to_contain_text(f"승인 {count}/2")
            assert provider.head() == seed
            voter.close()
        page_for(existing=page)
        expect(page.get_by_test_id("git-id")).to_have_text(operation)
        page.get_by_role("button",name="Git 제안 적용").click()
        expect(page.get_by_test_id("workspace-git-phase")).not_to_have_text("pending")
        if page.get_by_test_id("workspace-git-phase").inner_text() == "dispatched":
            page.get_by_role("button",name="원격 Git 결과 확인").click()
        expect(page.get_by_test_id("workspace-git-phase")).to_have_text("completed")
        return page.get_by_test_id("git-result").inner_text()


def publication_checkout(a, tmp_path):
    """Use the same real Python execution and fenced restore as the resume lane."""
    from uuid import uuid4
    from inv.dispatch import DeliveryQueue
    from inv.leases import fence
    from inv.workspace_files import PrivateTree, RestoreGenerations
    from inv.workspace_recovery import WorkspaceRecovery
    from test_workspace_start import prepare, enqueue, run
    from test_workspace_api import approve

    source = tmp_path / "publication-source"
    source.mkdir(mode=0o700)
    (source / "src").mkdir(mode=0o700)
    file = source / "src/main.py"
    file.write_bytes(b"print('checkpoint')\n")
    file.chmod(0o600)
    root = tmp_path / "restores"
    root.mkdir(mode=0o700)
    recovery = WorkspaceRecovery(a.storage, RestoreGenerations(root))
    a.prepare_input["workload"]["command"] = ["/usr/local/bin/python3", "-B", "-c", "raise SystemExit(7)"]
    prepare(a)
    approve(a)
    initial = enqueue(a)
    assert initial.status_code == 202
    queue = DeliveryQueue(a.e.db)
    delivery = queue.acquire(a.e.tenant,command_id=initial.json()["commandId"])
    assert delivery is not None
    with a.e.db.transaction(a.e.tenant) as conn:
        leases = conn.execute(
            "SELECT * FROM inv.resource_leases WHERE run_id=%s AND released_at IS NULL",
            (a.run["runId"],)).fetchall()
    step = a.prepare_input["stepId"]
    args = (a.e.tenant,a.e.project,a.run["runId"])
    recovery.checkpoint(*args,a.workspace_id,step,PrivateTree(source),
                        proofs={r["lease_id"]:fence(r) for r in leases})
    receipt = a.delivery.deliver(delivery.node,delivery.envelope)["receipt"]
    assert receipt["processStarted"] and receipt["exitCode"] == 7
    assert queue.finish(delivery) == "stopped"
    current = run(a)
    row = a.e.runs.transition(a.e.tenant,a.run["runId"],"recovering",expected_version=current["version"])
    rid, a.checkout_id = str(uuid4()), str(uuid4())
    recovery.restore(*args,a.workspace_id,1,step,rid,expected_version=row["version"])
    recovery.checkout(*args,rid,a.checkout_id,a.working,expected_version=row["version"])
