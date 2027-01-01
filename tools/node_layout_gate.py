"""PC3 only. Hold the live switched founding transaction across one first start."""
from datetime import datetime, timedelta, timezone
import os
from pathlib import Path
import signal
import sys
from uuid import UUID

sys.path.insert(0, str(Path(__file__).resolve().parent))
import node_fleet_founding as db
from node_founding_enroll import _ready
from node_transition_approval import HEX, TRUST, digest, require, secure


def deadline(doc, plan, signatures, stopped, now):
    from node_overlap_authorization import utc
    values = [doc["expires"], plan["expires"], stopped["expires"], doc["renewal"]["controlExpiry"],
              *doc["renewal"]["nodeExpiries"].values()]
    if plan["approvalMode"] == "single-operator":
        values.append(signatures["receipt"]["expires"])
    end = min(now + timedelta(seconds=30), *map(utc, values))
    require(now < end, "launch window expired")
    return end


def evidence(conn, doc):
    from node_founding_approval import plan_operation
    plan = TRUST/"founding"/plan_operation(conn, doc)
    stopped = TRUST/"writer-windows"/doc["tenant"]/doc["epoch"]
    return [secure(p).read_bytes() for p in (plan/"plan.json", plan/"plan-signatures.json",
                                             stopped/"stopped.json", stopped/"stopped.sig")]


def check(conn, state, request):
    require(set(request) == {"operation", "tenant", "epoch", "founding", "nonce", "slot"}
            and all(str(UUID(request[k])) == request[k] for k in ("operation", "tenant", "epoch"))
            and HEX.fullmatch(request["nonce"]) and HEX.fullmatch(request["founding"])
            and request["slot"] in ("node1","node2","node3","node4","node5"), "invalid request")
    db.lock_scope(conn, request)
    tip, = db.current(conn, request)
    raw = bytes(tip[5])
    require(tip[0] == request["operation"] and tip[1] == digest(raw) == request["founding"]
            and tip[2] == "switched" and tip[4] in ("begin", "succeed"), "not switched")
    doc = db.parse(raw)
    require(all(request[k] == doc[k] for k in ("tenant","epoch","operation")), "scope")
    db.verify_history(conn, tip, TRUST)
    inputs = evidence(conn, doc)
    signatures, = conn.execute("SELECT signatures FROM sv_transition.fleet_foundings WHERE operation=%s",
                               (tip[0],)).fetchone()
    require(db.read_approval(raw, db.canonical(signatures), TRUST, conn=conn) == doc, "approval")
    db.check_environment(conn, doc, TRUST, fresh=False)
    rows = db.snapshot(conn, doc["tenant"])
    db.check_pending_work(conn, doc["tenant"], [r[0] for r in rows])
    old = db.verified_legacy_ids(conn, doc["tenant"], doc["epoch"])
    require({r[0] for r in rows} == old | {m["id"] for m in doc["members"].values()}, "population")
    _ready(conn, state, doc, raw, TRUST)
    require(inputs == evidence(conn, doc), "evidence changed")
    now = conn.execute("SELECT clock_timestamp()").fetchone()[0].astimezone(timezone.utc)
    return doc, deadline(doc, *map(db.parse, inputs[:3]), now)


def main():
    require(len(sys.argv) == 1 and os.geteuid() == 0, "fixed gate")
    signal.alarm(120)
    state = secure(Path(secure(TRUST/"layout-state").read_text("utf8").strip()))
    dsn = secure(state/"admin.dsn")
    require(dsn.stat().st_mode & 0o077 == 0 and dsn.stat().st_nlink == 1, "private DSN")
    line = sys.stdin.buffer.readline(2049)
    request = db.parse(line.removesuffix(b"\n"))
    with db.psycopg.connect(dsn.read_text().strip(), connect_timeout=5) as conn:
        conn.execute("SET LOCAL idle_in_transaction_session_timeout='100s'")
        doc, end = check(conn, state, request)
        print(db.canonical(dict(nonce=request["nonce"],expires=end.isoformat())).decode(), flush=True)
        require(sys.stdin.buffer.readline(6) == b"done\n", "uncertain start")
        db.check_environment(conn, doc, TRUST, fresh=False)
    print("closed", flush=True)


if __name__ == "__main__":
    try:
        main()
    except Exception as exc:
        raise SystemExit("First start gate refused (" + type(exc).__name__ + ")") from None
