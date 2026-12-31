"""First-job evidence. Never copy raw output, command lines or exception messages."""
import json
import os
from pathlib import Path
import re
import subprocess

EVENTS = (
    "connection refused", "connection reset", "authentication failed", "too many clients",
    "lock timeout", "lock wait", "waiting for", "deadlock detected", "statement timeout",
    "timed out", "timeout", "deadline exceeded", "tls handshake", "bad certificate",
    "broken pipe", "heartbeat", "snapshot", "listening", "ready to accept connections",
    "shutting down", "fatal:", "error:", "panic:", "out of memory",
)


def summarize(raw):
    events = {}
    for line in raw.decode("utf-8", errors="replace").lower().splitlines():
        stamp = re.search(r"\b\d{4}-\d\d-\d\dt\d\d:\d\d:\d\d(?:\.\d+)?z", line)
        for marker in EVENTS:
            if marker in line:
                entry = events.setdefault(marker, {"count": 0})
                entry["count"] += 1
                if stamp:
                    entry["first"] = min(entry.get("first", stamp[0]), stamp[0])
                    entry["last"] = max(entry.get("last", stamp[0]), stamp[0])
    return {"lines": len(raw.splitlines()), "events": events}


def snapshot(dsn, tenant, node):
    import psycopg
    try:
        with psycopg.connect(dsn, connect_timeout=3) as conn:
            conn.execute("SET TRANSACTION READ ONLY")
            conn.execute("SET LOCAL statement_timeout='2s'")
            conn.execute("SELECT set_config('inv.tenant_id',%s,true)", (tenant,))
            row = conn.execute(
                "SELECT status,heartbeat_at,clock_timestamp() FROM inv.nodes "
                "WHERE tenant_id=%s AND node_id=%s", (tenant, node)
            ).fetchone()
        if not row:
            return {"state": "missing"}
        state, beat, now = row
        return {"state": state if state in ("online", "offline", "lost", "quarantined") else "other",
                "lastHeartbeatAt": beat.isoformat() if beat else None, "checkedAt": now.isoformat(),
                "ageSeconds": (now - beat).total_seconds() if beat else None}
    except Exception as exc:
        return {"snapshotError": type(exc).__name__}


def append(data):
    with (Path(os.environ["RUNNER_TEMP"]) / "first-job-events.jsonl").open("a", encoding="utf-8") as out:
        print(json.dumps(data, sort_keys=True), file=out)


if __name__ == "__main__":
    for name in ("postgres", "control-plane", "observer", "worker", "node"):
        try:
            if name == "node":
                raw = (Path(os.environ["PRIVATE"]) / "node/inv-node-stderr.log").read_bytes()
            else:
                raw = subprocess.run(["docker", "logs", "--timestamps", "--tail", "5000",
                                      "saintvision-" + name], stdout=subprocess.PIPE,
                                     stderr=subprocess.STDOUT, check=True, timeout=8).stdout
            append({name: summarize(raw)})
        except (OSError, subprocess.SubprocessError):
            append({name: {"unavailable": True}})
