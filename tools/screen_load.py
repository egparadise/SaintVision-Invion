"""Read-only observer for PLAN-BACKEND-001. Never launches or cancels user work."""
from __future__ import annotations

import hashlib
import json
import math
import os
import signal
import time

from tools import run_five_node_release_load as plan
from tools.five_node_http_adapter import ApprovedHttpAdapter
from tools.placement_field_probe import FieldProbe
from tools.placement_load import now, save

require = plan._require
TARGETS = {"read": 300, "policy": 200, "event": 5000}
PATHS = ("runs", "runs/{id}", "runs/{id}/logs", "approvals")


class Observation(FieldProbe):
    """Attach only to the ten already authorized runs and named event probes."""

    def idle(self):
        self.running()

    def running(self):
        screen = self.manifest["screen"]
        ids, events = screen["runs"], screen["eventRuns"]
        with self.reader() as conn:
            rows = conn.execute("""
                SELECT r.run_id, s.node_id, s.command_id, s.container_id
                FROM inv.runs r JOIN inv.execution_sessions s USING(tenant_id,project_id,run_id)
                WHERE r.tenant_id=%s AND r.project_id=%s AND r.run_id=ANY(%s)
                  AND r.state='running' AND s.node_state='running' AND s.ended_reason IS NULL
                  AND s.container_id IS NOT NULL AND s.acked_sequence=s.last_sequence
                  AND s.acked_sequence>0 AND s.last_not_after>clock_timestamp()
                """, (self.tenant, self.project, ids)).fetchall()
            require(len(rows) == 10 and {r["run_id"] for r in rows} == set(ids)
                    and {r["node_id"] for r in rows} == set(self.workers)
                    and len({r["container_id"] for r in rows}) == 10, "running cohort differs")
            cohort = {r["run_id"]: (r["command_id"], r["container_id"]) for r in rows}
            require(cohort == getattr(self, "cohort", cohort), "execution changed")
            self.cohort = cohort
            self.node_for = {r["run_id"]: r["node_id"] for r in rows}
            other = conn.execute("""
                SELECT run_id,project_id,state FROM inv.runs WHERE tenant_id=%s
                AND state NOT IN ('succeeded','failed','cancelled') AND NOT(run_id=ANY(%s))
                """, (self.tenant, ids)).fetchall()
            require(all(r["project_id"] == self.project and r["run_id"] in events
                        and r["state"] == "draft" for r in other), "unrelated work")

    def decisions(self):
        from inv.approvals import Principal
        from inv.policy import action_digest
        from inv.sandbox import SandboxProfile
        from inv.tooling import NodePrincipal
        from inv.workspace_api import RestrictedWorkspaceRuntime

        screen = self.manifest["screen"]
        with self.reader() as conn:
            rows = conn.execute("""
                SELECT run_id, requester_id, action_digest, policy_version
                FROM inv.approval_requests
                WHERE tenant_id=%s AND project_id=%s AND run_id=ANY(%s) AND status='dispatched'
                """, (self.tenant, self.project, screen["runs"])).fetchall()
        require(len(rows) == 10 and {r["run_id"] for r in rows} == set(screen["runs"]),
                "missing policy inputs")
        replay = []
        for row in rows:
            rid = row["run_id"]
            node = self.node_for[rid]
            config = screen["profiles"][node]
            workload = screen["workloads"][rid]
            require(workload["projectId"] == self.project and workload["tenantId"] == self.tenant
                    and workload.get("targetNodeId", node) == node
                    and action_digest(workload) == row["action_digest"]
                    and config["policyVersion"] == row["policy_version"], "policy scope")
            profile = dict(config["profile"])
            for key in ("images", "executables"):
                profile[key] = frozenset(profile[key])
            runtime = RestrictedWorkspaceRuntime(
                None, profile=SandboxProfile(**profile), node=NodePrincipal(self.tenant, node),
                resources=config["resources"], signing_key=None, policy_version=row["policy_version"],
                client=None)
            replay.append((runtime, Principal(self.tenant, row["requester_id"]), workload))
        return replay

    def server_ms(self):
        with self.reader() as conn:
            return conn.execute("SELECT clock_timestamp() AS t").fetchone()["t"].timestamp()*1000

    def event(self, rid, item=None):
        with self.reader() as conn:
            row = conn.execute("""
                SELECT r.state, o.sequence, o.event_id, o.event_type, o.created_at
                FROM inv.runs r JOIN inv.outbox o USING(tenant_id,run_id)
                WHERE r.tenant_id=%s AND r.project_id=%s AND r.run_id=%s
                  AND (%s::uuid IS NULL OR o.event_id=%s::uuid)
                ORDER BY o.sequence DESC LIMIT 1""",
                (self.tenant, self.project, rid, item, item)).fetchone()
        require(row, "event unavailable")
        return row


# A blank same-origin page, no application scripts, no navigation with a token.
# Parse complete SSE frames in Chromium, recording the arrival before Python polling.
STREAM = r"""async ({url, token, rid, seq}) => {
  window.ev = null;
  const stream = await fetch(url, {redirect:'error', cache:'no-store',
    headers:{Authorization:'Bearer '+token,Accept:'text/event-stream'}});
  if (!stream.ok || !stream.headers.get('content-type')?.startsWith('text/event-stream'))
    throw Error('SSE unavailable');
  const reader = stream.body.pipeThrough(new TextDecoderStream()).getReader();
  (async () => {
    let buf = '';
    for (;;) {
      const {value, done} = await reader.read();
      if (done) throw Error('ended');
      buf += value;
      const blocks = buf.split(/\r?\n\r?\n/);
      buf = blocks.pop();
      for (const block of blocks) {
        const line = block.split(/\r?\n/).find(x=>x.startsWith('data:'));
        if (!line) continue;
        const item = JSON.parse(line.slice(5));
        if (item.runId !== rid) throw Error('scope');
        if (item.sequence <= seq) continue;
        if (item.eventType !== 'inv.run.state_changed') continue;
        window.ev = {received:Date.now(), id:item.eventId, sequence:item.sequence,
                     occurredAt:item.occurredAt ?? null};
        await reader.cancel();
        return;
      }
    }
  })().catch(()=>{if (!window.ev) window.ev = {error:true}});
}"""


def clock_pair(page, probe):
    left = page.evaluate("Date.now()")
    server = probe.server_ms()
    right = page.evaluate("Date.now()")
    require(right >= left, "browser clock reversed")
    return dict(offsetMs=server-(left+right)/2, uncertaintyMs=(right-left)/2+1)


def observe_event(page, probe, http, base, rid, guard, ready, index):
    initial = probe.event(rid)
    require(initial["state"] == "draft", "expected dedicated draft")
    pair = clock_pair(page, probe)
    guard()
    page.evaluate(STREAM, dict(url=base+"runs/"+rid+"/events", token=http.tokens.current(),
                               rid=rid, seq=initial["sequence"]))
    guard()
    require(probe.event(rid)["sequence"] == initial["sequence"], "premature event")
    ready(index)
    while True:
        guard()
        probe.running()
        item = page.evaluate("window.ev")
        if item is not None:
            break
        page.wait_for_timeout(100)
    require(not item.get("error"), "stream closed")
    row = probe.event(rid, item["id"])
    require(row["event_type"] == "inv.run.state_changed"
            and row["sequence"] == item["sequence"] > initial["sequence"]
            and row["state"] == "cancelled", "wrong event")
    after = clock_pair(page, probe)
    error = max(pair["uncertaintyMs"], after["uncertaintyMs"]) + abs(
        pair["offsetMs"]-after["offsetMs"])
    received = item["received"]+pair["offsetMs"]
    created = row["created_at"].timestamp()*1000
    require(received >= created, "invalid event order")
    return dict(kind="event", index=index, receivedBrowserMs=item["received"],
                outboxMs=created, referenceMs=received-created, clock=pair, endClock=after,
                uncertaintyMs=error, occurredAt=item["occurredAt"],
                eventHash=hashlib.sha256(item["id"].encode()).hexdigest())


def summarize(rows, expected, complete):
    metrics = {}
    for key, target in TARGETS.items():
        group = [r for r in rows if r["kind"] == key]
        values = sorted(r["referenceMs"] for r in group if "referenceMs" in r)
        require(all(math.isfinite(v) and v >= 0 for v in values), "bad time")
        full = complete and len(values) == len(group) == expected[key] > 0
        p95 = values[math.ceil(.95*len(values))-1] if values else None
        # Local policy evaluation and the DB clock bridge cannot attest production
        # PDP latency or a browser's occurredAt/serverTime contract.
        metrics[key] = dict(targetMs=target, expected=expected[key], observed=len(values),
                            referenceP95Ms=p95, referenceAboveTarget=p95 > target if full else None,
                            status="COLLECTED" if full and key == "read" else "UNMEASURED",
                            source={"read": "browser-http", "policy": "workspace-policy-replay",
                                    "event": "outbox-to-browser"}[key])
    return metrics


def collect(probe, http, journal, guard, ready):
    from playwright.sync_api import sync_playwright

    spec = probe.manifest["screen"]
    base = http.base_url + "/v1/projects/" + probe.project + "/"
    rows = []
    expected = dict(read=120, policy=30, event=len(spec["eventRuns"]))
    result = dict(schemaVersion="screen-observation:1", status="UNMEASURED",
                  manifestSha256=plan._digest(probe.manifest), startedAt=now().isoformat(),
                  sourceSha=probe.manifest["sourceSha"], formalAcceptance=False, complete=False,
                  reasons=["NO_LIVE_PDP_TIMING", "NO_SSE_SERVER_TIME"], samples=rows)

    def record(row):
        rows.append(row)
        with (journal / "samples.jsonl").open("a", encoding="utf8") as stream:
            stream.write(json.dumps(row, allow_nan=False)+"\n")
            stream.flush()
            os.fsync(stream.fileno())

    stage = "preflight"
    started = time.monotonic()
    try:
        guard()
        probe.preflight()
        guard()
        stage = "policy-input"
        decisions = probe.decisions()
        stage = "browser"
        with sync_playwright() as pw:
            browser = pw.chromium.launch()
            page = browser.new_page(service_workers="block")
            blank = http.base_url + "/__screen_observer__"
            page.route(blank, lambda route: route.fulfill(status=200, content_type="text/html",
                                                          body="<!DOCTYPE html><title>Observer</title>"))
            page.goto(blank)
            for i in range(30):
                stage = "cohort"
                guard()
                probe.running()
                stage = "policy"
                guard()
                runtime, actor, workload = decisions[i % 10]
                start = time.perf_counter_ns()
                result_policy = runtime.policy(actor, workload, for_approval=True)
                elapsed = (time.perf_counter_ns()-start)/1e6
                require(result_policy.decision["effect"] == "require_approval", "unexpected policy")
                record(dict(kind="policy", index=i, referenceMs=elapsed))
                for route in PATHS:
                    stage = "read"
                    guard()
                    url = base + route.format(id=spec["runs"][i % 10])
                    sample = page.evaluate("""async ({url,token}) => {
                        const t = performance.now();
                        const res = await fetch(url, {redirect:'error',cache:'no-store',
                            headers:{Authorization:'Bearer '+token}});
                        const text = await res.text();
                        const ms = performance.now()-t;
                        return {status:res.status,ms,valid:res.ok && !!JSON.parse(text)};
                    }""", dict(url=url, token=http.tokens.current()))
                    row = dict(kind="read", index=i, route=route, httpStatus=sample["status"],
                               elapsedMs=sample["ms"])
                    if sample["status"] == 200 and sample["valid"]:
                        row["referenceMs"] = sample["ms"]
                    record(row)
                    require("referenceMs" in row, "read failed")
            for index, rid in enumerate(spec["eventRuns"]):
                stage = "event"
                probe.running()
                record(observe_event(page, probe, http, base, rid, guard, ready, index))
                probe.running()
            browser.close()
        stage = "final"
        guard()
        probe.preflight()
        guard()
        result["complete"] = True
    except (Exception, KeyboardInterrupt) as exc:
        result["failureClass"] = type(exc).__name__
        result["interruptedAt"] = stage
        result["reasons"].append("INCOMPLETE")
    finally:
        result["durationMs"] = (time.monotonic()-started)*1000
        result["finishedAt"] = now().isoformat()
        result["metrics"] = summarize(rows, expected, result["complete"])
        save(journal / "screen.json", result)
    return {k: v for k, v in result.items() if k != "samples"}


def ready(index):
    print(f"SCREEN_READY {index+1}", flush=True)


def run(manifest, args):
    """Separate signed observation. No S05 load, no permission to start or cancel."""
    from inv.contracts import validate_contract

    _, topology = plan.validate_manifest(manifest)
    require(topology.ready and not args.recover_only and not args.placement_field
            and args.confirm_run == manifest["runId"], "screen confirmation required")
    approval = plan.load_approval(manifest, args.approval_file, args.approval_public_key)
    spec, scope, folder = manifest["screen"], manifest["placement"], args.screen_field
    ids, events = spec["runs"], spec["eventRuns"]
    require(type(ids) is list and type(events) is list and len(ids) == 10
            and 1 <= len(events) <= 30 and len(set(ids + events)) == 10+len(events)
            and set(spec["workloads"]) == set(ids), "screen inputs differ")
    for rid in ids + events:
        validate_contract("RunId", rid)
    validate_contract("ProjectId", scope["projectId"])
    window = plan._window(spec["window"], "screen window")
    require(all(not plan._overlaps(window, w) for w in manifest["windows"].values()),
            "screen window overlaps existing load")
    http = ApprovedHttpAdapter(base_url=scope["origin"], project_id=scope["projectId"],
                               tenant_id=scope["tenantId"], source_sha=manifest["sourceSha"],
                               approval_path=folder / "http-approval.json",
                               approval_public_key=args.approval_public_key,
                               token_provider=lambda: plan._read_json(folder / "token.json"))
    probe = Observation(manifest, topology, folder)
    end = min(plan._time(window["end"]), http.expires_at, plan._time(approval["expiresAt"]))

    def guard():
        require(plan._time(window["start"]) <= now() < end, "outside approval")
        probe.health()
        require(plan._time(window["start"]) <= now() < end, "outside approval")

    def interrupt(*_):
        raise KeyboardInterrupt

    guard()
    args.journal.mkdir(mode=0o700)
    lock = folder / ("started-" + hashlib.sha256(manifest["runId"].encode()).hexdigest())
    with lock.open("x", encoding="utf8") as stream:
        stream.write(plan._digest(manifest))
    previous = signal.signal(signal.SIGTERM, interrupt)
    try:
        return collect(probe, http, args.journal, guard, ready)
    finally:
        signal.signal(signal.SIGTERM, previous)
