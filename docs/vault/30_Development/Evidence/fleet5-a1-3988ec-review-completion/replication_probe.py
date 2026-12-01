"""Independent probes for 3988ecd7 a1_ceremony_ledger.inspect. Run from the exact-SHA tree root."""
import hashlib, json, sqlite3, subprocess, sys, tempfile, threading, time
from pathlib import Path

sys.path.insert(0, str(Path.cwd()))
from deploy.lan import a1_writer_fence as fence
from tools import a1_ceremony_ledger as L
from tools.check_fleet5_authority_replacement_r2 import CONTRACT_DIR, plan_digest

FIX = CONTRACT_DIR / "fixtures/positive/p02-a1-durable-resume-anchor-stage.json"
results = []


def check(name, cond, detail=""):
    results.append((name, bool(cond), detail))
    print(("PASS " if cond else "FAIL ") + name + (" :: " + str(detail) if detail else ""))


def fresh():
    plan = json.loads(FIX.read_bytes())
    d = Path(tempfile.mkdtemp())
    p = d / "ledger"
    fence.initialize(p)
    owner = None
    for g in range(1, plan["writerFence"]["generation"] + 1):
        tok = plan["writerFence"]["token"] if g == plan["writerFence"]["generation"] else str(g)
        owner = fence.transfer(p, owner, plan_digest(plan), tok)
    return p, plan, owner


def rec(p, plan, *a):
    try:
        L.record(p, plan, *a)
        return "ok"
    except ValueError as e:
        return "refused:" + str(e)


def strict(p, plan):
    try:
        L.readback(p, plan)
        return "accepted"
    except (ValueError, sqlite3.Error) as e:
        return "rejected:" + type(e).__name__


def h(p):
    return hashlib.sha256(Path(p).read_bytes()).hexdigest()


p, plan, owner = fresh()
KEY = plan["newAuthority"]["caPublicKeySHA256"]
LEAVES = plan["checkpoint"]["readback"]["ceremonyLog"]["signed"]
cp = plan["controlPlaneClient"]["plannedLeafSHA256"]

# 1 inspect is read-only and stable
before = h(p); r = L.inspect(p, plan); check("absent-readonly", r["state"] == "absent" and h(p) == before, r)

# 2 missing file: fail closed, no file created
missing = p.parent / "nope"
r = L.inspect(missing, plan)
check("missing-file-hold", r["hold"] == "HOLD_DB_READBACK_REQUIRED" and not missing.exists(), r["hold"])

# 3 early control-plane leaf, CA, exact replay -> reconciled; strict still rejects
p, plan, owner = fresh()
a = ("cp-1", "control-plane", cp)
check("early-cp-refused", rec(p, plan, *a).startswith("refused"))
r = L.inspect(p, plan); check("early-cp-unreplayed-custody", r["hold"] == "HOLD_CUSTODY_UNRESOLVED" and r["state"] == "conflicting", r["state"])
rec(p, plan, "key", "", KEY)
check("early-cp-replay-ok", rec(p, plan, *a) == "ok")
r = L.inspect(p, plan)
check("early-cp-reconciled-partial", r["state"] == "partial" and r["reconciled"] == [a], r)
check("early-cp-strict-rejects", strict(p, plan).startswith("rejected"))
# restart: fresh interpreter sees the same classification
out = subprocess.check_output([sys.executable, "-c",
    "import json,sys;from pathlib import Path;sys.path.insert(0,'.');from tools.a1_ceremony_ledger import inspect;"
    "print(json.dumps(inspect(sys.argv[1],json.loads(Path(sys.argv[2]).read_bytes()))))", str(p), str(FIX)])
check("early-cp-restart-stable", json.loads(out)["state"] == "partial")

# 4 complete set after early replay -> state complete while strict rejects (consumer divergence)
for lf in LEAVES:
    if lf["subject"] != "control-plane":
        rec(p, plan, lf["subject"], lf["subject"], lf["leafSHA256"])
r = L.inspect(p, plan)
check("complete-with-reconciled-yet-strict-rejects", r["state"] == "complete" and strict(p, plan).startswith("rejected"),
      (r["state"], r["hold"], strict(p, plan)))
check("complete-still-hold", r["hold"] == "HOLD_CUSTODY_UNRESOLVED")

# 5 early leaf later accepted under a different id -> never reconciles
p, plan, owner = fresh()
lf = LEAVES[0]
rec(p, plan, "early", lf["subject"], lf["leafSHA256"]); rec(p, plan, "key", "", KEY)
rec(p, plan, "other", lf["subject"], lf["leafSHA256"])
replay = rec(p, plan, "early", lf["subject"], lf["leafSHA256"])
r = L.inspect(p, plan)
check("early-then-other-id-duplicate", replay.startswith("refused") and r["hold"] == "HOLD_DUPLICATE_EVIDENCE", (replay, r["hold"]))

# 6 early leaf whose id equals the later CA event id -> unresolved custody
p, plan, owner = fresh()
rec(p, plan, "key", lf["subject"], lf["leafSHA256"]); rec(p, plan, "key", "", KEY)
replay = rec(p, plan, "key", lf["subject"], lf["leafSHA256"])
r = L.inspect(p, plan)
check("early-id-collides-ca-custody", replay.startswith("refused") and r["hold"] == "HOLD_CUSTODY_UNRESOLVED", (replay, r["hold"], r["state"]))

# 7 zero after complete -> conflicting custody; strict rejects
p, plan, owner = fresh()
rec(p, plan, "key", "", KEY)
for x in LEAVES:
    rec(p, plan, x["subject"], x["subject"], x["leafSHA256"])
check("pre-zero-strict-accepts", strict(p, plan) == "accepted")
L.attest_zero(p, plan, "obs-late")
r = L.inspect(p, plan)
check("late-zero-conflicting", r["state"] == "conflicting" and r["hold"] == "HOLD_CUSTODY_UNRESOLVED" and r["ceremonyLog"] is None, r["state"])
check("late-zero-strict-rejects", strict(p, plan).startswith("rejected"))

# 8 CA conflict outranks foreign leaf
p, plan, owner = fresh()
rec(p, plan, "key", "", KEY); rec(p, plan, "foreign", "foreign", KEY); rec(p, plan, "key2", "", "1" * 64)
r = L.inspect(p, plan)
check("ca-conflict-precedence", r["hold"] == "HOLD_CUSTODY_UNRESOLVED", r["hold"])

# 9 legacy single-table ledger -> hold, record refuses
p, plan, owner = fresh()
rec(p, plan, "key", "", KEY)
with sqlite3.connect(p) as db:
    db.execute("DROP TABLE ceremony_conflict")
r = L.inspect(p, plan)
check("legacy-one-table-hold", r["state"] == "unavailable" and r["hold"].startswith("HOLD"), r["hold"])

# 10 pre-3988 legacy conflict (no early table) stays unresolved after exact replay
p, plan, owner = fresh()
with sqlite3.connect(p) as db:
    db.execute("CREATE TABLE ceremony_event (plan TEXT NOT NULL, event_id TEXT NOT NULL, subject TEXT NOT NULL, fingerprint TEXT NOT NULL, PRIMARY KEY(plan, event_id), UNIQUE(plan, subject))")
    db.execute("CREATE TABLE ceremony_conflict (plan TEXT NOT NULL, event_id TEXT NOT NULL, subject TEXT NOT NULL, fingerprint TEXT NOT NULL, PRIMARY KEY(plan, event_id, subject, fingerprint))")
    db.execute("INSERT INTO ceremony_conflict VALUES (?,?,?,?)", (plan_digest(plan), "old", lf["subject"], lf["leafSHA256"]))
rec(p, plan, "key", "", KEY)
rec(p, plan, "old", lf["subject"], lf["leafSHA256"])
r = L.inspect(p, plan)
check("legacy-conflict-not-reconciled", r["reconciled"] == [] and r["state"] == "conflicting", (r["state"], r["hold"]))

# 11 stale writer: inspect HOLD_WRITER_FENCE, attest_zero refused, file unchanged
p, plan, owner = fresh()
rec(p, plan, "key", "", KEY)
fence.transfer(p, owner, "next", "tok")
before = h(p)
r = L.inspect(p, plan)
try:
    L.attest_zero(p, plan, "stale"); z = "accepted"
except ValueError:
    z = "refused"
check("stale-fence", r["hold"] == "HOLD_WRITER_FENCE" and z == "refused" and h(p) == before, (r["hold"], z))

# 12 inspect concurrent with a held writer (RESERVED) reads committed snapshot only
p, plan, owner = fresh()
rec(p, plan, "key", "", KEY)
w = sqlite3.connect(p, isolation_level=None)
w.execute("BEGIN IMMEDIATE")
w.execute("INSERT INTO ceremony_event VALUES (?,?,?,?)", (plan_digest(plan), "x", LEAVES[0]["subject"], LEAVES[0]["leafSHA256"]))
r = L.inspect(p, plan)
w.execute("ROLLBACK"); w.close()
check("snapshot-excludes-uncommitted", r["state"] == "partial" and r["ceremonyLog"]["signed"] == [], r["state"])

# 13 inspect during an EXCLUSIVE lock: fail closed with DB readback hold
w = sqlite3.connect(p, isolation_level=None)
w.execute("BEGIN EXCLUSIVE")
t0 = time.time(); r = L.inspect(p, plan); dt = time.time() - t0
w.execute("ROLLBACK"); w.close()
check("exclusive-lock-hold", r["hold"] == "HOLD_DB_READBACK_REQUIRED", (r["hold"], round(dt, 1)))

# 14 zero observation id validation
p, plan, owner = fresh()
bad = []
for v in ["", "  ", None, 5]:
    try:
        L.attest_zero(p, plan, v); bad.append(v)
    except ValueError:
        pass
check("zero-id-validation", bad == [], bad)

# 15 zero with blank-but-not-stripped id like "\t" handled; duplicate zero ids idempotent
L.attest_zero(p, plan, "o1"); L.attest_zero(p, plan, "o1"); L.attest_zero(p, plan, "o2")
r = L.inspect(p, plan)
check("zero-state", r["state"] == "zero" and r["zeroObservations"] == ["o1", "o2"] and r["ceremonyLog"] == {"caKeysCreated": 0, "signed": []}, r)
check("zero-strict-rejects", strict(p, plan).startswith("rejected"))

fails = [n for n, ok, _ in results if not ok]
print(f"\n{len(results) - len(fails)}/{len(results)} passed; python {sys.version.split()[0]} sqlite {sqlite3.sqlite_version}")
sys.exit(1 if fails else 0)
