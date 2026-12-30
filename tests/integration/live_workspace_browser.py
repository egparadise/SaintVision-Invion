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
        app.mount("/ui", StaticFiles(directory="apps/web/dist-live"))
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
