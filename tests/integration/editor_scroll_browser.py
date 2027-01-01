"""Run with Python, Playwright Chromium, Pillow and apps/web's npm ci dependencies."""
import io
import json
import subprocess
import tempfile
from pathlib import Path

from PIL import Image
from playwright.sync_api import sync_playwright

WEB = Path(__file__).resolve().parents[2] / "apps/web"
ENTRY = r"""
import React from 'react';
import {createRoot} from 'react-dom/client';
import './src/index.css';
import {MonacoWorkspaceEditor} from './src/features/editor/MonacoWorkspaceEditor';
const text = Array.from({length: 501}, (_, i) =>
  String(i + 1) + (i === 120 ? ' abc '.repeat(300) : '')).join('\r\n');
const view = {
  projectId:'p',runId:'r',checkoutId:'c',revision:1,sha256:'a'.repeat(64),readOnly:false,
  snapshot:{format:'workspace-snapshot:1',workspaceId:'w',files:[{
    path:'x.txt',sha256:'b'.repeat(64),sizeBytes:text.length,executable:false,dataBase64:btoa(text)
  }]}
};
createRoot(document.getElementById('root')).render(
  <MonacoWorkspaceEditor projectId="p" runId="r" checkoutId="c" workspaceId="w" initialView={view}/>
);
"""
BUILD = """
require('esbuild').buildSync({
  stdin:{contents:require('fs').readFileSync(0,'utf8'),loader:'tsx',resolveDir:process.cwd()},
  tsconfig:'tsconfig.app.json',bundle:true,outfile:process.argv[1],
  define:{'import.meta.env':'{}','process.env.NODE_ENV':'"production"'}
})
"""
HTML = """<!doctype html><meta charset=utf-8><link rel=stylesheet href="/app.css">
<style>textarea::selection { background: #00ff00; color: black }</style>
<div id="root"></div><script src="/app.js"></script>"""


def painted_line(page, buffer, number, scroll):
    # The native textarea has no DOM rows. Locate the selected digits in its rendered pixels.
    buffer.evaluate("""(el, [n, top]) => {
      const lines = el.value.split('\\n');
      const offset = lines.slice(0, n-1).reduce((sum, line) => sum+line.length+1, 0);
      el.focus();
      el.setSelectionRange(offset, offset+String(n).length);
      el.scrollLeft = 0;
      el.scrollTop = top;
    }""", [number, scroll])
    page.evaluate("() => new Promise(done => requestAnimationFrame(() => requestAnimationFrame(done)))")
    image = Image.open(io.BytesIO(page.screenshot(scale="css"))).convert("RGB")
    x, y, w, h, middle, top = buffer.evaluate("""(el,n) => {
      const r = el.getBoundingClientRect();
      const row = [...el.previousElementSibling.querySelectorAll('div')].find(
        item => !item.children.length && item.textContent === String(n));
      const rect = row.getBoundingClientRect();
      return [r.x,r.y,r.width,r.height,rect.y+rect.height/2,el.scrollTop];
    }""", number)
    ratio = image.width / page.evaluate("innerWidth")
    x, y, w, h, middle = (v * ratio for v in (x, y, w, h, middle))
    assert w > 36 and h > 80 and x + w <= image.width + 1, (x, y, w, h, image.size)
    patch = image.crop((round(x), round(y), round(x + w), round(y + h)))
    green = [i // patch.width for i, pixel in enumerate(patch.get_flattened_data()) if pixel == (0, 255, 0)]
    assert green, (number, top, middle, image.size)
    actual = round(y) + (min(green) + max(green) + 1) / 2
    print(f"row={number} scroll={top} gutter={middle:.2f} painted={actual:.2f}", flush=True)
    assert abs(middle - actual) <= 1.5, (number, middle, actual)


def check(page, worker, width, zoom):
    page.set_viewport_size({"width": width, "height": 1050})
    page.goto("http://editor.test/")
    worker.evaluate("""async z => {
        const [tab] = await chrome.tabs.query({active: true, currentWindow: true});
        await chrome.tabs.setZoom(tab.id, z);
    }""", zoom)
    page.wait_for_function("z => Math.abs(devicePixelRatio - z) < .01", arg=zoom, timeout=4000)
    print(f"viewport={width} zoom={zoom}", flush=True)
    buffer = page.get_by_test_id("workspace-buffer")
    buffer.wait_for()
    assert buffer.evaluate("el => el.scrollWidth > el.clientWidth && el.value.split('\\n').length === 501")
    for n, scroll in [(1, 0), (122, 2357), (310, 6143), (501, 99999), (1, 0)]:
        painted_line(page, buffer, n, scroll)

    page.get_by_role("button", name="변경 비교").click()
    body = page.get_by_test_id("diff-content-body")
    body.evaluate("el => el.scrollTop = 2357")
    assert body.evaluate("el => el.scrollTop > 0")
    for index in (120, 121):
        row = page.get_by_test_id(f"diff-line-{index}")
        assert row.evaluate("""(el, n) => {
            const [old, next, , text] = el.children;
            const y = node => {
              const range = document.createRange();
              range.selectNodeContents(node);
              return range.getBoundingClientRect().top;
            };
            return old.textContent === String(n) && next.textContent === String(n)
              && text.textContent.split(' ')[0] === String(n)
              && Math.abs(y(old) - y(text)) <= 1 && Math.abs(y(next) - y(text)) <= 1;
        }""", index + 1)
    print("diff aligned", flush=True)


def main():
    with tempfile.TemporaryDirectory() as folder, sync_playwright() as pw:
        tmp = Path(folder)
        subprocess.run(["node", "-e", BUILD, str(tmp / "app.js")], input=ENTRY, text=True, cwd=WEB, check=True)
        ext = tmp / "zoom"
        ext.mkdir()
        (ext / "manifest.json").write_text(json.dumps({
            "name": "Editor zoom test", "version": "1", "manifest_version": 3,
            "background": {"service_worker": "worker.js"},
        }))
        (ext / "worker.js").write_text("chrome.runtime.onInstalled.addListener(() => {});")
        browser = pw.chromium.launch_persistent_context(
            tmp / "profile", channel="chromium", headless=True,
            args=[f"--disable-extensions-except={ext}", f"--load-extension={ext}"],
        )
        page = browser.pages[0]
        worker = (browser.service_workers or [browser.wait_for_event("serviceworker")])[0]
        assets = {"/": ("text/html", HTML), "/app.js": ("text/javascript", (tmp / "app.js").read_bytes()),
                  "/app.css": ("text/css", (tmp / "app.css").read_bytes())}

        def serve(route):
            mime, body = assets[route.request.url.removeprefix("http://editor.test")]
            route.fulfill(content_type=mime + "; charset=utf-8", body=body)

        page.route("http://editor.test/**", serve)
        page.on("pageerror", lambda error: print(error, flush=True))
        for width, zoom in [(1280, 1), (1280, 1.25), (390, 1), (390, 1.25)]:
            check(page, worker, width, zoom)
        browser.close()


if __name__ == "__main__":
    main()
