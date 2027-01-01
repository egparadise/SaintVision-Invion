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

    reference_only = False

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
            other = conn.execute("""
                SELECT run_id,project_id,state FROM inv.runs WHERE tenant_id=%s
                AND state NOT IN ('succeeded','failed','cancelled') AND NOT(run_id=ANY(%s))
                """, (self.tenant, ids)).fetchall()
            require(all(r["project_id"] == self.project and (
                (r["run_id"] in events and r["state"] == "draft") or
                (r["run_id"] in screen["policyRuns"] and r["state"] in ("draft", "awaiting_approval"))
            ) for r in other), "unrelated work")
            self.check_commands(conn, rows)

    def check_commands(self, conn, rows):
        nodes = [*self.workers, self.colocated]
        args = (self.tenant, nodes)
        registered = conn.execute(
            "SELECT node_id FROM inv.nodes WHERE tenant_id=%s AND node_id=ANY(%s)", args).fetchall()
        require(len(set(nodes)) == 5 and {r["node_id"] for r in registered} == set(nodes),
                "node cohort differs")
        current = {(r["run_id"], r["node_id"], r["command_id"]) for r in rows}
        for source in (
            "inv.execution_sessions c WHERE c.node_state<>'stopped'",
            "inv.execution_deliveries c WHERE c.phase<>'stopped'",
            """inv.tool_claims c WHERE NOT EXISTS (SELECT FROM inv.node_stop_receipts r
               WHERE r.tenant_id=c.tenant_id AND r.command_id=c.command_id AND r.claim_id=c.claim_id)""",
        ):
            active = conn.execute("SELECT c.run_id,c.node_id,c.command_id FROM " + source +
                                  " AND c.tenant_id=%s AND c.node_id=ANY(%s)", args).fetchall()
            require({(r["run_id"], r["node_id"], r["command_id"]) for r in active} == current,
                    "unsettled command")
        allowed = conn.execute("""
            SELECT d.run_id,d.node_id,a->'lease'->>'leaseId' AS lease_id
            FROM inv.execution_deliveries d CROSS JOIN LATERAL jsonb_array_elements(
                convert_from(decode(d.envelope->>'payload','base64'),'UTF8')::jsonb->'allocations') a
            WHERE d.tenant_id=%s AND d.command_id=ANY(%s)""",
            (self.tenant, [r["command_id"] for r in rows])).fetchall()
        leases = conn.execute("""
            SELECT l.run_id,r.node_id,l.lease_id FROM inv.resource_leases l
            JOIN inv.resources r USING(tenant_id,resource_id)
            WHERE r.tenant_id=%s AND r.node_id=ANY(%s) AND l.released_at IS NULL""", args).fetchall()
        require({r["run_id"] for r in allowed} == {r["run_id"] for r in rows} and
                {(r["run_id"], r["node_id"], r["lease_id"]) for r in allowed} ==
                {(r["run_id"], r["node_id"], r["lease_id"]) for r in leases}, "lease cohort differs")

    def decisions(self):
        ids = self.manifest["screen"]["policyRuns"]
        with self.reader() as conn:
            rows = conn.execute("""
                SELECT r.run_id,r.state,o.event_id,o.payload->'policyDurationNs' AS duration
                FROM inv.runs r LEFT JOIN inv.outbox o ON o.tenant_id=r.tenant_id
                  AND o.run_id=r.run_id AND o.event_type='inv.workspace.start_prepared'
                WHERE r.tenant_id=%s AND r.project_id=%s AND r.run_id=ANY(%s)
                """, (self.tenant, self.project, ids)).fetchall()
        require(len(rows) == len(ids) and {r["run_id"] for r in rows} == set(ids),
                "policy probes differ")
        return {r["run_id"]: r for r in rows}

    def server_ms(self):
        with self.reader() as conn:
            return conn.execute("SELECT clock_timestamp() AS t").fetchone()["t"].timestamp()*1000

    def event(self, rid, item=None):
        with self.reader() as conn:
            row = conn.execute("""
                SELECT r.state, o.sequence, o.event_id, o.event_type, o.created_at, o.payload->>'state' AS event_state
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
  const opening = performance.now();
  const stream = await fetch(url, {redirect:'error', cache:'no-store',
    headers:{Authorization:'Bearer '+token,Accept:'text/event-stream'}});
  if (!stream.ok || !stream.headers.get('content-type')?.startsWith('text/event-stream'))
    throw Error('SSE unavailable');
  const opened = performance.now(), connectedAt = stream.headers.get("serverTime");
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
        window.ev = {opening, opened, connectedAt, received:performance.now(), serverTime:item.serverTime ?? null, id:item.eventId, sequence:item.sequence,
                     occurredAt:item.occurredAt ?? null};
        await reader.cancel();
        return;
      }
    }
  })().catch(()=>{if (!window.ev) window.ev = {error:true}});
}"""


def clock_pair(page, probe):
    left = page.evaluate("performance.now()")
    server = probe.server_ms()
    right = page.evaluate("performance.now()")
    require(right >= left, "browser clock reversed")
    return dict(dbMs=server, browserMs=(left+right)/2, uncertaintyMs=(right-left)/2+1)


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
            and row["sequence"] == item["sequence"] == initial["sequence"] + 1
            and row["state"] == row["event_state"] == "cancelled", "wrong event")
    after = clock_pair(page, probe)
    db_delta = after["dbMs"] - pair["dbMs"]
    browser_delta = after["browserMs"] - pair["browserMs"]
    error = max(pair["uncertaintyMs"], after["uncertaintyMs"]) + abs(db_delta-browser_delta)
    created = row["created_at"].timestamp()*1000
    sample = dict(kind="event", index=index, receivedBrowserMs=item["received"],
                  outboxMs=created, clock=pair, endClock=after, uncertaintyMs=error,
                  occurredAt=item["occurredAt"], serverTime=item["serverTime"],
                  connectedAt=item["connectedAt"], opening=item["opening"], opened=item["opened"],
                  eventHash=hashlib.sha256(item["id"].encode()).hexdigest())
    if item["occurredAt"] and item["serverTime"] and item["connectedAt"]:
        # Compare elapsed times within each clock. Include the opening handshake
        # uncertainty when checking whether delivery preceded the server send.
        sent = (plan._time(item["serverTime"]) - plan._time(item["connectedAt"])).total_seconds()*1000
        require(0 <= sent <= item["received"] - item["opening"] + error, "invalid server clock")
        sample["serverElapsedMs"] = sent
        require(plan._time(item["occurredAt"]) == row["created_at"], "event timestamp differs")
        lag = (item["received"] - pair["browserMs"]) - (created - pair["dbMs"])
        require(db_delta >= 0 and after["browserMs"] >= item["received"] >= pair["browserMs"]
                and lag >= 0, "invalid event order")
        sample["referenceMs"] = lag
    return sample


def policy_ready():
    print("POLICY_READY", flush=True)


def observe_policy(probe, guard, record):
    guard()
    probe.running()
    require(all(r["state"] == "draft" and not r["event_id"] for r in probe.decisions().values()),
            "expected unused policy drafts")
    guard()
    policy_ready()
    observed = set()
    while True:
        guard()
        probe.running()
        rows = probe.decisions()
        for index, rid in enumerate(probe.manifest["screen"]["policyRuns"]):
            row = rows[rid]
            if rid in observed or not row["event_id"]:
                continue
            observed.add(rid)
            ns = row["duration"]
            sample = dict(kind="policy", index=index,
                          eventHash=hashlib.sha256(str(row["event_id"]).encode()).hexdigest())
            if type(ns) is int and 0 < ns < 2**63:
                sample.update(durationNs=ns, referenceMs=ns/1e6)
            record(sample)
        if all(r["state"] == "cancelled" for r in rows.values()):
            return
        time.sleep(.1)


def summarize(rows, expected, complete):
    metrics = {}
    for key, target in TARGETS.items():
        group = [r for r in rows if r["kind"] == key]
        values = sorted(r["referenceMs"] for r in group if "referenceMs" in r)
        require(all(math.isfinite(v) and v >= 0 for v in values), "bad time")
        full = complete and len(values) == len(group) == expected[key] > 0
        p95 = values[math.ceil(.95*len(values))-1] if values else None
        uncertain = key == "event" and any(
            abs(r["referenceMs"] - target) <= r["uncertaintyMs"] for r in group
            if "referenceMs" in r and "uncertaintyMs" in r)
        measured = full and not uncertain
        metrics[key] = dict(targetMs=target, expected=expected[key], observed=len(values),
                            referenceP95Ms=p95, p95Ms=p95 if measured else None,
                            status=("UNMEASURED" if not measured else
                                    "MEETS_TARGET" if p95 <= target else "TARGET_EXCEEDED"),
                            source={"read": "browser-http", "policy": "workspace-start-prepare",
                                    "event": "outbox-to-browser"}[key])
    return metrics


def collect(probe, http, journal, guard, ready):
    from playwright.sync_api import sync_playwright

    spec = probe.manifest["screen"]
    base = http.base_url + "/v1/projects/" + probe.project + "/"
    rows = []
    expected = dict(read=120, policy=len(spec["policyRuns"]), event=len(spec["eventRuns"]))
    result = dict(schemaVersion="screen-observation:2", status="UNMEASURED",
                  manifestSha256=plan._digest(probe.manifest), startedAt=now().isoformat(),
                  sourceSha=probe.manifest["sourceSha"], formalAcceptance=False, complete=False,
                  reasons=[], samples=rows)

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
            stage = "policy"
            observe_policy(probe, guard, record)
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
        statuses = {m["status"] for m in result["metrics"].values()}
        if "UNMEASURED" in statuses:
            result["reasons"].append("MISSING_OR_UNCERTAIN")
        elif "TARGET_EXCEEDED" in statuses:
            result["status"] = "TARGET_EXCEEDED"
        else:
            result["status"] = "MEETS_TARGET"
        if probe.reference_only:
            result["referenceOnly"] = True
            for metric in result["metrics"].values():
                if metric["status"] != "UNMEASURED":
                    metric.update(status="REFERENCE_ONLY", p95Ms=None)
            if result["status"] != "UNMEASURED":
                result["status"] = "REFERENCE_ONLY"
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
    ids, events, policies = spec["runs"], spec["eventRuns"], spec["policyRuns"]
    require(type(ids) is list and type(events) is list and len(ids) == 10
            and 1 <= len(events) <= 30 and type(policies) is list and len(policies) == 30
            and len(set(ids + events + policies)) == 40+len(events), "screen inputs differ")
    for rid in ids + events + policies:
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
