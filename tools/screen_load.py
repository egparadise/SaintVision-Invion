"""Observe ten runs. Optional signed synthetic drafts never vote or enqueue."""
from __future__ import annotations

from contextlib import contextmanager
import hashlib
import json
import math
import os
import signal
import time
import stat
from pathlib import Path
from uuid import uuid4, uuid5, NAMESPACE_URL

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
            rows = self.confirm_running(conn, ids)
            other = conn.execute("""
                SELECT run_id,project_id,state FROM inv.runs WHERE tenant_id=%s
                AND state NOT IN ('succeeded','failed','cancelled') AND NOT(run_id=ANY(%s))
                """, (self.tenant, ids)).fetchall()
            require(all(r["project_id"] == self.project and (
                (r["run_id"] in events and r["state"] == "draft") or
                (r["run_id"] in screen["policyRuns"] and r["state"] in ("draft", "awaiting_approval"))
            ) for r in other), "unrelated work")
            self.check_commands(conn, rows)

    def confirm_running(self, conn, ids):
        # SessionStore.issue commits before the Node acknowledges. It issues only
        # while the previous deadline is >5s away (renewals.SKEW_SECONDS).
        # Never admit a sample or write on the strength of an unacknowledged issue.
        epoch = self.manifest["screen"].get("drafts", {}).get("epoch")
        waiting = {}
        deadline = None
        for attempt in range(21):
            if attempt:
                time.sleep(.05)
                left = deadline - time.monotonic()
                require(left > 0, "renewal timeout")
                conn.execute("SELECT set_config('statement_timeout', %s, true)",
                             (str(max(1, int(left*1000))),))
            rows = conn.execute("""
                SELECT r.run_id,s.node_id,s.command_id,s.container_id,s.instance_id,c.recovery_epoch,
                       s.acked_sequence,s.last_sequence,s.last_not_after,
                       clock_timestamp() AS observed,
                       CASE WHEN s.acked_sequence=1 THEN s.first_not_after
                            ELSE s.last_issued_at + interval '5 seconds' END AS prior_bound
                FROM inv.runs r JOIN inv.execution_sessions s USING(tenant_id,project_id,run_id)
                JOIN inv.tool_claims c ON c.tenant_id=s.tenant_id AND c.command_id=s.command_id
                JOIN inv.nodes n ON n.tenant_id=s.tenant_id AND n.node_id=s.node_id
                JOIN inv.control_epoch e ON e.singleton AND e.epoch=n.recovery_epoch AND e.epoch=c.recovery_epoch
                WHERE r.tenant_id=%s AND r.project_id=%s AND r.run_id=ANY(%s)
                  AND r.state='running' AND s.node_state='running' AND s.ended_reason IS NULL
                  AND s.container_id IS NOT NULL AND s.acked_sequence>0 AND s.last_not_after>clock_timestamp()
                """, (self.tenant, self.project, ids)).fetchall()
            require(len(rows) == 10 and {r["run_id"] for r in rows} == set(ids)
                    and {r["node_id"] for r in rows} == set(self.workers)
                    and len({r["container_id"] for r in rows}) == 10, "running cohort differs")
            require(epoch is None or all(str(r["recovery_epoch"]) == epoch for r in rows), "epoch differs")
            cohort = {r["run_id"]: (r["node_id"], r["command_id"], r["container_id"],
                                     r["instance_id"], r["recovery_epoch"]) for r in rows}
            require(cohort == getattr(self, "cohort", cohort), "execution changed")
            self.cohort = cohort
            pending = False
            for row in rows:
                key = row["run_id"]
                ack, issued = row["acked_sequence"], row["last_sequence"]
                if ack != issued:
                    require(issued == ack + 1, "renewal sequence gap")
                    prior = getattr(self, "confirmed", {}).get(key)
                    bound = prior[1] if prior and prior[0] == ack else row["prior_bound"]
                    waiting.setdefault(key, (issued, bound))
                    pending = True
                if key in waiting:
                    seq, bound = waiting[key]
                    require(seq == issued and row["observed"] < bound, "renewal expired or changed")
            require(deadline is None or time.monotonic() < deadline, "renewal timeout")
            if not pending:
                if attempt:
                    conn.execute("SET LOCAL statement_timeout TO DEFAULT")
                self.confirmed = {r["run_id"]: (r["acked_sequence"], r["last_not_after"]) for r in rows}
                return rows
            if deadline is None:
                deadline = time.monotonic() + 1
        raise plan.ManifestError("renewal timeout")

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
            SELECT l.run_id,r.node_id,l.lease_id,
                   l.expires_at>clock_timestamp() AND l.recovery_epoch=e.epoch AS valid
            FROM inv.resource_leases l JOIN inv.resources r USING(tenant_id,resource_id)
            JOIN inv.control_epoch e ON e.singleton
            WHERE r.tenant_id=%s AND r.node_id=ANY(%s) AND l.released_at IS NULL""", args).fetchall()
        require(all(r["valid"] for r in leases) and {r["run_id"] for r in allowed} == {r["run_id"] for r in rows} and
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


def observe_policy(probe, guard, record, batch=None):
    guard()
    probe.running()
    require(all(r["state"] == "draft" and not r["event_id"] for r in probe.decisions().values()),
            "expected unused policy drafts")
    guard()
    if batch is None:
        policy_ready()
    else:
        batch.prepare(guard)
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


def collect(probe, http, journal, guard, ready, batch=None):
    from playwright.sync_api import sync_playwright

    spec = probe.manifest["screen"]
    base = http.base_url + "/v1/projects/" + probe.project + "/"
    rows = []
    expected = dict(read=120, policy=len(spec["policyRuns"]), event=len(spec["eventRuns"]))
    result = dict(schemaVersion="screen-observation:2", status="UNMEASURED",
                  manifestSha256=batch.digest if batch else plan._digest(probe.manifest), startedAt=now().isoformat(),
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
            observe_policy(probe, guard, record, batch)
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
        if batch is None:
            save(journal / "screen.json", result)
        else:
            # Never publish a positive verdict before final reconciliation.
            persist(journal / "observation.json", dict(result, status="UNMEASURED", cleanupPending=True))
    return {k: v for k, v in result.items() if k != "samples"}


def ready(index):
    print(f"SCREEN_READY {index+1}", flush=True)


def private(path, directory=False):
    st = path.lstat()
    require(path.resolve() == path.absolute() and st.st_uid == os.geteuid()
            and stat.S_IMODE(st.st_mode) == (0o700 if directory else 0o600)
            and (stat.S_ISDIR(st.st_mode) if directory else stat.S_ISREG(st.st_mode) and st.st_nlink == 1),
            "unsafe private input")
    return path


def persist(path, value):
    # A crash before replace must not leave a partial intent or block reconciliation.
    tmp = path.parent / (".pending-" + uuid4().hex)
    with os.fdopen(os.open(tmp, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600), "wb") as stream:
        stream.write(plan._canonical(value))
        stream.flush()
        os.fsync(stream.fileno())
    tmp.replace(path)
    fd = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


class DraftBatch:
    """One observer owns all writes. Only the server's scoped create ledger supplies IDs."""

    def __init__(self, manifest, journal, http, probe):
        from inv.approvals import digest
        self.http, self.probe, self.journal = http, probe, journal
        self.spec = manifest["screen"]["drafts"]
        self.digest = plan._digest(manifest)
        self.actor = self.spec["operator"]
        self.epoch = self.spec["epoch"]
        self.request_hash = digest(dict(subject=self.actor, epoch=self.epoch, payload={}))
        self.keys = [f"screen-{self.digest}-{i}" for i in range(30+self.spec["eventCount"])]
        self.intent = dict(manifest=self.digest, tenant=probe.tenant, project=probe.project,
                           origin=http.base_url, sha=manifest["sourceSha"], drafts=self.spec, keys=self.keys)

    def ledger(self, keys):
        with self.probe.reader() as conn:
            epoch = conn.execute("SELECT epoch FROM inv.control_epoch WHERE singleton").fetchone()
            require(str(epoch["epoch"]) == self.epoch, "epoch differs")
            rows = conn.execute("""
                SELECT key,request_hash,response FROM inv.idempotency
                WHERE tenant_id=%s AND project_id=%s AND operation='api.run.create' AND key=ANY(%s)
                """, (self.probe.tenant, self.probe.project, keys)).fetchall()
        found = {}
        for row in rows:
            run = row["response"]
            require(row["request_hash"] == self.request_hash and row["key"] in keys
                    and run["tenantId"] == self.probe.tenant and run["projectId"] == self.probe.project
                    and run["state"] == "draft" and run["attempt"] == 0, "wrong draft owner")
            from inv.contracts import validate_contract
            validate_contract("ControlRunView", run)
            found[row["key"]] = run
        require(len({r["runId"] for r in found.values()}) == len(rows), "duplicate draft")
        return found

    @contextmanager
    def exclusive(self):
        # Same signed operation, even from another folder or another PC.
        key = hashlib.sha256(("screen-drafts:" + self.digest).encode()).digest()[:8]
        with self.probe.reader() as conn:
            row = conn.execute("SELECT pg_try_advisory_xact_lock(%s::bigint) AS acquired",
                               (int.from_bytes(key, "big", signed=True),)).fetchone()
            require(row["acquired"] is True, "observation already active")
            self.lock_connection = conn
            try:
                yield
            finally:
                self.lock_connection = None

    def assert_locked(self):
        # Loss of the transaction must stop further writes, including cleanup.
        require(getattr(self, "lock_connection", None) is not None, "missing signature lock")
        self.lock_connection.execute("SELECT 1")

    def begin(self):
        self.assert_locked()
        require(not self.ledger(self.keys), "keys already used")
        persist(self.journal/"intent.json", self.intent)
        self.checkpoint("creating", 0)

    def checkpoint(self, stage, count):
        persist(self.journal/"progress.json", dict(stage=stage, attempted=count, manifest=self.digest))

    def create(self, guard):
        spec = self.probe.manifest["screen"]
        for i, key in enumerate(self.keys):
            guard()
            self.probe.running()
            self.checkpoint("creating", i+1)
            self.assert_locked()
            guard()
            result = self.http.screen_create(key)
            require(self.ledger([key])[key] == result, "unconfirmed creation")
            spec["policyRuns" if i < 30 else "eventRuns"].append(result["runId"])
        self.checkpoint("observing", len(self.keys))

    def preparation(self, key, created):
        require(key in self.keys[:30], "event draft must not be prepared")
        body = getattr(self, "body", None)
        if body is None:
            body = plan._read_json(private(self.journal.parent/"policy-body.json"))
        require(plan._digest(body) == self.spec["bodySha256"], "policy body differs")
        return dict(body, expectedVersion=created["version"], startId=str(uuid5(NAMESPACE_URL, key)))

    def check_prepared(self, key, created, current):
        from inv.approvals import digest
        data = self.preparation(key, created)
        expected = digest(dict(subject=self.actor, epoch=self.epoch, payload=dict(runId=created["runId"], **data)))
        with self.probe.reader() as conn:
            row = conn.execute("""
                SELECT request_hash,response FROM inv.idempotency
                WHERE tenant_id=%s AND project_id=%s AND operation='workspace.start.prepare' AND key=%s
                """, (self.probe.tenant, self.probe.project, "prepare-"+key)).fetchone()
        require(row and row["request_hash"] == expected
                and row["response"]["startId"] == data["startId"]
                and all(row["response"]["run"][k] == current[k] for k in
                        ("tenantId","projectId","runId","state","version","attempt")),
                "unconfirmed policy preparation")

    def cancel(self, key, created):
        rid = created["runId"]
        current = self.http.run(rid)
        require(current["runId"] == rid and current["tenantId"] == self.probe.tenant and current["projectId"] == self.probe.project
                and current["attempt"] == 0 and current["state"] in ("draft", "awaiting_approval", "cancelled"),
                "unexpected work")
        if current["state"] == "draft":
            require(current["version"] == created["version"], "changed draft")
        if current["state"] == "awaiting_approval":
            self.check_prepared(key, created, current)
        if current["state"] != "cancelled":
            self.assert_locked()
            self.http.cancel(rid, current["version"], idempotency_key="cancel-"+key)
        final = self.http.run(rid)
        require(final["runId"] == rid and final["tenantId"] == self.probe.tenant
                and final["projectId"] == self.probe.project
                and final["state"] == "cancelled" and final["resourceReleasePending"] is False,
                "cancellation unconfirmed")

    def prepare(self, guard):
        self.checkpoint("preparing", len(self.keys))
        for i, rid in enumerate(self.probe.manifest["screen"]["policyRuns"]):
            key = self.keys[i]
            created = self.ledger([key])[key]
            require(created["runId"] == rid, "policy draft differs")
            data = self.preparation(key, created)
            self.probe.running()
            self.assert_locked()
            guard()
            response = self.http.screen_prepare(rid, data, "prepare-"+key)
            require(response["run"]["runId"] == rid and response["run"]["state"] == "awaiting_approval",
                    "unexpected preparation")
            self.cancel(key, created)
        self.checkpoint("events", len(self.keys))

    def trigger(self, index):
        key = self.keys[30+index]
        created = self.ledger([key])[key]
        require(created["runId"] == self.probe.manifest["screen"]["eventRuns"][index], "event differs")
        self.cancel(key, created)

    def clean(self):
        require(plan._canonical(plan._read_json(private(self.journal/"intent.json"))) == plan._canonical(self.intent), "intent differs")
        progress = plan._read_json(private(self.journal/"progress.json"))
        count = progress["attempted"]
        require(progress["manifest"] == self.digest and type(count) is int and 0 <= count <= len(self.keys),
                "invalid progress")
        found = self.ledger(self.keys)
        require(set(found) <= set(self.keys[:count]), "unexpected ledger entry")
        self.checkpoint("cleaning", count)
        pending = []
        for i,key in enumerate(self.keys[:count]):
            try:
                self.cancel(key, found[key])
            except Exception:
                pending.append(i)
        result = dict(status="UNMEASURED" if pending else "CLEANED", attempted=count,
                      unconfirmed=pending, formalAcceptance=False)
        persist(self.journal/"cleanup.json", result)
        return result


def managed(manifest, args, topology, approval, window):
    import fcntl
    from inv import contracts
    from tools.placement_field_probe import checkout

    folder, journal = private(args.screen_field, True), args.journal
    root = Path(__file__).resolve().parents[1]
    require(Path(contracts.__file__).resolve() == root/"services/control-plane/src/inv/contracts.py"
            and checkout()[0] == manifest["sourceSha"], "wrong checkout")
    require(journal == folder/"draft-journal" and args.output == folder/"summary.json"
            and not args.output.is_symlink(), "private paths required")
    if args.output.exists():
        private(args.output)
    spec, scope = manifest["screen"], manifest["placement"]
    cfg = spec["drafts"]
    require(set(spec) == {"runs", "drafts", "window"}
            and set(cfg) == {"operator", "epoch", "policyCount", "eventCount", "bodySha256"}
            and type(cfg["eventCount"]) is int and 1 <= cfg["eventCount"] <= 30
            and type(cfg["policyCount"]) is int and cfg["policyCount"] == 30, "invalid draft scope")
    clean = args.screen_drafts == "clean"
    token = plan._read_json(private(folder/"operator.json"))
    token_end = plan._time(token["expiresAt"])
    http = ApprovedHttpAdapter(base_url=scope["origin"], project_id=scope["projectId"],
                               tenant_id=scope["tenantId"], source_sha=manifest["sourceSha"],
                               approval_path=private(folder/"http-approval.json"),
                               approval_public_key=args.approval_public_key,
                               token_provider=lambda: token, cleanup_only=clean)
    http.disable_redirects()
    session = http.session()
    contracts.validate_contract("SessionView", session)
    require(session["tenantId"] == scope["tenantId"] and session["subjectId"] == cfg["operator"]
            and min(session["expiresAt"], token_end.timestamp()) > now().timestamp()+120, "operator differs")
    # No mutable list is accepted. Derive IDs in signed key order from the creation ledger.
    effective = dict(manifest, screen=dict(spec, policyRuns=[], eventRuns=[]))
    if clean:
        from types import SimpleNamespace
        probe = SimpleNamespace(tenant=http.tenant_id, project=http.project_id,
                                dsn=os.environ["INV_PLACEMENT_READ_DSN"])
        probe.reader = lambda: FieldProbe.reader(probe)
    else:
        probe = Observation(effective, topology, folder)
    batch = DraftBatch(manifest, journal, http, probe)
    end = min(plan._time(window["end"]), http.expires_at, plan._time(approval["expiresAt"]), token_end)

    def guard():
        probe.health()
        current = now()
        require(plan._time(window["start"]) <= current < end
                and current.timestamp() < session["expiresAt"], "outside approved observation")

    if not clean:
        body = plan._read_json(private(folder/"policy-body.json"))
        require(plan._digest(body) == cfg["bodySha256"] and body["targetNodeId"] in probe.workers
                and body["workload"]["tenantId"] == http.tenant_id
                and body["workload"]["projectId"] == http.project_id
                and set(body) - {"objective"} == {"workload","snapshotBase64","targetNodeId","stepId"},
                "unsigned policy body")
        contracts.validate_contract("WorkspaceStartPrepareInput", dict(body, expectedVersion=1, startId=str(uuid4())))
        batch.body = body
        guard()
        probe.preflight()
        journal.mkdir(mode=0o700)
    def stop(*_):
        raise KeyboardInterrupt

    lock = os.open(private(journal, True), os.O_RDONLY | os.O_DIRECTORY)
    previous = {sig: signal.signal(sig, stop) for sig in (signal.SIGINT, signal.SIGTERM, signal.SIGHUP)}
    try:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        with batch.exclusive():
            if clean:
                return batch.clean()
            batch.begin()
            try:
                batch.create(guard)
                result = collect(probe, http, journal, guard, batch.trigger, batch=batch)
            except (Exception, KeyboardInterrupt) as exc:
                result = dict(status="UNMEASURED", failureClass=type(exc).__name__, formalAcceptance=False)
            finally:
                for sig in previous:
                    signal.signal(sig, signal.SIG_IGN)
                cleanup = batch.clean()
            result["cleanup"] = cleanup
            if cleanup["unconfirmed"]:
                result["status"] = "UNMEASURED"
            raw = journal/"observation.json"
            if raw.exists():
                result["samples"] = plan._read_json(private(raw))["samples"]
            persist(journal/"screen.json", result)
            result.pop("samples", None)
            return result
    finally:
        for sig, handler in previous.items():
            signal.signal(sig, handler)
        os.close(lock)


def run(manifest, args):
    """Separate signed observation. No S05 load or execution permission."""
    from inv.contracts import validate_contract

    _, topology = plan.validate_manifest(manifest)
    require(topology.ready and not args.recover_only and not args.placement_field
            and args.confirm_run == manifest["runId"], "screen confirmation required")
    action = getattr(args, "screen_drafts", None)
    approval = plan.load_approval(manifest, args.approval_file, args.approval_public_key,
                                  cleanup_only=action == "clean")
    spec, scope, folder = manifest["screen"], manifest["placement"], args.screen_field
    ids = spec["runs"]
    require(type(ids) is list and len(ids) == len(set(ids)) == 10, "screen runs differ")
    for rid in ids:
        validate_contract("RunId", rid)
    validate_contract("ProjectId", scope["projectId"])
    window = plan._window(spec["window"], "screen window")
    require(all(not plan._overlaps(window, w) for w in manifest["windows"].values()),
            "screen window overlaps existing load")
    if action:
        previous_mask = os.umask(0o077)
        try:
            return managed(manifest, args, topology, approval, window)
        finally:
            os.umask(previous_mask)
    ids, events, policies = spec["runs"], spec["eventRuns"], spec["policyRuns"]
    require(type(ids) is list and type(events) is list and len(ids) == 10
            and 1 <= len(events) <= 30 and type(policies) is list and len(policies) == 30
            and len(set(ids + events + policies)) == 40+len(events), "screen inputs differ")
    for rid in ids + events + policies:
        validate_contract("RunId", rid)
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
