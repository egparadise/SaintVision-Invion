"""Run the unmodified TypeScript consumer against real authenticated Uvicorn."""
from pathlib import Path

import httpx
import pytest
from playwright.sync_api import sync_playwright
from test_approvals import approval
from test_control_api import api
from test_five_node_http_adapter_live import LiveServer


@pytest.mark.postgres
def test_existing_stream_consumer(api):
    live = LiveServer(api.client.app)
    live.start()
    try:
        with sync_playwright() as pw:
            browser = pw.chromium.launch()
            page = browser.new_page()
            errors = []
            page.on("pageerror", lambda exc: errors.append(type(exc).__name__))
            page.route(live.origin+"/test", lambda r: r.fulfill(content_type="text/html", body="<title>SSE</title>"))
            page.route(live.origin+"/client.js", lambda r: r.fulfill(
                content_type="text/javascript", body=Path("dist/sse/sse-client.js").read_text()))
            page.goto(live.origin+"/test")
            page.set_extra_http_headers({"Authorization": api.headers()["Authorization"]})
            url = api.url+"/runs/"+api.run["runId"]+"/events"
            page.evaluate("""async url => {
              const {SseStreamManager} = await import("/client.js");
              window.framesSeen = [];
              window.manager = new SseStreamManager(url);
              manager.on("inv.event", e => framesSeen.push(e));
              manager.start();
            }""", url)
            page.wait_for_function("framesSeen.length >= 3")
            page.evaluate("manager.stop()")
            before = page.evaluate("framesSeen")
            assert [e["data"]["sequence"] for e in before] == [1, 2, 3]
            reply = httpx.post(live.origin+url.removesuffix("events")+"cancel", headers=api.headers(),
                                    json={"expectedVersion":api.run["version"]})
            assert reply.status_code == 200
            with page.expect_request(lambda r: r.url.endswith("/events")) as request:
                page.evaluate("manager.start()")
            assert request.value.headers["last-event-id"] == before[-1]["id"]
            page.wait_for_function("framesSeen.some(e=>e.data.eventType==='inv.run.cancel_requested')")
            page.evaluate("manager.stop()")
            frames = page.evaluate("framesSeen")
            assert len({e["id"] for e in frames}) == len(frames) > len(before)
            for index, event in enumerate(frames, 1):
                data = event["data"]
                assert event["id"] == data["id"] and data["sequence"] == index
                assert event["occurredAt"] == data["occurredAt"] and data["serverTime"]
                assert data["runId"] == api.run["runId"] and "payload" not in data
            assert not errors
            browser.close()
    finally:
        live.stop()
