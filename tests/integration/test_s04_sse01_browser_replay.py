"""Disposable Chromium + real ControlPlane + real PostgreSQL SSE-01 replay verification.

Proves end-to-end against the real product SSE endpoint
(GET /v1/projects/{project}/runs/{run_id}/events backed by real PostgreSQL inv.outbox):
1. Browser logs into /studio via real PKCE flow and opens RunDetail Timeline tab.
2. SseStreamManager authenticates with in-memory Bearer token and renders live inv.event rows.
3. On clean stream EOF, SseStreamManager automatically reconnects sending Last-Event-ID.
4. When the exact same real inv.outbox event ID arrives twice on the wire across reconnect,
   the 1,000-entry RingBuffer deduplicates it so the browser renders exactly one DOM row per ID.
5. Negative control (SSE01_EXPECT_DUPLICATE=1 with dedup disabled in sse-client.ts):
   the exact same wire replay exposes the duplicate as 2 rendered DOM rows.
"""

from __future__ import annotations

from collections import Counter
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import socket
import subprocess
from threading import Event, Lock, Thread
import time
from uuid import uuid4

import httpx
import psycopg
import pytest

from test_approvals import approval, request  # noqa: F401
from test_approval_browser import ROOT, browser_page, pytestmark  # noqa: F401
from test_configured_server import running_server
from test_control_api import api  # noqa: F401
from test_server_container import business_login  # noqa: F401
from test_studio_browser import studio_business, synthetic_idp  # noqa: F401


_HOP_BY_HOP = frozenset({
    "connection",
    "keep-alive",
    "proxy-authenticate",
    "proxy-authorization",
    "te",
    "trailers",
    "transfer-encoding",
    "upgrade",
    "host",
    "content-encoding",
    "content-length",
})


@contextmanager
def sse_replay_proxy(upstream_base_url: str, target_run_id: str, on_before_replay):
    """Transparent loopback HTTP proxy that captures real wire SSE IDs and triggers one
    clean-EOF disconnect followed by an at-least-once cursor rollback replay against real CP."""

    upstream = str(upstream_base_url).rstrip("/")
    lock = Lock()
    stop_event = Event()
    conn1_closed = Event()
    conn2_replayed = Event()
    state: dict[str, object] = {
        "conn1_delivered": False,
        "conn1_ids": [],
        "conn2_started": False,
        "mutation_triggered": False,
        "connections": [],
        "aborted_strictmode_count": 0,
    }

    class ProxyHandler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.0"

        def log_message(self, *args):
            pass

        def _forward_headers(self) -> dict[str, str]:
            out: dict[str, str] = {}
            for name, value in self.headers.items():
                if name.lower() in _HOP_BY_HOP:
                    continue
                out[name] = value
            return out

        def _handle_regular(self, method: str) -> None:
            length = int(self.headers.get("Content-Length", "0") or "0")
            body = self.rfile.read(length) if length > 0 else b""
            with httpx.Client(trust_env=False, timeout=30.0) as client:
                resp = client.request(
                    method,
                    upstream + self.path,
                    headers=self._forward_headers(),
                    content=body if length > 0 else None,
                )
            self.send_response(resp.status_code)
            for name, value in resp.headers.items():
                if name.lower() in _HOP_BY_HOP:
                    continue
                self.send_header(name, value)
            self.send_header("Content-Length", str(len(resp.content)))
            self.end_headers()
            if resp.content:
                self.wfile.write(resp.content)

        def _handle_sse(self) -> None:
            headers = self._forward_headers()
            client_last_event_id = self.headers.get("Last-Event-ID")
            auth_present = bool(self.headers.get("Authorization", "").startswith("Bearer "))

            with lock:
                is_replay_conn = bool(state["conn1_delivered"]) and not bool(state["conn2_started"])
                if is_replay_conn:
                    state["conn2_started"] = True
                    conn1_ids = list(state["conn1_ids"])
                else:
                    conn1_ids = []

            forwarded_last_event_id = client_last_event_id
            if is_replay_conn:
                with lock:
                    if not state["mutation_triggered"]:
                        state["mutation_triggered"] = True
                        try:
                            on_before_replay()
                        except Exception as exc:
                            state["replay_error"] = repr(exc)
                            raise
                # Roll back upstream cursor to conn1_ids[0] so REAL ControlPlane + REAL PG outbox
                # re-emits conn1_ids[1:] a second time on the wire plus the newly committed event.
                # Strip any case-variant last-event-id header from Vite proxy before overriding.
                forwarded_last_event_id = conn1_ids[0]
                headers = {k: v for k, v in headers.items() if k.lower() != "last-event-id"}
                headers["Last-Event-ID"] = forwarded_last_event_id

            emitted_ids: list[str] = []
            record = {
                "role": "reconnect-replay" if is_replay_conn else "initial",
                "authorizationPresent": auth_present,
                "clientLastEventId": client_last_event_id,
                "forwardedLastEventId": forwarded_last_event_id,
                "emittedIds": emitted_ids,
                "closedCleanly": False,
            }

            try:
                with httpx.Client(trust_env=False, timeout=httpx.Timeout(30.0, read=30.0)) as client:
                    with client.stream("GET", upstream + self.path, headers=headers) as resp:
                        self.send_response(resp.status_code)
                        for name, value in resp.headers.items():
                            if name.lower() in _HOP_BY_HOP:
                                continue
                            self.send_header(name, value)
                        self.end_headers()
                        self.wfile.flush()

                        if resp.status_code != 200:
                            data = resp.read()
                            if data:
                                self.wfile.write(data)
                                self.wfile.flush()
                            return

                        for line in resp.iter_lines():
                            if stop_event.is_set():
                                break
                            if line.startswith("id: "):
                                emitted_ids.append(line[4:].strip())
                            raw = (line + "\n").encode("utf-8")
                            self.wfile.write(raw)
                            self.wfile.flush()

                            if not is_replay_conn:
                                # Wait for all initial outbox events + keepalive flush, then close cleanly (EOF).
                                if len(emitted_ids) >= 2 and line == ": keepalive":
                                    self.wfile.write(b"\n")
                                    self.wfile.flush()
                                    time.sleep(0.2)
                                    record["closedCleanly"] = True
                                    with lock:
                                        if not state["conn1_delivered"]:
                                            state["conn1_delivered"] = True
                                            state["conn1_ids"] = list(emitted_ids)
                                            state["connections"].append(record)
                                    conn1_closed.set()
                                    return
                            else:
                                # Replay connection: once replayed IDs + newly committed event arrived and keepalive flushed.
                                if len(emitted_ids) >= len(conn1_ids) and line == ": keepalive":
                                    self.wfile.write(b"\n")
                                    self.wfile.flush()
                                    if not conn2_replayed.is_set():
                                        with lock:
                                            state["connections"].append(record)
                                        conn2_replayed.set()
                                    # Keep stream open briefly until test finishes reading DOM
                                    stop_event.wait(timeout=15.0)
                                    return
            except (BrokenPipeError, ConnectionResetError, OSError):
                # React StrictMode double-mount can abort the first pre-flight fetch before delivery.
                with lock:
                    if not is_replay_conn and not state["conn1_delivered"]:
                        state["aborted_strictmode_count"] = int(state["aborted_strictmode_count"]) + 1
                return

        def do_GET(self):
            if self.path.endswith(f"/runs/{target_run_id}/events"):
                self._handle_sse()
            else:
                self._handle_regular("GET")

        def do_POST(self):
            self._handle_regular("POST")

        def do_PUT(self):
            self._handle_regular("PUT")

        def do_DELETE(self):
            self._handle_regular("DELETE")

        def do_OPTIONS(self):
            self._handle_regular("OPTIONS")

    server = ThreadingHTTPServer(("127.0.0.1", 0), ProxyHandler)
    thread = Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield {
            "base_url": f"http://127.0.0.1:{server.server_port}",
            "state": state,
            "conn1_closed": conn1_closed,
            "conn2_replayed": conn2_replayed,
            "stop_event": stop_event,
        }
    finally:
        stop_event.set()
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)


def _git_sha() -> str:
    try:
        return subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=str(ROOT), text=True).strip()
    except Exception:
        return "unknown"


def test_s04_sse01_real_browser_wire_duplicate_and_reconnect(studio_business, tmp_path):
    """Prove SSE-01 end-to-end against real PG inv.outbox, real ControlPlane SSE, and real Chromium."""
    from playwright.sync_api import expect

    expect_duplicate = os.getenv("SSE01_EXPECT_DUPLICATE") == "1"
    a = studio_business
    row = request(a)
    run_id = row["runId"]

    with psycopg.connect(a.e.owner) as conn:
        initial_outbox = conn.execute(
            "SELECT sequence, event_type FROM inv.outbox WHERE run_id=%s ORDER BY sequence",
            (run_id,),
        ).fetchall()
    assert len(initial_outbox) >= 2, f"Expected >=2 initial outbox rows, got {initial_outbox}"

    def trigger_real_post_disconnect_event():
        # Real PostgreSQL mutation producing a brand-new monotonic inv.outbox event on the same Run.
        a.control.cancel(a.people["requester"], a.e.project, run_id, row["runVersion"], str(uuid4()))

    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        vite_port = sock.getsockname()[1]
    origin = f"http://127.0.0.1:{vite_port}"

    with synthetic_idp(a.jwt, origin) as (config, idp_obs), \
         running_server(a.e, tmp_path, a.jwt, allowed_origins=[origin], business=True) as server, \
         sse_replay_proxy(server.base_url, run_id, trigger_real_post_disconnect_event) as proxy, \
         browser_page(proxy["base_url"], vite_port, entry="/studio", config=config) as page:

        browser_errors: list[str] = []
        page.on("pageerror", lambda err: browser_errors.append(str(err)))

        # 1. Real PKCE login into /studio
        expect(page.get_by_role("heading", name="SaintVision 로그인")).to_be_visible()
        with page.expect_response(lambda r: r.url.endswith("/v1/session")) as sess_resp, \
             page.expect_response(lambda r: r.url.endswith("/v1/projects")) as proj_resp:
            page.get_by_role("button", name="조직 계정으로 로그인").click()
        assert idp_obs == ["valid PKCE exchange"]
        assert sess_resp.value.status == 200 and proj_resp.value.status == 200
        expect(page.get_by_role("combobox", name="프로젝트", exact=True)).to_have_value(a.e.project)

        # 2. Navigate to Runs list and open the real Run's RunDetail (Tab 1: Timeline)
        page.get_by_role("button", name="Runs 실행", exact=True).click()
        select_btn = page.get_by_test_id(f"run-select-btn-{run_id}")
        expect(select_btn).to_be_visible()
        select_btn.click()

        expect(page.get_by_test_id("run-timeline-stream-panel")).to_be_visible()

        # 3. Wait for real Connection 1 delivery + clean EOF disconnect + automatic reconnect + replay
        assert proxy["conn1_closed"].wait(timeout=15.0), "Initial SSE connection did not deliver and close"
        assert proxy["conn2_replayed"].wait(timeout=15.0), "Browser did not reconnect and receive replayed SSE stream"

        connections = proxy["state"]["connections"]
        assert len(connections) >= 2, f"Expected >=2 SSE connections, got {connections}"
        conn1, conn2 = connections[0], connections[1]

        assert conn1["authorizationPresent"] is True
        assert conn1["clientLastEventId"] is None
        assert len(conn1["emittedIds"]) >= 2

        replayed_id = conn1["emittedIds"][-1]
        assert conn2["authorizationPresent"] is True
        assert conn2["clientLastEventId"] == replayed_id, (
            f"Browser must send Last-Event-ID={replayed_id} on reconnect, got {conn2['clientLastEventId']}"
        )
        assert replayed_id in conn2["emittedIds"], (
            f"Expected replayed_id {replayed_id} on wire in conn2, got {conn2['emittedIds']}"
        )
        new_ids = [eid for eid in conn2["emittedIds"] if eid not in conn1["emittedIds"]]
        assert len(new_ids) >= 1, f"Expected >=1 new post-disconnect outbox event, got conn2={conn2['emittedIds']}"
        newest_id = new_ids[-1]

        # Wait for the brand-new post-reconnect event to render in the actual Chromium DOM.
        expect(page.locator(f'[data-testid="run-timeline-event"][data-event-id="{newest_id}"]')).to_have_count(
            1, timeout=10000
        )

        # Capture actual rendered DOM rows
        dom_events = page.locator('[data-testid="run-timeline-event"]').evaluate_all(
            """(els) => els.map((el) => ({
                id: el.getAttribute('data-event-id'),
                sequence: Number(el.getAttribute('data-sequence')),
                eventType: el.getAttribute('data-event-type'),
                text: el.textContent || ''
            }))"""
        )

        wire_all_ids = conn1["emittedIds"] + conn2["emittedIds"]
        wire_counts = dict(Counter(wire_all_ids))
        dom_counts = dict(Counter(ev["id"] for ev in dom_events))
        dom_sequences = [ev["sequence"] for ev in dom_events]

        assert wire_counts[replayed_id] == 2, f"Expected {replayed_id} twice on wire, got {wire_counts}"
        assert wire_counts[newest_id] == 1, f"Expected {newest_id} once on wire, got {wire_counts}"

        # Save screenshot and source-bound evidence receipt BEFORE negative-control assertions
        out_dir = ROOT / ".work"
        out_dir.mkdir(exist_ok=True)
        shot_name = "s04-sse01-dedup-disabled-control.png" if expect_duplicate else "s04-sse01-dedup-enabled.png"
        page.screenshot(path=str(out_dir / shot_name), full_page=True)

        receipt = {
            "schemaVersion": "1.0.0",
            "kind": "s04-fe-sse01-browser-replay-observation",
            "referenceOnly": True,
            "operationalAcceptanceAssessed": False,
            "mode": "dedup-disabled-negative-control" if expect_duplicate else "dedup-enabled-product",
            "sourceHeadSha": _git_sha(),
            "runId": run_id,
            "replayedEventId": replayed_id,
            "newPostReconnectEventId": newest_id,
            "wireConnections": connections,
            "wireIdCounts": wire_counts,
            "domEvents": dom_events,
            "domIdCounts": dom_counts,
            "domSequences": dom_sequences,
            "abortedStrictModeConnections": proxy["state"]["aborted_strictmode_count"],
            "browserPageErrors": browser_errors,
            "screenshot": shot_name,
        }
        receipt_path = Path(
            os.getenv(
                "SSE01_EVIDENCE_OUT",
                str(out_dir / ("s04-sse01-control.json" if expect_duplicate else "s04-sse01-product.json")),
            )
        )
        receipt_path.parent.mkdir(parents=True, exist_ok=True)
        receipt_path.write_text(json.dumps(receipt, indent=2) + "\n", encoding="utf-8")

        assert browser_errors == [], f"Unexpected browser page errors: {browser_errors}"

        if expect_duplicate:
            # Negative control: disabling RingBuffer dedup MUST expose the duplicate in the browser DOM!
            assert dom_counts[replayed_id] == 2, (
                f"Negative control expected duplicate DOM count 2 for {replayed_id}, got {dom_counts}"
            )
            assert len(dom_events) > len(set(ev["id"] for ev in dom_events))
        else:
            # Product code: same event ID arrived twice on the wire, but rendered EXACTLY ONCE!
            assert dom_counts[replayed_id] == 1, (
                f"Expected deduplicated DOM count 1 for {replayed_id}, got {dom_counts}"
            )
            assert all(count == 1 for count in dom_counts.values()), f"Duplicate DOM entries found: {dom_counts}"
            assert dom_sequences == sorted(set(dom_sequences)), f"DOM sequences not strictly monotonic: {dom_sequences}"
            assert len(dom_events) == len(set(wire_all_ids)), (
                f"Expected {len(set(wire_all_ids))} unique rendered rows, got {len(dom_events)}"
            )
