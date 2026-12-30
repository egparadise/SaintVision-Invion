"""Production-compiled workspace components served alongside a configured ASGI server."""
from contextlib import contextmanager
import json
import os
from pathlib import Path
import socket
import threading
import time


@contextmanager
def browser_server(a, *, recover=False, result=False):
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
        if recover or result:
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
                def open_page(actor="requester", existing=None, approver=False, editor=None, before=None):
                    page = existing or browser.new_page()
                    page.set_default_timeout(12000)
                    if existing is None:
                        page.on("response", lambda r: print("HTTP",r.status,r.request.method,
                            r.url.split("?")[0].split("/")[-1] if r.url.split("/")[-1] in
                            {"start","prepare","enqueue","current","files","git","votes","apply","reconcile"} else "other")
                            if r.status >= 400 else None)
                    if before:
                        before(page)
                    page.goto(origin+"/ui/workspace.html")
                    page.evaluate("input => window.openLiveWorkspace(input)", dict(
                        token=a.jwt.token(actor),projectId=a.e.project,runId=a.run["runId"],
                        workspaceId=a.workspace_id,editor=not recover if editor is None else editor, result=result and not approver and editor is None,
                        approver=a.jwt.subject(actor) if approver else None))
                    return page
                try:
                    yield open_page
                finally:
                    browser.close()
        finally:
            server.should_exit = True
            thread.join(10)
            assert not thread.is_alive()
