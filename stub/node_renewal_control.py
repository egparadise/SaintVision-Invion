"""Stand-in for the database side of a stop permit. Remembers one phase per attempt."""
import json, sys, time
from pathlib import Path
operation, a = sys.argv[1], sys.argv[2:]
at = lambda k: a[a.index("--" + k) + 1]
home = Path("/run/trial-phase"); home.mkdir(exist_ok=True)
mark = home / at("attempt")
assert at("dsn-file") == "/etc/saintvision/stop-permit/worker.dsn"
if operation == "status":
    answer = {"phase": mark.read_text() if mark.exists() else None}
elif operation == "verify":      # the real one waits for the heartbeat first; here only the exchange is the same
    import os
    nonce, box = os.urandom(32).hex(), Path(at("exchange"))
    assert mark.read_text() == "restarting" and Path(at("node-cert")).is_file()
    part = box / "part"; part.write_text(json.dumps({"nonce": nonce})); part.rename(box / (nonce + ".observe.json"))
    end = time.time() + 30
    while not (box / (nonce + ".floor.json")).exists():
        assert time.time() < end; time.sleep(0.05)
    floor = json.loads((box / (nonce + ".floor.json")).read_bytes())
    assert (floor["nodeId"], floor["nonce"]) == (at("node"), nonce)
    answer = "verified"; mark.write_text(answer)
elif operation == "hold":
    answer = "restarting"; mark.write_text(answer)
else:
    q = json.loads(Path(at("request")).read_text())
    now = int(time.time())
    reply = {"body": dict(q, issuedAt=now, expiresAt=now + 20), "signature": "4" * 128}
    (Path(at("exchange")) / (q["nonce"] + ".reply.json")).write_text(json.dumps(reply, sort_keys=True, separators=(",", ":")))
    answer = "issued"; mark.write_text("restarting" if Path("/etc/saintvision/trial-step").exists() else "verified")
print(json.dumps({"result": answer}))
