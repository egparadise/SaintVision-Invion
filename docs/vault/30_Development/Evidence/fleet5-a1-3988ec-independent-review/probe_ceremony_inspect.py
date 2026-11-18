"""Independent probes of tools/a1_ceremony_ledger.py at 3988ecd7 against review cfbd678c, synthetic fixtures only.

Usage: python probe_ceremony_inspect.py <repo_root> <legacy_root> <out.json>
<legacy_root> is a detached checkout of cfbd678c (e2f0cac3 ledger code, no inspect/early-leaf provenance), used
only to build a legacy ledger in a subprocess. Every ledger lives in a fresh temp directory. No network, signer,
key, PostgreSQL or fleet host is touched.
"""
import itertools
import random
import json
import os
import platform
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
import traceback
from pathlib import Path

ROOT = Path(sys.argv[1]).resolve()
LEGACY = Path(sys.argv[2]).resolve()
OUT = Path(sys.argv[3]).resolve()
sys.path.insert(0, str(ROOT))
os.chdir(ROOT)

from deploy.lan import a1_writer_fence as fence  # noqa: E402
from tools import a1_ceremony_ledger as ledger  # noqa: E402
from tools.check_fleet5_authority_replacement_r2 import CONTRACT_DIR, plan_digest  # noqa: E402

FIXTURE = CONTRACT_DIR / "fixtures/positive/p02-a1-durable-resume-anchor-stage.json"
PLAN = json.loads(FIXTURE.read_bytes())
KEY = PLAN["newAuthority"]["caPublicKeySHA256"]
LOG = PLAN["checkpoint"]["readback"]["ceremonyLog"]
LEAVES = [(e["subject"], e["leafSHA256"]) for e in LOG["signed"]]
OTHER = "ab" * 32
SCHEMA_HOLDS = set()
RESULTS, PROBES = [], []
REAL_CONNECT = sqlite3.connect


def probe(name, area):
    def wrap(fn):
        def run():
            started = time.perf_counter()
            try:
                RESULTS.append({"area": area, "probe": name, "ok": True, "detail": fn()})
            except Exception as exc:  # report, never hide
                RESULTS.append({"area": area, "probe": name, "ok": False,
                                "detail": f"{type(exc).__name__}: {exc}",
                                "trace": traceback.format_exc().splitlines()[-6:]})
            RESULTS[-1]["seconds"] = round(time.perf_counter() - started, 3)
        PROBES.append(run)
        return fn
    return wrap


def fresh():
    path = Path(tempfile.mkdtemp(prefix="a1i-")) / "ledger"
    fence.initialize(path)
    owner = None
    for generation in range(1, PLAN["writerFence"]["generation"] + 1):
        token = PLAN["writerFence"]["token"] if generation == PLAN["writerFence"]["generation"] else str(generation)
        owner = fence.transfer(path, owner, plan_digest(PLAN), token)
    return path, owner


def refused(fn, *args):
    try:
        fn(*args)
    except ValueError as exc:
        return str(exc)
    raise AssertionError(f"accepted {fn.__name__}{args[2:]}")


def rows(path):
    with REAL_CONNECT(path) as db:
        names = {n for n, in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        return {t: sorted(db.execute(f"SELECT * FROM {t}").fetchall())
                for t in sorted(names) if t.startswith("ceremony_")}


def norm(result):
    return json.loads(json.dumps(result))


INSPECT_SCRIPT = """
import json, sys
from pathlib import Path
sys.path.insert(0, sys.argv[3])
from tools.a1_ceremony_ledger import inspect
print(json.dumps(inspect(sys.argv[1], json.loads(Path(sys.argv[2]).read_bytes()))))
"""


def restarted(path):
    out = subprocess.check_output([sys.executable, "-c", INSPECT_SCRIPT, str(path), str(FIXTURE), str(ROOT)], cwd=ROOT)
    return json.loads(out)


def stable(path):
    """Two in-process inspections and one fresh-process inspection must agree byte for byte."""
    first, second, third = norm(ledger.inspect(path, PLAN)), norm(ledger.inspect(path, PLAN)), restarted(path)
    assert first == second == third, (first, second, third)
    assert first["hold"] in SCHEMA_HOLDS, first["hold"]
    return first


def ca(path, event="key"):
    ledger.record(path, PLAN, event, "", KEY)


# ---------------------------------------------------------------- classification (zero / absent / partial)

@probe("fenced ledger without ceremony tables is absent, not zero", "classify")
def _():
    path, _ = fresh()
    r = stable(path)
    assert (r["state"], r["hold"], r["ceremonyLog"], r["zeroObservations"]) == (
        "absent", "HOLD_CUSTODY_UNRESOLVED", None, []), r
    try:
        ledger.readback(path, PLAN)
    except sqlite3.OperationalError as exc:
        return {"inspect": r, "readback": f"OperationalError: {exc}"}
    raise AssertionError("readback accepted absent ledger")


@probe("missing, non-database and fence-less files fail closed without being created", "classify")
def _():
    base = Path(tempfile.mkdtemp(prefix="a1i-"))
    missing, junk, bare = base / "missing", base / "junk", base / "bare"
    junk.write_bytes(b"not sqlite" * 100)
    REAL_CONNECT(bare).close()
    out = {}
    for label, path in (("missing", missing), ("junk", junk), ("bare", bare)):
        r = stable(path)
        assert (r["state"], r["hold"], r["ceremonyLog"]) == ("unavailable", "HOLD_DB_READBACK_REQUIRED", None), r
        out[label] = r["hold"]
    assert not missing.exists()
    return out


@probe("explicit zero observation is distinct, idempotent and never readback-complete", "classify")
def _():
    path, _ = fresh()
    for _ in range(3):
        ledger.attest_zero(path, PLAN, "custody-001")
    ledger.attest_zero(path, PLAN, "custody-002")
    r = stable(path)
    assert r["state"] == "zero" and r["ceremonyLog"] == {"caKeysCreated": 0, "signed": []}, r
    assert r["zeroObservations"] == ["custody-001", "custody-002"] and r["hold"] == "HOLD_CUSTODY_UNRESOLVED", r
    assert rows(path)["ceremony_zero"] == sorted([(plan_digest(PLAN), "custody-001"), (plan_digest(PLAN), "custody-002")])
    msg = refused(ledger.readback, path, PLAN)
    return {"inspect": r, "readback": msg}


@probe("missing or blank zero observation reference is refused before any write", "classify")
def _():
    path, _ = fresh()
    out = []
    for bad in ("", "   ", None, 7):
        out.append(refused(ledger.attest_zero, path, PLAN, bad))
    assert rows(path) == {}
    assert stable(path)["state"] == "absent"
    return out


@probe("CA alone and CA plus a leaf subset are partial with exact logs; full set is complete", "classify")
def _():
    path, _ = fresh()
    ca(path)
    r = stable(path)
    assert (r["state"], r["ceremonyLog"]) == ("partial", {"caKeysCreated": 1, "signed": []}), r
    refused(ledger.readback, path, PLAN)
    subject, leaf = LEAVES[0]
    ledger.record(path, PLAN, subject, subject, leaf)
    r = stable(path)
    assert (r["state"], r["ceremonyLog"]) == ("partial", {"caKeysCreated": 1, "signed": [
        {"subject": subject, "leafSHA256": leaf}]}), r
    refused(ledger.readback, path, PLAN)
    for subject, leaf in LEAVES[1:]:
        ledger.record(path, PLAN, subject, subject, leaf)
    r = stable(path)
    assert r["state"] == "complete" and r["hold"] == "HOLD_CUSTODY_UNRESOLVED" and r["conflicts"] == [], r
    assert r["ceremonyLog"]["signed"] == sorted(LOG["signed"], key=lambda e: e["subject"])
    assert ledger.readback(path, PLAN) == {**LOG, "signed": sorted(LOG["signed"], key=lambda e: e["subject"])}
    return {"leaves": len(LEAVES), "complete_hold": r["hold"]}


@probe("positive evidence on either side of a zero attestation is conflicting with custody precedence", "classify")
def _():
    out = {}
    subject, leaf = LEAVES[0]
    cases = {
        "zero-then-ca": [("z", "c1"), ("ca", "key")],
        "ca-then-zero": [("ca", "key"), ("z", "c1")],
        "zero-then-early-leaf": [("z", "c1"), ("rec", ("e", subject, leaf))],
        "zero-then-foreign": [("z", "c1"), ("ca", "key"), ("rec", ("f", "foreign", OTHER))],
        "zero-then-duplicate": [("z", "c1"), ("ca", "key"), ("rec", (subject, subject, leaf)),
                                ("rec", ("dup", subject, leaf))],
        "complete-then-zero": [("ca", "key")] + [("rec", (s, s, f)) for s, f in LEAVES] + [("z", "late")],
    }
    for label, steps in cases.items():
        path, _ = fresh()
        surfaced = []
        for kind, arg in steps:
            try:
                if kind == "z":
                    ledger.attest_zero(path, PLAN, arg)
                elif kind == "ca":
                    ca(path, arg)
                else:
                    ledger.record(path, PLAN, *arg)
                surfaced.append("ok")
            except ValueError:
                surfaced.append("refused")
        r = stable(path)
        assert (r["state"], r["hold"], r["ceremonyLog"]) == ("conflicting", "HOLD_CUSTODY_UNRESOLVED", None), (label, r)
        refused(ledger.readback, path, PLAN)
        out[label] = {"surfaced": surfaced, "zeroObservations": r["zeroObservations"]}
    return out


# ---------------------------------------------------------------- deterministic HOLD decisions

def build(steps):
    path, _ = fresh()
    for step in steps:
        try:
            if step == "CA":
                ca(path)
            else:
                ledger.record(path, PLAN, *step)
        except ValueError:
            pass
    return path


@probe("HOLD precedence: CA conflict > foreign leaf > duplicate leaf > unresolved custody", "hold")
def _():
    s0, l0 = LEAVES[0]
    s1, l1 = LEAVES[1]
    second_ca = ("again", "", KEY)
    wrong_ca = ("wrongca", "", OTHER)
    foreign = ("f", "foreign", OTHER)
    wrong_leaf = ("w", s1, OTHER)
    dup = ("dup", s0, l0)
    accepted = (s0, s0, l0)
    early = ("early", s1, l1)
    cases = {
        "duplicate": (["CA", accepted, dup], "HOLD_DUPLICATE_EVIDENCE"),
        "foreign-subject": (["CA", foreign], "HOLD_FOREIGN_WRITER"),
        "wrong-leaf-planned-subject": (["CA", wrong_leaf], "HOLD_FOREIGN_WRITER"),
        "foreign+duplicate": (["CA", accepted, dup, foreign], "HOLD_FOREIGN_WRITER"),
        "second-ca": (["CA", second_ca], "HOLD_CUSTODY_UNRESOLVED"),
        "wrong-ca": ([wrong_ca, "CA"], "HOLD_CUSTODY_UNRESOLVED"),
        "second-ca+foreign+duplicate": (["CA", accepted, dup, foreign, second_ca], "HOLD_CUSTODY_UNRESOLVED"),
        "unreplayed-early-leaf": ([early, "CA"], "HOLD_CUSTODY_UNRESOLVED"),
        "unreplayed-early+duplicate": ([early, "CA", accepted, dup], "HOLD_CUSTODY_UNRESOLVED"),
        "unreplayed-early+foreign": ([early, "CA", foreign], "HOLD_FOREIGN_WRITER"),
        "id-reuse-planned-leaf": (["CA", ("key", s0, l0)], "HOLD_CUSTODY_UNRESOLVED"),
    }
    out = {}
    for label, (steps, hold) in cases.items():
        r = stable(build(steps))
        assert (r["state"], r["hold"], r["ceremonyLog"]) == ("conflicting", hold, None), (label, r)
        out[label] = r["hold"]
    return out


@probe("HOLD and snapshot are independent of post-CA conflict arrival order (all 24 permutations)", "hold")
def _():
    s0, l0 = LEAVES[0]
    s1, _ = LEAVES[1]
    post = [("dup", s0, l0), ("f", "foreign", OTHER), ("w", s1, OTHER), ("again", "", KEY)]
    seen = set()
    for order in itertools.permutations(post):
        r = norm(ledger.inspect(build(["CA", (s0, s0, l0), *order]), PLAN))
        seen.add(json.dumps(r, sort_keys=True))
    assert len(seen) == 1, seen
    r = json.loads(seen.pop())
    assert r["hold"] == "HOLD_CUSTODY_UNRESOLVED" and len(r["conflicts"]) == 4, r
    seen = set()
    for order in itertools.permutations(post[:3]):
        seen.add(json.dumps(norm(ledger.inspect(build(["CA", (s0, s0, l0), *order]), PLAN)), sort_keys=True))
    assert len(seen) == 1 and json.loads(seen.pop())["hold"] == "HOLD_FOREIGN_WRITER"
    return {"permutations": 24 + 6, "distinct_snapshots": 1}


@probe("stale fence dominates content: HOLD_WRITER_FENCE for absent, zero, partial and conflicting ledgers", "hold")
def _():
    out = {}
    s0, l0 = LEAVES[0]
    for label, steps in {"absent": [], "partial": ["CA"], "conflicting": ["CA", ("f", "foreign", OTHER)]}.items():
        path = build(steps)
        fence.transfer(path, fence.Writer(plan_digest(PLAN), PLAN["writerFence"]["token"],
                                          PLAN["writerFence"]["generation"]), "next-plan", "next-token")
        r = stable(path)
        assert (r["hold"], r["state"], r["ceremonyLog"]) == ("HOLD_WRITER_FENCE", "unavailable", None), r
        out[label] = r["hold"]
    path, owner = fresh()
    ledger.attest_zero(path, PLAN, "z")
    fence.transfer(path, owner, plan_digest(PLAN), "rotated-token")  # same plan, new token
    r = stable(path)
    assert r["hold"] == "HOLD_WRITER_FENCE" and r["zeroObservations"] == [], r
    out["zero-same-plan-new-token"] = r["hold"]
    return out


@probe("ledger write-locked by another process maps to HOLD_DB_READBACK_REQUIRED, not a stale snapshot", "hold")
def _():
    path = build(["CA"])
    holder = REAL_CONNECT(path, isolation_level=None)
    holder.execute("BEGIN EXCLUSIVE")
    try:
        started = time.perf_counter()
        r = norm(ledger.inspect(path, PLAN))
        waited = round(time.perf_counter() - started, 2)
    finally:
        holder.execute("ROLLBACK")
        holder.close()
    assert (r["hold"], r["state"]) == ("HOLD_DB_READBACK_REQUIRED", "unavailable"), r
    assert stable(path)["state"] == "partial"
    return {"hold": r["hold"], "waited_s": waited}


@probe("altered or unreviewed plan is refused by inspect with ValueError (no HOLD dict, no write)", "hold")
def _():
    path = build(["CA"])
    before = rows(path)
    import copy
    altered = copy.deepcopy(PLAN)
    altered["members"][0]["plannedLeafSHA256"] = "0" * 64
    try:
        ledger.inspect(path, altered)
    except ValueError as exc:
        assert rows(path) == before
        return f"ValueError: {exc}"
    raise AssertionError("inspect accepted altered plan")


# ---------------------------------------------------------------- exact replay of early leaves

@probe("early planned leaf refused, then exact replay after CA reconciles, survives restart", "replay")
def _():
    path, _ = fresh()
    s0, l0 = LEAVES[0]
    t = ("stable", s0, l0)
    refused(ledger.record, path, PLAN, *t)
    refused(ledger.record, path, PLAN, *t)  # replay before CA stays refused, no extra rows
    rs = rows(path)
    assert rs["ceremony_early_leaf"] == rs["ceremony_conflict"] == [(plan_digest(PLAN), *t)], rs
    r = stable(path)
    assert (r["state"], r["hold"]) == ("conflicting", "HOLD_CUSTODY_UNRESOLVED"), r
    ca(path)
    ledger.record(path, PLAN, *t)
    ledger.record(path, PLAN, *t)
    r = stable(path)
    assert r["state"] == "partial" and r["conflicts"] == r["reconciled"] == [list(t)], r
    assert r["ceremonyLog"] == {"caKeysCreated": 1, "signed": [{"subject": s0, "leafSHA256": l0}]}, r
    msg = refused(ledger.readback, path, PLAN)
    for s, f in LEAVES[1:]:
        ledger.record(path, PLAN, s, s, f)
    r = stable(path)
    assert r["state"] == "complete" and r["reconciled"] == [list(t)], r
    return {"strict_readback": msg, "complete_readback": refused(ledger.readback, path, PLAN)}


@probe("non-exact replays never reconcile an early leaf", "replay")
def _():
    s0, l0 = LEAVES[0]
    early = ("stable", s0, l0)
    out = {}
    cases = {
        "new-event-id": (("other-id", s0, l0), "HOLD_DUPLICATE_EVIDENCE", "ok"),
        "other-fingerprint": (("stable", s0, OTHER), "HOLD_FOREIGN_WRITER", "refused"),
        "other-subject": (("stable", LEAVES[1][0], LEAVES[1][1]), "HOLD_CUSTODY_UNRESOLVED", "ok"),
    }
    for label, (replay, hold, surfaced) in cases.items():
        path, _ = fresh()
        refused(ledger.record, path, PLAN, *early)
        ca(path)
        try:
            ledger.record(path, PLAN, *replay)
            got = "ok"
        except ValueError:
            got = "refused"
        r = stable(path)
        assert got == surfaced and r["reconciled"] == [] and r["state"] == "conflicting" and r["hold"] == hold, (label, got, r)
        out[label] = {"surfaced": got, "hold": r["hold"]}
    path, _ = fresh()
    refused(ledger.record, path, PLAN, "key", s0, l0)  # early leaf reuses the CA event id
    ca(path, "key")
    refused(ledger.record, path, PLAN, "key", s0, l0)
    r = stable(path)
    assert r["reconciled"] == [] and r["hold"] == "HOLD_CUSTODY_UNRESOLVED", r
    out["early-id-collides-with-ca"] = r["hold"]
    path, _ = fresh()
    refused(ledger.record, path, PLAN, "a", s0, l0)
    refused(ledger.record, path, PLAN, "b", s0, l0)
    ca(path)
    ledger.record(path, PLAN, "a", s0, l0)
    refused(ledger.record, path, PLAN, "b", s0, l0)
    r = stable(path)
    assert r["reconciled"] == [["a", s0, l0]] and r["hold"] == "HOLD_DUPLICATE_EVIDENCE", r
    out["two-early-ids-one-replayed"] = r["hold"]
    return out


@probe("early leaf before a wrong CA key, then correct CA and replay, stays custody-held", "replay")
def _():
    path, _ = fresh()
    s0, l0 = LEAVES[0]
    refused(ledger.record, path, PLAN, "wrongca", "", OTHER)
    refused(ledger.record, path, PLAN, "stable", s0, l0)
    ca(path)
    ledger.record(path, PLAN, "stable", s0, l0)
    r = stable(path)
    assert r["reconciled"] == [["stable", s0, l0]] and r["hold"] == "HOLD_CUSTODY_UNRESOLVED" and r["state"] == "conflicting", r
    return r["hold"]


@probe("legacy cfbd678c early-leaf conflict has no ordering provenance and stays unresolved after replay", "replay")
def _():
    path, _ = fresh()
    s0, l0 = LEAVES[0]
    script = """
import json, sys
from pathlib import Path
sys.path.insert(0, sys.argv[3])
from tools import a1_ceremony_ledger as ledger
assert not hasattr(ledger, 'inspect')
plan = json.loads(Path(sys.argv[2]).read_bytes())
try:
    ledger.record(sys.argv[1], plan, 'stable', sys.argv[4], sys.argv[5])
except ValueError:
    print('refused')
"""
    out = subprocess.check_output([sys.executable, "-c", script, str(path), str(FIXTURE), str(LEGACY), s0, l0],
                                  cwd=LEGACY).decode().strip()
    assert out == "refused" and "ceremony_early_leaf" not in rows(path)
    ca(path)
    ledger.record(path, PLAN, "stable", s0, l0)
    r = stable(path)
    assert r["reconciled"] == [] and r["state"] == "conflicting" and r["hold"] == "HOLD_DUPLICATE_EVIDENCE", r
    return {"legacy": out, "hold": r["hold"]}


@probe("crash at COMMIT of an early-leaf refusal or a zero attestation stores nothing", "replay")
def _():
    script = """
import json, os, sqlite3, sys
from pathlib import Path
sys.path.insert(0, sys.argv[3])
from tools import a1_ceremony_ledger as ledger
plan = json.loads(Path(sys.argv[2]).read_bytes())
connect = sqlite3.connect
def observed(*args, **kwargs):
    db = connect(*args, **kwargs)
    db.set_trace_callback(lambda sql: os._exit(73) if sql == 'COMMIT' else None)
    return db
sqlite3.connect = observed
if sys.argv[4] == 'zero':
    ledger.attest_zero(sys.argv[1], plan, 'z')
else:
    try:
        ledger.record(sys.argv[1], plan, 'stable', sys.argv[5], sys.argv[6])
    except ValueError:
        os._exit(75)
os._exit(74)
"""
    out = {}
    for kind in ("zero", "early"):
        path, _ = fresh()
        code = subprocess.run([sys.executable, "-c", script, str(path), str(FIXTURE), str(ROOT), kind, *LEAVES[0]],
                              cwd=ROOT).returncode
        assert code == 73 and rows(path) == {}, (kind, code, rows(path))
        r = stable(path)
        assert r["state"] == "absent", r
        out[kind] = {"exit": code, "state": r["state"]}
    return out


# ---------------------------------------------------------------- durable conflicts on restart

@probe("every conflict kind survives process restart, retry is idempotent, rows stay single", "restart")
def _():
    s0, l0 = LEAVES[0]
    s1, _ = LEAVES[1]
    kinds = {
        "second-key": ("again", "", KEY), "wrong-key": ("wk", "", OTHER), "id-reuse": ("key", s0, l0),
        "wrong-leaf": ("w", s1, OTHER), "unknown": ("u", "foreign", OTHER), "duplicate": ("dup", s0, l0),
    }
    out = {}
    for label, t in kinds.items():
        path = build(["CA", (s0, s0, l0)])
        script = """
import json, sys
from pathlib import Path
sys.path.insert(0, sys.argv[3])
from tools import a1_ceremony_ledger as ledger
plan = json.loads(Path(sys.argv[2]).read_bytes())
try:
    ledger.record(sys.argv[1], plan, *json.loads(sys.argv[4]))
except ValueError:
    print('refused')
"""
        for _ in range(2):
            got = subprocess.check_output([sys.executable, "-c", script, str(path), str(FIXTURE), str(ROOT),
                                           json.dumps(t)], cwd=ROOT).decode().strip()
            assert got == "refused", (label, got)
        before = stable(path)
        refused(ledger.record, path, PLAN, *t)
        after = stable(path)
        assert before == after and after["conflicts"] == [list(t)] and after["state"] == "conflicting", (label, after)
        assert rows(path)["ceremony_conflict"] == [(plan_digest(PLAN), *t)]
        refused(ledger.readback, path, PLAN)
        out[label] = after["hold"]
    return out


@probe("zero attestation and contradiction persist across restart", "restart")
def _():
    path, _ = fresh()
    script = """
import json, sys
from pathlib import Path
sys.path.insert(0, sys.argv[3])
from tools import a1_ceremony_ledger as ledger
plan = json.loads(Path(sys.argv[2]).read_bytes())
ledger.attest_zero(sys.argv[1], plan, 'custody-001')
"""
    subprocess.check_call([sys.executable, "-c", script, str(path), str(FIXTURE), str(ROOT)], cwd=ROOT)
    assert restarted(path)["state"] == "zero"
    ca(path)
    r = restarted(path)
    assert (r["state"], r["hold"], r["zeroObservations"]) == ("conflicting", "HOLD_CUSTODY_UNRESOLVED", ["custody-001"]), r
    return r["state"]


# ---------------------------------------------------------------- stale writers

@probe("stale writer cannot record, attest zero, or read back; nothing is written", "stale")
def _():
    path, owner = fresh()
    ca(path)
    before = rows(path)
    successor = fence.transfer(path, owner, plan_digest(PLAN), "rotated-token")
    out = {
        "record": refused(ledger.record, path, PLAN, "late", *LEAVES[0]),
        "record-conflict": refused(ledger.record, path, PLAN, "late", "foreign", OTHER),
        "attest_zero": refused(ledger.attest_zero, path, PLAN, "late"),
        "readback": refused(ledger.readback, path, PLAN),
    }
    assert rows(path) == before, rows(path)
    assert stable(path)["hold"] == "HOLD_WRITER_FENCE"
    fresh_plan = json.loads(json.dumps(PLAN))
    fresh_plan["writerFence"] = {**PLAN["writerFence"], "token": successor.token, "generation": successor.generation}
    try:
        ledger.inspect(path, fresh_plan)
        out["successor"] = "accepted"
    except ValueError as exc:
        out["successor"] = f"ValueError: {exc}"
    return out


@probe("transfer racing attest_zero/record: every stored row was written under the matching fence", "stale")
def _():
    trials, stored = 40, 0
    rng = random.Random(3988)
    delays = [rng.uniform(0, 0.25) for _ in range(trials)]
    for i in range(trials):
        path, owner = fresh()
        barrier = threading.Barrier(3)
        errors = []

        def writer(fn):
            barrier.wait()
            try:
                fn()
            except ValueError:
                pass
            except Exception as exc:  # noqa: BLE001
                errors.append(repr(exc))

        def mover():
            barrier.wait()
            time.sleep(delays[i])  # spread the transfer across the writers' validation and commit window
            try:
                fence.transfer(path, owner, "next-plan", "next-token")
            except Exception as exc:  # noqa: BLE001
                errors.append(repr(exc))
        threads = [threading.Thread(target=writer, args=(lambda: ledger.attest_zero(path, PLAN, "z"),)),
                   threading.Thread(target=writer, args=(lambda: ca(path),)),
                   threading.Thread(target=mover)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        assert not errors, errors
        r = stable(path)
        assert r["hold"] == "HOLD_WRITER_FENCE", r
        with REAL_CONNECT(path) as db:
            gen = db.execute("SELECT generation FROM fence").fetchone()[0]
        assert gen == PLAN["writerFence"]["generation"] + 1
        stored += bool(rows(path).get("ceremony_zero") or rows(path).get("ceremony_event"))
    assert 0 < stored < trials, stored  # both interleavings must actually occur
    return {"trials": trials, "trials_with_pre_transfer_rows": stored}


def main():
    schema = json.loads((CONTRACT_DIR / "fleet5-authority-replacement-v2.schema.json").read_bytes())

    def walk(node):
        if isinstance(node, dict):
            for v in node.values():
                yield from walk(v)
        elif isinstance(node, list):
            for v in node:
                if isinstance(v, str) and v.startswith("HOLD_"):
                    yield v
                yield from walk(v)
    SCHEMA_HOLDS.update(walk(schema))
    for run in PROBES:
        run()
    passed = sum(r["ok"] for r in RESULTS)
    OUT.write_text(json.dumps({
        "candidate": subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=ROOT).decode().strip(),
        "legacy": subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=LEGACY).decode().strip(),
        "python": platform.python_version(), "sqlite": sqlite3.sqlite_version,
        "schemaHoldCodes": len(SCHEMA_HOLDS), "passed": passed, "total": len(RESULTS), "results": RESULTS,
    }, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    print(f"{passed}/{len(RESULTS)} passed")
    for r in RESULTS:
        if not r["ok"]:
            print("FAIL", r["area"], r["probe"], r["detail"])
    return 0 if passed == len(RESULTS) else 1


if __name__ == "__main__":
    sys.exit(main())
