"""Verify two gateway observations through the built service worker and Vite preview proxy."""
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import os
from pathlib import Path
import socket
import threading
import time
from urllib.error import URLError
from urllib.request import urlopen

from playwright.sync_api import sync_playwright

if __package__:
    from .vf_browser_vite import start_vite, stop_vite
else:
    from vf_browser_vite import start_vite, stop_vite

WEB = Path(__file__).resolve().parents[1] / "apps/web"


def main():
    calls = []

    class Upstream(BaseHTTPRequestHandler):
        def do_GET(self):
            if self.path != "/healthz":
                self.send_error(404)
                return
            calls.append(self.path)
            healthy = len(calls) == 1
            self.send_response(200 if healthy else 503)
            self.send_header("Content-Type", "application/json")
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(b'{"status":"ok"}' if healthy else b'{"status":"unavailable"}')

    with ThreadingHTTPServer(("127.0.0.1", 0), Upstream) as upstream:
        threading.Thread(target=upstream.serve_forever, daemon=True).start()
        try:
            probe = socket.socket()  # bound but not listening, so nothing else is given this port before its server starts
            probe.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            probe.bind(("127.0.0.1", 0))
            port = probe.getsockname()[1]
            if os.name == "nt":
                probe.close()
            origin = f"http://127.0.0.1:{port}"
            preview = start_vite(
                WEB, port, preview=True,
                env={**os.environ, "VITE_API_PROXY_TARGET": f"http://127.0.0.1:{upstream.server_port}"},
            )
            try:
                deadline = time.monotonic() + 30
                while True:
                    assert preview.poll() is None, "Vite preview exited before readiness"
                    try:
                        with urlopen(origin + "/manifest.json", timeout=1):
                            break
                    except URLError:
                        if time.monotonic() >= deadline:
                            raise
                        time.sleep(0.1)
                with sync_playwright() as pw:
                    browser = pw.chromium.launch(channel="chrome", chromium_sandbox=True)
                    page = browser.new_page()
                    page.goto(origin + "/manifest.json")
                    page.evaluate("navigator.serviceWorker.register('/sw.js')")
                    page.wait_for_function("Boolean(navigator.serviceWorker.controller)")
                    statuses = page.evaluate("""async () => {
                        const url = '/gateway-healthz';
                        const options = {cache: 'no-store', credentials: 'omit'};
                        const first = await fetch(url, options);
                        // A previously installed worker may already have cached this healthy reply.
                        const oldCache = await caches.open('previous-health-observation');
                        await oldCache.put(url, first.clone());
                        return [first.status, (await fetch(url, options)).status];
                    }""")
                    assert statuses == [200, 503] and len(calls) == 2, (statuses, len(calls))
                    print("PASS: controlled page observed 200 then 503 from two upstream health requests")
            finally:
                stop_vite(preview)
        finally:
            upstream.shutdown()


if __name__ == "__main__":
    main()
